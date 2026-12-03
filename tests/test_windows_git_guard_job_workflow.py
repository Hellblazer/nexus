# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: nexus-h0krx.1,nexus-h0krx.2; .github/workflows/windows-pg-bundle-rehearsal.yml
# class: A
"""The git-guard routing tests' native-Windows job (git-guard-windows in windows-pg-bundle-rehearsal.yml).

Split from tests/test_windows_release_legs_workflow.py, which is at its file-size cap. The switch and
pull_request properties that hold for every job on the win-release label are pinned there; this pins the
job's own shape. The three routing files are spawn-bound (about 17,000 process starts, 1753 s serially on
native Windows), so they run under xdist in a job of their own rather than in conformance's serial set; the three
RDR-260 target-rule files (unit, oracle, rule) run in the same step.
"""
from __future__ import annotations

import re

from tests.test_windows_release_legs_workflow import (
    LABEL, REHEARSAL, REPO, RIDES_ALONG, SWITCH, WINDOWS_XDIST_SET, _doc, _triggers,
)


def test_the_git_guard_tests_run_natively_under_xdist_in_a_job_of_their_own_with_a_floor() -> None:
    """The three git-guard files are spawn-bound: 1753 s serially on native Windows, 673 s at -n 8 (process
    starts scale poorly there). A job of their own keeps them out of conformance's serial set and its timeout."""
    doc = _doc(REHEARSAL)
    job = doc["jobs"]["git-guard-windows"]
    conformance = doc["jobs"]["conformance"]
    assert job["runs-on"] == LABEL
    # The same gate as conformance, so it runs exactly when conformance does (the triggers are the workflow's).
    assert job["if"] == conformance["if"]
    assert "github.actor == 'Hellblazer'" in job["if"] and SWITCH in job["if"]
    assert "needs" not in job and "needs" not in conformance, "a red in either is the run's red; nothing gates it"
    assert job.get("env") == {"NX_TEST_T2_SUBSTRATE": "none"} == conformance.get("env")
    # The job timeout covers lab-run-win's slot wait (at most 10 min, labrun's LAB_WIN_CI_WAIT_MINUTES, counted in Set
    # up runner) plus about 21 min of run and 1.5 of overhead (run 46400580099 was cut off at 30); the pytest step's own
    # 30-minute bound keeps a hang from costing more.
    assert 35 <= job["timeout-minutes"] <= 45, job["timeout-minutes"]
    assert next(s for s in job["steps"] if "pytest" in s.get("run", ""))["timeout-minutes"] == 30
    steps = job["steps"]
    names = [s.get("name", s.get("uses", "")) for s in steps]
    assert names[0].startswith("actions/checkout@")
    fixup = "Checkout fixups (LF, symlinks materialised)"
    assert steps[names.index(fixup)]["run"] == next(s for s in conformance["steps"] if s.get("name") == fixup)["run"]
    run_steps = [s["run"] for s in steps if "pytest" in s.get("run", "")]
    assert len(run_steps) == 1, "non-vacuity: exactly one pytest step in the job"
    run = run_steps[0]
    for target in WINDOWS_XDIST_SET:
        assert target in run, target
    workers = re.search(r"\s-n (\d+)\s", run)
    assert workers and int(workers.group(1)) >= 2, "the git-guard tests run under xdist, with at least two workers"
    assert "--junitxml=windows-git-guard-junit.xml" in run and 'addopts=""' not in run
    [floor] = [s for s in steps if "check_junit_floor.py" in s.get("run", "")]
    assert floor.get("if") == "${{ !cancelled() }}", "a red pytest step still reports its floor"
    assert "windows-git-guard-junit.xml" in floor["run"]
    # About 90% of the 895 that pass natively (522 routing + 373 RDR-260 target-rule), and none of them skips there.
    assert int(re.search(r"--min-passed (\d+)", floor["run"]).group(1)) >= 805
    assert int(re.search(r"--max-skipped (\d+)", floor["run"]).group(1)) == 0
    # The git-builtins pin test skips whenever the host's git is newer than the pin, which a ceiling of 0 would turn
    # red on qwent; it runs on Linux CI, so the job deselects it. The deselect must name a test that exists.
    unit = "tests/test_git_target_unit.py"
    pinned = "test_the_pinned_git_names_every_builtin_of_an_installed_git_no_newer_than_it"
    assert f"--deselect {unit}::{pinned}" in run
    assert f"def {pinned}(" in (REPO / unit).read_text(encoding="utf-8"), "a renamed test makes the deselect vacuous"
    # Each target-rule file is required by name, so one dropped from the step fails the floor, not just the count.
    named = re.findall(r"--require-passed (\S+)", floor["run"])
    assert sorted(named) == ["tests.test_git_target_oracle", "tests.test_git_target_rule", "tests.test_git_target_unit"]
    for pattern in named:
        file = f"{pattern.replace('.', '/')}.py"
        assert file in WINDOWS_XDIST_SET and file in run, file
    # They ride along: a test-only edit to them must not start this job (the guard code under conexus/hooks/** does).
    paths = _triggers(_doc(REHEARSAL))["push"]["paths"]
    for target in (unit, "tests/test_git_target_oracle.py", "tests/test_git_target_rule.py"):
        assert target in RIDES_ALONG and target not in paths, target
    assert "conexus/hooks/**" in paths
