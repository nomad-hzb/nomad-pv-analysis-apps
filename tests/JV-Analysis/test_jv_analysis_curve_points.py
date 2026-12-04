"""Curve points, scan direction and repeated measurements in the JV curve plots (audit M1-M3,
M5)."""

import pandas as pd
import pytest
from plot_manager import PlotManager

META = ["index", "sample", "batch", "condition", "variable", "cell", "direction", "ilum"]


def _curve_rows(sample, cell, direction, status, volts, amps, sample_id="7"):
    rows = []
    for variable, values in (("Voltage (V)", volts), ("Current Density(mA/cm2)", amps)):
        row = dict(
            zip(META, ["i", sample, "B", "w", variable, cell, direction, "Light"], strict=True)
        )
        # sample_id and status after the metadata, as data_manager builds the table; both
        # parse as numbers here, which used to become a fake first point
        row.update({"sample_id": sample_id, "status": status})
        row.update(dict(enumerate(values)))
        rows.append(row)
    return rows


def _jvc(sample, cell, pce):
    return pd.DataFrame(
        {"sample": [sample], "cell": [cell], "direction": ["Reverse"], "PCE(%)": [pce]}
    )


@pytest.fixture
def pm():
    return PlotManager()


def test_curve_points_are_only_the_numbered_columns():
    from jv_curve_plots import scans_of

    curves = pd.DataFrame(
        _curve_rows("S1", "A", "Reverse", "3", [0.0, 0.5, None], [-20, -18, None])
    )
    assert scans_of(curves) == [("Reverse", "3", [0.0, 0.5], [-20.0, -18.0])]


def test_repeats_with_the_same_status_keep_their_own_voltage_and_current(pm):
    # paired by direction and status, two repeats used to give four curves, two of them mixed
    first = _curve_rows("S1", "A", "Reverse", "1", [0.0, 1.0], [-20.0, 0.0])
    second = _curve_rows("S1", "A", "Reverse", "1", [0.0, 1.1], [-15.0, 0.0])
    curves = pd.DataFrame(first + second)
    for table in (curves, curves.assign(measurement=[4, 4, 9, 9])):
        for plot in (pm.create_jv_separated_by_cell_plot, pm.create_jv_separated_by_substrate_plot):
            (fig,), _ = plot(_jvc("S1", "A", 20.0), table)
            drawn = [(list(t.x), list(t.y)) for t in fig.data]
            assert drawn == [([0.0, 1.0], [-20.0, 0.0]), ([0.0, 1.1], [-15.0, 0.0])]


def test_best_device_traces_are_styled_by_direction(pm):
    curves = pd.DataFrame(
        _curve_rows("S1", "A", "Reverse", "3", [0.0, 1.0], [-20.0, 0.0])
        + _curve_rows("S1", "A", "Forward", "3", [0.0, 1.0], [-19.0, 0.0])
    )
    fig, _ = pm.create_jv_best_device_plot(_jvc("S1", "A", 20.0), curves, show_summary=False)
    styles = {t.name: t.line.dash for t in fig.data if isinstance(t.name, str) and "#" in t.name}
    assert styles == {"Forward #1": "dash", "Reverse #1": "solid"}  # was "['Forward'] #1"


def test_all_cells_plot_keeps_repeated_measurements_of_a_device(pm):
    curves = pd.DataFrame(
        _curve_rows("S1", "A", "Reverse", "1", [0.0, 1.0], [-20.0, 0.0])
        + _curve_rows("S1", "A", "Reverse", "2", [0.0, 1.0], [-15.0, 0.0])
    )
    fig, _ = pm.create_jv_all_cells_plot(_jvc("S1", "A", 20.0), curves)
    names = sorted(t.name for t in fig.data if t.name)
    assert names == ["S1_A Reverse 1", "S1_A Reverse 2"]  # the first used to be overwritten
    assert "showing first" not in fig.layout.title.text


def test_boxplot_leaves_the_callers_frame_alone(pm):
    data = pd.DataFrame(
        {
            "sample": ["1", "2"],
            "cell": ["A", "B"],
            "batch": ["B", "B"],
            "condition": ["c1", "c2"],
            "direction": ["Reverse", "Reverse"],
            "status": ["1", "1"],
            "PCE(%)": [18.0, 19.0],
        }
    )
    try:
        pm.create_boxplot(data, "condition", "pce", (pd.DataFrame(), []))
    except Exception:  # noqa: S110 - only the side effect on `data` is under test
        pass
    assert data["sample"].tolist() == ["1", "2"]  # used to become ints
