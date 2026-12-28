"""NFL sport adapter — ports battle-tested ESPN GSIS break & score logic."""

from __future__ import annotations

import time
from typing import Any

from ..const import SOURCE_DIRECTV
from ..models import BreakTiming, BreakWindow, ScoreEvent, SportEventState
from ..team_colors import match_favorite_team
from .base import SportAdapter, parse_clock_seconds, parse_iso_timestamp

NFL_STOPPAGE_PLAY_TYPES = {"74", "75", "2", "65", "66", "21"}

_MAJOR_EVENT_KEYWORDS = (
    "field goal",
    "touchdown",
    "extra point",
    "two-point",
    "safety",
    "fumble",
    "intercepted",
    "interception",
    "punt",
    "punts",
    "turnover on downs",
)


def _is_two_min_drill(q_num: int, clock_str: str) -> bool:
    if q_num not in (2, 4) and q_num < 5:
        return False
    sec = parse_clock_seconds(clock_str)
    return sec is not None and sec <= 120.0


class NFLAdapter(SportAdapter):
    """NFL ESPN GSIS parser with quota predictor, retroactive review guard, and TD+PAT protection."""

    sport_key = "nfl"
    stoppage_play_types = NFL_STOPPAGE_PLAY_TYPES
    halftime_resume_period = 3
    uses_game_clock_tick_unmute = True

    # Configurable overrides for subclasses like CFB
    full_break_ceiling: int = 155
    quarter_break_ceiling: int = 185
    halftime_ceiling: int = 840
    use_nfl_quota_predictor: bool = True

    def get_timings(self, source_type: str) -> dict[str, BreakTiming]:
        is_dtv = source_type == SOURCE_DIRECTV
        return {
            "official_timeout": BreakTiming(8 if is_dtv else 3, self.full_break_ceiling),
            "short_timeout": BreakTiming(8 if is_dtv else 2, 45),
            "team_timeout": BreakTiming(8 if is_dtv else 0, 40),
            "two_minute_warning": BreakTiming(10, 165),
            "quarter_break": BreakTiming(12, self.quarter_break_ceiling),
            "halftime": BreakTiming(15, self.halftime_ceiling),
            "review_timeout": BreakTiming(20, self.full_break_ceiling),
            "injury_timeout": BreakTiming(25, 165),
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
        clock = str(status_obj.get("displayClock", ""))

        comp = (event_json.get("competitions") or [{}])[0]
        sit = comp.get("situation") or {}
        last_play = sit.get("lastPlay") or {}
        play_id = str(last_play.get("id", ""))
        play_type = last_play.get("type") or {}
        play_type_id = str(play_type.get("id", ""))
        play_type_text = str(play_type.get("text", ""))
        play_text = str(last_play.get("text", ""))

        pt_lower = play_type_text.lower()
        txt_lower = play_text.lower()

        live_break_type: str | None = None
        live_break_key: str | None = None

        if status_name == "STATUS_HALFTIME" or play_type_id == "65" or (status_name == "STATUS_END_PERIOD" and period == 2):
            live_break_type = "halftime"
            live_break_key = f"halftime:P{period}"
        elif (status_name == "STATUS_END_PERIOD" and period in (1, 3)) or (play_type_id == "2" and period in (1, 3)):
            live_break_type = "quarter_break"
            live_break_key = f"qtr_end:P{period}"
        elif play_type_id == "75" or "two-minute warning" in txt_lower or "two-minute warning" in pt_lower or "two-minute timeout" in pt_lower:
            live_break_type = "two_minute_warning"
            live_break_key = f"2min:P{period}:{play_id}"
        elif play_type_id == "74" or "official timeout" in pt_lower:
            live_break_type = "official_timeout"
            live_break_key = f"off_to:{play_id or clock}"
        elif play_type_id == "21" and not _is_two_min_drill(period, clock):
            live_break_type = "team_timeout"
            live_break_key = f"team_to:{play_id or clock}"
        elif "challenged the " in txt_lower or "replay official reviewed" in txt_lower:
            live_break_type = "review_timeout"
            live_break_key = f"review:{play_id or clock}"
        elif "injured during the play" in txt_lower:
            live_break_type = "injury_timeout"
            live_break_key = f"injury:{play_id or clock}"

        team_id_to_fav: dict[str, str] = {}
        fav_scores: dict[str, int] = {}
        team_name_by_fav: dict[str, str] = {}
        team_colors_by_fav: dict[str, tuple[str, str]] = {}
        for c in comp.get("competitors") or []:
            t_obj = c.get("team") or {}
            c_tid = str(t_obj.get("id", ""))
            t_disp = str(t_obj.get("displayName", ""))
            t_abbr = str(t_obj.get("abbreviation", ""))
            fk = match_favorite_team(t_disp, t_abbr, favs)
            if fk and c_tid:
                team_id_to_fav[c_tid] = fk
                team_name_by_fav[fk] = t_disp or fk
                team_colors_by_fav[fk] = (str(t_obj.get("color", "")), str(t_obj.get("alternateColor", "")))
                try:
                    fav_scores[fk] = int(c.get("score", 0) or 0)
                except (ValueError, TypeError):
                    pass

        breaks_by_key: dict[str, BreakWindow] = {}
        scores_by_key: dict[str, ScoreEvent] = {}
        play_wallclock_by_id: dict[str, int] = {}
        floating_breaks_by_q: dict[int, int] = {}
        last_full_break_end_ts: int | None = None

        if summary_json:
            drives = list((summary_json.get("drives") or {}).get("previous") or [])
            cur_drive = (summary_json.get("drives") or {}).get("current")
            if cur_drive:
                drives.append(cur_drive)

            plays: list[dict[str, Any]] = []
            seen_pids: set[str] = set()
            for d in drives:
                if not d:
                    continue
                for p in d.get("plays") or []:
                    pid = str(p.get("id", ""))
                    if pid and pid not in seen_pids:
                        seen_pids.add(pid)
                        plays.append(p)

            prev_play_wc_ts: int | None = None
            prev_play_txt_l = ""

            for i, p in enumerate(plays):
                pid = str(p.get("id", ""))
                tid = str((p.get("type") or {}).get("id", ""))
                ttxt = str((p.get("type") or {}).get("text", ""))
                ttxt_l = ttxt.lower()
                txt = str(p.get("text", ""))
                txt_l = txt.lower()
                start_ts = parse_iso_timestamp(p.get("wallclock"))
                if start_ts is None:
                    continue

                if pid:
                    play_wallclock_by_id[pid] = start_ts

                q = int((p.get("period") or {}).get("number", 0) or 0)
                clk = str((p.get("clock") or {}).get("displayValue", ""))

                cur_prev_ts = prev_play_wc_ts
                cur_prev_txt_l = prev_play_txt_l
                prev_play_wc_ts = start_ts
                prev_play_txt_l = txt_l

                btype: str | None = None
                bkey: str | None = None
                if tid == "65" or (tid == "2" and q == 2):
                    btype = "halftime"
                    bkey = f"halftime:P{q}"
                elif tid == "2" and q in (1, 3):
                    btype = "quarter_break"
                    bkey = f"qtr_end:P{q}"
                elif tid == "75" or "two-minute warning" in txt_l or "two-minute warning" in ttxt_l or "two-minute timeout" in ttxt_l:
                    btype = "two_minute_warning"
                    bkey = f"2min:P{q}:{pid}"
                elif tid == "74" or "official timeout" in ttxt_l:
                    btype = "official_timeout"
                    bkey = f"off_to:{pid or clk}"
                elif tid == "21" and not _is_two_min_drill(q, clk):
                    btype = "team_timeout"
                    bkey = f"team_to:{pid or clk}"
                elif "challenged the " in txt_l or "replay official reviewed" in txt_l:
                    btype = "review_timeout"
                    bkey = f"review:{pid or clk}"
                elif "injured during the play" in txt_l:
                    btype = "injury_timeout"
                    bkey = f"injury:{pid or clk}"

                if not btype or not bkey:
                    continue

                orig_start_ts = start_ts
                retroactive_to = False
                if (
                    btype in ("quarter_break", "halftime")
                    and cur_prev_ts is not None
                    and start_ts == cur_prev_ts
                    and (status_name in ("STATUS_END_PERIOD", "STATUS_HALFTIME") or period <= q)
                ):
                    start_ts = first_seen_map.get(f"{event_id}:{bkey}", now)
                    orig_start_ts = start_ts

                if btype == "official_timeout" and cur_prev_ts is not None:
                    if (
                        (start_ts - cur_prev_ts) >= 95
                        or "challenged the " in cur_prev_txt_l
                        or "replay official reviewed" in cur_prev_txt_l
                    ):
                        start_ts = cur_prev_ts + 15
                        retroactive_to = True
                    elif (
                        (start_ts - cur_prev_ts) >= 55
                        and "injured" not in cur_prev_txt_l
                        and "touchdown" not in cur_prev_txt_l
                        and "extra point" not in cur_prev_txt_l
                        and "two-point" not in cur_prev_txt_l
                    ):
                        start_ts = cur_prev_ts + 25

                next_play_ts: int | None = None
                next_play_type: str | None = None
                followed_by_official_to = False
                for np in plays[i + 1 :]:
                    ntid = str((np.get("type") or {}).get("id", ""))
                    nwc_ts = parse_iso_timestamp(np.get("wallclock"))
                    if ntid == "74" and btype in ("injury_timeout", "review_timeout", "team_timeout"):
                        followed_by_official_to = True
                    if ntid not in NFL_STOPPAGE_PLAY_TYPES and nwc_ts is not None:
                        next_play_ts = nwc_ts
                        next_play_type = str((np.get("type") or {}).get("text", ""))
                        break

                if retroactive_to and next_play_ts is None:
                    next_play_ts = orig_start_ts
                    next_play_type = "Review Complete"

                if btype in ("injury_timeout", "review_timeout", "team_timeout"):
                    if followed_by_official_to:
                        continue
                    min_hist_dur = 75 if btype == "team_timeout" else 110
                    if next_play_ts is not None and (next_play_ts - start_ts) < min_hist_dur:
                        continue

                if self.use_nfl_quota_predictor and btype == "official_timeout" and not retroactive_to:
                    after_major_event = any(k in cur_prev_txt_l for k in _MAJOR_EVENT_KEYWORDS)
                    in_cooldown = (
                        last_full_break_end_ts is not None
                        and 0 <= (orig_start_ts - last_full_break_end_ts) < 105
                    )
                    quota_spent = q in (1, 2, 3, 4) and floating_breaks_by_q.get(q, 0) >= 4
                    if not after_major_event and (in_cooldown or quota_spent):
                        btype = "short_timeout"
                        if cur_prev_ts is not None and 0 <= (orig_start_ts - cur_prev_ts) < 75:
                            start_ts = min(orig_start_ts, max(orig_start_ts - 15, cur_prev_ts + 12))

                est_break_end = next_play_ts if next_play_ts is not None else (start_ts + self.full_break_ceiling)
                is_full_break = (
                    (next_play_ts is None and btype != "short_timeout")
                    or (next_play_ts is not None and (next_play_ts - start_ts) >= 95)
                )
                if is_full_break and btype not in ("halftime", "team_timeout"):
                    last_full_break_end_ts = est_break_end
                    if btype in ("official_timeout", "review_timeout"):
                        floating_breaks_by_q[q] = floating_breaks_by_q.get(q, 0) + 1

                breaks_by_key[bkey] = BreakWindow(
                    break_key=bkey,
                    break_type=btype,
                    start_ts=start_ts,
                    next_play_ts=next_play_ts,
                    next_play_type=next_play_type,
                    detail=f"{clk} - Q{q}",
                    play_text=txt,
                )

            # Extract favorite-team scoring plays from summary.scoringPlays
            for sp in summary_json.get("scoringPlays") or []:
                sp_id = str(sp.get("id", ""))
                t_obj = sp.get("team") or {}
                t_name = str(t_obj.get("displayName", ""))
                t_abbr = str(t_obj.get("abbreviation", ""))
                fav_key = match_favorite_team(t_name, t_abbr, favs)
                if not fav_key or not sp_id:
                    continue

                st_name = str((sp.get("scoringType") or {}).get("name", "")).lower() or "touchdown"
                skey = f"score:{sp_id}"
                dedup_score = f"{event_id}:{skey}"
                sp_ts = play_wallclock_by_id.get(sp_id) or first_seen_map.get(dedup_score)
                if not sp_ts:
                    first_seen_map[dedup_score] = now
                    sp_ts = now

                clk_disp = str((sp.get("clock") or {}).get("displayValue", ""))
                q_num = int((sp.get("period") or {}).get("number", 0) or 0)
                c_hex, alt_hex = team_colors_by_fav.get(fav_key, ("", ""))
                scores_by_key[skey] = ScoreEvent(
                    score_key=skey,
                    team_key=fav_key,
                    team_name=team_name_by_fav.get(fav_key, t_name or fav_key),
                    score_type="touchdown" if "touchdown" in st_name else ("field_goal" if "field" in st_name else st_name),
                    start_ts=int(sp_ts),
                    detail=f"{clk_disp} - Q{q_num}",
                    text=str(sp.get("text", "")),
                    color_hex=c_hex,
                    alt_color_hex=alt_hex,
                    has_wallclock=sp_id in play_wallclock_by_id,
                    wallclock_ts=play_wallclock_by_id.get(sp_id),
                )

        # Live scoreboard lastPlay fallback for scoring plays
        if play_id:
            lp_score_val = int(last_play.get("scoreValue", 0) or 0)
            lp_team_id = str((last_play.get("team") or {}).get("id", ""))
            lp_fav_key = team_id_to_fav.get(lp_team_id)
            is_td = "touchdown" in pt_lower or play_type_id in ("67", "68") or lp_score_val >= 6
            is_fg = play_type_id == "59" or "field goal good" in pt_lower or (lp_score_val == 3 and "field goal" in txt_lower)
            is_safety = "safety" in pt_lower or (lp_score_val == 2 and "safety" in txt_lower)
            if lp_fav_key and (is_td or is_fg or is_safety):
                skey = f"score:{play_id}"
                if skey not in scores_by_key:
                    dedup_score = f"{event_id}:{skey}"
                    sp_ts = play_wallclock_by_id.get(play_id) or first_seen_map.get(dedup_score)
                    if not sp_ts:
                        first_seen_map[dedup_score] = now
                        sp_ts = now
                    c_hex, alt_hex = team_colors_by_fav.get(lp_fav_key, ("", ""))
                    scores_by_key[skey] = ScoreEvent(
                        score_key=skey,
                        team_key=lp_fav_key,
                        team_name=team_name_by_fav.get(lp_fav_key, lp_fav_key),
                        score_type="touchdown" if is_td else ("field_goal" if is_fg else "safety"),
                        start_ts=int(sp_ts),
                        detail=short_detail,
                        text=play_text,
                        color_hex=c_hex,
                        alt_color_hex=alt_hex,
                        has_wallclock=play_id in play_wallclock_by_id,
                        wallclock_ts=play_wallclock_by_id.get(play_id),
                    )

        # Quota-aware live pre-muting on NFL Field Goals (59) & Punts (52) before ESPN posts [74: Official Timeout]
        if (
            live_break_type is None
            and state_code == "in"
            and status_name == "STATUS_IN_PROGRESS"
            and play_id
        ):
            is_live_fg = play_type_id == "59" or "field goal good" in pt_lower
            is_live_punt = (
                (play_type_id == "52" or "punt" in pt_lower)
                and "touchdown" not in txt_lower
                and "blocked" not in txt_lower
                and "fake" not in txt_lower
            )
            if is_live_fg or is_live_punt:
                clk_sec = parse_clock_seconds(clock)
                late_half_or_game = period in (2, 4) and clk_sec is not None and clk_sec <= 180
                quota_open = floating_breaks_by_q.get(period, 0) < 4
                cooldown_clear = last_full_break_end_ts is None or (now - last_full_break_end_ts) >= 105
                # Only pre-mute if summary doesn't already have a newer play or Official Timeout after this play
                has_followup_in_summary = False
                if summary_json:
                    found_lp = False
                    for p in plays:
                        pid = str(p.get("id", ""))
                        if pid == play_id:
                            found_lp = True
                            continue
                        if found_lp:
                            has_followup_in_summary = True
                            break
                if not late_half_or_game and quota_open and cooldown_clear and not has_followup_in_summary:
                    live_break_type = "official_timeout"
                    live_break_key = f"pre_to:{play_id}"

        # Ensure live scoreboard break is represented even before summary API catches up
        if live_break_type and live_break_key and live_break_key not in breaks_by_key:
            dedup_live = f"{event_id}:{live_break_key}"
            seen_ts = first_seen_map.setdefault(dedup_live, now)
            breaks_by_key[live_break_key] = BreakWindow(
                break_key=live_break_key,
                break_type=live_break_type,
                start_ts=seen_ts,
                detail=short_detail,
                play_text=play_text,
            )

        breaks = sorted(breaks_by_key.values(), key=lambda b: b.start_ts)
        scores = sorted(scores_by_key.values(), key=lambda s: s.start_ts)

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
            breaks=breaks,
            scores=scores,
            fav_scores=fav_scores,
        )
