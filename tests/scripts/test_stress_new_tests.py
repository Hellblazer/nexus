# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/stress_new_tests.py and the push gate's ``stress-new-tests`` leg (nexus-zzbtl.8).

Four release-PR CI restarts on the 8.9.0 cut each came from a test that passed on the author's laptop: a CI-only integration test
that was vacuous without its optional tool, a stderr race (1 in 25 under 16 busy loops), a stdin EOF under CI load, and a
Linux-only signal fence counting a test's own grandchild kill. The script runs the added and changed test files 25 times under
load with the fence in fail mode, plus a CI-shaped pass without the optional tools, and writes a proof.

Hermetic: throwaway git repositories and an injected runner. The real processes here are a handful of sleeping or spinning children.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

import _push_check_stress as leg
import assert_integration_affected_ran as check
import push_check_gate as gate
import stress_new_tests as stress
from tests import _signal_fence as fence

REPO_ROOT = Path(__file__).resolve().parents[2]
NEW, OLD, GONE = "tests/test_new.py", "tests/test_old.py", "tests/test_gone.py"
INTEG = "tests/test_integ.py"
ALL = sorted([NEW, OLD, INTEG])
NONE_ENV = {"NX_TEST_T2_SUBSTRATE": "none"}


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                           *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _commit(repo: Path, message: str, files: dict[str, str | None]) -> str:
    for name, text in files.items():
        target = repo / name
        if text is None:
            _git(repo, "rm", "-q", name)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """A repository with a base commit and a tip that adds, modifies and deletes test files, plus files that are not tests."""
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _commit(path, "base", {OLD: "def test_old(): pass\n", GONE: "def test_gone(): pass\n", "README.md": "x\n", "tests/test_keep.py": "k\n"})
    _git(path, "tag", "base")
    _commit(path, "tip", {NEW: "def test_new(): pass\n", OLD: "def test_old(): assert True\n", GONE: None, "scripts/helper.py": "x = 1\n",
                          "tests/conftest.py": "c = 1\n", "tests/data_test_case.txt": "d\n", INTEG: "def test_i(): pass\n"})
    return path


