"""Select platform for GameDay Companion (Muter Mode, Score Lights Mode, Active Game)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DATA_ROOMS
from .const import (
    AUDIO_MODES,
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_HUB,
    MODE_AUTO_MUTE_SKIP,
    MUTER_MODES,
    SCORE_LIGHTS_MODES,
)
from .coordinator import RoomMuterCoordinator

AUTO_DETECT_LABEL = "Auto-Detect"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up GameDay Companion select entities for a Room entry."""
    if entry.data.get(CONF_ENTRY_TYPE, ENTRY_TYPE_HUB) == ENTRY_TYPE_HUB:
        return
    room: RoomMuterCoordinator = hass.data[DOMAIN][DATA_ROOMS][entry.entry_id]
    entities: list[SelectEntity] = [
        RoomMuterModeSelect(room),
        RoomAudioModeSelect(room),
        RoomActiveGameSelect(room),
    ]
    if room.has_lights:
        entities.append(RoomScoreLightsModeSelect(room))
    async_add_entities(entities)


class _BaseRoomSelect(CoordinatorEntity[RoomMuterCoordinator], RestoreEntity, SelectEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: RoomMuterCoordinator, key: str, name: str, icon: str) -> None:
        super().__init__(coordinator)
        self._attr_name = name
        self._attr_icon = icon
        self._attr_unique_id = f"{DOMAIN}_{coordinator.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry_id)},
            name=f"GameDay Companion {coordinator.room_name}",
            manufacturer="GameDay Companion",
        )


class RoomMuterModeSelect(_BaseRoomSelect):
    """Select entity controlling the room's commercial muter mode."""

    def __init__(self, coordinator: RoomMuterCoordinator) -> None:
        super().__init__(coordinator, "muter_mode", "Muter Mode", "mdi:volume-mute")
        modes = list(MUTER_MODES)
        if not coordinator.has_directv and MODE_AUTO_MUTE_SKIP in modes:
            modes.remove(MODE_AUTO_MUTE_SKIP)
        self._attr_options = modes

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state in self._attr_options:
            self.coordinator.muter_mode = last.state

    @property
    def current_option(self) -> str:
        return self.coordinator.muter_mode

    async def async_select_option(self, option: str) -> None:
        if option not in self._attr_options:
            return
        self.coordinator.muter_mode = option
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


class RoomAudioModeSelect(_BaseRoomSelect):
    """Per-room select entity choosing Mute, Duck (instant), or Fade (gradual ramp)."""

    def __init__(self, coordinator: RoomMuterCoordinator) -> None:
        super().__init__(coordinator, "audio_mode", "Audio Mode", "mdi:volume-medium")
        self._attr_options = list(AUDIO_MODES)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state in self._attr_options:
            self.coordinator.audio_mode = last.state

    @property
    def current_option(self) -> str:
        return self.coordinator.audio_mode

    async def async_select_option(self, option: str) -> None:
        if option not in self._attr_options:
            return
        self.coordinator.audio_mode = option
        self.async_write_ha_state()


class RoomScoreLightsModeSelect(_BaseRoomSelect):
    """Select entity controlling the room's zero-spoiler score light mode."""

    def __init__(self, coordinator: RoomMuterCoordinator) -> None:
        super().__init__(coordinator, "score_lights_mode", "Score Lights Mode", "mdi:lightbulb-auto")
        self._attr_options = list(SCORE_LIGHTS_MODES)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state in self._attr_options:
            self.coordinator.score_lights_mode = last.state

    @property
    def current_option(self) -> str:
        return self.coordinator.score_lights_mode

    async def async_select_option(self, option: str) -> None:
        if option not in self._attr_options:
            return
        self.coordinator.score_lights_mode = option
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


class RoomActiveGameSelect(_BaseRoomSelect):
    """Universal manual fallback allowing the user to pick any live game."""

    def __init__(self, coordinator: RoomMuterCoordinator) -> None:
        super().__init__(coordinator, "active_game", "Active Game", "mdi:scoreboard")

    def _option_map(self) -> dict[str, str]:
        import time

        mapping: dict[str, str] = {AUTO_DETECT_LABEL: "auto"}
        games = (self.coordinator.hub.data or []) if self.coordinator.hub else []
        now_ts = int(time.time())
        for g in games:
            starts_soon = g.state_code == "pre" and 0 <= (g.start_ts - now_ts) <= 1800
            if g.state_code == "in" or starts_soon:
                suffix = " [Pre]" if g.state_code == "pre" else ""
                label = f"{g.league}: {g.matchup}{suffix}"
                if label in mapping:
                    label = f"{label} ({g.event_id})"
                mapping[label] = g.event_id
        return mapping

    @property
    def options(self) -> list[str]:
        return list(self._option_map().keys())

    @property
    def current_option(self) -> str:
        if self.coordinator.manual_game_id == "auto":
            return AUTO_DETECT_LABEL
        for label, eid in self._option_map().items():
            if eid == self.coordinator.manual_game_id:
                return label
        return AUTO_DETECT_LABEL

    async def async_select_option(self, option: str) -> None:
        self.coordinator.manual_game_id = self._option_map().get(option, "auto")
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()
