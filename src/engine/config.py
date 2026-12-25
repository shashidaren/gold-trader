"""Central configuration — single source of truth for all settings.

Reads /opt/gold-trader/.env (or ./.env in dev). All values have safe
holiday-posture defaults: DRY_RUN=true, TRADING_ENABLED=false.

Future tuning: change values in .env only — never hard-code elsewhere.
MT5_SYMBOL is the ONLY symbol key (no SYMBOL alias).
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, Field

# Load .env from repo root or /opt/gold-trader/.env (trader host).
for _candidate in (
    Path("/opt/gold-trader/.env"),
    Path(__file__).resolve().parents[2] / ".env",
    Path.cwd() / ".env",
):
    if _candidate.exists():
        load_dotenv(_candidate, override=False)
        break


def _get(key: str, default: str) -> str:
    return os.getenv(key, default)


class Settings(BaseModel):
    """All engine settings. Secrets (Telegram token/chat) never logged."""

    # Safety
    dry_run: bool = Field(default=True)
    trading_enabled: bool = Field(default=False)

    # Runtime
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    manager_tick_interval_s: float = 1.0  # grid-manager loop cadence
    bridge_host: str = "127.0.0.1"
    bridge_port: int = 5001
    bridge_timeout_s: float = 5.0
    dashboard_auth_token: str = ""      # machine credential (scripts/gate)
    dashboard_password: str = ""        # browser login (humans)
    dashboard_session_hours: float = 720.0   # login session lifetime (30 days)

    # MT5 scope (locked)
    mt5_symbol: str = "XAUUSD.s"
    mt5_magic: int = 37571431
    mt5_timeframe: str = "M5"
    mt5_filling_mode: int = 2
    mt5_deviation_points: int = 20

    # Risk / grid
    max_risk_per_trade_usd: float = 8.00
    max_layers: int = 3
    base_volume: float = 0.01
    grid_step_points: int = 300
    max_spread_points: int = 50
    min_net_profit_usd: float = 1.00
    basket_sl_usd: float = 25.00
    daily_loss_cap_usd: float = 25.00
    est_comm_per_lot_side_usd: float = 0.00  # PU Prime Standard = $0 (confirm MT5 History)
    est_swap_usd_per_lot_day: float = 0.00
    max_tick_age_s: float = 10.0
    atr_period: int = 14
    atr_multiplier: float = 1.5
    tp1_r: float = 1.0
    tp2_r: float = 2.0

    # Macro
    macro_poll_interval_s: int = 300
    macro_cache_path: str = "/opt/gold-trader/data/calendar_cache.json"
    macro_stale_after_s: int = 3600
    macro_warn_60m_s: int = 3600
    macro_warn_15m_s: int = 900

    # Telegram
    telegram_enabled: bool = True
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_cooldown_s: int = 300
    telegram_timezone: str = "Asia/Kuala_Lumpur"

    # Paths
    data_dir: str = "/opt/gold-trader/data"
    state_path: str = "/opt/gold-trader/data/engine_state.json"

    @property
    def point(self) -> float:
        """Price point for XAUUSD.s (digits=2)."""
        return 0.01

    @property
    def contract_size(self) -> float:
        return 100.0

    @property
    def grid_step_price(self) -> float:
        """Grid step in price terms (300 pts = $3.00)."""
        return self.grid_step_points * self.point


def load_settings() -> Settings:
    """Build Settings from environment (with holiday-safe defaults)."""
    return Settings(
        dry_run=_get("DRY_RUN", "true").lower() in ("1", "true", "yes"),
        trading_enabled=_get("TRADING_ENABLED", "false").lower()
        in ("1", "true", "yes"),
        app_host=_get("APP_HOST", "127.0.0.1"),
        app_port=int(_get("APP_PORT", "8000")),
        manager_tick_interval_s=float(
            _get("MANAGER_TICK_INTERVAL_S", "1.0")),
        bridge_host=_get("BRIDGE_HOST", "127.0.0.1"),
        bridge_port=int(_get("BRIDGE_PORT", "5001")),
        bridge_timeout_s=float(_get("BRIDGE_TIMEOUT_S", "5")),
        dashboard_auth_token=_get("DASHBOARD_AUTH_TOKEN", "").strip(),
        dashboard_password=_get("DASHBOARD_PASSWORD", "").strip(),
        dashboard_session_hours=float(
            _get("DASHBOARD_SESSION_HOURS", "720")),
        mt5_symbol=_get("MT5_SYMBOL", "XAUUSD.s"),
        mt5_magic=int(_get("MT5_MAGIC", "37571431")),
        mt5_timeframe=_get("MT5_TIMEFRAME", "M5"),
        mt5_filling_mode=int(_get("MT5_FILLING_MODE", "2")),
        mt5_deviation_points=int(_get("MT5_DEVIATION_POINTS", "20")),
        max_risk_per_trade_usd=float(
            _get("MAX_RISK_PER_TRADE_USD", "8.00")),
        max_layers=int(_get("MAX_LAYERS", "3")),
        base_volume=float(_get("BASE_VOLUME", "0.01")),
        grid_step_points=int(_get("GRID_STEP_POINTS", "300")),
        max_spread_points=int(_get("MAX_SPREAD_POINTS", "50")),
        min_net_profit_usd=float(_get("MIN_NET_PROFIT_USD", "1.00")),
        basket_sl_usd=float(_get("BASKET_SL_USD", "25.00")),
        daily_loss_cap_usd=float(_get("DAILY_LOSS_CAP_USD", "25.00")),
        est_comm_per_lot_side_usd=float(
            _get("EST_COMM_PER_LOT_SIDE_USD", "0.00")),
        est_swap_usd_per_lot_day=float(
            _get("EST_SWAP_USD_PER_LOT_DAY", "0.00")),
        max_tick_age_s=float(_get("MAX_TICK_AGE_S", "10")),
        atr_period=int(_get("ATR_PERIOD", "14")),
        atr_multiplier=float(_get("ATR_MULTIPLIER", "1.5")),
        tp1_r=float(_get("TP1_R", "1.0")),
        tp2_r=float(_get("TP2_R", "2.0")),
        macro_poll_interval_s=int(_get("MACRO_POLL_INTERVAL_S", "300")),
        macro_cache_path=_get(
            "MACRO_CACHE_PATH",
            "/opt/gold-trader/data/calendar_cache.json"),
        macro_stale_after_s=int(_get("MACRO_STALE_AFTER_S", "3600")),
        macro_warn_60m_s=int(_get("MACRO_WARN_60M_S", "3600")),
        macro_warn_15m_s=int(_get("MACRO_WARN_15M_S", "900")),
        telegram_enabled=_get("TELEGRAM_ENABLED", "true").lower()
        in ("1", "true", "yes"),
        telegram_bot_token=_get("TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=_get("TELEGRAM_CHAT_ID", ""),
        telegram_cooldown_s=int(_get("TELEGRAM_COOLDOWN_S", "300")),
        telegram_timezone=_get("TELEGRAM_TIMEZONE", "Asia/Kuala_Lumpur"),
        data_dir=_get("DATA_DIR", "/opt/gold-trader/data"),
        state_path=_get(
            "STATE_PATH", "/opt/gold-trader/data/engine_state.json"),
    )


# Module-level singleton (tests can construct Settings directly).
settings = load_settings()