@pytest.fixture()
def wide_repo(tmp_path: Path) -> Path:
    """A range with a rename that is also edited, a merge commit bringing a test file from a side branch, and a ``test_*.py`` outside
    tests/ (which pytest's ``testpaths`` and CI never collect)."""
    path = tmp_path / "wide"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    body = "".join(f"def test_{i}(): assert {i} == {i}\n" for i in range(12))
    _commit(path, "base", {"tests/test_mv_src.py": body, "README.md": "x\n"})
    _git(path, "tag", "base")
    _git(path, "checkout", "-q", "-b", "side")
    _commit(path, "side", {"tests/test_side.py": "def test_side(): pass\n"})
    _git(path, "checkout", "-q", "main")
    _git(path, "mv", "tests/test_mv_src.py", "tests/test_mv_dst.py")
    (path / "tests" / "test_mv_dst.py").write_text(body + "def test_extra(): pass\n")
    _git(path, "add", "tests/test_mv_dst.py")
    _commit(path, "rename and edit", {"scripts/test_outside.py": "def test_o(): pass\n", "tests/_helper.py": "h = 1\n", "tests/sub/conftest.py": "c = 1\n"})
    _git(path, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    return path


# ── selection ───────────────────────────────────────────────────────────────

def test_selection_picks_added_and_modified_test_files_and_nothing_else(repo: Path) -> None:
    assert stress.select_test_files(repo, "base", "HEAD") == ALL


def test_selection_skips_deleted_files_and_files_that_are_not_tests(repo: Path) -> None:
    picked = stress.select_test_files(repo, "base", "HEAD")
    assert GONE not in picked and "tests/conftest.py" not in picked and "scripts/helper.py" not in picked
    assert "tests/data_test_case.txt" not in picked and "tests/test_keep.py" not in picked      # unchanged


def test_selection_runs_a_renamed_and_edited_file_at_its_new_path_only(wide_repo: Path) -> None:
    picked = stress.select_test_files(wide_repo, "base", "HEAD")
    assert "tests/test_mv_dst.py" in picked and "tests/test_mv_src.py" not in picked


def test_selection_reads_a_merge_commit_in_the_range(wide_repo: Path) -> None:
    assert "tests/test_side.py" in stress.select_test_files(wide_repo, "base", "HEAD")


def test_selection_leaves_out_a_test_file_outside_tests_which_ci_never_collects(wide_repo: Path) -> None:
    assert "scripts/test_outside.py" not in stress.select_test_files(wide_repo, "base", "HEAD")
    assert stress.select_test_files(wide_repo, "base", "HEAD") == ["tests/test_mv_dst.py", "tests/test_side.py"]


def test_changed_test_infrastructure_is_listed_apart_from_the_test_files(wide_repo: Path) -> None:
    assert stress.select_infra_files(wide_repo, "base", "HEAD") == ["tests/_helper.py", "tests/sub/conftest.py"]


def test_selection_of_an_empty_range_is_empty(repo: Path) -> None:
    assert stress.select_test_files(repo, "HEAD", "HEAD") == []


def test_selection_names_a_bad_ref_instead_of_returning_empty(repo: Path) -> None:
    with pytest.raises(stress.StressError, match="no-such-ref"):
        stress.select_test_files(repo, "no-such-ref", "HEAD")


# ── the command and its environment ─────────────────────────────────────────

def test_the_unit_command_runs_the_files_under_xdist_with_a_junit_file() -> None:
    command = stress.unit_command([NEW, OLD], Path("/tmp/j.xml"), "auto", python="py")
    assert command[:3] == ["py", "-m", "pytest"] and "-n" in command and command[command.index("-n") + 1] == "auto"
    assert "--junit-xml=/tmp/j.xml" in command and command[-2:] == [NEW, OLD]
    assert "addopts=" not in command, "the unit pass keeps the repo's default markers: it is the shape of CI's unit shards"


def test_the_loaded_integration_command_is_cis_expression_in_one_process_as_ci_runs_it() -> None:
    command = stress.integration_command([INTEG], Path("/tmp/i.xml"), python="py")
    assert command[command.index("addopts=") + 1:command.index("addopts=") + 3] == ["-m", stress.INTEGRATION_MARK_EXPR]
    assert "-n" not in command, "the affected-integration job has no xdist: each worker would boot its own engine substrate (92 s a run on chas, measured)"
    assert "--junit-xml=/tmp/i.xml" in command and command[-1] == INTEG


def test_the_environment_carries_the_fence_in_fail_mode_whatever_the_caller_exported() -> None:
    env = stress.stress_env({"NX_TEST_SIGNAL_FENCE": "off", "PATH": "/x", "PYTEST_ADDOPTS": "-k nothing"})
    assert env["NX_TEST_SIGNAL_FENCE"] == "fail" and env["PATH"] == "/x"
    assert "PYTEST_ADDOPTS" not in env, "an exported option could narrow the run the proof claims"


CI_YML = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")


def test_the_integration_mark_expression_is_the_one_in_ci_yml() -> None:
    found = re.search(r'INTEGRATION_MARK_EXPR: "([^"]+)"', CI_YML)
    assert found, "INTEGRATION_MARK_EXPR not found in ci.yml"
    assert stress.INTEGRATION_MARK_EXPR == found.group(1)


def test_the_ci_shape_environment_is_the_affected_integration_jobs_own_non_secret_values() -> None:
    at = CI_YML.index("INTEGRATION_MARK_EXPR: ")
    expected = re.search(r'NX_T2_SUBSTRATE_EXPECTED: "([^"]*)"', CI_YML[at - 400:at])
    allow = re.search(r'NX_ALLOW_PROD_WRITE: "(per-push affected-integration job[^"]+)"', CI_YML[at:])
    assert expected and allow, "the affected-integration job's env moved: update stress_new_tests.CI_ENV_DEFAULTS"
    assert stress.CI_ENV_DEFAULTS == {"NX_T2_SUBSTRATE_EXPECTED": expected.group(1), "NX_ALLOW_PROD_WRITE": allow.group(1)}
    assert "VOYAGE_API_KEY" not in stress.CI_ENV_DEFAULTS


# ── a fake runner for the whole run ─────────────────────────────────────────

class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class FakeRunner:
    """Answers every command the script issues: collect-only listings, pytest runs (writing the junit file the command names), and
    the non-vacuity script."""

    def __init__(self, files: dict[str, int] | None = None, integ: dict[str, int] | None = None, *, marks: dict[str, dict[str, int]] | None = None,
                 fail_runs: set[int] | None = None, unit_rc: int = 0, junit: str = "normal", junit_rc: int = 0, assert_rc: int = 0,
                 fence_runs: set[int] | None = None, clock: Clock | None = None, step: float = 0.0, case_seconds: dict[str, float] | None = None,
                 integ_junit: str = "normal", on_run=None, fail_output: str = "", auto_exempt: bool = True, integ_rc: int = 0, ci_rc: int = 0,
                 skip_files: set[str] | None = None, timeout_runs: set[int] | None = None, ci_junit: str = "normal",
                 integ_fail_runs: set[int] | None = None, integ_fence_runs: set[int] | None = None, integ_timeout: bool = False,
                 integ_fence_unplaced: bool = False, integ_unrepeated: bool = False, integ_fence_cut: bool = False) -> None:
        self.files, self.integ, self.marks = files or {}, integ or {}, dict(marks or {})
        if auto_exempt:             # a selected file nothing claims is lint-marked, so a test about one file is not made vacuous by the others
            claimed = set(self.files) | set(self.integ) | {f for named in self.marks.values() for f in named}
            self.marks["lint"] = {**{f: 1 for f in ALL if f not in claimed}, **self.marks.get("lint", {})}
        self.integ_rc, self.ci_rc, self.skip_files, self.timeout_runs, self.ci_junit = integ_rc, ci_rc, skip_files or set(), timeout_runs or set(), ci_junit
        self.integ_fail_runs, self.integ_fence_runs, self.integ_timeout = integ_fail_runs or set(), integ_fence_runs or set(), integ_timeout
        self.integ_fence_unplaced, self.integ_unrepeated, self.integ_fence_cut = integ_fence_unplaced, integ_unrepeated, integ_fence_cut
        self.assert_saw_junit: list[bool] = []
        self.fail_runs, self.unit_rc, self.junit, self.junit_rc, self.assert_rc = fail_runs or set(), unit_rc, junit, junit_rc, assert_rc
        self.fence_runs, self.clock, self.step, self.case_seconds = fence_runs or set(), clock, step, case_seconds or {}
        self.integ_junit, self.on_run, self.fail_output = integ_junit, on_run, fail_output
        self.calls: list[tuple[list[str], dict[str, str], Path]] = []
        self.unit_runs = 0
        self.integ_runs = 0

    @staticmethod
    def junit_path(command: list[str]) -> Path:
        return Path(next(a for a in command if a.startswith("--junit-xml=")).split("=", 1)[1])

    def _write(self, path: Path, counts: dict[str, int], *, failing: str | None = None, skipped: bool = False, empty: bool = False,
               repeat: int = 0, failing_runs: set[int] = frozenset()) -> None:  # type: ignore[assignment]
        """``repeat`` > 0 writes the junit of one session that ran every test that many times, each name carrying its run as the plugin does."""
        cases = []
        for run in range(1, repeat + 1) if repeat else [0]:
            for file, n in counts.items():
                skipped_here = skipped or file in self.skip_files
                module = file.removesuffix(".py").replace("/", ".")
                seconds = self.case_seconds.get(file, 0)
                for i in range(0 if empty else n):
                    bad = failing == f"{file}::t{i}" or (run in failing_runs and i == 0)
                    inner = '<failure message="boom"/>' if bad else '<skipped type="pytest.skip" message="s"/>' if skipped_here else ""
                    name = f"t{i}[stressrun{run}]" if run else f"t{i}"
                    cases.append(f'<testcase classname="{module}" name="{name}" time="{seconds}">{inner}</testcase>')
        if repeat and self.integ_unrepeated:       # a unittest.TestCase item: the plugin cannot parametrize it, so it has no run id and runs once
            cases.append(f'<testcase classname="{INTEG.removesuffix(".py").replace("/", ".")}" name="t_unittest" time="0"/>')
        path.write_text(f"<testsuites><testsuite>{''.join(cases)}</testsuite></testsuites>")

    def calls_with(self, prefix: str) -> list[tuple[list[str], dict[str, str]]]:
        return [(c, e) for c, e, _ in self.calls if any(a.startswith("--junit-xml=") and Path(a.split("=", 1)[1]).name.startswith(prefix) for a in c)]

    def __call__(self, command: list[str], env: dict[str, str], cwd: Path) -> stress.Result:
        self.calls.append((list(command), dict(env), cwd))
        if "--collect-only" in command:
            expr = command[command.index("-m", 3) + 1] if "-m" in command[3:] else None
            counts = self.files if expr is None else self.integ if expr == stress.INTEGRATION_MARK_EXPR else self.marks.get(expr, {})
            return stress.Result(0 if any(counts.values()) else 5, "".join(f"{f}::t{i}\n" for f, n in counts.items() for i in range(n)))
        if any("assert_integration_affected_ran" in a for a in command):
            self.assert_saw_junit.append(Path(command[command.index("--junit") + 1]).exists())
            return stress.Result(self.assert_rc, "" if self.assert_rc == 0 else "::error::tests/test_integ.py executed no test\n")
        if any(a.startswith("--junit-xml=") for a in command):
            path = self.junit_path(command)
            if self.on_run is not None:
                self.on_run()
            if self.clock is not None:
                self.clock.t += self.step
            if path.name.startswith("integration-affected"):
                if self.ci_junit != "missing":
                    self._write(path, self.integ)
                return stress.Result(self.ci_rc, "the integration run said: boom\n" if self.ci_rc else "")
            if path.name.startswith("integ-"):
                self.integ_runs += 1
                repeat = int(next(a for a in command if a.startswith("--stress-repeat=")).split("=", 1)[1])
                if self.integ_timeout:
                    return stress.Result(124, "killed after 1s")
                if self.integ_junit == "collection_error":      # pytest's collector error: a case that names no module of ours
                    path.write_text('<testsuites><testsuite><testcase classname="" name="tests.test_integ" time="0"><error message="collection failure"/></testcase>'
                                    "</testsuite></testsuites>")
                elif self.integ_junit != "missing":
                    self._write(path, self.integ, skipped=self.integ_junit == "skipped", empty=self.integ_junit == "empty", repeat=repeat,
                                failing_runs=self.integ_fail_runs)
                output = "integration run said: boom\n" if self.integ_rc else ""
                foreign = len(self.integ_fence_runs) + int(self.integ_fence_unplaced) + (5 if self.integ_fence_cut else 0)
                output += f"\nsignal fence (fail mode, nexus-xzorj): signals=4 own=1 foreign={foreign} unclassified=0 sanctioned=0 errors=0\n"
                if foreign:
                    output += f"signal fence FAILED: {foreign} foreign signal(s): a signal reached a process this session did not start\n"
                    for run in sorted(self.integ_fence_runs):
                        output += f'  foreign: {{"call": "kill", "signal": "SIGTERM", "test": "{INTEG}::t0[stressrun{run}]", "repeats": 1}}\n'
                    if self.integ_fence_cut:       # the fence lists 20 distinct events and says how many more it left out
                        output += "  ... 5 more distinct\n"
                    if self.integ_fence_unplaced:
                        output += '  foreign: {"call": "kill", "signal": "SIGTERM", "test": "session teardown or between tests"}\n'
                return stress.Result(self.integ_rc or (1 if self.integ_fail_runs or foreign else 0), output)
            self.unit_runs += 1
            if self.unit_runs in self.timeout_runs:
                return stress.Result(124, "killed after 1s")
            if self.junit == "missing":
                return stress.Result(self.junit_rc, "")
            if self.junit != "normal":
                self._write(path, self.files, skipped=self.junit == "skipped", empty=self.junit == "empty")
                return stress.Result(self.junit_rc, "no tests ran" if self.junit == "empty" else "")
            bad = self.unit_runs in self.fail_runs
            self._write(path, self.files, failing=f"{NEW}::t0" if bad else None)
            output = self.fail_output if bad else ""
            foreign = 1 if self.unit_runs in self.fence_runs else 0
            output += f"\nsignal fence (fail mode, nexus-xzorj): signals=4 own=1 foreign={foreign} unclassified=0 sanctioned=0 errors=0\n"
            if foreign:
                output += "signal fence FAILED: 1 foreign signal(s): a signal reached a process this session did not start\n"
            return stress.Result(1 if bad else self.unit_rc, output)
        raise AssertionError(f"unexpected command {command}")


class FakeBurners:
    def __init__(self) -> None:
        self.started: list[int] = []
        self.handed: list[list[object]] = []
        self.stopped_with: list[list[object]] = []

    def start(self, count: int) -> list[object]:
        self.started.append(count)
        procs: list[object] = [object() for _ in range(count)]
        self.handed.append(procs)
        return procs

    def stop(self, procs: list[object]) -> None:
        self.stopped_with.append(procs)

    @property
    def stopped(self) -> int:
        return len(self.stopped_with)


def _run(repo: Path, tmp_path: Path, runner: FakeRunner, burners: FakeBurners | None = None, **over: object) -> dict:
    burners = burners or FakeBurners()
    kwargs: dict = {"runs": 25, "burners": 16, "workers": "auto", "strip": ("codex",), "ci_env": {}, "runner": runner, "workdir": tmp_path / "w",
                    "burner_start": burners.start, "burner_stop": burners.stop, "env": {"PATH": os.environ["PATH"]}, "platform": "linux"}
    kwargs.update(over)
    (tmp_path / "w").mkdir(exist_ok=True)
    return stress.run_stress(repo, "base", "HEAD", **kwargs)


def _unit(runner: FakeRunner) -> list[tuple[list[str], dict[str, str]]]:
    return runner.calls_with("unit-")


# ── the loaded runs ─────────────────────────────────────────────────────────

def test_sixteen_busy_loops_run_around_25_unit_runs_with_the_fence_in_fail_mode(repo: Path, tmp_path: Path) -> None:
    runner, burners = FakeRunner({NEW: 2, OLD: 1}), FakeBurners()
    proof = _run(repo, tmp_path, runner, burners)
    unit = _unit(runner)
    assert len(unit) == 25 and proof["runs"] == 25 and proof["runs_made"] == 25 and proof["burners"] == 16
    assert burners.started == [16] and burners.stopped == 1
    assert burners.stopped_with == burners.handed, "stop receives the processes start returned"
    assert all(env["NX_TEST_SIGNAL_FENCE"] == "fail" for _, env in unit) and proof["fence"] == "fail"
    assert all("-n" in c for c, _ in unit)
    assert proof["state"] == "passed" and proof["failures"] == 0 and proof["platform"] == "linux"


def test_the_burners_stop_when_a_run_raises(repo: Path, tmp_path: Path) -> None:
    class Boom(FakeRunner):
        def __call__(self, command, env, cwd):  # type: ignore[no-untyped-def]
            if any(a.startswith("--junit-xml=") for a in command):
                raise RuntimeError("runner died")
            return super().__call__(command, env, cwd)

    burners = FakeBurners()
    with pytest.raises(RuntimeError):
        _run(repo, tmp_path, Boom({NEW: 1}), burners)
    assert burners.stopped == 1 and burners.stopped_with == burners.handed


def test_a_failing_run_is_counted_named_and_makes_the_proof_failed(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 2, OLD: 1}, fail_runs={4, 9}))
    assert proof["state"] == "failed" and proof["failures"] == 2 and proof["failed_runs"] == [4, 9]
    assert proof["flaky"] == {"tests/test_new.py::t0": 2}
    assert proof["per_file"][NEW]["failed"] == 2 and proof["per_file"][OLD]["failed"] == 0
    assert proof["per_file"][NEW]["passed"] == 25 * 2 - 2


