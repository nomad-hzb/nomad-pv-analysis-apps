"""
Data Manager Module

Handles all data loading, filtering, merging, and parameter management for the
Sample Data Explorer. This module acts as the central data hub, coordinating
between the NOMAD API and the visualization components.

Key Responsibilities:
    - Load metadata and results from NOMAD OASIS
    - Filter data by material, layer type, and process step
    - Merge multiple data sources for plotting
    - Generate parameter summaries
    - Manage "Material Type" special parameter

Classes:
    DataManager: Central data management controller

Author: HySprint Team
"""

import io
import logging
import operator
from typing import ClassVar, Dict, List, Optional, Tuple

import pandas as pd
from data_loader import HySprintDataLoader
from pydantic import BaseModel, ValidationError, field_validator
from utils import ProcessStepManager
from utils import get_material_column as _get_material_column

from hysprint_utils.api_calls import get_all_eqe

logger = logging.getLogger(__name__)

_ROW_FILTER_OPS = {
    ">=": operator.ge,
    ">": operator.gt,
    "<=": operator.le,
    "<": operator.lt,
    "==": operator.eq,
    "!=": operator.ne,
}

RESULTS_AGGREGATION_METHODS = {"Mean": "mean", "Median": "median", "Max": "max"}

# Every result schema the app loads (keys of data_manager.current_results) and the
# short label used to group its columns in the Analysis Data tab's Results tree.
RESULT_TYPE_LABELS = {
    "jv_measurement": "JV",
    "eqe_measurement": "EQE",
    "mpp_tracking": "MPP Tracking",
    "simple_mpp_tracking": "Simple MPP Tracking",
    "pl_measurement": "PL",
    "trpl_measurement": "TRPL",
    "abspl_measurement": "AbsPL",
    "pl_imaging": "PL Imaging",
    "sem": "SEM",
    "uvvis_measurement": "UV-Vis",
    "pes": "PES",
    "cyclic_voltammetry": "Cyclic Voltammetry",
    "eis": "EIS",
    "trspv_measurement": "trSPV",
    "nmr": "NMR",
    "xrd": "XRD",
}


# Suffix shown in the Plotting tab's parameter lists ("efficiency (JV)"). Differs from
# result_type_label for the MPP types; kept as the one definition both the lists and
# DataManager.resolve_result_column use.
_PLOT_SUFFIXES = {
    "jv_measurement": "JV",
    "eqe_measurement": "EQE",
    "mpp_tracking": "MPP",
    "simple_mpp_tracking": "Simple MPP",
    "pl_measurement": "PL",
    "trpl_measurement": "TRPL",
    "abspl_measurement": "AbsPL",
}


def plot_suffix(result_type: str) -> str:
    """Suffix of a result type in the Plotting tab's parameter names, e.g. 'JV'."""
    return _PLOT_SUFFIXES.get(result_type, result_type.replace("_measurement", "").upper())


MPP_RESULT_TYPES = ("mpp_tracking", "simple_mpp_tracking")


def _is_scalar(value) -> bool:
    return isinstance(value, (int, float, str, bool))


def mpp_result_rows(measurement_data: dict, top_level_fields: List[str]) -> List[dict]:
    """The rows one MPP (maximum power point tracking) entry contributes to the results table.

    The figures of merit the MPPT_Analysis app writes back (T80, T95, Ts80, Ts95,
    initial_stabilization_time, PCE_after_1000_h, lifetime_energy_yield, power densities, fit
    method and R^2...) live in the entry's `results` list, and the measurement duration in
    `properties`; only `properties` used to be read, so the table held just `time`. One row per
    `results` item carries every scalar of it, plus the scalar `properties` and the entry's
    top-level fields. The `fit_parameters` bag ({name, value, unit, error} items, a different set
    per fit model) becomes `fit_<name>` / `fit_<name>_error` columns. Arrays (the measured and
    fitted curves) are not columns. An entry that was never fitted still gives one row, with
    just its properties."""
    base = {k: v for k, v in (measurement_data.get("properties") or {}).items() if _is_scalar(v)}
    for field in top_level_fields:
        if field in measurement_data and field not in base:
            base[field] = measurement_data[field]
    results = measurement_data.get("results")
    if isinstance(results, dict):
        results = [results]
    if not results:
        return [base]
    rows = []
    for result in results:
        if not isinstance(result, dict):
            continue
        row = dict(base)
        for key, value in result.items():
            if key == "fit_parameters" and isinstance(value, list):
                for parameter in value:
                    if isinstance(parameter, dict) and parameter.get("name"):
                        name = f"fit_{parameter['name']}"
                        row[name] = parameter.get("value")
                        if parameter.get("error") is not None:
                            row[f"{name}_error"] = parameter["error"]
            elif _is_scalar(value):
                row[key] = value
        rows.append(row)
    return rows or [base]


def result_type_label(result_type: str) -> str:
    """Display label of a result schema key, e.g. 'mpp_tracking' -> 'MPP Tracking'."""
    return RESULT_TYPE_LABELS.get(result_type, result_type.replace("_measurement", "").upper())


def process_type_label(metadata_type: str) -> str:
    """Display label of a process metadata key, e.g. 'spin_coating' -> 'Spin Coating'."""
    words = metadata_type.split("_")
    return " ".join(w.upper() if w in {"ald", "pl", "uv"} else w.capitalize() for w in words)


def merged_result_column_names(
    left_columns, right_columns, result_type: str, key: str = "sample_id"
) -> dict:
    """Names the columns of the right frame get after
    pd.merge(left, right, on=key, suffixes=("", f"_{result_type}")): a column
    that also exists on the left gets the suffix, the rest keep their name.
    Returns {name in right frame: name in merged frame}."""
    overlap = (set(left_columns) & set(right_columns)) - {key}
    return {c: (f"{c}_{result_type}" if c in overlap else c) for c in right_columns if c != key}


def variation_warning(df: pd.DataFrame, columns: List[str], min_unique: int = 6) -> List[str]:
    """Return the subset of `columns` with fewer than min_unique distinct non-null
    values in df. Advisory only - never blocks a correlation/RF/BO computation,
    just flags columns unlikely to carry a useful signal."""
    return [col for col in columns if col in df.columns and df[col].dropna().nunique() < min_unique]


def parse_uploaded_analysis_csv(csv_bytes: bytes) -> pd.DataFrame:
    """Parse a user-uploaded CSV, in the Analysis Data tab's own "Download CSV"
    format, into a flat dataframe that can replace the batch-loaded analysis
    dataset (issue #40) - lets Correlations/Random Forest/Bayesian Optimization
    run on data that never came from a NOMAD batch load.

    A missing sample_id column is generated (row_1, row_2, ...) so downstream
    per-sample logic (row filters, sample exclusion) still has something to
    key on - the exported format doesn't require one to be present.
    """
    df = pd.read_csv(io.BytesIO(csv_bytes))
    df.columns = [c.strip() if isinstance(c, str) else c for c in df.columns]
    if "sample_id" not in df.columns:
        df.insert(0, "sample_id", [f"row_{i + 1}" for i in range(len(df))])
    # Always text: sample exclusion matches on checkbox descriptions (strings),
    # and a numeric id must never be picked up as a numeric feature.
    df["sample_id"] = df["sample_id"].astype(str)
    return df


