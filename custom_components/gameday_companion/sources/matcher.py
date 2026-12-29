"""Match the currently watched TV/streaming/DVR content to an active ESPN Game."""

from __future__ import annotations

from dataclasses import dataclass
import re

from ..const import (
    DVR_RETENTION_THRESHOLD_SEC,
    SOURCE_DIRECTV,
    SOURCE_MANUAL,
    SOURCE_STREAMING,
    US_DIRECTV_NATIONAL_CHANNELS,
)
from ..models import Game
from .directv import is_excluded_directv_channel

# Dedicated sports-only apps where a single live game on that network can safely auto-match
_DEDICATED_SPORTS_APPS: dict[str, tuple[str, ...]] = {
    "espn": ("espn", "espn2", "espn+", "abc", "secn", "accn"),
    "fox sports": ("fox", "fs1", "fs2", "btn"),
    "mls season pass": ("apple tv", "mls season pass"),
    "nfl": ("nfl", "nfl network", "nfl net", "nfl+"),
    "mlb": ("mlb", "mlb.tv", "mlb network"),
    "nba": ("nba", "nba tv", "nba league pass"),
    "sky sports": ("sky", "sky sports"),
    "tnt sports": ("tnt", "tnt sports"),
    "dazn": ("dazn",),
    "sportsnet": ("sportsnet", "sn"),
    "tsn": ("tsn",),
    "viaplay": ("viaplay",),
    "bein sports": ("bein",),
}

# General-entertainment & multi-channel MVPD apps -> canonical broadcast networks.
# Without a media_title, these ONLY auto-match when a user's Favorite Team is live on that service.
_GENERAL_OR_MVPD_APPS: dict[str, tuple[str, ...]] = {
    "youtube tv": ("fox", "cbs", "abc", "nbc", "espn", "espn2", "nfln", "nfl net", "nfl network", "fs1", "tnt", "tbs", "trutv", "usa"),
    "fubo": ("fox", "cbs", "abc", "nbc", "espn", "espn2", "nfln", "nfl net", "nfl network", "fs1", "tnt", "tbs"),
    "hulu": ("fox", "cbs", "abc", "nbc", "espn", "espn2", "fs1", "tnt", "tbs"),
    "prime video": ("prime video", "amazon", "amzn"),
    "amazon prime video": ("prime video", "amazon", "amzn"),
    "netflix": ("netflix",),
    "peacock": ("peacock", "nbc"),
    "paramount+": ("paramount+", "cbs", "cbssn"),
    "apple tv": ("apple tv", "apple tv+", "mls season pass"),
    "max": ("tnt", "tbs", "trutv", "max"),
}


@dataclass(slots=True)
class SourceSnapshot:
    """Point-in-time snapshot of a room's TV, streaming, and DirecTV state."""

    tv_is_on: bool = True
    manual_game_id: str | None = None
    # Streaming media_player
    streaming_state: str | None = None
    streaming_app: str | None = None
    streaming_title: str | None = None
    # DirecTV Genie
    dtv_active: bool = False
    dtv_channel: str | None = None
    dtv_callsign: str | None = None
    dtv_title: str | None = None
    dtv_tape_delay: int = 0


def _normalize_channel_map(local_channels: dict[str, str] | None) -> dict[str, str]:
    """Build channel_number -> network_name map combining national preset and user locals."""
    by_channel: dict[str, str] = {}
    for net, ch in US_DIRECTV_NATIONAL_CHANNELS.items():
        by_channel[str(ch).strip()] = net.lower()
    for net, ch in (local_channels or {}).items():
        ch_str = str(ch or "").strip()
        if ch_str:
            by_channel[ch_str] = str(net).strip().lower()
    return by_channel


def _team_mentioned(tl: str, team_name: str, short_name: str, abbr: str) -> bool:
    """Return True if a team's name, short name, nickname, or abbreviation appears as a whole word."""
    tokens = [short_name.lower(), team_name.lower(), abbr.lower()]
    parts = team_name.strip().lower().split()
    if len(parts) >= 2 and len(parts[-1]) >= 4:
        tokens.append(parts[-1])
    for tok in tokens:
        if tok and len(tok) >= 2 and re.search(rf"\b{re.escape(tok)}\b", tl):
            return True
    return False


