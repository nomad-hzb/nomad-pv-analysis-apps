import html
import logging

import ipywidgets as widgets
import requests
from natsort import natsorted

from hysprint_utils.api_calls import (
    get_all_batches_wth_data,
    get_batch_ids,
    get_batch_ids_for_group,
    get_user_groups,
)
from hysprint_utils.plotting_utils import WidgetFactory

logger = logging.getLogger(__name__)

# The batch list and the filter button share one width, so the button label is never cut off.
PANEL_WIDTH = "400px"

ALL_GROUPS = "All batches"


def _top_level_batches(batch_ids):
    """Natural-sorted batch ids without the sub-batches whose parent is listed too
    (HZB_A_1 is hidden when HZB_A exists)."""
    batch_ids = list(batch_ids)
    all_batch_ids = set(batch_ids)
    return natsorted(b for b in batch_ids if "_".join(b.split("_")[:-1]) not in all_batch_ids)


def create_batch_selection(
    url,
    token,
    load_data_function,
    filter_label=None,
    filter_entry_type=None,
    filter_function=None,
    multiple=True,
    default_group=None,
):
    """Batch search field, batch list and Load Data button, as one VBox.

    children[0] is the search field and children[1] the batch list (apps rely on both).

    filter_label: the app's technique as users know it ("TRPL"). With it, a "Show TRPL only"
    button sits directly under the list, above Load Data, the same in every app. It narrows
    the list to the batches that have that measurement; clicked again it shows all batches.
    The search field always searches the list that is shown.
    filter_entry_type: the NOMAD entry type those batches must contain.
    filter_function: optional () -> batch ids, for an app that finds them another way.
    multiple: False gives a single-choice list (widgets.Select, whose value is one batch id or
    None) for an app that works on one batch at a time.
    default_group: name of a NOMAD group, for a project that works in one. With it, a
    "Filter by group" dropdown sits under the list, above the "Show ... only" button: "All
    batches" and the groups the user belongs to. It starts on this group, so the list starts
    with the batches in uploads shared with it; the search and the "Show ... only" button work
    within the group's list. A user who is not in the group gets all batches and a note.
    """
    # Get batch IDs. Without network or a valid token the app must still start, so its
    # demo mode stays reachable: the panel shows the error and an empty list instead.
    load_error = None
    try:
        batch_ids_list_tmp = list(get_batch_ids(url, token))
    except requests.RequestException as error:
        logger.warning("Could not load the batch list: %s", error)
        load_error = error
        batch_ids_list_tmp = []
    batch_ids_list = _top_level_batches(batch_ids_list_tmp)
    # base: every batch, or the chosen group's. found: what "Show ... only" found (None: off).
    # listeners: called after every change of the shown list (the filter row's status line).
    lists = {"all": batch_ids_list, "base": batch_ids_list, "found": None, "listeners": []}

    # Create widgets using WidgetFactory for consistency
    selector_kwargs = {} if multiple else {"value": None}  # Select would preselect the first
    batch_ids_selector = (widgets.SelectMultiple if multiple else widgets.Select)(
        options=batch_ids_list,
        description="Batches",
        layout=widgets.Layout(width=PANEL_WIDTH, height="300px"),
        **selector_kwargs,
    )

    search_field = widgets.Text(description="Search Batch")

    load_batch_button = WidgetFactory.create_button(description="Load Data", button_style="primary")

    def show_search_matches():
        term = search_field.value.strip().lower()
        batch_ids_selector.options = natsorted(d for d in _shown(lists) if term in d.lower())
        for listener in lists["listeners"]:
            listener()

    # Define search function
    def on_search_enter(change):
        show_search_matches()

    # Bind events
    search_field.observe(on_search_enter, names="value")
    load_batch_button.on_click(lambda b: load_data_function(batch_ids_selector))

    # Return the widget container. children[1] stays the batch list (apps rely on it).
    children = [search_field, batch_ids_selector]
    if filter_label:
        filter_row = _filter_row(
            filter_label,
            filter_function or (lambda: get_all_batches_wth_data(url, token, filter_entry_type)),
            lists,
            show_search_matches,
        )
    if default_group:
        children.append(
            _group_row(url, token, default_group, batch_ids_list, lists, show_search_matches)
        )
    if filter_label:
        children.append(filter_row)
    children.append(load_batch_button)
    if load_error is not None:
        children.append(
            widgets.HTML(
                "<p style='color:#b33'>Could not load the batch list from NOMAD "
                f"({html.escape(type(load_error).__name__)}). Check the connection or your "
                "token; demo data still works.</p>"
            )
        )
    return widgets.VBox(children)


