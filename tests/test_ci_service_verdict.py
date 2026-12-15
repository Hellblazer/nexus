# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-zzbtl.4: a cancelled Service CI run is no verdict, the cut's dispatched run is found by sha, and the 4 h livelock
alarm (report mode, owner release) reads the newest completed develop verdict.

Service CI now cancels a superseded develop push run (``.github/workflows/service-ci.yml`` concurrency). A cancelled run
says nothing about the tree it ran on: it is neither red nor green on the CI board (``ci_wait`` reads it as exit 3, the
outcome ``cancelled``), in the check-hold (the engine writes no red for it, so ``ci_push_gate.check`` holds nobody) and in
:mod:`nexus.ci_service_verdict`. The cut's run is a ``workflow_dispatch`` run on the frozen sha; the verdict lookup must
find it, where the push-run listing (``ci_wait.gh_push_runs``, ``event=push``) does not.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from nexus import ci_push_gate, ci_reds, ci_service_verdict as sv, ci_wait

NOW = datetime(2026, 12, 15, 20, 0, tzinfo=timezone.utc)  # a fixed clock: nothing here reads the wall clock
TAG = "t" * 40
OTHER = "o" * 40


def _ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")


def _run(run_id: int, *, conclusion: str | None, event: str = "push", sha: str = OTHER, branch: str = "develop",
         created: float = 1.0, updated: float | None = None, status: str | None = None, name: str = "Service CI") -> dict[str, Any]:
    """One entry of GitHub's ``workflow_runs``; *created* and *updated* are hours before NOW."""
    return {
        "id": run_id, "name": name, "event": event, "head_sha": sha, "head_branch": branch,
        "status": status or ("completed" if conclusion else "in_progress"), "conclusion": conclusion,
        "created_at": _ago(created), "updated_at": _ago(created if updated is None else updated), "run_attempt": 1,
    }


def _runs(*entries: dict[str, Any]) -> list[sv.RunRecord]:
    return sv.parse_runs(list(entries))


# ---- a cancelled run is no verdict -------------------------------------------------------------------------------------

@pytest.mark.parametrize(("conclusion", "expected"), [
    ("success", "green"), ("failure", "red"), ("timed_out", "red"), ("startup_failure", "red"), ("action_required", "red"),
    ("cancelled", None), ("stale", None), ("skipped", None), ("neutral", None), (None, None), ("something_new", None),
])
def test_only_success_and_the_failure_family_are_a_verdict(conclusion: str | None, expected: str | None) -> None:
    assert sv.verdict(conclusion) == expected


def test_a_cancelled_service_ci_run_on_the_board_is_neither_red_nor_green() -> None:
    row = ci_wait.DoneRow("t1", TAG, (ci_wait.Run(21, 1, "Service CI", "cancelled"),), "https://example/run", None, 1)
    line, code = ci_wait.summarize(row)
    assert code == ci_wait.EXIT_CANCELLED
    assert code not in (ci_wait.EXIT_SUCCESS, ci_wait.EXIT_FAILURE)
    assert "cancelled" in line


def test_a_cancelled_run_beside_a_green_run_is_still_no_green() -> None:
    runs = (ci_wait.Run(20, 1, "CI", "success"), ci_wait.Run(21, 1, "Service CI", "cancelled"))
    assert ci_wait.reduce_outcome([r.conclusion for r in runs]) == "cancelled"


class _Store:
    """A board with no owner rows: the engine opened no red, which is what a cancelled run leads to."""

    def rd(self, subspace: str, keys: dict[str, str] | None = None, *, n: int = 1, order: str = "asc") -> list[Any]:
        return []


def test_the_check_hold_holds_nobody_for_a_cancelled_service_ci_run() -> None:
    verdict = ci_push_gate.check(_Store(), "nexus-develop", "i5", ci_reds.AckResolver())
    assert not verdict.refuse and not verdict.unchecked


def test_the_check_hold_still_holds_for_a_red() -> None:
    owner = SimpleNamespace(
        id="o" * 64, created_at="2026-12-15T10:00:00Z", sender_session=None,
        dims={"kind": "owner", "from": "engine", "sha": TAG},
        body='{"owner": "i9", "episode_at": "2026-12-15T10:00:00Z", "suspects": []}',
    )
    held = ci_push_gate.evaluate([owner], [], "i5", ci_reds.AckResolver())
    assert held.refuse


