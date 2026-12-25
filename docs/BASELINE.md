# Gold Trader — Gate Baseline (compare every session against this)

_Purpose: a fixed, citable snapshot of `deploy/server-check.sh` output so any
later session can prove "nothing got worse". Every session: run the one command
below, then diff against §2 (server baseline) and §3 (sandbox baseline).
**No secrets in this file** — the script only ever prints `SET`/`empty`._

## 1. The one command (before AND after every change)

```bash
cd /opt/gold-trader/app/deploy
bash server-check.sh --run-tests --telegram-test --probe-order-gate
```

Comparison rules (agreed 2026-12-25):

1. **Stop immediately** if anything moves the wrong way: `PASS → WARN`,
   `PASS → FAIL`, `WARN → FAIL`, or the **pytest count drops** (e.g. 30 → 29).
2. The only acceptable moves are `WARN → PASS`, `FAIL → PASS`, an *explained*
   new `[WARN]`, or pytest going **up** (new tests added on purpose).
3. Always compare the **per-section lines**, not just `PASS/WARN/FAIL` totals —
   one WARN fixed while another appears leaves the totals identical.
4. Same command, same server, same posture (`DRY_RUN=true`,
   `TRADING_ENABLED=false`). A gate run in a different posture is not comparable.
5. Never paste `.env` values to compare them; `grep -c '^KEY=.' file` counts only.

## 2. Server baseline (current) — `trader`, **2026-12-25 20:45 MYT**, HEAD `3ee2422` (branch `main`)

```
PASS=27  WARN=4  FAIL=0
pytest: 52 passed, 4 warnings in 6.94s
VERDICT: no FAILs. [WARN] items are pre-Monday wiring/config notes
```

Reached from the 19:40 baseline by one change (password login, §4 row 2):
**totals identical** (`27/4/0`, same 4 WARNs), pytest `39→52` (+13 auth tests),
and the §1/§2/§6 lines now name the credential actually in use
(`DASHBOARD_PASSWORD is SET …`, `auth is configured (password)`).
The script also prints `NOTE: dashboard auth: password login` above §0.

`2 warnings → 4 warnings` is **not** a regression: the two extra are the same
starlette `TestClient`/`TemplateResponse` Deprecations, now also raised by the
new tests that render the dashboard page. The gate only judges pass/fail.

Per-check inventory (this is the diff target, not just the totals):

