"""
data_manager.py - Phoenix Batch Summary
Widget-free: finds a batch in NOMAD, reads its samples (with the variation of each sub-batch)
and their JV measurements, builds one row per JV curve and works out what the page shows. The
GUI calls this layer, and a Dash page can call it unchanged: no ipywidgets, no IPython.display,
no print, no HTML, no token lookup of its own, no user data in module variables.

Ported from the prototype "JV-dashboard v0.1" by Amran Al-Ashouri (batch_summary/nomad_api.py
and jv.py), whose JV logic was in turn adapted from this repo's JV-Analysis app.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from typing import Any

import pandas as pd
from pydantic import BaseModel, ValidationError, field_validator

from hysprint_utils.api_calls import get_user_groups, query_all
from hysprint_utils.config import ENTRY_TYPES
from hysprint_utils.measurement import NOT_LOADED
from hysprint_utils.schemas import FloatList

logger = logging.getLogger(__name__)

MEASUREMENT_TYPE = ENTRY_TYPES["jv"]
JV_PAGE_SIZE = 50  # JV archives with all their curves: small pages

ALL = "all"  # the "All light measurements" choice
LABEL_LENGTH = 80  # longest variation text in a hover label

# Columns of the JV table (units as in the schema; FF converted from a fraction to %).
VOC, JSC, FF, PCE = "Voc(V)", "Jsc(mA/cm2)", "FF(%)", "PCE(%)"
# (column, short name, axis title)
PARAMETERS = [
    (VOC, "Voc", "Voc [V]"),
    (JSC, "Jsc", "Jsc [mA/cm²]"),
    (FF, "FF", "FF [%]"),
    (PCE, "PCE", "PCE [%]"),
]
# Filter ranges: key -> (column, label, unit). Empty min/max = no limit.
RANGE_PARAMETERS = {
    "voc": (VOC, "Voc", "V"),
    "jsc": (JSC, "Jsc", "mA/cm²"),
    "ff": (FF, "FF", "%"),
    "pce": (PCE, "PCE", "%"),
}
Ranges = dict[str, tuple[float | None, float | None]]
PANELS = ("performance", "curves")

_SAMPLE_ID = re.compile(r"^(?P<batch>.+)_(?P<sub>[^_]+)_C-(?P<number>\d+)$")
_DIRECTION_TOKENS = re.compile(r"(forward|reverse|light|dark|for|fwd|rev)", re.IGNORECASE)
# Measurement label at the end of the file name part after the sample ID:
# 'L.1', 'l2', 'l_2', 'light2', 'D.1', 'dark1'
_LIGHT_DARK = re.compile(
    r"(?:^|[._\-\s])(?P<kind>light|dark|l|d)[._\-\s]?(?P<number>\d+)$", re.IGNORECASE
)


# ---------------------------------------------------------------- models


class BatchEntry(BaseModel):
    """One batch entry: the same batch can be uploaded to several NOMAD projects (uploads)."""

    lab_id: str
    entry_id: str
    upload_id: str = ""
    upload_name: str = ""
    created: str = ""
    jv_count: int = 0
    groups: list[str] = []  # ids of the NOMAD groups the upload is shared with
    in_group: bool = False  # shared with the app's group


class Curve(BaseModel):
    """One jv_curve item as the app reads it. A curve that fails validation is skipped and
    logged; the rest of the measurement still loads."""

    cell_name: str = ""
    scan_direction: str | None = None
    light_intensity: float | None = None
    open_circuit_voltage: float | None = None
    short_circuit_current_density: float | None = None
    fill_factor: float | None = None
    efficiency: float | None = None
    voltage: FloatList = None
    current_density: FloatList = None

    @field_validator("cell_name", mode="before")
    @classmethod
    def text(cls, v):
        return "" if v is None else str(v)


class PanelSettings(BaseModel):
    measurement: str = ""  # "" = the default (the first light measurement)
    sub_batches: str = ""  # comma-separated, "" = all


class Settings(BaseModel):
    """Everything the page lets the user set, for both JV panels."""

    ranges: Ranges = {}
    performance: PanelSettings = PanelSettings()
    curves: PanelSettings = PanelSettings()


# ---------------------------------------------------------------- names and labels


def split_sample_id(sample_id: str) -> tuple[str, str, int | None]:
    """'HZB_SeBe_4_A_C-1' -> ('HZB_SeBe_4', 'A', 1). Unknown formats: (id, '', None)."""
    m = _SAMPLE_ID.match(sample_id)
    return (m["batch"], m["sub"], int(m["number"])) if m else (sample_id, "", None)


def variable_label(sub_batch: str, description: str) -> str:
    """'A: S_wide'; long variation texts are shortened (the full text is in the list)."""
    text = f"{sub_batch}: {description}" if description else sub_batch
    return text if len(text) <= LABEL_LENGTH else text[: LABEL_LENGTH - 1] + "…"


def scan_direction(curve: Curve) -> str:
    """'Forward' or 'Reverse': NOMAD's scan_direction where the entry has it (newer
    normalizers derive it), else read from the cell name ('a_for', 'b_rev'). A name without a
    direction counts as reverse, as in the prototype."""
    if curve.scan_direction:
        return "Forward" if curve.scan_direction.lower().startswith("f") else "Reverse"
    text = curve.cell_name.lower()
    return "Forward" if ("for" in text or "fwd" in text) else "Reverse"


def is_illuminated(curve: Curve) -> bool:
    """False for 'dark' in the cell name or a light intensity of 0. A missing intensity counts
    as illuminated. (The prototype read 0 as 100.) Dark files that report 100 mW/cm² are
    caught by their file label instead (D.1, dark1)."""
    if "dark" in curve.cell_name.lower():
        return False
    return curve.light_intensity is None or curve.light_intensity > 0


def measurement_label(file_name: str, sample_id: str) -> tuple[str, str, int | None, str]:
    """(key, kind, number, label as written) of a JV measurement from its file name. The part
    between the sample ID and '.jv' holds the researcher's label: 'L.2', 'l2', 'l_2', 'light2'
    -> key 'L2'; 'D.1', 'dark1' -> 'D1' (dark). Other labels ('px3': one file per pixel) are
    kept as they are, without kind and number.
    'HZB_SeBe_4_B_C-4.1794401068_SeBe4-04_l1.jv.txt' -> ('L1', 'L', 1, 'l1');
    'HZB_KP_41_F_C-16.D.1.jv.txt' -> ('D1', 'D', 1, 'D.1')"""
    name = re.sub(r"\.archive\.json$", "", str(file_name).replace("\\", "/").split("/")[-1])
    if sample_id and name.startswith(sample_id):
        name = name[len(sample_id) :]
    rest = re.sub(r"\.jv(\..*)?$", "", name, flags=re.IGNORECASE).strip("._- ")
    m = _LIGHT_DARK.search(rest)
    if not m:
        return rest, "", None, rest
    kind = "D" if m["kind"].lower().startswith("d") else "L"
    return f"{kind}{int(m['number'])}", kind, int(m["number"]), m.group(0).lstrip("._- ")


def parse_sub_batches(text: str | None) -> list[str]:
    """'F, J, H, J' -> ['F', 'J', 'H']: each name once (case ignored), in the order written."""
    seen: dict[str, str] = {}
    for name in (s.strip() for s in (text or "").split(",")):
        if name:
            seen.setdefault(name.casefold(), name)
    return list(seen.values())


# ---------------------------------------------------------------- the JV table


def jv_table(measurements: list[dict[str, Any]], descriptions: dict[str, str]) -> pd.DataFrame:
    """One row per JV curve (scan) with its sample, sub-batch, variable, cell, direction, the
    four parameters and the curve points. measurements: [{'data': ..., 'metadata': ...}].

    Jsc is shown positive (|Jsc|): a deliberate exception for this app, at the Phoenix group's
    request; JV-Analysis shows it negative. FF: NOMAD stores a fraction, shown in %."""
    rows = []
    for archive in measurements:
        data, meta = archive.get("data") or {}, archive.get("metadata") or {}
        file_name = str(data.get("data_file") or meta.get("mainfile") or "")
        for sample in data.get("samples") or []:
            sample_id = sample.get("lab_id") if isinstance(sample, dict) else None
            if not sample_id:
                continue
            label, kind, iteration, written = measurement_label(file_name, sample_id)
            _, sub_batch, number = split_sample_id(sample_id)
            description = descriptions.get(sample_id, "")
            for raw in data.get("jv_curve") or []:
                try:
                    curve = Curve.model_validate(raw)
                except ValidationError as error:
                    logger.warning(
                        "Skipped a curve of %s (%s): %s", file_name, sample_id, error.errors()[0]
                    )
                    continue
                name = curve.cell_name
                jsc = curve.short_circuit_current_density
                rows.append(
                    {
                        "sample_id": sample_id,
                        "sub_batch": sub_batch,
                        "sample_number": number,
                        "description": description,
                        "variable": variable_label(sub_batch, description),
                        "cell": _DIRECTION_TOKENS.sub("", name).strip("_- ") or name,
                        "direction": scan_direction(curve),
                        "illuminated": is_illuminated(curve),
                        "status": label,
                        "label": written,
                        "kind": kind,
                        "iteration": iteration,
                        "measurement": meta.get("entry_id", ""),
                        VOC: curve.open_circuit_voltage,
                        JSC: abs(jsc) if jsc is not None else None,
                        FF: 100 * curve.fill_factor if curve.fill_factor is not None else None,
                        PCE: curve.efficiency,
                        "voltage": curve.voltage or [],
                        "current_density": curve.current_density or [],
                    }
                )
    table = pd.DataFrame(rows)
    if not table.empty:
        for column in (VOC, JSC, FF, PCE):
            table[column] = pd.to_numeric(table[column], errors="coerce")
        table = table.sort_values(
            ["sub_batch", "sample_number", "cell", "direction"], kind="stable"
        )
        first = table.groupby("sub_batch", sort=False)["description"].first()
        # one label per sub-batch
        table["variable"] = [variable_label(s, first[s]) for s in table["sub_batch"]]
    return table.reset_index(drop=True)


def usable(table: pd.DataFrame) -> pd.DataFrame:
    """Illuminated scans with physical values (PCE > 0, 0 < FF <= 100, Voc > 0); dead pixels
    are left out. Dark means 'dark' in the cell name, a light intensity of 0, or a label D1,
    D2 ... in the file name."""
    if table.empty:
        return table
    dark = table["kind"] == "D"
    keep = (
        table["illuminated"]
        & ~dark
        & (table[PCE] > 0)
        & (table[FF] > 0)
        & (table[FF] <= 100)
        & (table[VOC] > 0)
    )
    return table[keep.fillna(False)]


def range_problems(ranges: Ranges) -> list[str]:
    return [
        f"{RANGE_PARAMETERS[key][1]}: the minimum {low:g} is larger than the maximum {high:g}."
        for key, (low, high) in ranges.items()
        if low is not None and high is not None and low > high
    ]


def apply_ranges(table: pd.DataFrame, ranges: Ranges) -> tuple[pd.DataFrame, list[dict]]:
    """Leave out scans outside the valid ranges (like the JV app's filter conditions, e.g.
    FF < 89). Returns the kept scans and, per limit, how many scans it removed (counted in
    order, each scan once)."""
    removed: list[dict[str, Any]] = []
    for key in RANGE_PARAMETERS:
        low, high = ranges.get(key, (None, None))
        column, label, unit = RANGE_PARAMETERS[key]
        for bound, sign in ((low, "<"), (high, ">")):
            if bound is None or table.empty:
                continue
            values = table[column]
            drop = (values < bound if sign == "<" else values > bound).fillna(False)
            if drop.any():
                removed.append(
                    {"rule": f"{label} {sign} {bound:g} {unit}", "scans": int(drop.sum())}
                )
            table = table[~drop]
    return table, removed


def filter_text(ranges: Ranges) -> str:
    """'Voc ≥ 1.3 V, FF ≤ 90 %', or '' without a filter."""
    parts = []
    for key, (_, label, unit) in RANGE_PARAMETERS.items():
        low, high = ranges.get(key, (None, None))
        if low is not None:
            parts.append(f"{label} ≥ {low:g} {unit}")
        if high is not None:
            parts.append(f"{label} ≤ {high:g} {unit}")
    return ", ".join(parts)


def file_overview(table: pd.DataFrame) -> list[dict[str, Any]]:
    """How many JV files the batch has per label, as written by the researchers: light ones
    by number, then dark, then other labels ('px3') and files without label.
    [{'label': 'L.1', 'kind': 'L', 'files': 29}, ...]"""
    if table.empty:
        return []
    files = table.drop_duplicates("measurement")
    groups = []
    keys = [files["kind"], files["iteration"].fillna(-1)]
    for (kind, iteration), rows in files.groupby(keys, sort=False):
        if not kind:  # other labels: one entry each
            for label, n in rows["label"].value_counts().items():
                groups.append(
                    {"label": label or "", "kind": "", "files": int(n), "order": (2, label or "~")}
                )
            continue
        written = " / ".join(rows["label"].value_counts().index)
        groups.append(
            {
                "label": written,
                "kind": kind,
                "files": int(len(rows)),
                "order": (0 if kind == "L" else 1, iteration),
            }
        )
    groups.sort(key=lambda g: g.pop("order"))
    return groups


def files_text(files: list[dict[str, Any]]) -> str:
    """'JV files: L.1 29, L.2 27 · dark (not used): D.1 29'"""
    if not files:
        return "no JV files"

    def part(kinds):
        return ", ".join(
            f"{f['label'] or 'without label'} {f['files']}" for f in files if f["kind"] in kinds
        )

    light, other, dark = part(["L"]), part([""]), part(["D"])
    text = "JV files: " + ", ".join(p for p in (light, other) if p)
    return text + (f" · dark (not used): {dark}" if dark else "")


def samples_text(n: int) -> str:
    """'1 sample', '29 samples'."""
    return f"{n} sample" if n == 1 else f"{n} samples"


def measurement_options(table: pd.DataFrame) -> list[dict[str, str]]:
    """Choices for a 'Measurement' dropdown: each light measurement found, named as the
    researchers wrote it ('L.1 (29 samples)'; several spellings: 'L.1 / l1'), the first is
    the default; then all. Only 'all' if the file names carry no light-measurement numbers."""
    every_label = "All light measurements"
    if not table.empty:
        every_label += f" ({samples_text(table['sample_id'].nunique())})"
    every = {"value": ALL, "label": every_label}
    if table.empty or not (table["kind"] == "L").any():
        return [every]
    light = table[table["kind"] == "L"]
    options = []
    for number in sorted(light["iteration"].dropna().unique()):
        rows = light[light["iteration"] == number]
        written = " / ".join(rows["label"].value_counts().index)  # most common spelling first
        options.append(
            {
                "value": f"L{int(number)}",
                "label": f"{written} ({samples_text(rows['sample_id'].nunique())})",
            }
        )
    return options + [every]


def select_measurement(table: pd.DataFrame, choice: str) -> pd.DataFrame:
    """'all': every light measurement; 'L2': only the measurements labelled L.2, l2 ..."""
    if table.empty or not choice or choice == ALL:
        return table
    return table[table["status"].astype(str).str.casefold() == choice.casefold()]


def select_sub_batches(table: pd.DataFrame, wanted: list[str]) -> tuple[pd.DataFrame, list[str]]:
    """Only the listed sub-batches (case ignored); an empty list keeps all. Also returns the
    names that are not sub-batches of this table."""
    if not wanted or table.empty:
        return table, []
    known = {str(s).casefold(): s for s in table["sub_batch"].unique()}
    unknown = [w for w in wanted if w.casefold() not in known]
    keep = {known[w.casefold()] for w in wanted if w.casefold() in known}
    return table[table["sub_batch"].isin(keep)], unknown


def sub_batch_order(table: pd.DataFrame) -> list[str]:
    """Sub-batches in order (A, B, ...)."""
    if table.empty:
        return []
    return list(dict.fromkeys(table.sort_values(["sub_batch", "sample_number"])["sub_batch"]))


def best_devices(table: pd.DataFrame) -> pd.DataFrame:
    """Per sub-batch the scans of its best device: the sample and cell with the highest PCE,
    both scan directions of that measurement."""
    picked = []
    for sub_batch in sub_batch_order(table):
        rows = table[table["sub_batch"] == sub_batch]
        best = rows.loc[rows[PCE].idxmax()]
        picked.append(
            rows[
                (rows["sample_id"] == best["sample_id"])
                & (rows["cell"] == best["cell"])
                & (rows["measurement"] == best["measurement"])
            ]
        )
    return pd.concat(picked) if picked else table.iloc[0:0]


def why_empty(picked, valid, removed, wanted, usable_scans: int) -> str:
    """Why a panel shows nothing, so that a forgotten filter isn't mistaken for missing data."""
    if usable_scans == 0:
        return "No usable JV data for this batch"
    if picked.empty:
        return "No scans for this measurement: choose another one"
    if valid.empty:
        rules = ", ".join(f"{r['rule']}: {r['scans']}" for r in removed)
        return (
            f"All {len(picked)} scans are outside the Filter ({rules})."
            "<br>Change or clear the Filter."
        )
    if wanted:
        return (
            f"No JV data in the sub-batches {', '.join(wanted)}: change the list or leave it empty"
        )
    return "No usable JV data for this batch"


