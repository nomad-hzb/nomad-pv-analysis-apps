"""
Data Management Module
Handles all data loading, processing, filtering, and basic analysis operations.
"""

__author__ = "Edgar Nandayapa"
__institution__ = "Helmholtz-Zentrum Berlin"
__created__ = "August 2025"

import logging
import operator
import re
from typing import Optional

import openpyxl
import pandas as pd
from openpyxl.utils.dataframe import dataframe_to_rows
from pydantic import BaseModel, ValidationError, field_validator
from utils import DARK_REASON, dark_mask, save_combined_excel_data

from hysprint_utils.api_calls import (
    get_all_JV,
    get_all_measurements_except_JV,
    get_ids_in_batch,
    get_sample_description,
)
from hysprint_utils.error_handler import ErrorHandler

logger = logging.getLogger(__name__)


class JVRow(BaseModel):
    voc: float
    jsc: float
    ff: float
    pce: float
    v_mpp: float
    j_mpp: float
    p_mpp: float
    r_series: Optional[float] = None
    r_shunt: Optional[float] = None
    sample: str
    batch: str
    condition: str
    cell: str
    direction: str
    ilum: str
    status: str
    sample_id: str

    @field_validator("r_series", "r_shunt", mode="before")
    @classmethod
    def coerce_optional_float(cls, v):
        if v is None or (isinstance(v, float) and v != v):  # NaN check
            return None
        return v


_CELL_TOKENS = re.compile(r"(forward|reverse|light|dark|for|fwd|rev)", re.IGNORECASE)


def parse_cell_name(cell_name: str) -> tuple[str, str, str]:
    """(cell, direction, illumination) from a NOMAD jv_curve cell_name.

    "a_Forward_Light" -> ("a", "Forward", "Light"), "C2For" -> ("C2", "Forward", "Light"),
    "A FWD" -> ("A", "Forward", "Light"). The cell
    is the name without its direction and light/dark tokens, not its first character, so "C1" and
    "C2" (or "10" and "11") stay two pixels."""
    lower = cell_name.lower()
    illum = "Dark" if "dark" in lower else "Light"
    direction = "Forward" if ("for" in lower or "fwd" in lower) else "Reverse"
    cell = _CELL_TOKENS.sub("", cell_name).strip("_- ")
    return (cell or cell_name[:1] or "?"), direction, illum


def extract_status_from_metadata(data, metadata):
    """
    Extract status from API metadata containing filename
    """
    import re

    # Look for filename in metadata
    filename_candidates = [
        metadata.get("mainfile", ""),
        metadata.get("upload_name", ""),
        metadata.get("entry_name", ""),
        metadata.get("filename", ""),
        # Also check in data if filename is stored there
        data.get("data_file", "") if isinstance(data, dict) else "",
    ]

    for candidate in filename_candidates:
        if candidate:
            # Primary: token immediately before _jv. in filename (e.g. L1, 5min, 30min, L3)
            status_match = re.search(r"_([A-Za-z0-9]+)_jv\.", candidate)
            if status_match:
                return status_match.group(1)

            # Fallback: L/D followed by digits with surrounding underscores
            status_match = re.search(r"_([LD]\d+)(?:_3min)?_", candidate)
            if not status_match:
                status_match = re.search(r"([LD]\d+)", candidate)

            if status_match:
                return status_match.group(1)

    return "N/A"


# One curve per measurement: these columns identify which JV row a curve belongs to.
CURVE_KEY_COLUMNS = ("sample_id", "cell", "direction", "ilum")


def rows_matching(frame, reference, columns):
    """The rows of frame whose values in columns occur together in some row of reference.

    One vectorized lookup (MultiIndex.isin) instead of a row-by-row DataFrame.apply against a
    set of tuples. Missing values match missing values. If either frame lacks one of the
    columns, nothing matches. Returns a copy, with frame's columns, possibly empty.
    """
    columns = list(columns)
    if (
        frame.empty
        or reference.empty
        or not set(columns) <= set(frame.columns)
        or not set(columns) <= set(reference.columns)
    ):
        return frame.iloc[0:0].copy()
    wanted = pd.MultiIndex.from_frame(reference[columns])
    return frame[pd.MultiIndex.from_frame(frame[columns]).isin(wanted)].copy()


def curves_of_measurements(curves, jv_rows):
    """The voltage and current rows of exactly the measurements in jv_rows, by measurement
    number. A device measured twice has two numbers, so a scan that was filtered out does not
    come back through its twin. Tables without the number match on what identifies a scan."""
    for columns in (
        ["measurement"],
        [*CURVE_KEY_COLUMNS, "status"],
        CURVE_KEY_COLUMNS,
        ["sample", "cell", "direction", "ilum"],
    ):
        if set(columns) <= set(curves.columns) and set(columns) <= set(jv_rows.columns):
            return rows_matching(curves, jv_rows, columns)
    return curves.iloc[0:0].copy()


