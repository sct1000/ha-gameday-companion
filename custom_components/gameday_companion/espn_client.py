"""Async ESPN scoreboard and game summary HTTP client."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .const import resolve_league_espn_path
from .models import Game, SportEventState
from .sports import get_sport_adapter
from .sports.base import parse_scoreboard_game

_LOGGER = logging.getLogger(__name__)

ESPN_BASE_URL = "https://site.api.espn.com/apis/site/v2/sports"
DEFAULT_HEADERS = {"User-Agent": "GameDayCompanion/0.1 (HomeAssistant)"}


class ESPNClient:
    """Async ESPN API client using an injected aiohttp-compatible session."""

    def __init__(self, session: Any, timeout: float = 5.0) -> None:
        self._session = session
        self._timeout = timeout

    def scoreboard_url(self, league: str) -> str:
        sport, slug = resolve_league_espn_path(league) or ("football", "nfl")
        base = f"{ESPN_BASE_URL}/{sport}/{slug}/scoreboard"
        # CFB defaults to Top 25 only unless groups=80 (all FBS) & limit=100 are passed
        if slug == "college-football":
            return f"{base}?groups=80&limit=100"
        return base

    def summary_url(self, league: str, event_id: str) -> str:
        sport, slug = resolve_league_espn_path(league) or ("football", "nfl")
        return f"{ESPN_BASE_URL}/{sport}/{slug}/summary?event={event_id}"

    def teams_url(self, league: str) -> str:
        sport, slug = resolve_league_espn_path(league) or ("football", "nfl")
        return f"{ESPN_BASE_URL}/{sport}/{slug}/teams?limit=200"

    async def _get_json(self, url: str) -> dict[str, Any]:
        try:
            async with self._session.get(url, headers=DEFAULT_HEADERS, timeout=self._timeout) as resp:
                if resp.status != 200:
                    _LOGGER.debug("ESPN HTTP %s for %s", resp.status, url)
                    return {}
                return await resp.json()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("ESPN request failed for %s: %s", url, err)
            return {}

    async def async_fetch_games(
        self,
        leagues: list[str],
        favorite_teams: list[str] | set[str] | None = None,
    ) -> list[Game]:
        """Fetch and normalize all games across the requested leagues in parallel."""
        valid_leagues = [lg for lg in leagues if resolve_league_espn_path(lg) is not None]
        if not valid_leagues:
            return []

        results = await asyncio.gather(
            *(self._get_json(self.scoreboard_url(lg)) for lg in valid_leagues),
            return_exceptions=True,
        )
        games: list[Game] = []
        for lg, payload in zip(valid_leagues, results):
            if not isinstance(payload, dict):
                continue
            for ev in payload.get("events") or []:
                games.append(parse_scoreboard_game(lg, ev, favorite_teams))

        # Sort: live first, then favorites, then start time
        state_order = {"in": 0, "pre": 1, "post": 2}
        games.sort(key=lambda g: (state_order.get(g.state_code, 3), 0 if g.is_favorite else 1, g.start_ts))
        return games

    async def async_fetch_event_state(
        self,
        league: str,
        event_id: str,
        first_seen_map: dict[str, int],
        favorite_teams: list[str] | set[str] | None = None,
        now_ts: int | None = None,
    ) -> SportEventState | None:
        """Fetch scoreboard (and game summary when needed by the sport adapter) and parse."""
        adapter = get_sport_adapter(league)
        if adapter.sport_key == "soccer":
            sb_data = await self._get_json(self.scoreboard_url(league))
            sum_data: dict[str, Any] = {}
        else:
            sb_data, sum_data = await asyncio.gather(
                self._get_json(self.scoreboard_url(league)),
                self._get_json(self.summary_url(league, event_id)),
            )
        ev_match = None
        for ev in sb_data.get("events") or []:
            if str(ev.get("id")) == str(event_id):
                ev_match = ev
                break
        if not ev_match:
            return None

        return adapter.parse_event_state(
            league=league,
            event_json=ev_match,
            summary_json=sum_data,
            first_seen_map=first_seen_map,
            favorite_teams=favorite_teams,
            now_ts=now_ts,
        )

    async def async_fetch_teams(self, leagues: list[str]) -> list[dict[str, str]]:
        """Fetch searchable team options [{'value': ..., 'label': ...}] for the given leagues."""
        valid_leagues = [lg for lg in leagues if resolve_league_espn_path(lg) is not None]
        if not valid_leagues:
            return []

        results = await asyncio.gather(
            *(self._get_json(self.teams_url(lg)) for lg in valid_leagues),
            return_exceptions=True,
        )
        options: list[dict[str, str]] = []
        seen_values: set[str] = set()
        for lg, payload in zip(valid_leagues, results):
            if not isinstance(payload, dict):
                continue
            teams_list: list[dict[str, Any]] = []
            for sp in payload.get("sports") or []:
                for lg_obj in sp.get("leagues") or []:
                    for entry in lg_obj.get("teams") or []:
                        t_obj = entry.get("team") if isinstance(entry, dict) and "team" in entry else entry
                        if isinstance(t_obj, dict):
                            teams_list.append(t_obj)
            # Sort teams alphabetically within each league
            teams_list.sort(key=lambda t: str(t.get("displayName") or ""))
            for t in teams_list:
                disp = str(t.get("displayName") or "").strip()
                if not disp:
                    continue
                val_key = disp.lower()
                if val_key in seen_values:
                    continue
                seen_values.add(val_key)
                options.append({"value": disp, "label": f"{lg} — {disp}"})
        return options
