# SPDX-License-Identifier: AGPL-3.0-or-later
"""What revokes a pass in ``nexus.ci_red_superseded``: a red is lifted only on positive evidence, and what cannot be read holds.

Damaged or trimmed board rows, a newer run that has not listed the job yet, and a newer run whose done row has expired (read from
GitHub's run listing). Rows and builders are those of ``tests/test_ci_red_superseded.py``.
"""
from __future__ import annotations

import io
import json
from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from nexus import ci_red_superseded as sup
from tests.test_ci_red_superseded import (
    AFTER, BASE, CI, DETECT, FAILED, GREEN, GREEN_RUN, JAVA, JAVA_FAILED, JAVA_PASSED, L1, L2, LATER_RUN, LINT, NEWER_RUN, PASS_RUN,
    PASSED, RED_RUN, SHARD, SVC, T, X, Github, Store, _ancestry, _carried_red, _carried_verdict, _gh_text, _red, _row, _service,
    _table, _verdict, done, jobs, push,
)

_AT = "2026-12-27T11:00:00Z"
_PASS = (PASS_RUN, PASSED, JAVA_PASSED)


def _listed(run_id: int, sha: str, conclusion: str | None = "failure", workflow: str = SVC) -> sup.RunRef:
    return sup.RunRef(run_id, 1, workflow, conclusion, sha)


def _listing(*runs: sup.RunRef):
    """A ``RunsOf`` over a fixed set of develop push runs."""
    def runs_of(workflow: str, after: int) -> list[sup.RunRef]:
        return [r for r in runs if r.workflow == workflow and r.run_id > after]
    return runs_of


def _raw(sha: str, body: dict[str, Any], at: str = _AT) -> Any:
    return _row("done", at, {"kind": "sha", "from": "github", "sha": sha, "outcome": "failure"}, {"state": "concluded", "sha": sha, **body})


def _control() -> None:
    """The rows every case below starts from lift: what a case adds is the only thing holding."""
    assert _carried_verdict(_carried_red(PASSED), _service(_PASS)).superseded


# ── 1. a damaged or trimmed row ──────────────────────────────────────────────────────────────────

_LATER_ENTRY = [LATER_RUN, 1, SVC, "failure"]
DAMAGE = {
    "null-attempt-in-a-run-entry": {"runs": [[LATER_RUN, None, SVC, "failure"]], "n": 1},
    "n-above-the-runs-listed": {"runs": [], "n": 1},
    "malformed-carried-entry": {"runs": [], "n": 0, "carried": [[SVC, "x", "failure", BASE]]},
    "carried-is-not-a-list": {"runs": [], "n": 0, "carried": "trimmed"},
    "carried-trimmed": {"runs": [], "n": 0, "carried": [], "carried_n": 1},
    "a-count-that-is-not-a-number": {"runs": [], "n": "1"},
}


@pytest.mark.parametrize("shape", sorted(DAMAGE))
def test_a_damaged_row_at_or_after_the_pass_revokes_it(shape: str) -> None:
    _control()
    for at in (PASSED, BASE):
        rows = _carried_red(PASSED)
        rows["done"].append(_raw(at, DAMAGE[shape]))
        v = _carried_verdict(rows, _service(_PASS))
        assert v.state == "holds" and f"the done row of {at[:7]}" in v.reason, (at, v)


@pytest.mark.parametrize("shape", sorted(DAMAGE))
def test_a_damaged_row_before_the_pass_or_past_the_base_says_nothing(shape: str) -> None:
    for at in (X, AFTER):
        rows = _carried_red(PASSED)
        rows["done"].append(_raw(at, DAMAGE[shape]))
        v = _carried_verdict(rows, _service(_PASS))
        assert v.superseded, (at, v)


def test_a_row_that_names_no_commit_revokes_the_pass() -> None:
    _control()
    rows = _carried_red(PASSED)
    rows["done"].append(_raw("", {"runs": [_LATER_ENTRY], "n": 1}))
    v = _carried_verdict(rows, _service(_PASS))
    assert v.state == "holds" and "names no commit" in v.reason, v


def test_a_newer_row_with_a_plain_null_carry_is_a_gated_run_in_flight_and_does_not_revoke() -> None:
    rows = _carried_red(PASSED)
    rows["done"].append(_raw(BASE, {"runs": [[104, 1, CI, "success"]], "n": 1, "carried": None}))
    assert _carried_verdict(rows, _service(_PASS)).superseded


