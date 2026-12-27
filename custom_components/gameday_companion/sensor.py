"""Sensor platform for GameDay Companion (Hub live games + per-Room muter status)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DATA_HUB, DATA_ROOMS
from .const import CONF_ENTRY_TYPE, DOMAIN, ENTRY_TYPE_HUB
from .coordinator import RoomMuterCoordinator, SportsScheduleCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up GameDay Companion sensor entities."""
    domain_data = hass.data[DOMAIN]
    if entry.data.get(CONF_ENTRY_TYPE, ENTRY_TYPE_HUB) == ENTRY_TYPE_HUB:
        hub: SportsScheduleCoordinator = domain_data[DATA_HUB]
        async_add_entities([GameDayGamesSensor(hub)])
    else:
        room: RoomMuterCoordinator = domain_data[DATA_ROOMS][entry.entry_id]
        async_add_entities([RoomMuterStatusSensor(room)])


class GameDayGamesSensor(CoordinatorEntity[SportsScheduleCoordinator], SensorEntity):
    """Global sensor exposing live & upcoming games across configured leagues."""

    _attr_has_entity_name = True
    _attr_name = "Games"
    _attr_icon = "mdi:trophy"
    _unrecorded_attributes = frozenset({"games"})

    def __init__(self, coordinator: SportsScheduleCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_hub_games"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, "hub")},
            name="GameDay Companion Hub",
            manufacturer="GameDay Companion",
        )

    @property
    def native_value(self) -> int:
        games = self.coordinator.data or []
        return sum(1 for g in games if g.state_code == "in")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        games = self.coordinator.data or []
        return {
            "total_games": len(games),
            "live_games": sum(1 for g in games if g.state_code == "in"),
            "leagues": self.coordinator.leagues,
            "favorite_teams": self.coordinator.favorite_teams,
            "games": [g.to_dict() for g in games],
        }


class RoomMuterStatusSensor(CoordinatorEntity[RoomMuterCoordinator], SensorEntity):
    """Per-room sensor showing active game, commercial countdown, and DVR delay."""

    _attr_has_entity_name = True
    _attr_name = "Status"
    _attr_icon = "mdi:television-classic"

    def __init__(self, coordinator: RoomMuterCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_{coordinator.entry_id}_status"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry_id)},
            name=f"GameDay Companion {coordinator.room_name}",
            manufacturer="GameDay Companion",
        )

    @property
    def native_value(self) -> str:
        data = self.coordinator.data or {}
        return str(data.get("status", "Off"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return dict(self.coordinator.data or {})
