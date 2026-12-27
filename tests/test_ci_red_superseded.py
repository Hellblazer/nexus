# SPDX-License-Identifier: AGPL-3.0-or-later
"""The develop-red hold reads a red as superseded once its failed jobs reran green on a later push (``nexus.ci_red_superseded``).

Directive: T2 ``nexus/sam-directive-release-time-low-hanging-fruit-2026-12-16``. The rule is job-level on purpose: a docs-only
push skips shards while its workflow reads success, so a workflow that went green says nothing about the jobs that failed. Rows
here have the shapes the tuple store returns for ``board/ci/nexus-develop--owner``, ``--push`` and ``--done`` (the engine's
done row is ``{"runs": [[run id, attempt, workflow, conclusion]], "carried": [[workflow, run id, conclusion, sha]], "n": ...}``);
GitHub is a stub that answers ``actions/runs/<id>/jobs`` from a table. ``test_the_8_10_1_red_*`` replays the real history of
2026-12-16 from ``tests/fixtures/ci_red_superseded_8_10_1.json``, captured once.
"""
from __future__ import annotations

import io
import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nexus import ci_red_superseded as sup

T, L1, L2, L3 = "a1" * 20, "b2" * 20, "c3" * 20, "d4" * 20
CI, SVC = "CI", "Service CI"
SHARD, GATE, LINT = "pytest (Python 3.12, shard 1/6)", "pytest-gate", "ruff lint"


# ── row and job builders ─────────────────────────────────────────────────────────────────────────

def _row(sub: str, at: str, dims: dict[str, Any], body: dict[str, Any] | str) -> Any:
    return SimpleNamespace(id=f"{sub}-{at}".ljust(64, "0"), created_at=at, dims=dims, sender_session=None,
                           body=body if isinstance(body, str) else json.dumps(body))


def owner(tip: str, at: str = "2026-12-16T10:00:00Z", *, kind: str = "owner") -> Any:
    body: dict[str, Any] = {"owner": "i2", "episode_at": "2026-12-16T09:59:00Z", "suspects": [tip]} if kind == "owner" else {}
    return _row("owner", at, {"kind": kind, "from": "engine", "sha": tip}, body)


def push(sha: str, base: str, at: str) -> Any:
    return _row("push", at, {"kind": "push", "from": "i3", "sha": sha}, {"base": base, "n": 1})


def done(sha: str, runs: list[list[Any]], at: str, *, outcome: str = "success", **body: Any) -> Any:
    fields = {"state": "concluded", "sha": sha, "runs": runs, "n": len(runs), **body}
    return _row("done", at, {"kind": "sha", "from": "github", "sha": sha, "outcome": outcome}, fields)


def jobs(run_id: int, sha: str, workflow: str, conclusions: Mapping[str, str | None], *, attempt: int = 1,
         attempts: Mapping[str, int] | None = None) -> list[dict[str, Any]]:
    """The jobs of a run's latest attempt: a conclusion of None is a job still running."""
    return [{"name": name, "status": "completed" if c is not None else "in_progress", "conclusion": c, "head_sha": sha,
             "workflow_name": workflow, "run_attempt": (attempts or {}).get(name, attempt), "completed_at": "2026-12-16T10:00:00Z"}
            for name, c in conclusions.items()]


class Github:
    """``actions/runs/<id>/jobs`` as a table; a value that is an exception is raised. Counts its calls."""

    def __init__(self, table: Mapping[int, Any]) -> None:
        self.table, self.calls = dict(table), 0

    def __call__(self, run_id: int) -> Any:
        self.calls += 1
        got = self.table[run_id]
        if isinstance(got, Exception):
            raise got
        return got


RED_RUN, GREEN_RUN, NEWER_RUN = 101, 102, 103
FAILED = {LINT: "success", SHARD: "failure", GATE: "failure"}
GREEN = {LINT: "success", SHARD: "success", GATE: "success"}


def _red(**extra: Any) -> dict[str, list[Any]]:
    """An open red at T (CI failed its shard and the gate), L1 pushed on T, with the rows of both."""
    return {"owner": [owner(T)], "push": [push(L1, T, "2026-12-16T10:05:00Z")],
            "done": [done(T, [[RED_RUN, 1, CI, "failure"]], "2026-12-16T10:30:00Z", outcome="failure"),
                     done(L1, [[GREEN_RUN, 1, CI, "success"]], "2026-12-16T11:00:00Z")], **extra}


def _verdict(rows: Mapping[str, list[Any]], table: Mapping[int, Any]) -> sup.Verdict:
    return sup.evaluate(rows["owner"], rows["push"], rows["done"], Github(table))


def _table(more: Mapping[int, Any] | None = None) -> dict[int, Any]:
    return {RED_RUN: jobs(RED_RUN, T, CI, FAILED), GREEN_RUN: jobs(GREEN_RUN, L1, CI, GREEN), **(more or {})}


# ── the rule ─────────────────────────────────────────────────────────────────────────────────────

def test_a_failed_job_that_reran_green_on_a_later_push_clears_the_red() -> None:
    v = _verdict(_red(), _table())
    assert v.superseded and (v.tip, v.by) == (T, L1)
    assert v.jobs == (f"{CI}: {SHARD}", f"{CI}: {GATE}")
    assert v.line() == f"PUSH_RED_SUPERSEDED {T} by {L1} jobs={CI}: {SHARD}; {CI}: {GATE}"


