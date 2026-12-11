"""Tests for the ISA Previewer's own logic: config consistency, path handling, link gating,
measurement listing and section assembly. Nothing here talks to NOMAD or opens an h5."""

import logging
import os
import sys

import pytest


# ---------------------------------------------------------------------------
# config consistency
# ---------------------------------------------------------------------------
def test_link_order_covers_every_link_exactly_once(cfg):
    """Every variant renders LINK_ORDER, so a link missing from it would never appear."""
    assert sorted(cfg.LINK_ORDER) == sorted(cfg.APP_LINKS)
    assert len(cfg.LINK_ORDER) == len(set(cfg.LINK_ORDER))


def test_every_variant_section_has_a_builder(cfg, gui):
    """A section name with no builder would raise KeyError only once a file is opened."""
    known = set(gui.SECTION_NAMES)
    for name, variant in cfg.VARIANTS.items():
        assert set(variant.sections) <= known, f"variant {name} names an unknown section"


def test_analysis_variants_accept_a_file_from_the_main_previewer(cfg):
    """The analysis variants take a head start from a link, the main previewer does not."""
    assert cfg.VARIANTS["main"].select_from_store is False
    assert cfg.VARIANTS["giwaxs"].select_from_store is True
    assert cfg.VARIANTS["spatial"].select_from_store is True
    assert cfg.VARIANTS["optical"].select_from_store is True
    assert cfg.VARIANTS["timely"].select_from_store is True
    assert cfg.VARIANTS["video"].select_from_store is True


def test_only_the_upload_tools_select_by_upload(cfg):
    """Selection depth decides what a variant opens, so an unknown value would open nothing."""
    known = {cfg.SELECTION_MEASUREMENT, cfg.SELECTION_UPLOAD}
    by_upload = set()
    for name, variant in cfg.VARIANTS.items():
        assert variant.selection in known, f"variant {name} has an unknown selection depth"
        if variant.selection == cfg.SELECTION_UPLOAD:
            by_upload.add(name)

    assert by_upload == {"timely", "video"}


def test_every_upload_variant_names_a_known_upload_source(cfg):
    """open_source picks the tool by upload_source; an unknown value would open the wrong one."""
    known = {cfg.UPLOAD_SOURCE_TIMELY, cfg.UPLOAD_SOURCE_VIDEO}
    sources = {
        name: variant.upload_source
        for name, variant in cfg.VARIANTS.items()
        if variant.selection == cfg.SELECTION_UPLOAD
    }
    assert set(sources.values()) <= known
    assert sources == {"timely": cfg.UPLOAD_SOURCE_TIMELY, "video": cfg.UPLOAD_SOURCE_VIDEO}


def test_every_measurement_variant_names_a_known_source_kind(cfg):
    """open_source picks the measurement tool by source_kind; an unknown value opens nothing."""
    known = {cfg.SOURCE_PREVIEWER, cfg.SOURCE_SPATIAL}
    sources = {
        name: variant.source_kind
        for name, variant in cfg.VARIANTS.items()
        if variant.selection == cfg.SELECTION_MEASUREMENT
    }
    assert set(sources.values()) <= known
    assert sources["spatial"] == cfg.SOURCE_SPATIAL
    assert sources["giwaxs"] == cfg.SOURCE_PREVIEWER


# ---------------------------------------------------------------------------
# standing on their own: opened from the dashboard rather than from a link
# ---------------------------------------------------------------------------
def test_stored_path_is_ignored_once_the_file_is_gone(dm, monkeypatch, tmp_path):
    """The IPython store is an on-disk database, so a stale entry outlives its file."""
    monkeypatch.setattr(dm, "_read_stored", lambda _name: str(tmp_path / "deleted.h5"))

    assert dm.get_stored_h5_path() is None


def test_stored_path_is_used_while_the_file_is_there(dm, monkeypatch, tmp_path):
    existing = tmp_path / "run.h5"
    existing.write_bytes(b"")
    monkeypatch.setattr(dm, "_read_stored", lambda _name: str(existing))

    assert dm.get_stored_h5_path() == str(existing)


def test_preselect_leaves_the_selection_empty_with_nothing_stored(dm, gui, monkeypatch):
    """Opened cold from the dashboard, an analysis notebook starts on its own selectors."""
    monkeypatch.setattr(dm, "get_stored_h5_path", lambda: None)
    called = []
    monkeypatch.setattr(dm, "upload_id_from_path", lambda path: called.append(path))

    gui.preselect_from_store(_Select(), _Select(), _Select(), _IntText())

    assert called == []


class _Select:
    """Minimal stand-in for widgets.Select: enough to notice if preselect touches it."""

    def __init__(self):
        self.options = []
        self.value = None


