# Verification — 2026-12-25 (DRY_RUN + mock bridge)

> **Verdict: core grid-manager lifecycle VERIFIED end-to-end. NOT live-ready yet.**
> Two Monday blockers (LAN auth scope, bridge `/close` direction) + one risk-semantics
> decision (daily cap) + Telegram/macro wiring gaps below. Safety posture held
> throughout: `DRY_RUN=true`, `TRADING_ENABLED=false`, mock bridge — no live orders.

## 1. Test suite — ✅ 26 passed
Fresh venv (`pip install -r requirements.txt && pytest tests/ -v`): **26 passed, 1 warning**.
Groups: risk math T1–T7 (margin/spread/stale/fees/ATR/macro/holiday watchdog),
grid-manager lifecycle incl. the exact SELL 3661–3667 run, asymmetric gates,
basket/daily caps, pause/stop, live-mode `sl=0` payloads, startup reconcile
adoption + drift, and the full HTTP arm flow via `TestClient`.

## 2. Live HTTP replay — SELL RANGE 3661–3667 (mock bridge :5001 + dashboard :8000)
Real processes, real HTTP (mock price semantics: bid = price − 0.10, ask = price + 0.15):

| Step | Result |
|---|---|
| Preview @ live bid 3636.90 (outside) | `in_range=false`, `projected_entry_only=true`, entry shown 3661.00 labelled *"projected first-touch … NOT a clamped entry"*; `sl_mode=basket`, **`sl_price=null`** ✅ preview honesty |
| Arm without `confirm` | refused ✅ |
| Arm @ 3637 and @ 3675 (above range) | `WAITING_FOR_RANGE` banner *"price … outside [3661.00, 3667.00] … never chase / never clamp"*, **0 paper positions** ✅ |
| Bid → 3661.00 | L1 filled @ 3661.00, ticket −1001, `sl=None` ✅ |
| Bid → 3664.00 (+$3.00 step) | L2 filled, `sl=None` ✅ |
| Tick age 60s @ L3 trigger | L3 **blocked**, banner `🚧 Stale tick (60.0s > 10s) — new entries blocked` ✅ |
| Spread 150pts @ L3 trigger | L3 **blocked**, banner `🚧 Spread 150pts > max 50pts …` ✅ |
| Fresh tick, bid → 3667.00 | L3 filled @ 3667.00 (top of user range), all `sl=None` — **no per-leg SL in grid mode** ✅ |
| TP1 (ask → TP1−0.50) | **Oldest leg (−1001) closed first** (+$1.06 realized); remainder SL set to BE+fees 3665.22 ✅ |
| TP2 (ask → TP2−0.50) | Next leg (−1002) closed; final leg trail SL 3662.91 engaged (1.5×ATR = 1.80) ✅ |
| Ask pushed through trail SL | Final leg closed, grid complete → `IDLE`, **total realized +$6.81** ✅ |
| Re-arm, L1, adverse +$30 spike | **Basket SL $25 fired** (realized −$27.48); daily went +6.81 → −20.67, breaker correctly *not* tripped (>$25 cumulative) ✅ |
| Direct `POST :5001/order` in DRY_RUN | **403 blocked** ✅ bridge gate |
| Real dashboard restart mid-grid | Paper position + `ACTIVE_GRID` survived (state persisted); startup reconcile ran, scope `XAUUSD.s / 37571431` ✅ (see minor #6) |
| `/api/macro` | `STALE / fail_safe` — no cache, static fallback dates are Jan-2026 (see M1) |

Unit tests additionally prove the protective side of the asymmetric gates
(TP1 fires under 150pt spread; Basket SL fires on a stale tick), strict
symbol/magic scoping with foreign positions seeded (adopted 2 ours, untouched
2 foreign, **zero auto-closes**), and live-mode order payloads (`sl=0.0`,
magic `37571431`) with BE-shift via `/modify`.

## 3. Findings (severity order)

### 🔴 B1 — Dashboard token auth does NOT cover LAN exposure
Proven live with `DASHBOARD_AUTH_TOKEN` set on a test instance:
`/api/health` → 401 without token / 200 with ✅, **but** `POST /control/pause-entries`
→ **200 unauthenticated** (toggled pause), `WS /ws/live` → **101 accepted**
unauthenticated (streams positions), and the frontend has **zero token handling**
(`app/static/app.js` never sends `x-auth-token`) so enabling a token breaks the UI.
Middleware only guards paths starting `/api` (`app/main.py`).
**Safe today only because systemd binds 127.0.0.1 + SSH tunnel.** Before any
LAN/reverse-proxy exposure: guard `/control/*` + `/ws/live`, add token entry/storage
in the UI, constant-time compare.`/control/stop-all` unauthenticated could close
live magic-scoped positions — treat as critical if port 8000 is ever routable.

### 🔴 B2 — Real bridge `/close` always sends SELL @ price 0.0
`bridge/mt5_bridge.py:293` hard-codes `ORDER_TYPE_SELL, price: 0.0`. Closing a
**SELL** position needs a BUY deal at the ask — live SELL-grid partials/Basket SL
would fail or misfire. The manager sends only `{ticket, volume}`, so the bridge
must infer the opposite type from the position and use `symbol_info_tick` price.
Must be fixed and demo/paper-tested (both BUY and SELL closes) before Monday live.
(`/modify` also sends `tp=0.0` — acceptable since TPs are manager-side, note only.)

### 🟠 D1 — Daily Loss Cap is realized-only; a day can lose ~$49
`_check_daily_cap` judges realized P&L only, per its docstring/tests. Demonstrated:
day already −$20.00, one L1 basket SL → daily **−$49.29**, breaker trips only after.
If "$25 daily cap" means max day loss $25 total, fix: trip on
`daily_pnl + floating_net ≤ −25` (close basket). **Decision needed Monday** —
current behaviour is internally consistent but wider than the plain-English cap.

### 🟠 T1 — Telegram: unset here (graceful), wiring incomplete on trader too
- This env: no token/chat → every alert logs `Telegram not configured; dropping …`
  and returns False, engine unaffected ✅.
- `Watchdog.check_health()` / `check_tick()` are **never called anywhere** → the
  handoff alert rules (`mt5_init_failed`, `mt5_disconnected`, `tick_stale`,
  `symbol_spec_drift`, single `RECOVERED`) never fire.
- Manager `_event()` forwards *every* event type (`armed`, `layer_filled`, …) to
  `watchdog.alert` with 300s/type cooldown — once a token is set expect noisy,
  mismatched alerts (and a duplicate `basket_sl` event per basket close).
  Map events → the 5 handoff alert types (+ `circuit_breaker_tripped`) before relying on it.
- Setup on trader (not yet done): BotFather `/newbot` → token; message the bot,
  then `curl https://api.telegram.org/bot<TOKEN>/getUpdates` → `chat.id`;
  put both in `/opt/gold-trader/.env` (chmod 600), send one test message,
  confirm trader can reach `api.telegram.org:443`.

### 🟠 M1 — Macro is display-only STALE, despite docs saying "fail-safe gate"
No poller/writer exists for `calendar_cache.json` (`MACRO_POLL_INTERVAL_S` is
config-only), the static fallback watchlist is all Jan-2026 (past) → banner is
permanently `STALE` (verified over HTTP), and `_entry_block_reason` never checks
macro status. Either wire a real calendar source + entry gate, or consciously
accept "warn-only display, STALE forever" for Monday.

### 🟡 Minor
1. Preview `ok` can be true while disarmed/closed: `market_open=True` and
   `trading_enabled=True` are hard-coded in `_preview_logic` (`api.py:89-90`,
   comment acknowledges). The in-range/projected honesty and sl fields are correct.
2. Dashboard TP1/TP2 snapshot lags ~1 tick after an L2/L3 fill (levels recompute
   in the next tick's protective pass; no trading impact, display only).
3. Trail exit closes via the SL-enforcement path (`sl_hit`/`sl_exit` events,
   `why="all positions closed"`) rather than `atr_trail_exit` — cosmetic.
4. Duplicate `basket_sl` event (`_realize` + `_protect` both emit).
5. `deploy/update.sh` health checks (`/api/health`, `/api/manager`) will 401 if a
   token is ever set — add the header there when B1 is fixed.
6. Dry-run restart reconcile reports false drift (`armed but no live positions`)
   because it counts bridge-live positions, not paper ones; management correctly
   resumes. Cosmetic, but don't panic at the banner.
7. `APP_HOST` in `.env` is not wired to the uvicorn bind (systemd hard-codes
   127.0.0.1 — safe, just don't rely on the env var to expose it).

## 4. Monday live-switch checklist (updated)
- [ ] **B2**: fix bridge `/close` (opposite deal type + tick price); paper-test
      `/order`, `/close` (BUY *and* SELL), `/modify` on demo first
- [ ] **B1 decision**: keep 127.0.0.1 + SSH tunnel only (recommended v1), or fix
      token coverage + UI token entry before any LAN/proxy exposure
- [ ] **D1 decision**: realized-only daily cap (current) vs floating-inclusive $25
- [ ] MT5 open, markets live, `term_trade_allowed=True`; verify `XAUUSD.s` spec
      unchanged (digits 2, contract 100, stops 20, filling 2, vol 0.01–100)
- [ ] MT5 History: confirm real `.s` commission/swap → set
      `EST_COMM_PER_LOT_SIDE_USD` / `EST_SWAP_USD_PER_LOT_DAY` (0.00 if spread-only)
- [ ] **T1**: BotFather token + chat id in `/opt/gold-trader/.env` (600), test
      message received; wire `check_health`/`check_tick` loop + alert-type mapping
- [ ] **M1**: real macro calendar source + cache writer, or accept STALE display-only
- [ ] Confirm rollover break hours + 2027 holidays in `watchdog.py`
- [ ] Tune ATR/grid-step vs live M5 ranges; confirm typical open spread ≤ 50pts
- [ ] Backup `engine_state.json`; swap bridge `ExecStart` to Wine Python,
      `MOCK_BRIDGE=0` (see `deploy/gold-trader-bridge.service` comments)
- [ ] Only then: `DRY_RUN=false`, `TRADING_ENABLED=true` in `.env` **and** flip the
      hard `Environment=` overrides in both systemd units, `daemon-reload`, restart
- [ ] First arm tiny (0.01 × max 3); watch dashboard P&L vs MT5 tick-for-tick;
      `/order` 403 test first while still dry-run

## 5. What exists so far (one line each)
- `src/engine/` — config (safe defaults), ATR, risk math (margin/ATR-SL/fees/BE),
  flat 3×0.01 grid planner, persisted state + reconcile, macro warnings, watchdog.
- `src/engine/manager.py` — the 1s state machine verified above
  (IDLE → WAITING_FOR_RANGE → ACTIVE_GRID → PAUSED/STOPPED, protective-first).
- `bridge/mt5_bridge.py` — Wine stdlib HTTP bridge (real MT5 or mock), 403-gated.
- `app/` — FastAPI mobile dashboard (preview/arm/pause/stop-all, scenario buttons).
- `src/alerts/telegram_notifier.py` — cooldown/MYT Telegram sender (not configured yet).
- `tests/` — 26 dry-run tests incl. T1–T7 worst/best cases. `deploy/` — systemd
  units (dry-run hard-coded) + safe `update.sh`. `docs/` — design, deployment, handoff.
