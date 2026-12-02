"""AbsPL widget-free layers: data_manager filters/helpers/load and every plot_manager figure.

These are the modules a Dash port reuses as they are, so the tests pin values, traces and
messages, not just that the code runs.
"""

import dm_abspl
import numpy as np
import pandas as pd
import pytest
from data_manager import CATEGORY_COLUMNS, MEASUREMENT_TYPE, AbsPlDataManager, AbsPlRow
from plot_manager import AbsPlPlotManager

# ---------------------------------------------------------------------------
# AbsPlRow
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value, expected",
    [((1.0, 2.0), [1.0, 2.0]), (np.array([3.0, 4.0]), [3.0, 4.0]), (None, None), (5, None)],
)
def test_spectral_fields_coerce_to_lists(value, expected):
    row = AbsPlRow(sample_id="S", variation="v", name="n", wavelength=value)
    assert row.wavelength == expected


# ---------------------------------------------------------------------------
# Before anything is loaded
# ---------------------------------------------------------------------------


def test_unloaded_manager_is_empty_and_refuses_filters():
    dm = AbsPlDataManager(url="http://mock", token="t")
    assert dm.numeric_columns == []
    assert dm.filter_summary == ""
    assert dm.get_variations() == []
    assert dm.get_available_spectral_columns() == []
    assert dm.apply_filter("bandgap", 0, 1) == (False, "No data loaded.")
    dm.reset_filters()  # no error
    assert not dm.is_loaded


# ---------------------------------------------------------------------------
# Columns and helpers on the demo data (S001 'ref' bandgap 1.62, S002 'var1' bandgap 1.58)
# ---------------------------------------------------------------------------


def test_numeric_columns_are_the_scalar_results(loaded_manager):
    numeric = loaded_manager.numeric_columns
    for col in ["bandgap", "luminescence_quantum_yield", "i_voc", "derived_jsc"]:
        assert col in numeric
    assert "wavelength" not in numeric
    assert "sample_id" not in numeric
    assert loaded_manager.all_columns == numeric + CATEGORY_COLUMNS


def test_column_range_and_variations(loaded_manager):
    assert loaded_manager.get_column_range("bandgap") == (1.58, 1.62)
    assert loaded_manager.get_variations() == ["ref", "var1"]


def test_spectral_columns_need_some_data(loaded_manager):
    assert loaded_manager.get_available_spectral_columns() == [
        "luminescence_flux_density",
        "raw_spectrum_counts",
    ]
    loaded_manager.data["raw_spectrum_counts"] = None
    assert loaded_manager.get_available_spectral_columns() == ["luminescence_flux_density"]


def test_pivot_table_has_one_column_per_group(loaded_manager):
    pivot = loaded_manager.get_pivot_table("bandgap", "variation")
    assert sorted(pivot.columns) == ["ref", "var1"]
    assert pivot["ref"].dropna().tolist() == [1.62]


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------


def test_filter_unknown_column(loaded_manager):
    assert loaded_manager.apply_filter("nope", 0, 1) == (False, "Column 'nope' not found.")


def test_filter_min_above_max_is_refused_and_keeps_data(loaded_manager):
    ok, msg = loaded_manager.apply_filter("bandgap", 2, 1)
    assert not ok
    assert msg == "Min (2) cannot be greater than max (1)."
    assert len(loaded_manager.data) == 2


def test_filter_keeps_rows_in_range_and_reports(loaded_manager):
    ok, msg = loaded_manager.apply_filter("bandgap", 1.6, 1.7)
    assert ok
    assert loaded_manager.data["sample_id"].tolist() == ["S001"]
    assert msg == "Removed 1 rows. 1 rows remaining (50.0% of 2 original)"
    assert loaded_manager.filter_summary == "1 rows remaining (50.0% of 2 original)"


def test_filter_bounds_are_inclusive(loaded_manager):
    loaded_manager.apply_filter("bandgap", 1.58, 1.58)
    assert loaded_manager.data["sample_id"].tolist() == ["S002"]


def test_filters_stack_and_reset_restores_everything(loaded_manager):
    loaded_manager.apply_filter("bandgap", 1.6, 1.7)
    loaded_manager.apply_filter("bandgap", 0, 1)
    assert len(loaded_manager.data) == 0
    loaded_manager.reset_filters()
    assert len(loaded_manager.data) == 2
    assert loaded_manager.filter_summary == "2 rows remaining (100.0% of 2 original)"