# ---------------------------------------------------------------- NOMAD lookups


def find_batch_entries(url: str, token: str, lab_id: str) -> list[BatchEntry]:
    """The entries of batch lab_id, one per upload (project), ids and names only."""
    rows = query_all(
        url,
        token,
        "entries/query",
        {
            "owner": "visible",
            "query": {"entry_type": ENTRY_TYPES["batch"], "results.eln.lab_ids": lab_id},
            "required": {
                "include": [
                    "entry_id",
                    "upload_id",
                    "upload_name",
                    "upload_create_time",
                    "viewer_groups",
                    "writer_groups",
                ]
            },
        },
    )
    per_upload: dict[str, BatchEntry] = {}
    for row in rows:
        groups = sorted(set(row.get("viewer_groups") or []) | set(row.get("writer_groups") or []))
        upload_id = row.get("upload_id", "")
        if upload_id in per_upload:
            known = per_upload[upload_id]
            known.groups = sorted(set(known.groups) | set(groups))
            continue
        per_upload[upload_id] = BatchEntry(
            lab_id=lab_id,
            entry_id=row["entry_id"],
            upload_id=upload_id,
            upload_name=str(row.get("upload_name") or ""),
            created=str(row.get("upload_create_time") or "")[:10],
            groups=groups,
        )
    return list(per_upload.values())


