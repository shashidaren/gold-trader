#!/usr/bin/env python3
"""Isolated mock trial suite: fault injection against a temp state dir.

Safety rails (enforced in code, not by convention):
  * DRY_RUN=true, TRADING_ENABLED=false, TELEGRAM_ENABLED=false and an
    unreachable bridge port are pinned in os.environ BEFORE any engine import.
    Explicit env wins over /opt/gold-trader/.env (load_dotenv override=False).
  * All state lives in a fresh temp dir. The script aborts if that dir would
    resolve inside the live /opt/gold-trader/data.
  * Telegram is captured in memory (httpx shim); nothing is sent.
  * No systemd, no running service, no live state file is touched.

Usage:
  scripts/mock_trial.py [--log-dir DIR]     (default DIR=/tmp/mock-trials)

Writes DIR/mock_trial_<UTC timestamp>.log, one TSV line per check:
  time  id  verdict  name  expected  actual
Verdicts: PASS, FAIL (a defect or a broken expectation), UNPROVEN (a gap this
mock cannot prove; not counted as a pass). Exit code 1 if any FAIL.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------- safety pins
TMP = Path(tempfile.mkdtemp(prefix="mock-trial-"))
LIVE_DATA = Path("/opt/gold-trader/data")
if TMP.resolve().is_relative_to(LIVE_DATA.resolve()):   # defensive
    sys.exit("refusing: temp dir inside live data dir")
os.environ.update({
    "DRY_RUN": "true", "TRADING_ENABLED": "false", "TELEGRAM_ENABLED": "false",
    "TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": "",
    "DASHBOARD_PASSWORD": "trial-only-pw", "DASHBOARD_AUTH_TOKEN": "",
    "STATE_PATH": str(TMP / "app_engine_state.json"), "DATA_DIR": str(TMP),
    "BRIDGE_HOST": "127.0.0.1", "BRIDGE_PORT": "1",    # no live bridge
})

from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from src.alerts import telegram_notifier  # noqa: E402
from src.engine import manager as M  # noqa: E402
from src.engine import watchdog as W  # noqa: E402
from src.engine.config import Settings  # noqa: E402
from src.engine.state import default_state, load_state, load_state_checked  # noqa: E402
from src.engine.watchdog import HOLIDAYS_MYT, Watchdog, is_market_open  # noqa: E402
from tests.mocks.mock_bridge import MockBridge  # noqa: E402

MY = ZoneInfo("Asia/Kuala_Lumpur")
RESULTS: list[tuple[str, str, str]] = []
LOG = None


# ------------------------------------------------------------------ logging
def _emit(verdict: str, sid: str, name: str, expected: str, actual: str) -> None:
    ts = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    line = f"{ts}\t{sid}\t{verdict}\t{name}\texpected={expected}\tactual={actual}"
    print(line)
    LOG.write(line + "\n")
    LOG.flush()
    RESULTS.append((sid, name, verdict))


def check(sid: str, name: str, expected, actual) -> None:
    verdict = "PASS" if expected == actual else "FAIL"
    _emit(verdict, sid, name, repr(expected), repr(actual))


def unproven(sid: str, name: str, why: str) -> None:
    _emit("UNPROVEN", sid, name, "-", why)


# ---------------------------------------------------------- test helpers
WATCH_KINDS = ("mt5_init_failed", "mt5_disconnected", "tick_stale", "RECOVERED",
               "state_corrupt")


class Sink:
    """Captures Telegram texts; restores the real httpx afterwards."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self._real = telegram_notifier.httpx

    def __enter__(self):
        sink = self

        class _Resp:
            def raise_for_status(self):
                return None

        def fake_post(url, json=None, timeout=None):
            sink.texts.append(json["text"])
            return _Resp()

        class _Shim:
            post = staticmethod(fake_post)

        telegram_notifier.httpx = _Shim
        telegram_notifier._last_sent.clear()
        return self

    def __exit__(self, *exc):
        telegram_notifier.httpx = self._real
        telegram_notifier._last_sent.clear()

    def kinds(self, only=WATCH_KINDS) -> list[str]:
        """Alert types in order. Default filters to watchdog alerts; manager
        events (armed, layer_filled, ...) also reach Telegram and are ignored."""
        out = [t[1:t.index("]")] for t in self.texts]
        return [k for k in out if k in only]


