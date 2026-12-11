# data_manager.py
# NOMAD queries and path resolution for the ISA Previewer. No widget imports.
#
# Two identifiers are in play and are easy to confuse:
#   * the API upload id, 22 characters, what every NOMAD query wants
#   * the upload folder name, what the filesystem under the mount actually contains:
#     "<slug>-<upload_id>" under /home/jovyan/uploads up to NOMAD 1.x, the bare
#     "<upload_id>" under /home/jovyan/projects from NOMAD 2 on
# resolve_h5_path is the only place that converts between them.

import contextlib
import io
import logging
import os
from urllib.parse import parse_qs, urlencode

import config
import h5py
from insitu_analyser.utils.nomad_api_calls import (
    get_sample_description,
    get_samples_in_upload,
    get_specific_data_of_sample,
    get_uploads_with_entry_type,
)

from hysprint_utils.north import (  # noqa: F401 (gui_components uses get_current_user)
    MOUNT_DIR_NAMES,
    get_current_user,
    get_mount_dir_name,
    voila_tool_path,
)

logger = logging.getLogger(__name__)


@contextlib.contextmanager
def quiet_stdout():
    """Keep progress chatter printed by a dependency out of the app.

    insitu_analyser reports progress on stdout ("[get_entryid] Entry id for sample_id ..."),
    and IPython's %store magic announces every write ("Stored 'h5_path' (str)"). Neither has
    a switch to turn it off. Under Voila this text lands at the top of the page, above the
    app, where a user reads it as an error.

    Captured and logged at DEBUG rather than discarded, so it is still reachable when
    something goes wrong. bootstrap.py does the same for import-time banners; it wraps
    __import__ and so deliberately does not cover runtime output like this.

    Only wrap calls into a dependency. A print() meant for an ipywidgets Output must not be
    routed through here.
    """
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        yield
    text = buffer.getvalue().strip()
    if text:
        logger.debug("Suppressed dependency output: %s", text)


# ---------------------------------------------------------------------------
# Where this app is running
# ---------------------------------------------------------------------------
def get_uploads_root() -> str:
    """The directory holding every upload folder mounted for this user.

    Found by walking up from the cwd to the mount itself rather than by counting levels: how
    deep an app folder sits inside its upload depends on how that upload is laid out (this
    repo's upload keeps the whole repo, so the app is three levels down, not two), and a root
    that is one level off makes every h5 path unresolvable.
    """
    path = os.getcwd()
    while True:
        parent = os.path.dirname(path)
        if os.path.basename(path) in MOUNT_DIR_NAMES:
            return path
        if parent == path:
            logger.warning(
                "No %s directory above %s; falling back to three levels up",
                " or ".join(repr(name) for name in MOUNT_DIR_NAMES),
                os.getcwd(),
            )
            return os.path.dirname(os.path.dirname(os.path.dirname(os.getcwd())))
        path = parent


def get_own_upload_folder() -> str:
    """The folder name of the upload this app is installed in ("<slug>-<upload_id>", or the
    bare upload id from NOMAD 2 on)."""
    return os.path.relpath(os.getcwd(), get_uploads_root()).replace(os.sep, "/").split("/")[0]


def get_container() -> str:
    """The path from this app's upload folder down to the folder holding all app folders.

    One or more levels ("apps" when the upload is only the apps folder, "<repo>/apps" when it
    mirrors this whole repo), so it is a relative path, not a single folder name.
    """
    inside_upload = os.path.relpath(os.path.dirname(os.getcwd()), get_uploads_root())
    return "/".join(inside_upload.replace(os.sep, "/").split("/")[1:])


def get_own_app_folder() -> str:
    """This app's own folder name under the container ("ISA_Previewer")."""
    return os.path.basename(os.getcwd())


