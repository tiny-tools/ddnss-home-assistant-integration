"""The ddnss.de integration: keeps ddnss.de host names pointed at the Home Assistant connection."""

from __future__ import annotations

import logging

from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .api import API_DOMAINS, API_SERVER_HOST, DEFAULT_API_DOMAIN, MixedApiDomainsError, api_domain_for
from .config_flow import entry_title, key_unique_id
from .const import CONF_API_DOMAIN, CONF_HOSTS, DOMAIN
from .coordinator import DdnssConfigEntry, DdnssUpdateCoordinator, entry_api_server
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions once for all entries."""
    async_setup_services(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: DdnssConfigEntry) -> bool:
    """Migrate an entry to the current version.

    1.1 to 1.2: the advanced setting held a domain (ddnss.de, ddnss-production.de or ddnss-staging.de); now it is
    ddnss.de or "host", which takes the domain from the host names. A stored test domain becomes "host".
    """
    if entry.version > 1:
        return False
    if entry.minor_version < 2:
        data = dict(entry.data)
        old = data.pop(CONF_API_DOMAIN, None)
        if old not in API_DOMAINS or old == DEFAULT_API_DOMAIN:
            # Nothing or ddnss.de stored: the default, which is not stored. Title and unique id stay (the title may
            # have been changed by the user).
            hass.config_entries.async_update_entry(entry, data=data, minor_version=2)
            return True

        data[CONF_API_DOMAIN] = API_SERVER_HOST
        try:
            domain = api_domain_for(API_SERVER_HOST, data[CONF_HOSTS])
        except MixedApiDomainsError:
            # Host names from different API domains: migrated, but setup refuses the entry until it is reconfigured.
            _LOGGER.warning(
                "The ddnss.de entry %s used the API domain %s, but its host names belong to different API domains. "
                "Please reconfigure the entry",
                entry.title,
                old,
            )
            hass.config_entries.async_update_entry(entry, data=data, minor_version=2)
            return True

        unique_id = key_unique_id(data[CONF_API_KEY], domain)
        other = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, unique_id)
        if other is not None and other.entry_id != entry.entry_id:
            # The same key is already configured for that domain: migrating would duplicate every request. The entry
            # stays on 1.1 and does not load; the log says to delete it.
            _LOGGER.error(
                "The ddnss.de entry %s used the API domain %s; with the new setting its host names go to %s, where "
                "the entry %s already uses the same update key. Please delete %s",
                entry.title,
                old,
                domain,
                other.title,
                entry.title,
            )
            return False
        if domain != old:
            _LOGGER.warning(
                "The ddnss.de entry %s used the API domain %s; its host names now go to %s. "
                "Reconfigure the entry if that is not intended",
                entry.title,
                old,
                domain,
            )
        hass.config_entries.async_update_entry(
            entry,
            data=data,
            minor_version=2,
            unique_id=unique_id,
            title=entry_title(data[CONF_HOSTS], domain),
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: DdnssConfigEntry) -> bool:
    """Set up ddnss.de from a config entry."""
    try:
        api_domain_for(entry_api_server(entry), entry.data[CONF_HOSTS])
    except MixedApiDomainsError as err:
        # Possible only for entries migrated from 1.1; reconfigure fixes it.
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="mixed_domains", translation_placeholders={"entry": entry.title}
        ) from err
    coordinator = DdnssUpdateCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    # Keep the updates running even when every entity of the entry is disabled.
    entry.async_on_unload(coordinator.async_add_listener(lambda: None))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: DdnssConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
