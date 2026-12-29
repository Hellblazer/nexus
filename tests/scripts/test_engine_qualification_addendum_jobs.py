# SPDX-License-Identifier: AGPL-3.0-or-later
"""``job`` items of a record's addendum: their runs, pairs, logs and the engines they bound (nexus-qouqu.1.12)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import pg_candidate_manifest as pg
from tests.scripts._q4_addendum import (  # noqa: F401 - tree, addendum and rule are fixtures
    FIRST,
    JOB,
    MAPS,
    PG19,
    RESULTS,
    Addendum,
    _held,
    _job_log,
    _libs,
    _run,
    addendum,
    rule,
    tree,
)
from tests.scripts._q4_tree import ENGINE


# Job items: every run they hold, not only the ones their lines name.

RUN = f"{JOB}/evidence/run.extra/17-0.8.7"


@pytest.mark.parametrize("pairs", [[PG19], [FIRST]])
def test_narrowing_a_jobs_pairs_cannot_drop_its_runs(addendum: Addendum, pairs: list[str]) -> None:
    addendum.item(JOB)["pairs"] = pairs
    addendum.save()
    _held(addendum, "its runs name a pair the item does not: 17.12/1.0.0")


def test_a_pair_that_only_ran_the_baseline_is_declared_and_checked(addendum: Addendum) -> None:
    _baseline_only(addendum)
    summary = _run(addendum)
    assert summary["held"] == [] and summary["addendum"]["baseline_only"] == {JOB: [PG19]}
    addendum.write(f"{JOB}/baseline.log", "PASS\n")
    addendum.pin()
    _held(addendum, f"no baseline.log passed {PG19}")


def test_a_wholly_unbound_job_lists_the_runs_that_booted_an_engine(addendum: Addendum) -> None:
    for name in ("engine.loaded", "version.json"):
        for path in (addendum.root / JOB).rglob(name):
            path.unlink()
    addendum.write(f"{RUN}/engine-base.log", "started\n")
    addendum.item(JOB)["engine_bound"] = False
    addendum.pin()
    summary = _run(addendum)
    assert summary["held"] == []
    assert summary["addendum"]["unbound_runs"] == {JOB: ["evidence/run.extra/17-0.8.7"]}


@pytest.mark.parametrize("marker", ["engine.log", "engine-1.log", "engine-base.log", "version.json"])
def test_every_run_that_booted_an_engine_records_it(addendum: Addendum, marker: str) -> None:
    addendum.write(f"{RUN}/{marker}", '{"release_version": "1.0.4"}')
    addendum.pin()
    _held(addendum, "evidence/run.extra/17-0.8.7 booted an engine and records no engine.loaded")


def test_a_declared_unbound_item_still_names_a_run_without_its_engine(addendum: Addendum) -> None:
    addendum.item(JOB)["engine_bound"] = False
    addendum.write(f"{RUN}/engine.log", "started\n")
    addendum.pin()
    _held(addendum, "booted an engine and records no engine.loaded")


def _job_chain(addendum: Addendum, change) -> None:
    chain = json.loads(addendum.chain("chain.json", FIRST))
    change(chain)
    addendum.write(f"{JOB}/evidence/extra/out/chain.json", json.dumps(chain))
    addendum.pin()


@pytest.mark.parametrize(("change", "message"), [
    (lambda d: d.update(passed=False, failures=["lost"]), "did not pass: lost"),
    (lambda d: _libs(d, "preload")[0].append({"path": "/opt/x/hook.so", "deleted": False, "origin": "other"}),
     "/opt/x/hook.so"),
    (lambda d: d.update(engine_sha256="sha256:" + "a" * 64), "ran another engine"),
])
def test_a_chain_file_in_a_job_item_is_judged(addendum: Addendum, change, message: str) -> None:
    _job_chain(addendum, change)
    _held(addendum, message)


@pytest.mark.parametrize("field", ["completed", "passed", "failures"])
def test_a_job_result_with_a_verdict_field_is_judged(addendum: Addendum, field: str) -> None:
    red = {"completed": False, "passed": False, "failures": ["x"]}[field]
    addendum.write(f"{JOB}/evidence/extra/out/probe.json",
                   json.dumps({"pair": FIRST, "started": "2026-12-29T00:00:00Z", field: red}))
    addendum.pin()
    _held(addendum, "did not pass")


def test_a_job_measurement_without_a_verdict_field_is_named_not_judged(addendum: Addendum) -> None:
    path = f"{JOB}/evidence/extra/out/cell.json"
    addendum.write(path, json.dumps({"pair": FIRST, "started": "2026-12-29T00:00:00Z", "recall": 1.0}))
    addendum.pin()
    summary = _run(addendum)
    assert summary["held"] == [] and summary["addendum"]["no_verdict_field"] == [path]


@pytest.mark.parametrize("text", ["", "{}", "[]", '{"pair": "17.12/0.8.7"}', '{"started": "2026-12-29T00:00:00Z"}'])
@pytest.mark.parametrize("path", [f"{JOB}/evidence/extra/out/probe.json",
                                  f"{RESULTS}/round2/runs/x-17.12-0.8.7/out/race2.json",
                                  f"{RESULTS}/round2/runs/chain.json"])
def test_a_listed_result_file_must_say_which_run_it_is(addendum: Addendum, path: str, text: str) -> None:
    addendum.write(path, text)
    addendum.pin()
    _held(addendum, "is empty or lacks pair and started")


def test_error_lines_are_counted_and_do_not_hold(addendum: Addendum) -> None:
    addendum.write(f"{JOB}/evidence/extra/pg.log", "ERROR:  cookie mismatch\nLOG: ok\n2026 ERROR [main] x\n")
    addendum.pin()
    summary = _run(addendum)
    assert summary["held"] == [] and summary["addendum"]["error_lines"] == {JOB: 2}


def _baseline_only(addendum: Addendum) -> None:
    item = addendum.item(JOB)
    item.update(pairs=list(pg.PAIRS[:2]), baseline_only=[PG19])
    del item["verdicts"][_job_log(PG19).removeprefix(JOB + "/")]
    addendum.write(f"{JOB}/{_job_log(PG19).removeprefix(JOB + '/')}", f"started {PG19}\n")
    addendum.write(f"{JOB}/baseline.log", f"PASS {PG19}\n")
    addendum.pin()


def test_a_pair_another_log_passed_is_not_baseline_only(addendum: Addendum) -> None:
    _baseline_only(addendum)
    addendum.write(f"{JOB}/evidence/extra/worker.log", f"extra PASS {PG19}\n")
    addendum.pin()
    _held(addendum, f"{PG19} is not baseline_only: a log other than baseline.log passed it")


def test_a_failed_result_for_a_baseline_only_pair_is_judged(addendum: Addendum) -> None:
    _baseline_only(addendum)
    addendum.write(f"{JOB}/evidence/extra/out/probe.json",
                   json.dumps({"pair": PG19, "started": "2026-12-29T00:00:00Z", "passed": False, "failures": ["x"]}))
    addendum.pin()
    _held(addendum, f"({PG19}): did not pass: x")


def test_a_failure_line_in_a_log_no_verdict_names_holds(addendum: Addendum) -> None:
    addendum.write(f"{JOB}/evidence/extra/worker.log", "step 4 FAIL lost a row\n")
    addendum.pin()
    _held(addendum, "evidence/extra/worker.log reports a failure")


@pytest.mark.parametrize("alone", [["18.0/1.0.0"], [FIRST]])
def test_baseline_only_names_an_unjudged_pair_of_the_record(addendum: Addendum, alone: list[str]) -> None:
    addendum.item(JOB)["baseline_only"] = alone
    addendum.write(f"{JOB}/baseline.log", f"PASS {alone[0]}\n")
    addendum.pin()
    _held(addendum, "baseline_only names a judged pair or none of the record's")


def test_only_a_maps_item_supplements_a_row(addendum: Addendum) -> None:
    for item, directory in ((RESULTS, f"{RESULTS}/round2/runs/z"), (JOB, f"{JOB}/evidence/z")):
        addendum.write(f"{directory}/out/chain.json", addendum.chain("chain3.json", FIRST))
    addendum.pin()
    summary = _run(addendum)
    assert summary["held"] == []
    assert all(path.startswith(f"{MAPS}/") for path in summary["addendum"]["maps_runs"].values())


def test_a_failure_line_in_a_verdict_file_of_another_name_holds(addendum: Addendum) -> None:
    addendum.write(f"{JOB}/verdict.out", f"PASS {FIRST}\nstep 4 FAIL lost a row\n")
    addendum.item(JOB)["verdicts"]["verdict.out"] = [f"PASS {FIRST}"]
    addendum.pin()
    _held(addendum, "verdict.out reports a failure")


def test_only_a_maps_item_must_have_mapped_vector(addendum: Addendum) -> None:
    def change(data: dict) -> None:
        for stage in data.get("library_inventory") or data["stages"]:
            for libraries in _libs(data, stage):
                libraries[:] = [lib for lib in libraries if not lib["path"].endswith("/vector.so")]

    _job_chain(addendum, change)
    assert _run(addendum)["held"] == []


@pytest.mark.parametrize("name", ["evidence/extra/late.log", "evidence/extra/late.status"])
def test_an_unlisted_log_or_status_in_a_job_item_holds(addendum: Addendum, name: str) -> None:
    addendum.write(f"{JOB}/{name}", "fail\n")
    _held(addendum, f"{name} is in the item and no digest list names it")


def test_a_result_with_no_verdict_field_still_names_one_of_the_jobs_pairs(addendum: Addendum) -> None:
    addendum.write(f"{JOB}/evidence/extra/out/cell.json",
                   json.dumps({"pair": "18.0/1.0.0", "started": "2026-12-29T00:00:00Z"}))
    addendum.pin()
    _held(addendum, "a result for a pair the item does not name: 18.0/1.0.0")


# A job may bind its engine in the result file of the run that booted it.

CELL_RUN = f"{JOB}/cells/matrix-17.12-0.8.7/out"


def _boot(**over: object) -> dict:
    return {"engine_sha256": "sha256:" + ENGINE, "live_sha256": "sha256:" + ENGINE,
            "version": {"release_version": "1.0.4"}, **over}


def _cells(addendum: Addendum, boots: dict, logs: tuple[str, ...] = ("engine-base.log",)) -> None:
    """A job whose only record of its engine is the boots its cell files name."""
    for name in ("engine.loaded", "version.json"):
        for path in (addendum.root / JOB).rglob(name):
            path.unlink()
    for log in logs:
        addendum.write(f"{CELL_RUN}/{log}", "started\n")
    addendum.write(f"{CELL_RUN}/cell.json",
                   json.dumps({"pair": FIRST, "started": "2026-12-29T00:00:00Z", "boots": boots}))
    addendum.pin()


def test_a_cells_boots_bind_the_jobs_engine(addendum: Addendum) -> None:
    _cells(addendum, {"base": _boot(), "activated": _boot()}, ("engine-base.log", "engine-activated.log"))
    summary = _run(addendum)
    assert summary["held"] == [], summary["held"]
    assert summary["addendum"]["no_engine_binding"] == [] and summary["addendum"]["unbound_runs"] == {}


@pytest.mark.parametrize("over", [
    {"engine_sha256": "sha256:" + "a" * 64}, {"live_sha256": "sha256:" + "a" * 64},
    {"version": {"release_version": "1.0.3"}}, {"version": {}},
])
def test_a_boot_of_another_engine_holds(addendum: Addendum, over: dict) -> None:
    _cells(addendum, {"base": _boot(), "activated": _boot(**over)})
    _held(addendum, "boot activated is not the row's engine and release")


def test_an_engine_log_no_boot_names_is_an_unbound_run(addendum: Addendum) -> None:
    _cells(addendum, {"base": _boot()}, ("engine-base.log", "engine-activated.log"))
    _held(addendum, "cells/matrix-17.12-0.8.7/out booted an engine and records no engine.loaded")


@pytest.mark.parametrize("text", ["", "[1, 2]", '"text"'])
def test_a_jobs_json_that_is_no_result_does_not_hold(addendum: Addendum, text: str) -> None:
    addendum.write(f"{JOB}/evidence/extra/note.json", text)
    addendum.pin()
    assert _run(addendum)["held"] == []
