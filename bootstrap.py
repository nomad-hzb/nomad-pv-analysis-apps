"""Bootstrap run at the top of every app notebook, before any app import.

Applies this deployment's environment (Oasis URL, outbound proxy, per-app
overrides), then installs hysprint_utils from shared/. The ordering is not
cosmetic: hysprint_utils.config reads HYSPRINT_URL_BASE at import time, and
pip reaches PyPI for build dependencies, so both need the environment in
place before they run.

Overrides are opt-in: a deployment gets nothing it did not ask for, the
outbound proxy included. A proxy comes from the container (for NORTH, the
tool definition on the Oasis) or from oasis_local_config.py, never from this
repository. A deployment that needs overrides creates
oasis_local_config.py next to this file (gitignored, same pattern as
nomad_secrets.py) assigning plain uppercase strings:

    HYSPRINT_URL_BASE = "https://nomad-ce-ame.helmholtz-berlin.de"
    HTTP_PROXY = "http://proxy.example.org:3128"

Every uppercase string it defines is exported as an environment variable of
the same name, so a new override needs no change here. Variables already
set at the container level always win - this file never overwrites them.
See DEPLOYMENT.md for the recognised names and a worked example.

Inside NORTH no override is needed to find the Oasis: NOMAD sets
NOMAD_CLIENT_URL (e.g. https://<oasis>/nomad-oasis/api) in every tool,
together with a NOMAD_CLIENT_ACCESS_TOKEN valid for that same Oasis. When
neither the container nor oasis_local_config.py sets HYSPRINT_URL_BASE, it
is taken from there (and HYSPRINT_API_ENDPOINT, if also unset, from its
path). Precedence: container variable > oasis_local_config.py >
NOMAD_CLIENT_URL > the HZB SE default in hysprint_utils.config.

Notebooks invoke this via a fixed 2-line cell 0 (cwd is always the
notebook's own directory under Voila, regardless of the upload session
hash, so the relative path here is invariant):

    import runpy
    _ = runpy.run_path("../../bootstrap.py")
"""

import builtins
import contextlib
import hashlib
import importlib
import importlib.metadata
import importlib.util
import io
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent


PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")


def _load_local_config() -> dict[str, str]:
    """Return the uppercase string assignments in oasis_local_config.py, if any."""
    config_path = REPO_ROOT / "oasis_local_config.py"
    if not config_path.exists():
        return {}

    namespace: dict = {}
    exec(config_path.read_text(encoding="utf-8"), namespace)  # noqa: S102
    config = {
        key: value for key, value in namespace.items() if key.isupper() and isinstance(value, str)
    }
    logger.info("Loaded %d override(s) from %s", len(config), config_path)
    return config


def _apply_config_env(config: dict[str, str]) -> None:
    """Export every non-proxy override that the container has not already set.

    Membership, not truthiness: an override deliberately set to "" (the way
    App_dashboard's Projects cards are opted out of) has to survive as an
    empty string rather than being skipped as falsy.
    """
    for key, value in config.items():
        if key in PROXY_KEYS or key in os.environ:
            continue
        os.environ[key] = value


def _apply_nomad_client_url() -> None:
    """Point the apps at the Oasis that started this NORTH tool, unless told otherwise.

    Runs after _apply_config_env, so an explicit HYSPRINT_URL_BASE (container or
    oasis_local_config.py) always wins. Without this, an Oasis other than HZB SE with no
    override sent its tool token to HZB SE (rejected).
    """
    if os.environ.get("HYSPRINT_URL_BASE"):
        return
    client_url = os.environ.get("NOMAD_CLIENT_URL", "").strip()
    if not client_url:
        return
    parsed = urlsplit(client_url)
    # HZB SE sets NOMAD_CLIENT_URL=http://0.0.0.0/nomad-oasis/api: the address NOMAD listens on,
    # not one a client can call. An unspecified host says nothing about the Oasis, so it falls
    # back to the default as before.
    unspecified = (None, "", "0.0.0.0", "::")  # noqa: S104 - compared against, never bound
    if parsed.scheme not in ("http", "https") or parsed.hostname in unspecified:
        logger.warning("Ignoring unusable NOMAD_CLIENT_URL %r", client_url)
        return

    os.environ["HYSPRINT_URL_BASE"] = f"{parsed.scheme}://{parsed.netloc}"
    path = parsed.path.rstrip("/")
    if path and not os.environ.get("HYSPRINT_API_ENDPOINT"):
        os.environ["HYSPRINT_API_ENDPOINT"] = path if path.endswith("/v1") else f"{path}/v1"
    logger.info(
        "Oasis from NOMAD_CLIENT_URL: %s%s",
        os.environ["HYSPRINT_URL_BASE"],
        os.environ.get("HYSPRINT_API_ENDPOINT", ""),
    )


