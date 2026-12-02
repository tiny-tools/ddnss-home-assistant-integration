"""Tests for the response parsing of the ddnss.de client."""

from __future__ import annotations

import asyncio

import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.ddnss.api import (
    DdnssAuthError,
    DdnssBlockedError,
    DdnssInvalidHostnameError,
    DdnssPartialUpdateError,
    DdnssResponseError,
    DdnssUnknownHostError,
    async_update,
    is_valid_txt,
    normalize_hosts,
    parse_response,
)

from .conftest import IPV4_URL, error, flooding, good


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
