"""
File_Uploader: unit tests for data_manager functions.

Tests cover: JSON splitting, file categorisation, type detection,
NOMAD filename construction, and AppState mutations.
"""

import json

from data_manager import (
    MEASUREMENT_TYPES,
    categorize_files,
    create_nomad_filename,
    detect_type_from_content,
    extract_file_sample_number,
    extract_filenames_from_vuetify,
    extract_measurements_from_json,
    extract_trailing_number,
    get_file_extension,
    get_normalized_type,
    get_samples_from_json,
    match_files_to_samples,
    natural_sort_key,
    prepare_json_file_content,
    split_json_by_sample,
)

# ---------------------------------------------------------------------------
# split_json_by_sample -- core pipeline
# ---------------------------------------------------------------------------


def test_split_json_by_sample_returns_both_samples(fixture_json):
    result = split_json_by_sample(fixture_json)
    assert set(result.keys()) == {"JM434", "JM435"}


def test_split_json_by_sample_correct_measurement_ids(fixture_json):
    result = split_json_by_sample(fixture_json)
    assert result["JM434"]["measurements"] == ["JM434_1_fw", "JM434_1_rv"]
    assert result["JM435"]["measurements"] == ["JM435_2_fw"]


def test_split_json_by_sample_json_content_is_valid_utf8(fixture_json):
    result = split_json_by_sample(fixture_json)
    for sample_id, payload in result.items():
        parsed = json.loads(payload["json_content"].decode("utf-8"))
        assert parsed["parameters"] == fixture_json["parameters"]
        assert all(e["sample"] == sample_id for e in parsed["data"])


def test_split_json_by_sample_preserves_efficiency(fixture_json):
    result = split_json_by_sample(fixture_json)
    jm434_data = json.loads(result["JM434"]["json_content"].decode("utf-8"))["data"]
    efficiencies = {e["direction"]: e["efficiency"] for e in jm434_data}
    assert efficiencies["fw"] == 15.2
    assert efficiencies["rv"] == 14.9


def test_split_json_by_sample_empty_input():
    assert split_json_by_sample({}) == {}
    assert split_json_by_sample(None) == {}
    assert split_json_by_sample({"data": []}) == {}


def test_split_json_by_sample_missing_data_key():
    assert split_json_by_sample({"parameters": {}}) == {}


# ---------------------------------------------------------------------------
# get_samples_from_json / extract_measurements_from_json
# ---------------------------------------------------------------------------


def test_get_samples_from_json_returns_sorted_unique(fixture_json):
    samples = get_samples_from_json(fixture_json)
    assert samples == ["JM434", "JM435"]


def test_extract_measurements_from_json_keys(fixture_json):
    meas = extract_measurements_from_json(fixture_json)
    assert "JM434_1_fw" in meas
    assert "JM435_2_fw" in meas
    assert len(meas) == 3


def test_extract_measurements_from_json_empty():
    assert extract_measurements_from_json(None) == {}
    assert extract_measurements_from_json({"data": []}) == {}


# ---------------------------------------------------------------------------
# prepare_json_file_content
# ---------------------------------------------------------------------------


def test_prepare_json_file_content_from_bytes(fixture_json):
    raw = json.dumps(fixture_json).encode("utf-8")
    parsed, valid = prepare_json_file_content(raw, "test.json")
    assert valid is True
    assert parsed["parameters"] == fixture_json["parameters"]


def test_prepare_json_file_content_invalid_returns_false():
    _, valid = prepare_json_file_content(b"not json at all {{{", "bad.json")
    assert valid is False


# ---------------------------------------------------------------------------
# get_normalized_type
# ---------------------------------------------------------------------------


def test_get_normalized_type_jv():
    assert get_normalized_type("JV_data_run1.txt") == "jv"


def test_get_normalized_type_eqe():
    assert get_normalized_type("EQE_measurement.csv") == "eqe"


def test_get_normalized_type_pes_aliases():
    for alias in ["nups", "he-ups", "cfsys", "xps"]:
        assert get_normalized_type(f"sample_{alias}_scan.txt") == "pes"


def test_get_normalized_type_unknown_returns_hy():
    assert get_normalized_type("randomfile.dat") == "hy"


def test_get_normalized_type_falls_back_to_content_sniff():
    content = b"J_sc [mA/cm2]:\t-3.13\nV_oc [V]:\t0.82\nFill factor [pct.]:\t38.9\n"
    assert get_normalized_type("S8.txt", content) == "jv"


def test_get_normalized_type_filename_match_wins_over_content():
    content = b"V_oc [V]:\t0.82\nFill factor [pct.]:\t38.9\n"
    assert get_normalized_type("eqe_scan.txt", content) == "eqe"


