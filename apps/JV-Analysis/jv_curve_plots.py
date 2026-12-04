"""JV curve plots, as a mixin of PlotManager (plot_manager.py).

JV curve plots (all cells, working, rejected, best device, separated by cell or substrate).
"""

import logging
from typing import NamedTuple

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

logger = logging.getLogger(__name__)

DEFAULT_COLORS = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b"]
VOLTAGE, CURRENT = "Voltage (V)", "Current Density(mA/cm2)"


class Scan(NamedTuple):
    """One measured JV curve."""

    direction: str
    status: str
    voltage: list
    current: list


def _point_columns(columns):
    """The data columns of the curves table: the ones labelled with a number. The other
    columns (sample_id, status, ...) can hold numbers too and are no curve points."""
    return [
        col
        for col in columns
        if isinstance(col, (int, np.integer)) or (isinstance(col, str) and col.isdigit())
    ]


def scans_of(curves):
    """The scans in curves, in table order. A scan is a voltage row and a current row with the
    same measurement number; tables without that number pair the rows of one direction and
    status in order. Points without both values (the padding) are left out, and so are scans
    without any point."""
    points = curves[_point_columns(curves.columns)]
    values = points.apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
    directions = curves["direction"].tolist()
    statuses = curves["status"].tolist() if "status" in curves.columns else [""] * len(curves)
    numbers = curves["measurement"].tolist() if "measurement" in curves.columns else None

    found, seen = {}, {}
    for i, variable in enumerate(curves["variable"]):
        if numbers is not None:
            key = numbers[i]
        else:
            row_kind = (directions[i], statuses[i], variable)
            seen[row_kind] = seen.get(row_kind, 0) + 1
            key = (directions[i], statuses[i], seen[row_kind])
        found.setdefault(key, {})[variable] = i

    scans = []
    for rows in found.values():
        if VOLTAGE not in rows or CURRENT not in rows:
            continue
        i = rows[VOLTAGE]
        voltage, current = values[i], values[rows[CURRENT]]
        measured = ~(np.isnan(voltage) | np.isnan(current))
        if measured.any():
            scans.append(
                Scan(
                    directions[i],
                    statuses[i],
                    voltage[measured].tolist(),
                    current[measured].tolist(),
                )
            )
    return scans


def _curves_of_device(curves, sample, cell):
    return curves[(curves["sample"] == sample) & (curves["cell"] == cell)]


def _add_axis_lines(fig, width):
    """Lines through V = 0 and J = 0. xref/yref="paper" span the full plot whatever the axis
    range, and stay out of plotly's autorange, so "Autoscale" zooms to the data."""
    line = dict(color="gray", width=width)
    fig.add_shape(type="line", xref="paper", x0=0, x1=1, yref="y", y0=0, y1=0, line=line)
    fig.add_shape(type="line", xref="x", x0=0, x1=0, yref="paper", y0=0, y1=1, line=line)


def _set_layout(fig, title, x_range, y_range, right_margin, **layout):
    fig.update_layout(
        title=title,
        xaxis_title="Voltage [V]",
        yaxis_title="Current Density [mA/cm²]",
        xaxis=dict(range=x_range),
        yaxis=dict(range=y_range),
        template="plotly_white",
        legend=dict(
            x=1.02,
            y=1,
            bgcolor="rgba(255,255,255,0.9)",
            bordercolor="black",
            borderwidth=1,
            xanchor="left",
            yanchor="top",
        ),
        showlegend=True,
        margin=dict(r=right_margin),
        **layout,
    )