class _IntText:
    def __init__(self):
        self.value = 0


# ---------------------------------------------------------------------------
# upload folder <-> upload id
# ---------------------------------------------------------------------------
def test_upload_id_from_path_takes_the_trailing_id(dm):
    path = os.path.join("/home/jovyan/uploads", "my-run-2026-AbCdEfGhIjKlMnOpQrStUv", "run.h5")
    assert dm.upload_id_from_path(path) == "AbCdEfGhIjKlMnOpQrStUv"


def test_upload_id_from_path_keeps_a_dashed_id_whole(dm):
    """Upload ids contain dashes, so the id is not the part after the last dash."""
    path = os.path.join("/home/jovyan/uploads", "mSDC-ZN4iAst-SV2GBiI3-nKnCw", "run.h5")
    assert dm.upload_id_from_path(path) == "ZN4iAst-SV2GBiI3-nKnCw"


def test_upload_id_from_path_returns_none_outside_an_upload_folder(dm):
    """A folder too short to hold a slug and an id is not an upload folder."""
    assert dm.upload_id_from_path(os.path.join("/tmp", "somewhere", "run.h5")) is None


def test_upload_id_from_path_reads_a_bare_id_folder_under_the_nomad_2_mount(dm):
    """NOMAD 2 mounts every upload as /home/jovyan/projects/<upload_id>, with no slug."""
    path = os.path.join("/home/jovyan/projects", "ne_Y0arITbmweei7SZW5ug", "run.h5")
    assert dm.upload_id_from_path(path) == "ne_Y0arITbmweei7SZW5ug"


def test_upload_id_from_path_ignores_an_id_length_folder_outside_the_mount(dm):
    path = os.path.join("/home/jovyan/projects", "ne_Y0arITbmweei7SZW5ug", "sub", "x" * 22, "r.h5")
    assert dm.upload_id_from_path(path) is None


def test_upload_folder_path_is_the_mounted_folder(dm, monkeypatch):
    """What an upload variant opens: the folder itself, not a file inside it."""
    monkeypatch.setattr(dm, "get_uploads_root", lambda: "/home/jovyan/uploads")
    monkeypatch.setattr(dm, "find_upload_folder", lambda upload_id: f"run-{upload_id}")

    assert dm.upload_folder_path("AbCdEfGhIjKlMnOpQrStUv") == os.path.join(
        "/home/jovyan/uploads", "run-AbCdEfGhIjKlMnOpQrStUv"
    )


def test_upload_folder_path_is_none_when_the_upload_is_not_mounted(dm, monkeypatch):
    monkeypatch.setattr(dm, "find_upload_folder", lambda _upload_id: None)

    assert dm.upload_folder_path("AbCdEfGhIjKlMnOpQrStUv") is None


def test_uploads_root_is_found_at_any_depth_inside_the_upload(dm, tmp_path, monkeypatch):
    """This repo's upload keeps the whole repo, so the app sits three levels down, not two."""
    app = tmp_path / "uploads" / "dash-AbCdEfGhIjKlMnOpQrStUv" / "repo" / "apps" / "ISA_Previewer"
    app.mkdir(parents=True)
    monkeypatch.chdir(app)

    assert dm.get_uploads_root() == str(tmp_path / "uploads")
    assert dm.get_own_upload_folder() == "dash-AbCdEfGhIjKlMnOpQrStUv"
    assert dm.get_container() == "repo/apps"


def test_uploads_root_is_the_nomad_2_projects_mount(dm, tmp_path, monkeypatch):
    app = tmp_path / "projects" / "ne_Y0arITbmweei7SZW5ug" / "repo" / "apps" / "ISA_Previewer"
    app.mkdir(parents=True)
    monkeypatch.chdir(app)

    assert dm.get_uploads_root() == str(tmp_path / "projects")
    assert dm.get_own_upload_folder() == "ne_Y0arITbmweei7SZW5ug"
    assert dm.get_container() == "repo/apps"


# ---------------------------------------------------------------------------
# links
# ---------------------------------------------------------------------------
def test_build_notebook_url_addresses_a_sibling_in_this_app(dm, cfg, monkeypatch):
    """A sibling notebook lives in this app's own folder, which the URL must contain.

    An empty AppLink.folder means "next to me", not "directly under the container": the
    container path stops at apps/, so leaving the app folder off produced
    .../apps/giwaxs_analysis.ipynb and 404ed.
    """
    monkeypatch.delenv("JUPYTERHUB_BASE_URL", raising=False)
    monkeypatch.setattr(dm, "get_own_upload_folder", lambda: "apps-upload-AAAAAAAAAAAAAAAAAAAAAA")
    monkeypatch.setattr(dm, "get_container", lambda: "apps")
    monkeypatch.setattr(dm, "get_own_app_folder", lambda: "ISA_Previewer")

    url = dm.build_notebook_url(cfg.APP_LINKS["giwaxs_analysis"], "someone")

    assert url == (
        "/nomad-oasis/north/user/someone/voila/voila/render"
        "/uploads/apps-upload-AAAAAAAAAAAAAAAAAAAAAA/apps/ISA_Previewer/giwaxs_analysis.ipynb"
    )


