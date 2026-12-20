"""Client for the ddnss.de update API (upd.php).

This module only depends on aiohttp so it can later move into a separate library.

Protocol summary (the server answers byte-for-byte like the legacy ddnss.de system):

- ``GET /upd.php?key=<update key>&host=<fqdn[,fqdn]|all>`` updates the address records of the hosts. Without
  ``ip``/``ip6`` the server uses the sender address of the request, for its own address family only. That is why
  IPv4 goes to ``ip4.ddnss.de`` (A record only) and IPv6 to ``ip6.ddnss.de`` (AAAA record only).
- The API domain is one of a fixed list (``API_DOMAINS``): ddnss.de, or the production and staging domains of the
  rebuilt service for tests before and after a migration. The setting is either ddnss.de or "host", which takes the
  domain from the host names (``api_domain_for``); every name outside the test domains maps to ddnss.de, so the update
  key can never be sent to a foreign server.
- ``txtm=1&txt=<value>`` replaces all TXT records of the hosts (also published at ``_acme-challenge.<host>``),
  ``txtm=2`` deletes them. ``txtm=1`` updates the address of the sender as well, ``txtm=2`` leaves it alone.
- Success: HTTP 200, header ``DDNSS-Response: good`` and ``Updated N hostname.`` (``hostnames`` for N > 1) in the
  HTML body. Unchanged
  addresses answer the same way. N counts only the hosts that were found and updated: a list with one unknown
  name still answers ``good``, so the client compares N with the number of requested names.
- Errors: HTTP 200 with ``- badauth :``, ``- notfqdn :``, ``- nohost :`` or ``- badysys :`` lines in the body;
  ``DDNSS-Response`` carries the last error except ``nohost``. ``- ucount :`` (HTTP 200, no header) means the daily
  update limit of at least one requested host is reached (the other hosts of the request are updated all the same),
  ``- disabled :`` (header ``disabled``) that the account is suspended.
  HTTP 503 means the client address is blocked for a short time (anti-flooding).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import re
from typing import Literal

from aiohttp import ClientError, ClientSession, ClientSSLError, ClientTimeout

type AddressFamily = Literal["ipv4", "ipv6"]

DEFAULT_API_DOMAIN = "ddnss.de"
# The only servers an update key is ever sent to.
API_DOMAINS: tuple[str, ...] = (DEFAULT_API_DOMAIN, "ddnss-production.de", "ddnss-staging.de")
# The setting: ddnss.de, or "host" = the API domain of the host names.
API_SERVER_HOST = "host"
API_SERVERS: tuple[str, ...] = (DEFAULT_API_DOMAIN, API_SERVER_HOST)

_URL_PREFIXES: dict[AddressFamily | None, str] = {"ipv4": "ip4.", "ipv6": "ip6.", None: ""}

REQUEST_TIMEOUT = ClientTimeout(total=20)

HOST_ALL = "all"

_UPDATED_RE = re.compile(r"Updated (\d+) hostname")
_ERROR_RE = re.compile(r"- (badauth|notfqdn|nohost|badysys|ucount|disabled) :")
# What ddnss.de accepts as TXT value (packages/core/src/validation.ts, txtValue): printable ASCII, at most 255.
_TXT_RE = re.compile(r"^[\x20-\x7e]{1,255}$")
# A host label as ddnss.de accepts it, followed by at least one more label (the zone).
_HOSTNAME_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")


def update_url(family: AddressFamily | None, api_domain: str = DEFAULT_API_DOMAIN) -> str:
    """URL of upd.php for an address family (``None``: the main name, which answers on both families).

    Raise ValueError for a domain outside ``API_DOMAINS``.
    """
    if api_domain not in API_DOMAINS:
        raise ValueError("unsupported API domain")
    return f"https://{_URL_PREFIXES[family]}{api_domain}/upd.php"


class DdnssError(Exception):
    """Base error of the ddnss.de client. Messages never contain the update key."""


class MixedApiDomainsError(ValueError):
    """The host names of one entry belong to different API domains (setting "host")."""


class DdnssConnectionError(DdnssError):
    """The server could not be reached or did not answer in time."""


class DdnssCertificateError(DdnssConnectionError):
    """The TLS certificate of the server could not be verified."""


class DdnssAuthError(DdnssError):
    """The update key was rejected (badauth)."""


class DdnssInvalidHostnameError(DdnssError):
    """The host parameter is missing or invalid (notfqdn)."""


class DdnssUnknownHostError(DdnssError):
    """No host can be updated with the update key: unknown, in another account or not allowed for it (nohost)."""


class DdnssPartialUpdateError(DdnssError):
    """Only some of the requested hosts were updated: the others are unknown or not covered by the key."""

    def __init__(self, updated: int, requested: int) -> None:
        """Remember the counts."""
        super().__init__(f"Only {updated} of {requested} hosts were updated")
        self.updated = updated
        self.requested = requested


class DdnssBlockedError(DdnssError):
    """The request was refused: anti-flooding block (HTTP 503), daily update limit (ucount) or suspended account."""


class DdnssLimitError(DdnssBlockedError):
    """ucount: the daily update limit of at least one requested host is reached.

    The limit counts per host: the server still updates the other hosts of the request and does not say which host
    is at its limit. Unlike the other refusals it says nothing about the client address or the account.
    """


class DdnssResponseError(DdnssError):
    """Any other answer the client does not understand (for example HTTP 500 "911")."""


@dataclass(frozen=True, slots=True)
class UpdateResult:
    """Result of a successful update request."""

    updated_hosts: int
    """The N of "Updated N hostname.": the number of hosts of the account the request matched."""


def normalize_hosts(value: str) -> str:
    """Normalize a comma-separated host list ("all" or FQDNs). Raise ValueError if a name is invalid."""
    hosts = [part.strip().lower().rstrip(".") for part in value.split(",")]
    hosts = list(dict.fromkeys(h for h in hosts if h))
    if not hosts:
        raise ValueError("no host given")
    if HOST_ALL in hosts:
        return HOST_ALL
    for host in hosts:
        if not _HOSTNAME_RE.match(host):
            raise ValueError("invalid host name")
    return ",".join(hosts)


def api_domain_of_host(host: str) -> str:
    """API domain of a host name: the test domain it lies under, at any depth (``nas.dyn.ddnss-staging.de``).

    Every other zone (ddnss.de, dyn.ddnss.de, ddnss.ch, home-webserver.de, ...) is served by the API of ddnss.de.
    """
    name = host.strip().lower().removeprefix("*.").rstrip(".")
    for domain in API_DOMAINS:
        if domain != DEFAULT_API_DOMAIN and name.endswith(f".{domain}"):
            return domain
    return DEFAULT_API_DOMAIN


def api_domain_for(server: str, hosts: str) -> str:
    """API domain for a setting (``API_SERVERS``) and a normalized host list.

    "host" alone with "all" gives ddnss.de. Raise MixedApiDomainsError when the host names belong to different API
    domains, ValueError for an unknown setting.
    """
    if server == DEFAULT_API_DOMAIN:
        return DEFAULT_API_DOMAIN
    if server != API_SERVER_HOST:
        raise ValueError("unsupported API server")
    domains = {api_domain_of_host(host) for host in hosts.split(",") if host and host != HOST_ALL}
    if len(domains) > 1:
        raise MixedApiDomainsError("the host names belong to different API domains")
    return domains.pop() if domains else DEFAULT_API_DOMAIN


def is_valid_txt(value: str) -> bool:
    """Whether ddnss.de accepts the value as TXT record (non-empty, printable ASCII, at most 255 characters)."""
    return _TXT_RE.match(value) is not None


def parse_response(status: int, headers: Mapping[str, str], body: str) -> UpdateResult:
    """Map an upd.php answer to a result or raise the matching error."""
    if status == 503:
        raise DdnssBlockedError("ddnss.de refused the request (HTTP 503: too many requests from this address)")
    if status != 200:
        raise DdnssResponseError(f"Unexpected HTTP status {status}")
    errors = set(_ERROR_RE.findall(body))
    if "ucount" in errors:
        raise DdnssLimitError("ddnss.de refused the change of a host: its daily update limit is reached (ucount)")
    header = (headers.get("DDNSS-Response") or headers.get("ddnss-response") or "").strip().lower()
    if "disabled" in errors or header == "disabled":
        raise DdnssBlockedError("ddnss.de refused the request: the account is suspended (disabled)")
    if "badauth" in errors or header == "badauth":
        raise DdnssAuthError("The update key was rejected (badauth)")
    if "notfqdn" in errors or header == "notfqdn":
        raise DdnssInvalidHostnameError("The host name is missing or invalid (notfqdn)")
    if "nohost" in errors:
        raise DdnssUnknownHostError(
            "No host can be updated with this update key: check that it exists in the account of the key "
            "and that the key is allowed for it (nohost)"
        )
    if errors or (header and header != "good"):
        raise DdnssResponseError("Unexpected error answer")
    match = _UPDATED_RE.search(body)
    if header != "good" or match is None:
        raise DdnssResponseError("Unexpected answer")
    return UpdateResult(updated_hosts=int(match.group(1)))


async def async_update(
    session: ClientSession,
    key: str,
    hosts: str,
    *,
    family: AddressFamily | None,
    txt: str | None = None,
    clear_txt: bool = False,
    api_domain: str = DEFAULT_API_DOMAIN,
) -> UpdateResult:
    """Send one upd.php request.

    ``family`` picks the endpoint and with it the address family the server takes from the sender address
    (``None`` uses the main name of the API domain, which answers on both families). ``txt`` sets the TXT record
    (``txtm=1``), ``clear_txt`` deletes it (``txtm=2``). For an explicit host list, an answer that updated fewer
    hosts than requested raises DdnssPartialUpdateError. ``api_domain`` must be one of ``API_DOMAINS``.
    """
    url = update_url(family, api_domain)
    params = {"key": key, "host": hosts}
    if clear_txt:
        params["txtm"] = "2"
    elif txt is not None:
        params["txtm"] = "1"
        params["txt"] = txt
    try:
        async with session.get(url, params=params, timeout=REQUEST_TIMEOUT, allow_redirects=False) as resp:
            body = await resp.text(errors="replace")
            result = parse_response(resp.status, resp.headers, body)
    except ClientSSLError as err:
        # Certificate or TLS handshake problem: not a routing problem of the address family.
        host = url.split("/")[2]
        raise DdnssCertificateError(f"TLS certificate of {host} not accepted ({type(err).__name__})") from None
    except (ClientError, TimeoutError) as err:
        # Never chain or format the aiohttp error itself: some of them carry the request URL with the key.
        host = url.split("/")[2]
        raise DdnssConnectionError(f"Cannot reach {host} ({type(err).__name__})") from None
    if hosts != HOST_ALL and result.updated_hosts < (requested := len(hosts.split(","))):
        raise DdnssPartialUpdateError(result.updated_hosts, requested)
    return result