class JVCurvePlotsMixin:
    """Needs PlotManager's _extract_rgb_from_color and its parameter tables."""

    def _scan_trace(self, scan, color, name, width=2, marker_size=4, lighten=True, **trace):
        """The trace of one scan. The same convention in every curve plot: Reverse solid with
        dots, Forward dashed with crosses and (with lighten) 50 % lighter."""
        reverse = scan.direction == "Reverse"
        if lighten and not reverse:
            r, g, b, alpha = self._extract_rgb_from_color(color)
            r, g, b = (min(255, int(c + (255 - c) * 0.5)) for c in (r, g, b))
            color = f"rgba({r}, {g}, {b}, {alpha})"
        symbol = "circle" if reverse else "x"
        return go.Scatter(
            x=scan.voltage,
            y=scan.current,
            mode="lines+markers",
            line=dict(dash="solid" if reverse else "dash", color=color, width=width),
            marker=dict(size=marker_size, color=color, symbol=symbol),
            name=name,
            **{"showlegend": True, **trace},
        )

    def create_jv_best_device_plot(self, jvc_data, curves_data, colors=None, show_summary=True):
        """All given scans of the device (sample and cell) with the highest PCE."""
        colors = colors or DEFAULT_COLORS
        best_row = jvc_data.loc[jvc_data["PCE(%)"].idxmax()]
        best_sample, best_cell = best_row["sample"], best_row["cell"]
        best_device_jv = jvc_data[
            (jvc_data["sample"] == best_sample) & (jvc_data["cell"] == best_cell)
        ]
        best_device_curves = _curves_of_device(curves_data, best_sample, best_cell)
        if best_device_curves.empty:
            logger.debug("No curve data found for best device")
            return None, ""

        fig = go.Figure()
        _add_axis_lines(fig, width=2)

        # The n-th Reverse and the n-th Forward scan belong together: same number and colour
        count = {}
        numbered = []
        for scan in scans_of(best_device_curves):
            number = count[scan.direction] = count.get(scan.direction, 0) + 1
            numbered.append((number, scan))
        numbered.sort(key=lambda item: (item[0], item[1].direction))

        # Every plotted point, so the axis range can follow the data once it no longer fits
        plotted_voltages, plotted_currents = [], []
        for number, scan in numbered:
            plotted_voltages.extend(scan.voltage)
            plotted_currents.extend(scan.current)
            color = colors[(number - 1) % len(colors)]
            fig.add_trace(
                self._scan_trace(scan, color, f"{scan.direction} #{number}", marker_size=6)
            )

        # Add MPP points and JV characteristics (from older version)
        # Get JV characteristics values for Forward and Reverse
        df_rev = best_device_jv[(best_device_jv["direction"] == "Reverse")]
        df_for = best_device_jv[(best_device_jv["direction"] == "Forward")]

        # Pick the row with the highest PCE within each direction (not simply the first row)
        best_rev_row = df_rev.loc[df_rev["PCE(%)"].idxmax()] if not df_rev.empty else None
        best_for_row = df_for.loc[df_for["PCE(%)"].idxmax()] if not df_for.empty else None

        char_vals = ["Voc(V)", "Jsc(mA/cm2)", "FF(%)", "PCE(%)"]

        def _characteristics(row):
            return [row[cv] if cv in row.index else 0 for cv in char_vals]

        # Each scan direction that exists gets its own MPP marker and summary; a device
        # measured in one direction only used to crash this plot.
        for label, row, symbol in (
            ("Forward", best_for_row, "circle"),
            ("Reverse", best_rev_row, "x"),
        ):
            if row is None or "V_mpp(V)" not in row.index or "J_mpp(mA/cm2)" not in row.index:
                continue
            v_mpp = row["V_mpp(V)"]
            j_mpp = row["J_mpp(mA/cm2)"]
            fig.add_trace(
                go.Scatter(
                    x=[v_mpp],
                    y=[j_mpp],
                    mode="markers",
                    marker=dict(color="red", size=10, symbol=symbol),
                    name=f"{label} MPP",
                    hoverinfo="text",
                    hovertext=f"MPP {label}<br>V: {v_mpp:.3f} V<br>J: {j_mpp:.3f} mA/cm²",
                )
            )

        if show_summary:
            # Anchor the text block by its top/bottom edge (instead of centering it on
            # annot_y) and start it a couple of units clear of the y=0 line, so it never
            # sits on top of the zero-reference line drawn above.
            annot_y = -2
            annot_yanchor = "top"
            if best_rev_row is not None:
                char_rev = _characteristics(best_rev_row)
                text_rev = f"""Rev:
        <br>Voc: {char_rev[0]:>5.2f}
        <br>Jsc:  {char_rev[1]:>5.1f}
        <br>FF:   {char_rev[2]:>5.1f}
        <br>PCE: {char_rev[3]:>5.1f}"""
                fig.add_annotation(
                    x=0.24,
                    y=annot_y,
                    yanchor=annot_yanchor,
                    text=text_rev,
                    showarrow=False,
                    font=dict(size=12),
                    align="left",
                    name="summary_rev",
                )
            if best_for_row is not None:
                char_for = _characteristics(best_for_row)
                text_for = f"For:<br>{char_for[0]:.2f} V<br>{char_for[1]:.1f} mA/cm²<br>{char_for[2]:.1f}%<br>{char_for[3]:.1f}%"  # noqa: E501
                fig.add_annotation(
                    x=0.55,
                    y=annot_y,
                    yanchor=annot_yanchor,
                    text=text_for,
                    showarrow=False,
                    font=dict(size=12),
                    align="left",
                    name="summary_for",
                )

        # Default axis windows requested for this plot. As long as the measured data
        # fits inside them, keep them fixed (so repeat views of different devices are
        # visually comparable); once data falls outside, fall back to the data's own
        # extent plus a 7% edge gap instead of clipping it.
        default_x_range = (-0.2, 1.2)
        default_y_range = (-25, 5)
        edge_gap = 0.07

        def _resolve_range(values, default_range):
            lo_default, hi_default = default_range
            if not values:
                return [lo_default, hi_default]
            data_min, data_max = min(values), max(values)
            if data_min >= lo_default and data_max <= hi_default:
                return [lo_default, hi_default]
            span = data_max - data_min
            pad = span * edge_gap if span > 0 else (abs(data_max) * edge_gap or 1)
            return [data_min - pad, data_max + pad]

        x_range = _resolve_range(plotted_voltages, default_x_range)
        y_range = _resolve_range(plotted_currents, default_y_range)

        _set_layout(
            fig,
            f"JV Curves - Best Device ({best_sample} [Cell {best_cell}])",
            x_range,
            y_range,
            right_margin=150,
            # 4:3 aspect ratio by default; the resizable display wrapper picks this up
            # as the plot's initial size and lets the user drag-resize it from there.
            width=800,
            height=600,
        )
        fig.update_xaxes(showgrid=True, gridwidth=1, gridcolor="lightgray")
        fig.update_yaxes(showgrid=True, gridwidth=1, gridcolor="lightgray")
        return fig, f"JV_best_device_{best_sample} (Cell {best_cell}).html"

    def create_jv_all_cells_plot(self, jvc_data, curves_data, colors=None):
        """JV curves of every cell in the complete dataset."""
        return self._cells_plot(jvc_data, curves_data, colors, "All Cells ({} devices)"), (
            "JV_all_cells.html"
        )

    def create_jv_working_cells_plot(self, jvc_data, curves_data, colors=None):
        """JV curves of the cells that passed the filters."""
        name = "JV_working_cells.html"
        if jvc_data.empty:
            return go.Figure(layout_title="No working cells found (none passed filters)"), name
        title = "Working Cells Only ({} devices passed filters)"
        return self._cells_plot(jvc_data, curves_data, colors, title), name

    def create_jv_non_working_cells_plot(self, jvc_data, curves_data, colors=None):
        """JV curves of the cells that were filtered out."""
        name = "JV_rejected_cells.html"
        if jvc_data.empty:
            return go.Figure(layout_title="No rejected cells found (none were filtered out)"), name
        title = "Rejected Cells ({} devices filtered out)"
        return self._cells_plot(jvc_data, curves_data, colors, title), name

    def _cells_plot(self, jvc_data, curves_data, colors, title):
        """One figure with every scan of every device in jvc_data, one colour per device.
        title has a {} for the number of devices."""
        colors = colors or DEFAULT_COLORS
        fig = go.Figure()
        _add_axis_lines(fig, width=2)

        devices = list(jvc_data.groupby(["sample", "cell"]).groups)
        with_curves = 0
        for sample, cell in devices:
            device_curves = _curves_of_device(curves_data, sample, cell)
            if device_curves.empty:
                continue
            color = colors[with_curves % len(colors)]
            with_curves += 1
            for scan in scans_of(device_curves):
                name = f"{sample}_{cell} {scan.direction} {scan.status}".rstrip()
                fig.add_trace(self._scan_trace(scan, color, name, width=1, lighten=False))

        title = "JV Curves - " + title.format(len(devices))
        _set_layout(fig, title, [-0.2, 2.0], [-30, 5], right_margin=200)
        return fig

    def create_jv_separated_by_cell_plot(self, jvc_data, curves_data, colors=None, plot_type="all"):
        """One figure per sample with a subplot per cell (the first 6 cells)."""
        colors = colors or DEFAULT_COLORS
        working = plot_type == "working"
        rows, cols = 2, 3
        figures, figure_names = [], []

        for sample in jvc_data["sample"].unique():
            sample_curves = curves_data[curves_data["sample"] == sample]
            if sample_curves.empty:
                continue
            cells = sorted(jvc_data.loc[jvc_data["sample"] == sample, "cell"].unique())
            cells = cells[: rows * cols]
            fig = make_subplots(
                rows=rows,
                cols=cols,
                subplot_titles=[f"Cell {cell}" for cell in cells],
                shared_xaxes=False,
                shared_yaxes=False,
                vertical_spacing=0.15,
                horizontal_spacing=0.08,
            )
            for i, cell in enumerate(cells):
                row, col = i // cols + 1, i % cols + 1
                for n, scan in enumerate(scans_of(sample_curves[sample_curves["cell"] == cell])):
                    trace = self._scan_trace(
                        scan,
                        colors[n % len(colors)],
                        f"{scan.direction} {scan.status}",
                        showlegend=i == 0,  # one legend, from the first subplot
                        legendgroup=f"{scan.direction}_{scan.status}",
                    )
                    fig.add_trace(trace, row=row, col=col)
                fig.update_xaxes(title_text="Voltage [V]", range=[-0.2, 1.5], row=row, col=col)
                fig.update_yaxes(
                    title_text="Current Density [mA/cm²]", range=[-30, 5], row=row, col=col
                )

            which = "Working Cells Only" if working else "All Cells"
            fig.update_layout(
                title=f"JV Curves by Cell - Sample: {sample} ({which})",
                template="plotly_white",
                height=650,
                showlegend=True,
                margin=dict(t=80, b=60, l=50, r=50),
            )
            figures.append(fig)
            figure_names.append(f"JV_by_cell_{'working' if working else 'all'}_{sample}.html")

        return figures, figure_names

    def create_jv_separated_by_substrate_plot(
        self, jvc_data, curves_data, colors=None, plot_type="all"
    ):
        """One figure per sample with the scans of all its cells, one colour per cell."""
        colors = colors or DEFAULT_COLORS
        working = plot_type == "working"
        figures, figure_names = [], []

        for sample in jvc_data["sample"].unique():
            sample_curves = curves_data[curves_data["sample"] == sample]
            if sample_curves.empty:
                continue
            fig = go.Figure()
            _add_axis_lines(fig, width=1)
            with_curves = 0
            for cell in sorted(jvc_data.loc[jvc_data["sample"] == sample, "cell"].unique()):
                cell_curves = sample_curves[sample_curves["cell"] == cell]
                if cell_curves.empty:
                    continue
                color = colors[with_curves % len(colors)]
                with_curves += 1
                for scan in scans_of(cell_curves):
                    name = f"Cell {cell} {scan.direction} {scan.status}"
                    fig.add_trace(self._scan_trace(scan, color, name))

            which = "Working Cells Only" if working else "All Cells"
            title = f"JV Curves - Sample: {sample} ({which})"
            _set_layout(fig, title, [-0.2, 1.5], [-30, 5], right_margin=200)
            figures.append(fig)
            figure_names.append(f"JV_by_sample_{'working' if working else 'all'}_{sample}.html")

        return figures, figure_names

    def _add_jv_summary_annotation(self, fig, best_jv_df, x_rev=0.24):
        """Add Voc/Jsc/FF/PCE annotations for one best device (Rev and For, data coordinates)."""
        df_rev = best_jv_df[best_jv_df["direction"] == "Reverse"]
        df_for = best_jv_df[best_jv_df["direction"] == "Forward"]
        if df_rev.empty and df_for.empty:
            return
        char_vals = ["Voc(V)", "Jsc(mA/cm2)", "FF(%)", "PCE(%)"]
        char_rev = [
            df_rev[c].iloc[0] if (not df_rev.empty and c in df_rev.columns) else 0
            for c in char_vals
        ]  # noqa: E501
        char_for = [
            df_for[c].iloc[0] if (not df_for.empty and c in df_for.columns) else 0
            for c in char_vals
        ]  # noqa: E501
        annot_y = -5
        text_rev = (
            f"Rev:<br>Voc: {char_rev[0]:>5.2f}"
            f"<br>Jsc:  {char_rev[1]:>5.1f}"
            f"<br>FF:   {char_rev[2]:>5.1f}"
            f"<br>PCE: {char_rev[3]:>5.1f}"
        )
        text_for = (
            f"For:<br>{char_for[0]:.2f} V"
            f"<br>{char_for[1]:.1f} mA/cm²"
            f"<br>{char_for[2]:.1f}%"
            f"<br>{char_for[3]:.1f}%"
        )
        fig.add_annotation(
            x=x_rev,
            y=annot_y,
            text=text_rev,
            showarrow=False,
            font=dict(size=12),
            align="left",
            name="summary_rev",
        )
        fig.add_annotation(
            x=x_rev + 0.3,
            y=annot_y,
            text=text_for,
            showarrow=False,
            font=dict(size=12),
            align="left",
            name="summary_for",
        )

    def create_jv_best_by_batch_together(
        self, jvc_data, curves_data, colors=None, show_summary=True
    ):
        """One figure with the best device (highest PCE) of each batch."""
        return self._best_together(
            jvc_data, curves_data, colors, "batch", "Batch ({} batches)"
        ), "JV_best_by_batch_together.html"

    def create_jv_best_by_batch_separate(
        self, jvc_data, curves_data, colors=None, show_summary=True
    ):
        """One figure per batch with its best device."""
        return self._best_separate(
            jvc_data,
            curves_data,
            colors,
            show_summary,
            "batch",
            "Batch {}",
            "JV_best_batch_{}.html",
        )

    def create_jv_best_by_variable_together(
        self, jvc_data, curves_data, colors=None, show_summary=True
    ):
        """One figure with the best device of each condition/variable."""
        name = "JV_best_by_variable_together.html"
        if "condition" not in jvc_data.columns:
            return self._no_conditions_figure(), name
        return self._best_together(
            jvc_data, curves_data, colors, "condition", "Variable ({} conditions)"
        ), name

    def create_jv_best_by_variable_separate(
        self, jvc_data, curves_data, colors=None, show_summary=True
    ):
        """One figure per condition/variable with its best device."""
        if "condition" not in jvc_data.columns:
            return [self._no_conditions_figure()], ["JV_best_by_variable_separate.html"]
        return self._best_separate(
            jvc_data,
            curves_data,
            colors,
            show_summary,
            "condition",
            "{}",
            "JV_best_variable_{}.html",
        )

    @staticmethod
    def _no_conditions_figure():
        return go.Figure(
            layout_title="Best device by variable -- no conditions set "
            "(use Tab 2 to assign variable names)"
        )

    @staticmethod
    def _best_devices(jvc_data, curves_data, column, colors):
        """(group, colour, rows of the best device, its curves) per value of column, without
        the groups whose best device has no curves."""
        for i, group in enumerate(sorted(jvc_data[column].dropna().unique())):
            rows = jvc_data[jvc_data[column] == group]
            best = rows.loc[rows["PCE(%)"].idxmax()]
            curves = _curves_of_device(curves_data, best["sample"], best["cell"])
            if not curves.empty:
                device = (rows["sample"] == best["sample"]) & (rows["cell"] == best["cell"])
                yield group, colors[i % len(colors)], rows[device], curves

    def _add_best_device(self, fig, color, curves, label):
        for scan in scans_of(curves):
            fig.add_trace(self._scan_trace(scan, color, f"{label} {scan.direction}", marker_size=5))

    def _best_together(self, jvc_data, curves_data, colors, column, title):
        fig = go.Figure()
        _add_axis_lines(fig, width=1)
        for group, color, rows, curves in self._best_devices(
            jvc_data, curves_data, column, colors or DEFAULT_COLORS
        ):
            sample, cell = rows[["sample", "cell"]].iloc[0]
            self._add_best_device(fig, color, curves, f"{group}: {sample}[{cell}]")
        title = "JV Curves - Best Device per " + title.format(jvc_data[column].nunique())
        _set_layout(fig, title, [-0.2, 1.5], [-26, 5], right_margin=250)
        return fig

    def _best_separate(self, jvc_data, curves_data, colors, show_summary, column, title, file_name):
        figures, figure_names = [], []
        for group, color, rows, curves in self._best_devices(
            jvc_data, curves_data, column, colors or DEFAULT_COLORS
        ):
            sample, cell = rows[["sample", "cell"]].iloc[0]
            fig = go.Figure()
            _add_axis_lines(fig, width=1)
            self._add_best_device(fig, color, curves, f"{sample}[{cell}]")
            if show_summary:
                self._add_jv_summary_annotation(fig, rows)
            title_text = f"JV Curves - Best Device: {title.format(group)} ({sample} [{cell}])"
            _set_layout(fig, title_text, [-0.2, 1.5], [-26, 5], right_margin=200)
            figures.append(fig)
            figure_names.append(file_name.format(str(group).replace(" ", "_").replace("/", "_")))
        return figures, figure_names