def find_upload_folder(upload_id: str) -> str | None:
    """Map an API upload id to the mounted folder name that ends with it.

    Returns None when that upload is not mounted for this user, which is normal: an h5 can
    be referenced from an upload the current user cannot see on disk. Callers skip those
    rather than building a path that cannot be opened.
    """
    root = get_uploads_root()
    try:
        candidates = sorted(os.listdir(root))
    except OSError:
        logger.warning("Uploads root %s is not readable", root)
        return None
    for folder in candidates:
        if upload_id in folder:
            return folder
    logger.warning("No mounted upload folder for upload_id %s under %s", upload_id, root)
    return None


def upload_id_from_path(h5_path: str) -> str | None:
    """The API upload id of the upload an already resolved h5 path points into.

    The inverse of find_upload_folder, needed when a file arrives from the IPython store
    rather than from the selectors: the selection has to be rebuilt around it. Upload
    folders are named "<slug>-<upload_id>" (or the bare id from NOMAD 2 on) and the id is
    fixed width, so it is the tail of the folder name; splitting on the last dash would cut
    a dashed id such as "ZN4iAst-SV2GBiI3-nKnCw" in half. A folder of exactly id length is
    only taken for the bare id when it sits right under the mount.
    """
    folder_path = os.path.dirname(os.path.abspath(h5_path))
    folder = os.path.basename(folder_path)
    bare_id_folder = (
        len(folder) == config.UPLOAD_ID_LENGTH
        and os.path.basename(os.path.dirname(folder_path)) in MOUNT_DIR_NAMES
    )
    if len(folder) <= config.UPLOAD_ID_LENGTH and not bare_id_folder:
        logger.warning("Path %s is not inside an upload folder", h5_path)
        return None
    return folder[-config.UPLOAD_ID_LENGTH :]


# ---------------------------------------------------------------------------
# Links to the sibling notebooks
# ---------------------------------------------------------------------------
def build_notebook_url(link: config.AppLink, user: str) -> str:
    """Absolute Voila path that opens one linked notebook.

    Built from where this app is running plus the target's folder, so nothing Oasis specific
    is hardcoded. insitu_analyser's own PERFECTPREVIEWER.link_* methods keep doing the
    opposite (a hardcoded path per Oasis) on purpose, so the per upload notebooks already
    deployed on CE-AME are unaffected by anything here.
    """
    base = voila_tool_path(user)
    mount = get_mount_dir_name()
    if link.upload_id:
        # A target in a different upload is addressed by that upload alone: it does not
        # necessarily mirror this repo's apps/<AppFolder> layout, so an empty folder
        # there really does mean "at the top of that upload".
        path = f"{mount}/{link.upload_id}"
        folder = link.folder
    else:
        # get_container() stops at the folder holding all app folders, so the app folder
        # itself still has to be appended. An empty link.folder means "a sibling in this
        # app's own folder", not "directly under the container" - treating it as the
        # latter produced .../apps/timely_teller.ipynb, with ISA_Previewer missing.
        path = f"{mount}/{get_own_upload_folder()}/{get_container()}"
        folder = link.folder or get_own_app_folder()
    return f"{base}/{path}/{f'{folder}/' if folder else ''}{link.notebook}"


def with_handover(url: str, h5_path: str, screenwidth: int | None = None) -> str:
    """The link with the file (and screen width) in its query string.

    The IPython store is one database per user, shared by every open tab: with two previewer
    tabs the last file stored won, whichever tab a link was clicked in. A query parameter
    belongs to that one link, so the notebook it opens gets the file of the tab it came from."""
    params = {HANDOVER_H5_PARAM: os.path.abspath(h5_path)}
    if screenwidth:
        params[HANDOVER_WIDTH_PARAM] = str(screenwidth)
    return f"{url}?{urlencode(params)}"


def available_links(
    h5_path: str, user: str, exclude: str | None = None, screenwidth: int | None = None
) -> list[tuple[str, str]]:
    """The (label, url) links worth offering for one h5, in config.LINK_ORDER.

    A variant offers every link but its own (exclude, from Variant.link_key), since a link
    that reopens the notebook it is shown in is only a way to lose the current selection. A
    link whose requires_h5_dataset is missing from this file is dropped as well, since the
    notebook behind it would open on nothing.
    """
    links = []
    for key in config.LINK_ORDER:
        if key == exclude:
            continue
        link = config.APP_LINKS[key]
        if link.requires_h5_dataset and not h5_has_dataset(h5_path, link.requires_h5_dataset):
            logger.debug("Link %s hidden: %s has no %s", key, h5_path, link.requires_h5_dataset)
            continue
        links.append(
            (link.label, with_handover(build_notebook_url(link, user), h5_path, screenwidth))
        )
    return links


