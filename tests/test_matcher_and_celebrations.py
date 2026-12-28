"""Unit tests for source/game matching and score light celebrations."""

from __future__ import annotations

from dataclasses import dataclass
import unittest

from custom_components.gameday_companion.celebrations import ScoreCelebrationExecutor
from custom_components.gameday_companion.const import (
    SOURCE_DIRECTV,
    SOURCE_MANUAL,
    SOURCE_STREAMING,
)
from custom_components.gameday_companion.models import Game, TeamInfo
from custom_components.gameday_companion.sources.matcher import (
    CONFIRMED_SWITCH_DEBOUNCE_POLLS,
    TRANSIENT_BLIP_DEBOUNCE_POLLS,
    SourceSnapshot,
    match_active_game,
    missed_match_debounce_limit,
)


def _game(
    event_id: str,
    away: str,
    home: str,
    broadcasts: list[str],
    state_code: str = "in",
    is_favorite: bool = False,
) -> Game:
    return Game(
        event_id=event_id,
        league="NFL",
        matchup=f"{away} @ {home}",
        home=TeamInfo("1", f"{home} Team", home, home[:3].upper()),
        away=TeamInfo("2", f"{away} Team", away, away[:3].upper()),
        state_code=state_code,
        status_name="STATUS_IN_PROGRESS" if state_code == "in" else "STATUS_FINAL",
        short_detail="5:00 - 2nd",
        broadcasts=broadcasts,
        is_favorite=is_favorite,
    )


