"""Password login (DASHBOARD_PASSWORD) + session cookie.

The point of this change: humans sign in with a short password on a phone
instead of typing a 48-char token into a `prompt()`; scripts keep using
DASHBOARD_AUTH_TOKEN. These tests pin both halves, plus the properties that
matter for a control panel: HttpOnly cookie, no token in JS, /control behind
the session, and a brute-force throttle.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient

PASSWORD = "short-pass-42"
TOKEN = "machine-token-for-scripts"


@pytest.fixture()
def client(tmp_path):
    """Password-only dashboard (the phone/remote case)."""
    from app import auth
    from src.engine.config import settings as live
    import app.main as main_app

    live.state_path = str(tmp_path / "engine_state.json")
    live.data_dir = str(tmp_path)
    live.macro_cache_path = str(tmp_path / "cal.json")
    live.dry_run = True
    live.trading_enabled = False
    live.manager_tick_interval_s = 3600.0      # park the manager loop
    live.dashboard_auth_token = ""
    live.dashboard_password = PASSWORD
    live.dashboard_session_hours = 720.0
    auth.reset()
    try:
        with TestClient(main_app.app) as c:
            yield c
    finally:
        live.dashboard_password = ""
        live.dashboard_session_hours = 720.0
        auth.reset()


@pytest.fixture()
def both_client(tmp_path):
    """Token for machines AND password for humans — the deployed shape."""
    from app import auth
    from src.engine.config import settings as live
    import app.main as main_app

    live.state_path = str(tmp_path / "engine_state.json")
    live.data_dir = str(tmp_path)
    live.macro_cache_path = str(tmp_path / "cal.json")
    live.dry_run = True
    live.trading_enabled = False
    live.manager_tick_interval_s = 3600.0
    live.dashboard_auth_token = TOKEN
    live.dashboard_password = PASSWORD
    auth.reset()
    try:
        with TestClient(main_app.app) as c:
            yield c
    finally:
        live.dashboard_auth_token = ""
        live.dashboard_password = ""
        auth.reset()


def _login(client, password=PASSWORD):
    return client.post("/login", data={"password": password},
                       follow_redirects=False)


# ------------------------------------------------------------------ login page
def test_login_page_served_instead_of_dashboard(client):
    r = client.get("/")
    assert r.status_code == 200
    assert 'type="password"' in r.text
    assert "grid-banner" not in r.text          # no dashboard data leaked
    assert "autocapitalize=\"off\"" in r.text   # phone keyboards must not mangle it


def test_login_page_does_not_echo_the_password(client):
    r = client.post("/login", data={"password": "wrong-one"},
                    follow_redirects=True)
    assert "wrong-one" not in r.text


# ---------------------------------------------------------------------- login
def test_wrong_password_is_rejected_and_sets_no_cookie(client):
    r = _login(client, "nope")
    assert r.status_code == 303
    assert r.headers["location"].startswith("/login?error=1")
    assert "gt_session" not in r.cookies
    assert client.get("/api/health").status_code == 401


def test_correct_password_sets_httponly_session_cookie(client):
    r = _login(client)
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    raw = r.headers["set-cookie"].lower()
    assert "gt_session=" in raw
    assert "httponly" in raw          # JS cannot read it
    assert "samesite=lax" in raw      # cross-site POSTs cannot ride it
    assert client.get("/api/health").status_code == 200
    assert "grid-banner" in client.get("/").text   # real dashboard now
    assert 'type="password"' not in client.get("/").text


def test_session_unlocks_control_endpoints(client):
    assert client.post("/control/pause-entries").status_code == 401
    _login(client)
    r = client.post("/control/pause-entries")
    assert r.status_code == 200 and r.json()["paused"] is True
    assert client.post("/control/pause-entries").json()["paused"] is False


def test_logout_drops_the_session(client):
    _login(client)
    assert client.get("/api/health").status_code == 200
    r = client.get("/logout", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.get("/api/health").status_code == 401


def test_brute_force_is_throttled(client):
    for _ in range(5):
        assert _login(client, "guess").status_code == 303
    r = _login(client)                       # even the right one is refused
    assert r.status_code == 429
    assert client.get("/api/health").status_code == 401


def test_login_is_rate_limited_per_ip_not_globally(client):
    from app import auth
    for _ in range(5):
        _login(client, "guess")
    assert auth.lock_remaining("10.9.9.9") == 0.0     # other IP unaffected
    assert auth.lock_remaining("testclient") > 0


# -------------------------------------------------------- machine token intact
def test_token_header_still_works_for_scripts(both_client):
    assert both_client.get("/api/health").status_code == 401
    assert both_client.get("/api/health",
                           headers={"x-auth-token": TOKEN}).status_code == 200
    assert both_client.get(
        "/api/health",
        headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    # …and the password path still works alongside it
    _login(both_client)
    assert both_client.get("/api/health").status_code == 200


def test_wrong_token_still_rejected(both_client):
    assert both_client.get("/api/health",
                           headers={"x-auth-token": "wrong"}).status_code == 401


# ------------------------------------------------------------------- websocket
def test_websocket_accepts_session_cookie_and_rejects_without(client):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/live") as ws:
            ws.receive_json()
    _login(client)
    with client.websocket_connect("/ws/live") as ws:
        assert "tick" in ws.receive_json()


def test_websocket_still_accepts_query_token(both_client):
    with both_client.websocket_connect(f"/ws/live?token={TOKEN}") as ws:
        assert "tick" in ws.receive_json()


# ------------------------------------------------------------------- open mode
def test_no_credentials_means_open(tmp_path):
    """Dev/sandbox and loopback-only installs keep working unauthenticated."""
    from app import auth
    from src.engine.config import settings as live
    import app.main as main_app

    live.state_path = str(tmp_path / "engine_state.json")
    live.data_dir = str(tmp_path)
    live.macro_cache_path = str(tmp_path / "cal.json")
    live.manager_tick_interval_s = 3600.0
    live.dashboard_auth_token = ""
    live.dashboard_password = ""
    auth.reset()
    with TestClient(main_app.app) as c:
        assert c.get("/api/health").status_code == 200
        assert "grid-banner" in c.get("/").text
