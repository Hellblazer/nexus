# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stress leg inside ``push_check_gate.run_gate``, and two reads of ``stress_new_tests`` that the first round left unpinned (nexus-zzbtl.11).

``run_gate`` is driven here with a range that adds a test file: the leg reports and the gate still passes (report mode never blocks a push).
The two reads: a proof whose ``tree_dirty`` is absent is refused, and a JUnit ``<error>`` case counts as a failure, an xfail as skipped.
"""
from __future__ import annotations

import io
import subprocess
from pathlib import Path

import pytest

import push_check_gate as gate
import stress_new_tests as stress

_GIT_ID = ["-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false"]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *_GIT_ID, *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture()
def added_test_range(tmp_path: Path) -> tuple[Path, str, str]:
    """(repo, base, tip): the base carries the arming script; the tip adds a test file under tests/."""
    repo = tmp_path / "g"
    repo.mkdir()
    _git(repo, "init", "-q", "--initial-branch=develop")
    (repo / "scripts").mkdir()
    (repo / gate.ARMING_SCRIPT).write_text("# the arming script\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_new_thing.py").write_text("def test_it():\n    assert True\n")
    _git(repo, "add", "tests/test_new_thing.py")
    _git(repo, "commit", "-q", "-m", "tip: a new test")
    return repo, base, _git(repo, "rev-parse", "HEAD")


def _run_gate(repo: Path, base: str, tip: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proofs: list[Path]) -> tuple[int, str, str]:
    monkeypatch.setattr(gate, "run_check", lambda spec, *_a, **_k: gate.Outcome(spec.name, True, seconds=0.1))
    work = tmp_path / "gw"
    work.mkdir(exist_ok=True)
    out, err = io.StringIO(), io.StringIO()
    code = gate.run_gate(repo, base, tip, proofs, {}, work, "python3", out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_a_range_that_adds_a_test_file_reports_the_stress_leg_and_the_gate_passes(added_test_range, tmp_path: Path,
                                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    repo, base, tip = added_test_range
    code, out, err = _run_gate(repo, base, tip, tmp_path, monkeypatch, [])
    assert code == gate.EXIT_OK, out + err
    assert "PUSH_CHECK_REPORT stress-new-tests" in out and "tests/test_new_thing.py" in out
    assert "PUSH_CHECKS_PASSED" in err and "stress-new-tests" in err.split("reported=", 1)[1].split(" in ", 1)[0]
    assert "PUSH_CHECKS_REFUSED" not in err


def test_a_proof_the_leg_cannot_read_is_reported_and_still_never_refuses(added_test_range, tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    repo, base, tip = added_test_range
    junk = tmp_path / "stress.json"
    junk.write_text("{ not json")
    code, out, err = _run_gate(repo, base, tip, tmp_path, monkeypatch, [junk])
    assert code == gate.EXIT_OK and "PUSH_CHECK_REPORT stress-new-tests" in out and "PUSH_CHECKS_REFUSED" not in err


# --- two reads of stress_new_tests -----------------------------------------------------------------------------------

def _proof(**over: object) -> dict:
    files = ["tests/test_a.py"]
    per_file = {"tests/test_a.py": {"mode": "stress", "runs_made": 25, "executed": 50, "passed": 50, "failed": 0, "skipped": 0,
                                    "seconds": 3.0, "marks": []}}
    body = {"kind": "stress-new-tests", "state": "passed", "platform": "linux", "substrate": "default", "tree": "t" * 40,
            "tree_dirty": False, "runs": 25, "runs_made": 25, "burners": 16, "fence": "fail", "failures": 0, "files": files,
            "per_file": per_file, "exempt": [], "ci_shape": {"state": "passed", "stripped": {"codex": []}}, "started_at": 1_800_000_000.0,
            "elapsed_s": 700.0, "host": "chas"}
    body.update(over)
    return body


def test_the_proof_check_accepts_the_fixture_it_mutates() -> None:
    assert stress.proof_problem(_proof(), "t" * 40, ["tests/test_a.py"]) is None


@pytest.mark.parametrize("dirty", [None, "missing", True, 0, "false"])
def test_a_proof_whose_tree_dirty_is_not_exactly_false_is_refused(dirty: object) -> None:
    """``watched_pytest.tree_state`` can answer (None, None); a proof that records no dirty state proves nothing about the tree."""
    body = _proof()
    if dirty == "missing":
        del body["tree_dirty"]
    else:
        body["tree_dirty"] = dirty
    problem = stress.proof_problem(body, "t" * 40, ["tests/test_a.py"])
    assert problem is not None and "tree_dirty" in problem


def _junit(tmp_path: Path, inner: str) -> Path:
    path = tmp_path / "junit.xml"
    path.write_text(f'<testsuites><testsuite><testcase classname="tests.test_a" name="test_x" time="0.5">{inner}</testcase></testsuite></testsuites>')
    return path


def test_a_junit_error_case_is_a_failure_and_not_a_pass(tmp_path: Path) -> None:
    read = stress.read_junit(_junit(tmp_path, '<error message="boom"/>'), ["tests/test_a.py"])
    assert read.per_file["tests/test_a.py"] == {"passed": 0, "failed": 1, "skipped": 0}
    assert read.executed == 1


def test_a_failure_case_is_a_failure_a_skip_is_not_executed_and_an_xfail_is_not_a_skip(tmp_path: Path) -> None:
    f = stress.read_junit(_junit(tmp_path, '<failure message="x"/>'), ["tests/test_a.py"])
    assert f.per_file["tests/test_a.py"]["failed"] == 1
    s = stress.read_junit(_junit(tmp_path, '<skipped type="pytest.skip" message="x"/>'), ["tests/test_a.py"])
    assert s.per_file["tests/test_a.py"] == {"passed": 0, "failed": 0, "skipped": 1} and s.executed == 0
    x = stress.read_junit(_junit(tmp_path, '<skipped type="pytest.xfail" message="x"/>'), ["tests/test_a.py"])
    assert x.per_file["tests/test_a.py"] == {"passed": 1, "failed": 0, "skipped": 0} and x.executed == 1, "an xfail ran"
