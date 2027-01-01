"""Unit & property-based tests for MuterEngine and DirecTV helpers."""

from __future__ import annotations

import unittest

from hypothesis import given, strategies as st

from custom_components.gameday_companion.const import (
    LIGHTS_ALWAYS,
    LIGHTS_LIVE_ONLY,
    LIGHTS_OFF,
    MODE_AUTO_MUTE,
    MODE_AUTO_MUTE_SKIP,
    MODE_AUTO_UNMUTE,
    MODE_DRY_RUN,
    SOURCE_DIRECTV,
    SOURCE_STREAMING,
)
from custom_components.gameday_companion.models import (
    BreakWindow,
    Game,
    MuterConfig,
    PlaybackState,
    ScoreEvent,
    SportEventState,
    TeamInfo,
)
from custom_components.gameday_companion.muter_engine import MuterEngine
from custom_components.gameday_companion.sources.directv import (
    clamp_directv_screen_ts,
    detect_directv_forward_jump,
    is_excluded_directv_channel,
)


def _game(league: str = "NFL", broadcasts: list[str] | None = None) -> Game:
    return Game(
        event_id="401",
        league=league,
        matchup="DET @ GB",
        home=TeamInfo("9", "Green Bay Packers", "Packers", "GB", 10),
        away=TeamInfo("8", "Detroit Lions", "Lions", "DET", 14),
        state_code="in",
        status_name="STATUS_IN_PROGRESS",
        short_detail="8:00 - 2nd",
        period=2,
        clock="8:00",
        broadcasts=broadcasts or ["FOX"],
        is_favorite=True,
        favorite_team_keys=["lions"],
    )


