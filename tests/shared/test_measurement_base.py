"""The shared measurement base (#299): loading, the array validator and the row table."""

import json

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from hysprint_utils import measurement
from hysprint_utils.measurement import NOT_LOADED, MeasurementDataManager, RowTableMixin
from hysprint_utils.schemas import FloatList, SampleMeta, coerce_to_list

# ---------------------------------------------------------------------------
# coerce_to_list / FloatList
# ---------------------------------------------------------------------------


class Row(SampleMeta):
    spectrum: FloatList = None
    value: float | None = None


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (None, None),
        ([1.0, 2.0], [1.0, 2.0]),
        ((1, 2), [1, 2]),
        (np.array([1.5, 2.5]), [1.5, 2.5]),
        (range(3), [0, 1, 2]),
    ],
)
def test_coerce_to_list_accepts_none_and_iterables(given, expected):
    assert coerce_to_list(given) == expected


def test_coerce_to_list_returns_the_same_list():
    values = [1.0]
    assert coerce_to_list(values) is values


@pytest.mark.parametrize("bad", [5, 3.2, "1,2,3", b"12", {"a": 1}])
def test_coerce_to_list_refuses_what_is_no_array(bad):
    with pytest.raises(ValueError, match="expected a list of numbers"):
        coerce_to_list(bad)


@pytest.mark.parametrize("bad", [5, "abc", {"x": [1.0]}])
def test_a_malformed_spectrum_is_a_validation_error_so_the_row_is_skipped(bad):
    """Decision 1 of #299: the row is skipped. The old per-app validators let a TypeError
    through, which is no ValidationError: one bad entry stopped the whole load."""
    with pytest.raises(ValidationError):
        Row(sample_id="S1", spectrum=bad)


def test_float_list_converts_numpy_and_keeps_none():
    assert Row(sample_id="S1", spectrum=np.arange(3)).spectrum == [0.0, 1.0, 2.0]
    assert Row(sample_id="S1").spectrum is None


# ---------------------------------------------------------------------------
# MeasurementDataManager
# ---------------------------------------------------------------------------


class Manager(RowTableMixin, MeasurementDataManager):
    MEASUREMENT_TYPE = "HySprint_Test"

    def _build_from_raw(self, raw, descriptions):
        rows = []
        for sample_id, entries in raw.items():
            for entry in entries:
                try:
                    rows.append(
                        Row(
                            sample_id=sample_id,
                            variation=descriptions.get(sample_id, ""),
                            name=entry[0].get("name", ""),
                            spectrum=entry[0].get("spectrum"),
                            value=entry[0].get("value"),
                        ).model_dump()
                    )
                except ValidationError:
                    continue
        return self.set_rows(rows)


RAW = {
    "S1": [[{"name": "a", "spectrum": [1.0, 2.0], "value": 1.0}, {}]],
    "S2": [
        [{"name": "b", "spectrum": [3.0], "value": 5.0}, {}],
        [{"name": "c", "spectrum": 7, "value": 9.0}, {}],  # malformed: skipped
    ],
}
DESCRIPTIONS = {"S1": "control", "S2": "additive"}


@pytest.fixture
def api(monkeypatch):
    """The three API helpers, recorded instead of called."""
    calls = []

    def ids(url, token, batch_ids):
        calls.append(("ids", url, token, list(batch_ids)))
        return ["S1", "S2", "S3"] if batch_ids else []

    def all_of_type(url, token, sample_ids, eqe_type):
        calls.append(("data", list(sample_ids), eqe_type))
        return RAW

    def desc(url, token, sample_ids):
        calls.append(("desc", list(sample_ids)))
        return DESCRIPTIONS

    monkeypatch.setattr(measurement, "get_ids_in_batch", ids)
    monkeypatch.setattr(measurement, "get_all_of_type", all_of_type)
    monkeypatch.setattr(measurement, "get_sample_description", desc)
    return calls


def test_load_fetches_the_type_and_descriptions_of_samples_with_data(api):
    manager = Manager("https://oasis", "tok")
    assert manager.load(("B1",))
    assert api == [
        ("ids", "https://oasis", "tok", ["B1"]),
        ("data", ["S1", "S2", "S3"], "HySprint_Test"),
        ("desc", ["S1", "S2"]),  # S3 has no data: no description asked
    ]
    assert manager.data["name"].tolist() == ["a", "b"]  # c skipped
    assert manager.data["variation"].tolist() == ["control", "additive"]


def test_no_samples_means_no_further_calls(api):
    assert Manager("u", "t").load([]) is False
    assert [c[0] for c in api] == ["ids"]


def test_no_data_of_the_type_asks_no_descriptions(api, monkeypatch):
    monkeypatch.setattr(measurement, "get_all_of_type", lambda *a, **k: {})
    manager = Manager("u", "t")
    assert manager.load(["B1"]) is False
    assert not manager.is_loaded
    assert [c[0] for c in api] == ["ids"]