def test_a_job_skipped_on_the_later_push_holds_though_its_workflow_is_green() -> None:
    """The trap: a docs-only push skips the shards and the workflow still reads success."""
    skipped = {LINT: "success", SHARD: "skipped", GATE: "success"}
    v = _verdict(_red(), _table({GREEN_RUN: jobs(GREEN_RUN, L1, CI, skipped)}))
    assert v.state == "holds" and SHARD in v.reason and "skipped" in v.reason, v


def test_a_job_absent_from_the_later_runs_holds() -> None:
    absent = {LINT: "success", GATE: "success"}
    v = _verdict(_red(), _table({GREEN_RUN: jobs(GREEN_RUN, L1, CI, absent)}))
    assert v.state == "holds" and "absent" in v.reason, v


def test_green_on_a_push_then_failed_on_a_newer_push_holds() -> None:
    rows = _red()
    rows["push"].append(push(L2, L1, "2026-12-16T11:10:00Z"))
    rows["done"].append(done(L2, [[NEWER_RUN, 1, CI, "failure"]], "2026-12-16T11:40:00Z", outcome="failure"))
    v = _verdict(rows, _table({NEWER_RUN: jobs(NEWER_RUN, L2, CI, {LINT: "success", SHARD: "failure", GATE: "failure"})}))
    assert v.state == "holds" and L2[:7] in v.reason and "failed" in v.reason, v


def test_a_newer_push_still_running_the_job_holds() -> None:
    rows = _red()
    rows["push"].append(push(L2, L1, "2026-12-16T11:10:00Z"))
    rows["done"].append(done(L2, [[NEWER_RUN, 1, CI, None]], "2026-12-16T11:15:00Z", state="failing"))
    v = _verdict(rows, _table({NEWER_RUN: jobs(NEWER_RUN, L2, CI, {LINT: "success", SHARD: None, GATE: None})}))
    assert v.state == "holds" and "running" in v.reason, v


def test_a_newer_push_that_skips_the_job_does_not_revoke_the_green() -> None:
    """A docs-only push after the rerun says nothing about the shard; the earlier green stands."""
    rows = _red()
    rows["push"].append(push(L2, L1, "2026-12-16T11:10:00Z"))
    rows["done"].append(done(L2, [[NEWER_RUN, 1, CI, "success"]], "2026-12-16T11:40:00Z"))
    v = _verdict(rows, _table({NEWER_RUN: jobs(NEWER_RUN, L2, CI, {LINT: "success", SHARD: "skipped", GATE: "success"})}))
    assert v.superseded and v.by == L1, v


def test_a_green_that_a_newer_failure_revoked_is_replaced_by_a_still_newer_green() -> None:
    rows = _red()
    rows["push"] += [push(L2, L1, "2026-12-16T11:10:00Z"), push(L3, L2, "2026-12-16T11:50:00Z")]
    rows["done"] += [done(L2, [[NEWER_RUN, 1, CI, "failure"]], "2026-12-16T11:40:00Z", outcome="failure"),
                     done(L3, [[104, 1, CI, "success"]], "2026-12-16T12:20:00Z")]
    v = _verdict(rows, _table({NEWER_RUN: jobs(NEWER_RUN, L2, CI, FAILED), 104: jobs(104, L3, CI, GREEN)}))
    assert v.superseded and v.by == L3, "L1's green is revoked by the failure on L2, a newer push; L3 is the green nothing newer revokes"


def test_a_workflow_carried_from_another_push_is_not_the_later_pushs_own_run() -> None:
    """L1's done row carries a green CI from elsewhere: it lists no own run of CI, so the failed jobs were not rerun."""
    rows = _red()
    rows["done"][1] = done(L1, [[GREEN_RUN, 1, SVC, "success"]], "2026-12-16T11:00:00Z",
                           carried=[[CI, 999, "success", "e5" * 20]])
    v = _verdict(rows, _table({GREEN_RUN: jobs(GREEN_RUN, L1, SVC, {"service build": "success"})}))
    assert v.state == "holds" and "absent" in v.reason, v


def test_a_later_push_whose_carry_is_unknown_still_lifts_when_the_workflow_ran_there_and_the_job_is_green() -> None:
    """halcyon's ruling (r1, M4): the carry of the covering push L is not read, only L's own runs. A null carry on L is no hold."""
    rows = _red()
    rows["done"][1] = done(L1, [[GREEN_RUN, 1, CI, "success"]], "2026-12-16T11:00:00Z", carried=None)
    v = _verdict(rows, _table())
    assert v.superseded and (v.tip, v.by) == (T, L1), v


def test_a_later_push_whose_carry_is_unknown_holds_when_the_workflow_did_not_run_there() -> None:
    """The same null carry, but CI is not among L's own runs (only Service CI is): the job is absent, so nothing reran it."""
    rows = _red()
    rows["done"][1] = done(L1, [[GREEN_RUN, 1, SVC, "success"]], "2026-12-16T11:00:00Z", carried=None)
    v = _verdict(rows, _table({GREEN_RUN: jobs(GREEN_RUN, L1, SVC, {"service build": "success"})}))
    assert v.state == "holds" and "absent" in v.reason, v


def test_a_gh_read_that_fails_holds_and_says_what_it_could_not_read() -> None:
    v = _verdict(_red(), _table({GREEN_RUN: sup.Unreadable("gh api failed: HTTP 502")}))
    assert v.state == "holds" and "could not read" in v.reason and "HTTP 502" in v.reason, v
    assert NOT_PREFIX in v.line()


NOT_PREFIX = "PUSH_RED_NOT_SUPERSEDED"


