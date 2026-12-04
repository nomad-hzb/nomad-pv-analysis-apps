"""What is left to fill in: sample variations, progress and the "fill this next" queue. No
widgets, no NOMAD calls. data_manager re-exports all of it."""

import logging
import re
from typing import Literal

from alias_config import resolve_progress_units
from excel_creator_modules import add_experiment_sheet
from experiment_state import (
    EXPERIMENT_INFO_COMPUTED_KEYS,
    ExperimentState,
    FieldProvenance,
    ProcessFieldSpec,
    ProcessInstance,
    _is_filled,
    build_column_map,
    clear_autofilled_value,
    set_field_manual,
)
from openpyxl import Workbook
from pydantic import BaseModel

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Varying-fields matrix + Variation column - experiment-wide (spans Experiment Info and
# every process), one checkbox per field ("this field varies"), matrix rows = samples
# (mothers; children always inherit). The Variation column is always freshly (re)computed
# from currently-checked fields, never autofilled/inherited, no-clobber into empty cells
# only - see the addendum in the task brief.
# ---------------------------------------------------------------------------


def iter_varying_fields(state: ExperimentState) -> list[tuple[str, ProcessFieldSpec]]:
    """(display_label, spec) for every field currently marked varies=True, in column
    order (Experiment Info first, then each process in sequence order). Excludes
    "Variation" itself, which is a computed output column, never a matrix input."""
    fields: list[tuple[str, ProcessFieldSpec]] = []
    for key, spec in state.experiment_info_fields.items():
        if key == "Variation":
            continue
        if spec.varies:
            fields.append((f"Experiment Info - {key}", spec))
    for process in state.process_sequence:
        for key, spec in process.field_specs.items():
            if spec.varies:
                fields.append((f"{process.sequence_index}: {process.process_type} - {key}", spec))
    return fields


_UNIT_BRACKET_RE = re.compile(r"\s*\[[^\]]*\]\s*")

_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _field_slug(field_key: str) -> str:
    """Short, stable slug for one field's name - e.g. 'Substrate temperature [°C]' ->
    'substrate-temperature', 'Solvent 1 name' -> 'solvent-1-name'. Strips a trailing
    bracketed unit, lowercases, and collapses everything else to hyphens. Deliberately
    mechanical (no hand-maintained per-field shortenings) so it never goes stale as
    fields are added."""
    without_unit = _UNIT_BRACKET_RE.sub("", field_key)
    return _SLUG_NON_ALNUM_RE.sub("-", without_unit.strip().lower()).strip("-")


def _variation_field_key(display_label: str) -> str:
    """iter_varying_fields() labels are always '<process label> - <field key>' - see its
    docstring (process labels never contain ' - ' themselves)."""
    _prefix, _sep, field_key = display_label.partition(" - ")
    return field_key or display_label


_VARIATION_PLACEHOLDER_RE = re.compile(r"\\(\d+)")


def render_variation_template(template: str, values: list) -> str:
    """Renders a custom Variation template like 'Den=\\1_Sol-\\2_SubTemp=\\3' -
    '\\N' (1-based, familiar regex-backreference syntax) is replaced by values[N-1] (the
    Nth varying field's value for this sample, in the same column order shown in the
    Varying Fields matrix). Not every varying column has to be referenced - the template
    only outputs what it references. If \\N's index is out of range, or that sample has
    no value for it, it's simply replaced with an empty string (per product decision:
    'if a column value is not used, then it is not used' - a template is never blocked
    from rendering just because one referenced field happens to be unfilled for one
    sample)."""

    def _substitute(match: re.Match) -> str:
        index = int(match.group(1)) - 1
        if 0 <= index < len(values) and _is_filled(values[index]):
            return str(values[index])
        return ""

    return _VARIATION_PLACEHOLDER_RE.sub(_substitute, template)


def compute_variation_label(
    state: ExperimentState, sample_number: int, delimiter: str = "_"
) -> str:
    """If state.variation_template is set, renders it via render_variation_template.
    Otherwise builds a self-describing Variation string from every checked-varying
    field's value for this sample, in column order - e.g. 'density-1_solvent-1-name-ipa'
    rather than a bare '1_ipa', so the Variation column reads sensibly without
    cross-referencing the process sequence. Each part is '<field-slug>-<value>' (see
    _field_slug), joined with delimiter."""
    varying_fields = iter_varying_fields(state)
    values = [spec.per_sample_values.get(sample_number) for _label, spec in varying_fields]
    if state.variation_template:
        return render_variation_template(state.variation_template, values)
    parts = []
    for (label, _spec), value in zip(varying_fields, values, strict=True):
        if not _is_filled(value):
            continue
        parts.append(f"{_field_slug(_variation_field_key(label))}-{value}")
    return delimiter.join(parts)


def apply_variation_template(state: ExperimentState, template: str | None) -> int:
    """Sets state.variation_template (None/blank reverts to the automatic field-slug
    label) and clears every "computed"-sourced per-sample Variation value (never a
    manually-typed one) so update_variation_column regenerates them under the new
    template - mirrors clear_autofilled_value's "re-picking a source discards only what
    that source itself previously wrote" pattern. Returns update_variation_column's
    written count. Caller (gui_components' VariationTemplatePanel) still needs to trigger
    its own refresh_all afterward, same as every other cross-widget state mutation."""
    state.variation_template = template.strip() if template and template.strip() else None
    variation_spec = state.experiment_info_fields.get("Variation")
    if variation_spec is not None:
        clear_autofilled_value(variation_spec, {"computed"})
    return update_variation_column(state)


def update_variation_column(state: ExperimentState, delimiter: str = "_") -> int:
    """No-clobber (re)computation of the Variation column for every sample - only writes
    into currently-empty per-sample slots. Returns how many slots were written.

    NOT called automatically after every matrix/field edit anymore (it used to be, from
    every panel's _notify_change) - product feedback was that this made the Variation
    column feel "buggy": since it's no-clobber, a sample's label was computed once (the
    slot became non-empty) and then silently stopped updating on every later edit to that
    same sample's other varying fields, which read as "only the first column I type into
    actually affects the Variation column." Now purely a plain, directly-editable matrix
    column (see VaryingFieldsMatrix's Variation cells) unless explicitly (re)computed via
    this function - wired to gui_components' "Auto-fill Variation" button
    (auto_fill_variation_column) and to apply_variation_template's custom-format Apply
    button, both explicit user actions."""
    variation_spec = state.experiment_info_fields.get("Variation")
    if variation_spec is None:
        return 0
    variation_spec.varies = True
    written = 0
    for sample_number in state.sample_numbers():
        if _is_filled(variation_spec.per_sample_values.get(sample_number)):
            continue
        label = compute_variation_label(state, sample_number, delimiter)
        if not label:
            continue
        variation_spec.per_sample_values[sample_number] = label
        variation_spec.per_sample_provenance[sample_number] = FieldProvenance(source="computed")
        written += 1
    return written


def auto_fill_variation_column(state: ExperimentState, delimiter: str = "_") -> int:
    """On-demand FULL recompute of the Variation column - powers gui_components'
    "Auto-fill Variation" button. First clears every "computed"-sourced value (never a
    manually-typed one - same discard-only-what-this-source-wrote pattern as
    apply_variation_template), then calls update_variation_column so every sample's
    label is freshly derived from its CURRENT varying-field values, not just the ones
    that happened to be empty. Returns how many slots were (re)written."""
    variation_spec = state.experiment_info_fields.get("Variation")
    if variation_spec is not None:
        clear_autofilled_value(variation_spec, {"computed"})
    return update_variation_column(state, delimiter)


def populate_column_from_first(spec: ProcessFieldSpec, sample_numbers: list[int]) -> int:
    """Copies the first sample's value (in `sample_numbers` order) into every other
    sample for this one field - powers the Varying Fields matrix's per-column "populate
    down" button, a time-saver for the common case where most samples share one value
    (e.g. every sample spun at "1000 rpm" except a couple of outliers) and typing it once
    then adjusting the few that differ is faster than typing it N times. Deliberately
    OVERWRITES every other sample's existing value - this is a one-shot bulk action the
    user explicitly triggers, not a no-clobber autofill. Forces spec.varies = True first
    (mirrors VaryingFieldsMatrix._on_variation_cell_change's own defensive forcing) so
    this is safe to call even on a field whose per-sample scope hasn't been touched yet.
    No-op (returns 0) if there's no first sample or its own value is still empty - nothing
    to copy yet."""
    if not sample_numbers:
        return 0
    spec.varies = True
    first_value = spec.per_sample_values.get(sample_numbers[0])
    if not _is_filled(first_value):
        return 0
    written = 0
    for sample_number in sample_numbers[1:]:
        set_field_manual(spec, first_value, sample_number=sample_number)
        written += 1
    return written


def relevant_field_keys_for_process(process: ProcessInstance) -> set[str]:
    """Field keys process.config CURRENTLY generates an Excel column for - i.e. what a
    fresh rebuild_field_specs() would sync today, reusing the same header-generation
    machinery rather than duplicating sheet_experiment.py's config-gating logic.

    sync_field_specs_from_columns is deliberately additive-only (a field_spec, once
    created, is never deleted - see its own docstring), so an optional block toggled on
    then off again (e.g. the "Vacuum Quenching" checkbox) leaves its field_specs sitting
    in process.field_specs forever: harmless for stored values (nothing is lost, and
    re-checking the box brings the old value straight back), but wrong for anything that
    iterates field_specs directly - it would still count/show fields the current config
    no longer has a column for. Callers that count or display fields (progress, nudge
    queue, ProcessFieldsPanel) should filter through this first; callers that only care
    about not losing data (Excel export's column_map, which is rebuilt from the live
    config at generation time anyway) don't need it."""
    workbook = Workbook()
    add_experiment_sheet(
        workbook,
        [
            {"process": "Experiment Info"},
            {"process": process.process_type, "config": dict(process.config)},
        ],
        is_testing=False,
    )
    column_map = build_column_map(workbook.active)
    return {field_key for (sequence_index, field_key) in column_map if sequence_index == 1}


def relevant_field_specs(process: ProcessInstance) -> dict[str, ProcessFieldSpec]:
    """process.field_specs filtered to keys relevant_field_keys_for_process still backs -
    see that function's docstring for why this filtering is needed."""
    relevant = relevant_field_keys_for_process(process)
    return {key: spec for key, spec in process.field_specs.items() if key in relevant}


# ---------------------------------------------------------------------------
# Material-gated progress bar. A process only counts toward the denominator if it is not
# material-gated, or is material-gated and has "Material name" filled - see
# ProcessInstance.counts_toward_progress(). Field-level counting is done in alias-grouped
# "progress units" (alias_config.resolve_progress_units) so config-dependent field
# renaming (e.g. single- vs multi-step Spin Coating rotation fields) doesn't double-count.
# Scoped to process_sequence only - Experiment Info fields are not counted (not mentioned
# in the material-gating spec, and typically filled at experiment setup, not per-process).
# ---------------------------------------------------------------------------


def compute_process_progress(
    process: ProcessInstance, alias_groups: list[dict] | None = None
) -> tuple[int, int]:
    """(filled_units, total_units) for one process, after alias-group merging. (0, 0) if
    the process is material-gated and has no material yet (excluded entirely, per the
    material-gating rule - matches the real NOMAD parser, which skips such processes).
    Fields with required_for_progress=False are dropped before unit resolution, so they
    never appear in the denominator OR numerator - the user-facing "this field doesn't
    matter" opt-out (see set_field_required_for_progress). Also excludes fields whose
    config-gated column no longer exists (see relevant_field_specs) - e.g. an optional
    checkbox (Vacuum Quenching, ...) that was checked then unchecked again, whose
    field_specs otherwise linger forever without this filter."""
    if not process.counts_toward_progress():
        return (0, 0)
    specs = relevant_field_specs(process)
    field_keys = [key for key, spec in specs.items() if spec.required_for_progress]
    units = resolve_progress_units(process.process_type, field_keys, alias_groups)
    filled = sum(1 for unit in units if any(specs[key].is_filled() for key in unit))
    return (filled, len(units))


def compute_experiment_progress(
    state: ExperimentState, alias_groups: list[dict] | None = None
) -> tuple[int, int]:
    """(filled_units, total_units) summed across every process in the sequence."""
    total_filled = 0
    total_units = 0
    for process in state.process_sequence:
        filled, total = compute_process_progress(process, alias_groups)
        total_filled += filled
        total_units += total
    return (total_filled, total_units)


def progress_band(filled: int, total: int) -> str:
    """Coarse completion band for ProgressBarWidget's color-coding: 'red' at 1/3 full or
    less, 'yellow' below 2/3, 'green' at 90% or more, 'blue' in between. An empty
    denominator (nothing counts toward progress yet) is treated as 'red'."""
    if total <= 0:
        return "red"
    ratio = filled / total
    if ratio <= 1 / 3:
        return "red"
    if ratio < 2 / 3:
        return "yellow"
    if ratio < 0.9:
        return "blue"
    return "green"


def compute_experiment_info_progress(state: ExperimentState) -> tuple[int, int]:
    """(filled, total) for state.experiment_info_fields, excluding computed-only keys
    (Variation/Nomad ID/Sample) and fields the user has marked required_for_progress=False
    - the same filter ExperimentInfoPanel uses to decide what it renders (plus the
    opt-out). Used to show a completion percentage next to the Experiment Info row's
    title."""
    relevant = [
        spec
        for key, spec in state.experiment_info_fields.items()
        if key not in EXPERIMENT_INFO_COMPUTED_KEYS and spec.required_for_progress
    ]
    filled = sum(1 for spec in relevant if spec.is_filled())
    return (filled, len(relevant))


# ---------------------------------------------------------------------------
# Nudge queue - guided popup flow prioritizing empty/unfilled fields over already-filled
# ones (replaces plain random spot-checking), ending with a summary of remaining gaps.
# Outlier flagging on filled values (ProcessFieldSpec.is_outlier, set during autofill
# above) still applies separately and is queued after the missing-field items.
#
# Scoped to non-varying fields only: a varying field's "value" is per-sample
# (per_sample_values), which doesn't map onto this queue's single-value edit widget: the
# VaryingFieldsMatrix is already the visible, editable surface for those. Unlike the
# progress bar, this queue does NOT exclude material-gated processes with an empty
# material field - the point of nudging is to help the user close exactly that kind of
# gap, not hide it because the progress bar isn't counting it yet.
# ---------------------------------------------------------------------------


class NudgeItem(BaseModel):
    sequence_index: int
    process_type: str
    field_key: str
    kind: Literal["missing", "outlier"]


def build_nudge_queue(state: ExperimentState, max_items: int | None = None) -> list[NudgeItem]:
    """Missing fields first, grouped by process with the worst gaps (most missing fields)
    first, then outlier-flagged filled fields in sequence order. max_items caps the total
    queue length (None = no cap) - kept as a parameter so the strategy is easy to retune,
    per the product owner's expectation that this gets tuned after real feedback. Fields
    with required_for_progress=False are skipped entirely - marking a field "not
    required" means don't nag about it either, not just don't count it. Also skips fields
    whose config-gated column no longer exists (see relevant_field_specs) - otherwise an
    unchecked optional block (Vacuum Quenching, ...) that was ever checked once would nag
    forever about a field the user can no longer even see."""
    processes_with_missing: list[tuple[ProcessInstance, list[str]]] = []
    for process in state.process_sequence:
        missing_keys = [
            key
            for key, spec in relevant_field_specs(process).items()
            if not spec.varies and not spec.is_filled() and spec.required_for_progress
        ]
        if missing_keys:
            processes_with_missing.append((process, missing_keys))
    processes_with_missing.sort(key=lambda pair: len(pair[1]), reverse=True)

    missing_items = [
        NudgeItem(
            sequence_index=process.sequence_index,
            process_type=process.process_type,
            field_key=field_key,
            kind="missing",
        )
        for process, missing_keys in processes_with_missing
        for field_key in missing_keys
    ]

    outlier_items = [
        NudgeItem(
            sequence_index=process.sequence_index,
            process_type=process.process_type,
            field_key=field_key,
            kind="outlier",
        )
        for process in state.process_sequence
        for field_key, spec in relevant_field_specs(process).items()
        if not spec.varies and spec.is_outlier and spec.is_filled() and spec.required_for_progress
    ]

    queue = missing_items + outlier_items
    return queue if max_items is None else queue[:max_items]


def build_missing_fields_summary(state: ExperimentState) -> list[tuple[ProcessInstance, int]]:
    """Every process that still has missing REQUIRED fields (varying or not - uses the
    same is_filled() the progress bar uses; excludes required_for_progress=False fields
    and config-gated-away fields, same as the progress bar - see relevant_field_specs),
    with a count of how many. Always the LAST popup shown in the nudge flow, regardless
    of queue length."""
    summary = []
    for process in state.process_sequence:
        missing_count = sum(
            1
            for spec in relevant_field_specs(process).values()
            if not spec.is_filled() and spec.required_for_progress
        )
        if missing_count:
            summary.append((process, missing_count))
    return summary
