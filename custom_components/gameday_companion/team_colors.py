"""Dynamic team RGB color extraction from ESPN metadata with optional user overrides."""

from __future__ import annotations

from dataclasses import dataclass
import unicodedata

DEFAULT_PRIMARY_RGB: tuple[int, int, int] = (0, 122, 255)
DEFAULT_SECONDARY_RGB: tuple[int, int, int] = (255, 255, 255)


@dataclass(frozen=True, slots=True)
class TeamColors:
    """Primary and secondary RGB colors for light celebrations."""

    color_a: tuple[int, int, int]
    color_b: tuple[int, int, int]


def hex_to_rgb(
    hex_color: str | None,
    fallback: tuple[int, int, int] = DEFAULT_SECONDARY_RGB,
) -> tuple[int, int, int]:
    """Convert a 6-char hex color string (with or without #) into an RGB tuple."""
    raw = (hex_color or "").strip().lstrip("#")
    if len(raw) != 6:
        return fallback
    try:
        return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))
    except ValueError:
        return fallback


def _is_near_black(rgb: tuple[int, int, int]) -> bool:
    """Return True if an RGB color is too dark to look good on smart LED bulbs."""
    return max(rgb) < 28


def resolve_team_colors(
    color_hex: str | None,
    alt_color_hex: str | None,
    override: TeamColors | None = None,
) -> TeamColors:
    """Resolve primary & secondary RGB colors from ESPN hex fields or user override."""
    if override is not None:
        return override
    primary = hex_to_rgb(color_hex, DEFAULT_PRIMARY_RGB)
    if _is_near_black(primary):
        primary = DEFAULT_PRIMARY_RGB
    secondary = hex_to_rgb(alt_color_hex, DEFAULT_SECONDARY_RGB)
    if _is_near_black(secondary) or secondary == primary:
        secondary = DEFAULT_SECONDARY_RGB
    return TeamColors(color_a=primary, color_b=secondary)


def _norm(s: str | None) -> str:
    """Lowercase, strip periods, and remove diacritics/accents (e.g. 'Atlético' -> 'atletico')."""
    raw = (s or "").strip().lower().replace(".", "")
    decomposed = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def match_favorite_team(
    team_name: str,
    abbreviation: str,
    favorite_teams: list[str] | set[str] | None,
) -> str | None:
    """Match a team's display name or abbreviation against user-configured favorite tokens.

    Short tokens (<= 3 chars, e.g. 'sf', 'kc', 'la') require an exact abbreviation match
    to avoid false substring hits; longer tokens (e.g. 'lakers', 'arsenal', 'st. louis')
    match case-insensitively (ignoring periods) as substrings of the full team name.
    """
    if not favorite_teams:
        return None
    name_l = _norm(team_name)
    abbr_l = _norm(abbreviation)

    for fav in favorite_teams:
        tok = _norm(fav)
        if not tok:
            continue
        if len(tok) <= 3:
            if abbr_l and tok == abbr_l:
                return fav
        elif tok == abbr_l or tok in name_l:
            return fav
    return None
