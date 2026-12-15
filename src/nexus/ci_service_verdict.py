# SPDX-License-Identifier: AGPL-3.0-or-later
"""Service CI verdicts: what a run says about a tree, and the develop livelock alarm (nexus-zzbtl.4).

Service CI cancels a superseded develop push run (``.github/workflows/service-ci.yml``, concurrency). A cancelled run says
nothing about the tree it ran on, so it is **no verdict**: neither red nor green. Only ``success`` is green, and only the
failure family (``failure``, ``timed_out``, ``startup_failure``, ``action_required``, the set :mod:`nexus.ci_wait` folds to
failure) is red. ``cancelled``, ``stale``, ``skipped``, ``neutral``, a conclusion this table does not know and a run still
going give :func:`verdict` ``None``. ``ci_wait.reduce_outcome`` already reads a cancelled run as the outcome ``cancelled``
(exit 3), and the check-hold (:mod:`nexus.ci_push_gate`) holds only for a red the engine wrote on the owner board, which a
cancelled run does not open; ``tests/test_ci_service_verdict.py`` pins both.

**The cut's run.** A develop push after the engine freeze would cancel the Service CI run on the frozen ``TAG_SHA``, and that
run is the cut's gate (engine-release Step 2). The cut therefore dispatches Service CI (``workflow_dispatch``) on ``TAG_SHA``:
that run has its own per-sha concurrency group and is never cancelled. :func:`cut_verdict` is the lookup that accepts only
that run's verdict. GitHub fires a dispatch only when the workflow file on the default branch (main) declares it, so until a
release merges that trigger to main the cut has no dispatched run: :func:`tag_sha_verdict` picks the dispatched run or, without
dispatch (:func:`main_declares_dispatch` says which), the develop push run of that sha. The push-run listing ``ci_wait.gh_push_runs`` reads (``event=push``) does not list a dispatched run, so
this module reads the workflow's own run list.

**The livelock alarm** (report mode, owner release). With cancel on develop pushes (repository variable ``NX_SERVICE_CI_DEVELOP_CANCEL`` = ``on``; it ships off), continuous pushes could cancel every run
before it finishes. :func:`livelock` fires when the newest completed develop Service CI verdict is more than 4 hours old
while runs have been wanting one since (a develop that has seen no service/ push in that time is idle, not livelocked), or,
with no verdict in the listing at all, when the oldest run in it is more than 4 hours old. Stage-0 (``scripts/stage0_checks.py``,
bead nexus-zzbtl.1) prints :func:`livelock_line` and never fails on it. Promotion past report mode is the release owner's later
decision.
"""
from __future__ import annotations

import base64
import binascii
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from nexus import ci_wait
from nexus.ci_reds import instant

#: The workflow's display name (a run's ``name``) and its file, as ``gh api`` and ``gh workflow run`` name it.
WORKFLOW_NAME = "Service CI"
WORKFLOW_FILE = "service-ci.yml"
#: The develop livelock alarm: report mode, owner release (AGENTS.md hot rule for a new check; RDR-258 rule (h)).
ALARM_MODE = "report"
ALARM_OWNER = "release"
LIVELOCK_WINDOW = timedelta(hours=4)
#: The marker the line begins with, so stage-0 and its test find it by an exact prefix.
ALARM_MARKER = "SERVICE_CI_LIVELOCK"
#: How many of the newest develop runs one check reads: a day of develop pushes is far below this.
RUNS_READ = 100
#: The ``event`` of the run the cut dispatches, and of an ordinary develop run.
DISPATCH = "workflow_dispatch"
PUSH = "push"
#: A sha shorter than this is not matched as a prefix.
MIN_SHA_PREFIX = 7


@dataclass(frozen=True)
class RunRecord:
    run_id: int
    name: str
    event: str
    head_sha: str
    head_branch: str
    status: str
    conclusion: str | None
    created_at: datetime | None
    updated_at: datetime | None


@dataclass(frozen=True)
class ShaVerdict:
    """``state`` is ``green``, ``red`` or ``none`` (no verdict); ``detail`` says why for ``none``."""

    state: str
    run_id: int | None = None
    event: str | None = None
    detail: str = ""


@dataclass(frozen=True)
class Livelock:
    fired: bool
    line: str
    since: datetime | None = None


