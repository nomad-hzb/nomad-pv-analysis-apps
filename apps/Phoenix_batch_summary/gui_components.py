"""
gui_components.py - Phoenix Batch Summary
All ipywidgets code: the page of the prototype "JV-dashboard v0.1" (header, JV performance,
independent variables, samples, JV curves) rebuilt with widgets, with the same order, labels,
notes, Filter window, colour palettes and PNG/SVG export. Reads inputs, calls data_manager and
plot_manager, shows the result; no calculations and no API calls here.

The page is built once and reused for every batch: loading changes values and options, never
the widgets, so nothing leaks and keyboard focus stays where it is.
"""

from __future__ import annotations

import html
import json
import logging
import uuid

import data_manager as dm
import ipywidgets as widgets
import plot_manager as pm
import plotly.graph_objects as go
import plotly.io as pio
import plotly.offline
from IPython.display import HTML, display

from hysprint_utils.batch_selection import create_batch_selection

logger = logging.getLogger(__name__)

# The prototype's look (its index.html styles), scoped to the app's classes.
STYLE = """
<style>
.pbs-page { --pbs-bg: #f5f6f8; --pbs-card: #fff; --pbs-text: #1d2433; --pbs-muted: #667085;
  --pbs-primary: #2a4cdf; --pbs-line: #e3e6eb;
  background: var(--pbs-bg); color: var(--pbs-text); padding: 14px 20px; gap: 14px;
  font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; font-size: 14px; }
.pbs-card { background: var(--pbs-card); border: 1px solid var(--pbs-line); border-radius: 8px;
  padding: 12px 14px; min-width: 0; }
.pbs-row { gap: 14px; flex-wrap: wrap; }
.pbs-half { flex: 1 1 420px; min-width: 0; }
.pbs-page h1 { font-size: 20px; margin: 0; font-weight: 600; }
.pbs-page h2 { font-size: 14px; margin: 0; font-weight: 600; }
.pbs-note, .pbs-status { color: var(--pbs-muted); font-size: 13px; }
.pbs-error { color: #b42318 !important; }
.pbs-later { color: var(--pbs-muted); font-style: italic; }
.pbs-toolbar { flex-wrap: wrap; gap: 8px 14px; align-items: center; margin-bottom: 6px; }
.pbs-toolbar .pbs-title { margin-right: auto; }
.pbs-scroll, .pbs-scroll .widget-html-content { max-height: 420px; overflow: auto; }
.pbs-half { align-self: flex-start; }
.pbs-page table { border-collapse: collapse; width: 100%; font-size: 13px; }
.pbs-page td, .pbs-page th { text-align: left; padding: 3px 6px;
  border-bottom: 1px solid var(--pbs-line); vertical-align: top; }
.pbs-page th { color: var(--pbs-muted); font-weight: 500; }
.pbs-page .num { text-align: right; white-space: nowrap; }
.pbs-page code { font-size: 12px; }
.pbs-btn button, button.pbs-btn { background: #fff; border: 1px solid #c3c8d1;
  border-radius: 6px; color: var(--pbs-text); }
button.pbs-btn.pbs-active { border-color: var(--pbs-primary); color: var(--pbs-primary);
  font-weight: 600; }
button.pbs-wheel { width: 15px !important; min-width: 15px; height: 15px; padding: 0;
  border-radius: 50%; border: 1px solid #c3c8d1;
  background: conic-gradient(#e15759, #f28e2b, #edc948, #59a14f, #4e79a7, #b07aa1, #e15759); }
.pbs-menu { background: #fff; border: 1px solid var(--pbs-line); border-radius: 8px;
  box-shadow: 0 6px 20px rgba(20, 24, 40, 0.15); padding: 6px; align-self: flex-end; }
.pbs-menu button { border: 0; background: #fff; text-align: left; }
.pbs-menu button:hover, .pbs-menu button.pbs-chosen { background: #eef1fb; }
.pbs-swatch i { width: 14px; height: 14px; display: inline-block; }
.pbs-dialog { border: 1px solid var(--pbs-line); border-radius: 10px; padding: 16px 18px;
  max-width: 440px; box-shadow: 0 6px 20px rgba(20, 24, 40, 0.15); background: #fff; }
.pbs-dialog h3 { margin: 0 0 6px; font-size: 15px; }
</style>
"""