# ---------------------------------------------------------------------------
# load() from the API (mocked)
# ---------------------------------------------------------------------------


def _mock_api(monkeypatch, raw):
    calls = {}

    def fake_ids(url, token, batch_ids):
        calls["batches"] = batch_ids
        return ["S1"]

    def fake_all(url, token, sample_ids, eqe_type):
        calls["type"] = eqe_type
        return raw

    monkeypatch.setattr(dm_abspl, "get_ids_in_batch", fake_ids)
    monkeypatch.setattr(dm_abspl, "get_sample_description", lambda url, token, ids: {"S1": "v"})
    monkeypatch.setattr(dm_abspl, "_get_all_abspl", fake_all)
    return calls


def test_load_builds_rows_from_the_abspl_entries(monkeypatch):
    raw = {"S1": [[{"name": "m1", "results": [{"bandgap": 1.6}, {"bandgap": 1.7}]}]]}
    calls = _mock_api(monkeypatch, raw)
    dm = AbsPlDataManager(url="http://mock", token="t")
    assert dm.load(("B1",)) is True
    assert calls == {"batches": ["B1"], "type": MEASUREMENT_TYPE}
    assert dm.data["bandgap"].tolist() == [1.6, 1.7]
    assert dm.data["variation"].tolist() == ["v", "v"]
    assert dm.data["name"].tolist() == ["m1", "m1"]


def test_load_without_measurements_returns_false(monkeypatch):
    _mock_api(monkeypatch, {})
    dm = AbsPlDataManager(url="http://mock", token="t")
    assert dm.load(["B1"]) is False
    assert not dm.is_loaded


# ---------------------------------------------------------------------------
# plot_manager
# ---------------------------------------------------------------------------


@pytest.fixture
def spectra():
    return pd.DataFrame(
        {
            "variation": ["ref", "ref", "var1", "other"],
            "name": ["a", "", "c", "d"],
            "wavelength": [[500, 600]] * 4,
            "luminescence_flux_density": [[1.0, 4.0], [2.0, 2.0], None, [9.0, 9.0]],
        }
    )


def test_spectral_draws_one_line_per_measurement_of_the_selected_variations(spectra):
    fig = AbsPlPlotManager.spectral(spectra, ["ref", "var1"], "luminescence_flux_density")
    # var1's only row has no spectrum and 'other' is not selected
    assert [t.name for t in fig.data] == ["ref - a", "ref 1"]
    assert fig.data[0].line.color == fig.data[1].line.color
    assert list(fig.data[0].y) == [1.0, 4.0]
    assert fig.layout.yaxis.title.text == "Luminescence Flux Density"
    assert fig.layout.yaxis.type == "linear"


def test_spectral_normalize_and_log_scale(spectra):
    fig = AbsPlPlotManager.spectral(
        spectra, ["ref"], "luminescence_flux_density", scale="log", normalize=True
    )
    assert list(fig.data[0].y) == [0.25, 1.0]
    assert list(fig.data[1].y) == [1.0, 1.0]
    assert fig.layout.yaxis.title.text == "Normalized Luminescence"
    assert fig.layout.yaxis.type == "log"


def test_spectral_variations_get_different_colors(spectra):
    spectra.at[2, "luminescence_flux_density"] = [1.0, 1.0]
    fig = AbsPlPlotManager.spectral(spectra, ["ref", "var1"], "luminescence_flux_density")
    assert fig.data[0].line.color != fig.data[2].line.color


def test_scatter_and_box_figures(loaded_manager):
    data = loaded_manager.data
    fig = AbsPlPlotManager.scatter(data, "bandgap", "i_voc", color_col="variation")
    assert fig.layout.title.text == "Scatter Plot: i_voc vs bandgap"
    assert sorted(t.name for t in fig.data) == ["ref", "var1"]

    assert AbsPlPlotManager.box(data, "bandgap").layout.title.text == "Box Plot of bandgap"
    by = AbsPlPlotManager.box(data, "bandgap", x_col="variation")
    assert by.layout.title.text == "Box Plot of bandgap by variation"


@pytest.mark.parametrize(
    "groupby, title",
    [
        (None, "Distribution of bandgap"),
        ("None", "Distribution of bandgap"),
        ("variation", "Comparison of bandgap by variation"),
    ],
)
def test_statistics_box_titles(loaded_manager, groupby, title):
    fig = AbsPlPlotManager.statistics_box(loaded_manager.data, "bandgap", groupby)
    assert fig.layout.title.text == title
