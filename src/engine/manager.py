"""Background grid-manager — state machine + protective-first 1s tick.

State machine (persisted in engine_state["status"]):

    IDLE ──arm──▶ WAITING_FOR_RANGE ──price trades inside range──▶ ACTIVE_GRID
      ▲                   │  ▲                                        │
      └── grid done ──────┘  └──────────── re-arm ────────────────────┘
                          PAUSED (pause-entries) / STOPPED (stop-all, daily cap)

Expert-trader rules enforced here (in priority order, every tick):

1. PROTECTIVE EXITS ARE NEVER GATED. Basket SL, Daily Loss Cap, TP1/TP2
   partials, BE+fees shift and the ATR trail run on every tick using the
   last known price, regardless of spread width or tick staleness.
2. NEW ENTRIES ARE GATED. L1/L2/L3 fills are blocked while
   spread_points > MAX_SPREAD_POINTS or tick age > MAX_TICK_AGE_S, while
   paused/stopped, or while the daily circuit breaker is active.
3. NEVER SILENTLY CLAMP / CHASE. If live price is outside the user range
   the machine stays WAITING_FOR_RANGE (dashboard banner); L1 only fills
   when the executable price actually trades inside [range_low, range_high].
4. GRID MODE = BASKET PROTECTION. With max_layers > 1 no per-leg ATR SL is
   attached (it would trigger before L2/L3 grid steps). The hard Basket SL
   and Daily Loss Cap protect while layers build; SLs attach only after the
   TP1 partial close shifts the remainder to BE+fees, then trail 1.5*ATR.
5. STRICT SCOPE. Only symbol=XAUUSD.s and magic=37571431 positions are ever
   touched; anything else (manual phone trades) is ignored and reported.

DRY_RUN=true paper-trades internally (bridge blocks live orders anyway),
keeping the full lifecycle testable against tests/mocks/mock_bridge.py.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

from src.engine.atr import compute_atr
from src.engine.grid import (partial_close_plan, plan_layers,
                             weighted_average_entry)
from src.engine.risk import (basket_net_pnl, compute_sl_distance,
                             exit_commission, required_margin,
                             spread_cost_usd)
from src.engine.state import reconcile, save_state
from src.engine.watchdog import is_market_open

log = logging.getLogger(__name__)

# Statuses
IDLE = "IDLE"
WAITING_FOR_RANGE = "WAITING_FOR_RANGE"
ACTIVE_GRID = "ACTIVE_GRID"
PAUSED = "PAUSED"
STOPPED = "STOPPED"

MAX_EVENTS = 25
WATCHDOG_HEALTH_INTERVAL_S = 15.0   # bridge /health poll (tick age is per tick)


def tick_age_seconds(tick: dict | None) -> float:
    """Age of a bridge tick in seconds (9999 if no tick at all)."""
    if not tick:
        return 9999.0
    t = tick.get("time")
    if not t:
        return 0.0
    try:
        ts = datetime.fromisoformat(str(t).replace("Z", "+00:00")).timestamp()
        return max(0.0, time.time() - ts)
    except Exception:
        return 0.0


class GridManager:
    """Owns the armed-grid lifecycle. tick() is called every ~1 second."""

    def __init__(self, settings, bridge, state: dict, watchdog=None) -> None:
        self.s = settings
        self.bridge = bridge
        self.state = state
        self.watchdog = watchdog
        self._last_tick: dict | None = None   # for protective exits when stale
        self._atr_cache: tuple[float, float | None] = (0.0, None)  # (ts, atr)
        self._fp: str = ""                    # persisted-state fingerprint
        self._health_checked_at = float("-inf")  # watchdog health poll clock
        self._bridge_down = False             # last watchdog health verdict
        self._ensure_state()

    # ------------------------------------------------------------------ state
    def _ensure_state(self) -> None:
        st = self.state
        st.setdefault("status", IDLE)
        st.setdefault("grid", None)            # runtime grid bookkeeping
        st.setdefault("paper_positions", [])   # dry-run simulated positions
        st.setdefault("paper_ticket_seq", -1000)
        st.setdefault("paper_open_seq", 0)
        st.setdefault("events", [])
        st.setdefault("manager", {})           # dashboard snapshot
        st.setdefault("reconcile", None)

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def _event(self, etype: str, detail: str) -> None:
        ev = self.state.setdefault("events", [])
        ev.append({"time": self._now(), "type": etype, "detail": detail})
        del ev[:-MAX_EVENTS]
        log.info("grid-manager %s: %s", etype, detail)
        if self.watchdog is not None:
            try:
                self.watchdog.alert(etype, detail)
            except Exception:  # alerts must never break management
                pass

    def _persist(self) -> None:
        """Save state to disk only when the durable part changed."""
        st = self.state
        fp = json.dumps({k: st.get(k) for k in (
            "status", "armed", "grid", "paper_positions", "daily_pnl_usd",
            "daily_date", "circuit_breaker", "paused", "trading_enabled")},
            sort_keys=True, default=str)
        if fp != self._fp:
            self._fp = fp
            try:
                save_state(self.s.state_path, st)
            except Exception as exc:
                log.warning("state save failed: %s", exc)

    # ------------------------------------------------------------ market data
    def _get_tick(self) -> dict | None:
        try:
            return self.bridge.tick(self.s.mt5_symbol) if self.bridge else None
        except Exception:
            return None

    def _atr(self) -> float | None:
        ts, val = self._atr_cache
        if time.time() - ts < 30.0:
            return val
        val = None
        try:
            data = self.bridge.rates(self.s.mt5_symbol, self.s.mt5_timeframe, 60)
            rates = (data or {}).get("rates", [])
            val = compute_atr(rates, self.s.atr_period)
        except Exception:
            val = None
        self._atr_cache = (time.time(), val)
        return val

    def _price_ctx(self, tick: dict | None) -> dict:
        """Executable prices + gate inputs. Uses last good tick for exits."""
        if tick:
            self._last_tick = tick
        t = tick or self._last_tick
        if not t:
            return {"has_price": False, "fresh": False, "stale": True,
                    "spread_points": 0, "tick_age_s": 9999.0,
                    "bid": None, "ask": None}
        bid = float(t.get("bid", 0.0))
        ask = float(t.get("ask", bid))
        spread = int(t.get("spread_points", max(0, round((ask - bid) / 0.01))))
        # Age of the tick we are actually using: the fresh one if present,
        # else grow the age of the cached one beyond the gate.
        age = tick_age_seconds(tick) if tick else max(
            tick_age_seconds(self._last_tick), self.s.max_tick_age_s + 1.0)
        return {"has_price": True, "fresh": tick is not None,
                "stale": age > self.s.max_tick_age_s,
                "spread_points": spread, "tick_age_s": age,
                "bid": bid, "ask": ask}

    # ------------------------------------------------------------- positions
    def _in_scope(self, p: dict) -> bool:
        """STRICT scope: XAUUSD.s + magic 37571431 only. Ever."""
        sym = p.get("symbol", self.s.mt5_symbol)
        magic = int(p.get("magic", self.s.mt5_magic))
        return sym == self.s.mt5_symbol and magic == self.s.mt5_magic

    def _live_positions(self) -> list[dict]:
        try:
            data = self.bridge.positions(self.s.mt5_symbol, self.s.mt5_magic) \
                if self.bridge else None
        except Exception:
            return []
        rows = (data or {}).get("positions", [])
        return [p for p in rows if self._in_scope(p)]

    def _live_orders(self) -> list[dict]:
        try:
            data = self.bridge.orders(self.s.mt5_symbol, self.s.mt5_magic) \
                if self.bridge else None
        except Exception:
            return []
        rows = (data or {}).get("orders", [])
        return [o for o in rows if self._in_scope(o)]

    def _positions(self) -> list[dict]:
        """The managed basket: paper fills in DRY_RUN, live scoped else."""
        if self.s.dry_run:
            return [p for p in self.state.get("paper_positions", [])
                    if self._in_scope(p)]
        return self._live_positions()

    def _mark_paper(self, px: dict) -> None:
        """Revalue paper positions at executable exit prices."""
        if not px["has_price"]:
            return
        for p in self.state.get("paper_positions", []):
            if not p.get("simulated"):
                continue
            close_px = px["bid"] if int(p.get("type", 0)) == 0 else px["ask"]
            sign = 1.0 if int(p.get("type", 0)) == 0 else -1.0
            p["profit"] = round(
                sign * (close_px - float(p["price_open"]))
                * self.s.contract_size * float(p["volume"]), 2)

    # --------------------------------------------------------------- helpers
    def _sign(self, direction: str) -> float:
        return 1.0 if direction.upper() == "BUY" else -1.0

    def _exit_price(self, direction: str, px: dict) -> float | None:
        """Price we could close the basket at (adverse side of spread)."""
        if not px["has_price"]:
            return None
        return px["bid"] if direction.upper() == "BUY" else px["ask"]

    def _entry_price(self, direction: str, px: dict) -> float | None:
        """Executable entry price (BUY lifts ask, SELL hits bid)."""
        if not px["has_price"]:
            return None
        return px["ask"] if direction.upper() == "BUY" else px["bid"]

    def _fee_offset_price(self, volume: float, spread_points: int) -> float:
        """Fees expressed in price terms for `volume` lots."""
        spread_est = min(spread_points, self.s.max_spread_points)
        fees = (spread_cost_usd(spread_est, volume, self.s.point,
                                self.s.contract_size)
                + exit_commission(volume, self.s.est_comm_per_lot_side_usd))
        denom = self.s.contract_size * volume
        return fees / denom if denom > 0 else 0.0

    def _basket_levels(self, direction: str, avg_entry: float, volume: float,
                       spread_points: int) -> dict:
        """BE+fees / TP1 / TP2 / trail on the weighted-average entry."""
        sign = self._sign(direction)
        be_off = self._fee_offset_price(volume, spread_points)
        atr = self._atr()
        sl_dist, _risk = compute_sl_distance(
            atr, stops_level_points=20, point=self.s.point,
            atr_multiplier=self.s.atr_multiplier,
            max_risk_per_trade_usd=self.s.max_risk_per_trade_usd,
            volume=min(volume, self.s.base_volume),
            contract_size=self.s.contract_size)
        return {
            "be_price": round(avg_entry + sign * be_off, 2),
            "tp1_price": round(
                avg_entry + sign * (self.s.tp1_r * sl_dist + be_off), 2),
            "tp2_price": round(
                avg_entry + sign * (self.s.tp2_r * sl_dist + be_off), 2),
            "trail_distance": round(
                self.s.atr_multiplier * atr if atr else sl_dist, 2),
            "sl_distance": round(sl_dist, 2),
        }

    def _age_key(self, p: dict) -> int:
        """Ordering key = open order (oldest first). Paper tickets are
        negative/descending, so use the explicit seq; live MT5 tickets
        ascend with time, so the ticket itself is the age order."""
        if p.get("simulated"):
            return int(p.get("seq", 0))
        return int(p.get("ticket", 0))

    def _hit(self, direction: str, target: float, exit_price: float) -> bool:
        """Basket take-profit reached? BUY: exit >= target. SELL: exit <=."""
        if direction.upper() == "BUY":
            return exit_price >= target - 1e-9
        return exit_price <= target + 1e-9

    # ------------------------------------------------------- realized / close
    def _realize(self, closed: list[dict], reason: str) -> float:
        """Book realized net P&L (profit + swap − exit commission)."""
        realized = 0.0
        for p in closed:
            vol = float(p.get("volume", 0.0))
            realized += (float(p.get("profit", 0.0))
                         + float(p.get("swap", 0.0))
                         - exit_commission(vol, self.s.est_comm_per_lot_side_usd))
        realized = round(realized, 2)
        st = self.state
        st["daily_pnl_usd"] = round(float(st.get("daily_pnl_usd", 0.0))
                                    + realized, 2)
        if st.get("grid"):
            st["grid"]["realized_pnl"] = round(
                float(st["grid"].get("realized_pnl", 0.0)) + realized, 2)
        self._event(reason, f"realized {realized:+.2f} USD "
                           f"(daily {st['daily_pnl_usd']:+.2f})")
        return realized

    def _close(self, p: dict, reason: str) -> None:
        """Close one managed position (paper or live). Protective: no gates."""
        if p.get("simulated"):
            pp = self.state.get("paper_positions", [])
            self.state["paper_positions"] = [
                x for x in pp if x.get("ticket") != p.get("ticket")]
        else:
            try:
                self.bridge.close({"ticket": p.get("ticket"),
                                   "volume": p.get("volume", 0.01)})
            except Exception as exc:
                self._event("close_failed", f"ticket {p.get('ticket')}: {exc}")
                return
        if self.state.get("grid"):
            fills = self.state["grid"].get("layers_filled", [])
            self.state["grid"]["layers_filled"] = [
                f for f in fills if f.get("ticket") != p.get("ticket")]

    def _close_all(self, positions: list[dict], reason: str) -> None:
        for p in list(positions):
            self._close(p, reason)
        self._realize(positions, reason)

    def _set_sl(self, p: dict, sl_price: float) -> None:
        """Attach/move SL on one position (BE shift, trail)."""
        if p.get("simulated"):
            p["sl"] = sl_price
        else:
            try:
                self.bridge.modify({"ticket": p.get("ticket"), "sl": sl_price})
            except Exception as exc:
                self._event("modify_failed", f"ticket {p.get('ticket')}: {exc}")
        for f in (self.state.get("grid") or {}).get("layers_filled", []):
            if f.get("ticket") == p.get("ticket"):
                f["sl"] = sl_price

    # ------------------------------------------------------------- watchdog
    def _watchdog_checks(self, px: dict, now: float | None = None) -> None:
        """Telegram watchdog wiring (T1).

        * Bridge/MT5 health: polled every WATCHDOG_HEALTH_INTERVAL_S around
          the clock — a process outage must alert even outside market hours.
        * Tick staleness: checked each tick, but only inside market hours
          (check_tick gates on is_market_open), and skipped while the bridge
          is down so one outage produces one alert.
        Per-type cooldowns and the single RECOVERED live in the watchdog and
        notifier. Never raises — alerts must never break management."""
        wd = self.watchdog
        if wd is None:
            return
        try:
            now = time.monotonic() if now is None else now
            if now - self._health_checked_at >= WATCHDOG_HEALTH_INTERVAL_S:
                self._health_checked_at = now
                try:
                    health = self.bridge.health() if self.bridge else None
                except Exception:
                    health = None
                wd.check_health(health)
                self._bridge_down = (health is None
                                     or not health.get("initialized")
                                     or not health.get("connected"))
            if not self._bridge_down and is_market_open():
                wd.check_tick(px.get("tick_age_s", 9999.0))
        except Exception:
            log.exception("watchdog checks failed (ignored)")

    # ------------------------------------------------------------ protective
    def _day_total_pnl(self, positions: list[dict]) -> tuple[float, float, float]:
        """(realized, floating, total) day P&L, fee-aware. Floating is the
        open managed basket's net P&L after estimated exit commission."""
        realized = float(self.state.get("daily_pnl_usd", 0.0))
        floating = (basket_net_pnl(positions, self.s.est_comm_per_lot_side_usd)
                    if positions else 0.0)
        return realized, floating, realized + floating

    def _check_daily_cap(self, positions: list[dict]) -> list[dict]:
        """Hard Daily Loss Cap on TOTAL day loss = realized day P&L + floating
        basket net P&L (fee-aware). Runs every tick, open basket or not.
        Breach: close everything, breaker on, STOPPED, re-entry blocked until
        the next UTC day. Protective: never gated (rule 2) — closing here
        bypasses the paused / spread / stale entry gates by design."""
        st = self.state
        if st.get("circuit_breaker"):
            return positions
        realized, floating, total = self._day_total_pnl(positions)
        if total > -self.s.daily_loss_cap_usd + 1e-9:
            return positions
        if positions:
            self._close_all(positions, "daily_loss_cap")
            positions = self._positions()
        st["circuit_breaker"] = True
        st["armed"] = None
        st["grid"] = None
        st["status"] = STOPPED
        self._event("circuit_breaker_tripped",
                    f"Daily loss cap ${self.s.daily_loss_cap_usd:.2f} hit "
                    f"(total {total:+.2f} = realized {realized:+.2f} + "
                    f"floating {floating:+.2f}) — all closed, "
                    f"entries stopped for today")
        return positions

    def _protect(self, px: dict, positions: list[dict]) -> list[dict]:
        """PROTECTIVE EXITS — run every tick, never gated on spread/stale."""
        st = self.state
        grid = st.get("grid")
        if not positions:
            return positions
        direction = ((grid or {}).get("direction")
                     or (st.get("armed") or {}).get("direction") or "BUY")
        floating = basket_net_pnl(positions, self.s.est_comm_per_lot_side_usd)

        # Hard Basket SL on the FLOATING basket (grid-mode protection while
        # layers build). Closes the grid; the daily cap then judges the
        # realized result of the day.
        if floating <= -self.s.basket_sl_usd + 1e-9:
            self._close_all(positions, "basket_sl")
            st["armed"] = None
            st["grid"] = None
            st["status"] = IDLE
            self._event("basket_sl",
                        f"Basket SL ${self.s.basket_sl_usd:.2f} hit "
                        f"(net {floating:+.2f}) — grid closed")
            positions = self._positions()
            # Re-judge the daily cap on the freshly realized loss.
            return self._check_daily_cap(positions)

        # Enforce attached SLs (BE+fees / trail) once TP1 shifted them —
        # rule 3: before TP1 there are no per-leg SLs in grid mode, so this
        # is a no-op while layers build. Broker enforces live; we enforce
        # paper (and act as a live backstop).
        if grid is not None and grid.get("tp1_hit") and px["has_price"]:
            for p in list(positions):
                sl = p.get("sl")
                if sl is None:
                    continue
                is_buy = int(p.get("type", 0)) == 0
                close_px = px["bid"] if is_buy else px["ask"]
                hit = (close_px <= sl + 1e-9 if is_buy
                       else close_px >= sl - 1e-9)
                if hit:
                    self._close(p, "sl_hit")
                    self._realize([p], "sl_hit")
                    self._event("sl_exit",
                                f"SL hit @ {close_px:.2f} (SL {sl:.2f}) — "
                                f"leg closed")
            positions = self._positions()
            if not positions:
                return positions

        # TP1 / TP2 partials, BE+fees shift, ATR trail (need any known price).
        exit_price = self._exit_price(direction, px)
        if grid is None or exit_price is None:
            return positions
        # Recompute basket levels from actual fills.
        vol = sum(float(p.get("volume", 0.0)) for p in positions)
        avg = weighted_average_entry(positions)
        if vol <= 0 or avg <= 0:
            return positions
        lv = self._basket_levels(direction, avg, vol, px["spread_points"])
        grid["avg_entry"] = round(avg, 2)
        grid["be_price"] = lv["be_price"]
        grid["tp1_price"] = lv["tp1_price"]
        grid["tp2_price"] = lv["tp2_price"]

        # --- TP1: partial close oldest leg, shift remainder to BE+fees. ---
        if not grid.get("tp1_hit") and self._hit(direction, lv["tp1_price"],
                                                  exit_price):
            plan = partial_close_plan(positions, tp1_hit=True, tp2_hit=False)
            if plan["action"] == "close_partial":
                oldest = min(positions, key=self._age_key)  # oldest leg first
                self._close(oldest, "tp1_partial_close")
                self._realize([oldest], "partial_close_filled")
            else:  # single position: full close at TP1
                self._close_all(positions, "tp1_full_close")
            grid["tp1_hit"] = True
            remaining = self._positions()
            if remaining:
                vol_r = sum(float(p.get("volume", 0.0)) for p in remaining)
                avg_r = weighted_average_entry(remaining)
                lv_r = self._basket_levels(direction, avg_r, vol_r,
                                           px["spread_points"])
                for p in remaining:
                    self._set_sl(p, lv_r["be_price"])
                grid["be_shifted"] = True
                grid["be_price"] = lv_r["be_price"]
                # Refresh basket levels on the REMAINING volume immediately
                # (no stale TP snapshot for the dashboard / next trigger).
                grid["avg_entry"] = round(avg_r, 2)
                grid["tp1_price"] = lv_r["tp1_price"]
                grid["tp2_price"] = lv_r["tp2_price"]
                self._event("be_shifted",
                            f"TP1 hit — remainder ({vol_r:.2f}) SL moved to "
                            f"BE+fees {lv_r['be_price']:.2f}")
            return self._positions()

        # --- TP2: next partial close, final leg starts ATR trail. ---
        if grid.get("tp1_hit") and not grid.get("tp2_hit") \
                and self._hit(direction, lv["tp2_price"], exit_price):
            plan = partial_close_plan(positions, tp1_hit=False, tp2_hit=True)
            if plan["action"] == "close_partial":
                oldest = min(positions, key=self._age_key)  # oldest leg first
                self._close(oldest, "tp2_partial_close")
                self._realize([oldest], "partial_close_filled")
            grid["tp2_hit"] = True
            grid["best_price"] = exit_price
            grid["trail_distance"] = lv["trail_distance"]
            # Engage the trail immediately (SL on final leg from this tick).
            sign = self._sign(direction)
            grid["trail_sl"] = round(exit_price - sign * lv["trail_distance"], 2)
            for p in self._positions():
                self._set_sl(p, grid["trail_sl"])
            self._event("tp2_hit", "TP2 hit — final leg now trails "
                                   f"{lv['trail_distance']:.2f} (1.5*ATR), "
                                   f"trail SL {grid['trail_sl']:.2f}")
            return self._positions()

        # --- Trail on final leg (only after TP1 BE shift — rule 3). ---
        if grid.get("tp1_hit") and grid.get("tp2_hit") and positions:
            sign = self._sign(direction)
            best = grid.get("best_price")
            if best is None or (exit_price - best) * sign > 0:
                best = exit_price
            grid["best_price"] = best
            dist = float(grid.get("trail_distance") or lv["trail_distance"])
            trail_sl = round(best - sign * dist, 2)
            cur = grid.get("trail_sl")
            if cur is None or (trail_sl - cur) * sign > 0:
                grid["trail_sl"] = trail_sl
                for p in positions:
                    self._set_sl(p, trail_sl)
            trail_sl = grid.get("trail_sl")
            # Trail stop crossed by executable exit price -> close remainder.
            if trail_sl is not None and (exit_price - trail_sl) * sign <= 0:
                self._close_all(positions, "atr_trail_exit")
                self._complete_grid(f"ATR trail exit at {exit_price:.2f}")
                return self._positions()

        return positions

    def _complete_grid(self, why: str) -> None:
        st = self.state
        grid = st.get("grid") or {}
        realized = float(grid.get("realized_pnl", 0.0))
        st["last_grid"] = {"direction": grid.get("direction"),
                           "realized_pnl": realized,
                           "completed_at": self._now(), "why": why}
        st["armed"] = None
        st["grid"] = None
        st["status"] = IDLE
        st["layers_opened"] = 0
        self._event("grid_complete", f"{why} — grid complete, "
                                     f"net {realized:+.2f} USD")

    # --------------------------------------------------------------- entries
    def _entry_block_reason(self, px: dict) -> str | None:
        """Gate for NEW entries only (rule 2). Protective exits ignore this."""
        st = self.state
        if st.get("safe_lock"):
            return ("State lock — engine_state.json unreadable; entries "
                    "locked until explicit clear")
        if st.get("circuit_breaker"):
            return ("Daily loss cap reached — circuit breaker active "
                    "until next UTC day")
        if not self.s.dry_run and not self.s.trading_enabled:
            return "TRADING_ENABLED=false (disarmed)"
        if not self.s.dry_run and self.bridge:
            try:
                health = self.bridge.health()
            except Exception:
                health = None
            if not (health or {}).get("term_trade_allowed", False):
                return "term_trade_allowed=False (MT5 terminal)"
        if not px["has_price"]:
            return "No tick from bridge — entries blocked"
        if px["stale"]:
            return (f"Stale tick ({px['tick_age_s']:.1f}s > "
                    f"{self.s.max_tick_age_s:g}s) — new entries blocked")
        if px["spread_points"] > self.s.max_spread_points:
            return (f"Spread {px['spread_points']}pts > max "
                    f"{self.s.max_spread_points}pts — new entries blocked "
                    f"(protective exits still active)")
        return None

    def _open_layer(self, layer_no: int, direction: str, price: float,
                    volume: float) -> None:
        """Fill one grid layer. Grid mode (max_layers>1): NO per-leg SL."""
        st = self.state
        grid = st.get("grid") or {}
        grid_mode = self.s.max_layers > 1
        if self.s.dry_run:
            seq = int(st.get("paper_ticket_seq", -1000)) - 1
            st["paper_ticket_seq"] = seq
            order_seq = int(st.get("paper_open_seq", 0)) + 1
            st["paper_open_seq"] = order_seq
            pos = {"ticket": seq, "seq": order_seq,
                   "type": 0 if direction.upper() == "BUY" else 1,
                   "volume": volume, "price_open": round(price, 2),
                   "profit": 0.0, "swap": 0.0,
                   "magic": self.s.mt5_magic, "symbol": self.s.mt5_symbol,
                   "sl": None, "layer": layer_no, "simulated": True,
                   "opened_at": self._now()}
            st.setdefault("paper_positions", []).append(pos)
        else:
            sl = 0.0
            tp = 0.0
            if not grid_mode:
                lv = self._basket_levels(direction, price, volume,
                                         self.s.max_spread_points)
                sign = self._sign(direction)
                sl = round(price - sign * lv["sl_distance"], 2)
                tp = lv["tp1_price"]
            res = self.bridge.order({
                "symbol": self.s.mt5_symbol, "volume": volume,
                "type": direction.upper(), "price": round(price, 2),
                "sl": sl, "tp": tp, "magic": self.s.mt5_magic,
                "deviation": self.s.mt5_deviation_points,
                "filling": self.s.mt5_filling_mode})
            self._event("order_sent", f"L{layer_no} {direction} {volume} "
                                      f"@ {price:.2f} -> {res}")
        grid.setdefault("layers_filled", []).append(
            {"layer": layer_no, "price": round(price, 2), "volume": volume,
             "ticket": (st["paper_positions"][-1]["ticket"]
                        if self.s.dry_run else None),
             "sl": None if grid_mode else "per-leg"})
        grid["ever_filled"] = True
        if layer_no == 1:
            grid["anchor_price"] = round(price, 2)
        st["layers_opened"] = len(grid["layers_filled"])
        self._event("layer_filled",
                    f"L{layer_no}/{self.s.max_layers} {direction} {volume} "
                    f"@ {price:.2f}"
                    + (" (dry-run paper fill)" if self.s.dry_run else "")
                    + (" · no per-leg SL (grid mode: Basket SL + Daily Cap)"
                       if grid_mode else ""))

    def _entries(self, px: dict, positions: list[dict]) -> tuple[str, str]:
        """Advance the armed grid. Returns (status, banner)."""
        st = self.state
        armed = st.get("armed")
        grid = st.get("grid")
        if st.get("safe_lock"):
            # Fail closed. Protective exits are NOT here — _protect runs
            # independently of this state machine every tick.
            return STOPPED, ("⛔ STATE LOCK — engine_state.json was unreadable; "
                             "entries locked. Protective exits active. "
                             "Clear via /control/clear-safe-lock after checking MT5.")
        if st.get("status") == STOPPED:
            return STOPPED, "⛔ STOPPED — Stop All engaged. Re-arm to resume."
        if not armed or not grid:
            return IDLE, "IDLE — no armed grid."
        direction = armed["direction"].upper()
        low = float(armed["range_low"])
        high = float(armed["range_high"])
        entry_px = self._entry_price(direction, px)
        in_range = (entry_px is not None
                    and low - 1e-9 <= entry_px <= high + 1e-9)
        block = self._entry_block_reason(px)
        if st.get("paused"):
            return PAUSED, ("⏸ PAUSED — new L1/L2/L3 blocked; "
                            "protective exits (TP/BE/trail/Basket SL/Daily Cap) "
                            "still active.")

        # Price outside range and nothing open -> WAITING_FOR_RANGE (rule 1).
        if not positions and not in_range:
            if px["has_price"]:
                banner = (f"⏳ WAITING_FOR_RANGE — price {entry_px:.2f} outside "
                          f"[{low:.2f}, {high:.2f}]. No entry until price "
                          f"trades inside the range (never chase / never "
                          f"clamp entry).")
            else:
                banner = ("⏳ WAITING_FOR_RANGE — no price from bridge yet. "
                          "No blind entries.")
            return WAITING_FOR_RANGE, banner

        # Price in range but a gate blocks new entries.
        if block and not positions:
            return WAITING_FOR_RANGE, f"🚧 {block}"

        # --- Place layers (flat 0.01, max 3, inside user range only). ---
        max_layers = self.s.max_layers
        filled = len(grid.get("layers_filled", []))
        free_margin = None
        try:
            acct = self.bridge.account_info() if self.bridge else None
            free_margin = float((acct or {}).get("free_margin", 0.0)) or None
        except Exception:
            free_margin = None
        if free_margin is None:
            free_margin = 1e9  # dry-run paper: margin checked by preview only

        if not positions and in_range and not block:
            # L1: first touch inside the range, at the live executable price.
            need = required_margin(entry_px, self.s.base_volume,
                                   500, self.s.contract_size)
            if need > free_margin:
                return WAITING_FOR_RANGE, (
                    f"🚧 Oversized: margin ${need:.2f} > free "
                    f"${free_margin:.2f} — L1 blocked")
            self._open_layer(1, direction, entry_px, float(
                armed.get("volume", self.s.base_volume)))
            positions = self._positions()
        elif positions and not block and filled < max_layers and in_range:
            # L2/L3: averaging steps anchored on the actual L1 fill.
            anchor = float(grid.get("anchor_price",
                                    weighted_average_entry(positions)))
            planned = plan_layers(direction, anchor, self.s.grid_step_price,
                                  low, high,
                                  float(armed.get("volume",
                                                  self.s.base_volume)),
                                  max_layers)
            if filled < len(planned) and entry_px is not None:
                level = planned[filled].price
                trigger = (entry_px >= level - 1e-9 if direction == "SELL"
                           else entry_px <= level + 1e-9)
                if trigger:
                    need = required_margin(entry_px, self.s.base_volume,
                                           500, self.s.contract_size)
                    if need <= free_margin:
                        self._open_layer(filled + 1, direction, entry_px,
                                         float(armed.get(
                                             "volume", self.s.base_volume)))
                        positions = self._positions()

        # --- Status + banner. ---
        if positions:
            vol = sum(float(p.get("volume", 0.0)) for p in positions)
            avg = weighted_average_entry(positions)
            net = basket_net_pnl(positions, self.s.est_comm_per_lot_side_usd)
            n = len(grid.get("layers_filled", []))
            extra = f" · 🚧 {block}" if block else ""
            if not in_range and entry_px is not None:
                extra += (f" · price {entry_px:.2f} outside range — "
                          f"no new layers")
            return ACTIVE_GRID, (
                f"🟢 ACTIVE_GRID — {direction} {n}/{max_layers} layers · "
                f"{vol:.2f} lots · avg {avg:.2f} · net {net:+.2f} USD · "
                f"Basket SL ${self.s.basket_sl_usd:.0f} · Daily Cap "
                f"${self.s.daily_loss_cap_usd:.0f}{extra}")
        return WAITING_FOR_RANGE, (
            f"⏳ WAITING_FOR_RANGE — armed {direction} [{low:.2f}, "
            f"{high:.2f}], waiting for price to trade inside"
            + (f" · 🚧 {block}" if block else ""))

    # ------------------------------------------------------------------ tick
    def _maybe_roll_day(self) -> None:
        st = self.state
        today = datetime.now(timezone.utc).date().isoformat()
        if st.get("daily_date") != today:
            st["daily_date"] = today
            st["daily_pnl_usd"] = 0.0
            if st.get("circuit_breaker"):
                st["circuit_breaker"] = False
                if st.get("status") == STOPPED:
                    st["status"] = IDLE
                self._event("new_day", "Daily counters reset — circuit "
                                      "breaker cleared")

    def _heal_grid(self) -> None:
        """Self-heal: armed state without runtime grid (legacy state file)."""
        st = self.state
        armed = st.get("armed")
        if armed and not st.get("grid"):
            st["grid"] = {
                "direction": armed.get("direction", "BUY"),
                "range_low": armed.get("range_low"),
                "range_high": armed.get("range_high"),
                "volume": armed.get("volume", self.s.base_volume),
                "layers_filled": [], "anchor_price": None, "ever_filled": False,
                "tp1_hit": False, "tp2_hit": False, "be_shifted": False,
                "be_price": None, "trail_sl": None, "best_price": None,
                "realized_pnl": 0.0,
            }

    def tick(self) -> dict:
        """One management tick (~1s). Never raises."""
        st = self.state
        try:
            self._maybe_roll_day()
            self._heal_grid()
            tick = self._get_tick()
            px = self._price_ctx(tick)
            positions = self._positions()
            self._mark_paper(px)

            # 1) Protective exits FIRST — never gated (rule 2). Basket SL
            #    runs before the day cap so its reason label stays correct;
            #    the cap then judges total day loss (realized + floating).
            positions = self._protect(px, positions)
            positions = self._check_daily_cap(positions)
            self._watchdog_checks(px)
            # Basket finished? -> complete + IDLE (and NEVER re-open L1
            # automatically — that would be a blind re-entry; rule 1).
            grid = st.get("grid")
            if grid and not positions and grid.get("ever_filled"):
                self._complete_grid("all positions closed")

            # 2) State machine + gated entries.
            status, banner = self._entries(px, positions)
            st["status"] = status

            armed = st.get("armed") or {}
            grid = st.get("grid") or {}
            entry_px = (self._entry_price(armed.get("direction", "BUY"), px)
                        if armed else None)
            st["manager"] = {
                "status": status,
                "banner": banner,
                "in_range": (None if not armed or entry_px is None else
                             float(armed["range_low"]) - 1e-9 <= entry_px
                             <= float(armed["range_high"]) + 1e-9),
                "range_low": armed.get("range_low"),
                "range_high": armed.get("range_high"),
                "direction": armed.get("direction"),
                "entry_price": entry_px,
                "bid": px["bid"], "ask": px["ask"],
                "spread_points": px["spread_points"],
                "tick_age_s": round(px["tick_age_s"], 1),
                "stale": px["stale"],
                "layers_filled": len(grid.get("layers_filled", [])),
                "max_layers": self.s.max_layers,
                "total_volume": round(sum(float(p.get("volume", 0.0))
                                          for p in positions), 2),
                "avg_entry": grid.get("avg_entry"),
                "be_price": grid.get("be_price"),
                "tp1_price": grid.get("tp1_price"),
                "tp2_price": grid.get("tp2_price"),
                "trail_sl": grid.get("trail_sl"),
                "tp1_hit": bool(grid.get("tp1_hit")),
                "tp2_hit": bool(grid.get("tp2_hit")),
                "be_shifted": bool(grid.get("be_shifted")),
                "basket_net_pnl": round(basket_net_pnl(
                    positions, self.s.est_comm_per_lot_side_usd), 2),
                "basket_sl_usd": self.s.basket_sl_usd,
                "daily_pnl_usd": st.get("daily_pnl_usd", 0.0),
                "daily_total_pnl_usd": round(
                    self._day_total_pnl(positions)[2], 2),
                "daily_loss_cap_usd": self.s.daily_loss_cap_usd,
                "circuit_breaker": bool(st.get("circuit_breaker")),
                "paused": bool(st.get("paused")),
                "sl_mode": "basket (no per-leg SL until BE+fees)"
                           if self.s.max_layers > 1 else "per-leg ATR",
                "managed_positions": len(positions),
                "dry_run": self.s.dry_run,
                "updated_at": self._now(),
            }
        except Exception:
            log.exception("grid-manager tick failed (loop continues)")
        self._persist()
        return st.get("manager", {})

    # ------------------------------------------------------------- lifecycle
    def arm_grid(self, direction: str, range_low: float, range_high: float,
                 volume: float) -> dict:
        """Arm a grid -> WAITING_FOR_RANGE. The ONLY entry path (no chasing)."""
        st = self.state
        if st.get("safe_lock"):
            return {"ok": False,
                    "reason": "State lock active — engine_state.json was "
                              "unreadable; clear via /control/clear-safe-lock"}
        if st.get("paused"):
            return {"ok": False, "reason": "Entries paused"}
        if st.get("circuit_breaker"):
            return {"ok": False,
                    "reason": "Daily loss cap circuit breaker active — "
                              "blocked until next UTC day"}
        st["armed"] = {
            "direction": direction.upper(),
            "range_low": float(range_low), "range_high": float(range_high),
            "volume": float(volume),
            "armed_at": self._now(), "dry_run": self.s.dry_run,
            "symbol": self.s.mt5_symbol, "magic": self.s.mt5_magic,
        }
        st["grid"] = {
            "direction": direction.upper(),
            "range_low": float(range_low), "range_high": float(range_high),
            "volume": float(volume),
            "layers_filled": [], "anchor_price": None, "ever_filled": False,
            "tp1_hit": False, "tp2_hit": False, "be_shifted": False,
            "be_price": None, "trail_sl": None, "best_price": None,
            "realized_pnl": 0.0,
        }
        st["layers_opened"] = 0
        st["status"] = WAITING_FOR_RANGE
        self._event("armed", f"{direction.upper()} grid armed "
                            f"[{range_low:.2f}, {range_high:.2f}] "
                            f"({volume:.2f}x{self.s.max_layers}, "
                            f"dry_run={self.s.dry_run})")
        self._persist()
        return {"ok": True, "status": st["status"]}

    def on_pause_toggled(self) -> None:
        st = self.state
        if st.get("paused") and st.get("armed"):
            st["status"] = PAUSED
        self.tick()

    def on_stop_all(self, close_confirmed: bool) -> None:
        st = self.state
        if close_confirmed:
            self._close_all(self._positions(), "stop_all")
        st["armed"] = None
        st["grid"] = None
        st["status"] = STOPPED
        self._event("stop_all", f"Stop All (close_confirmed={close_confirmed})"
                                f" — TRADING_ENABLED=false persisted")
        self._persist()

    # ------------------------------------------------------------- reconcile
    def reconcile_on_startup(self) -> dict:
        """Reconcile persisted state vs GET /positions (strict symbol+magic).

        Never auto-closes anything — reports drift and adopts live state.
        """
        st = self.state
        live = self._live_positions()
        orders = self._live_orders()
        rep = reconcile(st, live, orders)
        rep["scope"] = f"symbol={self.s.mt5_symbol} magic={self.s.mt5_magic}"
        rep["at"] = self._now()
        armed = st.get("armed")
        if armed and live and not self.s.dry_run:
            # Adopt live basket after restart (manage it, never close blindly).
            grid = st.get("grid") or {
                "direction": armed.get("direction", "BUY"),
                "range_low": armed.get("range_low"),
                "range_high": armed.get("range_high"),
                "volume": armed.get("volume", self.s.base_volume),
                "layers_filled": [], "anchor_price": None, "ever_filled": False,
                "tp1_hit": False, "tp2_hit": False, "be_shifted": False,
                "be_price": None, "trail_sl": None, "best_price": None,
                "realized_pnl": 0.0,
            }
            known = {f.get("ticket") for f in grid.get("layers_filled", [])}
            for p in sorted(live, key=lambda x: x.get("ticket", 0)):
                if p.get("ticket") not in known:
                    grid["layers_filled"].append(
                        {"layer": len(grid["layers_filled"]) + 1,
                         "price": float(p.get("price_open", 0.0)),
                         "volume": float(p.get("volume", 0.0)),
                         "ticket": p.get("ticket"), "sl": "adopted"})
            if grid.get("anchor_price") is None and grid["layers_filled"]:
                grid["anchor_price"] = grid["layers_filled"][0]["price"]
            grid["ever_filled"] = bool(grid["layers_filled"])
            st["grid"] = grid
            st["layers_opened"] = len(grid["layers_filled"])
            st["status"] = ACTIVE_GRID
            rep["adopted"] = len(live)
        elif armed and not live and not self.s.dry_run \
                and int(st.get("layers_opened", 0)) > 0:
            rep["drift"].append(
                "armed grid has no live scoped positions/orders — closed "
                "externally; disarming grid (drift reported, nothing closed)")
            rep["reconciled"] = False
            st["armed"] = None
            st["grid"] = None
            st["layers_opened"] = 0
            st["status"] = IDLE
        elif not armed and st.get("status") in (WAITING_FOR_RANGE, ACTIVE_GRID):
            st["status"] = IDLE
        st["reconcile"] = rep
        self._event("reconcile", f"startup: {len(live)} live scoped pos, "
                                f"{len(orders)} orders, drift="
                                f"{len(rep['drift'])}")
        self._persist()
        return rep
