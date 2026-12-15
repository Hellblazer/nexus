# SPDX-License-Identifier: AGPL-3.0-or-later
"""Service CI verdicts and the engine cut's freeze (nexus-zzbtl.4).

**No verdict.** A cancelled Service CI run says nothing about the tree it ran on: neither red nor green. Only ``success`` is
green, and only the failure family (``failure``, ``timed_out``, ``startup_failure``, ``action_required``, the set
:mod:`nexus.ci_wait` folds to failure) is red; ``cancelled``, ``stale``, ``skipped``, ``neutral``, a conclusion this table does
not know and a run still going give :func:`verdict` ``None``. ``ci_wait.reduce_outcome`` already reads a cancelled run as the
outcome ``cancelled`` (exit 3), and the check-hold (:mod:`nexus.ci_push_gate`) holds only for a red the engine wrote on the
owner board, which a cancelled run does not open; ``tests/test_ci_service_verdict.py`` pins both.

**The shared verdict: is there a green Service CI Java run covering this sha's ``service/`` tree?**
:func:`java_green_for_tree` answers it for the engine cut's Step 2, the Codex go-freeze check (nexus-zzbtl.17) and gate
equivalence (nexus-zzbtl.16). It walks back from the sha over the commits whose ``service/`` tree equals the sha's, at most
:data:`SAME_TREE_WALK` of them, the bound ``service-ci.yml``'s own same-tree check uses (``git rev-list -n 50``), and looks at
the completed Service CI runs on those commits: develop push runs and dispatched runs. A run is green only when its
``Java tests + jOOQ codegen drift guard`` job concluded ``success``, read through the jobs API: a run that concluded success
with that job skipped covers nothing. Cancelled and in-progress runs are no verdict. The result is a :class:`TreeVerdict`
whose ``status`` is ``green``, ``red`` (no green run, a Java job failed; the run is named), ``not-found`` (the walk ended with
no run that gave a Java verdict: **not red**) or ``unreadable`` (a GitHub or git read failed). Full 40-hex shas only. A green
run anywhere in the walk beats a red one: the tree was green. The commits must be in the local clone (``git fetch`` first).

**The freeze.** A develop run still queued or running on an older commit would hold the pool while the cut waits.
:func:`cancel_superseded` cancels Service CI's develop push runs that are in progress or pending on a STRICT ancestor of
``TAG_SHA``, nothing else: not ``TAG_SHA``'s own run, not a run on a sibling or a later commit, not a completed, pull request
or dispatched run, and never ``ci.yml`` (it reads only Service CI's own run list). ``dry_run`` lists what it would cancel
(run id, sha, status, age) and cancels nothing. A ``TAG_SHA`` that touches no ``service/`` file has no run of its own
(the push trigger has a paths filter): the cut checks :func:`java_green_for_tree` and, when it is not green, dispatches Service
CI on a branch pinned to ``TAG_SHA`` (``workflow_dispatch``, its own per-sha concurrency group, never cancelled).

**The livelock alarm** (report mode, owner release). :func:`livelock` fires when a develop push run has waited for a verdict
longer than 4 hours: the oldest develop Service CI push run that is still no verdict (cancelled, queued or running) and began
after the last completed verdict is older than the window. A develop that was idle (the last verdict is old only because
nothing was pushed) does not fire. Stage-0 will print :func:`livelock_line` once nexus-zzbtl.1 wires it in
(``scripts/stage0_checks.py`` does not exist yet), and never fail on it. Promotion past report mode is the release owner's
later decision.

Command line (``uv run python -m nexus.ci_service_verdict``): ``green <sha>`` (exit 0 green, 1 red, 2 not found, 3 unreadable,
4 a bad sha), ``cancel <sha> [--dry-run]``, ``livelock``.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from nexus import ci_wait
from nexus.bounded_subprocess import run_bounded
from nexus.ci_reds import instant

DEFAULT_REPO = "Hellblazer/nexus"
#: The workflow's display name (a run's ``name``) and its file, as ``gh api`` names it.
WORKFLOW_NAME = "Service CI"
WORKFLOW_FILE = "service-ci.yml"
#: The job whose conclusion is the engine suite's verdict.
JAVA_JOB = "Java tests + jOOQ codegen drift guard"
#: How many commits back the same-tree walk goes: ``service-ci.yml``'s "Is service/ the pinned engine tag's tree?" step walks
#: ``git rev-list -n 50`` (tests/test_ci_service_verdict.py pins that the workflow still says 50).
SAME_TREE_WALK = 50
#: The develop livelock alarm: report mode, owner release (AGENTS.md hot rule for a new check; RDR-258 rule (h)).
ALARM_MODE = "report"
ALARM_OWNER = "release"
LIVELOCK_WINDOW = timedelta(hours=4)
#: The marker the line begins with, so stage-0 and its test find it by an exact prefix.
ALARM_MARKER = "SERVICE_CI_LIVELOCK"
#: How many of the newest runs one listing reads: a day of develop pushes is far below this.
RUNS_READ = 100
#: The ``event`` of an ordinary develop run, and of the run the cut dispatches.
PUSH = "push"
DISPATCH = "workflow_dispatch"
#: A run in one of these states has not finished.
ACTIVE = frozenset({"in_progress", "queued", "pending", "waiting", "requested"})
#: The statuses of a :class:`TreeVerdict`.
GREEN, RED, NOT_FOUND, UNREADABLE = "green", "red", "not-found", "unreadable"
_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_FLOOR = datetime.min.replace(tzinfo=timezone.utc)
_GH_TIMEOUT_S = 30


class GhUnreadableError(Exception):
    """A GitHub (or git) read failed or printed something this module cannot parse: no answer, never a quiet "no"."""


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
class TreeVerdict:
    """The answer of :func:`java_green_for_tree`. ``status`` is ``green``, ``red``, ``not-found`` or ``unreadable``;
    ``covering_sha`` and ``run_id`` name the run behind a ``green`` or ``red``; ``walked`` is how many commits shared the
    sha's ``service/`` tree (the walk's reach); ``detail`` says why for the other statuses."""

    status: str
    covering_sha: str | None = None
    run_id: int | None = None
    event: str | None = None
    detail: str = ""
    walked: int = 0


@dataclass(frozen=True)
class Superseded:
    """One run :func:`cancel_superseded` found. ``outcome`` is ``would-cancel`` (dry run), ``cancelled`` or ``failed: <why>``."""

    run_id: int
    head_sha: str
    status: str
    age_minutes: int | None
    outcome: str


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


def _newest(runs: Iterable[RunRecord]) -> list[RunRecord]:
    return sorted(runs, key=lambda r: (r.created_at or _FLOOR, r.run_id), reverse=True)


def _full_sha(sha: str) -> str:
    if not _FULL_SHA.fullmatch(sha):
        raise ValueError(f"{sha!r} is not a full 40-hex lower-case commit sha")
    return sha


# ---- gh and git ---------------------------------------------------------------------------------------------------------------

def _gh_json(path: str, jq: str) -> Any:
    """``gh api <path> --jq <jq>`` parsed as JSON. ``gh`` prints an array or object result as JSON and a string result bare
    (unquoted), so *jq* must produce an array or an object, never a bare string. Raises :class:`GhUnreadableError` on a failed
    call or output that is not JSON."""
    try:
        done = run_bounded(["gh", "api", path, "--jq", jq], timeout=_GH_TIMEOUT_S, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GhUnreadableError(f"gh api {path}: {exc}") from exc
    if done.returncode != 0:
        raise GhUnreadableError(f"gh api {path}: exit {done.returncode}: {(done.stderr or '').strip()[:200]}")
    try:
        return json.loads(done.stdout)
    except ValueError as exc:
        raise GhUnreadableError(f"gh api {path}: output is not JSON") from exc


def _git(args: Sequence[str], cwd: Any = None) -> subprocess.CompletedProcess[str] | None:
    try:
        return run_bounded(["git", *args], timeout=_GH_TIMEOUT_S, cwd=cwd, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None


def fetch_runs(gh_repo: str, *, branch: str | None = None, head_sha: str | None = None) -> list[RunRecord] | None:
    """Service CI's newest runs from GitHub, optionally develop-style for one branch (its push runs) or for one sha (every
    event, dispatched runs included); None when GitHub cannot be read."""
    query = f"per_page={RUNS_READ}"
    if branch:
        query += f"&branch={branch}&event={PUSH}"
    if head_sha:
        query += f"&head_sha={head_sha}"
    try:
        got = _gh_json(f"repos/{gh_repo}/actions/workflows/{WORKFLOW_FILE}/runs?{query}", ".workflow_runs")
    except GhUnreadableError:
        return None
    return parse_runs(got) if isinstance(got, list) else None


def fetch_develop_runs(gh_repo: str) -> list[RunRecord] | None:
    return fetch_runs(gh_repo, branch="develop")


def java_job_conclusion(gh_repo: str, run_id: int) -> str | None:
    """The conclusion of the Java job of *run_id*'s latest attempt, from the jobs API; None when the run has no such job (it
    was skipped before the job existed) or the job has no conclusion yet. Raises :class:`GhUnreadableError`."""
    got = _gh_json(
        f"repos/{gh_repo}/actions/runs/{run_id}/jobs?per_page=100&filter=latest",
        f'[.jobs[] | select(.name == "{JAVA_JOB}") | .conclusion]',
    )
    if not isinstance(got, list):
        raise GhUnreadableError(f"jobs of run {run_id}: unexpected shape")
    return got[0] if got and isinstance(got[0], str) else None


def service_tree(commit: str, cwd: Any = None) -> str | None:
    """The tree id of *commit*'s ``service/``, or None when the commit or the directory is not in the local clone."""
    done = _git(["rev-parse", "--verify", "-q", f"{commit}:service"], cwd)
    return done.stdout.strip() if done is not None and done.returncode == 0 and done.stdout.strip() else None


