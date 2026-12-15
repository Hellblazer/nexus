# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/stress_new_tests.py and the push gate's ``stress-new-tests`` leg (nexus-zzbtl.8).

Four release-PR CI restarts on the 8.9.0 cut each came from a test that passed on the author's laptop: a CI-only integration test
that was vacuous without its optional tool, a stderr race (1 in 25 under 16 busy loops), a stdin EOF under CI load, and a
Linux-only signal fence counting a test's own grandchild kill. The script runs the added and changed test files 25 times under
load with the fence in fail mode, plus a CI-shaped pass without the optional tools, and writes a proof.

Hermetic: throwaway git repositories and an injected runner. No real pytest run happens here.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import _push_check_stress as leg
import stress_new_tests as stress

NEW, OLD, GONE = "tests/test_new.py", "tests/test_old.py", "tests/test_gone.py"
INTEG = "tests/test_integ.py"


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


# ── selection ───────────────────────────────────────────────────────────────

def test_selection_picks_added_and_modified_test_files_and_nothing_else(repo: Path) -> None:
    assert stress.select_test_files(repo, "base", "HEAD") == sorted([NEW, OLD, INTEG])


def test_selection_skips_deleted_files_and_files_that_are_not_tests(repo: Path) -> None:
    picked = stress.select_test_files(repo, "base", "HEAD")
    assert GONE not in picked and "tests/conftest.py" not in picked and "scripts/helper.py" not in picked
    assert "tests/data_test_case.txt" not in picked and "tests/test_keep.py" not in picked      # unchanged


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


def test_the_environment_carries_the_fence_in_fail_mode_whatever_the_caller_exported() -> None:
    env = stress.stress_env({"NX_TEST_SIGNAL_FENCE": "off", "PATH": "/x", "PYTEST_ADDOPTS": "-k nothing"})
    assert env["NX_TEST_SIGNAL_FENCE"] == "fail" and env["PATH"] == "/x"
    assert "PYTEST_ADDOPTS" not in env, "an exported option could narrow the run the proof claims"


class FakeRunner:
    """Answers every command the script issues: collect-only listings, pytest runs (writing the junit file the command names),
    and the non-vacuity script. *behaviour* overrides by a key of the command."""

    def __init__(self, files: dict[str, int], integ: dict[str, int] | None = None, *, unit_rc: int = 0, fail_runs: set[int] | None = None,
                 empty_junit: bool = False, assert_rc: int = 0) -> None:
        self.files, self.integ = files, integ if integ is not None else {}
        self.unit_rc, self.fail_runs, self.empty_junit, self.assert_rc = unit_rc, fail_runs or set(), empty_junit, assert_rc
        self.calls: list[tuple[list[str], dict[str, str], Path]] = []
        self.unit_runs = 0

    @staticmethod
    def _junit(command: list[str]) -> Path:
        return Path(next(a for a in command if a.startswith("--junit-xml=")).split("=", 1)[1])

    @staticmethod
    def _write(path: Path, counts: dict[str, int], failing: str | None = None) -> None:
        cases = []
        for file, n in counts.items():
            module = file.removesuffix(".py").replace("/", ".")
            for i in range(n):
                bad = '><failure message="boom"/></testcase' if failing == f"{file}::t{i}" else "/"
                cases.append(f'<testcase classname="{module}" name="t{i}"{bad}>')
        path.write_text(f"<testsuites><testsuite>{''.join(cases)}</testsuite></testsuites>")

    def __call__(self, command: list[str], env: dict[str, str], cwd: Path) -> stress.Result:
        self.calls.append((list(command), dict(env), cwd))
        if "--collect-only" in command:
            counts = self.integ if "integration" in " ".join(command) else self.files
            return stress.Result(0 if any(counts.values()) else 5, "".join(f"{f}::t{i}\n" for f, n in counts.items() for i in range(n)))
        if any("assert_integration_affected_ran" in a for a in command):
            return stress.Result(self.assert_rc, "" if self.assert_rc == 0 else "::error::tests/test_integ.py executed no test\n")
        if any(a.startswith("--junit-xml=") for a in command):
            integration = any("integration" in a for a in command)
            if integration:
                self._write(self._junit(command), self.integ)
                return stress.Result(0, "")
            self.unit_runs += 1
            if self.empty_junit:
                self._junit(command).write_text("<testsuites/>")
                return stress.Result(5, "no tests ran")
            bad = self.unit_runs in self.fail_runs
            self._write(self._junit(command), self.files, "tests/test_new.py::t0" if bad else None)
            return stress.Result(1 if bad else self.unit_rc, "")
        raise AssertionError(f"unexpected command {command}")