def test_a_gh_read_of_the_reds_own_run_that_fails_holds() -> None:
    v = _verdict(_red(), _table({RED_RUN: sup.Unreadable("gh api failed: HTTP 403")}))
    assert v.state == "holds" and "HTTP 403" in v.reason, v


def test_an_exception_that_is_not_ours_from_the_gh_seam_is_a_hold_too() -> None:
    v = _verdict(_red(), _table({GREEN_RUN: RuntimeError("boom")}))
    assert v.state == "holds" and "RuntimeError" in v.reason, v


def test_a_run_for_another_commit_is_unreadable_not_green() -> None:
    v = _verdict(_red(), _table({GREEN_RUN: jobs(GREEN_RUN, L2, CI, GREEN)}))
    assert v.state == "holds" and "is for" in v.reason, v


def test_a_rerun_that_went_green_on_the_red_tip_itself_clears_it() -> None:
    """The done row says failure at attempt 1; the latest attempt of the same run has no failed job."""
    rows = _red()
    rows["push"], rows["done"] = [], rows["done"][:1]
    attempt2 = jobs(RED_RUN, T, CI, GREEN, attempt=2)
    v = _verdict(rows, {RED_RUN: attempt2})
    assert v.superseded and v.by == T and v.tip == T and "attempt 2" in v.jobs[0], v


def test_a_failed_run_whose_latest_attempt_shows_no_failed_job_is_unexplained_and_holds() -> None:
    rows = _red()
    v = _verdict(rows, _table({RED_RUN: jobs(RED_RUN, T, CI, GREEN)}))
    assert v.state == "holds" and "no failed job" in v.reason, v


def test_no_open_red_is_no_verdict() -> None:
    assert _verdict({"owner": [], "push": [], "done": []}, {}).state == "no-red"
    cleared = {"owner": [owner(T), owner(L1, "2026-12-16T12:00:00Z", kind="clear")], "push": [], "done": []}
    v = _verdict(cleared, {})
    assert v.state == "no-red" and v.line() == ""


def test_two_failed_workflows_hold_for_the_one_that_is_not_a_full_run_workflow_even_when_both_reran_green() -> None:
    rows = _red()
    rows["done"][0] = done(T, [[RED_RUN, 1, CI, "failure"], [201, 1, SVC, "failure"]], "2026-12-16T10:30:00Z", outcome="failure")
    rows["done"][1] = done(L1, [[GREEN_RUN, 1, CI, "success"], [202, 1, SVC, "success"]], "2026-12-16T11:00:00Z")
    table = _table({201: jobs(201, T, SVC, {"service it": "failure", "service build": "success"}),
                    202: jobs(202, L1, SVC, {"service it": "success", "service build": "success"})})
    v = _verdict(rows, table)
    assert v.state == "holds" and f"{SVC}: service it is not a full-run job" in v.reason, v


def test_a_run_of_the_red_tip_still_in_flight_adds_no_failed_job_and_does_not_hold() -> None:
    """2026-12-16 15:31Z: the tip moved to 26692cd1 while its Service CI ran for another hour; its CI failures were the ones
    02a3bbe17a had already rerun green, and a still-running run has failed nothing yet."""
    rows = _red()
    rows["done"][0] = done(T, [[RED_RUN, 1, CI, "failure"], [201, 1, SVC, None]], "2026-12-16T10:30:00Z", outcome="failure", state="failing")
    running = jobs(201, T, SVC, {"service it": None, "service build": "success"})
    v = _verdict(rows, _table({201: running}))
    assert v.superseded and v.jobs == (f"{CI}: {SHARD}", f"{CI}: {GATE}"), v
    # ...and a job of it that has failed already is one of the failed jobs the later push must have rerun
    failed_so_far = jobs(201, T, SVC, {"service it": "failure", "service build": None})
    v = _verdict(rows, _table({201: failed_so_far}))
    assert v.state == "holds" and f"{SVC}: service it" in v.reason, v


def test_a_red_tip_whose_only_failing_run_has_failed_nothing_yet_holds() -> None:
    rows = _red()
    rows["done"][0] = done(T, [[RED_RUN, 1, CI, None]], "2026-12-16T10:30:00Z", outcome="failure", state="failing")
    v = _verdict(rows, _table({RED_RUN: jobs(RED_RUN, T, CI, {LINT: "success", SHARD: None, GATE: None})}))
    assert v.state == "holds" and "no failed job is known" in v.reason, v


def test_a_rerun_of_the_red_tip_that_is_still_running_holds() -> None:
    rows = _red()
    rows["push"], rows["done"] = [], rows["done"][:1]
    v = _verdict(rows, {RED_RUN: jobs(RED_RUN, T, CI, {LINT: "success", SHARD: None, GATE: None}, attempt=2)})
    assert v.state == "holds" and "rerun" in v.reason, v


INTEGRATION = "pytest (integration, affected)"
MCPB = "mcpb lock resolve gate (nexus-zzkko)"


@pytest.mark.parametrize("job", [
    MCPB, "install constraints resolve gate (nexus-imhgf)", "write-seam behavioural gate (nexus-h29w1)",
    "CA-3 live (PG from source + pgvector, linux-amd64)", "CA-3 live (PG from source + pgvector, mac-arm64)",
    "pytest (integration, affected)", "pytest (integration, affected, shard 2/3)", "pytest (docs readers)",
    "pytest (carry: changelog readers, Python 3.12)", "integration release floor (all shards)", "a job nobody has heard of"])