def test_build_notebook_url_in_a_cloned_repo_inside_an_upload(dm, cfg, monkeypatch):
    """The deployed CE-AME layout: the repo is a git clone one level inside the upload."""
    monkeypatch.setattr(
        dm, "get_own_upload_folder", lambda: "dashboard_test-ne_Y0arITbmweei7SZW5ug"
    )
    monkeypatch.setattr(dm, "get_container", lambda: "nomad-pv-analysis-apps/apps")
    monkeypatch.setattr(dm, "get_own_app_folder", lambda: "ISA_Previewer")

    url = dm.build_notebook_url(cfg.APP_LINKS["timely_teller"], "someone")

    assert url.endswith(
        "/uploads/dashboard_test-ne_Y0arITbmweei7SZW5ug"
        "/nomad-pv-analysis-apps/apps/ISA_Previewer/timely_teller.ipynb"
    )


def test_build_notebook_url_follows_the_nomad_2_layout(dm, cfg, monkeypatch):
    """NOMAD 2: NORTH under /backend/north, the upload at projects/<bare id>."""
    monkeypatch.setenv("JUPYTERHUB_BASE_URL", "/backend/north/")
    monkeypatch.setattr(
        os,
        "getcwd",
        lambda: (
            "/home/jovyan/projects/ne_Y0arITbmweei7SZW5ug/nomad-pv-analysis-apps/apps/ISA_Previewer"
        ),
    )
    monkeypatch.setattr(dm, "get_own_upload_folder", lambda: "ne_Y0arITbmweei7SZW5ug")
    monkeypatch.setattr(dm, "get_container", lambda: "nomad-pv-analysis-apps/apps")
    monkeypatch.setattr(dm, "get_own_app_folder", lambda: "ISA_Previewer")

    url = dm.build_notebook_url(cfg.APP_LINKS["spatial_analysis"], "erik.wutke")

    assert url == (
        "/backend/north/user/erik.wutke/voila/voila/render/projects/ne_Y0arITbmweei7SZW5ug"
        "/nomad-pv-analysis-apps/apps/ISA_Previewer/spatial_analysis.ipynb"
    )


def test_build_notebook_url_addresses_another_app_folder(dm, cfg, monkeypatch):
    monkeypatch.setattr(dm, "get_own_upload_folder", lambda: "apps-upload-AAAAAAAAAAAAAAAAAAAAAA")
    monkeypatch.setattr(dm, "get_container", lambda: "apps")

    url = dm.build_notebook_url(cfg.APP_LINKS["peak_analyzer"], "someone")

    assert url.endswith("/apps/Peak_Explorer/peak_analyzer.ipynb")


def test_build_notebook_url_uses_an_upload_override_without_the_container(dm, cfg, monkeypatch):
    """A target in another upload need not mirror this repo's apps/<AppFolder> layout."""
    monkeypatch.setattr(dm, "get_own_upload_folder", lambda: "apps-upload-AAAAAAAAAAAAAAAAAAAAAA")
    monkeypatch.setattr(dm, "get_container", lambda: "apps")
    link = cfg.AppLink(
        label="Elsewhere",
        folder="",
        notebook="other.ipynb",
        upload_id="team-BBBBBBBBBBBBBBBBBBBBBB",
    )

    url = dm.build_notebook_url(link, "someone")

    assert url.endswith("/uploads/team-BBBBBBBBBBBBBBBBBBBBBB/other.ipynb")
    assert "/apps/" not in url


def test_available_links_drops_links_whose_dataset_is_missing(dm, cfg, monkeypatch):
    """The reflectance based link and the ungated ones survive an h5 that holds nothing else."""
    reflectance = cfg.APP_LINKS["thickness"].requires_h5_dataset
    monkeypatch.setattr(dm, "h5_has_dataset", lambda _path, dataset: dataset == reflectance)
    monkeypatch.setattr(dm, "build_notebook_url", lambda link, _user: f"/url/{link.notebook}")

    labels = [label for label, _url in dm.available_links("run.h5", "someone")]

    assert labels == [
        cfg.APP_LINKS["heatmap_analysis"].label,
        cfg.APP_LINKS["thickness"].label,
        cfg.APP_LINKS["peak_analyzer"].label,
        cfg.APP_LINKS["timely_teller"].label,
        cfg.APP_LINKS["video_visualizer"].label,
    ]