@pytest.mark.parametrize("shape", sorted(DAMAGE))
def test_a_damaged_newer_row_revokes_the_push_chains_green(shape: str) -> None:
    assert _verdict(_red(), _table()).superseded
    # On L1 itself the damaged row is older than the green one, which stays L1's newest; on L2 it is the newer push's only row.
    for at, when in ((L1, "2026-12-16T10:50:00Z"), (L2, "2026-12-16T11:40:00Z")):
        rows = _red()
        rows["push"].append(push(L2, L1, "2026-12-16T11:10:00Z"))
        rows["done"].append(_raw(at, DAMAGE[shape], when))
        v = _verdict(rows, _table())
        assert v.state == "holds" and f"the done row of {at[:7]}" in v.reason, (at, v)


def test_a_row_that_names_no_commit_holds_the_push_chain_however_old_it_is() -> None:
    rows = _red()
    rows["done"].append(_raw("", {"runs": [], "n": 0}, "2026-12-16T09:00:00Z"))
    v = _verdict(rows, _table())
    assert v.state == "holds" and "names no commit" in v.reason, v


# ── 2. a newer run that has not listed the job yet ───────────────────────────────────────────────

# The last shape: the job it needs has finished and the job itself is not listed yet, so every listed job reads completed.
_UNLISTED = {"no-jobs-yet": {}, "a-job-it-needs-still-running": {DETECT: None}, "every-listed-job-finished": {DETECT: "success"}}


@pytest.mark.parametrize("shape", sorted(_UNLISTED))
def test_a_newer_run_in_flight_without_the_job_revokes_a_carried_pass(shape: str) -> None:
    _control()
    rows = _carried_red(PASSED)
    rows["done"].append(done(BASE, [[LATER_RUN, 1, SVC, None]], _AT, outcome="failure", state="failing"))
    v = _carried_verdict(rows, _service(_PASS, (LATER_RUN, BASE, _UNLISTED[shape])))
    assert v.state == "holds" and "running on a newer run" in v.reason, v


@pytest.mark.parametrize("shape", sorted(_UNLISTED))
def test_a_newer_run_in_flight_without_the_job_revokes_the_push_chains_green(shape: str) -> None:
    rows = _red()
    rows["push"].append(push(L2, L1, "2026-12-16T11:10:00Z"))
    rows["done"].append(done(L2, [[NEWER_RUN, 1, CI, None]], "2026-12-16T11:15:00Z", state="failing"))
    v = _verdict(rows, _table({NEWER_RUN: jobs(NEWER_RUN, L2, CI, _UNLISTED[shape])}))
    assert v.state == "holds" and "running" in v.reason, v


@pytest.mark.parametrize("in_flight_first", [True, False], ids=["in-flight-row-seen-first", "completed-row-seen-first"])
def test_a_run_one_row_still_has_in_flight_is_in_flight_whatever_another_row_says(in_flight_first: bool) -> None:
    """A rerun: another row's success does not settle a job the run still in flight has not listed again, in either order."""
    in_flight = done(BASE, [[LATER_RUN, 1, SVC, None]], _AT, outcome="failure", state="failing")
    completed = done(BASE, [[LATER_RUN, 1, SVC, "success"]], "2026-12-27T09:00:00Z")
    rows = _carried_red(PASSED)
    rows["done"] += [in_flight, completed] if in_flight_first else [completed, in_flight]
    v = _carried_verdict(rows, _service(_PASS, (LATER_RUN, BASE, {DETECT: "success"})))
    assert v.state == "holds" and "running on a newer run" in v.reason, v


@pytest.mark.parametrize("shape", sorted(_UNLISTED))
def test_an_unfinished_run_only_github_lists_revokes_the_pass_before_it_lists_the_job(shape: str) -> None:
    _control()
    table = _service(_PASS, (LATER_RUN, BASE, _UNLISTED[shape]))
    v = _carried_verdict(_carried_red(PASSED), table, runs_of=_listing(_listed(LATER_RUN, BASE, None)))
    assert v.state == "holds" and "running on a newer develop run" in v.reason, v


# ── 3. a newer run whose done row has expired ────────────────────────────────────────────────────

@pytest.mark.parametrize(("conclusion", "java", "said"), [
    ("failure", "failure", "failed"), (None, None, "running"), ("cancelled", "cancelled", "failed")])
