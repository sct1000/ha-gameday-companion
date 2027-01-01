"""Unit tests for the NFL ESPN GSIS sport adapter."""

from __future__ import annotations

import datetime
import unittest

from custom_components.gameday_companion.sports.nfl import NFLAdapter


def _iso(ts: int) -> str:
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _make_nfl_event(
    event_id: str = "401873051",
    status_name: str = "STATUS_IN_PROGRESS",
    period: int = 2,
    clock: str = "8:00",
    last_play: dict | None = None,
    sf_score: int = 14,
) -> dict:
    return {
        "id": event_id,
        "shortName": "SF @ SEA",
        "status": {
            "period": period,
            "displayClock": clock,
            "type": {"name": status_name, "state": "in", "shortDetail": f"{clock} - Q{period}"},
        },
        "competitions": [
            {
                "competitors": [
                    {"homeAway": "away", "score": str(sf_score), "team": {"id": "8", "displayName": "Detroit Lions", "abbreviation": "DET", "color": "0076b6", "alternateColor": "b0b7bc"}},
                    {"homeAway": "home", "score": "10", "team": {"id": "9", "displayName": "Green Bay Packers", "abbreviation": "GB", "color": "203731", "alternateColor": "ffb612"}},
                ],
                "situation": {"lastPlay": last_play or {}},
            }
        ],
    }


def _play(pid: str, tid: str, ttxt: str, txt: str, ts: int, q: int = 2, clk: str = "8:00") -> dict:
    return {
        "id": pid,
        "type": {"id": tid, "text": ttxt},
        "text": txt,
        "wallclock": _iso(ts),
        "period": {"number": q},
        "clock": {"displayValue": clk},
    }