def test_get_normalized_type_no_content_still_returns_hy():
    assert get_normalized_type("S8.txt", None) == "hy"


# ---------------------------------------------------------------------------
# detect_type_from_content
# ---------------------------------------------------------------------------


def test_detect_type_from_content_keithley_jv_export():
    content = (
        b"Keithley, SerialNo, Firmware:\tKEITHLEY INSTRUMENTS INC.\n"
        b"J_sc [mA/cm2]:\t-3.13\nV_oc [V]:\t0.82\nFill factor [pct.]:\t38.9\n"
    )
    assert detect_type_from_content(content) == "jv"


def test_detect_type_from_content_sosim_jv_export():
    content = b"Setup:\tSoSim PVcomB\nV_oc [V]:\t1.078\nEfficiency [%]:\t17.4\n"
    assert detect_type_from_content(content) == "jv"


def test_detect_type_from_content_no_match_returns_none():
    assert detect_type_from_content(b"just some unrelated text\n") is None


def test_detect_type_from_content_empty_returns_none():
    assert detect_type_from_content(None) is None
    assert detect_type_from_content(b"") is None


# ---------------------------------------------------------------------------
# natural_sort_key
# ---------------------------------------------------------------------------


def test_natural_sort_key_orders_numbers_naturally():
    filenames = ["S1.txt", "S10.txt", "S11.txt", "S12.txt", "S2.txt", "S20.txt"]
    assert sorted(filenames, key=natural_sort_key) == [
        "S1.txt",
        "S2.txt",
        "S10.txt",
        "S11.txt",
        "S12.txt",
        "S20.txt",
    ]


def test_natural_sort_key_mixed_text_and_numbers():
    names = ["sample10_jv", "sample2_jv", "sample1_eqe"]
    assert sorted(names, key=natural_sort_key) == ["sample1_eqe", "sample2_jv", "sample10_jv"]


# ---------------------------------------------------------------------------
# extract_trailing_number / match_files_to_samples
# ---------------------------------------------------------------------------


def test_extract_trailing_number_simple():
    assert extract_trailing_number("S8") == 8


def test_extract_trailing_number_with_delimiter():
    assert extract_trailing_number("HZB_Batch_Sample_08") == 8


def test_extract_trailing_number_no_digits():
    assert extract_trailing_number("no_number_here") is None


def test_match_files_to_samples_unambiguous():
    filenames = ["S1.txt", "S2.txt", "S8.txt"]
    sample_ids = ["HZB_Batch_1", "HZB_Batch_2", "HZB_Batch_8"]
    matches, unmatched = match_files_to_samples(filenames, sample_ids)
    assert matches == {
        "S1.txt": "HZB_Batch_1",
        "S2.txt": "HZB_Batch_2",
        "S8.txt": "HZB_Batch_8",
    }
    assert unmatched == {}


def test_match_files_to_samples_ambiguous_sample_numbers():
    filenames = ["S1.txt"]
    sample_ids = ["Batch1_1", "Batch2_1"]
    matches, unmatched = match_files_to_samples(filenames, sample_ids)
    assert matches == {}
    assert "S1.txt" in unmatched


def test_match_files_to_samples_no_matching_sample():
    filenames = ["S99.txt"]
    sample_ids = ["HZB_Batch_1"]
    matches, unmatched = match_files_to_samples(filenames, sample_ids)
    assert matches == {}
    assert unmatched["S99.txt"] == "no sample ID ends with 99"


def test_match_files_to_samples_no_number_in_filename():
    filenames = ["notes.txt"]
    sample_ids = ["HZB_Batch_1"]
    matches, unmatched = match_files_to_samples(filenames, sample_ids)
    assert matches == {}
    assert unmatched["notes.txt"] == "no number found in filename"


# ---------------------------------------------------------------------------
# extract_file_sample_number -- suffix numbers (exposure time, cell index, ...)
# must not be mistaken for the sample number
# ---------------------------------------------------------------------------


def test_extract_file_sample_number_prefers_s_prefix_over_trailing_number():
    assert extract_file_sample_number("S3_1min") == 3
    assert extract_file_sample_number("S1_1min") == 1


def test_extract_file_sample_number_ignores_cell_suffix():
    assert extract_file_sample_number("S1_1") == 1
    assert extract_file_sample_number("S1_2") == 1
    assert extract_file_sample_number("S1_3") == 1


def test_extract_file_sample_number_falls_back_without_s_prefix():
    assert extract_file_sample_number("run_5min_25C.txt") == 25


