# data_manager.py
# Zero widget imports. NOMAD live queries + session cache, autofill from existing batches and the
# upload. The experiment model, progress and workbook live in experiment_state,
# experiment_progress and experiment_workbook; import everything from here.

import copy
import logging
import re
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any, Literal

from experiment_progress import (  # noqa: F401 (re-exported)
    _SLUG_NON_ALNUM_RE,
    _UNIT_BRACKET_RE,
    _VARIATION_PLACEHOLDER_RE,
    NudgeItem,
    _field_slug,
    _variation_field_key,
    apply_variation_template,
    auto_fill_variation_column,
    build_missing_fields_summary,
    build_nudge_queue,
    compute_experiment_info_progress,
    compute_experiment_progress,
    compute_process_progress,
    compute_variation_label,
    iter_varying_fields,
    populate_column_from_first,
    progress_band,
    relevant_field_keys_for_process,
    relevant_field_specs,
    render_variation_template,
    update_variation_column,
)
from experiment_state import (  # noqa: F401 (re-exported)
    _REQUIRED_FIELD_EXCEPTIONS_BY_PROCESS_TYPE,
    _REQUIRED_FIELD_GLOBAL_EXCEPTIONS,
    BOOLEAN_CONFIG_FIELDS,
    BOOLEAN_CONFIG_PROBES,
    CONFIGURABLE_PROCESS_TYPES,
    CRITICAL_EXPERIMENT_INFO_KEYS,
    DATE_FIELD_FORMATS,
    DEFAULT_CONFIG_BY_PROCESS_TYPE,
    EXPERIMENT_INFO_COMPUTED_KEYS,
    EXPERIMENT_INFO_NEVER_AUTOFILLED,
    FORBIDDEN_VALUE_CHARACTERS,
    MATERIAL_FIELD_KEY,
    MATERIAL_GATED_PROCESS_TYPES,
    NUMERIC_CONFIG_FIELDS,
    QUENCHING_FIELD_KINDS,
    REQUIRED_FIELDS_CONFIG_PATH,
    ExperimentState,
    FieldProvenance,
    ProcessFieldSpec,
    ProcessInstance,
    SamplePlan,
    _is_filled,
    _parse_sequence_index,
    build_column_map,
    clear_autofilled_value,
    compute_sample_set_split,
    default_config_for,
    fill_all_date_and_operator_fields,
    find_forbidden_characters,
    generate_header_workbook,
    is_field_required_by_default,
    is_outlier,
    load_required_field_exceptions,
    missing_critical_fields,
    process_sequence_to_dicts,
    rebuild_field_specs,
    set_field_if_empty,
    set_field_manual,
    set_field_required_for_progress,
    set_field_varies,
    sync_field_specs_from_columns,
)
from experiment_workbook import (  # noqa: F401 (re-exported)
    PARENT_ID_COLUMN_KEY,
    _resolve_experiment_info_cell,
    _resolve_process_cell,
    append_parent_id_column,
    build_experiment_filename,
    compute_nomad_id,
    enumerate_sample_rows,
    generate_full_workbook,
    resolve_cell_value,
    subbatch_for_sample,
    workbook_to_bytes,
)

