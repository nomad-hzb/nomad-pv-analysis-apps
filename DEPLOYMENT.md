# Deploying the app suite to a second NOMAD Oasis

This repo defaults to the HZB SE Oasis (`nomad-hzb-se.helmholtz-berlin.de`) but contains no
hardcoded dependency on it. Everything a second deployment needs to change
lives in one gitignored file, `oasis_local_config.py`, read by `bootstrap.py`
at the top of every notebook.

The worked example throughout is the CE-AME Oasis
(`https://nomad-ce-ame.helmholtz-berlin.de/`), which needs two things HZB does
not: a different host, and an outbound HTTP proxy.

---

## 1. Check the target Oasis is compatible

The apps assume a NOMAD Oasis running the `nomad_hysprint` schema package and
offering the `voila` NORTH tool. Confirm both before uploading anything:

```bash
curl -s https://<your-oasis>/nomad-oasis/api/v1/info | python -m json.tool
```

Look for:

| Field | Expected | Why it matters |
|---|---|---|
| `version` | 1.4.x, `oasis: true` | API shape the apps are written against |
| `plugin_packages` / schema | `nomad_hysprint.schema_packages:hysprint_package` | `ENTRY_TYPES` in `shared/hysprint_utils/config.py` names `HySprint_*` entry types; a different schema means those queries return nothing |
| `north_tools` | includes `voila` | how the apps are launched |

CE-AME was probed and returns NOMAD 1.4.2, the `hysprint_package` schema, and
both `voila` and `jupyter2`, so no schema work is needed. If your Oasis runs a
different schema package, `ENTRY_TYPES` remaps the entry-type names for the apps that use it.
Global_analyzer and Entry_Auditor still hardcode about 90 `HySprint_*` names, so they need those
edited by hand on such an Oasis.

Also note the API base path. CE-AME serves at `/nomad-oasis` like HZB; if yours
differs, see the known gap on path literals at the end of this document.

## 2. Upload the repo

Either drag the repo in as a NOMAD upload, or clone it from a NORTH terminal.
Cloning is usually easier to update later, but on a proxied Oasis it needs the
proxy set up first - see 2a.

Whichever route you take, preserve the directory structure. The layout matters
more than the name: every notebook's cell 0 is

```python
import runpy
_ = runpy.run_path("../../bootstrap.py")
```

which resolves from `apps/<AppName>/` to the repo root. As long as `apps/`,
`shared/` and `bootstrap.py` keep their relative positions, the upload's own
`<slug>-<hash>` folder name is irrelevant - that is the whole point of the
bootstrap, and why no path in this repo names a specific upload any more.

To clone it, from a NORTH Jupyter terminal (`jupyter2` tool, File > New >
Terminal), in the uploads directory you want it to live in:

```bash
git clone https://github.com/nomad-hzb/nomad-pv-analysis-apps.git
```

On a proxied Oasis that fails before it starts:

```
fatal: unable to access 'https://github.com/nomad-hzb/nomad-pv-analysis-apps.git/':
Failed to connect to github.com port 443 after 4 ms: Couldn't connect to server
```

## 2a. Proxy for the terminal (proxied Oasis only)

`oasis_local_config.py` cannot help here, and not by oversight: it is applied
by `bootstrap.py`, which runs inside a *kernel*, and which lives inside the
repo you are trying to clone. The clone happens in a plain shell before either
exists, so the proxy has to be exported in that shell.

One variable is enough for the clone, verified on CE-AME:

```bash
export HTTPS_PROXY=http://proxy.example.org:3128
git clone https://github.com/nomad-hzb/nomad-pv-analysis-apps.git
```

`git`'s HTTP layer is libcurl, which reads `HTTPS_PROXY` for an `https://`
remote - and GitHub is external, so no `NO_PROXY` entry applies to it.

For anything else you do from that terminal (`pip install`, `curl`), add the
rest. libcurl reads only the *lowercase* `http_proxy` for plain HTTP, so the
uppercase-only form is not enough in general:

