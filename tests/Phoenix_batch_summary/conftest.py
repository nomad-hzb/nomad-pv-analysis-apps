"""Phoenix Batch Summary tests: the app's modules loaded from their files, never the network."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP_DIR = ROOT / "apps" / "Phoenix_batch_summary"
DEMO_FILE = APP_DIR / "demo" / "demo_data.json"

if str(ROOT / "shared") not in sys.path:
    sys.path.insert(0, str(ROOT / "shared"))


def _load(module: str, unique: str):
    """Load apps/Phoenix_batch_summary/<module>.py as `unique` and under its bare name, which
    the app's own modules and these tests import (tests/conftest.py keeps the bare names per
    app)."""
    sys.modules.pop(module, None)
    spec = importlib.util.spec_from_file_location(unique, APP_DIR / f"{module}.py")
    loaded = importlib.util.module_from_spec(spec)
    sys.modules[unique] = loaded
    sys.modules[module] = loaded
    spec.loader.exec_module(loaded)
    return loaded


_load("data_manager", "dm_phoenix_batch_summary")
_load("plot_manager", "pm_phoenix_batch_summary")


GOLDEN_FILE = Path(__file__).parent / "golden" / "prototype_results.json"


@pytest.fixture
def demo_manager():
    from data_manager import PhoenixDataManager

    dm = PhoenixDataManager()
    assert dm.load_offline(DEMO_FILE)
    return dm


@pytest.fixture(scope="session")
def demo_data():
    import json

    with open(DEMO_FILE, encoding="utf-8") as f:
        return json.load(f)
