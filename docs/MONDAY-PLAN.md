# Monday live-switch plan (Asian session, MYT)

Status as of Fri 2026-12-25 (holiday). Branch `arena/1ae81a31-gold-trader`, server `trader` on `2b0b195`.

## Current state (server)
- Services: DRY_RUN=true, TRADING_ENABLED=false, MOCK_BRIDGE=1.
- Preflight: PASS=29 WARN=3 FAIL=0; 92 tests passed.
- WARNs (expected): dashboard on LAN bind with password auth; mock bridge; macro STALE (no calendar writer, display-only).
- Public front door: `https://trader.linuxconsulting.my` serves the login page; `/api/health` returns 401 without auth. Cloudflare Access not used; app login protects the API.

## Account (confirmed)
- PU Prime Standard, server PUPrime-Live 4, leverage 500:1, symbol `XAUUSD.s`.
- Balance shown in MT5: $383.35, which includes a $100 bonus. Cash base for sizing: $283.35 (bonus not withdrawable).
- Commission $0 on Standard: `EST_COMM_PER_LOT_SIDE_USD=0` in server `.env` (done). Confirm in MT5 History on the first closed trade.
- Magic `37571431` (same digits as the account login). Keep unless we decide to change it.

## Changes on this branch (bundled for merge)
- `2b0b195`: market schedule per PU Prime winter (Mon reopen 06:00 MYT, Sat close 06:00 MYT, rollover pause 06:00-07:05 MYT Tue-Fri); fee default 0.
- `6f3f769`: fail closed on corrupt `engine_state.json`.
- `591fcbd`: isolated mock trial suite.
- `8c450b4`: docs (front door `trader.linuxconsulting.my`, server results).

## Monday steps (after market open, 06:00 MYT)
1. Confirm bridge health and tick feed in the dashboard (still MOCK).
2. Stop, then switch to `MOCK_BRIDGE=0` in the bridge unit. DRY_RUN stays true.
3. Check the real balance on the dashboard. Expect $383.35 (balance incl. bonus); confirm free margin.
4. Run the live-path checks, in this order:
   - real MT5 `/health` split (initialized vs trade_allowed)
   - active-hours `tick_stale` (alert only during market hours, not during the 06:00-07:05 pause)
   - combined -$25 daily cap (realized + floating)
   - bidirectional `/close` on `XAUUSD.s`, magic `37571431`
5. Only after these pass and with explicit go-ahead: consider DRY_RUN=false. Not part of this plan.

## Open items
- Rollover window is winter-only (pause 06:00-07:05 MYT). Update `ROLLOVER_PAUSE_START_MIN` / `END_MIN` in March (US DST: 05:00 MYT). Confirm the actual pause from MT5 tick gaps during the first live week.
- Commission: confirm $0 in MT5 History.
- Sizing base: $283.35 cash; daily cap and basket stop of $25 are about 8.8% of that.
- Cloudflare: Access gate not configured (Zero Trust plan not set up). Parked.
- `DASH_PUBLIC_URL` set on server and verified by preflight.

## Rules kept
- No deploy or systemd change without explicit go-ahead.
- Services stay DRY_RUN until explicitly flipped.
- Commands are typed manually on the server.
