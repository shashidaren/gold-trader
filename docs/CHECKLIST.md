# Gold Trader — Master Checklist & Session Handoff

_Updated: 2026-12-25 (evening MYT). Read this first in any new session, together
with `docs/verification-2026-12-25.md`. **Do not trust any status below without
re-running the gate** — this file records evidence *as observed*, plus open items
that are explicitly unverified._

## 0. How we work from now on (standing rules)

1. **One step at a time on the server.** One command block, paste the *full*
   output, confirm, then the next step. No batch-pasting many commands (it caused
   scrolled-off evidence and prompt-consumption confusion).
2. **Mandatory gate before AND after every change:**
   `./deploy/server-check.sh --run-tests --telegram-test --probe-order-gate`
   Proceed only with **0 FAILs**. Document any [WARN] consciously accepted.
3. **Never paste secrets in chat** — `.env` values, tokens, chat IDs. The
   checklist only ever prints `SET`/`empty`. If a value must be viewed, view it
   on the server terminal only.
4. **Type commands manually** if copy-paste from chat mangles them (observed:
   paths turned into markdown links). Stay in `/opt/gold-trader/app`.
5. Code changes: sandbox → tests → commit/push branch → server pull
   (`./deploy/update.sh arena/935ca714-gold-trader [--no-restart]`, or manual
   `git fetch` + `git merge --ff-only` fallback) → restart only what's needed →
   gate again.

## 1. Current actual state (server `trader`, last verified)

| Item | State | Evidence |
|---|---|---|
| Branch / HEAD (server) | `arena/935ca714-gold-trader` @ `9548952` | `git log` on server after manual ff-merge |
| Safety posture | `DRY_RUN=true`, `TRADING_ENABLED=false`, **mock bridge**, `term_trade_allowed=False` | `.env` + bridge `/health` |
| Account (mock) | PUPrime-Live 4 - Hedge, balance/margin `283.35`, lev 500 | bridge health |
| Services | bridge + dashboard `active (enabled)` | server-check §2 |
| Dashboard bind | **`192.168.0.152:8000`** (LAN, in installed unit `ExecStart`) | `systemctl cat`, `ss` — needed by external front door, see §3 P0-2 |
| `APP_HOST` in `.env` | `127.0.0.1` — **informational only, misleading**; actual bind is uvicorn `--host` | server-check §1 |
| Auth token | **SET** in `/opt/gold-trader/.env` (value known only on server) | grep count = 1, server-check §1 |
| B1 code deployed | ✅ dashboard restarted on B1 code; server curl `/api/health` (no header) → `{"error":"unauthorized"}` | step-3 curls after restart |
| Frontend token acceptance | ❓ **UNVERIFIED — header shows `undefined`** (see §3 P0-1) | user screenshot/text |
| Tests (server) | **30 passed** at `9548952` *with* token in `.env` | manual pytest run |
| Telegram | configured; live test **sent OK** (`@Systematic_trade_bot`) ×3 runs | server-check §5 |
| Front door | `trade.linuxconsulting.my` given by user; screenshot shows `http://trader.linuxconsulting.my` ("Not secure") — **topology unresolved** (§3 P0-2) | user input + screenshot |
| State file | `/opt/gold-trader/data/engine_state.json` fresh | server-check §4e |

Commit history this session: `514ea9a` (start) → `35e7008` server-check script →
`dea8120` LAN-bind autodetect + mandatory gate → `50a0914` public-URL probe →
`c7adb49` sed-delimiter fix → `0af1631` **B1 auth fix** → `2bd8993` test token
isolation → `9548952` update.sh `set -e` hardening → this checklist.

## 2. Verified working (evidence-based, not assumed)

- **Test suite 30/30** in sandbox *and* on server, with and without env token
  (token-isolation conftest). Covers T1–T7 risk cases + full grid lifecycle.
- **Grid lifecycle** (unit + live HTTP replay, SELL 3661–3667): preview honesty
  (no clamped entry), `WAITING_FOR_RANGE` banner (below *and* above range),
  L1/L2/L3 inside range only, **no per-leg SL in grid mode**, TP1 oldest-leg-first
  partial + BE+fees shift (3665.22 in replay), TP2 + 1.5×ATR trail, trail exit
  realized **+$6.81**; adverse spike → **Basket SL $25**; spread-150/stale-60s
  block entries while protective exits still fire; pause/stop-all semantics.