def test_available_links_gates_spatial_analysis_on_the_position_log(dm, cfg, monkeypatch):
    """The spatial map needs x/y logging columns, not detector geometry."""
    monkeypatch.setattr(dm, "h5_has_dataset", lambda _path, dataset: dataset == "beamline_logging")
    monkeypatch.setattr(dm, "build_notebook_url", lambda link, _user: f"/url/{link.notebook}")

    labels = [label for label, _url in dm.available_links("run.h5", "someone")]

    assert cfg.APP_LINKS["spatial_analysis"].label in labels
    assert cfg.APP_LINKS["giwaxs_analysis"].label not in labels


def test_available_links_keeps_config_order(dm, cfg, monkeypatch):
    monkeypatch.setattr(dm, "h5_has_dataset", lambda _path, _dataset: True)
    monkeypatch.setattr(dm, "build_notebook_url", lambda link, _user: f"/url/{link.notebook}")

    labels = [label for label, _url in dm.available_links("run.h5", "someone")]

    assert labels == [cfg.APP_LINKS[key].label for key in cfg.LINK_ORDER]


def test_available_links_leaves_out_the_calling_notebooks_own_link(dm, cfg, monkeypatch):
    """A link that reopens the notebook it is shown in only loses the current selection."""
    monkeypatch.setattr(dm, "h5_has_dataset", lambda _path, _dataset: True)
    monkeypatch.setattr(dm, "build_notebook_url", lambda link, _user: f"/url/{link.notebook}")

    labels = [label for label, _url in dm.available_links("run.h5", "someone", "heatmap_analysis")]

    assert cfg.APP_LINKS["heatmap_analysis"].label not in labels
    assert cfg.APP_LINKS["optical_analysis"].label in labels


def test_quiet_stdout_keeps_dependency_chatter_off_the_page(dm, capsys, caplog):
    """insitu_analyser and %store print progress with no switch to turn it off."""
    with caplog.at_level(logging.DEBUG):
        with dm.quiet_stdout():
            print("[get_entryid] Entry id for sample_id 'Al_Ni_NP' is uwxYL4vaUU1H5Ego.")

    assert capsys.readouterr().out == ""
    assert "get_entryid" in caplog.text


def test_quiet_stdout_restores_stdout_after_a_failure(dm, capsys):
    """A library call that raises must not leave the rest of the app muted."""
    with pytest.raises(ValueError):
        with dm.quiet_stdout():
            raise ValueError("boom")

    print("visible again")
    assert capsys.readouterr().out == "visible again\n"


def test_every_variant_names_a_real_link_key(cfg):
    """A typo in Variant.link_key would silently stop excluding anything."""
    for name, variant in cfg.VARIANTS.items():
        assert variant.link_key in cfg.APP_LINKS, name


# ---------------------------------------------------------------------------
# measurement listing
# ---------------------------------------------------------------------------
def test_list_h5_measurements_returns_nothing_for_the_placeholder(dm, cfg):
    """Selecting "---" must not fire a query that cannot succeed."""
    assert dm.list_h5_measurements("url", "token", cfg.PLACEHOLDER_OPTION, "upload") == []
    assert dm.list_h5_measurements("url", "token", "", "upload") == []


def test_list_h5_measurements_skips_non_h5_and_unmounted_uploads(dm, monkeypatch):
    measurements = [
        ({"data_file": ["run.h5", "notes.txt"], "description": "first"}, {"upload_id": "mounted"}),
        ({"data_file": ["other.h5"]}, {"upload_id": "elsewhere"}),
    ]
    monkeypatch.setattr(dm, "get_specific_data_of_sample", lambda *a, **k: measurements)
    monkeypatch.setattr(
        dm,
        "resolve_h5_path",
        lambda upload_id, name: f"/uploads/{upload_id}/{name}" if upload_id == "mounted" else None,
    )

    options = dm.list_h5_measurements("url", "token", "SAMPLE_1 [a run]", "mounted")

    assert options == [("first---run.h5", "/uploads/mounted/run.h5")]


def test_sample_id_from_option_strips_the_description(dm):
    assert dm.sample_id_from_option("SAMPLE_1 [a run]") == "SAMPLE_1"
    assert dm.sample_id_from_option("SAMPLE_1") == "SAMPLE_1"


# ---------------------------------------------------------------------------
# session teardown
# ---------------------------------------------------------------------------
class _SourceWithWidgets:
    """A source whose widget callback refers back to it, like the previewer's frame slider."""

    def __init__(self):
        import ipywidgets as widgets

        self.slider = widgets.IntSlider()
        self.slider.observe(self.on_change, names=["value"])
        self.box = widgets.VBox([self.slider])

    def on_change(self, _change):
        pass