def jv_counts(url: str, token: str, upload_ids: list[str]) -> dict[str, int]:
    """Number of JV measurements per upload (entry ids only)."""
    if not upload_ids:
        return {}
    rows = query_all(
        url,
        token,
        "entries/query",
        {
            "owner": "visible",
            "query": {"entry_type": MEASUREMENT_TYPE, "upload_id:any": sorted(set(upload_ids))},
            "required": {"include": ["entry_id", "upload_id"]},
        },
    )
    return dict(Counter(row.get("upload_id", "") for row in rows))


def choose_batch(candidates: list[BatchEntry], upload_id: str | None = None) -> BatchEntry | None:
    """The entry to show: the requested upload if given; else, among the uploads shared with
    the group (all of them if none is), the one with the most JV data, then the newest."""
    if upload_id:
        return next((b for b in candidates if b.upload_id == upload_id), None)
    pool = [b for b in candidates if b.in_group] or candidates
    if not pool:
        return None
    return max(pool, key=lambda b: (b.jv_count, b.created))


def batch_sample_ids(url: str, token: str, batch_entry_id: str) -> list[str]:
    """Lab ids of the samples (entities) of one batch entry."""
    rows = query_all(
        url,
        token,
        "entries/archive/query",
        {
            "owner": "visible",
            "query": {"entry_id": batch_entry_id},
            "required": {"data": {"entities": "*", "lab_id": "*"}},
        },
    )
    if not rows:
        return []
    entities = ((rows[0].get("archive") or {}).get("data") or {}).get("entities") or []
    return [e["lab_id"] for e in entities if isinstance(e, dict) and e.get("lab_id")]


