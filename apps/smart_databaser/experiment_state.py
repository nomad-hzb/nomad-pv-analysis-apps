"""The experiment being planned: its model, its fields and the no-clobber write path. No widgets,
no NOMAD calls. data_manager re-exports all of it."""

import json
import logging
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from excel_creator_modules import add_experiment_sheet
from openpyxl import Workbook
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import BaseModel, Field

from hysprint_utils.process_specs import (
    ATMOSPHERIC_CONFIG_KEY,  # noqa: F401 (re-exported for gui_components)
    build_boolean_config_fields,
    build_boolean_config_probes,
    build_configurable_process_types,
    build_default_config_by_process_type,
    build_material_gated_process_types,
    build_numeric_config_fields,
    build_quenching_field_kinds,
)

logger = logging.getLogger(__name__)

# "Sublimation" is a confirmed-dead entry (never in AVAILABLE_PROCESSES or any process
# picker, so no ProcessInstance can ever have that process_type) that used to be
# hand-listed in this set - dropped as part of the process_specs.py migration
# (nomad-hzb/nomad-pv-analysis-apps#38); see that module's own note for the full
# verification. Not re-added here.
MATERIAL_GATED_PROCESS_TYPES: set[str] = build_material_gated_process_types()

MATERIAL_FIELD_KEY = "Material name"

# Experiment Info fields that are always derived/computed, never directly edited via
# ExperimentInfoPanel - "Variation" (matrix-computed), "Nomad ID"/"Sample" (derived at
# Excel-generation time from sample_number/child_index, see generate_full_workbook),
# "Subbatch" (derived from each sample's variation Subbatch/variation_group_index, see
# subbatch_for_sample - product decision: Subbatch is never manually typed, it always
# matches which variation Subbatch (Sample Setup) a sample belongs to, 1-based).
EXPERIMENT_INFO_COMPUTED_KEYS = {"Variation", "Nomad ID", "Sample", "Subbatch"}

# Experiment Info fields never sourced from a batch template, even though "Experiment
# Info" has other autofillable fields (Substrate material, Sample area, ...) - see
# autofill_experiment_info_from_batch. Date/Project_Name/Batch are per-upload identifiers
# the user must set fresh for a NEW experiment (copying them would silently mislabel the
# new experiment as the source one); Subbatch is fully computed (see
# EXPERIMENT_INFO_COMPUTED_KEYS above), never a field_specs value sourced from anywhere.
EXPERIMENT_INFO_NEVER_AUTOFILLED = {"Date", "Project_Name", "Batch", "Subbatch"}

# Field keys that get a quick-fill "Today"/"Me" button in gui_components (single source
# of truth for both the per-field row button and the bulk fill_all_date_and_operator_
# fields action below - format matches sheet_experiment.py's own make_label examples for
# each key).
DATE_FIELD_FORMATS = {"Date": "%d-%m-%Y", "Datetime": "%d.%m.%Y %H:%M:%S"}

# Batch/Project_Name are baked directly into every sample's Nomad ID (see
# compute_nomad_id) - if either is empty, the ID scheme embedded in every row of the
# exported Excel is already broken, whether the file is downloaded or uploaded. See
# missing_critical_fields / gui_components.create_finish_section's hard gate.
CRITICAL_EXPERIMENT_INFO_KEYS = ("Batch", "Project_Name")

# Process catalog: everything below (process types, config controls, defaults, archive
# paths, probes) is derived from hysprint_utils.process_specs, the single source shared with
# Excel_creator, so this module needs no copy of it and keeps zero widget imports. The actual
# field-generation logic (generate_steps_for_process) is not duplicated either - see
# generate_header_workbook() below, which calls Excel_creator's own sheet_experiment.py.
#
# Slot Die Coating declares no gas/vacuum quenching blocks (removed with #38/#39: its sheet
# branch never read them), so none of the quenching controls below apply to it.
CONFIGURABLE_PROCESS_TYPES: set[str] = build_configurable_process_types()

