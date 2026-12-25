"""Watchdog: fault detection + Telegram alerts with cooldowns.

Faults are flagged separately from host-down alerts. tick_stale only
fires during active market hours (Mon-Fri MYT, minus holidays/rollover).
Single RECOVERED message on reconnect.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from src.alerts.telegram_notifier import send_telegram

# Holidays (MYT) — extend as needed. Dec 25, 2026 = Christmas closure.
HOLIDAYS_MYT = {"2026-12-25", "2026-12-26", "2027-01-01"}

ALERT_TYPES = [
    "mt5_init_failed", "mt5_disconnected", "tick_stale",
    "symbol_spec_drift", "order_rejected", "max_layers_reached",
    "circuit_breaker_tripped", "partial_close_filled", "be_shifted",
    "event_warning_60m", "event_warning_15m", "RECOVERED",
]


# PU Prime (MT5) session, Malaysia time. Winter (US EST) schedule:
#   weekend close  Sat 06:00 MYT -> reopen Mon 06:00 MYT
#   daily rollover pause 06:00-07:00 MYT (Tue-Fri), 5 min margin to 07:05.
# In US DST (Mar-Nov) the rollover moves to 05:00 MYT: update
# ROLLOVER_PAUSE_START_MIN / END_MIN then. Confirm on the first live week
# from MT5 tick gaps before relying on it.
WEEKEND_OPEN_MIN = 6 * 60        # Mon 06:00 MYT reopen; Sat 06:00 close
ROLLOVER_PAUSE_START_MIN = 6 * 60
ROLLOVER_PAUSE_END_MIN = 7 * 60 + 5


def is_market_open(now: datetime | None = None) -> bool:
    """Market open per PU Prime schedule (MYT), excluding holidays and the daily rollover pause."""
    tz = ZoneInfo("Asia/Kuala_Lumpur")
    now = (now or datetime.now(tz)).astimezone(tz)
    if now.strftime("%Y-%m-%d") in HOLIDAYS_MYT:
        return False
    mins = now.hour * 60 + now.minute
    wd = now.weekday()  # Mon=0 .. Sun=6
    if wd == 6:                      # Sunday: closed all day
        return False
    if wd == 0:                      # Monday: closed until reopen
        return mins >= WEEKEND_OPEN_MIN
    if wd == 5:                      # Saturday: Friday session ends at 06:00
        return mins < WEEKEND_OPEN_MIN
    # Tue-Fri: daily rollover pause
    return not (ROLLOVER_PAUSE_START_MIN <= mins < ROLLOVER_PAUSE_END_MIN)


class Watchdog:
    """Stateful watchdog: fault flags drive one RECOVERED per outage.

    Two independent fault flags — bridge/MT5 down (check_health) and tick
    stale (check_tick). RECOVERED is sent once, when neither is set again
    after at least one alert. Per-type cooldowns are enforced by the
    notifier (tick_stale 900 s, RECOVERED 0 s), so repeats stay quiet.
    """

    def __init__(self, settings) -> None:
        self.s = settings
        self._down = False          # bridge/MT5 unhealthy (health check)
        self._stale = False         # tick feed stale (market hours only)
        self._fault_seen = False    # a fault was alerted since last RECOVERED

    def alert(self, alert_type: str, detail: str) -> bool:
        return send_telegram(
            alert_type, detail,
            self.s.telegram_bot_token, self.s.telegram_chat_id,
            enabled=self.s.telegram_enabled,
            cooldown_s=self.s.telegram_cooldown_s,
            tz_name=self.s.telegram_timezone)

    def _maybe_recovered(self, detail: str) -> str | None:
        """Send the single RECOVERED once every fault flag has cleared."""
        if self._down or self._stale or not self._fault_seen:
            return None
        self._fault_seen = False
        self.alert("RECOVERED", detail)
        return "RECOVERED"

    def check_health(self, health: dict | None) -> list[str]:
        """Check bridge health. Returns list of alert types fired."""
        fired: list[str] = []
        if health is None or not health.get("initialized"):
            kind, detail = "mt5_init_failed", "MT5 init failed / bridge down"
        elif not health.get("connected"):
            kind, detail = "mt5_disconnected", "MT5 disconnected"
        else:
            self._down = False
            rec = self._maybe_recovered("MT5/bridge recovered")
            return [rec] if rec else fired
        self._down = True
        self._fault_seen = True
        self.alert(kind, detail)
        fired.append(kind)
        return fired

    def check_tick(self, tick_age_s: float) -> list[str]:
        """Stale-tick check (active hours only)."""
        if not is_market_open():
            return []
        if tick_age_s > self.s.max_tick_age_s:
            self._stale = True
            self._fault_seen = True
            self.alert("tick_stale", f"Tick stale {tick_age_s:.1f}s")
            return ["tick_stale"]
        self._stale = False
        rec = self._maybe_recovered("tick feed fresh again")
        return [rec] if rec else []
