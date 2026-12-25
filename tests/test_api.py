import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
# API smoke: uses real app with mock bridge injected via lifespan? Bridge unreachable -> graceful.
# We test preview logic fallback values without requiring bridge server.
def test_preview_math_without_bridge():
    from src.engine.risk import required_margin
    assert required_margin(3637,0.01,500)==__import__('pytest').approx(7.274,abs=0.01)

def test_mock_bridge_scenarios(mock):
    mock.order({"type":"BUY","volume":0.01,"price":3637.0})
    mock.spike_adverse("BUY",120)
    pos=mock.positions()["positions"][0]
    assert pos["profit"]==-120.0  # 120*100*0.01
    mock2_price=mock.price
    assert mock2_price==3517.0


def test_api_arm_waiting_for_range_with_mock_bridge(tmp_path):
    """Full HTTP flow against tests/mocks/mock_bridge.py, DRY_RUN=true."""
    from fastapi.testclient import TestClient
    from src.engine.config import settings as live_settings
    import app.main as main_app

    # Keep every path inside tmp; stay in the safe holiday posture.
    live_settings.state_path = str(tmp_path / "engine_state.json")
    live_settings.data_dir = str(tmp_path)
    live_settings.macro_cache_path = str(tmp_path / "cal.json")
    live_settings.dry_run = True
    live_settings.trading_enabled = False
    # Park the lifespan's background tick loop: this test drives mgr.tick()
    # manually, and a 1s loop tick landing mid-assertion is a race (flake).
    live_settings.manager_tick_interval_s = 3600.0

    with TestClient(main_app.app) as client:
        from tests.mocks.mock_bridge import MockBridge
        mock = MockBridge(price=3637.0)
        main_app.app.state.bridge = mock
        mgr = main_app.app.state.manager
        mgr.bridge = mock

        # Confirm gate still enforced over HTTP.
        r = client.post("/api/arm", json={"direction": "SELL",
                                          "range_low": 3661,
                                          "range_high": 3667,
                                          "confirm": False}).json()
        assert r["ok"] is False

        # Arm: price 3637 is outside 3661-3667 -> WAITING_FOR_RANGE, and the
        # preview must say so instead of silently clamping the entry.
        r = client.post("/api/arm", json={"direction": "SELL",
                                          "range_low": 3661,
                                          "range_high": 3667,
                                          "confirm": True}).json()
        assert r["ok"] is True and r["status"] == "WAITING_FOR_RANGE"
        assert r["preview"]["in_range"] is False
        assert r["preview"]["projected_entry_only"] is True
        assert "OUTSIDE" in r["preview"]["entry_note"]
        assert r["preview"]["sl_mode"] == "basket"
        assert r["preview"]["sl_price"] is None       # rule 3: no per-leg SL
        assert "WAITING_FOR_RANGE" in r["message"]

        m = client.get("/api/manager").json()
        assert m["status"] == "WAITING_FOR_RANGE"
        assert "WAITING_FOR_RANGE" in m["manager"]["banner"]
        assert client.get("/api/positions").json()["paper_positions"] == 0

        # Price trades inside the range -> manager activates and fills L1.
        mock.set_price(3661.5)
        mgr.tick()
        m = client.get("/api/manager").json()
        assert m["status"] == "ACTIVE_GRID"
        assert m["manager"]["layers_filled"] == 1
        pos = client.get("/api/positions").json()
        assert pos["paper_positions"] == 1
        assert pos["positions"][0]["price_open"] == 3661.5
        assert pos["positions"][0]["sl"] is None

        # Pause -> PAUSED over HTTP; stop-all -> STOPPED.
        client.post("/control/pause-entries")
        assert client.get("/api/manager").json()["status"] == "PAUSED"
        client.post("/control/pause-entries")        # resume
        r = client.post("/control/stop-all", json={"confirm": True}).json()
        assert r["stopped"] is True
        assert client.get("/api/manager").json()["status"] == "STOPPED"
