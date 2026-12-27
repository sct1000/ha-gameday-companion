"""Sport adapter registry."""

from __future__ import annotations

from ..const import resolve_league_espn_path
from .base import SportAdapter
from .cfb import CFBAdapter
from .mlb import MLBAdapter
from .nba import NBAAdapter
from .nfl import NFLAdapter
from .nhl import NHLAdapter
from .soccer import SoccerAdapter

_ADAPTERS: dict[str, SportAdapter] = {
    "NFL": NFLAdapter(),
    "CFB": CFBAdapter(),
    "NBA": NBAAdapter(),
    "NHL": NHLAdapter(),
    "MLB": MLBAdapter(),
}
_SOCCER_ADAPTER = SoccerAdapter()


def get_sport_adapter(league: str) -> SportAdapter:
    """Return the SportAdapter for a given built-in league or custom 'sport/slug'."""
    if league in _ADAPTERS:
        return _ADAPTERS[league]
    sport_path = resolve_league_espn_path(league)
    if sport_path:
        sport = sport_path[0]
        if sport == "soccer":
            return _SOCCER_ADAPTER
        if sport == "basketball":
            return _ADAPTERS["NBA"]
        if sport == "hockey":
            return _ADAPTERS["NHL"]
        if sport == "baseball":
            return _ADAPTERS["MLB"]
    return _ADAPTERS["NFL"]
