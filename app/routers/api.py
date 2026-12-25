"""JSON API: tick/rates/positions/orders/preview/macro/state/arm."""
from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from src.engine.atr import atr_readout
from src.engine.config import settings
from src.engine.grid import plan_layers, weighted_average_entry
from src.engine.macro import load_events, macro_status
from src.engine.manager import tick_age_seconds
from src.engine.risk import basket_net_pnl, evaluate_entry

router = APIRouter()


class PreviewRequest(BaseModel):
    direction: str = "BUY"
    range_low: float
    range_high: float
    entry_price: float | None = None
    volume: float = 0.01


class ArmRequest(BaseModel):
    direction: str
    range_low: float
    range_high: float
    entry_price: float | None = None
    volume: float = 0.01
    confirm: bool = False


def _bridge(request: Request):
    return request.app.state.bridge


def _tick_age(tick: dict | None) -> float:
    return tick_age_seconds(tick)


def _atr(request: Request):
    b = _bridge(request)
    data = b.rates(settings.mt5_symbol, settings.mt5_timeframe, 60) if b else None
    rates = (data or {}).get("rates", [])
    return atr_readout(rates, settings.atr_period), rates


def _manager(request: Request):
    return getattr(request.app.state, "manager", None)


def _preview_logic(request: Request, direction: str, range_low: float, range_high: float, entry_price: float | None, volume: float):
    b = _bridge(request)
    tick = b.tick(settings.mt5_symbol) if b else None
    health = b.health() if b else None
    account = b.account_info() if b else None
    atr_info, _rates = _atr(request)
    direction = direction.upper()
    bid = float((tick or {}).get("bid", 3637.0))
    ask = float((tick or {}).get("ask", bid + 0.25))
    spread = int((tick or {}).get("spread_points", max(0, round((ask - bid) / 0.01))))
    # Live executable entry price (SELL hits bid, BUY lifts ask).
    live_entry = ask if direction == "BUY" else bid
    in_range = (range_low - 1e-9 <= live_entry <= range_high + 1e-9) \
        if tick else False
    # NEVER silently clamp the entry (rule 1): out-of-range is reported, and
    # `entry` below is only the *projected first-touch* price for level math.
    if entry_price is not None:
        entry = entry_price
    elif in_range:
        entry = live_entry
    else:
        entry = min(max(live_entry, range_low), range_high)  # projection only
    projected_only = entry_price is None and not in_range
    free_margin = float((account or health or {}).get("free_margin", 283.35))
    leverage = int((account or health or {}).get("leverage", 500))
    term_allowed = bool((health or {}).get("term_trade_allowed", False))
    positions_data = b.positions(settings.mt5_symbol, settings.mt5_magic) if b else None
    positions = [p for p in (positions_data or {}).get("positions", [])
                 if p.get("symbol", settings.mt5_symbol) == settings.mt5_symbol
                 and int(p.get("magic", settings.mt5_magic)) == settings.mt5_magic]
    result = evaluate_entry(
        direction=direction, entry_price=entry, volume=volume,
        leverage=leverage, free_margin=free_margin,
        atr_5m=atr_info["atr"], spread_points=spread,
        max_spread_points=settings.max_spread_points,
        tick_age_s=_tick_age(tick), max_tick_age_s=settings.max_tick_age_s,
        market_open=True, term_trade_allowed=term_allowed or settings.dry_run,
        dry_run=settings.dry_run, trading_enabled=True,  # preview ignores master switch; arm enforces it
        paused=request.app.state.engine_state.get("paused", False),
        current_layers=len(positions), max_layers=settings.max_layers,
        max_risk_per_trade_usd=settings.max_risk_per_trade_usd,
        est_comm_per_lot_side=settings.est_comm_per_lot_side_usd,
        stops_level_points=20, point=settings.point, contract_size=settings.contract_size,
        atr_multiplier=settings.atr_multiplier, tp1_r=settings.tp1_r, tp2_r=settings.tp2_r,
        min_net_profit_usd=settings.min_net_profit_usd,
    )
    layers = plan_layers(direction, entry, settings.grid_step_price, range_low, range_high, volume, settings.max_layers)
    grid_mode = settings.max_layers > 1
    return {
        "direction": direction, "range_low": range_low, "range_high": range_high,
        "entry_price": round(entry, 2),
        "live_entry_price": round(live_entry, 2) if tick else None,
        "in_range": in_range,
        "projected_entry_only": projected_only,
        "entry_note": ("Price is INSIDE the range — L1 can fill at market."
                       if in_range else
                       ("Live price OUTSIDE the range — if you arm, the grid "
                        "stays WAITING_FOR_RANGE; the price shown is only the "
                        "projected first-touch level, NOT a clamped entry."
                        if tick else
                        "No tick from bridge — cannot evaluate live price.")),
        "bid": bid, "ask": ask, "spread_points": spread,
        "atr": atr_info, "ok": result.ok, "reason": result.reason,
        "required_margin": round(result.required_margin, 2),
        "sl_distance": round(result.sl_distance, 2), "risk_usd": round(result.risk_usd, 2),
        # Rule 3: in grid mode there is NO per-leg ATR SL — basket protects.
        "sl_mode": ("basket" if grid_mode else "per_leg"),
        "sl_price": (None if grid_mode else
                     round(entry - result.sl_distance, 2) if direction == "BUY"
                     else round(entry + result.sl_distance, 2)),
        "sl_note": ("Grid mode: NO per-leg SL. Basket SL "
                    f"${settings.basket_sl_usd:.0f} + Daily Loss Cap "
                    f"${settings.daily_loss_cap_usd:.0f} protect while "
                    "layers build; SL moves to BE+fees after TP1 partial."
                    if grid_mode else "Single-leg mode: per-leg ATR SL."),
        "fee_buffer_usd": round(result.fee_buffer, 4),
        "breakeven_price": round(result.breakeven_price, 2),
        "tp1_price": round(result.tp1_price, 2), "tp2_price": round(result.tp2_price, 2),
        "trail_distance": round(result.trail_distance, 2),
        "layers": [{"layer": l.layer, "price": l.price, "volume": l.volume} for l in layers],
        "dry_run": settings.dry_run, "trading_enabled": settings.trading_enabled,
        "term_trade_allowed": term_allowed, "tick_age_s": round(_tick_age(tick), 2),
        "free_margin": free_margin, "leverage": leverage,
    }


