"""Phoenix Batch Summary: the data and plot layers, on the demo file (real data of one batch)
and small inline cases. Never the network."""

import json
from pathlib import Path

import data_manager as dm
import pandas as pd
import plot_manager as pm
import pytest

GOLDEN_FILE = Path(__file__).parent / "golden" / "prototype_results.json"

# ---------------------------------------------------------------- the demo file, end to end


def test_demo_file_loads_end_to_end(demo_manager):
    assert demo_manager.batch == "HZB_KP_44_A"
    assert demo_manager.chosen.upload_name == "KP44"
    assert len(demo_manager.sample_ids) == 17
    assert len(demo_manager.table) == 288
    assert len(dm.usable(demo_manager.table)) == 240
    summary = demo_manager.summary()
    assert [v["sub_batch"] for v in summary["variables"]] == ["A", "B", "C", "D", "E", "F"]
    assert summary["performance"]["measurement"] == "L1"  # the first light measurement
    assert dm.status_text(summary) == (
        "17 samples · JV files: L.1 10, L.2 9, L.3 3, L.4 1 · dark (not used): D.1 4"
    )


def test_same_results_as_the_prototype_on_the_demo_data(demo_manager):
    """golden/prototype_results.json was made by running the prototype's own jv.py on the
    demo file. The port must give the same scans, values, choices, best devices and best PCE.
    Only difference: '(1 samples)' now reads '(1 sample)'."""
    golden = json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))
    cols = ["sample_id", "cell", "direction", "status", "kind", dm.VOC, dm.JSC, dm.FF, dm.PCE]
    table = demo_manager.table
    assert json.loads(table[cols].to_json(orient="records")) == golden["table"]
    physical = dm.usable(table)
    assert len(physical) == golden["usable_count"]
    options = dm.measurement_options(physical)
    expected = [
        {**o, "label": o["label"].replace("(1 samples)", "(1 sample)")}
        for o in golden["measurement_options"]
    ]
    assert options == expected
    assert dm.file_overview(table) == golden["file_overview"]
    for key, want in golden["panels"].items():
        choice, name = key.split("|")
        ranges = {"ff": (80.0, None)} if name == "ff80" else {}
        valid, removed = dm.apply_ranges(dm.select_measurement(physical, choice), ranges)
        assert len(valid) == want["valid"] and removed == want["removed"], key
        best = dm.best_devices(valid)
        cols_best = ["sub_batch", "sample_id", "cell", "direction", "measurement"]
        assert json.loads(best[cols_best].to_json(orient="records")) == want["best"], key
        best_pce = {s: round(float(g[dm.PCE].max()), 2) for s, g in valid.groupby("sample_id")}
        assert best_pce == want["best_pce"], key


def test_input_order_does_not_change_the_table(demo_data):
    descriptions = {k: v["description"] for k, v in demo_data["samples"].items()}
    shuffled = list(demo_data["measurements"])  # demo order: by file name
    shuffled.sort(key=lambda m: m["metadata"]["entry_id"], reverse=True)
    a = dm.jv_table(demo_data["measurements"], descriptions)
    b = dm.jv_table(shuffled, descriptions)
    keys = ["sample_id", "measurement", "cell", "direction"]
    columns = [*keys, dm.VOC, dm.JSC, dm.FF, dm.PCE]
    a = a[columns].sort_values(keys).reset_index(drop=True)
    b = b[columns].sort_values(keys).reset_index(drop=True)
    pd.testing.assert_frame_equal(a, b)


# ---------------------------------------------------------------- reading one curve


def _measurement(file_name, curves, sample="HZB_X_1_A_C-1", entry_id="m1"):
    return {
        "data": {"data_file": file_name, "samples": [{"lab_id": sample}], "jv_curve": curves},
        "metadata": {"entry_id": entry_id, "mainfile": file_name + ".archive.json"},
    }