def test_match_files_to_samples_suffix_numbers_do_not_cause_misassignment():
    filenames = ["S1_1min", "S3_1min", "S1_1", "S1_2", "S1_3"]
    sample_ids = ["HZB_Batch_1", "HZB_Batch_3"]
    matches, unmatched = match_files_to_samples(filenames, sample_ids)
    assert matches == {
        "S1_1min": "HZB_Batch_1",
        "S3_1min": "HZB_Batch_3",
        "S1_1": "HZB_Batch_1",
        "S1_2": "HZB_Batch_1",
        "S1_3": "HZB_Batch_1",
    }
    assert unmatched == {}


# ---------------------------------------------------------------------------
# categorize_files
# ---------------------------------------------------------------------------


def test_categorize_files_splits_recognised_and_unrecognised():
    from data_manager import MEASUREMENT_TYPES

    filenames = ["jv_run1.txt", "eqe_run2.csv", "unknown_data.bin"]
    recognized, unrecognized, with_dots = categorize_files(filenames, MEASUREMENT_TYPES)
    assert "jv_run1.txt" in recognized
    assert "eqe_run2.csv" in recognized
    assert "unknown_data.bin" in unrecognized
    assert with_dots == []


def test_categorize_files_flags_dots_in_basename():
    from data_manager import MEASUREMENT_TYPES

    filenames = ["my.file.jv.txt"]
    _, _, with_dots = categorize_files(filenames, MEASUREMENT_TYPES)
    assert "my.file.jv.txt" in with_dots


# ---------------------------------------------------------------------------
# create_nomad_filename / get_file_extension
# ---------------------------------------------------------------------------


def test_create_nomad_filename():
    result = create_nomad_filename("JM434", "JV_run1", "jv", "txt")
    assert result == "JM434.JV_run1.jv.txt"


def test_get_file_extension():
    assert get_file_extension("sample.jv.txt") == "txt"


# ---------------------------------------------------------------------------
# extract_filenames_from_vuetify
# ---------------------------------------------------------------------------


def test_extract_filenames_from_vuetify():
    data = [{"name": "file1.txt", "size": 100}, {"name": "file2.csv", "size": 200}]
    assert extract_filenames_from_vuetify(data) == ["file1.txt", "file2.csv"]


def test_extract_filenames_from_vuetify_skips_bad_entries():
    data = [{"name": "ok.txt"}, "not-a-dict", {"size": 50}]
    assert extract_filenames_from_vuetify(data) == ["ok.txt"]


# ---------------------------------------------------------------------------
# AppState
# ---------------------------------------------------------------------------


def test_appstate_add_and_remove_files(fresh_state):
    fresh_state.set_sample_files("S001", [])
    fresh_state.add_files_to_sample("S001", ["a.txt", "b.csv"])
    assert fresh_state.sample_files_dict["S001"] == ["a.txt", "b.csv"]

    fresh_state.remove_files_from_sample("S001", ["a.txt"])
    assert fresh_state.sample_files_dict["S001"] == ["b.csv"]


def test_appstate_set_and_get_file_type(fresh_state):
    fresh_state.set_file_type("S001", "run1.txt", "jv")
    assert fresh_state.get_file_type("S001", "run1.txt") == "jv"
    assert fresh_state.get_file_type("S001", "missing.txt") == "hy"


def test_appstate_reset_clears_upload_state(fresh_state):
    fresh_state.add_files_to_sample("S001", ["file.txt"])
    fresh_state.set_file_type("S001", "file.txt", "eqe")
    fresh_state.reset_upload()
    assert fresh_state.sample_files_dict == {}
    assert fresh_state.file_type_dict == {}
    assert fresh_state.uploaded_files_data == {}


# ---------------------------------------------------------------------------
# 6.4: type detection by whole tokens, upload gate, outcome and timeouts
# ---------------------------------------------------------------------------


import pytest  # noqa: E402
from data_manager import (  # noqa: E402
    build_archives,
    type_from_filename,
    unavailable_files,
    upload_in_parts,
)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("HySprint_S1_jv.txt", "jv"),  # "hy" in the name used to win over the real type
        ("S2_hysteresis_jv.csv", "jv"),
        ("S1_xrd_assembly.xy", "xrd"),  # "sem" inside "assembly"
        ("S3_JV3.txt", "jv"),
        ("S4_he-ups_scan.txt", "pes"),
        ("S5_NUPS.txt", "pes"),
        ("anhydrous_sample.txt", None),
        ("recipes_types.txt", None),
        ("spline_multiplied.dat", None),
    ],
)
def test_type_comes_from_whole_name_tokens(name, expected):
    assert type_from_filename(name) == expected
    assert get_normalized_type(name) == (expected or "hy")


