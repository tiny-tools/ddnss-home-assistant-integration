"""Update coordinator for the ddnss.de integration."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
import time
from typing import override

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .api import (
    DEFAULT_API_DOMAIN,
    HOST_ALL,
    AddressFamily,
    DdnssAuthError,
    DdnssBlockedError,
    DdnssCertificateError,
    DdnssConnectionError,
    DdnssError,
    DdnssInvalidHostnameError,
    DdnssLimitError,
    DdnssPartialUpdateError,
    DdnssUnknownHostError,
    UpdateResult,
    api_domain_for,
    async_update,
)
from .const import (
    BACKOFF_INTERVALS,
    CONF_API_DOMAIN,
    CONF_HOSTS,
    CONF_IPV4,
    CONF_IPV6,
    CONF_UPDATE_INTERVAL,
    DEFAULT_IPV4,
    DEFAULT_IPV6,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

type DdnssConfigEntry = ConfigEntry[DdnssUpdateCoordinator]

# Minimum gap between two requests of this integration (all entries together). ddnss.de counts requests per client
# address in fixed 20 s windows and blocks the address for 60 s after the seventh. With 4.5 s at most five of our
# requests fall into one window, which leaves room for another updater behind the same address (the router, a
# script).
REQUEST_SPACING = 4.5

RESULT_GOOD = "good"
RESULT_BADAUTH = "badauth"
RESULT_NOHOST = "nohost"
RESULT_PARTIAL = "partial"
RESULT_NOTFQDN = "notfqdn"
RESULT_BLOCKED = "blocked"
RESULT_LIMIT = "limit"
RESULT_CONNECTION_ERROR = "connection_error"
RESULT_ERROR = "error"
RESULTS = [
    RESULT_GOOD,
    RESULT_BADAUTH,
    RESULT_NOHOST,
    RESULT_PARTIAL,
    RESULT_NOTFQDN,
    RESULT_BLOCKED,
    RESULT_LIMIT,
    RESULT_CONNECTION_ERROR,
    RESULT_ERROR,
]


@dataclass(slots=True)
class DdnssShared:
    """State shared by all entries: they all send from the same client address."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_request: float = 0.0
    blocked_until: datetime | None = None


DATA_SHARED: HassKey[DdnssShared] = HassKey(DOMAIN)


def get_shared(hass: HomeAssistant) -> DdnssShared:
    """Return the shared state, creating it on first use."""
    if (shared := hass.data.get(DATA_SHARED)) is None:
        shared = hass.data[DATA_SHARED] = DdnssShared()
    return shared


async def async_throttled_update(
    hass: HomeAssistant,
    key: str,
    hosts: str,
    *,
    family: AddressFamily | None,
    txt: str | None = None,
    clear_txt: bool = False,
    api_domain: str = DEFAULT_API_DOMAIN,
) -> UpdateResult:
    """Send one update request, spaced from the previous one, and remember an HTTP 503 block."""
    shared = get_shared(hass)
    async with shared.lock:
        if (wait := shared.last_request + REQUEST_SPACING - time.monotonic()) > 0:
            await asyncio.sleep(wait)
        try:
            return await async_update(
                async_get_clientsession(hass),
                key,
                hosts,
                family=family,
                txt=txt,
                clear_txt=clear_txt,
                api_domain=api_domain,
            )
        except DdnssLimitError:
            # The daily limit counts per host: it blocks neither the client address nor the other entries.
            raise
        except DdnssBlockedError:
            # Anti-flooding block or suspended account: wait at least the regular interval, in every entry.
            shared.blocked_until = dt_util.utcnow() + timedelta(minutes=DEFAULT_UPDATE_INTERVAL)
            raise
        finally:
            shared.last_request = time.monotonic()


def blocked_for(hass: HomeAssistant) -> timedelta | None:
    """Return the remaining time of a known block, if any."""
    shared = get_shared(hass)
    if shared.blocked_until is None:
        return None
    remaining = shared.blocked_until - dt_util.utcnow()
    return remaining if remaining > timedelta(0) else None


@dataclass(slots=True)
class FamilyStatus:
    """Outcome of the last update of one address family."""

    result: str | None = None
    last_attempt: datetime | None = None
    last_success: datetime | None = None
    updated_hosts: int | None = None


@dataclass(slots=True)
class DdnssStatus:
    """State the entities show."""

    families: dict[AddressFamily, FamilyStatus]

    @property
    def last_success(self) -> datetime | None:
        """Time of the last successful update of any family."""
        times = [s.last_success for s in self.families.values() if s.last_success is not None]
        return max(times, default=None)


def entry_api_server(entry: ConfigEntry) -> str:
    """API server setting of an entry: ddnss.de (also without the advanced setting) or "host"."""
    return str(entry.data.get(CONF_API_DOMAIN, DEFAULT_API_DOMAIN))


def entry_api_domain(entry: ConfigEntry) -> str:
    """API domain the requests of an entry go to. Falls back to ddnss.de if the setting cannot be resolved."""
    try:
        return api_domain_for(entry_api_server(entry), entry.data[CONF_HOSTS])
    except ValueError:
        return DEFAULT_API_DOMAIN


def enabled_families(entry: ConfigEntry) -> list[AddressFamily]:
    """Address families the entry updates, IPv4 first."""
    families: list[AddressFamily] = []
    if entry.options.get(CONF_IPV4, DEFAULT_IPV4):
        families.append("ipv4")
    if entry.options.get(CONF_IPV6, DEFAULT_IPV6):
        families.append("ipv6")
    return families


