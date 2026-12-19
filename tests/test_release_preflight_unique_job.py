# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.14; .github/workflows/ci.yml,tests/e2e/release-preflight.sh
# class: U
"""nexus-zzbtl.14: the two legs of the 0c hand preflight that nothing else covers run as a CI job on PRs into main.

``wire-ledger-shipped`` and ``mineru-weights-published`` are the legs of ``tests/e2e/release-preflight.sh`` with no other
home (the rest of 0c is covered by stage-0 ``--release`` and PR CI). They become the ``release-preflight-unique`` job of
ci.yml: it runs only on a pull request whose base is main, is not a required check, and is a REPORT job (owner: release),
so a red lists findings and never blocks the merge. ``release-preflight.sh --only <leg>[,<leg>]`` runs exactly the named
legs and fails loud on a name it does not know.

Three groups: the shape of the job in the parsed workflow, the ``--only`` flag against the script with stub ``uv``/``git``
(tests/_release_preflight_run.py), and the job's report step run under bash against a stub preflight so what it DOES with a
red or a vacuous run is asserted, not what its text says.
"""
from __future__ import annotations

import re
import stat
from pathlib import Path

import pytest

from scripts.check_release_ci_evidence import REQUIRED_CHECK_CONTEXTS
from tests._release_preflight_run import run_release_preflight
from tests._workflow_steps import REPO_ROOT, load_workflow, run_step

JOB = "release-preflight-unique"
LEGS = "wire-ledger-shipped,mineru-weights-published"
PR_INTO_MAIN = "github.event_name == 'pull_request' && github.base_ref == 'main'"
CI = load_workflow("ci.yml")
JOB_DOC = CI["jobs"].get(JOB, {})
_LEG_LINE = re.compile(r"^\s*\[(PASS|FAIL|SKIP)\] (\S+)", re.MULTILINE)


def _legs_reported(stdout: str) -> list[str]:
    return [m.group(2) for m in _LEG_LINE.finditer(stdout)]


# --- (a) the shape of the job -------------------------------------------------------------------------------------

def test_job_exists() -> None:
    assert JOB in CI["jobs"], f"ci.yml must carry the {JOB} job (nexus-zzbtl.14)"


def test_job_runs_only_on_pull_requests_into_main() -> None:
    condition = JOB_DOC.get("if", "").strip()
    assert condition == PR_INTO_MAIN
    assert condition.count("&&") == 1 and "||" not in condition


def test_job_calls_both_legs_through_only() -> None:
    runs = "\n".join(s.get("run", "") for s in JOB_DOC["steps"])
    assert f"release-preflight.sh --only {LEGS}" in runs, "the job must run exactly the two unique legs through --only"
    assert len(re.findall(r"release-preflight\.sh", runs)) == 1 or "--only" in runs


def test_job_is_not_a_required_check() -> None:
    # pytest-gate is main's one required context; a job it needs is evaluated by it, so the job must not be in `needs`.
    gate = CI["jobs"]["pytest-gate"]
    assert JOB not in gate["needs"]
    assert JOB not in "\n".join(s.get("run", "") for s in gate["steps"])
    assert all(JOB not in (j.get("needs") or []) for j in CI["jobs"].values() if isinstance(j.get("needs"), list))
    assert all(JOB != j.get("needs") for j in CI["jobs"].values())
    assert JOB not in REQUIRED_CHECK_CONTEXTS
    assert JOB_DOC.get("name", JOB) not in REQUIRED_CHECK_CONTEXTS


def test_job_is_report_mode_by_placement_and_says_so() -> None:
    """Report mode (AGENTS.md hot rule on a new check), the shape of ``test-class-a-report``: non-blocking because the job
    is outside pytest-gate's ``needs`` and REQUIRED_CHECK_CONTEXTS, and the step warns on a red and fails only on an empty
    run. A job-level ``continue-on-error`` would render that empty-run failure green, so it must be absent."""
    assert "continue-on-error" not in JOB_DOC
    assert all("continue-on-error" not in s for s in JOB_DOC["steps"])
    assert JOB not in CI["jobs"]["pytest-gate"]["needs"]
    assert JOB not in REQUIRED_CHECK_CONTEXTS
    text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    header = text.split(f"\n  {JOB}:\n", 1)[1].split("\n    name:", 1)[0].lower()
    assert "owner: release" in header and "report mode" in header
    assert "2026-12-15" in header, "the comment names the incident it answers"


