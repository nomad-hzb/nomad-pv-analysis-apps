"""JV-Analysis end to end without widgets: batch load (API mocked) -> conditions -> filters ->
every plot the GUI can ask for.

This is the path a Dash port reuses unchanged (data_manager + plot_manager and its mixins), so
the safety net is: every plot code builds at least one figure with data and no error is logged,
and the loaded and filtered numbers are the expected ones.
"""

import logging

import dm_jv
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import pytest
from data_manager import DataManager
from plot_manager import plot_list_from_voila, plotting_string_action

# Two batches, two samples each; sample n of a batch gets condition "ctrl" (odd) or "additive".
BATCHES = {"B1": ["S1", "S2"], "B2": ["S3", "S4"]}
CONDITION = {"S1": "ctrl", "S2": "additive", "S3": "ctrl", "S4": "additive"}
VOLTAGES = list(np.linspace(0.0, 1.1, 12))


def _curve(cell, direction, k, pce=None, ff=None):
    """Curve number k: every parameter differs from curve to curve (a constant column breaks
    the histogram density estimate, see test_histogram_of_a_constant_column...)."""
    voc = 1.0 + 0.004 * k
    jsc = 19.0 + 0.1 * k
    return {
        "cell_name": f"{cell}{'Rev' if direction == 'Reverse' else 'For'}",
        "open_circuit_voltage": voc,
        "short_circuit_current_density": jsc,
        "fill_factor": ff if ff is not None else 0.70 + 0.003 * k,
        "efficiency": pce if pce is not None else 10.0 + 0.5 * k,
        "potential_at_maximum_power_point": 0.85 + 0.002 * k,
        "current_density_at_maximun_power_point": 17.0 + 0.1 * k,
        "series_resistance": 3.0 + 0.1 * k,
        "shunt_resistance": 1000.0 + 25.0 * k,
        "voltage": VOLTAGES,
        "current_density": [-jsc * (1 - (v / voc) ** 3) for v in VOLTAGES],
    }


def _raw_jv():
    """{sample_id: [(data, metadata)]}: 3 cells x 2 directions per sample, statuses L1/L2,
    one cell above the default PCE limit (40) and one below the FF limit (24)."""
    raw = {}
    k = 0
    for batch, samples in BATCHES.items():
        for n, sid in enumerate(samples, start=1):
            status = "L1" if n == 1 else "L2"
            curves = []
            for cell in ("C1", "C2", "C3"):
                for direction in ("Reverse", "Forward"):
                    k += 1
                    curves.append(_curve(cell, direction, k))
            if sid == "S2":
                curves.append(_curve("C4", "Reverse", 30, pce=45.0))  # filtered: PCE >= 40
            if sid == "S3":
                curves.append(_curve("C4", "Reverse", 31, ff=0.2))  # filtered: FF <= 24
            data = {"data_file": f"HZB_{batch}_{n}_C-{n}_{status}_jv.txt", "jv_curve": curves}
            raw[sid] = [(data, {"upload_id": f"upload-{batch}"})]
    return raw


@pytest.fixture
def api(monkeypatch):
    raw = _raw_jv()

    def ids_in_batch(url, token, batch_ids):
        return [sid for b in batch_ids for sid in BATCHES.get(b, [])]

    monkeypatch.setattr(dm_jv, "get_ids_in_batch", ids_in_batch)
    monkeypatch.setattr(
        dm_jv, "get_sample_description", lambda url, token, ids: {s: CONDITION[s] for s in ids}
    )
    monkeypatch.setattr(dm_jv, "get_all_JV", lambda url, token, ids: {s: raw[s] for s in ids})
    return raw


@pytest.fixture
def loaded(api, mock_auth_manager):
    dm = DataManager(mock_auth_manager)
    assert dm.load_batch_data(["B1", "B2"])
    return dm


@pytest.fixture
def analysed(loaded):
    mapping = {ident: ident.split("&")[1] for ident in loaded.data["jvc"]["identifier"].unique()}
    assert loaded.apply_conditions(mapping)
    filtered, omitted, _ = loaded.apply_filters(None, verbose=False)
    return loaded, filtered, omitted


# ---------------------------------------------------------------------------
# Loading and filtering
# ---------------------------------------------------------------------------