- **Strict scoping**: only `XAUUSD.s` + magic `37571431` adopted/touched; foreign
  positions untouched; startup reconcile never auto-closes; dry-run grid survives
  a real dashboard restart.
- **Bridge gate**: `POST :5001/order` under `DRY_RUN=true` → **403** (also the
  server-check `--probe-order-gate` PASS on server).
- **B1 auth (server-side)**: `/` public 200, `/api/health` 401 without token;
  sandbox live checks: `/control/pause` 401→200 with header, WS 403→101 with
  `?token=`. Frontend prompt appears (screenshot) — token *acceptance* pending (§3).
- **Telegram transport**: real `sendMessage_ok=True` from the trader, repeatedly.
- **Symbol spec on server** matches locked values (digits 2, contract 100,
  stops 20, filling 2, vol 0.01/0.01) — no drift.
- **update.sh**: pulls, tests-first with rollback, posture prompts — *now hardened*
  so autodetect failures can't kill it (the bug that froze the server at `50a0914`).

## 3. Open issues — prioritized (do these in order, one at a time)

### P0-1 · Frontend header shows `undefined` (token not accepted in browser)
Screenshot shows `DRY_RUN=undefined · TRADING_ENABLED=undefined · undefined · magic undefined`
and `Grid: IDLE`. Meaning: `/api/*` still returns the 401 body
(`{"error":"unauthorized"}` has no `dry_run` fields → JS prints `undefined`).
The engine/dashboard are healthy (server curls prove it); the browser has not
successfully presented/stored the token yet (wrong entry, cancelled prompt →
session-dismissed, or stale localStorage).
**First diagnostic (server, discriminates backend vs browser):**
```bash
TOK=$(grep '^DASHBOARD_AUTH_TOKEN=' /opt/gold-trader/.env | cut -d= -f2-); curl -s -H "x-auth-token: $TOK" http://192.168.0.152:8000/api/health; echo; unset TOK
```
- Returns JSON **with** `dry_run` → backend token fine; browser-side only.
  Fix: in that browser, clear the stored token (DevTools → Application →
  Local Storage → delete `goldTraderToken`, or clear site data for the origin),
  reload, re-enter carefully (no stray spaces), confirm header fills with values.
- Still `unauthorized` → running process token ≠ `.env` (restart didn't pick it
  up, or trailing whitespace/CR in the line). Stop and report; do not edit blindly.
**Code fix candidate (next change, after diagnosis):** `app/static/app.js` —
on persistent 401 after retry, clear the stored token and reset the prompt
dismissal; render a clear `UNAUTHORIZED — check token` banner instead of
`undefined` values in `refresh()`/`renderManager()`.

### P0-2 · Front-door topology unknown (bind + http/https)
Known: domain(s) `trade.linuxconsulting.my` / `trader.linuxconsulting.my`;
screenshot URL is `http://trader...` flagged *Not secure*; trader itself shows
**no** :80/:443 listener and no nginx/Caddy/cloudflared process; dashboard is
reached over the LAN bind (journal showed clients `192.168.0.101`/`.114` — which
devices are phone vs proxy is unconfirmed). §4f probe from the trader returns
`000` (hairpin-DNS — inconclusive, not proof either way).
**Diagnostics (from server + from a phone on mobile data):**
```bash
ss -ltnp | grep -E ':(80|443|8000) '
ps aux | grep -E 'nginx|caddy|cloudflared|traefik' | grep -v grep
getent hosts trade.linuxconsulting.my; getent hosts trader.linuxconsulting.my
curl -sI https://trade.linuxconsulting.my/ | head -15   # also try http://trader...
```
Decide: proxy location (on-trader → loopback bind + retarget upstream works;
external → LAN bind stays + firewall-to-proxy-IP and/or proxy auth). Resolve
http-vs-https hostnames; a public `http://` control panel must not survive to
Monday — even with the app token, prefer HTTPS at the proxy.

### P0-3 · B2 — bridge `/close` hard-codes SELL (Monday blocker)
`bridge/mt5_bridge.py` real-MT5 `/close` always sends `ORDER_TYPE_SELL` @ price
`0.0` (server-check §6 WARNs this). Closing a live SELL needs a BUY deal at ask.
Fix: bridge must look up the position type and send the opposite deal at the
tick price. **Demo/paper-test BUY and SELL closes (and `/modify`) before live.**
Manager `/close` payload is only `{ticket, volume}` — bridge must infer direction.

