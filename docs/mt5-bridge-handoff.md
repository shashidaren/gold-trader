# MT5 Wine Bridge Handoff (2026-12-25)
- Host: Debian 12.15 LXC `trader`, Wine Staging 11.10, `WINEPREFIX=/opt/mt5-wine`
- Terminal: `C:\Program Files\PU Prime MT5 Terminal\terminal64.exe` (`PUPrime-Live 4 - Hedge`, balance 283.35, login redacted)
- Wine Python: `C:\Program Files\Python311\python.exe` (`MetaTrader5==5.0.6231`, `numpy==2.4.6`, `pip==26.3.1`)
- Symbol: `XAUUSD.s` (`visible=True`, `trade_mode=4`, `digits=2`, `contract=100.0`, `vol=0.01..100.0/0.01`, `stops=20`, `freeze=0`, `filling=2`)
- Baseline: `positions=0`, `orders=0`, `term_trade=False` (holiday closure)
- Bridge Target: `127.0.0.1` Wine-Python RPC/HTTP worker called by `/opt/gold-trader/app` FastAPI service; env file at `/opt/gold-trader/.env`

## Runtime Paths & Telegram Alert Rules
- Env file: `/opt/gold-trader/.env` (outside Git, `chmod 600`; holds `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `SYMBOL=XAUUSD.s`, `DRY_RUN=true`)
- Bridge worker: `127.0.0.1` Wine-Python HTTP/JSON-RPC service (`WINEPREFIX=/opt/mt5-wine`, `DISPLAY=:1`)
- Separate from server-down alerts, send immediate Telegram alerts (with cooldown/deduping) on:
  1. `mt5_init_failed`: `mt5.initialize()` returns `False` or raises.
  2. `mt5_disconnected`: `terminal_info()` is `None`, `account_info()` login/server changes or is `None`, or `trade_allowed` changes unexpectedly.
  3. `tick_stale`: `XAUUSD.s` cached tick timestamp stops advancing during active market hours (ignore holiday/weekend closures).
  4. `symbol_spec_drift`: `visible` is `False`, `trade_mode != 4`, or `stops_level` / `filling_mode` changes.
  5. `order_rejected`: bridge `/order` returns non-`DONE`/`PLACED` retcode or RPC timeout.
- Recovery: send a single `RECOVERED` message with current `positions_total`, `orders_total`, and balance when checks pass again.
