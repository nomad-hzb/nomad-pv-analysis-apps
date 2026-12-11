# config.py
# Every value the ISA Previewer used to carry inline, in one place.
#
# The notebooks in this folder are one codebase run several ways. They differ only in
# the VARIANT they pass to app.initialize_ui(), so a section moves between notebooks by
# editing a tuple here, never by copying notebook cells.
#
# Values that would only restate an insitu_analyser default are deliberately absent: the
# slider width (PREVIEWER_CONFIG["slider_width"]) and the sample entry type
# (get_samples_in_upload's own default) are left unpassed so the library value applies, and
# there is one definition of each rather than two that can drift apart.

from dataclasses import dataclass

# ---------------------------------------------------------------------------
# NOMAD schema entry types
# ---------------------------------------------------------------------------
# The entry type ISA writes one archive JSON per h5 measurement as
# (see isa_inducer.upload_h5_json). The sample entry type is not repeated here: it is
# get_samples_in_upload's default.
MEASUREMENT_ENTRY_TYPE = "HySprint_Process"

# ISA uploads carry no HySprint_Batch entry, which is why this app selects by upload name
# rather than by batch: a batch query returns nothing for exactly the uploads it is for.

# ---------------------------------------------------------------------------
# Selector behaviour
# ---------------------------------------------------------------------------
H5_SUFFIX = ".h5"
"""Only data_file entries ending in this become selectable measurements."""

PLACEHOLDER_OPTION = "---"
"""First entry of the sample list, meaning "nothing selected". Selecting it clears the
measurement list instead of firing a query that cannot succeed. The string mirrors what
get_sample_description prepends; it is here because this app has to recognise it, not
because it configures it."""

DEFAULT_PIXEL_WIDTH = 1680
"""Starting value of the editable screen width in px, which drives every figure's size.
insitu_analyser treats screenwidth=None as "decide for me", but this app shows the number
in a field the user can change, so it needs a concrete starting point."""

UPLOAD_ID_LENGTH = 22
"""Characters in a NOMAD upload id. Upload folders are "<slug>-<upload_id>", and ids contain
dashes themselves, so the id is read off as this many trailing characters."""

UPLOADS_ROOT_NAME = "uploads"
"""Name of the directory every upload folder is mounted under (/home/jovyan/uploads in a
north tool). get_uploads_root walks up to it instead of counting levels, so an app folder may
sit at any depth inside its upload."""

SELECT_LAYOUT = {"width": "800px", "height": "80px"}
"""Layout of each of the three Select columns (uploads, samples, measurements)."""

SELECTION_MEASUREMENT = "measurement"
"""Selection depth of a variant that opens one h5: upload, then sample, then measurement."""

SELECTION_UPLOAD = "upload"
"""Selection depth of a variant that opens a whole upload folder instead of a single file.
The sample and measurement columns are not shown at all, because what is opened is the folder
and the app behind it does its own file picking inside it."""


# ---------------------------------------------------------------------------
# Links to sibling apps
# ---------------------------------------------------------------------------
VOILA_PATH_TEMPLATE = "/nomad-oasis/north/user/{user}/voila/voila/render"
"""Same NORTH tool App_dashboard renders its cards through. Links are built from the
current working directory plus the sibling app's folder, so no Oasis specific upload id is
hardcoded anywhere. This is deliberately NOT how insitu_analyser's own
PERFECTPREVIEWER.link_* methods work: those keep their hardcoded per Oasis paths so the
per upload notebooks already deployed on CE-AME go on working untouched."""


@dataclass(frozen=True)
class AppLink:
    """One "open that other notebook" link shown under the previewer."""

    label: str
    folder: str
    """App folder under apps/. Empty string means a notebook in this app's own folder."""
    notebook: str
    upload_id: str | None = None
    """Set only for a target living in a different NOMAD upload than this app. All current
    targets are siblings in this repo, so all of them leave it None."""
    requires_h5_dataset: str | None = None
    """When set, the link appears only if the opened h5 contains this dataset. Every variant
    offers every link, so this is what keeps a link off a file it could not open anyway."""


