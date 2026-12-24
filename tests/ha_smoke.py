"""End-to-end check using a temporary Home Assistant and virtual speakers.

Run separately from the stub-based unit tests: python tests/ha_smoke.py
"""

import asyncio
import socket
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiohttp
from homeassistant import bootstrap, core, loader
from homeassistant.components import media_player, media_source, persistent_notification
from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    async_process_play_media_url,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import __version__
from homeassistant.exceptions import HomeAssistantError

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components/p2p_eew"
URI = "media-source://p2p_eew"
CUSTOM = "media-source://media_source/local/custom.wav"
PLAYERS = {
    "normal": {"show_notification": True},
    "legacy": {"alarm_file": CUSTOM, "volume": 0.15, "stop_on_cancel": False},
    "melody": {
        "warning_sound": "westminster.wav",
        "update_sound": "fifth.wav",
        "test_sound": "update",
        "test_volume": 0.5,
        "alarm_file": CUSTOM,
    },
    "same": {
        "warning_sound": "koto.wav",
        "update_sound": "same",
        "test_sound": "warning",
    },
}


class Speaker(MediaPlayerEntity):
    """Use real HA service validation without contacting actual hardware."""

    _attr_should_poll = False
    _attr_state = MediaPlayerState.IDLE
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.STOP
    )

    def __init__(self, name):
        self.entity_id = f"media_player.{name}"
        self._attr_name = name
        self.calls = []

    async def async_set_volume_level(self, volume):
        self.calls.append(volume)

    async def async_play_media(self, media_type, media_id, **kwargs):
        assert media_type == "audio/wav"
        item = await media_source.async_resolve_media(
            self.hass, media_id, self.entity_id
        )
        assert item.path.is_file()
        self.calls.append(item.path.name)

    async def async_media_stop(self):
        self.calls.append("stop")


def automation(name, options):
    return {
        "id": name,
        "alias": name,
        "use_blueprint": {
            "path": "p2p_eew/eew_alarm.yaml",
            "input": {"player": {"entity_id": "media_player." + name}, **options},
        },
    }


async def check_media(hass, port, folder):
    catalog = await media_source.async_browse_media(hass, URI)
    assert len(catalog.children) == 8
    base_url = f"http://127.0.0.1:{port}"
    async with aiohttp.ClientSession() as session:
        for track in catalog.children:
            media = await media_source.async_resolve_media(
                hass, track.media_content_id, None
            )
            assert media.path.parent.resolve() == COMPONENT / "sounds"
            expected = media.path.read_bytes()
            url = async_process_play_media_url(hass, media.url, allow_relative_url=True)
            async with session.get(base_url + url) as response:
                assert response.status == 200 and response.content_type == "audio/wav"
                assert await response.read() == expected
            async with session.head(base_url + url) as response:
                assert response.status == 200
            async with session.get(
                base_url + url, headers={"Range": "bytes=0-3"}
            ) as response:
                assert response.status == 206 and await response.read() == b"RIFF"

        async with session.get(base_url + media.url) as response:
            assert response.status == 401
        invalid = async_process_play_media_url(
            hass, "/api/p2p_eew/sounds/manifest.json", allow_relative_url=True
        )
        async with session.get(base_url + invalid) as response:
            assert response.status == 404

    for identifier in ("missing.wav", "../manifest.json"):
        try:
            await media_source.async_resolve_media(hass, f"{URI}/{identifier}", None)
        except media_source.Unresolvable:
            pass
        else:
            raise AssertionError(identifier)
    old = folder / "media/eew_warning.wav"
    old.write_bytes(expected)
    for kind in ("auto_warning", "auto_update"):
        result = await media_source.async_resolve_media(hass, f"{URI}/{kind}", None)
        assert result.path == old
    old.rename(folder / "media/custom.wav")