def rev_list(head: str, n: int, cwd: Any = None) -> list[str]:
    """Up to *n* commits from *head* back, newest first (``git rev-list -n``, as the workflow's same-tree walk does)."""
    done = _git(["rev-list", "-n", str(n), head], cwd)
    return done.stdout.split() if done is not None and done.returncode == 0 else []


def is_ancestor(candidate: str, tag_sha: str, cwd: Any = None) -> bool:
    """Whether *candidate* is an ancestor of *tag_sha* (``git merge-base --is-ancestor``); a commit the clone lacks is not."""
    done = _git(["merge-base", "--is-ancestor", candidate, tag_sha], cwd)
    return done is not None and done.returncode == 0


# ---- the shared verdict --------------------------------------------------------------------------------------------------------

# java_green_for_tree's keyword arguments shadow the module-level readers of the same names; these keep the readers reachable
_service_tree, _rev_list = service_tree, rev_list


def covering_commits(
    sha: str, rev_list_fn: Callable[[str, int], list[str]], service_tree_fn: Callable[[str], str | None], bound: int = SAME_TREE_WALK,
) -> list[str]:
    """*sha* and the commits before it, newest first, whose ``service/`` tree equals *sha*'s, at most *bound* of them and
    stopping at the first that differs (the workflow's own walk). Empty when *sha* or its tree is not in the clone."""
    tree = service_tree_fn(sha)
    commits = rev_list_fn(sha, bound)
    if tree is None or not commits or commits[0] != sha:
        return []
    out: list[str] = []
    for c in commits:
        if service_tree_fn(c) != tree:
            break
        out.append(c)
    return out


