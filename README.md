<p align="center">
  <img src="custom_components/gameday_companion/brand/icon.png" width="128" alt="GameDay Companion" />
</p>

<h1 align="center">GameDay Companion for Home Assistant</h1>

<p align="center">
  <a href="https://github.com/hacs/integration"><img src="https://img.shields.io/badge/HACS-Custom-41BDF5.svg" alt="HACS Custom" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT" /></a>
</p>

**GameDay Companion** (`gameday_companion`) is a native, UI-configured Home Assistant custom integration for live and time-shifted sports viewing — **zero API keys**, **zero YAML**, and **zero Pyscript** required.

## Highlights

- **Multi-Sport Commercial Break Muter**: Detects commercial breaks via ESPN's live scoreboard and play-by-play feeds across **NFL, CFB, NBA, WNBA, NHL, MLB**, and **Soccer** (MLS, EPL, La Liga, Bundesliga, Serie A, Ligue 1, Champions League, World Cup, EURO — plus popular extras like NCAAM, FA Cup, Europa League, SPFL, NWSL, Liga MX, or any custom ESPN `sport/slug`).
- **Battle-Tested NFL GSIS Logic**:
  - Explicit-only muting (no fragile play-gap guessing).
  - Retroactive post-review `[74: Official Timeout]` guard so live viewers never get muted after a challenge finishes.
  - Delayed change-of-possession pullback with Touchdown+PAT and on-field injury exclusions.
  - NFL Broadcast Quota & Cooldown predictor (`short_timeout` for 30s spots after `<105s` cooldown or 4 floating breaks/quarter).
  - Early unmute on new play events or live game-clock ticks.
- **Instant Streaming Ad-Break Detection**: Detects **Netflix** live sports ad breaks immediately via `playing ↔ idle` transitions.
- **Zero-Config DirecTV Genie DVR Auto-Skipper**: When HA's built-in `directv` integration is installed and your active TV input is a DirecTV receiver, GameDay Companion automatically resolves its Genie IP, matches live local & national games by program title/callsign (zero local channel numbers to enter!), clamps Genie's 2× top-of-hour clock drift, retains tracking past `STATUS_FINAL` on tape delay, and sends 30-second `advance` skips over commercials.
- **Single-Entity Room Setup & Universal Compatibility**:
  - Point each room at a single **`TV / Media Player Entity`** — automatically handles power, mute, `active_child` (for Universal Media Players), and streaming/DirecTV detection.
  - Stateless-IR-safe muting (tracks assumed mute state so Harmony/Broadlink IR toggles never invert).
  - Optional mute override (for separate Sonos/AVR/mute switches) and lights-only / event-only room support.
- **Smart User Overrides**:
  - **Hybrid `Auto-Unmute` Mode**: Mute manually whenever you want; GameDay Companion automatically unmutes when play resumes.
  - **Phone Call Mode**: Re-muting within 20 seconds of an auto-unmute pauses automatic unmuting until you unmute manually.
- **Zero-Spoiler Score Light Celebrations (Optional)**: Pulses configured `light.*` entities (RGB, dimmable, or on/off) in each team's official ESPN primary/secondary colors, time-shifted to your exact on-screen DVR/stream position so delayed viewing is never spoiled — with optional `switch`/`input_boolean` pause & restore (e.g., Adaptive Lighting, Flux, Hue Sync) and full light/WLED state restoration.
- **Multi-Room & Event-Driven**: Add as many TVs/rooms as you want and build custom automations on native HA bus events.

---

## Installation (HACS)

1. Open **HACS → Integrations → ⋮ → Custom repositories**.
2. Add `https://github.com/sct1000/ha-gameday-companion` with category **Integration**.
3. Search for **GameDay Companion** and click **Download**.
4. Restart Home Assistant.

---

## Setup Guide

Setup is 100% UI-driven via **Settings → Devices & Services → + Add Integration → GameDay Companion**. You first add **one Sports Hub**, then add **one Room entry per TV**.

### Step 1 — Add the Sports Hub (2-Step Picker)
1. **Leagues (1/2)**:
   - Pick your primary **Leagues to Track** (`NFL`, `CFB`, `NBA`, `WNBA`, `NHL`, `MLB`, `MLS`, `EPL`, `La Liga`, `Bundesliga`, `Serie A`, `Ligue 1`, `Champions League`, `World Cup`, `EURO`).
   - Optionally pick **Extra / Custom ESPN Leagues** from the chip dropdown (e.g., `NCAAM`, `NCAAW`, `FA Cup`, `Europa League`, `SPFL`, `NWSL`, `Liga MX`) or type any custom ESPN `sport/slug` chip.
