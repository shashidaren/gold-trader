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
    """Stateful watchdog (tracks disconnect/recovery for single RECOVERED)."""

    def __init__(self, settings) -> None:
        self.s = settings
        self._was_down = False

    def alert(self, alert_type: str, detail: str) -> bool:
        return send_telegram(
            alert_type, detail,
            self.s.telegram_bot_token, self.s.telegram_chat_id,
            enabled=self.s.telegram_enabled,
            cooldown_s=self.s.telegram_cooldown_s,
            tz_name=self.s.telegram_timezone)

    def check_health(self, health: dict | None) -> list[str]:
        """Check bridge health. Returns list of alert types fired."""
        fired: list[str] = []
        if health is None or not health.get("initialized"):
            fired.append("mt5_init_failed")
            self.alert("mt5_init_failed", "MT5 init failed / bridge down")
            self._was_down = True
            return fired
        if not health.get("connected"):
            fired.append("mt5_disconnected")
            self.alert("mt5_disconnected", "MT5 disconnected")
            self._was_down = True
            return fired
        if self._was_down:
            self.alert("RECOVERED", "MT5/bridge recovered")
            fired.append("RECOVERED")
            self._was_down = False
        return fired

    def check_tick(self, tick_age_s: float) -> list[str]:
        """Stale-tick check (active hours only)."""
        if not is_market_open():
            return []
        if tick_age_s > self.s.max_tick_age_s:
            self.alert("tick_stale", f"Tick stale {tick_age_s:.1f}s")
            return ["tick_stale"]
        return []