class DataManager:
    """Main data management class for JV analysis application"""

    def __init__(self, auth_manager):
        self.auth_manager = auth_manager
        self.data = {}
        self.unique_vals = []
        self.filtered_data = None
        self.omitted_data = None
        self.filter_parameters = []
        # Store export data
        self.export_jvc_data = None
        self.export_curves_data = None
        self.load_problems = []

    def _clear_loaded_data(self):
        """Forget the previous load, filters included, so a new load (batch or demo) never
        mixes with it: the plots and the filtered downloads read self.data."""
        self.data = {}
        self.unique_vals = []
        self.filtered_data = None
        self.omitted_data = None
        self.filter_parameters = []

    def load_offline(self, fixture_path) -> bool:
        """Load from a local fixture JSON file (offline / demo mode)."""
        import json

        with open(fixture_path) as f:
            fx = json.load(f)
        self._clear_loaded_data()
        sample_ids = fx.get("sample_ids", list(fx["measurements"].keys()))
        all_jvs = {
            sid: [(entry[0], entry[1]) for entry in entries]
            for sid, entries in fx["measurements"].items()
        }
        df_jvc, df_cur = self._build_from_raw(all_jvs, sample_ids)
        if df_jvc.empty:
            return False
        self.data["jvc"] = df_jvc
        self.data["curves"] = df_cur
        self.unique_vals = self._find_unique_values()
        self._export_data(df_jvc, df_cur)
        return True

    def load_batch_data(self, batch_ids, output_widget=None):
        """Load data from selected batch IDs"""
        self._clear_loaded_data()

        if not self.auth_manager.is_authenticated():
            ErrorHandler.log_error("Authentication required", output_widget=output_widget)
            return False

        if not batch_ids:
            ErrorHandler.log_error(
                "Please select at least one batch to load", output_widget=output_widget
            )
            return False

        try:
            logger.info("Loading data for batch IDs: %s", batch_ids)
            if output_widget:
                with output_widget:
                    print("Loading Data")
                    print("Loading data for batch IDs: %s" % batch_ids)

            url = self.auth_manager.url
            token = self.auth_manager.current_token

            # Get sample IDs and descriptions
            sample_ids = get_ids_in_batch(url, token, batch_ids)
            identifiers = get_sample_description(url, token, sample_ids)

            df_jvc, df_cur = self._process_jv_data_for_analysis(
                sample_ids, output_widget, batch_ids
            )

            # Store data
            self.data["jvc"] = pd.concat(
                [self.data.get("jvc", pd.DataFrame()), df_jvc], ignore_index=True
            )
            self.data["curves"] = pd.concat(
                [self.data.get("curves", pd.DataFrame()), df_cur], ignore_index=True
            )

            # Verify data was loaded successfully before processing
            if self.data["jvc"].empty:
                logger.warning("No JV data was loaded successfully")
                if output_widget:
                    with output_widget:
                        print("Error: No JV data was loaded successfully")
                return False

            # Process sample information
            self._process_sample_info(identifiers)

            # Export data
            self._export_data(df_jvc, df_cur)

            # Find unique values
            self.unique_vals = self._find_unique_values()

            logger.info("Data loaded successfully for %s batches", len(batch_ids))
            if output_widget:
                with output_widget:
                    print("Data Loaded Successfully!")

            return True

        except Exception as e:
            ErrorHandler.handle_data_loading_error(e, output_widget)
            return False

    def _process_jv_data_for_analysis(self, sample_ids, output_widget=None, batch_ids=None):
        """Fetch the JV measurements of the samples and build the two tables with the same
        code as demo mode (_build_from_raw). Reports what could not be loaded."""

        def say(text):
            if output_widget:
                with output_widget:
                    print(text)

        url = self.auth_manager.url
        token = self.auth_manager.current_token
        batch_ids = batch_ids or []
        sample_batch: dict[str, str] = {}
        failed_batches = []
        for batch_id in batch_ids:
            try:
                for sid in get_ids_in_batch(url, token, [batch_id]):
                    sample_batch.setdefault(sid, batch_id)
                say(
                    "Batch %s: %d samples"
                    % (batch_id, sum(1 for b in sample_batch.values() if b == batch_id))
                )
            except Exception as exc:  # noqa: BLE001
                failed_batches.append((batch_id, str(exc)))
                logger.warning("Skipping batch %s: %s", batch_id, exc)
                say("Skipping batch %s: %s" % (batch_id, exc))

        say("Fetching JV data for %d samples..." % len(sample_ids))
        all_jvs = get_all_JV(url, token, list(sample_ids))
        missing = [sid for sid in sample_ids if sid not in all_jvs]
        if missing:
            say(
                "No HySprint_JVmeasurement in NOMAD for: %s (check that their JV files were uploaded)"
                % missing
            )
        if not all_jvs:
            say("No valid JV data could be loaded from any batch")
            for batch_id, error in failed_batches:
                say("  Batch %s: %s" % (batch_id, error))
            return pd.DataFrame(), pd.DataFrame()

        df_jvc, df_cur = self._build_from_raw(all_jvs, sample_ids, sample_batch)
        say("Samples with usable JV data: %d/%d" % (df_jvc["sample_id"].nunique(), len(sample_ids)))
        say("JV records: %d" % len(df_jvc))
        for problem in self.load_problems:
            say("  %s: %s" % (problem["sample_id"], problem["error"]))
        return df_jvc, df_cur

    def _build_from_raw(self, all_jvs: dict, sample_ids: list, sample_batch=None) -> tuple:
        """Core transformation: all_jvs dict -> (df_jvc, df_cur). No API calls.

        sample_batch maps a sample's lab_id to the batch the user selected it from; without it the
        batch column holds the upload id of the measurement. What could not be used is listed in
        self.load_problems."""
        sample_batch = sample_batch or {}
        self.load_problems = []
        columns_jvc = [
            "Voc(V)",
            "Jsc(mA/cm2)",
            "FF(%)",
            "PCE(%)",
            "V_mpp(V)",
            "J_mpp(mA/cm2)",
            "P_mpp(mW/cm2)",
            "R_series(Ohmcm2)",
            "R_shunt(Ohmcm2)",
            "sample",
            "batch",
            "condition",
            "cell",
            "direction",
            "ilum",
            "status",
            "sample_id",
            "measurement",
        ]
        columns_cur = [
            "index",
            "sample",
            "batch",
            "condition",
            "variable",
            "cell",
            "direction",
            "ilum",
            "sample_id",
            "status",
            "measurement",
        ]

        max_data_points = 0
        for sid in sample_ids:
            for jv_data, _jv_md in all_jvs.get(sid, []):
                for c in jv_data.get("jv_curve", []):
                    max_data_points = max(
                        max_data_points,
                        len(c.get("voltage", [])),
                        len(c.get("current_density", [])),
                    )

        columns_cur.extend(range(max_data_points))

        def problem(sid, error):
            logger.warning("Sample %s: %s", sid, error)
            self.load_problems.append({"sample_id": sid, "error": error})

        rows_jvc, rows_cur = [], []
        for sid in sample_ids:
            entries = all_jvs.get(sid, [])
            if not entries:
                problem(sid, "no JV data returned")
                continue
            for jv_data, jv_md in entries:
                data_file = jv_data.get("data_file", "")
                if "jv_curve" not in jv_data:
                    problem(sid, "missing 'jv_curve' field (file: %s)" % data_file)
                    continue
                if not jv_data["jv_curve"]:
                    problem(sid, "empty JV file, no curves (file: %s)" % data_file)
                    continue
                status = extract_status_from_metadata(jv_data, jv_md)
                upload_id = jv_md.get("upload_id", "")
                batch = sample_batch.get(sid) or upload_id
                sample_clean = data_file.split("/")[-1].split(".")[0]
                for c in jv_data["jv_curve"]:
                    try:
                        cell, direction, illum = parse_cell_name(c["cell_name"])
                        validated_row = JVRow(
                            voc=c["open_circuit_voltage"],
                            jsc=-c["short_circuit_current_density"],
                            ff=100 * c["fill_factor"],
                            pce=c["efficiency"],
                            v_mpp=c["potential_at_maximum_power_point"],
                            j_mpp=-c["current_density_at_maximun_power_point"],
                            # power is positive, whatever sign NOMAD gives J_mpp
                            p_mpp=abs(
                                c["potential_at_maximum_power_point"]
                                * c["current_density_at_maximun_power_point"]
                            ),
                            r_series=c.get("series_resistance"),
                            r_shunt=c.get("shunt_resistance"),
                            sample=sample_clean,
                            batch=batch,
                            condition="w",
                            cell=cell,
                            direction=direction,
                            ilum=illum,
                            status=status,
                            sample_id=sid,
                        )
                    except (ValidationError, KeyError, TypeError) as exc:
                        problem(sid, "skipped an invalid curve (%s)" % exc)
                        continue
                    measurement = len(rows_jvc)  # one number per scan, shared by its curves
                    rows_jvc.append([*validated_row.model_dump().values(), measurement])

                    for variable, values in (
                        ("Voltage (V)", c["voltage"]),
                        ("Current Density(mA/cm2)", c["current_density"]),
                    ):
                        rows_cur.append(
                            [
                                "_".join([variable, cell, direction, illum]),
                                sample_clean,
                                batch,
                                "w",
                                variable,
                                cell,
                                direction,
                                illum,
                                sid,
                                status,
                                measurement,
                            ]
                            + list(values)
                            + [None] * (max_data_points - len(values))
                        )

        df_jvc = pd.DataFrame(rows_jvc, columns=columns_jvc)
        df_cur = pd.DataFrame(rows_cur, columns=columns_cur)
        if "Voc(V)" in df_jvc.columns and "FF(%)" in df_jvc.columns:
            df_jvc["Voc x FF(V%)"] = df_jvc["Voc(V)"] * df_jvc["FF(%)"]
        return df_jvc, df_cur

    def _create_matching_curves_from_filtered_jv(self, filtered_jv_df):
        """Create curves data that exactly matches filtered JV data using sample_id"""
        if not hasattr(self, "data") or "curves" not in self.data or filtered_jv_df.empty:
            return pd.DataFrame()
        return curves_of_measurements(self.data["curves"], filtered_jv_df)

    def _process_sample_info(self, identifiers):
        """Process sample information and create identifiers with enhanced deduplication"""
        if "jvc" not in self.data or self.data["jvc"].empty:
            logger.warning("No JV data available for processing sample info")
            return

        if "sample" not in self.data["jvc"].columns:
            logger.warning(
                "'sample' column missing from JV data; available: %s",
                list(self.data["jvc"].columns),
            )
            return

        # Store original sample paths before cleaning - but now sample is already clean
        self.data["jvc"]["original_sample"] = self.data["jvc"]["sample"].copy()

        # Extract subbatch using rsplit to get the second-to-last part
        self.data["jvc"]["subbatch"] = self.data["jvc"]["sample"].apply(
            lambda x: x.split("_")[-2] if len(x.split("_")) >= 2 else x
        )

        # Extract human-readable batch name for display using original paths
        def extract_display_batch(sample_path):
            filename = sample_path.split("/")[-1].split(".")[0]

            # Use rsplit to remove the last 2 parts, regardless of how many underscores are in the name  # noqa: E501
            if "_" in filename:
                # Split from the right and keep everything except the last 2 parts
                parts = filename.rsplit("_", 2)  # Split into max 3 parts from the right
                result = parts[0]  # Take everything before the last 2 underscores
            else:
                result = filename

            return result

        # "batch" stays what the loader set: the batch the user selected the sample from.

        # Add display batch name for UI purposes using original paths
        self.data["jvc"]["display_batch"] = self.data["jvc"]["original_sample"].apply(
            extract_display_batch
        )

        stems = self.data["jvc"]["sample"].apply(lambda x: x.split("/")[-1].split(".")[0])
        prefixes = stems.apply(lambda x: "_".join(x.split("_")[:-1]))
        if identifiers:
            # the variation belongs to the sample (its lab_id), whatever its data file is called
            variations = self.data["jvc"]["sample_id"].map(identifiers)
            variations = variations.fillna(stems.map(identifiers)).fillna("No variation specified")
            self.data["jvc"]["identifier"] = prefixes + "&" + variations.astype(str)
        else:
            self.data["jvc"]["identifier"] = prefixes

    def _export_data(self, df_jvc, df_cur):
        """Store data for potential export"""
        self.export_jvc_data = df_jvc
        self.export_curves_data = df_cur

    def _find_unique_values(self):
        """Find unique values in the dataset"""
        try:
            unique_values = self.data["jvc"]["identifier"].unique()
        except KeyError:  # no identifier column: fall back to the sample names
            unique_values = self.data["jvc"]["sample"].unique()

        return unique_values

    def apply_conditions(self, conditions_dict):
        """Apply conditions mapping to the data"""
        if "jvc" in self.data:
            # Apply the mapping
            self.data["jvc"]["condition"] = self.data["jvc"]["identifier"].map(conditions_dict)

            # Fill any NaN values with a default
            nan_conditions = self.data["jvc"]["condition"].isna().sum()
            if nan_conditions > 0:
                self.data["jvc"]["condition"] = self.data["jvc"]["condition"].fillna("Unknown")

            # Verify that each sample_cell has only one condition
            condition_check = self.data["jvc"].groupby(["sample", "cell"])["condition"].nunique()
            multiple_conditions = condition_check[condition_check > 1]

            if len(multiple_conditions) > 0:
                return False

            return True
        return False

    def apply_filters(
        self, filter_list, direction_filter="Both", selected_items=None, verbose=True
    ):
        """Apply filters to the dataframe with improved two-step process"""
        if not self.data or "jvc" not in self.data:
            return None, None, []

        # Default filters only when none were given; an empty list means no filters
        if filter_list is None:
            filter_list = [
                ("PCE(%)", "<", "40"),
                ("FF(%)", "<", "89"),
                ("FF(%)", ">", "24"),
                ("Voc(V)", "<", "2"),
                ("Jsc(mA/cm2)", ">", "-30"),
            ]

        # Operator mapping
        operat = {
            "<": operator.lt,
            ">": operator.gt,
            "==": operator.eq,
            "<=": operator.le,
            ">=": operator.ge,
            "!=": operator.ne,
        }

        data = self.data["jvc"].copy()

        # Initialize filter reason column
        data["filter_reason"] = ""
        filtering_options = []

        # Dark measurements never enter the statistics, whatever the filters (also on Skip)
        dark = dark_mask(data)
        data.loc[dark, "filter_reason"] += f"{DARK_REASON}, "
        if dark.any():
            filtering_options.append(f"{DARK_REASON}s ({int(dark.sum())} filtered)")

        # Apply sample/cell selection filter if provided
        sample_selection_filtered_count = 0
        if selected_items is not None:
            # f-strings, not astype(str): pandas keeps NaN as NaN there, f"{nan}" is "nan"
            wanted = set(selected_items)
            selection_mask = pd.Series(
                [f"{s}_{c}" in wanted for s, c in zip(data["sample"], data["cell"], strict=False)],
                index=data.index,
                dtype=bool,
            )
            data.loc[~selection_mask, "filter_reason"] += "sample/cell not selected, "

            sample_selection_filtered_count = len(data[~selection_mask])
            filtering_options.append(
                f"sample/cell selection ({sample_selection_filtered_count} filtered)"
            )

        # Apply numeric filters
        for col, op, val in filter_list:
            try:
                mask = operat[op](data[col], float(val))
                before_count = len(data[data["filter_reason"] == ""])
                data.loc[~mask, "filter_reason"] += f"{col} {op} {val}, "
                after_count = len(data[data["filter_reason"] == ""])
                filtered_by_this_condition = before_count - after_count

                if filtered_by_this_condition > 0:
                    filtering_options.append(
                        f"{col} {op} {val} ({filtered_by_this_condition} filtered)"
                    )

            except (ValueError, KeyError) as e:
                if verbose:
                    logger.warning("Could not apply filter %s %s %s: %s", col, op, val, e)

        # Apply direction filter
        if direction_filter != "Both" and "direction" in data.columns:
            before_count = len(data[data["filter_reason"] == ""])
            direction_mask = data["direction"] != direction_filter
            data.loc[direction_mask, "filter_reason"] += f"direction != {direction_filter}, "
            after_count = len(data[data["filter_reason"] == ""])
            direction_filtered_count = before_count - after_count

            if direction_filtered_count > 0:
                filtering_options.append(
                    f"direction == {direction_filter} ({direction_filtered_count} filtered)"
                )

        # Separate filtered and omitted data
        omitted = data[data["filter_reason"] != ""].copy()
        filtered = data[data["filter_reason"] == ""].copy()

        # Clean up filter reason string
        omitted["filter_reason"] = omitted["filter_reason"].str.rstrip(", ")

        if "display_batch" in filtered.columns:
            filtered["batch_for_plotting"] = filtered["display_batch"]
        else:
            filtered["batch_for_plotting"] = filtered["batch"]

        if "display_batch" in omitted.columns:
            omitted["batch_for_plotting"] = omitted["display_batch"]
        else:
            omitted["batch_for_plotting"] = omitted["batch"]

        # Store results
        self.filtered_data = filtered
        self.omitted_data = omitted
        self.filter_parameters = filtering_options

        # Update main data dict
        self.data["filtered"] = filtered
        self.data["junk"] = omitted

        # CREATE MATCHING CURVES DATA - ADD THIS BLOCK:
        if not filtered.empty and "sample_id" in filtered.columns:
            # Create curves data that exactly matches filtered JV data
            matching_curves = self._create_matching_curves_from_filtered_jv(filtered)
            self.data["filtered_curves"] = matching_curves

            if verbose:
                logger.debug(
                    "Created %d matching curve records for filtered data", len(matching_curves)
                )
        else:
            self.data["filtered_curves"] = pd.DataFrame()

        return filtered, omitted, filtering_options

    def generate_summary_statistics(self, df=None):
        """Generate comprehensive summary statistics"""
        if df is None:
            df = self.data.get("jvc", pd.DataFrame())
        if not df.empty:
            df = df[~dark_mask(df)]

        if df.empty:
            return "No data available for summary."

        try:
            # Basic statistics
            global_mean_PCE = df["PCE(%)"].mean()
            global_std_PCE = df["PCE(%)"].std()
            max_PCE_row = df.loc[df["PCE(%)"].idxmax()]

            # Group statistics by sample and batch
            mean_std_PCE_per_sample = df.groupby(["batch", "sample"])["PCE(%)"].agg(["mean", "std"])
            highest_mean_PCE_sample = mean_std_PCE_per_sample.idxmax()["mean"]
            lowest_mean_PCE_sample = mean_std_PCE_per_sample.idxmin()["mean"]

            # Highest PCE per sample (including batch info)
            if "display_batch" in df.columns:
                highest_PCE_per_sample = df.loc[
                    df.groupby(["sample"])["PCE(%)"].idxmax(),
                    ["batch", "sample", "cell", "PCE(%)", "display_batch"],
                ]
                highest_PCE_per_sample = highest_PCE_per_sample.copy()
                highest_PCE_per_sample["display_name"] = highest_PCE_per_sample[
                    "sample"
                ]  # Use consistent sample naming
                max_PCE_display_name = max_PCE_row["sample"]  # Use consistent naming
            else:
                highest_PCE_per_sample = df.loc[
                    df.groupby(["sample"])["PCE(%)"].idxmax(), ["batch", "sample", "cell", "PCE(%)"]
                ]
                highest_PCE_per_sample = highest_PCE_per_sample.copy()
                highest_PCE_per_sample["display_name"] = (
                    highest_PCE_per_sample["batch"] + "_" + highest_PCE_per_sample["sample"]
                )
                max_PCE_display_name = max_PCE_row.get("batch", "") + "_" + max_PCE_row["sample"]

            # Create detailed markdown table
            markdown_output = f"""
### Summary Statistics

**Global mean PCE(%)**: {global_mean_PCE:.2f} ± {global_std_PCE:.2f}%
**Total measurements**: {len(df)}

#### Best and Worst Samples by Average PCE

| | Sample | Mean PCE(%) | Std PCE(%) |
|---|--------|-------------|------------|
| Best sample | {highest_mean_PCE_sample[1]} | {mean_std_PCE_per_sample.loc[highest_mean_PCE_sample, "mean"]:.2f}% | {mean_std_PCE_per_sample.loc[highest_mean_PCE_sample, "std"]:.2f}% |
| Worst sample | {lowest_mean_PCE_sample[1]} | {mean_std_PCE_per_sample.loc[lowest_mean_PCE_sample, "mean"]:.2f}% | {mean_std_PCE_per_sample.loc[lowest_mean_PCE_sample, "std"]:.2f}% |

#### Top Performing Samples

| Sample | Cell | PCE(%) |
|--------|------|--------|
| **{max_PCE_display_name}** | **{max_PCE_row["cell"]}** | **{max_PCE_row["PCE(%)"]:.2f}%** |
"""

            # Add all samples (sorted by PCE descending)
            all_top_samples = highest_PCE_per_sample.sort_values("PCE(%)", ascending=False)
            for _, row in all_top_samples.iterrows():
                if row["sample"] != max_PCE_row["sample"] or row["batch"] != max_PCE_row["batch"]:
                    display_name = row.get(
                        "display_name", f"{row.get('batch', '')}_{row['sample']}"
                    )
                    markdown_output += (
                        f"| {display_name} | {row['cell']} | {row['PCE(%)']:.2f}% |\n"
                    )

            # Add scan direction comparison if available
            if "direction" in df.columns:
                forward_pce = df[df["direction"] == "Forward"]["PCE(%)"].mean()
                reverse_pce = df[df["direction"] == "Reverse"]["PCE(%)"].mean()

                markdown_output += f"""

#### Performance by Scan Direction

| Direction | Average PCE(%) | Count |
|-----------|----------------|-------|
| Forward | {forward_pce:.2f}% | {len(df[df["direction"] == "Forward"])} |
| Reverse | {reverse_pce:.2f}% | {len(df[df["direction"] == "Reverse"])} |
"""

            # Add distribution statistics
            markdown_output += f"""

#### Distribution Statistics

| Metric | Value |
|--------|-------|
| Median PCE | {df["PCE(%)"].median():.2f}% |
| Min PCE | {df["PCE(%)"].min():.2f}% |
| Max PCE | {df["PCE(%)"].max():.2f}% |
| 25th Percentile | {df["PCE(%)"].quantile(0.25):.2f}% |
| 75th Percentile | {df["PCE(%)"].quantile(0.75):.2f}% |
"""

            return markdown_output

        except Exception as e:
            logger.debug("Summary statistics failed", exc_info=True)
            return f"""
### Summary Statistics

**Error generating detailed statistics**: {str(e)}

**Basic Info**:
- Total measurements: {len(df)}
- Best Overall PCE: {df["PCE(%)"].max():.2f}% (Sample: {df.loc[df["PCE(%)"].idxmax(), "sample"]})
- Average PCE: {df["PCE(%)"].mean():.2f}%
"""

    # Getter methods
    def get_data(self):
        """Get the loaded data"""
        return self.data

    def get_unique_values(self):
        """Get unique values"""
        return self.unique_vals

    def get_omitted_data(self):
        """Get omitted data"""
        return self.omitted_data

    def get_filter_parameters(self):
        """Get filter parameters"""
        return self.filter_parameters

    def has_data(self):
        """Check if data is loaded"""
        return bool(self.data and "jvc" in self.data and not self.data["jvc"].empty)

    def get_export_data(self):
        """Get the export data for CSV download"""
        return self.export_jvc_data, self.export_curves_data

    def other_measurements(self, batch_ids):
        """The non-JV measurements of the batches' samples, by measurement type (as
        api_calls.get_all_measurements_except_JV returns them). Raises what the API raises."""
        url = self.auth_manager.url
        token = self.auth_manager.current_token
        sample_ids = get_ids_in_batch(url, token, list(batch_ids))
        return get_all_measurements_except_JV(url, token, sample_ids)


