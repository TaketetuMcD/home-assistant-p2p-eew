from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from aiohttp import ClientWebSocketResponse, WSMsgType
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    AUTO_CLEAR_SECONDS,
    CONF_AREAS,
    CONF_MIN_SCALE,
    CONF_NOTIFY_INTENSITY_INCREASE,
    DEFAULT_MIN_SCALE,
    DEFAULT_NOTIFY_INTENSITY_INCREASE,
    EVENT_CANCEL,
    EVENT_UPDATE,
    EVENT_WARNING,
    HISTORY_URL,
    RECOVERY_LIMIT,
    RECOVERY_MAX_AGE_SECONDS,
    TEST_CLEAR_SECONDS,
    WS_URL,
)
from .matching import matching_areas, max_scale, scale_label

_LOGGER = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))


class P2PEEWClient:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        settings = {**entry.data, **entry.options}
        configured_areas = settings.get(CONF_AREAS, [])
        if isinstance(configured_areas, str):
            configured_areas = [configured_areas]
        self.areas = list(
            dict.fromkeys(
                str(area).strip()
                for area in configured_areas
                if str(area).strip()
            )
        )
        try:
            self.min_scale = int(settings.get(CONF_MIN_SCALE, DEFAULT_MIN_SCALE))
        except (TypeError, ValueError):
            self.min_scale = DEFAULT_MIN_SCALE
        self.notify_intensity_increase = bool(
            settings.get(
                CONF_NOTIFY_INTENSITY_INCREASE,
                DEFAULT_NOTIFY_INTENSITY_INCREASE,
            )
        )

        self.connected = False
        self.warning_active = False
        self.last_warning: dict[str, Any] = {}

        self._listeners: set[Callable[[], None]] = set()
        self._stop = False
        self._ws: ClientWebSocketResponse | None = None
        self._active_warnings: dict[str, dict[str, Any]] = {}
        self._clear_timers: dict[str, asyncio.TimerHandle] = {}

        # `id` removes duplicate delivery of exactly the same P2P message.
        self._seen_ids: dict[str, None] = {}

        # IMPORTANT:
        # An eventId is added here ONLY AFTER the configured area actually
        # becomes a warning target. Therefore:
        #   report 1: target absent -> no alert
        #   report 2: target added  -> first alert
        #   later reports           -> no duplicate alert
        # A cancelled event stays in the bounded history with a None value.
        self._event_max_scales: dict[str, int | None] = {}
        self._last_alert_id: str | None = None

    def add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.add(callback)

        def _remove() -> None:
            self._listeners.discard(callback)

        return _remove

    def _notify(self) -> None:
        for callback in tuple(self._listeners):
            callback()

    def _set_connected(self, value: bool) -> None:
        if self.connected != value:
            self.connected = value
            self._notify()

    async def async_run(self) -> None:
        session = async_get_clientsession(self.hass)
        backoff = 1

        while not self._stop:
            try:
                async with session.ws_connect(WS_URL, heartbeat=30) as ws:
                    self._ws = ws
                    self._set_connected(True)
                    backoff = 1
                    _LOGGER.info("Connected to P2PQuake EEW WebSocket")

                    # P2P does not replay messages missed during an outage.
                    # Recover the latest still-relevant warning immediately
                    # after every connection/reconnection.
                    await self._async_recover_recent_warning()

                    async for msg in ws:
                        if self._stop:
                            break
                        if msg.type == WSMsgType.TEXT:
                            try:
                                payload = json.loads(msg.data)
                            except json.JSONDecodeError:
                                continue
                            await self._handle_payload(payload)
                        elif msg.type in (
                            WSMsgType.CLOSED,
                            WSMsgType.CLOSING,
                            WSMsgType.ERROR,
                        ):
                            break

            except asyncio.CancelledError:
                raise
            except Exception as err:
                if not self._stop:
                    _LOGGER.warning("P2PQuake WebSocket error: %s", err)
            finally:
                self._ws = None
                self._set_connected(False)

            if not self._stop:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)

    async def async_stop(self) -> None:
        self._stop = True
        for timer in self._clear_timers.values():
            timer.cancel()
        self._clear_timers.clear()
        self._active_warnings.clear()
        self.warning_active = False
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        self._set_connected(False)

    @property
    def area_filter_label(self) -> str:
        return ", ".join(self.areas)

    @staticmethod
    def _parse_issue_time(value: Any) -> datetime | None:
        if not value:
            return None
        text = str(value).strip()
        for fmt in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z"):
            try:
                dt = datetime.strptime(text, fmt)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=JST)
                return dt
            except ValueError:
                pass
        try:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=JST)
            return dt
        except ValueError:
            return None

    async def _async_recover_recent_warning(self) -> None:
        """Recover a current warning after a short WebSocket interruption.

        Only the newest report for each event is considered. If that newest
        report is a cancellation, the event is not replayed.
        """
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                HISTORY_URL,
                params={"codes": "556", "limit": str(RECOVERY_LIMIT)},
                timeout=5,
            ) as response:
                if response.status != 200:
                    _LOGGER.warning(
                        "EEW recovery history returned HTTP %s", response.status
                    )
                    return
                history = await response.json()
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOGGER.warning("EEW recovery history failed: %s", err)
            return

        if not isinstance(history, list):
            return

        now = datetime.now(JST)
        newest_by_event: dict[str, tuple[datetime, int, dict[str, Any]]] = {}

        for item in history:
            if not isinstance(item, dict) or item.get("code") != 556:
                continue
            if item.get("test") is True:
                continue

            issue = item.get("issue")
            if not isinstance(issue, dict):
                continue
            event_id = str(issue.get("eventId") or "")
            if not event_id:
                continue

            issue_dt = self._parse_issue_time(issue.get("time"))
            if issue_dt is None:
                continue

            age = (now - issue_dt.astimezone(JST)).total_seconds()
            if age < -30 or age > RECOVERY_MAX_AGE_SECONDS:
                continue

            # Break time ties using the numeric bulletin number.
            try:
                serial = int(issue.get("serial") or 0)
            except (TypeError, ValueError):
                serial = 0
            previous = newest_by_event.get(event_id)
            if previous is None or (issue_dt, serial) > previous[:2]:
                newest_by_event[event_id] = (issue_dt, serial, item)

        # History is usually newest first. Play the most recent event last.
        for _, _, item in sorted(newest_by_event.values(), key=lambda row: row[:2]):
            # A cancellation missed during an outage must stop an active alert.
            # _handle_payload ignores cancellations we never alerted on.
            await self._handle_payload(item, recovered=True)

    async def _handle_payload(
        self, data: dict[str, Any], recovered: bool = False
    ) -> None:
        if self._stop or not isinstance(data, dict) or data.get("code") != 556:
            return

        # P2P-side test bulletins are not real warnings.
        if data.get("test") is True:
            return

        message_id = str(data.get("id") or "")
        if message_id:
            if message_id in self._seen_ids:
                return
            self._seen_ids[message_id] = None
            if len(self._seen_ids) > 500:
                del self._seen_ids[next(iter(self._seen_ids))]

        issue = data.get("issue")
        if not isinstance(issue, dict):
            return
        event_id = str(issue.get("eventId") or "")
        serial = str(issue.get("serial") or "")

        dedup_key = event_id or message_id or f"{issue.get('time')}:{serial}"
        previous_max_scale = self._event_max_scales.get(dedup_key, -1)
        if previous_max_scale is None:
            # Late reports and duplicate cancellations must not play or stop audio.
            return

        if data.get("cancelled") is True:
            # A cancellation for another region must not stop an automation
            # that this integration never started.
            if not event_id or event_id not in self._event_max_scales:
                return
            self._event_max_scales[event_id] = None
            is_current = self._last_alert_id == event_id
            was_active = event_id in self._active_warnings
            if was_active:
                self._clear_warning(event_id)
            self.hass.bus.async_fire(
                EVENT_CANCEL,
                {
                    "event_id": event_id,
                    "serial": serial,
                    "area_filter": self.area_filter_label,
                    "area_filters": self.areas,
                    "selected_areas": self.areas,
                    "minimum_scale": self.min_scale,
                    "test": False,
                    "was_alerted": True,
                    "is_current": is_current,
                    "was_active": was_active,
                },
            )
            return

        # Evaluate all configured areas on EVERY report.
        # Do not deduplicate by eventId before this point.
        areas = data.get("areas") or []
        if not isinstance(areas, list):
            return
        matched_areas = matching_areas(self.areas, areas)

        if self.areas and not matched_areas:
            _LOGGER.debug(
                "EEW %s report %s does not yet include target areas %s",
                event_id,
                serial,
                self.area_filter_label,
            )
            return

        source_areas = matched_areas
        scale_from = max_scale(source_areas, "scaleFrom")
        scale_to = max_scale(source_areas, "scaleTo")

        # Use the upper end of P2P's predicted range so that a potentially
        # severe warning is not discarded merely because scaleFrom is lower.
        if self.min_scale >= 0 and scale_to < self.min_scale:
            _LOGGER.debug(
                "EEW %s report %s is below minimum scale %s (predicted %s)",
                event_id,
                serial,
                self.min_scale,
                scale_to,
            )
            return

        earthquake = data.get("earthquake") or {}
        hypocenter = earthquake.get("hypocenter") or {}

        details: dict[str, Any] = {
            "event_id": event_id,
            "serial": serial,
            "issue_time": issue.get("time"),
            "origin_time": earthquake.get("originTime"),
            "hypocenter": hypocenter.get("name"),
            "magnitude": hypocenter.get("magnitude"),
            "depth_km": hypocenter.get("depth"),
            "latitude": hypocenter.get("latitude"),
            "longitude": hypocenter.get("longitude"),
            "max_scale_from": scale_from,
            "max_scale_to": scale_to,
            "max_scale_label": scale_label(scale_from, scale_to),
            "area_filter": self.area_filter_label,
            "area_filters": self.areas,
            "selected_areas": self.areas,
            "minimum_scale": self.min_scale,
            "matched_area_names": [
                area.get("name") or area.get("pref") for area in source_areas
            ],
            "arrival_times": {
                str(area.get("name") or area.get("pref")): area.get("arrivalTime")
                for area in source_areas
                if area.get("arrivalTime")
            },
            "kind_codes": {
                str(area.get("name") or area.get("pref")): area.get("kindCode")
                for area in source_areas
                if area.get("kindCode") is not None
            },
            "areas": source_areas,
            "test": False,
            "recovered_after_reconnect": recovered,
        }

        # A real warning always supersedes a test, including its shorter timer.
        if "" in self._active_warnings:
            self._active_warnings.pop("")
            if timer := self._clear_timers.pop("", None):
                timer.cancel()
        self._activate(dedup_key, details, AUTO_CLEAR_SECONDS)

        # Only NOW is the event considered alerted.
        # This is what guarantees "first report outside target, later report
        # inside target" still triggers exactly once.
        if dedup_key in self._event_max_scales:
            self._event_max_scales[dedup_key] = max(previous_max_scale, scale_to)
            if (
                self.notify_intensity_increase
                and scale_to > previous_max_scale
            ):
                update_details = {
                    **details,
                    "previous_max_scale_to": previous_max_scale,
                    "update_reason": "intensity_increase",
                }
                _LOGGER.warning(
                    "EEW UPDATE: event=%s serial=%s scale=%s->%s",
                    event_id,
                    serial,
                    previous_max_scale,
                    scale_to,
                )
                self._last_alert_id = event_id
                self.hass.bus.async_fire(EVENT_UPDATE, update_details)
            return

        self._last_alert_id = event_id
        self._event_max_scales[dedup_key] = scale_to
        if len(self._event_max_scales) > 200:
            del self._event_max_scales[next(iter(self._event_max_scales))]

        _LOGGER.warning(
            "EEW ALERT: event=%s serial=%s target=%s recovered=%s",
            event_id,
            serial,
            self.area_filter_label or "全国",
            recovered,
        )
        self.hass.bus.async_fire(EVENT_WARNING, details)

    def _activate(self, key: str, details: dict[str, Any], seconds: int) -> None:
        """Refresh this event only. The newest matching report is displayed."""
        self._active_warnings.pop(key, None)
        self._active_warnings[key] = details
        self.last_warning = details
        self.warning_active = True
        self._schedule_clear(key, seconds)
        self._notify()

    def _schedule_clear(self, key: str, seconds: int) -> None:
        if previous := self._clear_timers.get(key):
            previous.cancel()
        self._clear_timers[key] = self.hass.loop.call_later(
            seconds, self._clear_warning, key
        )

    def _clear_warning(self, key: str) -> None:
        """Cancelling or expiring one earthquake must not mask a second one."""
        if timer := self._clear_timers.pop(key, None):
            timer.cancel()
        self._active_warnings.pop(key, None)
        self.warning_active = bool(self._active_warnings)
        if self.warning_active:
            self.last_warning = next(reversed(self._active_warnings.values()))
        self._notify()

    async def async_test_warning(self) -> bool:
        """Keep test audio and its shorter timer from interrupting a real alert."""
        if self._stop or (self.warning_active and not self.last_warning.get("test")):
            return False
        now = datetime.now(UTC)
        event_id = f"TEST-{int(now.timestamp())}"
        test_area = self.areas[0] if self.areas else "テスト地域"
        test_scale_to = max(55, self.min_scale)
        test_scale_from = min(50, test_scale_to)

        details: dict[str, Any] = {
            "event_id": event_id,
            "serial": "TEST",
            "issue_time": now.isoformat(),
            "origin_time": now.isoformat(),
            "hypocenter": "テスト震源",
            "magnitude": 6.0,
            "depth_km": 30,
            "latitude": None,
            "longitude": None,
            "max_scale_from": test_scale_from,
            "max_scale_to": test_scale_to,
            "max_scale_label": scale_label(test_scale_from, test_scale_to),
            "area_filter": self.area_filter_label,
            "area_filters": self.areas,
            "selected_areas": self.areas,
            "minimum_scale": self.min_scale,
            "matched_area_names": [test_area],
            "arrival_times": {},
            "kind_codes": {},
            "areas": [
                {
                    "pref": test_area,
                    "name": test_area,
                    "scaleFrom": test_scale_from,
                    "scaleTo": test_scale_to,
                }
            ],
            "test": True,
            "recovered_after_reconnect": False,
        }

        # An empty key is reserved for the local button, never a real event.
        self._activate("", details, TEST_CLEAR_SECONDS)
        self.hass.bus.async_fire(EVENT_WARNING, details)
        return True
