# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: nexus-2jomg.4; .github/workflows/ci.yml
# class: A
"""RDR-258 Phase 3 (nexus-2jomg.4): the tree-derived ceilings print their value lines, with a trend, where CI reads them.

The sleep, file-size and context-budget ratchets are report mode: each prints one ``<name> value= baseline= ...
verdict:`` line per run and fails only above its alarm line (the lint tests gate the same lines). Their history (the last
ten values, for the delta and the trend) is one small JSON file per script, carried from run to run by an
``actions/cache`` entry in ``test-lint`` group 1. These tests parse ``ci.yml`` and fail when that wiring rots, and run the
scripts as CI does, from a checkout, to see the line they print.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests import _report_mode as rm

#: Roots this file's subprocesses read, which scripts/meta_tests.py's trace cannot see: the three ratchet scripts run
#: from a checkout. They count tracked files under tests, src/nexus, service/src and the three plugin trees (git ls-
#: files globs), and read their ceiling files; tests/ also holds _report_mode and the context-budget ceilings.
META_SCANS = (
    "scripts/sleep_ratchet.py",
    "scripts/file_size_ratchet.py",
    "scripts/context_budgets.py",
    "scripts/sleep-ceiling.txt",
    "scripts/file-size-exceptions.txt",
    "scripts/folder-shape-exceptions.txt",
    "tests",
    "src/nexus",
    "service/src",
    "conexus",
    "sn",
    "prose-edit",
    "tool-spill",
)

pytestmark = pytest.mark.lint

REPO = Path(__file__).resolve().parents[2]
CI_YML = REPO / ".github" / "workflows" / "ci.yml"

#: script -> (value-line name, history file under ratchet-history/)
RATCHETS: dict[str, tuple[str, str]] = {
    "scripts/sleep_ratchet.py": ("sleep", "sleep.json"),
    "scripts/file_size_ratchet.py": ("file_size", "file-size.json"),
    "scripts/context_budgets.py": ("context_budget", "context.json"),
}
RESTORE, RUN, SAVE = "Restore the ratchet histories", "Ratchet value lines (report mode)", "Save the ratchet histories"


def wiring_problems(ci_text: str) -> list[str]:
    steps = yaml.safe_load(ci_text)["jobs"]["test-lint"]["steps"]
    names = [str(s.get("name", "")) for s in steps]
    problems: list[str] = []
    for need in (RESTORE, RUN, SAVE):
        if need not in names:
            problems.append(f"test-lint has no step {need!r}")
    if problems:
        return problems
    restore, run, save = (steps[names.index(n)] for n in (RESTORE, RUN, SAVE))
    if not names.index(RESTORE) < names.index(RUN) < names.index(SAVE):
        problems.append("the history is not restored before the value lines and saved after them")
    for step in (restore, run, save):
        if "matrix.group == 1" not in str(step.get("if", "")):
            problems.append(f"{step['name']!r} is not limited to group 1 (the two groups read the same tree)")
    if "always()" not in str(restore.get("if", "")):
        problems.append("the restore step does not run after a red lint step, so the value-line step would write a one-row history and the save would store it over the trend")
    if "always()" not in str(run.get("if", "")):
        problems.append("the value-line step does not run after a failed lint test, so a breach would print nothing")
    if not str(restore.get("uses", "")).startswith("actions/cache/restore@") or not str(save.get("uses", "")).startswith("actions/cache/save@"):
        problems.append("the history is not carried by actions/cache/restore and actions/cache/save")
    if restore["with"]["path"] != "ratchet-history" or save["with"]["path"] != "ratchet-history":
        problems.append("the cache path is not ratchet-history")
    if "github.event_name == 'push'" not in str(save.get("if", "")) or "always()" not in str(save.get("if", "")):
        problems.append("the history is not saved only on a push (and after a failed run)")
    if str(restore["with"].get("restore-keys", "")).strip() != "ratchet-history-" or not str(save["with"]["key"]).startswith("ratchet-history-"):
        problems.append("the cache keys are not ratchet-history-*")
    script = str(run.get("run", ""))
    for path, (_name, history) in RATCHETS.items():
        want = f"python3 {path} check --history ratchet-history/{history} --summary \"$GITHUB_STEP_SUMMARY\""
        if want not in script:
            problems.append(f"the value-line step does not run: {want}")
    return problems


def test_ci_prints_every_ratchets_value_line_with_its_history():
    assert wiring_problems(CI_YML.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    ("old", "new", "expect"),
    [
        ("        if: always() && matrix.group == 1\n        run: |\n          set -uo pipefail", "        if: matrix.group == 1\n        run: |\n          set -uo pipefail", "after a failed lint test"),
        ("path: ratchet-history\n          key: ratchet-history-${{ github.run_id }}\n          restore-keys", "path: elsewhere\n          key: ratchet-history-${{ github.run_id }}\n          restore-keys", "cache path"),
        ("--history ratchet-history/sleep.json ", "--history ratchet-history/other.json ", "does not run"),
        ("if: always() && matrix.group == 1 && github.event_name == 'push'", "if: always() && matrix.group == 1", "only on a push"),
        ("      - name: Restore the ratchet histories\n        if: always() && matrix.group == 1", "      - name: Restore the ratchet histories\n        if: always()", "limited to group 1"),
        ("      - name: Restore the ratchet histories\n        if: always() && matrix.group == 1", "      - name: Restore the ratchet histories\n        if: matrix.group == 1", "does not run after a red lint step"),
    ],
)
def test_each_rot_is_caught(old, new, expect):
    text = CI_YML.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    assert any(expect in p for p in wiring_problems(text.replace(old, new))), wiring_problems(text.replace(old, new))


@pytest.mark.parametrize("script", sorted(RATCHETS))
def test_each_script_prints_a_value_line_in_the_form_ci_runs_it(script, tmp_path):
    """Run as the workflow runs it, from the repo root with a history file: the one line, machine-readable, and a history
    written. The checked-out tree is the real one, so the verdict is whatever the committed ceiling file says; the line's shape is the pin."""
    name, _history = RATCHETS[script]
    history = tmp_path / "h" / "x.json"
    proc = subprocess.run(
        [sys.executable, str(REPO / script), "check", "--history", str(history), "--label", "t1", "--summary", str(tmp_path / "s.md")],
        cwd=REPO, capture_output=True, text=True, timeout=300, check=False,
    )
    lines = [rm.parse_report_line(ln) for ln in proc.stdout.splitlines()]
    parsed = [p for p in lines if p]
    assert len(parsed) == 1 and parsed[0]["name"] == name, (proc.stdout, proc.stderr)
    assert parsed[0]["verdict"] in ("ok", "report") and proc.returncode == 0, (proc.stdout, proc.stderr)
    assert history.is_file() and f"{name} value=" in (tmp_path / "s.md").read_text()
