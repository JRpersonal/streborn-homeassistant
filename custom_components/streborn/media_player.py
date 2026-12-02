"""A media player for every STR speaker in the household."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote, unquote

import aiohttp
import voluptuous as vol

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    ATTR_MEDIA_ANNOUNCE,
    ATTR_MEDIA_EXTRA,
    BrowseError,
    BrowseMedia,
    MediaClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    async_process_play_media_url,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import StrConfigEntry
from .api import StrError
from .const import (
    ATTR_PRESET_SLOT,
    ATTR_STATION,
    DOMAIN,
    RADIO_BROWSER_API,
    SERVICE_ADD_FAVOURITE,
    SERVICE_PLAY_URL,
    SERVICE_SAVE_PRESET,
)
from .coordinator import StrHousehold, StrSpeaker

_LOGGER = logging.getLogger(__name__)

FEATURES = (
    MediaPlayerEntityFeature.TURN_ON
    | MediaPlayerEntityFeature.TURN_OFF
    | MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.SELECT_SOURCE
    | MediaPlayerEntityFeature.GROUPING
    | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
)

_STATES = {
    "PLAY_STATE": MediaPlayerState.PLAYING,
    "PAUSE_STATE": MediaPlayerState.PAUSED,
    "STOP_STATE": MediaPlayerState.IDLE,
    "BUFFERING_STATE": MediaPlayerState.BUFFERING,
    "INVALID_PLAY_STATUS": MediaPlayerState.IDLE,
}

# STR passes a station's codec on so the speaker picks the right decoder; an
# HE-AAC stream started without it can play silence.
_CODECS = {"MP3": "MP3", "AAC": "AAC", "AAC+": "AAC+", "HE-AAC": "AAC+"}

ROOT = "root"
PRESETS = "presets"
FAVOURITES = "favourites"


async def async_setup_entry(
    hass: HomeAssistant, entry: StrConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    household = entry.runtime_data

    @callback
    def add(speakers: list[StrSpeaker]) -> None:
        async_add_entities([StrMediaPlayer(household, spk) for spk in speakers])
        for spk in speakers:
            entry.async_create_background_task(
                hass, spk.async_refresh(), f"{DOMAIN} first read {spk.speaker_name}"
            )

    household.async_add_listener(add)
    add(list(household.speakers.values()))

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_SAVE_PRESET,
        {vol.Required("slot"): vol.All(vol.Coerce(int), vol.Range(min=1, max=12))},
        "async_save_preset",
    )
    platform.async_register_entity_service(
        SERVICE_ADD_FAVOURITE,
        {vol.Required("name"): cv.string, vol.Required("url"): cv.url},
        "async_add_favourite",
    )
    platform.async_register_entity_service(
        SERVICE_PLAY_URL,
        {
            vol.Required("url"): cv.url,
            vol.Optional("title"): cv.string,
            vol.Optional("codec"): vol.In(sorted(set(_CODECS.values()))),
        },
        "async_play_url",
    )


class StrMediaPlayer(CoordinatorEntity[StrSpeaker], MediaPlayerEntity):
    """One speaker."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = FEATURES
    _attr_volume_step = 0.02
    _attr_media_image_remotely_accessible = False

    def __init__(self, household: StrHousehold, speaker: StrSpeaker) -> None:
        super().__init__(speaker)
        self._household = household
        self._attr_unique_id = speaker.device_id
        self._favourites: dict[str, dict[str, Any]] = {}
        self._position_at = None

    # ---- what the speaker is ------------------------------------------------

    @property
    def device_info(self) -> DeviceInfo:
        spk = self.coordinator
        return DeviceInfo(
            identifiers={(DOMAIN, spk.device_id)},
            name=spk.speaker_name,
            manufacturer="Bose",
            model=spk.model,
            sw_version=f"STR {spk.version}" if spk.version else None,
            configuration_url=spk.client.base_url + "/",
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.coordinator.entity_id = self.entity_id

    @property
    def _np(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("np") or {}

    @property
    def _preset(self) -> dict[str, Any] | None:
        slot = self._np.get("presetSlot")
        if not slot:
            return None
        for p in self.coordinator.presets:
            if str(p.get("slot")) == str(slot):
                return p
        return None

    # ---- state --------------------------------------------------------------

    @property
    def state(self) -> MediaPlayerState | None:
        np = self._np
        if not np:
            return None
        if np.get("source") == "STANDBY":
            return MediaPlayerState.OFF
        return _STATES.get(np.get("playStatus") or "", MediaPlayerState.ON)

    @property
    def volume_level(self) -> float | None:
        vol_ = (self.coordinator.data or {}).get("volume") or {}
        value = vol_.get("value")
        return None if value is None else max(0, min(100, int(value))) / 100

    @property
    def is_volume_muted(self) -> bool | None:
        vol_ = (self.coordinator.data or {}).get("volume") or {}
        if "muted" in vol_:
            return bool(vol_["muted"])
        return self._np.get("muted")

    @property
    def media_content_type(self) -> MediaType | None:
        np = self._np
        if not np or np.get("source") == "STANDBY":
            return None
        if np.get("durationSec"):
            return MediaType.MUSIC
        return MediaType.CHANNEL if np.get("station") else MediaType.MUSIC

    @property
    def _live(self) -> tuple[str | None, str | None]:
        """The radio song as (artist, title), from "Artist - Title"."""
        live = (self.coordinator.data or {}).get("live")
        if not live:
            return None, None
        artist, sep, title = live.partition(" - ")
        return (artist.strip(), title.strip()) if sep else (None, live.strip())

    @property
    def media_title(self) -> str | None:
        np = self._np
        return self._live[1] or np.get("title") or np.get("itemName") or np.get("station")

    @property
    def media_artist(self) -> str | None:
        return self._np.get("artist") or self._live[0]

    @property
    def media_album_name(self) -> str | None:
        return self._np.get("album")

    @property
    def media_channel(self) -> str | None:
        return self._np.get("station")

    @property
    def media_duration(self) -> int | None:
        return self._np.get("durationSec") or None

    @property
    def media_position(self) -> int | None:
        if not self._np.get("durationSec"):
            return None
        return self._np.get("positionSec")

    @property
    def media_position_updated_at(self):
        return self._position_at if self.media_position is not None else None

    @property
    def media_image_url(self) -> str | None:
        art = self.coordinator.art_url(self._np.get("art"))
        if art:
            return art
        preset = self._preset
        return self.coordinator.art_url(preset.get("art")) if preset else None

    @property
    def source_list(self) -> list[str]:
        names = [self._preset_label(p) for p in self.coordinator.presets]
        return names + [i["label"] for i in self.coordinator.inputs]

    @property
    def source(self) -> str | None:
        preset = self._preset
        if preset:
            return self._preset_label(preset)
        src = self._np.get("source")
        for inp in self.coordinator.inputs:
            if inp["source"] == src:
                return inp["label"]
        return None

    @property
    def group_members(self) -> list[str] | None:
        zone = self.coordinator.zone or {}
        members = zone.get("members") or []
        if not members:
            return None
        ips: list[str] = []
        # A member's zone names the master by its address (senderIP). The
        # master's own zone has no senderIP, only its device ID, so the master
        # is found by that and still comes first in the list.
        master_ip = zone.get("senderIP")
        if not master_ip:
            master = self._household.speaker_by_device_id(zone.get("master", ""))
            if master:
                master_ip = master.host
        if master_ip:
            ips.append(master_ip)
        for m in members:
            ip = m.get("ip")
            if ip and ip not in ips:
                ips.append(ip)
        out: list[str] = []
        for ip in ips:
            spk = self._household.speaker_by_ip(ip)
            entity_id = spk.entity_id if spk else None
            if entity_id:
                out.append(entity_id)
        return out or None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        np = self._np
        attrs: dict[str, Any] = {}
        if np.get("presetSlot"):
            attrs[ATTR_PRESET_SLOT] = int(np["presetSlot"])
        if np.get("station"):
            attrs[ATTR_STATION] = np["station"]
        return attrs

    @callback
    def _handle_coordinator_update(self) -> None:
        self._position_at = dt_util.utcnow()
        super()._handle_coordinator_update()

    @staticmethod
    def _preset_label(p: dict[str, Any]) -> str:
        return f"{p.get('slot')}: {p.get('name') or 'Preset'}"

    # ---- commands -----------------------------------------------------------

    async def _do(self, method: str, path: str, body: Any = None, timeout: float = 15) -> Any:
        client = self.coordinator.client
        call = {
            "GET": lambda: client.get(path, timeout=timeout),
            "POST": lambda: client.post(path, body, timeout=timeout),
            "PUT": lambda: client.put(path, body, timeout=timeout),
            "DELETE": lambda: client.delete(path, timeout=timeout),
        }[method]
        try:
            return await self.coordinator.act(call())
        except StrError as err:
            raise HomeAssistantError(f"{self.coordinator.speaker_name}: {err}") from err

    async def async_turn_on(self) -> None:
        await self._do("POST", "/api/box/power", {"on": True}, timeout=40)

    async def async_turn_off(self) -> None:
        await self._do("POST", "/api/box/power", {"on": False})

    async def async_set_volume_level(self, volume: float) -> None:
        await self._do("PUT", "/api/box/volume", {"value": round(volume * 100)})

    async def async_mute_volume(self, mute: bool) -> None:
        await self._do("POST", "/api/box/mute", {"muted": mute})

    async def async_media_play(self) -> None:
        await self._do("POST", "/api/resume")

    async def async_media_pause(self) -> None:
        await self._do("POST", "/api/pause")

    async def async_media_stop(self) -> None:
        await self._do("POST", "/api/stop")

    async def async_media_next_track(self) -> None:
        await self._do("POST", "/api/next")

    async def async_media_previous_track(self) -> None:
        await self._do("POST", "/api/prev")

    async def async_select_source(self, source: str) -> None:
        for p in self.coordinator.presets:
            if self._preset_label(p) == source:
                await self._do("POST", f"/api/play/{p['slot']}", timeout=40)
                return
        for inp in self.coordinator.inputs:
            if inp["label"] == source:
                body = {"source": inp["source"]}
                if inp["account"]:
                    body["sourceAccount"] = inp["account"]
                await self._do("PUT", "/api/box/source", body)
                return
        raise HomeAssistantError(f"unknown source: {source}")

    # ---- groups -------------------------------------------------------------

    def _member(self, entity_id: str) -> StrSpeaker:
        for spk in self._household.speakers.values():
            if spk.entity_id == entity_id:
                return spk
        raise HomeAssistantError(f"{entity_id} is not an ST Reborn speaker")

    async def async_join_players(self, group_members: list[str]) -> None:
        """Make this speaker the master and the others its members.

        STR's group call replaces the whole group, so members already in it
        are sent again along with the new ones.
        """
        me = self.coordinator
        slaves: dict[str, StrSpeaker] = {}
        for entity_id in (self.group_members or []) + list(group_members):
            if entity_id == self.entity_id:
                continue
            spk = self._member(entity_id)
            slaves[spk.device_id] = spk
        if not slaves:
            return
        body = {
            "master": {"deviceID": me.device_id, "ip": me.host},
            "slaves": [{"deviceID": s.device_id, "ip": s.host} for s in slaves.values()],
        }
        await self._do("POST", "/api/box/zone", body, timeout=60)
        me.zone_due = True
        await me.async_request_refresh()
        for spk in slaves.values():
            spk.zone_due = True
            await spk.async_request_refresh()

    async def async_unjoin_player(self) -> None:
        me = self.coordinator
        zone = me.zone or {}
        master_ip = zone.get("senderIP") or me.host
        if master_ip == me.host:
            members = [
                self._household.speaker_by_ip(m.get("ip", ""))
                for m in zone.get("members") or []
            ]
            await self._do("DELETE", "/api/box/zone", timeout=60)
            for spk in [me, *[m for m in members if m]]:
                spk.zone_due = True
                await spk.async_request_refresh()
            return
        master = self._household.speaker_by_ip(master_ip)
        if master is None:
            raise HomeAssistantError("the group's main speaker is not an ST Reborn speaker")
        rest = [
            m for m in zone.get("members") or []
            if m.get("ip") and m.get("ip") not in (me.host, master_ip)
        ]
        try:
            if rest:
                body = {
                    "master": {"deviceID": master.device_id, "ip": master.host},
                    "slaves": [{"deviceID": m.get("deviceID", ""), "ip": m["ip"]} for m in rest],
                }
                await master.client.post("/api/box/zone", body, timeout=60)
            else:
                await master.client.delete("/api/box/zone", timeout=60)
        except StrError as err:
            raise HomeAssistantError(str(err)) from err
        for spk in (master, me):
            spk.zone_due = True
            await spk.async_request_refresh()

    # ---- playing things -----------------------------------------------------

    async def _radio_browser_station(self, uuid: str) -> dict[str, Any]:
        """Name, logo and codec of a Radio Browser station, for the speaker's display."""
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                RADIO_BROWSER_API + quote(uuid), timeout=aiohttp.ClientTimeout(total=6)
            ) as resp:
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            _LOGGER.debug("radio-browser lookup %s failed: %s", uuid, err)
            return {}
        return data[0] if isinstance(data, list) and data else {}

    async def async_play_media(self, media_type: MediaType | str, media_id: str, **kwargs: Any) -> None:
        extra = kwargs.get(ATTR_MEDIA_EXTRA) or {}
        announce = bool(kwargs.get(ATTR_MEDIA_ANNOUNCE))

        if media_id.startswith("preset:") and not announce:
            await self._do("POST", f"/api/play/{int(media_id[7:])}", timeout=40)
            return

        body: dict[str, Any] = {}
        if extra.get("title"):
            body["title"] = extra["title"]
        if media_id.startswith("fav:"):
            fav = await self._favourite(unquote(media_id[4:]))
            media_id = fav.get("url_resolved") or fav.get("url") or ""
            body["title"] = fav.get("name") or body.get("title")
            if fav.get("favicon"):
                body["icon"] = fav["favicon"]
            if _CODECS.get((fav.get("codec") or "").upper()):
                body["codec"] = _CODECS[fav["codec"].upper()]
            if fav.get("mime"):
                body["mime"] = fav["mime"]
        elif media_source.is_media_source_id(media_id):
            if media_id.startswith("media-source://radio_browser/"):
                station = await self._radio_browser_station(media_id.rsplit("/", 1)[-1])
                if station.get("name"):
                    body["title"] = station["name"]
                if station.get("favicon"):
                    body["icon"] = station["favicon"]
                codec = _CODECS.get((station.get("codec") or "").upper())
                if codec:
                    body["codec"] = codec
                item = await media_source.async_resolve_media(self.hass, media_id, self.entity_id)
            else:
                # A file (local media, a TTS clip): the speaker fetches it itself.
                item = await media_source.async_resolve_media(self.hass, media_id, self.entity_id)
                if item.mime_type and not announce:
                    body["mime"] = item.mime_type
            media_id = item.url

        if not media_id:
            raise HomeAssistantError("nothing to play")
        url = async_process_play_media_url(self.hass, media_id)
        if announce:
            await self._do("POST", "/api/announce", {"url": url}, timeout=120)
            return
        body["url"] = url
        await self._do("POST", "/api/play", body, timeout=40)

    async def _favourite(self, key: str) -> dict[str, Any]:
        if key not in self._favourites:
            await self._load_favourites()
        fav = self._favourites.get(key)
        if not fav:
            raise HomeAssistantError("that favourite is gone")
        return fav

    async def _load_favourites(self) -> None:
        try:
            favs = await self.coordinator.client.get("/api/favorites")
        except StrError as err:
            raise HomeAssistantError(str(err)) from err
        self._favourites = {}
        for fav in favs if isinstance(favs, list) else []:
            if not (fav.get("url") or fav.get("url_resolved")):
                continue  # Pandora: played through its own account, not a stream
            key = fav.get("stationuuid") or f"{fav.get('name')}|{fav.get('url')}"
            self._favourites[key] = fav

    async def async_browse_media(
        self, media_content_type: MediaType | str | None = None, media_content_id: str | None = None
    ) -> BrowseMedia:
        if media_content_id and media_source.is_media_source_id(media_content_id):
            return await media_source.async_browse_media(
                self.hass, media_content_id, content_filter=_audio_only
            )
        if media_content_id in (None, ROOT):
            children = [
                _folder(PRESETS, "Presets"),
                _folder(FAVOURITES, "Favourites"),
            ]
            try:
                children.append(
                    await media_source.async_browse_media(self.hass, None, content_filter=_audio_only)
                )
            except BrowseError:
                pass
            root = _folder(ROOT, "ST Reborn")
            root.children = children
            return root
        if media_content_id == PRESETS:
            await self.coordinator.refresh_presets()
            node = _folder(PRESETS, "Presets")
            node.children = [
                BrowseMedia(
                    media_class=MediaClass.CHANNEL if p.get("type") == "radio" else MediaClass.PLAYLIST,
                    media_content_id=f"preset:{p['slot']}",
                    media_content_type=MediaType.CHANNEL,
                    title=self._preset_label(p),
                    can_play=True,
                    can_expand=False,
                    thumbnail=self.coordinator.art_url(p.get("art")),
                )
                for p in self.coordinator.presets
            ]
            return node
        if media_content_id == FAVOURITES:
            await self._load_favourites()
            node = _folder(FAVOURITES, "Favourites")
            node.children = [
                BrowseMedia(
                    media_class=MediaClass.CHANNEL,
                    media_content_id="fav:" + quote(key, safe=""),
                    media_content_type=MediaType.CHANNEL,
                    title=fav.get("name") or key,
                    can_play=True,
                    can_expand=False,
                    thumbnail=self.coordinator.art_url(fav.get("favicon")),
                )
                for key, fav in self._favourites.items()
            ]
            return node
        raise BrowseError(f"unknown folder {media_content_id}")

    # ---- services -----------------------------------------------------------

    async def async_save_preset(self, slot: int) -> None:
        await self._do("POST", "/api/box/save-playing", {"slot": slot})
        await self.coordinator.refresh_presets()

    async def async_add_favourite(self, name: str, url: str) -> None:
        await self._do("POST", "/api/favorites", {"name": name, "url": url})

    async def async_play_url(self, url: str, title: str | None = None, codec: str | None = None) -> None:
        body: dict[str, Any] = {"url": url}
        if title:
            body["title"] = title
        if codec:
            body["codec"] = codec
        await self._do("POST", "/api/play", body, timeout=40)


def _audio_only(item: BrowseMedia) -> bool:
    return item.media_content_type.startswith("audio/")


def _folder(content_id: str, title: str) -> BrowseMedia:
    return BrowseMedia(
        media_class=MediaClass.DIRECTORY,
        media_content_id=content_id,
        media_content_type="streborn",
        title=title,
        can_play=False,
        can_expand=True,
        children=[],
        children_media_class=MediaClass.CHANNEL,
    )
