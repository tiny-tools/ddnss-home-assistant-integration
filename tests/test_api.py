"""Tests for the response parsing of the ddnss.de client."""

from __future__ import annotations

import asyncio

import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.ddnss.api import (
    DdnssAuthError,
    DdnssBlockedError,
    DdnssInvalidHostnameError,
    DdnssLimitError,
    DdnssPartialUpdateError,
    DdnssResponseError,
    DdnssUnknownHostError,
    MixedApiDomainsError,
    api_domain_for,
    api_domain_of_host,
    async_update,
    is_valid_txt,
    normalize_hosts,
    parse_response,
    update_url,
)

from .conftest import IPV4_URL, PRODUCTION_IPV4_URL, PRODUCTION_IPV6_URL, error, flooding, good, query


def _parse(args: dict):
    return parse_response(args.get("status", 200), args["headers"], args["text"])


def test_good() -> None:
    """A success answer returns the number of updated hosts."""
    assert _parse(good(2)).updated_hosts == 2


@pytest.mark.parametrize(
    ("code", "exc"),
    [("badauth", DdnssAuthError), ("notfqdn", DdnssInvalidHostnameError), ("nohost", DdnssUnknownHostError)],
)
def test_errors(code: str, exc: type[Exception]) -> None:
    """Error lines in the body map to typed errors, also without the header (nohost)."""
    with pytest.raises(exc):
        _parse(error(code))


def test_flooding() -> None:
    """HTTP 503 is a block."""
    with pytest.raises(DdnssBlockedError):
        _parse(flooding())


def test_daily_limit() -> None:
    """ucount (HTTP 200, no header) is a refusal of its own: the daily limit of a host, not of the address."""
    with pytest.raises(DdnssLimitError):
        _parse(error("ucount"))


def test_suspended_account() -> None:
    """disabled (suspended account) is a refusal, not a wrong key."""
    with pytest.raises(DdnssBlockedError, match="suspended"):
        _parse(error("disabled"))


def test_server_error() -> None:
    """HTTP 500 "911" is a generic error."""
    with pytest.raises(DdnssResponseError):
        parse_response(500, {}, "911")


def test_missing_marker() -> None:
    """A 200 answer without the success header is not trusted."""
    with pytest.raises(DdnssResponseError):
        parse_response(200, {}, "Updated 1 hostname.")


def test_normalize_hosts() -> None:
    """Host lists are trimmed, lower-cased and deduplicated; "all" wins."""
    assert normalize_hosts(" NAS-zuhause.ddnss.de., kamera.dyn-ip24.de,nas-zuhause.ddnss.de") == (
        "nas-zuhause.ddnss.de,kamera.dyn-ip24.de"
    )
    assert normalize_hosts("nas-zuhause.ddnss.de, ALL") == "all"
    for bad in ("", " , ", "nas-zuhause", "nas zuhause.ddnss.de", "https://nas-zuhause.ddnss.de"):
        with pytest.raises(ValueError):
            normalize_hosts(bad)


async def test_partial_update(aioclient_mock: AiohttpClientMocker) -> None:
    """Two requested hosts and "Updated 1 hostname." is a partial update, not a success."""
    aioclient_mock.get(IPV4_URL, **good(1))
    async with aioclient_mock.create_session(asyncio.get_running_loop()) as session:
        with pytest.raises(DdnssPartialUpdateError) as err:
            await async_update(session, "k", "nas-zuhause.ddnss.de,nsa-zuhause.ddnss.de", family="ipv4")
        assert (err.value.updated, err.value.requested) == (1, 2)
        # "all" has no expected count.
        assert (await async_update(session, "k", "all", family="ipv4")).updated_hosts == 1


def test_is_valid_txt() -> None:
    """TXT values follow the server rule: printable ASCII, 1 to 255 characters."""
    assert is_valid_txt("gfj9Xq-Rg85nM_ok =+/")
    assert is_valid_txt("x" * 255)
    for bad in ("", "x" * 256, "Grüße", "a\nb", "tab\there"):
        assert not is_valid_txt(bad)


def test_update_url() -> None:
    """URLs derive from the API domain; only the fixed list is accepted."""
    assert update_url("ipv4") == "https://ip4.ddnss.de/upd.php"
    assert update_url("ipv6") == "https://ip6.ddnss.de/upd.php"
    assert update_url(None) == "https://ddnss.de/upd.php"
    assert update_url("ipv4", "ddnss-production.de") == PRODUCTION_IPV4_URL
    assert update_url("ipv6", "ddnss-production.de") == PRODUCTION_IPV6_URL
    assert update_url(None, "ddnss-staging.de") == "https://ddnss-staging.de/upd.php"
    for bad in ("example.com", "evil.ddnss.de", "ddnss.de.example.com", ""):
        with pytest.raises(ValueError):
            update_url("ipv4", bad)


@pytest.mark.parametrize(
    ("host", "domain"),
    [
        ("nas.ddnss.de", "ddnss.de"),
        ("nas.dyn.ddnss.de", "ddnss.de"),
        ("nas.home-webserver.de", "ddnss.de"),
        ("nas.ddnss-staging.de", "ddnss-staging.de"),
        ("nas.dyn.ddnss-staging.de", "ddnss-staging.de"),
        ("*.nas.dyn.ddnss-production.de", "ddnss-production.de"),
        ("NAS.ddnss-staging.de.", "ddnss-staging.de"),
        ("nas.myddnss-staging.de", "ddnss.de"),
        ("nas.ddnss-staging.de.example.com", "ddnss.de"),
    ],
)
def test_api_domain_of_host(host: str, domain: str) -> None:
    """Test domains at any depth map to themselves, every other zone (and anything foreign) to ddnss.de."""
    assert api_domain_of_host(host) == domain


def test_api_domain_for() -> None:
    """ddnss.de ignores the host names; "host" needs them in one API domain; other settings are refused."""
    assert api_domain_for("ddnss.de", "nas.ddnss-staging.de") == "ddnss.de"
    assert api_domain_for("host", "a.ddnss-staging.de,b.dyn.ddnss-staging.de") == "ddnss-staging.de"
    assert api_domain_for("host", "a.ddnss.de,b.ddnss.ch") == "ddnss.de"
    assert api_domain_for("host", "all") == "ddnss.de"
    with pytest.raises(MixedApiDomainsError):
        api_domain_for("host", "a.ddnss.de,b.ddnss-staging.de")
    for bad in ("ddnss-production.de", "example.com", ""):
        with pytest.raises(ValueError):
            api_domain_for(bad, "a.ddnss-production.de")


async def test_update_other_api_domain(aioclient_mock: AiohttpClientMocker) -> None:
    """An update with another API domain goes only to that domain."""
    aioclient_mock.get(PRODUCTION_IPV6_URL, **good())
    async with aioclient_mock.create_session(asyncio.get_running_loop()) as session:
        result = await async_update(
            session, "k", "nas-zuhause.ddnss.de", family="ipv6", api_domain="ddnss-production.de"
        )
    assert result.updated_hosts == 1
    assert [str(call[1]).split("?")[0] for call in aioclient_mock.mock_calls] == [PRODUCTION_IPV6_URL]
    assert query(aioclient_mock, 0) == {"key": "k", "host": "nas-zuhause.ddnss.de"}
