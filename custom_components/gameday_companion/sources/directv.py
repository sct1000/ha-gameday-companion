"""DirecTV Genie SHEF HTTP helpers with 2x offset clock-drift clamping."""

from __future__ import annotations

import logging
from typing import Any

from ..const import DEFAULT_DIRECTV_EXCLUDED_CHANNELS

_LOGGER = logging.getLogger(__name__)


def clamp_directv_screen_ts(start_time: int, offset: int, now_ts: float) -> tuple[int, int]:
    """Clamp DirecTV screen_ts to wallclock now_ts and compute tape_delay.

    Guards against the DirecTV Genie 2x offset clock-drift quirk at top-of-the-hour
    program boundaries where startTime + offset can drift into the future.
    """
    now_int = int(now_ts)
    if start_time <= 0:
        return now_int, 0
    raw_screen_ts = int(start_time) + int(offset)
    screen_ts = min(now_int, raw_screen_ts)
    tape_delay = max(0, now_int - screen_ts)
    return screen_ts, tape_delay


def is_excluded_directv_channel(
    channel: str | int | None,
    excluded_channels: frozenset[str] | set[str] | None = None,
) -> bool:
    """Return True if the DirecTV channel is commercial-free (e.g. NFL RedZone 703)."""
    if channel is None:
        return False
    excluded = excluded_channels if excluded_channels is not None else DEFAULT_DIRECTV_EXCLUDED_CHANNELS
    return str(channel).strip() in excluded


def detect_directv_forward_jump(
    prev_screen_ts: int | None,
    cur_screen_ts: int,
    elapsed_wall_sec: float,
    jump_threshold_sec: float = 18.0,
) -> bool:
    """Detect user manual fast-forward or 30s slip using clamped screen_ts delta."""
    if prev_screen_ts is None or elapsed_wall_sec <= 0:
        return False
    screen_delta = cur_screen_ts - prev_screen_ts
    return (screen_delta - elapsed_wall_sec) >= jump_threshold_sec


async def async_fetch_directv_tuned(
    session: Any,
    host: str,
    now_ts: float,
    timeout: float = 2.5,
) -> dict[str, Any]:
    """Fetch /tv/getTuned from a local DirecTV Genie receiver."""
    url = f"http://{host}:8080/tv/getTuned"
    try:
        async with session.get(url, timeout=timeout) as resp:
            if resp.status != 200:
                _LOGGER.debug("DirecTV /tv/getTuned HTTP %s from %s", resp.status, host)
                return {}
            data = await resp.json()
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("DirecTV /tv/getTuned failed for %s: %s", host, err)
        return {}

    start_time = int(data.get("startTime", 0) or 0)
    offset = int(data.get("offset", 0) or 0)
    screen_ts, tape_delay = clamp_directv_screen_ts(start_time, offset, now_ts)
    return {
        "major": str(data.get("major", "")),
        "callsign": str(data.get("callsign", "")),
        "title": str(data.get("title", "")),
        "start_time": start_time,
        "offset": offset,
        "screen_ts": screen_ts,
        "tape_delay": tape_delay,
    }


async def async_send_directv_skips(
    session: Any,
    host: str,
    num_skips: int,
    dismiss_osd: bool = True,
    timeout: float = 2.0,
) -> int:
    """Send 30-second advance skips via DirecTV SHEF /remote/processKey."""
    import asyncio

    sent = 0
    for _ in range(max(0, num_skips)):
        try:
            async with session.get(
                f"http://{host}:8080/remote/processKey?key=advance",
                timeout=timeout,
            ) as resp:
                if resp.status == 200:
                    sent += 1
        except Exception:
            break
        await asyncio.sleep(0.35)

    if sent > 0 and dismiss_osd:
        await asyncio.sleep(0.4)
        try:
            async with session.get(
                f"http://{host}:8080/remote/processKey?key=exit",
                timeout=timeout,
            ):
                pass
        except Exception:
            pass

    return sent