def test_api_errors_reach_the_caller(monkeypatch):
    def boom(*args, **kwargs):
        raise ConnectionError("oasis down")

    monkeypatch.setattr(measurement, "get_ids_in_batch", boom)
    with pytest.raises(ConnectionError):
        Manager("u", "t").load(["B1"])


def test_a_subclass_without_a_type_is_refused():
    class NoType(Manager):
        MEASUREMENT_TYPE = ""

    with pytest.raises(TypeError, match="NoType sets no MEASUREMENT_TYPE"):
        NoType("u", "t").load(["B1"])


def test_load_offline_reads_the_demo_format(tmp_path):
    path = tmp_path / "api_responses.json"
    path.write_text(json.dumps({"measurements": RAW, "descriptions": DESCRIPTIONS}), "utf-8")
    manager = Manager("u", "t")
    assert manager.load_offline(path)
    assert len(manager.data) == 2


def test_the_base_leaves_building_and_loaded_state_to_the_app():
    base = MeasurementDataManager("u", "t")
    assert (base.url, base.token) == ("u", "t")
    with pytest.raises(NotImplementedError):
        base._build_from_raw({}, {})
    with pytest.raises(NotImplementedError):
        _ = base.is_loaded


# ---------------------------------------------------------------------------
# RowTableMixin
# ---------------------------------------------------------------------------


@pytest.fixture
def table():
    manager = Manager("u", "t")
    assert manager.set_rows(
        [
            {"sample_id": "S1", "variation": "a", "value": 1.0, "spectrum": [1.0]},
            {"sample_id": "S2", "variation": "a", "value": 2.0, "spectrum": [2.0]},
            {"sample_id": "S3", "variation": "b", "value": 3.0, "spectrum": [3.0]},
            {"sample_id": "S4", "variation": "b", "value": 4.0, "spectrum": [4.0]},
        ]
    )
    return manager


def test_nothing_loaded():
    manager = Manager("u", "t")
    assert not manager.is_loaded
    assert manager.numeric_columns == []
    assert manager.filter_summary == NOT_LOADED == "No data loaded."
    assert manager.apply_filter("value", 0, 1) == (False, NOT_LOADED)
    assert manager.to_csv_string() == ""
    manager.reset_filters()  # no error
    assert manager.filter_log == []


def test_no_rows_is_not_loaded():
    manager = Manager("u", "t")
    assert manager.set_rows([]) is False
    assert manager.data is None


def test_numeric_columns_and_range(table):
    assert table.numeric_columns == ["value"]
    assert table.get_column_range("value") == (1.0, 4.0)


def test_filter_is_inclusive_keeps_the_index_and_logs(table):
    ok, message = table.apply_filter("value", 2.0, 3.0)
    assert ok
    assert table.data.index.tolist() == [1, 2]
    assert message == "Removed 2 rows. Showing 2 of 4 measurements."
    assert table.filter_log == ["value in [2, 3]"]
    table.apply_filter("value", 3.0, 9.0)
    assert table.data["sample_id"].tolist() == ["S3"]
    assert table.filter_log == ["value in [2, 3]", "value in [3, 9]"]
    assert len(table.original_data) == 4


def test_filter_refusals_change_nothing(table):
    assert table.apply_filter("nope", 0, 1) == (False, "Column 'nope' not found.")
    assert table.apply_filter("value", 3, 2) == (
        False,
        "Min (3) cannot be greater than max (2).",
    )
    assert len(table.data) == 4 and table.filter_log == []


def test_a_filter_that_removes_everything_still_has_a_summary(table):
    ok, message = table.apply_filter("value", 10, 20)
    assert ok and not table.is_loaded
    assert message == "Removed 4 rows. Showing 0 of 4 measurements."
    assert table.to_csv_string().splitlines()[0] == ",sample_id,variation,value"


def test_reset_restores_rows_and_clears_the_log(table):
    table.apply_filter("value", 2, 2)
    table.reset_filters()
    assert len(table.data) == 4 and table.filter_log == []
    table.data.loc[0, "value"] = 99.0  # the copy is independent of the original
    assert table.original_data.loc[0, "value"] == 1.0


def test_csv_leaves_out_arrays_unless_asked_and_neutralises_formulas(table):
    table.data.loc[0, "variation"] = "=HYPERLINK(1)"
    csv = table.to_csv_string()
    assert "spectrum" not in csv.splitlines()[0]
    assert "'=HYPERLINK(1)" in csv
    assert "spectrum" in table.to_csv_string(include_arrays=True).splitlines()[0]


def test_pivot_has_one_column_per_group(table):
    pivot = table.get_pivot_table("value", "variation")
    assert isinstance(pivot, pd.DataFrame)
    assert pivot["a"].tolist() == [1.0, 2.0]
    assert pivot["b"].tolist() == [3.0, 4.0]