def test_an_integration_only_range_is_stressed_under_load_with_the_integration_expression(repo: Path, tmp_path: Path) -> None:
    runner, burners = FakeRunner({}, {INTEG: 3}), FakeBurners()
    proof = _run(repo, tmp_path, runner, burners)
    loaded = runner.calls_with("integ-")
    assert len(loaded) == 1 and _unit(runner) == [] and burners.started == [16], "one session, not one process a run"
    assert all(e["NX_TEST_SIGNAL_FENCE"] == "fail" and e["NX_T2_SUBSTRATE_EXPECTED"] == "1" for _, e in loaded)
    assert proof["state"] == "passed" and proof["runs_made"] == 25
    assert proof["per_file"][INTEG]["runs_made"] == 25 and proof["per_file"][INTEG]["mode"] == "stress"
    assert proof["per_file"][INTEG]["passed"] == 75


def test_the_integration_files_run_25_times_in_one_session_that_boots_the_engine_once(repo: Path, tmp_path: Path) -> None:
    runner = FakeRunner({}, {INTEG: 3, OLD: 1})
    proof = _run(repo, tmp_path, runner)
    (command, env), = runner.calls_with("integ-")
    assert command[command.index("_stress_repeat") - 1] == "-p" and "--stress-repeat=25" in command
    assert "-n" not in command, "xdist would boot an engine a worker"
    assert Path(env["PYTHONPATH"].split(os.pathsep)[0], "_stress_repeat.py").is_file(), "the plugin comes from this script's tree, not the checkout under test"
    assert proof["runs_made"] == 25 and proof["integration_session"]["repeat"] == 25 and proof["integration_session"]["exit"] == 0
    for f, tests in ((INTEG, 3), (OLD, 1)):
        entry = proof["per_file"][f]
        assert entry["runs_made"] == 25 and entry["passed"] == 25 * tests and entry["executed"] == 25 * tests and entry["failed"] == 0
    assert proof["state"] == "passed" and proof["failures"] == 0 and proof["failed_runs"] == []
    assert stress.proof_problem(proof, proof["tree"], ALL) is None, "the gate takes it as it took 25 processes"


def test_runs_made_counts_the_repetitions_the_session_made_and_not_the_ones_it_was_asked_for(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 2}), runs=7)
    assert proof["runs_made"] == 7 and proof["per_file"][INTEG]["runs_made"] == 7 and proof["state"] == "passed"


@pytest.mark.parametrize("junit, rc", [("missing", -11), ("missing", 2), ("missing", 3), ("missing", 4), ("collection_error", 2), ("empty", 2)])
def test_a_session_that_dies_or_fails_to_collect_is_failed_with_its_real_exit_not_vacuous(repo: Path, tmp_path: Path, junit: str, rc: int) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 2}, integ_junit=junit, integ_rc=rc), runs=4)
    assert proof["state"] == "failed", proof["detail"]
    assert proof["failures"] == 4 and proof["runs_made"] == 0 and proof["per_file"][INTEG]["runs_made"] == 0
    assert [t["exit"] for t in proof["failure_tails"]] == [rc] * 3, "the tails say what pytest exited, not a stand-in"
    assert proof["integration_session"]["exit"] == rc
    assert stress.proof_problem(proof, proof["tree"], ALL) is not None


@pytest.mark.parametrize("rc", [0, 5])
def test_a_session_that_exits_0_or_5_and_executes_nothing_is_vacuous(repo: Path, tmp_path: Path, rc: int) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 2}, integ_junit="empty", integ_rc=rc), runs=3)
    assert proof["state"] == "vacuous" and proof["failures"] == 3


def test_a_failing_repetition_is_one_red_run_named_without_the_repetition_id(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 3}, integ_fail_runs={4, 9}))
    assert proof["state"] == "failed" and proof["failures"] == 2 and proof["failed_runs"] == [4, 9] and proof["runs_made"] == 25
    assert proof["flaky"] == {f"{INTEG}::t0": 2}, "a repeated test is one node id, as in 25 processes"
    assert proof["per_file"][INTEG]["failed"] == 2 and proof["per_file"][INTEG]["passed"] == 73 and proof["per_file"][INTEG]["runs_made"] == 25
    assert [t["run"] for t in proof["failure_tails"]] == [4, 9]


def test_a_signal_the_fence_places_in_one_repetition_is_red_in_that_run_only(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 2}, integ_fence_runs={3, 11}))
    assert proof["state"] == "failed" and proof["fence_red_runs"] == [3, 11] and proof["failed_runs"] == [3, 11] and proof["signal_fence_red"]


def test_a_signal_the_fence_cannot_place_in_a_run_is_red_in_every_run(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 2}, integ_fence_unplaced=True), runs=4)
    assert proof["state"] == "failed" and proof["fence_red_runs"] == [1, 2, 3, 4] and proof["failures"] == 4


def test_one_placed_and_one_unplaced_fence_event_make_every_run_red(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 2}, integ_fence_runs={3}, integ_fence_unplaced=True), runs=5)
    assert proof["fence_red_runs"] == [1, 2, 3, 4, 5] and proof["failures"] == 5


def test_a_fence_list_the_fence_cut_makes_every_run_red_although_the_listed_events_are_placed(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 2}, integ_fence_runs={3}, integ_fence_cut=True), runs=5)
    assert proof["fence_red_runs"] == [1, 2, 3, 4, 5]


def test_a_fence_count_above_its_listed_events_makes_every_run_red() -> None:
    out = ('signal fence (fail mode, nexus-xzorj): signals=9 own=1 foreign=3 unclassified=0 sanctioned=0 errors=0\n'
           'signal fence FAILED: 3 foreign signal(s): x\n  foreign: {"test": "t::a[stressrun2]", "repeats": 2}\n')
    assert stress.fence_red_runs(out, 5) == {1, 2, 3, 4, 5}
    assert stress.fence_red_runs(out.replace("foreign=3", "foreign=2").replace("3 foreign", "2 foreign"), 5) == {2}, "the list adds up: it is placed"
    assert stress.fence_red_runs("signal fence (fail mode, nexus-xzorj): signals=1 own=1 foreign=0 unclassified=0 sanctioned=0 errors=0\n", 5) == set()


def test_a_session_that_exits_non_zero_with_no_run_to_blame_is_red_in_every_run(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 2}, integ_rc=3), runs=5)
    assert proof["failures"] == 5 and proof["state"] == "failed" and proof["runs_made"] == 5


