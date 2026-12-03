"""Tests for the ddnss.de config flow."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.ddnss.config_flow import key_unique_id
from custom_components.ddnss.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData, section
from homeassistant.helpers import entity_registry as er

from .conftest import (
    IPV4_URL,
    IPV6_URL,
    PRODUCTION_IPV4_URL,
    PRODUCTION_IPV6_URL,
    TEST_HOST,
    TEST_KEY,
    error,
    flooding,
    good,
    query,
)

USER_INPUT = {
    "api_key": f" {TEST_KEY} ",
    "hosts": "NAS-zuhause.ddnss.de",
    "ipv4": True,
    "ipv6": True,
    "update_interval": 10,
}


async def _start(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result["flow_id"]


def _advanced_section(result: ConfigFlowResult) -> section:
    """The collapsed section that holds the API domain."""
    assert (schema := result["data_schema"]) is not None
    value = schema.schema["advanced"]
    assert isinstance(value, section)
    return value


def _urls(aioclient_mock: AiohttpClientMocker) -> list[str]:
    return [str(call[1]).split("?")[0] for call in aioclient_mock.mock_calls]


async def test_user_flow(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A valid key and host create an entry after one real update over IPv4."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    flow_id = await _start(hass)

    result = await hass.config_entries.flow.async_configure(flow_id, USER_INPUT)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_HOST
    assert result["data"] == {"api_key": TEST_KEY, "hosts": TEST_HOST}
    assert result["options"] == {"ipv4": True, "ipv6": True, "update_interval": 10}
    entry = result["result"]
    assert entry.unique_id == key_unique_id(TEST_KEY)
    assert TEST_KEY not in entry.unique_id
    # Flow test (IPv4) plus the first refresh (IPv4 and IPv6).
    assert [str(call[1]).split("?")[0] for call in aioclient_mock.mock_calls] == [IPV4_URL, IPV4_URL, IPV6_URL]
    assert query(aioclient_mock, 0) == {"key": TEST_KEY, "host": TEST_HOST}


async def test_user_flow_ipv6_only(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """With IPv4 disabled the test update goes over IPv6."""
    aioclient_mock.get(IPV6_URL, **good())
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, {**USER_INPUT, "ipv4": False})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert all(str(call[1]).startswith(IPV6_URL) for call in aioclient_mock.mock_calls)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (error("badauth"), "invalid_auth"),
        (error("nohost"), "unknown_host"),
        (error("notfqdn"), "invalid_hostname"),
        (flooding(), "blocked"),
        ({"status": 500, "text": "911"}, "update_failed"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, answer: dict, expected: str
) -> None:
    """Server answers map to form errors, and the flow can recover."""
    aioclient_mock.get(IPV4_URL, **answer)
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected}


async def test_user_flow_cannot_connect(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A connection error shows cannot_connect; a retry succeeds."""
    aioclient_mock.get(IPV4_URL, exc=TimeoutError())
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    aioclient_mock.clear_requests()
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    result = await hass.config_entries.flow.async_configure(flow_id, USER_INPUT)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_local_validation(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Invalid host names and disabling both families fail without a request."""
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, {**USER_INPUT, "hosts": "nas-zuhause"})
    assert result["errors"] == {"hosts": "invalid_hostname"}
    result = await hass.config_entries.flow.async_configure(flow_id, {**USER_INPUT, "ipv4": False, "ipv6": False})
    assert result["errors"] == {"base": "no_family"}
    assert aioclient_mock.call_count == 0


async def test_user_flow_already_configured(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """The same update key cannot be added twice."""
    config_entry.add_to_hass(hass)
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert aioclient_mock.call_count == 0


async def test_reauth(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """A rejected key starts reauth; a new key is validated and stored with a new unique id."""
    aioclient_mock.get(IPV4_URL, **error("badauth"))
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"

    aioclient_mock.clear_requests()
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    result = await hass.config_entries.flow.async_configure(flows[0]["flow_id"], {"api_key": "fedcba9876543210"})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data["api_key"] == "fedcba9876543210"
    assert config_entry.unique_id == key_unique_id("fedcba9876543210")


async def test_reconfigure(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """Reconfigure changes the host list."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"api_key": TEST_KEY, "hosts": "all"})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data["hosts"] == "all"
    assert config_entry.title == "ddnss.de"


async def test_options(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """The options flow changes families and interval and rejects disabling both."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"ipv4": False, "ipv6": False, "update_interval": 5}
    )
    assert result["errors"] == {"base": "no_family"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"ipv4": True, "ipv6": False, "update_interval": 30}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {"ipv4": True, "ipv6": False, "update_interval": 30}
    assert config_entry.runtime_data.families == ["ipv4"]


async def test_user_flow_partial_host(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A list where only some names belong to the account answers good with a smaller count: a form error."""
    aioclient_mock.get(IPV4_URL, **good(1))
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {**USER_INPUT, "hosts": "nas-zuhause.ddnss.de,nsa-zuhause.ddnss.de"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "partial_host"}


async def test_options_removes_disabled_family_sensor(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """Turning IPv6 off removes its result sensor from the registry instead of leaving an orphan."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    entity_id = "sensor.nas_zuhause_ddnss_de_ipv6_update_result"
    assert registry.async_get(entity_id) is not None

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"ipv4": True, "ipv6": False, "update_interval": 5}
    )
    await hass.async_block_till_done()
    assert registry.async_get(entity_id) is None
    assert registry.async_get("sensor.nas_zuhause_ddnss_de_ipv4_update_result") is not None


PRODUCTION_HOST = "nas.dyn.ddnss-production.de"


async def test_api_domain_is_in_collapsed_section(hass: HomeAssistant) -> None:
    """The API server is not among the regular fields but in a collapsed section: ddnss.de (default) or "host"."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert (schema := result["data_schema"]) is not None
    assert "api_domain" not in schema.schema
    advanced = _advanced_section(result)
    assert advanced.options["collapsed"] is True
    marker = next(iter(advanced.schema.schema))
    assert marker == "api_domain"
    assert marker.default() == "default"
    assert advanced.schema.schema[marker].config["options"] == ["default", "host"]
    assert advanced.schema.schema[marker].config["translation_key"] == "api_domain"


async def test_user_flow_default_domain_in_section(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Submitting the section with ddnss.de stores nothing extra and keeps the unique id of the key."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {**USER_INPUT, "advanced": {"api_domain": "default"}}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_HOST
    assert result["data"] == {"api_key": TEST_KEY, "hosts": TEST_HOST}
    assert result["result"].unique_id == key_unique_id(TEST_KEY)
    assert _urls(aioclient_mock) == [IPV4_URL, IPV4_URL, IPV6_URL]


async def test_user_flow_ddnss_de_ignores_host_domain(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """With ddnss.de a host in a test domain still goes to ddnss.de."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, {**USER_INPUT, "hosts": PRODUCTION_HOST})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"api_key": TEST_KEY, "hosts": PRODUCTION_HOST}
    assert _urls(aioclient_mock) == [IPV4_URL, IPV4_URL, IPV6_URL]


async def test_user_flow_host_domain(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """With "host" a host two levels below ddnss-production.de goes to ip4/ip6.ddnss-production.de, never ddnss.de."""
    aioclient_mock.get(PRODUCTION_IPV4_URL, **good())
    aioclient_mock.get(PRODUCTION_IPV6_URL, **good())
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {**USER_INPUT, "hosts": PRODUCTION_HOST, "advanced": {"api_domain": "host"}}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"{PRODUCTION_HOST} (ddnss-production.de)"
    assert result["data"] == {"api_key": TEST_KEY, "hosts": PRODUCTION_HOST, "api_domain": "host"}
    entry = result["result"]
    assert entry.unique_id == key_unique_id(TEST_KEY, "ddnss-production.de")
    assert entry.unique_id != key_unique_id(TEST_KEY)
    assert _urls(aioclient_mock) == [PRODUCTION_IPV4_URL, PRODUCTION_IPV4_URL, PRODUCTION_IPV6_URL]
    assert query(aioclient_mock, 0) == {"key": TEST_KEY, "host": PRODUCTION_HOST}

    # The TXT action of the entry uses the same domain.
    aioclient_mock.clear_requests()
    aioclient_mock.get(PRODUCTION_IPV4_URL, **good())
    await hass.services.async_call(
        DOMAIN, "set_txt", {"config_entry_id": entry.entry_id, "txt": "token"}, blocking=True
    )
    assert _urls(aioclient_mock) == [PRODUCTION_IPV4_URL]


async def test_user_flow_host_domain_legacy_zone(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """With "host" a host in a ddnss.de zone goes to ddnss.de; only the setting is stored."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {**USER_INPUT, "hosts": "nas.dyn.ddnss.de", "advanced": {"api_domain": "host"}}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "nas.dyn.ddnss.de"
    assert result["data"] == {"api_key": TEST_KEY, "hosts": "nas.dyn.ddnss.de", "api_domain": "host"}
    assert result["result"].unique_id == key_unique_id(TEST_KEY)
    assert _urls(aioclient_mock) == [IPV4_URL, IPV4_URL, IPV6_URL]


async def test_user_flow_host_domain_mixed(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """With "host" all host names must belong to one API domain; nothing is sent otherwise."""
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {**USER_INPUT, "hosts": f"{TEST_HOST},{PRODUCTION_HOST}", "advanced": {"api_domain": "host"}},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"hosts": "mixed_domains"}
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize("value", ["ddnss.de", "example.com", "ddnss-production.de", "ddnss-staging.de"])
async def test_user_flow_rejects_other_values(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, value: str
) -> None:
    """The form accepts only "default" (ddnss.de) and "host", no domain directly."""
    flow_id = await _start(hass)
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(flow_id, {**USER_INPUT, "advanced": {"api_domain": value}})
    assert aioclient_mock.call_count == 0


async def test_reconfigure_api_domain(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """Reconfigure shows the current setting in the collapsed section and can switch it back and forth."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    marker = next(iter(_advanced_section(result).schema.schema))
    assert marker.description == {"suggested_value": "default"}

    aioclient_mock.clear_requests()
    aioclient_mock.get(PRODUCTION_IPV4_URL, **good())
    aioclient_mock.get(PRODUCTION_IPV6_URL, **good())
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"api_key": TEST_KEY, "hosts": PRODUCTION_HOST, "advanced": {"api_domain": "host"}},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {"api_key": TEST_KEY, "hosts": PRODUCTION_HOST, "api_domain": "host"}
    assert config_entry.unique_id == key_unique_id(TEST_KEY, "ddnss-production.de")
    assert config_entry.title == f"{PRODUCTION_HOST} (ddnss-production.de)"
    # Validation plus the refresh after the reload, all on the production domain.
    assert _urls(aioclient_mock) == [PRODUCTION_IPV4_URL, PRODUCTION_IPV4_URL, PRODUCTION_IPV6_URL]

    # Mixed host names are refused and change nothing.
    result = await config_entry.start_reconfigure_flow(hass)
    marker = next(iter(_advanced_section(result).schema.schema))
    assert marker.description == {"suggested_value": "host"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"api_key": TEST_KEY, "hosts": f"{TEST_HOST},{PRODUCTION_HOST}"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"hosts": "mixed_domains"}
    assert config_entry.data["hosts"] == PRODUCTION_HOST

    # A reconfigure without the section keeps "host"; with "all" there is no host name, so ddnss.de.
    aioclient_mock.clear_requests()
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"api_key": TEST_KEY, "hosts": "all"})
    await hass.async_block_till_done()
    assert config_entry.data["api_domain"] == "host"
    assert config_entry.title == "ddnss.de"
    assert _urls(aioclient_mock) == [IPV4_URL, IPV4_URL, IPV6_URL]

    # Switching back to ddnss.de removes the setting from the data.
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"api_key": TEST_KEY, "hosts": TEST_HOST, "advanced": {"api_domain": "default"}}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {"api_key": TEST_KEY, "hosts": TEST_HOST}
    assert config_entry.unique_id == key_unique_id(TEST_KEY)
    assert config_entry.title == TEST_HOST


async def test_reauth_mixed_domains_shows_error(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Reauth of an entry whose host names span two API domains shows the error on the form, sends nothing."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=2,
        title=TEST_HOST,
        unique_id=key_unique_id(TEST_KEY),
        data={"api_key": TEST_KEY, "hosts": f"{TEST_HOST},{PRODUCTION_HOST}", "api_domain": "host"},
        options={"ipv4": True, "ipv6": True, "update_interval": 5},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"api_key": TEST_KEY})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "mixed_domains"}
    assert aioclient_mock.call_count == 0
