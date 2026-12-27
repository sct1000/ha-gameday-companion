"""MLB sport adapter — detects between-inning breaks and pitching changes."""

from __future__ import annotations

import time
from typing import Any

from ..const import SOURCE_DIRECTV
from ..models import BreakTiming, BreakWindow, ScoreEvent, SportEventState
from ..team_colors import match_favorite_team
from .base import SportAdapter, parse_iso_timestamp


class MLBAdapter(SportAdapter):
    """MLB ESPN scoreboard & play-by-play adapter."""

    sport_key = "mlb"
    stoppage_play_types = {"75", "76", "77", "78", "99"}
    uses_game_clock_tick_unmute = False  # Baseball has no game clock

    def get_timings(self, source_type: str) -> dict[str, BreakTiming]:
        is_dtv = source_type == SOURCE_DIRECTV
        return {
            "inning_break": BreakTiming(8 if is_dtv else 3, 125),
            "pitching_change": BreakTiming(10 if is_dtv else 4, 135),
            "review_timeout": BreakTiming(15, 130),
            "manual": BreakTiming(0, 125),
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

        sd_lower = short_detail.lower()
        live_break_type: str | None = None
        live_break_key: str | None = None
        if sd_lower.startswith("mid "):
            live_break_type = "inning_break"
            live_break_key = f"inning:top:{period}"
        elif sd_lower.startswith("end "):
            live_break_type = "inning_break"
            live_break_key = f"inning:bottom:{period}"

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
            wc_ts = parse_iso_timestamp(p.get("wallclock"))
            inning = int((p.get("period") or {}).get("number", 0) or 0)
            half = str((p.get("period") or {}).get("type", ""))

            play_id = pid
            play_type_id = tid
            play_type_text = ttxt
            play_text = txt

            if p.get("scoringPlay") or "home run" in txt_l:
                pt_id = str((p.get("team") or {}).get("id", ""))
                if pt_id in team_id_to_fav:
                    fk, t_name, c_hex, alt_hex = team_id_to_fav[pt_id]
                    skey = f"mlb_run:{pid}"
                    s_ts = wc_ts if wc_ts is not None else first_seen_map.setdefault(f"{event_id}:{skey}", now)
                    scores_by_key[skey] = ScoreEvent(
                        score_key=skey,
                        team_key=fk,
                        team_name=t_name,
                        score_type="home_run" if "home run" in txt_l else "run",
                        start_ts=s_ts,
                        detail=f"{half} {inning}".strip(),
                        text=txt,
                        color_hex=c_hex,
                        alt_color_hex=alt_hex,
                        has_wallclock=wc_ts is not None,
                        wallclock_ts=wc_ts,
                    )

            btype: str | None = None
            bkey: str | None = None
            if "pitching substitution" in ttxt_l or "pitching change" in txt_l:
                btype = "pitching_change"
                bkey = f"pitch:{pid}"
            elif "end inning" in ttxt_l or "end of" in txt_l:
                half_norm = "bottom" if "bot" in half.lower() else "top"
                btype = "inning_break"
                bkey = f"inning:{half_norm}:{inning}"

            if not btype or not bkey:
                continue

            start_ts = wc_ts if wc_ts is not None else first_seen_map.setdefault(f"{event_id}:{bkey}", now)
            next_play_ts: int | None = None
            next_play_type: str | None = None
            for np in plays[i + 1 :]:
                nttxt_l = str((np.get("type") or {}).get("text", "")).lower()
                if "substitution" in nttxt_l or "end inning" in nttxt_l:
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
                detail=f"{half} {inning}".strip(),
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
            clock="",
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