def _curve(name="a_rev", voc=1.1, jsc=20.0, ff=0.8, pce=17.6, **extra):
    return {
        "cell_name": name,
        "open_circuit_voltage": voc,
        "short_circuit_current_density": jsc,
        "fill_factor": ff,
        "efficiency": pce,
        "voltage": [0.0, 0.5, 1.0],
        "current_density": [-20.0, -18.0, 2.0],
        **extra,
    }


def test_units_jsc_positive_and_ff_in_percent():
    """Schema: Voc in V, Jsc in mA/cm², FF a fraction (shown in %), PCE in %. Jsc is shown
    positive whatever its stored sign (an exception for this app)."""
    table = dm.jv_table([_measurement("HZB_X_1_A_C-1.L.1.jv.txt", [_curve(jsc=-21.5)])], {})
    row = table.iloc[0]
    assert row[dm.VOC] == 1.1 and row[dm.JSC] == 21.5
    assert row[dm.FF] == pytest.approx(80.0) and row[dm.PCE] == 17.6


@pytest.mark.parametrize(
    "file_name, expected",
    [
        ("HZB_SeBe_4_B_C-4.1794401068_SeBe4-04_l1.jv.txt", ("L1", "L", 1, "l1")),
        ("HZB_KP_41_F_C-16.D.1.jv.txt", ("D1", "D", 1, "D.1")),
        ("HZB_KP_41_F_C-16.L.2.jv.txt.archive.json", ("L2", "L", 2, "L.2")),
        ("HZB_KP_41_F_C-16_light3.jv.txt", ("L3", "L", 3, "light3")),
        ("HZB_KP_41_F_C-16_l_2.jv.txt", ("L2", "L", 2, "l_2")),
        ("HZB_KP_41_F_C-16_dark1.jv.txt", ("D1", "D", 1, "dark1")),
        ("HZB_KP_41_F_C-16_px3.jv.txt", ("px3", "", None, "px3")),
        ("HZB_KP_41_F_C-16.jv.txt", ("", "", None, "")),
    ],
)
def test_measurement_label_from_the_file_name(file_name, expected):
    assert (
        dm.measurement_label(
            file_name, "HZB_KP_41_F_C-16" if "KP" in file_name else "HZB_SeBe_4_B_C-4"
        )
        == expected
    )


def test_light_intensity_zero_is_dark_and_dark_files_are_left_out():
    """The prototype read a light intensity of 0 as 100 (`0 or 100`). A dark file that reports
    100 mW/cm² (as the real D.1 files do) is left out by its label."""
    curves = [
        _curve("a_rev", light_intensity=0.0),
        _curve("b_rev", light_intensity=None),
        _curve("c_dark_rev", light_intensity=100.0),
        _curve("d_rev", light_intensity=100.0),
    ]
    table = dm.jv_table([_measurement("HZB_X_1_A_C-1.L.1.jv.txt", curves)], {})
    assert dict(zip(table["cell"], table["illuminated"], strict=True)) == {
        "a": False,
        "b": True,
        "c": False,
        "d": True,
    }
    dark_file = dm.jv_table(
        [_measurement("HZB_X_1_A_C-1.D.1.jv.txt", [_curve(light_intensity=100.0)])], {}
    )
    assert dm.usable(dark_file).empty


@pytest.mark.parametrize(
    "curve, expected",
    [
        ({"cell_name": "a_for"}, "Forward"),
        ({"cell_name": "a_rev"}, "Reverse"),
        ({"cell_name": "Pixel_1_fwd"}, "Forward"),
        ({"cell_name": "a"}, "Reverse"),
        ({"cell_name": "a_rev", "scan_direction": "forward"}, "Forward"),  # NOMAD's field wins
        ({"cell_name": "a_for", "scan_direction": "reverse"}, "Reverse"),
    ],
)
def test_scan_direction(curve, expected):
    assert dm.scan_direction(dm.Curve.model_validate(curve)) == expected