@router.get("/health")
def health(request: Request):
    b = _bridge(request)
    h = b.health() if b else None
    return {"bridge": h, "dry_run": settings.dry_run, "trading_enabled": settings.trading_enabled,
            "symbol": settings.mt5_symbol, "magic": settings.mt5_magic,
            "state": request.app.state.engine_state}


@router.get("/tick")
def tick(request: Request):
    b = _bridge(request)
    t = b.tick(settings.mt5_symbol) if b else None
    atr_info, _ = _atr(request)
    return {"tick": t, "atr": atr_info, "tick_age_s": _tick_age(t)}


@router.get("/rates")
def rates(request: Request, count: int = 60):
    b = _bridge(request)
    return b.rates(settings.mt5_symbol, settings.mt5_timeframe, count) if b else {"rates": []}


@router.get("/positions")
def positions(request: Request):
    b = _bridge(request)
    data = b.positions(settings.mt5_symbol, settings.mt5_magic) if b else {"positions": []}
    pos = [p for p in (data or {}).get("positions", [])
           if p.get("symbol", settings.mt5_symbol) == settings.mt5_symbol
           and int(p.get("magic", settings.mt5_magic)) == settings.mt5_magic]
    # DRY_RUN: surface the manager's paper basket (labeled simulated).
    paper = list(request.app.state.engine_state.get("paper_positions", [])) \
        if settings.dry_run else []
    shown = pos + paper
    net = basket_net_pnl(shown, settings.est_comm_per_lot_side_usd)
    return {"positions": shown, "live_positions": len(pos),
            "paper_positions": len(paper),
            "net_pnl_after_fees": round(net, 2),
            "weighted_avg_entry": weighted_average_entry(shown) if shown else None}


@router.get("/orders")
def orders(request: Request):
    b = _bridge(request)
    return b.orders(settings.mt5_symbol, settings.mt5_magic) if b else {"orders": []}