def test_a_test_the_plugin_cannot_repeat_makes_the_runs_after_the_first_red_and_names_the_gap(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 3}, integ_unrepeated=True), runs=5)
    assert proof["state"] == "failed" and proof["failed_runs"] == [2, 3, 4, 5], "run 1 holds the one case; the others are a case short"
    assert INTEG in proof["detail"] and "4 run(s)" in proof["detail"] and "unittest.TestCase" in proof["detail"], proof["detail"]
    assert proof["integration_session"]["case_count_gaps"]["2"] == [f"{INTEG} (3 cases in run 2, 4 in run 1)"]


def test_a_session_killed_at_the_time_limit_is_partial_names_the_flag_and_counts_no_run(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 2}, integ_timeout=True))
    assert proof["state"] == "partial" and proof["runs_made"] == 0 and proof["per_file"][INTEG]["runs_made"] == 0
    assert "--max-minutes" in proof["detail"] and "integration session" in proof["detail"]
    assert stress.proof_problem(proof, proof["tree"], ALL) is not None


def test_the_session_is_given_what_is_left_of_the_limit_after_the_unit_runs(repo: Path, tmp_path: Path) -> None:
    clock, given = Clock(), []
    runner = FakeRunner({NEW: 1}, {INTEG: 1}, clock=clock, step=10.0)
    proof = _run(repo, tmp_path, runner, max_minutes=10.0, clock=clock, runs=3, timeout_runner=lambda s: given.append(s) or runner)
    assert given == [600.0 - 3 * 10.0] and proof["state"] == "passed"


def test_a_limit_spent_on_the_unit_runs_leaves_no_time_for_the_session_and_says_so(repo: Path, tmp_path: Path) -> None:
    clock = Clock()
    runner = FakeRunner({NEW: 1}, {INTEG: 1}, clock=clock, step=100.0)
    proof = _run(repo, tmp_path, runner, max_minutes=4.0, clock=clock, runs=3)      # 3 x 100 s against 240 s: the third run spends it
    assert proof["state"] == "partial" and not runner.calls_with("integ-")


def test_a_file_with_unit_and_integration_tests_makes_one_run_a_run_in_both_groups(repo: Path, tmp_path: Path) -> None:
    runner = FakeRunner({NEW: 2}, {NEW: 1})
    proof = _run(repo, tmp_path, runner)
    assert len(_unit(runner)) == 25 and len(runner.calls_with("integ-")) == 1
    assert proof["per_file"][NEW]["runs_made"] == 25 and proof["per_file"][NEW]["passed"] == 75 and proof["runs_made"] == 25


def test_a_mixed_range_stresses_each_file_by_its_marks_and_names_the_exempt_one(repo: Path, tmp_path: Path) -> None:
    runner = FakeRunner({NEW: 2}, {INTEG: 3}, marks={"lint": {OLD: 4}})
    proof = _run(repo, tmp_path, runner)
    assert len(_unit(runner)) == 25 and len(runner.calls_with("integ-")) == 1
    assert proof["state"] == "passed" and proof["per_file"][OLD]["mode"] == "exempt" and proof["per_file"][OLD]["marks"] == ["lint"]
    assert proof["per_file"][OLD]["runs_made"] == 0 and proof["per_file"][NEW]["runs_made"] == 25 and proof["per_file"][INTEG]["runs_made"] == 25
    assert proof["exempt"] == [OLD]
    assert stress.proof_problem(proof, proof["tree"], ALL) is None, "an exempt file is not held to the 25 runs"


def test_a_range_of_exempt_files_only_is_exempt_runs_nothing_and_is_accepted(repo: Path, tmp_path: Path) -> None:
    runner, burners = FakeRunner({}, {}, marks={"slow": {NEW: 1}, "quarantine": {OLD: 1}, "lint": {INTEG: 1}}), FakeBurners()
    proof = _run(repo, tmp_path, runner, burners)
    assert proof["state"] == "exempt" and burners.started == [] and not runner.calls_with("unit-") and not runner.calls_with("integ-")
    assert sorted(proof["exempt"]) == ALL and proof["per_file"][INTEG]["marks"] == ["lint"] and proof["per_file"][NEW]["marks"] == ["slow"]
    assert proof["ci_shape"]["state"] == "skipped"
    assert stress.proof_problem(proof, proof["tree"], ALL) is None


def test_a_range_whose_files_collect_nothing_and_carry_no_mark_is_red_not_exempt(repo: Path, tmp_path: Path) -> None:
    runner, burners = FakeRunner({}, {}, marks={"slow": {NEW: 1}}, auto_exempt=False), FakeBurners()
    proof = _run(repo, tmp_path, runner, burners)
    assert proof["state"] == "vacuous" and burners.started == [] and "nothing ran" in proof["detail"]
    assert stress.proof_problem(proof, proof["tree"], ALL) is not None


def test_one_unmarked_file_that_collects_nothing_makes_a_range_that_otherwise_stresses_vacuous(repo: Path, tmp_path: Path) -> None:
    runner, burners = FakeRunner({NEW: 2, OLD: 1}, auto_exempt=False), FakeBurners()      # INTEG collects nothing and carries no mark
    proof = _run(repo, tmp_path, runner, burners)
    assert proof["state"] == "vacuous" and INTEG in proof["detail"], proof["detail"]
    assert burners.started == [] and not _unit(runner), "nothing runs for a range that cannot be proven"
    assert proof["per_file"][INTEG]["mode"] == "exempt" and proof["per_file"][INTEG]["marks"] == []
    assert stress.proof_problem(proof, proof["tree"], ALL) is not None


def test_a_proof_that_calls_a_file_exempt_without_naming_a_mark_is_refused(repo: Path) -> None:
    per_file = _valid_proof(repo)["per_file"]
    per_file[INTEG] = {"mode": "exempt", "runs_made": 0, "marks": []}
    problem = stress.proof_problem(_valid_proof(repo, per_file=per_file, exempt=[INTEG]), _git(repo, "rev-parse", "HEAD^{tree}"), ALL)
    assert problem is not None and INTEG in problem and "mark" in problem


# ── a run that ran nothing is red ───────────────────────────────────────────

@pytest.mark.parametrize("junit", ["empty", "skipped"])
@pytest.mark.parametrize("rc", [0, 5])
def test_a_run_that_executes_no_test_is_red_whatever_pytest_exited(repo: Path, tmp_path: Path, junit: str, rc: int) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}, junit=junit, junit_rc=rc))
    assert proof["state"] == "vacuous" and proof["failures"] == 25 and proof["detail"]


def test_an_integration_run_that_executes_no_test_is_red(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 2}, integ_junit="skipped"))
    assert proof["state"] == "vacuous" and proof["failures"] == 25


def test_an_all_skipped_integration_file_that_ci_allows_is_not_vacuous(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stress, "all_skip_allowed", lambda: {INTEG})
    assert _run(repo, tmp_path, FakeRunner({}, {INTEG: 2}, integ_junit="skipped"))["state"] == "passed"


def test_a_file_that_executes_nothing_is_red_although_another_file_in_the_same_run_executes(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 2, OLD: 1}, skip_files={OLD}))
    assert proof["state"] == "vacuous" and proof["failures"] == 25 and OLD in proof["detail"], proof["detail"]
    assert proof["per_file"][OLD]["executed"] == 0 and proof["per_file"][NEW]["executed"] == 50


def test_an_integration_file_that_skips_everything_is_red_although_another_integration_file_ran(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = FakeRunner({NEW: 1}, {INTEG: 2, OLD: 1}, skip_files={INTEG})
    proof = _run(repo, tmp_path, runner)
    assert proof["state"] == "vacuous" and INTEG in proof["detail"] and proof["per_file"][OLD]["executed"] == 25


def test_a_file_the_ci_allows_to_skip_everything_is_not_red_for_it(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stress, "all_skip_allowed", lambda: {OLD})
    proof = _run(repo, tmp_path, FakeRunner({NEW: 2, OLD: 1}, skip_files={OLD}))
    assert proof["state"] == "passed" and proof["per_file"][OLD]["executed"] == 0
    assert stress.proof_problem(proof, proof["tree"], ALL) is None, "the same table excuses it at the gate"


def test_every_stressed_file_records_what_it_executed_and_the_proof_is_refused_without_it(repo: Path) -> None:
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    per_file = _valid_proof(repo)["per_file"]
    per_file[NEW] = {**per_file[NEW], "executed": 0}
    problem = stress.proof_problem(_valid_proof(repo, per_file=per_file), tree, ALL)
    assert problem is not None and NEW in problem and "executed" in problem
    del per_file[NEW]["executed"]
    assert stress.proof_problem(_valid_proof(repo, per_file=per_file), tree, ALL) is not None


def test_a_loaded_integration_run_that_exits_non_zero_is_red_and_names_the_exit(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 3}, integ_rc=3))
    assert proof["state"] == "failed" and proof["failures"] == 25
    assert proof["failure_tails"][0]["exit"] == 3 and proof["failure_tails"][0]["group"] == "integ"


