# XAUUSD.s Interactive Range-Grid Dashboard — Design (Final, 2026-12-25)

> Status: **built in DRY RUN**, awaiting Monday market-open tuning.
> Holiday posture: `DRY_RUN=true`, `TRADING_ENABLED=false`, `term_trade_allowed=False`.

## 1. Human-in-the-loop flow (phone-friendly)
1. User receives BUY/SELL signal with a range (e.g. BUY 3630–3650).
2. User enters `range_low/range_high` on dashboard (mobile layout, big tap targets).
3. System shows **pre-trade preview**: margin, ATR SL, TP1/TP2, runner trail, fee-adjusted breakeven, layers inside range.
4. User clicks **ARM BUY / ARM SELL** (explicit, with confirm dialog). Nothing enters before this.
5. System auto-manages: flat grid, partials, BE shift, basket SL, daily cap, spread/tick gates, macro warnings (never auto-close).
6. User may **Pause Entries** (blocks new L1/L2/L3 only) or **Stop All** (persists `TRADING_ENABLED=false`; closes only magic-scoped on explicit confirm).

Access: `APP_HOST=127.0.0.1` only on trader host — phone via SSH tunnel
`ssh -L 8000:127.0.0.1:8000 root@trader` (or reverse proxy + `DASHBOARD_AUTH_TOKEN`). Never expose 8000 raw.

## 2. Locked scope
- Account PUPrime-Live 4 - Hedge, balance 283.35, lev 1:500 at $3,637
- `XAUUSD.s` (digits 2, contract 100, vol 0.01–100 step 0.01, stops 20pts, filling 2)
- `MT5_MAGIC=37571431` strictly; never touch manual phone-MT5 trades
- Wine Staging 11.10, `WINEPREFIX=/opt/mt5-wine`, `DISPLAY=:1`, Wine Python 3.11.9

## 3. Risk math (all in `src/engine/risk.py`, tunable via .env only)
- Margin 0.01 lot = $7.27/layer (3 layers $21.82); 1.0 lot = $727.40 → rejected.
- SL distance = clamp(max($0.20 floor, 1.5×ATR_M5), ≤ $8.00 risk) → $8/(100×0.01)=$8.00 max price distance.
- Fees: spread + `EST_COMM_PER_LOT_SIDE_USD=3.50`×volume + swap.
  Example round-turn ≈ spread $0.25 + comm $0.07 + swap $0.02 = $0.34; BE = entry ± $0.34.
  **Action on reopen:** confirm exact `.s` commission in MT5 History; set 0.00 if spread-only.
- Every exit: `profit + swap − est_exit_commission ≥ $1.00` (`MIN_NET_PROFIT_USD`).
  TP1 ≥1R net, TP2 ≥2R net (R = actual SL risk_usd).
- Basket SL $25, Daily cap $25 — with grid step 300pts ($3.00) floating at L3 open is −$9,
  leaving $16 adverse room (old 500pt/$15 combo would stop out at L3 open).

## 4. Grid (averaging-down, flat, no martingale)
BUY: L1@E, L2@E−$3, L3@E−$6 (SELL mirrored). 0.01/layer, max 3, never L4.
Partials: ≥0.02 → close 0.01 at TP1, rest SL→BE+fees, next 0.01 at TP2, last trails 1.5×ATR.
==0.01 → single TP/SL, BE+fees shift at +1R net. TPs on VWAP entry.
Entry gates: trading_enabled, not paused, term_trade_allowed, tick ≤10s, market open,
spread ≤50pts, margin ok, risk ≤$8, layers<3. State persisted + reconciled on restart.

## 5. Macro (warn only, never auto-close)
Poller + `calendar_cache.json` + static fallback. Banner CLEAR/APPROACHING(60m)/IMMINENT(15m)/STALE
with MYT/UTC countdown (`TELEGRAM_TIMEZONE=Asia/Kuala_Lumpur`). STALE=fail-open display, fail-safe gate.

## 6. Watchdog + Telegram (reuse `telegram_notifier.py`, cooldowns)
`mt5_init_failed, mt5_disconnected, tick_stale(active hours only), symbol_spec_drift,
order_rejected, max_layers_reached, circuit_breaker_tripped, partial_close_filled,
be_shifted, event_warning_60m/15m, RECOVERED(single)`

## 7. API map
Wine bridge `127.0.0.1:5001`: GET /health /tick /rates /positions /orders /symbol-info /account-info;
POST /order /close /modify — gated `DRY_RUN=false AND term_trade_allowed=True` (403 otherwise).
FastAPI `127.0.0.1:8000`: GET / , /api/health|tick|rates|positions|orders|preview|macro|state;
POST /api/preview, /api/arm (confirm=true), /control/pause-entries, /control/stop-all; WS /ws/live.

## 8. Mock test plan (T1–T7, all DRY_RUN)
T1 $120 spike → basket/daily caps, max 3×0.01, no L4 · T2 1.0 lot → $727.40 rejected ·
T3 spread 150pts → blocked · T4 tick 60s → blocked+alert · T5 disconnect → single RECOVERED ·
T6 CPI 60/15/STALE → warn only · T7 fees → $0.34 buffer, $0.50 gross rejected (net<$1).
Implemented in `tests/test_risk.py` + `tests/mocks/mock_bridge.py` (11 passed).

## 9. Future tuning checklist (Monday+)
- [ ] Confirm real commission/swap in MT5 History → update EST_* in .env
- [ ] Confirm rollover break hours + holidays list in watchdog.py
- [ ] Verify /close /modify on live terminal (paper/demo first)
- [ ] Tune ATR period/multiplier, grid step vs typical M5 range
- [ ] Macro poller: point at real calendar source, replace static fallback
