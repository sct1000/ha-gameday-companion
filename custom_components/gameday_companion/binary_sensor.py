"""Binary sensor platform for GameDay Companion (per-Room commercial break indicator)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DATA_ROOMS
from .const import CONF_ENTRY_TYPE, DOMAIN, ENTRY_TYPE_HUB
from .coordinator import RoomMuterCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up GameDay Companion binary sensor entities."""
    if entry.data.get(CONF_ENTRY_TYPE, ENTRY_TYPE_HUB) == ENTRY_TYPE_HUB:
        return
    room: RoomMuterCoordinator = hass.data[DOMAIN][DATA_ROOMS][entry.entry_id]
    async_add_entities([RoomCommercialBreakBinarySensor(room)])


class RoomCommercialBreakBinarySensor(CoordinatorEntity[RoomMuterCoordinator], BinarySensorEntity):
    """On while a commercial break is active in the room."""

    _attr_has_entity_name = True
    _attr_name = "Commercial Break"
    _attr_icon = "mdi:volume-off"

    def __init__(self, coordinator: RoomMuterCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_{coordinator.entry_id}_commercial_break"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry_id)},
            name=f"GameDay Companion {coordinator.room_name}",
            manufacturer="GameDay Companion",
        )

    @property
    def is_on(self) -> bool:
        return bool((self.coordinator.data or {}).get("break_active"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        return {
            "break_type": data.get("break_type"),
            "unmute_in_seconds": data.get("unmute_in_seconds"),
            "manual_hold": data.get("manual_hold", False),
        }