# ---- the cut's verdict finds the dispatched run --------------------------------------------------------------------------

def test_the_dispatched_run_on_the_tag_sha_is_the_cut_verdict() -> None:
    runs = _runs(
        _run(1, conclusion="cancelled", sha=TAG, event="push"),            # develop cancelled the push run of the frozen sha
        _run(2, conclusion="success", sha=TAG, event="workflow_dispatch", branch="cut/engine-v1"),
    )
    got = sv.cut_verdict(runs, TAG)
    assert (got.state, got.run_id, got.event) == ("green", 2, "workflow_dispatch")


def test_a_push_run_alone_is_not_the_cut_verdict_but_is_a_sha_verdict() -> None:
    runs = _runs(_run(1, conclusion="success", sha=TAG, event="push"))
    assert sv.cut_verdict(runs, TAG).state == "none"
    assert sv.verdict_for_sha(runs, TAG).state == "green"


def test_a_cancelled_dispatched_run_is_no_verdict_and_names_why() -> None:
    got = sv.cut_verdict(_runs(_run(3, conclusion="cancelled", sha=TAG, event="workflow_dispatch")), TAG)
    assert got.state == "none" and "cancelled" in got.detail


def test_a_running_dispatched_run_is_no_verdict_yet() -> None:
    got = sv.cut_verdict(_runs(_run(3, conclusion=None, sha=TAG, event="workflow_dispatch")), TAG)
    assert got.state == "none" and "running" in got.detail


def test_a_red_dispatched_run_is_red_and_the_newest_verdict_wins() -> None:
    red_then_green = _runs(
        _run(4, conclusion="failure", sha=TAG, event="workflow_dispatch", created=3.0),
        _run(5, conclusion="success", sha=TAG, event="workflow_dispatch", created=1.0),
    )
    assert sv.cut_verdict(red_then_green, TAG).state == "green"
    green_then_red = _runs(
        _run(4, conclusion="success", sha=TAG, event="workflow_dispatch", created=3.0),
        _run(5, conclusion="failure", sha=TAG, event="workflow_dispatch", created=1.0),
    )
    assert sv.cut_verdict(green_then_red, TAG).state == "red"


def test_another_sha_or_another_workflow_never_answers_for_the_tag_sha() -> None:
    runs = _runs(
        _run(6, conclusion="success", sha=OTHER, event="workflow_dispatch"),
        _run(7, conclusion="success", sha=TAG, event="workflow_dispatch", name="CI"),
    )
    assert sv.cut_verdict(runs, TAG).state == "none"


def test_a_sha_prefix_is_accepted_and_a_short_one_is_not() -> None:
    runs = _runs(_run(8, conclusion="success", sha=TAG, event="workflow_dispatch"))
    assert sv.cut_verdict(runs, TAG[:12]).state == "green"
    assert sv.cut_verdict(runs, TAG[:3]).state == "none"


# ---- the 4 h livelock alarm (report mode, owner release) ---------------------------------------------------------------

def test_the_alarm_is_report_mode_owned_by_release() -> None:
    assert (sv.ALARM_MODE, sv.ALARM_OWNER) == ("report", "release")
    assert sv.LIVELOCK_WINDOW == timedelta(hours=4)
    line = sv.livelock(_runs(), NOW).line
    assert "mode=report" in line and "owner=release" in line


def test_it_fires_past_four_hours_with_runs_wanting_a_verdict_and_none_given() -> None:
    runs = _runs(*(_run(i, conclusion="cancelled", created=5.0 - i * 0.5) for i in range(1, 8)))
    got = sv.livelock(runs, NOW)
    assert got.fired and got.line.startswith(sv.ALARM_MARKER) and "fired=yes" in got.line


def test_it_fires_when_the_last_verdict_is_older_than_four_hours_and_later_runs_got_none() -> None:
    runs = _runs(_run(1, conclusion="success", created=6.0, updated=5.5), _run(2, conclusion="cancelled", created=3.0))
    assert sv.livelock(runs, NOW).fired


