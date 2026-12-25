"""Bridge /health semantics (item 1).

`initialized` = the MT5 terminal answered. `trade_allowed` (Algo Trading,
holiday, closed market) is reported separately and must NOT produce
`mt5_init_failed` in the watchdog. Exercised through the real HTTP handler.
"""
import contextlib
import importlib.util
import json
import pathlib
import sys
import threading
import types
import urllib.request

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from src.alerts import telegram_notifier  # noqa: E402
from src.engine.config import Settings  # noqa: E402
from src.engine.watchdog import Watchdog  # noqa: E402

BRIDGE_PATH = pathlib.Path(__file__).resolve().parents[1] / "bridge" / "mt5_bridge.py"


class FakeHealthMT5:
    """MT5 stand-in for /health only. terminal=None simulates no terminal."""

    def __init__(self, terminal):
        self._terminal = terminal

    def terminal_info(self):
        return self._terminal

    def account_info(self):
        return types.SimpleNamespace(server="PUPrime-Live 4 - Hedge", balance=283.35,
                                     margin_free=283.35, leverage=500)


class _Terminal(types.SimpleNamespace):
    """Real MT5 TerminalInfo is a namedtuple: it has _asdict()."""

    def _asdict(self):
        return dict(vars(self))


def _terminal(connected=True, trade_allowed=True):
    return _Terminal(connected=connected, trade_allowed=trade_allowed)


@pytest.fixture()
def bridge():
    spec = importlib.util.spec_from_file_location("mt5_bridge_health", BRIDGE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.USE_MOCK = False
    mod.DRY_RUN = True
    return mod


@contextlib.contextmanager
def _served(mod):
    server = mod.HTTPServer(("127.0.0.1", 0), mod.Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield f"127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=5)


def _get_health(mod, terminal):
    mod.mt5 = FakeHealthMT5(terminal)
    with _served(mod) as addr:
        with urllib.request.urlopen(f"http://{addr}/health", timeout=5) as r:
            return r.status, json.loads(r.read())


# ----------------------------------------------------- /health states
def test_healthy_terminal_trading_on(bridge):
    code, body = _get_health(bridge, _terminal(connected=True, trade_allowed=True))
    assert code == 200
    assert body["initialized"] is True and body["connected"] is True
    assert body["trade_allowed"] is True and body["term_trade_allowed"] is True


def test_closed_market_or_algo_off_is_still_initialized(bridge):
    # Holiday / Algo Trading disabled: terminal is up, trading is not allowed.
    code, body = _get_health(bridge, _terminal(connected=True, trade_allowed=False))
    assert code == 200
    assert body["initialized"] is True          # NOT an init failure
    assert body["connected"] is True
    assert body["trade_allowed"] is False and body["term_trade_allowed"] is False


def test_no_terminal_is_not_initialized(bridge):
    code, body = _get_health(bridge, None)
    assert code == 200
    assert body["initialized"] is False
    assert body["connected"] is False and body["trade_allowed"] is False


def test_terminal_disconnected_is_initialized_but_not_connected(bridge):
    code, body = _get_health(bridge, _terminal(connected=False, trade_allowed=True))
    assert body["initialized"] is True
    assert body["connected"] is False


# ------------------------------------ watchdog reads the /health states
@pytest.fixture
def sent(monkeypatch):
    telegram_notifier._last_sent.clear()
    calls = []

    class _Resp:
        def raise_for_status(self):
            return None

    monkeypatch.setattr(telegram_notifier.httpx, "post",
                        lambda url, json=None, timeout=None: calls.append(json["text"]) or _Resp())
    yield calls
    telegram_notifier._last_sent.clear()


def _watchdog(tmp_path):
    s = Settings(dry_run=True, trading_enabled=False,
                 state_path=str(tmp_path / "s.json"), data_dir=str(tmp_path),
                 telegram_bot_token="tok", telegram_chat_id="chat",
                 telegram_enabled=True)
    return Watchdog(s)


def test_closed_market_health_does_not_fire_init_failed(bridge, tmp_path, sent):
    _, body = _get_health(bridge, _terminal(connected=True, trade_allowed=False))
    assert Watchdog(_watchdog(tmp_path).s).check_health(body) == []
    assert sent == []


def test_no_terminal_fires_init_failed(bridge, tmp_path, sent):
    _, body = _get_health(bridge, None)
    assert _watchdog(tmp_path).check_health(body) == ["mt5_init_failed"]
