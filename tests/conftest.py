import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pytest
from tests.mocks.mock_bridge import MockBridge

@pytest.fixture
def mock():
    return MockBridge()


@pytest.fixture(autouse=True)
def _clear_env_token():
    """Isolate tests from a real DASHBOARD_AUTH_TOKEN in env/.env.

    On the trader, settings loads /opt/gold-trader/.env at import — with a
    token set there, tokenless TestClient calls 401 and test_api failed
    (KeyError 'ok'). Clear the singleton token per-test and restore after;
    test_auth's own fixture sets its token inside the test, after this runs.
    """
    from src.engine.config import settings
    saved = settings.dashboard_auth_token
    settings.dashboard_auth_token = ""
    yield
    settings.dashboard_auth_token = saved