@router.get("/preview")
def preview_get(request: Request, direction: str = "BUY", range_low: float = 3630.0, range_high: float = 3650.0, entry_price: float | None = None, volume: float = 0.01):
    return _preview_logic(request, direction, range_low, range_high, entry_price, volume)


@router.post("/preview")
def preview_post(req: PreviewRequest, request: Request):
    return _preview_logic(request, req.direction, req.range_low, req.range_high, req.entry_price, req.volume)


@router.get("/macro")
def macro(request: Request):
    events, stale = load_events(settings.macro_cache_path)
    return macro_status(events, stale=stale, tz_name=settings.telegram_timezone,
                        warn_60m_s=settings.macro_warn_60m_s, warn_15m_s=settings.macro_warn_15m_s)


@router.get("/state")
def state(request: Request):
    return request.app.state.engine_state


@router.get("/manager")
def manager_status(request: Request):
    """Live grid-manager snapshot: status machine, banner, levels, events."""
    st = request.app.state.engine_state
    return {"status": st.get("status", "IDLE"),
            "manager": st.get("manager", {}),
            "armed": st.get("armed"),
            "grid": st.get("grid"),
            "events": st.get("events", [])[-10:],
            "reconcile": st.get("reconcile")}


@router.post("/arm")
def arm(req: ArmRequest, request: Request):
    if not req.confirm:
        return {"ok": False, "reason": "Explicit confirmation required (confirm=true). Click BUY/SELL to confirm."}
    if req.direction.upper() not in ("BUY", "SELL"):
        return {"ok": False, "reason": "direction must be BUY or SELL"}
    if req.range_high <= req.range_low:
        return {"ok": False, "reason": "range_high must be > range_low"}
    preview = _preview_logic(request, req.direction, req.range_low,
                             req.range_high, req.entry_price, req.volume)
    mgr = _manager(request)
    if mgr is None:  # tests / degraded mode without lifespan
        return {"ok": False, "reason": "grid manager not running",
                "preview": preview}
    # The manager owns ALL entries from here: it will WAITING_FOR_RANGE
    # until price trades inside [low, high] — never a blind market entry,
    # never a clamped entry price, never chasing.
    res = mgr.arm_grid(req.direction, req.range_low, req.range_high,
                       req.volume)
    if not res.get("ok"):
        return {"ok": False, "reason": res.get("reason", "arm failed"),
                "preview": preview}
    mgr.tick()  # immediately reflect in-range / gating status + banner
    st = request.app.state.engine_state
    return {
        "ok": True, "dry_run": settings.dry_run,
        "status": st.get("status"),
        "preview": preview, "order_result": None,
        "message": (f"Grid armed ({st.get('status')}). "
                    + ("DRY RUN — simulation only, no live order. "
                       if settings.dry_run else "")
                    + ("Price is inside the range — L1 fills on next tick "
                       "if spread/tick gates pass."
                       if preview["in_range"] else
                       "Price is OUTSIDE the range — the engine will wait "
                       "(WAITING_FOR_RANGE, banner shown). No entry, no "
                       "chasing until price trades inside.")),
    }


class MockControlRequest(BaseModel):
    price: float | None = None
    spread_points: int | None = None
    age_s: float | None = None


@router.post("/mock/{action}")
def mock_control(action: str, request: Request,
                 req: MockControlRequest | None = None):
    """DRY_RUN-only convenience: forward scenario controls to the mock bridge.

    Browser-facing code calls this relative URL; the dashboard proxies to
    the bridge host (browser never talks to 127.0.0.1:5001 directly).
    """
    if not settings.dry_run:
        return {"ok": False, "reason": "mock controls are DRY_RUN only"}
    if action not in ("price", "spread", "tick-age", "reset"):
        return {"ok": False, "reason": "unknown mock control"}
    b = _bridge(request)
    if b is None:
        return {"ok": False, "reason": "no bridge configured"}
    payload = ({k: v for k, v in req.model_dump().items() if v is not None}
               if req else {})
    res = b._post(f"/mock/{action}", payload)
    return res or {"ok": False, "reason": "bridge unreachable or not mock mode"}
