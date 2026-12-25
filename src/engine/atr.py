"""ATR(14) calculation from M5 rates.

True Range per bar: max(high-low, |high-prev_close|, |low-prev_close|).
ATR = simple moving average of TR over `period` bars (Wilder-style
smoothing is acceptable; we use SMA for transparency in dry-run).

Input: list of dicts with keys time/open/high/low/close (oldest first).
Output: float ATR in price terms, or None if insufficient bars.
"""

from __future__ import annotations


def compute_atr(rates: list[dict], period: int = 14) -> float | None:
    """Compute ATR(period) from OHLC rate dicts (oldest first)."""
    if len(rates) < period + 1:
        return None
    trs: list[float] = []
    for i in range(1, len(rates)):
        high = float(rates[i]["high"])
        low = float(rates[i]["low"])
        prev_close = float(rates[i - 1]["close"])
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)
    if len(trs) < period:
        return None
    return sum(trs[-period:]) / period


def atr_readout(rates: list[dict], period: int = 14) -> dict:
    """Dashboard-friendly ATR readout with bar count."""
    atr = compute_atr(rates, period)
    return {
        "atr": round(atr, 4) if atr is not None else None,
        "period": period,
        "bars": len(rates),
        "sufficient": atr is not None,
    }
