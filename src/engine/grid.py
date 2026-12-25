"""Flat averaging grid: 0.01 lot per layer, max 3, never martingale.

BUY  (averaging down): L1 at E, L2 at E-step, L3 at E-2*step
SELL (averaging up):   L1 at E, L2 at E+step, L3 at E+2*step

TPs are computed on the volume-weighted average entry + fee buffer.
Partial closes: oldest leg first at TP1, remainder to BE+fees,
next at TP2, final trails 1.5*ATR (or swing — ATR used in v1).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LayerPlan:
    layer: int
    price: float
    volume: float


def plan_layers(
    direction: str, entry_price: float, step_price: float,
    range_low: float, range_high: float,
    base_volume: float = 0.01, max_layers: int = 3,
) -> list[LayerPlan]:
    """Plan L1/L2/L3 prices inside the user range (averaging grid)."""
    sign = -1.0 if direction.upper() == "BUY" else 1.0
    plans: list[LayerPlan] = []
    for i in range(max_layers):
        price = entry_price + sign * step_price * i
        # Keep every layer inside the user range (inclusive).
        if price < range_low - 1e-9 or price > range_high + 1e-9:
            continue
        plans.append(LayerPlan(layer=i + 1, price=round(price, 2),
                               volume=base_volume))
    return plans


def weighted_average_entry(positions: list[dict]) -> float:
    """Volume-weighted average entry across open positions."""
    total_vol = sum(float(p.get("volume", 0.0)) for p in positions)
    if total_vol <= 0:
        return 0.0
    return sum(
        float(p.get("price_open", 0.0)) * float(p.get("volume", 0.0))
        for p in positions) / total_vol


def total_volume(positions: list[dict]) -> float:
    return sum(float(p.get("volume", 0.0)) for p in positions)


def partial_close_plan(
    positions: list[dict], tp1_hit: bool, tp2_hit: bool,
) -> dict:
    """Decide partial-close actions.

    >=0.02 total: close 0.01 at TP1, BE+fees on rest, next 0.01 at TP2.
    ==0.01 total: single TP/SL, BE+fees shift at +1R net (handled by caller).
    """
    vol = total_volume(positions)
    if vol >= 0.02 - 1e-9:
        if tp1_hit:
            return {"action": "close_partial", "volume": 0.01,
                    "reason": "TP1 hit", "be_shift": True}
        if tp2_hit:
            return {"action": "close_partial", "volume": 0.01,
                    "reason": "TP2 hit", "be_shift": True}
        return {"action": "hold", "volume": 0.0, "reason": "waiting TP"}
    if vol >= 0.01 - 1e-9:
        return {"action": "single_position", "volume": 0.0,
                "reason": "single TP/SL with BE+fees at +1R net"}
    return {"action": "no_positions", "volume": 0.0, "reason": "flat"}