def test_job_follows_ci_cost_discipline() -> None:
    assert JOB_DOC["runs-on"] == "ubuntu-latest", "no premium runner for a seconds-scale check"
    assert JOB_DOC.get("timeout-minutes"), "an unbounded job can hold a release PR"
    assert JOB_DOC.get("permissions") == {"contents": "read"}
    assert "strategy" not in JOB_DOC
    # The workflow-level concurrency group cancels a superseded PR run; the job must not opt out of it.
    assert CI["concurrency"]["cancel-in-progress"]
    assert "concurrency" not in JOB_DOC


def test_job_checks_out_tags_for_the_release_tree_leg() -> None:
    checkout = next(s for s in JOB_DOC["steps"] if "actions/checkout" in s.get("uses", ""))
    assert checkout["with"]["fetch-depth"] == 0, "wire-ledger-shipped reads tags and ancestry"


# --- (b) --only runs exactly the named legs -----------------------------------------------------------------------

def test_only_runs_exactly_the_named_legs(tmp_path: Path) -> None:
    run = run_release_preflight(tmp_path, args=("--only", LEGS))
    assert run.proc.returncode == 0, run.proc.stdout + run.proc.stderr
    assert _legs_reported(run.proc.stdout) == ["wire-ledger-shipped", "mineru-weights-published"]
    assert [argv for _mode, argv in run.calls] == [
        "run python scripts/check_wire_contract_pairing.py --release-tree",
        "run python scripts/publish-mineru-weights.py --check-published",
    ]


def test_only_one_leg_runs_that_leg_alone(tmp_path: Path) -> None:
    run = run_release_preflight(tmp_path, args=("--only", "mineru-weights-published"))
    assert _legs_reported(run.proc.stdout) == ["mineru-weights-published"]
    assert len(run.calls) == 1 and "publish-mineru-weights.py" in run.calls[0][1]


def test_only_takes_any_leg_of_the_script(tmp_path: Path) -> None:
    run = run_release_preflight(tmp_path, args=("--only", "ruff-src,wire-contract-pairing"))
    assert sorted(_legs_reported(run.proc.stdout)) == ["ruff-src", "wire-contract-pairing"]
    assert sorted(argv for _mode, argv in run.calls) == [
        "run python scripts/check_wire_contract_pairing.py",
        "run ruff check src",
    ]


def test_only_reports_a_red_leg_and_exits_one(tmp_path: Path) -> None:
    run = run_release_preflight(tmp_path, args=("--only", LEGS), mineru_rc=1)
    assert run.proc.returncode == 1
    assert "PREFLIGHT FAILED" in run.proc.stdout and "mineru-weights-published" in run.proc.stdout


def test_only_an_unverifiable_leg_is_unverified_not_passed(tmp_path: Path) -> None:
    run = run_release_preflight(tmp_path, args=("--only", LEGS), mineru_rc=2)
    assert run.proc.returncode == 2
    assert "PREFLIGHT UNVERIFIED" in run.proc.stdout and "PREFLIGHT PASSED" not in run.proc.stdout


def test_the_script_keeps_no_verdict_marker(tmp_path: Path) -> None:
    """The HEAD-bound marker the battery used to trust is gone (nexus-zzbtl.15); neither a full nor an --only run writes one."""
    from tests._release_preflight_run import SCRIPT  # noqa: PLC0415

    assert "release-preflight-verdict" not in SCRIPT.read_text(encoding="utf-8")
    marker = tmp_path / "verdict"
    git = f'#!/bin/bash\ncase "$*" in *--git-path*) echo "{marker}" ;; esac\nexit 0\n'
    run = run_release_preflight(tmp_path, args=("--only", LEGS), git_stub=git)
    assert run.proc.returncode == 0, run.proc.stdout + run.proc.stderr
    assert not marker.exists()