def test_a_newer_run_only_github_lists_revokes_the_pass(conclusion: str | None, java: str | None, said: str) -> None:
    _control()
    table = _service(_PASS, (LATER_RUN, BASE, {DETECT: "success", JAVA: java}))
    v = _carried_verdict(_carried_red(PASSED), table, runs_of=_listing(_listed(LATER_RUN, BASE, conclusion)))
    assert v.state == "holds" and f"{said} on a newer develop run ({BASE[:7]}, run {LATER_RUN})" in v.reason, v


def test_a_newer_listed_run_on_the_passing_commit_itself_revokes_the_pass() -> None:
    table = _service(_PASS, (LATER_RUN, PASSED, JAVA_FAILED))
    v = _carried_verdict(_carried_red(PASSED), table, runs_of=_listing(_listed(LATER_RUN, PASSED)))
    assert v.state == "holds" and "newer develop run" in v.reason, v


@pytest.mark.parametrize("java", ["skipped", "success"])
def test_a_newer_listed_failure_that_did_not_fail_the_job_does_not_revoke(java: str) -> None:
    table = _service(_PASS, (LATER_RUN, BASE, {DETECT: "failure", JAVA: java}))
    assert _carried_verdict(_carried_red(PASSED), table, runs_of=_listing(_listed(LATER_RUN, BASE))).superseded


@pytest.mark.parametrize("sha", [X, AFTER], ids=["before-the-pass", "past-the-base"])
def test_a_listed_failure_outside_the_range_is_not_read(sha: str) -> None:
    table = _service(_PASS)   # no job list for LATER_RUN: reading it would raise
    assert _carried_verdict(_carried_red(PASSED), table, runs_of=_listing(_listed(LATER_RUN, sha))).superseded


def test_a_newer_listed_failure_whose_jobs_cannot_be_read_holds() -> None:
    table = _service(_PASS)
    table[LATER_RUN] = sup.Unreadable("gh api failed: HTTP 502")
    v = _carried_verdict(_carried_red(PASSED), table, runs_of=_listing(_listed(LATER_RUN, BASE)))
    assert v.state == "holds" and "unread on a newer develop run" in v.reason and "HTTP 502" in v.reason, v


@pytest.mark.parametrize("error", [sup.Unreadable("gh api failed: boom"), RuntimeError("boom")], ids=["unreadable", "other"])
def test_a_listing_that_cannot_be_read_holds(error: Exception) -> None:
    """``gh_runs`` raises :class:`sup.Unreadable`; anything else out of the listing is made one."""
    _control()

    def runs_of(workflow: str, after: int) -> list[sup.RunRef]:
        raise error

    v = _carried_verdict(_carried_red(PASSED), _service(_PASS), runs_of=runs_of)
    assert v.state == "holds" and "boom" in v.reason, v


def test_more_newer_failures_than_the_check_reads_holds() -> None:
    newer = [_listed(LATER_RUN + i, BASE) for i in range(sup.MAX_DESCENDANTS + 1)]
    table = _service(_PASS, *((r.run_id, BASE, {DETECT: "failure", JAVA: "skipped"}) for r in newer))
    v = _carried_verdict(_carried_red(PASSED), table, runs_of=_listing(*newer))
    assert v.state == "holds" and "more than the" in v.reason, v
    assert _carried_verdict(_carried_red(PASSED), table, runs_of=_listing(*newer[1:])).superseded


def test_without_a_run_listing_a_carried_failure_is_not_judged_from_the_board_alone() -> None:
    rows = _carried_red(PASSED)
    v = sup.evaluate(rows["owner"], rows["push"], rows["done"], Github(_service(_PASS)), onto=BASE, is_ancestor=_ancestry)
    assert v.state == "holds", v


def _runs_page(listed: Sequence[tuple[int, str, str | None]], total: int) -> str:
    return json.dumps({"total_count": total, "workflow_runs": [
        {"id": run_id, "run_attempt": 1, "status": "completed" if c is not None else "in_progress", "conclusion": c, "head_sha": sha}
        for run_id, sha, c in listed]})


def _paged(pages: Mapping[int, str], seen: list[str]):
    def gh(args: list[str], timeout: float) -> str:
        seen.append(args[1])
        return pages[int(args[1].rsplit("page=", 1)[1])]
    return gh


