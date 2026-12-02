"""Each speaker's remote as an event entity: one event per key press.

Created only when keys were picked in the options. The event types are the
picked keys; a press of one of them on the speaker's remote fires the event,
which an automation can trigger on. Keys that could not be linked on this
speaker, and why, are in the not_linked attribute (see keys.py).
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import StrConfigEntry
from .const import DOMAIN
from .coordinator import StrSpeaker
from .keys import KeyLink, signal_key, signal_linked


async def async_setup_entry(
    hass: HomeAssistant, entry: StrConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    household = entry.runtime_data
    link = household.keys
    if link is None or not link.keys:
        # No keys picked (any more): the remotes go, rather than staying
        # behind as unavailable entities.
        registry = er.async_get(hass)
        for ent in er.async_entries_for_config_entry(registry, entry.entry_id):
            if ent.domain == "event":
                registry.async_remove(ent.entity_id)
        return

    @callback
    def add(speakers: list[StrSpeaker]) -> None:
        async_add_entities([StrRemoteKeys(link, spk) for spk in speakers])

    household.async_add_listener(add)
    add(list(household.speakers.values()))


class StrRemoteKeys(EventEntity):
    """The remote of one speaker."""

    _attr_has_entity_name = True
    _attr_translation_key = "remote"
    _attr_should_poll = False

    def __init__(self, link: KeyLink, speaker: StrSpeaker) -> None:
        self._link = link
        self._device_id = speaker.device_id
        self._attr_unique_id = f"{speaker.device_id}_remote"
        self._attr_event_types = list(link.keys)
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, speaker.device_id)})

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, signal_key(self._device_id), self._pressed)
        )
        self.async_on_remove(
            async_dispatcher_connect(self.hass, signal_linked(self._device_id), self.async_write_ha_state)
        )

    @callback
    def _pressed(self, key: str) -> None:
        if key not in self._attr_event_types:
            return
        self._trigger_event(key)
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "linked": self._link.linked.get(self._device_id, []),
            "not_linked": self._link.not_linked.get(self._device_id, {}),
        }