DEFAULT_CONFIG_BY_PROCESS_TYPE: dict[str, dict] = build_default_config_by_process_type()

# Declarative config-field catalog for the GUI layer: (config_key, label, applicable process
# types, min, max). Kept as data here so gui_components.py only has to render, not decide.
NUMERIC_CONFIG_FIELDS = build_numeric_config_fields()

# (config_key, label, applicable process types). "add_atmospheric" applies to every real
# process (not Experiment Info, which never appears in ExperimentState.process_sequence).
BOOLEAN_CONFIG_FIELDS = build_boolean_config_fields()

# {process_type: {config_key: Excel field keys}} whose presence on a source archive step implies
# that optional block was actually used there - probed by infer_config_from_source_step so a
# boolean config gets widened to True the same way NUMERIC_CONFIG_FIELDS counts already are
# (see INDEXED_CONFIG_KEYS). Derived from process_specs: for each optional block, the fields
# whose archive path no other block of that process shares (Gas and Vacuum quenching both
# read quenching.duration/pressure, so in Spin Coating only their exclusive fields probe).
BOOLEAN_CONFIG_PROBES = build_boolean_config_probes()

# Quenching fields that only apply to one kind of archive `quenching` section, see
# _field_applies_to_step.
QUENCHING_FIELD_KINDS = build_quenching_field_kinds()

# ATMOSPHERIC_CONFIG_KEY itself is imported directly above from process_specs.

# Classic Windows-filename-reserved characters. This app derives Nomad IDs
# (compute_nomad_id) and the output Excel filename (build_experiment_filename) directly
# from field values, and a stray one of these has caused real problems in the past.
# Deliberately NOT included: "." (legitimate in decimal values like "1.42"), "@" and
# accented/umlaut letters (ö/ä/ü/ß, ...) - none of those cause problems anywhere in this
# app's pipeline (Excel cells, JSON config, the NOMAD HTTP API) since everything already
# reads/writes UTF-8 throughout. Exempt from this check: the Variation template pattern
# (VariationTemplatePanel) - "\1"/"\2" syntax legitimately needs a backslash.
FORBIDDEN_VALUE_CHARACTERS = set('\\/:*?"<>|')


def find_forbidden_characters(value: Any) -> list[str]:
    """Distinct forbidden characters (see FORBIDDEN_VALUE_CHARACTERS) present in value,
    in first-seen order - empty list if none or if value isn't a string."""
    if not isinstance(value, str):
        return []
    seen: list[str] = []
    for char in value:
        if char in FORBIDDEN_VALUE_CHARACTERS and char not in seen:
            seen.append(char)
    return seen


def default_config_for(process_type: str) -> dict:
    return dict(DEFAULT_CONFIG_BY_PROCESS_TYPE.get(process_type, {}))


def _is_filled(value: Any) -> bool:
    return value is not None and value != ""


class FieldProvenance(BaseModel):
    source: Literal["manual", "batch_template", "process_override", "computed"] = "manual"
    source_batch_id: str | None = None
    source_sample_id: str | None = None


class ProcessFieldSpec(BaseModel):
    key: str
    varies: bool = False
    alias_group: str | None = None
    value: Any = None
    provenance: FieldProvenance | None = None
    is_outlier: bool = False
    # Per-field opt-out of the completion count/nudge review - distinct from
    # ProcessInstance.counts_toward_progress() (process-level material-gating). Defaults
    # to True (today's behavior: every field counts) - the product ask was to let users
    # exclude fields that "aren't really important" (e.g. Notes, Tool/GB name) from the
    # completion bar without having to fill them just to make the number look right.
    required_for_progress: bool = True
    per_sample_values: dict[int, Any] = Field(default_factory=dict)
    per_sample_provenance: dict[int, FieldProvenance] = Field(default_factory=dict)

    def is_filled(self) -> bool:
        if self.varies:
            return any(_is_filled(v) for v in self.per_sample_values.values())
        return _is_filled(self.value)