def batch_samples(url: str, token: str, sample_ids: list[str], upload_id: str) -> dict[str, dict]:
    """{sample lab_id: {'entry_id', 'description'}} of the samples in the batch's own upload.
    The same batch can be uploaded several times; samples (and their variation text) of other
    uploads must not mix in."""
    if not sample_ids:
        return {}
    rows = query_all(
        url,
        token,
        "entries/archive/query",
        {
            "owner": "visible",
            "query": {
                "results.eln.lab_ids:any": sample_ids,
                "entry_type": ENTRY_TYPES["sample"],
                "upload_id": upload_id,
            },
            "required": {
                "data": {"lab_id": "*", "description": "*"},
                "metadata": {"entry_id": "*"},
            },
            "pagination": {"page_size": 200},
        },
    )
    found: dict[str, dict[str, str]] = {}
    for row in rows:
        archive = row.get("archive") or {}
        data = archive.get("data") or {}
        if data.get("lab_id"):
            found.setdefault(
                data["lab_id"],
                {
                    "entry_id": (archive.get("metadata") or {}).get("entry_id", ""),
                    "description": str(data.get("description") or ""),
                },
            )
    return found


def jv_measurements(url: str, token: str, sample_entry_ids: list[str]) -> list[dict[str, Any]]:
    """JV entries (in any upload) that reference these sample entries:
    [{'data': ..., 'metadata': ...}]."""
    entry_ids = [e for e in sample_entry_ids if e]
    if not entry_ids:
        return []
    rows = query_all(
        url,
        token,
        "entries/archive/query",
        {
            "owner": "visible",
            "query": {
                "entry_references.target_entry_id:any": entry_ids,
                "entry_type": MEASUREMENT_TYPE,
            },
            "required": {
                "data": {"samples": "*", "jv_curve": "*", "data_file": "*"},
                "metadata": {"mainfile": "*", "upload_id": "*", "entry_id": "*"},
            },
            "pagination": {"page_size": JV_PAGE_SIZE},
        },
    )
    return [row["archive"] for row in rows if row.get("archive")]


