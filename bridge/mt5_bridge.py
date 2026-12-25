"""Wine-side MT5 bridge — HTTP/JSON listener on 127.0.0.1 only.

Runs under Wine Python 3.11.9 (WINEPREFIX=/opt/mt5-wine, DISPLAY=:1).
Uses stdlib http.server only (no extra Wine deps).

Modes:
  - Real MT5: imports MetaTrader5, initializes, serves live data.
  - Mock (MOCK_BRIDGE=1 or MT5 unavailable): serves simulated XAUUSD.s
    ticks/rates/positions so dry-run + scenario simulation work while
    markets are closed. POST /order is blocked unless DRY_RUN=false
    AND term_trade_allowed=True (mock reports False by default).

Endpoints:
  GET  /health, /tick, /rates, /positions, /orders,
       /symbol-info, /account-info
  POST /order, /close, /modify

POST /close closes a position with the OPPOSITE deal at the executable
tick price (long -> SELL at bid, short -> BUY at ask) after looking the
position direction up in MT5. The caller only sends {ticket, volume} and
must never be trusted to imply a side.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

HOST = os.getenv("BRIDGE_HOST", "127.0.0.1")
PORT = int(os.getenv("BRIDGE_PORT", "5001"))
SYMBOL = os.getenv("MT5_SYMBOL", "XAUUSD.s")
MAGIC = int(os.getenv("MT5_MAGIC", "37571431"))
DRY_RUN = os.getenv("DRY_RUN", "true").lower() in ("1", "true", "yes")
MOCK = os.getenv("MOCK_BRIDGE", "0") == "1"

# --- Mock state (simulated XAUUSD.s) ---
_mock_price = 3637.00
_mock_positions: list[dict] = []
_mock_orders: list[dict] = []
_mock_spread_points = 25
_mock_tick_age_s = 0.0

try:
    import MetaTrader5 as mt5  # type: ignore
    _MT5_AVAILABLE = True
except Exception:
    mt5 = None  # type: ignore
    _MT5_AVAILABLE = False

USE_MOCK = MOCK or not _MT5_AVAILABLE


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mock_tick() -> dict:
    ts = datetime.fromtimestamp(time.time() - _mock_tick_age_s, timezone.utc)
    return {
        "symbol": SYMBOL,
        "bid": round(_mock_price - 0.10, 2),
        "ask": round(_mock_price + 0.15, 2),
        "spread_points": _mock_spread_points,
        "time": ts.isoformat(),
        "time_msc": int(ts.timestamp() * 1000),
        "mock": True,
    }


def _mock_rates(count: int) -> list[dict]:
    rates = []
    price = _mock_price
    for i in range(count):
        o = price
        c = o + (0.5 if i % 2 == 0 else -0.3)
        h = max(o, c) + 0.4
        l = min(o, c) - 0.4
        rates.append({
            "time": _now_iso(), "open": round(o, 2),
            "high": round(h, 2), "low": round(l, 2),
            "close": round(c, 2), "tick_volume": 100,
            "spread": 25, "volume": 0,
        })
        price = c
    return rates


def _mock_health() -> dict:
    return {
        "initialized": True, "connected": True,
        "account_server": "PUPrime-Live 4 - Hedge",
        "balance": 283.35, "equity": 283.35,
        "free_margin": 283.35, "leverage": 500,
        "trade_allowed": False, "term_trade_allowed": False,  # holiday posture
        "mock": True, "dry_run": DRY_RUN,
    }


def _mock_symbol_info() -> dict:
    return {
        "symbol": SYMBOL, "digits": 2, "contract_size": 100.0,
        "volume_min": 0.01, "volume_max": 100.0, "volume_step": 0.01,
        "trade_stops_level": 20, "trade_freeze_level": 0,
        "filling_mode": 2, "mock": True,
    }


# --- Close helper ---------------------------------------------------------
# MT5 position.type: 0 = long (BUY), 1 = short (SELL). Closing is always the
# OPPOSITE deal at the executable price -- long -> SELL at bid, short -> BUY
# at ask. The engine/control callers only send {ticket, volume}, so the
# direction MUST be read from the position. Never default to a side: a wrong
# side does not close anything, it opens a new position in the other
# direction on top of the one we meant to flatten.
POSITION_TYPE_BUY = 0
POSITION_TYPE_SELL = 1


def _field(obj, name, default=None):
    """Read one field from an MT5 named tuple or a plain dict."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def build_close_request(ticket: int, volume, position, tick,
                        magic: int = MAGIC, filling: int = 2,
                        deviation: int = 20):
    """Build the DEAL that closes `position` at the live tick price.

    Returns (request, None, side) on success, or (None, reason, None) when
    the close cannot be built safely -- callers must report the reason and
    must NOT fall back to a guessed side.
    """
    if mt5 is None:
        return None, "mt5_unavailable", None
    if position is None:
        return None, "position_not_found", None
    ptype = _field(position, "type")
    if ptype == POSITION_TYPE_BUY:            # long -> sell the bid
        side, price_key, order_type = "SELL", "bid", mt5.ORDER_TYPE_SELL
    elif ptype == POSITION_TYPE_SELL:         # short -> buy the ask
        side, price_key, order_type = "BUY", "ask", mt5.ORDER_TYPE_BUY
    else:
        return None, f"unknown_position_type={ptype!r}", None

    pos_volume = float(_field(position, "volume", 0.0) or 0.0)
    try:
        vol = pos_volume if volume is None else float(volume)
    except (TypeError, ValueError):
        return None, f"bad_volume={volume!r}", None
    if pos_volume > 0:
        vol = min(vol, pos_volume)   # over-close would reverse the position
    if vol <= 0:
        return None, "zero_volume", None

    price = _field(tick, price_key) if tick is not None else None
    if not price or float(price) <= 0:
        return None, f"no_{price_key}_price", None

    return {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": _field(position, "symbol", SYMBOL),
        "position": int(ticket),
        "volume": round(vol, 2),
        "type": order_type,
        "price": round(float(price), 2),
        "deviation": int(deviation),
        "magic": int(_field(position, "magic", magic) or magic),
        "type_filling": int(filling),
        "comment": "close-by-opposite-deal",
    }, None, side


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quiet logs
        pass

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length == 0:
            return {}
        try:
            return json.loads(self.rfile.read(length))
        except Exception:
            return {}

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        path = parsed.path
        if USE_MOCK:
            if path == "/health":
                return self._send(200, _mock_health())
            if path == "/tick":
                return self._send(200, _mock_tick())
            if path == "/rates":
                count = int(qs.get("count", ["50"])[0])
                return self._send(200, {"rates": _mock_rates(count),
                                        "mock": True})
            if path == "/positions":
                return self._send(200, {"positions": _mock_positions,
                                        "mock": True})
            if path == "/orders":
                return self._send(200, {"orders": _mock_orders,
                                        "mock": True})
            if path == "/symbol-info":
                return self._send(200, _mock_symbol_info())
            if path == "/account-info":
                return self._send(200, {"balance": 283.35,
                                        "free_margin": 283.35,
                                        "leverage": 500, "mock": True})
            return self._send(404, {"error": "not found"})
        # Real MT5 path (trader host, Wine).
        try:
            if path == "/health":
                ti = mt5.terminal_info()
                ai = mt5.account_info()
                # initialized = the MT5 terminal answered (process/bridge
                # health). trade_allowed is a MARKET/CONFIG state (Algo
                # Trading switch, holiday, closed session); it is reported
                # separately and must never be folded into `initialized`,
                # or a closed market reads as an init failure.
                trade_ok = bool(getattr(ti, "trade_allowed", False)) if ti else False
                return self._send(200, {
                    "initialized": ti is not None,
                    "connected": bool(getattr(ti, "connected", False)) if ti else False,
                    "trade_allowed": trade_ok,
                    "term_trade_allowed": trade_ok,
                    "account_server": ai.server if ai else "",
                    "balance": ai.balance if ai else 0.0,
                    "free_margin": ai.margin_free if ai else 0.0,
                    "leverage": ai.leverage if ai else 500,
                })
            if path == "/tick":
                t = mt5.symbol_info_tick(qs.get("symbol", [SYMBOL])[0])
                return self._send(200, {
                    "bid": t.bid, "ask": t.ask,
                    "spread_points": int((t.ask - t.bid) / 0.01),
                    "time": datetime.fromtimestamp(t.time, timezone.utc).isoformat(),
                    "time_msc": t.time_msc,
                })
            if path == "/rates":
                tf = qs.get("timeframe", ["M5"])[0]
                count = int(qs.get("count", ["50"])[0])
                tf_map = {"M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5}
                rates = mt5.copy_rates_from_pos(
                    qs.get("symbol", [SYMBOL])[0],
                    tf_map.get(tf, mt5.TIMEFRAME_M5), 0, count)
                return self._send(200, {"rates": [
                    {"time": datetime.fromtimestamp(r[0], timezone.utc).isoformat(),
                     "open": r[1], "high": r[2], "low": r[3],
                     "close": r[4], "tick_volume": r[5],
                     "spread": r[6], "volume": r[7]} for r in rates]})
            if path == "/positions":
                sym = qs.get("symbol", [SYMBOL])[0]
                magic = int(qs.get("magic", [MAGIC])[0])
                pos = mt5.positions_get(symbol=sym)
                return self._send(200, {"positions": [
                    {"ticket": p.ticket, "type": p.type,
                     "volume": p.volume, "price_open": p.price_open,
                     "profit": p.profit, "swap": p.swap,
                     "magic": p.magic, "symbol": p.symbol}
                    for p in (pos or []) if p.magic == magic]})
            if path == "/orders":
                sym = qs.get("symbol", [SYMBOL])[0]
                magic = int(qs.get("magic", [MAGIC])[0])
                ords = mt5.orders_get(symbol=sym)
                return self._send(200, {"orders": [
                    {"ticket": o.ticket, "type": o.type,
                     "volume": o.volume_initial, "price_open": o.price_open,
                     "magic": o.magic, "symbol": o.symbol}
                    for o in (ords or []) if o.magic == magic]})
            if path == "/symbol-info":
                si = mt5.symbol_info(qs.get("symbol", [SYMBOL])[0])
                return self._send(200, {
                    "digits": si.digits, "contract_size": si.trade_contract_size,
                    "volume_min": si.volume_min, "volume_max": si.volume_max,
                    "volume_step": si.volume_step,
                    "trade_stops_level": si.trade_stops_level,
                    "trade_freeze_level": si.trade_freeze_level,
                    "filling_mode": si.filling_mode})
            if path == "/account-info":
                ai = mt5.account_info()
                return self._send(200, {
                    "balance": ai.balance, "equity": ai.equity,
                    "margin": ai.margin, "free_margin": ai.margin_free,
                    "leverage": ai.leverage})
            return self._send(404, {"error": "not found"})
        except Exception as exc:
            return self._send(500, {"error": str(exc)})

    def do_POST(self) -> None:
        global _mock_price, _mock_spread_points, _mock_tick_age_s
        parsed = urlparse(self.path)
        payload = self._read_json()
        # --- Mock simulation controls (USE_MOCK only; NOT orders) ---
        if USE_MOCK and parsed.path.startswith("/mock/"):
            if parsed.path == "/mock/price":
                _mock_price = round(float(payload.get("price", _mock_price)), 2)
                return self._send(200, {"ok": True, "price": _mock_price,
                                        "mock": True})
            if parsed.path == "/mock/spread":
                _mock_spread_points = int(payload.get("spread_points", 25))
                return self._send(200, {"ok": True,
                                        "spread_points": _mock_spread_points,
                                        "mock": True})
            if parsed.path == "/mock/tick-age":
                _mock_tick_age_s = float(payload.get("age_s", 0.0))
                return self._send(200, {"ok": True, "tick_age_s": _mock_tick_age_s,
                                        "mock": True})
            if parsed.path == "/mock/reset":
                _mock_price = 3637.00
                _mock_spread_points = 25
                _mock_tick_age_s = 0.0
                return self._send(200, {"ok": True, "price": _mock_price,
                                        "spread_points": _mock_spread_points,
                                        "tick_age_s": _mock_tick_age_s,
                                        "mock": True})
            return self._send(404, {"error": "unknown mock control"})
        # Gate: DRY_RUN=false AND term_trade_allowed=True.
        term_allowed = False
        if not USE_MOCK:
            try:
                ti = mt5.terminal_info()
                term_allowed = bool(ti.trade_allowed) if ti else False
            except Exception:
                term_allowed = False
        if DRY_RUN or not term_allowed:
            return self._send(403, {
                "error": "blocked: DRY_RUN or term_trade_allowed=False",
                "dry_run": DRY_RUN, "term_trade_allowed": term_allowed})
        if USE_MOCK:
            return self._send(200, {"retcode": 10009, "mock": True,
                                    "comment": "mock fill"})
        try:
            if parsed.path == "/order":
                req = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "symbol": payload.get("symbol", SYMBOL),
                    "volume": float(payload.get("volume", 0.01)),
                    "type": mt5.ORDER_TYPE_BUY if payload.get("type") == "BUY"
                    else mt5.ORDER_TYPE_SELL,
                    "price": float(payload.get("price", 0.0)),
                    "sl": float(payload.get("sl", 0.0)),
                    "tp": float(payload.get("tp", 0.0)),
                    "magic": int(payload.get("magic", MAGIC)),
                    "deviation": int(payload.get("deviation", 20)),
                    "type_filling": int(payload.get("filling", 2)),
                }
                res = mt5.order_send(req)
                return self._send(200, {
                    "retcode": res.retcode, "deal": res.deal,
                    "order": res.order, "comment": res.comment})
            if parsed.path == "/close":
                try:
                    ticket = int(payload["ticket"])
                except (KeyError, TypeError, ValueError):
                    return self._send(400, {"error": "missing_or_invalid_ticket"})
                try:
                    found = mt5.positions_get(ticket=ticket)
                except Exception as exc:
                    return self._send(500, {"error": f"positions_get: {exc}",
                                            "ticket": ticket})
                position = found[0] if found else None
                if position is None:
                    return self._send(404, {"error": "position_not_found",
                                            "ticket": ticket})
                symbol = _field(position, "symbol", SYMBOL)
                req, why, side = build_close_request(
                    ticket, payload.get("volume"), position,
                    mt5.symbol_info_tick(symbol),
                    filling=int(payload.get("filling", 2)),
                    deviation=int(payload.get("deviation", 20)))
                if req is None:
                    return self._send(409, {"error": why, "ticket": ticket,
                                            "closed": False})
                res = mt5.order_send(req)
                if res is None:
                    return self._send(502, {
                        "error": "order_send_returned_None",
                        "last_error": mt5.last_error(),
                        "ticket": ticket, "closed": False})
                return self._send(200, {
                    "ticket": ticket, "closed": True, "side": side,
                    "volume": req["volume"], "price": req["price"],
                    "retcode": res.retcode,
                    "deal": getattr(res, "deal", None),
                    "order": getattr(res, "order", None),
                    "comment": getattr(res, "comment", "")})
            if parsed.path == "/modify":
                res = mt5.order_send({
                    "action": mt5.TRADE_ACTION_SLTP,
                    "position": int(payload["ticket"]),
                    "sl": float(payload.get("sl", 0.0)),
                    "tp": float(payload.get("tp", 0.0))})
                return self._send(200, {"retcode": res.retcode})
            return self._send(404, {"error": "not found"})
        except Exception as exc:
            return self._send(500, {"error": str(exc)})


if __name__ == "__main__":
    print(f"MT5 bridge on {HOST}:{PORT} mock={USE_MOCK} dry_run={DRY_RUN}")
    HTTPServer((HOST, PORT), Handler).serve_forever()