@contextmanager
def market(open_: bool):
    orig = (M.is_market_open, W.is_market_open)
    M.is_market_open = lambda *a, **k: open_
    W.is_market_open = lambda *a, **k: open_
    try:
        yield
    finally:
        M.is_market_open, W.is_market_open = orig


def make(d: Path, bridge, *, live: bool = False, watch: bool = False, state=None):
    d.mkdir(parents=True, exist_ok=True)
    s = Settings(dry_run=not live, trading_enabled=live,
                 state_path=str(d / "engine_state.json"), data_dir=str(d),
                 telegram_bot_token="trial", telegram_chat_id="trial",
                 telegram_enabled=True, telegram_cooldown_s=300,
                 max_tick_age_s=10.0)
    wd = Watchdog(s) if watch else None
    st = state if state is not None else default_state()
    return M.GridManager(s, bridge, st, watchdog=wd), st, s


def force_health_poll(m) -> None:
    m._health_checked_at = float("-inf")


class DownBridge(MockBridge):
    """Bridge process unreachable: every call raises."""

    def __init__(self):
        super().__init__(price=3637.0)
        self.down = False

    def _maybe(self):
        if self.down:
            raise ConnectionError("bridge down")

    def health(self):
        self._maybe()
        return super().health()

    def tick(self, symbol="XAUUSD.s"):
        self._maybe()
        return super().tick(symbol)

    def rates(self, *a, **k):
        self._maybe()
        return super().rates(*a, **k)

    def positions(self, *a, **k):
        self._maybe()
        return super().positions(*a, **k)


# ---------------------------------------------------------------- scenarios
def s1_state(base: Path) -> None:
    d = base / "s1"
    st = load_state(str(d / "missing.json"))
    check("S1.1", "missing state file -> fresh defaults (first run)",
          "IDLE", st["status"])

    bad = d / "corrupt.json"
    d.mkdir(parents=True, exist_ok=True)
    bad.write_text("{not json")
    st2, incident = load_state_checked(str(bad))
    with Sink() as sink:
        # Same startup path as app/main.py: alert once via the manager hook.
        m, st3, _ = make(d / "c", MockBridge(), watch=True, state=st2)
        if incident is not None:
            m._event("state_corrupt", f"engine_state.json unreadable ({incident['error']})")
        check("S1.2", "corrupt state -> fail closed (breaker on + safe_lock set)",
              True, bool(st2.get("safe_lock")) and st2["circuit_breaker"] is True)
        check("S1.2a", "corrupt state -> exactly one state_corrupt alert",
              ["state_corrupt"], sink.kinds(only=("state_corrupt",)))
        check("S1.2b", "corrupt state -> unreadable file kept as a copy",
              True, bool(incident) and Path(incident["backup"]).exists())
        check("S1.2c", "corrupt state -> arming refused", False,
              m.arm_grid("SELL", 3661.0, 3667.0, 0.01)["ok"])
        check("S1.2d", "corrupt state -> tick does not crash", True,
              isinstance(m.tick(), dict))

    st4 = default_state()
    st4.update({"daily_date": "2000-01-01", "daily_pnl_usd": -20.0,
                "circuit_breaker": True, "status": "STOPPED"})
    m4, st4, _ = make(d / "p", MockBridge(), state=st4)
    m4.tick()
    check("S1.3", "prior-day state: daily P&L rolls to 0", 0.0,
          st4["daily_pnl_usd"])
    check("S1.3b", "prior-day state: breaker cleared", False,
          st4["circuit_breaker"])
    check("S1.3c", "prior-day STOPPED -> IDLE", "IDLE", st4["status"])