def test_a_ci_shape_run_that_exits_non_zero_is_red_and_names_the_exit(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 3}, ci_rc=4))
    assert proof["state"] == "failed" and proof["ci_shape"]["state"] == "failed"
    assert any("exited 4" in p for p in proof["ci_shape"]["problems"]), proof["ci_shape"]["problems"]


def test_a_run_killed_at_its_time_limit_ends_the_loop_partial_and_names_the_flag(repo: Path, tmp_path: Path) -> None:
    runner = FakeRunner({NEW: 1}, timeout_runs={3})
    proof = _run(repo, tmp_path, runner)
    assert proof["state"] == "partial" and proof["runs_made"] == 2 and len(_unit(runner)) == 3
    assert "--run-timeout" in proof["detail"] and NEW in proof["detail"]
    assert proof["ci_shape"]["state"] == "skipped" and stress.proof_problem(proof, proof["tree"], ALL) is not None


def test_a_run_that_wrote_no_junit_is_a_vacuous_run_not_a_traceback(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}, junit="missing"))
    assert proof["state"] == "vacuous" and proof["failures"] == 25


def test_a_ci_shape_run_that_wrote_no_junit_hands_the_checker_an_empty_one(repo: Path, tmp_path: Path) -> None:
    runner = FakeRunner({}, {INTEG: 1}, ci_junit="missing", assert_rc=1)
    proof = _run(repo, tmp_path, runner)
    assert runner.assert_saw_junit == [True], "the checker is run on a stub file, as ci.yml does, not on a missing one"
    assert proof["ci_shape"]["state"] == "failed"


# ── the platform ────────────────────────────────────────────────────────────

def test_a_rehearsal_on_another_platform_is_marked_and_never_accepted(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}), platform="darwin")
    assert proof["platform"] == "darwin" and proof["state"] == "rehearsal"
    problem = stress.proof_problem(proof, proof["tree"], ALL)
    assert problem is not None and "linux" in problem.lower()
    assert stress.proof_problem({**proof, "state": "passed"}, proof["tree"], ALL) is not None, "a darwin proof of any state is refused"


def test_the_leg_reports_a_darwin_proof_with_its_platform(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}), platform="darwin")
    reported, out, err = _report(repo, [(Path("rehearsal.json"), proof)])
    assert reported is True and "rehearsal.json" in out and "darwin" in out and "accepted" not in err


# ── the cost bound ──────────────────────────────────────────────────────────

def test_the_time_limit_ends_the_run_partial_names_the_slowest_file_and_records_seconds(repo: Path, tmp_path: Path) -> None:
    clock, lines = Clock(), []
    runner = FakeRunner({NEW: 2, OLD: 1}, clock=clock, step=60.0, case_seconds={NEW: 5.0, OLD: 1.0})
    proof = _run(repo, tmp_path, runner, max_minutes=3.0, clock=clock, log=lines.append, runs=4)
    assert proof["state"] == "partial" and proof["runs_made"] == 3 and len(_unit(runner)) == 3
    assert NEW in proof["detail"] and "--max-minutes" in proof["detail"]
    assert proof["per_file"][NEW]["seconds"] == 30.0 and proof["per_file"][OLD]["seconds"] == 3.0
    assert stress.proof_problem(proof, proof["tree"], ALL) is not None
    assert proof["ci_shape"]["state"] == "skipped" and "partial" in proof["ci_shape"]["reason"]
    estimates = [ln for ln in lines if "estimate" in ln]
    assert len(estimates) == 1 and "4 runs" in estimates[0]


def test_a_first_run_whose_estimate_is_far_over_the_limit_stops_the_loop_there_and_says_what_to_pass(repo: Path, tmp_path: Path) -> None:
    clock = Clock()
    runner = FakeRunner({NEW: 2}, clock=clock, step=60.0, case_seconds={NEW: 5.0})
    proof = _run(repo, tmp_path, runner, max_minutes=3.0, clock=clock)         # 25 runs of 60 s: 25 min against a 3 min limit
    assert proof["state"] == "partial" and proof["runs_made"] == 1 and len(_unit(runner)) == 1
    assert "estimate" in proof["detail"] and "--max-minutes 30" in proof["detail"] and NEW in proof["detail"]


def test_an_estimate_a_little_over_the_limit_does_not_stop_the_loop_after_one_run(repo: Path, tmp_path: Path) -> None:
    clock = Clock()
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}, clock=clock, step=60.0), max_minutes=3.0, clock=clock, runs=4)   # 4 min against 3: under 1.5x
    assert proof["runs_made"] == 3 and proof["state"] == "partial", "it ran on past run 1 and stopped at the limit"


def test_a_run_that_finishes_inside_the_limit_is_not_partial(repo: Path, tmp_path: Path) -> None:
    clock = Clock()
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}, clock=clock, step=10.0), max_minutes=20.0, clock=clock)
    assert proof["state"] == "passed" and proof["runs_made"] == 25


def test_the_default_limit_is_30_minutes_and_60_when_an_integration_file_is_stressed(repo: Path, tmp_path: Path) -> None:
    assert _run(repo, tmp_path, FakeRunner({NEW: 1}), runs=2)["max_minutes"] == 30
    assert _run(repo, tmp_path, FakeRunner({}, {INTEG: 1}), runs=2)["max_minutes"] == 60
    assert _run(repo, tmp_path, FakeRunner({}, {INTEG: 1}), runs=2, max_minutes=7)["max_minutes"] == 7


def test_main_without_max_minutes_takes_the_default_and_with_it_the_flag(repo: Path, tmp_path: Path) -> None:
    _main(repo, tmp_path, FakeRunner({NEW: 1}, {INTEG: 1}), "--runs", "1")
    assert json.loads((tmp_path / "p.json").read_text())["max_minutes"] == 60
    _main(repo, tmp_path, FakeRunner({NEW: 1}, {INTEG: 1}), "--runs", "1", "--max-minutes", "9")
    assert json.loads((tmp_path / "p.json").read_text())["max_minutes"] == 9


# ── main: what the console says, the exit and the proof file ────────────────

def _main(repo: Path, tmp_path: Path, runner: FakeRunner, *extra: str, platform: str = "linux", env: dict | None = None, clock=None) -> tuple[int, str]:
    out = io.StringIO()
    argv = ["--repo", str(repo), "--base", "base", "--tip", "HEAD", "--proof", str(tmp_path / "p.json"), "--workdir", str(tmp_path), *extra]
    kwargs = {"clock": clock} if clock is not None else {}
    code = stress.main(argv, runner=runner, burners=FakeBurners(), platform=platform, stdout=out, env=env if env is not None else {**os.environ, **NONE_ENV},
                       **kwargs)
    return code, out.getvalue()


def test_the_console_prints_the_first_failure_tail_and_names_a_signal_fence_red(repo: Path, tmp_path: Path) -> None:
    runner = FakeRunner({NEW: 1}, fail_runs={2}, fence_runs={2, 5}, fail_output="E  AssertionError: the first failure line\n")
    code, text = _main(repo, tmp_path, runner)
    assert code == 1
    assert "first failure line" in text and "SIGNAL FENCE red in run(s) [2, 5]" in text and "signal fence FAILED" in text
    assert json.loads((tmp_path / "p.json").read_text())["fence_red_runs"] == [2, 5]


def test_a_run_whose_fence_line_reports_zero_foreign_signals_is_not_a_fence_red(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}))
    assert proof["state"] == "passed" and proof["fence_red_runs"] == [] and proof["signal_fence_red"] is False


class _Reporter:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write_line(self, text: str, **_kw: object) -> None:
        self.lines.append(text)


def _real_fence_output(monkeypatch: pytest.MonkeyPatch, mode: str, foreign: int) -> str:
    """The summary the real fence prints (tests/_signal_fence.py), made by calling its own hook."""
    monkeypatch.setattr(fence, "mode", lambda: mode)        # read once at import in the real fence, so the env var cannot change it here
    monkeypatch.setattr(fence, "_installed", True)
    monkeypatch.setattr(fence, "_counts", {"signals": 4, "own": 4 - foreign, "foreign": foreign, "unclassified": 0})
    monkeypatch.setattr(fence, "_events", [{"test": f"t{i}", "call": "os.kill", "signal": "SIGTERM", "site": "x.py:1"} for i in range(foreign)])
    reporter = _Reporter()
    fence.pytest_terminal_summary(reporter, 0, types.SimpleNamespace())
    return "\n".join(reporter.lines)


@pytest.mark.parametrize(("mode", "foreign", "red"), [("fail", 0, False), ("fail", 2, True), ("report", 0, False), ("report", 1, True)])
def test_the_fence_red_pattern_reads_the_real_fence_output(monkeypatch: pytest.MonkeyPatch, mode: str, foreign: int, red: bool) -> None:
    text = _real_fence_output(monkeypatch, mode, foreign)
    assert "signal fence (" in text, text
    assert bool(stress._FENCE_RED.search(text)) is red, text


