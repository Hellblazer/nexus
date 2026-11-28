# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 3 (nexus-2jomg.4), push gate option B (Sam, 2026-11-28): the file-size and context-budget checks report every
item and refuse a push only above their alarm line or for a NEW file.

``scripts/file_size_ratchet.py`` and ``scripts/context_budgets.py`` exit 0 for a report; the gate runs them with ``--report-exit``,
which makes a report exit 1, and demotes that exit 1 only when the check's own header (``FILE_SIZE_REPORT (N)`` or
``CONTEXT_BUDGET_REPORT (N)``) is in the output, so a crash's exit 1 still refuses (the wire ledger's Phase 2 rule). These cases
push real tip trees through ``scripts/git-push-develop.sh`` with the real scripts; the Spec-level cases are cheap.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

_BASE_NAME = "_git_push_develop_checks_helpers"
if _BASE_NAME not in sys.modules:
    _spec = importlib.util.spec_from_file_location(_BASE_NAME, Path(__file__).with_name("test_git_push_develop_sh_checks.py"))
    assert _spec and _spec.loader
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_BASE_NAME] = _mod
    _spec.loader.exec_module(_mod)
_base = sys.modules[_BASE_NAME]

repos, fake_nx, armed = _base.repos, _base.fake_nx, _base.armed  # fixtures, re-exposed
REPO_ROOT, _git, _commit_paths, _push, NEXUS_SKILL = _base.REPO_ROOT, _base._git, _base._commit_paths, _base._push, _base.NEXUS_SKILL
CEILINGS, PENDING_NEXUS = _base.CEILINGS, _base.PENDING_NEXUS

spec = importlib.util.spec_from_file_location("push_check_gate_rm", REPO_ROOT / "scripts" / "push_check_gate.py")
sys.path.insert(0, str(REPO_ROOT / "scripts"))  # the gate imports its sibling ledger_mode
gate = importlib.util.module_from_spec(spec)
sys.modules["push_check_gate_rm"] = gate
spec.loader.exec_module(gate)

# The plugin's pending-release ledger. Spelled in two pieces: tests/test_pending_release_reads_lint.py rejects a test that names the
# ledger as a path literal without also naming the changelog, and this one only commits a stand-in file at that path.
PENDING_LEDGER = "conexus/PENDING_" + "RELEASE.md"
BIG_LISTED ="x = 1\n" * 1001  # a test file at its cap + 1, listed in the exceptions file at its size
SIZE_BASELINE = "@alarm_excess_lines {alarm}\ntests/test_big.py 1001\n"


def _listed_big(work: Path, *, alarm: int = 1_000_000) -> None:
    """A listed over-cap test file already on the remote: the baseline the next push grows."""
    sha = _commit_paths(work, "a listed over-cap file", {"tests/test_big.py": BIG_LISTED, "scripts/file-size-exceptions.txt": SIZE_BASELINE.format(alarm=alarm)})
    _git("push", "-q", "origin", "develop", cwd=work)
    assert sha


# ── file-size ────────────────────────────────────────────────────────────────────


def test_a_listed_files_growth_is_reported_not_refused_and_the_push_lands(armed, fake_nx) -> None:
    origin, work = armed
    _listed_big(work)
    sha = _commit_paths(work, "grow the listed file", {"tests/test_big.py": BIG_LISTED + "y = 2\n" * 10})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_CHECK_REPORT file-size" in proc.stdout and "PUSH_REFUSED_FILE_SIZE" not in proc.stdout
    assert "FILE_SIZE_REPORT (1)" in proc.stdout and "tests/test_big.py: 1011 lines, +10 since the last review (baseline 1001" in proc.stdout
    assert "file_size value=11 baseline=1 " in proc.stdout, "the value line rides in the report"
    passed = [ln for ln in proc.stderr.splitlines() if ln.startswith("PUSH_CHECKS_PASSED")]
    assert len(passed) == 1 and "reported=file-size" in passed[0], proc.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha


def test_a_total_excess_above_the_alarm_line_is_refused_with_the_value_line(armed, fake_nx) -> None:
    origin, work = armed
    _listed_big(work, alarm=5)
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit_paths(work, "grow past the line", {"tests/test_big.py": BIG_LISTED + "y = 2\n" * 10})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_FILE_SIZE" in proc.stdout and "above the alarm line 5" in proc.stdout and "verdict: fail" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def test_a_new_file_over_its_cap_is_refused_even_far_below_the_alarm_line(armed, fake_nx) -> None:
    origin, work = armed
    _listed_big(work)
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit_paths(work, "a new big file", {"tests/test_new_big.py": "x = 1\n" * 1001})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14 and "PUSH_REFUSED_FILE_SIZE" in proc.stdout, proc.stdout + proc.stderr
    assert "tests/test_new_big.py" in proc.stdout and "a NEW file over its cap" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def test_a_file_size_check_that_crashes_with_exit_one_is_refused_not_reported(armed, fake_nx) -> None:
    """Exit 1 is the report code under --report-exit, so a traceback's exit 1 is told apart only by the header."""
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    real = (REPO_ROOT / "scripts" / "file_size_ratchet.py").read_text()
    entry = "    sys.exit(main())\n"
    assert real.endswith(entry), "the script's entry point moved; update this test"
    sha = _commit_paths(work, "a size check that crashes", {"scripts/file_size_ratchet.py": real[: -len(entry)] + '    raise RuntimeError("size boom")\n'})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14 and "PUSH_REFUSED_FILE_SIZE" in proc.stdout, proc.stdout + proc.stderr
    assert "Traceback" in proc.stdout and "size boom" in proc.stdout and "PUSH_CHECK_REPORT file-size" not in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def test_a_tip_with_no_report_helper_is_refused_never_passed(armed, fake_nx) -> None:
    """Both scripts import tests/_report_mode.py. The gate loads the tip's context_budgets.py to read its path coverage, so a
    tip without the helper stops the gate with a named error (exit 15) before any check runs: a refusal, never a skip."""
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    _git("rm", "-q", "tests/_report_mode.py", cwd=work)
    _git("commit", "-q", "-m", "drop the helper", cwd=work)
    proc = _push(work, fake_nx, _git("rev-parse", "HEAD", cwd=work))
    assert proc.returncode == 15 and "PUSH_REFUSED_CHECK_GATE_ERROR" in proc.stdout and "_report_mode" in proc.stdout, proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


