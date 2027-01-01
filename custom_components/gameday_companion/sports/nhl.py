"""NHL sport adapter — detects TV media timeouts and 18-minute intermissions."""

from __future__ import annotations

import time
from typing import Any

from ..const import SOURCE_DIRECTV
from ..models import BreakTiming, BreakWindow, ScoreEvent, SportEventState
from ..team_colors import match_favorite_team
from .base import SportAdapter, parse_iso_timestamp, scores_are_unequal


class NHLAdapter(SportAdapter):
    """NHL ESPN scoreboard & play-by-play adapter."""

    sport_key = "nhl"
    stoppage_play_types = {"501", "516", "517", "518", "519", "520", "521"}
    halftime_resume_period = 2
    uses_game_clock_tick_unmute = True

    def get_timings(self, source_type: str) -> dict[str, BreakTiming]:
        is_dtv = source_type == SOURCE_DIRECTV
        return {
            "official_timeout": BreakTiming(6 if is_dtv else 2, 120),
            "intermission": BreakTiming(12, 1080),  # 18-minute NHL intermission
            "overtime_break": BreakTiming(10, 180),
            "review_timeout": BreakTiming(15, 120),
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

        comp = (event_json.get("competitions") or [{}])[0]
        unequal_scores = scores_are_unequal(comp)

        live_break_type: str | None = None
        live_break_key: str | None = None
        if status_name == "STATUS_END_PERIOD" and period in (1, 2):
            live_break_type = "intermission"
            live_break_key = f"intermission:P{period}"
        elif state_code != "post" and (
            status_name == "STATUS_END_OF_REGULATION"
            or (status_name == "STATUS_END_PERIOD" and period >= 3 and not unequal_scores)
        ):
            live_break_type = "overtime_break"
            live_break_key = f"ot_break:P{period or 3}"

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

            # Goal detection for favorite teams (exclude "Goalie Pulled" / "Goalie Change")
            if p.get("scoringPlay") or ("goal" in ttxt_l and "goalie" not in ttxt_l):
                pt_id = str((p.get("team") or {}).get("id", ""))
                if pt_id in team_id_to_fav:
                    fk, t_name, c_hex, alt_hex = team_id_to_fav[pt_id]
                    skey = f"nhl_goal:{pid}"
                    s_ts = wc_ts if wc_ts is not None else first_seen_map.setdefault(f"{event_id}:{skey}", now)
                    scores_by_key[skey] = ScoreEvent(
                        score_key=skey,
                        team_key=fk,
                        team_name=t_name,
                        score_type="goal",
                        start_ts=s_ts,
                        detail=f"{clk} - P{q}",
                        text=txt,
                        color_hex=c_hex,
                        alt_color_hex=alt_hex,
                        has_wallclock=wc_ts is not None,
                        wallclock_ts=wc_ts,
                    )

            btype: str | None = None
            bkey: str | None = None
            if "end period" in ttxt_l and q in (1, 2):
                btype = "intermission"
                bkey = f"intermission:P{q}"
            elif ("end period" in ttxt_l or "end of regulation" in ttxt_l) and q >= 3 and (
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
            elif "tv timeout" in txt_l or "official timeout" in ttxt_l or "media timeout" in txt_l:
                btype = "official_timeout"
                bkey = f"tv_to:{pid or clk}"
            elif "challenge" in txt_l or "video review" in txt_l:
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
                detail=f"{clk} - P{q}",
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