```bash
export HTTP_PROXY=http://proxy.example.org:3128
export NO_PROXY=localhost,127.0.0.1
export http_proxy=$HTTP_PROXY
export https_proxy=$HTTPS_PROXY
export no_proxy=$NO_PROXY
```

Keep `NO_PROXY` to loopback unless you have checked otherwise. Excluding the
Oasis host looks right - it is in-house, so why proxy it - but a container that
needs a proxy at all usually has no direct route to anything: CE-AME answers a
direct call to its own Oasis with `No route to host`.

If a clone still fails, check the proxy is reachable at all before varying the
value:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' https://github.com
```

`200` means the proxy works. A hang or `000` means the proxy host or port is
wrong for this deployment - ask whoever administers the Oasis rather than
varying the value.

These exports last only for that terminal session. Two ways to persist them,
both subject to whether your NORTH container keeps `/home/jovyan` between
sessions - on many deployments it does not, and re-exporting per session is
simply the normal workflow:

```bash
# option 1: every new shell in this container
cat >> ~/.bashrc <<'EOF'
  export HTTP_PROXY=http://proxy.example.org:3128
export HTTPS_PROXY=http://proxy.example.org:3128
export NO_PROXY=localhost,127.0.0.1
export http_proxy=$HTTP_PROXY
export https_proxy=$HTTPS_PROXY
export no_proxy=$NO_PROXY
EOF

# option 2: git only, written to ~/.gitconfig
git config --global http.proxy http://proxy.example.org:3128
git config --global https.proxy http://proxy.example.org:3128
```

Option 2 covers `git` alone. Option 1 also covers `pip` and `curl`, which you
will want for any manual install from that terminal.

Note this proxy setup is for the *terminal* only. It does not carry into the
Voila kernel that actually runs the apps - a kernel is a separate process
started by NORTH, not a child of your shell. That is exactly what
`oasis_local_config.py` and step 3 are for, and why the same values appear in
both places.

## 3. Create `oasis_local_config.py`

Create it at the repo root of the upload, next to `bootstrap.py`. It is
gitignored (same pattern as `nomad_secrets.py`) because it describes one deployment,
not the repo - it travels with the upload, and is not committed upstream.

Every uppercase string assignment in it is exported as an environment variable
of the same name before `hysprint_utils` is imported or installed. Anything
already set at the container level wins; this file never overwrites it.

### Template with every option (and the CE-AME values)

The proxy host below is a placeholder. The repository holds no real proxy
address, HZB SE's included: a proxy is deployment configuration. The best place
for it is the container environment of the NORTH tool (`HTTP_PROXY`,
`HTTPS_PROXY`, `NO_PROXY`, set by the Oasis admin in the tool definition), so
every upload gets it without a file. Until the tool carries it, put it in the
gitignored `oasis_local_config.py` of that one deployment; get the actual
address from whoever administers the Oasis. Without either, an Oasis behind a
proxy (HZB SE, CE-AME) cannot reach PyPI, git or its own API, and the apps hang
at "Running...".

Every option below is optional; copy the block into `oasis_local_config.py` and un-comment what your
Oasis needs. The table after it explains each variable.

```python
# --- Which Oasis -----------------------------------------------------------------------------
# Inside NORTH taken from NOMAD_CLIENT_URL when unset; otherwise required on any Oasis other
# than the HZB SE one. No trailing slash.
# HYSPRINT_URL_BASE = "https://nomad-ce-ame.helmholtz-berlin.de"
# Only if the API is not at /nomad-oasis/api/v1:
# HYSPRINT_API_ENDPOINT = "/nomad-oasis/api/v1"

# --- Outbound proxy (only if the container has no direct route out) --------------------------
# No proxy is built in. Set it here unless the container (NORTH tool definition) already does;
# a proxy the container sets always wins.
# HTTP_PROXY = "http://proxy.example.org:3128"
# HTTPS_PROXY = "http://proxy.example.org:3128"
# NO_PROXY = "localhost,127.0.0.1"