def curves_for_rows(curves, jv_rows):
    """Curves of the given JV rows, matched on sample and cell. If none match, on the part
    of the sample name after its last "_" and cell, for tables that write the same sample
    differently (e.g. "C-11" against "HZB_..._C-11"). Always a DataFrame."""
    matched = rows_matching(curves, jv_rows, ["sample", "cell"])
    logger.debug("Exact matching found %s curve records", len(matched))
    if matched.empty and all("sample" in frame.columns for frame in (jv_rows, curves)):

        def with_short_name(frame):
            return frame.assign(_short=frame["sample"].astype(str).str.split("_").str[-1])

        matched = rows_matching(
            with_short_name(curves), with_short_name(jv_rows), ["_short", "cell"]
        ).drop(columns="_short")
        logger.debug("Alternative matching found %s curve records", len(matched))
    return matched


def _condition_from_identifier(identifier) -> str:
    """The variation part of an identifier ("batch&variation"), or "Unknown"."""
    if identifier and "&" in str(identifier):
        return str(identifier).split("&", 1)[1]
    return "Unknown"


def conditions_from_inputs(identifiers, inputs: dict) -> dict:
    """Condition per identifier: the text the user typed for it, else the variation part of
    the identifier itself, else "Unknown"."""
    conditions = {}
    for identifier in identifiers:
        typed = str(inputs.get(identifier) or "").strip()
        conditions[identifier] = typed or _condition_from_identifier(identifier)
    return conditions


