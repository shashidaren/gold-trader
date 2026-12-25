"""Watchdog (T1) tests: disconnect, stale tick, single RECOVERED, cooldowns,
and market-hours gating of the manager wiring.

Telegram is stubbed at httpx.post so the real notifier cooldown path runs.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from src.alerts import telegram_notifier
from src.engine.config import Settings
from src.engine.manager import WATCHDOG_HEALTH_INTERVAL_S, GridManager
from src.engine.state import default_state
from src.engine.watchdog import Watchdog
from tests.mocks.mock_bridge import MockBridge


@pytest.fixture
def sent(monkeypatch):
    """Record every Telegram POST; reset notifier cooldown state."""
    telegram_notifier._last_sent.clear()
    calls = []

    class _Resp:
        def raise_for_status(self):
            return None

    def fake_post(url, json=None, timeout=None):
        calls.append(json["text"])
        return _Resp()

    monkeypatch.setattr(telegram_notifier.httpx, "post", fake_post)
    yield calls
    telegram_notifier._last_sent.clear()


def _settings(tmp_path, **kw):
    base = dict(dry_run=True, trading_enabled=False,
                state_path=str(tmp_path / "s.json"), data_dir=str(tmp_path),
                telegram_bot_token="tok", telegram_chat_id="chat",
                telegram_enabled=True, telegram_cooldown_s=300,
                max_tick_age_s=10.0)
    base.update(kw)
    return Settings(**base)


def _kinds(texts):
    return [t[1:t.index("]")] for t in texts]


# ------------------------------------------------------------ disconnect
def test_disconnect_alerts_once_within_cooldown(tmp_path, sent):
    w = Watchdog(_settings(tmp_path))
    bad = {"initialized": True, "connected": False}
    assert w.check_health(bad) == ["mt5_disconnected"]
    assert w.check_health(bad) == ["mt5_disconnected"]   # still reported ...
    assert _kinds(sent) == ["mt5_disconnected"]           # ... sent once


def test_bridge_unreachable_is_init_failed(tmp_path, sent):
    w = Watchdog(_settings(tmp_path))
    assert w.check_health(None) == ["mt5_init_failed"]
    assert _kinds(sent) == ["mt5_init_failed"]


# --------------------------------------------------------------- stale
def test_stale_tick_alerts_once_in_market_hours(tmp_path, sent, monkeypatch):
    monkeypatch.setattr("src.engine.watchdog.is_market_open", lambda *a: True)
    w = Watchdog(_settings(tmp_path))
    assert w.check_tick(60.0) == ["tick_stale"]
    assert w.check_tick(60.0) == ["tick_stale"]
    assert _kinds(sent) == ["tick_stale"]                 # 900 s cooldown


def test_stale_tick_silent_outside_market_hours(tmp_path, sent, monkeypatch):
    monkeypatch.setattr("src.engine.watchdog.is_market_open", lambda *a: False)
    w = Watchdog(_settings(tmp_path))
    assert w.check_tick(9999.0) == []
    assert sent == []


# ------------------------------------------------------------- recovery
def test_recovery_from_disconnect_sends_single_recovered(tmp_path, sent):
    w = Watchdog(_settings(tmp_path))
    w.check_health({"initialized": True, "connected": False})
    assert w.check_health({"initialized": True, "connected": True}) == ["RECOVERED"]
    assert w.check_health({"initialized": True, "connected": True}) == []
    assert _kinds(sent) == ["mt5_disconnected", "RECOVERED"]


def test_recovery_from_stale_tick_sends_single_recovered(tmp_path, sent, monkeypatch):
    monkeypatch.setattr("src.engine.watchdog.is_market_open", lambda *a: True)
    w = Watchdog(_settings(tmp_path))
    w.check_tick(60.0)
    assert w.check_tick(1.0) == ["RECOVERED"]
    assert w.check_tick(1.0) == []
    assert _kinds(sent) == ["tick_stale", "RECOVERED"]


def test_recovery_waits_for_every_fault_to_clear(tmp_path, sent, monkeypatch):
    # Bridge down AND tick stale: one RECOVERED only once BOTH are clear.
    monkeypatch.setattr("src.engine.watchdog.is_market_open", lambda *a: True)
    w = Watchdog(_settings(tmp_path))
    w.check_health({"initialized": True, "connected": False})
    w.check_tick(60.0)
    assert w.check_health({"initialized": True, "connected": True}) == []
    assert w.check_tick(60.0) == ["tick_stale"]           # still stale
    assert w.check_tick(1.0) == ["RECOVERED"]             # now both clear
    assert _kinds(sent).count("RECOVERED") == 1


def test_no_recovered_without_a_prior_fault(tmp_path, sent, monkeypatch):
    monkeypatch.setattr("src.engine.watchdog.is_market_open", lambda *a: True)
    w = Watchdog(_settings(tmp_path))
    assert w.check_health({"initialized": True, "connected": True}) == []
    assert w.check_tick(1.0) == []
    assert sent == []


# ------------------------------------------- manager loop wiring (T1)
class _Spy:
    def __init__(self):
        self.health_calls = 0
        self.tick_calls = []
        self.health_result = {"initialized": True, "connected": True}

    def check_health(self, health):
        self.health_calls += 1
        return []

    def check_tick(self, age):
        self.tick_calls.append(age)
        return []

    def alert(self, *a):
        return True


class _HealthBridge(MockBridge):
    def __init__(self, spy):
        super().__init__(price=3637.0)
        self.spy = spy

    def health(self):
        return self.spy.health_result


def _mgr(tmp_path, spy):
    s = Settings(dry_run=True, trading_enabled=False,
                 state_path=str(tmp_path / "s.json"), data_dir=str(tmp_path))
    st = default_state()
    return GridManager(s, _HealthBridge(spy), st, watchdog=spy), st


def test_manager_polls_health_on_interval_and_ticks_each_call(tmp_path, monkeypatch):
    monkeypatch.setattr("src.engine.manager.is_market_open", lambda *a: True)
    spy = _Spy()
    m, st = _mgr(tmp_path, spy)
    px = {"tick_age_s": 1.0}
    m._watchdog_checks(px, now=1000.0)
    m._watchdog_checks(px, now=1000.5)                    # within interval
    assert spy.health_calls == 1
    m._watchdog_checks(px, now=1000.0 + WATCHDOG_HEALTH_INTERVAL_S)
    assert spy.health_calls == 2
    assert spy.tick_calls == [1.0, 1.0, 1.0]


def test_manager_skips_tick_check_while_bridge_down(tmp_path, monkeypatch):
    monkeypatch.setattr("src.engine.manager.is_market_open", lambda *a: True)
    spy = _Spy()
    spy.health_result = {"initialized": True, "connected": False}
    m, st = _mgr(tmp_path, spy)
    m._watchdog_checks({"tick_age_s": 9999.0}, now=1000.0)
    assert spy.health_calls == 1
    assert spy.tick_calls == []                           # one fault, one alert


def test_manager_health_polled_outside_hours_tick_not(tmp_path, monkeypatch):
    # Process/bridge health alerts fire around the clock; tick staleness does not.
    monkeypatch.setattr("src.engine.manager.is_market_open", lambda *a: False)
    spy = _Spy()
    m, st = _mgr(tmp_path, spy)
    m._watchdog_checks({"tick_age_s": 9999.0}, now=1000.0)
    assert spy.health_calls == 1
    assert spy.tick_calls == []


def test_manager_watchdog_exception_never_breaks_tick(tmp_path, monkeypatch):
    monkeypatch.setattr("src.engine.manager.is_market_open", lambda *a: True)

    class _Boom(_Spy):
        def check_tick(self, age):
            raise RuntimeError("alert transport down")

    m, st = _mgr(tmp_path, _Boom())
    res = m.tick()                                        # must not raise
    assert isinstance(res, dict)


# ----------------------------- health alerts run outside market hours (item 3)
def test_disconnect_alerts_outside_market_hours(tmp_path, sent, monkeypatch):
    monkeypatch.setattr("src.engine.watchdog.is_market_open", lambda *a: False)
    w = Watchdog(_settings(tmp_path))
    assert w.check_health({"initialized": True, "connected": False}) == ["mt5_disconnected"]
    assert w.check_health(None) == ["mt5_init_failed"]    # bridge down at night
    assert _kinds(sent) == ["mt5_disconnected", "mt5_init_failed"]  # 2 types, 1 each


def test_recovery_outside_market_hours_is_single(tmp_path, sent, monkeypatch):
    monkeypatch.setattr("src.engine.watchdog.is_market_open", lambda *a: False)
    w = Watchdog(_settings(tmp_path))
    w.check_health(None)
    assert w.check_health({"initialized": True, "connected": True}) == ["RECOVERED"]
    assert w.check_health({"initialized": True, "connected": True}) == []
    assert _kinds(sent).count("RECOVERED") == 1


def _myt(y, mo, d, h, mi):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime(y, mo, d, h, mi, tzinfo=ZoneInfo("Asia/Kuala_Lumpur"))


def test_market_schedule_pu_prime_winter():
    from src.engine.watchdog import is_market_open as open_
    # Monday 2027-01-04: closed until 06:00 reopen (old code said open at 00:00)
    assert open_(_myt(2027, 1, 4, 0, 30)) is False
    assert open_(_myt(2027, 1, 4, 5, 59)) is False
    assert open_(_myt(2027, 1, 4, 6, 0)) is True
    # Tue-Fri daily rollover pause 06:00-07:05 MYT
    assert open_(_myt(2027, 1, 5, 5, 50)) is True    # pre-rollover still trading
    assert open_(_myt(2027, 1, 5, 6, 30)) is False   # pause
    assert open_(_myt(2027, 1, 5, 7, 10)) is True
    # old 21:55-22:05 window no longer excluded
    assert open_(_myt(2027, 1, 5, 21, 56)) is True
    # Friday 2027-01-08: pause, then open
    assert open_(_myt(2027, 1, 8, 6, 30)) is False
    assert open_(_myt(2027, 1, 8, 12, 0)) is True
    # Saturday 2027-01-09: session until 06:00, closed after
    assert open_(_myt(2027, 1, 9, 5, 59)) is True
    assert open_(_myt(2027, 1, 9, 6, 0)) is False
    # Sunday 2027-01-10: closed all day
    assert open_(_myt(2027, 1, 10, 12, 0)) is False
    assert open_(_myt(2027, 1, 10, 23, 0)) is False
