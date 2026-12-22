"""Set up ST Reborn from one speaker's address, or from discovery."""

from __future__ import annotations

from typing import Any

import asyncio
import re

import voluptuous as vol

from homeassistant.components import webhook
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_WEBHOOK_ID
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .api import NoAgentError, StrClient, StrError
from .const import CONF_KEYS, CONF_PORT, CONF_TAKEOVER, DOMAIN, KEYS, STR_URL, TAKEOVER_KEYS

# The service only an STR agent announces. A speaker found through it runs STR,
# whatever a probe right then says.
STR_SERVICE = "_streborn._tcp.local."

# A discovered speaker that does not answer like STR is asked once more after
# this pause before it is offered as one without STR: one lost answer, or an
# agent busy for a moment, must not turn an STR speaker into a stock one.
PROBE_RETRY_DELAY = 2.0


class StrConfigFlow(ConfigFlow, domain=DOMAIN):
    """One entry covers the whole household: the speakers find each other."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return StrOptionsFlow()

    def __init__(self) -> None:
        self._host: str | None = None
        self._port: int | None = None
        self._name: str | None = None

    async def _probe(self, host: str) -> dict[str, Any]:
        client = StrClient(async_get_clientsession(self.hass), host)
        info = await client.probe()
        self._host, self._port = host, client.port
        self._name = info.get("friendlyName") or host
        return info

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await self._probe(user_input[CONF_HOST].strip())
            except StrError:
                errors["base"] = "cannot_connect"
            else:
                return self._create()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_HOST): str}),
            errors=errors,
            description_placeholders={"url": STR_URL},
        )

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> ConfigFlowResult:
        # Any SoundTouch speaker announces _soundtouch._tcp; only one that runs
        # STR answers the agent's version call. A speaker without STR is not
        # dropped silently: whoever installs this integration wants STR on
        # their speakers, so it is offered with the steps to install STR first.
        host = str(discovery_info.ip_address)
        # A speaker the set-up household already has is done with, whatever it
        # answers right now: never probe it, never offer it again (#9).
        if self._hub_knows(discovery_info, host):
            return self.async_abort(reason="already_configured")
        try:
            await self._probe(host)
        except StrError as first:
            if discovery_info.type == STR_SERVICE:
                # Only the agent announces this service: STR runs there and
                # just did not answer. Discovery offers it again later.
                return self.async_abort(reason="cannot_connect")
            await asyncio.sleep(PROBE_RETRY_DELAY)
            try:
                await self._probe(host)
            except NoAgentError:
                if not isinstance(first, NoAgentError):
                    return self.async_abort(reason="cannot_connect")
                return await self._needs_str(discovery_info, host)
            except StrError:
                # Nothing answered at all, so nothing is known about the
                # speaker: asleep, off the network, or a lost packet.
                return self.async_abort(reason="cannot_connect")
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_confirm()

    @callback
    def _hub_knows(self, discovery_info: ZeroconfServiceInfo, host: str) -> bool:
        """Whether the configured household already has this speaker.

        Matched by address (the hub's own speaker and every speaker it found
        through the peer list) and by the ids the announcement carries: STR's
        deviceID and boxDeviceID, or the MAC a stock SoundTouch record names.
        """
        props = discovery_info.properties or {}
        ids = {
            _norm_id(props.get(key))
            for key in ("deviceID", "boxDeviceID", "MAC", "mac")
        } - {""}
        for entry in self._async_current_entries(include_ignore=False):
            if entry.unique_id != DOMAIN:
                continue
            if entry.data.get(CONF_HOST) == host:
                return True
            household = getattr(entry, "runtime_data", None)
            for device_id, speaker in getattr(household, "speakers", {}).items():
                if speaker.host == host or _norm_id(device_id) in ids:
                    return True
        return False

    async def _needs_str(self, discovery_info: ZeroconfServiceInfo, host: str) -> ConfigFlowResult:
        # Its own unique id per speaker, so the card can be ignored speaker by
        # speaker and never blocks the discovery of a speaker that runs STR.
        props = discovery_info.properties or {}
        mac = str(props.get("MAC") or props.get("mac") or "").lower()
        await self.async_set_unique_id(f"needs_str_{mac or host}")
        self._abort_if_unique_id_configured()
        name = discovery_info.name.split("._", 1)[0] if discovery_info.name else host
        self._name = name
        self.context["title_placeholders"] = {"name": name}
        return await self.async_step_needs_str()

    async def async_step_needs_str(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_abort(reason="not_str")
        return self.async_show_form(
            step_id="needs_str",
            description_placeholders={"name": self._name or "", "url": STR_URL},
        )

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self._create()
        self._set_confirm_only()
        return self.async_show_form(
            step_id="confirm", description_placeholders={"name": self._name or ""}
        )

    def _create(self) -> ConfigFlowResult:
        return self.async_create_entry(
            title="ST Reborn",
            data={
                CONF_HOST: self._host,
                CONF_PORT: self._port,
                CONF_WEBHOOK_ID: webhook.async_generate_id(),
            },
        )


def _norm_id(value: Any) -> str:
    """A device id or MAC without separators, upper case: 'aa:bb:..' is 'AABB..'."""
    return re.sub(r"[\s:.-]", "", str(value or "")).upper()


class StrOptionsFlow(OptionsFlow):
    """Which keys of the speakers' remotes reach Home Assistant."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            takeover = [k for k in TAKEOVER_KEYS if k in user_input.get(CONF_TAKEOVER, [])]
            # A key Home Assistant takes over has to reach it, picked or not.
            keys = [k for k in KEYS if k in user_input.get(CONF_KEYS, []) or k in takeover]
            return self.async_create_entry(data={CONF_KEYS: keys, CONF_TAKEOVER: takeover})
        options = self.config_entry.options
        current = [k for k in options.get(CONF_KEYS, []) if k in KEYS]
        takeover = [k for k in options.get(CONF_TAKEOVER, []) if k in TAKEOVER_KEYS]
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_KEYS, default=current): SelectSelector(
                        SelectSelectorConfig(
                            options=list(KEYS),
                            multiple=True,
                            mode=SelectSelectorMode.LIST,
                            translation_key=CONF_KEYS,
                        )
                    ),
                    vol.Optional(CONF_TAKEOVER, default=takeover): SelectSelector(
                        SelectSelectorConfig(
                            options=list(TAKEOVER_KEYS),
                            multiple=True,
                            mode=SelectSelectorMode.LIST,
                            translation_key=CONF_TAKEOVER,
                        )
                    ),
                }
            ),
        )