NOT_SELECTED_REASON = "sample/cell not selected"


def filter_summary(original_count: int, filtered, omitted, selected_items) -> dict:
    """What a filter run removed: counts (original, by sample selection, by filter
    conditions, final, retention %) and the samples the conditions removed rows of
    (_condition_groups)."""
    final_count = len(filtered)
    total_excluded = original_count - final_count
    has_reasons = len(omitted) > 0 and "filter_reason" in omitted.columns
    not_selected = (
        omitted["filter_reason"].str.contains(NOT_SELECTED_REASON, na=False)
        if has_reasons
        else pd.Series(dtype=bool)
    )
    if selected_items is None:
        by_selection, by_conditions = 0, total_excluded
    else:
        by_selection = int(not_selected.sum())
        by_conditions = int((~not_selected).sum())

    checked = omitted[~not_selected] if has_reasons else omitted.iloc[:0]
    return {
        "original": original_count,
        "by_selection": by_selection,
        "by_conditions": by_conditions,
        "final": final_count,
        "retention": (final_count / original_count) * 100 if original_count else 0.0,
        **_condition_groups(filtered, checked),
    }


DIRECTION_REASON_PREFIX = "direction != "
_DIRECTION_SHORT = {"Reverse": "rev", "Forward": "fwd"}


