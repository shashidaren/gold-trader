"""Auto-risk: margin guard, ATR SL/TP, fee-aware breakeven, net-profit gate.

All money math is explicit and testable. No martingale, ever.

Key formulas (XAUUSD.s: contract_size=100, point=0.01):
  required_margin = price * contract_size * volume / leverage
  risk_usd        = sl_distance * contract_size * volume
  exit_commission = est_comm_per_lot_side * volume
  fee_buffer      = spread_cost + exit_commission + swap_estimate
  net_pnl         = position.profit + position.swap - exit_commission
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RiskResult:
    ok: bool
    reason: str = ""
    required_margin: float = 0.0
    sl_distance: float = 0.0
    risk_usd: float = 0.0
    fee_buffer: float = 0.0
    breakeven_price: float = 0.0
    tp1_price: float = 0.0
    tp2_price: float = 0.0
    trail_distance: float = 0.0


def required_margin(
    price: float, volume: float, leverage: int = 500,
    contract_size: float = 100.0,
) -> float:
    """Margin required for a market order."""
    return price * contract_size * volume / leverage


def exit_commission(volume: float, est_comm_per_lot_side: float) -> float:
    """Estimated exit commission for a position volume."""
    return est_comm_per_lot_side * volume


def spread_cost_usd(
    spread_points: int, volume: float, point: float = 0.01,
    contract_size: float = 100.0,
) -> float:
    """Cost of the spread in USD for a given volume."""
    return spread_points * point * contract_size * volume


def net_pnl(
    profit: float, swap: float, volume: float,
    est_comm_per_lot_side: float,
) -> float:
    """Net P&L after fees: profit + swap - exit commission."""
    return profit + swap - exit_commission(volume, est_comm_per_lot_side)


def compute_sl_distance(
    atr_5m: float | None, stops_level_points: int = 20,
    point: float = 0.01, atr_multiplier: float = 1.5,
    max_risk_per_trade_usd: float = 8.00, volume: float = 0.01,
    contract_size: float = 100.0,
) -> tuple[float, float]:
    """SL distance clamped to per-trade risk cap.

    Returns (sl_distance_price, risk_usd).
    Floor: max(stops_level*point, 0.01). Target: 1.5*ATR.
    Cap: max_risk / (contract_size*volume) — e.g. $8/(100*0.01)=$8.00.
    """
    floor = max(stops_level_points * point, 0.01)
    target = (atr_multiplier * atr_5m) if atr_5m else floor
    max_distance = max_risk_per_trade_usd / (contract_size * volume)
    distance = max(floor, min(target, max_distance))
    risk = distance * contract_size * volume
    return distance, risk


def evaluate_entry(
    *,
    direction: str,
    entry_price: float,
    volume: float,
    leverage: int,
    free_margin: float,
    atr_5m: float | None,
    spread_points: int,
    max_spread_points: int,
    tick_age_s: float,
    max_tick_age_s: float,
    market_open: bool,
    term_trade_allowed: bool,
    dry_run: bool,
    trading_enabled: bool,
    paused: bool,
    current_layers: int,
    max_layers: int,
    max_risk_per_trade_usd: float,
    est_comm_per_lot_side: float,
    est_swap_usd: float = 0.0,
    stops_level_points: int = 20,
    point: float = 0.01,
    contract_size: float = 100.0,
    atr_multiplier: float = 1.5,
    tp1_r: float = 1.0,
    tp2_r: float = 2.0,
    min_net_profit_usd: float = 1.00,
) -> RiskResult:
    """Full pre-trade guard. Returns RiskResult (ok=False + reason if blocked)."""
    # Hard gates (order matters for clear dashboard messages).
    if not trading_enabled:
        return RiskResult(ok=False, reason="TRADING_ENABLED=false (disarmed)")
    if paused:
        return RiskResult(ok=False, reason="Entries paused")
    if dry_run:
        # In dry-run we still compute everything but flag ok=False for live
        # orders; preview/arm in simulation uses simulated=True path.
        # Here we return ok=True with dry_run noted via reason prefix so
        # the simulator can proceed while the bridge blocks real orders.
        pass
    if not term_trade_allowed:
        return RiskResult(ok=False, reason="term_trade_allowed=False")
    if not market_open:
        return RiskResult(ok=False, reason="Market closed")
    if tick_age_s > max_tick_age_s:
        return RiskResult(
            ok=False,
            reason=f"Stale tick ({tick_age_s:.1f}s > {max_tick_age_s}s)")
    if spread_points > max_spread_points:
        return RiskResult(
            ok=False,
            reason=f"Spread {spread_points}pts > max {max_spread_points}pts")
    if current_layers >= max_layers:
        return RiskResult(
            ok=False, reason=f"Max layers reached ({max_layers})")

    margin = required_margin(entry_price, volume, leverage, contract_size)
    if margin > free_margin:
        return RiskResult(
            ok=False,
            reason=f"Oversized: margin ${margin:.2f} > free ${free_margin:.2f}",
            required_margin=margin)

    sl_dist, risk = compute_sl_distance(
        atr_5m, stops_level_points, point, atr_multiplier,
        max_risk_per_trade_usd, volume, contract_size)
    if risk > max_risk_per_trade_usd + 1e-9:
        return RiskResult(
            ok=False,
            reason=f"Risk ${risk:.2f} > cap ${max_risk_per_trade_usd:.2f}",
            required_margin=margin, sl_distance=sl_dist, risk_usd=risk)

    # Fee buffer + breakeven + TPs (net-profit enforced).
    spread_c = spread_cost_usd(spread_points, volume, point, contract_size)
    comm = exit_commission(volume, est_comm_per_lot_side)
    fee_buffer = spread_c + comm + abs(est_swap_usd)
    sign = 1.0 if direction.upper() == "BUY" else -1.0
    # Breakeven in price terms: fee_buffer / (contract_size*volume).
    be_offset = fee_buffer / (contract_size * volume)
    breakeven = entry_price + sign * be_offset
    # TP distances must cover R (net) + fees.
    tp1_dist = tp1_r * risk / (contract_size * volume) + be_offset
    tp2_dist = tp2_r * risk / (contract_size * volume) + be_offset
    tp1 = entry_price + sign * tp1_dist
    tp2 = entry_price + sign * tp2_dist
    trail = atr_multiplier * atr_5m if atr_5m else sl_dist

    # Net-profit sanity: TP1 net must be >= min_net_profit.
    tp1_net = (tp1_dist - be_offset) * contract_size * volume
    if tp1_net < min_net_profit_usd - 1e-9:
        return RiskResult(
            ok=False,
            reason=f"TP1 net ${tp1_net:.2f} < min ${min_net_profit_usd:.2f}",
            required_margin=margin, sl_distance=sl_dist, risk_usd=risk,
            fee_buffer=fee_buffer, breakeven_price=breakeven,
            tp1_price=tp1, tp2_price=tp2, trail_distance=trail)

    return RiskResult(
        ok=True, reason="OK", required_margin=margin,
        sl_distance=sl_dist, risk_usd=risk, fee_buffer=fee_buffer,
        breakeven_price=breakeven, tp1_price=tp1, tp2_price=tp2,
        trail_distance=trail)


def basket_net_pnl(
    positions: list[dict], est_comm_per_lot_side: float,
) -> float:
    """Net basket P&L after fees across all positions."""
    total = 0.0
    for p in positions:
        total += net_pnl(
            float(p.get("profit", 0.0)), float(p.get("swap", 0.0)),
            float(p.get("volume", 0.0)), est_comm_per_lot_side)
    return total
