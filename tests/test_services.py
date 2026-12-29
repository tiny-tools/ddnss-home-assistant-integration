"""Tests for the ddnss.de actions and diagnostics."""

from __future__ import annotations

import probatio
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.ddnss.const import DOMAIN
from custom_components.ddnss.diagnostics import async_get_config_entry_diagnostics
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import IPV4_URL, IPV6_URL, TEST_HOST, TEST_KEY, error, flooding, good, query


@pytest.fixture
async def loaded(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> MockConfigEntry:
    """A loaded entry; the request log starts empty."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    aioclient_mock.clear_requests()
    return config_entry


async def test_set_txt(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, loaded: MockConfigEntry) -> None:
    """set_txt sends txtm=1 with the value over the first enabled family."""
    aioclient_mock.get(IPV4_URL, **good())
    await hass.services.async_call(
        DOMAIN, "set_txt", {"config_entry_id": loaded.entry_id, "txt": "acme-token-value"}, blocking=True
    )
    assert aioclient_mock.call_count == 1
    assert str(aioclient_mock.mock_calls[0][1]).startswith(IPV4_URL)
    assert query(aioclient_mock, 0) == {"key": TEST_KEY, "host": TEST_HOST, "txtm": "1", "txt": "acme-token-value"}


async def test_clear_txt_by_hostname(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """clear_txt deletes the TXT record (txtm=2); the entry is found by host name."""
    aioclient_mock.get(IPV4_URL, **good())
    await hass.services.async_call(DOMAIN, "clear_txt", {"hostname": "NAS-zuhause.ddnss.de"}, blocking=True)
    assert query(aioclient_mock, 0) == {"key": TEST_KEY, "host": TEST_HOST, "txtm": "2"}


async def test_set_txt_requires_value(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """A missing value never deletes; invalid values fail before any request."""
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(DOMAIN, "set_txt", {"config_entry_id": loaded.entry_id}, blocking=True)
    for bad in ("", "x" * 256, "Grüße"):
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(
                DOMAIN, "set_txt", {"config_entry_id": loaded.entry_id, "txt": bad}, blocking=True
            )
        assert err.value.translation_key == "invalid_txt"
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize("hosts", ["all", "nas-zuhause.ddnss.de,kamera.ddnss.de"])
async def test_txt_needs_hostname_for_several_hosts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hosts: str
) -> None:
    """An entry with several hosts or "all" needs an explicit host name, so one call cannot wipe every TXT record."""
    aioclient_mock.get(IPV4_URL, **good(2))
    aioclient_mock.get(IPV6_URL, **good(2))
    entry = MockConfigEntry(
        domain=DOMAIN, data={"api_key": TEST_KEY, "hosts": hosts}, options={"ipv4": True, "ipv6": True}
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    aioclient_mock.clear_requests()

    for action, data in (("set_txt", {"txt": "x"}), ("clear_txt", {})):
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(DOMAIN, action, {"config_entry_id": entry.entry_id, **data}, blocking=True)
        assert err.value.translation_key == "hostname_required"
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(
                DOMAIN, action, {"config_entry_id": entry.entry_id, "hostname": "all", **data}, blocking=True
            )
        assert err.value.translation_key == "invalid_hostname"
    assert aioclient_mock.call_count == 0

    aioclient_mock.get(IPV4_URL, **good())
    await hass.services.async_call(
        DOMAIN, "set_txt", {"config_entry_id": entry.entry_id, "hostname": TEST_HOST, "txt": "x"}, blocking=True
    )
    assert query(aioclient_mock, 0) == {"key": TEST_KEY, "host": TEST_HOST, "txtm": "1", "txt": "x"}


async def test_txt_host_must_belong_to_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """An explicit entry must cover the host name; otherwise its address would be repointed as well."""
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "set_txt",
            {"config_entry_id": loaded.entry_id, "hostname": "kamera.ddnss.de", "txt": "x"},
            blocking=True,
        )
    assert err.value.translation_key == "host_not_in_entry"
    assert aioclient_mock.call_count == 0


async def test_set_txt_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """Unknown host names, missing targets and server errors raise translated errors."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_txt", {"txt": "x"}, blocking=True)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_txt", {"hostname": "kamera.ddnss.de", "txt": "x"}, blocking=True)
    assert aioclient_mock.call_count == 0

    aioclient_mock.get(IPV4_URL, **error("nohost"))
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "set_txt", {"config_entry_id": loaded.entry_id, "txt": "x"}, blocking=True
        )
    assert err.value.translation_key == "unknown_host"


async def test_set_txt_blocked(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """After a 503 further calls fail without a request."""
    aioclient_mock.get(IPV4_URL, **flooding())
    for _ in range(2):
        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call(
                DOMAIN, "set_txt", {"config_entry_id": loaded.entry_id, "txt": "x"}, blocking=True
            )
        assert err.value.translation_key == "blocked"
    assert aioclient_mock.call_count == 1


async def test_update_action(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, loaded: MockConfigEntry) -> None:
    """The update action refreshes now and reports failures."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    await hass.services.async_call(DOMAIN, "update", {"config_entry_id": loaded.entry_id}, blocking=True)
    assert aioclient_mock.call_count == 2


async def test_update_action_failure(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """A failed forced update raises the translated error."""
    aioclient_mock.get(IPV4_URL, status=500, text="911")
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, "update", {"config_entry_id": loaded.entry_id}, blocking=True)
    assert err.value.translation_key == "update_failed"


async def test_diagnostics(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    """Diagnostics never contain the update key, its hash or the host names."""
    diagnostics = await async_get_config_entry_diagnostics(hass, loaded)
    text = repr(diagnostics)
    assert TEST_KEY not in text
    assert loaded.unique_id not in text
    assert TEST_HOST not in text
    assert diagnostics["entry"]["title"] == "**REDACTED**"
    assert diagnostics["entry"]["data"] == {"api_key": "**REDACTED**", "hosts": "**REDACTED**"}
    assert diagnostics["families"]["ipv4"]["result"] == "good"
    assert diagnostics["api_domain"] == "ddnss.de"


async def test_diagnostics_after_failure(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """The last error, whose message names the hosts, does not reveal them in the diagnostics."""
    aioclient_mock.get(IPV4_URL, **flooding())
    aioclient_mock.get(IPV6_URL, **flooding())
    await loaded.runtime_data.async_refresh()
    diagnostics = await async_get_config_entry_diagnostics(hass, loaded)
    assert diagnostics["last_update_success"] is False
    assert diagnostics["last_exception"] is not None
    assert TEST_HOST not in repr(diagnostics)
