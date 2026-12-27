"""GameDay Companion — Live sports TV companion for Home Assistant."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from .const import (
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_HUB,
    ENTRY_TYPE_ROOM,
    PLATFORMS,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant, ServiceCall

_LOGGER = logging.getLogger(__name__)

DATA_HUB = "hub"
DATA_ROOMS = "rooms"
DATA_SERVICES_REGISTERED = "services_registered"


def _merged_config(entry: ConfigEntry) -> dict[str, Any]:
    return {**entry.data, **entry.options}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up GameDay Companion Hub or Room entry."""
    from .coordinator import RoomMuterCoordinator, SportsScheduleCoordinator

    domain_data = hass.data.setdefault(
        DOMAIN,
        {DATA_HUB: None, DATA_ROOMS: {}, DATA_SERVICES_REGISTERED: False},
    )
    cfg = _merged_config(entry)
    entry_type = cfg.get(CONF_ENTRY_TYPE, ENTRY_TYPE_HUB)

    if entry_type == ENTRY_TYPE_HUB:
        hub = SportsScheduleCoordinator(hass, cfg)
        await hub.async_config_entry_first_refresh()
        domain_data[DATA_HUB] = hub
        # Attach hub reference to any already-loaded rooms
        for room_coord in domain_data[DATA_ROOMS].values():
            room_coord.hub = hub
            room_coord.espn_client = hub.client
    else:
        room = RoomMuterCoordinator(hass, entry.entry_id, cfg, domain_data.get(DATA_HUB))
        room.async_setup_listeners()
        await room.async_config_entry_first_refresh()
        domain_data[DATA_ROOMS][entry.entry_id] = room

    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if not domain_data[DATA_SERVICES_REGISTERED]:
        _async_register_services(hass)
        domain_data[DATA_SERVICES_REGISTERED] = True

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a Hub or Room config entry cleanly."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unload_ok:
        return False

    domain_data = hass.data.get(DOMAIN)
    if not domain_data:
        return True

    cfg = _merged_config(entry)
    if cfg.get(CONF_ENTRY_TYPE, ENTRY_TYPE_HUB) == ENTRY_TYPE_HUB:
        domain_data[DATA_HUB] = None
        for room_coord in domain_data[DATA_ROOMS].values():
            room_coord.hub = None
    else:
        room = domain_data[DATA_ROOMS].pop(entry.entry_id, None)
        if room:
            room.async_teardown_listeners()

    # Unregister services when the final config entry is removed
    if domain_data[DATA_HUB] is None and not domain_data[DATA_ROOMS] and domain_data.get(DATA_SERVICES_REGISTERED):
        for svc in ("refresh_games", "set_test_game", "simulate_break", "simulate_score"):
            if hass.services.has_service(DOMAIN, svc):
                hass.services.async_remove(DOMAIN, svc)
        domain_data[DATA_SERVICES_REGISTERED] = False

    return True


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry immediately when Options Flow changes are saved."""
    await hass.config_entries.async_reload(entry.entry_id)


def _find_room(hass: HomeAssistant, room_name: str | None) -> Any:
    rooms = hass.data.get(DOMAIN, {}).get(DATA_ROOMS, {})
    if not rooms:
        return None
    if not room_name:
        return next(iter(rooms.values()))
    target = room_name.strip().lower()
    for coord in rooms.values():
        if coord.room_name.strip().lower() == target:
            return coord
    return None


def _async_register_services(hass: HomeAssistant) -> None:
    """Register diagnostic and testing services for GameDay Companion."""
    import voluptuous as vol
    from homeassistant.exceptions import ServiceValidationError

    def _require_room(room_name: str | None) -> Any:
        room = _find_room(hass, room_name)
        if room is None:
            raise ServiceValidationError(
                f"No GameDay Companion room found matching '{room_name or 'default'}'."
            )
        return room

    async def _handle_refresh_games(call: ServiceCall) -> None:
        hub = hass.data.get(DOMAIN, {}).get(DATA_HUB)
        if hub is None:
            raise ServiceValidationError("GameDay Companion Hub is not configured.")
        await hub.async_request_refresh()

    async def _handle_set_test_game(call: ServiceCall) -> None:
        room = _require_room(call.data.get("room"))
        room.test_event_id = call.data.get("event_id") or None
        await room.async_request_refresh()

    async def _handle_simulate_break(call: ServiceCall) -> None:
        room = _require_room(call.data.get("room"))
        await room.async_simulate_break(
            break_type=call.data.get("break_type", "official_timeout"),
            duration_seconds=int(call.data.get("duration_seconds", 30)),
        )

    async def _handle_simulate_score(call: ServiceCall) -> None:
        room = _require_room(call.data.get("room"))
        await room.async_simulate_score(
            color_hex=call.data.get("color_hex", "0076b6"),
            alt_color_hex=call.data.get("alt_color_hex", "b0b7bc"),
        )

    hass.services.async_register(DOMAIN, "refresh_games", _handle_refresh_games)
    hass.services.async_register(
        DOMAIN,
        "set_test_game",
        _handle_set_test_game,
        schema=vol.Schema({vol.Optional("room"): str, vol.Optional("event_id"): vol.Any(None, vol.Coerce(str))}),
    )
    hass.services.async_register(
        DOMAIN,
        "simulate_break",
        _handle_simulate_break,
        schema=vol.Schema(
            {
                vol.Optional("room"): str,
                vol.Optional("break_type", default="official_timeout"): str,
                vol.Optional("duration_seconds", default=30): vol.Coerce(int),
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        "simulate_score",
        _handle_simulate_score,
        schema=vol.Schema(
            {
                vol.Optional("room"): str,
                vol.Optional("color_hex", default="0076b6"): str,
                vol.Optional("alt_color_hex", default="b0b7bc"): str,
            }
        ),
    )
