# Gold Trader — Master Checklist & Session Handoff

_Updated: 2026-12-25 (evening MYT). Read this first in any new session, together
with `docs/verification-2026-12-25.md` and **`docs/BASELINE.md`** (the fixed
gate baseline + comparison rules + change log). **Do not trust any status below
without re-running the gate** — this file records evidence *as observed*, plus
open items that are explicitly unverified._

## 0. How we work from now on (standing rules)

1. **One step at a time on the server.** One command block, paste the *full*
   output, confirm, then the next step. No batch-pasting many commands (it caused
   scrolled-off evidence and prompt-consumption confusion).
2. **Mandatory gate before AND after every change:**
   `./deploy/server-check.sh --run-tests --telegram-test --probe-order-gate`
   Proceed only with **0 FAILs**. Document any [WARN] consciously accepted.
   Compare against `docs/BASELINE.md` §2/§3: **stop** on any PASS→WARN,
   PASS/WARN→FAIL, or a pytest count that drops. Totals alone are not enough —
   diff the per-check lines.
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
| Branch / HEAD (server) | `main` @ `3ee2422` (clean tree) — compare §0 content, not the hash | server-check §0, gate 2026-12-25 20:45 MYT |
| `main` contains B2 + password login | ✅ B2 = PR #4 `cf615d4`; password login = PR #7 `3ee2422` (20:42 MYT) | `gh pr view 7`, `git log origin/main` |
| Gate baseline | server `PASS=27 WARN=4 FAIL=0`, **52 tests** (20:45 MYT) | `docs/BASELINE.md` §2 — previous: 27/4/0 @ 39 tests, 26/5/0 @ 30 tests |
| B2 at runtime | ✅ merged **and** the bridge was restarted at 20:45 — the new `/close` is the code running now | `update.sh` output, 20:45 MYT |
| Safety posture | `DRY_RUN=true`, `TRADING_ENABLED=false`, **mock bridge**, `term_trade_allowed=False` | `.env` + bridge `/health` |
| Account (mock) | PUPrime-Live 4 - Hedge, balance/margin `283.35`, lev 500 | bridge health |
| Services | bridge + dashboard `active (enabled)` | server-check §2 |
| Dashboard bind | **`192.168.0.152:8000`** (LAN, in installed unit `ExecStart`) | `systemctl cat`, `ss` — needed by external front door, see §3 P0-2 |
| `APP_HOST` in `.env` | `127.0.0.1` — **informational only, misleading**; actual bind is uvicorn `--host` | server-check §1 |
| Browser auth | **password login + HttpOnly session cookie** (`DASHBOARD_PASSWORD`); token kept for scripts | `app/auth.py`, server-check §1/§6 |
| Server credential | `DASHBOARD_PASSWORD` **SET** (token no longer needed); sessions in-memory, 720 h | server-check §1 (`…is SET (browser login…)`) |
| B1 code deployed | ✅ dashboard restarted on B1 code; server curl `/api/health` (no header) → `{"error":"unauthorized"}` | step-3 curls after restart |
| Browser sign-in | ✅ **VERIFIED** — user reports the header renders `DRY_RUN=true · TRADING_ENABLED=false · XAUUSD.s · magic 37571431` (2026-12-25, ~20:55 MYT). Device/browser not recorded — confirm phone separately. | user report; PR #7 |
| Tests (server) | **52 passed** at `3ee2422` | server-check §8 + update.sh pre-flight, 20:45 MYT |
| Telegram | configured; live test **sent OK** (`@Systematic_trade_bot`) ×3 runs | server-check §5 |
| Front door | `https://trader.linuxconsulting.my/` — **confirmed** from phone on mobile data (padlock, login page). Cloudflare-proxied, tunnel to `192.168.0.152:8000`. Public auth: `/api/health`, `/control/stop-all`, `/ws/live` → 401. `trade.linuxconsulting.my` does **not** resolve (not published). | 2026-12-25 phone + server curl/getent (§3 P0-2) |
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

### P0-1 · Browser auth — **✅ replaced: password login + session cookie**
What the screenshots showed (`DRY_RUN=undefined`, prompt every second, text
vanishing) had two causes in `app/static/app.js`: a rejected token neither
cleared itself nor set the "don't nag" flag, so each 1 s poll re-opened the
`prompt()`; and `refresh()` overwrote the header/banner with `undefined`
whenever the body was `{"error":"unauthorized"}`.

