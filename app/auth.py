"""Dashboard auth: password login for humans, token for machines.

Two credentials, one policy (see `app/main.py` middleware):

* ``DASHBOARD_PASSWORD`` — humans. A login page sets an HttpOnly session
  cookie; nothing secret is ever stored in JS/localStorage, and nothing has
  to be typed on a phone beyond a short password. Sessions live in memory,
  so a dashboard restart logs everyone out (acceptable: one user).
* ``DASHBOARD_AUTH_TOKEN`` — machines/scripts (`x-auth-token` /
  ``Authorization: Bearer``): server-check.sh, curl, cron. Kept so the gate
  and automation never need a browser.

If both are empty the dashboard is open (dev/sandbox and loopback-only use).
Password guessing is throttled per client IP; the token path is not (it is
a high-entropy secret compared in constant time).
"""

from __future__ import annotations

import hmac
import secrets
import time

SESSION_COOKIE = "gt_session"
LOGIN_PATH = "/login"
LOGOUT_PATH = "/logout"

# Everything except the page shell, the login/logout endpoints, static
# assets and liveness needs a credential.
PUBLIC_PATHS = {"/", "/healthz", LOGIN_PATH, LOGOUT_PATH}
PUBLIC_PREFIXES = ("/static/",)

# Password throttling: after MAX_FAILURES the IP is locked for LOCKOUT_S.
MAX_FAILURES = 5
LOCKOUT_S = 60.0

# In-memory state (single uvicorn worker — see deploy/gold-trader-dashboard).
_sessions: dict[str, float] = {}          # session id -> expiry (epoch s)
_failures: dict[str, tuple[int, float]] = {}   # client ip -> (count, last ts)


def reset() -> None:
    """Drop all sessions and failure counters (tests, or a hard reset)."""
    _sessions.clear()
    _failures.clear()


def _eq(supplied: str, expected: str) -> bool:
    """Constant-time compare; empty `expected` never matches anything."""
    if not expected:
        return False
    return hmac.compare_digest(str(supplied).encode(), str(expected).encode())


# --------------------------------------------------------------- machine token
def supplied_token(headers) -> str:
    """Token from `x-auth-token` or `Authorization: Bearer ...` ('' if none)."""
    tok = headers.get("x-auth-token", "")
    if tok:
        return tok
    auth = headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def token_ok(supplied: str, token: str) -> bool:
    return _eq(supplied, token)


# -------------------------------------------------------------------- sessions
def new_session(session_hours: float) -> str:
    sid = secrets.token_urlsafe(32)
    _sessions[sid] = time.time() + max(0.25, float(session_hours)) * 3600
    return sid


def session_ok(sid: str | None) -> bool:
    if not sid:
        return False
    expiry = _sessions.get(sid)
    if expiry is None:
        return False
    if expiry < time.time():
        _sessions.pop(sid, None)
        return False
    return True


def drop_session(sid: str | None) -> None:
    if sid:
        _sessions.pop(sid, None)


# ------------------------------------------------------------------ throttling
def lock_remaining(ip: str) -> float:
    """Seconds this IP is still locked out for (0 when not locked)."""
    count, last = _failures.get(ip, (0, 0.0))
    if count < MAX_FAILURES:
        return 0.0
    left = LOCKOUT_S - (time.time() - last)
    if left <= 0:
        _failures.pop(ip, None)
        return 0.0
    return left


def note_failure(ip: str) -> None:
    count, _ = _failures.get(ip, (0, 0.0))
    _failures[ip] = (count + 1, time.time())


def clear_failures(ip: str) -> None:
    _failures.pop(ip, None)


def password_ok(supplied: str, password: str, ip: str) -> tuple[bool, str]:
    """Check a login attempt. Returns (ok, reason).

    reason is one of '', 'throttled', 'bad_password', 'no_password_set'.
    Throttling is checked first so a locked-out IP cannot use the endpoint
    as an oracle while it waits.
    """
    left = lock_remaining(ip)
    if left > 0:
        return False, "throttled"
    if not password:
        return False, "no_password_set"
    if _eq(supplied, password):
        clear_failures(ip)
        return True, ""
    note_failure(ip)
    return False, "bad_password"


# ------------------------------------------------------------------- requests
def is_authed(headers, cookies) -> bool:
    """True when the caller proved a credential (machine token or session)."""
    from src.engine.config import settings   # local import: avoid a cycle

    if token_ok(supplied_token(headers), settings.dashboard_auth_token):
        return True
    return session_ok(cookies.get(SESSION_COOKIE))


def auth_required() -> bool:
    from src.engine.config import settings   # local import: avoid a cycle

    return bool(settings.dashboard_auth_token or settings.dashboard_password)
