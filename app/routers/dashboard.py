"""Dashboard page + live WebSocket (1s polling fallback in UI)."""
from __future__ import annotations

import asyncio
import hmac
import json

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

from src.engine.config import settings

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def index(request: Request):
    templates = request.app.state.templates if hasattr(request.app.state, "templates") else None
    # Use Jinja via app.state if set in main; fallback simple render
    from pathlib import Path
    # main sets templates module-level; import lazily
    try:
        from app.main import templates as tpl
        return tpl.TemplateResponse("index.html", {"request": request, "settings": settings})
    except Exception:
        html = (Path(__file__).resolve().parents[1] / "templates" / "index.html").read_text()
        return HTMLResponse(html)


@router.websocket("/ws/live")
async def ws_live(ws: WebSocket):
    # B1: http middleware does not run for websocket scopes — enforce here.
    # Browsers cannot set ws headers, so ?token= is accepted (header too).
    token = settings.dashboard_auth_token
    if token:
        supplied = ws.query_params.get("token", "") or ws.headers.get("x-auth-token", "")
        if not supplied:
            auth = ws.headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                supplied = auth[7:].strip()
        if not hmac.compare_digest(str(supplied).encode(), token.encode()):
            await ws.close(code=1008)  # policy violation: unauthenticated
            return
    await ws.accept()
    b = ws.app.state.bridge
    try:
        while True:
            tick = b.tick(settings.mt5_symbol) if b else None
            pos = b.positions(settings.mt5_symbol, settings.mt5_magic) if b else None
            await ws.send_text(json.dumps({"tick": tick, "positions": pos}))
            await asyncio.sleep(1)
    except WebSocketDisconnect:
        pass
