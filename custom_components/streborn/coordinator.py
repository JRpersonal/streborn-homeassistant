"""Polling per speaker, and the household that finds the speakers."""

from __future__ import annotations

from collections.abc import Callable
import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import StrClient, StrError
from .const import (
    DOMAIN,
    INPUTS_EVERY,
    PEER_REFRESH,
    PRESETS_EVERY,
    SCAN_ACTIVE,
    SCAN_STANDBY,
    ZONE_EVERY,
)

if TYPE_CHECKING:
    from .keys import KeyLink

_LOGGER = logging.getLogger(__name__)

# Sources a person can switch to on the speaker itself. Service slots carry an
# account ending in "UserName" and are no inputs, the same rule the STR apps use.
_INPUT_SOURCES = {"AUX", "LOCAL", "BLUETOOTH", "PRODUCT", "HDMI", "TV"}


def physical_inputs(settings: dict[str, Any] | None) -> list[dict[str, str]]:
    """The line inputs a speaker reports, as {"label", "source", "account"}."""
    out: list[dict[str, str]] = []
    for src in (settings or {}).get("sources") or []:
        source = (src.get("source") or "").upper()
        account = src.get("sourceAccount") or ""
        if source not in _INPUT_SOURCES or account.endswith("UserName"):
            continue
        if source == "BLUETOOTH":
            label = "Bluetooth"
        elif source == "PRODUCT":
            label = account or "TV"
        else:
            label = src.get("displayName") or account or source
        out.append({"label": label, "source": source, "account": account})
    return out