def test_only_real_type_names_count_as_recognised():
    recognized, unrecognized, _ = categorize_files(
        ["S1_jv.txt", "anhydrous.txt", "S2_assembly.dat"], MEASUREMENT_TYPES
    )
    assert recognized == ["S1_jv.txt"]
    assert set(unrecognized) == {"anhydrous.txt", "S2_assembly.dat"}


def test_files_that_are_not_loaded_are_listed_with_the_reason():
    assigned = {"S1": ["a.txt", "b.txt", "c.txt"], "S2": ["d.txt"]}
    loaded = {
        "a.txt": {"file_content": b"x"},
        "b.txt": {"file_content": None},
        "d.txt": {"file_content": b""},
    }
    missing = unavailable_files(assigned, loaded, {"b.txt": "timed out"})
    assert missing == [
        ("S1", "b.txt", "timed out"),
        ("S1", "c.txt", "not loaded"),
        ("S2", "d.txt", "no content"),
    ]
    assert unavailable_files({"S1": ["a.txt"]}, loaded) == []


def test_archives_are_built_per_upload_and_samples_without_an_upload_are_reported():
    import io
    import zipfile

    files = {"S1_jv.txt": {"file_content": b"jv", "is_json": False, "epoch_time": 5}}
    archives, no_upload = build_archives(
        {"S1": ["S1_jv.txt"], "S2": ["S1_jv.txt"], "S3": []},
        {"S1": {"S1_jv.txt": "jv"}},
        files,
        {"S1": "up1"},
    )
    assert no_upload == ["S2"] and list(archives) == ["up1"]
    names = zipfile.ZipFile(io.BytesIO(archives["up1"])).namelist()
    assert names == ["S1.5_S1_jv.jv.txt"]


def _server(limit, received, status=413):
    """A put() that refuses a zip with more than `limit` files, as the server does by size."""
    import io
    import zipfile

    import requests

    def put(content):
        archive = zipfile.ZipFile(io.BytesIO(content))
        if len(archive.namelist()) > limit:
            response = requests.Response()
            response.status_code = status
            raise requests.HTTPError("refused", response=response)
        received.append({name: archive.read(name) for name in archive.namelist()})

    return put


def test_a_zip_the_server_finds_too_large_is_sent_in_parts():
    """Many files in one zip used to fail with 413 Request Entity Too Large."""
    files = {f"f{i}.txt": {"file_content": b"%d" % i * 5000, "is_json": False} for i in range(5)}
    archives, _ = build_archives({"S1": list(files)}, {}, files, {"S1": "up1"})
    assert len(archives["up1"]) < 5000  # compressed

    received = []
    assert upload_in_parts(_server(5, received), archives["up1"]) == 1
    whole = received.pop()
    assert upload_in_parts(_server(2, received), archives["up1"]) == 3
    assert {k: v for part in received for k, v in part.items()} == whole and len(whole) == 5


def test_only_a_too_large_zip_is_split():
    import requests

    files = {"f.txt": {"file_content": b"x", "is_json": False}}
    archives, _ = build_archives({"S1": ["f.txt"]}, {}, files, {"S1": "up1"})
    with pytest.raises(RuntimeError, match="S1.f.hy.txt is too large"):
        upload_in_parts(_server(0, []), archives["up1"])
    with pytest.raises(requests.HTTPError):
        upload_in_parts(_server(0, [], status=403), archives["up1"])


def test_an_opened_sample_button_is_darker_than_a_closed_one():
    import gui_components as gc

    closed = gc.create_sample_button("S1", "d")
    assert closed.style.button_color is None
    assert gc.OPEN_SAMPLE_BUTTON_COLOR != "#eeeeee"


def test_fallback_batch_search_keeps_natural_order():
    """The fallback search (used only when the shared panel cannot be built) sorts its matches
    like the shared one: HZB_2 before HZB_10, not the order NOMAD returned them in."""
    import importlib.util
    from pathlib import Path
    from types import SimpleNamespace

    path = Path(__file__).parents[2] / "apps" / "File_Uploader" / "gui_components.py"
    spec = importlib.util.spec_from_file_location("file_uploader_gui_components", path)
    gui = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gui)

    selector = SimpleNamespace(options=[])
    batches = ["HZB_10", "Other_1", "HZB_2", "HZB_1"]
    gui.on_search_field_change({"type": "change", "name": "value", "new": "hzb"}, batches, selector)
    assert list(selector.options) == ["HZB_1", "HZB_2", "HZB_10"]