def test_a_partial_run_exits_one_and_says_so(repo: Path, tmp_path: Path) -> None:
    clock = Clock()
    code, text = _main(repo, tmp_path, FakeRunner({NEW: 1}, clock=clock, step=61.0), "--max-minutes", "2", clock=clock)
    assert code == 1 and "partial" in text and "--max-minutes" in text
    assert json.loads((tmp_path / "p.json").read_text())["state"] == "partial"


def test_the_proof_names_the_tree_the_runs_and_each_file(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 2, OLD: 1}))
    assert proof["tree"] == _git(repo, "rev-parse", "HEAD^{tree}") and proof["tip"] == _git(repo, "rev-parse", "HEAD")
    assert proof["kind"] == "stress-new-tests" and proof["tree_dirty"] is False
    assert proof["files"] == ALL and proof["per_file"][NEW]["passed"] == 50
    json.dumps(proof)


def test_a_dirty_checkout_is_refused_at_the_start_naming_the_paths(repo: Path, tmp_path: Path) -> None:
    (repo / "stray.py").write_text("x = 1\n")
    (repo / "tests" / "test_old.py").write_text("changed\n")
    runner = FakeRunner({NEW: 1})
    with pytest.raises(stress.StressError) as caught:
        _run(repo, tmp_path, runner)
    assert "stray.py" in str(caught.value) and "tests/test_old.py" in str(caught.value) and "--allow-dirty" in str(caught.value)
    assert runner.calls == [], "nothing runs on a tree the proof could not name"


def test_allow_dirty_runs_anyway_as_a_rehearsal_that_is_never_accepted(repo: Path, tmp_path: Path) -> None:
    (repo / "stray.py").write_text("x = 1\n")
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}), allow_dirty=True)
    assert proof["tree_dirty"] is True and proof["state"] == "rehearsal"
    assert stress.proof_problem(proof, proof["tree"], ALL) is not None


def test_a_checkout_that_is_not_the_tip_is_refused_at_the_start(repo: Path, tmp_path: Path) -> None:
    _git(repo, "checkout", "-q", "HEAD~1")
    burners = FakeBurners()
    kwargs = dict(runs=2, burners=1, workers="auto", strip=(), ci_env={}, runner=FakeRunner({NEW: 1}), workdir=tmp_path, burner_start=burners.start,
                  burner_stop=burners.stop, env={"PATH": "/x"}, platform="linux")
    with pytest.raises(stress.StressError, match="not the tip"):
        stress.run_stress(repo, "base", "main", **kwargs)
    proof = stress.run_stress(repo, "base", "main", allow_dirty=True, **kwargs)
    assert proof["tree_dirty"] is True and proof["state"] == "rehearsal"


def test_main_exits_2_on_a_dirty_tree_and_allow_dirty_makes_a_rehearsal(repo: Path, tmp_path: Path) -> None:
    (repo / "stray.py").write_text("x = 1\n")
    code, text = _main(repo, tmp_path, FakeRunner({NEW: 1}))
    assert code == 2 and "stray.py" in text and not (tmp_path / "p.json").exists()
    code, _ = _main(repo, tmp_path, FakeRunner({NEW: 1}), "--allow-dirty")
    assert code == 0 and json.loads((tmp_path / "p.json").read_text())["state"] == "rehearsal"


def test_a_file_that_appears_while_the_runs_go_marks_the_proof_dirty(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}, on_run=lambda: (repo / "left_by_a_test.txt").write_text("x\n")))
    assert proof["tree_dirty"] is True


def test_the_proof_file_is_written_by_main_and_the_exit_is_one_on_a_red(repo: Path, tmp_path: Path) -> None:
    code, _ = _main(repo, tmp_path, FakeRunner({NEW: 1}))
    assert code == 0 and json.loads((tmp_path / "p.json").read_text())["state"] == "passed"
    code, _ = _main(repo, tmp_path, FakeRunner({NEW: 1}, fail_runs={1}))
    assert code == 1 and json.loads((tmp_path / "p.json").read_text())["state"] == "failed"


def test_a_relative_proof_path_is_read_against_the_repo_and_its_directory_is_made(repo: Path, tmp_path: Path) -> None:
    argv = ["--repo", str(repo), "--base", "base", "--tip", "HEAD", "--proof", "out/deep/stress.json", "--workdir", str(tmp_path)]
    assert stress.main(argv, runner=FakeRunner({NEW: 1}), burners=FakeBurners(), platform="linux", stdout=io.StringIO(), env=NONE_ENV) == 0
    assert (repo / "out" / "deep" / "stress.json").is_file()


def test_main_installs_the_term_handlers_for_the_run_and_puts_the_old_ones_back(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def install() -> object:
        seen.append("installed")
        return lambda: seen.append("restored")

    monkeypatch.setattr(stress, "install_term_handlers", install)
    _main(repo, tmp_path, FakeRunner({NEW: 1}), "--runs", "1")
    assert seen == ["installed", "restored"]


def test_main_diffs_from_the_merge_base_so_a_base_that_moved_on_adds_no_file(tmp_path: Path) -> None:
    path = tmp_path / "forked"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _commit(path, "fork point", {OLD: "def test_old(): pass\n"})
    _git(path, "checkout", "-q", "-b", "develop")
    moved = _commit(path, "develop moves on", {OLD: "def test_old(): assert 1\n"})
    _git(path, "checkout", "-q", "main")
    _commit(path, "the branch", {NEW: "def test_new(): pass\n"})
    fork = _git(path, "merge-base", "develop", "main")
    argv = ["--repo", str(path), "--base", "develop", "--tip", "main", "--proof", str(tmp_path / "p.json"), "--workdir", str(tmp_path), "--runs", "1"]
    out = io.StringIO()
    assert stress.main(argv, runner=FakeRunner({NEW: 1}), burners=FakeBurners(), platform="linux", stdout=out, env=NONE_ENV) == 0, out.getvalue()
    proof = json.loads((tmp_path / "p.json").read_text())
    assert proof["files"] == [NEW] and proof["base"] == fork != moved


def test_a_range_with_no_test_file_needs_no_engine_jar(repo: Path, tmp_path: Path) -> None:
    shutil.rmtree(repo / "service", ignore_errors=True)
    code, text = _main(repo, tmp_path, FakeRunner({NEW: 1}), "--base", "HEAD", env={"PATH": "/x"})
    assert code == 0 and "empty" in text and "build-gate-jar" not in text


def test_main_refuses_the_stress_mode_off_linux_unless_allowed_and_then_records_a_rehearsal(repo: Path, tmp_path: Path) -> None:
    runner = FakeRunner({NEW: 1})
    code, text = _main(repo, tmp_path, runner, platform="darwin")
    assert code == 2 and "Linux" in text and runner.calls == [] and not (tmp_path / "p.json").exists()
    code, _ = _main(repo, tmp_path, FakeRunner({NEW: 1}), "--allow-non-linux", platform="darwin")
    assert code == 0 and json.loads((tmp_path / "p.json").read_text())["state"] == "rehearsal"


# ── the engine jar ──────────────────────────────────────────────────────────

def test_a_host_without_the_gate_jar_fails_fast_with_the_remedy_unless_the_substrate_is_none(repo: Path, tmp_path: Path) -> None:
    assert "build-gate-jar.sh" in (stress.jar_problem(repo, {}) or "")
    assert stress.jar_problem(repo, {"NX_TEST_T2_SUBSTRATE": "none"}) is None
    jar = repo / stress.GATE_JAR
    jar.parent.mkdir(parents=True)
    jar.write_text("jar")
    assert stress.jar_problem(repo, {}) is None
    shutil.rmtree(repo / "service")
    runner = FakeRunner({NEW: 1})
    code, text = _main(repo, tmp_path, runner, env={"PATH": "/x"})
    assert code == 2 and "build-gate-jar.sh" in text and "NX_TEST_T2_SUBSTRATE=none" in text and runner.calls == []


def test_the_table_of_files_ci_lets_skip_everything_is_the_real_one() -> None:
    allowed = stress.all_skip_allowed()
    assert allowed == set(check.ALL_SKIP_ALLOWED) and "tests/test_codex_install_gate.py" in allowed


# ── the CI-shaped pass ──────────────────────────────────────────────────────

def _bins(tmp_path: Path) -> tuple[Path, Path, str]:
    """Two PATH directories: one holds a ``codex`` and a ``uv``, the other an ``other`` tool and a second ``codex``."""
    first, second = tmp_path / "bin1", tmp_path / "bin2"
    for directory, names in ((first, ("codex", "uv")), (second, ("other", "codex"))):
        directory.mkdir()
        for name in names:
            tool = directory / name
            tool.write_text("#!/bin/sh\nexit 0\n")
            tool.chmod(0o755)
    return first, second, os.pathsep.join((str(first), str(second)))


def test_stripped_path_hides_the_tool_from_every_directory_that_holds_it_and_keeps_every_other_one(tmp_path: Path) -> None:
    _first, _second, path = _bins(tmp_path)
    assert shutil.which("codex", path=path)
    new_path, where = stress.stripped_path(path, ("codex",), tmp_path / "shadow")
    assert shutil.which("codex", path=new_path) is None, "the copy in the second directory counts too"
    assert shutil.which("uv", path=new_path) and shutil.which("other", path=new_path), "only the named tool goes"
    assert where == {"codex": [str(tmp_path / "bin1"), str(tmp_path / "bin2")]}


def test_a_tool_that_is_on_no_path_directory_is_reported_as_already_absent(tmp_path: Path) -> None:
    _first, _second, path = _bins(tmp_path)
    new_path, where = stress.stripped_path(path, ("claude",), tmp_path / "shadow")
    assert new_path == path and where == {"claude": []}


def test_the_ci_shape_pass_runs_integration_files_without_the_tool_and_feeds_the_junit_to_the_non_vacuity_check(repo: Path, tmp_path: Path) -> None:
    _first, _second, path = _bins(tmp_path)
    runner = FakeRunner({NEW: 1}, {INTEG: 3})
    proof = _run(repo, tmp_path, runner, env={"PATH": path, "NX_CODEX_BIN": "/opt/codex"})
    ((command, env),) = runner.calls_with("integration-affected")
    assert shutil.which("codex", path=env["PATH"]) is None and shutil.which("uv", path=env["PATH"])
    assert "NX_CODEX_BIN" not in env and env["NX_TEST_SIGNAL_FENCE"] == "fail"
    assert env["NX_T2_SUBSTRATE_EXPECTED"] == "1" and env["NX_ALLOW_PROD_WRITE"] == stress.CI_ENV_DEFAULTS["NX_ALLOW_PROD_WRITE"]
    assert command[command.index("addopts=") + 1] == "-m" and command[command.index("addopts=") + 2] == stress.INTEGRATION_MARK_EXPR
    assert command[-1] == INTEG and "-n" not in command, "the CI-shape pass is CI's single unloaded run"
    loaded_envs = [e for _, e in _unit(runner)] + [e for _, e in runner.calls_with("integ-")]
    assert loaded_envs and all(shutil.which("codex", path=e["PATH"]) for e in loaded_envs), "only the CI-shape pass loses the tool"
    (check,) = [c for c, _, _ in runner.calls if any("assert_integration_affected_ran" in a for a in c)]
    assert "--junit" in check and check[check.index("--collected") + 1] == "3" and "--selected" in check
    assert proof["ci_shape"]["stripped"] == {"codex": [str(tmp_path / "bin1"), str(tmp_path / "bin2")]} and proof["ci_shape"]["state"] == "passed"
    assert proof["state"] == "passed"


def test_a_non_vacuity_failure_in_the_ci_shape_pass_is_red(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}, {INTEG: 3}, assert_rc=1))
    assert proof["state"] == "failed" and proof["failures"] == 1
    assert proof["ci_shape"]["state"] == "failed" and "executed no test" in " ".join(proof["ci_shape"]["problems"])