def _reasons(filter_reason) -> list:
    return [r.strip() for r in str(filter_reason).split(",") if r.strip()]


def _condition_groups(filtered, checked) -> dict:
    """The rows the filter conditions removed, grouped by sample (#286).

    checked holds the omitted rows of the selected samples. Rows the direction filter
    removed are left out: that filter removes the other direction of every cell, so it
    would put every sample into every group. Each sample appears once, under the sorted
    tuple of every condition any of its rows failed; a cell carries "(rev)"/"(fwd)" when
    only some of its rows were removed. Returns the number of samples checked, the groups
    ([(conditions, {sample: [cell labels]})], most conditions first) and the number of
    samples each single condition removed rows of."""
    rows = checked.assign(_reasons=[_reasons(t) for t in checked.get("filter_reason", [])])
    removed = rows[
        [not any(r.startswith(DIRECTION_REASON_PREFIX) for r in rs) for rs in rows["_reasons"]]
    ]
    samples_checked = set(filtered.get("sample", [])) | set(rows.get("sample", []))
    if removed.empty:
        return {
            "samples_checked": len(samples_checked),
            "condition_groups": [],
            "samples_per_condition": {},
        }

    kept = pd.concat([filtered, removed], ignore_index=True)
    has_direction = "direction" in kept.columns
    rows_per_cell = kept.groupby(["sample", "cell"], dropna=False).size().to_dict()
    by_sample: dict = {}
    for (sample, cell), cell_rows in removed.groupby(["sample", "cell"], dropna=False):
        conditions, cells = by_sample.setdefault(sample, (set(), []))
        for reasons in cell_rows["_reasons"]:
            conditions.update(reasons)
        label = str(cell)
        if has_direction and len(cell_rows) < rows_per_cell[(sample, cell)]:
            directions = sorted(
                {_DIRECTION_SHORT.get(d, str(d)) for d in cell_rows["direction"].dropna()},
                reverse=True,
            )
            if directions:
                label += " (%s)" % ", ".join(directions)
        cells.append(label)

    grouped: dict = {}
    per_condition: dict = {}
    for sample, (conditions, cells) in by_sample.items():
        grouped.setdefault(tuple(sorted(conditions)), {})[sample] = sorted(cells)
        for condition in conditions:
            per_condition[condition] = per_condition.get(condition, 0) + 1
    return {
        "samples_checked": len(samples_checked),
        "condition_groups": sorted(grouped.items(), key=lambda g: (-len(g[0]), g[0])),
        "samples_per_condition": dict(sorted(per_condition.items())),
    }