class ProcessInstance(BaseModel):
    process_type: str
    sequence_index: int
    config: dict = Field(default_factory=dict)
    field_specs: dict[str, ProcessFieldSpec] = Field(default_factory=dict)
    source_override_batch_id: str | None = None

    def is_material_gated(self) -> bool:
        return self.process_type in MATERIAL_GATED_PROCESS_TYPES

    def counts_toward_progress(self) -> bool:
        if not self.is_material_gated():
            return True
        material_field = self.field_specs.get(MATERIAL_FIELD_KEY)
        return material_field is not None and material_field.is_filled()


class SamplePlan(BaseModel):
    variation_group_index: int
    sample_number: int
    child_count: int = 0


class ExperimentState(BaseModel):
    process_sequence: list[ProcessInstance] = Field(default_factory=list)
    experiment_info_fields: dict[str, ProcessFieldSpec] = Field(default_factory=dict)
    samples: list[SamplePlan] = Field(default_factory=list)
    whole_experiment_template_batch_id: str | None = None
    # None means "use the automatic field-slug label" (compute_variation_label's
    # default) - see render_variation_template for the "\1"/"\2"/... syntax when set.
    variation_template: str | None = None

    def get_process(self, sequence_index: int) -> ProcessInstance:
        for process in self.process_sequence:
            if process.sequence_index == sequence_index:
                return process
        raise KeyError(f"No process at sequence_index {sequence_index}")

    def renumber_sequence_indices(self) -> None:
        """Experiment Info always occupies index 0 (implicitly); real processes start at 1,
        matching sheet_experiment.py's incremental_number numbering."""
        for position, process in enumerate(self.process_sequence, start=1):
            process.sequence_index = position

    def add_process(
        self, process_type: str, config: dict | None = None, at_index: int | None = None
    ) -> ProcessInstance:
        process = ProcessInstance(process_type=process_type, sequence_index=0, config=config or {})
        if at_index is None:
            self.process_sequence.append(process)
        else:
            self.process_sequence.insert(at_index, process)
        self.renumber_sequence_indices()
        return process

    def remove_process(self, sequence_index: int) -> None:
        self.process_sequence = [
            p for p in self.process_sequence if p.sequence_index != sequence_index
        ]
        self.renumber_sequence_indices()

    def sample_numbers(self) -> list[int]:
        return [s.sample_number for s in self.samples]

    def add_sample(
        self, variation_group_index: int, sample_number: int | None = None, child_count: int = 0
    ) -> SamplePlan:
        """variation_group_index is setup-time grouping only (uneven counts per group are
        expected, e.g. group A = 3 samples, group B = 5) - distinct from the auto-computed
        Variation label, which is always derived fresh from checked varying fields."""
        if sample_number is None:
            sample_number = max((s.sample_number for s in self.samples), default=0) + 1
        plan = SamplePlan(
            variation_group_index=variation_group_index,
            sample_number=sample_number,
            child_count=child_count,
        )
        self.samples.append(plan)
        return plan

    def remove_sample(self, sample_number: int) -> None:
        self.samples = [s for s in self.samples if s.sample_number != sample_number]


def compute_sample_set_split(total_samples: int, num_sets: int) -> list[int]:
    """Divides total_samples as evenly as possible across num_sets, front-loading the
    remainder (e.g. 15 samples / 4 sets -> [4, 4, 4, 3]) - the 'most natural division'
    preloaded into SampleSetupPanel's per-set count inputs before the user adjusts them."""
    if num_sets <= 0:
        return []
    base, remainder = divmod(max(total_samples, 0), num_sets)
    return [base + 1 if i < remainder else base for i in range(num_sets)]