# ---------------------------------------------------------------- the data manager


class PhoenixDataManager:
    """One batch at a time. load(lab_id) reads NOMAD, load_offline(path) the demo file; then
    summary(settings) gives everything the page shows, without reading NOMAD again."""

    def __init__(self, url: str = "", token: str = "", group_name: str = "") -> None:
        self.url = url
        self.token = token
        self.group_name = group_name
        self.batch = ""
        self.candidates: list[BatchEntry] = []
        self.chosen: BatchEntry | None = None
        self.sample_ids: list[str] = []
        self.samples: dict[str, dict[str, str]] = {}
        self.table = pd.DataFrame()

    @property
    def is_loaded(self) -> bool:
        return self.chosen is not None

    # -------------------------------------------------------------- loading

    def find_candidates(self, lab_id: str) -> list[BatchEntry]:
        """The uploads that hold batch lab_id, with their JV counts and whether they are shared
        with the group."""
        candidates = find_batch_entries(self.url, self.token, lab_id)
        counts = jv_counts(self.url, self.token, [c.upload_id for c in candidates])
        group_ids = self._group_ids()
        for c in candidates:
            c.jv_count = counts.get(c.upload_id, 0)
            c.in_group = bool(group_ids & set(c.groups))
        return candidates

    def _group_ids(self) -> set[str]:
        if not self.group_name:
            return set()
        groups = get_user_groups(self.url, self.token)
        return {g["group_id"] for g in groups if g["group_name"] == self.group_name}

    def load(self, lab_id: str, upload_id: str | None = None) -> bool:
        """Read batch lab_id (from upload_id, or the upload choose_batch picks). False when
        NOMAD has no such batch (in that upload); API errors are raised for the GUI to show."""
        self._clear()
        candidates = self.find_candidates(lab_id)
        chosen = choose_batch(candidates, upload_id)
        if chosen is None:
            return False
        sample_ids = batch_sample_ids(self.url, self.token, chosen.entry_id)
        samples = batch_samples(self.url, self.token, sample_ids, chosen.upload_id)
        measurements = jv_measurements(
            self.url, self.token, [info["entry_id"] for info in samples.values()]
        )
        self._set(lab_id, candidates, chosen, sample_ids, samples, measurements)
        return True

    def load_offline(self, path) -> bool:
        """The demo / test file: what load() reads from NOMAD, saved as JSON
        ({'batch', 'candidates', 'chosen_upload_id', 'sample_ids', 'samples', 'measurements'})."""
        self._clear()
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        candidates = [BatchEntry.model_validate(c) for c in saved["candidates"]]
        chosen = choose_batch(candidates, saved.get("chosen_upload_id"))
        if chosen is None:
            return False
        self._set(
            saved["batch"],
            candidates,
            chosen,
            saved["sample_ids"],
            saved["samples"],
            saved["measurements"],
        )
        return True

    def _clear(self) -> None:
        self.batch, self.candidates, self.chosen = "", [], None
        self.sample_ids, self.samples, self.table = [], {}, pd.DataFrame()

    def _set(self, batch, candidates, chosen, sample_ids, samples, measurements) -> None:
        self.batch, self.candidates, self.chosen = batch, candidates, chosen
        self.sample_ids, self.samples = list(sample_ids), dict(samples)
        descriptions = {sid: info.get("description", "") for sid, info in self.samples.items()}
        self.table = jv_table(measurements, descriptions)

    # -------------------------------------------------------------- what the page shows

    @property
    def descriptions(self) -> dict[str, str]:
        return {sid: info.get("description", "") for sid, info in self.samples.items()}

    def summary(self, settings: Settings | None = None) -> dict[str, Any]:
        """Samples, variables, measurement choices and both JV panels for these settings.
        Each JV panel has its own measurement and sub-batch choice; the Filter (valid ranges)
        applies to both panels and to the best PCE per sample: a scan outside it is treated as
        not valid. Raises ValueError for a min above its max or an unknown measurement."""
        if not self.is_loaded:
            raise ValueError(NOT_LOADED)
        settings = settings or Settings()
        ranges = {k: settings.ranges.get(k, (None, None)) for k in RANGE_PARAMETERS}
        problems = range_problems(ranges)
        if problems:
            raise ValueError(" ".join(problems))
        table = self.table
        physical = usable(table)
        options = measurement_options(physical)
        known = {o["value"] for o in options}

        def panel(choice: str, subs: str) -> dict[str, Any]:
            choice = choice or options[0]["value"]
            if choice not in known:
                raise ValueError(
                    f"There is no measurement '{choice}' in this batch. Choose one from the list."
                )
            picked = select_measurement(physical, choice)
            valid, removed = apply_ranges(picked, ranges)
            wanted = parse_sub_batches(subs)
            shown, _ = select_sub_batches(valid, wanted)
            _, unknown = select_sub_batches(physical, wanted)  # no usable JV data at all
            present = (
                {str(s).casefold() for s in shown["sub_batch"].unique()}
                if not shown.empty
                else set()
            )
            # none left after the measurement choice and the Filter
            emptied = [w for w in wanted if w not in unknown and w.casefold() not in present]
            return {
                "measurement": choice,
                "sub_batches": wanted,
                "unknown_sub_batches": unknown,
                "emptied_sub_batches": emptied,
                "removed": removed,
                "scans": {"measurement": len(picked), "valid": len(valid), "shown": len(shown)},
                "valid": valid,
                "shown": shown,
                "empty_text": why_empty(picked, valid, removed, wanted, len(physical)),
            }

        performance = panel(settings.performance.measurement, settings.performance.sub_batches)
        curves = panel(settings.curves.measurement, settings.curves.sub_batches)
        valid = performance["valid"]  # best PCE per sample: as in the performance panel
        descriptions = self.descriptions

        samples, variables = [], {}
        for sample_id in sorted(
            self.sample_ids, key=lambda s: (split_sample_id(s)[1], split_sample_id(s)[2] or 0)
        ):
            _, sub_batch, number = split_sample_id(sample_id)
            scans = int((table["sample_id"] == sample_id).sum()) if not table.empty else 0
            best = (
                valid.loc[valid["sample_id"] == sample_id, PCE].max() if not valid.empty else None
            )
            samples.append(
                {
                    "id": sample_id,
                    "sub_batch": sub_batch,
                    "number": number,
                    "description": descriptions.get(sample_id, ""),
                    "scans": scans,
                    "best_pce": None if best is None or pd.isna(best) else round(float(best), 2),
                }
            )
            entry = variables.setdefault(
                sub_batch,
                {
                    "sub_batch": sub_batch,
                    "description": descriptions.get(sample_id, ""),
                    "samples": [],
                },
            )
            entry["samples"].append(number if number is not None else sample_id)

        return {
            "batch": self.batch,
            "chosen": self.chosen,
            "candidates": sorted(self.candidates, key=lambda c: (-c.jv_count, c.created)),
            "samples": samples,
            "variables": list(variables.values()),
            "measurement_options": options,
            "available_sub_batches": sorted(physical["sub_batch"].unique().tolist())
            if not physical.empty
            else [],
            "ranges": ranges,
            "scans": {"total": len(table), "usable": len(physical)},
            "jv_files": file_overview(table),
            "performance": performance,
            "curves": curves,
        }


