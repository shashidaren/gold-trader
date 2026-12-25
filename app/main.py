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

from app import auth
from app.routers import api, control, dashboard
from src.bridge_client import BridgeClient
from src.engine.config import settings
from src.engine.manager import GridManager
from src.engine.state import load_state_checked, save_state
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
    app.state.engine_state, state_incident = load_state_checked(settings.state_path)

    # --- Grid manager: reconcile on startup, then 1s tick loop. ---
    manager = GridManager(settings, app.state.bridge,
                          app.state.engine_state, app.state.watchdog)
    app.state.manager = manager
    if state_incident is not None:
        # Fail closed: record the incident (one Telegram alert via the
        # manager event hook), and persist the LOCKED state at once so a
        # restart cannot quietly reload the unreadable file.
        manager._event("state_corrupt",
                       f"engine_state.json unreadable ({state_incident['error']}); "
                       f"copy kept at {state_incident['backup']}. Entries locked, "
                       "breaker on. Protective exits active.")
        try:
            save_state(settings.state_path, app.state.engine_state)
        except Exception:
            log.exception("could not persist safe-lock state")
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


# Page shell, liveness, login/logout and static assets stay public; the "/"
# route itself decides between the dashboard and the login page.
PUBLIC_PATHS = {"/", "/healthz"} | auth.PUBLIC_PATHS
PUBLIC_PREFIXES = auth.PUBLIC_PREFIXES


def _supplied_token(headers) -> str:
    return auth.supplied_token(headers)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """Default-deny auth (allowlist, B1 fix).

    Two credentials, either unlocks every protected route:
      * session cookie  -- set by POST /login with DASHBOARD_PASSWORD
      * x-auth-token / Authorization: Bearer -- DASHBOARD_AUTH_TOKEN, for
        scripts (deploy/server-check.sh, curl) that cannot drive a login form.
    Everything except the page shell, /login, /logout, static assets and
    /healthz requires one of them; that covers /api/*, /control/*
    (pause/stop-all) and any future route. WebSockets bypass http
    middleware, so /ws/live checks the same credentials in its endpoint.
    """
    if not auth.auth_required():
        return await call_next(request)
    path = request.url.path
    if path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES):
        return await call_next(request)
    if auth.is_authed(request.headers, request.cookies):
        return await call_next(request)
    return JSONResponse({"error": "unauthorized"}, status_code=401)


@app.get("/healthz")
def healthz():
    return {"ok": True, "dry_run": settings.dry_run}
