"""Actions of the ddnss.de integration."""

from __future__ import annotations

import probatio

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, service
from homeassistant.helpers.update_coordinator import UpdateFailed

from .api import (
    HOST_ALL,
    DdnssAuthError,
    DdnssBlockedError,
    DdnssConnectionError,
    DdnssError,
    DdnssInvalidHostnameError,
    DdnssLimitError,
    DdnssPartialUpdateError,
    DdnssUnknownHostError,
    is_valid_txt,
    normalize_hosts,
)
from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_HOSTNAME,
    ATTR_TXT,
    CONF_HOSTS,
    DOMAIN,
    SERVICE_CLEAR_TXT,
    SERVICE_SET_TXT,
    SERVICE_UPDATE,
)
from .coordinator import DdnssConfigEntry, async_throttled_update, blocked_for, enabled_families, entry_api_domain

_TARGET_FIELDS = {
    probatio.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    probatio.Optional(ATTR_HOSTNAME): cv.string,
}
SERVICE_SET_TXT_SCHEMA = probatio.Schema({**_TARGET_FIELDS, probatio.Required(ATTR_TXT): cv.string})
SERVICE_CLEAR_TXT_SCHEMA = probatio.Schema(_TARGET_FIELDS)
SERVICE_UPDATE_SCHEMA = probatio.Schema({probatio.Required(ATTR_CONFIG_ENTRY_ID): cv.string})


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions."""
    hass.services.async_register(DOMAIN, SERVICE_SET_TXT, async_set_txt, schema=SERVICE_SET_TXT_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_CLEAR_TXT, async_clear_txt, schema=SERVICE_CLEAR_TXT_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_UPDATE, async_force_update, schema=SERVICE_UPDATE_SCHEMA)


def _loaded_entries(hass: HomeAssistant) -> list[DdnssConfigEntry]:
    return [e for e in hass.config_entries.async_entries(DOMAIN) if e.state is ConfigEntryState.LOADED]


def _covers(entry: DdnssConfigEntry, names: set[str]) -> bool:
    hosts = entry.data[CONF_HOSTS]
    return hosts == HOST_ALL or names <= set(hosts.split(","))


def _resolve_entry(hass: HomeAssistant, entry_id: str | None, hostname: str | None) -> DdnssConfigEntry:
    """Find the entry by id, or the one entry whose host list covers the host name.

    An entry given by id must cover the host name as well: the request also points the address records of the
    named hosts at Home Assistant, so a host the entry does not manage must not be touched.
    """
    if entry_id:
        entry: DdnssConfigEntry = service.async_get_config_entry(hass, DOMAIN, entry_id)
        if hostname and not _covers(entry, set(hostname.split(","))):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="host_not_in_entry",
                translation_placeholders={"hostname": hostname, "entry": entry.title},
            )
        return entry
    if not hostname:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="entry_or_hostname_required")
    names = set(hostname.split(","))
    listed = [e for e in _loaded_entries(hass) if names <= set(e.data[CONF_HOSTS].split(","))]
    candidates = listed or [e for e in _loaded_entries(hass) if e.data[CONF_HOSTS] == HOST_ALL]
    if len(candidates) != 1:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_found",
            translation_placeholders={"hostname": hostname},
        )
    return candidates[0]


def _txt_target(call: ServiceCall) -> tuple[DdnssConfigEntry, str]:
    """Entry and host list of a TXT action.

    Without a host name only an entry with exactly one host is accepted: txtm=1 and txtm=2 replace or delete every
    TXT value of each named host, so an entry with several hosts or "all" would wipe the TXT records of all of them.
    """
    hostname: str | None = call.data.get(ATTR_HOSTNAME)
    if hostname:
        try:
            hostname = normalize_hosts(hostname)
        except ValueError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_hostname",
                translation_placeholders={"hosts": hostname},
            ) from err
        if hostname == HOST_ALL:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_hostname",
                translation_placeholders={"hosts": hostname},
            )
    entry = _resolve_entry(call.hass, call.data.get(ATTR_CONFIG_ENTRY_ID), hostname)
    if hostname:
        return entry, hostname
    hosts = entry.data[CONF_HOSTS]
    if hosts == HOST_ALL or "," in hosts:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="hostname_required",
            translation_placeholders={"entry": entry.title},
        )
    return entry, hosts


def _error(err: DdnssError, hosts: str) -> HomeAssistantError:
    key = "update_failed"
    placeholders = {"hosts": hosts}
    if isinstance(err, DdnssAuthError):
        key = "invalid_auth"
    elif isinstance(err, DdnssLimitError):
        key = "limit"
    elif isinstance(err, DdnssBlockedError):
        key = "blocked"
    elif isinstance(err, DdnssConnectionError):
        key = "connection_error"
    elif isinstance(err, DdnssUnknownHostError):
        key = "unknown_host"
    elif isinstance(err, DdnssPartialUpdateError):
        key = "partial_update"
        placeholders |= {"updated": str(err.updated), "requested": str(err.requested)}
    elif isinstance(err, DdnssInvalidHostnameError):
        key = "invalid_hostname"
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=key, translation_placeholders=placeholders)


async def _async_txt_request(
    call: ServiceCall, entry: DdnssConfigEntry, hosts: str, *, txt: str | None, clear_txt: bool
) -> None:
    """Send a TXT request over the first enabled address family of the entry.

    upd.php always updates the address record of the sender as well, so the request goes where the entry's own
    updates go.
    """
    if blocked_for(call.hass) is not None:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="blocked", translation_placeholders={"hosts": hosts}
        )
    try:
        await async_throttled_update(
            call.hass,
            entry.data[CONF_API_KEY],
            hosts,
            family=enabled_families(entry)[0],
            txt=txt,
            clear_txt=clear_txt,
            api_domain=entry_api_domain(entry),
        )
    except DdnssAuthError as err:
        entry.async_start_reauth(call.hass)
        raise _error(err, hosts) from err
    except DdnssError as err:
        raise _error(err, hosts) from err


async def async_set_txt(call: ServiceCall) -> None:
    """Set the TXT record of a host (txtm=1).

    ddnss.de keeps one TXT value per host, replaces any earlier value and also publishes it at
    _acme-challenge.<host> (DNS-01).
    """
    txt: str = call.data[ATTR_TXT]
    if not is_valid_txt(txt):
        # ddnss.de would answer badtxt per host, which the legacy format reports as nohost.
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_txt")
    entry, hosts = _txt_target(call)
    await _async_txt_request(call, entry, hosts, txt=txt, clear_txt=False)


async def async_clear_txt(call: ServiceCall) -> None:
    """Delete the TXT record of a host (txtm=2)."""
    entry, hosts = _txt_target(call)
    await _async_txt_request(call, entry, hosts, txt=None, clear_txt=True)


async def async_force_update(call: ServiceCall) -> None:
    """Update the addresses now instead of waiting for the next interval."""
    entry: DdnssConfigEntry = service.async_get_config_entry(call.hass, DOMAIN, call.data[ATTR_CONFIG_ENTRY_ID])
    coordinator = entry.runtime_data
    # The debouncer allows at most one refresh every ten seconds, which keeps repeated calls below the
    # anti-flooding limit of ddnss.de.
    await coordinator.async_request_refresh()
    if not coordinator.last_update_success:
        err = coordinator.last_exception
        if isinstance(err, (UpdateFailed, ConfigEntryAuthFailed)) and err.translation_key:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=err.translation_key,
                translation_placeholders=err.translation_placeholders,
            ) from err
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="update_failed",
            translation_placeholders={"hosts": entry.data[CONF_HOSTS]},
        )
