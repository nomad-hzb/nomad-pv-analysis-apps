import os

from hysprint_utils import north


def _cwd(monkeypatch, path):
    monkeypatch.setattr(os, "getcwd", lambda: path)


def test_unpacked_repo(monkeypatch):
    _cwd(monkeypatch, "/home/jovyan/uploads/up123/apps/Global_analyzer")
    assert north.get_upload_id() == "up123"
    assert north.get_uploads_path() == "uploads/up123/apps"


def test_git_cloned_repo_keeps_the_repo_folder(monkeypatch):
    """The fixed-depth walk used to return 'nomad-pv-analysis-apps' as the upload id."""
    _cwd(monkeypatch, "/home/jovyan/uploads/up123/nomad-pv-analysis-apps/apps/Global_analyzer")
    assert north.get_upload_id() == "up123"
    assert north.get_uploads_path() == "uploads/up123/nomad-pv-analysis-apps/apps"


def test_upload_named_uploads_does_not_shadow_the_mount(monkeypatch):
    _cwd(monkeypatch, "/home/jovyan/uploads/uploads/apps/Global_analyzer")
    assert north.get_upload_id() == "uploads"
    assert north.get_uploads_path() == "uploads/uploads/apps"


def test_windows_separators(monkeypatch):
    _cwd(monkeypatch, r"C:\home\jovyan\uploads\up123\apps\Global_analyzer")
    assert north.get_uploads_path() == "uploads/up123/apps"


def test_outside_an_uploads_mount_falls_back(monkeypatch):
    _cwd(monkeypatch, "/work/repo/apps/Global_analyzer")
    assert north.get_upload_id() == "repo"
    assert north.get_uploads_path() == "uploads/repo/apps"


def test_get_current_user(monkeypatch):
    monkeypatch.delenv("NOMAD_CLIENT_USER", raising=False)
    assert north.get_current_user() == ""
    monkeypatch.setenv("NOMAD_CLIENT_USER", "jdoe")
    assert north.get_current_user() == "jdoe"


def test_nomad_2_projects_mount(monkeypatch):
    """NOMAD 2 mounts uploads at /home/jovyan/projects/<bare upload id>."""
    _cwd(monkeypatch, "/home/jovyan/projects/ne_Y0arITbmweei7SZW5ug/nomad-pv-analysis-apps/apps/X")
    assert north.get_upload_id() == "ne_Y0arITbmweei7SZW5ug"
    assert north.get_uploads_path() == "projects/ne_Y0arITbmweei7SZW5ug/nomad-pv-analysis-apps/apps"
    assert north.get_mount_dir_name() == "projects"


def test_mount_dir_name_is_uploads_on_nomad_1_and_outside_any_mount(monkeypatch):
    _cwd(monkeypatch, "/home/jovyan/uploads/up123/apps/X")
    assert north.get_mount_dir_name() == "uploads"
    _cwd(monkeypatch, "/work/repo/apps/X")
    assert north.get_mount_dir_name() == "uploads"


def test_upload_named_projects_does_not_shadow_the_mount(monkeypatch):
    _cwd(monkeypatch, "/home/jovyan/uploads/projects/apps/X")
    assert north.get_uploads_path() == "uploads/projects/apps"


def test_voila_tool_path_takes_the_hub_base_url(monkeypatch):
    monkeypatch.setenv("JUPYTERHUB_BASE_URL", "/backend/north/")
    assert north.voila_tool_path("jdoe") == "/backend/north/user/jdoe/voila/voila/render"
    assert north.voila_tool_path("jdoe", "lab/tree") == "/backend/north/user/jdoe/voila/lab/tree"


def test_voila_tool_path_falls_back_to_the_oasis_path(monkeypatch):
    from hysprint_utils import config

    monkeypatch.delenv("JUPYTERHUB_BASE_URL", raising=False)
    monkeypatch.setattr(config, "API_ENDPOINT", "/nomad-oasis/api/v1")
    assert north.voila_tool_path("jdoe") == "/nomad-oasis/north/user/jdoe/voila/voila/render"


def test_north_base_path_of_a_hub_at_the_server_root(monkeypatch):
    monkeypatch.setenv("JUPYTERHUB_BASE_URL", "/")
    assert north.north_base_path() == ""
    assert north.voila_tool_path("jdoe") == "/user/jdoe/voila/voila/render"