PANEL_TITLES = {
    "performance": "JV performance: Voc, Jsc, FF, PCE",
    "curves": "JV curves: best device per sub-batch (reverse and forward)",
}
FILTER_ROWS = [("voc", "Voc [V]"), ("jsc", "Jsc [mA/cm²]"), ("ff", "FF [%]"), ("pce", "PCE [%]")]
SUB_BATCH_HINT = "e.g. A, B, J (empty: all)"

# Export in the browser, as in the prototype: the slide figure is drawn off-screen and turned
# into a PNG or SVG by plotly.js. window.Plotly is there when the page shows a plot widget;
# otherwise the same plotly.js version is loaded once from the Plotly CDN. Built with
# str.replace, not an f-string: one stray brace in the JavaScript would break an f-string.
EXPORT_SCRIPT = """<script>
(async function () {
  const figure = __FIGURE__, format = __FORMAT__, filename = __FILENAME__;
  const message = document.querySelector(__MESSAGE__);
  const say = (text) => { if (message) message.textContent = text; };
  try {
    if (!window.Plotly) {
      await new Promise((resolve, reject) => {
        const amd = window.define;  // a RequireJS page would swallow the global
        window.define = undefined;
        const script = document.createElement('script');
        script.src = __CDN__;
        script.onload = () => { window.define = amd; resolve(); };
        script.onerror = () => {
          window.define = amd;
          reject(new Error('plotly.js could not be loaded'));
        };
        document.head.appendChild(script);
      });
    }
    const box = document.createElement('div');
    box.style.cssText = 'position: fixed; left: -10000px; top: 0;';
    document.body.appendChild(box);
    try {
      await window.Plotly.newPlot(box, figure.data, figure.layout, {staticPlot: true});
      const url = await window.Plotly.toImage(box, {format: format, width: figure.layout.width,
        height: figure.layout.height, scale: format === 'png' ? 2 : 1});
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      say('');
    } finally {
      window.Plotly.purge(box);
      box.remove();
    }
  } catch (error) {
    say('Export failed: ' + (error && error.message ? error.message : error));
  }
})();
</script>"""


# Fit the page's figures to their cards. The plot widget writes a fixed width of 700 px into
# the layout (checked in Voila with plotly 7); autosize with no width uses the card's width.
RESIZE_SCRIPT = """<script>
setTimeout(function () {
  document.querySelectorAll('.pbs-page .js-plotly-plot').forEach(function (gd) {
    if (window.Plotly) { window.Plotly.relayout(gd, {autosize: true, width: null}); }
  });
}, 300);
</script>"""


def _html(text: str = "", classes: tuple[str, ...] = ()) -> widgets.HTML:
    widget = widgets.HTML(text)
    for cls in classes:
        widget.add_class(cls)
    return widget


def _button(description: str, tooltip: str = "", classes: tuple[str, ...] = ("pbs-btn",)):
    button = widgets.Button(
        description=description, tooltip=tooltip, layout=widgets.Layout(width="auto")
    )
    for cls in classes:
        button.add_class(cls)
    return button


def _card(children, extra: tuple[str, ...] = ()) -> widgets.VBox:
    box = widgets.VBox(children)
    for cls in ("pbs-card", *extra):
        box.add_class(cls)
    return box


def note_html(parts: list[tuple[str, bool]]) -> str:
    """The (text, is_error) parts of data_manager.panel_notes as HTML, every text escaped."""
    html_parts = []
    for i, (text, is_error) in enumerate(parts):
        piece = html.escape(text)
        if is_error:
            piece = f"<span class='pbs-error'>{piece}</span>"
        html_parts.append(piece if i == 0 else " · " + piece)
    return "".join(html_parts)


def variables_html(variables: list[dict]) -> str:
    rows = "".join(
        f"<tr><td>{html.escape(v['sub_batch'])}</td><td>{html.escape(v['description'])}</td>"
        f"<td>{html.escape(', '.join(str(s) for s in v['samples']))}</td></tr>"
        for v in variables
    )
    return f"<table><tr><th>Sub-batch</th><th>Variation</th><th>Samples</th></tr>{rows}</table>"


def _pce_text(value: float | None) -> str:
    return "–" if value is None else f"{value:.1f} %"