class StrSpeaker(DataUpdateCoordinator[dict[str, Any]]):
    """One STR speaker: its client, what it is, and its polled state."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        device_id: str,
        name: str,
        host: str,
        port: int | None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {name}",
            update_interval=SCAN_ACTIVE,
        )
        self.client = StrClient(async_get_clientsession(hass), host, port)
        self.device_id = device_id
        self.speaker_name = name
        self.model: str | None = None
        self.version: str | None = None
        self.presets: list[dict[str, Any]] = []
        self.inputs: list[dict[str, str]] = []
        self.zone: dict[str, Any] = {}
        # Set by a join or unjoin: read the zone on the next poll the speaker
        # is awake for, instead of waiting for the regular zone tick.
        self.zone_due = False
        self._tick = 0
        self._probed = False
        # Set by the media player once Home Assistant gave it an id; groups
        # are reported as entity ids.
        self.entity_id: str | None = None

    @property
    def host(self) -> str:
        return self.client.host

    def art_url(self, art: str | None) -> str | None:
        """A cover address Home Assistant can fetch.

        STR hands the speaker its station logos through the agent on the
        speaker's loopback, so now-playing can name http://127.0.0.1:8888/...
        That only works on the speaker itself; from outside it is the agent's
        own address. A preset may list several candidates split by "|".
        """
        if not art:
            return None
        art = art.split("|", 1)[0].strip()
        parsed = urlparse(art)
        if parsed.hostname in ("127.0.0.1", "localhost"):
            rest = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            return self.client.base_url + rest
        if parsed.scheme not in ("http", "https"):
            return None
        return art

    async def _ensure_probed(self) -> None:
        if self._probed:
            return
        info = await self.client.probe()
        self._probed = True
        self.model = info.get("model")
        self.version = info.get("version")
        self.speaker_name = info.get("friendlyName") or self.speaker_name

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            return await self._read()
        except StrError as first:
            # The speaker may have moved port or address. Probe once, then give up
            # for this round; the next round tries again.
            self._probed = False
            try:
                return await self._read()
            except StrError as err:
                # Unreachable: a speaker in deep standby drops off the network,
                # one on a switched-off plug is gone. Ask once a minute.
                self.update_interval = SCAN_STANDBY
                raise UpdateFailed(str(err)) from first

    async def _read(self) -> dict[str, Any]:
        await self._ensure_probed()
        old = self.data or {}
        np = await self.client.get("/api/nowplaying")
        if not isinstance(np, dict):
            raise StrError("now-playing answer is not JSON")
        standby = np.get("source") == "STANDBY"
        # Back off in standby (see const.py); the first read after a wake comes
        # at most a minute late, and every read after it at the active rate.
        self.update_interval = SCAN_STANDBY if standby else SCAN_ACTIVE

        data: dict[str, Any] = {"np": np, "volume": old.get("volume")}
        if not standby and np.get("station") and not np.get("durationSec") and not np.get("artist"):
            # A station names itself, not the song; the agent reads the song
            # from the stream it proxies ("Artist - Title"), without asking
            # the speaker anything.
            try:
                live = await self.client.get("/api/stream/title")
            except StrError:
                live = None
            if isinstance(live, dict) and live.get("title"):
                data["live"] = live["title"]
        if not standby or data["volume"] is None:
            data["volume"] = await self.client.get("/api/box/volume")
        tick = self._tick
        self._tick += 1
        if standby:
            # A speaker in standby plays in no group. A member that left one
            # goes to standby at once, and the zone is not read in standby, so
            # without this it would keep listing its old group.
            self.zone = {}
        elif self.zone_due or tick % ZONE_EVERY == 0 or self.zone.get("members"):
            try:
                self.zone = await self.client.get("/api/box/zone") or {}
                self.zone_due = False
            except StrError as err:
                _LOGGER.debug("%s: zone read failed: %s", self.speaker_name, err)
        if not self.presets or tick % PRESETS_EVERY == 0:
            await self.refresh_presets()
        if not standby and (not self.inputs or tick % INPUTS_EVERY == 0):
            try:
                self.inputs = physical_inputs(await self.client.get("/api/box/settings"))
            except StrError as err:
                _LOGGER.debug("%s: settings read failed: %s", self.speaker_name, err)
        return data

    async def refresh_presets(self) -> None:
        try:
            presets = await self.client.get("/api/presets")
        except StrError as err:
            _LOGGER.debug("%s: presets read failed: %s", self.speaker_name, err)
            return
        if isinstance(presets, list):
            self.presets = sorted(
                (p for p in presets if isinstance(p, dict) and p.get("slot")),
                key=lambda p: int(p["slot"]),
            )

    async def act(self, coro) -> Any:
        """Run a command, then read back soon so the card follows."""
        try:
            return await coro
        finally:
            self.update_interval = SCAN_ACTIVE
            await self.async_request_refresh()


class StrHousehold:
    """Every STR speaker reachable from the one the user entered.

    STR speakers know each other (GET /api/peers), so one address is enough to
    find the household, and a speaker added later turns up on the next refresh.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, host: str, port: int | None) -> None:
        self.hass = hass
        self.entry = entry
        self.seed_host = host
        self.seed_port = port
        self.speakers: dict[str, StrSpeaker] = {}
        self._listeners: list[Callable[[list[StrSpeaker]], None]] = []
        # The remote key bindings (keys.py), set before async_setup.
        self.keys: KeyLink | None = None

    async def async_setup(self) -> None:
        seed = StrClient(async_get_clientsession(self.hass), self.seed_host, self.seed_port)
        info = await seed.probe()
        device_id = info.get("deviceID") or self.seed_host
        self._add(device_id, info.get("friendlyName") or self.seed_host, seed.host, seed.port)
        await self.async_refresh_peers()
        self.entry.async_on_unload(
            async_track_time_interval(self.hass, self._periodic_peers, PEER_REFRESH)
        )
        # Once at every start, also with no keys picked: that pass removes
        # bindings of keys taken out of the options.
        self.entry.async_create_background_task(
            self.hass, self.async_link_keys(), f"{DOMAIN} link remote keys"
        )

    async def async_link_keys(self, speakers: list[StrSpeaker] | None = None) -> None:
        if self.keys is None:
            return
        for spk in speakers if speakers is not None else list(self.speakers.values()):
            await self.keys.async_link(spk.client, spk.device_id, spk.speaker_name)

    @callback
    def async_add_listener(self, cb: Callable[[list[StrSpeaker]], None]) -> None:
        self._listeners.append(cb)

    def speaker_by_ip(self, ip: str) -> StrSpeaker | None:
        for spk in self.speakers.values():
            if spk.host == ip:
                return spk
        return None

    def speaker_by_device_id(self, device_id: str) -> StrSpeaker | None:
        want = (device_id or "").upper()
        if not want:
            return None
        for spk in self.speakers.values():
            if (spk.device_id or "").upper() == want:
                return spk
        return None

    async def _periodic_peers(self, _now) -> None:
        await self.async_refresh_peers()
        # Again every ten minutes while keys are picked: a speaker that was
        # off is linked once it is back, a key given another job in the
        # ST Reborn app shows up as not linked, and a new address of Home
        # Assistant reaches the speakers.
        if self.keys is not None and self.keys.keys:
            await self.async_link_keys()

    async def async_refresh_peers(self) -> None:
        peers = None
        for spk in list(self.speakers.values()):
            if spk.data is None and spk.last_update_success is False:
                continue
            try:
                peers = await spk.client.get("/api/peers")
                break
            except StrError as err:
                _LOGGER.debug("peer list from %s failed: %s", spk.speaker_name, err)
        if not isinstance(peers, list):
            return
        new: list[StrSpeaker] = []
        for peer in peers:
            device_id = peer.get("deviceID")
            ip = peer.get("ip")
            if not device_id or not ip:
                continue
            port = urlparse(peer.get("url") or "").port
            known = self.speakers.get(device_id)
            if known:
                if known.host != ip:
                    _LOGGER.info("%s moved to %s", known.speaker_name, ip)
                    known.client.host, known.client.port = ip, port
                continue
            spk = self._add(device_id, peer.get("name") or ip, ip, port)
            if spk:
                new.append(spk)
        if new:
            for cb in self._listeners:
                cb(new)
            if self.keys is not None and self.keys.keys:
                await self.async_link_keys(new)

    def _add(self, device_id: str, name: str, host: str, port: int | None) -> StrSpeaker | None:
        if device_id in self.speakers:
            return None
        spk = StrSpeaker(self.hass, self.entry, device_id, name, host, port)
        self.speakers[device_id] = spk
        return spk