**Now (branch `arena/a40fd9c4-gold-trader`):**
- `DASHBOARD_PASSWORD` → `GET /` serves a **login page**; `POST /login` sets an
  **HttpOnly, SameSite=lax session cookie** (`DASHBOARD_SESSION_HOURS`, default
  720 h). Nothing secret is stored in JS/localStorage; `GET /logout` clears it.
- `DASHBOARD_AUTH_TOKEN` still accepted as `x-auth-token` / `Bearer` for
  scripts and `deploy/server-check.sh` (which now also logs in with the
  password when no token is set, using a cookie jar).
- `app.js`: no `prompt()`, no `localStorage`; a 401 shows
  `🔒 Not signed in (session expired) — reload and sign in` and **stops
  polling** instead of looping.
- Brute force: 5 bad passwords → that IP is refused for 60 s (429).
- **Verified 2026-12-25 ~20:55 MYT**: after the password sign-in the header shows
  `DRY_RUN=true · TRADING_ENABLED=false · XAUUSD.s · magic 37571431` — no
  `undefined`, no repeated prompt (the old symptom pair).
- `prompt()` could not be fixed for phones (no `autocapitalize` control), which
  is why a 48-char hex token kept "working" on desktop and looping on mobile.

Set in `.env` (one is enough; both is fine):
`DASHBOARD_PASSWORD=<short, typeable>` and/or `DASHBOARD_AUTH_TOKEN=<random>`,
then `sudo systemctl restart gold-trader-dashboard`.

### P0-2 · Front door — ✅ identified: `trader.linuxconsulting.my` (http/https + Access still open)
**Resolved 2026-12-25:** `trader.linuxconsulting.my` resolves to Cloudflare; a cloudflared tunnel forwards to `192.168.0.152:8000` (tunnel host config not inspected from trader). Phone on mobile data: `https://trader.linuxconsulting.my/` shows the padlock and the login page. Cloudflare Access is **not** in front (no redirect or `CF_Authorization`). `trade.linuxconsulting.my` does not resolve. 
**Still open:** (a) confirm `http://` redirects to `https://` at Cloudflare ("Always Use HTTPS"); (b) decide whether to add Cloudflare Access as a second gate; (c) read the tunnel ingress on the cloudflared host, to confirm the target is `http://192.168.0.152:8000`; (d) record the §7-era `DASH_PUBLIC_URL` probe result.
The earlier diagnostics below are kept for reference.
Known: domain(s) `trader.linuxconsulting.my` / `trader.linuxconsulting.my`;
screenshot URL is `http://trader...` flagged *Not secure*; trader itself shows
**no** :80/:443 listener and no nginx/Caddy/cloudflared process; dashboard is
reached over the LAN bind (journal showed clients `192.168.0.101`/`.114` — which
devices are phone vs proxy is unconfirmed). §4f probe from the trader returns
`000` (hairpin-DNS — inconclusive, not proof either way).
**Diagnostics (from server + from a phone on mobile data):**
```bash
ss -ltnp | grep -E ':(80|443|8000) '
ps aux | grep -E 'nginx|caddy|cloudflared|traefik' | grep -v grep
getent hosts trader.linuxconsulting.my; getent hosts trader.linuxconsulting.my
curl -sI https://trader.linuxconsulting.my/ | head -15   # also try http://trader...
```
Decide: proxy location (on-trader → loopback bind + retarget upstream works;
external → LAN bind stays + firewall-to-proxy-IP and/or proxy auth). Resolve
http-vs-https hostnames; a public `http://` control panel must not survive to
Monday — even with the app token, prefer HTTPS at the proxy.

### P0-3 · B2 — bridge `/close` hard-codes SELL (Monday blocker) — **✅ FIXED in code, pending demo test**
`bridge/mt5_bridge.py` real-MT5 `/close` used to send `ORDER_TYPE_SELL` @ price
`0.0` (server-check §6 WARNed this). Closing a live SELL needs a BUY deal at ask.
**Fix on branch `arena/aed119f2-gold-trader` (`759a3d9`):**
- `/close` looks the ticket up in MT5 (`positions_get`), reads the position type
  and sends the **opposite** deal at the executable price — long → SELL at bid,
  short → BUY at ask — with `symbol`/`deviation`/`magic` filled in.