def _title_matches_game(title: str | None, game: Game, strict: bool = False) -> bool:
    """Return True if a media title matches the game.

    When strict=True (for general entertainment/MVPD apps like Netflix, Hulu, YouTube TV),
    requires BOTH teams to be mentioned so movies like 'Heat' or 'Lions' never false-trigger.
    """
    if not title:
        return False
    tl = title.lower()
    away_hit = _team_mentioned(tl, game.away.name, game.away.short_name, game.away.abbreviation)
    home_hit = _team_mentioned(tl, game.home.name, game.home.short_name, game.home.abbreviation)
    if strict:
        return away_hit and home_hit
    return away_hit or home_hit


def _game_broadcasts_lower(game: Game) -> list[str]:
    return [b.strip().lower() for b in game.broadcasts if b and b.strip()]


def match_active_game(
    snapshot: SourceSnapshot,
    games: list[Game],
    prev_game: Game | None = None,
    prev_source_type: str | None = None,
    prev_dtv_channel: str | None = None,
    local_channels: dict[str, str] | None = None,
    excluded_channels: frozenset[str] | set[str] | None = None,
) -> tuple[Game | None, str | None]:
    """Match the currently watched game and source_type from room state."""
    if not snapshot.tv_is_on:
        return None, None

    live_games = [g for g in games if g.state_code == "in"]

    # 1. Explicit manual game override (works universally for any TV/cable/antenna)
    if snapshot.manual_game_id and snapshot.manual_game_id != "auto":
        for g in games:
            if g.event_id == snapshot.manual_game_id:
                # Don't stay stuck forever on a finished game unless watching on DirecTV DVR delay
                if g.state_code == "post" and not (
                    snapshot.dtv_active and snapshot.dtv_tape_delay >= DVR_RETENTION_THRESHOLD_SEC
                ):
                    return None, None
                src = SOURCE_DIRECTV if snapshot.dtv_active else (
                    SOURCE_STREAMING if snapshot.streaming_app else SOURCE_MANUAL
                )
                return g, src
        return None, None

    # 2. DirecTV Genie channel / callsign / title matching
    if snapshot.dtv_active and snapshot.dtv_channel:
        ch = str(snapshot.dtv_channel).strip()
        if is_excluded_directv_channel(ch, excluded_channels):
            return None, None

        ch_to_net = _normalize_channel_map(local_channels)
        tuned_net = ch_to_net.get(ch, "")
        callsign_l = (snapshot.dtv_callsign or "").strip().lower()

        candidates: list[Game] = []
        for g in live_games:
            bcasts = _game_broadcasts_lower(g)
            net_hit = bool(tuned_net and any(tuned_net in b or b in tuned_net for b in bcasts))
            cs_hit = bool(
                callsign_l
                and any(callsign_l in b or (len(b) >= 3 and b in callsign_l) for b in bcasts)
            )
            title_hit = _title_matches_game(snapshot.dtv_title, g)
            if title_hit:
                return g, SOURCE_DIRECTV
            if net_hit or cs_hit:
                candidates.append(g)

        if len(candidates) == 1:
            return candidates[0], SOURCE_DIRECTV
        if len(candidates) > 1:
            # Prefer previously tracked game or favorite team
            for c in candidates:
                if prev_game and c.event_id == prev_game.event_id:
                    return c, SOURCE_DIRECTV
            for c in candidates:
                if c.is_favorite:
                    return c, SOURCE_DIRECTV
            return candidates[0], SOURCE_DIRECTV

        # DVR Delay Retention: keep tracking a game that went STATUS_FINAL if watching on delay on the same channel
        if (
            prev_game is not None
            and prev_source_type == SOURCE_DIRECTV
            and snapshot.dtv_tape_delay >= DVR_RETENTION_THRESHOLD_SEC
        ):
            same_channel = bool(prev_dtv_channel and ch == str(prev_dtv_channel).strip())
            bcasts = _game_broadcasts_lower(prev_game)
            same_network = bool(tuned_net and any(tuned_net in b or b in tuned_net for b in bcasts))
            if same_channel or same_network:
                return prev_game, SOURCE_DIRECTV

    # 3. Streaming media_player app_name + media_title matching
    if snapshot.streaming_app:
        app_l = snapshot.streaming_app.strip().lower()

        # Keep Netflix active game during brief idle ad breaks ONLY when already locked onto a Netflix game
        if (
            app_l == "netflix"
            and snapshot.streaming_state == "idle"
            and prev_game is not None
            and prev_source_type == SOURCE_STREAMING
        ):
            return prev_game, SOURCE_STREAMING

        # Do not auto-match while sitting idle on an app home screen/menu
        if snapshot.streaming_state in ("playing", "paused", "buffering"):
            strict_title = app_l in _GENERAL_OR_MVPD_APPS
            # First pass: explicit media_title match (requires BOTH teams on general/MVPD apps)
            for g in live_games:
                if _title_matches_game(snapshot.streaming_title, g, strict=strict_title):
                    return g, SOURCE_STREAMING

            # Second pass: network fallback ONLY for dedicated sports apps when exactly 1 game matches
            # (or for Netflix/Prime Video when only 1 live game is exclusively on that service AND title is unavailable)
            if app_l in _DEDICATED_SPORTS_APPS:
                app_nets = _DEDICATED_SPORTS_APPS[app_l]
                candidates = [
                    g for g in live_games
                    if any(any(an == b or an in b for b in _game_broadcasts_lower(g)) for an in app_nets)
                ]
                if len(candidates) == 1:
                    return candidates[0], SOURCE_STREAMING
                if len(candidates) > 1:
                    for c in candidates:
                        if prev_game and c.event_id == prev_game.event_id:
                            return c, SOURCE_STREAMING
                    for c in candidates:
                        if c.is_favorite:
                            return c, SOURCE_STREAMING
                    return candidates[0], SOURCE_STREAMING
            elif app_l in _GENERAL_OR_MVPD_APPS and not snapshot.streaming_title:
                # Without media_title on general/MVPD apps, ONLY auto-match a Favorite Team airing on that service
                app_nets = _GENERAL_OR_MVPD_APPS[app_l]
                fav_candidates = [
                    g for g in live_games
                    if g.is_favorite
                    and any(any(an == b or an in b for b in _game_broadcasts_lower(g)) for an in app_nets)
                ]
                if len(fav_candidates) == 1:
                    return fav_candidates[0], SOURCE_STREAMING
                if len(fav_candidates) > 1:
                    for c in fav_candidates:
                        if prev_game and c.event_id == prev_game.event_id:
                            return c, SOURCE_STREAMING
                    return fav_candidates[0], SOURCE_STREAMING
                return None, None

    return None, None