# --- App Dashboard: which apps are listed ----------------------------------------------------
# Hide apps (comma-separated app folder names or card names; case and spaces are ignored; unknown
# names only log a warning). "Learning" and "Projects" name those two sections.
# HYSPRINT_DASHBOARD_HIDE_APPS = "XPS-Automated,SEM_crystal_counter"
# Or show only these (an allow-list; the hide list is applied on top):
# HYSPRINT_DASHBOARD_SHOW_APPS = "JV-Analysis,File_Uploader,Learning"
# Order of the groups: the groups named here come first, in this order (case and spaces are
# ignored, unknown names only log a warning); every other group follows in its default order.
# Unset: the default order. Names: Data Management, Device Characterization,
# Optical & Structural Analysis, Utilities & Calculators, Build Your Own,
# Experimental / In Progress.
# HYSPRINT_DASHBOARD_GROUP_ORDER = "Data Management,Device Characterization"

# --- App Dashboard: the "Projects" cards (slot-die ML pipeline) ------------------------------
# Each card links into a specific HZB upload. Set the bare upload ID (22 characters, e.g.
# 'DuFOohIVQ5aauygNxEOXyg', not the old '<slug>-<id>' folder name) of your own copy, or set the
# variable to the empty string to drop that card (all eight empty: the section disappears).
# HYSPRINT_PROJECT_IMAGE_CROPPER_UPLOAD_ID = ""
# HYSPRINT_PROJECT_FEATURE_EXTRACTION_UPLOAD_ID = ""
# HYSPRINT_PROJECT_PL_DEFECT_UPLOAD_ID = ""
# HYSPRINT_PROJECT_ML_MODEL_UPLOAD_ID = ""
# HYSPRINT_PROJECT_CORRELATION_UPLOAD_ID = ""
# HYSPRINT_PROJECT_ROI_JV_UPLOAD_ID = ""
# HYSPRINT_PROJECT_SECTION1_UPLOAD_ID = ""
# HYSPRINT_PROJECT_PROFILE_GENERATOR_UPLOAD_ID = ""

# --- ISA Video Visualizer: camera folders ----------------------------------------------------
# Full paths of the two camera recording folders the Video Visualizer's fields start with
# (unset or empty: that field starts empty and users type the path). The mount is
# /home/jovyan/uploads/<slug>-<upload id> up to NOMAD 1.x and /home/jovyan/projects/<upload id>
# from NOMAD 2 on: copy the path from the container's file browser.
# HYSPRINT_ISA_CAMERA_FOLDER_MP4 = "/home/jovyan/uploads/<upload folder>/Windows_Kamera"
# HYSPRINT_ISA_CAMERA_FOLDER_AVI = "/home/jovyan/uploads/<upload folder>/ThorCam"

# --- Keys and tokens (never put them in the code, a notebook or git) -------------------------
# A key an app needs is read from an environment variable of the same name. Set it here, in this
# gitignored file (it becomes the variable before the apps start), or in the container's own
# environment, which wins. Currently used: the Global_analyzer "AI summary" panel (Helmholtz
# Blablador key). A leaked key must be revoked and replaced, deleting the file is not enough.
# BLABLADOR_API_KEY = "<your key>"

