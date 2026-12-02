"""
Live check that the demo data still looks like what NOMAD returns.

Every app's demo mode and offline tests run on apps/<App>/demo/api_responses.json, recorded
(or hand-made) at some point. When the schema moves on, those files keep passing while the
app breaks on real data. This test takes ONE real entry of each app's entry type and lists
the fields the demo entry has that the real entry no longer has.

Load on NOMAD: two small queries per app (one entry id, then that one archive), never a
batch-wide lookup.

Run it by hand (no schedule: CI has no long-lived token), e.g. before porting an app.

When it fails: regenerate the demo with scripts/generate_fixtures.py (or fix the hand-made
file), then rerun the app's offline tests.

Run with:
    NOMAD_URL=https://.../nomad-oasis/api/v1 NOMAD_TOKEN=... \
        pytest tests/live/test_demo_schema_drift.py -m live -v
"""

import json
import os
from pathlib import Path

import pytest

NOMAD_URL = os.environ.get("NOMAD_URL", "").rstrip("/")
NOMAD_TOKEN = os.environ.get("NOMAD_TOKEN", "")
REPO = Path(__file__).resolve().parents[2]

# App folder -> key in hysprint_utils.config.ENTRY_TYPES of the entries its demo holds.
DEMO_ENTRY_TYPES = {
    "AbsPL_Analysis": "abspl",
    "EQE_Analysis": "eqe",
    "JV-Analysis": "jv",
    "MPPT_Analysis": "mppt",
    "NMR_Analysis": "nmr",
    "TRPL_Analysis": "trpl",
    "XRD_peak_finder": "xrd",
}

pytestmark = pytest.mark.live


def key_paths(obj, prefix=""):
    """Dotted paths of every dict key in obj; a list contributes its first element as "[]"."""
    paths = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            paths.add(path)
            paths |= key_paths(value, path)
    elif isinstance(obj, list) and obj:
        paths |= key_paths(obj[0], f"{prefix}[]")
    return paths


def missing_paths(demo, live):
    """Paths in demo that live lacks. A list in live is matched against all its elements, so
    an optional key present in only some of them is not reported."""
    return sorted(key_paths(demo) - _all_key_paths(live))


def _all_key_paths(obj, prefix=""):
    paths = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            paths.add(path)
            paths |= _all_key_paths(value, path)
    elif isinstance(obj, list):
        for item in obj:
            paths |= _all_key_paths(item, f"{prefix}[]")
    return paths


def first_demo_entry(app):
    """The first recorded entry as (data, metadata); metadata may be None."""
    demo = json.loads((REPO / "apps" / app / "demo" / "api_responses.json").read_text("utf-8"))
    entries = next(iter(demo["measurements"].values()))
    entry = entries[0]
    data = entry[0] if entry else None
    metadata = entry[1] if len(entry) > 1 and isinstance(entry[1], dict) and entry[1] else None
    return data, metadata


def one_live_archive(entry_type):
    """data and metadata of one entry of entry_type, or None when the Oasis has none."""
    import requests

    headers = {"Authorization": f"Bearer {NOMAD_TOKEN}"}
    found = requests.post(
        f"{NOMAD_URL}/entries/query",
        headers=headers,
        json={
            "owner": "visible",
            "query": {"entry_type": entry_type},
            "pagination": {"page_size": 1},
            "required": {"include": ["entry_id"]},
        },
        timeout=30,
    )
    found.raise_for_status()
    hits = found.json()["data"]
    if not hits:
        return None
    archive = requests.post(
        f"{NOMAD_URL}/entries/archive/query",
        headers=headers,
        json={
            "owner": "visible",
            "query": {"entry_id": hits[0]["entry_id"]},
            "pagination": {"page_size": 1},
            "required": {"data": "*", "metadata": "*"},
        },
        timeout=60,
    )
    archive.raise_for_status()
    return archive.json()["data"][0]["archive"]


def test_key_paths_follow_dicts_and_first_list_element():
    assert key_paths({"a": {"b": 1}, "c": [{"d": 1}, {"e": 1}]}) == {"a", "a.b", "c", "c[].d"}


def test_missing_paths_accepts_a_key_any_list_element_has():
    demo = {"c": [{"e": 1}], "x": 1}
    live = {"c": [{"d": 1}, {"e": 2}]}
    assert missing_paths(demo, live) == ["x"]


@pytest.mark.parametrize("app", sorted(DEMO_ENTRY_TYPES))
def test_demo_entry_fields_still_exist_in_nomad(app):
    if not NOMAD_URL or not NOMAD_TOKEN:
        pytest.skip("NOMAD_URL and NOMAD_TOKEN env vars required for live tests")
    from hysprint_utils.config import ENTRY_TYPES

    data, metadata = first_demo_entry(app)
    if not isinstance(data, dict):
        pytest.skip(f"{app} demo entries are not archive-shaped ({type(data).__name__})")

    entry_type = ENTRY_TYPES[DEMO_ENTRY_TYPES[app]]
    archive = one_live_archive(entry_type)
    if archive is None:
        pytest.skip(f"no {entry_type} entry visible on this Oasis")

    drift = missing_paths(data, archive.get("data", {}))
    if metadata:
        drift += [f"metadata.{p}" for p in missing_paths(metadata, archive.get("metadata", {}))]
    assert not drift, (
        f"{app}: the demo has fields a real {entry_type} entry no longer has: {drift}. "
        f"Regenerate apps/{app}/demo with scripts/generate_fixtures.py or fix the file."
    )
