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

    def test_live_fg_and_punt_pre_mute_respects_clock_and_quota(self) -> None:
        adapter = NFLAdapter()
        t0 = 1_700_000_000
        # Mid-Q2 Field Goal Good with open quota -> emits pre_to:<id>
        ev_fg = _make_nfl_event(
            period=2,
            clock="8:12",
            last_play={"id": "fg1", "type": {"id": "59", "text": "Field Goal Good"}, "text": "53 yd FG GOOD"},
        )
        st_fg = adapter.parse_event_state("NFL", ev_fg, {}, {}, now_ts=t0)
        self.assertEqual(st_fg.live_break_type, "official_timeout")
        self.assertEqual(st_fg.live_break_key, "pre_to:fg1")

        # Mid-Q3 Punt with open quota -> emits pre_to:<id>
        ev_punt = _make_nfl_event(
            period=3,
            clock="5:23",
            last_play={"id": "pt1", "type": {"id": "52", "text": "Punt"}, "text": "Waitman punts 44 yards"},
        )
        st_punt = adapter.parse_event_state("NFL", ev_punt, {}, {}, now_ts=t0)
        self.assertEqual(st_punt.live_break_type, "official_timeout")
        self.assertEqual(st_punt.live_break_key, "pre_to:pt1")

        # Late-Q2 Punt inside 3 minutes (2:09) -> does NOT pre-mute
        ev_late_punt = _make_nfl_event(
            period=2,
            clock="2:09",
            last_play={"id": "pt2", "type": {"id": "52", "text": "Punt"}, "text": "Waitman punts 53 yards"},
        )
        st_late = adapter.parse_event_state("NFL", ev_late_punt, {}, {}, now_ts=t0)
        self.assertIsNone(st_late.live_break_type)


if __name__ == "__main__":
    unittest.main()