# --- Logs and debugging ----------------------------------------------------------------------
# Where notebook_usage.log and button_usage.log are written (default: shared/log/ of the upload).
# HYSPRINT_USAGE_LOG_DIR = "/home/jovyan/hysprint_logs"
# Show the banner some packages print on import (silenced by default):
# HYSPRINT_KEEP_IMPORT_OUTPUT = "1"
```

### What each variable does

| Variable | Needed when | Notes |
|---|---|---|
| `HYSPRINT_URL_BASE` | on a non-HZB Oasis, unless NORTH provides the address | Read by `shared/hysprint_utils/config.py`. No trailing slash. Inside NORTH, when neither the container nor this file sets it, `bootstrap.py` takes it from `NOMAD_CLIENT_URL` (which NOMAD sets in every NORTH tool, e.g. `https://<oasis>/nomad-oasis/api`): scheme and host become `HYSPRINT_URL_BASE`, the path plus `/v1` becomes `HYSPRINT_API_ENDPOINT` if that is unset too. An unspecified host (`0.0.0.0`, as HZB SE sets it) is ignored, so HZB SE keeps its default. Check with `echo $NOMAD_CLIENT_URL` in a NORTH terminal; set `HYSPRINT_URL_BASE` explicitly if that address is not the one the apps should call (it always wins). Outside NORTH (no `NOMAD_CLIENT_URL`) it is required on any non-HZB Oasis. |
| `HYSPRINT_API_ENDPOINT` | only if the API is not at `/nomad-oasis/api/v1` | Identical to the HZB default on CE-AME. Set anyway so the deployment is fully described by one file. |
| `HTTP_PROXY`, `HTTPS_PROXY` | the container has no direct outbound route and does not set them itself | No default, not even for HZB SE. Applied *before* `pip install shared/` runs, because pip fetches `hatchling` from PyPI to build it. Also picked up by `git` for the `insitu_analyser` dependency. |
| `NO_PROXY` | whenever a proxy is set | Hosts that must be reached *without* the proxy. Defaults to `localhost,127.0.0.1` if omitted. Do not add the Oasis host unless a direct call to it actually works from the container - on CE-AME it does not, and excluding it breaks every API call with `Errno 113 No route to host`. |
| `HYSPRINT_USAGE_LOG_DIR` | only to keep usage logs somewhere else | Folder for `notebook_usage.log` and `button_usage.log` (`hysprint_utils.usage_tracking`). Defaults to `shared/log/` in the uploaded repo, so every app in one upload writes to the same two files. Logs from older versions, kept next to `hysprint_utils`, are moved there on first use. |
| `HYSPRINT_DASHBOARD_HIDE_APPS` | only to drop apps from the App Dashboard | Comma-separated app folder names (or card names) to hide, e.g. `"XPS-Automated,SEM_crystal_counter"`. `Learning` and `Projects` name those two sections. Case and spaces are ignored; an unknown name logs a warning and is ignored. A category with no apps left disappears. Hidden apps stay in the upload and can still be opened directly. Unset: the dashboard is unchanged. |
| `HYSPRINT_DASHBOARD_SHOW_APPS` | only to show a few apps | An allow-list of the same kind of names: when set, only these appear (and `Learning`/`Projects` only if named). The hide list is applied on top. Example: `"JV-Analysis,File_Uploader,Learning"`. |
| `HYSPRINT_DASHBOARD_GROUP_ORDER` | only to change the order of the groups | Comma-separated group names (`Data Management`, `Device Characterization`, ...): these come first in this order, the rest follow in the default order. Case and spaces are ignored; an unknown name logs a warning. Unset: the default order. |
| `HYSPRINT_ISA_CAMERA_FOLDER_MP4`, `HYSPRINT_ISA_CAMERA_FOLDER_AVI` | only if the Oasis holds the in-situ camera recordings | Full paths of the MP4 (Windows camera) and AVI (ThorCam) folders, read by ISA_Previewer's Video Visualizer (`config.CAMERA_FOLDER_ENV`) and passed to insitu_analyser, which holds no paths of its own since v0.2.32. Unset or empty: the field starts empty. On CE-AME they are the `Windows_Kamera` and `ThorCam` folders of its `sdc_videos` upload. |

**Before adding a new dashboard setting:** the App Dashboard already reads three optional settings from `oasis_local_config.py` (`HYSPRINT_DASHBOARD_HIDE_APPS`, `HYSPRINT_DASHBOARD_SHOW_APPS`, `HYSPRINT_DASHBOARD_GROUP_ORDER`, parsed in `apps/App_dashboard/data_manager.py` by `select_dashboard`). To hide, allow-list or reorder apps or groups, use those; extend `select_dashboard` for anything similar instead of adding a separate mechanism. Groups open and close in the page by clicking their header.

### Ordering, and why it is not cosmetic