| # | Check | Baseline | Note |
|---|---|---|---|
| 0 | git HEAD / branch / dirty | PASS | `HEAD=3ee2422 branch=main dirty_files=0` (hash moves with docs merges — compare content) |
| 1 | env perms 600 | PASS | |
| 1 | MT5_SYMBOL `XAUUSD.s` | PASS | locked |
| 1 | MT5_MAGIC `37571431` | PASS | locked |
| 1 | holiday posture in `.env` | PASS | `DRY_RUN=true TRADING_ENABLED=false` |
| 1 | TELEGRAM_BOT_TOKEN / CHAT_ID SET | PASS ×2 | values never printed |
| 1 | dashboard credential SET | PASS | `DASHBOARD_PASSWORD is SET (browser login…)`; token not required |
| 1 | EST_COMM_PER_LOT_SIDE_USD SET | PASS | `3.50` — confirm vs MT5 History |
| 2 | gold-trader-bridge active | PASS | enabled=enabled |
| 2 | gold-trader-dashboard active | PASS | enabled=enabled |
| 2 | dashboard bind `192.168.0.152:8000` non-loopback | **WARN** | accepted: `auth is configured (password)` guards /api + /control + /ws |
| 3 | bridge /health 200 (mock) | PASS | `mock=True dry_run=True`, bal 283.35, lev 500 |
| 3 | bridge MOCK mode | **WARN** | expected pre-Monday |
| 3 | `term_trade_allowed=False` | PASS | holiday posture |
| 3b | symbol spec drift vs locked | PASS | digits 2 / contract 100 / stops 20 / filling 2 / vol 0.01 |
| 4 | `/healthz` 200 | PASS | `{"ok":true,"dry_run":true}` |
| 4 | `/api/health` 200 | PASS | symbol/magic correct |
| 4b | tick fresh ≤10s | PASS | `tick_age=0.0s` |
| 4b | spread ≤50pts | PASS | `25` |
| 4c | positions endpoint | PASS | `scoped_positions=0` |
| 4d | circuit breaker | PASS | `status=WAITING_FOR_RANGE`, breaker=False |
| 4e | macro status | **WARN** | `STALE` — display-only (M1) |
| 4e | state file fresh | PASS | `/opt/gold-trader/data/engine_state.json` 18 min (any age passes; only "not found" warns) |
| 4f | public URL probe | skipped (info) | `DASH_PUBLIC_URL` unset |
| 5 | Telegram config | PASS | |
| 5 | T1 code scan (Watchdog callers) | **WARN** | `check_health`/`check_tick` have no callers |
| 5 | Telegram live test | PASS | `bot=@Systematic_trade_bot sendMessage_ok=True` |
| 6 | B1 auth fix present | PASS | allowlist covers /api + /control; ws credential check; credential SET (password) |
| 6 | B2 bridge `/close` hard-codes SELL | PASS | fixed `759a3d9` — **pattern gone from source; bridge process still needs a restart to load it** |
| 7 | order-gate probe | PASS | `POST /order → 403` under DRY_RUN |
| 8 | pytest | PASS | **52 passed, 4 warnings** (2 = new auth tests' Jinja path) |

The 4 remaining WARNs, all consciously accepted for now: LAN bind
(token-guarded), mock bridge, macro STALE (M1), T1 wiring. (The 5th, B2, is gone.)

**Previous baselines:**

* 19:40 MYT, `3bbd6d6`, `PASS=27 WARN=4 FAIL=0`, `39 passed` — identical to the
  table above except §0, the §1/§2/§6 wording and the test count.
* 19:34 MYT, `71dd7ad` (branch `main`), `PASS=26 WARN=5 FAIL=0`, `30 passed` —
  also §6 B2 = **WARN** (the pre-change reference).

## 3. Sandbox baseline — dev box, 2026-12-25, HEAD `71dd7ad`, branch `arena/aed119f2-gold-trader`

Mock bridge + uvicorn started locally (loopback bridge, `0.0.0.0:8000` dashboard,
dummy token in a throwaway env file), same gate command minus `--telegram-test`
(sandbox has no route to `api.telegram.org`; nothing is sent either way):

```
PASS=23  WARN=7  FAIL=0
pytest: 52 passed, 4 warnings
```

Expected sandbox-only differences — **not** regressions:

| Difference | Why |
|---|---|
| `+WARN` ×2 "unit not installed in /etc/systemd/system" | no systemd in the dev sandbox |
| `4d status=IDLE` instead of `WAITING_FOR_RANGE` | no armed grid in a fresh sandbox state file |
| no `§5 Telegram live test` line | `--telegram-test` omitted |
| `2` includes an extra dashboard-bind WARN | sandbox dashboard binds `0.0.0.0:8000` |
| everything else identical, incl. the pytest count | ✔ parity with server on the test suite |

**Use the sandbox run the same way as the server run:** any *new* FAIL, any
PASS→WARN, or a pytest drop is a stop-the-line event. Sandbox parity with the
server on `pytest` count is what makes the code change verifiable before the
server pull.

## 4. Change log against this baseline

| When | Commit | Change | Expected gate delta | Observed |
|---|---|---|---|---|
| 2026-12-25 | `71dd7ad` | _baseline recorded_ | none | sandbox `PASS=23 WARN=7 FAIL=0`, **30 tests** · server `PASS=26 WARN=5 FAIL=0`, 30 tests |
| 2026-12-25 | `3bbd6d6` | **#1** B2: bridge `/close` sends the opposite deal at the live tick price (was hard-coded SELL @ 0.0) + 9 regression tests | §6 B2 `WARN→PASS`; pytest 30 → **39**; nothing else moves | sandbox `PASS=24 WARN=6 FAIL=0`, 39 passed — only §6 B2 moved (✔ per-line diff) · **server 19:40 MYT: `PASS=27 WARN=4 FAIL=0`, 39 passed — matches prediction exactly, only §0 + §6 lines differ (✔)** · caveat: `update.sh --no-restart` left the **bridge process** on the old code; restart pending (see below) |

Note: while the change is still uncommitted, the gate adds a transient
`[WARN] working tree dirty` (`dirty_files>0`). Commit first, then gate — that
WARN is not a regression, and `update.sh` refuses a dirty tree anyway.

Rules for editing this table: one row per change, one change per gate run. If a
row's expected delta and the observed run disagree, **stop** and revert that
branch before starting anything else.

## 5. Verifying a change in the sandbox before it reaches the server

Cheap and repeatable (no server risk). Loopback bridge + uvicorn, a throwaway
env file with **dummy** values, same script:

```bash
mkdir -p /tmp/gt-data
MOCK_BRIDGE=1 DRY_RUN=true .venv/bin/python bridge/mt5_bridge.py &        # :5001
DRY_RUN=true TRADING_ENABLED=false DASHBOARD_AUTH_TOKEN=dummy \
  DATA_DIR=/tmp/gt-data STATE_PATH=/tmp/gt-data/engine_state.json \
  MACRO_CACHE_PATH=/tmp/gt-data/cal.json \
  .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 &   # :8000
ENV_FILE=/tmp/sandbox-check.env bash deploy/server-check.sh --run-tests --probe-order-gate
```

Diff the `[PASS]/[WARN]/[FAIL]` lines before vs after the change — the totals
alone can hide a swap (one fixed, one new). Then pull on the server and gate
with the real command from §1.

| 2026-12-25 | `cf615d4` | **merged** PR #4 → `main` (merge commit, no code change) | none — docs/refs only | `main` = `759a3d9`+`3bbd6d6`+`86b47d7`; gate numbers must stay `PASS=27 WARN=4 FAIL=0`, 39 tests |

| 2026-12-25 | `3ee2422` | **#2** password login + HttpOnly session cookie (`DASHBOARD_PASSWORD`); token kept for scripts; `app.js` prompt loop removed; gate script logs in with the password (PR #7) | totals unchanged (`27/4/0`); pytest 39 → **52** | sandbox: `24/6/0` 52 passed in **both** credential modes · **server 20:45 MYT: `PASS=27 WARN=4 FAIL=0`, 52 passed — matches prediction exactly (✔ per-line)** |

| 2026-12-25 | _(this branch)_ | **#3** `deploy/update.sh` authenticates its posture block (token header, or password login + cookie jar; re-login after the restart); a rejected credential now warns instead of printing `{"error":"unauthorized"}` / `dry_run=None` | none — script only, the gate never runs `update.sh` | verified against a live password-mode dashboard: password branch returns real JSON pre- and post-restart, wrong password hits the new warning branch · **takes effect from the run AFTER the one that pulls it** (the running script is the pre-pull copy) |

### Outstanding after row #1 — only the bridge restart

`--no-restart` updated the checkout but **not** the running bridge process: the
source scan passes, yet the live `/close` handler in memory is still the old
one until `gold-trader-bridge` restarts. Harmless today (the bridge is mock and
`DRY_RUN=true` blocks every deal upstream), but the fix is not actually loaded
until that restart + a gate run.

**Now that `main` carries the fix, the plain update does both** — it switches the
checkout to `main`, ff-merges, and restarts bridge + dashboard:

```bash
cd /opt/gold-trader/app && ./deploy/update.sh     # no branch arg: main
cd deploy && bash server-check.sh --run-tests --telegram-test --probe-order-gate
```

Expected after that: **`PASS=27 WARN=4 FAIL=0`, 39 passed**, §6 B2 `PASS`,
§0 `branch=main dirty_files=0` with `HEAD` = the tip of `main` at pull time
(every docs merge moves it — compare the *content* of §0 lines, not the hash,
and never treat a new hash as a regression). Only the §0 uptime line and §4e
state-file age may differ from the 19:40 run. (Before the merge, a bare
`update.sh` would have walked the server *back* to `71dd7ad` — B2 WARN and 30
tests again; that trap is now gone.)
