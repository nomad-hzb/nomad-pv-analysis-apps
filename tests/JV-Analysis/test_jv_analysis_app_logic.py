"""The data logic moved out of JV-Analysis app.py into data_manager (issue #267)."""

import pandas as pd
from data_manager import (
    build_analysis_workbook,
    condition_report,
    conditions_from_inputs,
    curves_for_rows,
    filter_summary,
)


def test_conditions_prefer_typed_text_then_the_identifier_variation():
    conditions = conditions_from_inputs(
        ["B1&anneal", "B2&spin", "B3"], {"B1&anneal": "  typed  ", "B2&spin": "   "}
    )
    assert conditions == {"B1&anneal": "typed", "B2&spin": "spin", "B3": "Unknown"}


def test_filter_summary_counts_and_groups_by_condition():
    filtered = pd.DataFrame({"sample": ["S1"], "cell": ["c1"]})
    omitted = pd.DataFrame(
        {
            "sample": ["S1", "S1", "S2", "S3"],
            "cell": ["c2", "c3", "c1", "c1"],
            "filter_reason": [
                "PCE(%) > 10, ",
                "PCE(%) > 10, direction != Reverse, ",
                "sample/cell not selected, ",
                "direction != Reverse, ",
            ],
        }
    )
    s = filter_summary(5, filtered, omitted, selected_items={"S1_c1"})
    assert (s["original"], s["by_selection"], s["by_conditions"], s["final"]) == (5, 1, 3, 1)
    assert s["retention"] == 20.0
    # S2 was not selected; rows the direction filter removed (S1 c3, S3) are left out
    assert s["samples_checked"] == 2
    assert s["condition_groups"] == [(("PCE(%) > 10",), {"S1": ["c2"]})]
    assert s["samples_per_condition"] == {"PCE(%) > 10": 1}
    # without a sample selection every exclusion counts as a filter condition
    assert filter_summary(5, filtered, omitted, None)["by_conditions"] == 4


def _jv_rows(rows, reasons=None):
    frame = pd.DataFrame(rows, columns=["sample", "cell", "direction"])
    if reasons is not None:
        frame["filter_reason"] = [", ".join(r) + ", " for r in reasons]
    return frame


FF, JSC, VOC = "FF(%) < 89", "Jsc(mA/cm2) > -19", "Voc(V) < 1"


def _example_run():
    """(filtered, omitted) of a filter run over 5 samples, 12 records."""
    filtered = _jv_rows([("D", "a", "Reverse"), ("E", "a", "Reverse"), ("E", "a", "Forward")])
    omitted = _jv_rows(
        [
            ("A", "a", "Reverse"),
            ("A", "a", "Forward"),
            ("A", "b", "Reverse"),
            ("B", "a", "Reverse"),
            ("B", "a", "Forward"),
            ("C", "b", "Forward"),
            ("C", "c", "Forward"),
            ("C", "c", "Reverse"),
            ("D", "a", "Forward"),
        ],
        reasons=[[FF], [JSC, VOC], [FF], [FF, JSC], [FF], [FF], [VOC], [VOC], [VOC]],
    )
    return filtered, omitted


def test_each_sample_appears_once_under_all_the_conditions_its_cells_failed():
    ff, jsc, voc = FF, JSC, VOC
    filtered, omitted = _example_run()
    s = filter_summary(12, filtered, omitted, None)
    assert s["samples_checked"] == 5
    # most conditions first; a cell with only some scans removed names the direction
    assert s["condition_groups"] == [
        ((ff, jsc, voc), {"A": ["a", "b"]}),
        ((ff, jsc), {"B": ["a"]}),
        ((ff, voc), {"C": ["b", "c"]}),
        ((voc,), {"D": ["a (fwd)"]}),
    ]
    assert s["samples_per_condition"] == {ff: 3, jsc: 2, voc: 3}

    lines = condition_report(s)
    assert "• FF(%) < 89, Jsc(mA/cm2) > -19: (1 sample, 20.0% of total)" in lines
    assert "     C [b, c]" in lines
    assert "     D [a (fwd)]" in lines
    # a clear separator between the groups and the per-condition counts
    assert lines[lines.index("Samples per condition:") - 1] == "─" * 60
    per_condition = lines[lines.index("Samples per condition:") + 1 :]
    assert per_condition == [
        "   FF(%) < 89  (3 samples, 60.0% of total)",
        "   Jsc(mA/cm2) > -19  (2 samples, 40.0% of total)",
        "   Voc(V) < 1  (3 samples, 60.0% of total)",
    ]