2. **Favorite Teams (2/2)**:
   - GameDay Companion fetches the live team list from ESPN for your selected leagues and presents a **searchable multi-select dropdown** (you can also type a custom team name).
   - Favorite teams float to the top of the games list, fire kickoff bus events, trigger score light celebrations automatically using official ESPN team colors, and auto-match on general streaming apps when `media_title` is blank.

### Step 2 — Add One or More TVs / Rooms
Click **+ Add Integration → GameDay Companion** again (each additional entry adds a Room):

| Field | Required? | Purpose |
| :--- | :---: | :--- |
| **Room Name** | Yes | Friendly name for the room (e.g., `Living Room`, `Bedroom`). |
| **TV / Media Player Entity** | Yes | Your TV, streaming box, AVR, or [Universal Media Player](https://www.home-assistant.io/integrations/universal/). Handles **power**, **active source** (including `active_child`), and **mute** by default. |
| **Mute Override Entity** | Optional | Only needed if audio muting is handled by a different entity than your TV/Media Player (e.g., a Sonos soundbar, AVR, or custom mute `switch`). |
| **Score Celebration Lights** | Optional | 1+ `light.*` entities (RGB, dimmable, or on/off) to pulse in team colors when a favorite team scores. |
| **Switches to Pause During Score Celebrations** | Optional | Any `switch` or `input_boolean` entities to temporarily turn off during light celebrations and restore afterward (e.g., Adaptive Lighting, Flux, Hue Sync). |
| **Phone Call Mode Re-Mute Hold Window** | Optional | Seconds after an auto-unmute during which a manual re-mute enables Phone Call Mode (`20s`). |
| **DirecTV Live Base Delay** *(DirecTV only)* | Optional | Shown automatically if HA has the `directv` integration installed — live satellite lag buffer in seconds (`8s`). |
| **Excluded Commercial-Free Channels** *(DirecTV only)* | Optional | Shown automatically if HA has the `directv` integration installed — commercial-free channel chips to never auto-mute (pre-filled with `703 — NFL RedZone`). |

> **Important:** Newly added rooms default to **`Off`** so nothing mutes unexpectedly. Once added, set `select.gameday_companion_<room>_muter_mode` to `Dry Run`, `Auto-Unmute`, `Auto-Mute`, or `Auto-Mute + Skip`!

All Hub and Room settings can be updated anytime via **Configure** (Options Flow) with instant live reload — no HA restart required.

---

## Common Setup Patterns

### 1. Single Smart TV or Streaming Box (LG/Samsung/Sony TV, Shield, Roku, Apple TV)
- Pick your TV or streaming box as **TV / Media Player Entity**.
- If you stream through an Apple TV (which does not expose `volume_mute` in HA) to a Sonos soundbar or AVR, set **Mute Override Entity** to your Sonos/AVR `media_player`.
- **How streaming auto-matching works**:
  - **Dedicated sports apps** (`ESPN`, `FOX Sports`, `NFL`, `MLB`, `NBA`, `MLS Season Pass`, `Sky Sports`, `TNT Sports`, `DAZN`, `Sportsnet`, `TSN`, `Viaplay`, `beIN Sports`) auto-match live games on those networks automatically.
  - **General / multi-channel apps** (`YouTube TV`, `Fubo`, `Hulu`, `Prime Video`, `Netflix`, `Peacock`, `Paramount+`, `Apple TV`, `Max`):
    - When `media_title` is provided, requires both teams in the title so non-sports shows/movies never false-trigger.
    - When `media_title` is blank, automatically matches if one of your **Favorite Teams** is live on that service (otherwise stays `Idle`, or pick any game in `select.gameday_companion_<room>_active_game`).
  - Use `number.gameday_companion_<room>_broadcast_delay` to match your stream's live lag (typically `30–50s` for YouTube TV / Fubo / Hulu Live, `0–10s` for low-latency streams).

### 2. Multi-Input Home Theater (e.g., Apple TV + DirecTV + AVR)
Combine your room's devices into Home Assistant's built-in **[Universal Media Player](https://www.home-assistant.io/integrations/universal/)** and point **TV / Media Player Entity** at it. GameDay Companion automatically follows `active_child`:
- When `active_child` is your HA `directv` entity → automatically resolves the Genie IP, matches live local & national games without needing local channel numbers, syncs DVR timestamps, and enables 30s DVR auto-skip!
- When `active_child` is your Apple TV / Shield → automatically tracks streaming apps & Netflix ad breaks!
- When `active_child` is music (e.g., Spotify / Chromecast Audio) → stays idle so music is never muted!

```yaml
# Example configuration.yaml snippet for a multi-input room
media_player:
  - platform: universal
    name: Living Room TV
    children:
      - media_player.living_room_apple_tv
      - media_player.living_room_directv
      - media_player.living_room_avr
    attributes:
      is_volume_muted: media_player.living_room_avr|is_volume_muted
    commands:
      volume_mute:
        action: media_player.volume_mute
        target:
          entity_id: media_player.living_room_avr
        data:
          is_volume_muted: "{{ is_volume_muted }}"
```

### 3. Cable Box / OTA Antenna / Stateless IR Mute (Harmony, Broadlink)
- Pick your TV `media_player` as **TV / Media Player Entity** and select the game you're watching in `select.gameday_companion_<room>_active_game` (finished games automatically reset back to `Auto-Detect`). Set `Broadcast Delay` to ~`5–8s` for cable/OTA.
- If your TV/Harmony mutes via a **stateless IR toggle** (no `is_volume_muted` feedback), GameDay Companion tracks its own assumed mute state so it never fires duplicate/inverting toggles. Use the `Unmute Now` button in HA if you want to unmute early.
- If your TV has **no mute control in HA at all**, leave **Mute Override Entity** blank — `binary_sensor.gameday_companion_<room>_commercial_break`, bus events, and zero-spoiler score lights will still work cleanly!

---

## Entities

### Hub Device (`GameDay Companion Hub`)
| Entity | Description |
| :--- | :--- |
| `sensor.gameday_companion_hub_games` | Count of live games; attributes expose normalized `games` list (unrecorded by Recorder to prevent DB bloat). |
| `button.gameday_companion_hub_refresh_games` | Immediately refreshes all configured ESPN scoreboards. |

### Per-Room Device (`GameDay Companion <Room>`)
| Entity | Description |
| :--- | :--- |
| `sensor.gameday_companion_<room>_status` | Current status (`Off`, `Idle`, `Watching: ...`, `Break: Official Timeout (95s)`, `Manual Hold`), plus `active_game`, `playback_status`, `unmute_in_seconds`, and `last_action`. |
| `binary_sensor.gameday_companion_<room>_commercial_break` | `on` during an active commercial break, `off` during play. |
| `select.gameday_companion_<room>_muter_mode` | `Off`, `Dry Run`, `Auto-Unmute`, `Auto-Mute`, `Auto-Mute + Skip` (Skip shown when DirecTV is configured in HA). |
| `select.gameday_companion_<room>_score_lights_mode` | `Off`, `On When Live`, `On Always` (created when lights are configured). |
| `select.gameday_companion_<room>_active_game` | `Auto-Detect` or manually lock onto any live or upcoming (`<= 30 min`) game. |
| `number.gameday_companion_<room>_broadcast_delay` | Stream/cable lag offset (`0–120s`) for calibrating YouTube TV, Fubo, Hulu Live, OTA, etc. |
| `button.gameday_companion_<room>_unmute_now` | Clears active break / manual hold and unmutes immediately. |

---

## Events & Services

### Home Assistant Bus Events
- `gameday_companion_commercial_started` (`room`, `game`, `break_type`, `expected_duration_s`, `dry_run`)
- `gameday_companion_commercial_ended` (`room`, `game`, `break_type`, `resume_reason`, `actual_duration_s`)
- `gameday_companion_favorite_scored` (`room`, `team_key`, `score_type`, `summary`, `is_delayed`)
- `gameday_companion_game_starting` (`event_id`, `game`, `league`, `broadcasts`, `favorite_team_keys`)

### Diagnostic Services
- `gameday_companion.refresh_games`
- `gameday_companion.set_test_game` (`room`, `event_id`)
- `gameday_companion.simulate_break` (`room`, `break_type`, `duration_seconds`)
- `gameday_companion.simulate_score` (`room`, `color_hex`, `alt_color_hex`)

---

## Sample Lovelace Card

```yaml
type: entities
title: GameDay Companion — Living Room
entities:
  - entity: sensor.gameday_companion_living_room_status
    name: Status
  - entity: binary_sensor.gameday_companion_living_room_commercial_break
    name: Commercial Break
  - entity: select.gameday_companion_living_room_muter_mode
    name: Muter Mode
  - entity: select.gameday_companion_living_room_active_game
    name: Active Game
  - entity: number.gameday_companion_living_room_broadcast_delay
    name: Stream Delay
  - entity: select.gameday_companion_living_room_score_lights_mode
    name: Score Lights
  - entity: button.gameday_companion_living_room_unmute_now
    name: Unmute Now
```

---

## Development & Testing

The core engine, ESPN client, sport adapters, source matcher, and celebration executor are decoupled from Home Assistant so the unit and property-based test suite runs locally in milliseconds:

```bash
python3 -m unittest discover -s tests -v
```