APP_LINKS = {
    "heatmap_analysis": AppLink(
        label="Open Heatmap Analysis",
        folder="",
        notebook="isa_previewer.ipynb",
        # Ungated, and the way back rather than a way out: the analysis notebooks are usually
        # reached from the main previewer, but they are reachable from the app dashboard too,
        # and a user who arrived that way had no route to the heatmaps at all.
    ),
    "optical_analysis": AppLink(
        label="Open Optical Analysis",
        folder="",
        notebook="optical_analysis.ipynb",
        # OPTICALANALYSER reads this group; without it the notebook has nothing to show.
        requires_h5_dataset="raw_optical_measurements",
    ),
    "giwaxs_analysis": AppLink(
        label="Open GIWAXS Analysis",
        folder="",
        notebook="giwaxs_analysis.ipynb",
        # Cuts and comparison both need the detector images, and the geometry is what makes
        # them readable. Same single test PERFECTPREVIEWER.has_2d_data uses, so an h5 whose
        # diffractograms were reduced elsewhere (the KMC2 XRD import) offers no link.
        requires_h5_dataset="diffractogram/initial_params",
    ),
    "spatial_analysis": AppLink(
        label="Open Spatial Analysis",
        folder="",
        notebook="spatial_analysis.ipynb",
        # The map is built from the x/y logging columns, so the link only makes sense for a
        # run that carries the beamline position log.
        requires_h5_dataset="beamline_logging",
    ),
    "thickness": AppLink(
        label="Open Thickness Tracer",
        folder="Thickness_tracer",
        notebook="thickness_tracer.ipynb",
        # Thickness modelling needs reflectance; same check link_thickness makes today.
        requires_h5_dataset=(
            "raw_optical_measurements/raw_reflectance_measurements/raw_reflectance_data"
        ),
    ),
    "peak_analyzer": AppLink(
        label="Open Peak Analyzer",
        folder="Peak_Explorer",
        notebook="peak_analyzer.ipynb",
        # Ungated, as it is today: the peak analyzer opens any h5 the previewer can open.
    ),
    "timely_teller": AppLink(
        label="Open Timely Teller",
        folder="",
        notebook="timely_teller.ipynb",
        # Ungated: it opens the whole upload the current file sits in and picks its own files
        # from what it finds there, so no dataset of this h5 decides whether it has anything
        # to show.
    ),
    "video_visualizer": AppLink(
        label="Open Video Visualizer",
        folder="",
        notebook="video_visualizer.ipynb",
        # Ungated for the same reason as the Timely Teller: it opens the whole upload and
        # offers per run only the modes that run holds.
    ),
}

LINK_ORDER = (
    "heatmap_analysis",
    "optical_analysis",
    "giwaxs_analysis",
    "spatial_analysis",
    "thickness",
    "peak_analyzer",
    "timely_teller",
    "video_visualizer",
)
"""Order the links are rendered in. A variant offers all of them except its own (see
Variant.link_key), so which links a given notebook shows is decided by the h5 in front of it
and by which notebook it is."""


# ---------------------------------------------------------------------------
# Variants
# ---------------------------------------------------------------------------
# Section keys map to one PERFECTPREVIEWER call each:
#   overview      display_widgets(xrd=..., optical=...)  the slider row, heatmaps and 1D plots
#   optical_data  display_optical_data()
#   logging       display_logging()
#   cuts          display_cuts()
#   comparison    display_comparison()                   returns two widgets
#   export        display_export()
#   spatial       SPATIALANALYSER(...).display()         the section of the spatial variant
#   timely_teller TIMELYTELLER(...).display()            the section of the timely variant
#   video_visualizer VIDEOVISUALIZERGUI(...).display()   the section of the video variant

SOURCE_PREVIEWER = "previewer"
"""What a measurement variant opens by default: a PERFECTPREVIEWER on the selected h5."""

SOURCE_SPATIAL = "spatial"
"""...or the standalone SPATIALANALYSER, which builds its own map and detail panels."""

UPLOAD_SOURCE_TIMELY = "timely_teller"
"""What an upload variant opens on the selected upload folder: the Timely Teller..."""

UPLOAD_SOURCE_VIDEO = "video_visualizer"
"""...or the Video Visualizer, insitu_analyser's video GUI, which renders combined videos of
the upload's runs into a new subfolder of it."""

