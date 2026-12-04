"""Fixtures for the ddnss.de tests."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.ddnss.config_flow import key_unique_id
from custom_components.ddnss.const import CONF_HOSTS, CONF_IPV4, CONF_IPV6, CONF_UPDATE_INTERVAL, DOMAIN

# Made-up test data: a documentation-style host and a fake key.
TEST_KEY = "0123456789abcdef0123456789abcdef"
TEST_HOST = "nas-zuhause.ddnss.de"

IPV4_URL = "https://ip4.ddnss.de/upd.php"
IPV6_URL = "https://ip6.ddnss.de/upd.php"
MAIN_URL = "https://ddnss.de/upd.php"
# The rebuilt service under its temporary production domain (advanced setting "API domain").
PRODUCTION_IPV4_URL = "https://ip4.ddnss-production.de/upd.php"
PRODUCTION_IPV6_URL = "https://ip6.ddnss-production.de/upd.php"

# Shape of the legacy answers (packages/update-api/src/legacy-format.ts in the ddnss.de repository).
_PAGE = (
    '<head>\n<meta name="robots" content="noindex">\n'
    "<title>DDNSS - Kostenloser DynDNS Service : Re-ProutDNS v5.01v</title>\n</head>\n<body>\n"
    '<p><font face="Verdana" size="2"></font></p>\n{content}\n</body>\n'
)
_ERRORS = {
    "badauth": (
        "- badauth : Die Authorisation ist fehlgeschlagen. Die Parameter username und/oder password sind falsch."
    ),
    "notfqdn": "- notfqdn : Hostname fehlt oder ist falsch.",
    "nohost": "- nohost : The specified hostname does not exist.",
    "ucount": "- ucount : Maximum update count reached.",
    "disabled": "- disabled : Invalid username or password.  Authentication failed.",
}


def good(count: int = 1) -> dict:
    """Mock arguments of a successful answer."""
    return {
        "text": _PAGE.format(
            content=f'<p><font face="Verdana" size="2">Updated {count} hostname{"s" if count > 1 else ""}.</font></p>'
        ),
        "headers": {
            "DDNSS-Response": "good",
            "DDNSS-Message": "Your hostname has been updated.",
            "Content-Type": "text/html; charset=UTF-8",
        },
    }


def error(code: str) -> dict:
    """Mock arguments of an upd.php error answer."""
    body = _PAGE.format(
        content='<p><font face="Verdana" size="2">Error Occurred While Processing Request :</font></p>\n'
        f'<blockquote><font face="Verdana" size="2">{_ERRORS[code]}</font></blockquote>'
    )
    headers = {"Content-Type": "text/html; charset=UTF-8"}
    if code not in ("nohost", "ucount"):
        headers["DDNSS-Response"] = code
    return {"text": body, "headers": headers}


def flooding() -> dict:
    """Mock arguments of the anti-flooding answer."""
    return {
        "status": 503,
        "text": "Sie wurden für kurze Zeit gesperrt, grund: flooding (too many requests).",
        "headers": {"Content-Type": "text/html; charset=UTF-8"},
    }


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load the integration from custom_components."""


@pytest.fixture(autouse=True)
def no_request_spacing() -> Generator[None]:
    """Do not wait between requests in tests."""
    with patch("custom_components.ddnss.coordinator.REQUEST_SPACING", 0):
        yield


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """A configured entry with both address families."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=TEST_HOST,
        unique_id=key_unique_id(TEST_KEY),
        data={"api_key": TEST_KEY, CONF_HOSTS: TEST_HOST},
        options={CONF_IPV4: True, CONF_IPV6: True, CONF_UPDATE_INTERVAL: 5},
    )


def query(aioclient_mock: AiohttpClientMocker, index: int) -> dict[str, str]:
    """Query parameters of a recorded request."""
    return dict(aioclient_mock.mock_calls[index][1].query)
