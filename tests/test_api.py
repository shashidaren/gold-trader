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
