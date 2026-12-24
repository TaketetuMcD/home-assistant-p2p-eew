"""Browse and play the packaged P2P EEW sounds without copying media files."""

from pathlib import Path

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
    async_resolve_media,
)
from homeassistant.core import HomeAssistant

from .const import DOMAIN

SOUND_DIR = Path(__file__).parent / "sounds"
SOUND_URL = "/api/p2p_eew/sounds"
SOUNDS = {
    "warning.wav": "閃光 · 初回警報",
    "update.wav": "上昇 · 震度上昇",
    "beacon.wav": "ビーコン · 電子パルス",
    "koto.wav": "琴波 · 弦の響き",
    "glass.wav": "水晶 · ガラスの響き",
    "westminster.wav": "ウェストミンスターの鐘 · 学校のチャイム",
    "fifth.wav": "ベートーヴェン「運命」 · 冒頭",
    "test.wav": "テスト · やわらかな三音",
}


async def async_get_media_source(hass: HomeAssistant) -> MediaSource:
    """Register the authenticated view once, when HA loads this media source."""
    hass.http.register_view(SoundView)
    return SoundSource(DOMAIN)


class SoundView(HomeAssistantView):
    """Serve only known bundled files, using HA's normal media authentication."""

    url = SOUND_URL + "/{filename}"
    name = "api:p2p_eew:sounds"

    async def get(self, request: web.Request, filename: str) -> web.FileResponse:
        if filename not in SOUNDS:
            raise web.HTTPNotFound
        return web.FileResponse(
            SOUND_DIR / filename,
            headers={"Content-Type": "audio/wav"},
        )

    head = get


class SoundSource(MediaSource):
    """A flat catalog accessible from the Home Assistant media browser."""

    name = "P2P EEW"

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        filename = item.identifier
        if filename in ("auto_warning", "auto_update"):
            # Older automations could omit alarm_file and rely on its old default.
            local = item.hass.config.media_dirs.get("local")
            if local and await item.hass.async_add_executor_job(
                (Path(local) / "eew_warning.wav").is_file
            ):
                return await async_resolve_media(
                    item.hass,
                    "media-source://media_source/local/eew_warning.wav",
                    item.target_media_player,
                )
            filename = "warning.wav" if filename == "auto_warning" else "update.wav"

        if filename not in SOUNDS:
            raise Unresolvable("Unknown P2P EEW sound")
        return PlayMedia(
            f"{SOUND_URL}/{filename}", "audio/wav", path=SOUND_DIR / filename
        )

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        if item.identifier:
            if item.identifier not in SOUNDS:
                raise BrowseError("Unknown P2P EEW sound")
            return _track(item.identifier)
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=None,
            title=self.name,
            media_class=MediaClass.DIRECTORY,
            media_content_type="audio",
            can_play=False,
            can_expand=True,
            children_media_class=MediaClass.MUSIC,
            children=[_track(filename) for filename in SOUNDS],
        )


def _track(filename: str) -> BrowseMediaSource:
    return BrowseMediaSource(
        domain=DOMAIN,
        identifier=filename,
        title=SOUNDS[filename],
        media_class=MediaClass.MUSIC,
        media_content_type="audio/wav",
        can_play=True,
        can_expand=False,
    )