def _shown(lists):
    """The batches the list offers: the base list, or what "Show ... only" found. With a
    group chosen, only the found batches that are in the group's list."""
    found = lists["found"]
    if found is None:
        return lists["base"]
    if lists["base"] is lists["all"]:
        return found
    in_group = set(lists["base"])
    return [b for b in found if b in in_group]


def _error_text(error):
    """Short reason for the panel: the HTTP status when NOMAD answered with one."""
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None)
    return f"HTTP {status}" if status is not None else type(error).__name__


def _group_row(url, token, default_group, all_batches, lists, show_search_matches):
    """The "Filter by group" dropdown and its one-line status, as wide as the batch list.

    Options: ALL_GROUPS (value None) and the user's NOMAD groups (value: the group id). It
    starts on default_group when the user is in it. Each group's batches are asked once and
    remembered; a failed lookup shows its reason, keeps the list as it was and is asked again
    the next time that group is chosen."""
    status = widgets.HTML()
    options = [(ALL_GROUPS, None)]
    start = None
    try:
        groups = get_user_groups(url, token)
    except Exception as error:  # noqa: BLE001 - shown in the panel; all batches stay
        logger.warning("Could not read the NOMAD groups: %r", error)
        status.value = (
            "<span style='color:#b33'>Could not read your NOMAD groups "
            f"({html.escape(_error_text(error))}); showing all batches.</span>"
        )
    else:
        options += [(g["group_name"], g["group_id"]) for g in groups]
        start = next((g["group_id"] for g in groups if g["group_name"] == default_group), None)
        if start is None:
            status.value = html.escape(
                f"You are not in the NOMAD group {default_group}; showing all batches."
            )
    dropdown = widgets.Dropdown(
        options=options,
        value=None,
        description="Filter by group:",
        style={"description_width": "initial"},
        layout=widgets.Layout(width=PANEL_WIDTH),
    )
    remembered = {}

    def show_group(group_id):
        if group_id is None:
            lists["base"] = all_batches
            status.value = ""
            show_search_matches()
            return
        if group_id not in remembered:
            try:
                found = get_batch_ids_for_group(url, token, group_id)
            except Exception as error:  # noqa: BLE001 - shown in the panel; list unchanged
                logger.warning("Could not read the batches of group %s: %r", group_id, error)
                status.value = (
                    "<span style='color:#b33'>Could not ask NOMAD for this group's batches "
                    f"({html.escape(_error_text(error))}).</span>"
                )
                return
            remembered[group_id] = _top_level_batches(found)
        lists["base"] = remembered[group_id]
        status.value = html.escape(
            f"{len(lists['base'])} batches in uploads shared with {dropdown.label}."
        )
        show_search_matches()

    dropdown.observe(lambda change: show_group(change["new"]), names="value")
    if start is not None:
        dropdown.value = start  # fires show_group
    return widgets.VBox([dropdown, status])


def _filter_row(label, find_batches, lists, show_search_matches):
    """The "Show <label> only" toggle and its one-line status, as wide as the batch list.

    It narrows the base list (all batches, or a group's). The batches found are remembered,
    so showing them again (after "Show all batches") is immediate; a failed lookup is not
    remembered and is asked again on the next click."""
    only_text = f"Show {label} only"
    button = WidgetFactory.create_button(
        description=only_text,
        button_style="info",
        tooltip=f"Ask NOMAD which batches have {label} data (can take a minute)",
    )
    button.layout = widgets.Layout(width=PANEL_WIDTH)
    status = widgets.HTML()
    remembered = {}

    def update_status():
        if lists["found"] is not None:
            status.value = html.escape(
                f"{len(_shown(lists))} of {len(lists['base'])} batches have {label} data."
            )

    lists["listeners"].append(update_status)

    def show_found(found):
        lists["found"] = list(found)
        button.description = "Show all batches"
        show_search_matches()

    def on_click(_b):
        if lists["found"] is not None:
            lists["found"] = None
            button.description = only_text
            status.value = ""
            show_search_matches()
            return
        if "found" in remembered:
            show_found(remembered["found"])
            return
        button.disabled = True
        button.description = f"Searching NOMAD for {label} batches..."
        status.value = ""
        try:
            found = _top_level_batches(find_batches())
        except Exception as error:  # noqa: BLE001 - shown in the panel; the full list stays
            logger.warning("Could not filter the batches for %s: %r", label, error)
            status.value = (
                "<span style='color:#b33'>Could not ask NOMAD which batches have "
                f"{html.escape(label)} data ({html.escape(_error_text(error))}).</span>"
            )
            button.description = only_text
        else:
            remembered["found"] = found
            show_found(found)
        finally:
            button.disabled = False

    button.on_click(on_click)
    return widgets.VBox([button, status])