def test_a_failed_job_outside_the_full_run_list_holds_whatever_a_later_push_shows(job: str) -> None:
    """Always-run jobs gate their work by step-level ifs and end success with it skipped; a later push's green says nothing
    (r2, the mcpb, constraints, write-seam and CA-3 jobs), and a selection is the push's own range (r1 Sig 2)."""
    table = _table({RED_RUN: jobs(RED_RUN, T, CI, {LINT: "success", job: "failure"}),
                    GREEN_RUN: jobs(GREEN_RUN, L1, CI, {LINT: "success", job: "success"})})
    v = _verdict(_red(), table)
    assert v.state == "holds" and job in v.reason and "is not a full-run job" in v.reason, v


def test_a_red_mcpb_gate_on_the_tip_and_a_green_one_on_the_later_push_holds() -> None:
    """The gate is green on L because its steps were skipped (L touched nothing it checks): no rerun happened."""
    table = _table({RED_RUN: jobs(RED_RUN, T, CI, {LINT: "success", MCPB: "failure"}),
                    GREEN_RUN: jobs(GREEN_RUN, L1, CI, {LINT: "success", MCPB: "success"})})
    v = _verdict(_red(), table)
    assert v.state == "holds" and "mcpb" in v.reason and "is not a full-run job" in v.reason, v


def test_a_job_outside_the_list_that_reran_green_on_the_red_tip_itself_still_clears() -> None:
    rows = _red()
    rows["push"], rows["done"] = [], rows["done"][:1]
    v = _verdict(rows, {RED_RUN: jobs(RED_RUN, T, CI, {LINT: "success", MCPB: "success", INTEGRATION: "success"}, attempt=2)})
    assert v.superseded and v.by == T, v


def test_a_failed_job_of_another_workflow_holds_as_not_a_full_run_job() -> None:
    rows = _red()
    rows["done"][0] = done(T, [[RED_RUN, 1, SVC, "failure"]], "2026-12-16T10:30:00Z", outcome="failure")
    table = {RED_RUN: jobs(RED_RUN, T, SVC, {"Java tests": "failure"}), GREEN_RUN: jobs(GREEN_RUN, L1, SVC, {"Java tests": "success"})}
    assert "is not a full-run job" in _verdict(rows, table).reason


def test_the_full_run_jobs_are_keyed_by_workflow_and_the_gate_names_its_companion() -> None:
    assert sup.FULL_RUN_JOBS == {"CI": ("ruff lint", "pytest (Python", "pytest (lint markers"),
                                 "Service CI": ("Java tests + jOOQ codegen drift guard",)}
    assert sup.GATE_NEEDS == {("CI", "pytest-gate"): "pytest (Python"}


def test_the_gate_alone_failing_on_the_tip_lifts_only_on_a_push_whose_shards_ran() -> None:
    """pytest-gate ends success on a docs-only push with its whole-run gate steps skipped: its green counts only beside green shards."""
    rows = _red()
    only_gate = {RED_RUN: jobs(RED_RUN, T, CI, {LINT: "success", SHARD: "success", GATE: "failure"})}
    docs_only = {LINT: "success", SHARD: "skipped", GATE: "success"}
    held = _verdict(rows, {**only_gate, GREEN_RUN: jobs(GREEN_RUN, L1, CI, docs_only)})
    assert held.state == "holds" and GATE in held.reason and "unbacked" in held.reason, held
    assert _verdict(rows, {**only_gate, GREEN_RUN: jobs(GREEN_RUN, L1, CI, GREEN)}).superseded


def test_a_done_row_newer_than_the_reds_for_a_push_outside_the_chain_holds() -> None:
    """A push with no base link is invisible to the chain and cannot revoke the green: it holds the lift (critique r1, Sig 3)."""
    rows = _red()
    stray = "e5" * 20
    rows["done"].append(done(stray, [[NEWER_RUN, 1, CI, "failure"]], "2026-12-16T11:30:00Z", outcome="failure"))
    v = _verdict(rows, _table({NEWER_RUN: jobs(NEWER_RUN, stray, CI, FAILED)}))
    assert v.state == "holds" and stray[:7] in v.reason and "chain" in v.reason, v


def test_a_done_row_for_a_push_outside_the_chain_older_than_the_reds_does_not_hold() -> None:
    rows = _red()
    older = "e6" * 20
    rows["done"].append(done(older, [[NEWER_RUN, 1, CI, "success"]], "2026-12-16T09:00:00Z"))
    assert _verdict(rows, _table()).superseded


def test_a_newest_descendant_with_no_done_row_does_not_revoke_an_earlier_green() -> None:
    """A clean in-flight run writes no done row (only a failing state does), so a push still running cannot be seen; the green stands."""
    rows = _red()
    rows["push"].append(push(L2, L1, "2026-12-16T11:10:00Z"))
    v = _verdict(rows, _table())
    assert v.superseded and v.by == L1, v


def test_a_failing_carried_workflow_of_the_red_tip_counts_as_a_failed_run() -> None:
    rows = _red()
    rows["done"][0] = done(T, [[RED_RUN, 1, CI, "success"]], "2026-12-16T10:30:00Z", outcome="failure",
                           carried=[[SVC, 301, "failure", "f6" * 20]])
    table = {RED_RUN: jobs(RED_RUN, T, CI, GREEN), 301: jobs(301, "f6" * 20, SVC, {"service it": "failure"}), GREEN_RUN: jobs(GREEN_RUN, L1, CI, GREEN)}
    v = _verdict(rows, table)
    assert v.state == "holds" and SVC in v.reason, "CI is green but L1 has no own Service CI run"


