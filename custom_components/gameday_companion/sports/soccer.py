"""Soccer sport adapter — halftime muting and favorite-team goal celebrations."""

from __future__ import annotations

import time
from typing import Any

from ..models import BreakTiming, BreakWindow, ScoreEvent, SportEventState
from ..team_colors import match_favorite_team
from .base import SportAdapter


class SoccerAdapter(SportAdapter):
    """Soccer ESPN scoreboard adapter (MLS, EPL, La Liga, Bundesliga, UEFA, Cups, etc.)."""

    sport_key = "soccer"
    halftime_resume_period = 2
    uses_game_clock_tick_unmute = False

    def get_timings(self, source_type: str) -> dict[str, BreakTiming]:
        return {
            "halftime": BreakTiming(15, 900),
            "manual": BreakTiming(0, 120),
        }

    def parse_event_state(
        self,
        league: str,
        event_json: dict[str, Any],
        summary_json: dict[str, Any] | None,
        first_seen_map: dict[str, int],
        favorite_teams: list[str] | set[str] | None = None,
        now_ts: int | None = None,
    ) -> SportEventState:
        now = int(now_ts if now_ts is not None else time.time())
        favs = favorite_teams or []
        event_id = str(event_json.get("id", ""))
        status_obj = event_json.get("status") or {}
        status_type = status_obj.get("type") or {}
        status_name = str(status_type.get("name", ""))
        state_code = str(status_type.get("state", ""))
        short_detail = str(status_type.get("shortDetail") or status_type.get("detail") or "")
        period = int(status_obj.get("period", 0) or 0)
        clock = str(status_obj.get("displayClock", ""))

        live_break_type: str | None = None
        live_break_key: str | None = None
        breaks: list[BreakWindow] = []
        if status_name in ("STATUS_HALFTIME", "STATUS_HALFTIME_ET", "STATUS_END_OF_REGULATION"):
            live_break_type = "halftime"
            live_break_key = f"halftime:{status_name}:P{period or 1}"
            seen_ts = first_seen_map.setdefault(f"{event_id}:{live_break_key}", now)
            breaks.append(
                BreakWindow(
                    break_key=live_break_key,
                    break_type="halftime",
                    start_ts=seen_ts,
                    detail=short_detail,
                )
            )

        comp = (event_json.get("competitions") or [{}])[0]
        team_id_to_fav: dict[str, tuple[str, str, str, str]] = {}
        fav_scores: dict[str, int] = {}
        for c in comp.get("competitors") or []:
            t_obj = c.get("team") or {}
            tid = str(t_obj.get("id", ""))
            t_name = str(t_obj.get("displayName", ""))
            t_abbr = str(t_obj.get("abbreviation", ""))
            fk = match_favorite_team(t_name, t_abbr, favs)
            if fk and tid:
                team_id_to_fav[tid] = (
                    fk,
                    t_name,
                    str(t_obj.get("color", "")),
                    str(t_obj.get("alternateColor", "")),
                )
                try:
                    fav_scores[fk] = int(c.get("score", 0) or 0)
                except (ValueError, TypeError):
                    pass

        scores: list[ScoreEvent] = []
        for idx, det in enumerate(comp.get("details") or []):
            if not det.get("scoringPlay"):
                continue
            dt_id = str((det.get("team") or {}).get("id", ""))
            if dt_id not in team_id_to_fav:
                continue
            fk, t_name, c_hex, alt_hex = team_id_to_fav[dt_id]
            clk_disp = str((det.get("clock") or {}).get("displayValue", ""))
            # Include detail index so two goals in the same minute or stoppage time never collide
            skey = f"soccer_goal:{fk}:{clk_disp}:{idx}"
            seen_ts = first_seen_map.setdefault(f"{event_id}:{skey}", now)
            scores.append(
                ScoreEvent(
                    score_key=skey,
                    team_key=fk,
                    team_name=t_name,
                    score_type="goal",
                    start_ts=seen_ts,
                    detail=clk_disp,
                    text=str((det.get("type") or {}).get("text", "Goal")),
                    color_hex=c_hex,
                    alt_color_hex=alt_hex,
                    has_wallclock=False,
                )
            )

        return SportEventState(
            event_id=event_id,
            league=league,
            state_code=state_code,
            status_name=status_name,
            short_detail=short_detail,
            period=period,
            clock=clock,
            live_break_type=live_break_type,
            live_break_key=live_break_key,
            breaks=breaks,
            scores=scores,
            fav_scores=fav_scores,
        )