def uploaded_numeric_columns(df: pd.DataFrame) -> List[str]:
    """Numeric columns of an uploaded CSV that can feed the analysis tabs: at
    least two distinct values, and not sample_id (which may itself be numeric)."""
    return [
        col
        for col in df.select_dtypes(include="number").columns
        if col != "sample_id" and df[col].dropna().nunique() > 1
    ]


# Header prefixes marking a column's role in the Analysis Data preview and its CSV
# export, read back by split_column_roles so an exported CSV re-uploads with its
# results and process parameters intact.
RESULT_COLUMN_PREFIX = "result: "
PROCESS_COLUMN_PREFIX = "process: "

MISSING_VALUE_MODES = {
    "Keep as missing": "keep",
    "Process parameters -> 0": "process",
    "All columns -> 0": "all",
}


def label_column_roles(
    df: pd.DataFrame, results_cols: List[str], process_cols: List[str]
) -> pd.DataFrame:
    """df with every result column renamed "result: <name>" and every process
    column "process: <name>"; other columns (sample_id, ...) keep their name."""
    renames = {c: f"{RESULT_COLUMN_PREFIX}{c}" for c in results_cols if c in df.columns}
    renames.update({c: f"{PROCESS_COLUMN_PREFIX}{c}" for c in process_cols if c in df.columns})
    return df.rename(columns=renames)


def split_column_roles(df: pd.DataFrame) -> Tuple[pd.DataFrame, List[str], List[str]]:
    """Undo label_column_roles on an uploaded CSV: strip the role prefixes and
    return (df, result columns, process columns), the names already stripped.
    A prefix is kept when stripping it would collide with another column."""
    renames, results, process = {}, [], []
    taken = set(df.columns)
    for col in df.columns:
        for prefix, roles in (
            (RESULT_COLUMN_PREFIX, results),
            (PROCESS_COLUMN_PREFIX, process),
        ):
            if isinstance(col, str) and col.startswith(prefix):
                name = col[len(prefix) :]
                if name and name not in taken:
                    renames[col] = name
                    taken.add(name)
                    roles.append(name)
                else:
                    roles.append(col)
                break
    return df.rename(columns=renames), results, process


def fill_missing_with_zero(df: pd.DataFrame, columns: List[str]) -> Tuple[pd.DataFrame, int]:
    """Replace NaN with 0 in the numeric `columns` of df (others are left alone,
    so sample_id and text columns never get a 0). Returns (df, values filled)."""
    numeric = [c for c in columns if c in df.columns and pd.api.types.is_numeric_dtype(df[c])]
    if not numeric:
        return df, 0
    n_filled = int(df[numeric].isna().sum().sum())
    if not n_filled:
        return df, 0
    filled = df.copy()
    filled[numeric] = filled[numeric].fillna(0)
    return filled, n_filled


def apply_row_filters(df: pd.DataFrame, row_filters: List[dict]) -> pd.DataFrame:
    """Apply a list of {"column", "op", "value"} row filters (AND-combined, in
    order) to df, e.g. to drop shorted/failed cells before Correlation/RF/BO
    ever sees them. `op` is one of >=, >, <=, <, ==, !=; comparisons use the
    column's own units/scale (Fill Factor is 0-1, not 0-100). A filter whose
    column isn't present (e.g. the column was since unchecked or renamed) is
    skipped rather than raising, so a stale filter can't break the analysis.
    """
    filtered = df
    for row_filter in row_filters:
        column = row_filter["column"]
        if column not in filtered.columns:
            continue
        compare = _ROW_FILTER_OPS[row_filter["op"]]
        filtered = filtered[compare(filtered[column], row_filter["value"])]
    return filtered.reset_index(drop=True)


def filter_plot_data(
    df: pd.DataFrame, row_filters: List[dict], excluded_sample_ids
) -> Tuple[pd.DataFrame, List[dict]]:
    """The Filters tab's row filters and excluded samples applied to the Plotting tab's table.

    Returns (filtered rows, filters that could not be applied). A filter on a column the plot's
    table does not have (the table holds only the data sources selected on the Plotting tab, and
    names a process column differently when several sources share it) is skipped and reported,
    never silently ignored. Sample exclusion works on sample_id, so it always applies."""
    applicable = [f for f in row_filters if f["column"] in df.columns]
    skipped = [f for f in row_filters if f["column"] not in df.columns]
    filtered = apply_row_filters(df, applicable) if applicable else df
    return exclude_samples(filtered, excluded_sample_ids), skipped


def exclude_samples(df: pd.DataFrame, excluded_sample_ids) -> pd.DataFrame:
    """Drop every row belonging to any sample_id in excluded_sample_ids.

    Unlike apply_row_filters (which excludes rows by a value threshold on
    some column, e.g. "Fill Factor >= 0.3"), this excludes by sample
    identity regardless of measured values - for a sample known to be bad
    (contaminated, mislabeled, broke during handling) that should be out of
    every calculation entirely, not just when its numbers happen to look
    off.
    """
    if not excluded_sample_ids:
        return df
    return df[~df["sample_id"].isin(excluded_sample_ids)].reset_index(drop=True)


def get_layer_type_options(metadata_dict: Dict[str, pd.DataFrame]) -> Dict[str, List[str]]:
    """For each metadata source with a 'layer_type' column and more than one
    distinct value (e.g. Spin Coating logging one row per fabrication layer -
    ETL, Active Layer, HTL, Interlayer, ...), return its sorted list of
    distinct layer_type values. A source with a single (or no) layer_type
    needs no selection and is omitted - most process steps never produce more
    than one row per sample_id in the first place."""
    options: Dict[str, List[str]] = {}
    for metadata_type, df in metadata_dict.items():
        if df is None or df.empty or "layer_type" not in df.columns:
            continue
        values = sorted(v for v in df["layer_type"].dropna().unique())
        if len(values) > 1:
            options[metadata_type] = values
    return options


def select_layer_row_per_sample(df: pd.DataFrame, layer_type: Optional[str]) -> pd.DataFrame:
    """Restrict a metadata dataframe to the rows for one layer_type, so a
    source that logs multiple layers per sample_id (Spin Coating: ETL,
    Active Layer, HTL, ...) contributes at most one row per sample to the
    merged Analysis Data table - without this, a sample's single averaged
    result gets joined against every one of its layers' metadata rows,
    duplicating it under unrelated layers' parameters.

    A dataframe with no 'layer_type' column, or already at most one distinct
    layer_type, passes through unchanged (nothing to select between).
    """
    if "layer_type" not in df.columns or df["layer_type"].nunique(dropna=True) <= 1:
        return df
    return df[df["layer_type"] == layer_type]


