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
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    HOST_ALL,
    DdnssAuthError,
    DdnssBlockedError,
    DdnssConnectionError,
    DdnssError,
    DdnssInvalidHostnameError,
    DdnssPartialUpdateError,
    DdnssUnknownHostError,
    normalize_hosts,
)
from .const import (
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
from .coordinator import async_throttled_update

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
    }
)
STEP_RECONFIGURE_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Secret(probatio.Required(CONF_API_KEY)): KEY_SELECTOR,
        probatio.Required(CONF_HOSTS): HOSTS_SELECTOR,
    }
)
STEP_REAUTH_DATA_SCHEMA = probatio.Schema({probatio.Secret(probatio.Required(CONF_API_KEY)): KEY_SELECTOR})
OPTIONS_SCHEMA = probatio.Schema(OPTIONS_FIELDS)


def key_unique_id(key: str) -> str:
    """Unique id of an entry: a hash of the update key, never the key itself."""
    return hashlib.sha256(key.strip().encode()).hexdigest()


def entry_title(hosts: str) -> str:
    """Title of an entry."""
    return "ddnss.de" if hosts == HOST_ALL else hosts


def options_from_input(user_input: Mapping[str, Any]) -> dict[str, Any]:
    """Options part of a form."""
    return {
        CONF_IPV4: bool(user_input[CONF_IPV4]),
        CONF_IPV6: bool(user_input[CONF_IPV6]),
        CONF_UPDATE_INTERVAL: int(user_input[CONF_UPDATE_INTERVAL]),
    }


async def async_validate(hass: HomeAssistant, key: str, hosts: str, *, ipv4: bool) -> str | None:
    """Send one real update. Return a form error key or None.

    The test goes over IPv4 when IPv4 is enabled, otherwise over IPv6, so it also updates the first record.
    """
    try:
        await async_throttled_update(hass, key, hosts, family="ipv4" if ipv4 else "ipv6")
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
            try:
                hosts = normalize_hosts(user_input[CONF_HOSTS])
            except ValueError:
                errors[CONF_HOSTS] = "invalid_hostname"
            else:
                if not (options[CONF_IPV4] or options[CONF_IPV6]):
                    errors["base"] = "no_family"
                else:
                    await self.async_set_unique_id(key_unique_id(key))
                    self._abort_if_unique_id_configured()
                    if error := await async_validate(self.hass, key, hosts, ipv4=options[CONF_IPV4]):
                        errors["base"] = error
                    else:
                        return self.async_create_entry(
                            title=entry_title(hosts),
                            data={CONF_API_KEY: key, CONF_HOSTS: hosts},
                            options=options,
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
            result = await self._async_change_key(entry, key, entry.data[CONF_HOSTS], errors)
            if result is not None:
                return result
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_DATA_SCHEMA,
            errors=errors,
            description_placeholders={"name": entry.title, "url": CONTROL_CENTER_URL},
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the update key or the host names."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            key = user_input[CONF_API_KEY].strip()
            try:
                hosts = normalize_hosts(user_input[CONF_HOSTS])
            except ValueError:
                errors[CONF_HOSTS] = "invalid_hostname"
            else:
                result = await self._async_change_key(entry, key, hosts, errors)
                if result is not None:
                    return result
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_RECONFIGURE_DATA_SCHEMA, {CONF_HOSTS: entry.data[CONF_HOSTS]}
            ),
            errors=errors,
            description_placeholders={"name": entry.title},
        )

    async def _async_change_key(
        self, entry: ConfigEntry, key: str, hosts: str, errors: dict[str, str]
    ) -> ConfigFlowResult | None:
        """Validate a new key and host list for an existing entry and store them."""
        unique_id = key_unique_id(key)
        if any(
            other.unique_id == unique_id and other.entry_id != entry.entry_id
            for other in self._async_current_entries(include_ignore=False)
        ):
            return self.async_abort(reason="already_configured")
        if error := await async_validate(self.hass, key, hosts, ipv4=entry.options.get(CONF_IPV4, DEFAULT_IPV4)):
            errors["base"] = error
            return None
        return self.async_update_reload_and_abort(
            entry,
            unique_id=unique_id,
            title=entry_title(hosts) if self.source != SOURCE_REAUTH else entry.title,
            data_updates={CONF_API_KEY: key, CONF_HOSTS: hosts},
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
