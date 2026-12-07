"""
plot_manager.py - Phoenix Batch Summary
Data in, Plotly figure out: the JV performance boxplots, the best JV curves, the six colour
palettes and the slide-sized export layout. No widgets, no data loading.

Ported from the prototype "JV-dashboard v0.1" by Amran Al-Ashouri (jv.py and the palette and
export code of its page), adapted in turn from this repo's JV-Analysis app
(create_voc_jsc_ff_pce_subplots, _best_together / _scan_trace).
"""

from __future__ import annotations

import copy
import html
from typing import Any

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from data_manager import JSC, PARAMETERS, PCE, VOC, best_devices, sub_batch_order

# Colours per sub-batch, in order; points: colour of the scan dots in the boxplot.
PALETTES: dict[str, dict[str, Any]] = {
    "standard": {
        "name": "Standard",
        "colors": [
            "#5da4d6",
            "#ff900e",
            "#2ca065",
            "#ff4136",
            "#cf72ff",
            "#7f6000",
            "#ff8cb8",
            "#4f5a75",
        ],
    },
    "mellow": {
        "name": "Mellow",
        "colors": [
            "#7ea6c9",
            "#e3a587",
            "#93b88b",
            "#c7a3c9",
            "#e6c77a",
            "#8fc1be",
            "#d69a9a",
            "#a9a9c9",
        ],
    },
    "warm": {
        "name": "Warm",
        "colors": [
            "#d1495b",
            "#edae49",
            "#f28f3b",
            "#8c2f39",
            "#c8553d",
            "#f4d35e",
            "#b56576",
            "#e07a5f",
        ],
    },
    "dark": {
        "name": "Dark",
        "colors": [
            "#1b3a4b",
            "#7a2e3b",
            "#2f5233",
            "#4b3b6b",
            "#7a4e1d",
            "#14504f",
            "#5c2a3c",
            "#3d3d5c",
        ],
        "points": "rgba(255, 255, 255, 0.85)",
    },
    "contrast": {
        "name": "High contrast",
        "colors": [
            "#0072b2",
            "#e69f00",
            "#009e73",
            "#d55e00",
            "#cc79a7",
            "#56b4e9",
            "#f0e442",
            "#000000",
        ],
    },
    "light": {
        "name": "Light",
        "colors": [
            "#aec6e8",
            "#ffd3b5",
            "#b9e4c9",
            "#e2c2e6",
            "#fff2a8",
            "#b5e3e8",
            "#f7c6c7",
            "#d5d5e8",
        ],
    },
}
DEFAULT_PALETTE = "standard"
POINTS = "rgba(0, 0, 0, 0.7)"
AXIS_LINE = "#999999"

# Slide export: (title, width, height) per panel. Text about twice the screen size.
EXPORT_SIZES = {
    "performance": ("JV performance", 1800, 1250),
    "curves": ("Best JV curves per sub-batch", 1700, 1000),
}
EXPORT_TEXT = 24


def rgba(hex_color: str, alpha: float) -> str:
    n = int(hex_color[1:], 16)
    return f"rgba({n >> 16}, {(n >> 8) & 255}, {n & 255}, {alpha})"


def lighter(hex_color: str) -> str:
    """The forward scan: 50 % towards white, as in the JV app."""
    n = int(hex_color[1:], 16)

    def mix(c: int) -> int:
        return round(c + (255 - c) * 0.5)

    return f"rgb({mix(n >> 16)}, {mix((n >> 8) & 255)}, {mix(n & 255)})"


def apply_palette(fig: go.Figure, palette: str = DEFAULT_PALETTE) -> go.Figure:
    """Colour the traces by sub-batch: boxes by their name, curves by their legend group, in
    the order they first appear. Forward (dashed) curves get the lighter shade."""
    chosen = PALETTES.get(palette, PALETTES[DEFAULT_PALETTE])
    colors = chosen["colors"]
    order = list(
        dict.fromkeys(t.legendgroup or t.name for t in fig.data if t.legendgroup or t.name)
    )
    for trace in fig.data:
        key = trace.legendgroup or trace.name
        if not key:
            continue
        color = colors[order.index(key) % len(colors)]
        if trace.type == "box":
            trace.fillcolor = rgba(color, 0.75)
            trace.marker.color = chosen.get("points", POINTS)
        elif trace.type == "scatter":
            shade = lighter(color) if trace.line.dash == "dash" else color
            trace.line.color = shade
            trace.marker.color = shade
    return fig


