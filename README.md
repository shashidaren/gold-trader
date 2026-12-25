# Gold Trader — XAUUSD.s Range-Grid Dashboard + MT5 Wine Bridge

Human-in-the-loop: you enter the signal range, preview risk, click BUY/SELL to arm.
After arming, the system manages the flat grid (0.01×3 max, no martingale) with
ATR SL/TP, fee-adjusted breakeven, basket/daily caps, macro warnings, and Telegram alerts.
Strictly magic `37571431`. Never auto-closes on news. Never blind-entries.

## Quick start (dry-run, markets closed)
```bash
pip install -r requirements.txt
cp .env.example .env   # on trader: /opt/gold-trader/.env chmod 600, no secrets in git
# Terminal 1 — mock bridge (simulation):
MOCK_BRIDGE=1 DRY_RUN=true python3 bridge/mt5_bridge.py        # :5001
# Terminal 2 — dashboard:
DRY_RUN=true TRADING_ENABLED=false python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# Phone: ssh -L 8000:127.0.0.1:8000 root@trader  →  http://127.0.0.1:8000
python3 -m pytest tests/ -q   # T1–T7 mock worst/best cases
```

## Layout
- `src/engine/` config·atr·risk·grid·state·macro·watchdog
- `src/alerts/telegram_notifier.py` reused with MYT timestamps + cooldowns
- `src/bridge_client.py` engine→bridge HTTP client
- `bridge/mt5_bridge.py` Wine-side stdlib HTTP bridge (real MT5 or `MOCK_BRIDGE=1`)
- `app/` FastAPI dashboard (mobile UI, `/api/*`, `WS /ws/live`, pause/stop-all)
- `tests/` T1–T7 + `tests/mocks/mock_bridge.py`
- `docs/design-proposal.md` final spec + Monday tuning checklist

## Server deployment (systemd)
See `docs/deployment.md`: clone/pull into `/opt/gold-trader/app`, create the
600-perm `/opt/gold-trader/.env`, venv + `pip install -r requirements.txt`,
then `cp deploy/*.service /etc/systemd/system/` + `systemctl enable --now
gold-trader-bridge gold-trader-dashboard`. Services default to dry-run mock
(hard `DRY_RUN=true` override) — Monday live switch checklist is in the doc.

See `.env.example` for every key. Safety defaults: `DRY_RUN=true`,
`TRADING_ENABLED=false`. Live orders require both flipped **and**
`term_trade_allowed=True` in MT5 — bridge returns 403 otherwise.
