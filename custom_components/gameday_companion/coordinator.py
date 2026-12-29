"""DataUpdateCoordinators for GameDay Companion (Hub schedule + per-Room muter)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .celebrations import ScoreCelebrationExecutor
from .const import (
    AUDIO_MODE_DUCK,
    AUDIO_MODE_FADE,
    AUDIO_MODE_MUTE,
    CONF_ADAPTIVE_LIGHTING_ENTITY,
    CONF_CUSTOM_LEAGUES,
    CONF_EXCLUDED_CHANNELS,
    CONF_FAVORITE_TEAMS,
    CONF_LEAGUES,
    CONF_LIGHT_ENTITIES,
    CONF_LIVE_BASE_DELAY,
    CONF_MANUAL_HOLD_WINDOW,
    CONF_MUTE_ENTITY,
    CONF_PAUSE_SWITCHES,
    CONF_ROOM_NAME,
    CONF_TV_ENTITY,
    DEFAULT_DIRECTV_EXCLUDED_CHANNELS,
    DEFAULT_DIRECTV_LIVE_BASE_DELAY_SEC,
    DEFAULT_DUCK_VOLUME_PCT,
    DEFAULT_LEAGUES,
    DEFAULT_MANUAL_HOLD_WINDOW_SEC,
    DOMAIN,
    EVENT_COMMERCIAL_ENDED,
    EVENT_COMMERCIAL_STARTED,
    EVENT_GAME_STARTING,
    LIGHTS_OFF,
    MODE_OFF,
    SOURCE_DIRECTV,
    SOURCE_MANUAL,
    SOURCE_STREAMING,
)
from .espn_client import ESPNClient
from .models import (
    ActiveBreak,
    BreakWindow,
    Game,
    MuterAction,
    MuterConfig,
    PlaybackState,
    SportEventState,
)
from .muter_engine import MuterEngine, format_delay
from .sources.directv import async_fetch_directv_tuned, async_send_directv_skips
from .sources.matcher import (
    CONFIRMED_SWITCH_DEBOUNCE_POLLS,
    SourceSnapshot,
    match_active_game,
    missed_match_debounce_limit,
)

_LOGGER = logging.getLogger(__name__)


class SportsScheduleCoordinator(DataUpdateCoordinator[list[Game]]):
    """Global coordinator that polls ESPN scoreboards every 2 minutes."""

    def __init__(self, hass: HomeAssistant, config: dict[str, Any]) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_schedule",
            update_interval=timedelta(minutes=2),
        )
        self.config = config
        self.client = ESPNClient(async_get_clientsession(hass))
        self._notified_kickoffs: set[str] = set()

    @property
    def leagues(self) -> list[str]:
        base = list(self.config.get(CONF_LEAGUES, DEFAULT_LEAGUES))
        custom = list(self.config.get(CONF_CUSTOM_LEAGUES) or [])
        return base + [c for c in custom if c not in base]

    @property
    def favorite_teams(self) -> list[str]:
        return list(self.config.get(CONF_FAVORITE_TEAMS) or [])

    async def _async_update_data(self) -> list[Game]:
        games = await self.client.async_fetch_games(self.leagues, self.favorite_teams)
        now_ts = int(time.time())
        for g in games:
            if not g.is_favorite or g.event_id in self._notified_kickoffs:
                continue
            starts_soon = g.state_code == "pre" and 0 < (g.start_ts - now_ts) <= 900
            if starts_soon or g.state_code == "in":
                self._notified_kickoffs.add(g.event_id)
                self.hass.bus.async_fire(
                    EVENT_GAME_STARTING,
                    {
                        "event_id": g.event_id,
                        "game": g.matchup,
                        "league": g.league,
                        "broadcasts": list(g.broadcasts),
                        "is_favorite": True,
                        "favorite_team_keys": list(g.favorite_team_keys),
                        "status": g.short_detail,
                    },
                )
        return games


class RoomMuterCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Per-room 5-second adaptive coordinator for muting, DVR skipping, and score lights."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        config: dict[str, Any],
        hub_coordinator: SportsScheduleCoordinator | None,
    ) -> None:
        self.entry_id = entry_id
        self.config = config
        self.room_name = str(config.get(CONF_ROOM_NAME, "Room"))
        self.hub = hub_coordinator
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{self.room_name.lower().replace(' ', '_')}",
            update_interval=timedelta(seconds=5),
        )

        self.session = async_get_clientsession(hass)
        self.espn_client = hub_coordinator.client if hub_coordinator else ESPNClient(self.session)

        excluded_raw = config.get(CONF_EXCLUDED_CHANNELS)
        excluded = frozenset(excluded_raw) if excluded_raw is not None else DEFAULT_DIRECTV_EXCLUDED_CHANNELS
        muter_cfg = MuterConfig(
            room_name=self.room_name,
            live_base_delay_sec=int(config.get(CONF_LIVE_BASE_DELAY, DEFAULT_DIRECTV_LIVE_BASE_DELAY_SEC)),
            manual_hold_window_sec=float(config.get(CONF_MANUAL_HOLD_WINDOW, DEFAULT_MANUAL_HOLD_WINDOW_SEC)),
            excluded_channels=excluded,
        )
        self.engine = MuterEngine(config=muter_cfg)

        lights = list(config.get(CONF_LIGHT_ENTITIES) or [])
        pause_raw = config.get(CONF_PAUSE_SWITCHES)
        if not pause_raw:
            pause_raw = config.get(CONF_ADAPTIVE_LIGHTING_ENTITY)
        if isinstance(pause_raw, list):
            pause_switches = [str(s) for s in pause_raw if s]
        elif isinstance(pause_raw, str) and pause_raw.strip():
            pause_switches = [pause_raw.strip()]
        else:
            pause_switches = []
        self.celebrations = ScoreCelebrationExecutor(
            hass,
            light_entities=lights,
            pause_switches=pause_switches,
        )

        # User-controlled runtime state (driven by Select / Number entities)
        self.muter_mode: str = MODE_OFF
        self.audio_mode: str = AUDIO_MODE_MUTE
        self.duck_volume_pct: int = DEFAULT_DUCK_VOLUME_PCT
        self.score_lights_mode: str = LIGHTS_OFF
        self.manual_game_id: str = "auto"
        self.broadcast_delay_offset: int = 0
        self._pre_duck_volume: float | None = None
        self._volume_ramp_task: asyncio.Task[Any] | None = None

        # Diagnostic / test overrides
        self.test_event_id: str | None = None
        self.test_league: str = "NFL"
        self.last_event_state: SportEventState | None = None
        self.last_playback: PlaybackState | None = None
        self.last_score_celebration: str | None = None
        self._prev_dtv_offset: int | None = None
        self._prev_dtv_poll_ts: float = 0.0
        self._last_dtv_info: dict[str, Any] = {}
        self._last_dtv_fetch_ts: float = 0.0
        self._dtv_fail_streak: int = 0
        self._dtv_next_retry_ts: float = 0.0
        self._last_dtv_ha_sig: tuple[Any, Any] | None = None
        self._last_tv_source: str | None = None
        self._missed_match_polls: int = 0
        self._assumed_muted: bool = False
        self._unsub_mute_listener: Any = None

    def _resolve_mute_entity(self) -> str | None:
        """Return explicit mute_entity if configured, otherwise fall back to tv_entity."""
        explicit = str(self.config.get(CONF_MUTE_ENTITY) or "").strip()
        if explicit:
            return explicit
        tv = str(self.config.get(CONF_TV_ENTITY) or "").strip()
        return tv or None

    def _resolve_active_source_entity(self) -> str | None:
        """Use tv_entity's active_child when exposed (Universal / Harmony), else tv_entity."""
        tv_entity = str(self.config.get(CONF_TV_ENTITY) or "").strip()
        if not tv_entity:
            return None
        tv_st = self.hass.states.get(tv_entity)
        if tv_st is not None:
            active_child = (tv_st.attributes or {}).get("active_child")
            if isinstance(active_child, str) and active_child.strip():
                return active_child.strip()
        return tv_entity

    def _resolve_directv_host(self, entity_id: str | None = None) -> str | None:
        """Resolve DirecTV Genie IP if entity_id belongs to HA's directv integration."""
        target = entity_id or self._resolve_active_source_entity()
        if target:
            ent_reg = er.async_get(self.hass)
            ent_entry = ent_reg.async_get(target)
            if ent_entry and ent_entry.platform == "directv" and ent_entry.config_entry_id:
                cfg_entry = self.hass.config_entries.async_get_entry(ent_entry.config_entry_id)
                if cfg_entry and cfg_entry.data.get("host"):
                    return str(cfg_entry.data["host"]).strip()
        return None

    @property
    def has_directv(self) -> bool:
        """Show Auto-Mute + Skip when HA has a DirecTV integration configured."""
        return bool(self.hass.config_entries.async_entries("directv"))

    @property
    def has_lights(self) -> bool:
        return bool(self.config.get(CONF_LIGHT_ENTITIES))

    def async_setup_listeners(self) -> None:
        """Subscribe to manual mute changes on the resolved mute entity."""
        mute_entity = self._resolve_mute_entity()
        if not mute_entity:
            return
        self._unsub_mute_listener = async_track_state_change_event(
            self.hass,
            [mute_entity],
            self._handle_mute_entity_event,
        )

    def async_teardown_listeners(self) -> None:
        if self._unsub_mute_listener:
            self._unsub_mute_listener()
            self._unsub_mute_listener = None

    @callback
    def _handle_mute_entity_event(self, event: Event) -> None:
        """React to manual user mute/unmute when the room is active."""
        if self.muter_mode == MODE_OFF:
            return
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")
        if new_state is None:
            return

        entity_id = new_state.entity_id
        if entity_id.startswith("switch."):
            if new_state.state in ("unavailable", "unknown"):
                return
            is_muted = new_state.state == "on"
            was_muted = old_state is not None and old_state.state == "on"
        else:
            raw_new = new_state.attributes.get("is_volume_muted")
            raw_old = old_state.attributes.get("is_volume_muted") if old_state else None
            # Ignore transient None/missing is_volume_muted during receiver polls or reconnects
            if raw_new is None or raw_old is None:
                return
            is_muted = bool(raw_new)
            was_muted = bool(raw_old)

        if is_muted == was_muted:
            return

        actions = self.engine.handle_manual_mute_change(
            is_muted=is_muted,
            mode=self.muter_mode,
            now_ts=time.time(),
            playback=self.last_playback,
            event_state=self.last_event_state,
        )
        if actions:
            self.hass.async_create_task(self._execute_actions(actions))
        self.async_set_updated_data(self._build_status_snapshot())

    async def async_unmute_now(self) -> None:
        """Immediately clear any active break or manual hold and unmute."""
        self.engine.state.active_break = None
        self.engine.state.manual_hold = False
        self.engine.state.last_action = "Manually unmuted via button"
        await self._set_mute(False)
        self.async_set_updated_data(self._build_status_snapshot())

    async def async_simulate_break(self, break_type: str = "official_timeout", duration_seconds: int = 30) -> None:
        """Simulate a commercial break and automatically unmute after duration_seconds."""
        now_ts = time.time()
        dur = max(1, int(duration_seconds))
        self.engine.state.active_break = ActiveBreak(
            start_ts=now_ts,
            unmute_wall_ts=now_ts + dur,
            unmute_screen_ts=int(now_ts) + dur,
            expected_duration=dur,
            break_type=break_type,
            break_key=f"simulated:{int(now_ts)}",
            triggered_by="auto",
        )
        self.engine.state.last_auto_mute_ts = now_ts
        self.engine.state.last_action = f"Simulated {break_type} ({dur}s)"
        await self._set_mute(True)
        self.hass.bus.async_fire(
            EVENT_COMMERCIAL_STARTED,
            {
                "room": self.room_name,
                "game": "Simulated Break",
                "break_type": break_type,
                "expected_duration_s": dur,
                "dry_run": False,
            },
        )
        self.async_set_updated_data(self._build_status_snapshot())

        async def _auto_unmute() -> None:
            await asyncio.sleep(dur)
            brk = self.engine.state.active_break
            if brk and brk.break_key == f"simulated:{int(now_ts)}":
                self.engine.state.active_break = None
                self.engine.state.last_auto_unmute_ts = time.time()
                self.engine.state.last_action = f"Simulated {break_type} ended after {dur}s"
                await self._set_mute(False)
                self.hass.bus.async_fire(
                    EVENT_COMMERCIAL_ENDED,
                    {
                        "room": self.room_name,
                        "game": "Simulated Break",
                        "break_type": break_type,
                        "resume_reason": "simulation_complete",
                        "actual_duration_s": dur,
                    },
                )
                self.async_set_updated_data(self._build_status_snapshot())

        self.hass.async_create_task(_auto_unmute())

    async def async_simulate_score(self, color_hex: str = "0076b6", alt_color_hex: str = "b0b7bc") -> None:
        """Simulate a team-color score light celebration."""
        self.last_score_celebration = f"Simulated score ({color_hex}/{alt_color_hex})"
        await self.celebrations.async_celebrate(color_hex=color_hex, alt_color_hex=alt_color_hex)
        self.async_set_updated_data(self._build_status_snapshot())

    def _get_reported_mute_state(self, mute_entity: str) -> bool | None:
        """Return actual mute state if reported by the entity, or None for stateless IR toggles."""
        st = self.hass.states.get(mute_entity)
        if st is None or st.state in ("unavailable", "unknown"):
            return None
        if mute_entity.startswith("switch."):
            return st.state == "on"
        raw = st.attributes.get("is_volume_muted")
        return bool(raw) if raw is not None else None

    def _resolve_volume_entity(self) -> str | None:
        """Return media_player entity for volume duck/fade (prefer mute_entity if media_player, else tv_entity)."""
        explicit = str(self.config.get(CONF_MUTE_ENTITY) or "").strip()
        if explicit and explicit.startswith("media_player."):
            return explicit
        tv = str(self.config.get(CONF_TV_ENTITY) or "").strip()
        return tv if tv.startswith("media_player.") else None

    async def _async_ramp_volume(
        self,
        entity_id: str,
        start_vol: float,
        target_vol: float,
        steps: int = 8,
        step_delay: float = 0.20,
    ) -> None:
        """Smoothly ramp volume_level from start_vol to target_vol without blocking the coordinator."""
        diff = float(target_vol) - float(start_vol)
        if abs(diff) < 0.01:
            await self.hass.services.async_call(
                "media_player",
                "volume_set",
                {"entity_id": entity_id, "volume_level": round(float(target_vol), 3)},
                blocking=False,
            )
            return
        for i in range(1, steps + 1):
            lvl = round(float(start_vol) + (diff * i / steps), 3)
            await self.hass.services.async_call(
                "media_player",
                "volume_set",
                {"entity_id": entity_id, "volume_level": lvl},
                blocking=False,
            )
            if i < steps:
                await asyncio.sleep(step_delay)

    def _start_volume_ramp(self, entity_id: str, start_vol: float, target_vol: float) -> None:
        if self._volume_ramp_task and not self._volume_ramp_task.done():
            self._volume_ramp_task.cancel()
        self._volume_ramp_task = self.hass.async_create_task(
            self._async_ramp_volume(entity_id, start_vol, target_vol)
        )

    async def _set_mute(self, mute_on: bool) -> None:
        # Per-room Duck / Fade volume mode (falls back to mute if volume_level is unavailable)
        if self.audio_mode in (AUDIO_MODE_DUCK, AUDIO_MODE_FADE):
            vol_entity = self._resolve_volume_entity()
            if vol_entity:
                st = self.hass.states.get(vol_entity)
                attrs = (st.attributes or {}) if st else {}
                cur_vol = attrs.get("volume_level")
                duck_lvl = max(0.0, min(0.80, float(self.duck_volume_pct) / 100.0))
                if mute_on:
                    if cur_vol is not None:
                        cur_vol_f = float(cur_vol)
                        if self._pre_duck_volume is None:
                            self._pre_duck_volume = cur_vol_f
                        if cur_vol_f > duck_lvl:
                            if self.audio_mode == AUDIO_MODE_FADE:
                                self._start_volume_ramp(vol_entity, cur_vol_f, duck_lvl)
                            else:
                                await self.hass.services.async_call(
                                    "media_player",
                                    "volume_set",
                                    {"entity_id": vol_entity, "volume_level": round(duck_lvl, 3)},
                                    blocking=False,
                                )
                            return
                else:
                    prev_vol = self._pre_duck_volume
                    self._pre_duck_volume = None
                    if prev_vol is not None:
                        if cur_vol is None or float(cur_vol) <= duck_lvl + 0.05:
                            start_v = float(cur_vol) if cur_vol is not None else duck_lvl
                            if self.audio_mode == AUDIO_MODE_FADE:
                                self._start_volume_ramp(vol_entity, start_v, prev_vol)
                            else:
                                await self.hass.services.async_call(
                                    "media_player",
                                    "volume_set",
                                    {"entity_id": vol_entity, "volume_level": round(prev_vol, 3)},
                                    blocking=False,
                                )
                        # Also unmute if user had manually muted during the break
                        mute_ent = self._resolve_mute_entity()
                        if mute_ent and self._get_reported_mute_state(mute_ent) is True:
                            pass  # fall through to unmute below
                        else:
                            return

        mute_entity = self._resolve_mute_entity()
        if not mute_entity:
            return
        # If falling back to tv_entity, gracefully no-op if the entity doesn't support VOLUME_MUTE
        if not mute_entity.startswith("switch."):
            st = self.hass.states.get(mute_entity)
            if st is not None and st.state not in ("off", "standby", "unavailable", "unknown"):
                features = int((st.attributes or {}).get("supported_features", 0) or 0)
                if not (features & MediaPlayerEntityFeature.VOLUME_MUTE):
                    return
        reported = self._get_reported_mute_state(mute_entity)
        if reported is not None:
            # Stateful entity: skip redundant mute/unmute calls
            if reported == mute_on:
                self._assumed_muted = mute_on
                return
        else:
            # Stateless IR-toggle entity (e.g. Harmony IR): never send duplicate toggle commands
            if self._assumed_muted == mute_on:
                return

        self._assumed_muted = mute_on
        if mute_entity.startswith("switch."):
            service = "turn_on" if mute_on else "turn_off"
            await self.hass.services.async_call("switch", service, {"entity_id": mute_entity}, blocking=False)
        else:
            await self.hass.services.async_call(
                "media_player",
                "volume_mute",
                {"entity_id": mute_entity, "is_volume_muted": mute_on},
                blocking=False,
            )

    async def _execute_actions(self, actions: list[MuterAction]) -> None:
        for act in actions:
            if act.kind == "mute":
                await self._set_mute(True)
            elif act.kind == "unmute":
                await self._set_mute(False)
            elif act.kind == "dvr_skip":
                host = self._resolve_directv_host()
                num_skips = int(act.payload.get("num_skips", 0))
                if host and num_skips > 0:
                    await async_send_directv_skips(self.session, host, num_skips, dismiss_osd=True)
            elif act.kind == "celebrate_score":
                self.last_score_celebration = act.reason
                color_hex = str(act.payload.get("color_hex") or "")
                alt_hex = str(act.payload.get("alt_color_hex") or "")
                team_key = act.payload.get("team_key")
                if not color_hex and self.last_event_state:
                    for sc in self.last_event_state.scores:
                        if sc.team_key == team_key and sc.color_hex:
                            color_hex = sc.color_hex
                            alt_hex = sc.alt_color_hex
                            break
                if not color_hex and self.engine.state.active_game and team_key:
                    from .team_colors import match_favorite_team
                    ag = self.engine.state.active_game
                    for tinfo in (ag.home, ag.away):
                        if match_favorite_team(tinfo.name, tinfo.abbreviation, [str(team_key)]):
                            color_hex = tinfo.color_hex
                            alt_hex = tinfo.alt_color_hex
                            break
                delay_sec = float(act.payload.get("delay_sec", 0.0))
                self.hass.async_create_task(
                    self.celebrations.async_celebrate(
                        color_hex=color_hex,
                        alt_color_hex=alt_hex,
                        delay_sec=delay_sec,
                    )
                )
            elif act.kind == "event":
                self.hass.bus.async_fire(act.reason, act.payload)

    def _is_tv_on(self) -> bool:
        tv_entity = self.config.get(CONF_TV_ENTITY)
        if not tv_entity:
            return True
        st = self.hass.states.get(tv_entity)
        if st is None:
            return True
        return st.state not in ("off", "standby", "unavailable", "unknown")

    async def _async_update_data(self) -> dict[str, Any]:
        # Let active simulated breaks run cleanly until _auto_unmute or manual unmute
        cur_brk = self.engine.state.active_break
        if cur_brk is not None and cur_brk.break_key.startswith("simulated:"):
            return self._build_status_snapshot()

        # Idle cleanly with zero polling when both muter and score lights are Off
        if self.muter_mode == MODE_OFF and self.score_lights_mode == LIGHTS_OFF:
            if self.engine.state.active_break is not None:
                # Never strand the TV muted if user switched Muter Mode to Off mid-commercial
                await self._set_mute(False)
                self.engine.state.last_auto_unmute_ts = time.time()
                self.engine.state.last_action = "Unmuted: Muter Mode turned Off"
            if self.engine.state.active_game is not None or self.engine.state.active_break is not None:
                self.engine.state.active_game = None
                self.engine.state.active_break = None
                self.engine.state.manual_hold = False
            return self._build_status_snapshot()

        # Also release any active break if Muter Mode alone was turned Off while Score Lights stay On
        if self.muter_mode == MODE_OFF and self.engine.state.active_break is not None:
            self.engine.state.active_break = None
            await self._set_mute(False)
            self.engine.state.last_auto_unmute_ts = time.time()
            self.engine.state.last_action = "Unmuted: Muter Mode turned Off"

        now_ts = time.time()
        tv_is_on = self._is_tv_on() or bool(self.test_event_id)
        if not tv_is_on:
            # Reset stateless IR assumed-mute tracking when the TV powers off
            self._assumed_muted = False
        games = list(self.hub.data or []) if self.hub else []

        # Inspect tv_entity and its active_child (if exposed by Universal / Harmony Media Player)
        tv_entity = str(self.config.get(CONF_TV_ENTITY) or "").strip()
        tv_st = self.hass.states.get(tv_entity) if tv_entity else None
        tv_attrs = (tv_st.attributes or {}) if tv_st else {}

        source_entity = self._resolve_active_source_entity()
        src_st = self.hass.states.get(source_entity) if source_entity else None
        src_attrs = (src_st.attributes or {}) if src_st else {}

        # Auto-detect DirecTV when the active source entity belongs to HA's directv integration
        dtv_info: dict[str, Any] = {}
        dtv_host = self._resolve_directv_host(source_entity) if tv_is_on else None
        dtv_active = False
        dtv_paused = False

        if tv_is_on and dtv_host:
            ha_sig = (src_attrs.get("media_channel"), src_attrs.get("media_title"))
            sig_changed = self._last_dtv_ha_sig is not None and ha_sig != self._last_dtv_ha_sig
            self._last_dtv_ha_sig = ha_sig

            # Poll /tv/getTuned every 30s during normal play (or immediately on channel/title change
            # or while actively skipping on DVR delay); back off 15s->30s->60s on Genie timeouts.
            cached_delay = int(self._last_dtv_info.get("tape_delay", 0)) if self._last_dtv_info else 0
            in_dvr_break = (
                self.engine.state.active_break is not None
                and cached_delay >= 35
            )
            poll_interval = 5.0 if in_dvr_break else 30.0
            need_fresh_dtv = (
                not self._last_dtv_info
                or sig_changed
                or (now_ts - self._last_dtv_fetch_ts) >= poll_interval
            )

            if need_fresh_dtv and now_ts >= self._dtv_next_retry_ts:
                fetched = await async_fetch_directv_tuned(self.session, dtv_host, now_ts)
                if fetched:
                    self._dtv_fail_streak = 0
                    self._dtv_next_retry_ts = 0.0
                    self._last_dtv_info = fetched
                    self._last_dtv_fetch_ts = now_ts
                    dtv_info = fetched
                    cur_offset = fetched.get("offset", 0)
                    dtv_paused = (
                        (src_st is not None and src_st.state == "paused")
                        or (
                            self._prev_dtv_offset is not None
                            and abs(cur_offset - self._prev_dtv_offset) <= 1
                            and (now_ts - self._prev_dtv_poll_ts) >= 3.5
                        )
                    )
                    self._prev_dtv_offset = cur_offset
                    self._prev_dtv_poll_ts = now_ts
                    dtv_active = True
                else:
                    # Exponential backoff (15s -> 30s -> 60s) so we never pile onto a wedged Genie
                    self._dtv_fail_streak += 1
                    backoff_sec = min(60.0, 15.0 * (2 ** (self._dtv_fail_streak - 1)))
                    self._dtv_next_retry_ts = now_ts + backoff_sec
                    self._last_dtv_info = {}
            elif self._last_dtv_info and self._dtv_fail_streak == 0:
                # Extrapolate cached Genie position smoothly between 30s polls
                dtv_paused = src_st is not None and src_st.state == "paused"
                elapsed = max(0, int(now_ts - self._last_dtv_fetch_ts))
                base_screen = int(self._last_dtv_info.get("screen_ts", int(now_ts)))
                extrap_screen = base_screen if dtv_paused else min(int(now_ts), base_screen + elapsed)
                extrap_delay = max(0, int(now_ts) - extrap_screen)
                dtv_info = {
                    **self._last_dtv_info,
                    "screen_ts": extrap_screen,
                    "tape_delay": extrap_delay,
                    "offset": int(self._last_dtv_info.get("offset", 0)) + (0 if dtv_paused else elapsed),
                }
                dtv_active = True
            if not dtv_active and (src_attrs.get("media_title") or src_attrs.get("source") or src_attrs.get("media_channel")):
                # Fallback to HA's directv entity attributes when /tv/getTuned times out
                dtv_active = True
        else:
            self._last_dtv_info = {}
            self._last_dtv_ha_sig = None

        # Streaming state/app/title come from active_child (falling back to tv_entity attributes)
        stream_state = None if dtv_active else (src_st.state if src_st else (tv_st.state if tv_st else None))
        stream_app = None if dtv_active else (src_attrs.get("app_name") or tv_attrs.get("app_name"))
        stream_title = None if dtv_active else (src_attrs.get("media_title") or tv_attrs.get("media_title"))

        # Match active game
        if self.test_event_id:
            matched_game = next((g for g in games if g.event_id == self.test_event_id), None)
            source_type = SOURCE_DIRECTV if dtv_active else SOURCE_STREAMING
        else:
            snapshot = SourceSnapshot(
                tv_is_on=tv_is_on,
                manual_game_id=self.manual_game_id,
                streaming_state=stream_state,
                streaming_app=stream_app,
                streaming_title=stream_title,
                dtv_active=dtv_active,
                dtv_channel=dtv_info.get("major") or src_attrs.get("source") or src_attrs.get("media_channel"),
                dtv_callsign=dtv_info.get("callsign"),
                dtv_title=dtv_info.get("title") or src_attrs.get("media_title"),
                dtv_tape_delay=int(dtv_info.get("tape_delay", 0)),
            )
            matched_game, source_type = match_active_game(
                snapshot=snapshot,
                games=games,
                prev_game=self.engine.state.active_game,
                prev_source_type=self.engine.state.source_type,
                prev_dtv_channel=self.last_playback.dtv_channel if self.last_playback else None,
                excluded_channels=self.engine.config.excluded_channels,
            )

        cur_tv_source = tv_attrs.get("source")
        tv_source_unchanged = (
            self._last_tv_source is not None
            and cur_tv_source is not None
            and cur_tv_source == self._last_tv_source
        )

        is_transient_hold = False
        if matched_game is None or source_type is None:
            # Split transient tuner/child/network blips from real channel/app switches (~5s)
            if self.engine.state.active_game is not None and self.engine.state.source_type is not None:
                active_still_live = any(
                    g.event_id == self.engine.state.active_game.event_id and g.state_code != "post"
                    for g in games
                )
                debounce_limit = missed_match_debounce_limit(
                    tv_is_on=tv_is_on,
                    prev_source_type=self.engine.state.source_type,
                    dtv_host_present=bool(dtv_host),
                    dtv_active=dtv_active,
                    source_state=src_st.state if src_st else None,
                    stream_app=stream_app,
                    tv_source_unchanged=tv_source_unchanged and active_still_live,
                )
                if debounce_limit is None or self._missed_match_polls < debounce_limit:
                    self._missed_match_polls += 1
                    if debounce_limit is not None and debounce_limit <= CONFIRMED_SWITCH_DEBOUNCE_POLLS:
                        # Likely a real channel/app switch — wait 1 poll without firing new mutes
                        return self._build_status_snapshot()
                    # Transient Genie/child/network blip — keep polling ESPN so breaks still mute/unmute on time
                    matched_game = self.engine.state.active_game
                    source_type = self.engine.state.source_type
                    is_transient_hold = True

        if matched_game is None or source_type is None:
            self._missed_match_polls = 0
            self._last_tv_source = None
            # Auto-clear manual_game_id once a manually picked game finishes
            if self.manual_game_id != "auto":
                picked = next((g for g in games if g.event_id == self.manual_game_id), None)
                if picked is None or picked.state_code == "post":
                    self.manual_game_id = "auto"
            actions = self.engine.clear_game(tv_is_on=tv_is_on, now_ts=now_ts)
            if actions:
                await self._execute_actions(actions)
            self.last_event_state = None
            return self._build_status_snapshot()

        if not is_transient_hold:
            self._missed_match_polls = 0
            if cur_tv_source is not None:
                self._last_tv_source = str(cur_tv_source)

        if is_transient_hold and self.last_playback is not None:
            prev_pb = self.last_playback
            playback = PlaybackState(
                source_type=source_type,
                screen_ts=int(now_ts) - int(prev_pb.tape_delay) if not prev_pb.is_paused else prev_pb.screen_ts,
                tape_delay=prev_pb.tape_delay,
                is_paused=prev_pb.is_paused,
                broadcast_delay_offset=self.broadcast_delay_offset,
                media_state=prev_pb.media_state,
                app_name=prev_pb.app_name,
                media_title=prev_pb.media_title,
                dtv_offset=prev_pb.dtv_offset,
                dtv_channel=prev_pb.dtv_channel,
            )
        else:
            playback = PlaybackState(
                source_type=source_type,
                screen_ts=int(dtv_info.get("screen_ts", int(now_ts))) if source_type == SOURCE_DIRECTV else int(now_ts),
                tape_delay=int(dtv_info.get("tape_delay", 0)) if source_type == SOURCE_DIRECTV else 0,
                is_paused=(
                    dtv_paused
                    if source_type == SOURCE_DIRECTV
                    else (source_type == SOURCE_STREAMING and stream_state == "paused")
                ),
                broadcast_delay_offset=self.broadcast_delay_offset,
                media_state=stream_state,
                app_name=stream_app,
                media_title=stream_title,
                dtv_offset=dtv_info.get("offset"),
                dtv_channel=dtv_info.get("major"),
            )
        self.last_playback = playback

        favs = self.hub.favorite_teams if self.hub else []
        event_state = await self.espn_client.async_fetch_event_state(
            league=matched_game.league,
            event_id=matched_game.event_id,
            first_seen_map=self.engine.state.live_break_first_seen_ts,
            favorite_teams=favs,
            now_ts=int(now_ts),
        )
        self.last_event_state = event_state

        actions = self.engine.tick(
            game=matched_game,
            playback=playback,
            event_state=event_state,
            mode=self.muter_mode,
            score_lights_mode=self.score_lights_mode,
            now_ts=now_ts,
        )
        if actions:
            await self._execute_actions(actions)

        return self._build_status_snapshot()

    def _build_status_snapshot(self) -> dict[str, Any]:
        st = self.engine.state
        brk = st.active_break
        now_ts = time.time()
        unmute_in = None
        if brk is not None:
            unmute_in = max(0, int(brk.unmute_wall_ts - now_ts))

        if brk is not None and brk.break_key.startswith("simulated:"):
            label = brk.break_type.replace("_", " ").title()
            status_text = f"Break: {label} ({unmute_in}s)"
        elif self.muter_mode == MODE_OFF and self.score_lights_mode == LIGHTS_OFF:
            status_text = "Off"
        elif st.manual_hold:
            status_text = "Manual Hold (Phone Call Mode)"
        elif brk is not None:
            label = brk.break_type.replace("_", " ").title()
            status_text = f"Break: {label} ({unmute_in}s)"
        elif st.active_game is not None:
            status_text = f"Watching: {st.active_game.matchup}"
        else:
            status_text = "Idle"

        if self.last_playback and self.last_playback.source_type == SOURCE_DIRECTV:
            eff_delay = self.last_playback.tape_delay
            pb_status = f"Delayed ({format_delay(eff_delay)})" if eff_delay >= 20 else "Live"
        else:
            eff_delay = self.broadcast_delay_offset
            pb_status = f"Stream Delay ({format_delay(eff_delay)})" if eff_delay > 0 else "Live"
        return {
            "status": status_text,
            "break_active": brk is not None,
            "break_type": brk.break_type if brk else None,
            "unmute_in_seconds": unmute_in,
            "active_game": st.active_game.to_dict() if st.active_game else None,
            "source_type": st.source_type,
            "playback_status": pb_status,
            "tape_delay_seconds": eff_delay,
            "manual_hold": st.manual_hold,
            "mode": self.muter_mode,
            "score_lights_mode": self.score_lights_mode,
            "last_action": st.last_action,
            "last_score_celebration": self.last_score_celebration,
        }