def set_field_if_empty(
    spec: ProcessFieldSpec,
    value: Any,
    provenance: FieldProvenance | None = None,
    sample_number: int | None = None,
) -> bool:
    """Write autofilled/derived data. Never overwrites an existing value. Returns True
    if a write happened."""
    if spec.varies:
        if sample_number is None:
            raise ValueError("sample_number is required when spec.varies is True")
        if _is_filled(spec.per_sample_values.get(sample_number)):
            return False
        spec.per_sample_values[sample_number] = value
        if provenance is not None:
            spec.per_sample_provenance[sample_number] = provenance
        return True

    if _is_filled(spec.value):
        return False
    spec.value = value
    if provenance is not None:
        spec.provenance = provenance
    return True


def set_field_manual(
    spec: ProcessFieldSpec,
    value: Any,
    sample_number: int | None = None,
) -> None:
    """Write a direct user edit. Always overwrites, clears any outlier flag."""
    if spec.varies:
        if sample_number is None:
            raise ValueError("sample_number is required when spec.varies is True")
        spec.per_sample_values[sample_number] = value
        spec.per_sample_provenance[sample_number] = FieldProvenance(source="manual")
    else:
        spec.value = value
        spec.provenance = FieldProvenance(source="manual")
    spec.is_outlier = False


def set_field_varies(spec: ProcessFieldSpec, varies: bool, sample_numbers: list[int]) -> None:
    """Toggle a field's scope. Turning varies on seeds ONLY THE FIRST sample's slot (in
    sample_numbers order - the matrix's own row order) from the existing constant value,
    no-clobber - product decision: pre-filling every row read as the matrix having
    already been filled in behind the user's back, when it was meant to start blank
    beyond the first row (see VaryingFieldsMatrix's "populate down" button /
    populate_column_from_first for the deliberate, explicit way to copy that first value
    into the rest). Turning it off never destroys per_sample_values, so re-enabling later
    restores prior entries."""
    if varies and not spec.varies and _is_filled(spec.value) and sample_numbers:
        first_sample = sample_numbers[0]
        if not _is_filled(spec.per_sample_values.get(first_sample)):
            spec.per_sample_values[first_sample] = spec.value
            if spec.provenance is not None:
                spec.per_sample_provenance[first_sample] = spec.provenance
    spec.varies = varies


def fill_all_date_and_operator_fields(
    state: ExperimentState, operator_name: str
) -> tuple[int, int]:
    """Bulk quick-fill, one timestamp/name reused everywhere: every Date/Datetime field
    (Experiment Info and every process in the sequence) gets today's date in that key's
    own format (DATE_FIELD_FORMATS), every Operator field gets operator_name - including
    every sample's slot for a field already marked varying. Mirrors the per-field
    "Today"/"Me" quick-fill buttons' always-overwrite behavior (a deliberate bulk action,
    not a no-clobber autofill - same reasoning as populate_column_from_first). Returns
    (date_fields_filled, operator_fields_filled), counting DISTINCT FIELDS touched (not
    per-sample writes), for a simple status message."""
    now = datetime.now()
    date_fields_filled = 0
    operator_fields_filled = 0

    def _apply(spec: ProcessFieldSpec) -> None:
        nonlocal date_fields_filled, operator_fields_filled
        date_format = DATE_FIELD_FORMATS.get(spec.key)
        if date_format is not None:
            value = now.strftime(date_format)
            date_fields_filled += 1
        elif spec.key == "Operator":
            value = operator_name
            operator_fields_filled += 1
        else:
            return
        if spec.varies:
            for sample_number in state.sample_numbers():
                set_field_manual(spec, value, sample_number=sample_number)
        else:
            set_field_manual(spec, value)

    for spec in state.experiment_info_fields.values():
        _apply(spec)
    for process in state.process_sequence:
        for spec in process.field_specs.values():
            _apply(spec)

    return date_fields_filled, operator_fields_filled


