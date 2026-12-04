# nomad_voila: HySPRINT Analysis Apps

Voila/Jupyter apps for perovskite solar-cell characterization on NOMAD Oasis (HZB SE by
default, other Oasis via `oasis_local_config.py`, see DEPLOYMENT.md). Each app runs on its own
from `apps/<App>/`; shared code is `shared/hysprint_utils/`. Process for humans: CONTRIBUTING.md.

## Layout

```
apps/<App>/
    pyproject.toml        # the app's real runtime deps (bootstrap installs them on the Oasis)
    app.py                # entry point; imports app-local modules by plain name
    data_manager.py       # no ipywidgets/IPython.display; Pydantic models, loading, validation
    plot_manager.py       # no ipywidgets/IPython.display; Plotly figures
    gui_components.py     # ipywidgets panels
    <app>.ipynb           # cell 0 is the bootstrap cell, see rule 8
shared/hysprint_utils/    # config, api_calls (import all API functions from it), access_token, auth_manager, batch_selection,
                          # consistency, error_handler, measurement (base of the measurement
                          # apps, #299), plotting_utils, process_specs, schemas,
                          # usage_tracking (logs to shared/log/)
tests/<App>/              # conftest.py + test_<app>*.py, never inside apps/
tests/conftest.py         # load-bearing, see gotchas
scripts/check_repo_rules.py  # the rules below that ruff cannot check; runs in CI
bootstrap.py              # run by every notebook's cell 0
pyproject.toml            # root: the only ruff and pytest config
```

API-connected apps also provide `load_offline(fixture_path)` for demo mode and tests; the
demo data lives in `apps/<App>/demo/` (tests read it from there too). Not
converted to the layout (parked, excluded from ruff and the rule checks; leave alone unless
asked): `Electrochemical_analysis`, `XPS-Automated`. `Peak_Explorer`
and `ISA_Previewer` use their own module sets. `SEM_crystal_counter` adds `grain_core.py` (the
widget-free algorithm) and `training_log.py`, plus dev tools that are not part of the Voila app
(`tuner.py` Streamlit, `run_batch.py`, `evaluate.py`, `legacy.py`; see its `ANNOTATION_GUIDE.md`).

## Hard rules for edits in apps/

1. Never reimplement what `hysprint_utils` already has (auth, API calls, batch selection,
   error handling, schemas). If something should be shared, propose it; don't create it silently.
2. Don't edit `shared/hysprint_utils/` unless asked: it is a cross-app change needing sign-off.
3. Shared modules always as `from hysprint_utils.<mod> import ...`; app-local modules
   (`data_manager`, `plot_manager`, `gui_components`, `utils`, `config`) by plain name.
4. `URL_BASE`/`API_ENDPOINT` come from `hysprint_utils.config` inside `try/except ImportError`
   with the HZB fallback (copy `apps/Entry_Auditor/data_manager.py`). Never elsewhere as
   literals. Apps that don't call the API need neither.
5. No `print()` for status or errors: `logger = logging.getLogger(__name__)`, `%s` placeholders.
   Exception: `print()` inside `with <Output widget>:` is how widget-free modules render text
   into the UI. Check for that before converting any `print()`.
6. `ruff check --fix` and `ruff format` on every touched file; CI runs `ruff check .`,
   `ruff format --check .` and `scripts/check_repo_rules.py`. Never add per-app ruff config or
   blanket ignores.
7. App `pyproject.toml`: bare `"hysprint-utils"` (never a `file:` path), hatchling with
   `[tool.hatch.build.targets.wheel] packages = ["."]` and `allow-direct-references = true`,
   no pytest deps, no other app as a dependency (smart_databaser reaches Excel_creator through
   `excel_creator_modules.py`). Keep lower bounds at what the NORTH image already has:
   bootstrap installs them into the shared kernel environment.
8. Notebooks: cell 0 is exactly the bootstrap cell (below); the following cells import the
   app, call `log_notebook_usage()` and display it. No `sys.path` edits, no package installs,
   no saved outputs. `bootstrap.py` and `tests/` are the only sanctioned `sys.path` changes.
