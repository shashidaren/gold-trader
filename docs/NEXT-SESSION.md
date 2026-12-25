# Next Session — Complete Verification, Merge & Server-Pull Checklist

_Purpose: everything needed to (1) re-verify the work in a fresh session,
(2) merge `arena/935ca714-gold-trader` → `main`, (3) pull `main` onto the
trader server and prove it there — **one step at a time, stop-and-report
after each step.** Companion docs: `docs/CHECKLIST.md` (state + open issues),
`docs/verification-2026-12-25.md` (lifecycle evidence)._

**Golden rules:** one command block → paste full output → confirm → next step.
Proceed only on expected output. On ANY unexpected output: **STOP**, paste it,
don't improvise edits/restarts. Never paste secrets (tokens/.env values) in chat.

---

## Phase A — Verify in the (new) Arena session, before any merge

**A1. Read first.** `docs/CHECKLIST.md` + `docs/verification-2026-12-25.md §2/§3`.
Confirm: branch `arena/935ca714-gold-trader`, clean tree.

**A2. Confirm git state.**
```bash
git branch --show-current; git log --oneline origin/main..HEAD; git status --short
```
Expected: branch `arena/935ca714-gold-trader`; 9 commits ahead of `main`
(`514ea9a` → checklist doc at tip); clean tree. **Not merged yet** — by design.

**A3. Test suite.**
```bash
python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt   # if .venv missing
.venv/bin/python -m pytest tests/ -q
```
Expected: **30 passed**. Also with token in env (trader simulation):
`DASHBOARD_AUTH_TOKEN=dummy .venv/bin/python -m pytest tests/ -q` → still 30 passed.

**A4. Live mock-stack spot-check (B1 + lifecycle smoke).**
```bash
MOCK_BRIDGE=1 DRY_RUN=true .venv/bin/python bridge/mt5_bridge.py &          # bridge :5001
DRY_RUN=true TRADING_ENABLED=false STATE_PATH=$PWD/data/engine_state.json \
DATA_DIR=$PWD/data MACRO_CACHE_PATH=$PWD/data/calendar_cache.json \
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 &      # dashboard
curl -s http://127.0.0.1:8000/healthz; curl -s http://127.0.0.1:5001/health | head -c 200
```
Expected: healthz `{"ok":true,"dry_run":true}`; bridge JSON with `"mock": true`.
Then token checks on a second instance (port 8001, `DASHBOARD_AUTH_TOKEN=testtoken`):
`GET /api/health` → 401; with `-H "x-auth-token: testtoken"` → 200;
`POST /control/pause-entries` without header → 401. (Full lifecycle replay:
`/tmp/verify_http.py` from 2026-12-25 or `tests/test_manager.py::test_full_lifecycle_sell_3661_3667`.)

**A5. Review open issues** (CHECKLIST.md §3): P0-1 frontend `undefined`,
P0-2 front-door topology, P0-3/B2 bridge `/close`, P1 daily-cap decision,
Telegram wiring, macro. None block merging *tested* code; all block Monday live.

**A6. MERGE GATE — all must be true before merging:**
- [ ] A2–A4 outputs exactly as expected (30 passed ×2, curls as above)
- [ ] User confirms: *"merge now"*
Then the agent merges (this is the only sanctioned merge path):
```bash
gh pr create --base main --head arena/935ca714-gold-trader --title "…" --body-file <body>
gh pr merge <number> --merge
git fetch origin && git log --oneline origin/main -3
```
Expected: PR merged; `origin/main` tip contains the branch commits (+ merge commit).
**After merge, do not push new commits to the arena branch** — new work goes on a
fresh branch from `main` in the next session (server will track `main`).

---

## Phase B — Pull `main` onto the trader server (user, one step at a time)

> Server should be at arena `9548952` (or the checklist-doc commit). Token is
> already set in `/opt/gold-trader/.env`; dashboard binds `192.168.0.152:8000`.

**B1. Look first:**
```bash
cd /opt/gold-trader/app && git log --oneline -3 && git status --short
```
Expected: on arena branch, clean tree. Paste output before continuing.

