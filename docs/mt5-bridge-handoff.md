# MT5 Bridge Handoff (Wine)

Host: Debian 12 LXC `trader`, Wine Staging 11.10, prefix `/opt/mt5-wine`, `DISPLAY=:1`,
Wine Python 3.11.9 (`MetaTrader5==5.0.6231`, `numpy==2.4.6`).

Run: `MOCK_BRIDGE=0 python3 bridge/mt5_bridge.py` (stdlib only, 127.0.0.1:5001).
Set `MOCK_BRIDGE=1` for holiday simulation (mock tick ~3637.00, spread 25pts).

Gate: POST /order|close|modify require `DRY_RUN=false` AND terminal `trade_allowed`.
Symbol single source: `MT5_SYMBOL=XAUUSD.s` from .env — bridge must not re-lookup differently.

Endpoints: GET /health /tick /rates /positions /orders /symbol-info /account-info
POST /order /close /modify (all platform-filtered by magic 37571431 on reads).

> Original handoff files were not present in this repo checkout (only .gitignore
> at base commit). Paste any differing details here / in mt5-bridge-context.json
> and reconcile before Monday live flip.
