"""JSON API: tick/rates/positions/orders/preview/macro/state/arm."""
from __future__ import annotations

import time
from datetime import datetime, timezone

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from src.engine.atr import atr_readout
from src.engine.config import settings
from src.engine.grid import plan_layers, weighted_average_entry
from src.engine.macro import load_events, macro_status
from src.engine.risk import basket_net_pnl, evaluate_entry
from src.engine.state import save_state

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


def _atr(request: Request):
    b = _bridge(request)
    data = b.rates(settings.mt5_symbol, settings.mt5_timeframe, 60) if b else None
    rates = (data or {}).get("rates", [])
    return atr_readout(rates, settings.atr_period), rates


def _preview_logic(request: Request, direction: str, range_low: float, range_high: float, entry_price: float | None, volume: float):
    b = _bridge(request)
    tick = b.tick(settings.mt5_symbol) if b else None
    health = b.health() if b else None
    account = b.account_info() if b else None
    atr_info, _rates = _atr(request)
    bid = float((tick or {}).get("bid", 3637.0))
    ask = float((tick or {}).get("ask", bid + 0.25))
    spread = int((tick or {}).get("spread_points", max(0, round((ask - bid) / 0.01))))
    mid = (bid + ask) / 2 if tick else 3637.25
    entry = entry_price if entry_price is not None else mid
    # clamp entry into range for preview
    entry = min(max(entry, range_low), range_high)
    free_margin = float((account or health or {}).get("free_margin", 283.35))
    leverage = int((account or health or {}).get("leverage", 500))
    term_allowed = bool((health or {}).get("term_trade_allowed", False))
    positions_data = b.positions(settings.mt5_symbol, settings.mt5_magic) if b else None
    positions = (positions_data or {}).get("positions", [])
    result = evaluate_entry(
        direction=direction.upper(), entry_price=entry, volume=volume,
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
    return {
        "direction": direction.upper(), "range_low": range_low, "range_high": range_high,
        "entry_price": round(entry, 2), "bid": bid, "ask": ask, "spread_points": spread,
        "atr": atr_info, "ok": result.ok, "reason": result.reason,
        "required_margin": round(result.required_margin, 2),
        "sl_distance": round(result.sl_distance, 2), "risk_usd": round(result.risk_usd, 2),
        "sl_price": round(entry - result.sl_distance, 2) if direction.upper() == "BUY" else round(entry + result.sl_distance, 2),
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
    pos = (data or {}).get("positions", [])
    net = basket_net_pnl(pos, settings.est_comm_per_lot_side_usd)
    return {"positions": pos, "net_pnl_after_fees": round(net, 2),
            "weighted_avg_entry": weighted_average_entry(pos) if pos else None}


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


@router.post("/arm")
def arm(req: ArmRequest, request: Request):
    if not req.confirm:
        return {"ok": False, "reason": "Explicit confirmation required (confirm=true). Click BUY/SELL to confirm."}
    if req.direction.upper() not in ("BUY", "SELL"):
        return {"ok": False, "reason": "direction must be BUY or SELL"}
    if req.range_high <= req.range_low:
        return {"ok": False, "reason": "range_high must be > range_low"}
    preview = _preview_logic(request, req.direction, req.range_low, req.range_high, req.entry_price, req.volume)
    state = request.app.state.engine_state
    if state.get("paused"):
        return {"ok": False, "reason": "Entries paused", "preview": preview}
    # Persist armed grid (dry-run or live)
    state["armed"] = {
        "direction": req.direction.upper(), "range_low": req.range_low,
        "range_high": req.range_high, "entry_price": preview["entry_price"],
        "volume": req.volume, "layers": preview["layers"],
        "sl_distance": preview["sl_distance"], "tp1": preview["tp1_price"],
        "tp2": preview["tp2_price"], "breakeven": preview["breakeven_price"],
        "armed_at": datetime.now(timezone.utc).isoformat(),
        "dry_run": settings.dry_run,
    }
    state["layers_opened"] = 1 if preview["layers"] else 0
    save_state(settings.state_path, state)
    # Live order only if truly live; bridge also gates.
    order_result = None
    if not settings.dry_run and settings.trading_enabled and preview["ok"]:
        b = _bridge(request)
        tick = b.tick(settings.mt5_symbol) if b else None
        price = float((tick or {}).get("ask" if req.direction.upper() == "BUY" else "bid", preview["entry_price"]))
        sl = preview["sl_price"]; tp = preview["tp1_price"]
        order_result = b.order({
            "symbol": settings.mt5_symbol, "volume": req.volume,
            "type": req.direction.upper(), "price": price, "sl": sl, "tp": tp,
            "magic": settings.mt5_magic, "deviation": settings.mt5_deviation_points,
            "filling": settings.mt5_filling_mode,
        }) if b else None
    return {"ok": True, "dry_run": settings.dry_run, "preview": preview,
            "order_result": order_result,
            "message": "Grid armed in DRY RUN (simulation only, no live order)." if settings.dry_run else "Grid armed."}
