"""Constants for the GameDay Companion Home Assistant integration."""

from __future__ import annotations

DOMAIN = "gameday_companion"

# Platforms (enabled progressively across implementation phases)
PLATFORMS = ["sensor", "binary_sensor", "select", "number", "button"]

# Muter modes
MODE_OFF = "Off"
MODE_DRY_RUN = "Dry Run"
MODE_AUTO_UNMUTE = "Auto-Unmute"
MODE_AUTO_MUTE = "Auto-Mute"
MODE_AUTO_MUTE_SKIP = "Auto-Mute + Skip"

MUTER_MODES = (
    MODE_OFF,
    MODE_DRY_RUN,
    MODE_AUTO_UNMUTE,
    MODE_AUTO_MUTE,
    MODE_AUTO_MUTE_SKIP,
)

# Commercial audio modes (per-room)
AUDIO_MODE_MUTE = "Mute"
AUDIO_MODE_DUCK = "Duck"
AUDIO_MODE_FADE = "Fade"

AUDIO_MODES = (
    AUDIO_MODE_MUTE,
    AUDIO_MODE_DUCK,
    AUDIO_MODE_FADE,
)

DEFAULT_DUCK_VOLUME_PCT = 30

# Score light celebration modes
LIGHTS_OFF = "Off"
LIGHTS_LIVE_ONLY = "On When Live"
LIGHTS_ALWAYS = "On Always"

SCORE_LIGHTS_MODES = (
    LIGHTS_OFF,
    LIGHTS_LIVE_ONLY,
    LIGHTS_ALWAYS,
)

# Source types
SOURCE_DIRECTV = "directv"
SOURCE_STREAMING = "streaming"
SOURCE_MANUAL = "manual"

# Built-in major leagues -> ESPN API path segments (sport, league_slug).
# Users may also pass any custom ESPN "sport/slug" string (e.g. "soccer/sco.cis").
LEAGUE_ESPN_PATHS: dict[str, tuple[str, str]] = {
    "NFL": ("football", "nfl"),
    "CFB": ("football", "college-football"),
    "NBA": ("basketball", "nba"),
    "WNBA": ("basketball", "wnba"),
    "NHL": ("hockey", "nhl"),
    "MLB": ("baseball", "mlb"),
    "MLS": ("soccer", "usa.1"),
    "EPL": ("soccer", "eng.1"),
    "La Liga": ("soccer", "esp.1"),
    "Bundesliga": ("soccer", "ger.1"),
    "Serie A": ("soccer", "ita.1"),
    "Ligue 1": ("soccer", "fra.1"),
    "Champions League": ("soccer", "uefa.champions"),
    "World Cup": ("soccer", "fifa.world"),
    "EURO": ("soccer", "uefa.euro"),
}

DEFAULT_LEAGUES = ["NFL", "CFB", "NBA", "NHL", "MLB"]

# Popular secondary leagues offered in the Extra/Custom Leagues chip selector
EXTRA_LEAGUE_OPTIONS: list[dict[str, str]] = [
    {"value": "basketball/mens-college-basketball", "label": "NCAA Men's Basketball (NCAAM)"},
    {"value": "basketball/womens-college-basketball", "label": "NCAA Women's Basketball (NCAAW)"},
    {"value": "soccer/eng.fa", "label": "FA Cup (soccer/eng.fa)"},
    {"value": "soccer/uefa.europa", "label": "UEFA Europa League (soccer/uefa.europa)"},
    {"value": "soccer/sco.1", "label": "Scottish Premiership (soccer/sco.1)"},
    {"value": "soccer/sco.tennents", "label": "Scottish Cup (soccer/sco.tennents)"},
    {"value": "soccer/sco.cis", "label": "Scottish League Cup (soccer/sco.cis)"},
    {"value": "soccer/usa.nwsl", "label": "NWSL (soccer/usa.nwsl)"},
    {"value": "soccer/mex.1", "label": "Liga MX (soccer/mex.1)"},
    {"value": "soccer/fifa.worldq.uefa", "label": "UEFA World Cup Qualifiers (soccer/fifa.worldq.uefa)"},
    {"value": "soccer/fifa.friendly", "label": "International Friendlies (soccer/fifa.friendly)"},
]