def samples_with_several_rows(df: Optional[pd.DataFrame]) -> List[str]:
    """sample_ids that have more than one row in a one-row-per-sample table. In the merged
    process table that means a sample has two entries of the same process (two spin-coating
    steps of one absorber, repeated annealing, several ALD entries): every result is then
    joined to each of them and a per-sample figure mixes values that were never one setting."""
    if df is None or "sample_id" not in df.columns:
        return []
    counts = df["sample_id"].value_counts()
    return sorted(counts[counts > 1].index.astype(str))


# Free-text or per-sample metadata: never a grouping variable
_NOT_GROUPING_COLUMNS = {"lab_id", "name", "description", "data_file", "location", "operator"}


def get_categorical_columns(df: pd.DataFrame, exclude: Optional[List[str]] = None) -> List[str]:
    """Object-dtype columns of df with more than one but fewer than len(df)
    distinct values - real grouping variables, not identifiers (all-unique)
    or constants (all-same). Used to populate ANOVA's grouping selector from
    whatever's actually in the merged Analysis Data table.

    A column holding unhashable values (e.g. raw JV voltage/current_density
    curve arrays, which pass through as their own columns unaggregated when
    "All Points" is the chosen results-aggregation method) is skipped rather
    than raising - it can't be a grouping variable regardless.
    """
    exclude = set(exclude) if exclude else {"sample_id"}
    exclude |= _NOT_GROUPING_COLUMNS
    # under "All Points" a sample has several rows, so a per-sample identifier has fewer
    # distinct values than rows: compare with the samples
    n_rows = df["sample_id"].nunique() if "sample_id" in df.columns else len(df)
    categorical_cols = []
    # object and string dtypes alike (pandas 3 stops counting str as "object")
    text_dtypes = [
        c
        for c in df.columns
        if pd.api.types.is_object_dtype(df[c]) or isinstance(df[c].dtype, pd.StringDtype)
    ]
    for col in text_dtypes:
        if col in exclude or col.startswith("batch_"):  # batch_<type>: merge copies of batch
            continue
        try:
            n_unique = df[col].nunique()
        except TypeError:
            continue
        if 2 <= n_unique < n_rows:
            categorical_cols.append(col)
    return sorted(categorical_cols)


def aggregate_results_per_sample(df: pd.DataFrame, method: str = "Mean") -> pd.DataFrame:
    """Collapse a results dataframe with possibly multiple rows per sample_id
    (e.g. one row per measured JV pixel) down to one row per sample_id, using
    the chosen method (see RESULTS_AGGREGATION_METHODS) across numeric
    columns. 'datetime' (if present) is always carried through as the first
    non-null value regardless of method, since averaging/maxing a timestamp
    isn't meaningful.

    method="All Points" passes df through unchanged instead of collapsing -
    every real measurement (e.g. every JV pixel) keeps its own row, at the
    cost of pseudo-replication: those rows share the same process metadata
    once merged, so they're not independent observations of the process
    itself, only of pixel-to-pixel device variation under it.
    """
    if method == "All Points":
        return df
    agg_func = RESULTS_AGGREGATION_METHODS.get(method, "mean")
    grouped = getattr(df.groupby("sample_id", as_index=False), agg_func)(numeric_only=True)
    if method == "Max" and "efficiency" in df.columns:
        # "Max" of each column on its own built a device that was never measured (the highest
        # Voc of one pixel, the highest FF of another). For a solar cell result the best
        # device is the pixel with the highest efficiency, and every value comes from it.
        measured = df[df["efficiency"].notna()]
        best_rows = measured.loc[measured.groupby("sample_id")["efficiency"].idxmax()]
        best = best_rows.select_dtypes(include="number").assign(sample_id=best_rows["sample_id"])
        grouped = pd.concat(
            [best, grouped[~grouped["sample_id"].isin(best["sample_id"])]], ignore_index=True
        )[grouped.columns.union(best.columns, sort=False)]
    if "datetime" in df.columns:
        first_datetime = df.groupby("sample_id", as_index=False)["datetime"].first()
        grouped = pd.merge(grouped, first_datetime, on="sample_id", how="left")
    return grouped


def average_rows_per_sample(df: pd.DataFrame, cols: List[str]) -> pd.DataFrame:
    """One row per sample_id: the mean of cols over that sample's rows.

    For correlations under "All Points": a sample's pixels share every process
    parameter, so correlating pixel rows weights each sample by its pixel count
    and lets pixel-to-pixel scatter dilute the process-to-result relationship.
    Returns df unchanged when it has no sample_id or no sample_id repeats.
    """
    if "sample_id" not in df.columns or not df["sample_id"].duplicated().any():
        return df
    return df.groupby("sample_id", as_index=False)[cols].mean(numeric_only=True)


def merge_results_per_sample(
    results: Dict[str, pd.DataFrame],
    method: str = "Mean",
    column_groups: Optional[Dict[str, str]] = None,
    column_names: Optional[Dict[Tuple[str, str], str]] = None,
) -> Tuple[Optional[pd.DataFrame], List[str]]:
    """Outer-merge every result type on sample_id, each first aggregated by
    aggregate_results_per_sample(method).

    With method="All Points", at most one result type can keep its individual
    rows: merging two types that both have several rows per sample would pair
    every row of one with every row of the other (4 JV pixels x 3 EQE rows = 12
    made-up rows per sample, issue #46). The type with the most rows keeps its
    points; every other type that has repeats is collapsed to its per-sample
    mean, so each pixel is paired with that sample's mean value of the other
    measurement.

    If column_names is given, it is filled with {(result type, original column): name in the
    merged dataframe}, which is how a display name such as "bandgap (EQE)" finds its column.

    If column_groups is given, it is filled with {column in the merged
    dataframe: result_type_label of the type it came from}, using the names the
    merge actually produced (a repeated name gets the "_<type>" suffix).

    Returns (merged dataframe or None, names of the result types collapsed to
    their mean only because of this rule).
    """
    usable = {
        name: df
        for name, df in results.items()
        if df is not None and not df.empty and "sample_id" in df.columns
    }
    if not usable:
        return None, []

    keep_points = None
    collapsed = []
    if method == "All Points":
        repeated = [n for n, df in usable.items() if df["sample_id"].duplicated().any()]
        if repeated:
            keep_points = max(repeated, key=lambda n: len(usable[n]))
            collapsed = [n for n in repeated if n != keep_points]

    merged = None
    for name, df in usable.items():
        type_method = "Mean" if name in collapsed else method
        grouped = aggregate_results_per_sample(df, type_method)
        if merged is None:
            renamed = {c: c for c in grouped.columns if c != "sample_id"}
            merged = grouped
        else:
            renamed = merged_result_column_names(merged.columns, grouped.columns, name)
            merged = pd.merge(
                merged, grouped, on="sample_id", how="outer", suffixes=("", f"_{name}")
            )
        if column_groups is not None:
            for merged_name in renamed.values():
                column_groups[merged_name] = result_type_label(name)
        if column_names is not None:
            for original, merged_name in renamed.items():
                column_names[(name, original)] = merged_name
    return merged, collapsed


