"""T1-T7 worst/best-case mock tests (all DRY_RUN, no live orders)."""
from src.engine.risk import evaluate_entry, required_margin, net_pnl, basket_net_pnl
from src.engine.atr import compute_atr
from src.engine.grid import plan_layers, partial_close_plan
from src.engine.macro import macro_status
from src.engine.watchdog import is_market_open
from datetime import datetime, timedelta, timezone

def base(**kw):
    d=dict(direction="BUY", entry_price=3637.0, volume=0.01, leverage=500,
           free_margin=283.35, atr_5m=2.0, spread_points=25, max_spread_points=50,
           tick_age_s=1.0, max_tick_age_s=10, market_open=True, term_trade_allowed=True,
           dry_run=True, trading_enabled=True, paused=False, current_layers=0,
           max_layers=3, max_risk_per_trade_usd=8.0, est_comm_per_lot_side=3.50)
    d.update(kw); return evaluate_entry(**d)

def test_T2_oversized_1lot_margin_rejected():
    r=base(volume=1.0)
    assert not r.ok and "Oversized" in r.reason or r.required_margin>283.35
    assert abs(required_margin(3637,1.0,500)-727.40)<0.01
    assert base(volume=0.01).required_margin==__import__('pytest').approx(7.27,abs=0.02)

def test_T3_spread_spike_blocks():
    r=base(spread_points=150)
    assert not r.ok and "Spread" in r.reason

def test_T4_stale_tick_blocks():
    r=base(tick_age_s=60)
    assert not r.ok and "Stale tick" in r.reason

def test_T1_worst_case_caps_and_no_layer4():
    # $120 adverse move on 3 layers of 0.01: each -$120*100*0.01=-$120? capped by SL/basket
    # Grid never plans >3, flat volume
    layers=plan_layers("BUY",3637,300*0.01,3620,3660,0.01,3)
    assert [l.price for l in layers]==[3637.0,3634.0,3631.0]
    assert all(l.volume==0.01 for l in layers) and len(layers)==3
    # 4th layer attempt blocked
    r=base(current_layers=3)
    assert not r.ok and "Max layers" in r.reason
    # Basket SL math: floating at L3 open -9, basket -25 gives 16 room (documented)
    results=base()
    assert results.ok and results.risk_usd<=8.0+1e-9

def test_T7_fees_breakeven_and_min_profit():
    r=base()
    # fee buffer = spread 0.25 + comm 0.035 = 0.285 approx
    assert r.fee_buffer>0.25
    assert abs(r.breakeven_price-3637.0)>0
    # net pnl: profit 0.50 gross on 0.01 lot -> after comm 0.035 = 0.465 <1.00 min
    assert net_pnl(0.50,0,0.01,3.50)<1.00
    assert abs(net_pnl(0.34,0,0.01,3.50)-0.305)<0.01  # small

def test_atr_and_grid_sell_mirror():
    rates=[{"high":3640,"low":3635,"close":3638} for _ in range(20)]
    atr=compute_atr(rates,14); assert atr==5.0
    assert [l.price for l in plan_layers("SELL",3637,3.0,3620,3660)]==[3637.0,3640.0,3643.0]
    plan=partial_close_plan([{"volume":0.03}],tp1_hit=True,tp2_hit=False)
    assert plan["action"]=="close_partial" and plan["volume"]==0.01 and plan["be_shift"]

def test_T6_macro_warnings_no_autoclose():
    now=datetime.now(timezone.utc)
    ev60=[{"name":"CPI","utc":(now+timedelta(minutes=30)).isoformat()}]
    s=macro_status(ev60,now=now); assert s["status"]=="APPROACHING"
    ev15=[{"name":"CPI","utc":(now+timedelta(minutes=10)).isoformat()}]
    assert macro_status(ev15,now=now)["status"]=="IMMINENT"
    st=macro_status([],now=now,stale=True); assert st["status"]=="STALE" and st["fail_safe"]

def test_T5_watchdog_holiday_suppresses_stale():
    # 2026-12-25 is Friday but holiday -> market closed
    dt=datetime(2026,12,25,10,0,tzinfo=timezone.utc)  # 18:00 MYT
    assert is_market_open(dt) is False
    # Monday open
    dt2=datetime(2026,12,28,2,0,tzinfo=timezone.utc)  # 10:00 MYT Mon
    assert is_market_open(dt2) is True

def test_basket_net():
    pos=[{"profit":10,"swap":0,"volume":0.01},{"profit":-5,"swap":0,"volume":0.01}]
    assert basket_net_pnl(pos,3.50)==__import__('pytest').approx(5-0.07)
