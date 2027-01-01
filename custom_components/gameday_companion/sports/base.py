"""Base protocol and shared helpers for pluggable sport adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
import datetime
from typing import Any

from ..const import SOURCE_DIRECTV, SOURCE_STREAMING
from ..models import BreakTiming, Game, SportEventState, TeamInfo
from ..team_colors import match_favorite_team


def parse_iso_timestamp(raw: str | None) -> int | None:
    """Parse an ESPN ISO-8601 UTC timestamp into epoch seconds."""
    if not raw:
        return None
    try:
        return int(datetime.datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp())
    except (ValueError, TypeError):
        return None


def parse_clock_seconds(clock_str: str | None) -> float | None:
    """Parse a game clock string like '12:34' or '45.2' into total seconds."""
    if not clock_str:
        return None
    s = str(clock_str).strip()
    try:
        if ":" in s:
            mins, secs = s.split(":", 1)
            return float(mins) * 60.0 + float(secs)
        return float(s)
    except (ValueError, TypeError):
        return None


def scores_are_unequal(comp: dict[str, Any]) -> bool:
    """Return True only when two competitors have parseable, unequal integer scores."""
    scores: list[int] = []
    for c in comp.get("competitors") or []:
        raw = c.get("score")
        if raw is None or raw == "":
            continue
        try:
            scores.append(int(raw))
        except (ValueError, TypeError):
            continue
    return len(scores) >= 2 and scores[0] != scores[1]


def parse_scoreboard_game(
    league: str,
    event_json: dict[str, Any],
    favorite_teams: list[str] | set[str] | None = None,
) -> Game:
    """Parse a single ESPN scoreboard event dict into a normalized Game."""
    favs = favorite_teams or []
    event_id = str(event_json.get("id", ""))
    status_obj = event_json.get("status") or {}
    status_type = status_obj.get("type") or {}
    state_code = str(status_type.get("state", "pre"))
    status_name = str(status_type.get("name", ""))
    short_detail = str(status_type.get("shortDetail") or status_type.get("detail") or "")
    period = int(status_obj.get("period", 0) or 0)
    clock = str(status_obj.get("displayClock", ""))
    start_ts = parse_iso_timestamp(event_json.get("date")) or 0

    comp = (event_json.get("competitions") or [{}])[0]
    home = TeamInfo(team_id="", name="Home", short_name="Home", abbreviation="HOME")
    away = TeamInfo(team_id="", name="Away", short_name="Away", abbreviation="AWAY")
    fav_keys: list[str] = []

    for c in comp.get("competitors") or []:
        t_obj = c.get("team") or {}
        try:
            score = int(c.get("score", 0) or 0)
        except (ValueError, TypeError):
            score = 0
        info = TeamInfo(
            team_id=str(t_obj.get("id", "")),
            name=str(t_obj.get("displayName", "")),
            short_name=str(t_obj.get("shortDisplayName") or t_obj.get("displayName", "")),
            abbreviation=str(t_obj.get("abbreviation", "")),
            score=score,
            logo_url=str(t_obj.get("logo", "")),
            color_hex=str(t_obj.get("color", "")),
            alt_color_hex=str(t_obj.get("alternateColor", "")),
        )
        if c.get("homeAway") == "home":
            home = info
        else:
            away = info

        fk = match_favorite_team(info.name, info.abbreviation, favs)
        if fk and fk not in fav_keys:
            fav_keys.append(fk)

    broadcasts: list[str] = []
    for b in comp.get("broadcasts") or []:
        for name in b.get("names") or []:
            if name and name not in broadcasts:
                broadcasts.append(str(name))
    for gb in comp.get("geoBroadcasts") or []:
        media = gb.get("media") or {}
        short = media.get("shortName")
        if short and short not in broadcasts:
            broadcasts.append(str(short))

    matchup = str(event_json.get("shortName") or f"{away.abbreviation} @ {home.abbreviation}")
    return Game(
        event_id=event_id,
        league=league,
        matchup=matchup,
        home=home,
        away=away,
        state_code=state_code,
        status_name=status_name,
        short_detail=short_detail,
        period=period,
        clock=clock,
        start_ts=start_ts,
        broadcasts=broadcasts,
        is_favorite=bool(fav_keys),
        favorite_team_keys=fav_keys,
    )


class SportAdapter(ABC):
    """Abstract base class for sport-specific commercial break & score parsing."""

    sport_key: str = "generic"
    stoppage_play_types: set[str] = set()
    halftime_resume_period: int = 3
    uses_game_clock_tick_unmute: bool = True

    @abstractmethod
    def parse_event_state(
        self,
        league: str,
        event_json: dict[str, Any],
        summary_json: dict[str, Any] | None,
        first_seen_map: dict[str, int],
        favorite_teams: list[str] | set[str] | None = None,
        now_ts: int | None = None,
    ) -> SportEventState:
        """Parse ESPN scoreboard event + optional summary into a SportEventState."""

    @abstractmethod
    def get_timings(self, source_type: str) -> dict[str, BreakTiming]:
        """Return entry delay and unmute ceiling by break_type for a source type."""

    def get_score_entry_delay(self, source_type: str) -> int:
        """Default score light celebration entry delay (seconds) by source type."""
        if source_type == SOURCE_DIRECTV:
            return 8
        if source_type == SOURCE_STREAMING:
            return 0
        return 0