@pytest.mark.parametrize("body", [
    {"carried": None},                                   # the carry read failed: another workflow may be red
    {"carried": [], "carried_n": 2},                     # entries were dropped
    {"n": 3},                                            # runs were dropped
])
def test_a_red_tip_done_row_that_cannot_be_read_whole_holds(body: dict[str, Any]) -> None:
    rows = _red()
    rows["done"][0] = done(T, [[RED_RUN, 1, CI, "failure"]], "2026-12-16T10:30:00Z", outcome="failure", **body)
    if "n" in body:
        rows["done"][0] = _row("done", "2026-12-16T10:30:00Z", rows["done"][0].dims,
                               {"state": "concluded", "sha": T, "runs": [[RED_RUN, 1, CI, "failure"]], "n": 3})
    v = _verdict(rows, _table())
    assert v.state == "holds", v


def test_no_done_row_for_the_red_tip_holds() -> None:
    rows = _red()
    rows["done"] = rows["done"][1:]
    assert "no done row" in _verdict(rows, _table()).reason


def test_a_red_tip_done_row_with_no_failed_run_holds() -> None:
    rows = _red()
    rows["done"][0] = done(T, [[RED_RUN, 1, CI, "success"]], "2026-12-16T10:30:00Z", outcome="failure")
    assert "names no failed run" in _verdict(rows, _table()).reason


def test_a_push_nobody_recorded_after_the_red_holds() -> None:
    rows = _red()
    rows["push"] = []
    assert "no push has been recorded" in _verdict(rows, _table()).reason


def test_a_later_push_whose_own_done_row_is_not_a_success_cannot_clear_the_red() -> None:
    rows = _red()
    rows["done"][1] = done(L1, [[GREEN_RUN, 1, CI, "success"]], "2026-12-16T11:00:00Z", outcome="failure")
    v = _verdict(rows, _table())
    assert v.state == "holds" and "not a success" in v.reason, v


def test_pushes_that_do_not_link_back_to_the_red_tip_are_not_its_descendants() -> None:
    rows = _red()
    rows["push"] = [push(L1, "9" * 40, "2026-12-16T10:05:00Z")]  # based on a commit the chain does not reach from T
    assert "no push has been recorded" in _verdict(rows, _table()).reason


def test_the_chain_orders_descendants_by_base_links_not_by_arrival() -> None:
    rows = [push(L3, L2, "2026-12-16T10:01:00Z"), push(L2, L1, "2026-12-16T10:09:00Z"), push(L1, T, "2026-12-16T10:08:00Z")]
    assert sup.descendants(T, rows) == [L1, L2, L3]


def test_a_branching_chain_visits_children_in_time_order_depth_first() -> None:
    a, b, c = "01" * 20, "02" * 20, "03" * 20
    rows = [push(a, T, "2026-12-16T10:01:00Z"), push(b, T, "2026-12-16T10:02:00Z"), push(c, a, "2026-12-16T10:03:00Z")]
    assert sup.descendants(T, rows) == [a, c, b]


def test_more_pushes_than_the_check_reads_holds() -> None:
    shas = [f"{i:02x}" * 20 for i in range(1, sup.MAX_DESCENDANTS + 2)]
    rows = _red()
    rows["push"] = [push(s, T if i == 0 else shas[i - 1], f"2026-12-16T10:{i:02d}:00Z") for i, s in enumerate(shas)]
    assert "pushes landed" in _verdict(rows, _table()).reason


def test_the_whole_read_is_one_call_per_run_not_per_job() -> None:
    gh = Github(_table())
    rows = _red()
    assert sup.evaluate(rows["owner"], rows["push"], rows["done"], gh).superseded
    assert gh.calls == 2, "the red tip's run and the later push's run, once each"


# ── a failure carried from an older commit ────────────────────────────────────────────────────────

#: Develop in commit order: PRE, X (its Service CI failed), PASSED (a later Service CI run), T (the red tip), BASE (what the
#: push goes onto), AFTER (not yet under the base). SIDE is on none of it.
PRE, X, PASSED, BASE, AFTER, SIDE = "01" * 20, "1f" * 20, "2e" * 20, "3d" * 20, "4c" * 20, "5b" * 20
HISTORY = (PRE, X, PASSED, T, BASE, AFTER)
OLD_RED_RUN, PASS_RUN, LATER_RUN = 501, 502, 503
JAVA, DETECT = "Java tests + jOOQ codegen drift guard", "service change detection"
JAVA_FAILED = {DETECT: "success", JAVA: "failure"}
JAVA_PASSED = {DETECT: "success", JAVA: "success"}


def _ancestry(a: str, b: str) -> bool:
    return a in HISTORY and b in HISTORY and HISTORY.index(a) <= HISTORY.index(b)


def _carried_red(sha: str, run_id: int = PASS_RUN, *, at: str = "2026-12-25T21:30:00Z") -> dict[str, list[Any]]:
    """2026-12-27: T is green itself and carries Service CI's old failure from X. *sha*'s Service CI run is on the board only
    as an entry another push's row carries (its own done row has expired), and nothing has been pushed after T."""
    return {"owner": [owner(T)], "push": [],
            "done": [done(T, [[RED_RUN, 1, CI, "success"]], "2026-12-27T10:27:00Z", outcome="success",
                          carried=[[SVC, OLD_RED_RUN, "failure", X]]),
                     done("e5" * 20, [[104, 1, CI, "success"]], at, carried=[[SVC, run_id, "success", sha]])]}


