"""Config flow for the ddnss.de integration."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import logging
from typing import Any, override

import probatio

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    API_SERVER_HOST,
    DEFAULT_API_DOMAIN,
    HOST_ALL,
    DdnssAuthError,
    DdnssBlockedError,
    DdnssConnectionError,
    DdnssError,
    DdnssInvalidHostnameError,
    DdnssPartialUpdateError,
    DdnssUnknownHostError,
    MixedApiDomainsError,
    api_domain_for,
    normalize_hosts,
)
from .const import (
    CONF_ADVANCED,
    CONF_API_DOMAIN,
    CONF_HOSTS,
    CONF_IPV4,
    CONF_IPV6,
    CONF_UPDATE_INTERVAL,
    CONTROL_CENTER_URL,
    DEFAULT_IPV4,
    DEFAULT_IPV6,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    MAX_UPDATE_INTERVAL,
    MIN_UPDATE_INTERVAL,
)
from .coordinator import async_throttled_update, entry_api_server

_LOGGER = logging.getLogger(__name__)

KEY_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password"))
HOSTS_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT))
INTERVAL_SELECTOR = NumberSelector(
    NumberSelectorConfig(
        min=MIN_UPDATE_INTERVAL,
        max=MAX_UPDATE_INTERVAL,
        step=1,
        mode=NumberSelectorMode.BOX,
        unit_of_measurement="min",
    )
)

# Two fixed choices, never free text: ddnss.de, or "host", which maps the host names to ddnss.de or one of its test
# domains (api.api_domain_for). The update key must not be sent to any other server. The form values are slugs,
# because selector option keys are translation keys (no dots); the entry stores the setting as before.
SELECTOR_DEFAULT = "default"
_SERVER_BY_SELECTOR: dict[str, str] = {SELECTOR_DEFAULT: DEFAULT_API_DOMAIN, API_SERVER_HOST: API_SERVER_HOST}
API_DOMAIN_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=list(_SERVER_BY_SELECTOR), mode=SelectSelectorMode.DROPDOWN, translation_key=CONF_API_DOMAIN
    )
)
# A collapsed section: the API server is only for tests before and after migrations. Home Assistant no longer has
# an advanced mode for flows (show_advanced_options always returns True and is deprecated), so a collapsed section
# is the way to keep the setting out of sight.
ADVANCED_FIELDS: dict[Any, Any] = {
    probatio.Optional(CONF_ADVANCED): section(
        probatio.Schema({probatio.Required(CONF_API_DOMAIN, default=SELECTOR_DEFAULT): API_DOMAIN_SELECTOR}),
        {"collapsed": True},
    ),
}

OPTIONS_FIELDS: dict[Any, Any] = {
    probatio.Required(CONF_IPV4, default=DEFAULT_IPV4): BooleanSelector(),
    probatio.Required(CONF_IPV6, default=DEFAULT_IPV6): BooleanSelector(),
    probatio.Required(CONF_UPDATE_INTERVAL, default=DEFAULT_UPDATE_INTERVAL): INTERVAL_SELECTOR,
}

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Secret(probatio.Required(CONF_API_KEY)): KEY_SELECTOR,
        probatio.Required(CONF_HOSTS): HOSTS_SELECTOR,
        **OPTIONS_FIELDS,
        **ADVANCED_FIELDS,
    }
)
STEP_RECONFIGURE_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Secret(probatio.Required(CONF_API_KEY)): KEY_SELECTOR,
        probatio.Required(CONF_HOSTS): HOSTS_SELECTOR,
        **ADVANCED_FIELDS,
    }
)
STEP_REAUTH_DATA_SCHEMA = probatio.Schema({probatio.Secret(probatio.Required(CONF_API_KEY)): KEY_SELECTOR})
OPTIONS_SCHEMA = probatio.Schema(OPTIONS_FIELDS)


def key_unique_id(key: str, api_domain: str = DEFAULT_API_DOMAIN) -> str:
    """Unique id of an entry: a hash of the update key, never the key itself.

    For a test domain the domain is part of the hash, so the same key can be configured for ddnss.de and for a
    test domain at the same time.
    """
    value = key.strip() if api_domain == DEFAULT_API_DOMAIN else f"{api_domain}:{key.strip()}"
    return hashlib.sha256(value.encode()).hexdigest()


def entry_title(hosts: str, api_domain: str = DEFAULT_API_DOMAIN) -> str:
    """Title of an entry. A test domain is named in the title."""
    if hosts == HOST_ALL:
        return api_domain
    return hosts if api_domain == DEFAULT_API_DOMAIN else f"{hosts} ({api_domain})"


def api_server_from_input(user_input: Mapping[str, Any], default: str) -> str:
    """API server setting (``API_SERVERS``) of a form; ``default`` when the section was not sent.

    Raise ValueError for other values.
    """
    value = (user_input.get(CONF_ADVANCED) or {}).get(CONF_API_DOMAIN)
    if value is None:
        return default
    if (server := _SERVER_BY_SELECTOR.get(str(value))) is None:
        raise ValueError("unsupported API server")
    return server


def selector_value(server: str) -> str:
    """Form value of an API server setting."""
    return API_SERVER_HOST if server == API_SERVER_HOST else SELECTOR_DEFAULT


def entry_data(key: str, hosts: str, server: str) -> dict[str, Any]:
    """Data of an entry. The setting is stored only when it differs from ddnss.de, so regular entries look as before."""
    data: dict[str, Any] = {CONF_API_KEY: key, CONF_HOSTS: hosts}
    if server != DEFAULT_API_DOMAIN:
        data[CONF_API_DOMAIN] = server
    return data


def options_from_input(user_input: Mapping[str, Any]) -> dict[str, Any]:
    """Options part of a form."""
    return {
        CONF_IPV4: bool(user_input[CONF_IPV4]),
        CONF_IPV6: bool(user_input[CONF_IPV6]),
        CONF_UPDATE_INTERVAL: int(user_input[CONF_UPDATE_INTERVAL]),
    }


async def async_validate(
    hass: HomeAssistant, key: str, hosts: str, *, ipv4: bool, api_domain: str = DEFAULT_API_DOMAIN
) -> str | None:
    """Send one real update. Return a form error key or None.

    The test goes over IPv4 when IPv4 is enabled, otherwise over IPv6, so it also updates the first record.
    """
    try:
        await async_throttled_update(hass, key, hosts, family="ipv4" if ipv4 else "ipv6", api_domain=api_domain)
    except DdnssAuthError:
        return "invalid_auth"
    except DdnssUnknownHostError:
        return "unknown_host"
    except DdnssPartialUpdateError:
        # The known hosts were updated; the form asks to correct the list.
        return "partial_host"
    except DdnssInvalidHostnameError:
        return "invalid_hostname"
    except DdnssBlockedError:
        return "blocked"
    except DdnssConnectionError as err:
        _LOGGER.debug("Cannot connect: %s", err)
        return "cannot_connect"
    except DdnssError as err:
        _LOGGER.debug("Update failed: %s", err)
        return "update_failed"
    except Exception:
        _LOGGER.exception("Unexpected exception")
        return "unknown"
    return None


class DdnssConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for ddnss.de."""

    VERSION = 1
    # 1.2: the API setting is "ddnss.de" or "host" instead of a domain (migration in __init__.py).
    MINOR_VERSION = 2

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> DdnssOptionsFlow:
        """Create the options flow."""
        return DdnssOptionsFlow()

    @override
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            key = user_input[CONF_API_KEY].strip()
            options = options_from_input(user_input)
            server = api_server_from_input(user_input, DEFAULT_API_DOMAIN)
            try:
                hosts = normalize_hosts(user_input[CONF_HOSTS])
                domain = api_domain_for(server, hosts)
            except MixedApiDomainsError:
                errors[CONF_HOSTS] = "mixed_domains"
            except ValueError:
                errors[CONF_HOSTS] = "invalid_hostname"
            else:
                if not (options[CONF_IPV4] or options[CONF_IPV6]):
                    errors["base"] = "no_family"
                else:
                    await self.async_set_unique_id(key_unique_id(key, domain))
                    self._abort_if_unique_id_configured()
                    if error := await async_validate(self.hass, key, hosts, ipv4=options[CONF_IPV4], api_domain=domain):
                        errors["base"] = error
                    else:
                        return self.async_create_entry(
                            title=entry_title(hosts, domain), data=entry_data(key, hosts, server), options=options
                        )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA,
                {k: v for k, v in (user_input or {}).items() if k != CONF_API_KEY},
            ),
            errors=errors,
            description_placeholders={"url": CONTROL_CENTER_URL},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start reauthentication after ddnss.de rejected the update key."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for a new update key."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            key = user_input[CONF_API_KEY].strip()
            result = await self._async_change_key(entry, key, entry.data[CONF_HOSTS], entry_api_server(entry), errors)
            if result is not None:
                return result
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_DATA_SCHEMA,
            errors=errors,
            description_placeholders={"name": entry.title, "url": CONTROL_CENTER_URL},
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the update key, the host names or the API server."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            key = user_input[CONF_API_KEY].strip()
            server = api_server_from_input(user_input, entry_api_server(entry))
            try:
                hosts = normalize_hosts(user_input[CONF_HOSTS])
            except ValueError:
                errors[CONF_HOSTS] = "invalid_hostname"
            else:
                result = await self._async_change_key(entry, key, hosts, server, errors)
                if result is not None:
                    return result
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_RECONFIGURE_DATA_SCHEMA,
                {
                    CONF_HOSTS: entry.data[CONF_HOSTS],
                    CONF_ADVANCED: {CONF_API_DOMAIN: selector_value(entry_api_server(entry))},
                },
            ),
            errors=errors,
            description_placeholders={"name": entry.title},
        )

    async def _async_change_key(
        self, entry: ConfigEntry, key: str, hosts: str, server: str, errors: dict[str, str]
    ) -> ConfigFlowResult | None:
        """Validate a new key, host list and API server for an existing entry and store them."""
        try:
            domain = api_domain_for(server, hosts)
        except MixedApiDomainsError:
            # The reauth form has no host field, so the error goes to the form there.
            errors[CONF_HOSTS if self.source != SOURCE_REAUTH else "base"] = "mixed_domains"
            return None
        unique_id = key_unique_id(key, domain)
        if any(
            other.unique_id == unique_id and other.entry_id != entry.entry_id
            for other in self._async_current_entries(include_ignore=False)
        ):
            return self.async_abort(reason="already_configured")
        if error := await async_validate(
            self.hass, key, hosts, ipv4=entry.options.get(CONF_IPV4, DEFAULT_IPV4), api_domain=domain
        ):
            errors["base"] = error
            return None
        data = {k: v for k, v in entry.data.items() if k != CONF_API_DOMAIN} | entry_data(key, hosts, server)
        return self.async_update_reload_and_abort(
            entry,
            unique_id=unique_id,
            title=entry_title(hosts, domain) if self.source != SOURCE_REAUTH else entry.title,
            data=data,
        )


class DdnssOptionsFlow(OptionsFlowWithReload):
    """Address families and update interval."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            options = options_from_input(user_input)
            if options[CONF_IPV4] or options[CONF_IPV6]:
                return self.async_create_entry(data=options)
            errors["base"] = "no_family"
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(OPTIONS_SCHEMA, user_input or self.config_entry.options),
            errors=errors,
        )
