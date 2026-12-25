"""Engine state persistence + restart reconciliation.

State is a small JSON file (engine_state.json) so restarts reconcile
cleanly against live positions_get()/orders_get(). Never auto-closes
on restart — it only reports drift.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


def default_state() -> dict:
    return {
        "paused": False,
        "trading_enabled": False,
        "armed": None,  # {direction, range_low, range_high, entry_price, ...}
        "layers_opened": 0,
        "daily_pnl_usd": 0.0,
        "daily_date": datetime.now(timezone.utc).date().isoformat(),
        "circuit_breaker": False,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        # Grid-manager runtime (src/engine/manager.py)
        "status": "IDLE",  # IDLE|WAITING_FOR_RANGE|ACTIVE_GRID|PAUSED|STOPPED
        "grid": None,            # armed-grid runtime bookkeeping
        "paper_positions": [],   # DRY_RUN simulated positions (scoped)
        "paper_ticket_seq": -1000,
        "paper_open_seq": 0,
        "events": [],            # last N manager events
        "manager": {},           # dashboard snapshot (banner, levels, pnl)
        "reconcile": None,       # startup reconciliation report
    }


def load_state(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        return default_state()
    try:
        data = json.loads(p.read_text())
        base = default_state()
        base.update(data)
        return base
    except Exception:
        return default_state()


def save_state(path: str, state: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    p.write_text(json.dumps(state, indent=2))


def reconcile(
    state: dict, live_positions: list[dict], live_orders: list[dict],
) -> dict:
    """Compare persisted state vs live MT5. Returns drift report."""
    armed = state.get("armed") or {}
    expected_layers = int(state.get("layers_opened", 0))
    live_count = len(live_positions) + len(live_orders)
    drift = []
    if armed and live_count == 0 and expected_layers > 0:
        drift.append("armed but no live positions/orders (closed externally?)")
    if live_count > expected_layers:
        drift.append(
            f"live count {live_count} > state {expected_layers} "
            "(manual phone-MT5 trades ignored — magic-scoped only)")
    return {
        "expected_layers": expected_layers,
        "live_positions": len(live_positions),
        "live_orders": len(live_orders),
        "drift": drift,
        "reconciled": len(drift) == 0,
    }
