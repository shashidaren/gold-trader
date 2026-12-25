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
    """Isolate tests from real dashboard credentials in env/.env.

    On the trader, settings loads /opt/gold-trader/.env at import — with a
    token or password set there, credential-less TestClient calls 401 and
    test_api failed (KeyError 'ok'). Clear the singleton credentials and any
    in-memory sessions per-test and restore after; test_auth's and
    test_password_auth's own fixtures set theirs inside the test, which runs
    after this autouse fixture.
    """
    from app import auth
    from src.engine.config import settings
    saved_token = settings.dashboard_auth_token
    saved_password = settings.dashboard_password
    settings.dashboard_auth_token = ""
    settings.dashboard_password = ""
    auth.reset()
    yield
    settings.dashboard_auth_token = saved_token
    settings.dashboard_password = saved_password
    auth.reset()
