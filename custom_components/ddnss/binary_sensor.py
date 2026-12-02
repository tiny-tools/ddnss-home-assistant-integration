"""Binary sensor of the ddnss.de integration: a problem with the last update."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import DdnssConfigEntry, DdnssUpdateCoordinator
from .entity import DdnssEntity

# The entities only read coordinator state.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DdnssConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensor."""
    async_add_entities([DdnssProblemSensor(entry.runtime_data)])


class DdnssProblemSensor(DdnssEntity, BinarySensorEntity):
    """On while the last update of the entry failed."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_translation_key = "update_problem"

    def __init__(self, coordinator: DdnssUpdateCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, "update_problem")

    @property
    def is_on(self) -> bool:
        """Return true if the last update failed."""
        return not self.coordinator.last_update_success
