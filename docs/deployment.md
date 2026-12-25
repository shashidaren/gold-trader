# Deployment — pull to server + systemd service

Repo on the trader host lives at `/opt/gold-trader/app`, real secrets at
`/opt/gold-trader/.env` (chmod 600, outside Git), runtime data in
`/opt/gold-trader/data/`. Defaults are holiday-safe:
`DRY_RUN=true`, `TRADING_ENABLED=false` — dashboard/bridge services below
also hard-set those in the unit, so a restart can never go live by accident.

## 1. Pull / first clone on the server
```bash
sudo mkdir -p /opt/gold-trader/app /opt/gold-trader/data
sudo git clone https://github.com/shashidaren/gold-trader.git /opt/gold-trader/app
# (if already cloned:) cd /opt/gold-trader/app && git pull origin main
cp /opt/gold-trader/app/.env.example /opt/gold-trader/.env   # then fill secrets, chmod 600
# .env comments on their OWN lines only. Set TELEGRAM_*, DASHBOARD_AUTH_TOKEN there.
chmod 600 /opt/gold-trader/.env

cd /opt/gold-trader/app
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
./venv/bin/python -m pytest tests/ -q    # expect 26 passed
```

## 2. Install the services
```bash
sudo cp deploy/gold-trader-bridge.service deploy/gold-trader-dashboard.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now gold-trader-bridge.service gold-trader-dashboard.service
sudo systemctl status gold-trader-bridge gold-trader-dashboard --no-pager
curl -s 127.0.0.1:5001/health   # bridge (mock unless switched, see §4)
curl -s 127.0.0.1:8000/api/health
```
Note: the units' `Environment=DRY_RUN=true` lines override `.env` for these
two keys — planned on purpose. To go live Monday you must edit BOTH the unit
(and re-run daemon-reload) and `.env`. That friction is intentional.

## 3. Phone access (never expose 8000 raw)
```bash
ssh -L 8000:127.0.0.1:8000 root@trader   # from phone/laptop SSH client
# then open http://127.0.0.1:8000  in the phone browser
```
Firewall/LAN: keep `APP_HOST=127.0.0.1`. Only use a reverse proxy if you also
set `DASHBOARD_AUTH_TOKEN` in `.env`.

## 4. Monday live switch (checklist — do NOT rush)
0. **Mandatory pre-change gate — run this before ANY further change**
   (code pull, systemd/unit edits, `.env` edits, Monday switch), and again
   after the change. Read-only: never edits `.env`, never restarts, never
   orders. It reports actual results for env posture/permissions, systemd
   services + dashboard bind, bridge health and XAUUSD.s spec drift,
   tick/spread/ATR, scoped positions, manager/breaker state, macro,
   Telegram config, and known-issue code scans (B1/B2):
   ```bash
   cd /opt/gold-trader/app
   ./deploy/server-check.sh --run-tests --telegram-test --probe-order-gate
   # exit 0 = no FAILs; [WARN] items are the pre-Monday wiring notes
   # (.env secrets are only ever shown as SET/empty, never printed)
   ```
   Proceed only with **0 FAILs** (document any [WARN] you consciously accept).
   Known actual result 2026-12-25: the trader dashboard was bound to its LAN
   IP (`192.168.0.152:8000`) with no auth token — loopback checks fail and
   the bind itself is a [FAIL] in §2. Fix: rebind to `127.0.0.1` + SSH tunnel
   (recommended), or keep LAN only *after* the B1 auth fix and a set token.
   Both scripts autodetect a LAN bind so checks still run either way.
1. MT5 open, markets live, `term_trade_allowed=True`, XAUUSD.s spec unchanged.
2. MT5 History: confirm real `.s` commission/swap → update
   `EST_COMM_PER_LOT_SIDE_USD` / `EST_SWAP_USD_PER_LOT_DAY` in `.env`
   (0.00 if spread-only).
3. Paper-test Wine bridge: swap bridge `ExecStart` to the commented Wine line
   in `gold-trader-bridge.service` (adjust python.exe path), `MOCK_BRIDGE=0`.
4. Only then: `DRY_RUN=false`, `TRADING_ENABLED=true` in `.env` **and** remove/
   flip the hard `Environment=` overrides in both units, `daemon-reload`, restart.
5. First arm is tiny (0.01, max 3) — watch bridge logs + dashboard P&L vs MT5.

## 5. Day-to-day
```bash
# Update + test + restart in one step (recommended):
cd /opt/gold-trader/app && ./deploy/update.sh
#   ./deploy/update.sh arena/<branch>   # test a branch before merging to main
#   ./deploy/update.sh --no-restart     # pull + run tests only
#   ./deploy/update.sh --force          # skip confirmation prompts
# The script: refuses dirty trees, asks before restarting a LIVE engine or
# an ACTIVE_GRID (restart is safe — state persists, reconcile adopts live
# magic-scoped positions, never auto-closes), runs the test suite and rolls
# back on failure, restarts bridge then dashboard, prints health + posture.
# It NEVER touches /opt/gold-trader/.env or the DRY_RUN/TRADING_ENABLED
# overrides in the units.

sudo systemctl restart gold-trader-dashboard gold-trader-bridge
journalctl -u gold-trader-dashboard -u gold-trader-bridge -f
cd /opt/gold-trader/app && git pull origin main && sudo systemctl restart gold-trader-bridge gold-trader-dashboard
curl -s -X POST 127.0.0.1:5001/order -d '{"symbol":"XAUUSD.s","volume":0.01,"type":"BUY"}' -H 'Content-Type: application/json'
# expect 403 while DRY_RUN=true — that's the safety gate working.
```

## 6. Troubleshooting
- Dashboard down but bridge up: `curl 127.0.0.1:8000/api/health`, check
  `/opt/gold-trader/data/engine_state.json` exists/writable.
- Bridge 500 / MT5 errors: usually Wine/MT5 not logged in — check DISPLAY=:1
  session, then `mt5_disconnected` alert should fire on Telegram.
- `STALE` macro banner: fail-safe for entries only; check MACRO_CACHE_PATH.