def verdict(conclusion: str | None) -> str | None:
    """``green`` for ``success``, ``red`` for the failure family, ``None`` (no verdict) for everything else."""
    if conclusion == "success":
        return "green"
    if conclusion in ci_wait.FAILURE_CONCLUSIONS:
        return "red"
    return None


def parse_runs(payload: Iterable[Any]) -> list[RunRecord]:
    """The records of GitHub's ``workflow_runs`` entries; an entry that is no mapping or has no id is dropped."""
    out: list[RunRecord] = []
    for e in payload:
        if not isinstance(e, dict) or not isinstance(e.get("id"), int):
            continue
        conclusion = e.get("conclusion")
        out.append(RunRecord(
            e["id"], str(e.get("name") or ""), str(e.get("event") or ""), str(e.get("head_sha") or "").lower(),
            str(e.get("head_branch") or ""), str(e.get("status") or ""), conclusion if isinstance(conclusion, str) else None,
            instant(e.get("created_at")), instant(e.get("updated_at")),
        ))
    return out


_FLOOR = datetime.min.replace(tzinfo=timezone.utc)


def _newest(runs: Iterable[RunRecord]) -> list[RunRecord]:
    return sorted(runs, key=lambda r: (r.created_at or _FLOOR, r.run_id), reverse=True)


def verdict_for_sha(runs: Iterable[RunRecord], sha: str, *, events: tuple[str, ...] = (PUSH, DISPATCH)) -> ShaVerdict:
    """The newest verdict among Service CI runs of *events* on *sha* (a full sha, or a prefix of at least 7). No verdict says
    why: a cancelled run, a run still going, or no run at all."""
    want = sha.lower()
    if len(want) < MIN_SHA_PREFIX:
        return ShaVerdict("none", detail=f"{sha!r} is too short to name a commit")
    mine = [r for r in _newest(runs) if r.name == WORKFLOW_NAME and r.event in events and r.head_sha.startswith(want)]
    for r in mine:
        state = verdict(r.conclusion)
        if state is not None:
            return ShaVerdict(state, r.run_id, r.event)
    if any(r.conclusion in ci_wait.CANCELLED_CONCLUSIONS for r in mine):
        return ShaVerdict("none", mine[0].run_id, mine[0].event, "the run was cancelled: it is no verdict")
    if any(r.conclusion is None for r in mine):
        return ShaVerdict("none", mine[0].run_id, mine[0].event, "a run is still running")
    return ShaVerdict("none", detail="no " + "/".join(events) + " run of Service CI on this sha")


def cut_verdict(runs: Iterable[RunRecord], sha: str) -> ShaVerdict:
    """The cut's Service CI verdict on *sha*: the dispatched run's, and no other (engine-release Step 2)."""
    return verdict_for_sha(runs, sha, events=(DISPATCH,))


def tag_sha_verdict(runs: Iterable[RunRecord], sha: str, *, dispatch_available: bool) -> ShaVerdict:
    """The verdict the cut reads for *sha* (engine-release Step 2). With dispatch available, the dispatched run's, and no other.
    Without it (main's ``service-ci.yml`` does not declare ``workflow_dispatch`` yet, so GitHub would not fire one), the
    develop push run of that sha. A cancelled run is no verdict on either branch."""
    if dispatch_available:
        return cut_verdict(runs, sha)
    return verdict_for_sha(
        (r for r in runs if r.head_branch == "develop"), sha, events=(PUSH,))


def livelock(runs: Iterable[RunRecord], now: datetime, window: timedelta = LIVELOCK_WINDOW) -> Livelock:
    """Whether develop's Service CI has gone *window* with no completed verdict while runs wanted one. Only develop push runs
    of Service CI count: the cut's dispatched run and a pull request's run are neither a develop verdict nor a develop push."""
    develop = _newest(r for r in runs if r.name == WORKFLOW_NAME and r.event == PUSH and r.head_branch == "develop")
    verdicts = [r for r in develop if verdict(r.conclusion) is not None and r.updated_at is not None]
    if verdicts:
        last = max(verdicts, key=lambda r: r.updated_at or _FLOOR)
        baseline, last_id = last.updated_at, last.run_id
        waiting = [r for r in develop if r.created_at is not None and baseline is not None and r.created_at > baseline]
    else:
        stamped = [r.created_at for r in develop if r.created_at is not None]
        baseline, last_id, waiting = (min(stamped) if stamped else None), None, develop
    fired = bool(waiting) and baseline is not None and now - baseline > window
    hours = f"{(now - baseline).total_seconds() / 3600:.1f}" if baseline is not None else "n/a"
    line = (f"{ALARM_MARKER} mode={ALARM_MODE} owner={ALARM_OWNER} fired={'yes' if fired else 'no'} "
            f"hours_without_verdict={hours} last_verdict_run={last_id if last_id is not None else 'none'} "
            f"runs_since={len(waiting)} window_hours={window.total_seconds() / 3600:g}")
    return Livelock(fired, line, baseline if fired else None)