def samples_html(samples: list[dict]) -> str:
    rows = "".join(
        f"<tr><td><code>{html.escape(s['id'])}</code></td><td class='num'>{s['scans']}</td>"
        f"<td class='num'>{_pce_text(s['best_pce'])}</td></tr>"
        for s in samples
    )
    head = (
        "<tr><th>NOMAD ID</th><th class='num'>Scans</th>"
        "<th class='num' title='With the measurement and Filter of the JV performance panel'>"
        "Best PCE</th></tr>"
    )
    return f"<table>{head}{rows}</table>"


class BatchPanel:
    """The shared batch panel, one batch at a time, starting on the group's batches
    ("Filter by group"), with its "Show JV only" button. on_load receives the batch list."""

    def __init__(self, url: str, token: str, on_load, default_group: str) -> None:
        self.widget = create_batch_selection(
            url,
            token,
            on_load,
            filter_label="JV",
            filter_entry_type=dm.MEASUREMENT_TYPE,
            multiple=False,
            default_group=default_group,
        )


class FilterDialog:
    """The Filter window: min/max for Voc, Jsc, FF and PCE; empty means no limit. on_apply
    receives the new ranges and returns an error text, or "" when they were applied."""

    def __init__(self, on_apply) -> None:
        self._on_apply = on_apply
        self._fields: dict[str, tuple[widgets.Text, widgets.Text]] = {}
        rows = [
            widgets.HBox(
                [_html("<b>Parameter</b>"), _html("<b>Min</b>"), _html("<b>Max</b>")],
                layout=widgets.Layout(gap="8px"),
            )
        ]
        for key, label in FILTER_ROWS:
            low = widgets.Text(layout=widgets.Layout(width="90px"))
            high = widgets.Text(layout=widgets.Layout(width="90px"))
            self._fields[key] = (low, high)
            rows.append(
                widgets.HBox(
                    [_html(label, ()), low, high],
                    layout=widgets.Layout(gap="8px", align_items="center"),
                )
            )
        for row in rows:
            row.children[0].layout = widgets.Layout(width="110px")
        for header in rows[0].children[1:]:
            header.layout = widgets.Layout(width="90px")
        self._error = _html("", ("pbs-note", "pbs-error"))
        clear = _button("Clear all")
        cancel = _button("Cancel")
        apply = widgets.Button(description="Apply", button_style="primary")
        clear.on_click(lambda _b: self._clear())
        cancel.on_click(lambda _b: self.close())
        apply.on_click(lambda _b: self._apply())
        self.widget = _card(
            [
                _html("<h3>Filter</h3>"),
                _html(
                    "Scans outside these ranges are filtered out of the view: they are left out "
                    "of the boxplot (and so of its averages and whiskers), the best JV curves "
                    "and the best PCE per sample. An empty field means no limit. Dark and dead "
                    "scans are always left out.",
                    ("pbs-note",),
                ),
                *rows,
                self._error,
                widgets.HBox(
                    [clear, cancel, apply],
                    layout=widgets.Layout(justify_content="flex-end", gap="8px"),
                ),
            ],
            ("pbs-dialog",),
        )
        self.widget.layout.display = "none"

    def open(self, ranges: dm.Ranges) -> None:
        for key, (low, high) in self._fields.items():
            lo, hi = ranges.get(key, (None, None))
            low.value = "" if lo is None else f"{lo:g}"
            high.value = "" if hi is None else f"{hi:g}"
        self._error.value = ""
        self.widget.layout.display = "flex"

    def close(self) -> None:
        self.widget.layout.display = "none"

    def _clear(self) -> None:
        for low, high in self._fields.values():
            low.value = high.value = ""

    def _apply(self) -> None:
        try:
            ranges = {
                key: (dm.parse_limit(low.value), dm.parse_limit(high.value))
                for key, (low, high) in self._fields.items()
            }
        except ValueError as error:
            self._error.value = html.escape(f"{error}.")
            return
        problem = self._on_apply({k: v for k, v in ranges.items() if v != (None, None)})
        if problem:
            self._error.value = html.escape(problem)
            return
        self.close()


