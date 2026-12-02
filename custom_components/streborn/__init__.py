"""ST Reborn (STR): SoundTouch speakers running STR, in Home Assistant.

STR is an unofficial, community-built project. "SoundTouch" and "Bose" are
registered trademarks of Bose Corporation; STR is not affiliated with,
endorsed by, or authorized by Bose.
"""

from __future__ import annotations

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_WEBHOOK_ID, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import StrClient, StrError
from .const import CONF_PORT
from .coordinator import StrHousehold
from .keys import KeyLink, async_unlink_everywhere

PLATFORMS = [Platform.EVENT, Platform.MEDIA_PLAYER]

type StrConfigEntry = ConfigEntry[StrHousehold]


async def async_setup_entry(hass: HomeAssistant, entry: StrConfigEntry) -> bool:
    if CONF_WEBHOOK_ID not in entry.data:
        # Entries made before the remote keys (0.1.0) get their webhook here.
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_WEBHOOK_ID: webhook.async_generate_id()}
        )
    household = StrHousehold(hass, entry, entry.data[CONF_HOST], entry.data.get(CONF_PORT))
    link = KeyLink(hass, entry)
    household.keys = link
    # The webhook is listening before any speaker is pointed at it.
    link.register()
    try:
        await household.async_setup()
    except StrError as err:
        link.unregister()
        raise ConfigEntryNotReady(str(err)) from err
    entry.async_on_unload(link.unregister)
    entry.runtime_data = household
    entry.async_on_unload(entry.add_update_listener(_options_changed))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _options_changed(hass: HomeAssistant, entry: StrConfigEntry) -> None:
    # The remote entities carry the picked keys as their event types, so a
    # change sets the entry up again, and that start links the keys anew.
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: StrConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Take the integration's key bindings off every speaker it can reach."""
    session = async_get_clientsession(hass)
    seed = StrClient(session, entry.data[CONF_HOST], entry.data.get(CONF_PORT))
    clients: list[StrClient] = []
    peers = None
    try:
        await seed.probe()
        clients.append(seed)
        peers = await seed.get("/api/peers")
    except StrError:
        pass
    for peer in peers if isinstance(peers, list) else []:
        ip = peer.get("ip")
        if not ip or ip == seed.host:
            continue
        client = StrClient(session, ip)
        try:
            await client.probe()
        except StrError:
            continue
        clients.append(client)
    await async_unlink_everywhere(hass, entry, clients)
