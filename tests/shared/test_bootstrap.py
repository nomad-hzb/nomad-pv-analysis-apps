"""bootstrap.py: the shared-install marker, the proxy log line and the tracked-tags install.

The module runs its install steps at import time, so the functions are loaded from the
source up to that tail instead of importing it.
"""

import importlib.metadata
import json
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

BOOTSTRAP = Path(__file__).resolve().parents[2] / "bootstrap.py"


class _Namespace:
    """The module's globals as plain attributes, so monkeypatch reaches them.

    The globals dict itself is the instance __dict__: get, set and delete all act on it, and
    monkeypatch sees and restores the original values (pytest 9.2 no longer goes through a
    custom __getattr__ to find them, and then deleted the attribute on undo)."""

    def __init__(self, namespace):
        self.__dict__ = namespace


@pytest.fixture
def bs(tmp_path, monkeypatch):
    source = BOOTSTRAP.read_text(encoding="utf-8").split("_local_config = _load_local_config()")[0]
    namespace = {"__file__": str(BOOTSTRAP), "__name__": "bootstrap_under_test"}
    exec(compile(source, str(BOOTSTRAP), "exec"), namespace)  # noqa: S102
    monkeypatch.setattr(namespace["tempfile"], "gettempdir", lambda: str(tmp_path))
    namespace["REPO_ROOT"] = tmp_path
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (tmp_path / "shared" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    return _Namespace(namespace)


def test_shared_install_runs_once_then_is_skipped(bs, monkeypatch):
    calls = []
    monkeypatch.setattr(bs, "_pip_install", lambda target: calls.append(target) or (0, ""))
    bs._install_shared()
    bs._install_shared()
    assert len(calls) == 1


def test_shared_install_reruns_when_its_dependencies_change(bs, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(bs, "_pip_install", lambda target: calls.append(target) or (0, ""))
    bs._install_shared()
    (tmp_path / "shared" / "pyproject.toml").write_text(
        '[project]\ndependencies = ["requests"]\n', encoding="utf-8"
    )
    bs._install_shared()
    assert len(calls) == 2


def test_shared_install_is_skipped_after_a_source_edit_or_branch_switch(bs, monkeypatch, tmp_path):
    """The kernel imports shared/ from sys.path, so only the dependencies need pip (N5)."""
    calls = []
    monkeypatch.setattr(bs, "_pip_install", lambda target: calls.append(target) or (0, ""))
    bs._install_shared()
    (tmp_path / "shared" / "mod.py").write_text("x = 2\n", encoding="utf-8")
    (tmp_path / "shared" / "new_module.py").write_text("y = 1\n", encoding="utf-8")
    bs._install_shared()
    assert len(calls) == 1


def test_failed_shared_install_writes_no_marker(bs, monkeypatch):
    calls = []
    monkeypatch.setattr(bs, "_pip_install", lambda target: calls.append(target) or (1, "boom"))
    monkeypatch.setattr(bs.importlib.util, "find_spec", lambda name: object())
    bs._install_shared()
    bs._install_shared()
    assert len(calls) == 2


def test_marker_hit_still_puts_shared_on_sys_path(bs, monkeypatch, tmp_path):
    monkeypatch.setattr(bs, "_pip_install", lambda target: (0, ""))
    bs._install_shared()
    monkeypatch.setattr(bs.sys, "path", [p for p in bs.sys.path if p != str(tmp_path / "shared")])
    bs._install_shared()
    assert bs.sys.path[0] == str(tmp_path / "shared")


def test_http_proxy_only_does_not_raise(bs, monkeypatch, caplog):
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HYSPRINT_URL_BASE", "https://other.example.org")
    with caplog.at_level(logging.INFO):
        bs._apply_proxy_env({"HTTP_PROXY": "http://proxy.example.org:3128"})
    assert "http://proxy.example.org:3128" in caplog.text


# =============================================================================
# Tracked tags: _newest_tag, _installed_tag, _read_track_tags, _install_tracked_tags
# =============================================================================

URL = "https://git.example.org/insitu_analyser.git"


def _ls_remote(monkeypatch, bs, tags, returncode=0, stderr=""):
    """Answer `git ls-remote --tags --refs` with *tags*; returns the recorded calls."""
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        stdout = "".join(f"{n:040x}\trefs/tags/{tag}\n" for n, tag in enumerate(tags))
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(bs.subprocess, "run", run)
    return calls


@pytest.mark.parametrize("series", ["", "v0.2"])
def test_newest_tag_orders_numerically(bs, monkeypatch, series):
    _ls_remote(monkeypatch, bs, ["v0.2.9", "v0.2.10", "v0.2.2"])
    assert bs._newest_tag(URL, series) == "v0.2.10"


def test_newest_tag_without_series_picks_the_newest_line(bs, monkeypatch):
    _ls_remote(monkeypatch, bs, ["v0.1.65", "v0.2.18", "v0.3.0", "v0.2.20"])
    assert bs._newest_tag(URL) == "v0.3.0"


def test_newest_tag_ignores_other_series_and_non_release_tags(bs, monkeypatch):
    _ls_remote(monkeypatch, bs, ["v0.2.1", "v0.3.0", "v0.2", "v0.2.0-rc1", "v0.20.1", "latest"])
    assert bs._newest_tag(URL, "v0.2") == "v0.2.1"


def test_newest_tag_without_series_ignores_non_release_tags(bs, monkeypatch):
    _ls_remote(monkeypatch, bs, ["v0.2.1", "v0.3.0-rc1", "release-9", "0.9.0", "latest"])
    assert bs._newest_tag(URL) == "v0.2.1"


@pytest.mark.parametrize("series", ["", "v0.4"])
def test_newest_tag_none_without_matching_tag(bs, monkeypatch, series):
    _ls_remote(monkeypatch, bs, ["v0.2.1-rc1", "v0.3.0-rc1", "latest"])
    assert bs._newest_tag(URL, series) is None


def test_newest_tag_four_numbers_is_newer(bs, monkeypatch):
    _ls_remote(monkeypatch, bs, ["v0.2.7", "v0.2.7.1", "v0.2.6.9"])
    assert bs._newest_tag(URL, "v0.2") == "v0.2.7.1"


def test_newest_tag_uses_the_short_timeout(bs, monkeypatch):
    calls = _ls_remote(monkeypatch, bs, ["v0.2.1"])
    bs._newest_tag(URL)
    (args, kwargs) = calls[0]
    assert args == ["git", "ls-remote", "--tags", "--refs", URL]
    assert kwargs["timeout"] == bs.GIT_LS_REMOTE_TIMEOUT_S <= 10


def test_newest_tag_git_error_warns(bs, monkeypatch, caplog):
    _ls_remote(monkeypatch, bs, [], returncode=128, stderr="fatal: unable to access")
    with caplog.at_level(logging.WARNING):
        assert bs._newest_tag(URL) is None
    assert "unable to access" in caplog.text


@pytest.mark.parametrize(
    "error", [OSError("git not found"), subprocess.TimeoutExpired(["git"], 10)]
)
def test_newest_tag_missing_git_or_timeout_warns(bs, monkeypatch, caplog, error):
    def run(*args, **kwargs):
        raise error

    monkeypatch.setattr(bs.subprocess, "run", run)
    with caplog.at_level(logging.WARNING):
        assert bs._newest_tag(URL) is None
    assert "could not list the tags" in caplog.text


def _distributions(monkeypatch, bs, installed):
    """importlib.metadata.distribution answering from {name: direct_url.json text or None}."""

    def distribution(name):
        if name not in installed:
            raise importlib.metadata.PackageNotFoundError(name)
        return SimpleNamespace(read_text=lambda filename: installed[name])

    monkeypatch.setattr(bs.importlib.metadata, "distribution", distribution)


def test_installed_tag_reads_requested_revision(bs, monkeypatch):
    record = {"url": URL, "vcs_info": {"vcs": "git", "requested_revision": "v0.2.18"}}
    _distributions(monkeypatch, bs, {"insitu_analyser": json.dumps(record)})
    assert bs._installed_tag("insitu_analyser") == "v0.2.18"


def test_installed_tag_editable(bs, monkeypatch):
    record = {"url": "file:///d/insitu_analyser", "dir_info": {"editable": True}}
    _distributions(monkeypatch, bs, {"insitu_analyser": json.dumps(record)})
    assert bs._installed_tag("insitu_analyser") == "editable"


def test_installed_tag_none_when_missing_or_not_a_url_install(bs, monkeypatch):
    _distributions(monkeypatch, bs, {})
    assert bs._installed_tag("insitu_analyser") is None
    _distributions(monkeypatch, bs, {"insitu_analyser": None})  # a PyPI install
    assert bs._installed_tag("insitu_analyser") is None


@pytest.mark.parametrize("dist_name", ["insitu_analyser", "insitu-analyser"])
def test_installed_tag_finds_either_spelling(bs, monkeypatch, dist_name):
    record = {"url": URL, "vcs_info": {"vcs": "git", "requested_revision": "v0.2.18"}}
    _distributions(monkeypatch, bs, {dist_name: json.dumps(record)})
    assert bs._installed_tag("insitu_analyser") == "v0.2.18"


def test_read_track_tags(bs, tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        "[project]\nname = 'x'\n\n[tool.hysprint.track-tags]\n"
        f'insitu_analyser = {{ url = "{URL}" }}\n'
        f'other = {{ url = "{URL}", series = "v1.4" }}\n',
        encoding="utf-8",
    )
    assert bs._read_track_tags(pyproject) == {
        "insitu_analyser": {"url": URL},
        "other": {"url": URL, "series": "v1.4"},
    }
    pyproject.write_text("[project]\nname = 'x'\n", encoding="utf-8")
    assert bs._read_track_tags(pyproject) == {}


@pytest.fixture
def app(bs, monkeypatch, tmp_path):
    """An app directory as cwd, with the network-facing helpers recorded instead of run."""
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    monkeypatch.setattr(bs.Path, "cwd", lambda: app_dir)
    state = SimpleNamespace(dir=app_dir, newest={}, installed={}, pip_exit={}, lookups=[], pips=[])

    def newest_tag(url, series=""):
        state.lookups.append((url, series))
        return state.newest.get(url)

    def pip_install(target):
        state.pips.append(target)
        return state.pip_exit.get(target, 0), "pip output"

    monkeypatch.setattr(bs, "_newest_tag", newest_tag)
    monkeypatch.setattr(bs, "_installed_tag", lambda name: state.installed.get(name))
    monkeypatch.setattr(bs, "_pip_install", pip_install)

    def write(entries):
        lines = "".join(f"{name} = {entry}\n" for name, entry in entries.items())
        (app_dir / "pyproject.toml").write_text(
            f"[project]\nname = 'app'\n\n[tool.hysprint.track-tags]\n{lines}", encoding="utf-8"
        )

    state.write = write
    return state


def test_install_tracked_tags_installs_a_newer_tag(bs, app):
    app.write({"insitu_analyser": f'{{ url = "{URL}" }}'})
    app.installed["insitu_analyser"] = "v0.2.18"
    app.newest[URL] = "v0.3.0"
    bs._install_tracked_tags()
    assert app.lookups == [(URL, "")]
    assert app.pips == [f"insitu_analyser @ git+{URL}@v0.3.0"]


def test_install_tracked_tags_passes_the_series(bs, app):
    app.write({"insitu_analyser": f'{{ url = "{URL}", series = "v0.2" }}'})
    app.newest[URL] = "v0.2.18"
    bs._install_tracked_tags()
    assert app.lookups == [(URL, "v0.2")]
    assert app.pips == [f"insitu_analyser @ git+{URL}@v0.2.18"]


def test_install_tracked_tags_up_to_date_does_not_install(bs, app):
    app.write({"insitu_analyser": f'{{ url = "{URL}" }}'})
    app.installed["insitu_analyser"] = app.newest[URL] = "v0.2.18"
    bs._install_tracked_tags()
    assert app.pips == []


def test_install_tracked_tags_leaves_an_editable_install_alone(bs, app):
    app.write({"insitu_analyser": f'{{ url = "{URL}" }}'})
    app.installed["insitu_analyser"] = "editable"
    app.newest[URL] = "v0.3.0"
    bs._install_tracked_tags()
    assert app.lookups == []
    assert app.pips == []


def test_install_tracked_tags_unreachable_remote_keeps_the_installed_version(bs, app, caplog):
    app.write({"insitu_analyser": f'{{ url = "{URL}" }}'})
    app.installed["insitu_analyser"] = "v0.2.18"
    with caplog.at_level(logging.WARNING):
        bs._install_tracked_tags()
    assert app.pips == []
    assert "keeping v0.2.18" in caplog.text


def test_install_tracked_tags_failed_pip_warns_and_continues(bs, app, caplog):
    other_url = "https://git.example.org/other.git"
    app.write({"insitu_analyser": f'{{ url = "{URL}" }}', "other": f'{{ url = "{other_url}" }}'})
    app.newest.update({URL: "v0.3.0", other_url: "v1.0.0"})
    app.pip_exit[f"insitu_analyser @ git+{URL}@v0.3.0"] = 1
    with caplog.at_level(logging.WARNING):
        bs._install_tracked_tags()
    assert app.pips == [f"insitu_analyser @ git+{URL}@v0.3.0", f"other @ git+{other_url}@v1.0.0"]
    assert "could not install insitu_analyser v0.3.0" in caplog.text


def test_install_tracked_tags_skips_an_entry_without_url(bs, app, caplog):
    app.write({"broken": '{ series = "v0.2" }', "insitu_analyser": f'{{ url = "{URL}" }}'})
    app.newest[URL] = "v0.3.0"
    with caplog.at_level(logging.WARNING):
        bs._install_tracked_tags()
    assert app.pips == [f"insitu_analyser @ git+{URL}@v0.3.0"]
    assert "broken has no url" in caplog.text


def test_install_tracked_tags_broken_toml_warns(bs, app, caplog):
    (app.dir / "pyproject.toml").write_text("[tool.hysprint.track-tags\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        bs._install_tracked_tags()
    assert app.lookups == app.pips == []
    assert "could not read [tool.hysprint.track-tags]" in caplog.text


def test_install_tracked_tags_without_table_or_pyproject_does_nothing(bs, app):
    bs._install_tracked_tags()  # no pyproject.toml
    (app.dir / "pyproject.toml").write_text("[project]\nname = 'nmr'\n", encoding="utf-8")
    bs._install_tracked_tags()  # an app without track-tags, e.g. NMR_Analysis
    assert app.lookups == app.pips == []


def test_container_no_proxy_is_kept(bs, monkeypatch):
    for key in ("HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("HYSPRINT_URL_BASE", raising=False)
    monkeypatch.setenv("NO_PROXY", "oasis.example.org,localhost")
    bs._apply_proxy_env({"HTTPS_PROXY": "http://proxy.example.org:3128"})
    assert bs.os.environ["NO_PROXY"] == "oasis.example.org,localhost"
    assert bs.os.environ["HTTPS_PROXY"] == "http://proxy.example.org:3128"


def test_no_proxy_is_built_in(bs, monkeypatch):
    """The proxy is deployment configuration: without one configured, none is applied,
    whichever Oasis is in use (audit X7: no internal proxy address in the public repo)."""
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "HYSPRINT_URL_BASE"):
        monkeypatch.delenv(key, raising=False)
    bs._apply_proxy_env({})
    assert not any(key in bs.os.environ for key in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"))
    assert not hasattr(bs, "HZB_SE_PROXY")


def test_container_proxy_wins_over_the_config_file(bs, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://container.example.org:3128")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    bs._apply_proxy_env({"HTTPS_PROXY": "http://file.example.org:3128"})
    assert bs.os.environ["HTTPS_PROXY"] == "http://container.example.org:3128"


def test_pip_install_has_network_and_overall_timeouts(bs, monkeypatch):
    """An unreachable index must not hold an app start for minutes (audit U2/N5)."""
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(bs.subprocess, "run", run)
    assert bs._pip_install("somepkg") == (0, "")
    (args, kwargs) = calls[0]
    assert args[args.index("--timeout") + 1] == str(bs.PIP_NETWORK_TIMEOUT_S)
    assert args[args.index("--retries") + 1] == str(bs.PIP_RETRIES)
    assert kwargs["timeout"] == bs.PIP_INSTALL_TIMEOUT_S
    assert args[-1] == "somepkg"


def _dist(name, version, from_url=False):
    return SimpleNamespace(
        metadata={"Name": name}, version=version, read_text=lambda _f: "{}" if from_url else None
    )


def test_constraints_keep_installed_packages_and_pin_only_missing_ones(bs, monkeypatch):
    installed = [_dist("NumPy", "2.5.5"), _dist("scikit_learn", "1.8"), _dist("an-app", "1", True)]
    monkeypatch.setattr(bs.importlib.metadata, "distributions", lambda: installed)
    (bs.REPO_ROOT / "constraints.txt").write_text(
        "# note\nscikit-learn==1.9.1\nlmfit==1.3.4  # why\nan_app==9\n", encoding="utf-8"
    )
    assert bs._constraint_lines() == ["NumPy==2.5.5", "scikit_learn==1.8", "lmfit==1.3.4"]


@pytest.mark.parametrize(
    ("first_output", "runs"),
    [
        ("ERROR: ResolutionImpossible: for help", 2),  # the app needs other versions
        ("WARNING: Retrying (Retry(total=0\nERROR: ResolutionImpossible: for help", 1),  # offline
        ("ERROR: something else", 1),
    ],
)
def test_pip_install_drops_the_fixed_versions_only_on_a_conflict(
    bs, monkeypatch, first_output, runs
):
    calls = []

    def run(args, **kwargs):
        calls.append("-c" in args)
        done = len(calls) == 2
        return subprocess.CompletedProcess(args, 0 if done else 1, "", "" if done else first_output)

    monkeypatch.setattr(bs.subprocess, "run", run)
    code, _ = bs._pip_install("somepkg")
    assert calls == [True, False][:runs]
    assert code == (0 if runs == 2 else 1)


def test_a_broken_package_does_not_stop_the_install(bs, monkeypatch, caplog):
    monkeypatch.setattr(bs.importlib.metadata, "distributions", lambda: 1 / 0)
    monkeypatch.setattr(
        bs.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, "", "")
    )
    assert bs._pip_install("somepkg") == (0, "")
    assert "without fixed versions" in caplog.text


def test_pip_install_timeout_is_a_failed_install(bs, monkeypatch):
    def run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(bs.subprocess, "run", run)
    code, output = bs._pip_install("somepkg")
    assert code == 1 and "stopped after" in output and "somepkg" in output


def test_shared_install_timeout_still_starts_the_app(bs, monkeypatch, caplog):
    """A stalled reinstall of shared/ (e.g. after a branch switch, audit N5) ends in the
    existing failure path: warned, shared/ on sys.path, no marker."""

    def run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(bs.subprocess, "run", run)
    monkeypatch.setattr(bs.importlib.util, "find_spec", lambda name: object())
    with caplog.at_level("WARNING"):
        bs._install_shared()
    assert "stopped after" in caplog.text
    assert str(bs.REPO_ROOT / "shared") in bs.sys.path
    assert not bs._shared_install_marker(bs.REPO_ROOT / "shared").exists()


# --- NOMAD_CLIENT_URL: the Oasis that started the NORTH tool ---------------------------------
_OASIS_KEYS = ("HYSPRINT_URL_BASE", "HYSPRINT_API_ENDPOINT", "NOMAD_CLIENT_URL")


@pytest.fixture
def client_env(monkeypatch):
    for key in (*_OASIS_KEYS, "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"):
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def test_nomad_client_url_fills_in_url_base_and_endpoint(bs, client_env):
    client_env.setenv("NOMAD_CLIENT_URL", "http://172.17.0.1:8000/nomad-oasis/api")
    bs._apply_nomad_client_url()
    assert bs.os.environ["HYSPRINT_URL_BASE"] == "http://172.17.0.1:8000"
    assert bs.os.environ["HYSPRINT_API_ENDPOINT"] == "/nomad-oasis/api/v1"


@pytest.mark.parametrize(
    "path", ["/nomad-oasis/api/v1", "/nomad-oasis/api/v1/", "/nomad-oasis/api/"]
)
def test_nomad_client_url_v1_is_added_once(bs, client_env, path):
    client_env.setenv("NOMAD_CLIENT_URL", f"https://oasis.example.org{path}")
    bs._apply_nomad_client_url()
    assert bs.os.environ["HYSPRINT_URL_BASE"] == "https://oasis.example.org"
    assert bs.os.environ["HYSPRINT_API_ENDPOINT"] == "/nomad-oasis/api/v1"


def test_explicit_url_base_wins_over_nomad_client_url(bs, client_env):
    client_env.setenv("NOMAD_CLIENT_URL", "http://172.17.0.1:8000/nomad-oasis/api")
    bs._apply_config_env({"HYSPRINT_URL_BASE": "https://nomad-ce-ame.helmholtz-berlin.de"})
    bs._apply_nomad_client_url()
    assert bs.os.environ["HYSPRINT_URL_BASE"] == "https://nomad-ce-ame.helmholtz-berlin.de"
    assert "HYSPRINT_API_ENDPOINT" not in bs.os.environ


def test_explicit_endpoint_is_kept(bs, client_env):
    client_env.setenv("NOMAD_CLIENT_URL", "https://oasis.example.org/nomad-oasis/api")
    client_env.setenv("HYSPRINT_API_ENDPOINT", "/other/api/v1")
    bs._apply_nomad_client_url()
    assert bs.os.environ["HYSPRINT_URL_BASE"] == "https://oasis.example.org"
    assert bs.os.environ["HYSPRINT_API_ENDPOINT"] == "/other/api/v1"


def test_without_nomad_client_url_nothing_is_set(bs, client_env):
    bs._apply_nomad_client_url()
    assert not any(key in bs.os.environ for key in _OASIS_KEYS)


@pytest.mark.parametrize(
    "value", ["   ", "not a url", "ftp://oasis.example.org/api", "/nomad-oasis/api"]
)
def test_unusable_nomad_client_url_is_ignored(bs, client_env, caplog, value):
    client_env.setenv("NOMAD_CLIENT_URL", value)
    with caplog.at_level(logging.WARNING):
        bs._apply_nomad_client_url()
    assert "HYSPRINT_URL_BASE" not in bs.os.environ
    assert "HYSPRINT_API_ENDPOINT" not in bs.os.environ
    if value.strip():
        assert "NOMAD_CLIENT_URL" in caplog.text


def test_host_only_nomad_client_url_keeps_the_default_endpoint(bs, client_env):
    client_env.setenv("NOMAD_CLIENT_URL", "https://oasis.example.org")
    bs._apply_nomad_client_url()
    assert bs.os.environ["HYSPRINT_URL_BASE"] == "https://oasis.example.org"
    assert "HYSPRINT_API_ENDPOINT" not in bs.os.environ


def test_oasis_from_nomad_client_url_gets_no_proxy(bs, client_env):
    client_env.setenv("NOMAD_CLIENT_URL", "http://172.17.0.1:8000/nomad-oasis/api")
    bs._apply_nomad_client_url()
    bs._apply_proxy_env({})
    assert "HTTP_PROXY" not in bs.os.environ
    assert "HTTPS_PROXY" not in bs.os.environ


@pytest.mark.parametrize("host", ["0.0.0.0", "[::]"])  # noqa: S104 - a URL in a test
def test_unspecified_host_keeps_the_default_oasis(bs, client_env, host):
    # What HZB SE actually sets (checked 2026-11-11): must behave as if it were unset.
    client_env.setenv("NOMAD_CLIENT_URL", f"http://{host}/nomad-oasis/api")
    bs._apply_nomad_client_url()
    bs._apply_proxy_env({})
    assert "HYSPRINT_URL_BASE" not in bs.os.environ
    assert "HYSPRINT_API_ENDPOINT" not in bs.os.environ
    assert "HTTPS_PROXY" not in bs.os.environ
