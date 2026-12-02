"""Shared fixtures -- never hits the real API."""

import importlib.util
import sys
from pathlib import Path

import pytest

_APP_DIR = Path(__file__).parent.parent.parent / "apps" / "AbsPL_Analysis"
_SHARED_DIR = _APP_DIR.parent.parent / "shared"

if str(_SHARED_DIR) not in sys.path:
    sys.path.insert(0, str(_SHARED_DIR))

sys.modules.pop("data_manager", None)
_spec = importlib.util.spec_from_file_location("dm_abspl", _APP_DIR / "data_manager.py")
_dm = importlib.util.module_from_spec(_spec)
sys.modules["dm_abspl"] = _dm
sys.modules["data_manager"] = _dm
_spec.loader.exec_module(_dm)

sys.modules.pop("plot_manager", None)
_pm_spec = importlib.util.spec_from_file_location("pm_abspl", _APP_DIR / "plot_manager.py")
_pm = importlib.util.module_from_spec(_pm_spec)
sys.modules["pm_abspl"] = _pm
sys.modules["plot_manager"] = _pm
_pm_spec.loader.exec_module(_pm)

from data_manager import AbsPlDataManager  # noqa: E402

FIXTURE_PATH = Path(__file__).parents[2] / "apps" / "AbsPL_Analysis" / "demo" / "api_responses.json"


@pytest.fixture
def loaded_manager():
    """AbsPlDataManager populated via load_offline() from the JSON fixture."""
    dm = AbsPlDataManager(url="http://mock", token="mock-token")
    dm.load_offline(FIXTURE_PATH)
    return dm