# Pre-populated commercial-free channel options for the Room Excluded Channels chip selector
EXCLUDED_CHANNEL_OPTIONS: list[dict[str, str]] = [
    {"value": "703", "label": "703 — NFL RedZone"},
]


def resolve_league_espn_path(league: str) -> tuple[str, str] | None:
    """Resolve a built-in league name or custom 'sport/slug' string to (sport, slug)."""
    if league in LEAGUE_ESPN_PATHS:
        return LEAGUE_ESPN_PATHS[league]
    raw = (league or "").strip()
    if "/" in raw:
        sport, slug = raw.split("/", 1)
        sport, slug = sport.strip().lower(), slug.strip().lower()
        if sport and slug:
            return (sport, slug)
    return None


# Home Assistant bus event names
EVENT_COMMERCIAL_STARTED = f"{DOMAIN}_commercial_started"
EVENT_COMMERCIAL_ENDED = f"{DOMAIN}_commercial_ended"
EVENT_FAVORITE_SCORED = f"{DOMAIN}_favorite_scored"
EVENT_GAME_STARTING = f"{DOMAIN}_game_starting"

# Default timing values (all overridable via MuterConfig)
DEFAULT_DIRECTV_LIVE_BASE_DELAY_SEC = 8
DEFAULT_MANUAL_HOLD_WINDOW_SEC = 20.0
DEFAULT_NETFLIX_AD_MAX_CEILING_SEC = 210
DEFAULT_NETFLIX_AD_EXPECTED_SEC = 135
DVR_SKIP_INCREMENT_SEC = 30
DVR_MAX_SKIPS_PER_TICK = 6
DVR_DELAY_THRESHOLD_SEC = 35
DVR_CATCHUP_MARGIN_SEC = 8
DVR_RETENTION_THRESHOLD_SEC = 60

# Optional US DirecTV national channel preset (local affiliates are user-configured)
US_DIRECTV_NATIONAL_CHANNELS: dict[str, str] = {
    "ESPN": "206",
    "ESPN2": "209",
    "NFL Network": "212",
    "NFL Net": "212",
    "NFLN": "212",
    "MLB Network": "213",
    "NHL Network": "215",
    "NBA TV": "216",
    "Tennis Channel": "217",
    "Golf Channel": "218",
    "FS1": "219",
    "CBSSN": "221",
    "USA": "242",
    "USA Net": "242",
    "TNT": "245",
    "truTV": "246",
    "TBS": "247",
    "BTN": "610",
    "SECN": "611",
    "ACCN": "612",
    "FS2": "618",
}

# Config entry types & keys
ENTRY_TYPE_HUB = "hub"
ENTRY_TYPE_ROOM = "room"
CONF_ENTRY_TYPE = "entry_type"

# Hub config keys
CONF_LEAGUES = "leagues"
CONF_CUSTOM_LEAGUES = "custom_leagues"
CONF_FAVORITE_TEAMS = "favorite_teams"

# Room config keys
CONF_ROOM_NAME = "room_name"
CONF_MUTE_ENTITY = "mute_entity"
CONF_TV_ENTITY = "tv_entity"
CONF_STREAMING_ENTITY = "streaming_entity"
CONF_DIRECTV_HOST = "directv_host"
CONF_DIRECTV_ENTITY = "directv_entity"
CONF_LOCAL_FOX = "local_fox"
CONF_LOCAL_CBS = "local_cbs"
CONF_LOCAL_ABC = "local_abc"
CONF_LOCAL_NBC = "local_nbc"
CONF_LIGHT_ENTITIES = "light_entities"
CONF_PAUSE_SWITCHES = "pause_switches"
CONF_ADAPTIVE_LIGHTING_ENTITY = "adaptive_lighting_entity"  # Legacy alias
CONF_LIVE_BASE_DELAY = "live_base_delay_sec"
CONF_MANUAL_HOLD_WINDOW = "manual_hold_window_sec"
CONF_EXCLUDED_CHANNELS = "excluded_channels"

# Default commercial-free channels to exclude (overridable via MuterConfig)
DEFAULT_DIRECTV_EXCLUDED_CHANNELS: frozenset[str] = frozenset({"703"})  # NFL RedZone