**B2. Pull `main` without restarting services:**
```bash
./deploy/update.sh --no-restart
```
Expected: `Updated …` to the merge result, `30 passed`, `services untouched`.
(No branch argument = defaults to `main` — safe *only because Phase A merged*.)
If it prompts about posture/ACTIVE_GRID, read carefully — answer `y` only if expected.

**B3. Confirm switch:**
```bash
git branch --show-current; git log --oneline -3
```
Expected: `main`, tip = merge commit / checklist doc.

**B4. Restart only if code changed** (compare: `git diff 9548952..HEAD --stat`):
- docs/tests only → **no restart needed**, skip to B5.
- `app/` or `bridge/` changed → `sudo systemctl restart gold-trader-dashboard`
  (add `gold-trader-bridge` only if `bridge/` changed), then
  `systemctl is-active gold-trader-dashboard gold-trader-bridge` → both `active`.

**B5. Mandatory gate:**
```bash
DASH_PUBLIC_URL=https://trader.linuxconsulting.my ./deploy/server-check.sh --run-tests --telegram-test --probe-order-gate
```
Expected summary: **FAIL=0**. Acceptable WARNs: §2 bind+token, §3 mock bridge,
§4e macro STALE, §4f hairpin `000` from host, §5 watchdog-wiring, §6 B2.
Any FAIL or `sed` error → STOP, paste output. §8 must say **30 passed**.

**B6. Phone/front-end proof:** open the domain → token prompt → enter token →
header must read `DRY_RUN=true · TRADING_ENABLED=false · XAUUSD.s · magic 37571431`
and Bid/Ask must populate. Direct browser hit on `/api/health` → `{"error":"unauthorized"}`.
If header still shows `undefined` → go to Phase C P0-1, do not proceed to Monday items.

---

## Phase C — Diagnostics queued next (in priority order)

**C1 (P0-1) Token acceptance:** server header-curl test (CHECKLIST.md §3 P0-1
exact command) → branch: backend OK ⇒ clear browser `goldTraderToken` +
reload + re-enter; backend 401 ⇒ process token ≠ `.env`, report (no blind edits).
Fix candidate after diagnosis: `app/static/app.js` persistent-401 handling +
`UNAUTHORIZED` banner instead of `undefined`. One code change → Phase A tests →
push → server pull → B5 gate again.

**C2 (P0-2) Front door:** from server: `ss -ltnp | grep -E ':(80|443|8000) '`,
`ps aux | grep -E 'nginx|caddy|cloudflared|traefik' | grep -v grep`,
`getent hosts trader.linuxconsulting.my trader.linuxconsulting.my`.
From outside LAN: `curl -sI https://trader.linuxconsulting.my/` (and `http://trader…`).
Decide: proxy location → bind (loopback if on-trader proxy retargeted, LAN if
external) + HTTPS + proxy-auth and/or app token. Record decision in CHECKLIST.md.

**C3 (P0-3/B2) Bridge `/close` fix:** opposite deal type from position lookup +
tick price; demo/paper-test BUY **and** SELL closes + `/modify` before live.
Server-check §6 must flip B2 WARN → PASS (scan recognises the fix — update scan
in the same change if needed).

**C4 (P1) Decisions:** daily-cap semantics (realized-only vs floating-inclusive —
demonstrated −$49.29 case in CHECKLIST.md); Telegram watchdog wiring + alert
mapping; macro source or accept display-only STALE.

## Phase D — Monday live switch (only after A–C gates pass)

Use `docs/verification-2026-12-25.md §4` verbatim, in order: commission/swap from
MT5 History → spec re-check → Wine bridge process (unit comments, `MOCK_BRIDGE=0`)
→ flip `DRY_RUN=false`/`TRADING_ENABLED=true` in `.env` **and** both systemd units
→ `daemon-reload` → restart → tiny first arm (0.01×3), dashboard vs MT5 tick-for-tick.
Gate (B5) before and after. **0 FAILs or stop.**

---

_Suggested first message in the new session:_
> "Read docs/NEXT-SESSION.md and docs/CHECKLIST.md. Start at Phase A step A2,
> one step at a time, stop-and-report after each. Do not merge until A6 gate."