def missing_critical_fields(state: ExperimentState) -> list[str]:
    """CRITICAL_EXPERIMENT_INFO_KEYS (Batch/Project_Name) that are still empty, in a
    fixed order - empty list if both are filled. See gui_components.create_finish_
    section, which hard-blocks Download/Upload/Download+Upload on a non-empty result."""
    missing = []
    for key in CRITICAL_EXPERIMENT_INFO_KEYS:
        spec = state.experiment_info_fields.get(key)
        if spec is None or not _is_filled(spec.value):
            missing.append(key)
    return missing


def set_field_required_for_progress(spec: ProcessFieldSpec, required: bool) -> None:
    """Toggle whether this field counts toward the completion bar / nudge review. Pure
    display-preference flag - never touches the field's value or provenance, and does
    not affect Excel generation (a "not required" field is still written to the output
    file if it has a value, same as any other field)."""
    spec.required_for_progress = required


# ---------------------------------------------------------------------------
# Excel header generation - reuses Excel_creator's sheet_experiment.py exactly, then
# reconstructs a column map by reading back the generated header instead of duplicating
# generate_steps_for_process (which is a nested function, not exported).
# ---------------------------------------------------------------------------


def process_sequence_to_dicts(state: ExperimentState) -> list[dict]:
    """Build the [{"process": ..., "config": {...}}, ...] shape sheet_experiment.py expects."""
    sequence = [{"process": "Experiment Info"}]
    for process in state.process_sequence:
        entry: dict = {"process": process.process_type}
        if process.config:
            entry["config"] = dict(process.config)
        sequence.append(entry)
    return sequence


def generate_header_workbook(state: ExperimentState) -> Workbook:
    """Row 1 (process labels) + row 2 (field labels) skeleton only - no sample data rows.
    Always called with is_testing=False; smart_databaser writes real data rows itself,
    never Excel_creator's fabricated is_testing row."""
    workbook = Workbook()
    add_experiment_sheet(workbook, process_sequence_to_dicts(state), is_testing=False)
    return workbook


def _parse_sequence_index(row1_label: str) -> int:
    if row1_label == "Experiment Info":
        return 0
    prefix = row1_label.split(":", 1)[0]
    return int(prefix)


def build_column_map(worksheet: Worksheet) -> dict[tuple[int, str], int]:
    """{(sequence_index, field_key): column_index}, read back from row 1 + row 2 rather than
    reimplementing sheet_experiment.py's column layout. Robust to header quirks such as a
    process block whose row 1 label wasn't merged across its columns (observed in the real
    20260603_Batch2028.xlsx) since it only depends on cell values, not merged ranges."""
    column_map: dict[tuple[int, str], int] = {}
    current_sequence_index: int | None = None
    for col in range(1, worksheet.max_column + 1):
        row1_value = worksheet.cell(row=1, column=col).value
        if row1_value is not None:
            current_sequence_index = _parse_sequence_index(row1_value)
        if current_sequence_index is None:
            continue
        field_key = worksheet.cell(row=2, column=col).value
        if field_key is None:
            continue
        column_map[(current_sequence_index, field_key)] = col
    return column_map


def sync_field_specs_from_columns(
    state: ExperimentState, column_map: dict[tuple[int, str], int]
) -> None:
    """Additive only: creates a ProcessFieldSpec for every column that doesn't have one
    yet. Never removes an existing spec (e.g. after reducing a solvent count), so
    already-filled values are never silently dropped. A newly-created spec's
    required_for_progress starts from is_field_required_by_default(process_type,
    field_key) (config/required_fields.json) rather than always True."""
    for sequence_index, field_key in column_map:
        if sequence_index == 0:
            bucket = state.experiment_info_fields
            process_type = "Experiment Info"
        else:
            bucket = state.get_process(sequence_index).field_specs
            process_type = state.get_process(sequence_index).process_type
        if field_key not in bucket:
            bucket[field_key] = ProcessFieldSpec(
                key=field_key,
                required_for_progress=is_field_required_by_default(process_type, field_key),
            )