def tree_verdict(
    covering: Sequence[str], runs_for: Callable[[str], list[RunRecord] | None], java: Callable[[int], str | None],
    bound: int = SAME_TREE_WALK,
) -> TreeVerdict:
    """The pure core of :func:`java_green_for_tree`: *covering* (see :func:`covering_commits`), the Service CI runs of a commit
    (None when unreadable) and the Java-job conclusion of a run (raising :class:`GhUnreadableError` when unreadable)."""
    red: TreeVerdict | None = None
    cancelled = running = no_java = 0
    for c in covering:
        runs = runs_for(c)
        if runs is None:
            return TreeVerdict(UNREADABLE, detail=f"the Service CI runs of {c[:12]} could not be read", walked=len(covering))
        mine = [r for r in _newest(runs) if r.name == WORKFLOW_NAME and r.head_sha == c
                and ((r.event == PUSH and r.head_branch == "develop") or r.event == DISPATCH)]
        for r in mine:
            if r.status != "completed" or r.conclusion is None:
                running += 1
            elif r.conclusion in ci_wait.CANCELLED_CONCLUSIONS:
                cancelled += 1
            else:
                try:
                    state = verdict(java(r.run_id))
                except GhUnreadableError as exc:
                    return TreeVerdict(UNREADABLE, c, r.run_id, r.event, str(exc), len(covering))
                if state == "green":
                    return TreeVerdict(GREEN, c, r.run_id, r.event, walked=len(covering))
                if state == "red" and red is None:
                    red = TreeVerdict(RED, c, r.run_id, r.event, "the Java job failed", len(covering))
                elif state is None:
                    no_java += 1
    if red is not None:
        return red
    notes = [f"{n} {what}" for n, what in ((cancelled, "cancelled run(s)"), (running, "run(s) still running"),
                                           (no_java, "run(s) whose Java job did not run (skipped or absent)")) if n]
    return TreeVerdict(
        NOT_FOUND, detail=f"no completed Service CI run with a Java job verdict within {len(covering)} commit(s) sharing the "
        f"service/ tree (walk bound {bound})" + (": " + ", ".join(notes) if notes else ""), walked=len(covering))