from hysprint_utils.api_calls import (
    get_all_uploads,
    get_batch_ids,
    get_entry_data,
    get_entryid,
    get_ids_in_batch,
    get_processing_steps,
    upload_raw_file_and_wait,
)
from hysprint_utils.process_specs import (
    ATMOSPHERIC_CONFIG_KEY,  # noqa: F401 (re-exported for gui_components)
    ATMOSPHERIC_FIELDS,
    AVAILABLE_PROCESSES,
    build_field_paths,
    build_field_value_multipliers,
    build_indexed_config_keys,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# NOMAD live value sourcing - session-scoped cache, per-process-type field mapping.
#
# The field paths themselves live in shared/hysprint_utils/process_specs.py, not here,
# specifically so unit_verified flags can be flipped and new process types/fields added
# without touching this module - see that module's docstring for the schema and the
# unit-verification caveat (the archive query returns no unit metadata, so numeric
# fields are copied unconverted until confirmed against the NOMAD web GUI).
# ---------------------------------------------------------------------------


def _get_path(data: Any, path: list) -> Any:
    current = data
    for key in path:
        if current is None:
            return None
        try:
            current = current[key] if isinstance(key, int) else current.get(key)
        except (IndexError, KeyError, TypeError):
            return None
    return current


def _get_path_any(data: Any, paths: list[list]) -> Any:
    """Tries each alternative path in order, returns the first non-None hit. Every
    loaded field entry is normalized to a list of paths (see
    process_specs.build_field_paths), even when only one applies, so this is the only
    path-resolution function callers need."""
    for path in paths:
        value = _get_path(data, path)
        if value is not None:
            return value
    return None


# Process-type -> {excel_field_key: (paths, unit_verified)}, built from
# shared/hysprint_utils/process_specs.py at import time. Extend by editing that module,
# not this one.
PROCESS_TYPE_FIELD_PATHS: dict[str, dict[str, tuple[list, bool]]] = build_field_paths()

# Process-type -> {config_key: excel_key_template}, built from process_specs.py
# alongside PROCESS_TYPE_FIELD_PATHS above - which indexed fields correspond to which
# process config count (e.g. Spin Coating's "solvents" config maps to the "Solvent {n}
# name" indexed field's config_key tag), used by infer_config_from_source_step to widen
# a target process's config to match what a source batch step actually has data for.
INDEXED_CONFIG_KEYS: dict[str, dict[str, str]] = build_indexed_config_keys()

# Process-type -> {excel_field_key: multiplier}, built from process_specs.py alongside
# PROCESS_TYPE_FIELD_PATHS above - for fields whose "multiply" entry corrects a
# confirmed unit mismatch between the archive's stored unit and this app's Excel column
# label (applied in fetch_process_field_values/preview_value_for_field - the raw
# archive value is multiplied before it's written or previewed). Example: Cleaning's
# shared CleaningTechnique.time quantity is declared unit='minute' in nomad-baseclasses
# (verified against baseclasses/material_processes_misc/cleaning.py), but this app's
# Excel columns for it ("Time {n} [s]", "UV-Ozone Time [s]", "Gas-Plasma Time [s]") are
# labeled seconds - so those entries carry "multiply": 60. Only add "multiply" once the
# unit mismatch is actually confirmed (not guessed) - same discipline as unit_verified.
FIELD_VALUE_MULTIPLIERS: dict[str, dict[str, float]] = build_field_value_multipliers()


def infer_config_from_source_step(process_type: str, step: dict) -> dict:
    """Best-effort config (solvents/solutes/spinsteps/... counts, plus optional
    antisolvent/gas-quenching/vacuum-quenching/GAVD blocks) inferred from what a source
    step actually has data for, so a target process autofilled from this step gets a
    field_spec slot for every value the source can supply, instead of silently dropping
    values beyond whatever the target happened to already be configured for (e.g. a
    source with 2 solvents but a target still configured for 1, or a source with real
    Anti solvent data but the target's "Antisolvent" checkbox still unchecked)."""
    field_paths = PROCESS_TYPE_FIELD_PATHS.get(process_type, {})
    inferred: dict[str, int] = {}
    for config_key, excel_key_template in INDEXED_CONFIG_KEYS.get(process_type, {}).items():
        count = 0
        n = 1
        # As far as the catalogue maps this group (its mapping_range), not a fixed 5.
        while (path_info := field_paths.get(excel_key_template.format(n=n))) is not None:
            if _get_path_any(step, path_info[0]) is not None:
                count = n
            n += 1
        if count:
            inferred[config_key] = count
    for config_key, _label, applicable_types in BOOLEAN_CONFIG_FIELDS:
        if process_type not in applicable_types:
            continue
        probes = BOOLEAN_CONFIG_PROBES.get(process_type, {}).get(config_key, ())
        for probe_key in probes:
            path_info = field_paths.get(probe_key)
            if path_info is not None and _get_path_any(step, path_info[0]) is not None:
                inferred[config_key] = True
                break
    # the atmospheric block applies to every real process; used when the step has such values
    if process_type != "Experiment Info":
        resolvers = _DERIVED_FIELDS.get(process_type, {})
        for atmospheric_key in ATMOSPHERIC_FIELDS:
            resolver = resolvers.get(atmospheric_key)
            path_info = field_paths.get(atmospheric_key)
            if (resolver is not None and resolver(step) is not None) or (
                path_info is not None and _get_path_any(step, path_info[0]) is not None
            ):
                inferred[ATMOSPHERIC_CONFIG_KEY] = True
                break
    return inferred


class NomadSessionCache:
    """Session-scoped, in-memory-only cache - never persisted to disk, never shared across
    sessions. Mirrors 0Global_analyzer's DataManager plain-dict-cache pattern; deliberately
    does NOT use hysprint_utils.api_calls.init_cache() (a requests_cache disk cache)."""

    def __init__(self) -> None:
        self._sample_ids_by_batch: dict[str, list[str]] = {}
        self._processing_steps_by_batch: dict[str, list[dict]] = {}
        self._experiment_info_source_by_batch: dict[str, dict | None] = {}
        self._batch_ids: list[str] | None = None
        self._uploads: list[dict] | None = None

    def clear(self) -> None:
        self._sample_ids_by_batch.clear()
        self._processing_steps_by_batch.clear()
        self._experiment_info_source_by_batch.clear()
        self._batch_ids = None
        self._uploads = None

    def get_batch_ids(self, url: str, token: str) -> list[str]:
        """Shared by every batch picker widget (whole-experiment template, each
        per-process override) so opening several pickers in one session costs one
        get_batch_ids() call, not one per picker."""
        if self._batch_ids is None:
            self._batch_ids = get_batch_ids(url, token)
        return self._batch_ids

    def get_uploads(self, url: str, token: str) -> list[dict]:
        """The user's own already-created NOMAD uploads, for the upload-target picker."""
        if self._uploads is None:
            self._uploads = get_all_uploads(url, token)
        return self._uploads

    def get_sample_ids(self, url: str, token: str, batch_id: str) -> list[str]:
        if batch_id not in self._sample_ids_by_batch:
            self._sample_ids_by_batch[batch_id] = get_ids_in_batch(url, token, [batch_id])
        return self._sample_ids_by_batch[batch_id]

    def get_processing_steps(self, url: str, token: str, batch_id: str) -> list[dict]:
        if batch_id not in self._processing_steps_by_batch:
            sample_ids = self.get_sample_ids(url, token, batch_id)
            self._processing_steps_by_batch[batch_id] = get_processing_steps(url, token, sample_ids)
        return self._processing_steps_by_batch[batch_id]

    def peek_processing_steps(self, batch_id: str) -> list[dict] | None:
        """Cache-only lookup (no network call) - returns None if this batch's steps have
        not been fetched yet this session. Used for live preview placeholders, which must
        never trigger a fetch merely by rendering a field row."""
        return self._processing_steps_by_batch.get(batch_id)

    def get_experiment_info_source(self, url: str, token: str, batch_id: str) -> dict | None:
        """See fetch_experiment_info_source - cached per batch since both the real
        autofill and the debug panel may ask for the same batch's source in one session."""
        if batch_id not in self._experiment_info_source_by_batch:
            self._experiment_info_source_by_batch[batch_id] = fetch_experiment_info_source(
                url, token, self, batch_id
            )
        return self._experiment_info_source_by_batch[batch_id]


_ARCHIVE_REFERENCE_RE = re.compile(r"archive/([^#]+)#")


def _entry_id_from_reference(reference: str) -> str | None:
    """Extracts the entry_id from an archive reference string, e.g.
    '../uploads/{upload_id}/archive/{entry_id}#/data' -> '{entry_id}' - verified live
    against real HySprint_Sample.substrate references on 2026-07-28."""
    match = _ARCHIVE_REFERENCE_RE.search(reference)
    return match.group(1) if match else None


def fetch_experiment_info_source(
    url: str, token: str, cache: NomadSessionCache, batch_id: str
) -> dict | None:
    """{"sample": <HySprint_Sample data>, "substrate": <HySprint_Substrate data>} for
    batch_id's first sample (same 'first occurrence wins' convention as
    fetch_process_field_values) - the archive source for Experiment Info fields that live
    on the sample/substrate entities rather than a process step (Substrate material,
    Sample area, Number of junctions, ...; see process_specs.py's "Experiment Info"
    entry). Two extra network hops beyond get_processing_steps: the sample's own entry
    data, then following its 'substrate' reference to that entry's own data. Returns None
    if the batch has no samples. Verified live against real batch
    'HZB_IJP_Green Ink_6_1' on 2026-07-28."""
    sample_ids = cache.get_sample_ids(url, token, batch_id)
    if not sample_ids:
        return None
    entry_id = get_entryid(url, token, sample_ids[0])
    sample_data = get_entry_data(url, token, entry_id)
    substrate_data: dict = {}
    substrate_ref = sample_data.get("substrate")
    if substrate_ref:
        substrate_entry_id = _entry_id_from_reference(substrate_ref)
        if substrate_entry_id:
            substrate_data = get_entry_data(url, token, substrate_entry_id)
    return {"sample": sample_data, "substrate": substrate_data}


def autofill_experiment_info_from_batch(
    state: ExperimentState, url: str, token: str, cache: NomadSessionCache, batch_id: str
) -> int:
    """Writes every mapped "Experiment Info" field found in batch_id's sample/substrate
    data via set_field_if_empty (no-clobber) - mirrors autofill_process_from_batch but
    sources from fetch_experiment_info_source instead of a process step. Skips every key
    in EXPERIMENT_INFO_NEVER_AUTOFILLED even if a mapping exists for it. Returns how many
    fields were actually written.

    Network/lookup failures here (e.g. a sample with no resolvable substrate reference)
    are caught and logged rather than raised - this is an incremental enhancement on top
    of the main per-process autofill loop in apply_whole_experiment_template, and
    shouldn't turn a working "Replicate Experiment" action into a hard failure just
    because this one extra sample/substrate fetch had a problem."""
    field_paths = PROCESS_TYPE_FIELD_PATHS.get("Experiment Info")
    if not field_paths:
        return 0
    try:
        source = cache.get_experiment_info_source(url, token, batch_id)
    except Exception:
        logger.warning(
            "Could not fetch Experiment Info source for batch %s", batch_id, exc_info=True
        )
        return 0
    if source is None:
        return 0
    written = 0
    for field_key, (paths, _unit_verified) in field_paths.items():
        if field_key in EXPERIMENT_INFO_NEVER_AUTOFILLED:
            continue
        spec = state.experiment_info_fields.get(field_key)
        if spec is None:
            continue
        value = _get_path_any(source, paths)
        if value is None:
            continue
        if spec.varies:
            continue  # the user fills a varying field per sample
        value = _apply_multiplier("Experiment Info", field_key, value)
        provenance = FieldProvenance(source="batch_template", source_batch_id=batch_id)
        if set_field_if_empty(spec, value, provenance):
            written += 1
    return written


# Real NOMAD archive 'method' strings that don't match this app's AVAILABLE_PROCESSES
# labels 1:1, verified against real batch HZB_JJ_1_A on 2026-07-15. Extend this (not the
# resolver function below) when a new mismatch is found.
_METHOD_ALIASES: dict[str, str] = {
    "Atomic Layer Deposition": "ALD",
    "Inkjet printing": "Inkjet Printing",
}

# m_def suffix for real archive steps whose 'method' is None (no method concept in that
# NOMAD schema class) - verified against real batch HZB_ThNa_1_1 on 2026-07-29: a "Generic
# Process" Excel section has no Method column at all, so NOMAD's own HySprint_Process
# entries never get a method value, and resolve_process_type's normal method-based lookup
# can never recognize them. Extend this (not resolve_process_type) for future None-method
# schema classes.
_M_DEF_PROCESS_TYPES: dict[str, str] = {
    "HySprint_Process": "Generic Process",
}


def _has_any_data(entries: Any) -> bool:
    return isinstance(entries, list) and any(
        isinstance(entry, dict) and any(_is_filled(v) for v in entry.values()) for entry in entries
    )


def resolve_process_type(step: dict) -> str | None:
    """Translates a source step's raw 'method' into this app's own AVAILABLE_PROCESSES
    label, so autofill/occurrence-listing/sequence-replication all agree on which app
    process type a given source step maps to. Returns None if unrecognized.

    Real mismatches verified against real batches: (1) simple renames, handled via
    _METHOD_ALIASES (e.g. real "Atomic Layer Deposition" vs this app's "ALD", or real
    "Inkjet printing" vs this app's "Inkjet Printing" - verified against HZB_ThNa_1_1 on
    2026-07-29); (2) a single real "Cleaning" step covers what this app models as two
    separate process types ("Cleaning O2-Plasma" / "Cleaning UV-Ozone") - disambiguated
    by which of cleaning_uv/cleaning_plasma actually has data on that step (both empty
    defaults to "Cleaning UV-Ozone", an arbitrary but documented choice; if both have
    data, UV-Ozone also wins, since Excel_creator can't represent 'both' as one process
    instance either); (3) a None 'method' (no method concept in that step's NOMAD schema
    class at all, e.g. "Generic Process" - its Excel section has no Method column, so
    real archive entries never get one) - resolved via _M_DEF_PROCESS_TYPES matching the
    step's 'm_def' suffix instead."""
    method = step.get("method")
    if method is None:
        m_def = step.get("m_def", "")
        for suffix, process_type in _M_DEF_PROCESS_TYPES.items():
            if m_def.endswith(suffix):
                return process_type
        return None
    if method in AVAILABLE_PROCESSES:
        return method
    if method in _METHOD_ALIASES:
        return _METHOD_ALIASES[method]
    if method == "Cleaning":
        uv_has_data = _has_any_data(step.get("cleaning_uv"))
        plasma_has_data = _has_any_data(step.get("cleaning_plasma"))
        if plasma_has_data and not uv_has_data:
            return "Cleaning O2-Plasma"
        return "Cleaning UV-Ozone"
    return None


def steps_for_process_type(steps: list[dict], process_type: str) -> list[dict]:
    """get_processing_steps() is already sorted by positon_in_experimental_plan; matches
    via resolve_process_type() rather than a raw 'method' comparison, since the archive's
    method string doesn't always match this app's process type labels 1:1. Returns EVERY
    matching raw step, including duplicate entries at the same sequence position (one per
    sample/variation-group sharing that step, e.g. 4 subbatches all annealed at position 3
    but with per-subbatch values) - correct for compute_field_distribution_for_occurrence's
    per-position statistics, WRONG for anything that needs to pick a single logical process
    instance by occurrence number (autofill/preview/config-widening) - see
    distinct_steps_for_process_type for that."""
    return [s for s in steps if resolve_process_type(s) == process_type]


def distinct_steps_for_process_type(steps: list[dict], process_type: str) -> list[dict]:
    """One representative raw step per distinct sequence position matching process_type,
    in position order (see _distinct_positions_in_order) - real bug fix, 2026-07-29:
    build_process_sequence_from_batch builds the TARGET sequence with exactly one
    ProcessInstance per distinct position, and occurrence_index_for_process counts how
    many processes of this type precede a given one IN THAT TARGET SEQUENCE - but every
    caller that turns that count into "the Nth step of this type in the SOURCE batch" was
    indexing into steps_for_process_type's raw (non-deduplicated) list instead, which
    still has one entry per sample/variation-group at a position. On a batch where an
    earlier same-type position has multiple samples (any batch using Subbatches - the
    normal case), this silently mis-sourced every later same-type occurrence from one of
    the earlier position's duplicate entries instead of its real target step - live
    reproduced on batch HZB_ThNa_1_1: the target sequence's 2nd/3rd Spin Coating
    (sourced from real archive positions 12/13, 5 solutes/5 solvents respectively) were
    silently sourced from position 11's duplicate entries instead (2 solutes/2 solvents
    each), so only the first 2 of 5 ever got a value - not a field-mapping gap, an
    occurrence-indexing bug. Fixed by giving every "pick one logical step by occurrence"
    caller (fetch_process_field_values, list_process_occurrences, preview_value_for_field,
    expand_process_config_for_source, compute_field_distribution_for_occurrence's target
    step resolution) this deduplicated view instead of the raw steps_for_process_type
    list, so occurrence N means the same thing everywhere: the Nth distinct sequence
    position of this type."""
    return _distinct_positions_in_order(steps_for_process_type(steps, process_type))


def _derive_evaporation_organic(step: dict) -> str | None:
    """Evaporation's 'Organic' Excel column (apps/Excel_creator/sheet_experiment.py's
    make_label("Organic", True) - a literal True/False value in the sheet) is never
    stored as its own archive attribute: NOMAD's map_evaporation() only uses it to choose
    which of organic_evaporation/inorganic_evaporation gets populated on the step (see
    this app's process_specs.py docstring) - 'co_evaporation' is an unrelated flag
    (Evaporation-vs-Co-Evaporation section choice, not Organic-vs-Inorganic). Recovers
    'True'/'False' - matching the Excel column's own literal spelling, not a Python bool,
    so it round-trips through ProcessFieldSpec/Excel generation like any other string
    field - from which list is actually non-empty on this step. Returns None if neither
    is populated (step has no evaporation data at all, or came from Co-Evaporation, whose
    perovskite_evaporation list this deliberately doesn't check)."""
    if step.get("organic_evaporation"):
        return "True"
    if step.get("inorganic_evaporation"):
        return "False"
    return None


def _process_parameter_value(step: dict, param_name: str) -> Any:
    """Generic Process's Excel columns (other than Notes/Name) don't get their own archive
    attribute at all: hysprint_batch_parser.py's map_generic_parameters() stores every one
    of them - confirmed live to include Room temperature/rel. humidity/the 6 GB
    oxygen-water-temperature columns, and oddly a redundant copy of Datetime/Operator too -
    as a flat process_parameters list of {'name': <Excel column>, 'value_number' |
    'value_string': <value>} instead. Searches that list by the Excel column's own string,
    returning whichever of value_number/value_string is present. Confirmed live against
    real batches HZB_ThNa_1_1 (populated) and HZB_QuNa_1_1 (left blank, correctly returns
    None) on 2026-07-29."""
    for param in step.get("process_parameters") or []:
        if param.get("name") == param_name:
            value = param.get("value_number")
            return value if value is not None else param.get("value_string")
    return None


def _generic_process_parameter_resolver(excel_key: str) -> Callable[[dict], Any]:
    return lambda step: _process_parameter_value(step, excel_key)


# Generic Process Excel columns with no fixed archive path - see _process_parameter_value.
_GENERIC_PROCESS_PARAMETER_KEYS = list(ATMOSPHERIC_FIELDS)

# Fields with no direct archive attribute of their own - computed from other fields on
# the same step instead of a process_specs.py path. Keep this small; only add an entry
# here once a plain path is confirmed impossible (see _derive_evaporation_organic).
_DERIVED_FIELDS: dict[str, dict[str, Callable[[dict], Any]]] = {
    "Evaporation": {"Organic": _derive_evaporation_organic},
    "Generic Process": {
        key: _generic_process_parameter_resolver(key) for key in _GENERIC_PROCESS_PARAMETER_KEYS
    },
}


def _apply_multiplier(process_type: str, field_key: str, value: Any) -> Any:
    """Applies FIELD_VALUE_MULTIPLIERS' confirmed unit-conversion factor, if any, to a
    raw archive value before it's written/previewed - see
    process_specs.build_field_value_multipliers."""
    multiplier = FIELD_VALUE_MULTIPLIERS.get(process_type, {}).get(field_key)
    if multiplier is not None and isinstance(value, int | float):
        return value * multiplier
    return value


def _step_quenching_kind(step: dict) -> str | None:
    """ "gas" or "vacuum" for the step's `quenching` section, None when it has none or cannot
    be told. The section's m_def names its class (GasQuenching..., VacuumQuenching); without
    one, fields only one kind has (gas, starting_delay / start_time) decide."""
    quenching = step.get("quenching")
    if not isinstance(quenching, dict):
        return None
    m_def = str(quenching.get("m_def") or "")
    if "Vacuum" in m_def:
        return "vacuum"
    if "Gas" in m_def:
        return "gas"
    if "gas" in quenching or "starting_delay" in quenching:
        return "gas"
    if "start_time" in quenching:
        return "vacuum"
    return None


def _field_applies_to_step(field_key: str, step: dict) -> bool:
    """False for a gas-only/vacuum-only quenching field when the step's quenching section is
    of the other kind (so a shared path like quenching.duration fills one block, not both)."""
    kind = QUENCHING_FIELD_KINDS.get(field_key)
    if kind is None:
        return True
    step_kind = _step_quenching_kind(step)
    return step_kind is None or step_kind == kind


def fetch_process_field_values(
    url: str,
    token: str,
    cache: NomadSessionCache,
    batch_id: str,
    process_type: str,
    occurrence: int = 0,
) -> tuple[dict[str, Any], str | None]:
    """Values for the `occurrence`-th step of process_type in the batch (0 = earliest
    position, matching sort order), plus the lab_id of its first referenced sample for
    provenance tagging. Returns ({}, None) if the batch has no matching step."""
    field_paths = PROCESS_TYPE_FIELD_PATHS.get(process_type)
    if not field_paths and process_type not in _DERIVED_FIELDS:
        return {}, None
    steps = distinct_steps_for_process_type(
        cache.get_processing_steps(url, token, batch_id), process_type
    )
    if occurrence >= len(steps):
        return {}, None
    step = steps[occurrence]
    values = {}
    for field_key, (paths, _unit_verified) in (field_paths or {}).items():
        if not _field_applies_to_step(field_key, step):
            continue
        value = _get_path_any(step, paths)
        if value is not None:
            values[field_key] = _apply_multiplier(process_type, field_key, value)
    for field_key, resolver in _DERIVED_FIELDS.get(process_type, {}).items():
        value = resolver(step)
        if value is not None:
            values[field_key] = value
    samples = step.get("samples") or []
    source_sample_id = samples[0]["lab_id"] if samples else None
    return values, source_sample_id


def list_process_occurrences(
    url: str, token: str, cache: NomadSessionCache, batch_id: str, process_type: str
) -> list[tuple[int, str]]:
    """(occurrence_index, label) for every DISTINCT sequence position of process_type in
    batch_id, in the same order autofill_process_from_batch's `occurrence` parameter
    indexes into. Label is the step's Material name when process_type has that field
    mapped (the material-gated process types), else a generic 'Occurrence N' fallback -
    lets the 'adopt from template batch' picker distinguish multiple same-type steps
    (e.g. several Spin Coating layers) by what they actually deposited. Uses
    distinct_steps_for_process_type, not the raw per-sample step list - a batch with
    Subbatches has one raw step per sample at each position, which would otherwise list
    the same logical step several times over before ever reaching a later, genuinely
    different occurrence."""
    steps = distinct_steps_for_process_type(
        cache.get_processing_steps(url, token, batch_id), process_type
    )
    material_path_info = PROCESS_TYPE_FIELD_PATHS.get(process_type, {}).get(MATERIAL_FIELD_KEY)
    occurrences = []
    for index, step in enumerate(steps):
        label = None
        if material_path_info is not None:
            material_value = _get_path_any(step, material_path_info[0])
            if material_value:
                label = str(material_value)
        occurrences.append((index, label or f"Occurrence {index + 1}"))
    return occurrences


def autofill_process_from_batch(
    process: ProcessInstance,
    url: str,
    token: str,
    cache: NomadSessionCache,
    batch_id: str,
    occurrence: int = 0,
    provenance_source: Literal["batch_template", "process_override"] = "batch_template",
) -> int:
    """Writes every mapped field found in the batch's matching process step via
    set_field_if_empty (no-clobber), and flags each written value as an outlier if it
    differs substantially from the field's historical distribution at the same
    experimental-plan position (see compute_field_distribution_for_occurrence) - this is
    what feeds the outlier-flagged half of the nudge queue and the provenance tag's red
    coloring in the GUI. Returns how many fields were actually written."""
    values, source_sample_id = fetch_process_field_values(
        url, token, cache, batch_id, process.process_type, occurrence
    )
    written = 0
    for field_key, value in values.items():
        spec = process.field_specs.get(field_key)
        if spec is None or spec.varies:
            continue  # a field marked "varies" is filled per sample, never by autofill
        provenance = FieldProvenance(
            source=provenance_source, source_batch_id=batch_id, source_sample_id=source_sample_id
        )
        if set_field_if_empty(spec, value, provenance):
            written += 1
            distribution = compute_field_distribution_for_occurrence(
                url,
                token,
                cache,
                batch_id,
                process.process_type,
                field_key,
                occurrence,
                exclude_occurrence=True,
            )
            spec.is_outlier = is_outlier(value, distribution)
    return written


def occurrence_index_for_process(state: ExperimentState, process: ProcessInstance) -> int:
    """How many processes of the same process_type precede this one in the sequence -
    used to source the Nth occurrence of that type from a template/override batch (e.g.
    the target sequence's 2nd Slot Die Coating sources from the batch's 2nd Slot Die
    Coating step, not always the first)."""
    count = 0
    for candidate in state.process_sequence:
        if candidate.sequence_index == process.sequence_index:
            return count
        if candidate.process_type == process.process_type:
            count += 1
    return count


def preview_value_for_field(
    state: ExperimentState, process: ProcessInstance, field_key: str, cache: NomadSessionCache
) -> Any:
    """Best-effort preview of what field_key WOULD become if re-autofilled from this
    process's active source batch (its override, else the whole-experiment template) -
    read from already-cached NOMAD data only, so it never triggers a network call just
    from rendering a field row. Returns None if there's no active source, its steps
    aren't cached yet, or the source has no value for this field. Purely a display hint
    (see gui_components' Text.placeholder usage) - never written via set_field_if_empty."""
    batch_id = process.source_override_batch_id or state.whole_experiment_template_batch_id
    if not batch_id:
        return None
    steps = cache.peek_processing_steps(batch_id)
    if steps is None:
        return None
    path_info = PROCESS_TYPE_FIELD_PATHS.get(process.process_type, {}).get(field_key)
    if path_info is None:
        return None
    matching = distinct_steps_for_process_type(steps, process.process_type)
    occurrence = occurrence_index_for_process(state, process)
    if occurrence >= len(matching):
        return None
    if not _field_applies_to_step(field_key, matching[occurrence]):
        return None
    value = _get_path_any(matching[occurrence], path_info[0])
    if value is None:
        return None
    return _apply_multiplier(process.process_type, field_key, value)


# ---------------------------------------------------------------------------
# Field-mapping debug report - powers the in-app "Debug: Batch Field Mapping" panel.
# Answers "what does this app actually take from a real batch, and what's left over on
# the raw archive step that no mapping claims" directly against real data, instead of
# guessing from process_specs.py alone (which only shows what's configured, not what
# the archive actually contains for a specific real step). Read-only: never writes into
# ExperimentState.
# ---------------------------------------------------------------------------


def _flatten_leaf_paths(data: Any, prefix: list) -> list[tuple[list, Any]]:
    """[(path, value), ...] for every non-empty scalar leaf reachable from data, with path
    as a list of str/int segments in the exact same format process_specs.py's own
    'path'/'path_template' entries use - so a raw archive field can be directly compared
    against configured mapping paths by value equality, not string matching."""
    leaves: list[tuple[list, Any]] = []
    if isinstance(data, dict):
        for key, value in data.items():
            leaves.extend(_flatten_leaf_paths(value, [*prefix, key]))
    elif isinstance(data, list):
        for index, item in enumerate(data):
            leaves.extend(_flatten_leaf_paths(item, [*prefix, index]))
    elif _is_filled(data):
        leaves.append((prefix, data))
    return leaves


def _path_to_label(path: list) -> str:
    parts: list[str] = []
    for segment in path:
        if isinstance(segment, int):
            parts[-1] = f"{parts[-1]}[{segment}]"
        else:
            parts.append(str(segment))
    return ".".join(parts)


def build_field_mapping_debug_report(process_type: str, raw_source: dict) -> dict:
    """For one real archive step/source dict (a processing step for a real process type,
    or the {"sample":..., "substrate":...} dict for "Experiment Info" - see
    fetch_experiment_info_source), returns:
    {"mapped": [{"excel_key", "value", "unit_verified", "paths"}, ...],
     "ignored": [{"path", "value"}, ...]}
    "mapped" covers EVERY configured process_specs.py entry for process_type,
    including ones with no match on this particular step (value=None) - unlike
    fetch_process_field_values, which only returns fields it actually found. Values have
    any configured "multiply" conversion already applied (see _apply_multiplier), so what
    this reports matches what autofill would actually write, not the raw archive number.
    "ignored" is every raw leaf field on raw_source not claimed by any configured path -
    real gaps (mismatched process-type disambiguation, genuinely unmapped fields, config
    ranges too narrow for this step's actual data) show up here directly. Also includes
    any process_type entries from _DERIVED_FIELDS (fields with no single archive path -
    computed from other fields on the step instead), tagged with a placeholder paths
    value rather than a real archive path."""
    field_paths = PROCESS_TYPE_FIELD_PATHS.get(process_type, {})
    mapped_rows = []
    claimed_paths: set[tuple] = set()
    for excel_key, (paths, unit_verified) in field_paths.items():
        value = _get_path_any(raw_source, paths)
        if value is not None:
            value = _apply_multiplier(process_type, excel_key, value)
        mapped_rows.append(
            {
                "excel_key": excel_key,
                "value": value,
                "unit_verified": unit_verified,
                "paths": [_path_to_label(path) for path in paths],
            }
        )
        for path in paths:
            claimed_paths.add(tuple(path))

    for excel_key, resolver in _DERIVED_FIELDS.get(process_type, {}).items():
        mapped_rows.append(
            {
                "excel_key": excel_key,
                "value": resolver(raw_source),
                "unit_verified": True,
                "paths": ["<derived, see _DERIVED_FIELDS>"],
            }
        )

    ignored_rows = [
        {"path": _path_to_label(path), "value": value}
        for path, value in _flatten_leaf_paths(raw_source, [])
        if tuple(path) not in claimed_paths
    ]
    return {"mapped": mapped_rows, "ignored": ignored_rows}


def expand_process_config_for_source(
    state: ExperimentState,
    process: ProcessInstance,
    url: str,
    token: str,
    cache: NomadSessionCache,
    batch_id: str,
    occurrence: int,
) -> None:
    """Widens process.config (solvents/solutes/spinsteps/... counts) to at least cover
    what the source batch's matching step actually has data for, then regenerates
    field_specs (additive only, see rebuild_field_specs) so autofill_process_from_batch
    has a slot to write every value the source can supply. Never shrinks an
    already-larger config. No-op if the occurrence doesn't exist in the source batch."""
    all_steps = cache.get_processing_steps(url, token, batch_id)
    steps = distinct_steps_for_process_type(all_steps, process.process_type)
    if occurrence >= len(steps):
        return
    inferred = infer_config_from_source_step(process.process_type, steps[occurrence])
    changed = False
    for key, count in inferred.items():
        if count > process.config.get(key, 0):
            process.config[key] = count
            changed = True
    if changed:
        rebuild_field_specs(state)


def _distinct_positions_in_order(steps: list[dict]) -> list[dict]:
    """One representative step per distinct positon_in_experimental_plan, in the order
    they first appear (get_processing_steps is already sorted by position) - collapses
    the per-sample/per-variation-group duplicate entries get_processing_steps returns for
    the same logical sequence step (e.g. several samples annealed at different
    temperatures but at the same sequence position) down to one, taking the first-listed
    entry (matches 'if there are variations, always grab the first value')."""
    seen_positions: set = set()
    representatives = []
    for step in steps:
        position = step.get("positon_in_experimental_plan")
        if position in seen_positions:
            continue
        seen_positions.add(position)
        representatives.append(step)
    return representatives


def build_process_sequence_from_batch(
    url: str, token: str, cache: NomadSessionCache, batch_id: str
) -> list[ProcessInstance]:
    """One ProcessInstance per distinct sequence position in batch_id (see
    _distinct_positions_in_order), in position order, each with its config sized to match
    what that step actually has data for (infer_config_from_source_step). Powers "Copy
    Values From Batch": the whole-experiment template replicates the source batch's own
    process sequence shape, not just fills values into whatever the user already built.
    Steps whose method isn't a process type this app models (AVAILABLE_PROCESSES) are
    skipped defensively - real archive data could contain types not covered here yet."""
    steps = _distinct_positions_in_order(cache.get_processing_steps(url, token, batch_id))
    sequence: list[ProcessInstance] = []
    for step in steps:
        process_type = resolve_process_type(step)
        if process_type is None or process_type == "Experiment Info":
            continue
        config = default_config_for(process_type)
        for key, count in infer_config_from_source_step(process_type, step).items():
            config[key] = max(config.get(key, 0), count)
        sequence.append(
            ProcessInstance(
                process_type=process_type, sequence_index=len(sequence) + 1, config=config
            )
        )
    return sequence


@contextmanager
def _undo_state_on_error(state: ExperimentState, process: "ProcessInstance | None" = None):
    """If the block raises, put the state back as it was before it started (the process
    sequence, the Experiment Info fields, the template marker and, when given, the one
    process being changed), so a failed Replicate/Adopt does not leave a half-replaced
    experiment behind."""
    sequence = list(state.process_sequence)
    info = copy.deepcopy(state.experiment_info_fields)
    template = state.whole_experiment_template_batch_id
    process_before = copy.deepcopy(process) if process is not None else None
    try:
        yield
    except BaseException:
        state.process_sequence = sequence
        state.experiment_info_fields = info
        state.whole_experiment_template_batch_id = template
        if process is not None and process_before is not None:
            for name in type(process).model_fields:
                setattr(process, name, getattr(process_before, name))
        raise


def apply_whole_experiment_template(
    state: ExperimentState,
    url: str,
    token: str,
    cache: NomadSessionCache,
    batch_id: str,
    progress_callback=None,
) -> dict[int, int]:
    """Whole-experiment template scope: REPLACES the entire process sequence with one
    mirroring batch_id's own steps (see build_process_sequence_from_batch - one process
    per distinct sequence position, config sized to the source's actual data), then
    autofills every process from that same batch. This is a product decision, not an
    accident: replicating a whole experiment (a batch with 10 steps becomes a 10-step
    sequence), not just filling values into whatever the user had already built - so any
    processes/overrides/manual edits the user had before picking a template are
    discarded, same as re-picking a different template batch. Also autofills "Experiment
    Info" fields (Substrate material, Sample area, ...) from the same batch - see
    autofill_experiment_info_from_batch - except Date/Project_Name/Batch/Subbatch, which
    are never touched (EXPERIMENT_INFO_NEVER_AUTOFILLED).

    `progress_callback`, if given, is called as progress_callback(done, total) after each
    process is autofilled - this is the only widget-adjacent hook in this module (still
    zero widget imports: it's a plain callable, e.g. gui_components wires it to a
    FloatProgress). This step is genuinely slow (one or more real HTTP calls per process,
    unlike a single-process override), so the caller can show real incremental progress
    instead of one static "working" message for the whole operation.

    Returns {sequence_index: fields_written} for every process that got at least one
    field written."""
    with _undo_state_on_error(state):
        state.process_sequence = build_process_sequence_from_batch(url, token, cache, batch_id)
        rebuild_field_specs(state)
        written_by_process: dict[int, int] = {}
        total = len(state.process_sequence)
        for done, process in enumerate(state.process_sequence, start=1):
            occurrence = occurrence_index_for_process(state, process)
            written = autofill_process_from_batch(
                process, url, token, cache, batch_id, occurrence, provenance_source="batch_template"
            )
            if written:
                written_by_process[process.sequence_index] = written
            if progress_callback is not None:
                progress_callback(done, total)
        autofill_experiment_info_from_batch(state, url, token, cache, batch_id)
        state.whole_experiment_template_batch_id = batch_id
    return written_by_process


def apply_process_override(
    state: ExperimentState,
    process: ProcessInstance,
    url: str,
    token: str,
    cache: NomadSessionCache,
    batch_id: str,
    occurrence: int | None = None,
) -> int:
    """Per-process override scope: clears this process's prior autofill (whole-template or
    a previous override - never manual edits) and refills from the new batch. Only this
    one process is touched; everything else stays tied to the whole-experiment template.

    `occurrence` defaults to this process's positional occurrence within the target
    sequence (occurrence_index_for_process); pass it explicitly to instead adopt a
    specific occurrence the user picked by hand (e.g. by material name, see
    list_process_occurrences) from a batch with multiple same-type steps.

    Before autofilling, widens this process's config to match how much data the source
    occurrence actually has (see expand_process_config_for_source) - otherwise values
    beyond the target's current config count (e.g. a 2nd solvent) would be silently
    dropped since there'd be no field_spec slot to write them into."""
    with _undo_state_on_error(state, process):
        for spec in process.field_specs.values():
            clear_autofilled_value(spec, {"batch_template", "process_override"})
        if occurrence is None:
            occurrence = occurrence_index_for_process(state, process)
        expand_process_config_for_source(state, process, url, token, cache, batch_id, occurrence)
        written = autofill_process_from_batch(
            process, url, token, cache, batch_id, occurrence, provenance_source="process_override"
        )
        process.source_override_batch_id = batch_id
    return written


def clear_process_override(state: ExperimentState, process: ProcessInstance) -> None:
    """Removes the override: process_override-sourced values are cleared (never manual
    edits) and the process becomes tied to the whole-experiment template again. Does NOT
    automatically re-autofill from the whole template - call apply_whole_experiment_template
    again (or leave the now-empty fields for the next nudge pass) if that's desired."""
    for spec in process.field_specs.values():
        clear_autofilled_value(spec, {"process_override"})
    process.source_override_batch_id = None


def compute_field_distribution_for_occurrence(
    url: str,
    token: str,
    cache: NomadSessionCache,
    batch_id: str,
    process_type: str,
    field_key: str,
    occurrence: int = 0,
    exclude_occurrence: bool = False,
) -> list[float]:
    """Numeric values of field_key across every step sharing the SAME experimental-plan
    position as the given occurrence (i.e. across the real "variations" NOMAD recorded at
    that position - see the real file's per-Variation-group solvent ratios), not across
    every occurrence of process_type in the whole sequence.

    exclude_occurrence=True drops the occurrence's own step from the returned values -
    use this when testing whether THAT value is an outlier relative to the others.
    Including it (the default) suffers from statistical masking: with a self-inclusive
    population stdev and few points, one extreme value inflates its own stdev enough that
    it can never exceed a fixed z-score threshold (for n<=5 points the maximum possible
    self-inclusive z-score is under 2 regardless of how extreme the value is) - so
    is_outlier() would silently never fire on small, realistic sample counts."""
    field_paths = PROCESS_TYPE_FIELD_PATHS.get(process_type, {})
    path_info = field_paths.get(field_key)
    if path_info is None:
        return []
    paths, _ = path_info
    all_steps = cache.get_processing_steps(url, token, batch_id)
    distinct_steps = distinct_steps_for_process_type(all_steps, process_type)
    if occurrence >= len(distinct_steps):
        return []
    target_step = distinct_steps[occurrence]
    target_position = target_step.get("positon_in_experimental_plan")
    # Deliberately the RAW (non-deduplicated) list here, not distinct_steps - this
    # function wants every sample/variation-group sharing target_position, which is
    # exactly what distinct_steps_for_process_type collapses away.
    steps = steps_for_process_type(all_steps, process_type)
    values = []
    for step in steps:
        if step.get("positon_in_experimental_plan") != target_position:
            continue
        if exclude_occurrence and step is target_step:
            continue
        value = _get_path_any(step, paths)
        if isinstance(value, int | float):
            values.append(float(value))
    return values


# ---------------------------------------------------------------------------
# Upload mechanism - distinct decision point, per the plan: pushes the generated Excel's
# raw bytes into a user-selected, already-existing NOMAD upload (the manual "create the
# upload in the NOMAD web GUI first" step is kept - this app never auto-creates an
# upload). Adapted from File_Uploader.gui_components.upload_files_for_samples /
# _process_upload (apps/File_Uploader/gui_components.py:506-609), but: a single file (no
# zip - one experiment Excel, not per-sample files), the correct content-type
# (File_Uploader hardcodes "application/json" for its zip - a pre-existing quirk not
# carried over here), and explicit raise_for_status() on every call (File_Uploader's
# _process_upload has none, so a failed process/poll call there fails silently or hangs -
# not carried over either). The target upload_id comes from
# hysprint_utils.api_calls.get_all_uploads (via NomadSessionCache.get_uploads), not from
# an existing sample lookup like File_Uploader's get_nomad_ids_of_entry.
#
# MUST be live-verified against a disposable test upload (see
# tests/live/test_smart_databaser_upload.py) before this is trusted against a real
# upload - it has not been exercised against the real API as of this writing.
# ---------------------------------------------------------------------------

UPLOAD_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def upload_experiment_excel(
    url: str,
    token: str,
    upload_id: str,
    filename: str,
    excel_bytes: bytes,
    poll_interval_seconds: float = 2.0,
    max_poll_seconds: float = 120.0,
) -> None:
    """PUTs the Excel into upload_id and waits for NOMAD to process it (the shared
    hysprint_utils.api_calls.upload_raw_file_and_wait). Raises requests.HTTPError if the PUT
    fails, RuntimeError if NOMAD reports the processing as failed and TimeoutError if it does not
    finish within max_poll_seconds.

    The explicit /action/process request after the PUT is tolerated to fail: live-reported
    (2026-07-31, real upload Ng0kIOldQIiUr_OOvgsf3Q) that it can return 400 although the upload
    finishes processing normally, because the PUT already starts processing on this NOMAD version.
    The poll is the source of truth."""
    upload_raw_file_and_wait(
        url,
        token,
        upload_id,
        filename,
        excel_bytes,
        UPLOAD_MIME_TYPE,
        poll_interval=poll_interval_seconds,
        max_wait=max_poll_seconds,
    )