def s2_restart(base: Path) -> None:
    # Dry-run: paper position survives a restart with no duplicate fills.
    d = base / "s2a"
    br = MockBridge(price=3637.0)
    m, st, _ = make(d, br)
    m.arm_grid("SELL", 3661.0, 3667.0, 0.01)
    br.set_price(3661.5)
    m.tick()
    check("S2.1", "dry-run L1 fills once before restart", 1,
          len(st["paper_positions"]))
    st2 = load_state(str(d / "engine_state.json"))
    m2, st2, _ = make(d, br, state=st2)
    m2.reconcile_on_startup()
    m2.tick()
    m2.tick()
    check("S2.2", "dry-run restart: ACTIVE_GRID adopted", "ACTIVE_GRID",
          st2["status"])
    check("S2.3", "dry-run restart: still one paper position (no dup)", 1,
          len(st2["paper_positions"]))
    check("S2.4", "dry-run restart: layer_filled events == 1", 1,
          sum(1 for e in st2["events"] if e["type"] == "layer_filled"))

    # Live-mode path (mock broker): restart must not re-send orders.
    d = base / "s2b"
    br = MockBridge(price=3637.0)
    br.term_trade_allowed = True
    m, st, _ = make(d, br, live=True)
    m.arm_grid("SELL", 3661.0, 3667.0, 0.01)
    br.set_price(3661.5)
    m.tick()
    check("S2.5", "live L1 sent exactly one order", 1, len(br.orders_placed))
    st2 = load_state(str(d / "engine_state.json"))
    m2, st2, _ = make(d, br, live=True, state=st2)
    m2.reconcile_on_startup()
    m2.tick()
    m2.tick()
    check("S2.6", "live restart: no duplicate orders", 1, len(br.orders_placed))
    check("S2.7", "live restart: no closes issued", [], br.closes_made)
    check("S2.8", "live restart: ACTIVE_GRID adopted", "ACTIVE_GRID",
          st2["status"])


def s3_broker(base: Path) -> None:
    with Sink() as sink, market(True):
        # 3a: bridge process down
        d = base / "s3a"
        br = DownBridge()
        m, st, _ = make(d, br, watch=True)
        m.arm_grid("SELL", 3661.0, 3667.0, 0.01)
        br.down = True
        for _ in range(3):
            m.tick()
        check("S3.1", "bridge down: no entries", 0, len(st["paper_positions"]))
        check("S3.2", "bridge down: one mt5_init_failed alert", ["mt5_init_failed"],
              sink.kinds())
        br.down = False
        force_health_poll(m)
        m.tick()
        check("S3.3", "bridge back: single RECOVERED", ["mt5_init_failed", "RECOVERED"],
              sink.kinds())

        # 3b: MT5 terminal disconnected (initialized but not connected)
        sink.texts.clear()
        telegram_notifier._last_sent.clear()
        d = base / "s3b"
        br = MockBridge(price=3637.0)
        m, st, _ = make(d, br, watch=True)
        br.connected = False
        m.tick()
        check("S3.4", "MT5 disconnected: one mt5_disconnected alert",
              ["mt5_disconnected"], sink.kinds())
        br.connected = True
        force_health_poll(m)
        m.tick()
        check("S3.5", "MT5 reconnected: single RECOVERED",
              ["mt5_disconnected", "RECOVERED"], sink.kinds())

        # 3c: stale tick (>10 s) during active hours
        sink.texts.clear()
        telegram_notifier._last_sent.clear()
        d = base / "s3c"
        br = MockBridge(price=3637.0)
        m, st, _ = make(d, br, watch=True)
        m.arm_grid("SELL", 3661.0, 3667.0, 0.01)
        br.set_price(3661.5)
        m.tick()
        check("S3.6", "pre-stale: L1 filled", 1, len(st["paper_positions"]))
        br.set_tick_age(60.0)
        br.set_price(3664.0)
        for _ in range(5):
            m.tick()
        check("S3.7", "stale tick: entries blocked (banner)", True,
              "Stale tick" in st["manager"].get("banner", ""))
        check("S3.8", "stale tick: no new layers", 1, len(st["paper_positions"]))
        check("S3.9", "stale tick: one tick_stale alert across 5 ticks",
              ["tick_stale"], sink.kinds())
        br.set_price(3690.0)                       # adverse: basket SL territory
        m.tick()
        types = [e["type"] for e in st["events"]]
        check("S3.10", "stale tick: protective basket_sl still fires", True,
              "basket_sl" in types)
        check("S3.11", "stale tick: basket fully closed", 0, len(st["paper_positions"]))
        br.set_tick_age(0.0)
        m.tick()
        check("S3.12", "tick fresh again: exactly one RECOVERED",
              1, sink.kinds().count("RECOVERED"))
        check("S3.13", "stale tick: tick_stale sent exactly once overall",
              1, sink.kinds().count("tick_stale"))
    unproven("S3.U1", "protective exit during FULL bridge outage",
             "engine only sees last cached tick; cannot close on prices it never receives")