def test_dispose_closes_nested_widgets_and_frees_the_source(gui):
    import gc
    import weakref

    import ipywidgets as widgets

    kept = widgets.Text()  # exists before the session, like the selector row
    session = gui.Session()
    source = _SourceWithWidgets()
    session.source, session.contents = source, [source.box]
    slider_id = source.slider.model_id
    source_ref = weakref.ref(source)
    del source

    session.dispose()
    gc.collect()

    # the slider was only a child of the box, yet it is closed and the source is gone
    assert slider_id not in widgets.Widget.widgets
    assert source_ref() is None
    assert kept.model_id in widgets.Widget.widgets
    kept.close()


def test_dispose_closes_widgets_created_after_the_build(gui):
    import ipywidgets as widgets

    session = gui.Session()
    late_id = widgets.Button().model_id  # e.g. a CIF row a section adds from a callback

    session.dispose()

    assert late_id not in widgets.Widget.widgets


# ---------------------------------------------------------------------------
# section assembly
# ---------------------------------------------------------------------------
class _FakePreviewer:
    """Stands in for PERFECTPREVIEWER: display_cuts finds nothing, comparison returns two."""

    def display_widgets(self, xrd=True, optical=False):
        return {"giwaxs_content": "giwaxs", "ui": "ui", "optical_content": "optical"}

    def display_optical_data(self):
        return "optical_data"

    def display_logging(self):
        return "logging"

    def display_cuts(self):
        return None

    def display_comparison(self):
        return ("comparison_1", "comparison_2")

    def display_export(self):
        return "export"


@pytest.fixture
def fake_previewer():
    return _FakePreviewer()


def test_build_sections_follows_the_variant_order(gui, cfg, fake_previewer):
    variant = cfg.VARIANTS["main"]

    assert gui.build_sections(fake_previewer, variant) == [
        "giwaxs",
        "ui",
        "optical",
        "logging",
        "export",
    ]


def test_build_sections_skips_a_section_with_nothing_to_show(gui, cfg, fake_previewer):
    """display_cuts returns None for an h5 without detector images; the variant still works."""
    variant = cfg.VARIANTS["giwaxs"]

    assert gui.build_sections(fake_previewer, variant) == ["comparison_1", "comparison_2"]


class _FakeTeller:
    """Stands in for TIMELYTELLER, whose whole UI is one widget from display()."""

    def display(self):
        return "timely_teller"


def test_build_sections_of_the_upload_variant_uses_its_own_source(gui, cfg):
    """An upload variant is built from a TIMELYTELLER, not from a previewer."""
    assert gui.build_sections(_FakeTeller(), cfg.VARIANTS["timely"]) == ["timely_teller"]


def test_open_source_opens_the_upload_folder_for_an_upload_variant(gui, cfg, monkeypatch):
    seen = {}
    monkeypatch.setattr(gui, "TIMELYTELLER", lambda **kwargs: seen.update(kwargs) or _FakeTeller())

    gui.open_source("/uploads/run-AbCdEfGhIjKlMnOpQrStUv", cfg.VARIANTS["timely"], 1200)

    assert seen == {"search_dir": "/uploads/run-AbCdEfGhIjKlMnOpQrStUv", "screenwidth": 1200}


class _FakeSpatialAnalyser:
    """Stands in for SPATIALANALYSER: one widget from display(), close() for cleanup."""

    def __init__(self, path, **kwargs):
        self.path = path
        self.kwargs = kwargs
        self.closed = False

    def display(self):
        return "spatial"

    def close(self):
        self.closed = True


def _install_spatial_analyser(monkeypatch, gui):
    module = type(sys)(gui.SPATIAL_ANALYSER_MODULE)
    module.SPATIALANALYSER = _FakeSpatialAnalyser
    monkeypatch.setitem(sys.modules, gui.SPATIAL_ANALYSER_MODULE, module)


def test_open_source_opens_the_spatial_analyser_for_the_spatial_variant(gui, cfg, monkeypatch):
    """The spatial variant opens SPATIALANALYSER on the h5, not a PERFECTPREVIEWER."""
    _install_spatial_analyser(monkeypatch, gui)
    monkeypatch.setattr(gui, "PERFECTPREVIEWER", lambda *_a, **_k: pytest.fail("opened previewer"))

    source = gui.open_source("/uploads/run/file.h5", cfg.VARIANTS["spatial"], 1200)

    assert isinstance(source, _FakeSpatialAnalyser)
    assert source.path == "/uploads/run/file.h5"
    assert source.kwargs == {"screenwidth": 1200}


