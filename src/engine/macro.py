"""USD macro event warnings (human-in-the-loop).

Best-effort poller with cached JSON fallback + local static watchlist.
Statuses: CLEAR, APPROACHING (<=60m), IMMINENT (<=15m), STALE.
STALE = fail-open on display, fail-safe on spread gate (block entries).
Never auto-closes positions — dashboard warns, human decides.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# Static fallback watchlist (USD high-impact). Used when cache is stale.
STATIC_WATCHLIST = [
    {"name": "CPI", "utc": "2026-01-14T13:30:00Z"},
    {"name": "PPI", "utc": "2026-01-15T13:30:00Z"},
    {"name": "FOMC", "utc": "2026-01-28T19:00:00Z"},
    {"name": "NFP", "utc": "2026-01-09T13:30:00Z"},
]


def _parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def load_events(cache_path: str) -> tuple[list[dict], bool]:
    """Load events from cache. Returns (events, is_stale)."""
    p = Path(cache_path)
    if not p.exists():
        return list(STATIC_WATCHLIST), True
    try:
        data = json.loads(p.read_text())
        events = data.get("events", [])
        fetched_at = _parse_utc(data["fetched_at"])
        age = (datetime.now(timezone.utc) - fetched_at).total_seconds()
        return events, age > 3600
    except Exception:
        return list(STATIC_WATCHLIST), True


def macro_status(
    events: list[dict], now: datetime | None = None,
    warn_60m_s: int = 3600, warn_15m_s: int = 900,
    stale: bool = False, tz_name: str = "Asia/Kuala_Lumpur",
) -> dict:
    """Compute banner status + countdown (MYT/UTC)."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    tz = ZoneInfo(tz_name)
    upcoming = None
    for e in sorted(events, key=lambda x: x.get("utc", "")):
        try:
            t = _parse_utc(e["utc"])
        except Exception:
            continue
        if t >= now:
            upcoming = {"name": e.get("name", "?"), "utc": t}
            break
    if stale and upcoming is None:
        return {"status": "STALE", "next_event": None,
                "countdown_s": None, "myt": None, "utc": None,
                "fail_safe": True}
    if upcoming is None:
        return {"status": "CLEAR", "next_event": None,
                "countdown_s": None, "myt": None, "utc": None,
                "fail_safe": False}
    delta = (upcoming["utc"] - now).total_seconds()
    if delta <= warn_15m_s:
        status = "IMMINENT"
    elif delta <= warn_60m_s:
        status = "APPROACHING"
    else:
        status = "CLEAR"
    return {
        "status": status,
        "next_event": upcoming["name"],
        "countdown_s": int(delta),
        "myt": upcoming["utc"].astimezone(tz).strftime("%Y-%m-%d %H:%M MYT"),
        "utc": upcoming["utc"].strftime("%Y-%m-%d %H:%M UTC"),
        "fail_safe": status == "STALE",
    }
