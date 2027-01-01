"""NBA sport adapter — detects TV timeouts, full timeouts, quarter breaks, and halftime."""

from __future__ import annotations

import time
from typing import Any

from ..const import SOURCE_DIRECTV
from ..models import BreakTiming, BreakWindow, ScoreEvent, SportEventState
from ..team_colors import match_favorite_team
from .base import SportAdapter, parse_iso_timestamp, scores_are_unequal


class NBAAdapter(SportAdapter):
    """NBA / WNBA ESPN scoreboard & play-by-play adapter."""

    sport_key = "nba"
    stoppage_play_types = {"16", "17", "18", "19", "412", "584"}
    halftime_resume_period = 3
    uses_game_clock_tick_unmute = True

    def get_timings(self, source_type: str) -> dict[str, BreakTiming]:
        is_dtv = source_type == SOURCE_DIRECTV
        return {
            "official_timeout": BreakTiming(6 if is_dtv else 2, 150),
            "full_timeout": BreakTiming(6 if is_dtv else 2, 140),
            "quarter_break": BreakTiming(10, 150),
            "overtime_break": BreakTiming(10, 150),
            "halftime": BreakTiming(15, 900),
            "review_timeout": BreakTiming(15, 130),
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
        event_id = str(event_json.get("id", ""))
        status_obj = event_json.get("status") or {}
        status_type = status_obj.get("type") or {}
        status_name = str(status_type.get("name", ""))
        state_code = str(status_type.get("state", ""))
        short_detail = str(status_type.get("shortDetail") or status_type.get("detail") or "")
        period = int(status_obj.get("period", 0) or 0)
        clock = str(status_obj.get("displayClock", ""))

        comp = (event_json.get("competitions") or [{}])[0]
        unequal_scores = scores_are_unequal(comp)

        live_break_type: str | None = None
        live_break_key: str | None = None
        if status_name == "STATUS_HALFTIME" or (status_name == "STATUS_END_PERIOD" and period == 2):
            live_break_type = "halftime"
            live_break_key = f"halftime:P{period}"
        elif status_name == "STATUS_END_PERIOD" and period in (1, 3):
            live_break_type = "quarter_break"
            live_break_key = f"qtr_end:P{period}"
        elif state_code != "post" and (
            status_name == "STATUS_END_OF_REGULATION"
            or (status_name == "STATUS_END_PERIOD" and period >= 4 and not unequal_scores)
        ):
            live_break_type = "overtime_break"
            live_break_key = f"ot_break:P{period or 4}"

        team_id_to_fav: dict[str, tuple[str, str, str, str]] = {}
        fav_scores: dict[str, int] = {}
        for c in comp.get("competitors") or []:
            t_obj = c.get("team") or {}
            tid = str(t_obj.get("id", ""))
            t_name = str(t_obj.get("displayName", ""))
            t_abbr = str(t_obj.get("abbreviation", ""))
            fk = match_favorite_team(t_name, t_abbr, favorite_teams)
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

        breaks_by_key: dict[str, BreakWindow] = {}
        scores_by_key: dict[str, ScoreEvent] = {}
        play_id = ""
        play_type_id = ""
        play_type_text = ""
        play_text = ""

        plays = (summary_json or {}).get("plays") or []
        for i, p in enumerate(plays):
            pid = str(p.get("id", ""))
            ptype = p.get("type") or {}
            tid = str(ptype.get("id", ""))
            ttxt = str(ptype.get("text", ""))
            ttxt_l = ttxt.lower()
            txt = str(p.get("text", ""))
            txt_l = txt.lower()
            q = int((p.get("period") or {}).get("number", 0) or 0)
            clk = str((p.get("clock") or {}).get("displayValue", ""))
            wc_ts = parse_iso_timestamp(p.get("wallclock"))

            play_id = pid
            play_type_id = tid
            play_type_text = ttxt
            play_text = txt

            # Celebrate favorite-team 3-pointers / dunks (avoids flashing every 20s on routine layups/free throws)
            if p.get("scoringPlay") and ("three point" in txt_l or "3-pt" in txt_l or "dunk" in txt_l):
                pt_id = str((p.get("team") or {}).get("id", ""))
                if pt_id in team_id_to_fav:
                    fk, t_name, c_hex, alt_hex = team_id_to_fav[pt_id]
                    skey = f"nba_score:{pid}"
                    s_ts = wc_ts if wc_ts is not None else first_seen_map.setdefault(f"{event_id}:{skey}", now)
                    scores_by_key[skey] = ScoreEvent(
                        score_key=skey,
                        team_key=fk,
                        team_name=t_name,
                        score_type="three_pointer" if ("three" in txt_l or "3-pt" in txt_l) else "dunk",
                        start_ts=s_ts,
                        detail=f"{clk} - Q{q}",
                        text=txt,
                        color_hex=c_hex,
                        alt_color_hex=alt_hex,
                        has_wallclock=wc_ts is not None,
                        wallclock_ts=wc_ts,
                    )

            btype: str | None = None
            bkey: str | None = None
            if "end of 2nd" in txt_l or "halftime" in ttxt_l:
                btype = "halftime"
                bkey = f"halftime:P{q or 2}"
            elif "end period" in ttxt_l and q in (1, 3):
                btype = "quarter_break"
                bkey = f"qtr_end:P{q}"
            elif ("end period" in ttxt_l or "end of regulation" in ttxt_l) and q >= 4 and (
                "end of regulation" in ttxt_l
                or any(int((np.get("period") or {}).get("number", 0) or 0) > q for np in plays[i + 1 :])
                or (
                    state_code != "post"
                    and status_name in ("STATUS_END_PERIOD", "STATUS_END_OF_REGULATION")
                    and not unequal_scores
                )
            ):
                btype = "overtime_break"
                bkey = f"ot_break:P{q}"
            elif "official timeout" in ttxt_l or "tv timeout" in ttxt_l:
                btype = "official_timeout"
                bkey = f"off_to:{pid or clk}"
            elif "full timeout" in ttxt_l or ("timeout" in ttxt_l and "20" not in ttxt_l and "short" not in ttxt_l):
                btype = "full_timeout"
                bkey = f"full_to:{pid or clk}"
            elif "challenge" in txt_l or "instant replay" in ttxt_l:
                btype = "review_timeout"
                bkey = f"review:{pid or clk}"

            if not btype or not bkey:
                continue

            start_ts = wc_ts if wc_ts is not None else first_seen_map.setdefault(f"{event_id}:{bkey}", now)
            next_play_ts: int | None = None
            next_play_type: str | None = None
            for np in plays[i + 1 :]:
                nttxt_l = str((np.get("type") or {}).get("text", "")).lower()
                if "timeout" in nttxt_l or "end period" in nttxt_l or "end of regulation" in nttxt_l:
                    continue
                nwc = parse_iso_timestamp(np.get("wallclock"))
                if nwc is not None:
                    next_play_ts = nwc
                    next_play_type = str((np.get("type") or {}).get("text", ""))
                    break

            breaks_by_key[bkey] = BreakWindow(
                break_key=bkey,
                break_type=btype,
                start_ts=start_ts,
                next_play_ts=next_play_ts,
                next_play_type=next_play_type,
                detail=f"{clk} - Q{q}",
                play_text=txt,
            )

        if live_break_type and live_break_key and live_break_key not in breaks_by_key:
            seen_ts = first_seen_map.setdefault(f"{event_id}:{live_break_key}", now)
            breaks_by_key[live_break_key] = BreakWindow(
                break_key=live_break_key,
                break_type=live_break_type,
                start_ts=seen_ts,
                detail=short_detail,
                play_text=play_text,
            )

        return SportEventState(
            event_id=event_id,
            league=league,
            state_code=state_code,
            status_name=status_name,
            short_detail=short_detail,
            period=period,
            clock=clock,
            play_id=play_id,
            play_type_id=play_type_id,
            play_type_text=play_type_text,
            play_text=play_text,
            live_break_type=live_break_type,
            live_break_key=live_break_key,
            breaks=sorted(breaks_by_key.values(), key=lambda b: b.start_ts),
            scores=sorted(scores_by_key.values(), key=lambda s: s.start_ts),
            fav_scores=fav_scores,
        )
