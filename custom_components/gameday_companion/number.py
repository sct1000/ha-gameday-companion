"""Number platform for GameDay Companion (per-Room streaming broadcast delay offset)."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DATA_ROOMS
from .const import CONF_ENTRY_TYPE, DOMAIN, ENTRY_TYPE_HUB
from .coordinator import RoomMuterCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up GameDay Companion number entities for a Room entry."""
    if entry.data.get(CONF_ENTRY_TYPE, ENTRY_TYPE_HUB) == ENTRY_TYPE_HUB:
        return
    room: RoomMuterCoordinator = hass.data[DOMAIN][DATA_ROOMS][entry.entry_id]
    async_add_entities([RoomBroadcastDelayNumber(room), RoomDuckVolumeNumber(room)])


class RoomBroadcastDelayNumber(CoordinatorEntity[RoomMuterCoordinator], RestoreEntity, NumberEntity):
    """Adjustable stream lag offset (seconds) for calibrating streaming/cable delay."""

    _attr_has_entity_name = True
    _attr_name = "Broadcast Delay"
    _attr_icon = "mdi:timer-cog"
    _attr_native_min_value = 0
    _attr_native_max_value = 120
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: RoomMuterCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_{coordinator.entry_id}_broadcast_delay"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry_id)},
            name=f"GameDay Companion {coordinator.room_name}",
            manufacturer="GameDay Companion",
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state not in ("unknown", "unavailable"):
            try:
                self.coordinator.broadcast_delay_offset = int(float(last.state))
            except ValueError:
                pass

    @property
    def native_value(self) -> float:
        return float(self.coordinator.broadcast_delay_offset)

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.broadcast_delay_offset = max(0, min(120, int(round(value))))
        self.async_write_ha_state()


class RoomDuckVolumeNumber(CoordinatorEntity[RoomMuterCoordinator], RestoreEntity, NumberEntity):
    """Per-room target volume (%) when Audio Mode is Duck or Fade."""

    _attr_has_entity_name = True
    _attr_name = "Duck Volume"
    _attr_icon = "mdi:volume-low"
    _attr_native_min_value = 0
    _attr_native_max_value = 80
    _attr_native_step = 5
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: RoomMuterCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_{coordinator.entry_id}_duck_volume"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry_id)},
            name=f"GameDay Companion {coordinator.room_name}",
            manufacturer="GameDay Companion",
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state not in ("unknown", "unavailable"):
            try:
                self.coordinator.duck_volume_pct = max(0, min(80, int(round(float(last.state)))))
            except ValueError:
                pass

    @property
    def native_value(self) -> float:
        return float(self.coordinator.duck_volume_pct)

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.duck_volume_pct = max(0, min(80, int(round(value))))
        self.async_write_ha_state()
