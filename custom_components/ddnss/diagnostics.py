"""Diagnostics of the ddnss.de integration."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant

from .coordinator import DdnssConfigEntry, blocked_for, entry_api_domain, entry_api_server

TO_REDACT = {CONF_API_KEY, "unique_id"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: DdnssConfigEntry) -> dict[str, Any]:
    """Return diagnostics for a config entry. The update key and its hash are redacted."""
    coordinator = entry.runtime_data
    blocked = blocked_for(hass)
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "api_server": entry_api_server(entry),
        "api_domain": entry_api_domain(entry),
        "last_update_success": coordinator.last_update_success,
        "last_exception": repr(coordinator.last_exception) if coordinator.last_exception else None,
        "consecutive_failures": coordinator.failed,
        "blocked_for_seconds": blocked.total_seconds() if blocked else None,
        "families": {family: asdict(state) for family, state in coordinator.status.families.items()},
    }
