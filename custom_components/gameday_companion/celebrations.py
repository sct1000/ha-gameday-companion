"""Zero-spoiler score light celebration executor with Adaptive Lighting handoff."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
import logging
from typing import Any

from .team_colors import TeamColors, resolve_team_colors

_LOGGER = logging.getLogger(__name__)

_RGB_COLOR_MODES = frozenset({"rgb", "rgbw", "rgbww", "hs", "xy"})
_DIMMABLE_COLOR_MODES = frozenset({"brightness", "color_temp", "white", "rgb", "rgbw", "rgbww", "hs", "xy"})

# Shared per-entity locks so multiple rooms sharing a light or Adaptive Lighting switch never race
_SHARED_ENTITY_LOCKS: dict[str, asyncio.Lock] = {}


def _get_entity_lock(entity_id: str) -> asyncio.Lock:
    lock = _SHARED_ENTITY_LOCKS.get(entity_id)
    if lock is None:
        lock = asyncio.Lock()
        _SHARED_ENTITY_LOCKS[entity_id] = lock
    return lock


def _light_capability(attrs: dict[str, Any]) -> str:
    """Classify a light as 'rgb', 'dimmable', or 'onoff'."""
    modes = attrs.get("supported_color_modes")
    if not modes:
        return "rgb"
    mode_set = {str(m).lower() for m in modes}
    if mode_set & _RGB_COLOR_MODES:
        return "rgb"
    if mode_set & _DIMMABLE_COLOR_MODES:
        return "dimmable"
    return "onoff"


class ScoreCelebrationExecutor:
    """Animates configured HA light entities in team colors and restores prior state."""

    def __init__(
        self,
        hass: Any,
        light_entities: list[str],
        pause_switches: list[str] | None = None,
        adaptive_lighting_switches: list[str] | None = None,
        cycles: int = 8,
        pulse_interval_sec: float = 0.85,
    ) -> None:
        self._hass = hass
        self._light_entities = [e for e in light_entities if e]
        raw_switches = pause_switches if pause_switches is not None else adaptive_lighting_switches
        self._pause_switches = [s for s in (raw_switches or []) if s]
        self._cycles = cycles
        self._pulse_interval_sec = pulse_interval_sec
        self._lock = asyncio.Lock()

    @property
    def is_animating(self) -> bool:
        return self._lock.locked()

    async def async_celebrate(
        self,
        color_hex: str = "",
        alt_color_hex: str = "",
        override_colors: TeamColors | None = None,
        delay_sec: float = 0.0,
    ) -> bool:
        """Run alternating team-color pulse animation and restore prior light state."""
        if not self._light_entities or self._lock.locked():
            return False

        async with self._lock:
            if delay_sec > 0:
                await asyncio.sleep(delay_sec)

            # Acquire shared per-entity locks in deterministic sorted order to prevent multi-room races
            shared_ids = sorted(set(self._light_entities + self._pause_switches))
            async with AsyncExitStack() as stack:
                for eid in shared_ids:
                    await stack.enter_async_context(_get_entity_lock(eid))

                colors = resolve_team_colors(color_hex, alt_color_hex, override=override_colors)
                saved_lights = self._capture_light_states()
                paused_switches = await self._pause_adaptive_lighting()

                try:
                    for i in range(self._cycles):
                        rgb_even = list(colors.color_a if i % 2 == 0 else colors.color_b)
                        rgb_odd = list(colors.color_b if i % 2 == 0 else colors.color_a)
                        for idx, entity_id in enumerate(self._light_entities):
                            st = self._hass.states.get(entity_id)
                            attrs = (st.attributes or {}) if st else {}
                            cap = _light_capability(attrs)
                            if cap == "rgb":
                                rgb = rgb_even if idx % 2 == 0 else rgb_odd
                                await self._hass.services.async_call(
                                    "light",
                                    "turn_on",
                                    {
                                        "entity_id": entity_id,
                                        "rgb_color": rgb,
                                        "brightness": 255,
                                        "transition": 0.35,
                                    },
                                    blocking=False,
                                )
                            elif cap == "dimmable":
                                await self._hass.services.async_call(
                                    "light",
                                    "turn_on",
                                    {
                                        "entity_id": entity_id,
                                        "brightness": 255 if i % 2 == 0 else 80,
                                        "transition": 0.35,
                                    },
                                    blocking=False,
                                )
                            else:
                                # On/Off-only relay light: toggle cleanly without brightness/transition
                                svc = "turn_on" if i % 2 == 0 else "turn_off"
                                await self._hass.services.async_call(
                                    "light",
                                    svc,
                                    {"entity_id": entity_id},
                                    blocking=False,
                                )
                        await asyncio.sleep(self._pulse_interval_sec)
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning("Score light celebration failed: %s", err)
                finally:
                    await self._restore_lights(saved_lights)
                    await self._resume_adaptive_lighting(paused_switches)

            return True

    def _capture_light_states(self) -> list[dict[str, Any]]:
        captured: list[dict[str, Any]] = []
        for entity_id in self._light_entities:
            st = self._hass.states.get(entity_id)
            if st is None:
                continue
            attrs = st.attributes or {}
            captured.append(
                {
                    "entity_id": entity_id,
                    "was_on": st.state == "on",
                    "capability": _light_capability(attrs),
                    "color_mode": attrs.get("color_mode"),
                    "brightness": attrs.get("brightness"),
                    "color_temp_kelvin": attrs.get("color_temp_kelvin"),
                    "rgb_color": attrs.get("rgb_color"),
                    "rgbw_color": attrs.get("rgbw_color"),
                    "rgbww_color": attrs.get("rgbww_color"),
                    "effect": attrs.get("effect"),
                }
            )
        return captured

    async def _pause_adaptive_lighting(self) -> list[str]:
        paused: list[str] = []
        for sw in self._pause_switches:
            st = self._hass.states.get(sw)
            if st is not None and st.state == "on":
                domain = sw.split(".", 1)[0] if "." in sw else "switch"
                await self._hass.services.async_call(
                    domain, "turn_off", {"entity_id": sw}, blocking=True
                )
                paused.append(sw)
        return paused

    async def _resume_adaptive_lighting(self, paused: list[str]) -> None:
        for sw in paused:
            domain = sw.split(".", 1)[0] if "." in sw else "switch"
            await self._hass.services.async_call(
                domain, "turn_on", {"entity_id": sw}, blocking=False
            )

    async def _restore_lights(self, saved: list[dict[str, Any]]) -> None:
        for item in saved:
            entity_id = item["entity_id"]
            cap = item.get("capability", "rgb")
            if not item["was_on"]:
                off_data: dict[str, Any] = {"entity_id": entity_id}
                if cap != "onoff":
                    off_data["transition"] = 0.5
                await self._hass.services.async_call("light", "turn_off", off_data, blocking=True)
                continue

            data: dict[str, Any] = {"entity_id": entity_id}
            if cap != "onoff":
                data["transition"] = 0.5
                if item.get("brightness") is not None:
                    data["brightness"] = item["brightness"]
                cmode = str(item.get("color_mode") or "").lower()
                if cmode == "color_temp" and item.get("color_temp_kelvin") is not None:
                    data["color_temp_kelvin"] = item["color_temp_kelvin"]
                elif cmode == "rgbw" and item.get("rgbw_color") is not None:
                    data["rgbw_color"] = list(item["rgbw_color"])
                elif cmode == "rgbww" and item.get("rgbww_color") is not None:
                    data["rgbww_color"] = list(item["rgbww_color"])
                elif cmode in _RGB_COLOR_MODES and item.get("rgb_color") is not None:
                    data["rgb_color"] = list(item["rgb_color"])
                elif item.get("color_temp_kelvin") is not None:
                    data["color_temp_kelvin"] = item["color_temp_kelvin"]
                elif item.get("rgb_color") is not None:
                    data["rgb_color"] = list(item["rgb_color"])
                if item.get("effect") and str(item["effect"]).lower() not in ("none", "solid"):
                    data["effect"] = item["effect"]
            await self._hass.services.async_call("light", "turn_on", data, blocking=True)