TRANSIENT_BLIP_DEBOUNCE_POLLS = 12  # ~60s at 5s poll interval (covers 20-30s DirecTV Genie stalls)
CONFIRMED_SWITCH_DEBOUNCE_POLLS = 1  # ~5s at 5s poll interval (fast unmute on real channel/app switch)


def missed_match_debounce_limit(
    *,
    tv_is_on: bool,
    prev_source_type: str | None,
    dtv_host_present: bool,
    dtv_active: bool,
    source_state: str | None,
    stream_app: str | None,
    tv_source_unchanged: bool = False,
) -> int | None:
    """Return how many missed polls to tolerate before clearing the active game.

    Returns:
      - ``0`` when the TV is powered off (clear immediately).
      - ``None`` (hold indefinitely while the game is still live) when the receiver/child
        is unavailable or dropped while the TV remains on the exact same input source
        (e.g. a multi-minute DirecTV Genie HTTP server wedge on "Watch TV").
      - ``TRANSIENT_BLIP_DEBOUNCE_POLLS`` (~60s) for other transient blips.
      - ``CONFIRMED_SWITCH_DEBOUNCE_POLLS`` (~5s) for confirmed channel/app switches.
    """
    if not tv_is_on:
        return 0
    is_unavailable_or_child_drop = (
        source_state in ("unavailable", "unknown", None)
        or (dtv_host_present and not dtv_active)
        or (prev_source_type == SOURCE_DIRECTV and not dtv_active and not stream_app)
    )
    if is_unavailable_or_child_drop:
        if tv_source_unchanged:
            return None
        return TRANSIENT_BLIP_DEBOUNCE_POLLS
    if prev_source_type == SOURCE_STREAMING and not stream_app and source_state in ("idle", "standby", "on"):
        # Streaming box briefly dropped app_name during buffering or app transition
        return TRANSIENT_BLIP_DEBOUNCE_POLLS
    return CONFIRMED_SWITCH_DEBOUNCE_POLLS
