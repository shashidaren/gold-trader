"""S1.2 — corrupt engine_state.json must FAIL CLOSED, never silently reset.

Covers: fail-closed load, the copy kept aside, first-run and readable paths,
day roll not clearing the lock, arming and entries blocked, protective exits
still running, and the confirmed operator clear. No test writes to the live
state path: every save is pointed at a pytest tmp dir.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app.routers import control
from src.engine.config import Settings
from src.engine.manager import ACTIVE_GRID, STOPPED, GridManager
from src.engine.state import default_state, load_state_checked, save_state
from tests.mocks.mock_bridge import MockBridge

LOW, HIGH = 3661.0, 3667.0


def _settings(tmp_path):
    return Settings(dry_run=True, trading_enabled=False,
                    state_path=str(tmp_path / "engine_state.json"),
                    data_dir=str(tmp_path))


def _corrupt(tmp_path, text="{not json"):
    p = tmp_path / "engine_state.json"
    p.write_text(text)
    return p


# ------------------------------------------------------------ load: fail closed
def test_corrupt_file_fails_closed_and_keeps_a_copy(tmp_path):
    p = _corrupt(tmp_path, "{truncated")
    st, incident = load_state_checked(str(p))
    assert incident is not None and incident["kind"] == "state_corrupt"
    assert st["circuit_breaker"] is True
    assert st["status"] == STOPPED
    assert st["armed"] is None
    assert st["safe_lock"] and "unreadable" in st["safe_lock"]["reason"]
    backup = Path(incident["backup"])
    assert backup.exists() and backup.read_text() == "{truncated"   # evidence kept
    assert p.exists()                                              # never deleted


def test_non_object_json_also_fails_closed(tmp_path):
    p = _corrupt(tmp_path, "[1, 2, 3]")
    st, incident = load_state_checked(str(p))
    assert incident is not None and st["safe_lock"] is not None


def test_missing_file_is_a_normal_first_run(tmp_path):
    st, incident = load_state_checked(str(tmp_path / "nope.json"))
    assert incident is None and not st.get("safe_lock")
    assert st["circuit_breaker"] is False


def test_readable_file_loads_unchanged(tmp_path):
    s = default_state()
    s["daily_pnl_usd"] = -10.0
    p = tmp_path / "engine_state.json"
    save_state(str(p), s)
    st, incident = load_state_checked(str(p))
    assert incident is None
    assert st["daily_pnl_usd"] == -10.0 and not st.get("safe_lock")


def test_save_is_atomic_no_tmp_left_behind(tmp_path):
    p = tmp_path / "engine_state.json"
    save_state(str(p), default_state())
    assert p.exists() and not (tmp_path / "engine_state.json.tmp").exists()


# ----------------------------------------------- lock behaviour in the engine
def _locked_manager(tmp_path):
    st, _ = load_state_checked(str(_corrupt(tmp_path)))
    bridge = MockBridge(price=3637.0)
    m = GridManager(_settings(tmp_path), bridge, st, watchdog=None)
    return m, st, bridge


def test_arming_is_refused_under_lock(tmp_path):
    m, st, _ = _locked_manager(tmp_path)
    res = m.arm_grid("SELL", LOW, HIGH, 0.01)
    assert res["ok"] is False and "State lock" in res["reason"]
    assert st["armed"] is None


def test_day_roll_clears_breaker_but_not_the_lock(tmp_path):
    m, st, _ = _locked_manager(tmp_path)
    st["daily_date"] = "2000-01-01"          # force the next-day roll
    m.tick()
    assert st["circuit_breaker"] is False     # breaker follows the day rule
    assert st["safe_lock"]                    # lock survives the day roll
    assert "STATE LOCK" in st["manager"]["banner"]
    assert m.arm_grid("SELL", LOW, HIGH, 0.01)["ok"] is False


def test_protective_exits_still_run_under_lock(tmp_path):
    # Build a live paper basket first, then lock the state mid-trade.
    s = _settings(tmp_path / "pre")
    bridge = MockBridge(price=3637.0)
    pre = GridManager(s, bridge, default_state(), watchdog=None)
    assert pre.arm_grid("SELL", LOW, HIGH, 0.01)["ok"]
    bridge.set_price(3661.5)
    pre.tick()
    st = pre.state
    assert len(st["paper_positions"]) == 1
    st["safe_lock"] = {"reason": "test", "error": "x", "backup": None, "since": "t"}
    st["circuit_breaker"] = True
    m = GridManager(s, bridge, st, watchdog=None)
    bridge.set_price(3690.0)                  # adverse: basket SL territory
    m.tick()
    assert st["paper_positions"] == []        # protective close ran
    assert "basket_sl" in [e["type"] for e in st["events"]]


def test_no_new_entries_under_lock(tmp_path):
    m, st, bridge = _locked_manager(tmp_path)
    bridge.set_price(3661.5)                  # in range, but locked
    m.tick()
    assert st["paper_positions"] == []


# ------------------------------------------------------ operator clear endpoint
@pytest.fixture
def clear_env(tmp_path, monkeypatch):
    """Point the router's save at a temp file; never the live path."""
    monkeypatch.setattr(control.settings, "state_path",
                        str(tmp_path / "engine_state.json"))
    m, st, _ = _locked_manager(tmp_path)
    req = SimpleNamespace(app=SimpleNamespace(
        state=SimpleNamespace(engine_state=st, manager=m)))
    return req, st


def test_clear_requires_explicit_confirm(clear_env):
    req, st = clear_env
    res = control.clear_safe_lock(control.ClearSafeLockRequest(confirm=False), req)
    assert res["ok"] is False and res["cleared"] is False
    assert st["safe_lock"]                    # still locked


def test_clear_with_confirm_removes_lock_keeps_breaker(clear_env):
    req, st = clear_env
    res = control.clear_safe_lock(control.ClearSafeLockRequest(confirm=True), req)
    assert res["ok"] is True and res["cleared"] is True
    assert not st["safe_lock"]
    assert st["circuit_breaker"] is True      # breaker still follows the day rule
    assert any(e["type"] == "safe_lock_cleared" for e in st["events"])


def test_clear_when_nothing_locked_is_a_noop(clear_env):
    req, st = clear_env
    control.clear_safe_lock(control.ClearSafeLockRequest(confirm=True), req)
    res = control.clear_safe_lock(control.ClearSafeLockRequest(confirm=True), req)
    assert res == {"ok": True, "cleared": False, "message": "no safe lock set"}