def _service(*runs: tuple[int, str, Mapping[str, str | None]]) -> dict[int, Any]:
    return {OLD_RED_RUN: jobs(OLD_RED_RUN, X, SVC, JAVA_FAILED), **{run: jobs(run, sha, SVC, c) for run, sha, c in runs}}


def _no_newer_runs(workflow: str, after: int) -> list[sup.RunRef]:
    return []


def _carried_verdict(rows: Mapping[str, list[Any]], table: Mapping[int, Any], onto: str = BASE,
                     runs_of: sup.RunsOf = _no_newer_runs) -> sup.Verdict:
    return sup.evaluate(rows["owner"], rows["push"], rows["done"], Github(table), onto=onto, is_ancestor=_ancestry, runs_of=runs_of)


def test_a_carried_failure_is_superseded_by_the_job_passing_on_a_later_commit_under_the_base() -> None:
    v = _carried_verdict(_carried_red(PASSED), _service((PASS_RUN, PASSED, JAVA_PASSED)))
    assert v.superseded and (v.tip, v.by) == (T, PASSED), v
    assert v.line() == f"PUSH_RED_SUPERSEDED {T} by {PASSED} jobs={SVC}: {JAVA}"


def test_the_passing_run_may_be_a_done_rows_own_run() -> None:
    rows = _carried_red(PASSED)
    rows["done"][1] = done(PASSED, [[PASS_RUN, 1, SVC, "success"]], "2026-12-25T21:30:00Z")
    v = _carried_verdict(rows, _service((PASS_RUN, PASSED, JAVA_PASSED)))
    assert v.superseded and v.by == PASSED, v


def _control_supersedes() -> None:
    """The same rows with a real pass under the base lift: what each case below changes is the only thing holding."""
    assert _carried_verdict(_carried_red(PASSED), _service((PASS_RUN, PASSED, JAVA_PASSED))).superseded


@pytest.mark.parametrize("conclusion", ["skipped", "cancelled", "neutral", "failure", None])
def test_a_carried_failure_stands_when_the_job_did_not_succeed_on_the_later_commit(conclusion: str | None) -> None:
    _control_supersedes()
    v = _carried_verdict(_carried_red(PASSED), _service((PASS_RUN, PASSED, {DETECT: "success", JAVA: conclusion})))
    assert v.state == "holds" and "no run on the board passed it" in v.reason, v


def test_a_different_job_passing_does_not_supersede_the_failed_one() -> None:
    _control_supersedes()
    v = _carried_verdict(_carried_red(PASSED), _service((PASS_RUN, PASSED, {DETECT: "success"})))
    assert v.state == "holds" and JAVA in v.reason and "no run on the board passed it" in v.reason, v


@pytest.mark.parametrize("sha", [PRE, SIDE, AFTER], ids=["before-the-failure", "not-its-descendant", "not-under-the-base"])
def test_a_pass_outside_the_range_from_the_failure_to_the_base_does_not_supersede(sha: str) -> None:
    _control_supersedes()
    v = _carried_verdict(_carried_red(sha), _service((PASS_RUN, sha, JAVA_PASSED)))
    assert v.state == "holds" and "no run on the board passed it" in v.reason, v


def test_a_newer_failure_of_the_job_under_the_base_revokes_the_pass() -> None:
    _control_supersedes()
    rows = _carried_red(PASSED)
    rows["done"].append(done(BASE, [[LATER_RUN, 1, SVC, "failure"]], "2026-12-27T11:00:00Z", outcome="failure"))
    v = _carried_verdict(rows, _service((PASS_RUN, PASSED, JAVA_PASSED), (LATER_RUN, BASE, JAVA_FAILED)))
    assert v.state == "holds" and "failed on a newer run" in v.reason, v


@pytest.mark.parametrize(("conclusion", "lifts"), [("success", True), ("skipped", False)])
def test_the_java_job_failing_on_the_tip_itself_lifts_only_on_a_later_push_that_ran_it(conclusion: str, lifts: bool) -> None:
    rows = _red()
    rows["done"] = [done(T, [[RED_RUN, 1, SVC, "failure"]], "2026-12-16T10:30:00Z", outcome="failure"),
                    done(L1, [[GREEN_RUN, 1, SVC, "success"]], "2026-12-16T11:00:00Z")]
    v = _verdict(rows, {RED_RUN: jobs(RED_RUN, T, SVC, JAVA_FAILED),
                        GREEN_RUN: jobs(GREEN_RUN, L1, SVC, {DETECT: "success", JAVA: conclusion})})
    assert v.superseded is lifts, v
    assert v.by == (L1 if lifts else ""), v


def test_without_a_base_the_range_ends_at_the_red_tip() -> None:
    table = _service((PASS_RUN, PASSED, JAVA_PASSED))
    assert _carried_verdict(_carried_red(PASSED), table, onto="").superseded
    beyond = _service((PASS_RUN, BASE, JAVA_PASSED))
    assert _carried_verdict(_carried_red(BASE), beyond).superseded, "under the base given"
    assert _carried_verdict(_carried_red(BASE), beyond, onto="").state == "holds", "past the tip, and no base was given"


def test_a_carried_failure_whose_passing_run_cannot_be_read_holds_and_says_so() -> None:
    _control_supersedes()
    table = _service()
    table[PASS_RUN] = sup.Unreadable("gh api failed: HTTP 502")
    v = _carried_verdict(_carried_red(PASSED), table)
    assert v.state == "holds" and "HTTP 502" in v.reason, v