def test_gh_runs_pages_newest_first_until_it_reaches_the_passing_run() -> None:
    seen: list[str] = []
    pages = {1: _runs_page([(30, BASE, "failure"), (20, BASE, None)], 1104), 2: _runs_page([(15, T, "success"), (10, X, "failure")], 1104)}
    got = sup.gh_runs(_paged(pages, seen))(SVC, 10)
    assert [(r.run_id, r.sha, r.conclusion) for r in got] == [(30, BASE, "failure"), (20, BASE, None), (15, T, "success")]
    assert len(seen) == 2 and all(
        p.startswith("repos/{owner}/{repo}/actions/workflows/service-ci.yml/runs?branch=develop&event=push&per_page=100&page=")
        for p in seen)


@pytest.mark.parametrize("pages", [
    {1: _runs_page([], 0)},                                              # nothing listed: the passing run is not there
    {1: _runs_page([(30, BASE, "failure")], 1)},                         # the whole listing, and no run as old as the passing one
    {1: _runs_page([(30, BASE, "failure")], 9), 2: _runs_page([], 9)},   # an empty page before the total
    {1: "not json"}, {1: "[]"}, {1: '{"total_count": 1, "workflow_runs": [{"id": "x"}]}'}, {1: '{"workflow_runs": []}'},
], ids=["empty", "ends-short", "empty-page", "not-json", "not-an-object", "bad-entry", "no-total"])
def test_a_run_listing_that_does_not_reach_the_passing_run_is_unreadable(pages: dict[int, str]) -> None:
    with pytest.raises(sup.Unreadable):
        sup.gh_runs(_paged(pages, []))(SVC, 10)


def test_gh_runs_fetches_each_page_once_however_far_back_a_later_question_reaches() -> None:
    seen: list[str] = []
    pages = {1: _runs_page([(30, BASE, "failure"), (20, BASE, None)], 1104), 2: _runs_page([(10, X, "failure")], 1104)}
    runs_of = sup.gh_runs(_paged(pages, seen))
    assert [r.run_id for r in runs_of(SVC, 20)] == [30] and len(seen) == 1
    assert [r.run_id for r in runs_of(SVC, 10)] == [30, 20] and len(seen) == 2
    assert [r.run_id for r in runs_of(SVC, 30)] == [] and len(seen) == 2


def test_two_failed_jobs_of_one_workflow_read_its_run_listing_once() -> None:
    rows = _carried_red(PASSED)
    rows["done"] = [done(T, [[RED_RUN, 1, SVC, "success"]], "2026-12-27T10:27:00Z", carried=[[CI, 501, "failure", X]]),
                    done(L1, [[104, 1, SVC, "success"]], "2026-12-25T21:30:00Z", carried=[[CI, PASS_RUN, "success", PASSED]])]
    table = {501: jobs(501, X, CI, FAILED), PASS_RUN: jobs(PASS_RUN, PASSED, CI, GREEN)}
    seen: list[str] = []
    runs_of = sup.gh_runs(_paged({1: _runs_page([(PASS_RUN, PASSED, "success")], 1)}, seen))
    v = _carried_verdict(rows, table, runs_of=runs_of)
    assert v.superseded and len(v.jobs) == 2, v
    assert len(seen) == 1 and "/workflows/ci.yml/" in seen[0], seen


def test_gh_runs_of_a_workflow_with_no_known_file_is_unreadable() -> None:
    with pytest.raises(sup.Unreadable, match="no workflow file"):
        sup.gh_runs(lambda args, timeout: _runs_page([(10, X, "success")], 1))("Some Other CI", 10)


def test_main_reads_the_run_listing_and_holds_on_a_newer_failure_there() -> None:
    table = _service((PASS_RUN, BASE, JAVA_PASSED), (LATER_RUN, BASE, JAVA_FAILED))
    out = io.StringIO()
    listed = [(LATER_RUN, BASE, "failure"), (PASS_RUN, BASE, "success")]
    code = sup.main(["--base", "nexus-develop", "--onto", BASE], store=Store(_carried_red(BASE)), gh=_gh_text(table, listed), out=out,
                    is_ancestor=_ancestry)
    assert code == 1 and "newer develop run" in out.getvalue(), out.getvalue()


# ── 4. what else revokes, and what the carried rule leaves to the push chain ─────────────────────