class FakeBurners:
    def __init__(self) -> None:
        self.started: list[int] = []
        self.stopped = 0
        self.live_during_runs: list[bool] = []

    def start(self, count: int) -> list[object]:
        self.started.append(count)
        return [object()] * count

    def stop(self, procs: list[object]) -> None:
        self.stopped += 1


def _run(repo: Path, tmp_path: Path, runner: FakeRunner, burners: FakeBurners | None = None, **over: object) -> dict:
    burners = burners or FakeBurners()
    kwargs: dict = {"runs": 25, "burners": 16, "workers": "auto", "strip": ("codex",), "ci_env": {}, "runner": runner, "workdir": tmp_path / "w",
                    "burner_start": burners.start, "burner_stop": burners.stop, "env": {"PATH": os.environ["PATH"]}}
    kwargs.update(over)
    (tmp_path / "w").mkdir(exist_ok=True)
    return stress.run_stress(repo, "base", "HEAD", **kwargs)


def test_sixteen_busy_loops_run_around_25_unit_runs_with_the_fence_in_fail_mode(repo: Path, tmp_path: Path) -> None:
    runner, burners = FakeRunner({NEW: 2, OLD: 1}), FakeBurners()
    proof = _run(repo, tmp_path, runner, burners)
    unit = [(c, e) for c, e, _ in runner.calls if any(a.startswith("--junit-xml=") for a in c) and "integration" not in c]
    assert len(unit) == 25 and proof["runs"] == 25 and proof["burners"] == 16
    assert burners.started == [16] and burners.stopped == 1
    assert all(env["NX_TEST_SIGNAL_FENCE"] == "fail" for _, env in unit) and proof["fence"] == "fail"
    assert all("-n" in c for c, _ in unit)
    assert proof["state"] == "passed" and proof["failures"] == 0


def test_the_burners_stop_when_a_run_raises(repo: Path, tmp_path: Path) -> None:
    class Boom(FakeRunner):
        def __call__(self, command, env, cwd):  # type: ignore[no-untyped-def]
            if any(a.startswith("--junit-xml=") for a in command):
                raise RuntimeError("runner died")
            return super().__call__(command, env, cwd)

    burners = FakeBurners()
    with pytest.raises(RuntimeError):
        _run(repo, tmp_path, Boom({NEW: 1}), burners)
    assert burners.stopped == 1


def test_a_failing_run_is_counted_named_and_makes_the_proof_failed(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 2, OLD: 1}, fail_runs={4, 9}))
    assert proof["state"] == "failed" and proof["failures"] == 2 and proof["failed_runs"] == [4, 9]
    assert proof["flaky"] == {"tests/test_new.py::t0": 2}
    assert proof["per_file"][NEW]["failed"] == 2 and proof["per_file"][OLD]["failed"] == 0
    assert proof["per_file"][NEW]["passed"] == 25 * 2 - 2


# ── the real processes ──────────────────────────────────────────────────────

def test_the_real_burners_spin_until_stopped_and_are_gone_after(tmp_path: Path) -> None:
    procs = stress.start_burners(3)
    try:
        assert len(procs) == 3 and all(p.poll() is None for p in procs)
    finally:
        stress.stop_burners(procs)
    assert all(p.poll() is not None for p in procs)


