"""Config flow and options flow for GameDay Companion (2-step Hub + Rooms, zero CSV inputs)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_ADAPTIVE_LIGHTING_ENTITY,
    CONF_CUSTOM_LEAGUES,
    CONF_DIRECTV_ENTITY,
    CONF_DIRECTV_HOST,
    CONF_ENTRY_TYPE,
    CONF_EXCLUDED_CHANNELS,
    CONF_FAVORITE_TEAMS,
    CONF_LEAGUES,
    CONF_LIGHT_ENTITIES,
    CONF_LIVE_BASE_DELAY,
    CONF_MANUAL_HOLD_WINDOW,
    CONF_MUTE_ENTITY,
    CONF_PAUSE_SWITCHES,
    CONF_ROOM_NAME,
    CONF_STREAMING_ENTITY,
    CONF_TV_ENTITY,
    DEFAULT_DIRECTV_LIVE_BASE_DELAY_SEC,
    DEFAULT_LEAGUES,
    DEFAULT_MANUAL_HOLD_WINDOW_SEC,
    DOMAIN,
    ENTRY_TYPE_HUB,
    ENTRY_TYPE_ROOM,
    EXCLUDED_CHANNEL_OPTIONS,
    EXTRA_LEAGUE_OPTIONS,
    LEAGUE_ESPN_PATHS,
    resolve_league_espn_path,
)
from .espn_client import ESPNClient


def parse_csv_list(raw: str | list[str] | None) -> list[str]:
    """Normalize a list (or legacy comma-separated string) into trimmed non-empty strings."""
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    return [part.strip() for part in str(raw).split(",") if part.strip()]


def _normalize_entity_list(raw: str | list[str] | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, str):
        return [raw] if raw.strip() else []
    return [str(x).strip() for x in raw if str(x).strip()]


def _merge_select_options(
    base_options: list[dict[str, str]],
    existing_values: list[str],
) -> list[dict[str, str]]:
    """Ensure any previously saved custom values appear in the SelectSelector options list."""
    opts = list(base_options)
    seen = {o["value"].lower() for o in opts}
    for val in existing_values:
        if val and val.lower() not in seen:
            seen.add(val.lower())
            opts.append({"value": val, "label": val})
    return opts


def _validate_custom_leagues(leagues: list[str]) -> bool:
    return all(resolve_league_espn_path(lg) is not None for lg in leagues)


def _validate_mute_entity(hass: HomeAssistant, entity_id: str | None) -> bool:
    """Verify a powered-on media_player mute entity supports VOLUME_MUTE.

    Blank/optional mute entities, switches, and currently off/unavailable TVs/AVRs
    (which often report supported_features=0 while powered off) always pass.
    """
    if not entity_id or entity_id.startswith("switch."):
        return True
    st = hass.states.get(entity_id)
    if st is None or st.state in ("off", "standby", "unavailable", "unknown"):
        return True
    features = int(st.attributes.get("supported_features", 0) or 0)
    return bool(features & MediaPlayerEntityFeature.VOLUME_MUTE)


def _clean_room_payload(
    user_input: dict[str, Any],
    include_meta: bool = False,
    room_name: str = "",
) -> dict[str, Any]:
    """Build a clean Room config/options dict with explicit empty values for cleared fields."""
    payload: dict[str, Any] = {
        CONF_TV_ENTITY: user_input.get(CONF_TV_ENTITY) or "",
        CONF_MUTE_ENTITY: user_input.get(CONF_MUTE_ENTITY) or "",
        CONF_LIGHT_ENTITIES: _normalize_entity_list(user_input.get(CONF_LIGHT_ENTITIES)),
        CONF_PAUSE_SWITCHES: _normalize_entity_list(user_input.get(CONF_PAUSE_SWITCHES)),
        CONF_ADAPTIVE_LIGHTING_ENTITY: [],
        CONF_LIVE_BASE_DELAY: int(user_input.get(CONF_LIVE_BASE_DELAY, DEFAULT_DIRECTV_LIVE_BASE_DELAY_SEC)),
        CONF_MANUAL_HOLD_WINDOW: float(user_input.get(CONF_MANUAL_HOLD_WINDOW, DEFAULT_MANUAL_HOLD_WINDOW_SEC)),
        CONF_EXCLUDED_CHANNELS: parse_csv_list(user_input.get(CONF_EXCLUDED_CHANNELS, [])),
        # Clear legacy split-source fields if present from older config entries
        CONF_STREAMING_ENTITY: "",
        CONF_DIRECTV_ENTITY: "",
        CONF_DIRECTV_HOST: "",
    }
    if include_meta:
        payload[CONF_ENTRY_TYPE] = ENTRY_TYPE_ROOM
        payload[CONF_ROOM_NAME] = room_name
    return payload


def _hub_leagues_schema(existing_custom: list[str] | None = None) -> vol.Schema:
    league_options = list(LEAGUE_ESPN_PATHS.keys())
    extra_options = _merge_select_options(EXTRA_LEAGUE_OPTIONS, existing_custom or [])
    return vol.Schema(
        {
            vol.Required(CONF_LEAGUES): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=league_options,
                    multiple=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(CONF_CUSTOM_LEAGUES): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=extra_options,
                    multiple=True,
                    custom_value=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
        }
    )


def _hub_leagues_suggested(defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    d = defaults or {}
    return {
        CONF_LEAGUES: list(d.get(CONF_LEAGUES, DEFAULT_LEAGUES)),
        CONF_CUSTOM_LEAGUES: parse_csv_list(d.get(CONF_CUSTOM_LEAGUES)),
    }


def _hub_favorites_schema(
    team_options: list[dict[str, str]],
    existing_favorites: list[str] | None = None,
) -> vol.Schema:
    merged_opts = _merge_select_options(team_options, existing_favorites or [])
    return vol.Schema(
        {
            vol.Optional(CONF_FAVORITE_TEAMS): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=merged_opts,
                    multiple=True,
                    custom_value=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
        }
    )


def _room_schema(
    include_name: bool = True,
    existing_excluded: list[str] | None = None,
    include_directv: bool = True,
) -> vol.Schema:
    fields: dict[Any, Any] = {}
    if include_name:
        fields[vol.Required(CONF_ROOM_NAME)] = selector.TextSelector()

    fields.update(
        {
            vol.Required(CONF_TV_ENTITY): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["media_player"])
            ),
            vol.Optional(CONF_MUTE_ENTITY): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["media_player", "switch"])
            ),
            vol.Optional(CONF_LIGHT_ENTITIES): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["light"], multiple=True)
            ),
            vol.Optional(CONF_PAUSE_SWITCHES): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["switch", "input_boolean"], multiple=True)
            ),
            vol.Optional(CONF_MANUAL_HOLD_WINDOW): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=120, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
        }
    )
    if include_directv:
        excluded_opts = _merge_select_options(EXCLUDED_CHANNEL_OPTIONS, existing_excluded or [])
        fields.update(
            {
                vol.Optional(CONF_LIVE_BASE_DELAY): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=0, max=60, step=1, mode=selector.NumberSelectorMode.BOX)
                ),
                vol.Optional(CONF_EXCLUDED_CHANNELS): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=excluded_opts,
                        multiple=True,
                        custom_value=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )
    return vol.Schema(fields)


def _room_suggested(
    defaults: dict[str, Any] | None = None,
    include_name: bool = True,
    include_directv: bool = True,
) -> dict[str, Any]:
    d = defaults or {}
    pause_raw = d.get(CONF_PAUSE_SWITCHES) if CONF_PAUSE_SWITCHES in d else d.get(CONF_ADAPTIVE_LIGHTING_ENTITY)
    suggested: dict[str, Any] = {
        CONF_LIGHT_ENTITIES: _normalize_entity_list(d.get(CONF_LIGHT_ENTITIES)),
        CONF_PAUSE_SWITCHES: _normalize_entity_list(pause_raw),
        CONF_MANUAL_HOLD_WINDOW: d.get(CONF_MANUAL_HOLD_WINDOW, DEFAULT_MANUAL_HOLD_WINDOW_SEC),
    }
    if include_directv:
        excluded_default = ["703"] if CONF_EXCLUDED_CHANNELS not in d else d.get(CONF_EXCLUDED_CHANNELS)
        suggested[CONF_LIVE_BASE_DELAY] = d.get(CONF_LIVE_BASE_DELAY, DEFAULT_DIRECTV_LIVE_BASE_DELAY_SEC)
        suggested[CONF_EXCLUDED_CHANNELS] = parse_csv_list(excluded_default)
    if include_name and d.get(CONF_ROOM_NAME):
        suggested[CONF_ROOM_NAME] = d[CONF_ROOM_NAME]
    for ent_key in (CONF_TV_ENTITY, CONF_MUTE_ENTITY):
        val = d.get(ent_key)
        if val:
            suggested[ent_key] = val
    return suggested


class GameDayCompanionConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle initial 2-step Hub setup and adding Room / TV entries."""

    VERSION = 1

    def __init__(self) -> None:
        self._hub_leagues: list[str] = list(DEFAULT_LEAGUES)
        self._hub_custom_leagues: list[str] = []

    def _has_hub_entry(self) -> bool:
        return any(
            entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB
            for entry in self._async_current_entries()
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        """First entry sets up the Sports Hub; subsequent entries add a Room / TV."""
        if self._has_hub_entry():
            return await self.async_step_room(user_input)
        return await self.async_step_hub(user_input)

    async def async_step_hub(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        """Step 1 of Hub setup: select built-in and optional extra/custom leagues."""
        errors: dict[str, str] = {}
        if user_input is not None:
            custom_leagues = parse_csv_list(user_input.get(CONF_CUSTOM_LEAGUES))
            if not _validate_custom_leagues(custom_leagues):
                errors[CONF_CUSTOM_LEAGUES] = "invalid_custom_league"
            else:
                self._hub_leagues = list(user_input.get(CONF_LEAGUES, DEFAULT_LEAGUES))
                self._hub_custom_leagues = custom_leagues
                return await self.async_step_favorites()

        existing_custom = parse_csv_list((user_input or {}).get(CONF_CUSTOM_LEAGUES))
        return self.async_show_form(
            step_id="hub",
            data_schema=self.add_suggested_values_to_schema(
                _hub_leagues_schema(existing_custom),
                _hub_leagues_suggested(user_input),
            ),
            errors=errors,
        )

    async def async_step_favorites(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        """Step 2 of Hub setup: pick favorite teams from live ESPN team list."""
        if user_input is not None:
            await self.async_set_unique_id(ENTRY_TYPE_HUB)
            self._abort_if_unique_id_configured()
            data = {
                CONF_ENTRY_TYPE: ENTRY_TYPE_HUB,
                CONF_LEAGUES: self._hub_leagues,
                CONF_CUSTOM_LEAGUES: self._hub_custom_leagues,
                CONF_FAVORITE_TEAMS: parse_csv_list(user_input.get(CONF_FAVORITE_TEAMS)),
            }
            return self.async_create_entry(title="GameDay Companion Hub", data=data)

        all_leagues = self._hub_leagues + [
            c for c in self._hub_custom_leagues if c not in self._hub_leagues
        ]
        client = ESPNClient(async_get_clientsession(self.hass))
        team_options = await client.async_fetch_teams(all_leagues)
        return self.async_show_form(
            step_id="favorites",
            data_schema=self.add_suggested_values_to_schema(
                _hub_favorites_schema(team_options),
                {CONF_FAVORITE_TEAMS: []},
            ),
        )

    async def async_step_room(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        """Configure a TV / Room for commercial muting, DVR skipping, and score lights."""
        errors: dict[str, str] = {}
        if user_input is not None:
            room_name = str(user_input.get(CONF_ROOM_NAME, "")).strip()
            if not room_name:
                errors[CONF_ROOM_NAME] = "room_name_required"
            elif not _validate_mute_entity(self.hass, user_input.get(CONF_MUTE_ENTITY)):
                errors[CONF_MUTE_ENTITY] = "mute_not_supported"
            else:
                slug = room_name.lower().replace(" ", "_")
                await self.async_set_unique_id(f"room_{slug}")
                self._abort_if_unique_id_configured()
                data = _clean_room_payload(user_input, include_meta=True, room_name=room_name)
                return self.async_create_entry(title=f"GameDay Companion ({room_name})", data=data)

        has_directv = bool(self.hass.config_entries.async_entries("directv"))
        existing_excluded = parse_csv_list((user_input or {}).get(CONF_EXCLUDED_CHANNELS))
        return self.async_show_form(
            step_id="room",
            data_schema=self.add_suggested_values_to_schema(
                _room_schema(include_name=True, existing_excluded=existing_excluded, include_directv=has_directv),
                _room_suggested(user_input, include_directv=has_directv),
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> config_entries.OptionsFlow:
        return GameDayCompanionOptionsFlow()


class GameDayCompanionOptionsFlow(config_entries.OptionsFlow):
    """Live-reloading Options Flow for Hub (2-step) or Room entries."""

    _hub_leagues: list[str]
    _hub_custom_leagues: list[str]

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        merged = {**self.config_entry.data, **self.config_entry.options}
        is_hub = merged.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB
        errors: dict[str, str] = {}

        if user_input is not None:
            if is_hub:
                custom_leagues = parse_csv_list(user_input.get(CONF_CUSTOM_LEAGUES))
                if not _validate_custom_leagues(custom_leagues):
                    errors[CONF_CUSTOM_LEAGUES] = "invalid_custom_league"
                else:
                    self._hub_leagues = list(user_input.get(CONF_LEAGUES, DEFAULT_LEAGUES))
                    self._hub_custom_leagues = custom_leagues
                    return await self.async_step_favorites()
            else:
                if not _validate_mute_entity(self.hass, user_input.get(CONF_MUTE_ENTITY)):
                    errors[CONF_MUTE_ENTITY] = "mute_not_supported"
                else:
                    opts = _clean_room_payload(user_input, include_meta=False)
                    return self.async_create_entry(title="", data=opts)

        defaults = {**merged, **(user_input or {})}
        if is_hub:
            existing_custom = parse_csv_list(defaults.get(CONF_CUSTOM_LEAGUES))
            schema = self.add_suggested_values_to_schema(
                _hub_leagues_schema(existing_custom),
                _hub_leagues_suggested(defaults),
            )
        else:
            has_directv = bool(self.hass.config_entries.async_entries("directv"))
            existing_excluded = parse_csv_list(defaults.get(CONF_EXCLUDED_CHANNELS))
            schema = self.add_suggested_values_to_schema(
                _room_schema(include_name=False, existing_excluded=existing_excluded, include_directv=has_directv),
                _room_suggested(defaults, include_name=False, include_directv=has_directv),
            )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)

    async def async_step_favorites(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        """Step 2 of Hub Options Flow: update favorite teams from live ESPN team list."""
        merged = {**self.config_entry.data, **self.config_entry.options}
        if user_input is not None:
            opts = {
                CONF_LEAGUES: self._hub_leagues,
                CONF_CUSTOM_LEAGUES: self._hub_custom_leagues,
                CONF_FAVORITE_TEAMS: parse_csv_list(user_input.get(CONF_FAVORITE_TEAMS)),
            }
            return self.async_create_entry(title="", data=opts)

        existing_favs = parse_csv_list(merged.get(CONF_FAVORITE_TEAMS))
        all_leagues = self._hub_leagues + [
            c for c in self._hub_custom_leagues if c not in self._hub_leagues
        ]
        client = ESPNClient(async_get_clientsession(self.hass))
        team_options = await client.async_fetch_teams(all_leagues)
        return self.async_show_form(
            step_id="favorites",
            data_schema=self.add_suggested_values_to_schema(
                _hub_favorites_schema(team_options, existing_favs),
                {CONF_FAVORITE_TEAMS: existing_favs},
            ),
        )
