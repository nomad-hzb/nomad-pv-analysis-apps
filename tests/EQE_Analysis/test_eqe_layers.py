"""EQE widget-free layers: API load, names/selection, overview, and every plot_manager figure.

These modules are reused unchanged by a Dash port, so the tests pin values, traces and labels.
"""

import json

import dm_eqe
import numpy as np
import plot_manager as pm
import pytest
from data_manager import EQECurveData, EQEDataManager

WAVELENGTHS = [600.0, 700.0, 800.0]


def _curve(eqe, jsc=18.0, wavelengths=WAVELENGTHS):
    return {
        "photon_energy_array": [1239.84 / w for w in wavelengths],
        "wavelength_array": list(wavelengths),
        "eqe_array": [eqe] * len(wavelengths),
        "bandgap_eqe": 1.5,
        "integrated_jsc": jsc,
    }


def _raw(measurements):
    return {
        sid: [[{"name": sid, "description": "", "eqe_data": curves}]]
        for sid, curves in measurements.items()
    }


def _manager(tmp_path, measurements):
    fx = tmp_path / "m.json"
    fx.write_text(
        json.dumps(
            {"descriptions": {sid: "d" for sid in measurements}, "measurements": _raw(measurements)}
        )
    )
    dm = EQEDataManager()
    assert dm.load_offline(fx)
    return dm


def _by_name(sample, curve):
    return f"{sample}:{curve}"


# ---------------------------------------------------------------------------
# data_manager
# ---------------------------------------------------------------------------


def test_arrays_coerce_from_tuples():
    assert EQECurveData(eqe_array=(0.1, 0.2)).eqe_array == [0.1, 0.2]
    assert EQECurveData(eqe_array=None).eqe_array is None


def test_load_asks_for_descriptions_of_the_samples_with_data(monkeypatch):
    calls = {}
    monkeypatch.setattr(dm_eqe, "get_ids_in_batch", lambda url, token, batches: ["S1", "S2"])
    monkeypatch.setattr(dm_eqe, "get_all_eqe", lambda url, token, ids: _raw({"S1": [_curve(0.5)]}))

    def fake_descriptions(url, token, ids):
        calls["ids"] = ids
        return {"S1": "ref"}

    monkeypatch.setattr(dm_eqe, "get_sample_description", fake_descriptions)
    dm = EQEDataManager()
    assert dm.load("http://mock", "t", ["B1"]) is True
    assert calls["ids"] == ["S1"]
    assert list(dm.sample_ids) == ["S1"]
    assert dm.properties.loc["S1", "description"] == "ref"


def test_load_without_measurements_returns_false(monkeypatch):
    monkeypatch.setattr(dm_eqe, "get_ids_in_batch", lambda url, token, batches: ["S1"])
    monkeypatch.setattr(dm_eqe, "get_all_eqe", lambda url, token, ids: {})

    def no_call(*args):
        raise AssertionError("descriptions are not needed without data")

    monkeypatch.setattr(dm_eqe, "get_sample_description", no_call)
    dm = EQEDataManager()
    assert dm.load("http://mock", "t", ["B1"]) is False
    assert not dm.is_loaded


def test_only_invalid_curves_load_nothing(tmp_path):
    fx = tmp_path / "bad.json"
    fx.write_text(json.dumps({"descriptions": {}, "measurements": _raw({"S1": [{"x": 1}]})}))
    dm = EQEDataManager()
    assert dm.load_offline(fx) is False
    assert not dm.is_loaded


def test_names_and_selection_are_written_per_curve(tmp_path):
    dm = _manager(tmp_path, {"S1": [_curve(0.5), _curve(0.7)], "S2": [_curve(0.6)]})
    dm.apply_names_and_selection("S1", "Reference", [True, False], ["first", "second"])
    assert dm.properties.loc["S1", "name"] == "Reference"
    assert dm.params.loc["S1", "plot"].tolist() == [True, False]
    assert dm.params.loc["S1", "name"].tolist() == ["first", "second"]
    assert dm.params.loc["S2", "plot"].tolist() == [False]


