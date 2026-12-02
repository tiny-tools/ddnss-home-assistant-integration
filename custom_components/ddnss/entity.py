"""Base entity of the ddnss.de integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONTROL_CENTER_URL, DOMAIN
from .coordinator import DdnssUpdateCoordinator


class DdnssEntity(CoordinatorEntity[DdnssUpdateCoordinator]):
    """An entity of one ddnss.de entry, grouped under one service device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: DdnssUpdateCoordinator, key: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="ddnss.de",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=CONTROL_CENTER_URL,
        )

    @property
    def available(self) -> bool:
        """The status entities report failures, so they stay available when an update fails."""
        return True