def test_the_real_runner_ends_a_run_past_its_timeout_with_exit_124(tmp_path: Path) -> None:
    done = stress.make_runner(1)([sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ), tmp_path)
    assert done.returncode == 124 and "killed after 1s" in done.output
    ok = stress.make_runner(30)([sys.executable, "-c", "print('hi')"], dict(os.environ), tmp_path)
    assert (ok.returncode, ok.output.strip()) == (0, "hi")


# ── the CI-shaped pass ──────────────────────────────────────────────────────

def _bins(tmp_path: Path) -> tuple[Path, Path, str]:
    """Two PATH directories: one holds a ``codex`` and a ``uv``, the other a ``git``-like tool; returns them and the PATH."""
    first, second = tmp_path / "bin1", tmp_path / "bin2"
    for directory, names in ((first, ("codex", "uv")), (second, ("other",))):
        directory.mkdir()
        for name in names:
            tool = directory / name
            tool.write_text("#!/bin/sh\nexit 0\n")
            tool.chmod(0o755)
    return first, second, os.pathsep.join((str(first), str(second)))


def test_stripped_path_hides_the_named_tool_and_keeps_every_other_one(tmp_path: Path) -> None:
    _first, _second, path = _bins(tmp_path)
    assert shutil.which("codex", path=path)
    new_path, where = stress.stripped_path(path, ("codex",), tmp_path / "shadow")
    assert shutil.which("codex", path=new_path) is None
    assert shutil.which("uv", path=new_path) and shutil.which("other", path=new_path), "only the named tool goes"
    assert where == {"codex": [str(tmp_path / "bin1")]}


def test_a_tool_that_is_on_no_path_directory_is_reported_as_already_absent(tmp_path: Path) -> None:
    _first, _second, path = _bins(tmp_path)
    new_path, where = stress.stripped_path(path, ("claude",), tmp_path / "shadow")
    assert new_path == path and where == {"claude": []}


def test_the_ci_shape_pass_runs_integration_files_without_the_tool_and_feeds_the_junit_to_the_non_vacuity_check(repo: Path, tmp_path: Path) -> None:
    _first, _second, path = _bins(tmp_path)
    runner = FakeRunner({NEW: 1}, {INTEG: 3})
    proof = _run(repo, tmp_path, runner, env={"PATH": path, "NX_CODEX_BIN": "/opt/codex"})
    ci = [(c, e) for c, e, _ in runner.calls if "integration" in " ".join(c) and any(a.startswith("--junit-xml=") for a in c)]
    assert len(ci) == 1
    command, env = ci[0]
    assert shutil.which("codex", path=env["PATH"]) is None and shutil.which("uv", path=env["PATH"])
    assert "NX_CODEX_BIN" not in env and env["NX_TEST_SIGNAL_FENCE"] == "fail"
    assert command[command.index("addopts=") + 1] == "-m" and command[command.index("addopts=") + 2] == stress.INTEGRATION_MARK_EXPR and command[-1] == INTEG
    unit_envs = [e for c, e, _ in runner.calls if "-n" in c]
    assert unit_envs and all(shutil.which("codex", path=e["PATH"]) for e in unit_envs), "only the CI-shape pass loses the tool"
    (check,) = [c for c, _, _ in runner.calls if any("assert_integration_affected_ran" in a for a in c)]
    assert "--junit" in check and check[check.index("--collected") + 1] == "3" and "--selected" in check
    assert proof["ci_shape"]["stripped"] == {"codex": [str(tmp_path / "bin1")]} and proof["ci_shape"]["state"] == "passed"
    assert proof["state"] == "passed"


def test_a_non_vacuity_failure_in_the_ci_shape_pass_is_red(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}, {INTEG: 3}, assert_rc=1))
    assert proof["state"] == "failed" and proof["failures"] == 1
    assert proof["ci_shape"]["state"] == "failed" and "executed no test" in " ".join(proof["ci_shape"]["problems"])


