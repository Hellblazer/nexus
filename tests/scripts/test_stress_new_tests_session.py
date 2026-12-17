# SPDX-License-Identifier: AGPL-3.0-or-later
"""The integration runs of scripts/stress_new_tests.py (nexus-zzbtl.8, nexus-zzbtl.26): one pytest process boots the engine once
and runs the integration files 25 times, the script splits its JUnit back into runs, and a run that executes nothing, exits
non-zero or cannot be placed is red.

Split from test_stress_new_tests.py, which holds the rest and the shared fakes. Hermetic: throwaway git repositories and an
injected runner.
"""
from __future__ import annotations

from pathlib import Path
import os

import pytest

import stress_new_tests as stress
from tests.scripts.test_stress_new_tests import ALL, Clock, FakeBurners, FakeRunner, INTEG, NEW, OLD, repo, _run, _unit  # noqa: F401 -- repo is a fixture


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



def test_an_integration_run_that_executes_no_test_is_red(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 2}, integ_junit="skipped"))
    assert proof["state"] == "vacuous" and proof["failures"] == 25



def test_an_all_skipped_integration_file_that_ci_allows_is_not_vacuous(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stress, "all_skip_allowed", lambda: {INTEG})
    assert _run(repo, tmp_path, FakeRunner({}, {INTEG: 2}, integ_junit="skipped"))["state"] == "passed"



def test_an_integration_file_that_skips_everything_is_red_although_another_integration_file_ran(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = FakeRunner({NEW: 1}, {INTEG: 2, OLD: 1}, skip_files={INTEG})
    proof = _run(repo, tmp_path, runner)
    assert proof["state"] == "vacuous" and INTEG in proof["detail"] and proof["per_file"][OLD]["executed"] == 25



def test_a_loaded_integration_run_that_exits_non_zero_is_red_and_names_the_exit(repo: Path, tmp_path: Path) -> None:
    proof = _run(repo, tmp_path, FakeRunner({}, {INTEG: 3}, integ_rc=3))
    assert proof["state"] == "failed" and proof["failures"] == 25
    assert proof["failure_tails"][0]["exit"] == 3 and proof["failure_tails"][0]["group"] == "integ"