def s4_hours(base: Path) -> None:
    def at(y, mo, d, h, mi):
        return dt.datetime(y, mo, d, h, mi, tzinfo=MY)

    sat = dt.date(2027, 1, 2)
    sun = dt.date(2027, 1, 3)
    mon = dt.date(2027, 1, 4)
    check("S4.0", "calendar precondition: Sat/Sun/Mon", (5, 6, 0),
          (sat.weekday(), sun.weekday(), mon.weekday()))
    hol = sorted(HOLIDAYS_MYT)[0]
    hy, hm, hd = map(int, hol.split("-"))

    check("S4.1", "Saturday 10:00 MYT closed", False, is_market_open(at(2027, 1, 2, 10, 0)))
    check("S4.2", "Sunday 10:00 MYT closed", False, is_market_open(at(2027, 1, 3, 10, 0)))
    check("S4.3", f"holiday {hol} 10:00 closed", False,
          is_market_open(at(hy, hm, hd, 10, 0)))
    check("S4.4", "Monday 09:00 open", True, is_market_open(at(2027, 1, 4, 9, 0)))
    check("S4.5", "Monday 21:30 open (before rollover)", True,
          is_market_open(at(2027, 1, 4, 21, 30)))
    check("S4.6", "Monday 21:57 rollover closed", False,
          is_market_open(at(2027, 1, 4, 21, 57)))
    check("S4.7", "Monday 22:03 rollover closed", False,
          is_market_open(at(2027, 1, 4, 22, 3)))

    with Sink() as sink:
        br = MockBridge(price=3637.0)
        m, st, _ = make(base / "s4a", br, watch=True)
        with market(False):
            br.tick_age_s = 60.0
            for _ in range(3):
                m.tick()
            check("S4.8", "closed hours: stale tick does NOT alert", [], sink.kinds())
        with market(False):
            br.connected = False
            force_health_poll(m)
            m.tick()
            check("S4.9", "closed hours: bridge health still alerts (24/7)",
                  ["mt5_disconnected"], sink.kinds())


def s5_scope(base: Path) -> None:
    d = base / "s5"
    br = MockBridge(price=3637.0)
    br.term_trade_allowed = True
    # foreign magic on our symbol, foreign symbol on our magic, plus ours
    br.seed_position("SELL", 0.01, 3661.5, magic=999999, symbol="XAUUSD.s", ticket=7001)
    br.seed_position("SELL", 0.01, 3661.5, magic=37571431, symbol="EURUSD", ticket=7002)
    br.seed_position("SELL", 0.01, 3661.5, magic=37571431, symbol="XAUUSD.s", ticket=7003)
    with market(True):
        m, st, _ = make(d, br, live=True)
        m.arm_grid("SELL", 3661.0, 3667.0, 0.01)
        m.reconcile_on_startup()
        adopted = sorted(f["ticket"] for f in st["grid"]["layers_filled"])
        check("S5.1", "reconcile adopts only the scoped position", [7003], adopted)
        br.set_price(3690.0)                       # force a basket close
        m.tick()
        m.tick()
    closed = sorted(c["ticket"] for c in br.closes_made)
    check("S5.2", "only scoped ticket closed", [7003], closed)
    check("S5.3", "foreign positions untouched (both still open)",
          [7001, 7002], sorted(p["ticket"] for p in br._positions
                               if p["ticket"] in (7001, 7002)))
    check("S5.4", "zero modifies on foreign tickets", [],
          [x for x in br.modifies_made if x.get("ticket") in (7001, 7002)])