def test_it_stays_quiet_under_four_hours() -> None:
    runs = _runs(_run(1, conclusion="success", created=4.5, updated=3.9), _run(2, conclusion="cancelled", created=2.0))
    got = sv.livelock(runs, NOW)
    assert not got.fired and "fired=no" in got.line


def test_a_verdict_just_inside_and_just_outside_the_window() -> None:
    inside = _runs(_run(1, conclusion="failure", created=5.0, updated=3.99), _run(2, conclusion="cancelled", created=1.0))
    outside = _runs(_run(1, conclusion="failure", created=5.0, updated=4.01), _run(2, conclusion="cancelled", created=1.0))
    assert not sv.livelock(inside, NOW).fired
    assert sv.livelock(outside, NOW).fired


def test_a_red_run_is_a_verdict_too() -> None:
    assert not sv.livelock(_runs(_run(1, conclusion="failure", created=5.0, updated=1.0), _run(2, conclusion="cancelled", created=0.5)), NOW).fired


def test_a_cancelled_run_is_not_a_verdict() -> None:
    old_green_then_only_cancelled = _runs(_run(1, conclusion="success", created=9.0, updated=8.5),
                                          _run(2, conclusion="cancelled", created=1.0, updated=0.9))
    assert sv.livelock(old_green_then_only_cancelled, NOW).fired


def test_an_idle_develop_is_not_a_livelock() -> None:
    assert not sv.livelock(_runs(_run(1, conclusion="success", created=30.0, updated=29.5)), NOW).fired
    assert not sv.livelock(_runs(), NOW).fired


def test_only_develop_push_runs_count_toward_the_alarm() -> None:
    dispatched_green = _run(1, conclusion="success", event="workflow_dispatch", branch="cut/x", created=0.5)
    pr_green = _run(2, conclusion="success", event="pull_request", branch="feature/y", created=0.4)
    cancelled = _run(3, conclusion="cancelled", created=6.0)
    # neither the cut's dispatched run nor a PR run is a develop verdict
    assert sv.livelock(_runs(dispatched_green, pr_green, cancelled), NOW).fired
    # and a CI run is no Service CI run
    assert sv.livelock(_runs(_run(4, conclusion="success", created=0.5, name="CI"), cancelled), NOW).fired


def test_an_unreadable_listing_is_unchecked_not_quiet() -> None:
    line = sv.livelock_line("Hellblazer/nexus", NOW, fetch=lambda repo: None)
    assert "unchecked" in line and "mode=report" in line and "owner=release" in line


def test_the_line_stage_zero_prints_comes_from_the_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    runs = _runs(*(_run(i, conclusion="cancelled", created=6.0 - i * 0.5) for i in range(1, 6)))
    line = sv.livelock_line("Hellblazer/nexus", NOW, fetch=lambda repo: runs)
    assert line.startswith(sv.ALARM_MARKER) and "fired=yes" in line


# ---- the reads ---------------------------------------------------------------------------------------------------------

def test_the_cut_lookup_reads_every_event_of_the_sha_so_the_dispatched_run_is_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def fake(path: str, jq: str) -> object:
        asked.append(path)
        return [_run(9, conclusion="success", sha=TAG, event="workflow_dispatch", branch="cut/x")]

    monkeypatch.setattr(ci_wait, "_gh_json", fake)
    got = sv.fetch_cut_verdict("Hellblazer/nexus", TAG)
    assert (got.state, got.run_id) == ("green", 9)
    assert asked == [f"repos/Hellblazer/nexus/actions/workflows/service-ci.yml/runs?per_page=100&head_sha={TAG}"]
    assert "event=" not in asked[0], "an event=push filter would hide the dispatched run"


def test_the_develop_lookup_reads_develop_push_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    monkeypatch.setattr(ci_wait, "_gh_json", lambda path, jq: asked.append(path) or [])
    assert sv.fetch_develop_runs("Hellblazer/nexus") == []
    assert asked == ["repos/Hellblazer/nexus/actions/workflows/service-ci.yml/runs?per_page=100&branch=develop&event=push"]


def test_an_unreadable_cut_lookup_is_no_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_wait, "_gh_json", lambda path, jq: None)
    got = sv.fetch_cut_verdict("Hellblazer/nexus", TAG)
    assert got.state == "none" and "could not be read" in got.detail