def java_green_for_tree(
    gh_repo: str, sha: str, *, cwd: Any = None, bound: int = SAME_TREE_WALK,
    rev_list: Callable[[str, int], list[str]] | None = None, service_tree: Callable[[str], str | None] | None = None,
    runs_for: Callable[[str], list[RunRecord] | None] | None = None, java: Callable[[int], str | None] | None = None,
) -> TreeVerdict:
    """Is there a green Service CI Java run covering *sha*'s ``service/`` tree? See the module docstring for the rule and the
    statuses. *sha* must be a full 40-hex sha (``ValueError`` otherwise); *cwd* is the clone the walk reads (default: the
    current directory). The keyword callables replace the git and GitHub reads, for tests and for callers that already hold
    the runs."""
    sha = _full_sha(sha)
    tree_fn = service_tree or (lambda c: _service_tree(c, cwd))
    list_fn = rev_list or (lambda h, n: _rev_list(h, n, cwd))
    covering = covering_commits(sha, list_fn, tree_fn, bound)
    if not covering:
        return TreeVerdict(UNREADABLE, detail=f"{sha[:12]} or its service/ tree is not in this clone (fetch first)")
    return tree_verdict(
        covering, runs_for or (lambda c: fetch_runs(gh_repo, head_sha=c)), java or (lambda run_id: java_job_conclusion(gh_repo, run_id)),
        bound)


# ---- the freeze: cancel older develop runs ------------------------------------------------------------------------------------

def superseded_runs(runs: Iterable[RunRecord], tag_sha: str, is_ancestor_fn: Callable[[str, str], bool]) -> list[RunRecord]:
    """The runs the freeze may cancel, oldest first: Service CI develop push runs not yet completed whose head is a STRICT
    ancestor of *tag_sha* (``is_ancestor_fn(candidate, tag_sha)``). Never *tag_sha*'s own run, a non-ancestor's, a completed,
    pull request or dispatched run, or another workflow's."""
    tag_sha = _full_sha(tag_sha)
    out = [
        r for r in runs
        if r.name == WORKFLOW_NAME and r.event == PUSH and r.head_branch == "develop" and r.status in ACTIVE
        and _FULL_SHA.fullmatch(r.head_sha) and r.head_sha != tag_sha and is_ancestor_fn(r.head_sha, tag_sha)
    ]
    return sorted(out, key=lambda r: (r.created_at or _FLOOR, r.run_id))