def condition_report(summary: dict) -> list:
    """The lines of the "Removed by filter conditions" part of the Filtering Results:
    the condition groups with their samples and cells, then the samples per condition."""
    if not summary["condition_groups"]:
        return []
    checked = summary["samples_checked"]

    def share(n):
        percent = 100 * n / checked if checked else 0.0
        return "%d sample%s, %.1f%% of total" % (n, "" if n == 1 else "s", percent)

    lines = [
        "",
        "📋 Removed by filter conditions (each sample once, under every condition its "
        "cells failed; total = %d samples checked):" % checked,
    ]
    for conditions, samples in summary["condition_groups"]:
        lines += ["", "• %s: (%s)" % (", ".join(conditions), share(len(samples)))]
        for sample in sorted(samples, key=str):
            lines.append("     %s [%s]" % (sample, ", ".join(samples[sample])))
    lines += ["", "─" * 60, "Samples per condition:"]
    for condition, n in summary["samples_per_condition"].items():
        lines.append("   %s  (%s)" % (condition, share(n)))
    return lines


FILTER_SUMMARY_SHEET = "Filter_summary"


def write_filter_summary_sheet(wb, summary: dict):
    """The Filtering Results as a sheet (#286): the record counts, the share of samples
    checked per combination of conditions, the samples of each combination with their
    cells, and the share per single condition."""
    checked = summary["samples_checked"]

    def share(n):
        return round(100 * n / checked, 1) if checked else 0.0

    sheet = wb.create_sheet(title=FILTER_SUMMARY_SHEET)
    rows = [
        ["Filtering Results"],
        ["Original dataset (records)", summary["original"]],
        ["Excluded by sample selection (records)", summary["by_selection"]],
        ["Excluded by filter conditions (records)", summary["by_conditions"]],
        ["Final dataset (records)", summary["final"]],
        ["Retention rate (%)", round(summary["retention"], 1)],
        ["Samples checked", checked],
        [],
        ["Removed by combined filter conditions (each sample once)"],
        ["Conditions", "Samples", "% of total"],
    ]
    groups = summary["condition_groups"]
    rows += [[", ".join(c), len(s), share(len(s))] for c, s in groups]
    rows += [[], ["Samples per combination"], ["Conditions", "Sample", "Cells"]]
    for conditions, samples in groups:
        for sample in sorted(samples, key=str):
            rows.append([", ".join(conditions), sample, ", ".join(samples[sample])])
    rows += [
        [],
        ["Removed per individual filter condition"],
        ["Condition", "Samples", "% of total"],
    ]
    rows += [[c, n, share(n)] for c, n in summary["samples_per_condition"].items()]
    for row in rows:
        sheet.append(row)
    sheet.column_dimensions["A"].width = 48
    sheet.column_dimensions["B"].width = 28
    return sheet


