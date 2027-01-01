"""Unit tests for CFB, NBA, NHL, MLB, Soccer adapters and async ESPNClient."""

from __future__ import annotations

import datetime
import unittest

from custom_components.gameday_companion.espn_client import ESPNClient
from custom_components.gameday_companion.sports import get_sport_adapter
from custom_components.gameday_companion.team_colors import TeamColors, resolve_team_colors


def _iso(ts: int) -> str:
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _FakeResponse:
    def __init__(self, payload: dict, status: int = 200) -> None:
        self._payload = payload
        self.status = status

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def json(self) -> dict:
        return self._payload


class _FakeSession:
    def __init__(self, responses: dict[str, dict]) -> None:
        self._responses = responses

    def get(self, url: str, **kwargs) -> _FakeResponse:
        for key, payload in self._responses.items():
            if key in url:
                return _FakeResponse(payload)
        return _FakeResponse({}, status=404)


class TestMultiSportAdapters(unittest.TestCase):
    def test_cfb_adapter_uses_college_timings(self) -> None:
        adapter = get_sport_adapter("CFB")
        timings = adapter.get_timings("streaming")
        self.assertEqual(timings["official_timeout"].unmute_ceiling, 180)
        self.assertEqual(timings["halftime"].unmute_ceiling, 1200)
        # CFB scoreboard URL must include groups=80&limit=100 for all FBS games
        client = ESPNClient(_FakeSession({}))
        self.assertIn("groups=80&limit=100", client.scoreboard_url("CFB"))

    def test_nba_adapter_detects_full_timeout_and_ignores_short_timeout(self) -> None:
        t0 = 1_700_000_000
        adapter = get_sport_adapter("NBA")
        ev = {
            "id": "nba1",
            "status": {"period": 3, "displayClock": "6:45", "type": {"name": "STATUS_IN_PROGRESS", "state": "in", "shortDetail": "6:45 - 3rd"}},
            "competitions": [{"competitors": []}],
        }
        summary = {
            "plays": [
                {"id": "1", "type": {"id": "16", "text": "20 Sec. Timeout"}, "text": "Lakers 20 sec timeout", "wallclock": _iso(t0), "period": {"number": 3}, "clock": {"displayValue": "7:10"}},
                {"id": "2", "type": {"id": "17", "text": "Full Timeout"}, "text": "Celtics full timeout", "wallclock": _iso(t0 + 50), "period": {"number": 3}, "clock": {"displayValue": "6:45"}},
            ]
        }
        state = adapter.parse_event_state("NBA", ev, summary, {}, now_ts=t0 + 55)
        self.assertEqual(len(state.breaks), 1)
        self.assertEqual(state.breaks[0].break_type, "full_timeout")
        self.assertEqual(state.breaks[0].start_ts, t0 + 50)

    def test_nhl_adapter_detects_intermission_and_favorite_goal(self) -> None:
        t0 = 1_700_000_000
        adapter = get_sport_adapter("NHL")
        ev = {
            "id": "nhl1",
            "status": {"period": 1, "displayClock": "0:00", "type": {"name": "STATUS_END_PERIOD", "state": "in", "shortDetail": "End of 1st"}},
            "competitions": [
                {
                    "competitors": [
                        {"homeAway": "home", "score": "1", "team": {"id": "1", "displayName": "Boston Bruins", "abbreviation": "BOS"}},
                    ]
                }
            ],
        }
        summary = {
            "plays": [
                {"id": "g1", "scoringPlay": True, "team": {"id": "1"}, "type": {"id": "505", "text": "Goal"}, "text": "Pastrnak scores!", "wallclock": _iso(t0 - 120), "period": {"number": 1}, "clock": {"displayValue": "2:00"}},
            ]
        }
        state = adapter.parse_event_state("NHL", ev, summary, {}, favorite_teams=["bruins"], now_ts=t0)
        self.assertTrue(any(b.break_type == "intermission" for b in state.breaks))
        self.assertEqual(len(state.scores), 1)
        self.assertEqual(state.scores[0].score_type, "goal")

    def test_mlb_adapter_detects_mid_inning_and_pitching_change(self) -> None:
        t0 = 1_700_000_000
        adapter = get_sport_adapter("MLB")
        ev = {
            "id": "mlb1",
            "status": {"period": 5, "type": {"name": "STATUS_IN_PROGRESS", "state": "in", "shortDetail": "Mid 5th"}},
            "competitions": [{"competitors": []}],
        }
        summary = {
            "plays": [
                {"id": "pc1", "type": {"id": "75", "text": "Pitching Substitution"}, "text": "Pitching Change: Reliever replaces Starter.", "wallclock": _iso(t0 - 300), "period": {"number": 4, "type": "Top"}},
            ]
        }
        state = adapter.parse_event_state("MLB", ev, summary, {}, now_ts=t0)
        btypes = {b.break_type for b in state.breaks}
        self.assertIn("inning_break", btypes)
        self.assertIn("pitching_change", btypes)

    def test_soccer_adapter_detects_halftime_and_goal_and_custom_slug(self) -> None:
        t0 = 1_700_000_000
        adapter = get_sport_adapter("soccer/sco.1")
        ev = {
            "id": "soc1",
            "status": {"period": 1, "displayClock": "45'", "type": {"name": "STATUS_HALFTIME", "state": "in", "shortDetail": "HT"}},
            "competitions": [
                {
                    "competitors": [
                        {"homeAway": "home", "score": "1", "team": {"id": "359", "displayName": "Arsenal", "abbreviation": "ARS"}},
                    ],
                    "details": [
                        {"scoringPlay": True, "team": {"id": "359"}, "clock": {"displayValue": "32'"}, "type": {"text": "Goal"}},
                    ],
                }
            ],
        }
        state = adapter.parse_event_state("soccer/sco.1", ev, {}, {}, favorite_teams=["arsenal"], now_ts=t0)
        self.assertEqual(len(state.breaks), 1)
        self.assertEqual(state.breaks[0].break_type, "halftime")
        self.assertEqual(len(state.scores), 1)
        self.assertEqual(state.scores[0].team_key, "arsenal")

    def test_dynamic_espn_team_color_resolution(self) -> None:
        colors = resolve_team_colors("0076b6", "b0b7bc")
        self.assertEqual(colors.color_a, (0, 118, 182))
        self.assertEqual(colors.color_b, (176, 183, 188))
        # Near-black secondary falls back to crisp white
        dark_alt = resolve_team_colors("c8102e", "000000")
        self.assertEqual(dark_alt.color_b, (255, 255, 255))
        # Explicit user override wins
        custom = resolve_team_colors("0076b6", "b0b7bc", override=TeamColors((1, 2, 3), (4, 5, 6)))
        self.assertEqual(custom.color_a, (1, 2, 3))
        # Diacritic-insensitive matching
        from custom_components.gameday_companion.team_colors import match_favorite_team
        self.assertEqual(match_favorite_team("Atlético Madrid", "ATM", ["atletico"]), "atletico")
        self.assertEqual(match_favorite_team("Montréal Canadiens", "MTL", ["montreal"]), "montreal")

    def test_nba_and_nhl_overtime_breaks_only_when_not_unequal(self) -> None:
        t0 = 1_700_000_000
        nba = get_sport_adapter("NBA")
        ev_nba_tied = {
            "id": "nba_ot",
            "status": {"period": 4, "displayClock": "0.0", "type": {"name": "STATUS_END_PERIOD", "state": "in", "shortDetail": "End of 4th"}},
            "competitions": [{"competitors": [{"score": "105"}, {"score": "105"}]}],
        }
        st_nba_tied = nba.parse_event_state("NBA", ev_nba_tied, {}, {}, now_ts=t0)
        self.assertEqual(st_nba_tied.live_break_type, "overtime_break")
        self.assertEqual(st_nba_tied.live_break_key, "ot_break:P4")

        ev_nba_uneq = {
            "id": "nba_end",
            "status": {"period": 4, "displayClock": "0.0", "type": {"name": "STATUS_END_PERIOD", "state": "in", "shortDetail": "End of 4th"}},
            "competitions": [{"competitors": [{"score": "110"}, {"score": "105"}]}],
        }
        st_nba_uneq = nba.parse_event_state("NBA", ev_nba_uneq, {}, {}, now_ts=t0)
        self.assertIsNone(st_nba_uneq.live_break_type)
        self.assertEqual(st_nba_uneq.breaks, [])

        nhl = get_sport_adapter("NHL")
        ev_nhl_tied = {
            "id": "nhl_ot",
            "status": {"period": 3, "displayClock": "0:00", "type": {"name": "STATUS_END_PERIOD", "state": "in", "shortDetail": "End of 3rd"}},
            "competitions": [{"competitors": [{"score": "3"}, {"score": "3"}]}],
        }
        st_nhl_tied = nhl.parse_event_state("NHL", ev_nhl_tied, {}, {}, now_ts=t0)
        self.assertEqual(st_nhl_tied.live_break_type, "overtime_break")
        self.assertEqual(st_nhl_tied.live_break_key, "ot_break:P3")

        ev_nhl_uneq = {
            "id": "nhl_end",
            "status": {"period": 3, "displayClock": "0:00", "type": {"name": "STATUS_END_PERIOD", "state": "in", "shortDetail": "End of 3rd"}},
            "competitions": [{"competitors": [{"score": "4"}, {"score": "3"}]}],
        }
        st_nhl_uneq = nhl.parse_event_state("NHL", ev_nhl_uneq, {}, {}, now_ts=t0)
        self.assertIsNone(st_nhl_uneq.live_break_type)
        self.assertEqual(st_nhl_uneq.breaks, [])