class TestMuterEngine(unittest.TestCase):
    @given(
        start_time=st.integers(min_value=1_600_000_000, max_value=1_900_000_000),
        offset=st.integers(min_value=0, max_value=20_000),
        now_delta=st.integers(min_value=-5_000, max_value=20_000),
    )
    def test_directv_screen_ts_never_exceeds_wallclock(self, start_time: int, offset: int, now_delta: int) -> None:
        now_ts = start_time + max(0, now_delta)
        screen_ts, tape_delay = clamp_directv_screen_ts(start_time, offset, now_ts)
        self.assertLessEqual(screen_ts, now_ts)
        self.assertGreaterEqual(tape_delay, 0)
        self.assertEqual(screen_ts + tape_delay, now_ts)

    def test_directv_redzone_excluded_and_forward_jump(self) -> None:
        self.assertTrue(is_excluded_directv_channel("703"))
        self.assertFalse(is_excluded_directv_channel("206"))
        self.assertTrue(detect_directv_forward_jump(1000, 1035, 5.0))
        self.assertFalse(detect_directv_forward_jump(1000, 1005, 5.0))

    def test_netflix_playing_idle_playing_instant_ad_break(self) -> None:
        engine = MuterEngine("Media Room")
        game = _game(broadcasts=["Netflix"])
        t0 = 1_700_000_000
        ev = SportEventState("401", "NFL", "in", "STATUS_IN_PROGRESS", "8:00 - 2nd", 2, "8:00", play_id="p1")

        acts = engine.tick(game, PlaybackState(SOURCE_STREAMING, t0, media_state="playing", app_name="Netflix"), ev, MODE_AUTO_MUTE, LIGHTS_OFF, t0)
        self.assertEqual(acts, [])

        acts = engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 5, media_state="idle", app_name="Netflix"), ev, MODE_AUTO_MUTE, LIGHTS_OFF, t0 + 5)
        self.assertEqual([a.kind for a in acts], ["mute", "event"])
        self.assertIsNotNone(engine.state.active_break)
        self.assertEqual(engine.state.active_break.break_type, "netflix_ad_break")

        acts = engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 95, media_state="playing", app_name="Netflix"), ev, MODE_AUTO_MUTE, LIGHTS_OFF, t0 + 95)
        self.assertEqual([a.kind for a in acts], ["unmute", "event"])
        self.assertIsNone(engine.state.active_break)

    def test_live_auto_mute_and_game_clock_tick_early_unmute(self) -> None:
        engine = MuterEngine("Media Room")
        game = _game()
        t0 = 1_700_000_000
        ev_brk = SportEventState(
            event_id="401",
            league="NFL",
            state_code="in",
            status_name="STATUS_IN_PROGRESS",
            short_detail="8:00 - 2nd",
            period=2,
            clock="8:00",
            play_id="p1",
            play_type_id="74",
            breaks=[BreakWindow("off_to:p1", "official_timeout", start_ts=t0)],
        )
        acts = engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 5), ev_brk, MODE_AUTO_MUTE, LIGHTS_OFF, t0 + 5)
        self.assertTrue(any(a.kind == "mute" for a in acts))
        self.assertIsNotNone(engine.state.active_break)

        ev_tick = SportEventState(
            event_id="401",
            league="NFL",
            state_code="in",
            status_name="STATUS_IN_PROGRESS",
            short_detail="7:54 - 2nd",
            period=2,
            clock="7:54",
            play_id="p1",
            play_type_id="74",
            breaks=ev_brk.breaks,
        )
        acts = engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 45), ev_tick, MODE_AUTO_MUTE, LIGHTS_OFF, t0 + 45)
        self.assertTrue(any(a.kind == "unmute" for a in acts))
        self.assertIn("game clock ticked", engine.state.last_action)
        self.assertIsNone(engine.state.active_break)

    def test_directv_dvr_auto_skip_and_catchup_remainder_mute(self) -> None:
        engine = MuterEngine("Media Room")
        game = _game()
        t0 = 1_700_000_000
        ev = SportEventState(
            event_id="401",
            league="NFL",
            state_code="in",
            status_name="STATUS_IN_PROGRESS",
            short_detail="8:00 - 2nd",
            period=2,
            clock="8:00",
            breaks=[BreakWindow("off_to:p1", "official_timeout", start_ts=t0)],
        )
        pb = PlaybackState(SOURCE_DIRECTV, screen_ts=t0 + 10, tape_delay=100)
        acts = engine.tick(game, pb, ev, MODE_AUTO_MUTE_SKIP, LIGHTS_OFF, now_ts=t0 + 110)

        kinds = [a.kind for a in acts]
        self.assertIn("dvr_skip", kinds)
        skip_act = [a for a in acts if a.kind == "dvr_skip"][0]
        self.assertEqual(skip_act.payload["num_skips"], 3)
        self.assertIn("mute", kinds)
        self.assertIsNotNone(engine.state.active_break)

    def test_phone_call_mode_and_hybrid_auto_unmute(self) -> None:
        engine = MuterEngine("Media Room")
        game = _game()
        t0 = 1_700_000_000
        ev = SportEventState("401", "NFL", "in", "STATUS_IN_PROGRESS", "8:00 - 2nd", 2, "8:00", play_id="p1")
        pb = PlaybackState(SOURCE_STREAMING, screen_ts=t0)

        engine.tick(game, pb, ev, MODE_AUTO_UNMUTE, LIGHTS_OFF, t0)
        engine.handle_manual_mute_change(True, MODE_AUTO_UNMUTE, t0 + 10, pb, ev)
        self.assertIsNotNone(engine.state.active_break)
        self.assertEqual(engine.state.active_break.triggered_by, "manual")

        engine.state.active_break = None
        engine.state.last_auto_unmute_ts = t0 + 100
        engine.handle_manual_mute_change(True, MODE_AUTO_UNMUTE, t0 + 108, pb, ev)
        self.assertTrue(engine.state.manual_hold)

        engine.handle_manual_mute_change(False, MODE_AUTO_UNMUTE, t0 + 200, pb, ev)
        self.assertFalse(engine.state.manual_hold)

    def test_dry_run_emits_events_without_muting(self) -> None:
        engine = MuterEngine("Media Room")
        game = _game()
        t0 = 1_700_000_000
        ev = SportEventState(
            "401", "NFL", "in", "STATUS_IN_PROGRESS", "8:00 - 2nd", 2, "8:00",
            breaks=[BreakWindow("off_to:p1", "official_timeout", start_ts=t0)],
        )
        acts = engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 5), ev, MODE_DRY_RUN, LIGHTS_OFF, t0 + 5)
        self.assertEqual([a.kind for a in acts], ["event"])
        self.assertTrue(acts[0].payload["dry_run"])

    def test_zero_spoiler_score_celebrations_seed_old_and_trigger_on_dvr_time(self) -> None:
        engine = MuterEngine("Media Room")
        game = _game()
        t0 = 1_700_000_000
        ev = SportEventState(
            "401",
            "NFL",
            "in",
            "STATUS_IN_PROGRESS",
            "5:00 - 2nd",
            2,
            "5:00",
            scores=[
                ScoreEvent("score:old", "lions", "Detroit Lions", "touchdown", start_ts=t0 - 300, wallclock_ts=t0 - 300),
                ScoreEvent("score:new", "lions", "Detroit Lions", "touchdown", start_ts=t0 + 100, wallclock_ts=t0 + 100),
            ],
        )
        acts = engine.tick(game, PlaybackState(SOURCE_DIRECTV, screen_ts=t0, tape_delay=200), ev, MODE_AUTO_MUTE, LIGHTS_ALWAYS, now_ts=t0 + 200)
        self.assertFalse(any(a.kind == "celebrate_score" for a in acts))

        acts = engine.tick(game, PlaybackState(SOURCE_DIRECTV, screen_ts=t0 + 110, tape_delay=200), ev, MODE_AUTO_MUTE, LIGHTS_ALWAYS, now_ts=t0 + 310)
        cel_acts = [a for a in acts if a.kind == "celebrate_score"]
        self.assertEqual(len(cel_acts), 1)
        self.assertEqual(cel_acts[0].payload["team_key"], "lions")
        self.assertTrue(cel_acts[0].payload["is_delayed"])

        engine2 = MuterEngine("Media Room")
        engine2.state.score_seeded_event_id = "401"
        acts2 = engine2.tick(game, PlaybackState(SOURCE_DIRECTV, screen_ts=t0 + 110, tape_delay=200), ev, MODE_AUTO_MUTE, LIGHTS_LIVE_ONLY, now_ts=t0 + 310)
        self.assertFalse(any(a.kind == "celebrate_score" for a in acts2))

    def test_muter_config_overrides_ceilings_and_manual_hold(self) -> None:
        cfg = MuterConfig(
            room_name="Den",
            manual_hold_window_sec=5.0,
            unmute_ceiling_overrides={"official_timeout": 90},
        )
        engine = MuterEngine(config=cfg)
        game = _game()
        t0 = 1_700_000_000
        ev = SportEventState(
            "401", "NFL", "in", "STATUS_IN_PROGRESS", "8:00 - 2nd", 2, "8:00",
            breaks=[BreakWindow("off_to:p1", "official_timeout", start_ts=t0)],
        )
        engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 5), ev, MODE_AUTO_MUTE, LIGHTS_OFF, t0 + 5)
        self.assertIsNotNone(engine.state.active_break)
        self.assertEqual(engine.state.active_break.unmute_screen_ts, t0 + 90)

        # Re-muting 8s after auto-unmute (> 5.0s configured window) should NOT trigger manual_hold
        engine.state.active_break = None
        engine.state.last_auto_unmute_ts = t0 + 100
        engine.handle_manual_mute_change(True, MODE_AUTO_MUTE, t0 + 108, PlaybackState(SOURCE_STREAMING, t0 + 108), ev)
        self.assertFalse(engine.state.manual_hold)

    def test_broadcast_delay_offset_prevents_early_unmute_and_spoiled_scores(self) -> None:
        engine = MuterEngine("Den")
        game = _game()
        t0 = 1_700_000_000
        # 45s YouTube TV stream delay
        pb = PlaybackState(SOURCE_STREAMING, screen_ts=t0 + 50, broadcast_delay_offset=45)
        ev1 = SportEventState(
            "401", "NFL", "in", "STATUS_IN_PROGRESS", "8:00 - 2nd", 2, "8:00",
            play_id="p1", play_type_id="74",
            breaks=[BreakWindow("off_to:p1", "official_timeout", start_ts=t0)],
            fav_scores={"lions": 14},
        )
        acts = engine.tick(game, pb, ev1, MODE_AUTO_MUTE, LIGHTS_ALWAYS, now_ts=t0 + 50)
        self.assertTrue(any(a.kind == "mute" for a in acts))

        # 10s later, ESPN reports a new play & score jump +7, but viewer is 45s behind -> MUST NOT unmute or spoil score!
        pb2 = PlaybackState(SOURCE_STREAMING, screen_ts=t0 + 60, broadcast_delay_offset=45)
        ev2 = SportEventState(
            "401", "NFL", "in", "STATUS_IN_PROGRESS", "7:50 - 2nd", 2, "7:50",
            play_id="p2", play_type_id="5",
            breaks=ev1.breaks,
            fav_scores={"lions": 21},
        )
        acts2 = engine.tick(game, pb2, ev2, MODE_AUTO_MUTE, LIGHTS_ALWAYS, now_ts=t0 + 60)
        self.assertFalse(any(a.kind == "unmute" for a in acts2))
        self.assertFalse(any(a.kind == "celebrate_score" for a in acts2))

    def test_netflix_simulcast_watched_on_youtube_tv_still_uses_espn_muting(self) -> None:
        engine = MuterEngine("Den")
        game = _game(broadcasts=["Netflix", "FOX"])
        t0 = 1_700_000_000
        ev = SportEventState(
            "401", "NFL", "in", "STATUS_IN_PROGRESS", "8:00 - 2nd", 2, "8:00",
            play_id="p1", play_type_id="74",
            breaks=[BreakWindow("off_to:p1", "official_timeout", start_ts=t0)],
        )
        pb = PlaybackState(SOURCE_STREAMING, screen_ts=t0 + 5, media_state="playing", app_name="YouTube TV")
        acts = engine.tick(game, pb, ev, MODE_AUTO_MUTE, LIGHTS_OFF, now_ts=t0 + 5)
        self.assertTrue(any(a.kind == "mute" for a in acts))

    def test_nhl_second_intermission_does_not_early_unmute_on_period_2(self) -> None:
        engine = MuterEngine("Den")
        game = _game(league="NHL")
        t0 = 1_700_000_000
        ev_int = SportEventState(
            "401", "NHL", "in", "STATUS_END_PERIOD", "End of 2nd", 2, "0:00",
            breaks=[BreakWindow("intermission:P2", "intermission", start_ts=t0)],
        )
        acts = engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 15), ev_int, MODE_AUTO_MUTE, LIGHTS_OFF, now_ts=t0 + 15)
        self.assertTrue(any(a.kind == "mute" for a in acts))
        # Brief STATUS_IN_PROGRESS flicker while still period 2 MUST NOT unmute
        ev_flicker = SportEventState("401", "NHL", "in", "STATUS_IN_PROGRESS", "0:00 - 2nd", 2, "0:00", breaks=ev_int.breaks)
        acts2 = engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 30), ev_flicker, MODE_AUTO_MUTE, LIGHTS_OFF, now_ts=t0 + 30)
        self.assertFalse(any(a.kind == "unmute" for a in acts2))

    def test_soccer_halftime_unmutes_on_status_second_half(self) -> None:
        engine = MuterEngine("Den")
        game = _game(league="EPL")
        t0 = 1_700_000_000
        ev_ht = SportEventState(
            "401", "EPL", "in", "STATUS_HALFTIME", "HT", 2, "45'",
            breaks=[BreakWindow("halftime:STATUS_HALFTIME:P2", "halftime", start_ts=t0)],
        )
        acts = engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 20), ev_ht, MODE_AUTO_MUTE, LIGHTS_OFF, now_ts=t0 + 20)
        self.assertTrue(any(a.kind == "mute" for a in acts))
        # ESPN Soccer transitions to STATUS_SECOND_HALF (period=2) -> must trigger early unmute!
        ev_2h = SportEventState("401", "EPL", "in", "STATUS_SECOND_HALF", "46'", 2, "46'", breaks=ev_ht.breaks)
        engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 600), ev_2h, MODE_AUTO_MUTE, LIGHTS_OFF, now_ts=t0 + 600)
        acts_end = engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 605), ev_2h, MODE_AUTO_MUTE, LIGHTS_OFF, now_ts=t0 + 605)
        self.assertTrue(any(a.kind == "unmute" for a in acts_end))

    def test_manual_mute_during_soccer_halftime_unmutes_on_second_half(self) -> None:
        engine = MuterEngine("Den")
        game = _game(league="EPL")
        t0 = 1_700_000_000
        pb = PlaybackState(SOURCE_DIRECTV, screen_ts=t0, tape_delay=4)
        ev_ht = SportEventState(
            "401", "EPL", "in", "STATUS_HALFTIME", "HT", 1, "45'",
            live_break_type="halftime", live_break_key="halftime:STATUS_HALFTIME:P1",
        )
        engine.state.active_game = game
        engine.state.source_type = SOURCE_DIRECTV
        # User manually mutes during halftime -> inherits halftime break type (900s ceiling)
        engine.handle_manual_mute_change(True, MODE_AUTO_MUTE, t0 + 10, pb, ev_ht)
        self.assertIsNotNone(engine.state.active_break)
        self.assertEqual(engine.state.active_break.break_type, "halftime")
        self.assertEqual(engine.state.active_break.expected_duration, 900)
        # 2nd half kicks off 10 min later -> auto-unmutes!
        ev_2h = SportEventState("401", "EPL", "in", "STATUS_SECOND_HALF", "46'", 2, "46'")
        engine.tick(game, PlaybackState(SOURCE_DIRECTV, t0 + 600, tape_delay=4), ev_2h, MODE_AUTO_MUTE, LIGHTS_OFF, now_ts=t0 + 604)
        acts = engine.tick(game, PlaybackState(SOURCE_DIRECTV, t0 + 605, tape_delay=4), ev_2h, MODE_AUTO_MUTE, LIGHTS_OFF, now_ts=t0 + 609)
        self.assertTrue(any(a.kind == "unmute" for a in acts))

    def test_cord_cutter_45s_stream_delay_still_fires_on_when_live_score_lights_on_time(self) -> None:
        engine = MuterEngine("Den")
        game = _game()
        t0 = 1_700_000_000
        ev = SportEventState(
            "401", "NFL", "in", "STATUS_IN_PROGRESS", "5:00 - 2nd", 2, "5:00",
            scores=[ScoreEvent("score:1", "lions", "Detroit Lions", "touchdown", start_ts=t0 + 100, wallclock_ts=t0 + 100)],
        )
        # Tune in before score, then advance wallclock to t0 + 150 (effective_screen_ts = t0 + 105 with 45s YouTube TV lag)
        engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 50, broadcast_delay_offset=45), ev, MODE_AUTO_MUTE, LIGHTS_LIVE_ONLY, now_ts=t0 + 50)
        acts = engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 150, broadcast_delay_offset=45), ev, MODE_AUTO_MUTE, LIGHTS_LIVE_ONLY, now_ts=t0 + 150)
        self.assertTrue(any(a.kind == "celebrate_score" for a in acts))

    def test_smart_live_delay_skips_extra_wait_when_espn_already_lagging(self) -> None:
        engine = MuterEngine("Living Room")
        game = _game()
        t0 = 1_700_000_000
        # ESPN Official Timeout is already 15s behind wallclock -> mute immediately without extra 8s live_base_delay_sec
        ev_off = SportEventState(
            "401", "NFL", "in", "STATUS_IN_PROGRESS", "8:12 - 2nd", 2, "8:12",
            play_id="to1", play_type_id="74", play_type_text="Official Timeout",
            live_break_type="official_timeout", live_break_key="off_to:to1",
            breaks=[BreakWindow("off_to:to1", "official_timeout", start_ts=t0 - 15)],
        )
        acts = engine.tick(game, PlaybackState(SOURCE_DIRECTV, t0, tape_delay=1), ev_off, MODE_AUTO_MUTE, LIGHTS_OFF, now_ts=t0)
        self.assertTrue(any(a.kind == "mute" for a in acts))
        self.assertEqual(engine.state.active_break.break_key, "off_to:to1")

    def test_overtime_break_mutes_holds_on_79_and_unmutes_on_q5_kickoff(self) -> None:
        engine = MuterEngine("Living Room")
        game = _game()
        t0 = 1_700_000_000
        pb = PlaybackState(SOURCE_STREAMING, t0 + 15)
        ev_ot_brk = SportEventState(
            "401", "NFL", "in", "STATUS_END_PERIOD", "End of 4th", 4, "0:00",
            play_id="er1", play_type_id="79", play_type_text="End of Regulation",
            live_break_type="overtime_break", live_break_key="ot_break:P4",
            breaks=[BreakWindow("ot_break:P4", "overtime_break", start_ts=t0)],
        )
        acts = engine.tick(game, pb, ev_ot_brk, MODE_AUTO_MUTE, LIGHTS_OFF, now_ts=t0 + 15)
        self.assertTrue(any(a.kind == "mute" for a in acts))
        self.assertIsNotNone(engine.state.active_break)
        self.assertEqual(engine.state.active_break.break_type, "overtime_break")

        # Same End of Regulation stoppage play (even if status flickers IN_PROGRESS) must NOT early-unmute
        ev_flicker = SportEventState(
            "401", "NFL", "in", "STATUS_IN_PROGRESS", "0:00 - 4th", 4, "0:00",
            play_id="er2", play_type_id="79", play_type_text="End of Regulation",
            breaks=ev_ot_brk.breaks,
        )
        acts_hold = engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 60), ev_flicker, MODE_AUTO_MUTE, LIGHTS_OFF, now_ts=t0 + 60)
        self.assertFalse(any(a.kind == "unmute" for a in acts_hold))
        self.assertIsNotNone(engine.state.active_break)

        # Q5 Kickoff resumes play -> early-unmute immediately
        ev_ko = SportEventState(
            "401", "NFL", "in", "STATUS_IN_PROGRESS", "10:00 - OT", 5, "10:00",
            play_id="ko5", play_type_id="53", play_type_text="Kickoff",
            breaks=ev_ot_brk.breaks,
        )
        acts_unmute = engine.tick(game, PlaybackState(SOURCE_STREAMING, t0 + 180), ev_ko, MODE_AUTO_MUTE, LIGHTS_OFF, now_ts=t0 + 180)
        self.assertTrue(any(a.kind == "unmute" for a in acts_unmute))
        self.assertIsNone(engine.state.active_break)


if __name__ == "__main__":
    unittest.main()