class TestNFLAdapter(unittest.TestCase):
    def test_retroactive_post_review_official_timeout_is_backdated_and_capped(self) -> None:
        adapter = NFLAdapter()
        t0 = 1_700_000_000
        summary = {
            "drives": {
                "previous": [],
                "current": {
                    "plays": [
                        _play("p1", "5", "Rush", "J.Allen rushed for 4 yards. BUF challenged the ruling, and the play was UPHELD.", t0, q=4, clk="10:19"),
                        _play("p2", "74", "Official Timeout", "Official Timeout", t0 + 160, q=4, clk="10:19"),
                    ]
                },
            }
        }
        state = adapter.parse_event_state("NFL", _make_nfl_event(period=4, clock="10:19"), summary, {}, now_ts=t0 + 165)
        off_to = [b for b in state.breaks if b.break_key == "off_to:p2"][0]
        self.assertEqual(off_to.start_ts, t0 + 15)
        self.assertEqual(off_to.next_play_ts, t0 + 160)
        self.assertEqual(off_to.next_play_type, "Review Complete")

    def test_delayed_turnover_pulls_back_but_td_pat_and_injury_do_not(self) -> None:
        adapter = NFLAdapter()
        t0 = 1_700_000_000
        summary = {
            "drives": {
                "previous": [
                    {
                        "plays": [
                            _play("p1", "26", "Pass Interception", "Pass intercepted by SF.", t0, q=1, clk="10:00"),
                            _play("p2", "74", "Official Timeout", "Official Timeout", t0 + 70, q=1, clk="9:50"),
                            _play("p3", "5", "Rush", "Next drive rush.", t0 + 240, q=1, clk="9:45"),
                            _play("p4", "67", "Passing Touchdown", "Touchdown! Extra point is GOOD.", t0 + 400, q=1, clk="6:17"),
                            _play("p5", "74", "Official Timeout", "Official Timeout", t0 + 471, q=1, clk="6:17"),
                            _play("p6", "53", "Kickoff", "Kickoff.", t0 + 630, q=1, clk="6:17"),
                            _play("p7", "5", "Rush", "Player was injured during the play.", t0 + 800, q=1, clk="4:00"),
                            _play("p8", "74", "Official Timeout", "Official Timeout", t0 + 865, q=1, clk="4:00"),
                        ]
                    }
                ]
            }
        }
        state = adapter.parse_event_state("NFL", _make_nfl_event(period=1, clock="4:00"), summary, {}, now_ts=t0 + 870)
        by_key = {b.break_key: b for b in state.breaks}

        self.assertEqual(by_key["off_to:p2"].start_ts, t0 + 25)
        self.assertEqual(by_key["off_to:p5"].start_ts, t0 + 471)
        self.assertEqual(by_key["off_to:p8"].start_ts, t0 + 865)
        self.assertNotIn("injury:p7", by_key)

    def test_nfl_quota_and_cooldown_predicts_short_timeout_but_protects_major_events(self) -> None:
        adapter = NFLAdapter()
        t0 = 1_700_000_000
        summary = {
            "drives": {
                "previous": [
                    {
                        "plays": [
                            _play("p1", "5", "Rush", "Rush for 2 yards.", t0, q=1, clk="12:00"),
                            _play("p2", "74", "Official Timeout", "Official Timeout", t0 + 10, q=1, clk="12:00"),
                            _play("p3", "5", "Rush", "Play resumes.", t0 + 160, q=1, clk="11:40"),
                            _play("p4", "74", "Official Timeout", "Official Timeout", t0 + 200, q=1, clk="11:20"),
                            _play("p5", "5", "Rush", "Play resumes after 30s spot.", t0 + 240, q=1, clk="11:00"),
                            _play("p6", "59", "Field Goal Good", "Field goal is GOOD.", t0 + 250, q=1, clk="10:30"),
                            _play("p7", "74", "Official Timeout", "Official Timeout", t0 + 260, q=1, clk="10:30"),
                        ]
                    }
                ]
            }
        }
        state = adapter.parse_event_state("NFL", _make_nfl_event(period=1, clock="10:30"), summary, {}, now_ts=t0 + 265)
        by_key = {b.break_key: b for b in state.breaks}

        self.assertEqual(by_key["off_to:p2"].break_type, "official_timeout")
        self.assertEqual(by_key["off_to:p4"].break_type, "short_timeout")
        self.assertEqual(by_key["off_to:p7"].break_type, "official_timeout")

    def test_team_timeout_ignored_during_two_minute_drill(self) -> None:
        adapter = NFLAdapter()
        t0 = 1_700_000_000
        ev = _make_nfl_event(
            period=4,
            clock="1:15",
            last_play={"id": "p9", "type": {"id": "21", "text": "Timeout"}, "text": "Timeout #1 by SF"},
        )
        state = adapter.parse_event_state("NFL", ev, {}, {}, now_ts=t0)
        self.assertIsNone(state.live_break_type)
        self.assertEqual(state.breaks, [])

    def test_favorite_team_scoring_play_extracted(self) -> None:
        adapter = NFLAdapter()
        t0 = 1_700_000_000
        summary = {
            "drives": {
                "current": {
                    "plays": [_play("sp1", "67", "Passing Touchdown", "Goff pass to St. Brown for 25 yd TD", t0, q=2, clk="3:10")]
                }
            },
            "scoringPlays": [
                {
                    "id": "sp1",
                    "team": {"displayName": "Detroit Lions", "abbreviation": "DET"},
                    "scoringType": {"name": "touchdown"},
                    "clock": {"displayValue": "3:10"},
                    "period": {"number": 2},
                    "text": "Goff pass to St. Brown for 25 yd TD",
                }
            ],
        }
        state = adapter.parse_event_state("NFL", _make_nfl_event(), summary, {}, favorite_teams=["lions"], now_ts=t0 + 5)
        self.assertEqual(len(state.scores), 1)
        self.assertEqual(state.scores[0].team_key, "lions")
        self.assertEqual(state.scores[0].score_type, "touchdown")
        self.assertEqual(state.scores[0].start_ts, t0)
        self.assertEqual(state.scores[0].color_hex, "0076b6")

    def test_fg_punt_and_standalone_injury_do_not_false_mute_without_official_timeout(self) -> None:
        adapter = NFLAdapter()
        t0 = 1_700_000_000
        # Punt without [74: Official Timeout] must NOT pre-mute
        ev_punt = _make_nfl_event(
            period=2,
            clock="13:55",
            last_play={"id": "pt1", "type": {"id": "52", "text": "Punt"}, "text": "Stout punts 55 yards"},
        )
        st_punt = adapter.parse_event_state("NFL", ev_punt, {}, {}, now_ts=t0)
        self.assertIsNone(st_punt.live_break_type)
        self.assertEqual(st_punt.breaks, [])

        # Field Goal without [74: Official Timeout] must NOT pre-mute
        ev_fg = _make_nfl_event(
            period=2,
            clock="8:12",
            last_play={"id": "fg1", "type": {"id": "59", "text": "Field Goal Good"}, "text": "53 yd FG GOOD"},
        )
        st_fg = adapter.parse_event_state("NFL", ev_fg, {}, {}, now_ts=t0)
        self.assertIsNone(st_fg.live_break_type)

        # Standalone injury text without [74: Official Timeout] must NOT auto-mute
        ev_inj = _make_nfl_event(
            period=2,
            clock="11:48",
            last_play={"id": "inj1", "type": {"id": "5", "text": "Rush"}, "text": "Gibbs rush 1 yd. Player was injured during the play."},
        )
        st_inj = adapter.parse_event_state("NFL", ev_inj, {}, {}, now_ts=t0)
        self.assertIsNone(st_inj.live_break_type)
        self.assertEqual(st_inj.breaks, [])

    def test_end_of_regulation_tied_emits_overtime_break_and_deduplicates_review(self) -> None:
        from custom_components.gameday_companion.sports.nfl import NFL_STOPPAGE_PLAY_TYPES

        self.assertIn("79", NFL_STOPPAGE_PLAY_TYPES)
        adapter = NFLAdapter()
        t0 = 1_700_000_000
        seen_ts = t0 + 18
        ev = {
            "id": "401873156",
            "shortName": "BAL @ CIN",
            "status": {
                "period": 4,
                "displayClock": "0:00",
                "type": {"name": "STATUS_END_PERIOD", "state": "in", "shortDetail": "End of 4th"},
            },
            "competitions": [
                {
                    "competitors": [
                        {"homeAway": "away", "score": "30", "team": {"id": "33", "displayName": "Baltimore Ravens", "abbreviation": "BAL"}},
                        {"homeAway": "home", "score": "30", "team": {"id": "4", "displayName": "Cincinnati Bengals", "abbreviation": "CIN"}},
                    ],
                    "situation": {
                        "lastPlay": {
                            "id": "4018731564236",
                            "type": {"id": "79", "text": "End of Regulation"},
                            "text": "END QUARTER 4",
                        }
                    },
                }
            ],
        }
        summary = {
            "drives": {
                "previous": [
                    {
                        "plays": [
                            _play(
                                "4018731564213",
                                "3",
                                "Pass Incompletion",
                                "(No Huddle) J.Burrow spiked the ball to stop the clock. The Replay Official reviewed the game clock ruling, and the play was Upheld.",
                                t0,
                                q=4,
                                clk="0:01",
                            ),
                            _play(
                                "4018731564236",
                                "79",
                                "End of Regulation",
                                "END QUARTER 4",
                                t0,
                                q=4,
                                clk="0:00",
                            ),
                        ]
                    }
                ]
            }
        }
        first_seen = {"401873156:ot_break:P4": seen_ts}
        state = adapter.parse_event_state("NFL", ev, summary, first_seen, now_ts=t0 + 25)
        self.assertEqual(state.live_break_type, "overtime_break")
        self.assertEqual(state.live_break_key, "ot_break:P4")
        self.assertEqual([b.break_key for b in state.breaks], ["ot_break:P4"])
        self.assertEqual(state.breaks[0].break_type, "overtime_break")
        self.assertEqual(state.breaks[0].start_ts, seen_ts)

    def test_multi_overtime_end_period_emits_overtime_break(self) -> None:
        adapter = NFLAdapter()
        t0 = 1_700_000_000
        ev = _make_nfl_event(event_id="401874298", period=6, clock="15:00", sf_score=28)
        ev["competitions"][0]["competitors"][1]["score"] = "28"
        summary = {
            "drives": {
                "previous": [
                    {
                        "plays": [
                            _play("p_ot1_end", "2", "End Period", "End of OT.", t0, q=5, clk="0:00"),
                            _play("p_ot2_1", "5", "Rush", "Rush for 4 yards.", t0 + 122, q=6, clk="0:00"),
                        ]
                    }
                ]
            }
        }
        state = adapter.parse_event_state("CFB", ev, summary, {}, now_ts=t0 + 130)
        by_key = {b.break_key: b for b in state.breaks}
        self.assertIn("ot_break:P5", by_key)
        self.assertEqual(by_key["ot_break:P5"].break_type, "overtime_break")
        self.assertEqual(by_key["ot_break:P5"].next_play_ts, t0 + 122)

    def test_unequal_end_period_and_final_do_not_emit_overtime_break(self) -> None:
        adapter = NFLAdapter()
        t0 = 1_700_000_000
        ev_unequal = _make_nfl_event(
            status_name="STATUS_END_PERIOD",
            period=4,
            clock="0:00",
            sf_score=24,
            last_play={"id": "end4", "type": {"id": "2", "text": "End Period"}, "text": "END QUARTER 4"},
        )
        ev_unequal["competitions"][0]["competitors"][1]["score"] = "17"
        st_unequal = adapter.parse_event_state("NFL", ev_unequal, {}, {}, now_ts=t0)
        self.assertIsNone(st_unequal.live_break_type)
        self.assertEqual(st_unequal.breaks, [])

        ev_final = _make_nfl_event(
            status_name="STATUS_FINAL",
            period=4,
            clock="0:00",
            sf_score=24,
            last_play={"id": "end4", "type": {"id": "79", "text": "End of Regulation"}, "text": "END QUARTER 4"},
        )
        ev_final["status"]["type"]["state"] = "post"
        ev_final["competitions"][0]["competitors"][1]["score"] = "24"
        st_final = adapter.parse_event_state("NFL", ev_final, {}, {}, now_ts=t0)
        self.assertIsNone(st_final.live_break_type)
        self.assertEqual(st_final.breaks, [])

    def test_in_overtime_official_two_minute_and_team_timeouts(self) -> None:
        adapter = NFLAdapter()
        t0 = 1_700_000_000

        ev_off = _make_nfl_event(
            period=5,
            clock="6:10",
            last_play={"id": "ot_off", "type": {"id": "74", "text": "Official Timeout"}, "text": "Official Timeout at 6:10."},
        )
        self.assertEqual(adapter.parse_event_state("NFL", ev_off, {}, {}, now_ts=t0).live_break_type, "official_timeout")

        ev_2m = _make_nfl_event(
            period=5,
            clock="2:00",
            last_play={"id": "ot_2m", "type": {"id": "75", "text": "Two-minute warning"}, "text": "Two-Minute Warning"},
        )
        self.assertEqual(adapter.parse_event_state("NFL", ev_2m, {}, {}, now_ts=t0).live_break_type, "two_minute_warning")

        ev_to_ok = _make_nfl_event(
            period=5,
            clock="7:00",
            last_play={"id": "ot_to1", "type": {"id": "21", "text": "Timeout"}, "text": "Timeout #1 by CIN at 07:00."},
        )
        self.assertEqual(adapter.parse_event_state("NFL", ev_to_ok, {}, {}, now_ts=t0).live_break_type, "team_timeout")

        ev_to_late = _make_nfl_event(
            period=5,
            clock="1:30",
            last_play={"id": "ot_to2", "type": {"id": "21", "text": "Timeout"}, "text": "Timeout #2 by BAL at 01:30."},
        )
        self.assertIsNone(adapter.parse_event_state("NFL", ev_to_late, {}, {}, now_ts=t0).live_break_type)


if __name__ == "__main__":
    unittest.main()
