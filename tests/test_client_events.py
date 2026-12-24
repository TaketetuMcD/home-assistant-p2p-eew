from __future__ import annotations

import asyncio
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

COMPONENT_DIR = Path(__file__).parents[1] / "custom_components" / "p2p_eew"


def _install_import_stubs() -> None:
    package = types.ModuleType("p2p_eew")
    package.__path__ = [str(COMPONENT_DIR)]
    sys.modules.setdefault("p2p_eew", package)

    aiohttp = types.ModuleType("aiohttp")
    aiohttp.ClientWebSocketResponse = object
    aiohttp.WSMsgType = types.SimpleNamespace(
        TEXT="text", CLOSED="closed", CLOSING="closing", ERROR="error"
    )
    sys.modules.setdefault("aiohttp", aiohttp)

    homeassistant = types.ModuleType("homeassistant")
    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = object
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = object
    helpers = types.ModuleType("homeassistant.helpers")
    aiohttp_client = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = Mock()

    sys.modules.setdefault("homeassistant", homeassistant)
    sys.modules.setdefault("homeassistant.config_entries", config_entries)
    sys.modules.setdefault("homeassistant.core", core)
    sys.modules.setdefault("homeassistant.helpers", helpers)
    sys.modules.setdefault("homeassistant.helpers.aiohttp_client", aiohttp_client)


_install_import_stubs()
client_module = importlib.import_module("p2p_eew.client")
const = importlib.import_module("p2p_eew.const")


class FakeBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def async_fire(self, event_type: str, data: dict) -> None:
        self.events.append((event_type, data))


class FakeHass:
    def __init__(self) -> None:
        self.bus = FakeBus()


class FakeEntry:
    def __init__(self, data: dict, options: dict | None = None) -> None:
        self.data = data
        self.options = options or {}


def _payload(
    message_id: str,
    event_id: str,
    serial: int,
    pref: str = "神奈川",
    name: str = "神奈川県東部",
    scale_to: int = 45,
    cancelled: bool = False,
) -> dict:
    return {
        "id": message_id,
        "code": 556,
        "cancelled": cancelled,
        "issue": {
            "eventId": event_id,
            "serial": serial,
            "time": "2026/09/05 12:00:00",
        },
        "earthquake": {
            "originTime": "2026/09/05 11:59:50",
            "hypocenter": {
                "name": "テスト震源",
                "magnitude": 6.0,
                "depth": 20,
                "latitude": 35.0,
                "longitude": 139.0,
            },
        },
        "areas": [
            {
                "pref": pref,
                "name": name,
                "scaleFrom": 40,
                "scaleTo": scale_to,
                "kindCode": "10",
                "arrivalTime": "2026/09/05 12:00:10",
            }
        ],
    }


