"""Core data models for GameDay Companion."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class TeamInfo:
    """Normalized team metadata from ESPN."""

    team_id: str
    name: str
    short_name: str
    abbreviation: str
    score: int = 0
    logo_url: str = ""
    color_hex: str = ""
    alt_color_hex: str = ""


@dataclass(slots=True)
class Game:
    """Normalized live or upcoming sports game."""

    event_id: str
    league: str
    matchup: str
    home: TeamInfo
    away: TeamInfo
    state_code: str  # "pre", "in", "post"
    status_name: str  # e.g. "STATUS_IN_PROGRESS", "STATUS_HALFTIME"
    short_detail: str
    period: int = 0
    clock: str = ""
    start_ts: int = 0
    broadcasts: list[str] = field(default_factory=list)
    is_favorite: bool = False
    favorite_team_keys: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-safe dict for HA sensor attributes."""
        return {
            "id": self.event_id,
            "league": self.league,
            "matchup": self.matchup,
            "home": self.home.abbreviation,
            "away": self.away.abbreviation,
            "home_name": self.home.name,
            "away_name": self.away.name,
            "home_score": self.home.score,
            "away_score": self.away.score,
            "state": self.state_code,
            "status_name": self.status_name,
            "status": self.short_detail,
            "period": self.period,
            "clock": self.clock,
            "start_ts": self.start_ts,
            "broadcasts": list(self.broadcasts),
            "is_favorite": self.is_favorite,
            "favorite_team_keys": list(self.favorite_team_keys),
        }


@dataclass(slots=True)
class BreakTiming:
    """Entry delay and unmute ceiling for a given break type (in seconds)."""

    entry_delay: int
    unmute_ceiling: int


@dataclass(slots=True)
class BreakWindow:
    """A detected commercial break window anchored to wallclock epoch seconds."""

    break_key: str
    break_type: str
    start_ts: int
    next_play_ts: int | None = None
    next_play_type: str | None = None
    detail: str = ""
    play_text: str = ""


@dataclass(slots=True)
class ScoreEvent:
    """A favorite-team scoring event anchored to wallclock epoch seconds."""

    score_key: str
    team_key: str
    team_name: str
    score_type: str
    start_ts: int
    detail: str = ""
    text: str = ""
    color_hex: str = ""
    alt_color_hex: str = ""
    has_wallclock: bool = True
    wallclock_ts: int | None = None


@dataclass(slots=True)
class MuterConfig:
    """Per-room configurable timing and behavior overrides."""

    room_name: str = "Room"
    live_base_delay_sec: int = 8
    manual_hold_window_sec: float = 20.0
    netflix_ad_max_ceiling_sec: int = 210
    netflix_ad_expected_sec: int = 135
    excluded_channels: frozenset[str] = frozenset({"703"})
    entry_delay_overrides: dict[str, int] = field(default_factory=dict)
    unmute_ceiling_overrides: dict[str, int] = field(default_factory=dict)


@dataclass(slots=True)
class SportEventState:
    """Parsed live state, break timeline, and scoring events for an active game."""

    event_id: str
    league: str
    state_code: str
    status_name: str
    short_detail: str
    period: int
    clock: str
    play_id: str = ""
    play_type_id: str = ""
    play_type_text: str = ""
    play_text: str = ""
    live_break_type: str | None = None
    live_break_key: str | None = None
    breaks: list[BreakWindow] = field(default_factory=list)
    scores: list[ScoreEvent] = field(default_factory=list)
    fav_scores: dict[str, int] = field(default_factory=dict)


@dataclass(slots=True)
class PlaybackState:
    """Current TV/DVR/streaming playback state for a room."""

    source_type: str  # SOURCE_DIRECTV | SOURCE_STREAMING | SOURCE_MANUAL
    screen_ts: int
    tape_delay: int = 0
    is_paused: bool = False
    broadcast_delay_offset: int = 0
    # Streaming-specific (e.g. Apple TV / Netflix ad-break detection)
    media_state: str | None = None
    app_name: str | None = None
    media_title: str | None = None
    # DirecTV-specific
    dtv_offset: int | None = None
    dtv_channel: str | None = None


@dataclass(slots=True)
class ActiveBreak:
    """Currently active commercial break being muted in a room."""

    start_ts: float
    unmute_wall_ts: float
    unmute_screen_ts: int
    expected_duration: int
    break_type: str
    break_key: str
    baseline_play_id: str = ""
    baseline_period: int = 0
    baseline_clock: str = ""
    baseline_clock_sec: float | None = None
    triggered_by: str = "auto"  # "auto" | "manual"
    play_resumed_detected: bool = False
    resume_reason: str | None = None


@dataclass(slots=True)
class MuterAction:
    """Side-effect action emitted by the pure-Python MuterEngine."""

    kind: str  # "mute" | "unmute" | "dvr_skip" | "celebrate_score" | "event"
    reason: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
