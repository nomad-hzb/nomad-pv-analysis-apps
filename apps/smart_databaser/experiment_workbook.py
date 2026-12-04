"""Sample rows, NOMAD ids and the finished Excel workbook. No widgets, no NOMAD calls.
data_manager re-exports all of it."""

import io
import logging
import re
from datetime import datetime
from typing import Any

from excel_creator_modules import ExperimentExcelBuilder
from experiment_state import (
    ExperimentState,
    _is_filled,
    build_column_map,
    process_sequence_to_dicts,
)
from openpyxl import Workbook
from openpyxl.worksheet.worksheet import Worksheet

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Excel finalization - reuses Excel_creator's ExperimentExcelBuilder exactly for the
# header/guide/citation sheets, then smart_databaser writes real data rows (mother +
# child) itself, never Excel_creator's single fabricated is_testing row.
# ---------------------------------------------------------------------------

PARENT_ID_COLUMN_KEY = "Parent ID"


def enumerate_sample_rows(state: ExperimentState) -> list[tuple[int, int | None]]:
    """(sample_number, child_index) pairs in output row order: each sample's mother row
    (child_index=None) first, then its children 1..child_count, per sample in
    state.samples order."""
    rows: list[tuple[int, int | None]] = []
    for sample in state.samples:
        rows.append((sample.sample_number, None))
        rows.extend(
            (sample.sample_number, child_index) for child_index in range(1, sample.child_count + 1)
        )
    return rows


def subbatch_for_sample(state: ExperimentState, sample_number: int) -> str | None:
    """Subbatch is never manually typed - it always equals the sample's variation
    Subbatch (Sample Setup panel's SamplePlan.variation_group_index), 1-based, per the
    product decision that Subbatch numbers should just match the Subbatch a sample was
    set up under. Returns None if sample_number isn't in state.samples (defensive -
    shouldn't happen via normal flows)."""
    for sample in state.samples:
        if sample.sample_number == sample_number:
            return str(sample.variation_group_index + 1)
    return None


def compute_nomad_id(state: ExperimentState, sample_number: int, child_index: int | None) -> str:
    """Best-effort ID scheme built only from fields this model tracks (Project_Name,
    Batch, Subbatch, Sample) plus a '_C-{child_index}' suffix for child rows. Subbatch is
    computed via subbatch_for_sample, not read from experiment_info_fields (see
    EXPERIMENT_INFO_COMPUTED_KEYS).

    UNVERIFIED against the real NOMAD parser's exact expected format: the one real
    historical file inspected during planning (20260603_Batch2028.xlsx) embeds an extra
    numeric segment ("HZB_CsFA_8_2028_1_C-0") that doesn't map to any field this app
    currently tracks (Subbatch was empty in that row, so the "8" is neither Batch nor
    Subbatch - likely some upload/experiment number not modeled here). Confirm/adjust
    this scheme with a Data Steward before relying on it in production, same as the
    Parent ID column-position assumption."""
    parts = []
    for key in ("Project_Name", "Batch"):
        spec = state.experiment_info_fields.get(key)
        if spec is not None and _is_filled(spec.value):
            parts.append(str(spec.value))
    subbatch = subbatch_for_sample(state, sample_number)
    if subbatch is not None:
        parts.append(subbatch)
    parts.append(str(sample_number))
    nomad_id = "HZB_" + "_".join(parts)
    if child_index is not None:
        nomad_id += f"_C-{child_index}"
    return nomad_id


def _resolve_experiment_info_cell(
    state: ExperimentState, field_key: str, sample_number: int
) -> Any:
    spec = state.experiment_info_fields.get(field_key)
    if spec is None:
        return None
    if spec.varies:
        return spec.per_sample_values.get(sample_number)
    return spec.value


def _resolve_process_cell(
    state: ExperimentState, sequence_index: int, field_key: str, sample_number: int
) -> Any:
    try:
        process = state.get_process(sequence_index)
    except KeyError:
        return None
    spec = process.field_specs.get(field_key)
    if spec is None:
        return None
    if spec.varies:
        return spec.per_sample_values.get(sample_number)
    return spec.value


def resolve_cell_value(
    state: ExperimentState,
    sequence_index: int,
    field_key: str,
    sample_number: int,
    child_index: int | None,
) -> Any:
    """A varying field's per-sample value is shared by a sample's mother and every child
    row (children inherit the same process-column/Experiment Info values as their
    mother, per the real file's structure) - child_index is accepted for a uniform
    per-row call signature (see generate_full_workbook) but not used to vary the result;
    nothing in this app's data model currently varies by child_index."""
    if sequence_index == 0:
        return _resolve_experiment_info_cell(state, field_key, sample_number)
    return _resolve_process_cell(state, sequence_index, field_key, sample_number)


