"""Tests for setup, polling and backoff of the ddnss.de integration."""

from __future__ import annotations

from datetime import timedelta
import ssl
from unittest.mock import Mock

from aiohttp import ClientConnectorCertificateError
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.ddnss.config_flow import key_unique_id
from custom_components.ddnss.const import CONF_UPDATE_INTERVAL, DOMAIN
from custom_components.ddnss.coordinator import blocked_for
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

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
)


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _urls(aioclient_mock: AiohttpClientMocker) -> list[str]:
    return [str(call[1]).split("?")[0] for call in aioclient_mock.mock_calls]


async def test_setup_updates_both_families(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """Setup sends one request per family, without ip= so the sender address is used."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    await _setup(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert _urls(aioclient_mock) == [IPV4_URL, IPV6_URL]
    for call in aioclient_mock.mock_calls:
        assert dict(call[1].query) == {"key": TEST_KEY, "host": TEST_HOST}

    assert hass.states.get("binary_sensor.nas_zuhause_ddnss_de_update_problem").state == "off"
    assert hass.states.get("sensor.nas_zuhause_ddnss_de_ipv4_update_result").state == "good"
    assert hass.states.get("sensor.nas_zuhause_ddnss_de_ipv6_update_result").state == "good"
    assert hass.states.get("sensor.nas_zuhause_ddnss_de_last_update").state not in ("unknown", "unavailable")

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_retry_on_connection_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """If neither family can be reached, setup is retried later."""
    aioclient_mock.get(IPV4_URL, exc=TimeoutError())
    aioclient_mock.get(IPV6_URL, exc=TimeoutError())
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_ipv6_unreachable_keeps_ipv4(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, caplog
) -> None:
    """Without IPv6 connectivity IPv4 keeps working and the problem is logged once."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, exc=TimeoutError())
    await _setup(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("binary_sensor.nas_zuhause_ddnss_de_update_problem").state == "off"
    assert hass.states.get("sensor.nas_zuhause_ddnss_de_ipv6_update_result").state == "connection_error"
    assert caplog.text.count("could not be reached over IPv6") == 1

    await config_entry.runtime_data.async_refresh()
    assert caplog.text.count("could not be reached over IPv6") == 1


async def test_unknown_host_stops_after_ipv4(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """nohost fails setup and does not repeat the same request over IPv6."""
    aioclient_mock.get(IPV4_URL, **error("nohost"))
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert _urls(aioclient_mock) == [IPV4_URL]


async def test_backoff_and_block(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """After a 503 nothing is sent for at least the interval; then the backoff grows and resets on success."""
    config_entry.add_to_hass(hass)
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    coordinator = config_entry.runtime_data

    aioclient_mock.clear_requests()
    aioclient_mock.get(IPV4_URL, **flooding())
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 1
    assert coordinator.failed == 1
    assert hass.states.get("binary_sensor.nas_zuhause_ddnss_de_update_problem").state == "on"
    assert hass.states.get("sensor.nas_zuhause_ddnss_de_ipv4_update_result").state == "blocked"

    # Nothing goes out within the block, also not after one minute.
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 1

    # After the block the server answers again.
    aioclient_mock.clear_requests()
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 2
    assert coordinator.failed == 0
    assert hass.states.get("binary_sensor.nas_zuhause_ddnss_de_update_problem").state == "off"


async def test_backoff_sequence(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Server errors retry after 1, 5, 15 and then every 30 minutes."""
    config_entry.add_to_hass(hass)
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    aioclient_mock.clear_requests()
    aioclient_mock.get(IPV4_URL, status=500, text="911")
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 1

    # The coordinator schedules at int(loop time) + a random fraction + delay, so a retry can come up to one
    # second early or half a second late: check two seconds before and one second after.
    for minutes in (1, 5, 15, 30, 30):
        freezer.tick(timedelta(minutes=minutes) - timedelta(seconds=2))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        before = aioclient_mock.call_count
        freezer.tick(timedelta(seconds=3))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert aioclient_mock.call_count == before + 1, minutes


async def test_partial_update_is_a_problem(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A host list where ddnss.de updates fewer names than requested is reported, and IPv6 still runs."""
    hosts = f"{TEST_HOST},kamera.ddnss.de"
    entry = MockConfigEntry(domain=DOMAIN, data={"api_key": TEST_KEY, "hosts": hosts}, options={})
    aioclient_mock.get(IPV4_URL, **good(2))
    aioclient_mock.get(IPV6_URL, **good(2))
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED

    # One of the hosts was deleted in the account: ddnss.de still answers good, but counts only one.
    aioclient_mock.clear_requests()
    aioclient_mock.get(IPV4_URL, **good(1))
    aioclient_mock.get(IPV6_URL, **good(1))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert _urls(aioclient_mock) == [IPV4_URL, IPV6_URL]
    assert not entry.runtime_data.last_update_success
    assert entry.runtime_data.last_exception.translation_key == "partial_update"
    assert hass.states.get("binary_sensor.kamera_ddnss_de_update_problem") is None
    problem = [s for s in hass.states.async_all("binary_sensor") if s.entity_id.endswith("_update_problem")]
    assert [s.state for s in problem] == ["on"]
    results = {s.entity_id: s.state for s in hass.states.async_all("sensor") if s.entity_id.endswith("_update_result")}
    assert sorted(results.values()) == ["partial", "partial"]


async def test_daily_limit_of_one_host_does_not_hold_up_the_others(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> None:
    """ucount in a list of hosts: the others were updated, IPv6 still runs and the next interval sends again."""
    hosts = f"{TEST_HOST},kamera.ddnss.de"
    entry = MockConfigEntry(
        domain=DOMAIN, data={"api_key": TEST_KEY, "hosts": hosts}, options={CONF_UPDATE_INTERVAL: 5}
    )
    aioclient_mock.get(IPV4_URL, **good(2))
    aioclient_mock.get(IPV6_URL, **good(2))
    await _setup(hass, entry)

    aioclient_mock.clear_requests()
    aioclient_mock.get(IPV4_URL, **error("ucount"))
    aioclient_mock.get(IPV6_URL, **good(2))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert _urls(aioclient_mock) == [IPV4_URL, IPV6_URL]
    assert entry.runtime_data.last_exception.translation_key == "limit_partial"
    results = {s.entity_id: s.state for s in hass.states.async_all("sensor") if s.entity_id.endswith("_update_result")}
    assert sorted(results.values()) == ["good", "limit"]
    assert blocked_for(hass) is None

    # No block: the next regular interval sends again.
    aioclient_mock.clear_requests()
    aioclient_mock.get(IPV4_URL, **good(2))
    aioclient_mock.get(IPV6_URL, **good(2))
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _urls(aioclient_mock) == [IPV4_URL, IPV6_URL]
    assert entry.runtime_data.last_update_success


async def test_daily_limit_of_a_single_host_waits_the_interval(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """ucount for the only host of an entry stops this round, but blocks neither the address nor other entries."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    await _setup(hass, config_entry)

    aioclient_mock.clear_requests()
    aioclient_mock.get(IPV4_URL, **error("ucount"))
    await config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert _urls(aioclient_mock) == [IPV4_URL]
    assert config_entry.runtime_data.last_exception.translation_key == "limit"
    assert hass.states.get("sensor.nas_zuhause_ddnss_de_ipv4_update_result").state == "limit"
    assert blocked_for(hass) is None


async def test_ipv6_certificate_error_is_not_blamed_on_connectivity(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, caplog
) -> None:
    """A TLS certificate problem on ip6.ddnss.de is logged as such, not as missing IPv6 connectivity."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(
        IPV6_URL, exc=ClientConnectorCertificateError(Mock(), ssl.SSLCertVerificationError("hostname mismatch"))
    )
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.nas_zuhause_ddnss_de_ipv6_update_result").state == "connection_error"
    assert "could not be reached over IPv6" not in caplog.text
    assert caplog.text.count("TLS certificate of ip6.ddnss.de not accepted") == 1
    await config_entry.runtime_data.async_refresh()
    assert caplog.text.count("TLS certificate of ip6.ddnss.de not accepted") == 1


async def test_migrate_test_domain_to_host(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """An entry from 0.1.0 with a test domain becomes "host" and keeps its domain, unique id and title."""
    aioclient_mock.get(PRODUCTION_IPV4_URL, **good())
    aioclient_mock.get(PRODUCTION_IPV6_URL, **good())
    host = "nas.ddnss-production.de"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=1,
        title=f"{host} (ddnss-production.de)",
        unique_id=key_unique_id(TEST_KEY, "ddnss-production.de"),
        data={"api_key": TEST_KEY, "hosts": host, "api_domain": "ddnss-production.de"},
        options={"ipv4": True, "ipv6": True, "update_interval": 5},
    )
    await _setup(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    assert entry.data == {"api_key": TEST_KEY, "hosts": host, "api_domain": "host"}
    assert entry.unique_id == key_unique_id(TEST_KEY, "ddnss-production.de")
    assert entry.title == f"{host} (ddnss-production.de)"
    assert _urls(aioclient_mock) == [PRODUCTION_IPV4_URL, PRODUCTION_IPV6_URL]


async def test_migrate_test_domain_with_ddnss_de_hosts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, caplog
) -> None:
    """A test domain with hosts in ddnss.de zones becomes "host", which now means ddnss.de: logged as a warning."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=1,
        title=f"{TEST_HOST} (ddnss-staging.de)",
        unique_id=key_unique_id(TEST_KEY, "ddnss-staging.de"),
        data={"api_key": TEST_KEY, "hosts": TEST_HOST, "api_domain": "ddnss-staging.de"},
        options={"ipv4": True, "ipv6": True, "update_interval": 5},
    )
    await _setup(hass, entry)

    assert entry.data["api_domain"] == "host"
    assert entry.unique_id == key_unique_id(TEST_KEY)
    assert entry.title == TEST_HOST
    assert "used the API domain ddnss-staging.de; its host names now go to ddnss.de" in caplog.text
    assert _urls(aioclient_mock) == [IPV4_URL, IPV6_URL]


async def test_migrate_regular_entry_keeps_title(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """An entry on ddnss.de only gets the new minor version; a title the user changed stays."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=1,
        title="My router",
        unique_id=key_unique_id(TEST_KEY),
        data={"api_key": TEST_KEY, "hosts": TEST_HOST},
        options={"ipv4": True, "ipv6": True, "update_interval": 5},
    )
    await _setup(hass, entry)

    assert entry.minor_version == 2
    assert entry.data == {"api_key": TEST_KEY, "hosts": TEST_HOST}
    assert entry.title == "My router"
    assert entry.unique_id == key_unique_id(TEST_KEY)


async def test_migrate_collision_keeps_entry_unloaded(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, caplog
) -> None:
    """A test-domain entry whose hosts now map to ddnss.de, where the same key exists, is not migrated."""
    aioclient_mock.get(IPV4_URL, **good())
    aioclient_mock.get(IPV6_URL, **good())
    await _setup(hass, config_entry)
    old = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=1,
        title=f"{TEST_HOST} (ddnss-production.de)",
        unique_id=key_unique_id(TEST_KEY, "ddnss-production.de"),
        data={"api_key": TEST_KEY, "hosts": TEST_HOST, "api_domain": "ddnss-production.de"},
        options={"ipv4": True, "ipv6": True, "update_interval": 5},
    )
    aioclient_mock.clear_requests()
    await _setup(hass, old)

    assert old.state is ConfigEntryState.MIGRATION_ERROR
    assert old.minor_version == 1
    assert old.unique_id == key_unique_id(TEST_KEY, "ddnss-production.de")
    assert config_entry.state is ConfigEntryState.LOADED
    assert "already uses the same update key" in caplog.text
    assert aioclient_mock.call_count == 0


async def test_migrate_mixed_hosts_needs_reconfigure(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, caplog
) -> None:
    """Host names from two API domains: migrated to "host", but setup refuses the entry and sends nothing."""
    hosts = f"cam.ddnss-staging.de,{TEST_HOST}"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=1,
        title=f"{hosts} (ddnss-staging.de)",
        unique_id=key_unique_id(TEST_KEY, "ddnss-staging.de"),
        data={"api_key": TEST_KEY, "hosts": hosts, "api_domain": "ddnss-staging.de"},
        options={"ipv4": True, "ipv6": True, "update_interval": 5},
    )
    await _setup(hass, entry)

    assert entry.minor_version == 2
    assert entry.data["api_domain"] == "host"
    assert entry.unique_id == key_unique_id(TEST_KEY, "ddnss-staging.de")
    assert entry.title == f"{hosts} (ddnss-staging.de)"
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "belong to different API domains" in caplog.text
    assert aioclient_mock.call_count == 0