# --- (c) an unknown name fails loud -------------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["no-such-leg", "wire-ledger-shipped,no-such-leg", "no-such-leg,wire-ledger-shipped"])
def test_only_unknown_leg_exits_nonzero_naming_it_and_runs_nothing(tmp_path: Path, value: str) -> None:
    run = run_release_preflight(tmp_path, args=("--only", value))
    assert run.proc.returncode not in (0, 1, 2), "a usage error must be distinguishable from a red or unverified leg"
    assert "no-such-leg" in run.proc.stdout + run.proc.stderr
    assert run.calls == [], f"nothing may run when a name is unknown: {run.calls}"
    assert _legs_reported(run.proc.stdout) == []


@pytest.mark.parametrize("args", [("--only",), ("--only", ""), ("--only", ","), ("--bogus-flag",)])
def test_only_without_a_usable_value_and_unknown_flags_fail_loud(tmp_path: Path, args: tuple[str, ...]) -> None:
    run = run_release_preflight(tmp_path, args=args)
    assert run.proc.returncode not in (0, 1, 2)
    assert run.calls == []


def test_unknown_leg_error_lists_the_known_names(tmp_path: Path) -> None:
    run = run_release_preflight(tmp_path, args=("--only", "no-such-leg"))
    out = run.proc.stdout + run.proc.stderr
    assert "wire-ledger-shipped" in out and "mineru-weights-published" in out


# --- the job's report step ----------------------------------------------------------------------------------------

def _report_step() -> dict:
    return next(s for s in JOB_DOC["steps"] if "release-preflight.sh" in s.get("run", ""))


def _run_report_step(tmp_path: Path, script_body: str):
    script = tmp_path / "tests" / "e2e" / "release-preflight.sh"
    script.parent.mkdir(parents=True)
    script.write_text(script_body)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return run_step(_report_step(), cwd=tmp_path)


_GOOD = "#!/bin/bash\necho '  [PASS] wire-ledger-shipped'\necho '  [PASS] mineru-weights-published'\necho PREFLIGHT PASSED\n"
_RED = ("#!/bin/bash\necho '  [FAIL] wire-ledger-shipped -- an Unshipped entry ships'\n"
        "echo '  [PASS] mineru-weights-published'\necho PREFLIGHT FAILED\nexit 1\n")
_UNVERIFIED = ("#!/bin/bash\necho '  [PASS] wire-ledger-shipped'\n"
               "echo '  [SKIP] mineru-weights-published -- UNVERIFIED: no network'\nexit 2\n")


def test_report_step_passes_a_clean_run_silently(tmp_path: Path) -> None:
    proc = _run_report_step(tmp_path, _GOOD)
    assert proc.returncode == 0 and "::warning" not in proc.stdout


@pytest.mark.parametrize("body", [_RED, _UNVERIFIED], ids=["red", "unverified"])
def test_report_step_turns_a_red_into_a_warning_and_exits_zero(tmp_path: Path, body: str) -> None:
    proc = _run_report_step(tmp_path, body)
    assert proc.returncode == 0, "report mode: a red must not fail the job"
    assert "::warning" in proc.stdout


def test_report_step_fails_loud_when_the_run_examined_too_little(tmp_path: Path) -> None:
    """A report over nothing must not read as green: a crash before any leg line, or only one leg, is an error."""
    nothing = _run_report_step(tmp_path, "#!/bin/bash\necho 'uv: command not found'\nexit 127\n")
    assert nothing.returncode == 1 and "::error" in nothing.stdout
    one = _run_report_step(tmp_path / "one", "#!/bin/bash\necho '  [PASS] wire-ledger-shipped'\nexit 0\n")
    assert one.returncode == 1 and "::error" in one.stdout
