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
./venv/bin/python -m pytest tests/ -q    # expect 30 passed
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

## 3. Phone access — via https://trader.linuxconsulting.my (actual front door)
Your domain fronts the dashboard (reverse proxy/tunnel → dashboard :8000).
The uvicorn bind must match where the proxy runs:
- proxy/tunnel **on the trader** → bind `127.0.0.1`, proxy targets `http://127.0.0.1:8000` (LAN bind not needed)
- proxy **elsewhere** (router/other host forwards domain → trader LAN IP) → LAN bind is expected; firewall-restrict :8000 to the proxy source if possible, and never port-forward :8000 itself

Either way the domain is a **public front door**. Before Monday live, auth
must cover *every* path, in this order of speed:
1. **Proxy-level auth** (Cloudflare Access, or nginx/Caddy basic auth) —
   fastest containment; covers `/control/*` and `/ws/live` too. Recommended.
2. **App token auth (B1 fixed in code)** — middleware is now default-deny:
   with `DASHBOARD_PASSWORD` (browser login page) and/or `DASHBOARD_AUTH_TOKEN`
   (scripts) set in `.env` (+ dashboard restart), every
   path except the page shell, `/login`, `/logout`, `/static/*` and
   `/healthz` requires a credential: either an HttpOnly session cookie
   from the password login page, or the token (`x-auth-token` header /
   Bearer / `?token=` for `/ws/live`). Nothing is stored in
   localStorage and there is no browser prompt.
   Keep proxy auth too if your front door offers it (defence in depth).

Identify the front door on the trader:
```bash
ss -ltnp | grep -E ':(80|443|8000) '
ps aux | grep -E 'nginx|caddy|cloudflared|traefik' | grep -v grep
dig +short trader.linuxconsulting.my
```
Probe it from the checklist (section 4f; 401/403/redirect = auth layer
present, unauthenticated 200 = FAIL):
```bash
DASH_PUBLIC_URL=https://trader.linuxconsulting.my ./deploy/server-check.sh
# or add DASH_PUBLIC_URL=https://trader.linuxconsulting.my to /opt/gold-trader/.env
```
Fallback access (never expose 8000 raw beyond the proxy above):
```bash
ssh -L 8000:127.0.0.1:8000 root@trader   # then http://127.0.0.1:8000 in the phone browser
```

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
   Known actual results 2026-12-25 (trader): first run found the dashboard
   bound to its LAN IP (`192.168.0.152:8000`) with no token (bind FAIL,
   loopback checks 000); after rebinding the unit to `--host 127.0.0.1` the
   gate passes **25 PASS / 0 FAIL** (Telegram live test OK, 26 tests OK).
   §4f public probe from the host returned HTTP 000 (hairpin-DNS — the
   trader cannot reach its own public domain), so the front-door topology
   still needs confirming from outside the LAN: if the proxy is external
   it must reach a LAN bind, if it runs on the trader loopback is correct.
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