- It **refuses instead of guessing**: unknown ticket → `404`, unknown type /
  no tick price / zero volume → `409`, `order_send` returning `None` → `502`.
  In every one of those cases **no deal is sent**.
- Volume is clamped to the position volume, so a close can never reverse a
  position; partial closes (TP1/TP2) still work because volume < position volume.
- The `DRY_RUN`/`term_trade_allowed` gate still sits in front of it (tested).
- 9 regression tests (`tests/test_bridge_close.py`, unit + real HTTP handler);
  all 9 fail on the old code and pass on the new one. Suite 30 → 39.
**Still open:** demo/paper-test BUY **and** SELL closes (and `/modify`) against
real MT5 before live. Note `/modify` sends `tp: 0.0` when the payload has no
`tp` — correct for grid mode (no per-leg TP), but it would **clear** any TP if
one is ever set; check that when demo-testing `modify`.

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

- [x] P0-1 sign-in verified in a browser: header shows real values (2026-12-25). Remaining nit: confirm the same on the phone + that a reload does not re-prompt.
- [ ] P0-2 front door decided + HTTPS + auth (proxy and/or app token) proven externally
- [x] P0-3 bridge `/close` fixed in code (`759a3d9`, 9 tests) — pending server pull
- [ ] P0-3 **restart `gold-trader-bridge`** so the running process loads the fix, then gate
- [ ] P0-3 demo-test BUY and SELL closes (+`/modify`) against real MT5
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
DASH_PUBLIC_URL=https://trader.linuxconsulting.my ./deploy/server-check.sh --run-tests --telegram-test --probe-order-gate
# Pull code:  ./deploy/update.sh arena/935ca714-gold-trader [--no-restart]
# Fallback pull (proven): git fetch origin && git merge --ff-only origin/arena/935ca714-gold-trader
# Tests only: ./venv/bin/python -m pytest tests/ -q     (52 passed)
# Restart dashboard only: sudo systemctl restart gold-trader-dashboard
# Logs: journalctl -u gold-trader-dashboard -n 30 --no-pager
# Never print .env secrets: checklist masks them; grep -c '^KEY=.' file only counts.
```

## 6. Next session — first steps (stop and report after each)

1. Read this file + `docs/verification-2026-12-25.md` + `docs/BASELINE.md`;
   confirm branch/HEAD on the server (was `main` @ `71dd7ad` at the last gate).
2. Server: gate as-is **before** changing anything and diff it against
   `docs/BASELINE.md` §2 — expect `PASS=27 WARN=4 FAIL=0`, **52 tests**. This is
   the "did the last session break something" check; anything worse → stop.
3. ~~B2 + password login~~ **deployed 20:45 MYT**: `PASS=27 WARN=4 FAIL=0`, 52 tests.
   ~~`update.sh` posture block printed `{"error":"unauthorized"}`~~ **fixed**:
   it now sends the token or logs in with `DASHBOARD_PASSWORD` (cookie jar,
   re-login after the restart), and a rejected credential warns instead of
   showing `dry_run=None`. Note it takes effect from the run *after* the pull.
4. Server: put a dashboard credential in `.env` (`DASHBOARD_PASSWORD=...`) and restart the
   dashboard — the gate is currently FAIL because both credentials are empty.
5. Browser: open the dashboard, sign in on the login page, confirm the header shows
   `DRY_RUN=true · TRADING_ENABLED=false · XAUUSD.s · magic 37571431` and that a reload
   does not ask again (cookie). Clear the old `goldTraderToken` from localStorage once.
6. P0-2 diagnostics (§3) from server **and** outside the LAN; decide front door.
7. Demo-test B2 both directions (BUY and SELL close + `/modify`) once MT5 is open.

## 7. Server verification — branch `arena/1ae81a31-gold-trader` (2026-12-25)

Code on the branch (sandbox-verified, **not yet on the server**):
- `aff26e5` daily cap on **total** day loss (realized + floating, fee-aware); Basket SL runs before the cap; T1 watchdog wired into the manager loop.
- `e3fe7dd` bridge `/health`: `initialized` = terminal answered; `trade_allowed` reported separately (no false `mt5_init_failed` on holiday / Algo off). Watchdog health polling runs outside market hours; `tick_stale` stays market-hours gated. Bidirectional `/close` + partial volume covered by HTTP tests.

Sandbox result: `79 passed` (baseline was 52). Server gate baseline is **not** updated until step 7-E.

Rules for this section: one step at a time, paste full output, stop on any FAIL or unexpected alert. Every step below needs your explicit go-ahead before running.

| Step | Command (on `trader`, `/opt/gold-trader/app`) | Expect | Stop if |
|---|---|---|---|
| 7-A | `git -C /opt/gold-trader/app fetch origin arena/1ae81a31-gold-trader && git -C /opt/gold-trader/app log --oneline -3 origin/arena/1ae81a31-gold-trader` | head `e3fe7dd` (or later docs commit) | head differs |
| 7-B | `cd /opt/gold-trader/app && ./deploy/update.sh arena/1ae81a31-gold-trader --no-restart` | code updated, `79 passed`, services **untouched** | any test FAIL (script rolls back) |
| 7-C | `./deploy/server-check.sh --run-tests --telegram-test --probe-order-gate` **before** restart | still PASS=27 WARN=4 FAIL=0 (old code still running) — confirms no drift before restart | any PASS→WARN/FAIL |
| 7-D | `./deploy/update.sh arena/1ae81a31-gold-trader` (restarts bridge + dashboard; asks confirmation) | both services `active`, posture unchanged (`DRY_RUN=true TRADING_ENABLED=false`) | service not active, posture changed |
| 7-E | `./deploy/server-check.sh --run-tests --telegram-test --probe-order-gate` **after** restart | expect `52 → 79` tests, per-check lines compared to BASELINE §2/§3 | any new FAIL, PASS→WARN, or test count drop |
| 7-F | Watchdog outside hours (needs go-ahead; sends real Telegram): `sudo systemctl stop gold-trader-bridge`, wait ~20 s, `sudo systemctl start gold-trader-bridge` | one `[mt5_init_failed]` (or `mt5_disconnected`) then one `[RECOVERED]`, **even outside market hours**; no repeats within 300 s | repeats, missing RECOVERED, or no alert at all |
| 7-G | Cap + /close on the live path | **Not testable on the server tonight** (mock bridge, holiday). Covered by sandbox tests; live proof waits for Monday demo/MT5 open | — |

Notes:
- The mock bridge (`MOCK_BRIDGE=1`) returns canned health. Step 7-F exercises the watchdog wiring and Telegram, **not** the real `/health` branch. The real `initialized` / `trade_allowed` split is only proven once `MOCK_BRIDGE=0` with MT5 open (Monday or demo).
- `tick_stale` is market-hours only. It cannot be verified on a holiday. Verify Monday open.
- The bridge `/health` change needs a bridge restart to take effect (7-D covers it).

### 7-R · Results (2026-12-25, server `trader`)

| Step | Result |
|---|---|
| 7-A | fetch: head `7c36ef8` ✅ |
| 7-B | `update.sh --no-restart`: 7c36ef8, **79 passed**, services untouched ✅ |
| 7-C | pre-restart gate: PASS=27 WARN=4→3 FAIL=0; WARN drop = old "no callers" scan now sees wired code on disk ✅ |
| 7-D | `DASH_URL=http://192.168.0.152:8000 update.sh`: restart bridge + dashboard, both healthy, `DRY_RUN=true`, `TRADING_ENABLED=false`, grid `WAITING_FOR_RANGE` ✅ |
| 7-E | post-restart gate: PASS=27 WARN=3 FAIL=0, 79 tests, per-check lines match 7-C ✅ |
| 7-F | bridge stop/start outside market hours: `[mt5_init_failed]` **21:56:16 MYT**, `[RECOVERED]` **21:57:03 MYT**, no repeats ✅ |
| Public auth | `trader.linuxconsulting.my`: `/api/health` 401, `/control/stop-all` 401, `/ws/live` 401 ✅ |
| Merge | PR #11 merged into `main` as `fec0e8f` (verified head `7c36ef8`) |
| Pull to server | `update.sh --no-restart` on `main`: `fec0e8f`, 79 passed, services untouched ✅ |

Not yet verified (Monday, `MOCK_BRIDGE=0` with MT5 open): real `/health` split, active-hours `tick_stale`, live combined -$25 cap, bidirectional `/close` on `XAUUSD.s` magic 37571431. `DASH_PUBLIC_URL` probe in §4f: set in `.env` by the operator; result not yet recorded by this section.