async def check_automation(hass, client):
    speakers = [Speaker(name) for name in PLAYERS]
    await hass.data[media_player.DATA_COMPONENT].async_add_entities(speakers)
    await hass.async_block_till_done()

    async def expect(*expected):
        await hass.async_block_till_done()
        calls = tuple(s.calls for s in speakers)
        assert calls == expected, (calls, expected)
        for speaker in speakers:
            speaker.calls.clear()

    async def report(event, serial, scale=45, cancel=False):
        await client._handle_payload(
            {
                "code": 556,
                "id": f"{event}-{serial}",
                "cancelled": cancel,
                "issue": {
                    "eventId": event,
                    "serial": serial,
                    "time": "2026/08/01 12:34:56",
                },
                "areas": [
                    {
                        "name": "神奈川県東部",
                        "pref": "神奈川",
                        "scaleFrom": 40,
                        "scaleTo": scale,
                    }
                ],
                "earthquake": {"hypocenter": {"name": "テスト震源"}},
            }
        )

    async def press():
        [button] = hass.states.async_entity_ids("button")
        await hass.services.async_call(
            "button", "press", {"entity_id": button}, blocking=True
        )

    await press()
    await expect(
        [0.25, "test.wav"], [0.15, "test.wav"], [0.5, "fifth.wav"], [0.25, "koto.wav"]
    )
    notices = persistent_notification._async_get_or_create_notifications(hass)
    assert "テスト" in notices["p2p_eew_test"]["title"]
    await report("a", 1)
    initial = (
        [0.8, "warning.wav"],
        [0.15, "custom.wav"],
        [0.8, "westminster.wav"],
        [0.8, "koto.wav"],
    )
    await expect(*initial)
    assert "5弱" in notices["p2p_eew_warning"]["message"]
    try:
        await press()
    except HomeAssistantError as exc:
        assert exc.translation_key == "test_during_warning"
    else:
        raise AssertionError("Test button interrupted a live alert")
    await expect([], [], [], [])
    await report("a", 2, 55)
    await expect(
        [0.8, "update.wav"], [0.15, "custom.wav"], [0.8, "fifth.wav"], [0.8, "koto.wav"]
    )
    assert "6弱" in notices["p2p_eew_warning"]["message"]
    await report("b", 1)
    await expect(*initial)
    await report("a", 3, cancel=True)
    await expect([], [], [], [])
    assert "取消" not in notices["p2p_eew_warning"]["title"]
    await report("b", 2, cancel=True)
    await expect(["stop"], [], ["stop"], ["stop"])
    assert "取消" in notices["p2p_eew_warning"]["title"]
    await hass.services.async_call(
        "automation", "trigger", {"entity_id": "automation.normal"}, blocking=True
    )
    await expect([0.25, "test.wav"], [], [], [])


async def main():
    print("Home Assistant", __version__)
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        (folder / "media").mkdir()
        (folder / "custom_components").symlink_to(ROOT / "custom_components")
        sys.path.insert(0, directory)
        hass = core.HomeAssistant(directory)
        loader.async_setup(hass)
        hass.config.skip_pip = True
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        blueprints = folder / "blueprints/automation/p2p_eew"
        blueprints.mkdir(parents=True)
        blueprint = blueprints / "eew_alarm.yaml"
        content = (COMPONENT / "blueprints/eew_alarm.yaml").read_bytes()
        blueprint.write_bytes(b"# Previously installed version\n" + content)
        config = {
            "homeassistant": {
                "time_zone": "Asia/Tokyo",
                "media_dirs": {"local": str(folder / "media")},
            },
            "http": {"server_host": "127.0.0.1", "server_port": port},
            "media_source": {},
            "automation": [automation(name, opts) for name, opts in PLAYERS.items()],
        }
        domains = {
            "automation",
            "media_player",
            "network",
            "websocket_api",
            "script",
            "zone",
            "person",
            "api",
            "button",
            "binary_sensor",
        }
        try:
            with patch.object(bootstrap, "DEFAULT_INTEGRATIONS", domains):
                assert await bootstrap.async_from_config_dict(config, hass)
            await hass.async_start()
            await hass.async_block_till_done()
            from custom_components.p2p_eew.client import P2PEEWClient

            with patch.object(P2PEEWClient, "async_run", new_callable=AsyncMock):
                entry = await hass.config_entries.flow.async_init(
                    "p2p_eew", context={"source": "user"}, data={}
                )
                await hass.async_block_till_done()
                assert entry["result"].state == ConfigEntryState.LOADED
                assert blueprint.read_bytes() == content
                await check_media(hass, port, folder)
                await check_automation(hass, entry["result"].runtime_data)
            print(
                "PASS: 8 media files, signed HTTP, legacy fallback, four speaker configurations, notifications and cancellation"
            )
        finally:
            await hass.async_stop(force=True)


if __name__ == "__main__":
    asyncio.run(main())