class TestSourceMatcher(unittest.TestCase):
    def test_directv_local_channel_and_redzone_exclusion(self) -> None:
        games = [
            _game("g1", "Lions", "Packers", ["FOX"]),
            _game("g2", "Bills", "Chiefs", ["ESPN"]),
        ]
        # User-configured local FOX channel 2 matches g1
        g, src = match_active_game(
            SourceSnapshot(dtv_active=True, dtv_channel="2"),
            games,
            local_channels={"FOX": "2"},
        )
        self.assertEqual(g.event_id, "g1")
        self.assertEqual(src, SOURCE_DIRECTV)

        # National preset ESPN channel 206 matches g2
        g, src = match_active_game(
            SourceSnapshot(dtv_active=True, dtv_channel="206"),
            games,
        )
        self.assertEqual(g.event_id, "g2")
        self.assertEqual(src, SOURCE_DIRECTV)

        # RedZone 703 is excluded
        g, src = match_active_game(
            SourceSnapshot(dtv_active=True, dtv_channel="703"),
            games,
        )
        self.assertIsNone(g)
        self.assertIsNone(src)

    def test_directv_dvr_retention_after_final(self) -> None:
        final_game = _game("g1", "Lions", "Packers", ["FOX"], state_code="post")
        # Retains tracking past STATUS_FINAL via prev_dtv_channel (no local channel config needed!)
        g, src = match_active_game(
            SourceSnapshot(dtv_active=True, dtv_channel="2", dtv_tape_delay=300),
            [final_game],
            prev_game=final_game,
            prev_source_type=SOURCE_DIRECTV,
            prev_dtv_channel="2",
        )
        self.assertIsNotNone(g)
        self.assertEqual(g.event_id, "g1")
        self.assertEqual(src, SOURCE_DIRECTV)

    def test_streaming_app_and_netflix_idle_retention(self) -> None:
        nf_game = _game("g3", "Ravens", "Texans", ["Netflix"])
        # Netflix with matching title locks onto game
        g, src = match_active_game(
            SourceSnapshot(streaming_state="playing", streaming_app="Netflix", streaming_title="Ravens at Texans Live"),
            [nf_game],
        )
        self.assertEqual(g.event_id, "g3")
        self.assertEqual(src, SOURCE_STREAMING)

        # During Netflix idle ad break, keeps tracking the already-locked game
        g, src = match_active_game(
            SourceSnapshot(streaming_state="idle", streaming_app="Netflix"),
            [nf_game],
            prev_game=nf_game,
            prev_source_type=SOURCE_STREAMING,
        )
        self.assertEqual(g.event_id, "g3")
        self.assertEqual(src, SOURCE_STREAMING)

        # Multi-channel / entertainment apps without a matching title MUST NOT match non-favorite games
        g, src = match_active_game(
            SourceSnapshot(streaming_state="playing", streaming_app="YouTube TV", streaming_title=""),
            [_game("g1", "Lions", "Packers", ["FOX"], is_favorite=False)],
        )
        self.assertIsNone(g)
        self.assertIsNone(src)

        # Favorite team live on YouTube TV / Prime Video with blank media_title DOES auto-match!
        g, src = match_active_game(
            SourceSnapshot(streaming_state="playing", streaming_app="YouTube TV", streaming_title=""),
            [_game("g1", "Lions", "Packers", ["FOX"], is_favorite=True)],
        )
        self.assertIsNotNone(g)
        self.assertEqual(g.event_id, "g1")
        self.assertEqual(src, SOURCE_STREAMING)

        # General app watching a movie whose title contains only 1 team name ("Heat" / "Ravens") MUST NOT false-trigger!
        g, src = match_active_game(
            SourceSnapshot(streaming_state="playing", streaming_app="Netflix", streaming_title="The Ravens Documentary"),
            [nf_game],
        )
        self.assertIsNone(g)

        # Abbreviation title ("RAV @ TEX") matches cleanly on general apps
        g, src = match_active_game(
            SourceSnapshot(streaming_state="playing", streaming_app="YouTube TV", streaming_title="RAV @ TEX"),
            [nf_game],
        )
        self.assertIsNotNone(g)
        self.assertEqual(g.event_id, "g3")

        # DirecTV HD callsign ("ESPNHD") matches "ESPN" broadcast
        g, src = match_active_game(
            SourceSnapshot(dtv_active=True, dtv_channel="999", dtv_callsign="ESPNHD"),
            [_game("g2", "Bills", "Chiefs", ["ESPN"])],
        )
        self.assertIsNotNone(g)
        self.assertEqual(g.event_id, "g2")

    def test_manual_override_and_tv_off(self) -> None:
        g1 = _game("g1", "Lions", "Packers", ["FOX"])
        g, src = match_active_game(
            SourceSnapshot(tv_is_on=True, manual_game_id="g1"),
            [g1],
        )
        self.assertEqual(g.event_id, "g1")
        self.assertEqual(src, SOURCE_MANUAL)

        g, src = match_active_game(
            SourceSnapshot(tv_is_on=False, manual_game_id="g1"),
            [g1],
        )
        self.assertIsNone(g)
        self.assertIsNone(src)

    def test_split_debounce_distinguishes_transient_blips_from_real_switches(self) -> None:
        # TV powered off -> immediate clear (0 polls)
        self.assertEqual(
            missed_match_debounce_limit(
                tv_is_on=False,
                prev_source_type=SOURCE_DIRECTV,
                dtv_host_present=True,
                dtv_active=False,
                source_state="off",
                stream_app=None,
            ),
            0,
        )
        # DirecTV Genie HTTP stall -> 60s transient hold
        self.assertEqual(
            missed_match_debounce_limit(
                tv_is_on=True,
                prev_source_type=SOURCE_DIRECTV,
                dtv_host_present=True,
                dtv_active=False,
                source_state="playing",
                stream_app=None,
            ),
            TRANSIENT_BLIP_DEBOUNCE_POLLS,
        )
        # Universal Media Player briefly drops active_child during Genie stall -> 60s transient hold
        self.assertEqual(
            missed_match_debounce_limit(
                tv_is_on=True,
                prev_source_type=SOURCE_DIRECTV,
                dtv_host_present=False,
                dtv_active=False,
                source_state="on",
                stream_app=None,
            ),
            TRANSIENT_BLIP_DEBOUNCE_POLLS,
        )
        # Confirmed DirecTV channel change (/tv/getTuned succeeded on non-game channel) -> fast clear
        self.assertEqual(
            missed_match_debounce_limit(
                tv_is_on=True,
                prev_source_type=SOURCE_DIRECTV,
                dtv_host_present=True,
                dtv_active=True,
                source_state="playing",
                stream_app=None,
            ),
            CONFIRMED_SWITCH_DEBOUNCE_POLLS,
        )
        # Confirmed switch to another streaming app (e.g. Spotify) -> fast clear
        self.assertEqual(
            missed_match_debounce_limit(
                tv_is_on=True,
                prev_source_type=SOURCE_DIRECTV,
                dtv_host_present=False,
                dtv_active=False,
                source_state="playing",
                stream_app="Spotify",
            ),
            CONFIRMED_SWITCH_DEBOUNCE_POLLS,
        )
        # Multi-minute Genie wedge while TV remains on same input ("Watch TV") -> indefinite hold (None)
        self.assertIsNone(
            missed_match_debounce_limit(
                tv_is_on=True,
                prev_source_type=SOURCE_DIRECTV,
                dtv_host_present=False,
                dtv_active=False,
                source_state="unavailable",
                stream_app=None,
                tv_source_unchanged=True,
            )
        )


@dataclass
class _FakeState:
    state: str
    attributes: dict


