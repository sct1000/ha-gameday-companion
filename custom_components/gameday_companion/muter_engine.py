"""Pure-Python commercial muter, DVR auto-skipper, and zero-spoiler score engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .const import (
    DVR_CATCHUP_MARGIN_SEC,
    DVR_DELAY_THRESHOLD_SEC,
    DVR_MAX_SKIPS_PER_TICK,
    DVR_SKIP_INCREMENT_SEC,
    EVENT_COMMERCIAL_ENDED,
    EVENT_COMMERCIAL_STARTED,
    EVENT_FAVORITE_SCORED,
    LIGHTS_ALWAYS,
    LIGHTS_LIVE_ONLY,
    LIGHTS_OFF,
    MODE_AUTO_MUTE,
    MODE_AUTO_MUTE_SKIP,
    MODE_AUTO_UNMUTE,
    MODE_DRY_RUN,
    MODE_OFF,
    SOURCE_DIRECTV,
    SOURCE_STREAMING,
)
from .models import ActiveBreak, Game, MuterAction, MuterConfig, PlaybackState, SportEventState
from .sports import get_sport_adapter
from .sports.base import parse_clock_seconds


def format_delay(seconds: int) -> str:
    """Format DVR tape delay into human-readable string like '+4m 12s'."""
    if seconds < 60:
        return f"+{seconds}s"
    mins, secs = divmod(int(seconds), 60)
    return f"+{mins}m {secs}s"


@dataclass
class RoomMuterState:
    """Mutable per-room state owned by MuterEngine."""

    active_game: Game | None = None
    source_type: str | None = None
    prev_media_state: str | None = None
    active_break: ActiveBreak | None = None
    manual_hold: bool = False
    last_auto_mute_ts: float = 0.0
    last_auto_unmute_ts: float = 0.0
    last_action: str = "Initialized"
    seen_break_keys: set[str] = field(default_factory=set)
    seen_score_keys: set[str] = field(default_factory=set)
    score_seeded_event_id: str | None = None
    live_break_first_seen_ts: dict[str, int] = field(default_factory=dict)
    nfl_prev_fav_scores: dict[str, int] = field(default_factory=dict)
    last_nfl_score_celebrated_ts: dict[str, float] = field(default_factory=dict)


class MuterEngine:
    """Deterministic, pure-Python state machine for a single TV / room."""

    def __init__(self, room_name: str = "Room", config: MuterConfig | None = None) -> None:
        self.config = config or MuterConfig(room_name=room_name)
        self.room_name = self.config.room_name
        self.state = RoomMuterState()

    def clear_game(self, tv_is_on: bool = True, now_ts: float = 0.0) -> list[MuterAction]:
        """Clear active game state when TV turns off or user leaves the game."""
        actions: list[MuterAction] = []
        had_break = self.state.active_break is not None
        prev_brk = self.state.active_break
        self.state.active_game = None
        self.state.source_type = None
        self.state.active_break = None
        self.state.manual_hold = False
        if had_break and tv_is_on:
            self.state.last_auto_unmute_ts = now_ts
            self.state.last_action = "Unmuted: Left game / switched source"
            actions.append(MuterAction(kind="unmute", reason="Left game / switched app or source"))
            if prev_brk:
                actions.append(
                    MuterAction(
                        kind="event",
                        reason=EVENT_COMMERCIAL_ENDED,
                        payload={
                            "room": self.room_name,
                            "break_type": prev_brk.break_type,
                            "resume_reason": "left_game",
                            "actual_duration_s": max(0, int(now_ts - prev_brk.start_ts)),
                        },
                    )
                )
        return actions

    def handle_manual_mute_change(
        self,
        is_muted: bool,
        mode: str,
        now_ts: float,
        playback: PlaybackState | None = None,
        event_state: SportEventState | None = None,
    ) -> list[MuterAction]:
        """Handle manual user mute/unmute events (Phone Call Mode + Hybrid Auto-Unmute)."""
        actions: list[MuterAction] = []
        st = self.state

        if not is_muted:
            # User manually unmuted — respect immediately (ignore only 2s echo right after auto-mute)
            st.manual_hold = False
            if st.active_break and (now_ts - st.last_auto_mute_ts) >= 2.0:
                prev_brk = st.active_break
                st.active_break = None
                st.last_action = "User manually unmuted"
                actions.append(
                    MuterAction(
                        kind="event",
                        reason=EVENT_COMMERCIAL_ENDED,
                        payload={
                            "room": self.room_name,
                            "break_type": prev_brk.break_type,
                            "resume_reason": "manual_unmute",
                            "actual_duration_s": max(0, int(now_ts - prev_brk.start_ts)),
                        },
                    )
                )
            return actions

        # User muted the TV — ignore our own auto-mute echo within 4 seconds
        if (now_ts - st.last_auto_mute_ts) <= 4.0:
            return actions

        # Phone Call Mode: user re-muted within configured window of an auto-unmute
        if (now_ts - st.last_auto_unmute_ts) <= self.config.manual_hold_window_sec:
            st.manual_hold = True
            st.active_break = None
            st.last_action = "Manual hold active (phone call mode)"
            return actions

        # Hybrid / Auto-Unmute tracking when user manually mutes during an active game
        if (
            mode in (MODE_AUTO_UNMUTE, MODE_AUTO_MUTE, MODE_AUTO_MUTE_SKIP)
            and st.active_game is not None
            and st.active_break is None
            and not st.manual_hold
        ):
            adapter = get_sport_adapter(st.active_game.league)
            src_type = playback.source_type if playback else (st.source_type or SOURCE_STREAMING)
            # If user manually mutes during an active halftime/intermission, inherit that break type
            # so it gets the full halftime ceiling and unmutes cleanly on 2nd-half / next-period start!
            in_halftime = event_state is not None and (
                event_state.live_break_type in ("halftime", "intermission")
                or event_state.status_name in ("STATUS_HALFTIME", "STATUS_HALFTIME_ET", "STATUS_END_OF_REGULATION")
            )
            brk_type = (
                (event_state.live_break_type or "halftime")
                if in_halftime and event_state is not None
                else "manual"
            )
            timings = adapter.get_timings(src_type)
            ceiling = timings.get(brk_type) or timings.get("manual")
            max_sec = ceiling.unmute_ceiling if ceiling else 125
            screen_ts = playback.screen_ts if playback else int(now_ts)
            st.active_break = ActiveBreak(
                start_ts=now_ts,
                unmute_wall_ts=now_ts + max_sec,
                unmute_screen_ts=screen_ts + max_sec,
                expected_duration=max_sec,
                break_type=brk_type,
                break_key=f"manual:{brk_type}:{int(now_ts)}",
                baseline_play_id=event_state.play_id if event_state else "",
                baseline_period=event_state.period if event_state else 0,
                baseline_clock=event_state.clock if event_state else "",
                baseline_clock_sec=parse_clock_seconds(event_state.clock if event_state else ""),
                triggered_by="manual",
            )
            st.last_action = f"Tracking manual mute ({brk_type}, auto-unmute max {max_sec}s)"

        return actions

    def tick(
        self,
        game: Game,
        playback: PlaybackState,
        event_state: SportEventState | None,
        mode: str,
        score_lights_mode: str,
        now_ts: float,
    ) -> list[MuterAction]:
        """Run one evaluation tick and return ordered side-effect actions."""
        actions: list[MuterAction] = []
        st = self.state

        if mode == MODE_OFF and score_lights_mode == LIGHTS_OFF:
            st.active_game = None
            st.active_break = None
            st.manual_hold = False
            st.prev_media_state = playback.media_state
            return actions

        prev_game_id = st.active_game.event_id if st.active_game else None
        if game.event_id != prev_game_id:
            st.active_break = None
            st.manual_hold = False

        prev_media_state = st.prev_media_state
        st.active_game = game
        st.source_type = playback.source_type
        st.prev_media_state = playback.media_state

        is_auto_mode = mode in (MODE_AUTO_MUTE, MODE_AUTO_MUTE_SKIP, MODE_DRY_RUN)
        is_dry_run = mode == MODE_DRY_RUN

        # Separate DVR tape delay (DirecTV) from live streaming broadcast lag (YouTube TV/Fubo/Hulu)
        # so cord-cutters with a 35-60s stream delay still get "On When Live" lights & Game Final unmute.
        effective_screen_ts = playback.screen_ts
        effective_delay = playback.tape_delay
        is_dvr_delayed = playback.source_type == SOURCE_DIRECTV and playback.tape_delay >= DVR_DELAY_THRESHOLD_SEC
        if playback.source_type != SOURCE_DIRECTV and playback.broadcast_delay_offset > 0:
            effective_delay = int(playback.broadcast_delay_offset)
            effective_screen_ts = int(now_ts) - effective_delay

        # 1. Instant Netflix live ad-break detection ONLY when actually watching the Netflix app
        app_lower = (playback.app_name or "").strip().lower()
        is_netflix_live = playback.source_type == SOURCE_STREAMING and app_lower == "netflix"
        if is_netflix_live:
            if playback.media_state == "idle" and prev_media_state == "playing":
                if is_auto_mode and st.active_break is None and not st.manual_hold:
                    nf_max = self.config.netflix_ad_max_ceiling_sec
                    nf_exp = self.config.netflix_ad_expected_sec
                    st.active_break = ActiveBreak(
                        start_ts=now_ts,
                        unmute_wall_ts=now_ts + nf_max,
                        unmute_screen_ts=int(now_ts) + nf_max,
                        expected_duration=nf_exp,
                        break_type="netflix_ad_break",
                        break_key=f"netflix_idle:{int(now_ts)}",
                        baseline_play_id=event_state.play_id if event_state else "",
                        baseline_period=event_state.period if event_state else 0,
                        baseline_clock=event_state.clock if event_state else "",
                        baseline_clock_sec=parse_clock_seconds(event_state.clock if event_state else ""),
                        triggered_by="auto",
                    )
                    reason = f"{game.matchup} · Netflix Ad Break (max {nf_max}s)"
                    st.last_action = reason
                    if not is_dry_run:
                        st.last_auto_mute_ts = now_ts
                        actions.append(MuterAction(kind="mute", reason=reason))
                    actions.append(
                        MuterAction(
                            kind="event",
                            reason=EVENT_COMMERCIAL_STARTED,
                            payload={
                                "room": self.room_name,
                                "game": game.matchup,
                                "break_type": "netflix_ad_break",
                                "expected_duration_s": nf_exp,
                                "dry_run": is_dry_run,
                            },
                        )
                    )
            elif playback.media_state == "playing" and app_lower == "netflix":
                cur_brk = st.active_break
                if cur_brk and (prev_media_state == "idle" or cur_brk.break_type == "netflix_ad_break"):
                    elapsed_nf = max(0, int(now_ts - cur_brk.start_ts))
                    st.active_break = None
                    reason = f"{game.matchup} · Netflix resumed playing after {elapsed_nf}s"
                    st.last_action = reason
                    if not is_dry_run:
                        st.last_auto_unmute_ts = now_ts
                        actions.append(MuterAction(kind="unmute", reason=reason))
                    actions.append(
                        MuterAction(
                            kind="event",
                            reason=EVENT_COMMERCIAL_ENDED,
                            payload={
                                "room": self.room_name,
                                "game": game.matchup,
                                "break_type": "netflix_ad_break",
                                "resume_reason": "netflix_resumed",
                                "actual_duration_s": elapsed_nf,
                            },
                        )
                    )

        if event_state is None:
            return actions

        adapter = get_sport_adapter(game.league)
        timings = adapter.get_timings(playback.source_type)

        if event_state.live_break_type and event_state.live_break_key:
            st.live_break_first_seen_ts.setdefault(
                f"{event_state.event_id}:{event_state.live_break_key}",
                int(now_ts),
            )

        # Wrap up if game is FINAL and user is watching live (or delayed live stream, not a DVR recording)
        if event_state.state_code == "post" and not is_dvr_delayed:
            if st.active_break is not None:
                prev_brk = st.active_break
                st.active_break = None
                reason = f"Game Final ({event_state.short_detail})"
                st.last_action = reason
                if not is_dry_run:
                    st.last_auto_unmute_ts = now_ts
                    actions.append(MuterAction(kind="unmute", reason=reason))
                actions.append(
                    MuterAction(
                        kind="event",
                        reason=EVENT_COMMERCIAL_ENDED,
                        payload={
                            "room": self.room_name,
                            "game": game.matchup,
                            "break_type": prev_brk.break_type,
                            "resume_reason": "game_final",
                            "actual_duration_s": max(0, int(now_ts - prev_brk.start_ts)),
                        },
                    )
                )
            return actions

        # 2. Check if an active commercial break should unmute
        brk = st.active_break
        if brk is not None:
            elapsed = max(0, int(now_ts - brk.start_ts))
            is_nf_break = brk.break_type == "netflix_ad_break"

            # Early-unmute when watching LIVE or delayed streaming (scheduling unmute at now_ts + stream_lag)
            if not is_dvr_delayed and not is_nf_break:
                stream_lag = effective_delay if playback.source_type != SOURCE_DIRECTV else 0
                in_active_play = event_state.status_name in (
                    "STATUS_IN_PROGRESS",
                    "STATUS_FIRST_HALF",
                    "STATUS_SECOND_HALF",
                    "STATUS_FIRST_HALF_ET",
                    "STATUS_SECOND_HALF_ET",
                )
                if brk.break_type in ("halftime", "intermission"):
                    is_soccer_second_half = event_state.status_name in (
                        "STATUS_SECOND_HALF",
                        "STATUS_FIRST_HALF_ET",
                        "STATUS_SECOND_HALF_ET",
                    )
                    period_advanced = (
                        is_soccer_second_half
                        or (
                            event_state.period > brk.baseline_period
                            if brk.baseline_period > 0
                            else event_state.period >= adapter.halftime_resume_period
                        )
                    )
                    if (
                        in_active_play
                        and period_advanced
                        and not brk.play_resumed_detected
                    ):
                        brk.play_resumed_detected = True
                        brk.resume_reason = f"next period started ({event_state.short_detail})"
                        resume_in = max(2, stream_lag)
                        brk.unmute_wall_ts = min(brk.unmute_wall_ts, now_ts + resume_in)
                        brk.unmute_screen_ts = min(brk.unmute_screen_ts, effective_screen_ts + resume_in)
                else:
                    if (
                        event_state.play_id
                        and event_state.play_id != brk.baseline_play_id
                        and event_state.play_type_id not in adapter.stoppage_play_types
                        and event_state.status_name == "STATUS_IN_PROGRESS"
                    ):
                        if brk.triggered_by == "manual" and elapsed < 30:
                            brk.baseline_play_id = event_state.play_id
                        elif not brk.play_resumed_detected:
                            brk.play_resumed_detected = True
                            brk.resume_reason = f"new play [{event_state.play_type_text or 'resumed'}]"
                            brk.unmute_wall_ts = min(brk.unmute_wall_ts, now_ts + stream_lag)
                            brk.unmute_screen_ts = min(brk.unmute_screen_ts, effective_screen_ts + stream_lag)
                    elif (
                        not brk.play_resumed_detected
                        and adapter.uses_game_clock_tick_unmute
                        and brk.break_type != "quarter_break"
                        and elapsed >= 35
                        and event_state.status_name == "STATUS_IN_PROGRESS"
                        and event_state.period == brk.baseline_period
                    ):
                        cur_clk_sec = parse_clock_seconds(event_state.clock)
                        if (
                            cur_clk_sec is not None
                            and brk.baseline_clock_sec is not None
                            and cur_clk_sec < brk.baseline_clock_sec
                        ):
                            brk.play_resumed_detected = True
                            brk.resume_reason = f"game clock ticked ({brk.baseline_clock} -> {event_state.clock})"
                            brk.unmute_wall_ts = min(brk.unmute_wall_ts, now_ts + stream_lag)
                            brk.unmute_screen_ts = min(brk.unmute_screen_ts, effective_screen_ts + stream_lag)

            # If a pre-muted FG/Punt break (pre_to:*) is now confirmed by ESPN's real Official Timeout (off_to:*),
            # promote break_key in place so it inherits summary refinements and never double-mutes.
            if (
                not is_nf_break
                and brk.break_key.startswith("pre_to:")
                and event_state.live_break_type == "official_timeout"
                and event_state.live_break_key
                and event_state.live_break_key.startswith("off_to:")
            ):
                brk.break_key = event_state.live_break_key
                st.seen_break_keys.add(f"{event_state.event_id}:{event_state.live_break_key}")

            # Refine unmute deadline if summary populated next_play_ts or updated break_type
            if not is_nf_break:
                for bw in event_state.breaks:
                    if bw.break_key != brk.break_key:
                        continue
                    if bw.break_type != brk.break_type:
                        brk.break_type = bw.break_type
                    b_ceil = timings.get(bw.break_type).unmute_ceiling if bw.break_type in timings else 140
                    if bw.next_play_ts is not None:
                        if bw.break_type in ("halftime", "intermission"):
                            refined_end = max(bw.start_ts + 300, bw.next_play_ts - 25)
                        else:
                            refined_end = min(bw.start_ts + b_ceil, bw.next_play_ts - 22)
                        if refined_end < brk.unmute_screen_ts:
                            brk.unmute_screen_ts = refined_end
                            brk.unmute_wall_ts = min(
                                brk.unmute_wall_ts,
                                now_ts + max(0, refined_end - effective_screen_ts),
                            )
                            brk.resume_reason = f"next play [{bw.next_play_type or 'resumed'}]"
                    else:
                        refined_ceil = bw.start_ts + b_ceil
                        if refined_ceil < brk.unmute_screen_ts:
                            brk.unmute_screen_ts = refined_ceil
                            brk.unmute_wall_ts = min(
                                brk.unmute_wall_ts,
                                now_ts + max(0, refined_ceil - effective_screen_ts),
                            )

            should_unmute = False
            if playback.source_type == SOURCE_DIRECTV:
                if effective_screen_ts >= brk.unmute_screen_ts:
                    should_unmute = True
                    if (now_ts - brk.start_ts) < (brk.expected_duration - 20) and not brk.resume_reason:
                        brk.resume_reason = "DVR fast-forward/skip"
            else:
                if now_ts >= brk.unmute_wall_ts:
                    should_unmute = True

            if should_unmute:
                why = brk.resume_reason or "timer ceiling"
                reason = f"{game.matchup} · {brk.break_type.replace('_', ' ').title()} ended after {elapsed}s via {why}"
                st.active_break = None
                st.last_action = reason
                if not is_dry_run:
                    st.last_auto_unmute_ts = now_ts
                    actions.append(MuterAction(kind="unmute", reason=reason))
                actions.append(
                    MuterAction(
                        kind="event",
                        reason=EVENT_COMMERCIAL_ENDED,
                        payload={
                            "room": self.room_name,
                            "game": game.matchup,
                            "break_type": brk.break_type,
                            "resume_reason": why,
                            "actual_duration_s": elapsed,
                        },
                    )
                )

        # 3. Check if playback has entered a new commercial break window
        if not is_netflix_live and is_auto_mode:
            if st.active_break is None and not st.manual_hold and not playback.is_paused:
                for bw in event_state.breaks:
                    dedup_token = f"{event_state.event_id}:{bw.break_key}"
                    if dedup_token in st.seen_break_keys:
                        continue

                    bt = timings.get(bw.break_type)
                    entry_delay = self.config.entry_delay_overrides.get(
                        bw.break_type, bt.entry_delay if bt else 5
                    )
                    ceiling = self.config.unmute_ceiling_overrides.get(
                        bw.break_type, bt.unmute_ceiling if bt else 120
                    )

                    mute_at_ts = bw.start_ts + entry_delay
                    if (
                        playback.source_type == SOURCE_DIRECTV
                        and playback.tape_delay < DVR_DELAY_THRESHOLD_SEC
                        and bw.next_play_ts is None
                    ):
                        first_seen_ts = st.live_break_first_seen_ts.setdefault(dedup_token, int(now_ts))
                        # Only add live_base_delay_sec when ESPN isn't already lagging >= 10s behind wallclock
                        if (first_seen_ts - bw.start_ts) < 10:
                            mute_at_ts = max(mute_at_ts, first_seen_ts + self.config.live_base_delay_sec)

                    if bw.next_play_ts is not None:
                        if bw.break_type in ("halftime", "intermission"):
                            resume_at_ts = max(bw.start_ts + 300, bw.next_play_ts - 25)
                        else:
                            resume_at_ts = min(bw.start_ts + ceiling, bw.next_play_ts - 22)
                    else:
                        resume_at_ts = bw.start_ts + ceiling

                    if mute_at_ts <= effective_screen_ts < (resume_at_ts - 8):
                        if bw.break_type == "team_timeout" and bw.next_play_ts is None:
                            resume_at_ts = min(resume_at_ts, effective_screen_ts + 35)
                        rem_duration = int(resume_at_ts - effective_screen_ts)
                        b_title = bw.break_type.replace("_", " ").title()

                        # DirecTV DVR 30s Auto-Skip path
                        if (
                            mode == MODE_AUTO_MUTE_SKIP
                            and playback.source_type == SOURCE_DIRECTV
                            and playback.tape_delay >= DVR_DELAY_THRESHOLD_SEC
                        ):
                            skippable_sec = min(rem_duration, playback.tape_delay - DVR_CATCHUP_MARGIN_SEC)
                            num_skips = min(DVR_MAX_SKIPS_PER_TICK, max(0, int(skippable_sec // DVR_SKIP_INCREMENT_SEC)))
                            if num_skips > 0:
                                skipped_sec = num_skips * DVR_SKIP_INCREMENT_SEC
                                new_screen_ts = effective_screen_ts + skipped_sec
                                new_delay = max(0, playback.tape_delay - skipped_sec)
                                rem_after_skip = int(resume_at_ts - new_screen_ts)
                                reason = f"SKIPPED {skipped_sec}s ({num_skips}x 30s) over {b_title} ({bw.detail})"
                                st.last_action = reason
                                actions.append(
                                    MuterAction(
                                        kind="dvr_skip",
                                        reason=reason,
                                        payload={"num_skips": num_skips, "skipped_sec": skipped_sec},
                                    )
                                )
                                if rem_after_skip >= 15 and new_delay < DVR_DELAY_THRESHOLD_SEC:
                                    st.seen_break_keys.add(dedup_token)
                                    st.active_break = ActiveBreak(
                                        start_ts=now_ts,
                                        unmute_wall_ts=now_ts + rem_after_skip,
                                        unmute_screen_ts=resume_at_ts,
                                        expected_duration=rem_after_skip,
                                        break_type=bw.break_type,
                                        break_key=bw.break_key,
                                        baseline_play_id=event_state.play_id,
                                        baseline_period=event_state.period,
                                        baseline_clock=event_state.clock,
                                        baseline_clock_sec=parse_clock_seconds(event_state.clock),
                                        triggered_by="auto",
                                    )
                                    st.last_auto_mute_ts = now_ts
                                    actions.append(
                                        MuterAction(
                                            kind="mute",
                                            reason=f"{game.matchup} · {b_title} (Skipped {skipped_sec}s to live; muting remaining {rem_after_skip}s)",
                                        )
                                    )
                                elif rem_after_skip < 25:
                                    st.seen_break_keys.add(dedup_token)
                                break

                        # Standard Live / Delayed Auto-Mute
                        st.seen_break_keys.add(dedup_token)
                        st.active_break = ActiveBreak(
                            start_ts=now_ts,
                            unmute_wall_ts=now_ts + rem_duration,
                            unmute_screen_ts=resume_at_ts,
                            expected_duration=rem_duration,
                            break_type=bw.break_type,
                            break_key=bw.break_key,
                            baseline_play_id=event_state.play_id,
                            baseline_period=event_state.period,
                            baseline_clock=event_state.clock,
                            baseline_clock_sec=parse_clock_seconds(event_state.clock),
                            triggered_by="auto",
                        )
                        delay_note = f" [DVR {format_delay(playback.tape_delay)}]" if playback.tape_delay >= 20 else ""
                        reason = f"{game.matchup} · {b_title} ({bw.detail}, max {rem_duration}s){delay_note}"
                        st.last_action = reason
                        if not is_dry_run:
                            st.last_auto_mute_ts = now_ts
                            actions.append(MuterAction(kind="mute", reason=reason))
                        actions.append(
                            MuterAction(
                                kind="event",
                                reason=EVENT_COMMERCIAL_STARTED,
                                payload={
                                    "room": self.room_name,
                                    "game": game.matchup,
                                    "break_type": bw.break_type,
                                    "expected_duration_s": rem_duration,
                                    "dry_run": is_dry_run,
                                },
                            )
                        )
                        break

        # 4. Zero-spoiler Favorite-Team Score Celebrations
        if st.score_seeded_event_id != event_state.event_id:
            for sc in event_state.scores:
                seed_ts = sc.wallclock_ts if sc.wallclock_ts is not None else sc.start_ts
                if seed_ts < (effective_screen_ts - 45):
                    st.seen_score_keys.add(f"{event_state.event_id}:{sc.score_key}")
            st.score_seeded_event_id = event_state.event_id

        if score_lights_mode != LIGHTS_OFF and not playback.is_paused:
            allow_on_delay = (
                score_lights_mode == LIGHTS_ALWAYS
                or (score_lights_mode == LIGHTS_LIVE_ONLY and not is_dvr_delayed)
            )

            # Fast path for live NFL/CFB scoreboard integer score jump (+6/+3/+2)
            # Only use fast-path when stream delay < 35s (larger stream delays use wallclock-synced scores below so nothing is spoiled!)
            if game.league in ("NFL", "CFB") and not is_dvr_delayed and effective_delay < DVR_DELAY_THRESHOLD_SEC and allow_on_delay:
                for fk, cur_sc in event_state.fav_scores.items():
                    sk_key = f"{event_state.event_id}:{fk}"
                    prev_sc = st.nfl_prev_fav_scores.get(sk_key)
                    st.nfl_prev_fav_scores[sk_key] = cur_sc
                    if prev_sc is None or cur_sc <= prev_sc:
                        continue
                    delta = cur_sc - prev_sc
                    last_cel = st.last_nfl_score_celebrated_ts.get(sk_key, 0.0)
                    sc_type: str | None = None
                    if delta >= 6:
                        sc_type = "touchdown"
                    elif delta == 3:
                        sc_type = "field_goal"
                    elif delta == 2 and (now_ts - last_cel) >= 90.0:
                        sc_type = "safety"
                    if sc_type and (now_ts - last_cel) >= 75.0:
                        st.last_nfl_score_celebrated_ts[sk_key] = now_ts
                        jump_delay = (
                            self.config.live_base_delay_sec
                            if playback.source_type == SOURCE_DIRECTV
                            else effective_delay
                        )
                        payload = {
                            "room": self.room_name,
                            "team_key": fk,
                            "score_type": sc_type,
                            "summary": f"Score +{delta} ({event_state.short_detail})",
                            "delay_sec": jump_delay,
                            "is_delayed": effective_delay >= DVR_DELAY_THRESHOLD_SEC,
                        }
                        actions.append(MuterAction(kind="celebrate_score", reason=payload["summary"], payload=payload))
                        actions.append(MuterAction(kind="event", reason=EVENT_FAVORITE_SCORED, payload=payload))
                        break

            base_score_delay = adapter.get_score_entry_delay(playback.source_type)
            for sc in event_state.scores:
                s_token = f"{event_state.event_id}:{sc.score_key}"
                if s_token in st.seen_score_keys:
                    continue
                score_delay = base_score_delay if sc.has_wallclock else 0
                fire_at_ts = sc.start_ts + score_delay
                if fire_at_ts <= effective_screen_ts <= (fire_at_ts + 45):
                    st.seen_score_keys.add(s_token)
                    sk_key = f"{event_state.event_id}:{sc.team_key}"
                    last_cel = st.last_nfl_score_celebrated_ts.get(sk_key, 0.0)
                    already_celebrated = game.league in ("NFL", "CFB") and (now_ts - last_cel) < 90.0
                    if allow_on_delay and not already_celebrated:
                        if game.league in ("NFL", "CFB"):
                            st.last_nfl_score_celebrated_ts[sk_key] = now_ts
                        payload = {
                            "room": self.room_name,
                            "team_key": sc.team_key,
                            "team_name": sc.team_name,
                            "score_type": sc.score_type,
                            "summary": sc.text or sc.detail,
                            "color_hex": sc.color_hex,
                            "alt_color_hex": sc.alt_color_hex,
                            "delay_sec": 0,
                            "is_delayed": is_dvr_delayed,
                        }
                        actions.append(MuterAction(kind="celebrate_score", reason=payload["summary"], payload=payload))
                        actions.append(MuterAction(kind="event", reason=EVENT_FAVORITE_SCORED, payload=payload))
                    break
                if effective_screen_ts > (fire_at_ts + 45):
                    st.seen_score_keys.add(s_token)

        return actions
