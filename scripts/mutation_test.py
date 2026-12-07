"""Mutation testing of the widget-free app layers with cosmic-ray (#303). Non-gating.

Each mutant is a small deliberate bug in one module (">=" to ">", a constant changed, a
condition flipped). The app's tests run against it; a mutant that survives is a change no
test notices. Survivors are a to-do list for the tests, not a failure: this exits 0 whatever
survives, and non-zero only if the tool itself cannot run (e.g. the tests fail unmutated).

    python scripts/mutation_test.py                    # list the targets
    python scripts/mutation_test.py abspl-data         # run one; mutation-report/<target>/
                                                       # summary.md, survivors.md (with diffs)
    python scripts/mutation_test.py --matrix [target]  # JSON for the CI matrix

Needs `pip install cosmic-ray` and the suite's test deps (scripts/ci_install_test_deps.py).
cosmic-ray edits the module in place and restores it after each mutant; run it on a clean
checkout. GUI modules are never targets: Dash replaces them.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "mutation-report"

# name: (module to mutate, test folder that must catch it, tests/<suite> for the deps)
TARGETS = {
    "abspl-data": ("apps/AbsPL_Analysis/data_manager.py", "AbsPL_Analysis"),
    "abspl-plot": ("apps/AbsPL_Analysis/plot_manager.py", "AbsPL_Analysis"),
    "eqe-data": ("apps/EQE_Analysis/data_manager.py", "EQE_Analysis"),
    "eqe-plot": ("apps/EQE_Analysis/plot_manager.py", "EQE_Analysis"),
    "phoenix-data": ("apps/Phoenix_batch_summary/data_manager.py", "Phoenix_batch_summary"),
    "phoenix-plot": ("apps/Phoenix_batch_summary/plot_manager.py", "Phoenix_batch_summary"),
}

TIMEOUT_S = 300.0


def config(module: str, suite: str) -> str:
    python = Path(sys.executable).as_posix()
    test_command = f'{python} -m pytest tests/{suite} -x -q -p no:cacheprovider -m "not live"'
    return (
        "[cosmic-ray]\n"
        f"module-path = '{module}'\n"
        f"timeout = {TIMEOUT_S}\n"
        "excluded-modules = []\n"
        f"test-command = '{test_command}'\n"
        "\n[cosmic-ray.distributor]\n"
        "name = 'local'\n"
    )


def run(*args: str, **kwargs) -> subprocess.CompletedProcess:
    print("$", " ".join(args), flush=True)
    return subprocess.run(args, cwd=ROOT, text=True, **kwargs)  # noqa: S603 - our own commands


def results(session: Path) -> tuple[int, list[dict]]:
    """(mutants tested, one dict per survivor: line, operator, diff), from the session."""
    from cosmic_ray.work_db import WorkDB, use_db

    tested, alive = 0, []
    with use_db(str(session), WorkDB.Mode.open) as db:
        for item, result in db.completed_work_items:
            tested += 1
            if result.is_killed:
                continue
            for mutation in item.mutations:
                operator = mutation.operator_name.rsplit("/", 1)[-1]
                alive.append({"line": mutation.start_pos[0], "operator": operator})
            alive[-1]["diff"] = result.diff or ""
    return tested, sorted(alive, key=lambda s: s["line"])


def changed_lines(diff: str) -> str:
    """The '-old' / '+new' lines of a unified diff, without the file headers."""
    keep = [
        line.rstrip()
        for line in diff.splitlines()
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    ]
    return "\n".join(keep)


def mutate(name: str) -> int:
    module, suite = TARGETS[name]
    out = REPORTS / name
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    cfg, session = out / "config.toml", out / "session.sqlite"
    cfg.write_text(config(module, suite), encoding="utf-8")

    # A mutant can keep the module's size and mtime second, so cached bytecode could hide it.
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    for cache in (ROOT / module).parent.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)

    cosmic = [sys.executable, "-m", "cosmic_ray.cli"]
    if run(*cosmic, "init", str(cfg), str(session)).returncode:
        return 2
    if run(*cosmic, "baseline", str(cfg)).returncode:
        print(f"The tests in tests/{suite} fail without any mutation: fix them first.")
        return 2
    exec_rc = run(*cosmic, "exec", str(cfg), str(session)).returncode
    restored = run("git", "diff", "--quiet", "--", module).returncode == 0
    if exec_rc or not restored:
        print(f"cosmic-ray failed (exit {exec_rc}); {module} restored: {restored}")
        return 2

    total, alive = results(session)
    caught = total - len(alive)
    pct = 100 * caught / total if total else 0.0
    head = [
        f"### Mutation testing: {name}",
        "",
        f"`{module}` against `tests/{suite}`: {total} mutants, {caught} caught ({pct:.0f}%), "
        f"{len(alive)} survived.",
    ]
    short = head + [""] + [f"- line {s['line']}: {s['operator']}" for s in alive]
    full = head
    for s in alive:
        full += ["", f"#### line {s['line']}: {s['operator']}", "```diff"]
        full += [changed_lines(s["diff"]), "```"]
    text = "\n".join(short) + "\n"
    print(text)
    (out / "summary.md").write_text(text, encoding="utf-8")
    (out / "survivors.md").write_text("\n".join(full) + "\n", encoding="utf-8")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text)
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["--matrix"]:
        wanted = [t for t in argv[1:] if t]
        names = wanted or list(TARGETS)
        unknown = [n for n in names if n not in TARGETS]
        if unknown:
            print(f"unknown target(s): {', '.join(unknown)}", file=sys.stderr)
            return 2
        include = [{"target": n, "suite": TARGETS[n][1]} for n in names]
        print(json.dumps({"include": include}))
        return 0
    if len(argv) != 1 or argv[0] not in TARGETS:
        print(__doc__)
        for name, (module, suite) in TARGETS.items():
            print(f"  {name:12} {module}  (tests/{suite})")
        return 0 if not argv else 2
    return mutate(argv[0])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
