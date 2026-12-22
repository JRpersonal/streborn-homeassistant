"""Discovery: which SoundTouch speaker is offered, and how (#9)."""

from ipaddress import ip_address
import re
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import aiohttp
import pytest

from homeassistant.config_entries import SOURCE_ZEROCONF
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.streborn.api import StrError
from custom_components.streborn.const import CONF_PORT, DOMAIN

HUB = "192.0.2.10"
SPEAKER = "192.0.2.21"
MAC = "AA:BB:CC:DD:EE:FF"
VERSION = {"version": "1.22.0", "friendlyName": "Kitchen", "deviceID": "AABBCCDDEEFF"}


def soundtouch(host: str = SPEAKER, mac: str = MAC) -> ZeroconfServiceInfo:
    """What a SoundTouch speaker announces by itself, STR or not."""
    return ZeroconfServiceInfo(
        ip_address=ip_address(host),
        ip_addresses=[ip_address(host)],
        port=8090,
        hostname="kitchen.local.",
        type="_soundtouch._tcp.local.",
        name="Kitchen._soundtouch._tcp.local.",
        properties={"MAC": mac.replace(":", ""), "MANUFACTURER": "Bose Corporation"},
    )


def streborn(host: str = SPEAKER) -> ZeroconfServiceInfo:
    """What the STR agent announces: always port 8888, whatever the chassis."""
    return ZeroconfServiceInfo(
        ip_address=ip_address(host),
        ip_addresses=[ip_address(host)],
        port=8888,
        hostname="kitchen.local.",
        type="_streborn._tcp.local.",
        name="Kitchen._streborn._tcp.local.",
        properties={"version": "1.22.0", "deviceID": "AABBCCDDEEFF", "path": "/api"},
    )


def url(host: str, port: int) -> re.Pattern[str]:
    # A pattern, because the mocker matches a plain URL without its port.
    return re.compile(rf"^http://{re.escape(host)}:{port}/api/agent/version$")


def refused() -> aiohttp.ClientConnectorError:
    return aiohttp.ClientConnectorError(MagicMock(), ConnectionRefusedError(111, "Connection refused"))


def hub_entry(hass: HomeAssistant, peers: dict[str, str] | None = None) -> MockConfigEntry:
    """The one ST Reborn entry, its household found through the peer list."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=DOMAIN, title="ST Reborn", data={CONF_HOST: HUB, CONF_PORT: 8888}
    )
    entry.add_to_hass(hass)
    speakers = {dev: SimpleNamespace(host=host) for dev, host in (peers or {}).items()}
    entry.runtime_data = SimpleNamespace(speakers=speakers)
    return entry


async def discover(hass: HomeAssistant, info: ZeroconfServiceInfo):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=info
    )


def needs_str_flows(hass: HomeAssistant) -> list:
    return [
        f
        for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if f.get("step_id") == "needs_str"
    ]


@pytest.mark.parametrize(
    "peers",
    [
        pytest.param({"AABBCCDDEEFF": SPEAKER}, id="by-address"),
        pytest.param({"AABBCCDDEEFF": "192.0.2.99"}, id="by-mac"),
    ],
)
async def test_known_speaker_with_failing_probe_is_not_offered(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, peers: dict[str, str]
) -> None:
    """The issue: a speaker of the household is never offered as one without STR."""
    hub_entry(hass, peers)
    aioclient_mock.get(url(SPEAKER, 17008), exc=TimeoutError())
    aioclient_mock.get(url(SPEAKER, 8888), exc=refused())

    result = await discover(hass, soundtouch())

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert not needs_str_flows(hass)
    # Known speakers are not even asked.
    assert aioclient_mock.call_count == 0


async def test_hub_speaker_itself_is_not_offered(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The entry's own address counts even before the household is loaded."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={CONF_HOST: HUB, CONF_PORT: 8888})
    entry.add_to_hass(hass)

    result = await discover(hass, soundtouch(host=HUB))

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert aioclient_mock.call_count == 0


async def test_sm2_speaker_refusing_17008_is_recognised_as_str(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """ST10/ST30 (sm2) serve the agent on :8888; a refused :17008 changes nothing."""
    aioclient_mock.get(url(SPEAKER, 17008), exc=refused())
    aioclient_mock.get(url(SPEAKER, 8888), json=VERSION)

    result = await discover(hass, soundtouch())

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert not needs_str_flows(hass)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_HOST] == SPEAKER
    assert result["data"][CONF_PORT] == 8888


async def test_sm2_speaker_with_hub_set_up_aborts_as_configured(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An STR speaker the household does not list yet still ends at the one hub."""
    hub_entry(hass)
    aioclient_mock.get(url(SPEAKER, 17008), exc=refused())
    aioclient_mock.get(url(SPEAKER, 8888), json=VERSION)

    result = await discover(hass, soundtouch())

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert not needs_str_flows(hass)


async def test_stock_speaker_is_offered_with_install_steps(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """No agent on either port: Bose's SoftwareUpdate answers :17008, :8888 refuses."""
    aioclient_mock.get(url(SPEAKER, 17008), status=404, text="Not Found")
    aioclient_mock.get(url(SPEAKER, 8888), exc=refused())

    result = await discover(hass, soundtouch())

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "needs_str"
    assert result["description_placeholders"]["name"] == "Kitchen"
    flow = hass.config_entries.flow.async_get(result["flow_id"])
    assert flow["context"]["unique_id"] == "needs_str_aabbccddeeff"
    # Asked twice, the retry included, before it is called a speaker without STR.
    assert aioclient_mock.call_count == 4

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_str"


async def test_stock_speaker_is_offered_with_hub_set_up(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A stock speaker next to an STR household is still offered."""
    hub_entry(hass, {"112233445566": "192.0.2.30"})
    aioclient_mock.get(url(SPEAKER, 17008), status=404, text="Not Found")
    aioclient_mock.get(url(SPEAKER, 8888), exc=refused())

    result = await discover(hass, soundtouch())

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "needs_str"


async def test_speaker_that_does_not_answer_is_not_called_stock(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Timeouts on both ports say nothing about STR: abort, discovery comes back."""
    aioclient_mock.get(url(SPEAKER, 17008), exc=TimeoutError())
    aioclient_mock.get(url(SPEAKER, 8888), exc=TimeoutError())

    result = await discover(hass, soundtouch())

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    assert not needs_str_flows(hass)


async def test_one_failed_probe_is_retried(hass: HomeAssistant) -> None:
    """A single lost answer does not turn an STR speaker into a stock one."""
    with patch(
        "custom_components.streborn.config_flow.StrClient.probe",
        side_effect=[StrError("timeout"), VERSION],
    ) as probe:
        result = await discover(hass, soundtouch())

    assert probe.call_count == 2
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"


async def test_str_announcement_is_never_offered_as_stock(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Only the agent announces _streborn._tcp, so a failed probe is a network error."""
    aioclient_mock.get(url(SPEAKER, 17008), status=404, text="Not Found")
    aioclient_mock.get(url(SPEAKER, 8888), exc=refused())

    result = await discover(hass, streborn())

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    assert not needs_str_flows(hass)
