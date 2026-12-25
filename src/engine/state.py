"""Engine state persistence + restart reconciliation.

State is a small JSON file (engine_state.json) so restarts reconcile
cleanly against live positions_get()/orders_get(). Never auto-closes
on restart — it only reports drift.
"""

from __future__ import annotations

import json
import os
import shutil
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


SAFE_LOCK_REASON = ("engine_state.json unreadable — daily P&L and breaker "
                    "state are UNKNOWN. Entries and arming are locked. Verify "
                    "MT5 History, then clear with POST /control/clear-safe-lock "
                    "(confirm=true). Protective exits stay active.")


def load_state_checked(path: str) -> tuple[dict, dict | None]:
    """Load engine state. Returns (state, incident).

    * missing file  -> fresh defaults, incident None (normal first run).
    * readable file -> its contents, incident None.
    * corrupt file  -> FAIL CLOSED: the bad file is copied aside (never
      deleted), and the returned state has circuit_breaker=True,
      status=STOPPED and a safe_lock that only an explicit operator clear
      removes. The day roll does NOT clear safe_lock. We do not restore an
      older backup: it could predate losses already taken today.
    """
    p = Path(path)
    if not p.exists():
        return default_state(), None
    try:
        data = json.loads(p.read_text())
        if not isinstance(data, dict):
            raise ValueError("top-level JSON is not an object")
        base = default_state()
        base.update(data)
        return base, None
    except Exception as exc:
        now = datetime.now(timezone.utc)
        backup = p.with_name(f"{p.name}.corrupt.{now.strftime('%Y%m%dT%H%M%SZ')}")
        backup_path = None
        try:
            shutil.copy2(p, backup)
            backup_path = str(backup)
        except Exception:
            backup_path = None     # still fail closed without the copy
        st = default_state()
        st["circuit_breaker"] = True
        st["status"] = "STOPPED"
        st["armed"] = None
        st["grid"] = None
        st["safe_lock"] = {
            "reason": SAFE_LOCK_REASON,
            "error": str(exc)[:200],
            "backup": backup_path,
            "since": now.isoformat(),
        }
        incident = {"kind": "state_corrupt", "error": str(exc)[:200],
                    "backup": backup_path}
        return st, incident


def load_state(path: str) -> dict:
    """Compatibility wrapper: state only (corruption still fails closed)."""
    return load_state_checked(path)[0]


def save_state(path: str, state: dict) -> None:
    """Atomic write (temp file + replace) so a crash mid-write cannot leave
    a truncated engine_state.json behind."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    os.replace(tmp, p)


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