9. Tests: `tests/<App>/`, basenames unique across the repo. A conftest loads its app's modules
   with `importlib.util.spec_from_file_location` (under a unique name and, if the tests import
   them that way, the bare name). Fixtures only, never the network; live tests carry
   `@pytest.mark.live`.
   Mutation tests (cosmic-ray, non-gating): targets in `scripts/mutation_test.py`, run by
   `.github/workflows/mutation.yml`; logic layers only, never GUI modules (#303).
10. No em-dashes in anything you write (code, docs, commits, PRs).
11. No regressions: if satisfying a rule would break working behavior or a passing test,
    stop and flag it.

## Process types (Excel_creator, smart_databaser)

`shared/hysprint_utils/process_specs.py` is the single source of truth for every process
type's Excel columns, archive paths, repeated groups, optional blocks and GUI config. Add or
change a process type there first (schema in its docstring); touch `sheet_experiment.py` only
for genuinely new assembly logic. Confirm archive paths against the real `map_<type>` in
nomad-baseclasses; never guess, and leave `unit_verified: False` until checked.

## Change management

- Every user-visible change has an issue on `nomad-hzb/nomad-pv-analysis-apps` and a PR with
  `Fixes #N`. Ask whether to file one if the user hasn't mentioned it. Issue numbers from
  nomad-hysprint or nomad-baseclasses are never used as `Fixes #N` here.
- Bump only the touched app's `version` (SemVer) in the same PR. No bump for refactors,
  test-only changes or `shared/` edits.
- In the same PR, update the app's user manual whenever what users see or what the app
  computes changes (`manual.md`, or the app's existing guide/manual until it is converted).
  Check the manual against the code, not memory. The manual is `apps/<App>/manual.md`, shown by
  `hysprint_utils.manual.manual_panel(__file__)`; `check_repo_rules.py` requires both, except for
  the apps listed in `NO_MANUAL_YET` (note the change in the PR; the manuals are written one app
  at a time and each one is removed from that list).
- PR titles become release notes (`gh release create <tag> --generate-notes`); make them
  descriptive. No CHANGELOG file. Push to the `hzb` remote; branches are `<issue>-<slug>`.
- After any merge or rebase where both sides touched a file, diff each touched file against
  the pre-merge tip and read it: git has auto-merged cleanly here while duplicating an `elif`
  branch and dropping a test assertion.

## Gotchas

**The local token file is `nomad_secrets.py`** (`NOMAD_TOKEN = "..."`, read as data by
`hysprint_utils.access_token`). Its old name `secrets.py` is still read, with a warning: at the
repo root it shadows the stdlib `secrets`, and numpy and plotly then fail with
`cannot import name 'randbits'/'token_hex'`. Until every old file is renamed, `tests/conftest.py`
keeps stripping the repo root from `sys.path` (never delete it), and `voila` and `python -c` run
from the app directory, not the root.

**One test process, many apps.** Every app reuses the same module names, so
`tests/conftest.py` records which module objects belong to which app and binds that app's bare
names for its test modules and tests. `pytest tests/ -m "not live"` runs the whole suite, in
any folder order; if a cross-app failure appears, look there first.

**Bootstrap cell 0** is exactly:
```python
import runpy
_ = runpy.run_path("../../bootstrap.py")
```
The `_ =` stops the notebook from rendering bootstrap's globals. bootstrap.py applies
`oasis_local_config.py` (every uppercase string becomes an env var; container variables win),
applies a proxy only when the container or `oasis_local_config.py` sets one (no address is
built in; never add one to the repo), installs `shared/` and inserts it into `sys.path` (that
insert fixes "the app needs two runs"; keep it), installs the app's own pyproject deps once per
container, on every launch installs the newest release tag of each `[tool.hysprint.track-tags]`
entry (ISA_Previewer: insitu_analyser, any line; never turn a tracked package back into a fixed
pin, add `series` only to hold one back from a breaking line), and mutes import-time stdout
(`HYSPRINT_KEEP_IMPORT_OUTPUT=1` to debug). Details:
bootstrap.py docstrings and DEPLOYMENT.md. Never add per-app install cells or banner suppression.

**Voila widget callbacks.** A bare `display(...)` inside `on_click`/`observe` is silently
dropped. Route it through an `Output()` that stays in the displayed tree
(`apps/App_dashboard/app.py`, `js_output`). `ipywidgets.HTML` never runs `<script>`; use
`IPython.display.HTML`.

**Verify GUI changes in a real Voila + browser**, not the VS Code notebook view. Kill every
`voila`, kernel and Playwright process you start (track PID/port); on Windows prefer Git Bash
`ps`/`kill -9` when PowerShell hangs.

## Known limits (don't fix in passing)

- `T20` (print) is not enabled on purpose: ~650 legacy prints plus the Output() pattern.
- Usage logs (`hysprint_utils.usage_tracking`) go to `shared/log/` of the upload, one pair of
  files for every app in it; uploads on different Oasis or users are still separate (issue #7).
- Which apps the dashboard shows, and in which group order, is a per-deployment env choice, not
  code: `HYSPRINT_DASHBOARD_HIDE_APPS`, `HYSPRINT_DASHBOARD_SHOW_APPS`,
  `HYSPRINT_DASHBOARD_GROUP_ORDER` (`DEPLOYMENT.md`, `select_dashboard`). To hide, allow-list or
  reorder apps or groups, use these; extend `select_dashboard` for anything similar, do not add
  another mechanism.
- The parked `Electrochemical_analysis` notebooks bootstrap in cell 0 now, but still star-import
  `Manuel_echem_function` and a local `nomad_api_calls.py` (4 functions only it has: not yet moved to
  `hysprint_utils`); `Untitled`, `DRT_tools` and the vendored pyDRTtools tutorial are untouched.
- Oasis-specific content has three ad-hoc mechanisms (per-item env override in App_dashboard,
  the deliberate SE pin in PeroDatabase_downloader, derivation from `hysprint_utils.config`),
  and the Excel_creator guide link (`sheet_data_entry_guide.py`) awaits a decision. Don't add
  a fourth mechanism.
- NOMAD-plugin packaging (NORTH tools, Dockerfiles, root `[project]`): open decisions in issue
  #62; scaffold nothing without sign-off.
