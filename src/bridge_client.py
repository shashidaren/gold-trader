"""HTTP client: FastAPI engine -> Wine MT5 bridge (127.0.0.1 only).

All calls are best-effort with timeouts. Bridge failures return None
so the dashboard shows connection state instead of crashing.
"""

from __future__ import annotations

import logging

import httpx

log = logging.getLogger(__name__)


class BridgeClient:
    def __init__(self, host: str, port: int, timeout_s: float = 5.0) -> None:
        self.base = f"http://{host}:{port}"
        self.timeout = timeout_s

    def _get(self, path: str, params: dict | None = None) -> dict | None:
        try:
            r = httpx.get(f"{self.base}{path}", params=params,
                          timeout=self.timeout)
            r.raise_for_status()
            return r.json()
        except Exception as exc:
            log.warning("Bridge GET %s failed: %s", path, exc)
            return None

    def _post(self, path: str, payload: dict) -> dict | None:
        try:
            r = httpx.post(f"{self.base}{path}", json=payload,
                           timeout=self.timeout)
            r.raise_for_status()
            return r.json()
        except Exception as exc:
            log.warning("Bridge POST %s failed: %s", path, exc)
            return None

    def health(self) -> dict | None:
        return self._get("/health")

    def tick(self, symbol: str) -> dict | None:
        return self._get("/tick", {"symbol": symbol})

    def rates(self, symbol: str, timeframe: str, count: int) -> dict | None:
        return self._get("/rates", {"symbol": symbol,
                                    "timeframe": timeframe,
                                    "count": count})

    def positions(self, symbol: str, magic: int) -> dict | None:
        return self._get("/positions", {"symbol": symbol, "magic": magic})

    def orders(self, symbol: str, magic: int) -> dict | None:
        return self._get("/orders", {"symbol": symbol, "magic": magic})

    def order(self, payload: dict) -> dict | None:
        return self._post("/order", payload)

    def close(self, payload: dict) -> dict | None:
        return self._post("/close", payload)

    def modify(self, payload: dict) -> dict | None:
        return self._post("/modify", payload)

    def symbol_info(self, symbol: str) -> dict | None:
        return self._get("/symbol-info", {"symbol": symbol})

    def account_info(self) -> dict | None:
        return self._get("/account-info")