CAMERA_FOLDER_ENV = {
    "mp4": "HYSPRINT_ISA_CAMERA_FOLDER_MP4",
    "avi": "HYSPRINT_ISA_CAMERA_FOLDER_AVI",
}
"""Environment variables (set in oasis_local_config.py, see DEPLOYMENT.md) holding the full
paths of the two camera folders the Video Visualizer's fields start with. Where the camera
recordings live depends on the Oasis, so insitu_analyser holds no paths; unset or empty leaves
that field empty."""


@dataclass(frozen=True)
class Variant:
    """One notebook's worth of behaviour."""

    title: str
    """Browser tab title."""
    sections: tuple[str, ...]
    selection: str = SELECTION_MEASUREMENT
    """How far the selector row goes, and therefore what a section is built from: an opened h5
    (SELECTION_MEASUREMENT) or an opened upload folder (SELECTION_UPLOAD)."""
    source_kind: str = SOURCE_PREVIEWER
    """Only read for SELECTION_MEASUREMENT: which tool opens the selected h5
    (SOURCE_PREVIEWER or SOURCE_SPATIAL)."""
    upload_source: str = UPLOAD_SOURCE_TIMELY
    """Only read for SELECTION_UPLOAD: which tool opens the upload folder
    (UPLOAD_SOURCE_TIMELY or UPLOAD_SOURCE_VIDEO)."""
    initialize_overview: bool = True
    """PERFECTPREVIEWER(initialize_overview=...). False skips building the heatmaps and the
    reshaped image, which the analysis variants do not show and which dominate load
    time."""
    xrd: bool = True
    optical: bool = False
    """Only read for the "overview" section: display_widgets(xrd=..., optical=...)."""
    select_from_store: bool = False
    """True for the variants reachable from a main previewer link: if a file was handed over
    through the IPython store, open on it instead of on an empty selection.

    It is a head start, never a requirement. Every variant builds the full upload, sample and
    measurement selectors, so all three notebooks work standalone when opened from the app
    dashboard; a linked one just arrives with the selection already made."""

    link_key: str | None = None
    """The APP_LINKS key this notebook itself is, so its own link is left out of its link row.
    Without it every notebook would offer a link that reopens itself in a new tab."""


VARIANTS = {
    "main": Variant(
        title="ISA Previewer",
        sections=("overview", "logging", "export"),
        initialize_overview=True,
        xrd=True,
        optical=True,
        link_key="heatmap_analysis",
    ),
    "giwaxs": Variant(
        title="ISA GIWAXS Analysis",
        sections=("cuts", "comparison"),
        initialize_overview=False,
        select_from_store=True,
        link_key="giwaxs_analysis",
    ),
    "spatial": Variant(
        title="ISA Spatial Analysis",
        sections=("spatial",),
        source_kind=SOURCE_SPATIAL,
        initialize_overview=False,
        select_from_store=True,
        link_key="spatial_analysis",
    ),
    "optical": Variant(
        title="ISA Optical Analysis",
        sections=("optical_data",),
        initialize_overview=False,
        select_from_store=True,
        link_key="optical_analysis",
    ),
    "timely": Variant(
        title="ISA Timely Teller",
        sections=("timely_teller",),
        # TIMELYTELLER compares runs against each other, so it is handed the whole upload
        # folder and scans it for h5 files itself. Picking a sample and a single measurement
        # first would only narrow down what it is then asked to look past.
        selection=SELECTION_UPLOAD,
        initialize_overview=False,
        select_from_store=True,
        # Set for completeness only: an upload variant shows no link row at all, because it
        # has no single file the links could be about.
        link_key="timely_teller",
    ),
    "video": Variant(
        title="ISA Video Visualizer",
        sections=("video_visualizer",),
        # The video GUI picks the runs of the upload itself (one video per selected run) and
        # writes the videos into a new subfolder of that upload, so it needs the folder.
        selection=SELECTION_UPLOAD,
        upload_source=UPLOAD_SOURCE_VIDEO,
        initialize_overview=False,
        select_from_store=True,
        link_key="video_visualizer",
    ),
}