def _apply_proxy_env(config: dict[str, str]) -> None:
    """Export the proxy from oasis_local_config.py, unless the container already sets one.

    There is no built-in proxy: a deployment behind one (HZB SE, CE-AME) sets it in the
    container environment (the NORTH tool definition) or in oasis_local_config.py.
    """
    if os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY"):
        return

    http_proxy = config.get("HTTP_PROXY")
    https_proxy = config.get("HTTPS_PROXY")
    if not (http_proxy or https_proxy):
        return

    if http_proxy:
        os.environ["HTTP_PROXY"] = http_proxy
    if https_proxy:
        os.environ["HTTPS_PROXY"] = https_proxy

    # Container variables win, as for every other setting: a NO_PROXY the container already
    # sets is kept, not overwritten.
    no_proxy = os.environ.get("NO_PROXY") or config.get("NO_PROXY")
    if no_proxy is None:
        # Loopback only. The Oasis host is deliberately NOT excluded: a
        # container that needs a proxy at all usually has no direct route to
        # anything, in-house hosts included - CE-AME answers a direct call to
        # its own Oasis with "Errno 113 No route to host". A deployment whose
        # Oasis really is directly reachable sets NO_PROXY explicitly.
        no_proxy = "localhost,127.0.0.1"
    os.environ["NO_PROXY"] = no_proxy

    logger.info(
        "Applied local proxy configuration: %s",
        os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY"),
    )


def _apply_usage_log_dir() -> None:
    """Send every app's usage logs to one folder, shared/log/ in this checkout (see
    hysprint_utils.usage_tracking), unless the container or oasis_local_config.py already
    set HYSPRINT_USAGE_LOG_DIR. Without this, an installed copy of hysprint_utils would
    log next to itself, wherever pip put it."""
    os.environ.setdefault("HYSPRINT_USAGE_LOG_DIR", str(REPO_ROOT / "shared" / "log"))


def _build_isolation_args() -> list[str]:
    """Skip pip's build isolation whenever hatchling is already installed.

    With isolation on, pip downloads the build backend from PyPI into a
    throwaway environment on every install, even when the kernel already has
    it. A container with no route to PyPI then fails to build shared/ at all
    ("Network is unreachable ... No matching distribution found for
    hatchling"), which is how an Oasis update that cut outbound access took
    every app down. Building against the local hatchling needs no network as
    long as the runtime dependencies are already present.
    """
    if importlib.util.find_spec("hatchling") is not None:
        return ["--no-build-isolation"]
    return []


# pip's own defaults (15 s per connection, 5 retries) let an unreachable proxy or index hold
# an app start for minutes per package; PIP_INSTALL_TIMEOUT_S caps the whole install, which
# can legitimately take a few minutes for a fresh container.
PIP_NETWORK_TIMEOUT_S = 10
PIP_RETRIES = 1
PIP_INSTALL_TIMEOUT_S = 600