def test_open_source_names_the_needed_release_when_spatial_analyser_is_missing(
    gui, cfg, monkeypatch
):
    """An insitu_analyser older than the spatial analyser says which release is needed."""
    monkeypatch.setitem(sys.modules, gui.SPATIAL_ANALYSER_MODULE, None)

    with pytest.raises(ModuleNotFoundError, match=gui.SPATIAL_ANALYSER_MIN_VERSION):
        gui.open_source("/uploads/run/file.h5", cfg.VARIANTS["spatial"], 1200)


def test_build_sections_of_the_spatial_variant_shows_the_analyser(gui, cfg):
    assert gui.build_sections(
        _FakeSpatialAnalyser("/uploads/run/file.h5"), cfg.VARIANTS["spatial"]
    ) == ["spatial"]


def test_dispose_closes_a_source_with_close(gui, monkeypatch):
    closed = []
    source = _FakeSpatialAnalyser("/uploads/run/file.h5")
    source.close = lambda: closed.append("source")
    monkeypatch.setattr(gui.plt, "close", lambda which: closed.append("figures"))

    session = gui.Session()
    session.source = source
    session.dispose()

    assert closed == ["source", "figures"]


class _FakeVideoGui:
    """Stands in for VIDEOVISUALIZERGUI: one widget from display(), stop() for a running render."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.stopped = False

    def display(self):
        return "video_visualizer"

    def stop(self):
        self.stopped = True


class _FakeVideoGuiWithCameras(_FakeVideoGui):
    """VIDEOVISUALIZERGUI from insitu_analyser v0.2.32 on, which takes camera_folders."""

    def __init__(self, search_dir, camera_folders=None):
        super().__init__(search_dir=search_dir, camera_folders=camera_folders)


class _FakeVideoGuiBeforeCameras(_FakeVideoGui):
    """VIDEOVISUALIZERGUI before v0.2.32: search_dir only."""

    def __init__(self, search_dir):
        super().__init__(search_dir=search_dir)


def _install_video_gui(monkeypatch, gui, cfg, gui_class, env=None):
    """Make gui_class the video GUI and set exactly the camera variables in env."""
    module = type(sys)(gui.VIDEO_GUI_MODULE)
    module.VIDEOVISUALIZERGUI = gui_class
    monkeypatch.setitem(sys.modules, gui.VIDEO_GUI_MODULE, module)
    for env_name in cfg.CAMERA_FOLDER_ENV.values():
        monkeypatch.delenv(env_name, raising=False)
    for env_name, value in (env or {}).items():
        monkeypatch.setenv(env_name, value)


def test_open_source_opens_the_video_gui_for_the_video_variant(gui, cfg, monkeypatch):
    """The video variant hands the upload folder to the video GUI, not to TIMELYTELLER."""
    _install_video_gui(monkeypatch, gui, cfg, _FakeVideoGui)
    monkeypatch.setattr(gui, "TIMELYTELLER", lambda **kwargs: pytest.fail("opened the teller"))

    source = gui.open_source("/uploads/run-AbCdEfGhIjKlMnOpQrStUv", cfg.VARIANTS["video"], 1200)

    assert isinstance(source, _FakeVideoGui)
    assert source.kwargs == {"search_dir": "/uploads/run-AbCdEfGhIjKlMnOpQrStUv"}


def test_camera_folders_from_env_keeps_only_the_set_ones(dm, cfg, monkeypatch):
    monkeypatch.setenv(cfg.CAMERA_FOLDER_ENV["mp4"], " /uploads/videos/Windows_Kamera ")
    monkeypatch.setenv(cfg.CAMERA_FOLDER_ENV["avi"], "")

    assert dm.camera_folders_from_env() == {"mp4": "/uploads/videos/Windows_Kamera"}


def test_open_source_passes_the_configured_camera_folders(gui, cfg, monkeypatch):
    """The camera folders of this Oasis reach the video GUI's fields."""
    env = {
        cfg.CAMERA_FOLDER_ENV["mp4"]: "/uploads/videos/Windows_Kamera",
        cfg.CAMERA_FOLDER_ENV["avi"]: "/uploads/videos/ThorCam",
    }
    _install_video_gui(monkeypatch, gui, cfg, _FakeVideoGuiWithCameras, env)

    source = gui.open_source("/uploads/run-AbCdEfGhIjKlMnOpQrStUv", cfg.VARIANTS["video"], 1200)

    assert source.kwargs["camera_folders"] == {
        "mp4": "/uploads/videos/Windows_Kamera",
        "avi": "/uploads/videos/ThorCam",
    }


def test_open_source_passes_no_camera_folders_when_none_are_configured(gui, cfg, monkeypatch):
    _install_video_gui(monkeypatch, gui, cfg, _FakeVideoGuiWithCameras)

    source = gui.open_source("/uploads/run-AbCdEfGhIjKlMnOpQrStUv", cfg.VARIANTS["video"], 1200)

    assert source.kwargs["camera_folders"] is None