def test_batch_load_builds_one_row_per_curve_with_its_batch_and_status(loaded):
    jvc = loaded.data["jvc"]
    assert len(jvc) == 4 * 6 + 2
    assert jvc.groupby("batch")["sample_id"].unique().map(sorted).to_dict() == {
        "B1": ["S1", "S2"],
        "B2": ["S3", "S4"],
    }
    assert set(jvc.loc[jvc["sample_id"] == "S1", "status"]) == {"L1"}
    assert set(jvc.loc[jvc["sample_id"] == "S2", "status"]) == {"L2"}
    assert set(jvc["direction"]) == {"Forward", "Reverse"}
    # NOMAD stores Jsc positive and FF as a fraction; the table holds -Jsc and FF in %
    assert (jvc["Jsc(mA/cm2)"] < -19).all()
    first = jvc[(jvc["sample_id"] == "S1") & (jvc["cell"] == "C1")]
    assert first.set_index("direction")["Jsc(mA/cm2)"].round(6).to_dict() == {
        "Reverse": -19.1,
        "Forward": -19.2,
    }
    assert first["FF(%)"].round(6).tolist() == [70.3, 70.6]
    assert len(loaded.data["curves"]) == 2 * len(jvc)
    assert loaded.data["jvc"]["identifier"].str.endswith(("&ctrl", "&additive")).all()


def test_default_filters_remove_the_two_bad_cells(analysed):
    dm, filtered, omitted = analysed
    assert len(filtered) == 24
    assert sorted(omitted["sample_id"]) == ["S2", "S3"]
    assert set(dm.data["jvc"]["condition"]) == {"ctrl", "additive"}
    # one curve pair (voltage + current) per kept row
    assert len(dm.data["filtered_curves"]) == 2 * len(filtered)


def test_summary_statistics_name_the_best_sample(analysed):
    dm, filtered, _ = analysed
    summary = dm.generate_summary_statistics(filtered)
    best = filtered.loc[filtered["PCE(%)"].idxmax()]
    assert f"**{best['PCE(%)']:.2f}%**" in summary
    assert f"**Total measurements**: {len(filtered)}" in summary
    assert "Performance by Scan Direction" in summary
    assert dm.generate_summary_statistics(pd.DataFrame()) == "No data available for summary."


def test_load_needs_authentication_and_batches(api, mock_auth_manager):
    mock_auth_manager.is_authenticated.return_value = False
    assert DataManager(mock_auth_manager).load_batch_data(["B1"]) is False
    mock_auth_manager.is_authenticated.return_value = True
    assert DataManager(mock_auth_manager).load_batch_data([]) is False


def test_load_without_any_jv_data_returns_false(api, monkeypatch, mock_auth_manager):
    monkeypatch.setattr(dm_jv, "get_all_JV", lambda url, token, ids: {})
    dm = DataManager(mock_auth_manager)
    assert dm.load_batch_data(["B1"]) is False
    assert dm.data["jvc"].empty


def test_a_failing_batch_is_skipped_and_the_rest_loads(api, monkeypatch, mock_auth_manager):
    real = dm_jv.get_ids_in_batch

    def flaky(url, token, batch_ids):
        if batch_ids == ["B2"]:
            raise ConnectionError("timeout")
        return real(url, token, batch_ids)

    monkeypatch.setattr(dm_jv, "get_ids_in_batch", flaky)
    dm = DataManager(mock_auth_manager)
    # the per-batch lookup of B2 fails; the samples of B1 still load
    assert (
        dm._process_jv_data_for_analysis(["S1", "S2"], batch_ids=["B1", "B2"])[0][
            "sample_id"
        ].nunique()
        == 2
    )


# ---------------------------------------------------------------------------
# Every plot the GUI offers
# ---------------------------------------------------------------------------

PARAMS = ["Voc", "Jsc", "FF", "PCE", "Voc x FF", "R_ser", "R_shu", "V_mpp", "J_mpp", "P_mpp"]
GROUPS = [
    "by Batch",
    "by Variable",
    "by Sample",
    "by Cell",
    "by Scan Direction",
    "by Status",
    "by Status and Variable",
    "by Direction and Variable",
    "by Cell and Variable",
    "by Direction, Status and Variable",
]
CURVES = [
    "All cells",
    "Only working cells",
    "Rejected cells",
    "Best device overall",
    "Best device by batch (together)",
    "Best device by batch (separate)",
    "Best device by variable (together)",
    "Best device by variable (separate)",
    "Separated by cell (all)",
    "Separated by cell (working only)",
    "Separated by substrate (all)",
    "Separated by substrate (working only)",
]