### P1 · Risk-semantics decision — Daily Loss Cap is realized-only
`_check_daily_cap` judges realized P&L only. Demonstrated: day at −$20.00 + one
basket SL → realized **−$49.29** before breaker trips. If "$25 cap" means max
day loss, change to trip on `daily + floating ≤ −25`. **Needs explicit decision.**

### P1 · T1 — Telegram wiring incomplete (transport works!)
`Watchdog.check_health()`/`check_tick()` have **no callers** → `mt5_init_failed`/
`mt5_disconnected`/`tick_stale`/`symbol_spec_drift`/single `RECOVERED` never fire.
Manager `_event()` forwards *every* event type to Telegram (300s/type cooldown) —
once events flow it'll be noisy and mismapped vs the handoff alert rules; also a
duplicate `basket_sl` event per basket close. Wire the health loop + map events
to the handoff types (+ `circuit_breaker_tripped`) before relying on alerts.

### P1 · M1 — Macro is display-only STALE
No poller writes `calendar_cache.json`; static fallback dates are Jan-2026 →
permanently `STALE` (verified). Entries are **not** actually macro-gated despite
docstrings. Wire a real calendar source + gate, or consciously accept display-only.

### P2 · Minor / cosmetic (verified observations)
- Preview `ok` can be true while disarmed: `market_open=True`,
  `trading_enabled=True` hard-coded in `_preview_logic` (`app/routers/api.py`).
  In-range/projected and `sl_price=null` honesty are correct.
- TP/BE snapshot lags ~1 tick after L2/L3 fills (display only; protective pass
  recomputes before acting).
- Trail exit closes via SL-enforcement path (`sl_hit`, why=`all positions
  closed`) instead of `atr_trail_exit` — cosmetic.
- Dry-run restart reconcile reports false drift (counts live, not paper) —
  management resumes correctly; don't panic at the banner.
- `APP_HOST` env is informational only; actual bind = uvicorn `--host`.

## 4. Monday live-switch checklist (condensed — full version in verification §4)

- [ ] P0-1 frontend token acceptance proven (header shows real values on phone)
- [ ] P0-2 front door decided + HTTPS + auth (proxy and/or app token) proven externally
- [ ] P0-3 bridge `/close` (+`/modify`) fixed and demo-tested both directions
- [ ] P1 daily-cap semantics decided (realized-only vs floating-inclusive)
- [ ] MT5 open, `term_trade_allowed=True`, spec re-verified (§3b PASS expected)
- [ ] Real commission/swap from MT5 History → `EST_*` in `.env`
- [ ] Telegram: wiring (T1) done; test messages received for each alert type
- [ ] Macro decision (M1); rollover hours + 2027 holidays in `watchdog.py`
- [ ] Gate on server: **0 FAILs** (one command at a time, full output pasted)
- [ ] Backup state; Wine bridge `ExecStart`, `MOCK_BRIDGE=0` (unit comments)
- [ ] Flip `DRY_RUN=false`/`TRADING_ENABLED=true` in `.env` **and** both units,
      `daemon-reload`, restart — only now
- [ ] First arm tiny (0.01×3); watch dashboard vs MT5 tick-for-tick

## 5. Command cheat sheet (server)

```bash
# Gate (before + after EVERY change):
DASH_PUBLIC_URL=https://trade.linuxconsulting.my ./deploy/server-check.sh --run-tests --telegram-test --probe-order-gate
# Pull code:  ./deploy/update.sh arena/935ca714-gold-trader [--no-restart]
# Fallback pull (proven): git fetch origin && git merge --ff-only origin/arena/935ca714-gold-trader
# Tests only: ./venv/bin/python -m pytest tests/ -q     (30 passed)
# Restart dashboard only: sudo systemctl restart gold-trader-dashboard
# Logs: journalctl -u gold-trader-dashboard -n 30 --no-pager
# Never print .env secrets: checklist masks them; grep -c '^KEY=.' file only counts.
```

## 6. Next session — first steps (stop and report after each)

1. Read this file + `docs/verification-2026-12-25.md`; confirm branch/HEAD.
2. Server: P0-1 curl-with-header diagnostic; report which branch of the decision tree.
3. Browser: clear `goldTraderToken`, reload, re-enter token; confirm header shows
   `DRY_RUN=true · TRADING_ENABLED=false · XAUUSD.s · magic 37571431`.
4. Server: full gate run (§5 first line), paste summary — expect 0 FAILs to proceed.
5. P0-2 diagnostics (§3) from server **and** outside the LAN; decide front door.
6. Only then: B2 fix as the next code change (gate → change → 30+ tests → push → gate).