def test_a_range_without_integration_tests_skips_the_ci_shape_pass_and_says_why(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}))
    assert proof["ci_shape"]["state"] == "skipped" and "no integration" in proof["ci_shape"]["reason"] and proof["state"] == "passed"


# ── vacuity ─────────────────────────────────────────────────────────────────

def test_a_run_that_collects_no_tests_is_red(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 1}, empty_junit=True))
    assert proof["state"] == "vacuous" and proof["failures"] == 25


def test_a_range_whose_files_collect_nothing_anywhere_is_red_and_runs_no_stress(repo: Path, tmp_path: Path) -> None:
    runner, burners = FakeRunner({NEW: 0, OLD: 0}, {}), FakeBurners()
    proof = _run(repo, tmp_path, runner, burners)
    assert proof["state"] == "vacuous" and "collected 0 tests" in proof["detail"]
    assert burners.started == [] and not any("-n" in c for c, _, _ in runner.calls)


def test_a_range_with_no_test_files_has_nothing_to_stress(repo: Path, tmp_path: Path) -> None:
    runner = FakeRunner({})
    proof = stress.run_stress(repo, "HEAD", "HEAD", runs=25, burners=16, workers="auto", strip=("codex",), ci_env={}, runner=runner,
                              workdir=tmp_path, burner_start=FakeBurners().start, burner_stop=FakeBurners().stop, env={"PATH": "/x"})
    assert proof["state"] == "empty" and proof["files"] == [] and runner.calls == []


# ── the proof ───────────────────────────────────────────────────────────────

def test_the_proof_names_the_tree_the_runs_and_each_file(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({NEW: 2, OLD: 1}))
    assert proof["tree"] == _git(repo, "rev-parse", "HEAD^{tree}") and proof["tip"] == _git(repo, "rev-parse", "HEAD")
    assert proof["kind"] == "stress-new-tests" and proof["tree_dirty"] is False
    assert proof["files"] == sorted([NEW, OLD, INTEG]) and proof["per_file"][NEW]["passed"] == 50
    json.dumps(proof)


def test_a_dirty_checkout_is_marked_dirty(repo: Path, tmp_path: Path) -> None:
    (repo / "stray.py").write_text("x = 1\n")
    assert _run(repo, tmp_path, FakeRunner({NEW: 1}))["tree_dirty"] is True