SELECTIONS = (
    [("Boxplot", "PCE", group) for group in GROUPS]
    + [("Boxplot", param, "by Sample") for param in PARAMS if param != "PCE"]
    + [("Boxplot", "PCE", "by Sample", True), ("Boxplot", "Voc", "by Variable", True)]
    + [("Boxplot", "The big 4: Voc, Jsc, FF, PCE", g) for g in ("by Sample", "by Variable")]
    + [("Boxplot", "The big 4: Voc, Jsc, FF, PCE", "by Batch", True)]
    + [("Boxplot (omitted)", "PCE", group) for group in GROUPS]
    + [("Histogram", param, "") for param in PARAMS if param != "Voc x FF"]
    + [("JV Curve", option, "Show JV summary") for option in CURVES]
    + [("JV Curve", "Best device overall", "Hide JV summary")]
    + [
        ("Correlation Matrix", kind, which)
        for kind in ("Heatmap", "Scatter")
        for which in ("Filtered data", "All data")
    ]
)


def _render(dm, filtered, selections, tmp_path, flip_current=False):
    filtered_curves = dm.data["filtered_curves"]
    return plotting_string_action(
        selections,
        (filtered, dm.data["jvc"], dm.data["curves"]),
        (
            dm.data["junk"],
            dm.get_filter_parameters(),
            True,
            str(tmp_path),
            filtered_curves["sample"].unique().tolist(),
        ),
        is_voila=True,
        flip_current=flip_current,
    )


def test_every_selection_maps_to_a_plot_code():
    codes = plot_list_from_voila(SELECTIONS)
    assert len(codes) == len(SELECTIONS)
    assert len(set(codes)) == len(codes)


@pytest.mark.parametrize("selection", SELECTIONS, ids=lambda s: " | ".join(map(str, s)))
def test_every_plot_builds_figures_with_data(analysed, tmp_path, caplog, selection):
    dm, filtered, _ = analysed
    with caplog.at_level(logging.ERROR):
        figs, names = _render(dm, filtered, [selection], tmp_path)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], caplog.text
    assert figs, f"no figure for {selection}"
    assert len(figs) == len(names)
    for fig, name in zip(figs, names):
        assert isinstance(fig, go.Figure)
        assert len(fig.data) > 0, name
        assert isinstance(name, str) and name


def test_best_device_plot_shows_the_best_kept_cell(analysed, tmp_path):
    dm, filtered, _ = analysed
    (fig,), _ = _render(
        dm, filtered, [("JV Curve", "Best device overall", "Hide JV summary")], tmp_path
    )
    best = filtered.loc[filtered["PCE(%)"].idxmax()]
    # the best cell's own curve is drawn: its current starts at that row's -Jsc
    starts = [float(np.asarray(t.y, dtype=float)[0]) for t in fig.data if t.y is not None]
    assert any(start == pytest.approx(best["Jsc(mA/cm2)"]) for start in starts)


@pytest.mark.xfail(
    strict=True,
    reason="Bug: Histogram of 'Voc x FF' is offered in the GUI but create_histogram has no "
    "'vocxff' entry (KeyError, no figure).",
)
def test_histogram_of_voc_x_ff(analysed, tmp_path):
    dm, filtered, _ = analysed
    figs, _ = _render(dm, filtered, [("Histogram", "Voc x FF", "")], tmp_path)
    assert figs


@pytest.mark.xfail(
    strict=True,
    reason="Limitation: the histogram's density estimate (gaussian_kde) fails when every "
    "value of the column is the same (e.g. one R_series for all cells); no figure is made.",
)
def test_histogram_of_a_constant_column_still_draws(analysed, tmp_path):
    dm, filtered, _ = analysed
    filtered = filtered.assign(**{"R_series(Ohmcm2)": 4.0})
    figs, _ = _render(dm, filtered, [("Histogram", "R_ser", "")], tmp_path)
    assert figs


def test_flip_current_mirrors_the_curves(analysed, tmp_path):
    dm, filtered, _ = analysed
    sel = [("JV Curve", "All cells", "Show JV summary")]
    (normal,), _ = _render(dm, filtered, sel, tmp_path)
    (flipped,), _ = _render(dm, filtered, sel, tmp_path, flip_current=True)
    y_normal = np.concatenate(
        [np.asarray(t.y, dtype=float) for t in normal.data if t.y is not None]
    )
    y_flip = np.concatenate([np.asarray(t.y, dtype=float) for t in flipped.data if t.y is not None])
    assert np.nanmin(y_normal) < 0 < np.nanmax(y_flip)
    assert np.nanmax(y_flip) == pytest.approx(-np.nanmin(y_normal))


def test_conditions_plots_are_skipped_without_conditions(analysed, tmp_path):
    dm, filtered, _ = analysed
    figs, _ = plotting_string_action(
        [("Boxplot", "PCE", "by Variable")],
        (filtered, dm.data["jvc"], dm.data["curves"]),
        (dm.data["junk"], dm.get_filter_parameters(), False, str(tmp_path), []),
        is_voila=True,
    )
    assert figs == []