def test_an_ancestry_that_cannot_be_answered_holds() -> None:
    _control_supersedes()
    rows = _carried_red(PASSED)

    def unknown(a: str, b: str) -> bool:
        raise sup.Unreadable(f"git does not know {a[:7]}")

    v = sup.evaluate(rows["owner"], rows["push"], rows["done"], Github(_service((PASS_RUN, PASSED, JAVA_PASSED))),
                     onto=BASE, is_ancestor=unknown, runs_of=_no_newer_runs)
    assert v.state == "holds" and "git does not know" in v.reason, v


def test_git_ancestry_reads_the_repository_it_is_run_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def git(*args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                              cwd=tmp_path, check=True, capture_output=True, text=True, timeout=30).stdout.strip()

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "a")
    a = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "b")
    b = git("rev-parse", "HEAD")
    monkeypatch.chdir(tmp_path)
    assert sup.git_is_ancestor(a, b) and sup.git_is_ancestor(a, a)
    assert not sup.git_is_ancestor(b, a)
    with pytest.raises(sup.Unreadable):
        sup.git_is_ancestor("f" * 40, b)


def test_main_takes_the_base_commit_the_push_goes_onto() -> None:
    table = _service((PASS_RUN, BASE, JAVA_PASSED))
    out = io.StringIO()
    code = sup.main(["--base", "nexus-develop", "--onto", BASE], store=Store(_carried_red(BASE)), gh=_gh_text(table, [(PASS_RUN, BASE, "success")]), out=out,
                    is_ancestor=_ancestry)
    assert code == 0 and out.getvalue() == f"PUSH_RED_SUPERSEDED {T} by {BASE} jobs={SVC}: {JAVA}\n", out.getvalue()


# ── gh as the seam ───────────────────────────────────────────────────────────────────────────────

def _page(listed: list[dict[str, Any]], total: int) -> str:
    return json.dumps({"total_count": total, "jobs": listed})


def test_gh_jobs_reads_every_page_of_the_latest_attempt() -> None:
    first = jobs(7, T, CI, {f"job {i}": "success" for i in range(100)})
    second = jobs(7, T, CI, {"tail": "failure"})
    seen: list[list[str]] = []

    def gh(args: list[str], timeout: float) -> str:
        seen.append(args)
        return _page(first, 101) if "&page=1" in args[1] else _page(second, 101)

    got = sup.gh_jobs(gh)(7)
    assert len(got) == 101 and got[-1]["name"] == "tail"
    assert len(seen) == 2 and all("filter=latest" in a[1] and a[1].startswith("repos/{owner}/{repo}/actions/runs/7/jobs") for a in seen)


@pytest.mark.parametrize("answer", ["not json", "[]", '{"jobs": "x", "total_count": 1}', '{"jobs": []}', '{"jobs": [1], "total_count": 1}'])
def test_gh_jobs_that_answers_in_a_shape_it_cannot_read_is_unreadable(answer: str) -> None:
    with pytest.raises(sup.Unreadable):
        sup.gh_jobs(lambda args, timeout: answer)(7)


def test_gh_jobs_past_its_bound_is_unreadable_and_asks_gh_only_for_the_time_left() -> None:
    clock = iter([0.0, 1.0, 20.0])
    timeouts: list[float] = []

    def gh(args: list[str], timeout: float) -> str:
        timeouts.append(timeout)
        return _page(jobs(7, T, CI, {"a": "success"}), 99)   # more to come: a second page is asked for

    with pytest.raises(sup.Unreadable, match="14s bound"):
        sup.gh_jobs(gh, 14.0, clock=lambda: next(clock))(7)
    assert timeouts == [13.0]


def test_the_default_gh_maps_every_failure_to_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 502\n")

    monkeypatch.setattr("nexus.bounded_subprocess.run_bounded", boom)
    with pytest.raises(sup.Unreadable, match="HTTP 502"):
        sup.default_gh(["api", "x"], 1.0)

    def missing(*a: Any, **k: Any) -> Any:
        raise FileNotFoundError("gh")

    monkeypatch.setattr("nexus.bounded_subprocess.run_bounded", missing)
    with pytest.raises(sup.Unreadable, match="FileNotFoundError"):
        sup.default_gh(["api", "x"], 1.0)


# ── the command ──────────────────────────────────────────────────────────────────────────────────

class Store:
    def __init__(self, rows: Mapping[str, list[Any]] | Exception) -> None:
        self.rows = rows

    def rd(self, subspace: str, keys: dict[str, str], *, n: int, order: str) -> list[Any]:
        if isinstance(self.rows, Exception):
            raise self.rows
        kind = subspace.rsplit("--", 1)[1]
        assert keys == {"topic": f"nexus-develop--{kind}"} and order == "desc" and n >= 100
        return list(reversed(self.rows[kind]))


def _gh_text(table: Mapping[int, Any], listed: Sequence[tuple[int, str, str | None]] = ()):
    """``gh api`` over *table*; *listed* is the workflow's develop push runs, newest first."""
    def gh(args: list[str], timeout: float) -> str:
        if "/actions/workflows/" in args[1]:
            return json.dumps({"total_count": len(listed), "workflow_runs": [
                {"id": run_id, "run_attempt": 1, "status": "completed" if c else "in_progress", "conclusion": c, "head_sha": sha}
                for run_id, sha, c in listed]})
        run_id = int(args[1].split("/runs/")[1].split("/")[0])
        return _page(table[run_id], len(table[run_id]))
    return gh


def test_main_prints_one_marker_line_and_exits_0_on_a_supersession() -> None:
    out = io.StringIO()
    code = sup.main(["--base", "nexus-develop"], store=Store(_red()), gh=_gh_text(_table()), out=out)
    assert code == 0 and out.getvalue() == f"PUSH_RED_SUPERSEDED {T} by {L1} jobs={CI}: {SHARD}; {CI}: {GATE}\n"