def fetch_runs(gh_repo: str, *, branch: str | None = None, head_sha: str | None = None) -> list[RunRecord] | None:
    """Service CI's newest runs from GitHub, optionally for one branch (push runs of it) or one sha (every event); None when
    GitHub cannot be read."""
    query = f"per_page={RUNS_READ}"
    if branch:
        query += f"&branch={branch}&event={PUSH}"
    if head_sha:
        query += f"&head_sha={head_sha}"
    got = ci_wait._gh_json(  # noqa: SLF001 -- the one bounded ``gh api`` reader of this package
        f"repos/{gh_repo}/actions/workflows/{WORKFLOW_FILE}/runs?{query}", ".workflow_runs")
    return parse_runs(got) if isinstance(got, list) else None


def main_declares_dispatch(gh_repo: str, ref: str = "main") -> bool:
    """Whether *ref*'s ``service-ci.yml`` declares ``workflow_dispatch``. GitHub fires a dispatch only when the workflow file
    on the default branch declares it, so until a release merges that trigger to main, the cut has no dispatched run. A file
    that cannot be read is no dispatch (the cut then reads the push run)."""
    got = ci_wait._gh_json(  # noqa: SLF001 -- the one bounded ``gh api`` reader of this package
        f"repos/{gh_repo}/contents/.github/workflows/{WORKFLOW_FILE}?ref={ref}", ".content")
    if not isinstance(got, str):
        return False
    try:
        text = base64.b64decode(got).decode()
    except (binascii.Error, UnicodeDecodeError):
        return False
    return any(line.split("#", 1)[0].strip().startswith("workflow_dispatch:") for line in text.splitlines())


def fetch_develop_runs(gh_repo: str) -> list[RunRecord] | None:
    return fetch_runs(gh_repo, branch="develop")


def fetch_tag_sha_verdict(gh_repo: str, sha: str, dispatch_available: bool | None = None) -> ShaVerdict:
    """:func:`tag_sha_verdict` over the runs GitHub lists for *sha*. *dispatch_available* None reads main's workflow file."""
    available = main_declares_dispatch(gh_repo) if dispatch_available is None else dispatch_available
    runs = fetch_runs(gh_repo, head_sha=sha)
    if runs is None:
        return ShaVerdict("none", detail="GitHub's Service CI run list could not be read")
    return tag_sha_verdict(runs, sha, dispatch_available=available)


def livelock_line(gh_repo: str, now: datetime, fetch: Callable[[str], list[RunRecord] | None] = fetch_develop_runs) -> str:
    """The one report-mode line stage-0 prints: the alarm over develop's newest Service CI runs. An unreadable listing is
    ``unchecked``, never a quiet line."""
    runs = fetch(gh_repo)
    if runs is None:
        return f"{ALARM_MARKER} mode={ALARM_MODE} owner={ALARM_OWNER} unchecked: GitHub's Service CI run list could not be read"
    return livelock(runs, now).line


def fetch_cut_verdict(gh_repo: str, sha: str, fetch: Callable[..., list[RunRecord] | None] = fetch_runs) -> ShaVerdict:
    """:func:`cut_verdict` over the runs GitHub lists for *sha* (a full sha), every event, the dispatched ones included."""
    runs = fetch(gh_repo, head_sha=sha)
    if runs is None:
        return ShaVerdict("none", detail="GitHub's Service CI run list could not be read")
    return cut_verdict(runs, sha)


__all__ = [
    "ALARM_MARKER", "ALARM_MODE", "ALARM_OWNER", "LIVELOCK_WINDOW", "Livelock", "RunRecord", "ShaVerdict", "WORKFLOW_FILE",
    "WORKFLOW_NAME", "cut_verdict", "fetch_cut_verdict", "fetch_develop_runs", "fetch_runs", "fetch_tag_sha_verdict", "livelock",
    "livelock_line", "main_declares_dispatch", "parse_runs", "tag_sha_verdict", "verdict", "verdict_for_sha",
]