def test_a_newer_run_on_the_board_whose_jobs_cannot_be_read_revokes_the_pass() -> None:
    _control()
    rows = _carried_red(PASSED)
    rows["done"].append(done(BASE, [[LATER_RUN, 1, SVC, "success"]], _AT))
    table = _service(_PASS)
    table[LATER_RUN] = sup.Unreadable("gh api failed: HTTP 502")
    v = _carried_verdict(rows, table)
    assert v.state == "holds" and "unread on a newer run" in v.reason, v


def test_git_failing_for_the_carried_rule_leaves_the_push_chain_to_judge_the_job() -> None:
    rows = _carried_red(PASSED)
    rows["push"] = [push(L1, T, "2026-12-27T10:30:00Z")]
    rows["done"].append(done(L1, [[GREEN_RUN, 1, SVC, "success"]], _AT))

    def broken(a: str, b: str) -> bool:
        raise sup.Unreadable("git does not know it")

    table = _service((GREEN_RUN, L1, JAVA_PASSED), _PASS)
    v = sup.evaluate(rows["owner"], rows["push"], rows["done"], Github(table), onto=BASE, is_ancestor=broken, runs_of=_listing())
    assert v.superseded and v.by == L1, v


def test_the_tips_own_failure_is_not_lifted_by_the_carried_rule() -> None:
    """A run on the board on a commit after the tip is not a push the chain recorded: the tip's own failure waits for one."""
    rows = _carried_red(BASE)
    rows["done"][0] = done(T, [[RED_RUN, 1, SVC, "failure"]], "2026-12-27T10:27:00Z", outcome="failure")
    table = {RED_RUN: jobs(RED_RUN, T, SVC, JAVA_FAILED), PASS_RUN: jobs(PASS_RUN, BASE, SVC, JAVA_PASSED)}
    v = _carried_verdict(rows, table)
    assert v.state == "holds" and "no push has been recorded" in v.reason, v


def test_the_carried_rule_reads_at_most_the_cap_of_runs_newest_first() -> None:
    oldest = PASS_RUN
    skipped = [PASS_RUN + i for i in range(1, sup.MAX_DESCENDANTS + 1)]
    rows = _carried_red(PASSED)
    rows["done"][1] = done(PASSED, [[r, 1, SVC, "success"] for r in (oldest, *skipped)], _AT)
    table = _service((oldest, PASSED, JAVA_PASSED), *((r, PASSED, {DETECT: "success", JAVA: "skipped"}) for r in skipped))
    v = _carried_verdict(rows, table)
    assert v.state == "holds" and "no run on the board passed it" in v.reason, v


# ── 5. and 6. a partial job list; what the refusal says ──────────────────────────────────────────

def test_gh_jobs_with_an_empty_page_before_the_total_is_unreadable() -> None:
    def gh(args: list[str], timeout: float) -> str:
        listed = jobs(7, T, CI, {"a": "success"}) if "&page=1" in args[1] else []
        return json.dumps({"total_count": 2, "jobs": listed})

    with pytest.raises(sup.Unreadable, match="1 of 2 jobs"):
        sup.gh_jobs(gh)(7)


def test_a_carried_failure_of_a_job_no_later_green_stands_for_names_the_commit_to_rerun_it_on() -> None:
    rows = _carried_red(PASSED)
    table = _service(_PASS)
    table[501] = jobs(501, X, SVC, {"service it": "failure"})
    v = _carried_verdict(rows, table)
    assert v.state == "holds" and v.reason.endswith(f"rerun it on {X[:7]}"), v
    own = _verdict(_red(), {RED_RUN: jobs(RED_RUN, T, CI, {LINT: "success", "a gate": "failure", SHARD: "success"}),
                            GREEN_RUN: jobs(GREEN_RUN, L1, CI, GREEN)})
    assert own.reason.endswith(f"rerun it on {T[:7]}"), own


@pytest.mark.parametrize("body", [{"n": "1"}, {"n": 1, "carried_n": "2", "carried": []}], ids=["n", "carried-n"])
def test_a_red_tip_row_with_a_count_that_is_not_a_number_holds(body: dict[str, Any]) -> None:
    rows = _red()
    rows["done"][0] = _raw(T, {"runs": [[RED_RUN, 1, CI, "failure"]], **body}, "2026-12-16T10:30:00Z")
    v = _verdict(rows, _table())
    assert v.state == "holds" and "a count this cannot read" in v.reason, v
