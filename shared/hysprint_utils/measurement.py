"""
measurement.py
Widget-free base for the apps that load one NOMAD measurement type for the samples of some
batches (AbsPL, EQE, NMR, TRPL, XRD; #299). The Dash callbacks will call this layer, so each
app moves onto it as the first step of its Dash port.

A subclass sets MEASUREMENT_TYPE and implements `_build_from_raw` (its own table building);
RowTableMixin adds the table, filters and exports for apps with one row per measurement:

    class AbsPlDataManager(RowTableMixin, MeasurementDataManager):
        MEASUREMENT_TYPE = ENTRY_TYPES["abspl"]

        def _build_from_raw(self, raw, descriptions):
            rows = [...]                       # validated rows, bad ones skipped and logged
            return self.set_rows(rows)

Nothing here words a status for the user beyond NOT_LOADED: the GUI does that.
"""

from __future__ import annotations

import json
import logging
from typing import ClassVar

import pandas as pd

from hysprint_utils.api_calls import get_all_eqe, get_ids_in_batch, get_sample_description
from hysprint_utils.table_utils import csv_safe, pivot_by_group

logger = logging.getLogger(__name__)

NOT_LOADED = "No data loaded."


class MeasurementDataManager:
    """Load one NOMAD measurement type for the samples of some batches."""

    MEASUREMENT_TYPE: ClassVar[str] = ""  # e.g. ENTRY_TYPES["eqe"]

    def __init__(self, url: str, token: str) -> None:
        self.url = url
        self.token = token

    @property
    def is_loaded(self) -> bool:
        raise NotImplementedError

    def load(self, batch_ids) -> bool:
        """Fetch and build. False when the batches have no data of this type; API errors are
        raised for the caller to show."""
        raw, descriptions = self.fetch_raw(batch_ids)
        if not raw:
            return False
        return self._build_from_raw(raw, descriptions)

    def fetch_raw(self, batch_ids) -> tuple[dict, dict]:
        """(measurements by sample id, descriptions by sample id), the shapes `load_offline`
        reads from a demo file. Descriptions are asked only for samples that have data.
        Override to add another source (TRPL: entries in the batch's upload)."""
        if not self.MEASUREMENT_TYPE:
            raise TypeError(f"{type(self).__name__} sets no MEASUREMENT_TYPE")
        sample_ids = get_ids_in_batch(self.url, self.token, list(batch_ids))
        if not sample_ids:
            return {}, {}
        raw = get_all_eqe(self.url, self.token, sample_ids, eqe_type=self.MEASUREMENT_TYPE)
        if not raw:
            return {}, {}
        return raw, get_sample_description(self.url, self.token, list(raw))

    def load_offline(self, fixture_path) -> bool:
        """Load the demo / test file: {"measurements": ..., "descriptions": ...}."""
        with open(fixture_path, encoding="utf-8") as f:
            fx = json.load(f)
        return self._build_from_raw(fx["measurements"], fx["descriptions"])

    def _build_from_raw(self, raw: dict, descriptions: dict) -> bool:
        raise NotImplementedError


class RowTableMixin:
    """One row per measurement: range filters, a summary, CSV and pivot exports.

    Rows keep their index through filtering, so a row is the same row before and after.
    """

    data: pd.DataFrame | None = None
    original_data: pd.DataFrame | None = None
    _filter_log: list[str]

    def set_rows(self, rows: list[dict]) -> bool:
        """Store validated rows as the table and clear the filters. False for no rows."""
        if not rows:
            return False
        self.data = pd.DataFrame(rows)
        self.original_data = self.data.copy()
        self._filter_log = []
        return True

    @property
    def is_loaded(self) -> bool:
        return self.data is not None and not self.data.empty

    @property
    def numeric_columns(self) -> list[str]:
        if self.data is None:
            return []
        return self.data.select_dtypes(include="number").columns.tolist()

    @property
    def filter_log(self) -> list[str]:
        """The filters applied since loading or the last reset, as "column in [lo, hi]"."""
        return list(getattr(self, "_filter_log", []))

    @property
    def filter_summary(self) -> str:
        if self.original_data is None or self.original_data.empty:
            return NOT_LOADED
        return f"Showing {len(self.data)} of {len(self.original_data)} measurements."

    def apply_filter(self, column: str, min_val: float, max_val: float) -> tuple[bool, str]:
        """Keep the rows with min_val <= column <= max_val. Returns (success, message)."""
        if self.original_data is None or self.original_data.empty:
            return False, NOT_LOADED
        if column not in self.data.columns:
            return False, f"Column '{column}' not found."
        if min_val > max_val:
            return False, f"Min ({min_val:.4g}) cannot be greater than max ({max_val:.4g})."
        before = len(self.data)
        self.data = self.data[self.data[column].between(min_val, max_val)]
        self._filter_log.append(f"{column} in [{min_val:.4g}, {max_val:.4g}]")
        return True, f"Removed {before - len(self.data)} rows. {self.filter_summary}"

    def reset_filters(self) -> None:
        if self.original_data is None:
            return
        self.data = self.original_data.copy()
        self._filter_log = []

    def get_column_range(self, column: str) -> tuple[float, float]:
        return float(self.data[column].min()), float(self.data[column].max())

    def to_csv_string(self, include_arrays: bool = False) -> str:
        """The current rows as CSV, spreadsheet formulas neutralised. Array columns (spectra,
        time axes) are left out unless include_arrays: one cell per spectrum is unreadable."""
        if self.data is None:
            return ""
        table = self.data
        if not include_arrays:
            # judged on all loaded rows, so a filter that leaves none still drops the arrays
            source = table if self.original_data is None else self.original_data
            arrays = {c for c in source.columns if any(isinstance(v, list) for v in source[c])}
            table = table[[c for c in table.columns if c not in arrays]]
        return csv_safe(table).to_csv()

    def get_pivot_table(self, value_col: str, group_col: str) -> pd.DataFrame:
        """One column per group, one row per measurement in it (every measurement is kept)."""
        return pivot_by_group(self.data, value_col, group_col)