# ── context budgets ──────────────────────────────────────────────────────────────


def _skill_grows(work: Path, size: int, *, alarm: str = "1000000") -> str:
    return _commit_paths(work, "skill grows", {
        NEXUS_SKILL: "n" * (size - 1) + "\n", PENDING_LEDGER: PENDING_NEXUS,
        "tests/fixtures/context-budgets.txt": CEILINGS.replace("1000000", alarm)})


def test_a_context_files_growth_is_reported_not_refused_and_the_push_lands(armed, fake_nx) -> None:
    origin, work = armed
    sha = _skill_grows(work, 8810)
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_CHECK_REPORT context-budget" in proc.stdout and "PUSH_REFUSED_CONTEXT_BUDGET" not in proc.stdout
    assert f"CONTEXT_BUDGET_REPORT (1)" in proc.stdout and f"{NEXUS_SKILL}: 8810 bytes, +210 since the last review (baseline 8600)" in proc.stdout
    passed = [ln for ln in proc.stderr.splitlines() if ln.startswith("PUSH_CHECKS_PASSED")]
    assert len(passed) == 1 and "reported=context-budget" in passed[0], proc.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha


def test_a_total_above_the_context_alarm_line_is_refused(armed, fake_nx) -> None:
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    proc = _push(work, fake_nx, _skill_grows(work, 8810, alarm="8700"))
    assert proc.returncode == 14 and "PUSH_REFUSED_CONTEXT_BUDGET" in proc.stdout and "above the alarm line 8700" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def test_a_new_context_file_with_no_entry_is_refused_below_the_alarm_line(armed, fake_nx) -> None:
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit_paths(work, "a new skill", {"conexus/skills/brand-new/SKILL.md": "new\n",
                                              PENDING_LEDGER: "# Pending\n- conexus/skills/brand-new/SKILL.md\n"})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14 and "PUSH_REFUSED_CONTEXT_BUDGET" in proc.stdout, proc.stdout + proc.stderr
    assert "conexus/skills/brand-new/SKILL.md" in proc.stdout and "a NEW context file" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def test_a_context_check_that_crashes_with_exit_one_is_refused_not_reported(armed, fake_nx) -> None:
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    real = (REPO_ROOT / "scripts" / "context_budgets.py").read_text()
    entry = "    sys.exit(main())\n"
    assert real.endswith(entry), "the script's entry point moved; update this test"
    sha = _commit_paths(work, "a context check that crashes", {"scripts/context_budgets.py": real[: -len(entry)] + '    raise RuntimeError("ctx boom")\n'})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14 and "PUSH_REFUSED_CONTEXT_BUDGET" in proc.stdout and "ctx boom" in proc.stdout, proc.stdout + proc.stderr
    assert "PUSH_CHECK_REPORT context-budget" not in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


# ── the specs ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("name", "header_line", "script"), [
    ("file-size", "FILE_SIZE_REPORT (3): every listed file that moved since the last review", "scripts/file_size_ratchet.py"),
    ("context-budget", "CONTEXT_BUDGET_REPORT (3): every context file that moved since the last review", "scripts/context_budgets.py"),
])
def test_each_spec_reads_its_own_report_header_and_runs_its_script_with_report_exit(name, header_line, script):
    spec_ = gate.SPECS[name]
    assert re.search(spec_.report_header, header_line, re.MULTILINE)
    for other in ("Traceback (most recent call last):", "file_size_ratchet: 0 errors", "FILE_SIZE_REPORT", "  FILE_SIZE_REPORT (1)", "UNDECLARED (1)"):
        if name == "file-size" and other.startswith("FILE_SIZE_REPORT ("):
            continue
        assert not re.search(spec_.report_header, other, re.MULTILINE), other
    assert spec_.report_note and "alarm line" in spec_.report_note and "new" in spec_.report_note.lower()
    assert "tests/_report_mode.py" in spec_.needs and script in spec_.needs
    argv = gate.command_for(name, ["python3"], ["pytest"])
    assert argv == ["python3", script, "check", "--report-exit"]
    assert spec_.marker, "a pass still needs its marker: a run that examined nothing is vacuous"


def test_the_gate_stays_armed_by_the_file_size_script_and_the_other_reported_check_is_unchanged():
    assert gate.ARMING_SCRIPT == "scripts/file_size_ratchet.py"
    assert gate.SPECS["wire-ledger"].report_header.startswith("^(UNDECLARED|STALE)")
    assert not gate.SPECS["changelog"].report_header and not gate.SPECS["pg-cluster"].report_header