def _normalized(name: str) -> str:
    """A distribution name as pip compares it (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _constraint_lines() -> list[str]:
    """Versions pip has to keep to: every installed package stays at its version, and a package
    that is not installed yet comes in the version constraints.txt names.

    So an app that brings a new dependency cannot change what NOMAD or another app runs on.
    Packages installed from a folder or a git URL are left out: the apps themselves, shared/ and
    the tracked tags change version on purpose."""
    installed = set()
    lines = []
    for dist in importlib.metadata.distributions():
        name, version = dist.metadata["Name"], dist.version
        if not name or not version or _normalized(name) in installed:
            continue
        installed.add(_normalized(name))
        if dist.read_text("direct_url.json") is None:
            lines.append(f"{name}=={version}")
    listed = REPO_ROOT / "constraints.txt"
    if listed.is_file():
        for line in listed.read_text(encoding="utf-8").splitlines():
            pin = line.partition("#")[0].strip()
            if pin and _normalized(pin.partition("==")[0]) not in installed:
                lines.append(pin)
    return lines


def _pip_install(target: Path | str) -> tuple[int, str]:
    """Install target within _constraint_lines, returning pip's exit code and output.

    If no set of versions fits them, it is installed without them, as a warning says: an app that
    needs a newer package still starts. pip reports an unreachable index as the same conflict, but
    then it has also warned about a connection it retried; a second run would only wait again."""
    try:
        constraints = "\n".join(_constraint_lines())
    except Exception as error:  # noqa: BLE001 - a broken package must not stop the app
        logger.warning("installing %s without fixed versions: %s", target, error)
        constraints = ""
    with tempfile.TemporaryDirectory(prefix="hysprint-bootstrap-") as folder:
        path = Path(folder) / "constraints.txt"
        path.write_text(constraints, encoding="utf-8")
        returncode, output = _run_pip_install(target, ["-c", str(path)])
    if returncode == 0 or "ResolutionImpossible" not in output or "Retrying (" in output:
        return returncode, output
    logger.warning("%s does not fit the fixed versions; installing without them", target)
    return _run_pip_install(target)


def _run_pip_install(target: Path | str, extra_args: list[str] | None = None) -> tuple[int, str]:
    """Install target (a directory or a requirement string), returning pip's exit code and
    its combined output. An install that runs past PIP_INSTALL_TIMEOUT_S is stopped and
    reported as failed (exit code 1), which every caller already handles.

    Captured, not inherited: this runs as cell 0 of a Voila app, where anything
    pip writes to stdout/stderr is rendered into the app's own UI. Callers
    decide what to surface; a successful install has nothing an app user needs
    to see.
    """
    try:
        result = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "-q",
                "--disable-pip-version-check",
                "--timeout",
                str(PIP_NETWORK_TIMEOUT_S),
                "--retries",
                str(PIP_RETRIES),
                *_build_isolation_args(),
                *(extra_args or []),
                str(target),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=PIP_INSTALL_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return 1, f"pip install of {target} stopped after {PIP_INSTALL_TIMEOUT_S} s"
    output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
    return result.returncode, output


# hysprint-utils' own runtime dependencies (shared/pyproject.toml). If pip
# could not install shared/, these must already be in the image for the
# sys.path fallback below to be usable.
SHARED_RUNTIME_MODULES = ("hysprint_utils", "requests", "pandas", "plotly")


def _shared_install_marker(shared: Path) -> Path:
    """Path of the once-per-container marker for the `shared/` install.

    Keyed on the shared location and its pyproject.toml only. The kernel imports
    hysprint_utils from shared/ on sys.path (see _install_shared), never from the
    installed copy, so an edited source file or a branch switch needs no pip run;
    the install only brings in the dependencies, and those live in pyproject.toml.
    """
    digest = hashlib.sha256(str(shared).encode())
    pyproject = shared / "pyproject.toml"
    if pyproject.is_file():
        digest.update(pyproject.read_bytes())
    return Path(tempfile.gettempdir()) / f"hysprint-bootstrap-shared-{digest.hexdigest()[:16]}.done"


def _install_shared() -> None:
    shared = REPO_ROOT / "shared"
    marker = _shared_install_marker(shared)
    if marker.exists():
        # A fresh kernel still needs shared/ on sys.path (see below), so only pip is skipped.
        shared_str = str(shared)
        if shared_str not in sys.path:
            sys.path.insert(0, shared_str)
        logger.info("shared package already installed for %s", shared)
        return

    returncode, output = _pip_install(shared)

    # A fresh kernel already ran site.py before this install happened, so it
    # won't pick up the newly installed package on its own until restarted.
    # Adding shared/ to sys.path directly makes THIS kernel see hysprint_utils
    # immediately, without needing a second run. Confirmed necessary in
    # App_dashboard (issue with Voila needing "to be run twice"); a deliberate
    # exception to CLAUDE.md rule 8, not a violation to clean up.
    shared_str = str(shared)
    if shared_str not in sys.path:
        sys.path.insert(0, shared_str)

    if returncode == 0:
        if output:
            logger.info("pip install of %s reported:\n%s", shared, output)
        try:
            marker.write_text(f"{shared}\n", encoding="utf-8")
        except OSError:
            # A read-only or missing temp dir only costs a repeat install later.
            logger.info("could not write the install marker %s", marker)
        return

    # The sys.path entry above is what this kernel actually imports from, so a
    # failed install (typically no route to PyPI) only matters if something
    # hysprint_utils needs is genuinely missing. Fatal only in that case.
    missing = [name for name in SHARED_RUNTIME_MODULES if importlib.util.find_spec(name) is None]
    if not missing:
        logger.warning(
            "pip install of %s failed with exit code %d; continuing with it on sys.path:\n%s",
            shared,
            returncode,
            output,
        )
        return

    # The pip output goes in the exception, not the log line: a traceback
    # always renders in the notebook, whereas a log record only shows if
    # something configured logging. Putting it in both duplicates a very
    # long diagnostic in the one place it is hardest to read.
    logger.error("pip install of %s failed with exit code %d", shared, returncode)
    raise RuntimeError(
        f"bootstrap: pip install of {shared} failed with exit code {returncode}, "
        f"and {', '.join(missing)} cannot be imported without it.\n{output}"
    )


def _silence_import_banners() -> None:
    """Keep what libraries print while being imported out of the app's UI.

    Several third-party packages greet stdout at import time - insitu_analyser
    pulls in INSIGHT, which prints a multi-line banner (version, licence
    status, plot style, backend). Under Voila that lands above the app itself,
    where it reads as an error to anyone who does not recognise it.

    Cell 0 has returned by the time an app's imports run, so this cannot be a
    `with` block: it replaces builtins.__import__ for the rest of the kernel's
    life, redirecting stdout for the duration of each outermost import. The
    text is logged at debug rather than dropped, so nothing is truly lost.

    Deliberately narrow: stderr is untouched (warnings still surface), runtime
    output is untouched, and an import of an already-imported module takes a
    fast path. Set HYSPRINT_KEEP_IMPORT_OUTPUT=1 to turn the whole thing off
    when debugging an import.
    """
    if os.environ.get("HYSPRINT_KEEP_IMPORT_OUTPUT"):
        return

    real_import = builtins.__import__
    state = {"depth": 0}

    def quiet_import(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002
        # Nested imports are already covered by the outermost redirect, and a
        # cache hit cannot print anything - both skip the bookkeeping.
        if state["depth"] or (level == 0 and name in sys.modules):
            return real_import(name, globals, locals, fromlist, level)

        captured = io.StringIO()
        state["depth"] += 1
        try:
            with contextlib.redirect_stdout(captured):
                return real_import(name, globals, locals, fromlist, level)
        finally:
            state["depth"] -= 1
            banner = captured.getvalue().strip()
            if banner:
                logger.debug("suppressed import-time output of %s:\n%s", name, banner)

    builtins.__import__ = quiet_import


def _app_install_marker(app_dir: Path, pyproject: Path) -> Path:
    """Path of the once-per-container marker for this app's dependency install.

    Keyed on the app's location and the contents of its pyproject.toml, so
    editing the dependency list invalidates the marker and the next launch
    reinstalls, while an unchanged app never pays for pip twice.
    """
    digest = hashlib.sha256(str(app_dir).encode() + pyproject.read_bytes()).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"hysprint-bootstrap-{digest}.done"


def _install_app() -> None:
    """Install the calling app's own pyproject dependencies, once per container.

    The cwd is the notebook's own directory, so this installs the app the
    notebook belongs to. Without it an app's pyproject.toml is inert at
    runtime: nothing on the Oasis ever installs it, which is why ISA_Previewer
    failed with ModuleNotFoundError for insitu_analyser on a fresh container
    while the pin sat in its dependency list all along.

    Deliberately non-fatal, unlike the shared install. Most apps need nothing
    beyond what the NORTH image already provides, and until now none of them
    were installed at all - so a pip failure here (no network, an unreachable
    git host) must not take down an app that would otherwise have run fine.
    """
    app_dir = Path.cwd()
    pyproject = app_dir / "pyproject.toml"
    if not pyproject.exists():
        return

    marker = _app_install_marker(app_dir, pyproject)
    if marker.exists():
        logger.info("app dependencies already installed for %s", app_dir)
        return

    returncode, output = _pip_install(app_dir)
    if returncode != 0:
        logger.warning(
            "could not install the dependencies of %s (pip exit %d); the app may still "
            "work if they are already present:\n%s",
            app_dir,
            returncode,
            output,
        )
        return

    if output:
        logger.info("pip install of %s reported:\n%s", app_dir, output)
    try:
        marker.write_text(f"{app_dir}\n", encoding="utf-8")
    except OSError:
        # A read-only or missing temp dir only costs a repeat install later.
        logger.info("could not write the install marker %s", marker)


# Short: the lookup runs on every launch of a tracking app, and normally answers in about a
# second. A hanging proxy would otherwise hold every start for the whole timeout.
GIT_LS_REMOTE_TIMEOUT_S = 10


def _read_track_tags(pyproject: Path) -> dict[str, dict]:
    """The app's [tool.hysprint.track-tags] table: {distribution: {"url", optional "series"}}.

    tomllib is stdlib from Python 3.11 on; older kernels fall back to the copy pip itself
    ships, which every container that can run bootstrap has.
    """
    try:
        import tomllib
    except ImportError:
        from pip._vendor import tomli as tomllib
    with pyproject.open("rb") as fh:
        data = tomllib.load(fh)
    return data.get("tool", {}).get("hysprint", {}).get("track-tags", {})


def _newest_tag(url: str, series: str = "") -> str | None:
    """The newest release tag on the git remote *url*: of any line ("v0.3.0" beats "v0.2.18"),
    or only of *series* when one is given (e.g. "v0.2" -> "v0.2.18"). Release tags are "v" and
    dot-separated numbers, compared numerically; anything else ("v0.3.0-rc1") is ignored.

    One `git ls-remote` round trip (through the proxy when one is set). None when the remote
    cannot be reached or has no matching tag.
    """
    numbers = re.escape(series) + r"\.(\d+(?:\.\d+)*)" if series else r"v(\d+(?:\.\d+)*)"
    tag_pattern = re.compile(numbers)
    try:
        result = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            ["git", "ls-remote", "--tags", "--refs", url],  # noqa: S607 - git from PATH
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_LS_REMOTE_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        logger.warning("could not list the tags of %s: %s", url, error)
        return None
    if result.returncode != 0:
        logger.warning("could not list the tags of %s:\n%s", url, result.stderr.strip())
        return None

    candidates = []
    for line in result.stdout.splitlines():
        tag = line.rpartition("refs/tags/")[2]
        match = tag_pattern.fullmatch(tag)
        if match:
            candidates.append((tuple(int(n) for n in match.group(1).split(".")), tag))
    return max(candidates)[1] if candidates else None


def _installed_tag(name: str) -> str | None:
    """The git tag *name* was installed from, "editable" for a local development install,
    or None when it is not installed (or not from git).

    Read from the direct_url.json pip writes for every URL install, so it is exact even when
    a tag and the package's own version number disagree.
    """
    for candidate in {name, name.replace("_", "-"), name.replace("-", "_")}:
        try:
            direct_url = importlib.metadata.distribution(candidate).read_text("direct_url.json")
        except importlib.metadata.PackageNotFoundError:
            continue
        if not direct_url:
            return None
        info = json.loads(direct_url)
        if info.get("dir_info", {}).get("editable"):
            return "editable"
        return info.get("vcs_info", {}).get("requested_revision")
    return None


def _install_tracked_tags() -> None:
    """Keep each dependency in the app's [tool.hysprint.track-tags] on its newest tag.

    An entry names a git URL instead of one fixed tag, and optionally a release series to
    stay on:

        [tool.hysprint.track-tags]
        insitu_analyser = { url = "https://.../insitu_analyser.git" }
        other_package = { url = "https://.../other_package.git", series = "v1.4" }

    Every launch asks the remote for the newest release tag (of the series, if given) and
    installs it when the kernel has a different one (or none), so a new release reaches the
    Oasis with no commit here. Pushing that tag is the release, a new minor or major line
    included; `series` holds a package back on one line, e.g. while the app is not yet ready
    for a breaking release. Checked on every launch rather than once per container like
    _install_app, since the pyproject that keys that marker does not change when a tag is
    pushed.

    Non-fatal like _install_app: without a route to the git host, or with an entry that has
    no url, the installed version keeps running. A local development (editable) install is
    never replaced.
    """
    pyproject = Path.cwd() / "pyproject.toml"
    if not pyproject.exists():
        return
    try:
        tracked = _read_track_tags(pyproject)
    except Exception as error:  # noqa: BLE001 - a broken table must not stop the app
        logger.warning("could not read [tool.hysprint.track-tags] of %s: %s", pyproject, error)
        return

    for name, spec in tracked.items():
        url = spec.get("url") if isinstance(spec, dict) else None
        if not url:
            logger.warning("[tool.hysprint.track-tags] entry %s has no url; skipped", name)
            continue
        series = spec.get("series", "")
        kind = f"{series} release tag" if series else "release tag"
        installed = _installed_tag(name)
        if installed == "editable":
            logger.info("%s is a local editable install; not tracking its tags", name)
            continue
        newest = _newest_tag(url, series)
        if newest is None:
            logger.warning("no %s of %s found; keeping %s", kind, name, installed)
            continue
        if newest == installed:
            logger.info("%s is on the newest %s, %s", name, kind, newest)
            continue

        returncode, output = _pip_install(f"{name} @ git+{url}@{newest}")
        if returncode != 0:
            logger.warning(
                "could not install %s %s (pip exit %d); keeping %s:\n%s",
                name,
                newest,
                returncode,
                installed,
                output,
            )
            continue
        logger.info("installed %s %s (was %s)", name, newest, installed)


_local_config = _load_local_config()
_apply_config_env(_local_config)
_apply_nomad_client_url()
_apply_proxy_env(_local_config)
_apply_usage_log_dir()
_install_shared()
_install_app()
_install_tracked_tags()
_silence_import_banners()
importlib.invalidate_caches()