class PaletteMenu:
    """The colour wheel's menu: six palettes, each with its first six colours."""

    def __init__(self, on_choose) -> None:
        self._buttons: dict[str, widgets.Button] = {}
        rows = []
        for key, palette in pm.PALETTES.items():
            swatch = "".join(f"<i style='background:{c}'></i>" for c in palette["colors"][:6])
            button = widgets.Button(
                description=palette["name"], layout=widgets.Layout(width="140px")
            )
            button.on_click(lambda _b, key=key: on_choose(key))
            self._buttons[key] = button
            rows.append(
                widgets.HBox(
                    [_html(f"<span class='pbs-swatch'>{swatch}</span>"), button],
                    layout=widgets.Layout(align_items="center", gap="8px"),
                )
            )
        self.widget = widgets.VBox(rows)
        self.widget.add_class("pbs-menu")
        self.widget.layout.display = "none"

    def toggle(self, chosen: str) -> None:
        for key, button in self._buttons.items():
            if key == chosen:
                button.add_class("pbs-chosen")
            else:
                button.remove_class("pbs-chosen")
        hidden = self.widget.layout.display == "none"
        self.widget.layout.display = "flex" if hidden else "none"

    def close(self) -> None:
        self.widget.layout.display = "none"


class JVPanel:
    """One JV panel (performance or curves): title, Measurement, Sub-batches, [Filter],
    PNG / SVG, colour wheel, the note line and the figure."""

    def __init__(self, page: SummaryPage, panel: str, with_filter: bool) -> None:
        self.panel = panel
        self.measurement = widgets.Dropdown(
            description="Measurement",
            tooltip="Which JV measurement of each sample (from the file names: L.1, L.2 ...)",
            style={"description_width": "initial"},
            layout=widgets.Layout(width="auto", min_width="220px"),
        )
        self.measurement.add_class("pbs-note")
        self.sub_batches = widgets.Text(
            description="Sub-batches",
            placeholder=SUB_BATCH_HINT,
            tooltip="Comma-separated sub-batches to plot; press Enter. Empty: all.",
            continuous_update=False,  # Enter or leaving the field, as in the prototype
            style={"description_width": "initial"},
            layout=widgets.Layout(width="260px"),
        )
        self.sub_batches.add_class("pbs-note")
        controls = [
            _html(f"<h2>{PANEL_TITLES[panel]}</h2>", ("pbs-title",)),
            self.measurement,
            self.sub_batches,
        ]
        self.filter_button = None
        if with_filter:
            self.filter_button = _button(
                "Filter …",
                "Leave out scans outside valid ranges (also in the JV curves and the best PCE)",
            )
            controls.append(self.filter_button)
        png = _button("PNG", "Download this view as a picture (for slides)")
        svg = _button(
            "SVG", "Download this view as a vector graphic (PowerPoint: Insert → Pictures)"
        )
        wheel = _button("", "Colours of the boxplots and JV curves", ("pbs-wheel",))
        png.on_click(lambda _b: page.export(panel, "png"))
        svg.on_click(lambda _b: page.export(panel, "svg"))
        wheel.on_click(lambda _b: page.toggle_palette(panel))
        controls.append(widgets.HBox([png, svg, wheel], layout=widgets.Layout(gap="4px")))
        toolbar = widgets.HBox(controls)
        toolbar.add_class("pbs-toolbar")
        self.menu = PaletteMenu(page.choose_palette)
        self.note = _html("", ("pbs-note",))
        self.export_message = _html("", ("pbs-note", "pbs-error"))
        self.message_class = f"pbs-export-{uuid.uuid4().hex[:10]}"
        self.export_message.add_class(self.message_class)
        self.figure = go.FigureWidget()
        self.figure._config = {"responsive": True, "displaylogo": False}
        self.last_figure: go.Figure | None = None
        self.children = [toolbar, self.menu.widget]
        self.tail = [self.note, self.export_message, self.figure]

    def show(self, figure: go.Figure) -> None:
        """Replace the shown traces and layout in the same widget."""
        self.last_figure = figure
        with self.figure.batch_update():
            self.figure.data = []
            self.figure.add_traces(list(figure.data))
            self.figure.layout = figure.layout


