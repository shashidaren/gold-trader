import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pytest
from tests.mocks.mock_bridge import MockBridge

@pytest.fixture
def mock():
    return MockBridge()