class DdnssUpdateCoordinator(DataUpdateCoordinator[DdnssStatus]):
    """Sends one update per enabled address family and interval."""

    config_entry: DdnssConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: DdnssConfigEntry) -> None:
        """Initialize the coordinator."""
        self.interval = timedelta(minutes=config_entry.options.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL))
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=self.interval,
        )
        self.families = enabled_families(config_entry)
        self.status = DdnssStatus(families={family: FamilyStatus() for family in self.families})
        self.failed = 0
        self._ipv6_unreachable = False
        # Families whose certificate error is already logged.
        self._certificate_failed: set[AddressFamily] = set()

    def _backoff_seconds(self, *, blocked: bool = False) -> float:
        delay = BACKOFF_INTERVALS[min(self.failed, len(BACKOFF_INTERVALS) - 1)]
        if blocked:
            delay = max(delay, self.interval)
        return delay.total_seconds()

    def _several_hosts(self) -> bool:
        hosts = str(self.config_entry.data[CONF_HOSTS])
        return hosts == HOST_ALL or "," in hosts

    def _failed(self, key: str, *, blocked: bool = False, err: DdnssError | None = None) -> UpdateFailed:
        retry_after = self._backoff_seconds(blocked=blocked)
        self.failed += 1
        placeholders = {"hosts": self.config_entry.data[CONF_HOSTS]}
        if isinstance(err, DdnssPartialUpdateError):
            placeholders |= {"updated": str(err.updated), "requested": str(err.requested)}
        return UpdateFailed(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders=placeholders,
            retry_after=retry_after,
        )

    def _connection_tolerated(self, family: AddressFamily, err: DdnssConnectionError, *, ipv4_ok: bool) -> bool:
        """Log a connection error once. Return True if the entry keeps working without this family."""
        hosts = self.config_entry.data[CONF_HOSTS]
        if isinstance(err, DdnssCertificateError):
            # Not a connectivity problem: the server presented a certificate Home Assistant does not accept.
            if family not in self._certificate_failed:
                _LOGGER.warning("Updating %s failed: %s", hosts, err)
                self._certificate_failed.add(family)
        elif family == "ipv6" and ipv4_ok and not self._ipv6_unreachable:
            # IPv4 worked, so Home Assistant most likely has no IPv6 connectivity.
            _LOGGER.warning(
                "ddnss.de could not be reached over IPv6 for %s, only the IPv4 address is updated: %s", hosts, err
            )
            self._ipv6_unreachable = True
        # Keep IPv4 running when only IPv6 fails.
        return family == "ipv6" and ipv4_ok

    def _succeeded(self, family: AddressFamily, state: FamilyStatus, result: UpdateResult) -> None:
        state.result = RESULT_GOOD
        state.last_success = state.last_attempt
        state.updated_hosts = result.updated_hosts
        self._certificate_failed.discard(family)
        if family == "ipv6" and self._ipv6_unreachable:
            _LOGGER.info("ddnss.de is reachable over IPv6 again for %s", self.config_entry.data[CONF_HOSTS])
            self._ipv6_unreachable = False

    @override
    async def _async_update_data(self) -> DdnssStatus:
        """Update the hosts for each enabled address family."""
        if blocked_for(self.hass) is not None:
            # Known block: do not send anything until it is over.
            raise self._failed("blocked", blocked=True)

        failure: tuple[str, DdnssError] | None = None
        ipv4_ok = False
        for family in self.families:
            state = self.status.families[family]
            state.last_attempt = dt_util.utcnow()
            try:
                result = await async_throttled_update(
                    self.hass,
                    self.config_entry.data[CONF_API_KEY],
                    self.config_entry.data[CONF_HOSTS],
                    family=family,
                    api_domain=entry_api_domain(self.config_entry),
                )
            except DdnssAuthError as err:
                state.result = RESULT_BADAUTH
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN,
                    translation_key="invalid_auth",
                    translation_placeholders={"hosts": self.config_entry.data[CONF_HOSTS]},
                ) from err
            except DdnssLimitError as err:
                state.result = RESULT_LIMIT
                if self._several_hosts():
                    # The other hosts were updated in this request: keep going with the next family and the regular
                    # interval, the host at its limit answers nochg again once the address no longer changes.
                    failure = failure or ("limit_partial", err)
                    continue
                raise self._failed("limit", blocked=True) from err
            except DdnssBlockedError as err:
                state.result = RESULT_BLOCKED
                raise self._failed("blocked", blocked=True) from err
            except DdnssConnectionError as err:
                state.result = RESULT_CONNECTION_ERROR
                if not self._connection_tolerated(family, err, ipv4_ok=ipv4_ok):
                    failure = failure or ("connection_error", err)
                continue
            except DdnssPartialUpdateError as err:
                # Some names are unknown or not covered by the key; the others were updated. Keep going with the
                # next family so they stay current, but report the problem.
                state.result = RESULT_PARTIAL
                state.updated_hosts = err.updated
                failure = failure or ("partial_update", err)
                continue
            except DdnssUnknownHostError as err:
                state.result = RESULT_NOHOST
                failure = ("unknown_host", err)
                break
            except DdnssInvalidHostnameError as err:
                state.result = RESULT_NOTFQDN
                failure = ("invalid_hostname", err)
                break
            except DdnssError as err:
                state.result = RESULT_ERROR
                failure = ("update_failed", err)
                break
            self._succeeded(family, state, result)
            ipv4_ok = ipv4_ok or family == "ipv4"

        if failure is not None:
            raise self._failed(failure[0], err=failure[1]) from failure[1]
        self.failed = 0
        return self.status