# ---------------------------------------------------------------------------
# Selection: upload -> sample -> measurement
# ---------------------------------------------------------------------------
def list_uploads_with_measurements(url: str, token: str) -> list[tuple[str, str]]:
    """Every visible upload that holds at least one ISA measurement entry.

    Returned as (label, upload_id) pairs sorted by label, ready to become Select options.

    The query lives in insitu_analyser (get_uploads_with_entry_type); this only puts it in
    the shape a Select wants. It replaces the batch selector the previewer used to open
    with, because ISA writes a sample and a substrate archive per run but never a
    HySprint_Batch (see isa_inducer.upload_sample_json), so a batch query returns nothing
    for exactly the uploads this app exists for.
    """
    with quiet_stdout():
        uploads = get_uploads_with_entry_type(url, token, config.MEASUREMENT_ENTRY_TYPE)
    return sorted(((name, upload_id) for upload_id, name in uploads.items()), key=lambda o: o[0])


def list_samples_in_upload(url: str, token: str, upload_id: str) -> list[str]:
    """Sample options for one upload, as "<lab_id> [<description>]" strings.

    get_sample_description prepends config.PLACEHOLDER_OPTION itself, so the returned list
    always starts with a "nothing selected" entry.
    """
    with quiet_stdout():
        sample_ids = get_samples_in_upload(url, token, upload_id)
        if not sample_ids:
            logger.info("Upload %s holds no samples", upload_id)
            return [config.PLACEHOLDER_OPTION]
        return get_sample_description(url, token, sample_ids)


def sample_id_from_option(option: str) -> str:
    """The bare lab_id out of a "<lab_id> [<description>]" option."""
    return option.split(" [")[0]


def list_h5_measurements(
    url: str, token: str, sample_option: str, upload_id: str
) -> list[tuple[str, str]]:
    """Every h5 file attached to one sample, as (label, absolute path) pairs.

    Passing upload_id scopes the sample lookup: without it, the same lab_id existing in two
    uploads makes get_entryid raise instead of returning a file list. Measurements
    themselves are still found across uploads, through entry references.

    Files whose upload is not mounted for this user are skipped rather than turned into a
    path that cannot be opened.
    """
    if not sample_option or sample_option == config.PLACEHOLDER_OPTION:
        return []

    sample_id = sample_id_from_option(sample_option)
    with quiet_stdout():
        measurements = get_specific_data_of_sample(
            url,
            token,
            sample_id,
            config.MEASUREMENT_ENTRY_TYPE,
            with_meta=True,
            upload_id=upload_id,
        )

    options: list[tuple[str, str]] = []
    for data, metadata in measurements:
        for file_name in data.get("data_file", []):
            if not file_name.endswith(config.H5_SUFFIX):
                continue
            path = resolve_h5_path(metadata["upload_id"], file_name)
            if path is None:
                continue
            description = data.get("description", "")
            options.append((f"{description}---{file_name}", path))

    logger.info("Sample %s has %d selectable h5 files", sample_id, len(options))
    return options


def upload_folder_path(upload_id: str) -> str | None:
    """Absolute path of one mounted upload folder, or None if it is not mounted.

    What an upload level variant opens: TIMELYTELLER scans a folder for h5 files itself rather
    than being handed one.
    """
    folder = find_upload_folder(upload_id)
    if folder is None:
        return None
    return os.path.join(get_uploads_root(), folder)


