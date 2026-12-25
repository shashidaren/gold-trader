"""Telegram notifier (reused by watchdog).

Sends alerts with per-type cooldowns. All timestamps formatted in
TELEGRAM_TIMEZONE (Asia/Kuala_Lumpur). Never raises — failures are
logged and swallowed so alerts never crash the engine.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

log = logging.getLogger(__name__)

# Per-type cooldown overrides (seconds). Default from config.
COOLDOWN_OVERRIDES = {
    "tick_stale": 900,
    "RECOVERED": 0,
    "event_warning_60m": 3600,
    "event_warning_15m": 900,
}

_last_sent: dict[str, float] = {}


def _cooldown_for(alert_type: str, default_s: int) -> int:
    return COOLDOWN_OVERRIDES.get(alert_type, default_s)


def should_send(alert_type: str, default_s: int) -> bool:
    now = time.time()
    last = _last_sent.get(alert_type, 0.0)
    if now - last < _cooldown_for(alert_type, default_s):
        return False
    _last_sent[alert_type] = now
    return True


def format_message(
    alert_type: str, detail: str, tz_name: str = "Asia/Kuala_Lumpur",
) -> str:
    ts = datetime.now(ZoneInfo(tz_name)).strftime("%Y-%m-%d %H:%M:%S MYT")
    return f"[{alert_type}] {detail} ({ts})"


def send_telegram(
    alert_type: str, detail: str, bot_token: str, chat_id: str,
    enabled: bool = True, cooldown_s: int = 300,
    tz_name: str = "Asia/Kuala_Lumpur", timeout_s: float = 5.0,
) -> bool:
    """Send one Telegram alert. Returns True if sent (or dry-run logged)."""
    if not enabled:
        log.info("[telegram disabled] %s: %s", alert_type, detail)
        return False
    if not bot_token or not chat_id:
        log.warning("Telegram not configured; dropping %s", alert_type)
        return False
    if not should_send(alert_type, cooldown_s):
        log.info("Cooldown active for %s; skipping", alert_type)
        return False
    text = format_message(alert_type, detail, tz_name)
    try:
        resp = httpx.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={"chat_id": chat_id, "text": text},
            timeout=timeout_s,
        )
        resp.raise_for_status()
        return True
    except Exception as exc:  # never crash the engine
        log.warning("Telegram send failed (%s): %s", alert_type, exc)
        return False