class _FakeStates:
    def __init__(self, initial: dict[str, _FakeState]) -> None:
        self._data = initial

    def get(self, entity_id: str) -> _FakeState | None:
        return self._data.get(entity_id)


class _FakeServices:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    async def async_call(self, domain: str, service: str, data: dict, blocking: bool = False) -> None:
        self.calls.append((domain, service, dict(data)))


class _FakeHass:
    def __init__(self, states: dict[str, _FakeState]) -> None:
        self.states = _FakeStates(states)
        self.services = _FakeServices()


class TestScoreCelebrationExecutor(unittest.IsolatedAsyncioTestCase):
    async def test_celebration_pauses_adaptive_lighting_and_restores_lights(self) -> None:
        hass = _FakeHass(
            {
                "light.tv_left": _FakeState("on", {"brightness": 180, "color_temp_kelvin": 3000}),
                "light.tv_right": _FakeState("off", {}),
                "switch.adaptive_lighting_media": _FakeState("on", {}),
            }
        )
        executor = ScoreCelebrationExecutor(
            hass,
            light_entities=["light.tv_left", "light.tv_right"],
            adaptive_lighting_switches=["switch.adaptive_lighting_media"],
            cycles=2,
            pulse_interval_sec=0.0,
        )
        ok = await executor.async_celebrate(color_hex="0076b6", alt_color_hex="b0b7bc")
        self.assertTrue(ok)

        calls = hass.services.calls
        # First call pauses adaptive lighting
        self.assertEqual(calls[0], ("switch", "turn_off", {"entity_id": "switch.adaptive_lighting_media"}))
        # Last call resumes adaptive lighting
        self.assertEqual(calls[-1], ("switch", "turn_on", {"entity_id": "switch.adaptive_lighting_media"}))
        # Prior light states restored before resuming adaptive lighting
        restore_calls = calls[-3:-1]
        self.assertIn(
            ("light", "turn_on", {"entity_id": "light.tv_left", "transition": 0.5, "brightness": 180, "color_temp_kelvin": 3000}),
            restore_calls,
        )
        self.assertIn(
            ("light", "turn_off", {"entity_id": "light.tv_right", "transition": 0.5}),
            restore_calls,
        )

    async def test_non_rgb_light_falls_back_to_brightness_pulse(self) -> None:
        hass = _FakeHass(
            {
                "light.dimmer_only": _FakeState("on", {"brightness": 120, "supported_color_modes": ["brightness"]}),
            }
        )
        executor = ScoreCelebrationExecutor(hass, light_entities=["light.dimmer_only"], cycles=2, pulse_interval_sec=0.0)
        ok = await executor.async_celebrate(color_hex="0076b6", alt_color_hex="b0b7bc")
        self.assertTrue(ok)
        pulse_calls = [c for c in hass.services.calls if c[1] == "turn_on" and c[2].get("transition") == 0.35]
        self.assertEqual(len(pulse_calls), 2)
        self.assertNotIn("rgb_color", pulse_calls[0][2])
        self.assertEqual(pulse_calls[0][2]["brightness"], 255)
        self.assertEqual(pulse_calls[1][2]["brightness"], 80)

    async def test_onoff_light_and_wled_effect_restore(self) -> None:
        hass = _FakeHass(
            {
                "light.relay_lamp": _FakeState("off", {"supported_color_modes": ["onoff"]}),
                "light.wled_strip": _FakeState("on", {"brightness": 200, "color_mode": "rgbw", "rgbw_color": [10, 20, 30, 255], "effect": "Rainbow", "supported_color_modes": ["rgbw"]}),
            }
        )
        executor = ScoreCelebrationExecutor(hass, light_entities=["light.relay_lamp", "light.wled_strip"], cycles=2, pulse_interval_sec=0.0)
        ok = await executor.async_celebrate(color_hex="0076b6", alt_color_hex="b0b7bc")
        self.assertTrue(ok)
        # On/off relay lamp never receives brightness or transition
        relay_calls = [c for c in hass.services.calls if c[2].get("entity_id") == "light.relay_lamp"]
        for _, _, data in relay_calls:
            self.assertNotIn("brightness", data)
            self.assertNotIn("transition", data)
        # WLED strip restores rgbw_color and effect
        wled_restore = [c for c in hass.services.calls if c[2].get("entity_id") == "light.wled_strip"][-1]
        self.assertEqual(wled_restore[2]["rgbw_color"], [10, 20, 30, 255])
        self.assertEqual(wled_restore[2]["effect"], "Rainbow")


if __name__ == "__main__":
    unittest.main()