def test_open_source_leaves_camera_folders_out_for_an_older_video_gui(gui, cfg, monkeypatch):
    """An insitu_analyser before v0.2.32 has no camera_folders argument and still opens."""
    env = {cfg.CAMERA_FOLDER_ENV["mp4"]: "/uploads/videos/Windows_Kamera"}
    _install_video_gui(monkeypatch, gui, cfg, _FakeVideoGuiBeforeCameras, env)

    source = gui.open_source("/uploads/run-AbCdEfGhIjKlMnOpQrStUv", cfg.VARIANTS["video"], 1200)

    assert source.kwargs == {"search_dir": "/uploads/run-AbCdEfGhIjKlMnOpQrStUv"}


def test_open_source_names_the_needed_release_when_the_video_gui_is_missing(gui, cfg, monkeypatch):
    """An insitu_analyser older than the video GUI says which release is needed."""
    monkeypatch.setitem(sys.modules, gui.VIDEO_GUI_MODULE, None)

    with pytest.raises(ModuleNotFoundError, match=gui.VIDEO_GUI_MIN_VERSION):
        gui.open_source("/uploads/run-AbCdEfGhIjKlMnOpQrStUv", cfg.VARIANTS["video"], 1200)


def test_open_source_keeps_the_message_of_a_missing_video_dependency(gui, cfg, monkeypatch):
    """A dependency of the video GUI that is missing (cv2) is not blamed on insitu_analyser."""
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == gui.VIDEO_GUI_MODULE:
            raise ModuleNotFoundError("No module named 'cv2'", name="cv2")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    with pytest.raises(ModuleNotFoundError, match="cv2"):
        gui.open_source("/uploads/run-AbCdEfGhIjKlMnOpQrStUv", cfg.VARIANTS["video"], 1200)


def test_build_sections_of_the_video_variant_shows_the_video_gui(gui, cfg):
    assert gui.build_sections(_FakeVideoGui(), cfg.VARIANTS["video"]) == ["video_visualizer"]


def test_dispose_stops_a_running_render_before_closing(gui, monkeypatch):
    """A new selection must not close the figures of a video still rendering in its thread."""
    order = []
    source = _FakeVideoGui()
    source.stop = lambda: order.append("stop")
    monkeypatch.setattr(gui.plt, "close", lambda which: order.append("close"))

    session = gui.Session()
    session.source = source
    session.dispose()

    assert order == ["stop", "close"]


def test_dispose_of_a_source_without_stop_just_closes(gui, monkeypatch):
    closed = []
    monkeypatch.setattr(gui.plt, "close", lambda which: closed.append(which))

    session = gui.Session()
    session.source = _FakeTeller()
    session.dispose()

    assert closed == ["all"]


def test_open_source_opens_one_file_for_a_measurement_variant(gui, cfg, monkeypatch):
    seen = {}

    def _previewer(path, **kwargs):
        seen.update(path=path, **kwargs)
        return _FakePreviewer()

    monkeypatch.setattr(gui, "PERFECTPREVIEWER", _previewer)

    gui.open_source("/uploads/run/file.h5", cfg.VARIANTS["giwaxs"], 1200)

    assert seen == {
        "path": "/uploads/run/file.h5",
        "screenwidth": 1200,
        "initialize_overview": False,
    }


def test_an_upload_variant_hands_no_file_on(gui, cfg, monkeypatch):
    """It opened a whole folder, so it must not overwrite the file a linked notebook reads."""
    stored = []
    monkeypatch.setattr(gui.data_manager, "store_for_linked_notebooks", lambda *a: stored.append(a))

    assert gui.handover_row("/uploads/run", "someone", 1200, cfg.VARIANTS["timely"]) is None
    assert stored == []


def test_a_measurement_variant_stores_its_file_and_returns_the_links(gui, cfg, monkeypatch):
    stored = []
    monkeypatch.setattr(gui.data_manager, "store_for_linked_notebooks", lambda *a: stored.append(a))
    monkeypatch.setattr(
        gui,
        "build_link_row",
        lambda path, user, exclude, screenwidth=None: f"links for {path} without {exclude}",
    )

    row = gui.handover_row("/uploads/run/file.h5", "someone", 1200, cfg.VARIANTS["main"])

    assert row == "links for /uploads/run/file.h5 without heatmap_analysis"
    assert stored == [("/uploads/run/file.h5", 1200)]


