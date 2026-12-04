"""
GUI Components for HySprint Data Analysis Tool
Creates and manages all user interface widgets
"""

from typing import Optional

import config
import ipywidgets as widgets
import plotly.graph_objects as go
import utils
from data_manager import MISSING_VALUE_MODES, RESULT_TYPE_LABELS
from natsort import natsorted

from hysprint_utils.api_calls import get_batch_ids_with_authors
from hysprint_utils.manual import manual_panel
from hysprint_utils.plotting_utils import WidgetFactory


class GUIManager:
    """Manages all GUI widgets for the application."""

    def __init__(self):
        """Initialize all widgets."""
        self._create_widgets()

    def _create_widgets(self):
        """Create all GUI widgets."""
        # ====================================================================
        # BATCH SELECTION WIDGETS (Step 1)
        # ====================================================================
        # Populated by setup_batch_selection() once url/token are available.
        self._batch_records = []  # [{"lab_id": ..., "author_name": ...}, ...]
        self.author_filter = None
        self.search_box = None
        self.batch_selector = None
        self.load_batches_button = None
        self.step1_accordion = None

        # ====================================================================
        # DATA SOURCE SELECTORS
        # ====================================================================
        # Subbatch grouping checkbox
        self.group_by_subbatch = widgets.Checkbox(
            value=True,
            description="Group by subbatch (e.g., HZB_User_1_3 groups _C-1, _C-2, _C-3)",
            style={"description_width": "initial"},
            layout=widgets.Layout(width="95%", margin="10px 0px"),
        )

        self.x_data_source_selector = widgets.Dropdown(
            description="X Data Source:",
            style={"description_width": "120px"},
            layout={"width": "400px"},
            disabled=True,
        )

        self.y_data_source_selector = widgets.Dropdown(
            description="Y Data Source:",
            style={"description_width": "120px"},
            layout={"width": "400px"},
            disabled=True,
        )

        self.color_data_source_selector = widgets.Dropdown(
            description="Color Data Source:",
            style={"description_width": "120px"},
            layout={"width": "400px"},
            disabled=True,
        )

        # ====================================================================
        # MATERIAL/LAYER SELECTORS
        # ====================================================================
        self.x_material_selector = widgets.Dropdown(
            description="X Material:",
            options=["All"],
            value="All",
            style={"description_width": "120px"},
            layout={"width": "400px"},
            disabled=True,
        )

        self.y_material_selector = widgets.Dropdown(
            description="Y Material:",
            options=["All"],
            value="All",
            style={"description_width": "120px"},
            layout={"width": "400px"},
            disabled=True,
        )

        self.color_material_selector = widgets.Dropdown(
            description="Color Material:",
            options=["All"],
            value="All",
            style={"description_width": "120px"},
            layout={"width": "400px"},
            disabled=True,
        )

        # ====================================================================
        # PARAMETER SELECTORS
        # ====================================================================
        self.x_param_selector = widgets.Dropdown(
            description="X Parameter:",
            style={"description_width": "120px"},
            layout={"width": "400px"},
            disabled=True,
        )

        self.y_param_selector = widgets.Dropdown(
            description="Y Parameter:",
            style={"description_width": "120px"},
            layout={"width": "400px"},
            disabled=True,
        )

        self.color_param_selector = widgets.Dropdown(
            description="Color By:",
            style={"description_width": "120px"},
            layout={"width": "400px"},
            disabled=True,
        )

        # ====================================================================
        # PLOT CONFIGURATION
        # ====================================================================
        self.jv_aggregation_selector = widgets.Dropdown(
            options=["All Points", "Mean", "Max", "Min", "Median"],
            value="All Points",
            description="Data Display:",
            style={"description_width": "120px"},
            layout={"width": "400px"},
        )

        self.plot_type_selector = widgets.Dropdown(
            options=["Scatter", "Boxplot"],
            value="Scatter",
            description="Plot Type:",
            style={"description_width": "120px"},
            layout={"width": "400px"},
        )

        self.boxplot_bin_toggle = widgets.Checkbox(
            value=False,
            description="Bin numeric X into groups (Boxplot only)",
            style={"description_width": "initial"},
        )

        self.boxplot_bin_count = widgets.BoundedIntText(
            value=5,
            min=2,
            max=20,
            description="Bins:",
            style={"description_width": "50px"},
            layout={"width": "150px"},
        )

        self.colorscale_selector = widgets.Dropdown(
            options=[
                # ── Colorscales ──
                "Viridis",
                "Plasma",
                "Inferno",
                "Magma",
                "Cividis",
                "Turbo",
                "RdBu",
                "Spectral",
                "Blues",
                "Reds",
                "YlOrRd",
                # ── Single colors ──
                "Blue",
                "Red",
                "Green",
                "Purple",
                "Orange",
                "Gray",
            ],
            value="Viridis",
            description="Color Scale:",
            style={"description_width": "120px"},
            layout={"width": "400px"},
        )

        self.show_varying_only = widgets.ToggleButton(
            value=False,
            description="Show Only Varying Parameters",
            tooltip="Filter to show only parameters that vary across samples",
        )

        self.create_plot_button = widgets.Button(
            description="Create Plot",
            button_style="success",
            icon="chart-line",
            layout={"width": "150px"},
        )

        self.debug_checkbox = widgets.Checkbox(
            value=False,
            description="Show plot data for debugging",
            style={"description_width": "initial"},
        )

        self.download_button = widgets.Button(
            description="Download CSV",
            button_style="info",
            icon="download",
            layout={"width": "150px"},
        )

        self.download_output = widgets.Output()
        # Correlations/RF/BO each need their own download-status Output - a
        # single shared widget placed in multiple tabs gets one live DOM view
        # per tab under Voila (all tabs stay mounted, just hidden), so the
        # Javascript that triggers the browser download fires once per view -
        # i.e. once per tab the widget appears in, all at the same time.
        self.correlation_download_output = widgets.Output()
        self.rf_download_output = widgets.Output()
        self.bo_download_output = widgets.Output()

        # ====================================================================
        # PLOT PRESETS
        # ====================================================================
        self.preset_buttons: dict = {}
        self.preset_accordion = self._create_preset_widgets()

        self.click_output = widgets.Output(
            layout={
                "border": "1px solid #ddd",
                "padding": "4px",
                "min_height": "30px",
                "margin": "4px 0 0 0",
            }
        )

        # ====================================================================
        # OUTPUT WIDGETS
        # ====================================================================
        self.status_output = widgets.Output(
            layout={"border": "1px solid #ddd", "padding": "10px", "height": "150px"}
        )

        self.stats_output = widgets.Output(
            layout={"border": "1px solid #ddd", "padding": "10px", "height": "200px"}
        )

        self.param_summary_output = widgets.Output()

        # ====================================================================
        # ANALYSIS DATA (shared by Correlations / Random Forest / Bayesian Optimization)
        # ====================================================================
        # One Dropdown per multi-layer metadata source (e.g. Spin Coating logs
        # one row per fabrication layer - ETL, Active Layer, HTL, ...) so the
        # merged Analysis Data table uses only the picked layer's row per
        # sample. Rebuilt by set_layer_selectors(); empty when no loaded
        # source has more than one layer_type.
        self.layer_selector_box = widgets.VBox()

        self.results_aggregation_selector = widgets.Dropdown(
            options=["All Points", "Mean", "Median", "Max"],
            value="All Points",
            description="Aggregate pixels via:",
            style={"description_width": "140px"},
            layout={"width": "300px"},
        )

        # NaN handling of the shared analysis dataset (data_manager.MISSING_VALUE_MODES):
        # the models drop every row with a missing value, so a parameter only some
        # samples record can throw most rows away.
        self.missing_values_selector = widgets.Dropdown(
            options=list(MISSING_VALUE_MODES),
            value="Keep as missing",
            description="Missing values:",
            style={"description_width": "140px"},
            layout={"width": "360px"},
        )

        self.results_checklist_box = widgets.VBox(
            layout={
                "max_height": "220px",
                "overflow": "auto",
                "border": "1px solid #ddd",
                "padding": "4px",
            }
        )
        # The checkboxes live in results_checklist_box (the source of truth read
        # by get_checked_results_columns, never displayed); results_tree_box is
        # what the tab shows: the same checkboxes under one heading per
        # result schema (JV, MPP Tracking, ...). Full height, no inner scrollbar.
        self.results_tree_box = widgets.VBox(layout={"padding": "4px"})
        self.results_schemas_html = widgets.HTML()
        self._column_labels: dict = {}  # column -> "column (Schema)" for the filter UI
        self.metadata_checklist_box = widgets.VBox(
            layout={"border": "1px solid #ddd", "padding": "4px"}
        )
        # Text-like process parameters (material, solvent, batch, ...). Off by
        # default: Random Forest and BO only use the ones ticked here.
        self.categorical_checklist_box = widgets.VBox(
            layout={
                "max_height": "160px",
                "overflow": "auto",
                "border": "1px solid #ddd",
                "padding": "4px",
            }
        )
        self.recalculate_button = widgets.Button(
            description="Recalculate",
            button_style="success",
            icon="refresh",
            layout={"width": "160px"},
        )
        self.variation_warning_output = widgets.Output()
        self.analysis_data_status_output = widgets.Output()

        # ====================================================================
        # ANALYSIS DATA - UPLOAD YOUR OWN CSV (bypasses the NOMAD batch load)
        # ====================================================================
        self.analysis_data_upload = widgets.FileUpload(
            description="Upload CSV",
            button_style="primary",
            accept=".csv",
            multiple=False,
            layout={"width": "220px"},
        )
        self.analysis_data_upload_output = widgets.Output()
        # Which uploaded columns are results (targets); every other numeric
        # column becomes a process parameter. Hidden until a CSV is uploaded.
        self.analysis_data_upload_results_selector = widgets.SelectMultiple(
            description="Result columns:",
            style={"description_width": "110px"},
            layout={"width": "450px", "height": "140px"},
        )
        self.analysis_data_upload_roles_box = widgets.VBox(
            [
                widgets.HTML(
                    "<p style='color:#666;'>Pick which uploaded columns are "
                    "<b>results</b> (what you measured and want to optimize, e.g. "
                    "efficiency). Every other numeric column is treated as a process "
                    "parameter. Ctrl/Shift-click to select several.</p>"
                ),
                self.analysis_data_upload_results_selector,
            ],
            layout={"display": "none"},
        )

        # ====================================================================
        # ANALYSIS DATA - ROW FILTERS (e.g. "Fill Factor (JV) >= 0.3")
        # ====================================================================
        self.filter_column_selector = widgets.Dropdown(
            description="Column:",
            style={"description_width": "60px"},
            layout={"width": "300px"},
        )
        self.filter_operator_selector = widgets.Dropdown(
            options=[">=", ">", "<=", "<", "==", "!="],
            value=">=",
            description="Op:",
            style={"description_width": "40px"},
            layout={"width": "110px"},
        )
        self.filter_value_input = widgets.FloatText(
            description="Value:",
            style={"description_width": "50px"},
            layout={"width": "160px"},
        )
        self.add_filter_button = widgets.Button(
            description="Add Filter",
            button_style="warning",
            icon="filter",
            layout={"width": "140px"},
        )
        self.confirm_filters_button = widgets.Button(
            description="Confirm filters",
            button_style="success",
            icon="check",
            tooltip="Apply the filters and excluded samples below to every tab",
            layout={"width": "180px"},
        )
        self.filters_pending_html = widgets.HTML("")
        self.active_filters_box = widgets.VBox(
            layout={
                "border": "1px solid #ddd",
                "padding": "6px",
                "min_height": "34px",
                "margin": "6px 0 0 0",
            }
        )

        # ====================================================================
        # ANALYSIS DATA - EXCLUDE SPECIFIC SAMPLES (by identity, not by value)
        # ====================================================================
        self.sample_exclusion_checklist_box = widgets.VBox(
            layout={
                "max_height": "220px",
                "overflow": "auto",
                "border": "1px solid #ddd",
                "padding": "4px",
            }
        )
        self.sample_exclusion_accordion = widgets.Accordion(
            children=[self.sample_exclusion_checklist_box],
            titles=("Exclude specific samples",),
        )
        self.sample_exclusion_accordion.selected_index = None

        # ====================================================================
        # ANALYSIS DATA - DEBUG PREVIEW TABLE
        # ====================================================================
        self.analysis_data_preview_download_button = widgets.Button(
            description="Download CSV",
            button_style="info",
            icon="download",
            layout={"width": "150px"},
        )
        self.analysis_data_preview_download_output = widgets.Output()
        self.analysis_data_preview_output = widgets.Output()
        self.analysis_data_preview_accordion = widgets.Accordion(
            children=[
                widgets.VBox(
                    [
                        self.analysis_data_preview_download_button,
                        self.analysis_data_preview_download_output,
                        self.analysis_data_preview_output,
                    ]
                )
            ],
            titles=("Show data used for analysis",),
        )
        self.analysis_data_preview_accordion.selected_index = None

        # ====================================================================
        # CORRELATION MATRIX
        # ====================================================================
        self.correlation_min_unique = widgets.IntText(
            value=5,
            description="Min unique values:",
            tooltip="Only include numeric parameters with more than this many distinct values",
            style={"description_width": "140px"},
            layout={"width": "260px"},
        )

        self.correlation_per_sample = widgets.Checkbox(
            value=True,
            description="One point per sample",
            indent=False,
            tooltip=(
                "Average repeated rows of a sample (e.g. pixels under 'All Points') "
                "before correlating, so each sample counts once"
            ),
            layout={"width": "170px"},
        )

        self.correlation_plot_type = widgets.Dropdown(
            options=["Heatmap", "Scatter Matrix"],
            value="Heatmap",
            description="Format:",
            style={"description_width": "70px"},
            layout={"width": "220px"},
        )

        self.find_correlations_button = widgets.Button(
            description="Find Correlations",
            button_style="success",
            icon="table",
            layout={"width": "180px"},
        )

        self.correlation_download_button = widgets.Button(
            description="Download CSV",
            button_style="info",
            icon="download",
            layout={"width": "150px"},
        )

        self.correlation_status_output = widgets.Output()

        self.correlation_widget = go.FigureWidget()
        self.correlation_widget.update_layout(
            height=600,
            template="plotly_white",
            title='Select data sources, then click "Find Correlations"',
        )

        self.correlation_scatter_output = widgets.Output()

        # ====================================================================
        # RANDOM FOREST
        # ====================================================================
        self.rf_target_selector = widgets.Dropdown(
            description="Target:",
            style={"description_width": "100px"},
            layout={"width": "350px"},
            disabled=True,
        )

        self.run_rf_button = widgets.Button(
            description="Run Random Forest",
            button_style="success",
            icon="tree",
            layout={"width": "200px"},
        )

        self.rf_download_button = widgets.Button(
            description="Download CSV",
            button_style="info",
            icon="download",
            layout={"width": "150px"},
        )

        self.rf_output = widgets.Output()
        # Partial-dependence subplots, rendered fresh each run (subplot count varies).
        self.rf_pdp_output = widgets.Output()

        self.rf_widget = go.FigureWidget()
        self.rf_widget.update_layout(
            height=450,
            template="plotly_white",
            title='Pick a target and click "Run Random Forest"',
        )

        # ====================================================================
        # BAYESIAN OPTIMIZATION
        # ====================================================================
        self.bo_target_selector = widgets.Dropdown(
            description="Target:",
            style={"description_width": "100px"},
            layout={"width": "350px"},
            disabled=True,
        )

        self.bo_direction_selector = widgets.Dropdown(
            options=["Maximize", "Minimize"],
            value="Maximize",
            description="Goal:",
            style={"description_width": "100px"},
            layout={"width": "200px"},
        )

        self.bo_n_suggestions = widgets.BoundedIntText(
            value=5,
            min=1,
            max=20,
            description="Suggestions:",
            style={"description_width": "90px"},
            layout={"width": "170px"},
        )

        self.bo_log_target = widgets.Checkbox(
            value=False,
            description="Log scale target",
            indent=False,
            tooltip=(
                "Model log10 of the target - for targets spanning decades "
                "(currents, resistances). Needs every value > 0."
            ),
            layout={"width": "140px"},
        )

        self.suggest_experiments_button = widgets.Button(
            description="Suggest Next Experiments",
            button_style="success",
            icon="lightbulb-o",
            layout={"width": "220px"},
        )

        self.bo_download_button = widgets.Button(
            description="Download CSV",
            button_style="info",
            icon="download",
            layout={"width": "150px"},
        )

        self.bo_output = widgets.Output()

        # Per-parameter search space (min / max / integer / fixed value), rebuilt
        # by set_bo_search_space() whenever the checked metadata columns change.
        self.bo_search_space_box = widgets.VBox()
        self.bo_search_space_accordion = widgets.Accordion(
            children=[
                widgets.VBox(
                    [
                        widgets.HTML(
                            "<p style='color:#666;'>Where suggestions may be placed. "
                            "Defaults to the range already measured. Narrow or widen a "
                            "range, mark a parameter as <b>integer</b> (only whole numbers "
                            "are suggested; detected automatically when all measured values "
                            "are whole numbers), or <b>fix</b> it to one value for every "
                            "suggestion. Measured samples outside the range still train "
                            "the model.</p>"
                        ),
                        self.bo_search_space_box,
                    ]
                )
            ],
            selected_index=None,
        )
        self.bo_search_space_accordion.set_title(0, "Search space (optional)")

        self.bo_batch_offset = widgets.Checkbox(
            value=True,
            description="Correct for batch offsets",
            indent=False,
            tooltip=(
                "Fit a constant offset per batch (day, precursor lot) so batch "
                "differences don't look like parameter effects. Used when the data "
                "has a 'batch' column with 2+ values."
            ),
            layout={"width": "190px"},
        )

        # Up to two constraints on other Results columns, e.g. dark current <= 1e-9.
        self.bo_constraint_rows = []
        for _ in range(2):
            enable = widgets.Checkbox(value=False, indent=False, layout={"width": "30px"})
            column = widgets.Dropdown(layout={"width": "260px"})
            op = widgets.Dropdown(options=["<=", ">="], value="<=", layout={"width": "70px"})
            value = widgets.FloatText(value=0.0, layout={"width": "120px"})
            self.bo_constraint_rows.append((enable, column, op, value))
        self.bo_constraints_accordion = widgets.Accordion(
            children=[
                widgets.VBox(
                    [
                        widgets.HTML(
                            "<p style='color:#666;'>Only suggest experiments likely to keep "
                            "another result within a limit (e.g. dark current &lt;= a "
                            "maximum). Each constraint gets its own model; suggestions are "
                            "scored by expected improvement times the probability of "
                            "meeting every limit.</p>"
                        ),
                        *[widgets.HBox(list(row)) for row in self.bo_constraint_rows],
                    ]
                )
            ],
            selected_index=None,
        )
        self.bo_constraints_accordion.set_title(0, "Constraints (optional)")

        self.bo_pareto_enable = widgets.Checkbox(
            value=False, description="Trade off against", indent=False, layout={"width": "140px"}
        )
        self.bo_pareto_target = widgets.Dropdown(layout={"width": "260px"})
        self.bo_pareto_direction = widgets.Dropdown(
            options=["Maximize", "Minimize"], value="Maximize", layout={"width": "110px"}
        )
        self.bo_pareto_accordion = widgets.Accordion(
            children=[
                widgets.VBox(
                    [
                        widgets.HTML(
                            "<p style='color:#666;'>Optimize the target and a second "
                            "result together. Instead of one best point, the suggestions "
                            "spread along the trade-off between the two: each one weighs "
                            "them differently (from mostly the target to mostly the "
                            "second result). Log scale does not apply here.</p>"
                        ),
                        widgets.HBox(
                            [self.bo_pareto_enable, self.bo_pareto_target, self.bo_pareto_direction]
                        ),
                    ]
                )
            ],
            selected_index=None,
        )
        self.bo_pareto_accordion.set_title(0, "Second objective (optional)")

        self.bo_widget = go.FigureWidget()
        self.bo_widget.update_layout(
            height=450,
            template="plotly_white",
            title='Pick a target and click "Suggest Next Experiments"',
        )

        # Leave-one-sample-out check of the GP: predicted vs observed.
        self.bo_loo_widget = go.FigureWidget()
        self.bo_loo_widget.update_layout(
            height=450,
            template="plotly_white",
            title="Model check (appears after running)",
        )

        # ====================================================================
        # EXPERIMENTAL: PCA
        # ====================================================================
        self.experimental_pca_color_selector = widgets.Dropdown(
            description="Color by:",
            style={"description_width": "100px"},
            layout={"width": "350px"},
        )

        self.experimental_pca_run_button = widgets.Button(
            description="Run PCA",
            button_style="success",
            icon="compress",
            layout={"width": "160px"},
        )

        self.experimental_pca_output = widgets.Output()

        self.experimental_pca_widget = go.FigureWidget()
        self.experimental_pca_widget.update_layout(
            height=500, template="plotly_white", title='Click "Run PCA"'
        )

        # ====================================================================
        # EXPERIMENTAL: PARETO FRONT
        # ====================================================================
        self.experimental_pareto_target_a_selector = widgets.Dropdown(
            description="Target A:",
            style={"description_width": "100px"},
            layout={"width": "300px"},
            disabled=True,
        )
        self.experimental_pareto_direction_a_selector = widgets.Dropdown(
            options=["Maximize", "Minimize"],
            value="Maximize",
            description="Goal A:",
            style={"description_width": "80px"},
            layout={"width": "180px"},
        )
        self.experimental_pareto_target_b_selector = widgets.Dropdown(
            description="Target B:",
            style={"description_width": "100px"},
            layout={"width": "300px"},
            disabled=True,
        )
        self.experimental_pareto_direction_b_selector = widgets.Dropdown(
            options=["Maximize", "Minimize"],
            value="Maximize",
            description="Goal B:",
            style={"description_width": "80px"},
            layout={"width": "180px"},
        )

        self.experimental_pareto_run_button = widgets.Button(
            description="Find Pareto Front",
            button_style="success",
            icon="balance-scale",
            layout={"width": "180px"},
        )

        self.experimental_pareto_output = widgets.Output()

        self.experimental_pareto_widget = go.FigureWidget()
        self.experimental_pareto_widget.update_layout(
            height=500,
            template="plotly_white",
            title='Pick two targets and click "Find Pareto Front"',
        )

        # ====================================================================
        # EXPERIMENTAL: OUTLIER DETECTION
        # ====================================================================
        self.experimental_outlier_contamination_selector = widgets.BoundedFloatText(
            value=0.05,
            min=0.01,
            max=0.5,
            step=0.01,
            description="Contamination:",
            style={"description_width": "110px"},
            layout={"width": "220px"},
        )

        self.experimental_outlier_run_button = widgets.Button(
            description="Detect Outliers",
            button_style="success",
            icon="search",
            layout={"width": "180px"},
        )

        self.experimental_outlier_output = widgets.Output()

        self.experimental_outlier_widget = go.FigureWidget()
        self.experimental_outlier_widget.update_layout(
            height=500, template="plotly_white", title='Click "Detect Outliers"'
        )

        # ====================================================================
        # EXPERIMENTAL: PROCESS DRIFT
        # ====================================================================
        self.experimental_drift_param_selector = widgets.Dropdown(
            description="Parameter:",
            style={"description_width": "100px"},
            layout={"width": "350px"},
            disabled=True,
        )

        self.experimental_drift_run_button = widgets.Button(
            description="Check Drift",
            button_style="success",
            icon="line-chart",
            layout={"width": "160px"},
        )

        self.experimental_drift_output = widgets.Output()

        self.experimental_drift_widget = go.FigureWidget()
        self.experimental_drift_widget.update_layout(
            height=450, template="plotly_white", title='Pick a parameter and click "Check Drift"'
        )

        # ====================================================================
        # EXPERIMENTAL: ANOVA
        # ====================================================================
        self.experimental_anova_group_selector = widgets.Dropdown(
            description="Group by:",
            style={"description_width": "100px"},
            layout={"width": "350px"},
            disabled=True,
        )
        self.experimental_anova_value_selector = widgets.Dropdown(
            description="Measure:",
            style={"description_width": "100px"},
            layout={"width": "350px"},
            disabled=True,
        )

        self.experimental_anova_run_button = widgets.Button(
            description="Run ANOVA",
            button_style="success",
            icon="calculator",
            layout={"width": "160px"},
        )

        self.experimental_anova_output = widgets.Output()

        self.experimental_anova_widget = go.FigureWidget()
        self.experimental_anova_widget.update_layout(
            height=450,
            template="plotly_white",
            title='Pick a group and measure, then click "Run ANOVA"',
        )

        # ====================================================================
        # PLOT WIDGET
        # ====================================================================
        self.plot_widget = go.FigureWidget()
        self.plot_widget.update_layout(
            height=600, template="plotly_white", title='Select data and click "Create Plot"'
        )

    def _create_preset_widgets(self) -> widgets.Accordion:
        """Build one button per config.PRESET_PLOTS entry, in a collapsible
        Accordion that starts open (a discovery aid, not something to hide once used).
        """
        buttons = []
        for preset in config.PRESET_PLOTS:
            button = widgets.Button(
                description=preset["label"],
                button_style="info",
                icon="bolt",
                layout={"width": "auto"},
            )
            self.preset_buttons[preset["id"]] = button
            buttons.append(button)

        # flex_flow "row wrap" + align_items "flex-start" - without these a
        # Box's children stretch to the full container width by default, which
        # turns short preset buttons into full-width bars.
        button_row = widgets.HBox(
            buttons, layout={"flex_flow": "row wrap", "align_items": "flex-start"}
        )
        accordion = widgets.Accordion(
            children=[button_row],
            titles=("Plot Presets",),
        )
        accordion.selected_index = 0  # Start open
        return accordion

    def connect_preset_callbacks(self, handler):
        """Wire each preset button to `handler(preset_dict)`."""
        presets_by_id = {preset["id"]: preset for preset in config.PRESET_PLOTS}
        for preset_id, button in self.preset_buttons.items():
            preset = presets_by_id[preset_id]
            button.on_click(lambda _button, preset=preset: handler(preset))

    def connect_callbacks(self, callbacks: dict):
        """
        Connect widget callbacks to handler functions.

        Args:
            callbacks: Dictionary mapping widget names to callback functions
        """
        # Batch selection
        if "search_box" in callbacks:
            self.search_box.observe(callbacks["search_box"], names="value")
        if "author_filter" in callbacks:
            self.author_filter.observe(callbacks["author_filter"], names="value")
        if "load_batches" in callbacks:
            self.load_batches_button.on_click(callbacks["load_batches"])

        # Data sources
        if "x_data_source" in callbacks:
            self.x_data_source_selector.observe(callbacks["x_data_source"], names="value")
        if "y_data_source" in callbacks:
            self.y_data_source_selector.observe(callbacks["y_data_source"], names="value")
        if "color_data_source" in callbacks:
            self.color_data_source_selector.observe(callbacks["color_data_source"], names="value")

        # Materials
        if "x_material" in callbacks:
            self.x_material_selector.observe(callbacks["x_material"], names="value")
        if "y_material" in callbacks:
            self.y_material_selector.observe(callbacks["y_material"], names="value")
        if "color_material" in callbacks:
            self.color_material_selector.observe(callbacks["color_material"], names="value")

        # Plot controls
        if "create_plot" in callbacks:
            self.create_plot_button.on_click(callbacks["create_plot"])
        if "toggle_varying" in callbacks:
            self.show_varying_only.observe(callbacks["toggle_varying"], names="value")

        if "download" in callbacks:
            self.download_button.on_click(callbacks["download"])

        if "find_correlations" in callbacks:
            self.find_correlations_button.on_click(callbacks["find_correlations"])

        if "run_random_forest" in callbacks:
            self.run_rf_button.on_click(callbacks["run_random_forest"])
        if "suggest_experiments" in callbacks:
            self.suggest_experiments_button.on_click(callbacks["suggest_experiments"])
        if "recalculate_analysis_data" in callbacks:
            self.recalculate_button.on_click(callbacks["recalculate_analysis_data"])
        if "upload_analysis_csv" in callbacks:
            self.analysis_data_upload.observe(callbacks["upload_analysis_csv"], names="value")
        if "missing_values_changed" in callbacks:
            self.missing_values_selector.observe(callbacks["missing_values_changed"], names="value")
        if "upload_results_columns_changed" in callbacks:
            self.analysis_data_upload_results_selector.observe(
                callbacks["upload_results_columns_changed"], names="value"
            )
        if "confirm_filters" in callbacks:
            self.confirm_filters_button.on_click(callbacks["confirm_filters"])
        if "add_row_filter" in callbacks:
            self.add_filter_button.on_click(callbacks["add_row_filter"])
        if "download_analysis_data_preview" in callbacks:
            self.analysis_data_preview_download_button.on_click(
                callbacks["download_analysis_data_preview"]
            )
        if "download_correlations" in callbacks:
            self.correlation_download_button.on_click(callbacks["download_correlations"])
        if "download_rf_results" in callbacks:
            self.rf_download_button.on_click(callbacks["download_rf_results"])
        if "download_bo_suggestions" in callbacks:
            self.bo_download_button.on_click(callbacks["download_bo_suggestions"])

        # Experimental tab
        if "run_pca" in callbacks:
            self.experimental_pca_run_button.on_click(callbacks["run_pca"])
        if "find_pareto_front" in callbacks:
            self.experimental_pareto_run_button.on_click(callbacks["find_pareto_front"])
        if "detect_outliers" in callbacks:
            self.experimental_outlier_run_button.on_click(callbacks["detect_outliers"])
        if "compute_process_drift" in callbacks:
            self.experimental_drift_run_button.on_click(callbacks["compute_process_drift"])
        if "run_anova" in callbacks:
            self.experimental_anova_run_button.on_click(callbacks["run_anova"])

    def set_layer_selectors(self, layer_options: dict) -> None:
        """(Re)build the Layer Selection dropdowns, one per metadata source
        that logs more than one row per sample (keyed by layer_type, e.g.
        Spin Coating's ETL/Active Layer/HTL/...). A source already reduced to
        the previous choice keeps it if still valid; a new source defaults to
        its first (alphabetical) layer_type. Empty input renders no dropdowns
        - nothing needs picking when no loaded source has multiple layers.
        """
        previous = {dd.description: dd.value for dd in self.layer_selector_box.children}
        self.layer_selector_box.children = [
            widgets.Dropdown(
                description=metadata_type,
                options=values,
                value=previous.get(metadata_type)
                if previous.get(metadata_type) in values
                else values[0],
                style={"description_width": "160px"},
                layout={"width": "400px"},
            )
            for metadata_type, values in layer_options.items()
        ]

    def get_layer_selections(self) -> dict:
        """{metadata_type: chosen layer_type} for every source with more than
        one layer_type loaded - see set_layer_selectors."""
        return {dd.description: dd.value for dd in self.layer_selector_box.children}

    def set_analysis_columns(
        self,
        results_cols: list,
        metadata_cols: list,
        results_groups: Optional[dict] = None,
        metadata_groups: Optional[dict] = None,
        categorical_cols: list = (),
    ):
        """(Re)build the Results / Process Metadata checkbox lists on the Analysis
        Data tab. Called whenever the shared analysis dataframe is rebuilt (batch
        load or Recalculate) - a column already present keeps whatever checked
        state the user gave it rather than resetting to checked, so deselecting
        a few and hitting Recalculate doesn't silently bring them all back. A
        column that's new (first load, or newly appeared after a batch change)
        defaults to checked, matching the original all-checked-by-default
        behavior for columns nobody has made a choice about yet.

        results_groups maps a results column to its result schema label (e.g.
        "JV"); the Results tree shows one branch per label. Columns without an
        entry (e.g. from an uploaded CSV) go in a single "Results" branch.
        results_groups / metadata_groups also label the row-filter column
        dropdown, e.g. "annealing_temperature (Spin Coating)".
        """
        previous_results = {cb.description: cb.value for cb in self.results_checklist_box.children}
        previous_metadata = {
            cb.description: cb.value for cb in self.metadata_checklist_box.children
        }

        self.results_checklist_box.children = [
            widgets.Checkbox(
                value=previous_results.get(col, not config.is_identifier_like(col)),
                description=col,
                indent=False,
            )
            for col in results_cols
        ]
        self.metadata_checklist_box.children = [
            widgets.Checkbox(
                value=previous_metadata.get(col, not config.is_identifier_like(col)),
                description=col,
                indent=False,
            )
            for col in metadata_cols
        ]
        self._render_results_tree(results_groups or {})
        previous_categorical = {
            cb.description: cb.value for cb in self.categorical_checklist_box.children
        }
        self.categorical_checklist_box.children = [
            widgets.Checkbox(
                value=previous_categorical.get(col, False), description=col, indent=False
            )
            for col in categorical_cols
        ] or [widgets.HTML("<span style='color:#888;'>None in the current data.</span>")]

        previous_filter_column = self.filter_column_selector.value
        schema_of = {**(metadata_groups or {}), **(results_groups or {})}
        filter_columns = sorted(set(results_cols) | set(metadata_cols))
        self._column_labels = {
            col: f"{col} ({schema_of[col]})" if col in schema_of else col for col in filter_columns
        }
        # (label, column) pairs: the dropdown shows the schema, its value stays
        # the bare column name the filters and dataframe use.
        filter_options = [(self._column_labels[col], col) for col in filter_columns]
        self.filter_column_selector.options = filter_options
        if previous_filter_column in filter_columns:
            self.filter_column_selector.value = previous_filter_column
        elif filter_columns:
            self.filter_column_selector.value = filter_columns[0]

    def _render_results_tree(self, results_groups: dict) -> None:
        """Arrange the checkboxes of results_checklist_box under one static
        heading per result schema, each with a select-all toggle."""
        by_group: dict = {}
        for checkbox in self.results_checklist_box.children:
            group = results_groups.get(checkbox.description, "Results")
            by_group.setdefault(group, []).append(checkbox)

        branches = []
        for group in sorted(by_group, key=lambda g: (g != "JV", g)):
            boxes = by_group[group]
            select_all = widgets.Checkbox(
                value=all(cb.value for cb in boxes), description="Select all", indent=False
            )

            def _toggle_all(change, boxes=boxes):
                for cb in boxes:
                    cb.value = change["new"]

            select_all.observe(_toggle_all, names="value")
            branches.append(
                widgets.VBox(
                    [
                        widgets.HTML(
                            f"<b style='color:#444;'>{group}</b> "
                            f"<span style='color:#888;'>({len(boxes)})</span>"
                        ),
                        select_all,
                        *boxes,
                    ],
                    layout={"margin": "0 0 8px 0"},
                )
            )
        self.results_tree_box.children = branches or [
            widgets.HTML("<span style='color:#888;'>No results loaded.</span>")
        ]
        self.results_schemas_html.value = (
            "<p style='color:#666; margin:0;'>Result schemas available in this app: "
            + ", ".join(RESULT_TYPE_LABELS.values())
            + ".<br><b>Loaded for this dataset:</b> "
            + (", ".join(sorted(by_group, key=lambda g: (g != "JV", g))) or "none")
            + ".</p>"
        )

    def get_checked_results_columns(self) -> list:
        """Column names currently checked in the Results checklist."""
        return [cb.description for cb in self.results_checklist_box.children if cb.value]

    def get_checked_categorical_columns(self) -> list:
        """Column names currently ticked in the Categorical parameters checklist."""
        return [
            cb.description
            for cb in self.categorical_checklist_box.children
            if isinstance(cb, widgets.Checkbox) and cb.value
        ]

    def get_checked_metadata_columns(self) -> list:
        """Column names currently checked in the Process Metadata checklist."""
        return [cb.description for cb in self.metadata_checklist_box.children if cb.value]

    def set_filters_pending(self, pending: bool) -> None:
        """Flag filter/exclusion edits that Confirm filters has not applied yet."""
        self.filters_pending_html.value = (
            "<span style='color:#b36b00; margin-left:12px;'>Unconfirmed changes: click "
            "<b>Confirm filters</b> to apply them.</span>"
            if pending
            else ""
        )
        self.confirm_filters_button.button_style = "warning" if pending else "success"

    def set_filter_summary(self, text: str) -> None:
        """One line on the Filters tab: how many rows and samples pass the filters."""
        self.filter_summary_html.value = (
            "<div style='background:#f5f8fc; border-left:3px solid #2E86AB; padding:6px 12px; "
            f"margin:6px 0; color:#333;'>{text}</div>"
            if text
            else ""
        )

    def render_active_filters(self, row_filters: list, on_remove) -> None:
        """(Re)build the Analysis Data tab's active-filters list, one row per
        filter (e.g. "Fill Factor (JV) >= 0.3") with its own Remove button.

        Args:
            row_filters: list of {"id", "column", "op", "value"} dicts.
            on_remove: callable(filter_id) invoked when a filter's Remove button
                is clicked - owns actually dropping it and recalculating.
        """
        if not row_filters:
            self.active_filters_box.children = [
                widgets.HTML(
                    "<span style='color:#888;'>No filters active - all rows are used.</span>"
                )
            ]
            return

        rows = []
        for row_filter in row_filters:
            column_label = self._column_labels.get(row_filter["column"], row_filter["column"])
            label = widgets.HTML(
                f"<code>{column_label} {row_filter['op']} {row_filter['value']:g}</code>"
            )
            remove_button = widgets.Button(
                description="Remove", icon="times", button_style="danger", layout={"width": "90px"}
            )
            remove_button.on_click(lambda _b, fid=row_filter["id"]: on_remove(fid))
            rows.append(widgets.HBox([label, remove_button]))
        self.active_filters_box.children = rows

    def set_sample_exclusion_checklist(self, sample_ids: list, on_toggle) -> None:
        """(Re)build the "Exclude specific samples" checkbox list, all checked
        (included) by default. A sample already unchecked (excluded) keeps
        that state across a rebuild, matching set_analysis_columns' preserve-
        or-default pattern - so a batch reload or layer-selection change
        doesn't silently bring an excluded sample back.

        Args:
            sample_ids: every sample_id currently in the full (unfiltered)
                analysis dataset.
            on_toggle: observe callback (per checkbox, on the "value" trait)
                invoked immediately on every check/uncheck - owns re-applying
                the exclusion and refreshing the preview/analyses, so
                unchecking a sample takes effect without a separate
                Recalculate click.
        """
        previous = {cb.description: cb.value for cb in self.sample_exclusion_checklist_box.children}
        checkboxes = []
        for sample_id in sample_ids:
            checkbox = widgets.Checkbox(
                value=previous.get(sample_id, True), description=sample_id, indent=False
            )
            checkbox.observe(on_toggle, names="value")
            checkboxes.append(checkbox)
        self.sample_exclusion_checklist_box.children = checkboxes

    def set_bo_search_space(self, defaults: list) -> None:
        """(Re)build the BO tab's search-space rows, one per parameter.

        Args:
            defaults: list of {"col", "min", "max", "integer"} dicts (observed
                range and detected integer-ness), optionally with "measured"
                (start fixed, at "median") for logged conditions. A column already shown keeps
                whatever the user entered while its observed range is unchanged (Recalculate,
                other checked columns); after loading other batches it starts from the new
                range.
        """
        previous = {row._bo_col: row for row in self.bo_search_space_box.children}
        rows = []
        for d in defaults:
            observed = (d.get("min"), d.get("max"), tuple(d.get("levels") or ()))
            kept = previous.get(d["col"])
            if kept is not None and getattr(kept, "_bo_observed", None) == observed:
                rows.append(kept)
                continue
            if d.get("levels") is not None:
                label = widgets.Label(d["col"], layout={"width": "220px"})
                level = widgets.Dropdown(
                    options=["(any)", *d["levels"]],
                    value="(any)",
                    description="level",
                    style={"description_width": "40px"},
                    layout={"width": "300px"},
                )
                row = widgets.HBox([label, level])
                row._bo_col = d["col"]
                row._bo_observed = observed
                row._bo_widgets = (level,)
                rows.append(row)
                continue
            measured = d.get("measured", False)
            label = widgets.Label(
                d["col"] + (" (measured)" if measured else ""), layout={"width": "220px"}
            )
            min_box = widgets.FloatText(
                value=d["min"],
                description="min",
                layout={"width": "150px"},
                style={"description_width": "30px"},
            )
            max_box = widgets.FloatText(
                value=d["max"],
                description="max",
                layout={"width": "150px"},
                style={"description_width": "30px"},
            )
            integer_box = widgets.Checkbox(
                value=d["integer"], description="integer", indent=False, layout={"width": "80px"}
            )
            fix_box = widgets.Checkbox(
                value=measured, description="fix at", indent=False, layout={"width": "65px"}
            )
            fix_value = widgets.FloatText(
                value=d.get("median", d["min"]) if measured else d["min"],
                layout={"width": "90px"},
                disabled=not measured,
            )
            fix_box.observe(
                lambda change, fv=fix_value: setattr(fv, "disabled", not change["new"]),
                names="value",
            )
            row = widgets.HBox([label, min_box, max_box, integer_box, fix_box, fix_value])
            row._bo_col = d["col"]
            row._bo_observed = observed
            row._bo_widgets = (min_box, max_box, integer_box, fix_box, fix_value)
            rows.append(row)
        self.bo_search_space_box.children = rows

    def get_bo_search_space(self) -> dict:
        """{col: {"min", "max", "integer", "fixed" (None or a value)}} from the
        BO tab's search-space rows; a categorical row gives {"categorical": True,
        "fixed": None or a level}."""
        space = {}
        for row in self.bo_search_space_box.children:
            if len(row._bo_widgets) == 1:
                level = row._bo_widgets[0].value
                space[row._bo_col] = {
                    "categorical": True,
                    "fixed": None if level == "(any)" else level,
                }
                continue
            min_box, max_box, integer_box, fix_box, fix_value = row._bo_widgets
            space[row._bo_col] = {
                "min": min_box.value,
                "max": max_box.value,
                "integer": integer_box.value,
                "fixed": fix_value.value if fix_box.value else None,
            }
        return space

    def get_bo_constraints(self) -> list:
        """[{"col", "op", "value"}] for each enabled constraint row with a column."""
        return [
            {"col": column.value, "op": op.value, "value": value.value}
            for enable, column, op, value in self.bo_constraint_rows
            if enable.value and column.value
        ]

    def get_excluded_sample_ids(self) -> set:
        """sample_ids currently unchecked in the "Exclude specific samples" list."""
        return {
            cb.description for cb in self.sample_exclusion_checklist_box.children if not cb.value
        }

    def setup_batch_selection(self, url, token, load_data_function):
        """
        Build the Step 1 batch-selection widgets: a "Filter by user" dropdown, a search
        box, the batch multi-select, and the load button.

        Not using hysprint_utils.batch_selection.create_batch_selection here (as most
        other apps do) because that shared helper has no concept of author filtering -
        adding it there would be a cross-cutting change to 12+ apps for a feature only
        this app needs. get_batch_ids_with_authors (also new) is additive to
        hysprint_utils and safe to share.
        """
        self._batch_records = get_batch_ids_with_authors(url, token)

        # Collapse subbatch duplicates the same way batch_selection.create_batch_selection
        # does: drop a record whose lab_id is exactly another record's lab_id minus its
        # trailing "_..." segment (i.e. keep only the top-level batch id).
        all_lab_ids = [r["lab_id"] for r in self._batch_records]
        records_by_lab_id = {}
        for record in self._batch_records:
            lab_id = record["lab_id"]
            if "_".join(lab_id.split("_")[:-1]) in all_lab_ids:
                continue
            records_by_lab_id[lab_id] = record

        self._batch_records = [records_by_lab_id[lab_id] for lab_id in natsorted(records_by_lab_id)]
        self._batch_ids_all = [r["lab_id"] for r in self._batch_records]

        author_names = sorted({r["author_name"] for r in self._batch_records})

        self.author_filter = widgets.Dropdown(
            options=["All"] + author_names,
            value="All",
            description="Filter by user:",
            style={"description_width": "initial"},
            layout=widgets.Layout(width="300px"),
        )

        self.search_box = widgets.Text(description="Search Batch")

        self.batch_selector = widgets.SelectMultiple(
            options=self._batch_ids_all,
            description="Batches",
            layout=widgets.Layout(width="400px", height="300px"),
        )

        self.load_batches_button = WidgetFactory.create_button(
            description="Load Data", button_style="primary"
        )

        def _apply_filters(*_args):
            search_term = self.search_box.value.strip().lower()
            author = self.author_filter.value
            filtered = [
                r["lab_id"]
                for r in self._batch_records
                if (author == "All" or r["author_name"] == author)
                and (not search_term or search_term in r["lab_id"].lower())
            ]
            self.batch_selector.options = natsorted(filtered)

        self.search_box.observe(_apply_filters, names="value")
        self.author_filter.observe(_apply_filters, names="value")
        self.load_batches_button.on_click(lambda b: load_data_function(self.batch_selector))

        return widgets.VBox(
            [self.author_filter, self.search_box, self.batch_selector, self.load_batches_button]
        )

    def create_layout(self) -> widgets.Widget:
        """Create the complete interface layout."""
        # Title
        title = widgets.HTML(
            "<h1 style='text-align: center; color: #2E86AB;'>HySprint Data Analysis Tool</h1>"
        )

        # Step 1: Batch Selection - full-width, collapsible (open by default)
        batch_selection_body = widgets.VBox(
            [self.author_filter, self.search_box, self.batch_selector, self.load_batches_button]
        )
        self.step1_accordion = widgets.Accordion(
            children=[batch_selection_body],
            titles=("Step 1: Select Batches",),
            layout={"width": "100%"},
        )
        self.step1_accordion.selected_index = 0  # Start open

        # Step 2: Data Sources
        step2 = widgets.VBox(
            [
                widgets.HTML("<h3 style='color: #A23B72;'>Step 2: Select Data Sources</h3>"),
                self.show_varying_only,
                widgets.HTML("<h4 style='color: #666;'>X-Axis Data:</h4>"),
                self.group_by_subbatch,
                self.x_data_source_selector,
                self.x_material_selector,
                self.x_param_selector,
                widgets.HTML("<h4 style='color: #666;'>Y-Axis Data:</h4>"),
                self.y_data_source_selector,
                self.y_material_selector,
                self.y_param_selector,
                widgets.HTML("<h4 style='color: #666;'>Color Data:</h4>"),
                self.color_data_source_selector,
                self.color_material_selector,
                self.color_param_selector,
            ],
            layout={"width": "500px", "padding": "0px 20px 0px 0px"},
        )

        # Step 3: Plot Configuration
        step3 = widgets.VBox(
            [
                widgets.HTML("<h3 style='color: #A23B72;'>Step 3: Configure Plot</h3>"),
                self.plot_type_selector,
                widgets.HBox([self.boxplot_bin_toggle, self.boxplot_bin_count]),
                self.jv_aggregation_selector,
                self.colorscale_selector,
                self.debug_checkbox,
                widgets.HBox([self.create_plot_button, self.download_button]),
                self.download_output,
            ],
            layout={"width": "500px", "padding": "0px"},
        )

        # Steps 2 & 3 side by side ("x-layout")
        steps_2_and_3 = widgets.HBox([step2, step3])

        plotting_tab = widgets.VBox(
            [
                self.preset_accordion,
                steps_2_and_3,
                widgets.HTML("<h3 style='color: #A23B72;'>Visualization</h3>"),
                self.plot_widget,
                self.click_output,
                widgets.HTML("<h3 style='color: #A23B72;'>Statistics</h3>"),
                self.stats_output,
            ],
            layout={"padding": "20px"},
        )

        parameter_summary_tab = widgets.VBox(
            [self.param_summary_output], layout={"padding": "20px"}
        )

        upload_content = widgets.VBox(
            [
                widgets.HTML(
                    "<p style='color:#666; margin:0;'>Upload a CSV to run Correlations, "
                    "Random Forest, Bayesian Optimization and Experimental on data that "
                    "never came from a NOMAD batch load. One row per sample, one column per "
                    "parameter/result (this tab's own 'Download CSV' export works as-is: its "
                    "'result: ' and 'process: ' header prefixes set each column's role). "
                    "It replaces the loaded dataset for every \U0001f517 tab until you load "
                    "NOMAD batches again. A missing sample_id column is generated (row_1, "
                    "row_2, ...); text columns (e.g. a material name) become ANOVA grouping "
                    "options; a column named 'datetime' enables Process Drift.</p>"
                ),
                widgets.HBox([self.analysis_data_upload, self.analysis_data_upload_output]),
                self.analysis_data_upload_roles_box,
            ],
            layout={"padding": "10px"},
        )
        # Closed by default: most sessions use the NOMAD batch load instead.
        upload_box = widgets.Accordion(
            children=[upload_content],
            titles=("\U0001f4e4 Use your own data (optional)",),
            selected_index=None,
            layout={"margin": "0 0 12px 0"},
        )

        analysis_data_tab = widgets.VBox(
            [
                upload_box,
                widgets.HTML(
                    "<p style='color:#666;'>This is the full dataset loaded on the Parameter "
                    "Summary/Plotting tabs (independent of what's currently selected there). "
                    "<b>This tab, Correlations, Random Forest, Bayesian Optimization, and "
                    "Experimental (marked \U0001f517 in their tab titles) all read the exact "
                    "same filtered dataset built here</b> - a column you uncheck or a layer/aggregation "
                    "choice you make below, plus the filters from the Filters tab, "
                    "affects all five at once. Row filters and excluded samples are set on the "
                    "Filters tab and apply here too (and to Plotting). <b>Targets are always measurement results; supporting "
                    "variables are always process metadata.</b> Uncheck any column you want "
                    "excluded from all five, then click Recalculate.</p>"
                ),
                widgets.HTML(
                    "<h4 style='color:#666;'>Layer selection</h4>"
                    "<p style='color:#666;'>A process step logged once per fabrication layer "
                    "(e.g. Spin Coating: ETL, Active Layer, HTL, ...) contributes one row per "
                    "sample per layer - pick which layer's row to use below so each sample's "
                    "result isn't duplicated against unrelated layers' parameters. No dropdown "
                    "means that source already has one row per sample. Also choose how repeated "
                    "measurements of the same result (e.g. several JV pixels) are combined: Mean/"
                    "Median/Max reduce them to one value per sample, or pick 'All Points' to keep "
                    "every measurement as its own row - more data, but rows from the same sample "
                    "then share identical process values, so treat any resulting sample count as "
                    "measurements, not independent samples. Click Recalculate to apply either.</p>"
                ),
                self.layer_selector_box,
                self.results_aggregation_selector,
                widgets.HTML(
                    "<p style='color:#666;'>Not every sample records every parameter, and "
                    "Random Forest, Bayesian Optimization and the Experimental tools leave out "
                    "every row with a missing value. <b>Missing values</b> can fill them with 0 "
                    "instead: for process parameters (e.g. an additive a sample did not get) "
                    "or for all columns. A missing result is usually not a measured 0, so "
                    "filling results can bias the analysis. Applies at once; row filters still "
                    "see the original values.</p>"
                ),
                self.missing_values_selector,
                widgets.Accordion(
                    children=[
                        widgets.VBox(
                            [
                                widgets.HTML("<h4 style='color: #666;'>Results (targets)</h4>"),
                                self.results_schemas_html,
                                self.results_tree_box,
                                widgets.HTML(
                                    "<h4 style='color: #666;'>Process Metadata (supporting)</h4>"
                                ),
                                self.metadata_checklist_box,
                                widgets.HTML(
                                    "<h4 style='color: #666;'>Categorical parameters</h4>"
                                    "<p style='color:#888; font-size:0.9em;'>Text-valued "
                                    "process parameters (material, solvent, batch, ...). "
                                    "Ticked ones are used by Random Forest and Bayesian "
                                    "Optimization; BO only suggests levels already in the "
                                    "data.</p>"
                                ),
                                self.categorical_checklist_box,
                            ]
                        )
                    ],
                    titles=("Variable Selection",),
                    selected_index=0,
                ),
                self.variation_warning_output,
                self.recalculate_button,
                self.analysis_data_status_output,
                self.analysis_data_preview_accordion,
            ],
            layout={"padding": "20px"},
        )

        self.filter_summary_html = widgets.HTML("")
        filters_tab = widgets.VBox(
            [
                widgets.HTML(
                    "<p style='color:#666;'>One set of filters for <b>every tab after this one</b>: "
                    "Plotting, Analysis Data, Correlations, Random Forest, Bayesian Optimization "
                    "and Experimental all use the rows and samples that pass here. Set them once, "
                    "everything follows once you click <b>Confirm filters</b>.</p>"
                    "<p style='color:#888; font-size:0.9em;'>A row filter compares a column in "
                    "its own units (Fill Factor is 0-1, not 0-100). In Plotting it applies to the "
                    "plotted rows (e.g. each pixel under 'All Points'), in the analysis tabs to "
                    "the per-sample rows built on the Analysis Data tab. A filter on a column "
                    "that a given plot does not contain is skipped and listed with that plot.</p>"
                ),
                self.filter_summary_html,
                widgets.HBox(
                    [self.confirm_filters_button, self.filters_pending_html],
                    layout=widgets.Layout(align_items="center"),
                ),
                widgets.HTML(
                    "<h4 style='color:#666; margin-top:16px;'>Filter rows</h4>"
                    "<p style='color:#666;'>Keep only the rows that pass, by thresholding any checked "
                    "column - e.g. pick 'Fill Factor (JV)', '>=', 0.3 to drop shorted/failed "
                    "cells. Values are compared in the column's own units (Fill Factor is "
                    "0-1, not 0-100).</p>"
                ),
                widgets.HBox(
                    [
                        self.filter_column_selector,
                        self.filter_operator_selector,
                        self.filter_value_input,
                        self.add_filter_button,
                    ]
                ),
                self.active_filters_box,
                widgets.HTML(
                    "<h4 style='color:#666; margin-top:16px;'>Exclude specific samples</h4>"
                    "<p style='color:#666;'>Remove a sample from Correlations/Random Forest/"
                    "Bayesian Optimization/Experimental entirely - by identity, regardless of "
                    "its values (e.g. it's known contaminated, mislabeled, or broke during "
                    "handling). All samples are included by default. Filters and exclusions "
                    "only take effect once you click <b>Confirm filters</b>.</p>"
                ),
                self.sample_exclusion_accordion,
            ],
            layout={"padding": "20px"},
        )

        correlations_tab = widgets.VBox(
            [
                widgets.HTML(
                    "<p style='color:#666;'>Cross-correlation between the checked Results "
                    "(x-axis) and checked Process Metadata (y-axis) columns from the "
                    "Analysis Data tab. Parameters with too few distinct values (e.g. "
                    "flags/constants) are excluded via the threshold below.</p>"
                    "<p style='color:#444;'><b>Why it helps:</b> a quick way to spot which "
                    "process settings tend to move together with your results - a strong "
                    "correlation is a hint (not proof) of a relationship worth testing "
                    "deliberately.</p>"
                    "<p style='color:#888; font-size:0.9em;'>Learn more: "
                    '<a href="https://en.wikipedia.org/wiki/Correlation" target="_blank">'
                    "Correlation (Wikipedia)</a></p>"
                ),
                widgets.HBox(
                    [
                        self.correlation_min_unique,
                        self.correlation_plot_type,
                        self.correlation_per_sample,
                        self.find_correlations_button,
                        self.correlation_download_button,
                    ]
                ),
                self.correlation_status_output,
                self.correlation_widget,
                self.correlation_scatter_output,
                self.correlation_download_output,
            ],
            layout={"padding": "20px"},
        )

        doe_user = utils.get_current_user()
        doe_uploads_path = utils.get_uploads_path()
        doe_voila_url = utils.build_doe_voila_url(doe_user, doe_uploads_path)
        doe_full_url = utils.build_doe_full_url(doe_voila_url)

        random_forest_tab = widgets.VBox(
            [
                widgets.HTML(
                    "<p style='color:#666;'>Fits a Random Forest to predict the chosen "
                    "target (a Results column) from the checked Process Metadata columns "
                    "and ticked categorical parameters in the Analysis Data tab, and "
                    "reports which parameters matter most.</p>"
                    "<p style='color:#666;'><b>How it is checked:</b> the model is "
                    "trained on part of the samples and tested on the rest, five times "
                    "over with different splits, repeated three times (cross-"
                    "validation). All pixels of one sample stay on the same side, so "
                    "the model can't predict a pixel from its neighbours. R² is measured "
                    "only on the held-out samples: 1 is perfect, 0 is no better than "
                    "guessing the average, below 0 is worse. <b>Importance</b> is how "
                    "much that held-out R² drops when one parameter's values are "
                    "shuffled (permutation importance). Around 0 means the parameter "
                    "does not help the prediction. Two strongly correlated parameters "
                    "share their importance, so both can look small; such pairs are "
                    "listed. <b>Partial dependence</b> (plots below the bars) shows how "
                    "the prediction changes as one of the top parameters is varied with "
                    "the others left as measured.</p>"
                    "<p style='color:#444;'><b>Why it helps:</b> tells you which process "
                    "parameters matter most for your outcome - useful for deciding what to "
                    "control tightly during fabrication and what to deprioritize.</p>"
                    "<p style='color:#888; font-size:0.9em;'>Learn more: "
                    '<a href="https://en.wikipedia.org/wiki/Random_forest" target="_blank">'
                    "Random forest (Wikipedia)</a></p>"
                ),
                widgets.HTML(
                    f'<p><a href="{doe_voila_url}" target="_blank" title="{doe_full_url}" '
                    'style="color:#1a6fd4; font-weight:600; text-decoration:underline;">'
                    "Open Design of Experiments tool &#8599;</a> to plan the next batch of "
                    "samples based on these results.</p>"
                ),
                widgets.HBox(
                    [self.rf_target_selector, self.run_rf_button, self.rf_download_button]
                ),
                self.rf_output,
                self.rf_widget,
                self.rf_pdp_output,
                self.rf_download_output,
            ],
            layout={"padding": "20px"},
        )

        bo_explanation = widgets.Accordion(
            children=[
                widgets.HTML(
                    "<div style='color:#444; line-height:1.5;'>"
                    "<p><b>1. Fit a surrogate model.</b> A Gaussian Process (GP) is fit to "
                    "your measured samples: the checked Process Metadata columns as inputs, "
                    "the target as output. For any parameter combination, the GP returns a "
                    "predicted target value (mean) and how unsure it is (std). Uncertainty "
                    "is small near measured samples and grows away from them. Each "
                    "parameter gets its own <i>length scale</i>: how far you must move it "
                    "before the target changes. A length scale at the upper limit means "
                    "the data shows no detectable effect of that parameter. The model also "
                    "learns a <i>noise</i> level from the scatter between similar samples "
                    "(e.g. replicates), so it doesn't chase a single lucky result.</p>"
                    "<p><b>2. Score candidates.</b> 8192 parameter combinations are spread "
                    "evenly (Sobol sequence) inside the search space (default: the range you have already "
                    "measured; set it under 'Search space'). Integer parameters only take "
                    "whole numbers; fixed ones keep their value. Each candidate gets an "
                    "<i>Expected Improvement</i> (EI) score: how much it is expected to "
                    "beat the current best, averaged over the GP's uncertainty. The current "
                    "best is the best <i>predicted</i> value among your measured samples, "
                    "not the best raw measurement, since with noisy data the top measurement "
                    "is partly luck. EI is high where the prediction is good (exploitation) "
                    "or where the model knows little (exploration).</p>"
                    "<p><b>3. Pick a batch.</b> Textbook BO picks only the single best-EI "
                    "point, measures it, refits and repeats, so one run gives one "
                    "suggestion. Since a lab usually runs several samples at once, this "
                    "tool uses the <i>Kriging Believer</i> batch method: after picking a "
                    "point it pretends that point was measured, without noise, exactly as "
                    "predicted, updates the GP with that fake result, and picks again. "
                    "The fake result removes the uncertainty around the first pick, so "
                    "the next pick goes somewhere else instead of right next to it. "
                    "This repeats until the requested number of suggestions is reached. "
                    "With Suggestions = 1 you get exactly one classic BO step.</p>"
                    "<p><b>Reading the table:</b> suggestions are listed in the order they "
                    "were picked (#1 is the classic single-step BO choice). "
                    "<i>predicted</i> and its <i>range</i> (&plusmn;1 SD) come from the GP "
                    "fit on real data only; the range is the uncertainty of the predicted "
                    "average at that point, and a single new measurement will additionally "
                    "scatter by about the reported noise.<i>Expected improvement</i> is the score at the "
                    "moment the point was picked, i.e. given the earlier picks, so it "
                    "usually drops down the list. After measuring, add the new data and "
                    "run again.</p>"
                    "<p><b>Model check:</b> each sample is left out in turn and predicted "
                    "from all the others (all its pixels together). The plot compares "
                    "these predictions with what was measured, and <i>leave-one-out "
                    "R²</i> summarises it: near 1 the model predicts well, near or below "
                    "0 it predicts nothing and the suggestions are little better than "
                    "random. <b>Log scale target</b> models log10 of the target, for "
                    "targets spanning several decades.</p>"
                    "<p><b>Options:</b> <i>Correct for batch offsets</i> fits a constant "
                    "shift per batch (day, precursor lot), so a good or bad batch does not "
                    "look like a parameter effect; suggestions are then for the process "
                    "alone. Ticked <i>categorical parameters</i> (material, solvent) are "
                    "used as inputs, and suggestions only use levels already in the data. "
                    "<i>Constraints</i> keep another result within a limit: each gets its "
                    "own model, and candidates are scored by expected improvement times "
                    "the probability of meeting every limit. A <i>second objective</i> "
                    "turns the batch into a spread along the trade-off between the two "
                    "results: each suggestion weighs them differently.</p>"
                    "</div>"
                )
            ],
            selected_index=None,
        )
        bo_explanation.set_title(0, "How are the suggestions calculated?")

        bayesian_optimization_tab = widgets.VBox(
            [
                widgets.HTML(
                    "<p style='color:#666;'>Fits a Gaussian Process surrogate model on "
                    "the checked Process Metadata columns in the Analysis Data tab and "
                    "suggests parameter combinations most likely to improve the chosen "
                    "target (a Results column) next.</p>"
                    "<p style='color:#666;'><b>This is a stateless, single-shot "
                    "suggester, not a closed-loop optimizer</b> - it does not remember "
                    "past suggestions or track which experiments came from which round. "
                    "Re-run it after each new batch of real measurements comes in. If "
                    "you need to track optimization rounds over time, that would need "
                    "e.g. a 'round' sample tag added to the data - not implemented "
                    "here.</p>"
                    "<p style='color:#444;'><b>Why it helps:</b> suggests which parameter "
                    "combination to try next to improve your target, usually reaching a "
                    "good result in far fewer experiments than a full grid search.</p>"
                    "<p style='color:#888; font-size:0.9em;'>Learn more: "
                    '<a href="https://en.wikipedia.org/wiki/Bayesian_optimization" target="_blank">'
                    "Bayesian optimization (Wikipedia)</a></p>"
                ),
                bo_explanation,
                widgets.HBox(
                    [
                        self.bo_target_selector,
                        self.bo_direction_selector,
                        self.bo_n_suggestions,
                        self.bo_log_target,
                        self.bo_batch_offset,
                        self.suggest_experiments_button,
                        self.bo_download_button,
                    ]
                ),
                self.bo_search_space_accordion,
                self.bo_constraints_accordion,
                self.bo_pareto_accordion,
                self.bo_output,
                self.bo_widget,
                self.bo_loo_widget,
                self.bo_download_output,
            ],
            layout={"padding": "20px"},
        )

        experimental_intro = widgets.HTML(
            "<p style='color:#666;'><b>Experimental</b> - first-look tools being "
            "evaluated for usefulness on this data. Not yet promoted to top-level "
            "tabs; behavior/UI here may change or disappear. All read from the "
            "shared Analysis Data tab.</p>"
        )

        experimental_pca_tab = widgets.VBox(
            [
                widgets.HTML(
                    "<p style='color:#666;'>PCA over the checked Process Metadata "
                    "columns - shows which process parameters vary/cluster "
                    "together.</p>"
                    "<p style='color:#444;'><b>Why it helps:</b> spots redundant knobs "
                    "(e.g. two temperatures that always move together) and can reveal "
                    "batches with a similar overall process 'fingerprint' at a glance.</p>"
                    "<p style='color:#888; font-size:0.9em;'>Learn more: "
                    '<a href="https://en.wikipedia.org/wiki/Principal_component_analysis" '
                    'target="_blank">Principal component analysis (Wikipedia)</a></p>'
                ),
                widgets.HBox(
                    [self.experimental_pca_color_selector, self.experimental_pca_run_button]
                ),
                self.experimental_pca_output,
                self.experimental_pca_widget,
            ],
            layout={"padding": "20px"},
        )

        experimental_pareto_tab = widgets.VBox(
            [
                widgets.HTML(
                    "<p style='color:#666;'>Finds the Pareto-optimal trade-off "
                    "between two checked Results columns - points where you can't "
                    "improve one without making the other worse.</p>"
                    "<p style='color:#444;'><b>Why it helps:</b> highlights the best "
                    "trade-off samples between two competing goals (e.g. efficiency vs. "
                    "stability) - the front tells you what's actually achievable "
                    "together, not just what's best for each goal individually.</p>"
                    "<p style='color:#888; font-size:0.9em;'>Learn more: "
                    '<a href="https://en.wikipedia.org/wiki/Pareto_front" target="_blank">'
                    "Pareto front (Wikipedia)</a></p>"
                ),
                widgets.HBox(
                    [
                        self.experimental_pareto_target_a_selector,
                        self.experimental_pareto_direction_a_selector,
                    ]
                ),
                widgets.HBox(
                    [
                        self.experimental_pareto_target_b_selector,
                        self.experimental_pareto_direction_b_selector,
                    ]
                ),
                self.experimental_pareto_run_button,
                self.experimental_pareto_output,
                self.experimental_pareto_widget,
            ],
            layout={"padding": "20px"},
        )

        experimental_outlier_tab = widgets.VBox(
            [
                widgets.HTML(
                    "<p style='color:#666;'>Isolation Forest over the checked "
                    "Process Metadata + Results columns combined - flags samples "
                    "whose overall parameter/result combination looks unusual, "
                    "not just single-column extremes.</p>"
                    "<p style='color:#444;'><b>Why it helps:</b> a fast way to catch "
                    "mismeasured, mislabeled, or genuinely anomalous samples before they "
                    "skew a correlation, Random Forest, or other analysis downstream.</p>"
                    "<p style='color:#888; font-size:0.9em;'>Learn more: "
                    '<a href="https://en.wikipedia.org/wiki/Isolation_forest" target="_blank">'
                    "Isolation forest (Wikipedia)</a></p>"
                ),
                widgets.HBox(
                    [
                        self.experimental_outlier_contamination_selector,
                        self.experimental_outlier_run_button,
                    ]
                ),
                self.experimental_outlier_output,
                self.experimental_outlier_widget,
            ],
            layout={"padding": "20px"},
        )

        experimental_drift_tab = widgets.VBox(
            [
                widgets.HTML(
                    "<p style='color:#666;'>Checks whether a checked Process "
                    "Metadata parameter trends up or down over time (parsed from "
                    "the raw datetime field).</p>"
                    "<p style='color:#444;'><b>Why it helps:</b> catches tool drift, "
                    "calibration issues, or slow environmental changes before they show "
                    "up as an unexplained dip in yield.</p>"
                    "<p style='color:#888; font-size:0.9em;'>Learn more: "
                    '<a href="https://en.wikipedia.org/wiki/Trend_estimation" target="_blank">'
                    "Trend estimation (Wikipedia)</a></p>"
                ),
                widgets.HBox(
                    [self.experimental_drift_param_selector, self.experimental_drift_run_button]
                ),
                self.experimental_drift_output,
                self.experimental_drift_widget,
            ],
            layout={"padding": "20px"},
        )

        experimental_anova_tab = widgets.VBox(
            [
                widgets.HTML(
                    "<p style='color:#666;'>One-way ANOVA: does a checked Results "
                    "column differ significantly across groups of a categorical "
                    "process metadata column (e.g. layer material)?</p>"
                    "<p style='color:#444;'><b>Why it helps:</b> tells you whether a "
                    "categorical choice (e.g. which material or which tool) makes a "
                    "statistically real difference in your results, or whether the "
                    "difference you're seeing is just noise.</p>"
                    "<p style='color:#888; font-size:0.9em;'>Learn more: "
                    '<a href="https://en.wikipedia.org/wiki/Analysis_of_variance" '
                    'target="_blank">Analysis of variance (Wikipedia)</a></p>'
                ),
                widgets.HBox(
                    [self.experimental_anova_group_selector, self.experimental_anova_value_selector]
                ),
                self.experimental_anova_run_button,
                self.experimental_anova_output,
                self.experimental_anova_widget,
            ],
            layout={"padding": "20px"},
        )

        experimental_sub_tabs = widgets.Tab(
            children=[
                experimental_pca_tab,
                experimental_pareto_tab,
                experimental_outlier_tab,
                experimental_drift_tab,
                experimental_anova_tab,
            ]
        )
        experimental_sub_tabs.set_title(0, "PCA")
        experimental_sub_tabs.set_title(1, "Pareto Front")
        experimental_sub_tabs.set_title(2, "Outlier Detection")
        experimental_sub_tabs.set_title(3, "Process Drift")
        experimental_sub_tabs.set_title(4, "ANOVA")

        experimental_tab = widgets.VBox(
            [experimental_intro, experimental_sub_tabs], layout={"padding": "20px"}
        )

        self.main_tabs = widgets.Tab(
            children=[
                parameter_summary_tab,
                filters_tab,
                plotting_tab,
                analysis_data_tab,
                correlations_tab,
                random_forest_tab,
                bayesian_optimization_tab,
                experimental_tab,
            ]
        )
        # Tabs 2-6 all read the exact same filtered dataset (built on the
        # Analysis Data tab) - the shared prefix marks them as one linked
        # group, distinct from Parameter Summary/Plotting which don't.
        self.main_tabs.set_title(0, "Parameter Summary")
        self.main_tabs.set_title(1, "Filters")
        self.main_tabs.set_title(2, "Plotting")
        self.main_tabs.set_title(3, "\U0001f517 Analysis Data")
        self.main_tabs.set_title(4, "\U0001f517 Correlations")
        self.main_tabs.set_title(5, "\U0001f517 Random Forest")
        self.main_tabs.set_title(6, "\U0001f517 Bayesian Optimization")
        self.main_tabs.set_title(7, "\U0001f517 Experimental")

        return widgets.VBox(
            [
                title,
                manual_panel(__file__),
                self.step1_accordion,
                widgets.HTML("<h3 style='color: #A23B72;'>Status</h3>"),
                self.status_output,
                self.main_tabs,
            ]
        )