class SummaryPage:
    """Header (title, NOMAD project, status) and the four sections of the summary page.
    show(dm) puts a loaded batch on it; changing a setting redraws without reading NOMAD."""

    def __init__(self, batch_panel: widgets.Widget, js_out: widgets.Output, on_project) -> None:
        self._dm: dm.PhoenixDataManager | None = None
        self._settings = dm.Settings()
        self._palette = pm.DEFAULT_PALETTE
        self._summary: dict | None = None
        self._updating = False
        self._js_out = js_out
        self._on_project = on_project

        self.title = _html("<h1>Batch summary</h1>")
        self.project = widgets.Dropdown(
            description="NOMAD project",
            disabled=True,
            style={"description_width": "initial"},
            layout=widgets.Layout(width="auto", min_width="320px", max_width="560px"),
        )
        self.project.observe(self._project_changed, names="value")
        self.status = _html("Choose a batch and click Load Data.", ("pbs-status",))
        header = _card(
            [
                self.title,
                widgets.HBox(
                    [batch_panel, widgets.VBox([self.project, self.status])],
                    layout=widgets.Layout(gap="24px", flex_flow="row wrap"),
                ),
            ]
        )

        self.performance = JVPanel(self, "performance", with_filter=True)
        self.curves = JVPanel(self, "curves", with_filter=False)
        self.filter = FilterDialog(self._apply_ranges)
        self.performance.filter_button.on_click(lambda _b: self.filter.open(self._settings.ranges))
        for jv_panel in (self.performance, self.curves):
            jv_panel.measurement.observe(
                lambda change, p=jv_panel.panel: self._measurement_changed(p, change),
                names="value",
            )
            jv_panel.sub_batches.observe(
                lambda change, p=jv_panel.panel: self._sub_batches_changed(p, change),
                names="value",
            )

        self.variables = _html("", ("pbs-scroll",))
        self.samples = _html("", ("pbs-scroll",))
        self._results = widgets.VBox(
            [
                _card([*self.performance.children, self.filter.widget, *self.performance.tail]),
                widgets.HBox(
                    [
                        _card(
                            [_html("<h2>Independent variables</h2>"), self.variables], ("pbs-half",)
                        ),
                        _card([_html("<h2>Samples</h2>"), self.samples], ("pbs-half",)),
                    ]
                ),
                _card([*self.curves.children, *self.curves.tail]),
            ]
        )
        self._results.children[1].add_class("pbs-row")
        self._results.add_class("pbs-row")
        self._results.layout.display = "none"
        self._resize_out = widgets.Output()
        self.widget = widgets.VBox([header, self._results, self._resize_out])
        self.widget.add_class("pbs-page")
        self.widget.layout.gap = "14px"

    # -------------------------------------------------------------- loading

    def say(self, text: str, error: bool = False) -> None:
        self.status.value = html.escape(text)
        if error:
            self.status.add_class("pbs-error")
        else:
            self.status.remove_class("pbs-error")

    def clear(self) -> None:
        """Before every load: nothing of the previous batch stays on the page."""
        self._dm, self._summary = None, None
        self._results.layout.display = "none"
        self.filter.close()
        self.title.value = "<h1>Batch summary</h1>"

    def show(self, manager: dm.PhoenixDataManager, keep_filter: bool = False) -> None:
        """A newly loaded batch: panel settings back to their defaults, the NOMAD project list
        filled, everything drawn. The Filter is cleared too (it belongs to one batch), except
        when the same batch is read from another project (keep_filter)."""
        ranges = self._settings.ranges if keep_filter else {}
        self._dm = manager
        self._settings = dm.Settings(ranges=ranges)
        self.title.value = f"<h1>Batch summary: {html.escape(manager.batch)}</h1>"
        self._updating = True
        try:
            candidates = sorted(manager.candidates, key=lambda c: (-c.jv_count, c.created))
            self.project.options = [
                (
                    f"{c.upload_name or c.upload_id} · {c.lab_id} · {c.jv_count} JV · {c.created}",
                    c.upload_id,
                )
                for c in candidates
            ]
            self.project.value = manager.chosen.upload_id
            self.project.disabled = len(candidates) < 2
            for jv_panel in (self.performance, self.curves):
                jv_panel.sub_batches.value = ""
        finally:
            self._updating = False
        self._results.layout.display = "flex"
        self.redraw()

    def _project_changed(self, change) -> None:
        if self._updating or not self._dm or not change["new"]:
            return
        if change["new"] != self._dm.chosen.upload_id:
            self._on_project(self._dm.batch, change["new"])

    # -------------------------------------------------------------- settings

    def _measurement_changed(self, panel: str, change) -> None:
        if self._updating or not self._dm:
            return
        getattr(self._settings, panel).measurement = change["new"] or ""
        self.redraw()

    def _sub_batches_changed(self, panel: str, change) -> None:
        if self._updating or not self._dm:
            return
        value = ",".join(dm.parse_sub_batches(change["new"]))
        if value == getattr(self._settings, panel).sub_batches:
            return
        getattr(self._settings, panel).sub_batches = value
        self.redraw()

    def _apply_ranges(self, ranges: dm.Ranges) -> str:
        problems = dm.range_problems(ranges)
        if problems:
            return " ".join(problems)
        self._settings.ranges = ranges
        self.redraw()
        return ""

    def toggle_palette(self, panel: str) -> None:
        other = self.curves if panel == "performance" else self.performance
        other.menu.close()
        getattr(self, panel).menu.toggle(self._palette)

    def choose_palette(self, key: str) -> None:
        self._palette = key
        self.performance.menu.close()
        self.curves.menu.close()
        self.redraw()

    # -------------------------------------------------------------- drawing

    def redraw(self) -> None:
        if not self._dm:
            return
        try:
            summary = self._dm.summary(self._settings)
        except ValueError as error:
            self.say(str(error), error=True)
            return
        self._summary = summary
        self._updating = True
        try:
            options = [(o["label"], o["value"]) for o in summary["measurement_options"]]
            for jv_panel in (self.performance, self.curves):
                jv_panel.measurement.options = options
                jv_panel.measurement.value = summary[jv_panel.panel]["measurement"]
                jv_panel.measurement.disabled = len(options) < 2
                jv_panel.note.value = note_html(dm.panel_notes(summary, jv_panel.panel))
        finally:
            self._updating = False
        if self._settings.ranges:
            self.performance.filter_button.add_class("pbs-active")
        else:
            self.performance.filter_button.remove_class("pbs-active")
        self.variables.value = variables_html(summary["variables"])
        self.samples.value = samples_html(summary["samples"])
        perf, curves = summary["performance"], summary["curves"]
        self.performance.show(pm.boxplot_figure(perf["shown"], perf["empty_text"], self._palette))
        self.curves.show(
            pm.best_curves_figure(curves["shown"], curves["empty_text"], self._palette)
        )
        self.say(dm.status_text(summary))
        # Fit the figures to their cards (see RESIZE_SCRIPT).
        with self._resize_out:
            self._resize_out.clear_output(wait=True)
            display(HTML(RESIZE_SCRIPT))

    # -------------------------------------------------------------- export

    def export(self, panel: str, image_format: str) -> None:
        jv_panel = getattr(self, panel)
        summary = self._summary
        if summary is None or jv_panel.last_figure is None:
            return
        info = summary[panel]
        chosen = summary["chosen"]
        ranges_text = dm.filter_text(summary["ranges"])
        subtitle = [
            chosen.upload_name or chosen.upload_id,
            f"Measurement: {dm.measurement_name(summary, info['measurement'])}",
            f"Filter: {ranges_text}" if ranges_text else "No filter",
            f"Sub-batches: {', '.join(info['sub_batches'])}" if info["sub_batches"] else "",
            f"{info['scans']['shown']} scans",
        ]
        variations = {v["sub_batch"]: v["description"] for v in summary["variables"]}
        figure = pm.export_figure(
            jv_panel.last_figure, panel, summary["batch"], subtitle, variations
        )
        script = (
            EXPORT_SCRIPT.replace("__FIGURE__", pio.to_json(figure))
            .replace("__FORMAT__", json.dumps(image_format))
            .replace("__FILENAME__", json.dumps(f"{summary['batch']}_{panel}.{image_format}"))
            .replace("__MESSAGE__", json.dumps(f".{jv_panel.message_class}"))
            .replace("__CDN__", json.dumps(plotly_cdn_url()))
        )
        jv_panel.export_message.value = ""
        with self._js_out:
            self._js_out.clear_output(wait=True)
            display(HTML(script))


def plotly_cdn_url() -> str:
    """plotly.js of the installed plotly version on the Plotly CDN (the export's fallback)."""
    return f"https://cdn.plot.ly/plotly-{plotly.offline.get_plotlyjs_version()}.min.js"


def style_widget() -> widgets.Output:
    """The page's styles, through an Output (a <style> in ipywidgets.HTML would work too, but
    this keeps it out of the page tree's text)."""
    out = widgets.Output()
    with out:
        display(HTML(STYLE))
    return out