# ---------------------------------------------------------------------------
# Pydantic validation model for measurement result rows
# ---------------------------------------------------------------------------


class MeasurementRow(BaseModel):
    """Schema for a single measurement result row loaded from NOMAD."""

    sample_id: str
    variation: Optional[str] = None
    efficiency: Optional[float] = None
    open_circuit_voltage: Optional[float] = None
    short_circuit_current_density: Optional[float] = None
    fill_factor: Optional[float] = None
    series_resistance: Optional[float] = None
    shunt_resistance: Optional[float] = None
    datetime: Optional[str] = None
    description: Optional[str] = None
    cell_name: Optional[str] = None
    bandgap: Optional[float] = None
    luminescence_quantum_yield: Optional[float] = None

    @field_validator(
        "efficiency",
        "open_circuit_voltage",
        "short_circuit_current_density",
        "fill_factor",
        "series_resistance",
        "shunt_resistance",
        "bandgap",
        "luminescence_quantum_yield",
        mode="before",
    )
    @classmethod
    def coerce_list_to_scalar(cls, v):
        """If a field arrives as a single-element list (NOMAD quirk), unwrap it."""
        if isinstance(v, list):
            return v[0] if v else None
        return v


class DataManager:
    """Manages data loading, merging, and parameter summary generation."""

    # Common columns that appear across all data types
    COMMON_COLUMNS: ClassVar = [
        "sample_id",
        "variation",
        "name",
        "datetime",
        "description",
        "data_file",
        "lab_id",
        "position_in_plan",
        "timestamp",
        "measured_at",
        "raw_data",
        "data_path",
        "measurement_id",
    ]

    def __init__(self, data_loader: HySprintDataLoader, param_manager):
        """
        Initialize data manager.

        Args:
            data_loader: HySprintDataLoader instance
            param_manager: ParameterManager instance
        """
        self.data_loader = data_loader
        self.param_manager = param_manager

        # Data storage
        self.current_metadata = {}
        self.current_results = {}
        self.merged_data = None

        self._x_material_is_all = False
        self._y_material_is_all = False
        self._color_material_is_all = False
        self._source_material_columns = {}
        self.sample_entry_links = {}  # {lab_id: gui_url}
        self.sample_batch = {}  # {lab_id: the batch it was selected from}

    def get_material_column(self, df: pd.DataFrame) -> Optional[str]:
        """Get the material column name from dataframe."""
        return _get_material_column(df)

    def batch_for_sample(self, sample_id: str) -> str:
        """The batch the user selected this sample from; when that is not known (data that did
        not come from a batch selection), the sub-batch read from the sample id."""
        return self.sample_batch.get(sample_id) or self.extract_subbatch(sample_id)[0]

    def extract_subbatch(self, sample_id: str) -> tuple:
        """
        Extract subbatch identifier from sample_id.
        Pattern: {prefix}_{batch}_{subbatch}_{rest}
        Example: HZB_FiNa_1_3_C-1 → 'HZB_FiNa_1_3'

        Returns:
            (subbatch_id, is_valid) tuple
            subbatch_id: str like 'HZB_FiNa_1_3' or None if invalid
            is_valid: bool indicating if pattern matched
        """
        parts = sample_id.split("_")
        if len(parts) >= 4:
            # Take first 4 parts: prefix_user_batch_subbatch
            subbatch_id = "_".join(parts[:4])
            return subbatch_id, True
        return None, False

    def get_measurement_data(
        self, measurement_key: str, sample_ids: List[str]
    ) -> Optional[pd.DataFrame]:
        """
        Get measurement data with lazy loading.

        PERFORMANCE OPTIMIZATION (G4): Only loads data when first requested,
        not all at once. Can save 5-20 seconds on app startup.

        Args:
            measurement_key: Type of measurement (e.g., 'jv_measurement', 'eqe_measurement')
            sample_ids: List of sample IDs to load

        Returns:
            DataFrame with measurement data, or None if not available
        """
        # Check if already loaded
        if measurement_key in self.current_results:
            return self.current_results[measurement_key]

        # Lazy load on first access
        logger.debug("Lazy loading %s...", measurement_key)

        # Measurement type mapping
        measurement_type_map = {
            "jv_measurement": "HySprint_JVmeasurement",
            "eqe_measurement": "HySprint_EQEmeasurement",
            "mpp_tracking": "HySprint_MPPTracking",
            "simple_mpp_tracking": "HySprint_SimpleMPPTracking",
            "pl_measurement": "HySprint_PLmeasurement",
            "trpl_measurement": "HySprint_TimeResolvedPhotoluminescence",
            "abspl_measurement": "HySprint_AbsPLMeasurement",
            "pl_imaging": "HySprint_PLImaging",
            "sem": "HySprint_SEM",
            "uvvis_measurement": "HySprint_UVvismeasurement",
            "pes": "HySprint_PES",
            "cyclic_voltammetry": "HySprint_CyclicVoltammetry",
            "eis": "HySprint_ElectrochemicalImpedanceSpectroscopy",
            "trspv_measurement": "HySprint_trSPVmeasurement",
            "nmr": "HySprint_Simple_NMR",
        }

        if measurement_key not in measurement_type_map:
            return None

        try:
            data = get_all_eqe(
                self.data_loader.url,
                self.data_loader.token,
                sample_ids,
                measurement_type_map[measurement_key],
            )

            if data is not None and isinstance(data, dict) and data:
                rows = []
                for sample_id, measurements in data.items():
                    # A sample can have more than one entry of this measurement
                    # type - keep all of them (issue #34), not just the first.
                    for measurement_entry in measurements:
                        measurement_data = measurement_entry[0].copy()
                        measurement_data["sample_id"] = sample_id
                        rows.append(measurement_data)

                if rows:
                    df = pd.DataFrame(rows)
                    self.current_results[measurement_key] = df
                    logger.debug("Loaded %d rows for %s", len(df), measurement_key)
                    return df
        except Exception as e:
            logger.debug("Error loading %s: %s", measurement_key, e)

        return None

    def load_all_data_for_summary(self, sample_ids: List[str], variation: Dict[str, str]):
        """
        Load all available metadata and results for parameter summary.

        PERFORMANCE NOTE (G4): This method now loads only metadata eagerly.
        Measurement results are loaded lazily via get_measurement_data() when needed.
        This can reduce initial load time from 20s to 2-3s.
        """
        logger.debug("load_all_data_for_summary called")

        # Store sample_ids for lazy loading
        self._cached_sample_ids = sample_ids

        # G4 OPTIMIZATION: Load only metadata eagerly, results loaded lazily
        loader_methods = {
            "inkjet_printing": self.data_loader.load_inkjet_printing_data,
            "cleaning": self.data_loader.load_cleaning_data,
            "substrate": self.data_loader.load_substrate_data,
            "evaporation": self.data_loader.load_evaporation_data,
            "slot_die_coating": self.data_loader.load_slot_die_coating_data,
            "spin_coating": self.data_loader.load_spin_coating_data,
            "ald": self.data_loader.load_ald_data,
            "blade_coating": self.data_loader.load_blade_coating_data,
            "dip_coating": self.data_loader.load_dip_coating_data,
            "laser_scribing": self.data_loader.load_laser_scribing_data,
            "annealing": self.data_loader.load_annealing_data,
        }

        logger.debug("Loading metadata types (fast)...")
        for measurement_type, loader_func in loader_methods.items():
            try:
                if measurement_type not in self.current_metadata:
                    metadata_df = loader_func(sample_ids, variation)
                    if metadata_df is not None and not metadata_df.empty:
                        metadata_df["batch"] = metadata_df["sample_id"].apply(self.batch_for_sample)
                        self.current_metadata[measurement_type] = metadata_df
            except Exception:
                logger.warning(
                    "Loading %s metadata failed; it is left out", measurement_type, exc_info=True
                )

        logger.debug("Metadata loaded. Results will be loaded on-demand (lazy loading).")
        # Note: Results are now loaded via get_measurement_data() when actually needed

        logger.debug("Starting results loading...")

        # Load all results using get_all_eqe for each measurement type
        if not self.current_results:
            self.current_results = {}

            measurement_types = {
                "jv_measurement": "HySprint_JVmeasurement",
                "eqe_measurement": "HySprint_EQEmeasurement",
                "mpp_tracking": "HySprint_MPPTracking",
                "simple_mpp_tracking": "HySprint_SimpleMPPTracking",
                "pl_measurement": "HySprint_PLmeasurement",
                "trpl_measurement": "HySprint_TimeResolvedPhotoluminescence",
                "abspl_measurement": "HySprint_AbsPLMeasurement",
                "pl_imaging": "HySprint_PLImaging",
                "sem": "HySprint_SEM",
                "uvvis_measurement": "HySprint_UVvismeasurement",
                "pes": "HySprint_PES",
                "cyclic_voltammetry": "HySprint_CyclicVoltammetry",
                "eis": "HySprint_ElectrochemicalImpedanceSpectroscopy",
                "trspv_measurement": "HySprint_trSPVmeasurement",
                "nmr": "HySprint_Simple_NMR",
                "xrd": "HySprint_XRD_XY",
            }

            # data_key tells us where the actual results live inside the top-level measurement dict
            measurement_data_keys = {
                "jv_measurement": "jv_curve",
                "eqe_measurement": "eqe_data",
                "mpp_tracking": "properties",
                "simple_mpp_tracking": "properties",
                "abspl_measurement": "results",
                "cyclic_voltammetry": "properties",
                "nmr": "data",
                # None means use the top-level dict directly
                "pl_measurement": None,
                "trpl_measurement": None,
                "pl_imaging": None,
                "sem": None,
                "uvvis_measurement": None,
                "pes": None,
                "eis": None,
                "trspv_measurement": None,
                "xrd": None,
            }
            top_level_fields = ["datetime", "name", "description", "data_file", "lab_id"]

            for measurement_key, measurement_type in measurement_types.items():
                logger.debug("Attempting to load %s", measurement_key)
                try:
                    data = get_all_eqe(
                        self.data_loader.url, self.data_loader.token, sample_ids, measurement_type
                    )
                    if data is not None and isinstance(data, dict) and data:
                        rows = []
                        data_key = measurement_data_keys.get(measurement_key)  # may be None

                        for sample_id, measurements in data.items():
                            if not measurements or len(measurements) == 0:
                                continue
                            # A sample can have more than one entry of the same
                            # measurement type (e.g. JV re-measured on a later
                            # date, repeated MPPT tracking runs) - process every
                            # entry, not just the first, so none are silently
                            # dropped from the analysis (issue #34).
                            for measurement_entry in measurements:
                                measurement_data = measurement_entry[0]

                                if measurement_key in MPP_RESULT_TYPES:
                                    for mpp_row in mpp_result_rows(
                                        measurement_data, top_level_fields
                                    ):
                                        mpp_row["sample_id"] = sample_id
                                        rows.append(mpp_row)
                                    continue

                                if data_key and data_key in measurement_data:
                                    extracted = measurement_data[data_key]
                                    # extracted may be a list of dicts (e.g. jv_curve) or a dict
                                    if isinstance(extracted, list) and extracted:
                                        if isinstance(extracted[0], dict):
                                            # Multiple sub-measurements (e.g. forward/reverse scan)
                                            for sub in extracted:
                                                row = sub.copy()
                                                for field in top_level_fields:
                                                    if (
                                                        field in measurement_data
                                                        and field not in row
                                                    ):
                                                        row[field] = measurement_data[field]
                                                row["sample_id"] = sample_id
                                                rows.append(row)
                                        else:
                                            row = {data_key: extracted}
                                            for field in top_level_fields:
                                                if field in measurement_data:
                                                    row[field] = measurement_data[field]
                                            row["sample_id"] = sample_id
                                            rows.append(row)
                                    elif isinstance(extracted, dict):
                                        row = extracted.copy()
                                        for field in top_level_fields:
                                            if field in measurement_data and field not in row:
                                                row[field] = measurement_data[field]
                                        row["sample_id"] = sample_id
                                        rows.append(row)
                                    else:
                                        # Scalar or unexpected — fall back to top-level
                                        row = measurement_data.copy()
                                        row["sample_id"] = sample_id
                                        rows.append(row)
                                else:
                                    # No data_key — use top-level dict directly
                                    row = measurement_data.copy()
                                    row["sample_id"] = sample_id
                                    rows.append(row)

                        if rows:
                            # Validate rows that match the MeasurementRow schema
                            # (JV and similar numeric result types).  Other types
                            # pass through as-is; validation catches list-valued
                            # numeric fields and coerces them to scalars.
                            validated_rows = []
                            for raw_row in rows:
                                try:
                                    validated = MeasurementRow(
                                        **{
                                            k: v
                                            for k, v in raw_row.items()
                                            if k in MeasurementRow.model_fields
                                        }
                                    )
                                    # Merge validated fields back over the raw row
                                    merged_row = raw_row.copy()
                                    # only the fields this row carried: model_dump() filled all 12 JV-schema fields
                                    # (efficiency, bandgap, ...) into EQE, PL, SEM... rows as None
                                    merged_row.update(validated.model_dump(exclude_unset=True))
                                    validated_rows.append(merged_row)
                                except ValidationError as exc:
                                    logger.warning(
                                        "Skipping invalid row for sample %s in %s: %s",
                                        raw_row.get("sample_id"),
                                        measurement_key,
                                        exc,
                                    )
                            if validated_rows:
                                df = pd.DataFrame(validated_rows)
                                self.current_results[measurement_key] = df
                                logger.debug(
                                    "Loaded %s: %d rows, columns: %s",
                                    measurement_key,
                                    len(df),
                                    list(df.columns),
                                )
                    else:
                        logger.debug("%s returned None or empty", measurement_key)
                except Exception as e:
                    logger.debug("Error loading %s: %s", measurement_key, e)

        logger.debug("Loaded %d result types", len(self.current_results))

    def load_data_for_source(
        self, data_source: str, sample_ids: List[str], variation: Dict[str, str], process_manager
    ) -> Optional[pd.DataFrame]:
        """
        Load data for a specific data source.

        Args:
            data_source: Name of data source (e.g., "evaporation - HTL" or "Results")
            sample_ids: List of sample IDs
            variation: Sample variation dictionary
            process_manager: ProcessStepManager for mapping display names

        Returns:
            DataFrame with loaded data or None
        """
        if data_source == "Results":
            # Load all results if not already loaded
            if not self.current_results:
                all_results = self.data_loader.load_all_results(sample_ids, variation)
                self.current_results = all_results
            return None  # Results don't return a single dataframe

        # Map display name to measurement type
        measurement_type = process_manager.map_display_to_measurement_type(data_source)

        if not measurement_type:
            raise ValueError(f"Unknown data source: {data_source}")

        if measurement_type in self.current_metadata:
            metadata_df = self.current_metadata[measurement_type]

            # Apply layer type filtering
            filtered_df = self.filter_metadata_by_layer_type(metadata_df, data_source)

            return filtered_df
        else:
            logger.debug("Metadata type '%s' not found in current_metadata", measurement_type)
            return None

    def extract_materials(
        self, df: pd.DataFrame, process_step_name: Optional[str] = None
    ) -> List[str]:
        """
        Extract unique materials from a dataframe, optionally filtered by layer type.

        PERFORMANCE NOTE (G3): Uses vectorized pandas operations (dropna, unique, sorted)
        instead of Python loops for ~100x speed improvement on large datasets.
        """
        materials = []

        # If process_step_name is provided and contains layer type, filter first
        if process_step_name and "-" in process_step_name:
            # Extract layer type from process step name
            layer_type = process_step_name.split("-", 1)[1].strip()
            if "layer_type" in df.columns:
                df = df[df["layer_type"].str.strip() == layer_type].copy()
                logger.debug(
                    "extract_materials filtered by layer_type='%s': %d rows", layer_type, len(df)
                )

        if "layer_material_name" in df.columns:
            unique_materials = df["layer_material_name"].dropna().unique()
            materials = sorted([str(m) for m in unique_materials])
        elif "layer_material" in df.columns:
            unique_materials = df["layer_material"].dropna().unique()
            materials = sorted([str(m) for m in unique_materials])

        return materials

    def filter_metadata_by_layer_type(
        self, df: pd.DataFrame, process_step_name: str
    ) -> pd.DataFrame:
        """Filter metadata dataframe by layer type extracted from process step name."""
        if not process_step_name or "-" not in process_step_name or df is None or df.empty:
            return df

        # Extract layer type from process step name
        layer_type = process_step_name.split("-", 1)[1].strip()

        # Filter by layer type if the column exists
        if "layer_type" in df.columns:
            filtered_df = df[df["layer_type"].str.strip() == layer_type].copy()
            logger.debug(
                "filter_metadata_by_layer_type: '%s' - %d -> %d rows",
                layer_type,
                len(df),
                len(filtered_df),
            )
            return filtered_df
        else:
            logger.debug("filter_metadata_by_layer_type: No layer_type column")
            return df

    def rebuild_merged_data(
        self,
        x_data_source,
        y_data_source,
        color_data_source,
        x_material,
        y_material,
        color_material,
        group_by_subbatch=False,
    ):
        """
        Rebuild merged_data based on current selections.

        Args:
            group_by_subbatch: If True, merge on subbatch instead of exact sample_id
        """
        logger.debug("=== rebuild_merged_data START ===")
        logger.debug(
            "Data sources: x=%s, y=%s, color=%s", x_data_source, y_data_source, color_data_source
        )
        logger.debug("Materials: x=%s, y=%s, color=%s", x_material, y_material, color_material)

        # Track which material column in merged_data belongs to which source
        self._source_material_columns = {}

        if not self.current_metadata and not self.current_results:
            logger.debug("No data to merge!")
            return

        merged_data = None

        # Collect all data sources that need to be included
        active_data_sources = {}

        pm = ProcessStepManager()

        # Check X data source
        if x_data_source and x_data_source != "Results" and x_data_source != "None":
            measurement_type = pm.map_display_to_measurement_type(x_data_source)
            if measurement_type and measurement_type in self.current_metadata:
                active_data_sources[x_data_source] = {
                    "measurement_type": measurement_type,
                    "material_filter": x_material if x_material != "All" else None,
                    "df": self.current_metadata[measurement_type],
                }
                logger.debug("Added X data source: %s -> %s", x_data_source, measurement_type)

        # Check Y data source
        if y_data_source and y_data_source != "Results" and y_data_source != "None":
            measurement_type = pm.map_display_to_measurement_type(y_data_source)
            if measurement_type and measurement_type in self.current_metadata:
                if y_data_source not in active_data_sources:
                    active_data_sources[y_data_source] = {
                        "measurement_type": measurement_type,
                        "material_filter": y_material if y_material != "All" else None,
                        "df": self.current_metadata[measurement_type],
                    }
                    logger.debug("Added Y data source: %s -> %s", y_data_source, measurement_type)

        # Check Color data source
        if color_data_source and color_data_source != "Results" and color_data_source != "None":
            measurement_type = pm.map_display_to_measurement_type(color_data_source)
            if measurement_type and measurement_type in self.current_metadata:
                if color_data_source not in active_data_sources:
                    active_data_sources[color_data_source] = {
                        "measurement_type": measurement_type,
                        "material_filter": color_material if color_material != "All" else None,
                        "df": self.current_metadata[measurement_type],
                    }
                    logger.debug(
                        "Added Color data source: %s -> %s", color_data_source, measurement_type
                    )

        logger.debug("Active data sources: %s", list(active_data_sources.keys()))

        # Process each active data source
        for data_source_name, source_info in active_data_sources.items():
            df = source_info["df"].copy()

            # Apply layer type filter
            if "-" in data_source_name:
                layer_type = data_source_name.split("-", 1)[1].strip()
                if "layer_type" in df.columns:
                    before_count = len(df)
                    df = df[df["layer_type"].str.strip() == layer_type]
                    logger.debug(
                        "Filtered %s by layer_type='%s': %d -> %d rows",
                        data_source_name,
                        layer_type,
                        before_count,
                        len(df),
                    )

            # Apply material filter
            if source_info["material_filter"]:
                material_col = (
                    "layer_material_name"
                    if "layer_material_name" in df.columns
                    else "layer_material"
                )
                if material_col in df.columns:
                    before_count = len(df)
                    df = df[df[material_col] == source_info["material_filter"]]
                    logger.debug(
                        "Filtered %s by material='%s': %d -> %d rows",
                        data_source_name,
                        source_info["material_filter"],
                        before_count,
                        len(df),
                    )

            if df.empty:
                logger.debug("%s filtered to empty, skipping", data_source_name)
                continue

            logger.debug(
                "Including %s: %d rows, columns: %s",
                data_source_name,
                len(df),
                list(df.columns)[:10],
            )

            # Merge into combined data
            if merged_data is None:
                merged_data = df
                # First source keeps original column names
                for mat_col in ["layer_material_name", "layer_material"]:
                    if mat_col in merged_data.columns:
                        self._source_material_columns[data_source_name] = mat_col
                        logger.debug("Source '%s' -> material col '%s'", data_source_name, mat_col)
                        break
            else:
                suffix = f"_{source_info['measurement_type']}"

                # SUBBATCH GROUPING LOGIC
                if group_by_subbatch:
                    # Extract subbatch for both dataframes
                    merged_data["_subbatch"], merged_data["_valid"] = zip(
                        *merged_data["sample_id"].apply(self.extract_subbatch), strict=False
                    )
                    df["_subbatch"], df["_valid"] = zip(
                        *df["sample_id"].apply(self.extract_subbatch), strict=False
                    )

                    # Track invalid samples
                    invalid_merged = merged_data[~merged_data["_valid"]]["sample_id"].unique()
                    invalid_df = df[~df["_valid"]]["sample_id"].unique()
                    if not hasattr(self, "_invalid_samples"):
                        self._invalid_samples = set()
                    self._invalid_samples.update(invalid_merged)
                    self._invalid_samples.update(invalid_df)

                    # Filter to valid only
                    merged_data = merged_data[merged_data["_valid"]].copy()
                    df = df[df["_valid"]].copy()

                    # Merge on subbatch
                    merged_data = pd.merge(
                        merged_data, df, on="_subbatch", how="inner", suffixes=("", suffix)
                    )

                    # Clean up temp columns
                    merged_data = merged_data.drop(columns=["_subbatch", "_valid"], errors="ignore")
                    if f"_valid{suffix}" in merged_data.columns:
                        merged_data = merged_data.drop(columns=[f"_valid{suffix}"])
                else:
                    # Original exact sample_id merge
                    merged_data = pd.merge(
                        merged_data, df, on="sample_id", how="outer", suffixes=("", suffix)
                    )

                # Track material columns after merge (same for both paths)
                for mat_col in ["layer_material_name", "layer_material"]:
                    suffixed = f"{mat_col}{suffix}"
                    if suffixed in merged_data.columns:
                        self._source_material_columns[data_source_name] = suffixed
                        logger.debug("Source '%s' -> material col '%s'", data_source_name, suffixed)
                        break
                    elif (
                        mat_col in merged_data.columns
                        and data_source_name not in self._source_material_columns
                    ):
                        self._source_material_columns[data_source_name] = mat_col
                        logger.debug(
                            "Source '%s' -> material col '%s' (unsuffixed)",
                            data_source_name,
                            mat_col,
                        )
                        break

                logger.debug(
                    "After merging %s: %d rows, %d columns",
                    data_source_name,
                    len(merged_data),
                    len(merged_data.columns),
                )

        # Merge results if needed. One shared routine with the Analysis Data tab: a column name
        # that several result types (or a process type) have in common is suffixed, never
        # dropped (EQE's and PL's `bandgap`, a result's `datetime` next to a process
        # `datetime` used to vanish), and with several measurement types only one keeps its
        # individual rows - merging them all on the non-unique sample_id paired every row of
        # one type with every row of the others (32 rows per sample from 8 x 2 x 2).
        self._result_column_names = {}
        self._collapsed_result_types = []
        if self.current_results:
            names: Dict[Tuple[str, str], str] = {}
            results_merged, self._collapsed_result_types = merge_results_per_sample(
                self.current_results, "All Points", column_names=names
            )
            if results_merged is not None:
                if merged_data is None:
                    merged_data = results_merged
                else:
                    overlap = (set(merged_data.columns) & set(results_merged.columns)) - {
                        "sample_id"
                    }
                    rename = {column: f"{column}_result" for column in overlap}
                    results_merged = results_merged.rename(columns=rename)
                    names = {key: rename.get(value, value) for key, value in names.items()}
                    merged_data = pd.merge(merged_data, results_merged, on="sample_id", how="outer")
                self._result_column_names = names
                logger.debug(
                    "After merging results: %d rows, %d columns",
                    len(merged_data),
                    len(merged_data.columns),
                )

        # Return invalid samples if any
        invalid_samples = getattr(self, "_invalid_samples", set())
        self._invalid_samples = set()  # Clear for next call

        self.merged_data = merged_data

        if merged_data is not None:
            material_cols = [col for col in merged_data.columns if "material" in col.lower()]
            logger.debug(
                "Final merged data: %d rows, %d columns", len(merged_data), len(merged_data.columns)
            )
            logger.debug("Material columns: %s", material_cols)
        else:
            logger.debug("Final merged data is None!")

        logger.debug("=== rebuild_merged_data END ===\n")
        return invalid_samples

    def resolve_result_column(self, display_name: str) -> Optional[str]:
        """The column of merged_data a Plotting-tab result parameter such as "bandgap (EQE)"
        stands for, or None when it is not a result parameter. Needed because a name that
        several types share is suffixed in the merge ("bandgap_eqe_measurement")."""
        if "(" not in display_name or not display_name.endswith(")"):
            return None
        original = display_name[: display_name.rfind("(")].strip()
        suffix = display_name[display_name.rfind("(") + 1 : -1].strip()
        for result_type in self.current_results:
            if plot_suffix(result_type) == suffix:
                return getattr(self, "_result_column_names", {}).get((result_type, original))
        return None

    def get_parameter_options(
        self, data_dict: Dict[str, pd.DataFrame], param_type: str, is_results: bool = False
    ) -> List[str]:
        """
        Get available parameters from data.

        PERFORMANCE NOTE (G4): For results data, only loads the specific measurement
        types that are present, not all possible types.
        """
        if not data_dict:
            return []

        # Initialize params list FIRST
        params = []

        # Add "Material Type" option for process steps when "All" is selected
        if not is_results:
            add_material_type = False
            if param_type == "x_parameters" and getattr(self, "_x_material_is_all", False):
                add_material_type = True
            elif param_type == "y_parameters" and getattr(self, "_y_material_is_all", False):
                add_material_type = True
            elif param_type == "color_parameters" and getattr(
                self, "_color_material_is_all", False
            ):
                add_material_type = True

            if add_material_type:
                params.append("Material Type")

        if is_results:
            logger.debug(
                "=== RESULTS PARAMETER COLLECTION === param_type=%s, is_results=%s, data_dict keys: %s",
                param_type,
                is_results,
                list(data_dict.keys()),
            )

            # Collect result parameters with measurement type suffix
            for result_type, result_df in data_dict.items():
                if result_df is None or result_df.empty:
                    continue

                logger.debug(
                    "Processing %s: shape=%s, columns=%s, 'datetime' present: %s",
                    result_type,
                    result_df.shape,
                    list(result_df.columns),
                    "datetime" in result_df.columns,
                )

                for col in result_df.columns:
                    suffix = plot_suffix(result_type)
                    params.append(f"{col} ({suffix})")

            logger.debug(
                "Collected %d result parameters. First 10: %s. 'datetime (JV)' present: %s",
                len(params),
                params[:10],
                "datetime (JV)" in params,
            )
        else:
            # Collect metadata parameters
            # Don't pre-filter by COMMON_COLUMNS - let the blacklist handle it

            params.extend(
                col
                for metadata_df in data_dict.values()
                for col in metadata_df.columns
                if not col.endswith(("_jv", "_eqe", "_mpp"))
            )

        # Apply blacklist filtering
        logger.debug(
            "=== BLACKLIST FILTERING === before: %d params, sample: %s",
            len(params),
            params[:15],
        )

        filtered = self.param_manager.filter_parameters(params, param_type)

        logger.debug(
            "After filter: %d params, sample: %s",
            len(filtered),
            filtered[:15],
        )

        # Sort alphabetically
        return sorted(filtered)

    def build_parameter_summary_markdown(self) -> str:
        """
        Build a Markdown-formatted parameter summary (headings + tables) for the
        currently loaded dataset. Returns a plain string - rendering it (e.g. via
        IPython's ``display(Markdown(...))``) is the caller's job, since this module
        has zero widget/IPython.display imports by convention.
        """
        if not self.current_metadata and not self.current_results:
            return "_No data loaded yet._"

        # Track available result types
        result_types = set()
        for result_type, result_df in self.current_results.items():
            if result_df is not None and not result_df.empty:
                if result_type == "jv_measurement":
                    result_types.add("JV")
                elif result_type == "eqe_measurement":
                    result_types.add("EQE")
                elif result_type == "mpp_tracking":
                    result_types.add("MPP Tracking")
                elif result_type == "simple_mpp_tracking":
                    result_types.add("Simple MPP")
                elif result_type == "sem":
                    result_types.add("SEM")
                elif result_type == "abspl_measurement":
                    result_types.add("AbsPL")
                elif result_type == "xrd":
                    result_types.add("XRD")

        sections = [
            "## Available Result Types",
            "",
            ", ".join(sorted(result_types)) if result_types else "_None_",
            "",
        ]

        # "batch" (added in load_all_data_for_summary: the batch the sample was selected from) is a
        # derived subbatch label, not a real process parameter - it's a string
        # column, so it never feeds Correlation/RF/BO anyway (those only look at
        # numeric columns), and listing it here just adds noise when a load
        # spans more than one subbatch.
        exclude_cols = [*self.COMMON_COLUMNS[:8], "batch"]

        # Process each metadata source
        for measurement_type, metadata_df in self.current_metadata.items():
            display_name = measurement_type.replace("_", " ").title()

            # Check if this process has a material column
            material_col = self.get_material_column(metadata_df)

            if material_col and material_col in metadata_df.columns:
                # Check if layer_type column exists
                if "layer_type" in metadata_df.columns:
                    # A material name often carries the varied value ("+ 20 mmol CsCl"), so
                    # inside one material that parameter is constant: first one table per
                    # layer over all its materials, which is where such a variation shows.
                    for layer_type, layer_df in metadata_df.groupby("layer_type"):
                        if layer_df[material_col].nunique() > 1:
                            table = self._build_param_table_markdown(
                                layer_df,
                                f"{display_name} - {layer_type} - all materials",
                                exclude_cols,
                            )
                            if table:
                                sections.append(table)
                    # Split by both layer_type and material
                    for (layer_type, material_name), group_df in metadata_df.groupby(
                        ["layer_type", material_col]
                    ):
                        if pd.isna(material_name):
                            continue

                        # Build section name with layer type
                        section_name = (
                            f"{display_name} - {layer_type} - {material_name}"
                            if not pd.isna(layer_type)
                            else f"{display_name} - {material_name}"
                        )

                        table = self._build_param_table_markdown(
                            group_df, section_name, exclude_cols
                        )
                        if table:
                            sections.append(table)
                else:
                    # Split by material only (no layer_type column)
                    if metadata_df[material_col].nunique() > 1:
                        table = self._build_param_table_markdown(
                            metadata_df, f"{display_name} - all materials", exclude_cols
                        )
                        if table:
                            sections.append(table)
                    for material_name, material_df in metadata_df.groupby(material_col):
                        if pd.isna(material_name):
                            continue

                        table = self._build_param_table_markdown(
                            material_df, f"{display_name} - {material_name}", exclude_cols
                        )
                        if table:
                            sections.append(table)
            else:
                # No material split
                table = self._build_param_table_markdown(metadata_df, display_name, exclude_cols)
                if table:
                    sections.append(table)

        return "\n".join(sections)

    def _build_param_table_markdown(
        self, df: pd.DataFrame, section_name: str, exclude_cols: List[str]
    ) -> Optional[str]:
        """Build one Markdown section (heading + table) for a single source.
        Returns None if the section has no varying parameters, so the caller can skip
        it entirely (mirrors the old text-based summary's "only show if varying").
        """
        # Collect varying parameters
        source_params = []
        for col in df.columns:
            if col in exclude_cols or col.split(".")[-1] == "datetime":
                continue

            try:
                series = df[col].dropna()
                if len(series) == 0:
                    continue

                unique_count = series.nunique()
                total_count = len(series)

                # Skip parameters with no variation
                if unique_count <= 1:
                    continue

                variation_ratio = unique_count / total_count

                # Get sample values
                if series.dtype in ["int64", "float64"]:
                    # Show actual values if <= 5 unique
                    if unique_count <= 5:
                        unique_vals = sorted(series.unique())
                        value_range = ", ".join(f"{v:.3g}" for v in unique_vals)
                    else:
                        value_range = f"[{series.min():.3g}, {series.max():.3g}]"
                elif series.dtype == "bool":
                    counts = series.value_counts()
                    value_range = f"T:{counts.get(True, 0)}, F:{counts.get(False, 0)}"
                else:
                    unique_vals = series.unique()[:5]
                    value_range = ", ".join(str(v)[:15] for v in unique_vals)
                    if len(series.unique()) > 5:
                        value_range += f"... (+{len(series.unique()) - 5})"

                source_params.append(
                    {
                        "parameter": col,
                        "unique_count": unique_count,
                        "total_count": total_count,
                        "variation_ratio": variation_ratio,
                        "value_range": value_range,
                    }
                )
            except Exception:
                logger.debug("Parameter %s skipped in the variation scan", col, exc_info=True)
                continue

        if not source_params:
            return None

        source_params.sort(key=lambda x: (x["unique_count"], x["variation_ratio"]), reverse=True)

        lines = [
            f"### {section_name}",
            "",
            "| Parameter | Unique | Samples | Var % | Values |",
            "|---|---:|---:|---:|---|",
        ]
        for param in source_params:
            variation_pct = f"{param['variation_ratio'] * 100:.1f}%"
            # Escape pipes so a stray '|' in a value can't break the table row.
            value_range = param["value_range"].replace("|", "/")
            lines.append(
                f"| {param['parameter']} | {param['unique_count']} | "
                f"{param['total_count']} | {variation_pct} | {value_range} |"
            )
        lines.append("")

        return "\n".join(lines)
