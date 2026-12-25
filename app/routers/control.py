"""Controls: Pause Entries + Stop All (explicit confirmation only)."""
from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from src.engine.config import settings
from src.engine.state import save_state

router = APIRouter()


class StopAllRequest(BaseModel):
    confirm: bool = False


@router.post("/pause-entries")
def pause_entries(request: Request):
    state = request.app.state.engine_state
    state["paused"] = not state.get("paused", False)
    mgr = getattr(request.app.state, "manager", None)
    if mgr is not None:
        mgr.on_pause_toggled()
    save_state(settings.state_path, state)
    return {"ok": True, "paused": state["paused"],
            "status": state.get("status"),
            "message": "New L1/L2/L3 blocked; protective exits (TP/BE/trail/Basket SL/Daily Cap) stay active." if state["paused"] else "Entries resumed."}


@router.post("/stop-all")
def stop_all(req: StopAllRequest, request: Request):
    state = request.app.state.engine_state
    # Always persist disarmed state
    state["trading_enabled"] = False
    state["paused"] = True
    closed = []
    mgr = getattr(request.app.state, "manager", None)
    if req.confirm:
        b = request.app.state.bridge
        data = b.positions(settings.mt5_symbol, settings.mt5_magic) if b else {"positions": []}
        for p in (data or {}).get("positions", []):
            # magic-scoped only (bridge already filters); close at market via bridge
            if int(p.get("magic", settings.mt5_magic)) == settings.mt5_magic:
                res = b.close({"ticket": p.get("ticket"), "volume": p.get("volume", 0.01)}) if b else None
                closed.append({"ticket": p.get("ticket"), "result": res})
    if mgr is not None:
        mgr.on_stop_all(close_confirmed=req.confirm)
    else:
        state["armed"] = None
        state["status"] = "STOPPED"
    save_state(settings.state_path, state)
    if req.confirm:
        return {"ok": True, "stopped": True, "closed": closed,
                "message": "TRADING_ENABLED=false persisted; status STOPPED; magic-scoped positions closed (explicit confirm)."}
    return {"ok": True, "stopped": True, "closed": [],
            "message": "TRADING_ENABLED=false persisted; status STOPPED. Re-send with confirm=true to close magic-scoped positions. Manual phone-MT5 trades untouched."}


class ClearSafeLockRequest(BaseModel):
    confirm: bool = False


@router.post("/clear-safe-lock")
def clear_safe_lock(req: ClearSafeLockRequest, request: Request):
    """Explicit operator clear of the unreadable-state lock (fail-closed).

    Only removes safe_lock. The circuit breaker is NOT cleared here: it still
    follows the daily-cap rule (cleared at the next UTC day). Requires
    confirm=true; the caller has to have checked MT5 History first, because
    the day's P&L was unknown when the lock was set."""
    state = request.app.state.engine_state
    if not state.get("safe_lock"):
        return {"ok": True, "cleared": False, "message": "no safe lock set"}
    if not req.confirm:
        return {"ok": False, "cleared": False,
                "message": "Re-send with confirm=true after checking MT5 History "
                           "for today's realized P&L."}
    state["safe_lock"] = None
    mgr = getattr(request.app.state, "manager", None)
    if mgr is not None:
        mgr._event("safe_lock_cleared",
                   "State lock cleared by operator. Breaker "
                   f"{'still on until next UTC day' if state.get('circuit_breaker') else 'off'}.")
    save_state(settings.state_path, state)
    return {"ok": True, "cleared": True,
            "circuit_breaker": bool(state.get("circuit_breaker")),
            "message": "Lock cleared. Entries follow the normal gates again."}
