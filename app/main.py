"""FastAPI dashboard — human-in-the-loop range-grid control.

Binds 127.0.0.1 only (SSH tunnel from phone). Mobile-friendly UI.
All live data via /api/* + WS /ws/live (polling fallback).

The background grid-manager (src/engine/manager.py) runs in the lifespan:
startup reconciliation against GET /positions (strict symbol=XAUUSD.s,
magic=37571431 scope), then a ~1s tick loop (protective exits first,
gated new entries, state machine IDLE -> WAITING_FOR_RANGE ->
ACTIVE_GRID -> PAUSED / STOPPED).
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.routers import api, control, dashboard
from src.bridge_client import BridgeClient
from src.engine.config import settings
from src.engine.manager import GridManager
from src.engine.state import load_state, save_state
from src.engine.watchdog import Watchdog

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

BASE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE / "templates"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.bridge = BridgeClient(
        settings.bridge_host, settings.bridge_port,
        settings.bridge_timeout_s)
    app.state.watchdog = Watchdog(settings)
    app.state.templates = templates
    app.state.engine_state = load_state(settings.state_path)

    # --- Grid manager: reconcile on startup, then 1s tick loop. ---
    manager = GridManager(settings, app.state.bridge,
                          app.state.engine_state, app.state.watchdog)
    app.state.manager = manager
    try:
        rep = await asyncio.to_thread(manager.reconcile_on_startup)
        log.info("Startup reconcile: %s", rep)
    except Exception:
        log.exception("Startup reconcile failed (continuing; nothing closed)")

    stop_event = asyncio.Event()
    interval = max(0.2, float(settings.manager_tick_interval_s))

    async def _manager_loop() -> None:
        while not stop_event.is_set():
            try:
                await asyncio.to_thread(manager.tick)
            except Exception:
                log.exception("manager tick crashed (loop continues)")
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    manager_task = asyncio.create_task(_manager_loop())
    app.state.manager_task = manager_task
    log.info("Dashboard starting dry_run=%s trading_enabled=%s "
             "manager_tick=%.1fs status=%s",
             settings.dry_run, settings.trading_enabled, interval,
             app.state.engine_state.get("status"))
    try:
        yield
    finally:
        stop_event.set()
        manager_task.cancel()
        try:
            await manager_task
        except (asyncio.CancelledError, Exception):
            pass
        try:
            save_state(settings.state_path, app.state.engine_state)
        except Exception:
            log.warning("final state save failed")


app = FastAPI(title="XAUUSD.s Range-Grid Dashboard", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE / "static")),
          name="static")

app.include_router(dashboard.router)
app.include_router(api.router, prefix="/api")
app.include_router(control.router, prefix="/control")


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """Optional token auth (required if not on 127.0.0.1)."""
    token = settings.dashboard_auth_token
    if token and request.url.path.startswith("/api"):
        if request.headers.get("x-auth-token") != token:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
    return await call_next(request)


@app.get("/healthz")
def healthz():
    return {"ok": True, "dry_run": settings.dry_run}