def test_a_range_without_integration_tests_skips_the_ci_shape_pass_and_says_why(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}))
    assert proof["ci_shape"]["state"] == "skipped" and "no integration" in proof["ci_shape"]["reason"] and proof["state"] == "passed"


def test_a_range_with_no_test_files_has_nothing_to_stress(repo: Path, tmp_path: Path) -> None:
    runner, burners = FakeRunner({}), FakeBurners()
    proof = stress.run_stress(repo, "HEAD", "HEAD", runs=25, burners=16, workers="auto", strip=("codex",), ci_env={}, runner=runner,
                              workdir=tmp_path, burner_start=burners.start, burner_stop=burners.stop, env={"PATH": "/x"}, platform="linux")
    assert proof["state"] == "empty" and proof["files"] == [] and runner.calls == []


# ── what a proof proves ─────────────────────────────────────────────────────

def _valid_proof(repo: Path, **over: object) -> dict:
    per_file = {f: {"mode": "stress", "runs_made": 25, "executed": 50, "passed": 50, "failed": 0, "skipped": 0, "seconds": 3.0, "marks": []} for f in ALL}
    body = {"kind": "stress-new-tests", "state": "passed", "platform": "linux", "substrate": "default", "tree": _git(repo, "rev-parse", "HEAD^{tree}"), "tree_dirty": False,
            "runs": 25, "runs_made": 25, "burners": 16, "fence": "fail", "failures": 0, "files": ALL, "per_file": per_file, "exempt": [],
            "ci_shape": {"state": "passed", "stripped": {"codex": []}}, "started_at": 1_800_000_000.0, "elapsed_s": 700.0, "host": "chas"}
    body.update(over)
    return body


def test_a_proof_for_this_tree_is_accepted(repo: Path) -> None:
    assert stress.proof_problem(_valid_proof(repo), _git(repo, "rev-parse", "HEAD^{tree}"), ALL) is None


def test_the_proof_records_the_substrate_the_run_had(repo: Path, tmp_path: Path) -> None:
    assert _run(repo, tmp_path, FakeRunner({NEW: 1}), runs=1, env={"PATH": "/x", "NX_TEST_T2_SUBSTRATE": "none"})["substrate"] == "none"
    assert _run(repo, tmp_path, FakeRunner({NEW: 1}), runs=1, env={"PATH": "/x"})["substrate"] == "default"


def test_a_proof_made_without_the_engine_substrate_is_refused_and_so_is_one_that_does_not_say(repo: Path) -> None:
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    problem = stress.proof_problem(_valid_proof(repo, substrate="none"), tree, ALL)
    assert problem is not None and "NX_TEST_T2_SUBSTRATE" in problem
    body = _valid_proof(repo)
    del body["substrate"]
    assert stress.proof_problem(body, tree, ALL) is not None


def test_a_proof_for_another_tree_is_not_accepted(repo: Path) -> None:
    problem = stress.proof_problem(_valid_proof(repo, tree="f" * 40), _git(repo, "rev-parse", "HEAD^{tree}"), ALL)
    assert problem is not None and "ran on tree" in problem


@pytest.mark.parametrize(("over", "word"), [
    ({"state": "failed"}, "state"), ({"state": "partial"}, "state"), ({"state": "rehearsal"}, "state"), ({"failures": 1}, "failure"),
    ({"fence": "report"}, "fence"), ({"tree_dirty": True}, "clean"), ({"kind": "pytest"}, "kind"), ({"files": [NEW]}, "file"),
    ({"platform": "darwin"}, "linux"), ({"platform": None}, "linux"), ({"ci_shape": {"state": "failed"}}, "CI-shape"),
    ({"ci_shape": {"state": "passed", "stripped": {}}}, "stripped"), ({"ci_shape": {"state": "passed"}}, "stripped"),
])
def test_a_proof_that_ran_less_than_the_leg_asks_is_not_accepted(repo: Path, over: dict, word: str) -> None:
    problem = stress.proof_problem(_valid_proof(repo, **over), _git(repo, "rev-parse", "HEAD^{tree}"), ALL)
    assert problem is not None and word in problem


@pytest.mark.parametrize(("runs", "per_file_runs", "burners", "ok"), [
    (25, 25, 16, True), (24, 25, 16, False), (25, 24, 16, False), (24, 24, 16, False), (25, 25, 15, False), (30, 30, 20, True)])
def test_the_floors_are_25_runs_overall_and_per_file_and_16_burners(repo: Path, runs: int, per_file_runs: int, burners: int, ok: bool) -> None:
    per_file = {f: {"mode": "stress", "runs_made": per_file_runs, "executed": 50} for f in ALL}
    problem = stress.proof_problem(_valid_proof(repo, runs_made=runs, burners=burners, per_file=per_file), _git(repo, "rev-parse", "HEAD^{tree}"), ALL)
    assert (problem is None) is ok, problem


def test_a_file_that_ran_fewer_than_25_loaded_times_is_not_covered_whatever_the_top_line_says(repo: Path) -> None:
    per_file = _valid_proof(repo)["per_file"]
    per_file[INTEG] = {"mode": "stress", "runs_made": 0, "executed": 0}
    problem = stress.proof_problem(_valid_proof(repo, per_file=per_file), _git(repo, "rev-parse", "HEAD^{tree}"), ALL)
    assert problem is not None and INTEG in problem and "runs" in problem


def test_an_exempt_file_needs_no_runs_but_a_file_missing_from_per_file_is_refused(repo: Path) -> None:
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    per_file = _valid_proof(repo)["per_file"]
    per_file[INTEG] = {"mode": "exempt", "runs_made": 0, "marks": ["slow"]}
    assert stress.proof_problem(_valid_proof(repo, per_file=per_file, exempt=[INTEG]), tree, ALL) is None
    del per_file[INTEG]
    assert stress.proof_problem(_valid_proof(repo, per_file=per_file), tree, ALL) is not None