# ---- the verdict the cutter reads, whether or not dispatch is available -------------------------------------------------
#
# GitHub fires workflow_dispatch only when the workflow file on the default branch (main) declares it. Until a release
# merges service-ci.yml's dispatch trigger to main, the cut has no dispatched run to read and accepts the push run on
# TAG_SHA, as it did before.

def test_with_dispatch_available_only_the_dispatched_run_answers() -> None:
    runs = _runs(
        _run(1, conclusion="failure", sha=TAG, event="push", created=3.0),          # a push run of the same sha does not answer
        _run(2, conclusion="success", sha=TAG, event="workflow_dispatch", branch="cut/x", created=2.0),
    )
    got = sv.tag_sha_verdict(runs, TAG, dispatch_available=True)
    assert (got.state, got.run_id, got.event) == ("green", 2, "workflow_dispatch")
    only_push = _runs(_run(1, conclusion="success", sha=TAG, event="push"))
    assert sv.tag_sha_verdict(only_push, TAG, dispatch_available=True).state == "none"


def test_without_dispatch_the_push_run_on_the_sha_answers() -> None:
    runs = _runs(
        _run(1, conclusion="success", sha=TAG, event="push", branch="develop", created=2.0),
        _run(2, conclusion="failure", sha=TAG, event="workflow_dispatch", branch="cut/x", created=1.0),   # not the gate here
    )
    got = sv.tag_sha_verdict(runs, TAG, dispatch_available=False)
    assert (got.state, got.run_id, got.event) == ("green", 1, "push")


def test_a_cancelled_run_is_no_verdict_on_either_branch() -> None:
    push = _runs(_run(1, conclusion="cancelled", sha=TAG, event="push"))
    disp = _runs(_run(2, conclusion="cancelled", sha=TAG, event="workflow_dispatch"))
    for runs, available in ((push, False), (disp, True)):
        got = sv.tag_sha_verdict(runs, TAG, dispatch_available=available)
        assert got.state == "none" and "cancelled" in got.detail


def test_a_red_push_run_is_red_without_dispatch() -> None:
    assert sv.tag_sha_verdict(_runs(_run(1, conclusion="failure", sha=TAG, event="push")), TAG, dispatch_available=False).state == "red"


def test_the_push_run_must_be_on_develop() -> None:
    other_branch = _runs(_run(1, conclusion="success", sha=TAG, event="push", branch="feature/x"))
    # a push run of the same sha on another branch (a feature branch) is not the develop push run the cut waited for
    assert sv.tag_sha_verdict(other_branch, TAG, dispatch_available=False).state == "none"


def _contents(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


@pytest.mark.parametrize(("workflow_text", "expected"), [
    ("on:\n  push:\n  workflow_dispatch:\n    inputs: {}\n", True),
    ("on:\n  push:\n  pull_request:\n", False),
    ("# workflow_dispatch is planned\non:\n  push:\n", False),     # a comment is not a trigger
])
def test_dispatch_is_available_when_mains_file_declares_it(monkeypatch: pytest.MonkeyPatch, workflow_text: str, expected: bool) -> None:
    asked: list[str] = []
    monkeypatch.setattr(ci_wait, "_gh_json", lambda path, jq: asked.append(path) or _contents(workflow_text))
    assert sv.main_declares_dispatch("Hellblazer/nexus", ref="main") is expected
    assert asked == ["repos/Hellblazer/nexus/contents/.github/workflows/service-ci.yml?ref=main"]


def test_an_unreadable_main_file_means_no_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_wait, "_gh_json", lambda path, jq: None)
    assert sv.main_declares_dispatch("Hellblazer/nexus") is False


def test_the_reader_picks_the_run_by_what_main_declares(monkeypatch: pytest.MonkeyPatch) -> None:
    runs = [_run(1, conclusion="success", sha=TAG, event="push", branch="develop")]

    def fake(path: str, jq: str) -> object:
        return _contents("on:\n  workflow_dispatch:\n") if "/contents/" in path else runs

    monkeypatch.setattr(ci_wait, "_gh_json", fake)
    assert sv.fetch_tag_sha_verdict("Hellblazer/nexus", TAG).state == "none"                              # main declares it: push run is not the gate
    assert sv.fetch_tag_sha_verdict("Hellblazer/nexus", TAG, dispatch_available=False).state == "green"  # forced: the push run
