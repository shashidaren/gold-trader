"""Mock bridge for tests: in-memory XAUUSD.s simulation.

Tracks price, spread, tick age, positions. Scenario helpers move price
to replay best/worst cases without MT5. Order payloads are recorded so
tests can assert what the grid-manager sent (e.g. sl=0 in grid mode).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone


class MockBridge:
    def __init__(self, price=3637.0, spread_points=25, balance=283.35, leverage=500):
        self.price = price
        self.spread_points = spread_points
        self.balance = balance
        self.free_margin = balance
        self.leverage = leverage
        self.term_trade_allowed = False
        self.connected = True
        self._positions = []
        self._ticket = 1000
        self.orders_placed = []   # every /order payload, for assertions
        self.closes_made = []     # every /close payload, for assertions
        self.modifies_made = []   # every /modify payload, for assertions
        self.tick_age_s = 0.0     # >0 makes tick stale

    # --- bridge-compatible API ---
    def health(self):
        return {"initialized": True, "connected": self.connected,
                "balance": self.balance, "free_margin": self.free_margin,
                "leverage": self.leverage, "term_trade_allowed": self.term_trade_allowed,
                "account_server": "PUPrime-Live 4 - Hedge", "mock": True}

    def tick(self, symbol="XAUUSD.s"):
        t = datetime.now(timezone.utc) - timedelta(seconds=self.tick_age_s)
        spread = self.spread_points * 0.01
        return {"symbol": symbol, "bid": round(self.price, 2),
                "ask": round(self.price + spread, 2),
                "spread_points": self.spread_points,
                "time": t.isoformat(),
                "time_msc": int(t.timestamp() * 1000), "mock": True}

    def rates(self, symbol="XAUUSD.s", timeframe="M5", count=60):
        rates = []
        p = self.price - 10
        for i in range(count):
            o = p
            c = o + (0.6 if i % 2 == 0 else -0.4)
            h = max(o, c) + 0.5
            l = min(o, c) - 0.5
            rates.append({"time": "2026-12-25T00:00:00+00:00", "open": o,
                          "high": h, "low": l, "close": c, "tick_volume": 100,
                          "spread": self.spread_points, "volume": 0})
            p = c
        return {"rates": rates}

    def positions(self, symbol="XAUUSD.s", magic=37571431):
        # NOTE: deliberately returns EVERYTHING (like an unfiltered server);
        # the engine must apply its own strict symbol+magic scope filter.
        return {"positions": list(self._positions)}

    def orders(self, symbol="XAUUSD.s", magic=37571431):
        return {"orders": []}

    def account_info(self):
        return {"balance": self.balance, "free_margin": self.free_margin,
                "leverage": self.leverage}

    def symbol_info(self, symbol="XAUUSD.s"):
        return {"symbol": symbol, "digits": 2, "contract_size": 100.0, "volume_min": 0.01,
                "volume_max": 100.0, "volume_step": 0.01, "trade_stops_level": 20,
                "trade_freeze_level": 0, "filling_mode": 2}

    def order(self, payload):
        self.orders_placed.append(dict(payload))
        self._ticket += 1
        pos = {"ticket": self._ticket, "type": 0 if payload.get("type") == "BUY" else 1,
               "volume": payload.get("volume", 0.01), "price_open": payload.get("price", self.price),
               "profit": 0.0, "swap": 0.0, "magic": payload.get("magic", 37571431),
               "symbol": payload.get("symbol", "XAUUSD.s")}
        self._positions.append(pos)
        return {"retcode": 10009, "deal": self._ticket, "order": self._ticket}

    def close(self, payload):
        self.closes_made.append(dict(payload))
        t = payload.get("ticket")
        self._positions = [p for p in self._positions if p["ticket"] != t]
        return {"retcode": 10009}

    def modify(self, payload):
        self.modifies_made.append(dict(payload))
        for p in self._positions:
            if p["ticket"] == payload.get("ticket"):
                p["sl"] = payload.get("sl")
        return {"retcode": 10009}

    # --- scenario helpers ---
    def move_price(self, delta):
        self.price = round(self.price + delta, 2)
        for p in self._positions:
            sign = 1 if p["type"] == 0 else -1
            p["profit"] = round(sign * (self.price - p["price_open"]) * 100 * p["volume"], 2)

    def set_price(self, price):
        self.move_price(round(price - self.price, 2))

    def set_spread(self, points):
        self.spread_points = int(points)

    def set_tick_age(self, seconds):
        self.tick_age_s = float(seconds)

    def seed_position(self, type_="SELL", volume=0.01, price_open=None,
                      magic=37571431, symbol="XAUUSD.s", ticket=None):
        """Inject a live position (for reconcile / scope tests)."""
        self._ticket += 1
        t = ticket if ticket is not None else self._ticket
        pos = {"ticket": t, "type": 0 if type_ == "BUY" else 1,
               "volume": volume,
               "price_open": price_open if price_open is not None else self.price,
               "profit": 0.0, "swap": 0.0, "magic": magic, "symbol": symbol}
        self._positions.append(pos)
        return pos

    def spike_adverse(self, direction="BUY", points_price=120.0):
        self.move_price(-points_price if direction == "BUY" else points_price)

    def spike_favourable(self, direction="BUY", points_price=12.0):
        self.move_price(points_price if direction == "BUY" else -points_price)