def test_condition_report_is_empty_when_no_condition_removed_anything():
    rows = _jv_rows([("S1", "a", "Reverse")])
    assert condition_report(filter_summary(1, rows, rows.iloc[:0], None)) == []


def test_filter_summary_of_an_empty_table_does_not_divide_by_zero():
    empty = pd.DataFrame(columns=["sample", "cell"])
    assert filter_summary(0, empty, empty, None)["retention"] == 0.0


def test_curves_for_rows_falls_back_to_the_short_sample_name():
    curves = pd.DataFrame({"sample": ["HZB_X_C-11", "HZB_X_C-12"], "cell": ["a", "a"]})
    rows = pd.DataFrame({"sample": ["C-11"], "cell": ["a"]})
    assert list(curves_for_rows(curves, rows)["sample"]) == ["HZB_X_C-11"]


def test_analysis_workbook_has_a_sheet_per_boxplot_variable():
    data = pd.DataFrame(
        {
            "condition": ["A", "A", "B"],
            "sample": ["S1", "S2", "S3"],
            "PCE(%)": [10.0, 12.0, 8.0],
            "Voc(V)": [1.0, 1.1, 0.9],
            "Jsc(mA/cm2)": [-20.0, -21.0, -19.0],
            "FF(%)": [70.0, 72.0, 65.0],
        }
    )
    wb = build_analysis_workbook(
        data,
        None,
        [],
        [
            ("Boxplot", "The big 4: Voc, Jsc, FF, PCE", "by Variable"),
            ("Boxplot", "Correlation (heatmap)", "by Variable"),
            ("JV Curve", "Best device only", ""),
        ],
    )
    assert wb.sheetnames[0] == "All_data"
    assert sorted(wb.sheetnames[1:]) == sorted(
        f"{v}-by-condition" for v in ("Voc", "Jsc", "FF", "PCE")
    )
    # Jsc is exported negative, as the app shows it
    values = [row for row in wb["All_data"].iter_rows(values_only=True)]
    header = values[0]
    jsc = [r[header.index("Jsc(mA/cm2)")] for r in values[2:]]
    assert jsc
    assert all(v < 0 for v in jsc)


def test_analysis_workbook_has_the_filter_summary_after_all_data():
    filtered, omitted = _example_run()
    # a second sample in one combination
    omitted = pd.concat([omitted, _jv_rows([("F", "a", "Reverse")], reasons=[[FF, JSC]])])
    summary = filter_summary(13, filtered, omitted, None)
    data = filtered.assign(**{"PCE(%)": 10.0, "Jsc(mA/cm2)": -20.0})
    wb = build_analysis_workbook(data, omitted, [], [], filter_results=summary)
    assert wb.sheetnames == ["All_data", "Filter_summary"]
    rows = [r for r in wb["Filter_summary"].iter_rows(values_only=True)]

    def table(title):
        """The rows under a title and its header row, up to the next blank row."""
        start = next(i for i, r in enumerate(rows) if r[0] == title) + 2
        end = next((i for i in range(start, len(rows)) if rows[i][0] is None), len(rows))
        return [tuple(v for v in r if v is not None) for r in rows[start:end]]

    assert ("Original dataset (records)", 13) in [r[:2] for r in rows]
    assert ("Final dataset (records)", 3) in [r[:2] for r in rows]
    assert ("Retention rate (%)", 23.1) in [r[:2] for r in rows]
    assert ("Samples checked", 6) in [r[:2] for r in rows]
    assert table("Removed by combined filter conditions (each sample once)") == [
        (f"{FF}, {JSC}, {VOC}", 1, 16.7),
        (f"{FF}, {JSC}", 2, 33.3),
        (f"{FF}, {VOC}", 1, 16.7),
        (VOC, 1, 16.7),
    ]
    assert table("Samples per combination") == [
        (f"{FF}, {JSC}, {VOC}", "A", "a, b"),
        (f"{FF}, {JSC}", "B", "a"),
        (f"{FF}, {JSC}", "F", "a"),
        (f"{FF}, {VOC}", "C", "b, c"),
        (VOC, "D", "a (fwd)"),
    ]
    assert table("Removed per individual filter condition") == [
        (FF, 4, 66.7),
        (JSC, 3, 50.0),
        (VOC, 3, 50.0),
    ]