def s6_auth(base: Path) -> None:
    from app.main import app
    from src.engine.config import settings as live_settings
    # Startup wiring check: corrupt the PINNED temp state path, then start the
    # real app. Lifespan must lock the state and persist it (S1.2 end-to-end).
    Path(live_settings.state_path).write_text("{corrupt at startup")
    with TestClient(app) as c:
        check("S6.0", "app startup on corrupt state -> safe_lock set in memory",
              True, bool(app.state.engine_state.get("safe_lock")))
        on_disk, inc = load_state_checked(live_settings.state_path)
        check("S6.0b", "app startup persists the lock (restart cannot reload corrupt)",
              True, inc is None and bool(on_disk.get("safe_lock")))
        check("S6.1", "GET /api/health unauthenticated -> 401", 401,
              c.get("/api/health").status_code)
        check("S6.2", "POST /control/pause-entries unauthenticated -> 401", 401,
              c.post("/control/pause-entries").status_code)
        check("S6.3", "POST /control/stop-all unauthenticated -> 401", 401,
              c.post("/control/stop-all", json={"confirm": False}).status_code)
        try:
            with c.websocket_connect("/ws/live"):
                opened = True
        except WebSocketDisconnect as exc:
            opened = False
            code = exc.code
        check("S6.4", "WS /ws/live unauthenticated -> refused", False, opened)
        check("S6.4b", "WS refusal code is policy violation 1008", 1008,
              code if not opened else None)
        check("S6.5", "GET /healthz stays public (liveness)", 200,
              c.get("/healthz").status_code)
        bad = c.post("/login", content=b"password=wrong")
        check("S6.6", "wrong password does not create a session", 401,
              c.get("/api/health").status_code)
        ok = c.post("/login", content=b"password=trial-only-pw", follow_redirects=False)
        check("S6.7", "correct password -> redirect with session", True,
              ok.status_code in (302, 303))
        check("S6.8", "authenticated session reads /api/health", 200,
              c.get("/api/health").status_code)


# -------------------------------------------------------------------- main
def git_head() -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], text=True).strip()
    except Exception:
        return "unknown"


def main() -> int:
    global LOG
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", default="/tmp/mock-trials")
    args = ap.parse_args()
    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
    log_path = log_dir / f"mock_trial_{stamp}.log"
    LOG = log_path.open("w")
    LOG.write(f"# mock_trial head={git_head()} isolated_dir={TMP} live_data_touched=no\n")
    print(f"log: {log_path}")

    base = TMP / "scenarios"
    base.mkdir()
    for fn in (s1_state, s2_restart, s3_broker, s4_hours, s5_scope, s6_auth):
        try:
            fn(base)
        except Exception as exc:  # a crash is a FAIL, not a silent skip
            _emit("FAIL", fn.__name__, "scenario crashed", "no exception",
                  f"{type(exc).__name__}: {exc}")

    # Gaps this mock suite cannot prove. Logged, never counted as passes.
    unproven("U1", "real MT5 /health: initialized vs trade_allowed split",
             "mock returns canned health; bridge tests use a fake MT5 only")
    unproven("U2", "real /close side and price on the broker",
             "mock records payloads but does not validate side; bridge tests use a fake MT5")
    unproven("U3", "real commission and swap on XAUUSD.s",
             "EST_COMM_PER_LOT_SIDE_USD=3.50 is an estimate until checked in MT5 History")
    unproven("U4", "tick_stale during real market hours",
             "market hours are patched here; real clock covered by is_market_open unit checks")
    unproven("U5", "combined daily cap on live broker positions",
             "cap is covered by pytest cap tests (mock), not by this trial in live mode")

    counts = {v: sum(1 for *_, x in RESULTS if x == v)
              for v in ("PASS", "FAIL", "UNPROVEN")}
    summary = f"SUMMARY PASS={counts['PASS']} FAIL={counts['FAIL']} UNPROVEN={counts['UNPROVEN']}"
    print(summary)
    LOG.write(summary + "\n")
    LOG.close()
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