@pytest.mark.parametrize(
    "values, kept",
    [
        ({"pce": 0.01, "ff": 1.0, "voc": 0.01}, True),  # FF exactly 100 %
        ({"pce": 0.0, "ff": 0.8, "voc": 1.0}, False),
        ({"pce": 10.0, "ff": 1.0001, "voc": 1.0}, False),
        ({"pce": 10.0, "ff": 0.0, "voc": 1.0}, False),
        ({"pce": 10.0, "ff": 0.8, "voc": 0.0}, False),
        ({"pce": None, "ff": 0.8, "voc": 1.0}, False),  # missing stays missing, not usable
    ],
)
def test_usable_limits_on_both_sides(values, kept):
    curve = _curve(voc=values["voc"], ff=values["ff"], pce=values["pce"])
    table = dm.jv_table([_measurement("HZB_X_1_A_C-1.L.1.jv.txt", [curve])], {})
    assert (len(dm.usable(table)) == 1) is kept


def test_a_broken_curve_is_skipped_and_the_rest_loads(caplog):
    curves = [_curve("a_rev", voltage="not a list"), _curve("b_rev")]
    measurements = [
        _measurement("HZB_X_1_A_C-1.L.1.jv.txt", curves),
        {"data": {"samples": [{"name": "no lab id"}], "jv_curve": [_curve()]}, "metadata": {}},
    ]
    table = dm.jv_table(measurements, {})
    assert list(table["cell"]) == ["b"]
    assert "Skipped a curve" in caplog.text


def test_empty_input_gives_an_empty_table():
    table = dm.jv_table([], {})
    assert table.empty and dm.usable(table).empty
    assert dm.measurement_options(table) == [{"value": "all", "label": "All light measurements"}]
    assert dm.file_overview(table) == []


# ---------------------------------------------------------------- filter and choices


def _scans(values):
    return pd.DataFrame(
        {
            "sub_batch": ["A"] * len(values),
            dm.VOC: values,
            dm.JSC: [20.0] * len(values),
            dm.FF: [80.0] * len(values),
            dm.PCE: [15.0] * len(values),
        }
    )


def test_filter_limits_are_inclusive_and_each_scan_counts_once():
    kept, removed = dm.apply_ranges(_scans([0.9, 1.0, 1.1, 1.2]), {"voc": (1.0, 1.1)})
    assert list(kept[dm.VOC]) == [1.0, 1.1]
    assert removed == [
        {"rule": "Voc < 1 V", "scans": 1},
        {"rule": "Voc > 1.1 V", "scans": 1},
    ]
    kept, removed = dm.apply_ranges(_scans([0.9]), {"voc": (1.0, None), "ff": (90.0, None)})
    assert kept.empty and removed == [{"rule": "Voc < 1 V", "scans": 1}]


def test_range_problems_and_filter_text():
    assert dm.range_problems({"ff": (90.0, 80.0)}) == [
        "FF: the minimum 90 is larger than the maximum 80."
    ]
    assert dm.range_problems({"ff": (80.0, 80.0)}) == []
    assert dm.filter_text({"voc": (1.3, None), "ff": (None, 90.0)}) == "Voc ≥ 1.3 V, FF ≤ 90 %"


@pytest.mark.parametrize("text, expected", [("", None), (" 1.3 ", 1.3), ("1,3", 1.3), ("-2", -2.0)])
def test_parse_limit(text, expected):
    assert dm.parse_limit(text) == expected


def test_parse_limit_refuses_text():
    with pytest.raises(ValueError, match="'abc' is not a number"):
        dm.parse_limit("abc")


def test_sub_batch_list_case_and_unknown_names():
    assert dm.parse_sub_batches("F, j, H, J,,") == ["F", "j", "H"]
    table = pd.DataFrame({"sub_batch": ["A", "B", "C"]})
    shown, unknown = dm.select_sub_batches(table, ["b", "Z"])
    assert list(shown["sub_batch"]) == ["B"] and unknown == ["Z"]
    assert dm.select_sub_batches(table, [])[0] is table


