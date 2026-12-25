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


def is_market_open(now: datetime | None = None) -> bool:
    """Market open Mon-Fri MYT, excluding holidays. Rollover break excluded."""
    tz = ZoneInfo("Asia/Kuala_Lumpur")
    now = (now or datetime.now(tz)).astimezone(tz)
    if now.weekday() >= 5:  # Sat/Sun
        return False
    if now.strftime("%Y-%m-%d") in HOLIDAYS_MYT:
        return False
    # Rollover break ~21:55-22:05 MYT (broker-dependent; conservative).
    if now.hour == 21 and now.minute >= 55:
        return False
    if now.hour == 22 and now.minute <= 5:
        return False
    return True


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
