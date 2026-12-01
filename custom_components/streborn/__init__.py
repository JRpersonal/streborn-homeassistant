"""ST Reborn (STR): SoundTouch speakers running STR, in Home Assistant.

STR is an unofficial, community-built project. "SoundTouch" and "Bose" are
registered trademarks of Bose Corporation; STR is not affiliated with,
endorsed by, or authorized by Bose.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .api import StrError
from .const import CONF_PORT
from .coordinator import StrHousehold

PLATFORMS = [Platform.MEDIA_PLAYER]

type StrConfigEntry = ConfigEntry[StrHousehold]


async def async_setup_entry(hass: HomeAssistant, entry: StrConfigEntry) -> bool:
    household = StrHousehold(hass, entry, entry.data[CONF_HOST], entry.data.get(CONF_PORT))
    try:
        await household.async_setup()
    except StrError as err:
        raise ConfigEntryNotReady(str(err)) from err
    entry.runtime_data = household
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: StrConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
