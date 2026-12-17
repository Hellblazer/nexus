# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/git-push-develop.sh --plan`` (nexus-zzbtl): every proof the outbound diff needs, with its command line, and no check run.

Today a session learns at push time, one refusal at a time, that its docs proof had the wrong flags and that new test files want a
stress proof. ``--plan`` runs the gate's own selection (``select()``, the docs-reader file list, the write-seam trigger and the
stress leg's report) against ``origin/develop..HEAD``, prints the checks that will run and each proof with its three-step recipe,
runs none of them and pushes nothing. End to end on the fixture repositories of ``test_git_push_develop_sh_checks.py``.
"""
from __future__ import annotations

import importlib.util
import io
import re
import sys
import tempfile
from pathlib import Path

import pytest

import _push_check_plan as plan_mod
import push_check_gate as gate

_NAME = "_git_push_develop_checks_helpers"
if _NAME not in sys.modules:
    _spec = importlib.util.spec_from_file_location(_NAME, Path(__file__).with_name("test_git_push_develop_sh_checks.py"))
    assert _spec and _spec.loader
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_NAME] = _mod
    _spec.loader.exec_module(_mod)
_h = sys.modules[_NAME]

repos = _h.repos            # fixtures, re-exposed
fake_nx = _h.fake_nx
armed = _h.armed
_commit_paths, _push, _git, _records, _calls, _worktrees, _tmp_left = (
    _h._commit_paths, _h._push, _h._git, _h._records, _h._calls, _h._worktrees, _h._tmp_left)
SEAM_PATH = _h.SEAM_PATH
EMPTY_LEDGER = _h.EMPTY_LEDGER
SUBSTRATE_STUB = _h.SUBSTRATE_STUB


def _plan(work: Path, fake_nx, *argv: str):
    return _push(work, fake_nx, "--plan", *argv)


def test_a_docs_diff_plans_the_docs_proof_with_a_parallel_command_and_runs_nothing(armed, fake_nx) -> None:
    origin, work = armed
    _commit_paths(work, "a doc", {"docs/notes.md": "words\n"})
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    proc = _plan(work, fake_nx)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = proc.stdout
    assert "PUSH_PLAN" in out and "docs-readers" in out and "cloud-leg" in out
    # The checks that will run, with their reproduce command; the proof legs, with three steps each.
    assert "uv run python scripts/file_size_ratchet.py check" in out and "tests/scripts/test_cloud_leg.py" in out
    assert "lab-remote --host chas! -c lab-s -- true" in out and "scripts/build-gate-jar.sh --lab-run lab-m" in out
    assert "uv run pytest -n auto -o addopts= -m \"not integration and not slow and not class_a\" tests/" in out
    assert "tests/test_reader_00.py" in out and "--proof docs.json" in out
    assert "write-seam" not in out, "a docs diff does not reach the write-seam path filter"
    # Nothing ran, nothing was pushed, nothing was recorded, nothing was left behind.
    assert "PUSH_CHECKS_PASSED" not in proc.stderr and "PUSH_CHECKS_REFUSED" not in proc.stderr and "PUSH_OK n=" not in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before
    assert _records(fake_nx[1]) == [] and _calls(fake_nx[1]) == []
    assert _tmp_left(work) == [] and len([w for w in _worktrees(work)]) == 1


def test_a_write_seam_diff_plans_the_serial_seam_recipe(armed, fake_nx) -> None:
    _origin, work = armed
    _commit_paths(work, "seam", {SEAM_PATH: "class C {}\n"})
    proc = _plan(work, fake_nx)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "write-seam" in proc.stdout and "env NX_REQUIRE_SERVICE_JAR=1 python3 scripts/watched_pytest.py --status seam.json" in proc.stdout
    assert " -n auto" not in proc.stdout.split("write-seam", 1)[1].split("PUSH_PLAN push", 1)[0]
    assert "--proof seam.json" in proc.stdout


def test_a_new_test_file_plans_the_stress_proof(armed, fake_nx) -> None:
    _origin, work = armed
    _commit_paths(work, "a test", {"tests/test_z.py": "def test_z():\n    pass\n"})
    proc = _plan(work, fake_nx)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "stress-new-tests" in proc.stdout and "tests/test_z.py" in proc.stdout
    assert "lab-remote --host chas! -c lab-4c8g --fetch stress.json" in proc.stdout and "scripts/build-gate-jar.sh --lab-run" in proc.stdout
    assert "--proof stress.json" in proc.stdout


def test_a_red_check_is_listed_to_run_and_does_not_refuse_the_plan(armed, fake_nx) -> None:
    """The plan runs no check: a 1001-line test file is a file-size red at a push and only a line in the plan."""
    _origin, work = armed
    _commit_paths(work, "big", {"tests/test_big.py": "x = 1\n" * 1001})
    proc = _plan(work, fake_nx)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_REFUSED" not in proc.stdout and "file-size" in proc.stdout


def _step1_line(stdout: str) -> str:
    """The pasteable push command of the plan's step 1 of 2: what follows the label's colon."""
    label = next(ln for ln in stdout.splitlines() if ln.startswith("PUSH_PLAN push, step 1 of 2"))
    return label.split("): ", 1)[1]


def test_the_plan_labels_the_push_command_as_step_one_of_two_and_lists_the_range_s_shas(armed, fake_nx) -> None:
    _origin, work = armed
    first = _commit_paths(work, "a doc", {"docs/notes.md": "words\n"})
    second = _commit_paths(work, "seam", {SEAM_PATH: "class C {}\n"})
    proc = _plan(work, fake_nx)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    line = _step1_line(proc.stdout)
    assert "exits 7" in proc.stdout and "step 2 of 2" in proc.stdout
    assert "--allowed-paths-from-range" in line and "--proof docs.json" in line and "--proof seam.json" in line and line.endswith(f"{first} {second}"), line


def test_a_proof_the_caller_already_passed_is_not_repeated_in_the_push_line(armed, fake_nx, tmp_path) -> None:
    _origin, work = armed
    _commit_paths(work, "a doc", {"docs/notes.md": "words\n"})
    given = tmp_path / "docs.json"
    given.write_text("{}")
    line = _step1_line(_plan(work, fake_nx, "--proof", str(given)).stdout)
    assert line.count("docs.json") == 1 and str(given) in line, line


def test_the_stress_proof_is_optional_in_the_plan_and_never_in_the_push_line(armed, fake_nx) -> None:
    _origin, work = armed
    _commit_paths(work, "a test", {"tests/test_z.py": "def test_z():\n    pass\n"})
    out = _plan(work, fake_nx).stdout
    assert "PUSH_CHECK_REPORT" not in out, "the plan's own words: the report token belongs to the push"
    assert "PUSH_PLAN proof stress-new-tests (optional: report mode, it never refuses a push; the run takes up to 30 minutes" in out
    assert "add --proof stress.json to the push command" in out
    assert "stress.json" not in _step1_line(out), "an optional proof is not in the required --proof list"


def test_the_plan_states_its_limits_with_the_base_and_warns_about_a_dirty_worktree(armed, fake_nx) -> None:
    _origin, work = armed
    _commit_paths(work, "a doc", {"docs/notes.md": "words\n"})
    base12 = _git("rev-parse", "origin/develop", cwd=work)[:12]
    clean = _plan(work, fake_nx).stdout
    assert "WARNING" not in clean
    assert "PUSH_PLAN limits:" in clean and f"over base {base12}" in clean and "this plan is for tip".lower() in clean.lower()
    for fragment in ("develop move forces a rebase", "only the docs-readers proof can carry", "after your final commit", "stage 0 (--stage0 enforce exits 16)",
                     "scope-audit step", "scrub gate", "develop-red hold", "the lock", "missing project interpreter", "ignores --skip-*", "--ledger-report"):
        assert fragment in clean, fragment
    (work / "docs.json").write_text("{}")             # the recipe's own output at the root is not a dirty checkout (watched_pytest's rule)
    (work / "run.log").write_text("x\n")
    assert "WARNING" not in _plan(work, fake_nx).stdout
    (work / "scratch.txt").write_text("x\n")
    dirty = _plan(work, fake_nx).stdout
    assert "PUSH_PLAN WARNING: this worktree is not clean" in dirty and "tree_dirty" in dirty


@pytest.mark.parametrize(("paths", "expect"), [
    ({"src/nexus/x.py": "x = 1\n"}, "ruff"),
    ({"conexus/skills/catalog/SKILL.md": "catalog 2\n"}, "plugin-ledger"),
    ({"docs/wire-contract-pending.md": EMPTY_LEDGER + "\n"}, "wire-ledger"),
    ({"tests/_engine_substrate.py": SUBSTRATE_STUB + "# x\n"}, "pg-cluster"),
    ({"docs/notes.md": "words\n"}, "cloud-leg"),
], ids=["src", "conexus", "wire-ledger", "cluster-setup", "docs"])
def test_the_plan_prints_exactly_the_run_checks_the_gate_selects(armed, paths: dict[str, str], expect: str) -> None:
    """The plan's loop once dropped seven checks and every other test stayed green: its printed names are compared with select_checks'."""
    _origin, work = armed
    _commit_paths(work, "a change", paths)
    base, tip = "refs/remotes/origin/develop", _git("rev-parse", "HEAD", cwd=work)
    out, err = io.StringIO(), io.StringIO()
    with tempfile.TemporaryDirectory() as plan_dir, tempfile.TemporaryDirectory() as sel_dir:
        assert plan_mod.run_plan(gate, work, base, tip, Path(plan_dir), sys.executable, out, err) == 0
        with gate.Tree(work, tip, Path(sel_dir)) as tree:
            _, selected = gate.select_checks(work, base, tip, tree)
    wanted = [n for n in selected if gate.SPECS[n].kind == "run"]
    printed = re.findall(r"^  ([a-z-]+) \(selected by ", out.getvalue(), re.M)
    assert printed == wanted and expect in wanted and len(wanted) >= 5, (printed, wanted)
    proofs = re.findall(r"^PUSH_PLAN proof ([a-z-]+) \(selected by ", out.getvalue(), re.M)
    assert proofs == [n for n in selected if gate.SPECS[n].kind == "proof"]
    _git("reset", "-q", "--hard", "HEAD~1", cwd=work)


def test_the_plan_of_an_empty_range_is_the_noop_exit_zero(armed, fake_nx) -> None:
    _origin, work = armed
    proc = _plan(work, fake_nx)
    assert proc.returncode == 0 and "PUSH_NOOP" in proc.stdout, proc.stdout + proc.stderr


def test_the_plan_takes_no_shas(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "note", {"README.md": "hello\n"})
    proc = _plan(work, fake_nx, sha)
    assert proc.returncode == 64 and "PUSH_REFUSED_USAGE" in proc.stdout and "--plan takes no shas" in proc.stdout, proc.stdout + proc.stderr


def test_the_plan_takes_no_value(armed, fake_nx) -> None:
    _origin, work = armed
    _commit_paths(work, "note", {"README.md": "hello\n"})
    proc = _push(work, fake_nx, "--plan=1")
    assert proc.returncode == 64 and "PUSH_REFUSED_USAGE" in proc.stdout and "--plan takes no value" in proc.stdout, proc.stdout + proc.stderr


# ── the refusals and the report point at it ──────────────────────────────────

POINTER = "scripts/git-push-develop.sh --source refs/heads/develop --plan"   # a push with no --source reads the local branch: so does its plan


def test_a_refusal_for_a_missing_proof_ends_by_pointing_to_the_plan(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "a doc", {"docs/notes.md": "words\n"})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14 and "PUSH_REFUSED_DOCS_READERS" in proc.stdout
    assert proc.stdout.rstrip().splitlines()[-1].endswith(POINTER), proc.stdout


def test_a_check_red_ends_by_pointing_to_the_plan(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "big", {"tests/test_big.py": "x = 1\n" * 1001})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14 and "PUSH_REFUSED_FILE_SIZE" in proc.stdout
    assert proc.stdout.rstrip().splitlines()[-1].endswith(POINTER), proc.stdout


def test_the_pointer_carries_the_push_s_own_source_and_drops_the_one_that_is_the_plan_default(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "big", {"tests/test_big.py": "x = 1\n" * 1001})
    head = _push(work, fake_nx, "--source", "HEAD", sha)
    assert head.returncode == 14 and head.stdout.rstrip().splitlines()[-1].endswith("scripts/git-push-develop.sh --plan"), head.stdout
    other = _push(work, fake_nx, "--source", "refs/heads/develop", "--remote", "origin", sha)
    assert other.stdout.rstrip().splitlines()[-1].endswith(POINTER), other.stdout


def test_a_gate_error_names_the_plan_too(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "note", {"README.md": "hello\n"})
    proc = _push(work, fake_nx, sha, env={"NX_PUSH_CHECK_PYTHON": "/nonexistent/python"})
    assert proc.returncode == 15 and "PUSH_REFUSED_CHECK_GATE_ERROR" in proc.stdout, proc.stdout + proc.stderr
    assert proc.stdout.rstrip().splitlines()[-1].endswith(POINTER), proc.stdout


def test_a_gate_that_fails_before_it_can_judge_the_tip_names_the_plan(armed, fake_nx, tmp_path) -> None:
    """The `*)` case after the gate call: an exit other than 0, 14 and 15. The interpreter passes the version probe (`-c`) and then dies with 3."""
    _origin, work = armed
    fake_python = tmp_path / "python-that-dies"
    fake_python.write_text('#!/bin/sh\n[ "$1" = "-c" ] && exit 0\nexit 3\n')
    fake_python.chmod(0o755)
    sha = _commit_paths(work, "note", {"README.md": "hello\n"})
    proc = _push(work, fake_nx, sha, env={"NX_PUSH_CHECK_PYTHON": str(fake_python)})
    assert proc.returncode == 15 and "the check gate failed (exit 3) before it could judge the tip" in proc.stdout, proc.stdout + proc.stderr
    assert proc.stdout.rstrip().splitlines()[-1].endswith(POINTER), proc.stdout


def test_the_exit_seven_listing_names_the_plan(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "note", {"README.md": "hello\n"})
    proc = _push(work, fake_nx, "--allowed-paths-from-range", sha, env={"NX_PUSH_SKIP_SCOPE_AUDIT": ""})
    assert proc.returncode == 7 and "PUSH_REFUSED_SCOPE" in proc.stdout, proc.stdout + proc.stderr
    assert proc.stdout.rstrip().splitlines()[-1].endswith(POINTER), proc.stdout


def test_the_stress_report_ends_by_pointing_to_the_plan(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "a test", {"tests/test_z.py": "def test_z():\n    pass\n"})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = proc.stdout.split("PUSH_CHECK_REPORT stress-new-tests", 1)[1]
    assert f"without running anything: {POINTER}." in report


# ── a check close to its limit (nexus-zzbtl) ──

def test_a_passing_check_above_seventy_percent_of_its_limit_is_noted_by_the_gate(armed, monkeypatch: pytest.MonkeyPatch) -> None:
    """run_gate end to end on a real tip tree, with the checks' own run replaced by an outcome of a chosen length."""
    _origin, work = armed
    sha = _commit_paths(work, "a doc", {"docs/notes.md": "words\n"})
    monkeypatch.delenv("NX_PUSH_CHECK_TIMEOUT_S", raising=False)
    seconds = {"cloud-leg": 240.0, "changelog": 2.0}
    monkeypatch.setattr(gate, "run_check", lambda spec, *a, **k: gate.Outcome(spec.name, True, "", seconds.get(spec.name, 1.0)))
    out, err = io.StringIO(), io.StringIO()
    with tempfile.TemporaryDirectory() as wd:
        gate.run_gate(work, "refs/remotes/origin/develop", sha, [], {}, Path(wd), sys.executable, out, err)
    notes = [ln for ln in err.getvalue().splitlines() if ln.startswith("PUSH_CHECK_NOTE") and "of its" in ln]
    assert len(notes) == 1 and notes[0].startswith("PUSH_CHECK_NOTE cloud-leg took 240s of its 300s limit (80%)"), err.getvalue()
    assert "cloud-leg(240.0s)" in err.getvalue(), "the elapsed time is printed as before"
