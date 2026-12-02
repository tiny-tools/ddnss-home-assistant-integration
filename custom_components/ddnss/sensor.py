"""Sensors of the ddnss.de integration: time of the last update and result per address family."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import AddressFamily
from .const import DOMAIN
from .coordinator import RESULTS, DdnssConfigEntry, DdnssStatus, DdnssUpdateCoordinator
from .entity import DdnssEntity

# The entities only read coordinator state.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class DdnssSensorEntityDescription(SensorEntityDescription):
    """Describes a ddnss.de sensor."""

    value_fn: Callable[[DdnssStatus], datetime | str | None]
    attributes_fn: Callable[[DdnssStatus], dict[str, Any]] | None = None
    family: AddressFamily | None = None


def _family_description(family: AddressFamily) -> DdnssSensorEntityDescription:
    return DdnssSensorEntityDescription(
        key=f"{family}_result",
        translation_key=f"{family}_result",
        device_class=SensorDeviceClass.ENUM,
        options=RESULTS,
        entity_category=EntityCategory.DIAGNOSTIC,
        family=family,
        value_fn=lambda status: status.families[family].result,
        attributes_fn=lambda status: {
            "last_attempt": status.families[family].last_attempt,
            "last_success": status.families[family].last_success,
            "updated_hosts": status.families[family].updated_hosts,
        },
    )


SENSORS: tuple[DdnssSensorEntityDescription, ...] = (
    DdnssSensorEntityDescription(
        key="last_update",
        translation_key="last_update",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda status: status.last_success,
    ),
    _family_description("ipv4"),
    _family_description("ipv6"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DdnssConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors; the result sensors only for the enabled address families."""
    coordinator = entry.runtime_data
    # A family turned off in the options loses its result sensor; remove it from the registry instead of leaving
    # an orphaned "no longer provided" entity behind.
    registry = er.async_get(hass)
    for description in SENSORS:
        if description.family is None or description.family in coordinator.families:
            continue
        unique_id = f"{entry.entry_id}_{description.key}"
        if entity_id := registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, unique_id):
            registry.async_remove(entity_id)
    async_add_entities(
        DdnssSensor(coordinator, description)
        for description in SENSORS
        if description.family is None or description.family in coordinator.families
    )


class DdnssSensor(DdnssEntity, SensorEntity):
    """A ddnss.de sensor."""

    entity_description: DdnssSensorEntityDescription

    def __init__(self, coordinator: DdnssUpdateCoordinator, description: DdnssSensorEntityDescription) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> datetime | str | None:
        """Return the state."""
        return self.entity_description.value_fn(self.coordinator.status)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the attributes of the result sensors."""
        if self.entity_description.attributes_fn is None:
            return None
        return self.entity_description.attributes_fn(self.coordinator.status)