`bootstrap.py` applies the environment, then applies the proxy, then installs
`shared/`. Both halves of that order are load-bearing:

- `hysprint_utils.config` reads `HYSPRINT_URL_BASE` **at import time**, so
  setting it after any app import has no effect.
- `pip install <local dir>` is not an offline operation - it builds in an
  isolated environment and fetches `hatchling` from PyPI. On a proxied Oasis,
  a bootstrap that installs before setting the proxy fails outright.

## 4. Launch and verify

Launch the `voila` NORTH tool against `apps/App_dashboard/app_dashboard.ipynb`
first - it exercises auth, the API, and the NORTH URL construction all at once.

Run this in a fresh kernel on the target Oasis to confirm the environment
before debugging anything else:

```python
import runpy
_ = runpy.run_path("../../bootstrap.py")

import os
from hysprint_utils.config import API_ENDPOINT, URL_BASE

print("URL_BASE    :", URL_BASE)
print("API_ENDPOINT:", API_ENDPOINT)
print("proxy       :", os.environ.get("HTTPS_PROXY"))
print("no_proxy    :", os.environ.get("NO_PROXY"))

import requests
print("info        :", requests.get(f"{URL_BASE}{API_ENDPOINT}/info", timeout=30).status_code)
```

Expected on CE-AME: the URL and proxy values from the config file, and `200`
from the `/info` call. That `200` is the single most useful result here - it
proves the URL, the proxy and `NO_PROXY` are all correct together, since the
call has to reach the Oasis through the proxy.

Checklist for the dashboard itself:

- [ ] Dashboard renders with your username in the header
- [ ] App cards point at `https://<your-oasis>/nomad-oasis/north/...` (NOMAD 2:
      `/backend/north/.../projects/<upload id>/...`)
- [ ] Clicking a card opens that app's Voila instance
- [ ] That app can authenticate and list batches from your Oasis

## 5. Known gaps on a non-HZB Oasis

These are tracked, not silently broken. None of them block the core apps.

**The "Projects" section of the App Dashboard will 404.** Its eight cards
deep-link into specific HZB uploads (the slot-die-coater ML pipeline) that do
not exist elsewhere. Each card's upload ID is overridable via a
`HYSPRINT_PROJECT_*_UPLOAD_ID` variable, and setting one to an empty string
drops that card - setting all eight drops the section entirely. Deliberately not
configured for CE-AME yet; see `apps/App_dashboard/data_manager.py`.

**The nine `Electrochemical_analysis` notebooks have no bootstrap cell.** They
fall back to the HZB URL and get no proxy, so they will not work on a second
Oasis. They are pre-existing raw notebooks (`!pip install impedance` in cell 0,
star imports) that have not been through the unification pass.

**`ISA_Previewer` needs outbound git access.** It tracks the newest
`insitu_analyser` release tag on `codebase.helmholtz.cloud`
(section 8, step 3). Both the tag lookup (`git ls-remote`) and the clone run
through `git`, which reads `HTTPS_PROXY` from the environment. Verified on
CE-AME: that host is reachable through the proxy, so no extra routing is
needed. If the app ever reports `ModuleNotFoundError: No module named
'insitu_analyser'`, install it by hand in a NORTH terminal to see the real
error, with the newest `vX.Y.Z` tag from `git ls-remote`:

```bash
export HTTPS_PROXY=http://proxy.example.org:3128
git ls-remote --tags --refs https://codebase.helmholtz.cloud/hzb-se-alm/insitu_analyser.git
pip install "insitu_analyser @ git+https://codebase.helmholtz.cloud/hzb-se-alm/insitu_analyser.git@<newest tag>"
```

**Some `/nomad-oasis/...` path literals bypass `API_ENDPOINT`.** GUI-link and
NORTH-path templates in `auth_manager.py`, `App_dashboard/data_manager.py`,
`Global_analyzer/utils.py`, `ISA_Previewer/config.py` and `JV-Analysis/app.py`
build their own prefixes. Harmless wherever the base path is `/nomad-oasis`
(HZB and CE-AME both), broken on an Oasis served under a different prefix.