def test_main_prints_the_reason_and_exits_1_when_the_red_stands() -> None:
    out = io.StringIO()
    skipped = jobs(GREEN_RUN, L1, CI, {LINT: "success", SHARD: "skipped", GATE: "success"})
    code = sup.main(["--base", "nexus-develop"], store=Store(_red()), gh=_gh_text(_table({GREEN_RUN: skipped})), out=out)
    assert code == 1 and out.getvalue().startswith(f"PUSH_RED_NOT_SUPERSEDED {T[:12]} ") and out.getvalue().count("\n") == 1


def test_main_with_no_open_red_prints_nothing() -> None:
    out = io.StringIO()
    code = sup.main(["--base", "nexus-develop"], store=Store({"owner": [], "push": [], "done": []}), gh=_gh_text({}), out=out)
    assert code == 1 and out.getvalue() == ""


def test_main_with_a_board_it_cannot_read_never_supersedes() -> None:
    out = io.StringIO()
    code = sup.main(["--base", "nexus-develop"], store=Store(ConnectionError("engine down")), gh=_gh_text({}), out=out)
    assert code == 1 and "could not read board/ci/nexus-develop" in out.getvalue() and "engine down" in out.getvalue()
    assert "PUSH_RED_SUPERSEDED " not in out.getvalue()


def test_main_runs_as_a_module_with_help() -> None:
    proc = subprocess.run([sys.executable, "-m", "nexus.ci_red_superseded", "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--base" in proc.stdout, proc.stderr


# ── the replay of 2026-12-16 ─────────────────────────────────────────────────────────────────────

FIXTURE = Path(__file__).parent / "fixtures" / "ci_red_superseded_8_10_1.json"
RED_OPENED = "2026-12-16T13:47:05.517889Z"        # the owner row that opened the red, at e521985e
ENGINE_CLEARED = "2026-12-16T16:45:26.111447Z"     # when the engine's clear row came, for aa718a18's green
LAST_OWNER_ROW = "2026-12-16T15:31:13.618379Z"     # the last owner row of the red: the tip moved to 26692cd1


def _replay_inputs() -> dict[str, Any]:
    data = json.loads(FIXTURE.read_text())
    rows = {k: [SimpleNamespace(id=r["id"], created_at=r["created_at"], dims=r["dims"], body=r["body"],
                                sender_session=r.get("sender_session")) for r in data[k]] for k in ("owner", "push", "done")}
    return {"rows": rows, "jobs": data["jobs"]}


def _as_of(at: str, inputs: Mapping[str, Any]) -> sup.Verdict:
    """The verdict the rule gives at instant *at*: only rows posted by then exist, and a job not yet completed then is running."""
    rows = {k: [r for r in v if r.created_at <= at] for k, v in inputs["rows"].items()}

    def jobs_at(run_id: int) -> list[dict[str, Any]]:
        stamp = at[:19] + "Z"
        return [{**job, "status": "in_progress", "conclusion": None} if job["completed_at"] and job["completed_at"] > stamp else job
                for job in inputs["jobs"][str(run_id)]]

    return sup.evaluate(rows["owner"], rows["push"], rows["done"], jobs_at)


def test_the_8_10_1_red_would_have_cleared_when_the_later_push_reran_its_failed_jobs_green() -> None:
    """The red opened at e521985e, and CI failed ``pytest (lint markers, group 1/2)`` and ``pytest-gate`` on it and on every
    push after it. The first push that ran both green was 02a3bbe17a (its done row at 15:15:51Z); the board's red stayed open
    until the engine's clear row for aa718a18 at 16:45:26Z, 89 minutes later, and its last owner row (15:31:13Z) came 15
    minutes after this rule would have cleared it. Replayed instant by instant over every board row and job completion."""
    inputs = _replay_inputs()
    instants = sorted({r.created_at for k in inputs["rows"] for r in inputs["rows"][k]}
                      | {j["completed_at"] for js in inputs["jobs"].values() for j in js if j["completed_at"]})
    verdicts = [(at, _as_of(at, inputs)) for at in instants if RED_OPENED <= at < ENGINE_CLEARED]
    assert len(verdicts) > 100, "the replay must walk the red's whole window"
    first = next(((at, v) for at, v in verdicts if v.superseded), None)
    assert first is not None, "the rule never cleared the red"
    at, v = first
    assert at == "2026-12-16T15:15:51.342535Z"
    assert v.tip == "78754fad47dee7a8ec39f48476f01d9cb59030cc" and v.by == "02a3bbe17aab5102c3fbf61dee740f86d60beb9a"
    assert v.jobs == ("CI: pytest (lint markers, group 1/2)", "CI: pytest-gate")
    assert at < LAST_OWNER_ROW < ENGINE_CLEARED
    assert all(not v.superseded for t, v in verdicts if t < at), "cleared before any push had rerun both jobs green"
    held = [v.reason for t, v in verdicts if t < at]
    assert len(set(held)) > 3, "the holds before it have reasons, not one blanket"
    # It stays superseded to the engine's clear, through the tip's move to 26692cd1 at 15:31:13Z, whose Service CI was still running.
    assert all(v.superseded and v.by == "02a3bbe17aab5102c3fbf61dee740f86d60beb9a" for t, v in verdicts if t >= at)
    assert {v.tip[:8] for t, v in verdicts if t >= at} == {"78754fad", "26692cd1"}