def test_summary_panels_have_their_own_choices(demo_manager):
    settings = dm.Settings(
        ranges={"ff": (80.0, None)},
        performance=dm.PanelSettings(measurement="L2", sub_batches="d, z"),
        curves=dm.PanelSettings(measurement="all"),
    )
    summary = demo_manager.summary(settings)
    performance, curves = summary["performance"], summary["curves"]
    assert performance["measurement"] == "L2" and curves["measurement"] == "all"
    assert performance["unknown_sub_batches"] == ["z"]
    assert set(performance["shown"]["sub_batch"]) <= {"D"}
    assert (performance["shown"][dm.FF] >= 80).all() and (curves["valid"][dm.FF] >= 80).all()
    notes = dm.panel_notes(summary, "performance")
    assert notes[0] == ("Measurement: L.2 (9 samples)", False)
    assert notes[1][0].startswith("Filter removed ") and "FF < 80 %" in notes[1][0]
    assert ("Sub-batches: d, z", False) in notes
    assert notes[-1][1] is True and "Not a sub-batch with JV data: z" in notes[-1][0]
    assert ("(Filter of the JV performance panel)", False) in dm.panel_notes(summary, "curves")


def test_summary_samples_and_best_pce(demo_manager):
    summary = demo_manager.summary()
    samples = {s["id"]: s for s in summary["samples"]}
    assert len(samples) == 17
    # best PCE: the highest usable L.1 scan of that sample
    table = demo_manager.table
    l1 = dm.select_measurement(dm.usable(table), "L1")
    for sample_id, rows in l1.groupby("sample_id"):
        assert samples[sample_id]["best_pce"] == round(float(rows[dm.PCE].max()), 2)
    without = [s for s in samples if s not in set(l1["sample_id"])]
    assert without and all(samples[s]["best_pce"] is None for s in without)
    a = next(v for v in summary["variables"] if v["sub_batch"] == "A")
    assert a["samples"] == [18, 19, 20]


def test_summary_refuses_bad_settings(demo_manager):
    with pytest.raises(ValueError, match="minimum 2 is larger"):
        demo_manager.summary(dm.Settings(ranges={"voc": (2.0, 1.0)}))
    with pytest.raises(ValueError, match="no measurement 'L9'"):
        demo_manager.summary(dm.Settings(curves=dm.PanelSettings(measurement="L9")))
    with pytest.raises(ValueError, match="No data loaded"):
        dm.PhoenixDataManager().summary()


def test_why_a_panel_is_empty(demo_manager):
    summary = demo_manager.summary(dm.Settings(ranges={"pce": (99.0, None)}))
    assert summary["performance"]["empty_text"].startswith("All 118 scans are outside the Filter")
    summary = demo_manager.summary(
        dm.Settings(ranges={"pce": (16.0, None)}, performance=dm.PanelSettings(sub_batches="A"))
    )
    assert summary["performance"]["emptied_sub_batches"] == ["A"]


# ---------------------------------------------------------------- NOMAD lookups (faked)


def _entry(upload, groups=(), name="P", created="2025-01-01T00:00:00"):
    return {
        "entry_id": f"b-{upload}",
        "upload_id": upload,
        "upload_name": name,
        "upload_create_time": created,
        "viewer_groups": list(groups),
    }


def test_choose_batch_prefers_the_group_then_most_jv_then_newest():
    a = dm.BatchEntry(lab_id="B", entry_id="1", upload_id="u1", jv_count=50, created="2025-01")
    b = dm.BatchEntry(lab_id="B", entry_id="2", upload_id="u2", jv_count=10, in_group=True)
    c = dm.BatchEntry(
        lab_id="B", entry_id="3", upload_id="u3", jv_count=10, in_group=True, created="2025-02"
    )
    assert dm.choose_batch([a, b, c]).upload_id == "u3"
    assert dm.choose_batch([a, b, c], "u1").upload_id == "u1"
    assert dm.choose_batch([a, b, c], "nope") is None
    assert dm.choose_batch([a]).upload_id == "u1"
    assert dm.choose_batch([]) is None