def empty_figure(text: str) -> go.Figure:
    fig = go.Figure()
    fig.update_layout(
        template="plotly_white",
        height=300,
        xaxis_visible=False,
        yaxis_visible=False,
        annotations=[dict(text=text, showarrow=False, font=dict(size=14))],
    )
    return fig


def boxplot_figure(
    table: pd.DataFrame,
    empty_text: str = "No usable JV data for this batch",
    palette: str = DEFAULT_PALETTE,
) -> go.Figure:
    """Voc, Jsc, FF and PCE per sub-batch, 2 x 2, every scan as a point."""
    if table.empty:
        return empty_figure(empty_text)
    order = sub_batch_order(table)
    hover = ["variable", "sample_id", "cell", "direction", "label"]
    long = table.melt(
        id_vars=["sub_batch", *hover],
        value_vars=[p for p, _, _ in PARAMETERS],
        var_name="parameter",
        value_name="value",
    )
    long["parameter"] = long["parameter"].map({p: short for p, short, _ in PARAMETERS})
    fig = px.box(
        long,
        x="sub_batch",
        y="value",
        color="sub_batch",
        facet_col="parameter",
        facet_col_wrap=2,
        facet_col_spacing=0.08,
        facet_row_spacing=0.1,
        points="all",
        hover_data=hover,
        labels={
            "sub_batch": "Sub-batch",
            "variable": "Variation",
            "sample_id": "Sample",
            "label": "Measurement",
        },
        category_orders={"sub_batch": order, "parameter": [s for _, s, _ in PARAMETERS]},
        template="plotly_white",
    )
    fig.update_traces(
        quartilemethod="linear",
        jitter=0.5,
        pointpos=0,
        whiskerwidth=0.4,
        boxmean=True,
        width=0.8,
        marker=dict(size=5, opacity=0.7),
        line=dict(width=1.5),
    )
    fig.for_each_annotation(lambda a: a.update(text=a.text.split("=")[-1]))
    fig.update_yaxes(matches=None, showticklabels=True, title="")
    for i, (_, _, unit_label) in enumerate(PARAMETERS):  # facet rows count from the bottom
        fig.update_yaxes(title_text=unit_label, row=2 - i // 2, col=i % 2 + 1)
    fig.update_xaxes(title="", showline=True, linewidth=1.5, linecolor=AXIS_LINE, mirror=True)
    fig.update_yaxes(showline=True, linewidth=1.5, linecolor=AXIS_LINE, mirror=True)
    fig.update_layout(
        height=640,
        boxmode="overlay",
        boxgap=0.05,
        showlegend=False,
        margin=dict(l=60, r=20, t=40, b=40),
        title=dict(
            text=f"{len(table)} scans of {table['sample_id'].nunique()} samples",
            x=0.01,
            font=dict(size=13),
        ),
    )
    return apply_palette(fig, palette)


def best_curves_figure(
    table: pd.DataFrame,
    empty_text: str = "No usable JV curves for this batch",
    palette: str = DEFAULT_PALETTE,
) -> go.Figure:
    """Reverse (solid, dots) and forward (dashed, crosses, lighter) scan of the best device of
    each sub-batch."""
    best = best_devices(table)
    if best.empty:
        return empty_figure(empty_text)
    fig = go.Figure()
    for sub_batch, rows in best.groupby("sub_batch", sort=False):
        for _, scan in rows.sort_values("direction", ascending=False).iterrows():  # Reverse first
            reverse = scan["direction"] == "Reverse"
            fig.add_trace(
                go.Scatter(
                    x=list(scan["voltage"]),
                    y=list(scan["current_density"]),
                    mode="lines+markers",
                    name=(
                        f"{sub_batch} · {scan['sample_id'].split('_')[-1]} [{scan['cell']}] "
                        f"{'Rev' if reverse else 'For'} {scan[PCE]:.1f}%"
                    ),
                    legendgroup=sub_batch,
                    line=dict(dash="solid" if reverse else "dash", width=2),
                    marker=dict(size=4, symbol="circle" if reverse else "x"),
                    hovertemplate=(
                        f"{html.escape(scan['sample_id'])} [{html.escape(scan['cell'])}] "
                        f"{scan['direction']}<br>{html.escape(scan['variable'])}"
                        "<br>V %{x:.3f} V<br>J %{y:.2f} mA/cm²<extra></extra>"
                    ),
                )
            )
    line = dict(color="gray", width=1)
    # Zero lines span the plot in paper coordinates, so they do not count towards autoscale.
    fig.add_shape(type="line", xref="paper", x0=0, x1=1, yref="y", y0=0, y1=0, line=line)
    fig.add_shape(type="line", xref="x", x0=0, x1=0, yref="paper", y0=0, y1=1, line=line)
    # Range as in the JV app: from a little below 0 V to past Voc, from below -Jsc to +5.
    voc = float(best[VOC].max())
    jsc = float(best[JSC].max())
    fig.update_layout(
        template="plotly_white",
        height=520,
        xaxis_title="Voltage [V]",
        yaxis_title="Current density [mA/cm²]",
        margin=dict(l=60, r=20, t=30, b=50),
        xaxis=dict(range=[-0.1, voc + 0.15]),
        yaxis=dict(range=[-1.15 * jsc, 5]),
        legend=dict(x=1.01, y=1, xanchor="left", font=dict(size=11)),
    )
    return apply_palette(fig, palette)


def export_figure(
    fig: go.Figure,
    panel: str,
    batch: str,
    subtitle_parts: list[str],
    variations: dict[str, str],
) -> dict[str, Any]:
    """The panel redrawn for a slide, as a Plotly JSON dict {data, layout} for the browser to
    turn into PNG or SVG: fixed size, text about twice the screen size (title a little
    larger), thicker lines and points, a title (batch, panel, subtitle_parts) and, below the
    plot, which variation each shown sub-batch stands for. NOMAD text is escaped."""
    title, width, height = EXPORT_SIZES[panel]
    shown = list(
        dict.fromkeys(t.legendgroup or t.name for t in fig.data if t.legendgroup or t.name)
    )
    caption = [
        f"<b>{html.escape(s)}</b>: {html.escape(variations[s])}" for s in shown if s in variations
    ]
    caption_height = 34 * len(caption) + 30
    figure = copy.deepcopy(fig.to_plotly_json())
    layout = figure.setdefault("layout", {})
    margin = layout.get("margin") or {}
    layout.update(
        width=width,
        height=height + caption_height,
        autosize=False,
        font={**(layout.get("font") or {}), "size": EXPORT_TEXT},
        title={
            "text": (
                f"<b>{html.escape(batch)} · {title}</b><br>"
                f'<span style="font-size:20px">'
                f"{' · '.join(html.escape(p) for p in subtitle_parts if p)}</span>"
            ),
            "x": 0.01,
            "xanchor": "left",
            "y": 1,
            "yref": "container",
            "yanchor": "top",
            "pad": {"t": 20},
            "font": {"size": EXPORT_TEXT},
        },
        margin={**margin, "l": 120, "t": 140, "b": (margin.get("b") or 50) + 30 + caption_height},
    )
    if layout.get("legend"):
        layout["legend"] = {**layout["legend"], "font": {"size": EXPORT_TEXT - 4}}
    annotations = [
        {**a, "font": {**(a.get("font") or {}), "size": EXPORT_TEXT}}
        for a in layout.get("annotations") or []
    ]
    annotations.append(
        {
            "text": "<br>".join(caption),
            "showarrow": False,
            "align": "left",
            "xref": "paper",
            "yref": "paper",
            "x": 0,
            "xanchor": "left",
            "y": 0,
            "yanchor": "top",
            "yshift": -70,
            "font": {"size": EXPORT_TEXT - 2},
        }
    )
    layout["annotations"] = annotations
    for axis in [k for k in layout if k[:5] in ("xaxis", "yaxis")]:
        layout[axis] = {
            **layout[axis],
            "automargin": True,
            "tickfont": {"size": EXPORT_TEXT - 2},
            "title": {**(layout[axis].get("title") or {}), "font": {"size": EXPORT_TEXT}},
        }
    for trace in figure.get("data", []):
        if trace.get("type") == "box":
            trace["marker"] = {**(trace.get("marker") or {}), "size": 9}
            trace["line"] = {**(trace.get("line") or {}), "width": 2.5}
        elif trace.get("type") == "scatter":
            trace["marker"] = {**(trace.get("marker") or {}), "size": 8}
            trace["line"] = {**(trace.get("line") or {}), "width": 4}
    return figure