## 6. Local development

Unrelated to Oasis deployment, but the same variables apply. Export them in
your shell instead of using `oasis_local_config.py`:

```bash
export HYSPRINT_URL_BASE=https://your-oasis.example.org
export HYSPRINT_API_ENDPOINT=/nomad-oasis/api/v1
```

See `README.md` for the local install and how to supply an access token.

**Against the HZB SE Oasis from your own machine.** bootstrap sets no proxy unless one is
configured, so a machine with a direct route needs nothing. The recipe below adds a dummy proxy
that makes pip fail fast instead of hanging, and excludes the Oasis host from it; a container or
shell `NO_PROXY` is kept:

```bash
export HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9
export NO_PROXY=nomad-hzb-se.helmholtz-berlin.de,localhost,127.0.0.1
export NOMAD_CLIENT_ACCESS_TOKEN=<a current token>   # or a NOMAD_TOKEN in nomad_secrets.py
cd apps/<App> && voila <notebook>.ipynb
```

The dummy proxy makes pip fail fast instead of hanging (installs are skipped while the
packages are already present). Without a valid token, apps that list batches at startup show
an empty list with a notice; *Load demo data* works either way.

## 7. Git cheat sheet for the NORTH terminal

Everything here assumes `HTTPS_PROXY` is exported first on a proxied Oasis
(section 2a) - anything touching the network fails without it.

### Get the repo and pick a branch

```bash
git clone https://github.com/nomad-hzb/nomad-pv-analysis-apps.git
cd nomad-pv-analysis-apps

git branch -a                    # every branch, including remote ones
git checkout <branch-name>       # switch; a fresh clone needs no fetch first
git branch --show-current        # confirm where you are
```

If `checkout` says `pathspec ... did not match`, your clone predates the
branch. `git fetch origin`, then retry.

### Stay up to date

```bash
git pull                         # tracking is set up by checkout, no args needed
git log --oneline -5             # what you have
git fetch origin && git status   # see if you are behind without changing anything
```

### Notebook outputs, the usual reason a checkout is refused

Running a notebook in the `jupyter2` tool writes its output cells back into
the `.ipynb`, so git reports it as modified and refuses to switch branches.
Those outputs are exhaust - discard them:

```bash
git status                       # always look before discarding
git restore <notebook>.ipynb     # one file
git restore .                    # every modified tracked file
```

`git restore` does not touch untracked or ignored files, so
`oasis_local_config.py` is never at risk. It is irreversible for the files it
does touch, hence checking `git status` first.

Use `git stash` only for changes you actually want back:

```bash
git stash                        # shelve, giving a clean tree
git stash pop                    # take them back
git stash list                   # what is shelved
```

Stashing run-output noise is the wrong tool: `pop` would just replay it onto
the other branch, possibly as a conflict.

### What never needs protecting

`oasis_local_config.py` and `nomad_secrets.py` (old name `secrets.py`) are gitignored. They survive
`checkout`, `pull`, `restore` and `stash` untouched - create them once on the
Oasis and they stay put across every branch switch.

## 8. How dependencies get installed

Nothing on the Oasis runs `pip install` by hand. `bootstrap.py` does all of it
from cell 0, in this order:

1. **`shared/`** - the `hysprint_utils` library every app imports. A failure
   here is fatal and raises, because no app works without it.
2. **The app's own directory**, when it has a `pyproject.toml`. The cwd is the
   notebook's own folder, so this installs exactly the app being launched,
   along with everything in its `dependencies` list.
