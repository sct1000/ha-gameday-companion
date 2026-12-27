"""Button platform for GameDay Companion (Hub refresh + per-Room Unmute Now)."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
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
    """Set up GameDay Companion button entities."""
    domain_data = hass.data[DOMAIN]
    if entry.data.get(CONF_ENTRY_TYPE, ENTRY_TYPE_HUB) == ENTRY_TYPE_HUB:
        hub: SportsScheduleCoordinator = domain_data[DATA_HUB]
        async_add_entities([HubRefreshGamesButton(hub)])
    else:
        room: RoomMuterCoordinator = domain_data[DATA_ROOMS][entry.entry_id]
        async_add_entities([RoomUnmuteNowButton(room)])


class HubRefreshGamesButton(CoordinatorEntity[SportsScheduleCoordinator], ButtonEntity):
    """Forces an immediate ESPN scoreboard refresh."""

    _attr_has_entity_name = True
    _attr_name = "Refresh Games"
    _attr_icon = "mdi:refresh"

    def __init__(self, coordinator: SportsScheduleCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_hub_refresh_games"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, "hub")},
            name="GameDay Companion Hub",
            manufacturer="GameDay Companion",
        )

    async def async_press(self) -> None:
        await self.coordinator.async_request_refresh()


class RoomUnmuteNowButton(CoordinatorEntity[RoomMuterCoordinator], ButtonEntity):
    """Clears active break / manual hold and immediately unmutes the room."""

    _attr_has_entity_name = True
    _attr_name = "Unmute Now"
    _attr_icon = "mdi:volume-high"

    def __init__(self, coordinator: RoomMuterCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_{coordinator.entry_id}_unmute_now"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry_id)},
            name=f"GameDay Companion {coordinator.room_name}",
            manufacturer="GameDay Companion",
        )

    async def async_press(self) -> None:
        await self.coordinator.async_unmute_now()