def test_overview_widgets_passes_the_variant_flags_through(gui, cfg, monkeypatch):
    seen = {}

    class _Recording(_FakePreviewer):
        def display_widgets(self, xrd=True, optical=False):
            seen.update(xrd=xrd, optical=optical)
            return super().display_widgets(xrd=xrd, optical=optical)

    gui.overview_widgets(_Recording(), cfg.VARIANTS["main"])

    assert seen == {"xrd": True, "optical": True}


# ---------------------------------------------------------------------------
# 6.12: per-link handover, exact sample match, errors while opening
# ---------------------------------------------------------------------------
def test_the_file_travels_in_the_link_not_only_in_the_shared_store(dm):
    url = dm.with_handover("/north/x/timely_teller.ipynb", "/uploads/run one/file.h5", 1200)
    assert url.startswith("/north/x/timely_teller.ipynb?")
    assert "h5=" in url and "w=1200" in url and " " not in url


def test_a_notebook_opened_from_a_link_reads_that_links_file_not_the_store(
    dm, monkeypatch, tmp_path
):
    from_link, from_store = tmp_path / "tab_a.h5", tmp_path / "tab_b.h5"
    from_link.write_bytes(b"")
    from_store.write_bytes(b"")
    monkeypatch.setenv("QUERY_STRING", f"h5={from_link}&w=900")
    monkeypatch.setattr(dm, "_read_stored", lambda _name: str(from_store))
    assert dm.get_stored_h5_path() == str(from_link)
    assert dm.get_stored_screenwidth() == 900


def test_without_a_query_string_the_store_is_still_used(dm, monkeypatch, tmp_path):
    stored = tmp_path / "run.h5"
    stored.write_bytes(b"")
    monkeypatch.delenv("QUERY_STRING", raising=False)
    monkeypatch.setattr(dm, "_read_stored", lambda _name: str(stored))
    assert dm.get_stored_h5_path() == str(stored)


def test_preselect_prefers_the_exact_sample_over_a_prefix_of_it(dm, gui, monkeypatch):
    monkeypatch.setattr(
        dm, "get_stored_h5_path", lambda: "/uploads/x-AbCdEfGhIjKlMnOpQrStUv/run.h5"
    )
    monkeypatch.setattr(dm, "get_stored_screenwidth", lambda: None)
    monkeypatch.setattr(dm, "upload_id_from_path", lambda path: "up")
    monkeypatch.setattr(dm, "sample_name_in_h5", lambda path: "HZB_X_10")
    uploads, samples, measurements = _Select(), _Select(), _Select()
    uploads.options = [("run", "up")]
    # setting the upload fills the sample column, as the observers do in the app
    samples.options = ["HZB_X_1 [first]", "HZB_X_10 [tenth]"]
    gui.preselect_from_store(uploads, samples, measurements, _IntText())
    assert samples.value == "HZB_X_10 [tenth]"


def test_a_linked_page_survives_changing_the_preselected_sample(dm, gui, monkeypatch):
    """The preselect opens a file, and that file's Session closes every widget made after it.

    Run before the page was built, it closed the page's own root with the next selection and
    the linked notebook went blank (issue #283).
    """
    import ipywidgets as widgets

    stored = "/uploads/up/run1.h5"
    monkeypatch.setattr(dm, "get_current_user", lambda: "tester")
    monkeypatch.setattr(dm, "list_uploads_with_measurements", lambda *_a: [("run", "up")])
    monkeypatch.setattr(dm, "list_samples_in_upload", lambda *_a: ["---", "HZB_A [a]", "HZB_B [b]"])
    monkeypatch.setattr(
        dm,
        "list_h5_measurements",
        lambda _url, _token, sample, _upload: (
            [("run1", stored)] if sample.startswith("HZB_A") else [("run2", "/uploads/up/b.h5")]
        ),
    )
    monkeypatch.setattr(dm, "get_stored_h5_path", lambda: stored)
    monkeypatch.setattr(dm, "get_stored_screenwidth", lambda: None)
    monkeypatch.setattr(dm, "upload_id_from_path", lambda _path: "up")
    monkeypatch.setattr(dm, "sample_name_in_h5", lambda _path: "HZB_A")
    monkeypatch.setattr(gui, "open_source", lambda *_a: object())
    monkeypatch.setattr(gui, "build_sections", lambda *_a: [widgets.Label("section")])
    monkeypatch.setattr(gui, "handover_row", lambda *_a: None)
    monkeypatch.setattr(gui, "manual_panel", lambda _file: widgets.HTML("manual"))

    ui = gui.build_ui("url", "token", gui.config.VARIANTS["giwaxs"])
    selector_row = ui.children[2]
    samples = selector_row.children[2]
    assert samples.value == "HZB_A [a]"  # the handed over file was preselected

    samples.value = "HZB_B [b]"

    for widget in (ui, selector_row, samples):
        assert widget.comm is not None, "changing the sample closed the page itself"