# Excel column of each plotted variable (PCE -> PCE(%)).
EXPORT_COLUMNS = {
    "PCE": "PCE(%)",
    "Voc": "Voc(V)",
    "Jsc": "Jsc(mA/cm2)",
    "FF": "FF(%)",
    "Voc x FF": "Voc x FF(V%)",
    "R_ser": "R_series(Ohmcm2)",
    "R_shu": "R_shunt(Ohmcm2)",
    "V_mpp": "V_mpp(V)",
    "J_mpp": "J_mpp(mA/cm2)",
    "P_mpp": "P_mpp(mW/cm2)",
}

_GROUPING_COLUMNS = {
    "by Variable": "condition",
    "by Sample": "sample",
    "by Cell": "cell",
    "by Scan Direction": "direction",
}

_NOT_EXPORTED_BOXPLOTS = (
    "Correlation (heatmap)",
    "Correlation (scatter matrix)",
    "Plot Voc, Jsc, FF, PCE",
)


def build_analysis_workbook(filtered, omitted, filter_params, plot_selections, filter_results=None):
    """The Excel analysis export: an "All_data" sheet with the filtered rows, a
    "Filter_summary" sheet if filter_results (filter_summary of the last Apply Filter) is
    given, then one sheet (data plus statistics) per variable of every selected boxplot.
    Jsc and J_mpp are exported negative and P_mpp positive, as the app shows them everywhere."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    export_data = filtered

    main_sheet = wb.create_sheet(title="All_data")
    for r in dataframe_to_rows(export_data, index=True, header=True):
        main_sheet.append(r)
    if filter_results is not None:
        write_filter_summary_sheet(wb, filter_results)

    filtered_info = (
        omitted if omitted is not None else pd.DataFrame(),
        filter_params,
    )
    for plot_type, option1, option2, *_ in plot_selections:
        if plot_type not in ["Boxplot", "Boxplot (omitted)"] or option1 in _NOT_EXPORTED_BOXPLOTS:
            continue
        # "The big 4" is one combined boxplot of all four parameters, so it gets a sheet per
        # parameter, as picking each of them separately would.
        var_y_list = (
            ["Voc", "Jsc", "FF", "PCE"] if option1 == "The big 4: Voc, Jsc, FF, PCE" else [option1]
        )
        if option2 == "by Batch":
            grouping_col = (
                "batch_for_plotting" if "batch_for_plotting" in filtered.columns else "batch"
            )
        else:
            grouping_col = _GROUPING_COLUMNS.get(option2, "condition")
        for var_y in var_y_list:
            name_y = EXPORT_COLUMNS.get(var_y, var_y + "(%)")
            stats_df = export_data.groupby(grouping_col)[name_y].describe()
            wb = save_combined_excel_data(
                "", wb, export_data, filtered_info, grouping_col, name_y, var_y, stats_df
            )
    return wb