def rebuild_field_specs(state: ExperimentState) -> dict[tuple[int, str], int]:
    """Regenerate the header workbook from the current process sequence/config, additively
    sync field_specs, and return the fresh column map. Call after any add/remove/
    config-change to the process sequence."""
    workbook = generate_header_workbook(state)
    worksheet = workbook.active
    column_map = build_column_map(worksheet)
    sync_field_specs_from_columns(state, column_map)
    return column_map


REQUIRED_FIELDS_CONFIG_PATH = Path(__file__).parent / "config" / "required_fields.json"


def load_required_field_exceptions(
    config_path: Path | None = None,
) -> tuple[set[str], dict[str, set[str]]]:
    """Loads config/required_fields.json: (global_exceptions, by_process_type). Every
    field is required_for_progress=True by default (see ProcessFieldSpec) - this file
    lists ONLY the exceptions, per the product ask ('Notes are never required, can this
    be per schema?'). global_exceptions apply to a field key regardless of process type
    (e.g. "Notes"); by_process_type[process_type] excepts a field only for that specific
    process type (e.g. a field that matters everywhere except one schema). Edit this file
    directly to change what counts toward the completion bar/nudge review - there is no
    in-app UI for this (the per-row checkbox was removed; required fields are now shown
    as a '*' next to the label instead, see _build_field_row in gui_components.py)."""
    path = config_path or REQUIRED_FIELDS_CONFIG_PATH
    with open(path, encoding="utf-8") as config_file:
        raw = json.load(config_file)
    global_exceptions = set(raw.get("global", []))
    by_process_type = {
        process_type: set(field_keys)
        for process_type, field_keys in raw.get("by_process_type", {}).items()
    }
    return global_exceptions, by_process_type


_REQUIRED_FIELD_GLOBAL_EXCEPTIONS, _REQUIRED_FIELD_EXCEPTIONS_BY_PROCESS_TYPE = (
    load_required_field_exceptions()
)


def is_field_required_by_default(process_type: str, field_key: str) -> bool:
    """True unless field_key is listed as an exception in config/required_fields.json,
    either globally or specifically for process_type - see
    load_required_field_exceptions. Used to set a newly-created ProcessFieldSpec's
    initial required_for_progress (sync_field_specs_from_columns) - a later manual change
    via set_field_required_for_progress always wins over this default."""
    if field_key in _REQUIRED_FIELD_GLOBAL_EXCEPTIONS:
        return False
    return field_key not in _REQUIRED_FIELD_EXCEPTIONS_BY_PROCESS_TYPE.get(process_type, set())


def clear_autofilled_value(spec: ProcessFieldSpec, sources: set[str]) -> None:
    """Clears value(s) whose provenance.source is in `sources`. Never touches a manually
    edited value - used to 'reset' prior autofill when a template/override is re-applied,
    per 'every autofilled field must always remain manually editable'."""
    if spec.varies:
        for sample_number in list(spec.per_sample_values):
            provenance = spec.per_sample_provenance.get(sample_number)
            if provenance is not None and provenance.source in sources:
                del spec.per_sample_values[sample_number]
                del spec.per_sample_provenance[sample_number]
        return
    if spec.provenance is not None and spec.provenance.source in sources:
        spec.value = None
        spec.provenance = None
        spec.is_outlier = False


def is_outlier(value: Any, distribution: list[float], k: float = 2.0) -> bool:
    """Flags `value` if more than k standard deviations from the mean of `distribution`.
    Needs >=2 points to be meaningful; k=2.0 is a starting default - tune after real
    feedback, same as the nudge count/strategy."""
    if not isinstance(value, int | float) or len(distribution) < 2:
        return False
    mean = statistics.mean(distribution)
    std = statistics.pstdev(distribution)
    if std == 0:
        return False
    return abs(float(value) - mean) > k * std
