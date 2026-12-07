"""
app.py - Phoenix Batch Summary
Thin assembly: the page styles, the manual, the demo button and the summary page with the
batch panel in its header. The app's own modules by plain name, shared ones as
hysprint_utils.<module>.
"""

from __future__ import annotations

import logging
from pathlib import Path

import gui_components
import ipywidgets as widgets
import requests
from data_manager import PhoenixDataManager

from hysprint_utils.manual import manual_panel

logger = logging.getLogger(__name__)

DEMO_FILE = Path(__file__).parent / "demo" / "demo_data.json"
# The Phoenix project works in this NOMAD group: the batch list starts with its batches.
DEFAULT_GROUP = "SE-APET Ulteon"


class PhoenixApp:
    """Build it with the API address and token, then display(app.widget)."""

    def __init__(self, url: str, token: str) -> None:
        self._url = url
        self._token = token
        js_out = widgets.Output()  # export scripts; stays in the page so Voila runs them
        demo_button = widgets.Button(
            description="Load demo data", button_style="warning", icon="database"
        )
        demo_button.on_click(self._on_demo)
        batch_panel = gui_components.BatchPanel(
            url, token, on_load=self._on_load, default_group=DEFAULT_GROUP
        )
        self._page = gui_components.SummaryPage(batch_panel.widget, js_out, self._on_project)
        self.widget = widgets.VBox(
            [
                gui_components.style_widget(),
                widgets.HBox([manual_panel(__file__), demo_button]),
                self._page.widget,
                js_out,
            ]
        )

    def _on_demo(self, _button) -> None:
        self._show(lambda manager: manager.load_offline(DEMO_FILE), "Loading the demo data …")

    def _on_load(self, batch_list) -> None:
        lab_id = batch_list.value
        if not lab_id:
            self._page.say("Choose a batch first.", error=True)
            return
        self._show(
            lambda manager: manager.load(lab_id),
            f"Loading {lab_id} from NOMAD …",
            f"No batch '{lab_id}' found in the NOMAD projects you can see.",
        )

    def _on_project(self, lab_id: str, upload_id: str) -> None:
        self._show(
            lambda manager: manager.load(lab_id, upload_id),
            f"Loading {lab_id} from NOMAD …",
            f"Batch '{lab_id}' is not in that project.",
            keep_filter=True,
        )

    def _show(
        self, load, waiting_text: str, not_found: str = "No data found.", keep_filter=False
    ) -> None:
        """Every load starts from a new data manager and clears what the last one showed."""
        self._page.clear()
        self._page.say(waiting_text)
        manager = PhoenixDataManager(self._url, self._token, group_name=DEFAULT_GROUP)
        try:
            found = load(manager)
        except requests.RequestException as error:
            logger.warning("Loading failed: %s", error)
            status = getattr(getattr(error, "response", None), "status_code", None)
            reason = f"HTTP {status}" if status else type(error).__name__
            self._page.say(f"Could not load the data from NOMAD ({reason}).", error=True)
            return
        except Exception:
            # The last line of defence in a widget callback: without it the user sees nothing.
            logger.exception("Loading failed")
            self._page.say("Loading failed with an unexpected error; details are in the log.", True)
            return
        if not found:
            self._page.say(not_found, error=True)
            return
        self._page.show(manager, keep_filter=keep_filter)


def initialize_ui(url: str, token: str) -> widgets.Widget:
    return PhoenixApp(url, token).widget