def _cancel_run(gh_repo: str, run_id: int) -> str:
    try:
        done = run_bounded(["gh", "api", "-X", "POST", f"repos/{gh_repo}/actions/runs/{run_id}/cancel"],
                           timeout=_GH_TIMEOUT_S, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"failed: {exc}"
    return "cancelled" if done.returncode == 0 else f"failed: {(done.stderr or '').strip()[:120] or 'exit ' + str(done.returncode)}"


def cancel_superseded(
    gh_repo: str, tag_sha: str, *, dry_run: bool, now: datetime | None = None, cwd: Any = None,
    runs: list[RunRecord] | None = None, is_ancestor_fn: Callable[[str, str], bool] | None = None,
    cancel: Callable[[str, int], str] | None = None,
) -> list[Superseded] | None:
    """Cancel (or, with *dry_run*, list) Service CI's develop runs in progress or pending on a strict ancestor of *tag_sha*.
    None when GitHub's run list cannot be read (nothing is cancelled). A cancel GitHub refuses (the run finished while we
    looked) is reported as ``failed: ...`` and the rest go on. *runs*, *is_ancestor_fn* and *cancel* replace the reads and the
    write, for tests."""
    tag_sha = _full_sha(tag_sha)
    listing = runs if runs is not None else fetch_develop_runs(gh_repo)
    if listing is None:
        return None
    now = now or datetime.now(timezone.utc)
    ancestor = is_ancestor_fn or (lambda c, t: is_ancestor(c, t, cwd))
    out: list[Superseded] = []
    for r in superseded_runs(listing, tag_sha, ancestor):
        age = int((now - r.created_at).total_seconds() // 60) if r.created_at is not None else None
        outcome = "would-cancel" if dry_run else (cancel or _cancel_run)(gh_repo, r.run_id)
        out.append(Superseded(r.run_id, r.head_sha, r.status, age, outcome))
    return out


# ---- the livelock alarm --------------------------------------------------------------------------------------------------------

def livelock(runs: Iterable[RunRecord], now: datetime, window: timedelta = LIVELOCK_WINDOW) -> Livelock:
    """Whether a develop Service CI push run has waited longer than *window* for a verdict: the oldest run that is no verdict
    (cancelled, queued, running) and began after the last completed verdict is older than *window*. Only develop push runs of
    Service CI count: the cut's dispatched run and a pull request's run are neither a develop verdict nor a develop push."""
    develop = _newest(r for r in runs if r.name == WORKFLOW_NAME and r.event == PUSH and r.head_branch == "develop")
    verdicts = [r for r in develop if verdict(r.conclusion) is not None and r.updated_at is not None]
    last = max(verdicts, key=lambda r: r.updated_at or _FLOOR) if verdicts else None
    floor = last.updated_at if last is not None else None
    waiting = [r for r in develop if verdict(r.conclusion) is None and r.created_at is not None
               and (floor is None or r.created_at > floor)]
    oldest = min((r.created_at for r in waiting if r.created_at is not None), default=None)
    fired = oldest is not None and now - oldest > window
    hours = f"{(now - oldest).total_seconds() / 3600:.1f}" if oldest is not None else "0.0"
    line = (f"{ALARM_MARKER} mode={ALARM_MODE} owner={ALARM_OWNER} fired={'yes' if fired else 'no'} "
            f"oldest_waiting_hours={hours} last_verdict_run={last.run_id if last is not None else 'none'} "
            f"runs_waiting={len(waiting)} window_hours={window.total_seconds() / 3600:g}")
    return Livelock(fired, line, oldest if fired else None)


def livelock_line(gh_repo: str, now: datetime, fetch: Callable[[str], list[RunRecord] | None] = fetch_develop_runs) -> str:
    """The one report-mode line stage-0 will print: the alarm over develop's newest Service CI runs. An unreadable listing is
    ``unchecked``, never a quiet line."""
    runs = fetch(gh_repo)
    if runs is None:
        return f"{ALARM_MARKER} mode={ALARM_MODE} owner={ALARM_OWNER} unchecked: GitHub's Service CI run list could not be read"
    return livelock(runs, now).line


# ---- command line ----------------------------------------------------------------------------------------------------------------

_EXIT = {GREEN: 0, RED: 1, NOT_FOUND: 2, UNREADABLE: 3}


def main(argv: Sequence[str] | None = None, now: datetime | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m nexus.ci_service_verdict", description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--repo", default=DEFAULT_REPO)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("green", help="is a green Service CI Java run covering SHA's service/ tree?").add_argument("sha")
    cancel = sub.add_parser("cancel", help="cancel develop Service CI runs on strict ancestors of SHA")
    cancel.add_argument("sha")
    cancel.add_argument("--dry-run", action="store_true")
    sub.add_parser("livelock", help="print the 4 h develop livelock line (report mode)")
    args = ap.parse_args(list(argv) if argv is not None else None)
    out = sys.stdout.write
    if args.cmd == "livelock":
        out(livelock_line(args.repo, now or datetime.now(timezone.utc)) + "\n")
        return 0
    try:
        if args.cmd == "green":
            got = java_green_for_tree(args.repo, args.sha)
            out(f"JAVA_GREEN status={got.status} covering={got.covering_sha or 'none'} run={got.run_id or 'none'} "
                f"event={got.event or 'none'} walked={got.walked}" + (f" detail: {got.detail}" if got.detail else "") + "\n")
            return _EXIT[got.status]
        moved = cancel_superseded(args.repo, args.sha, dry_run=args.dry_run, now=now)
    except ValueError as exc:
        sys.stderr.write(f"{exc}\n")
        return 4
    if moved is None:
        out("SERVICE_CI_CANCEL unreadable: GitHub's Service CI run list could not be read\n")
        return 3
    for s in moved:
        out(f"{s.outcome} run={s.run_id} sha={s.head_sha[:12]} status={s.status} age_min={s.age_minutes}\n")
    out(f"SERVICE_CI_CANCEL dry_run={'yes' if args.dry_run else 'no'} n={len(moved)}\n")
    return 1 if any(s.outcome.startswith("failed") for s in moved) else 0


__all__ = [
    "ALARM_MARKER", "ALARM_MODE", "ALARM_OWNER", "GhUnreadableError", "JAVA_JOB", "LIVELOCK_WINDOW", "Livelock", "RunRecord",
    "SAME_TREE_WALK", "Superseded", "TreeVerdict", "WORKFLOW_FILE", "WORKFLOW_NAME", "cancel_superseded", "covering_commits",
    "fetch_develop_runs", "fetch_runs", "is_ancestor", "java_green_for_tree", "java_job_conclusion", "livelock", "livelock_line",
    "main", "parse_runs", "rev_list", "service_tree", "superseded_runs", "tree_verdict", "verdict",
]

if __name__ == "__main__":
    raise SystemExit(main())