def measurement_name(summary: dict[str, Any], value: str) -> str:
    """The dropdown label of a measurement choice ('L.1 (29 samples)')."""
    option = next((o for o in summary["measurement_options"] if o["value"] == value), None)
    return option["label"] if option else value


def panel_notes(summary: dict[str, Any], panel: str) -> list[tuple[str, bool]]:
    """The line above a JV panel, as (text, is_error) parts: the measurement, what the Filter
    removed, the sub-batches, and names that are not (or no longer) sub-batches."""
    info = summary[panel]
    ranges_text = filter_text(summary["ranges"])
    parts = [(f"Measurement: {measurement_name(summary, info['measurement'])}", False)]
    removed = info["scans"]["measurement"] - info["scans"]["valid"]
    if info["removed"]:
        rules = ", ".join(f"{r['rule']} ({r['scans']})" for r in info["removed"])
        parts.append(
            (f"Filter removed {removed} scan{'' if removed == 1 else 's'}: {rules}", False)
        )
    elif ranges_text:
        parts.append(("Filter set; no scan outside it.", False))
    if panel == "curves" and ranges_text:
        parts.append(("(Filter of the JV performance panel)", False))
    if info["sub_batches"]:
        parts.append((f"Sub-batches: {', '.join(info['sub_batches'])}", False))
    if info["unknown_sub_batches"]:
        parts.append(
            (
                f"Not a sub-batch with JV data: {', '.join(info['unknown_sub_batches'])} "
                f"(available: {', '.join(summary['available_sub_batches'])})",
                True,
            )
        )
    if info["emptied_sub_batches"]:
        parts.append(
            (
                f"No scans left in {', '.join(info['emptied_sub_batches'])} with this "
                "measurement and Filter",
                True,
            )
        )
    return parts


def status_text(summary: dict[str, Any]) -> str:
    """'17 samples · JV files: L.1 11, L.2 9 · dark (not used): D.1 4 · 2 projects contain
    this batch'"""
    text = f"{len(summary['samples'])} samples · {files_text(summary['jv_files'])}"
    if len(summary["candidates"]) > 1:
        text += f" · {len(summary['candidates'])} projects contain this batch"
    return text


def parse_limit(text: str) -> float | None:
    """A Filter field: '' -> None (no limit), '1.3' or '1,3' -> 1.3. Raises ValueError for
    anything else, with the text in the message."""
    text = (text or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        raise ValueError(f"'{text}' is not a number") from None