def append_parent_id_column(worksheet: Worksheet) -> int:
    """Appends 'Parent ID' at the end of the worksheet rather than splicing it into the
    Experiment Info block, to avoid disturbing sheet_experiment.py's existing data
    validations/merged ranges (which reference fixed column letters computed at
    generation time). Assumes NOMAD's parser matches columns by header text, not
    position - worth a sanity check with a Data Steward once this is live."""
    column_index = worksheet.max_column + 1
    worksheet.cell(row=1, column=column_index, value="Experiment Info")
    worksheet.cell(row=2, column=column_index, value=PARENT_ID_COLUMN_KEY)
    return column_index


def generate_full_workbook(state: ExperimentState) -> Workbook:
    """Full 3-sheet workbook (Experiment Data + Data Entry Guide + How to Cite) via
    Excel_creator's own ExperimentExcelBuilder, then real mother+child data rows written
    by smart_databaser itself. Nomad ID, "Sample", "Subbatch", and Parent ID are always
    freshly computed at write time from sample_number/child_index (never sourced from
    field_specs, never no-clobbered) - they're derived identifiers, not user data, so
    requiring the user to manually mark them varying and re-enter the same numbers per
    row would be redundant.

    The Parent ID column itself is only appended when at least one sample actually has
    children (child_count > 0) - the per-sample child-row (diced-pixel) UI was removed
    from SampleSetupPanel a while back, so for the overwhelming majority of experiments
    every sample has child_count == 0 and Parent ID would always be a fully blank trailing
    column with no possible content; product feedback confirmed that blank column reads as
    noise, not a placeholder for a future need."""
    builder = ExperimentExcelBuilder(process_sequence_to_dicts(state), is_testing=False)
    builder.build_excel()
    workbook = builder.workbook
    worksheet = workbook["Experiment Data"]
    column_map = build_column_map(worksheet)
    has_children = any(sample.child_count > 0 for sample in state.samples)
    parent_id_col = append_parent_id_column(worksheet) if has_children else None
    nomad_id_col = column_map.get((0, "Nomad ID"))
    sample_col = column_map.get((0, "Sample"))
    subbatch_col = column_map.get((0, "Subbatch"))

    mother_nomad_ids: dict[int, str] = {}
    for row_offset, (sample_number, child_index) in enumerate(enumerate_sample_rows(state)):
        row = 3 + row_offset
        nomad_id = compute_nomad_id(state, sample_number, child_index)
        if child_index is None:
            mother_nomad_ids[sample_number] = nomad_id

        for (sequence_index, field_key), col in column_map.items():
            if sequence_index == 0 and field_key in ("Nomad ID", "Sample", "Subbatch"):
                continue
            value = resolve_cell_value(state, sequence_index, field_key, sample_number, child_index)
            if value is not None:
                worksheet.cell(row=row, column=col, value=value)

        if nomad_id_col is not None:
            worksheet.cell(row=row, column=nomad_id_col, value=nomad_id)
        if sample_col is not None:
            worksheet.cell(row=row, column=sample_col, value=sample_number)
        if subbatch_col is not None:
            worksheet.cell(
                row=row, column=subbatch_col, value=subbatch_for_sample(state, sample_number)
            )
        if child_index is not None and parent_id_col is not None:
            worksheet.cell(row=row, column=parent_id_col, value=mother_nomad_ids.get(sample_number))

    return workbook


def workbook_to_bytes(workbook: Workbook) -> bytes:
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def build_experiment_filename(state: "ExperimentState | None" = None) -> str:
    """YYYYMMDD_HHMMSS[_<Project>_<Batch>]_experiment_file.xlsx. The date prefix and the
    "experiment_file.xlsx" ending are the convention NOMAD's parser knows; the time (and the
    project/batch when the state is given) keep two experiments uploaded on the same day into
    the same NOMAD upload from replacing each other's raw file."""
    parts = [datetime.now().strftime("%Y%m%d_%H%M%S")]
    if state is not None:
        for key in ("Project_Name", "Batch"):
            spec = state.experiment_info_fields.get(key)
            if spec is not None and _is_filled(spec.value):
                parts.append(re.sub(r"[^A-Za-z0-9._-]+", "-", str(spec.value)).strip("-"))
    return "_".join(p for p in parts if p) + "_experiment_file.xlsx"
