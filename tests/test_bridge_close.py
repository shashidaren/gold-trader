"""B2 regression: bridge POST /close must close with the OPPOSITE deal at the
executable tick price, and must never guess a side.

Before the fix the handler always sent ORDER_TYPE_SELL at price 0.0, so
closing a live SELL (short) either failed or opened a BUY on top of it.

`bridge/mt5_bridge.py` is not a package and MetaTrader5 is absent on Linux,
so each test loads the file fresh and injects a fake `mt5` -- that is the
only way to exercise the real (non-mock) code path the bug lived in.
"""

import contextlib
import importlib.util
import json
import pathlib
import sys
import threading
import types
import urllib.error
import urllib.request

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
BRIDGE_PATH = ROOT / "bridge" / "mt5_bridge.py"

TICKET = 501234
MAGIC = 37571431
BID = 3636.90
ASK = 3637.15


def _position(ptype: int, volume: float = 0.03) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        ticket=TICKET, type=ptype, volume=volume, symbol="XAUUSD.s",
        magic=MAGIC, price_open=3665.00, profit=1.50, swap=0.0)


class FakeMT5:
    """Minimal stand-in for the MetaTrader5 module (only what /close touches)."""

    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1

    def __init__(self, positions=(), bid=BID, ask=ASK, trade_allowed=True):
        self._positions = list(positions)
        self.bid, self.ask = bid, ask
        self.trade_allowed = trade_allowed
        self.sent = []
        self.result = types.SimpleNamespace(
            retcode=10009, deal=11, order=22, comment="done")

    # -- MT5 surface used by the bridge -------------------------------
    def positions_get(self, ticket=None, symbol=None, **kwargs):
        return tuple(p for p in self._positions
                     if ticket is None or p.ticket == ticket)

    def symbol_info_tick(self, symbol):
        return types.SimpleNamespace(bid=self.bid, ask=self.ask,
                                     time=0, time_msc=0)

    def terminal_info(self):
        return types.SimpleNamespace(trade_allowed=self.trade_allowed,
                                     connected=True)

    def order_send(self, request):
        self.sent.append(request)
        return self.result

    def last_error(self):
        return (0, "ok")


