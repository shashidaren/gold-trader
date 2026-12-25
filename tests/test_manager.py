"""Grid-manager lifecycle tests — DRY_RUN=true against tests/mocks/mock_bridge.py.

Covers the expert-trader rules:
  R1 state machine IDLE -> WAITING_FOR_RANGE -> ACTIVE_GRID -> PAUSED/STOPPED,
     never silently clamping entry / chasing market;
  R2 asymmetric spread/stale gates — entries blocked, protective exits never;
  R3 true grid mode — no per-leg ATR SLs, Basket SL + Daily Loss Cap protect
     while layers build, SL only after TP1 BE+fees shift, then ATR trail;
  R4 full lifecycle on the user's exact SELL 3661-3667 range;
  R5 strict scope symbol=XAUUSD.s magic=37571431 on startup reconciliation.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from src.engine.config import Settings
from src.engine.manager import (ACTIVE_GRID, IDLE, PAUSED, STOPPED,
                                WAITING_FOR_RANGE, GridManager)
from src.engine.state import default_state
from tests.mocks.mock_bridge import MockBridge

LOW, HIGH = 3661.0, 3667.0  # the user's SELL range


def make_mgr(tmp_path, bridge=None, **settings_kw):
    kw = dict(dry_run=True, trading_enabled=False,
              state_path=str(tmp_path / "engine_state.json"),
              data_dir=str(tmp_path))
    kw.update(settings_kw)
    s = Settings(**kw)
    b = bridge or MockBridge(price=3637.0)
    st = default_state()
    m = GridManager(s, b, st, watchdog=None)
    return m, b, st


def arm_sell(m):
    return m.arm_grid("SELL", LOW, HIGH, 0.01)


# ---------------------------------------------------------------- R1: states
def test_idle_to_waiting_to_active(tmp_path):
    m, b, st = make_mgr(tmp_path)
    assert st["status"] == IDLE
    m.tick()
    assert st["status"] == IDLE

    # Arm while price (3637) is OUTSIDE the range -> WAITING_FOR_RANGE.
    assert arm_sell(m)["ok"]
    assert st["status"] == WAITING_FOR_RANGE
    for _ in range(5):
        m.tick()
    assert st["status"] == WAITING_FOR_RANGE
    assert st["paper_positions"] == []          # no blind entry, no clamp
    assert st["manager"]["in_range"] is False
    assert "WAITING_FOR_RANGE" in st["manager"]["banner"]
    assert st["manager"]["entry_price"] == pytest.approx(3637.0)  # live, unclamped

    # Price trades inside the range -> L1 fills at the live price.
    b.set_price(3661.5)  # SELL fills on bid
    m.tick()
    assert st["status"] == ACTIVE_GRID
    assert len(st["paper_positions"]) == 1
    pos = st["paper_positions"][0]
    assert pos["price_open"] == pytest.approx(3661.5)
    assert pos["volume"] == 0.01 and pos["magic"] == 37571431
    assert pos["symbol"] == "XAUUSD.s"
    assert pos["sl"] is None                    # R3: no per-leg SL in grid mode
    assert "ACTIVE_GRID" in st["manager"]["banner"]


def test_waiting_never_chases(tmp_path):
    m, b, st = make_mgr(tmp_path)
    arm_sell(m)
    b.set_price(3675.0)  # above the range
    for _ in range(5):
        m.tick()
    assert st["status"] == WAITING_FOR_RANGE
    assert st["paper_positions"] == []
    b.set_price(3600.0)  # far below
    for _ in range(5):
        m.tick()
    assert st["status"] == WAITING_FOR_RANGE
    assert st["paper_positions"] == []


# --------------------------------------------------- R2: asymmetric gates
def _two_layer_grid(tmp_path):
    """SELL 3661-3667 with L1@3661 and L2@3664 filled (normal spread)."""
    m, b, st = make_mgr(tmp_path)
    arm_sell(m)
    b.set_price(3661.0)
    m.tick()                       # L1 @3661
    b.set_price(3664.0)
    m.tick()                       # L2 @3664 (averaging up, $3 step)
    assert len(st["paper_positions"]) == 2
    return m, b, st


def test_wide_spread_blocks_entries_not_exits(tmp_path):
    m, b, st = _two_layer_grid(tmp_path)
    b.set_spread(150)             # > MAX_SPREAD_POINTS=50
    b.set_price(3667.0)           # would trigger L3 if entries were allowed
    m.tick()
    assert len(st["paper_positions"]) == 2          # L3 blocked
    assert st["status"] == ACTIVE_GRID              # grid stays active
    assert "Spread 150pts" in st["manager"]["banner"]
    # Protective TP1 must STILL fire on the same wide spread. Closing a SELL
    # basket buys at the inflated ask (+$1.50 here), so the bid must fall
    # far enough that the EXECUTABLE exit price genuinely crosses TP1.
    tp1 = st["manager"]["tp1_price"]
    b.set_price(tp1 - 2.5)
    m.tick()
    assert st["grid"]["tp1_hit"] is True            # partial close happened
    assert len(st["paper_positions"]) == 1          # oldest leg closed


def test_stale_tick_blocks_entries_not_basket_sl(tmp_path):
    m, b, st = _two_layer_grid(tmp_path)
    b.set_tick_age(60.0)          # > MAX_TICK_AGE_S=10
    b.set_price(3667.0)
    m.tick()
    assert len(st["paper_positions"]) == 2          # entry blocked
    assert "Stale tick" in st["manager"]["banner"]
    # Basket SL must STILL fire on a stale tick (hard protection).
    b.set_price(3680.0)           # adverse spike on 0.02 lots -> deep loss
    m.tick()
    assert st["paper_positions"] == []              # closed protectively
    types = [e["type"] for e in st["events"]]
    assert "basket_sl" in types                    # basket closed on stale tick
    # The realized loss also breached the $25 daily cap -> day stopped.
    assert "circuit_breaker_tripped" in types
    assert st["circuit_breaker"] is True
    assert st["status"] == STOPPED


# --------------------------------------------------- R3: grid SL doctrine
def test_no_per_leg_sl_until_be_shift(tmp_path):
    m, b, st = _two_layer_grid(tmp_path)
    assert all(p["sl"] is None for p in st["paper_positions"])  # building
    tp1 = st["manager"]["tp1_price"]
    b.set_price(tp1 - 0.5)
    m.tick()                                         # TP1 partial close
    assert st["grid"]["tp1_hit"] and st["grid"]["be_shifted"]
    assert len(st["paper_positions"]) == 1
    be = st["grid"]["be_price"]
    assert st["paper_positions"][0]["sl"] == be      # SL only NOW: BE+fees


def test_basket_sl_protects_while_layers_build(tmp_path):
    m, b, st = make_mgr(tmp_path)
    arm_sell(m)
    b.set_price(3661.0)
    m.tick()                                   # L1 only, no per-leg SL at all
    b.set_price(3690.0)                        # +29 adverse -> net < -25
    m.tick()
    assert st["paper_positions"] == []         # basket closed by hard SL
    types = [e["type"] for e in st["events"]]
    assert "basket_sl" in types
    assert st["daily_pnl_usd"] <= -25.0        # loss realized for the day
    # realized -29 breaches the $25 daily cap too -> day stopped.
    assert "circuit_breaker_tripped" in types
    assert st["status"] == STOPPED


def test_daily_loss_cap_trips_breaker_and_blocks(tmp_path):
    # (a) realized loss at the cap with NOTHING open -> stopped, re-entry blocked
    m, b, st = make_mgr(tmp_path)
    assert arm_sell(m)["ok"]
    st["daily_pnl_usd"] = -25.0
    m.tick()
    assert st["circuit_breaker"] is True
    assert st["status"] == STOPPED and st["armed"] is None
    res = arm_sell(m)
    assert not res["ok"] and "circuit breaker" in res["reason"]
    # next UTC day resets it
    st["daily_date"] = "2026-12-24"
    m.tick()
    assert st["circuit_breaker"] is False
    assert st["status"] == IDLE
    assert arm_sell(m)["ok"]                  # re-arm allowed next day

    # (b) open basket: basket SL realizes the loss, cap then stops the day
    m2, b2, st2 = make_mgr(tmp_path / "b")
    st2["daily_pnl_usd"] = -20.0              # some realized loss already
    arm_sell(m2)
    b2.set_price(3661.0)
    m2.tick()                                  # L1 fills
    b2.set_price(3690.0)                       # crash -> basket SL realizes
    m2.tick()
    assert st2["paper_positions"] == []
    types = [e["type"] for e in st2["events"]]
    assert "basket_sl" in types and "circuit_breaker_tripped" in types
    assert st2["circuit_breaker"] is True and st2["status"] == STOPPED


# --------------------------------------------- R4: full SELL 3661-3667 run
def test_full_lifecycle_sell_3661_3667(tmp_path):
    m, b, st = make_mgr(tmp_path)
    assert arm_sell(m)["ok"] and st["status"] == WAITING_FOR_RANGE

    # Build all three layers (averaging UP inside the range).
    b.set_price(3661.0); m.tick()                  # L1
    b.set_price(3664.0); m.tick()                  # L2
    b.set_price(3667.0); m.tick()                  # L3 — top of user range
    assert len(st["paper_positions"]) == 3
    assert st["layers_opened"] == 3
    assert all(p["sl"] is None for p in st["paper_positions"])
    assert st["status"] == ACTIVE_GRID

    # TP1: oldest leg closes, remainder -> BE+fees.
    tp1 = st["manager"]["tp1_price"]
    b.set_price(tp1 - 0.5); m.tick()
    assert st["grid"]["tp1_hit"] and len(st["paper_positions"]) == 2
    assert st["grid"]["be_shifted"]
    assert all(p["sl"] == st["grid"]["be_price"]
               for p in st["paper_positions"])

    # TP2: second leg closes, final leg trails 1.5*ATR.
    tp2 = st["manager"]["tp2_price"]
    b.set_price(tp2 - 0.5); m.tick()
    assert st["grid"]["tp2_hit"] and len(st["paper_positions"]) == 1
    assert st["grid"]["trail_sl"] is not None

    # Trail: push price back up through the trail stop -> close + complete.
    trail = st["grid"]["trail_sl"]
    b.set_price(trail + 1.0); m.tick()
    assert st["paper_positions"] == []
    assert st["status"] == IDLE
    assert st["armed"] is None
    assert st["last_grid"]["realized_pnl"] > 0        # best case nets positive
    types = [e["type"] for e in st["events"]]
    for expected in ("armed", "layer_filled", "be_shifted", "tp2_hit",
                     "grid_complete"):
        assert expected in types


# --------------------------------------------------- pause / stop controls
def test_pause_blocks_entries_keeps_exits(tmp_path):
    m, b, st = _two_layer_grid(tmp_path)
    st["paused"] = True
    m.on_pause_toggled()
    assert st["status"] == PAUSED
    b.set_price(3667.0)          # L3 trigger while paused
    m.tick()
    assert len(st["paper_positions"]) == 2 and st["grid"]["tp1_hit"] is False
    assert "PAUSED" in st["manager"]["banner"]
    # protective exit still fires while paused
    tp1 = st["manager"]["tp1_price"]
    b.set_price(tp1 - 0.5)
    m.tick()
    assert st["grid"]["tp1_hit"] is True


def test_stop_all_persists_stopped(tmp_path):
    m, b, st = _two_layer_grid(tmp_path)
    m.on_stop_all(close_confirmed=False)
    assert st["status"] == STOPPED and st["armed"] is None
    m.tick()
    assert st["status"] == STOPPED
    assert "STOPPED" in st["manager"]["banner"]


def test_arm_rejected_while_paused(tmp_path):
    m, b, st = make_mgr(tmp_path)
    st["paused"] = True
    res = arm_sell(m)
    assert not res["ok"] and "paused" in res["reason"].lower()


# ------------------------------------- R3 live orders: sl=0 in grid mode
def test_live_mode_grid_orders_carry_no_per_leg_sl(tmp_path):
    b = MockBridge(price=3637.0)
    b.term_trade_allowed = True
    m, b, st = make_mgr(tmp_path, bridge=b, dry_run=False,
                        trading_enabled=True)
    arm_sell(m)
    b.set_price(3661.0); m.tick()     # live L1 via bridge.order
    b.set_price(3664.0); m.tick()     # live L2
    assert len(b.orders_placed) == 2
    for payload in b.orders_placed:
        assert payload["symbol"] == "XAUUSD.s"
        assert payload["magic"] == 37571431
        assert payload["sl"] == 0.0    # grid mode: no per-leg ATR SL (R3)
    # BE shift after TP1 goes through bridge.modify.
    tp1 = st["manager"]["tp1_price"]
    b.set_price(tp1 - 0.5); m.tick()
    assert st["grid"]["be_shifted"]
    assert len(b.modifies_made) >= 1
    assert b.modifies_made[-1]["sl"] == pytest.approx(st["grid"]["be_price"])


# ------------------------------------------- R5: startup reconciliation
def test_reconcile_startup_strict_scope_and_adoption(tmp_path):
    b = MockBridge(price=3664.0)
    b.term_trade_allowed = True
    b.seed_position("SELL", 0.01, 3661.0)                    # ours
    b.seed_position("SELL", 0.01, 3664.0)                    # ours
    b.seed_position("BUY", 1.00, 3600.0, magic=999)          # foreign magic
    b.seed_position("BUY", 1.00, 3600.0, symbol="EURUSD.s")  # foreign symbol
    m, b, st = make_mgr(tmp_path, bridge=b, dry_run=False,
                        trading_enabled=True)
    st["armed"] = {"direction": "SELL", "range_low": LOW, "range_high": HIGH,
                   "volume": 0.01}
    st["layers_opened"] = 2
    rep = m.reconcile_on_startup()
    assert rep["adopted"] == 2                     # only XAUUSD.s/37571431
    assert rep["scope"] == "symbol=XAUUSD.s magic=37571431"
    assert st["status"] == ACTIVE_GRID
    assert len(st["grid"]["layers_filled"]) == 2
    assert b.closes_made == []                     # never auto-close
    assert len(b._positions) == 4                  # foreign untouched


def test_reconcile_reports_drift_when_positions_vanished(tmp_path):
    b = MockBridge(price=3664.0)                   # no live positions at all
    m, b, st = make_mgr(tmp_path, bridge=b, dry_run=False,
                        trading_enabled=True)
    st["armed"] = {"direction": "SELL", "range_low": LOW, "range_high": HIGH,
                   "volume": 0.01}
    st["layers_opened"] = 2
    rep = m.reconcile_on_startup()
    assert rep["reconciled"] is False and rep["drift"]
    assert st["armed"] is None and st["status"] == IDLE  # disarmed, reported
    assert b.closes_made == []


# ------------------------------------- Daily cap on TOTAL day loss (realized
# + floating, fee-aware). Protective closes are never gated.
def test_cap_realized_only_no_breach_when_floating_small(tmp_path):
    # realized -20 alone is inside -25; tiny floating keeps the total inside
    m, b, st = make_mgr(tmp_path)
    arm_sell(m)
    b.set_price(3661.0)
    m.tick()                                   # L1 fills
    st["daily_pnl_usd"] = -20.0
    b.set_price(3661.5)                        # ~-0.5 floating
    m.tick()
    assert st["circuit_breaker"] is False
    assert st["paper_positions"] != []         # nothing closed
    assert st["manager"]["daily_total_pnl_usd"] > -25.0


def test_cap_combined_floating_breach_closes_and_stops(tmp_path):
    # realized -10 alone is inside the cap; floating ~-16 takes the TOTAL
    # past -25 while the Basket SL ($25) has not fired -> cap closes it.
    m, b, st = make_mgr(tmp_path)
    arm_sell(m)
    b.set_price(3661.0)
    m.tick()
    st["daily_pnl_usd"] = -10.0
    assert st["daily_pnl_usd"] > -25.0         # realized-only would NOT breach
    b.set_price(3677.0)                        # adverse ~16 on 0.01 lot
    m.tick()
    assert st["paper_positions"] == []
    assert st["circuit_breaker"] is True and st["status"] == STOPPED
    types = [e["type"] for e in st["events"]]
    assert "basket_sl" not in types            # basket SL did not fire
    assert "circuit_breaker_tripped" in types
    trip = [e for e in st["events"] if e["type"] == "circuit_breaker_tripped"]
    assert "floating" in trip[-1]["detail"] and "total" in trip[-1]["detail"]


def test_cap_protective_close_not_blocked_by_pause_or_stale(tmp_path):
    # Same combined breach, but paused AND stale tick: entries are gated,
    # the cap's close must still go through.
    m, b, st = make_mgr(tmp_path)
    arm_sell(m)
    b.set_price(3661.0)
    m.tick()
    st["daily_pnl_usd"] = -10.0
    st["paused"] = True
    b.set_tick_age(60.0)                       # > MAX_TICK_AGE_S
    b.set_price(3677.0)
    m.tick()
    assert st["paper_positions"] == []
    assert st["circuit_breaker"] is True


def test_cap_no_double_trip_once_breaker_is_on(tmp_path):
    m, b, st = make_mgr(tmp_path)
    st["circuit_breaker"] = True
    st["daily_pnl_usd"] = -40.0
    m.tick()
    assert [e for e in st["events"]
            if e["type"] == "circuit_breaker_tripped"] == []
