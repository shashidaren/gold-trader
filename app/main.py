"""FastAPI dashboard — human-in-the-loop range-grid control.

Binds 127.0.0.1 only (SSH tunnel from phone). Mobile-friendly UI.
All live data via /api/* + WS /ws/live (polling fallback).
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
from src.engine.state import load_state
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
    log.info("Dashboard starting dry_run=%s trading_enabled=%s",
             settings.dry_run, settings.trading_enabled)
    yield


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