@pytest.fixture()
def bridge():
    """Fresh module import per test (module reads env at import time)."""
    spec = importlib.util.spec_from_file_location("mt5_bridge_under_test",
                                                  BRIDGE_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    # MetaTrader5 is not installed on Linux, so the module's `mt5` is None.
    # Inject a fake so the real (non-mock) close path can be exercised.
    mod.mt5 = FakeMT5()
    return mod


@contextlib.contextmanager
def _served(mod):
    """Run the bridge's real HTTPServer on an ephemeral port."""
    server = mod.HTTPServer(("127.0.0.1", 0), mod.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _post(addr: str, path: str, payload: dict):
    req = urllib.request.Request(
        f"http://{addr}{path}", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def _live(mod, fake: FakeMT5) -> FakeMT5:
    """Put the module on the real (non-mock, armed) path with `fake` MT5."""
    mod.mt5 = fake
    mod.USE_MOCK = False
    mod.DRY_RUN = False
    return fake


# --------------------------------------------------------------- unit level
def test_close_short_sends_buy_at_ask(bridge):
    """Closing a SELL position must send a BUY deal at the ask."""
    fake = _live(bridge, FakeMT5(positions=[_position(bridge.POSITION_TYPE_SELL)]))
    req, why, side = bridge.build_close_request(
        TICKET, 0.03, _position(bridge.POSITION_TYPE_SELL), fake.symbol_info_tick("XAUUSD.s"))
    assert why is None, why
    assert side == "BUY"
    assert req["type"] == FakeMT5.ORDER_TYPE_BUY
    assert req["price"] == pytest.approx(ASK)
    assert req["position"] == TICKET


def test_close_long_sends_sell_at_bid(bridge):
    """Closing a BUY position must send a SELL deal at the bid."""
    fake = FakeMT5()
    req, why, side = bridge.build_close_request(
        TICKET, 0.03, _position(bridge.POSITION_TYPE_BUY), fake.symbol_info_tick("XAUUSD.s"))
    assert why is None, why
    assert side == "SELL"
    assert req["type"] == FakeMT5.ORDER_TYPE_SELL
    assert req["price"] == pytest.approx(BID)


def test_close_never_sends_zero_price(bridge):
    """The old bug sent price 0.0; every direction must carry a real price."""
    for ptype in (bridge.POSITION_TYPE_BUY, bridge.POSITION_TYPE_SELL):
        req, why, _ = bridge.build_close_request(
            TICKET, 0.01, _position(ptype),
            FakeMT5().symbol_info_tick("XAUUSD.s"))
        assert why is None, why
        assert req["price"] > 0


def test_close_refuses_unknown_position_type(bridge):
    """An unrecognised type is an error, never a defaulted side."""
    req, why, side = bridge.build_close_request(
        TICKET, 0.01, _position(7), FakeMT5().symbol_info_tick("XAUUSD.s"))
    assert req is None and side is None
    assert "unknown_position_type" in why


def test_close_without_tick_price_is_refused(bridge):
    """No executable price -> refuse (rather than sending price 0.0)."""
    req, why, _ = bridge.build_close_request(
        TICKET, 0.01, _position(bridge.POSITION_TYPE_SELL),
        types.SimpleNamespace(bid=BID, ask=0.0))
    assert req is None
    assert why == "no_ask_price"


def test_close_volume_defaults_to_position_and_never_overcloses(bridge):
    """volume omitted -> full position; volume too big -> clamped, not reversed."""
    tick = FakeMT5().symbol_info_tick("XAUUSD.s")
    pos = _position(bridge.POSITION_TYPE_SELL, volume=0.03)
    req, why, _ = bridge.build_close_request(TICKET, None, pos, tick)
    assert why is None and req["volume"] == pytest.approx(0.03)
    req, why, _ = bridge.build_close_request(TICKET, 5.0, pos, tick)
    assert why is None and req["volume"] == pytest.approx(0.03)


# -------------------------------------------------------------- HTTP level
def test_http_close_short_position_closes_with_buy(bridge):
    """End-to-end: the wired handler closes a short with a BUY at the ask."""
    fake = _live(bridge, FakeMT5(positions=[_position(bridge.POSITION_TYPE_SELL)]))
    with _served(bridge) as addr:
        code, body = _post(addr, "/close", {"ticket": TICKET, "volume": 0.03})
    assert code == 200, body
    assert body["closed"] is True and body["side"] == "BUY"
    assert len(fake.sent) == 1
    assert fake.sent[0]["type"] == FakeMT5.ORDER_TYPE_BUY
    assert fake.sent[0]["price"] == pytest.approx(ASK)


def test_http_close_unknown_ticket_is_404_and_sends_nothing(bridge):
    """A ticket MT5 does not know must not produce a blind deal."""
    fake = _live(bridge, FakeMT5(positions=[]))
    with _served(bridge) as addr:
        code, body = _post(addr, "/close", {"ticket": 999, "volume": 0.01})
    assert code == 404, body
    assert body["error"] == "position_not_found"
    assert fake.sent == []


def test_http_close_still_blocked_by_dry_run_gate(bridge):
    """The B2 fix must not open a path around the DRY_RUN/term gate."""
    fake = bridge.mt5 = FakeMT5(positions=[_position(bridge.POSITION_TYPE_SELL)])
    bridge.USE_MOCK = False
    bridge.DRY_RUN = True                      # holiday posture
    with _served(bridge) as addr:
        code, body = _post(addr, "/close", {"ticket": TICKET, "volume": 0.03})
    assert code == 403, body
    assert fake.sent == []


# ----------------------- bidirectional /close over HTTP + partial volume (item 2)
def test_http_close_long_position_closes_with_sell_at_bid(bridge):
    """Long -> SELL at the BID, position=ticket, opposite deal type."""
    fake = _live(bridge, FakeMT5(positions=[_position(bridge.POSITION_TYPE_BUY)]))
    with _served(bridge) as addr:
        code, body = _post(addr, "/close", {"ticket": TICKET, "volume": 0.03})
    assert code == 200, body
    assert body["side"] == "SELL"
    assert len(fake.sent) == 1
    deal = fake.sent[0]
    assert deal["type"] == FakeMT5.ORDER_TYPE_SELL
    assert deal["price"] == pytest.approx(BID)
    assert deal["position"] == TICKET


def test_http_close_short_position_partial_volume(bridge):
    """Partial close: only the requested volume is sent; position not reversed."""
    fake = _live(bridge, FakeMT5(positions=[_position(bridge.POSITION_TYPE_SELL, 0.03)]))
    with _served(bridge) as addr:
        code, body = _post(addr, "/close", {"ticket": TICKET, "volume": 0.01})
    assert code == 200, body
    assert body["volume"] == pytest.approx(0.01)
    deal = fake.sent[0]
    assert deal["volume"] == pytest.approx(0.01)
    assert deal["type"] == FakeMT5.ORDER_TYPE_BUY and deal["price"] == pytest.approx(ASK)
    assert deal["position"] == TICKET


def test_http_close_long_partial_volume(bridge):
    fake = _live(bridge, FakeMT5(positions=[_position(bridge.POSITION_TYPE_BUY, 0.03)]))
    with _served(bridge) as addr:
        code, body = _post(addr, "/close", {"ticket": TICKET, "volume": 0.02})
    assert code == 200, body
    deal = fake.sent[0]
    assert deal["volume"] == pytest.approx(0.02)
    assert deal["type"] == FakeMT5.ORDER_TYPE_SELL and deal["price"] == pytest.approx(BID)