def resolve_h5_path(upload_id: str, file_name: str) -> str | None:
    """Absolute path of one h5 file inside a mounted upload, or None if not mounted.

    Always absolute. The old notebooks built a path relative to the upload they lived in
    ("../<folder>/<file>") and the two analysis notebooks then rebuilt an absolute one by
    splitting the stored path into components; one absolute path from the start removes
    both, and works from an app folder that no longer sits inside the data upload.
    """
    folder = upload_folder_path(upload_id)
    if folder is None:
        return None
    return os.path.join(folder, file_name)


# ---------------------------------------------------------------------------
# Reading the opened h5
# ---------------------------------------------------------------------------
def h5_has_dataset(h5_path: str, dataset: str) -> bool:
    """Whether an h5 holds a given dataset or group. Decides which links are offered."""
    try:
        with h5py.File(h5_path, "r") as h5:
            return dataset in h5
    except OSError:
        logger.warning("Could not open %s to check for %s", h5_path, dataset)
        return False


def sample_name_in_h5(h5_path: str) -> str | None:
    """The sample name stored in an h5, used to preselect the sample it belongs to."""
    try:
        with h5py.File(h5_path, "r") as h5:
            if "sample_name" not in h5:
                return None
            return h5["sample_name"][()].decode("utf-8")
    except OSError:
        logger.warning("Could not read sample_name from %s", h5_path)
        return None


# ---------------------------------------------------------------------------
# Handover from the main previewer
# ---------------------------------------------------------------------------
def get_stored_h5_path() -> str | None:
    """The h5 path the main previewer put into the IPython store, if it still exists.

    The store is how a linked notebook receives its file (Peak_Explorer reads it the same
    way). None means nothing usable was handed over, which is not an error: every variant
    also stands on its own through the selectors, so it simply starts empty.

    The existence check matters because the store is an on-disk database, not session state.
    Without it a notebook opened cold from the dashboard would silently reopen whatever file
    some previewer session stored days ago, possibly one that has since been removed.
    """
    from_link = _query_param(HANDOVER_H5_PARAM)
    path = from_link or _read_stored("h5_path")
    if not path:
        return None
    if not os.path.exists(path):
        logger.info("Stored h5 path %s no longer exists; starting on an empty selection", path)
        return None
    return path


def get_stored_screenwidth() -> int | None:
    """The screen width the main previewer put into the IPython store, if any."""
    value = _query_param(HANDOVER_WIDTH_PARAM)
    if value is None:
        value = _read_stored("screenwidth")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def store_for_linked_notebooks(h5_path: str, screenwidth: int) -> None:
    """Publish the current selection so a linked notebook opens on the same file."""
    ipython = _get_ipython()
    if ipython is None:
        logger.warning("No IPython kernel; linked notebooks will not receive the selection")
        return
    ipython.user_ns["h5_path"] = os.path.abspath(h5_path)
    ipython.user_ns["screenwidth"] = screenwidth
    with quiet_stdout():
        for name in ("h5_path", "screenwidth"):
            ipython.run_line_magic("store", name)


def camera_folders_from_env() -> dict[str, str]:
    """The camera folders this Oasis configures for the Video Visualizer, {"mp4"/"avi": path}.

    Only the ones set to a non-empty value: a camera left out starts with an empty field.
    """
    folders = {}
    for key, env_name in config.CAMERA_FOLDER_ENV.items():
        path = os.environ.get(env_name, "").strip()
        if path:
            folders[key] = path
    return folders


HANDOVER_H5_PARAM = "h5"
HANDOVER_WIDTH_PARAM = "w"


def _query_param(name: str) -> str | None:
    """A parameter of the page's query string (Voila puts it into QUERY_STRING), or None."""
    values = parse_qs(os.environ.get("QUERY_STRING", "")).get(name)
    return values[0] if values else None


def _read_stored(name: str):
    ipython = _get_ipython()
    if ipython is None:
        return None
    try:
        with quiet_stdout():
            ipython.run_line_magic("store", f"-r {name}")
    except Exception:
        logger.exception("Reading %s from the IPython store failed", name)
        return None
    return ipython.user_ns.get(name)


def _get_ipython():
    from IPython import get_ipython

    return get_ipython()