def test_overview_table_statistics(tmp_path):
    dm = _manager(tmp_path, {"S1": [_curve(0.5, jsc=10.0), _curve(0.7, jsc=20.0)]})
    table = dm.get_overview_table()
    assert table.loc["S1", ("integrated_jsc", "min")] == 10.0
    assert table.loc["S1", ("integrated_jsc", "mean")] == 15.0
    assert table.loc["S1", ("integrated_jsc", "max")] == 20.0
    assert table.loc["S1", ("integrated_jsc", "mean std")] == pytest.approx(7.0710678)
    assert table.loc["All Data", ("integrated_jsc", "mean")] == 15.0


# ---------------------------------------------------------------------------
# plot_manager
# ---------------------------------------------------------------------------


def test_ungrouped_curves_show_the_selected_ones_with_display_names(tmp_path):
    dm = _manager(tmp_path, {"S1": [_curve(0.5), _curve(0.7)], "S2": [_curve(0.6)]})
    dm.apply_names_and_selection("S1", "Reference", [True, False], ["a", "b"])
    dm.apply_names_and_selection("S2", "  ", [True], ["c"])  # blank name -> sample id
    fig = pm.plot_eqe_curves(dm, "wavelength_array", "nm", 600, 400, False, True, _by_name)
    assert [t.name for t in fig.data] == ["Reference:a", "S2:c"]
    assert list(fig.data[0].x) == WAVELENGTHS
    assert list(fig.data[0].y) == [0.5, 0.5, 0.5]
    assert fig.layout.xaxis.title.text == "nm"
    assert fig.layout.width == 600


def _grouped(dm, use_std):
    dm.params["plot"] = True
    return pm.plot_eqe_curves(
        dm, "wavelength_array", "nm", 600, 400, True, use_std, lambda s, c: "group"
    )


def test_grouped_mean_and_std_band(tmp_path):
    dm = _manager(tmp_path, {"S1": [_curve(0.5)], "S2": [_curve(0.7)]})
    band, line = _grouped(dm, use_std=True).data
    assert line.name == band.name == "group"
    assert band.showlegend is False
    assert band.fill == "toself"
    assert band.fillcolor.startswith("rgba(") and band.fillcolor.endswith(",0.2)")
    assert np.allclose(np.asarray(line.y, dtype=float), 0.6)
    std = np.std([0.5, 0.7], ddof=1)
    assert np.nanmax(np.asarray(band.y, dtype=float)) == pytest.approx(0.6 + std)
    assert np.nanmin(np.asarray(band.y, dtype=float)) == pytest.approx(0.6 - std)


def test_grouped_median_and_quartile_band(tmp_path):
    dm = _manager(tmp_path, {"S1": [_curve(0.5)], "S2": [_curve(0.7)]})
    band, line = _grouped(dm, use_std=False).data
    assert np.allclose(np.asarray(line.y, dtype=float), 0.6)
    assert np.nanmax(np.asarray(band.y, dtype=float)) == pytest.approx(0.65)
    assert np.nanmin(np.asarray(band.y, dtype=float)) == pytest.approx(0.55)


def test_grouped_curves_with_one_point_draw_nothing(tmp_path):
    dm = _manager(tmp_path, {"S1": [_curve(0.5, wavelengths=[700.0])]})
    assert _grouped(dm, use_std=True).data == ()


def test_boxplot_has_one_value_per_selected_curve(tmp_path):
    dm = _manager(tmp_path, {"S1": [_curve(0.5, jsc=10.0), _curve(0.7, jsc=20.0)]})
    dm.apply_names_and_selection("S1", "Ref", [True, True], ["a", "b"])
    fig = pm.plot_boxplot(dm, "integrated_jsc", "Jsc", 500, 300, _by_name)
    assert list(fig.data[0].x) == ["Ref:a", "Ref:b"]
    assert list(fig.data[0].y) == [10.0, 20.0]
    assert fig.layout.yaxis.title.text == "Jsc"


def test_display_name_falls_back_to_the_sample_id(loaded_manager):
    assert pm._sample_display_name(loaded_manager, "not-loaded") == "not-loaded"
    loaded_manager.properties.loc["S001", "name"] = ""
    assert pm._sample_display_name(loaded_manager, "S001") == "S001"


@pytest.mark.xfail(
    strict=True,
    reason="Bug: a sample never named has name NaN, shown as 'nan' instead of its id. Not "
    "visible in the Voila GUI (curves are plotted only after naming); fix in the Dash port.",
)
def test_display_name_of_a_sample_never_named_is_its_id(loaded_manager):
    assert pm._sample_display_name(loaded_manager, "S001") == "S001"