class ClientEventTests(unittest.IsolatedAsyncioTestCase):
    def _client(self, **overrides: object):
        data = {
            const.CONF_AREAS: ["神奈川県", "東京都"],
            const.CONF_MIN_SCALE: 45,
            const.CONF_NOTIFY_INTENSITY_INCREASE: True,
            **overrides,
        }
        hass = FakeHass()
        client = client_module.P2PEEWClient(hass, FakeEntry(data))
        client._schedule_clear = Mock()
        return hass, client

    async def test_later_report_can_cross_intensity_threshold(self) -> None:
        hass, client = self._client(min_scale=50)

        await client._handle_payload(_payload("m1", "e1", 1, scale_to=45))
        self.assertEqual(hass.bus.events, [])

        await client._handle_payload(_payload("m2", "e1", 2, scale_to=50))
        self.assertEqual([event[0] for event in hass.bus.events], [const.EVENT_WARNING])

    async def test_intensity_increase_emits_update_only_once(self) -> None:
        hass, client = self._client()

        await client._handle_payload(_payload("m1", "e1", 1, scale_to=45))
        await client._handle_payload(_payload("m2", "e1", 2, scale_to=50))
        await client._handle_payload(_payload("m3", "e1", 3, scale_to=50))

        self.assertEqual(
            [event[0] for event in hass.bus.events],
            [const.EVENT_WARNING, const.EVENT_UPDATE],
        )
        self.assertEqual(hass.bus.events[1][1]["previous_max_scale_to"], 45)

    async def test_update_can_be_disabled(self) -> None:
        hass, client = self._client(notify_intensity_increase=False)

        await client._handle_payload(_payload("m1", "e1", 1, scale_to=45))
        await client._handle_payload(_payload("m2", "e1", 2, scale_to=55))

        self.assertEqual([event[0] for event in hass.bus.events], [const.EVENT_WARNING])

    async def test_cancellation_only_fires_for_alerted_event(self) -> None:
        hass, client = self._client()

        await client._handle_payload(
            _payload("cancel-other", "other", 2, cancelled=True)
        )
        self.assertEqual(hass.bus.events, [])

        await client._handle_payload(_payload("m1", "e1", 1, scale_to=45))
        await client._handle_payload(_payload("cancel", "e1", 2, cancelled=True))

        self.assertEqual(
            [event[0] for event in hass.bus.events],
            [const.EVENT_WARNING, const.EVENT_CANCEL],
        )
        self.assertFalse(client.warning_active)

    async def test_real_warning_interrupts_test_and_blocks_another_test(self):
        hass, client = self._client()
        self.assertTrue(await client.async_test_warning())
        self.assertTrue(hass.bus.events[-1][1]["test"])
        client._schedule_clear.assert_called_with("", const.TEST_CLEAR_SECONDS)

        await client._handle_payload(_payload("m1", "e1", 1))
        self.assertFalse(await client.async_test_warning())
        self.assertFalse(client.last_warning["test"])
        self.assertEqual(len(hass.bus.events), 2)
        client._schedule_clear.assert_called_with("e1", const.AUTO_CLEAR_SECONDS)
        await client._handle_payload(_payload("m2", "e1", 2, cancelled=True))
        self.assertFalse(client.warning_active)
        self.assertTrue(await client.async_test_warning())

    async def test_old_cancel_does_not_stop_latest_audio(self):
        hass, client = self._client()
        await client._handle_payload(_payload("m1", "e1", 1))
        await client._handle_payload(_payload("m2", "e2", 1))
        # An unchanged report refreshes the sensor but does not start audio.
        await client._handle_payload(_payload("m3", "e1", 2))
        await client._handle_payload(_payload("m4", "e1", 3, cancelled=True))
        self.assertFalse(hass.bus.events[-1][1]["is_current"])
        self.assertTrue(client.warning_active)
        self.assertEqual(client.last_warning["event_id"], "e2")
        await client._handle_payload(_payload("m5", "e2", 2, cancelled=True))
        self.assertTrue(hass.bus.events[-1][1]["is_current"])
        self.assertTrue(hass.bus.events[-1][1]["was_active"])
        self.assertFalse(client.warning_active)

    async def test_latest_cancel_keeps_other_active_warning(self):
        hass, client = self._client()
        await client._handle_payload(_payload("m1", "e1", 1))
        await client._handle_payload(_payload("m2", "e2", 1))
        await client._handle_payload(_payload("m3", "e2", 2, cancelled=True))
        self.assertTrue(hass.bus.events[-1][1]["is_current"])
        self.assertTrue(client.warning_active)
        self.assertEqual(client.last_warning["event_id"], "e1")
        self.assertFalse(await client.async_test_warning())

    async def test_no_replay_or_duplicate_stop_after_cancellation(self):
        hass, client = self._client()
        await client._handle_payload(_payload("m1", "e1", 1))
        await client._handle_payload(_payload("m2", "e1", 3, cancelled=True))
        await client._handle_payload(_payload("m3", "e1", 2, scale_to=60))
        await client._handle_payload(_payload("m4", "e1", 4, cancelled=True))
        self.assertFalse(client.warning_active)
        self.assertEqual(
            [e for e, _ in hass.bus.events], [const.EVENT_WARNING, const.EVENT_CANCEL]
        )

    async def test_cancel_after_expiry_does_not_stop_unrelated_playback(self):
        hass, client = self._client()
        await client._handle_payload(_payload("m1", "e1", 1))
        client._clear_warning("e1")
        self.assertTrue(await client.async_test_warning())
        await client._handle_payload(_payload("m2", "e1", 2, cancelled=True))
        self.assertFalse(hass.bus.events[-1][1]["was_active"])
        self.assertTrue(client.last_warning["test"])

    async def test_real_timers_are_independent_and_cancelled_on_unload(self):
        hass = FakeHass()
        hass.loop = asyncio.get_running_loop()
        client = client_module.P2PEEWClient(hass, FakeEntry({}))
        await client.async_test_warning()
        test_timer = client._clear_timers[""]
        await client._handle_payload(_payload("a", "e1", 1))
        self.assertTrue(test_timer.cancelled())
        first_timer = client._clear_timers["e1"]
        await client._handle_payload(_payload("b", "e2", 1))
        self.assertFalse(first_timer.cancelled())
        await client._handle_payload(_payload("c", "e1", 2))
        self.assertTrue(first_timer.cancelled())
        second_timer = client._clear_timers["e2"]
        client._clear_warning("e1")
        self.assertEqual(client.last_warning["event_id"], "e2")
        self.assertTrue(client.warning_active)
        await client.async_stop()
        self.assertTrue(second_timer.cancelled())
        self.assertFalse(client._clear_timers)

    async def test_recovery_leaves_most_recent_event_last(self):
        hass, client = self._client()
        recent = _payload("a", "newer", 1)
        previous = _payload("b", "older", 1)
        now = client_module.datetime.now(client_module.JST)
        recent["issue"]["time"] = now.isoformat()
        previous["issue"]["time"] = (
            now - client_module.timedelta(seconds=15)
        ).isoformat()
        response = Mock(status=200, json=AsyncMock(return_value=[recent, previous]))
        context = MagicMock()
        context.__aenter__.return_value = response
        with patch.object(client_module, "async_get_clientsession") as session:
            session.return_value.get.return_value = context
            await client._async_recover_recent_warning()
        self.assertEqual(client.last_warning["event_id"], "newer")
        self.assertEqual(
            [data["event_id"] for _, data in hass.bus.events], ["older", "newer"]
        )

    async def test_recover_missed_cancel_on_reconnect(self):
        hass, client = self._client()
        real = _payload("a", "e1", 1)
        await client._handle_payload(real)
        cancellation = _payload("b", "e1", 2, cancelled=True)
        unknown = _payload("c", "e2", 2, cancelled=True)
        now = client_module.datetime.now(client_module.JST).isoformat()
        for bulletin in (real, cancellation, unknown):
            bulletin["issue"]["time"] = now
        response = Mock(
            status=200, json=AsyncMock(return_value=[real, cancellation, unknown])
        )
        context = MagicMock()
        context.__aenter__.return_value = response
        with patch.object(client_module, "async_get_clientsession") as session:
            session.return_value.get.return_value = context
            await client._async_recover_recent_warning()
        self.assertEqual(
            [e for e, _ in hass.bus.events], [const.EVENT_WARNING, const.EVENT_CANCEL]
        )
        self.assertFalse(client.warning_active)


if __name__ == "__main__":
    unittest.main()