class TestESPNClient(unittest.IsolatedAsyncioTestCase):
    async def test_espn_client_fetches_and_sorts_multi_sport_games(self) -> None:
        session = _FakeSession(
            {
                "football/nfl/scoreboard": {
                    "events": [
                        {
                            "id": "nfl1",
                            "shortName": "SF @ SEA",
                            "date": "2026-12-25T20:00:00Z",
                            "status": {"period": 2, "displayClock": "5:00", "type": {"name": "STATUS_IN_PROGRESS", "state": "in", "shortDetail": "5:00 - 2nd"}},
                            "competitions": [
                                {
                                    "competitors": [
                                        {"homeAway": "away", "score": "14", "team": {"id": "8", "displayName": "Detroit Lions", "abbreviation": "DET"}},
                                        {"homeAway": "home", "score": "7", "team": {"id": "9", "displayName": "Green Bay Packers", "abbreviation": "GB"}},
                                    ],
                                    "broadcasts": [{"names": ["FOX"]}],
                                }
                            ],
                        }
                    ]
                },
                "basketball/nba/scoreboard": {
                    "events": [
                        {
                            "id": "nba1",
                            "shortName": "LAL @ BOS",
                            "date": "2026-12-25T18:00:00Z",
                            "status": {"period": 0, "displayClock": "0:00", "type": {"name": "STATUS_SCHEDULED", "state": "pre", "shortDetail": "7:00 PM"}},
                            "competitions": [
                                {
                                    "competitors": [
                                        {"homeAway": "away", "score": "0", "team": {"id": "13", "displayName": "Los Angeles Lakers", "abbreviation": "LAL"}},
                                        {"homeAway": "home", "score": "0", "team": {"id": "2", "displayName": "Boston Celtics", "abbreviation": "BOS"}},
                                    ],
                                    "broadcasts": [{"names": ["ESPN"]}],
                                }
                            ],
                        }
                    ]
                },
            }
        )
        client = ESPNClient(session)
        games = await client.async_fetch_games(["NBA", "NFL"], favorite_teams=["lions"])
        self.assertEqual(len(games), 2)
        self.assertEqual(games[0].event_id, "nfl1")
        self.assertTrue(games[0].is_favorite)
        self.assertEqual(games[0].broadcasts, ["FOX"])
        self.assertEqual(games[1].event_id, "nba1")

    async def test_espn_client_fetches_searchable_teams_list(self) -> None:
        session = _FakeSession(
            {
                "football/nfl/teams": {
                    "sports": [
                        {
                            "leagues": [
                                {
                                    "teams": [
                                        {"team": {"displayName": "San Francisco 49ers"}},
                                        {"team": {"displayName": "Detroit Lions"}},
                                    ]
                                }
                            ]
                        }
                    ]
                },
                "soccer/eng.1/teams": {
                    "sports": [
                        {
                            "leagues": [
                                {
                                    "teams": [
                                        {"team": {"displayName": "Arsenal"}},
                                    ]
                                }
                            ]
                        }
                    ]
                },
            }
        )
        client = ESPNClient(session)
        opts = await client.async_fetch_teams(["NFL", "EPL"])
        self.assertEqual(
            opts,
            [
                {"value": "Detroit Lions", "label": "NFL — Detroit Lions"},
                {"value": "San Francisco 49ers", "label": "NFL — San Francisco 49ers"},
                {"value": "Arsenal", "label": "EPL — Arsenal"},
            ],
        )


if __name__ == "__main__":
    unittest.main()