3. **Tracked git tags**, when the app's `pyproject.toml` has a
   `[tool.hysprint.track-tags]` table. Each entry names a git URL instead of
   one fixed tag:

   ```toml
   [tool.hysprint.track-tags]
   insitu_analyser = { url = "https://codebase.helmholtz.cloud/hzb-se-alm/insitu_analyser.git" }
   ```

   On every launch bootstrap asks the remote for the newest release tag
   (`vX.Y.Z`, compared numerically, so `v0.3.0` beats `v0.2.18`; tags such as
   `v0.3.0-rc1` are ignored) and installs it when the kernel has a different
   one. A new release of that dependency is then just a pushed tag, a new
   line included: no commit in this repo. To hold a package on one line, for
   example while an app is not ready for a breaking release, add
   `series = "v0.2"` to its entry. The lookup gives up after 10 s, so an
   unreachable git host delays a launch by at most that. The installed tag is
   read from pip's own record of the install, logged on every launch, and a
   local editable install is never replaced. Unreachable remote, an entry
   without `url` or a failed install: a warning, and the installed version
   keeps running.

Step 2 is why `apps/<App>/pyproject.toml` is worth keeping accurate: it is the
only thing that installs an app's third-party requirements. Before it existed,
those lists were inert at runtime - which is how `ISA_Previewer` came to fail
with `ModuleNotFoundError: No module named 'insitu_analyser'` on a fresh
CE-AME container while the pin sat in its dependency list all along.

**Installs do not change what is already there.** pip keeps every installed package at its
version, so an app with a new dependency cannot change the numpy that NOMAD or another app runs
on. Packages the image lacks (`lmfit`, `scikit-learn`, ...) come in the versions listed in
`constraints.txt` at the repo root, the same in every container. When an app cannot work with
these versions, bootstrap installs it without them and logs a warning. Packages installed from
git or a folder (the apps, `shared/`, tracked tags) are not held back.

After an image update, check that list: run `pip freeze` in a NORTH terminal and resolve the
packages it names against the new versions (`pip install --dry-run -c <freeze> <packages>`). Raising
a version in `constraints.txt` reaches a container that already has the package only after a
restart of the server at hub/home.

**Step 2 runs once per container, not once per launch** (step 3 runs on every
launch, since pushing a tag changes nothing in `pyproject.toml`). On success bootstrap
writes a marker into the temp directory, keyed on the app's path and the
contents of its `pyproject.toml`. Later launches of the same app skip the
install entirely; editing the dependency list changes the key, so the next
launch reinstalls. Nothing needs clearing by hand.

**Every pip run is time-limited.** pip waits at most 10 s per connection and
retries once (its defaults, 15 s and 5 retries, let an unreachable proxy or
index hold a start for minutes per package), and a whole install is stopped
after 10 minutes. A stopped install counts as a failed one and takes the
failure path described for its step. The same limits apply when `shared/`
reinstalls because its `pyproject.toml` changed. Editing its Python sources or
switching branches does not reinstall it: the kernel imports `hysprint_utils`
from `shared/` on `sys.path`, not from the installed copy.

**A failed app install is a warning, not an error.** Most apps need nothing
beyond what the NORTH image already provides, and none of them were installed
at all until now - so pip failing here (no network, an unreachable git host)
must not take down an app that would otherwise run fine. The warning names the
app and carries pip's output. Only the `shared/` install is fatal.

The practical consequence for a proxied Oasis: app launches reach the network,
so the proxy in `oasis_local_config.py` has to be right before any app with
third-party dependencies will start cleanly on a fresh container.

### Import-time banners

Bootstrap also stops libraries printing into the app's UI while they are being
imported. INSIGHT, pulled in by `insitu_analyser`, greets stdout with a
multi-line welcome banner (version, licence status, plot style, backend); under
Voila that appears above the app itself and reads as an error to anyone who
does not recognise it.

Since cell 0 has finished by the time an app's imports run, bootstrap leaves a
hook behind rather than wrapping anything: `builtins.__import__` redirects
stdout for the duration of each outermost import, for the rest of that kernel's
life. It is deliberately narrow - stderr is untouched so warnings still
surface, runtime output is untouched, already-imported modules take a fast
path, and the suppressed text is logged at debug rather than discarded.

If you are debugging an import and want that output back:

```python
import os
os.environ["HYSPRINT_KEEP_IMPORT_OUTPUT"] = "1"   # before cell 0 runs
```
