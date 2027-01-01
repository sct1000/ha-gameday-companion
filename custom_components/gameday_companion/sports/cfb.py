"""College Football (CFB) sport adapter."""

from __future__ import annotations

from .nfl import NFLAdapter


class CFBAdapter(NFLAdapter):
    """NCAA Football adapter sharing ESPN football drive/play schema with CFB broadcast timings."""

    sport_key = "cfb"
    full_break_ceiling = 180
    quarter_break_ceiling = 195
    overtime_break_ceiling = 225
    halftime_ceiling = 1200  # 20-minute college halftime
    use_nfl_quota_predictor = False