def test_load_reads_one_upload_and_marks_the_group(monkeypatch, demo_data):
    """load(): the batch's uploads (two here, one shared with the group), JV counts per upload,
    then samples and JV of the chosen upload only."""
    upload = demo_data["chosen_upload_id"]
    asked, sample_uploads = [], []

    def fake_query_all(url, token, endpoint, query):
        asked.append((endpoint, query["query"]))
        q = query["query"]
        if q.get("results.eln.lab_ids") == "HZB_KP_44_A":
            return [_entry("other", name="Copy"), _entry(upload, groups=["g-ulteon"], name="KP44")]
        if "upload_id:any" in q:
            return [{"upload_id": "other"}] * 40 + [{"upload_id": upload}] * 27
        if q.get("entry_id"):
            ents = [{"lab_id": s} for s in demo_data["sample_ids"]]
            return [{"archive": {"data": {"entities": ents}}}]
        if "results.eln.lab_ids:any" in q:
            sample_uploads.append(q["upload_id"])
            return [
                {"archive": {"data": {"lab_id": k, **v}, "metadata": {"entry_id": v["entry_id"]}}}
                for k, v in demo_data["samples"].items()
            ]
        if "entry_references.target_entry_id:any" in q:
            return [{"archive": m} for m in demo_data["measurements"]]
        raise AssertionError(q)

    monkeypatch.setattr(dm, "query_all", fake_query_all)
    monkeypatch.setattr(
        dm,
        "get_user_groups",
        lambda url, token: [{"group_id": "g-ulteon", "group_name": "SE-APET Ulteon"}],
    )
    manager = dm.PhoenixDataManager("https://e.test/api", "tok", group_name="SE-APET Ulteon")
    assert manager.load("HZB_KP_44_A")
    assert manager.chosen.upload_id == upload  # in the group, despite fewer JV files
    assert {c.upload_id: (c.jv_count, c.in_group) for c in manager.candidates} == {
        "other": (40, False),
        upload: (27, True),
    }
    assert len(manager.table) == 288
    summary = manager.summary()
    assert [c.upload_id for c in summary["candidates"]] == ["other", upload]  # most JV first
    assert dm.status_text(summary).endswith("· 2 projects contain this batch")

    assert sample_uploads == [upload]  # samples only from the chosen upload
    assert manager.load("HZB_KP_44_A", upload_id="other")
    assert manager.chosen.upload_id == "other" and sample_uploads[-1] == "other"
    assert not manager.load("HZB_KP_44_A", upload_id="missing") and not manager.is_loaded


def test_jv_counts_read_every_page_through_the_shared_session(monkeypatch):
    from hysprint_utils import api_calls

    rows = [{"upload_id": "u1"}] * 3 + [{"upload_id": "u2"}] * 2
    requests = []

    def post(url, headers=None, json=None, timeout=None):
        requests.append(json)
        start = int(json["pagination"].get("page_after_value") or 0)
        payload = {"data": rows[start : start + 2], "pagination": {}}
        if start + 2 < len(rows):
            payload["pagination"]["next_page_after_value"] = str(start + 2)

        class _Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return payload

        return _Resp()

    monkeypatch.setattr(api_calls.SESSION, "post", post)
    assert dm.jv_counts("https://e.test/api", "tok", ["u2", "u1"]) == {"u1": 3, "u2": 2}
    assert len(requests) == 3
    assert requests[0]["required"] == {"include": ["entry_id", "upload_id"]}
    assert dm.jv_counts("u", "t", []) == {}


def test_find_batch_entries_one_per_upload_with_all_groups(monkeypatch):
    rows = [
        _entry("u1", groups=["g1"]),
        {**_entry("u1"), "entry_id": "b-u1-bis", "writer_groups": ["g2"]},
        _entry("u2"),
    ]
    monkeypatch.setattr(dm, "query_all", lambda *a, **k: rows)
    found = dm.find_batch_entries("u", "t", "B")
    assert [(e.upload_id, e.entry_id, e.groups) for e in found] == [
        ("u1", "b-u1", ["g1", "g2"]),
        ("u2", "b-u2", []),
    ]
    assert found[0].created == "2025-01-01"


