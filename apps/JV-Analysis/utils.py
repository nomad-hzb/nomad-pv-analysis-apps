"""
Utility Functions Module
Contains Excel export, file operations, and other utility functions.
Extracted from main.py for better organization.
"""

__author__ = "Edgar Nandayapa"
__institution__ = "Helmholtz-Zentrum Berlin"
__created__ = "August 2025"

import html
from datetime import date
from urllib.parse import quote

import pandas as pd
from openpyxl.utils.dataframe import dataframe_to_rows

DARK_REASON = "dark measurement"


def dark_mask(frame):
    """True for the rows of frame that are dark measurements: the cell name says dark
    (ilum "Dark") or the status from the file name is a dark one (D1, D2, ..., or "dark").
    They are left out of every statistic, filter result, best device and summary."""
    mask = pd.Series(False, index=frame.index)
    if "ilum" in frame.columns:
        mask |= frame["ilum"].astype(str).str.lower().eq("dark")
    if "status" in frame.columns:
        mask |= frame["status"].astype(str).str.match(r"(D\d|dark)", case=False)
    return mask


def dated_filename(filename):
    """Prefix a filename with today's date (YYYY-MM-DD) for easy identification."""
    return f"{date.today().isoformat()}_{filename}"


def measurement_link_html(api_url, entry_id, entry_type):
    """An <a> tag opening one measurement entry in the NOMAD GUI, labelled with the last part
    of its entry type (SEM entries open on their image preview).

    The GUI sits next to the API (".../nomad-oasis/api/v1" -> ".../nomad-oasis/gui"), so the
    link follows whatever API_ENDPOINT this deployment uses. entry_id and entry_type come from
    NOMAD and are escaped."""
    gui_base = api_url.split("/api/")[0]
    path = f"{gui_base}/gui/entry/id/{quote(str(entry_id), safe='')}/data/data"
    if "SEM" in entry_type:
        path += "/images:0/image_preview/preview"
    label = html.escape(entry_type.split("_")[-1])
    return f'<a href="{html.escape(path)}" rel="noopener noreferrer" target="_blank">{label}</a>'


def save_combined_excel_data(path, wb, data, filtered_info, var_x, name_y, var_y, other_df):
    """Save combined data to Excel workbook with multiple sheets"""
    trash, filters = filtered_info

    # Create sheet name based on variables
    sheet_title = f"{var_y}-by-{var_x}"

    # Check if the sheet already exists and remove it
    if sheet_title in wb.sheetnames:
        del wb[sheet_title]
    ws = wb.create_sheet(title=sheet_title)

    # Insert header
    ws.append([f"Contents of boxplot for {var_y} by {var_x}"])
    ws.append([])  # Empty row

    # Process and append main data
    combined_data = data.copy()
    combined_data["_index"] = combined_data.groupby(var_x).cumcount()
    pivot_table = combined_data.pivot_table(
        index="_index", columns=var_x, values=name_y, aggfunc="mean"
    )

    for r in dataframe_to_rows(pivot_table, index=True, header=True):
        ws.append(r)

    # Add statistical summary
    next_row = ws.max_row + 3
    ws.cell(row=next_row, column=1, value="Statistical summary")
    ws.append([])

    for r in dataframe_to_rows(other_df.T, index=True, header=True):
        ws.append(r)

    # Add filtered data section
    next_row = ws.max_row + 3
    ws.cell(row=next_row, column=1, value="This is the filtered data")
    ws.append([])

    if not trash.empty:
        combined_trash = trash.copy()
        combined_trash["_index"] = combined_trash.groupby(var_x).cumcount()
        pivot_table_trash = combined_trash.pivot_table(
            index="_index", columns=var_x, values=name_y, aggfunc="mean"
        )

        for r in dataframe_to_rows(pivot_table_trash, index=True, header=True):
            ws.append(r)

    # Add filter information
    next_row = ws.max_row + 3
    filter_words = ["Only data within these limits is shown:"] + filters
    for cc, strings in enumerate(filter_words):
        ws.cell(row=next_row + cc, column=1, value=strings)

    return wb
