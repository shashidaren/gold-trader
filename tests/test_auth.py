"""B1 regression tests: dashboard token auth must cover EVERYTHING except
the page shell, static assets and /healthz — including /control/*
(pause/stop-all, the critical unauthenticated hole) and /ws/live.

Token is set on the settings singleton for the duration of each test and
restored afterwards, so the rest of the suite keeps running tokenless.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient

TOKEN = "sekrit-test-token"


@pytest.fixture()
def client(tmp_path):
    from src.engine.config import settings as live
    import app.main as main_app

    live.state_path = str(tmp_path / "engine_state.json")
    live.data_dir = str(tmp_path)
    live.macro_cache_path = str(tmp_path / "cal.json")
    live.dry_run = True
    live.trading_enabled = False
    live.manager_tick_interval_s = 3600.0  # park bg loop (see test_api flake fix)
    live.dashboard_auth_token = TOKEN
    try:
        with TestClient(main_app.app) as c:
            yield c
    finally:
        live.dashboard_auth_token = ""


def test_public_paths_open_without_token(client):
    assert client.get("/").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/healthz").status_code == 200


def test_api_requires_token(client):
    assert client.get("/api/health").status_code == 401
    assert client.get("/api/health", headers={"x-auth-token": "wrong"}).status_code == 401
    assert client.get("/api/health", headers={"x-auth-token": TOKEN}).status_code == 200
    assert client.get(
        "/api/health", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def test_control_requires_token(client):
    # THE B1 hole: pause/stop-all were reachable with no token at all.
    assert client.post("/control/pause-entries").status_code == 401
    assert client.post("/control/stop-all", json={"confirm": False}).status_code == 401
    r = client.post("/control/pause-entries", headers={"x-auth-token": TOKEN})
    assert r.status_code == 200 and r.json()["paused"] is True
    r = client.post("/control/pause-entries", headers={"x-auth-token": TOKEN})
    assert r.json()["paused"] is False  # restore


def test_websocket_requires_token(client):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/live") as ws:
            ws.receive_json()
    with client.websocket_connect(f"/ws/live?token={TOKEN}") as ws:
        msg = ws.receive_json()
        assert "tick" in msg