# ---------------------------------------------------------------- figures


def test_boxplot_traces_axes_and_palette(demo_manager):
    shown = demo_manager.summary()["performance"]["shown"]
    fig = pm.boxplot_figure(shown, palette="dark")
    subs = dm.sub_batch_order(shown)
    assert len(fig.data) == 4 * len(subs) and all(t.type == "box" for t in fig.data)
    titles = {fig.layout[a].title.text for a in fig.layout if a.startswith("yaxis")}
    assert titles == {"Voc [V]", "Jsc [mA/cm²]", "FF [%]", "PCE [%]"}
    first = next(t for t in fig.data if t.name == subs[0])
    assert first.fillcolor == pm.rgba(pm.PALETTES["dark"]["colors"][0], 0.75)
    assert first.marker.color == pm.PALETTES["dark"]["points"]
    assert all(v > 0 for t in fig.data for v in t.y)  # usable scans, Jsc shown positive
    assert fig.layout.title.text == f"{len(shown)} scans of {shown['sample_id'].nunique()} samples"


def test_best_curves_one_pair_per_sub_batch(demo_manager):
    shown = demo_manager.summary()["curves"]["shown"]
    fig = pm.best_curves_figure(shown)
    best = dm.best_devices(shown)
    assert len(fig.data) == len(best)
    reverse = [t for t in fig.data if t.line.dash == "solid"]
    forward = [t for t in fig.data if t.line.dash == "dash"]
    assert len(reverse) == len(forward) == len(dm.sub_batch_order(shown))
    color = pm.PALETTES["standard"]["colors"][0]
    assert reverse[0].line.color == color and forward[0].line.color == pm.lighter(color)
    assert fig.layout.xaxis.title.text == "Voltage [V]"
    assert fig.layout.yaxis.title.text == "Current density [mA/cm²]"
    assert fig.layout.yaxis.range[1] == 5
    assert fig.layout.shapes[0].xref == "paper"  # zero line outside autoscale


def test_empty_panels_say_why():
    fig = pm.boxplot_figure(pd.DataFrame(), "No scans for this measurement")
    assert fig.layout.annotations[0].text == "No scans for this measurement"
    assert pm.best_curves_figure(dm.jv_table([], {})).layout.annotations[0].text.startswith("No")


def test_palette_colour_helpers():
    assert pm.rgba("#ff0010", 0.5) == "rgba(255, 0, 16, 0.5)"
    assert pm.lighter("#000000") == "rgb(128, 128, 128)"
    assert pm.lighter("#ffffff") == "rgb(255, 255, 255)"


def test_export_figure_for_slides(demo_manager):
    shown = demo_manager.summary()["curves"]["shown"]
    fig = pm.best_curves_figure(shown)
    variations = {"A": "<b>N2</b> 5 cm", "B": "Anisole", "Z": "not shown"}
    out = pm.export_figure(fig, "curves", "HZB_<x>", ["KP44", "Measurement: L.1"], variations)
    layout = out["layout"]
    caption = layout["annotations"][-1]["text"]
    assert layout["width"] == 1700 and layout["height"] == 1000 + 34 * 2 + 30
    assert caption == "<b>A</b>: &lt;b&gt;N2&lt;/b&gt; 5 cm<br><b>B</b>: Anisole"
    assert "HZB_&lt;x&gt; · Best JV curves per sub-batch" in layout["title"]["text"]
    assert "KP44 · Measurement: L.1" in layout["title"]["text"]
    assert all(t["line"]["width"] == 4 and t["marker"]["size"] == 8 for t in out["data"])
    assert layout["xaxis"]["tickfont"]["size"] == pm.EXPORT_TEXT - 2
    assert fig.layout.width is None  # the shown figure is left unchanged

    box = pm.export_figure(pm.boxplot_figure(shown), "performance", "B", [], {})
    assert box["layout"]["width"] == 1800
    assert all(t["marker"]["size"] == 9 for t in box["data"])