def test_an_exempt_state_proof_is_accepted_without_burners_or_runs(repo: Path) -> None:
    per_file = {f: {"mode": "exempt", "runs_made": 0, "marks": ["lint"]} for f in ALL}
    proof = _valid_proof(repo, state="exempt", runs_made=0, burners=0, per_file=per_file, exempt=ALL, ci_shape={"state": "skipped"})
    assert stress.proof_problem(proof, _git(repo, "rev-parse", "HEAD^{tree}"), ALL) is None


# ── real pytest, the real checker ────────────────────────────────────────────

def test_a_real_run_of_pytest_and_the_real_checker_calls_an_all_skipped_integration_file_vacuous(tmp_path: Path) -> None:
    """No fakes: a repository with one passing unit file and one integration file that skips every test (not in ALL_SKIP_ALLOWED)."""
    path = tmp_path / "real"
    (path / "tests").mkdir(parents=True)
    (path / "scripts").mkdir()
    shutil.copy(REPO_ROOT / "scripts" / "assert_integration_affected_ran.py", path / "scripts")
    (path / "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts = "-m \'not integration\'"\nmarkers = ["integration: x"]\ntestpaths = ["tests"]\n')
    (path / ".gitignore").write_text("__pycache__/\n*.pyc\n")
    _git(path, "init", "-q", "-b", "main")
    _git(path, "add", "pyproject.toml", ".gitignore", "scripts/assert_integration_affected_ran.py")
    _commit(path, "base", {"README.md": "x\n"})
    _git(path, "tag", "base")
    _commit(path, "tests", {"tests/test_unit_ok.py": "def test_unit_ok():\n    assert 1 == 1\n",
                            "tests/test_integ_skip.py": "import pytest\n\npytestmark = pytest.mark.integration\n\n\ndef test_integ_skip():\n    pytest.skip('no tool here')\n"})
    proof_file, out = tmp_path / "p.json", io.StringIO()
    argv = ["--repo", str(path), "--base", "base", "--tip", "HEAD", "--runs", "1", "--burners", "0", "--workers", "1", "--allow-non-linux",
            "--proof", str(proof_file), "--workdir", str(tmp_path / "w")]
    code = stress.main(argv, stdout=out, env={**os.environ, **NONE_ENV})
    proof = json.loads(proof_file.read_text())
    assert code == 1 and proof["state"] == "vacuous", out.getvalue()
    assert "tests/test_integ_skip.py" in proof["detail"] and proof["per_file"]["tests/test_unit_ok.py"]["executed"] == 1
    assert proof["ci_shape"]["state"] == "failed"
    assert proof["integration_session"]["exit"] == 0 and proof["per_file"]["tests/test_integ_skip.py"]["runs_made"] == 1, "the real plugin ran the session"
    assert proof["per_file"]["tests/test_integ_skip.py"]["skipped"] == 1 and proof["per_file"]["tests/test_integ_skip.py"]["executed"] == 0
    assert any("tests/test_integ_skip.py: all 1 tests skipped" in p for p in proof["ci_shape"]["problems"]), proof["ci_shape"]["problems"]


# ── the push gate leg ───────────────────────────────────────────────────────

def _report(repo: Path, proofs: list[tuple[Path, object]], base: str = "base") -> tuple[bool, str, str]:
    out, err = io.StringIO(), io.StringIO()
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    return leg.report(repo, base, _git(repo, "rev-parse", "HEAD"), tree, proofs, out, err), out.getvalue(), err.getvalue()


def test_a_push_that_adds_tests_without_a_proof_reports_and_names_a_command_that_works_on_a_fresh_copy(repo: Path) -> None:
    reported, out, _err = _report(repo, [])
    assert reported is True
    assert out.startswith("PUSH_CHECK_REPORT stress-new-tests") and "3 added or changed test file(s)" in out
    assert "scripts/build-gate-jar.sh --lab-run" in out, "the jar is built before the stress run"
    assert "lab-remote --host chas! -c lab-4c8g --fetch stress.json" in out and "scripts/stress_new_tests.py" in out and "--proof stress.json" in out
    assert out.index("build-gate-jar.sh") < out.index("scripts/stress_new_tests.py")
    assert "Linux" in out, "the text says why a host is pinned"
    assert "--max-minutes" in out and "60" in out and "partial" in out
    assert "NX_TEST_T2_SUBSTRATE=none" not in out, "a proof made that way is refused, so the report does not offer it"


def test_a_proof_for_another_tree_is_reported_not_accepted_by_the_leg(repo: Path) -> None:
    other = (Path("other.json"), _valid_proof(repo, tree="f" * 40))
    reported, out, err = _report(repo, [other])
    assert reported is True and "other.json" in out and "ran on tree" in out and "accepted" not in err


def test_an_unreadable_proof_is_named_in_the_report(repo: Path) -> None:
    reported, out, _err = _report(repo, [(Path("junk.json"), "cannot read it as JSON: boom")])
    assert reported is True and "junk.json" in out and "cannot read it as JSON" in out


def test_a_proof_of_another_leg_is_not_named(repo: Path) -> None:
    reported, out, _err = _report(repo, [(Path("seam.json"), {"state": "passed", "tree": "a" * 40})])
    assert reported is True and "seam.json" not in out


def test_a_proof_for_this_tree_silences_the_report_is_noted_and_recorded_like_the_other_legs(repo: Path) -> None:
    reported, out, err = _report(repo, [(Path("stress.json"), _valid_proof(repo))])
    assert reported is False and "PUSH_CHECK_REPORT" not in out
    assert "PUSH_CHECK_NOTE stress-new-tests" in err and "stress.json" in err and "25 run(s)" in err
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    assert f"PUSH_PROOF_ACCEPTED stress-new-tests tree={tree[:12]} started_at=2027-01-15T08:00:00Z elapsed_s=700 host=chas file=stress.json" in out.splitlines()


def test_an_accepted_proof_with_exempt_files_names_them(repo: Path) -> None:
    per_file = _valid_proof(repo)["per_file"]
    per_file[OLD] = {"mode": "exempt", "runs_made": 0, "marks": ["lint"]}
    _reported, _out, err = _report(repo, [(Path("stress.json"), _valid_proof(repo, per_file=per_file, exempt=[OLD]))])
    assert "exempt" in err and OLD in err and "lint" in err


def test_a_push_without_test_changes_prints_nothing(repo: Path) -> None:
    reported, out, err = _report(repo, [], base="HEAD")
    assert reported is False and out == "" and err == ""


def test_changed_test_infrastructure_is_noted_as_not_stressed(wide_repo: Path) -> None:
    out, err = io.StringIO(), io.StringIO()
    leg.report(wide_repo, "base", _git(wide_repo, "rev-parse", "HEAD"), _git(wide_repo, "rev-parse", "HEAD^{tree}"), [], out, err)
    assert "PUSH_CHECK_NOTE stress-new-tests test infrastructure changed" in err.getvalue() and "tests/_helper.py" in err.getvalue()


def test_the_leg_never_raises_on_what_it_cannot_read(repo: Path) -> None:
    reported, out, err = _report(repo, [(Path("junk.json"), "cannot read it as JSON: boom")], base="no-such-ref")
    assert reported is False and out == "" and "PUSH_CHECK_NOTE stress-new-tests could not examine" in err


def test_a_fault_importing_the_scripts_module_cannot_take_the_leg_down(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "stress_new_tests", None)
    reported, out, err = _report(repo, [])
    assert reported is False and out == "" and "PUSH_CHECK_NOTE stress-new-tests could not examine" in err


def test_a_fault_importing_the_leg_cannot_take_the_gate_down(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "_push_check_stress", None)
    out, err = io.StringIO(), io.StringIO()
    assert gate.run_stress_leg(repo, "base", "HEAD", _git(repo, "rev-parse", "HEAD^{tree}"), [], out, err) is False
    assert "PUSH_CHECK_NOTE stress-new-tests could not load" in err.getvalue()


def test_the_gate_helper_reports_through_the_leg(repo: Path) -> None:
    out, err = io.StringIO(), io.StringIO()
    assert gate.run_stress_leg(repo, "base", "HEAD", _git(repo, "rev-parse", "HEAD^{tree}"), [], out, err) is True
    assert out.getvalue().startswith("PUSH_CHECK_REPORT stress-new-tests")


def test_the_leg_is_no_gate_check_so_nothing_in_the_gate_can_refuse_on_its_account() -> None:
    assert "stress-new-tests" not in gate.SPECS and "stress-new-tests" not in gate.ORDER and "stress-new-tests" not in gate.SKIPPABLE


def test_the_proof_file_is_git_ignored() -> None:
    done = subprocess.run(["git", "-C", str(REPO_ROOT), "check-ignore", "-q", "stress.json"], check=False)
    assert done.returncode == 0, "git does not ignore stress.json at the root"
