"""Dashboard page, login/logout, and the live WebSocket.

Auth shape (see app/auth.py):
  * humans  -> POST /login with DASHBOARD_PASSWORD, gets an HttpOnly session
               cookie; nothing secret is stored in the browser's JS.
  * scripts -> x-auth-token / Bearer header (DASHBOARD_AUTH_TOKEN).
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, RedirectResponse

from app import auth
from src.engine.config import settings

router = APIRouter()

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


def _page(name: str, **replacements: str) -> str:
    """Read a template from disk (no Jinja needed for these two pages)."""
    html = (TEMPLATES / name).read_text()
    for key, value in replacements.items():
        html = html.replace("{{" + key + "}}", value)
    return html


def _login_page(error: str = "") -> HTMLResponse:
    return HTMLResponse(_page("login.html", error=error), status_code=200)


def _cookie_secure(request: Request) -> bool:
    """HTTPS-only cookie when we know we are behind TLS (proxy or direct)."""
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return str(proto).split(",")[0].strip().lower() == "https"


@router.get("/", response_class=HTMLResponse)
def index(request: Request):
    # The page shell is public so the login page can be served, but the
    # dashboard itself is only rendered for an authenticated caller.
    if auth.auth_required() and not auth.is_authed(request.headers, request.cookies):
        return _login_page()
    try:
        from app.main import templates as tpl
        return tpl.TemplateResponse("index.html",
                                    {"request": request, "settings": settings})
    except Exception:
        return HTMLResponse(_page("index.html"))


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    if auth.auth_required() and not auth.is_authed(request.headers, request.cookies):
        return _login_page("Wrong password — try again." if request.query_params.get("error") else "")
    return RedirectResponse("/", status_code=303)


@router.post("/login")
async def login(request: Request):
    """Form login. Reads the raw body so no multipart dependency is needed."""
    if not auth.auth_required():
        return RedirectResponse("/", status_code=303)

    ip = request.client.host if request.client else "unknown"
    locked = auth.lock_remaining(ip)
    if locked > 0:
        return HTMLResponse(
            _page("login.html", error=f"Too many attempts. Try again in "
                                      f"{int(locked) + 1}s."), status_code=429)

    raw = (await request.body()).decode(errors="replace")
    supplied = (parse_qs(raw).get("password") or [""])[0]
    ok, reason = auth.password_ok(supplied, settings.dashboard_password, ip)
    if not ok:
        if reason == "no_password_set":
            return HTMLResponse(
                _page("login.html", error="No DASHBOARD_PASSWORD set on the "
                                          "server — use the token header instead."),
                status_code=401)
        return RedirectResponse("/login?error=1", status_code=303)

    sid = auth.new_session(settings.dashboard_session_hours)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(
        auth.SESSION_COOKIE, sid,
        max_age=int(max(0.25, settings.dashboard_session_hours) * 3600),
        httponly=True,            # JS can never read it
        samesite="lax",           # blocks cross-site POSTs (CSRF) on /control/*
        secure=_cookie_secure(request),
        path="/",
    )
    return resp


@router.get("/logout")
@router.post("/logout")
def logout(request: Request):
    auth.drop_session(request.cookies.get(auth.SESSION_COOKIE))
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(auth.SESSION_COOKIE, path="/")
    return resp


@router.websocket("/ws/live")
async def ws_live(ws: WebSocket):
    # B1: http middleware does not run for websocket scopes — enforce here.
    # Browsers cannot set ws headers, so accept the ?token= query param too.
    if auth.auth_required():
        query_token = ws.query_params.get("token", "")
        if query_token and auth.token_ok(query_token, settings.dashboard_auth_token):
            pass                                   # machine/script client
        elif auth.is_authed(ws.headers, ws.cookies):
            pass                                   # session cookie or header
        else:
            await ws.close(code=1008)              # policy violation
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