def test_the_proof_file_is_written_by_main_and_the_exit_is_one_on_a_red(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "proof.json"
    argv = ["--repo", str(repo), "--base", "base", "--tip", "HEAD", "--proof", str(out), "--workdir", str(tmp_path)]
    assert stress.main(argv, runner=FakeRunner({NEW: 1}), burners=FakeBurners(), platform="linux", stdout=io.StringIO()) == 0
    assert json.loads(out.read_text())["state"] == "passed"
    assert stress.main(argv, runner=FakeRunner({NEW: 1}, fail_runs={1}), burners=FakeBurners(), platform="linux", stdout=io.StringIO()) == 1
    assert json.loads(out.read_text())["state"] == "failed"


def test_main_refuses_the_stress_mode_off_linux_unless_allowed(repo: Path, tmp_path: Path) -> None:
    runner = FakeRunner({NEW: 1})
    argv = ["--repo", str(repo), "--base", "base", "--tip", "HEAD", "--proof", str(tmp_path / "p.json"), "--workdir", str(tmp_path)]
    out = io.StringIO()
    assert stress.main(argv, runner=runner, burners=FakeBurners(), platform="darwin", stdout=out) == 2
    assert "Linux" in out.getvalue() and runner.calls == [] and not (tmp_path / "p.json").exists()
    assert stress.main([*argv, "--allow-non-linux"], runner=runner, burners=FakeBurners(), platform="darwin", stdout=io.StringIO()) == 0


def test_the_help_carries_the_lab_remote_line() -> None:
    assert "lab-remote -c lab-4c8g --fetch" in (stress.__doc__ or "") and "scripts/stress_new_tests.py" in (stress.__doc__ or "")


# ── the push gate leg ───────────────────────────────────────────────────────

def _valid_proof(repo: Path, **over: object) -> dict:
    files = sorted([NEW, OLD, INTEG])
    body = {"kind": "stress-new-tests", "state": "passed", "tree": _git(repo, "rev-parse", "HEAD^{tree}"), "tree_dirty": False, "runs": 25,
            "burners": 16, "fence": "fail", "failures": 0, "files": files, "ci_shape": {"state": "passed"}}
    body.update(over)
    return body


def test_a_proof_for_this_tree_is_accepted(repo: Path) -> None:
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    assert stress.proof_problem(_valid_proof(repo), tree, sorted([NEW, OLD, INTEG])) is None


def test_a_proof_for_another_tree_is_not_accepted(repo: Path) -> None:
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    problem = stress.proof_problem(_valid_proof(repo, tree="f" * 40), tree, sorted([NEW, OLD, INTEG]))
    assert problem is not None and "tree" in problem


@pytest.mark.parametrize(("over", "word"), [
    ({"state": "failed"}, "state"), ({"failures": 1}, "failure"), ({"runs": 3}, "runs"), ({"fence": "report"}, "fence"),
    ({"burners": 0}, "burner"), ({"tree_dirty": True}, "clean"), ({"kind": "pytest"}, "kind"), ({"files": [NEW]}, "file"),
    ({"ci_shape": {"state": "failed"}}, "CI-shape"),
])
def test_a_proof_that_ran_less_than_the_leg_asks_is_not_accepted(repo: Path, over: dict, word: str) -> None:
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    problem = stress.proof_problem(_valid_proof(repo, **over), tree, sorted([NEW, OLD, INTEG]))
    assert problem is not None and word in problem


def _report(repo: Path, proofs: list[tuple[Path, object]], base: str = "base") -> tuple[bool, str, str]:
    out, err = io.StringIO(), io.StringIO()
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    return leg.report(repo, base, _git(repo, "rev-parse", "HEAD"), tree, proofs, out, err), out.getvalue(), err.getvalue()


def test_a_push_that_adds_tests_without_a_proof_reports_and_names_the_command(repo: Path) -> None:
    reported, out, _err = _report(repo, [])
    assert reported is True
    assert out.startswith("PUSH_CHECK_REPORT stress-new-tests") and "3 added or changed test file(s)" in out
    assert "lab-remote -c lab-4c8g --fetch stress.json" in out and "scripts/stress_new_tests.py" in out and "--proof stress.json" in out


def test_a_proof_for_another_tree_is_reported_not_accepted_by_the_leg(repo: Path) -> None:
    other = (Path("other.json"), _valid_proof(repo, tree="f" * 40))
    reported, out, err = _report(repo, [other])
    assert reported is True and "other.json" in out and "tree" in out and "accepted" not in err


def test_a_proof_for_this_tree_silences_the_report_and_is_noted(repo: Path) -> None:
    reported, out, err = _report(repo, [(Path("stress.json"), _valid_proof(repo))])
    assert reported is False and out == ""
    assert "PUSH_CHECK_NOTE stress-new-tests" in err and "stress.json" in err and "25 run(s)" in err


def test_a_push_without_test_changes_prints_nothing(repo: Path) -> None:
    reported, out, err = _report(repo, [], base="HEAD")
    assert reported is False and out == "" and err == ""


def test_the_leg_never_raises_on_what_it_cannot_read(repo: Path) -> None:
    reported, out, err = _report(repo, [(Path("junk.json"), "cannot read it as JSON: boom")], base="no-such-ref")
    assert reported is False and out == "" and "PUSH_CHECK_NOTE stress-new-tests could not examine" in err


def test_the_leg_is_report_only_owned_by_release() -> None:
    text = Path(leg.__file__).read_text(encoding="utf-8")
    assert "# owner: release" in text and "# class: A" in text
    assert not hasattr(leg, "REFUSED_TOKEN"), "a report-mode leg has no refusal token"
