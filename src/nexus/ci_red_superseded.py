# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether the open develop red has been superseded: its failed jobs have since passed on the red's line of develop, on a later
push or, for a failure carried into the red, on a commit between that failure and the red's tip.

``scripts/git-push-develop.sh`` runs this, from the checkout's own source, only after ``nx ci check-hold`` refused a push
with ``PUSH_REFUSED_DEVELOP_RED``. The installed ``nx`` keeps the identity checks and the ``--red-fix`` override; this module
reads ``board/ci/<base>--owner``, ``--push`` and ``--done`` (tuple reads, never a write) and GitHub's run and job lists, writes
nothing to the engine, and answers one question. It exists because the engine can leave a red open after a green descendant
has covered it (2026-12-16: the 8.10.1 red stayed open for 3 h after a later push had rerun every failed job green). Design
record: T2 ``nexus/sam-directive-release-time-low-hanging-fruit-2026-12-16``.

Two rules, both at the job level. The first is for a failure carried from a commit *X* older than the red's tip *T* (the
done row of *T* lists another commit's run of a workflow this push did not run). Its failed job *J* is superseded when a run of
the same workflow on a commit that descends from *X* and is the commit being pushed onto (``--onto``; *T* without it) or an
ancestor of it completed *J* with success, and no such run on that commit or a later one has *J* failed, still running or
unread. The runs are those the board's ``--done`` rows list, their own and carried ones; ancestry is ``git merge-base
--is-ancestor`` in the repository the command runs in, because the push records expire before an old failure's runs do. Every
condition on *J* below (skipped is not success, a full-run job) applies here too. The done rows expire after about a day, so
the pass is also checked against GitHub's own list of the workflow's develop push runs: a newer run there, on that commit or
a later one, that failed or has not finished is read for *J* the same way. A listing that does not reach back to the passing
run is unreadable.

The second is the push chain's, for every failed job the first did not cover. Let *T* be the tip of the open red (the sha of its newest owner row) and *F* the failed jobs
of *T*: for each run of *T*'s newest ``--done`` row whose conclusion is not success, neutral or skipped (a run still in flight
counts, a failing carried entry counts), the jobs of that run's latest attempt that have failed. *T*'s descendants are
ordered by the push chain (each ``--push`` row links its ``base`` to its ``sha``, as the engine's ``PushChain`` does). The
red is superseded by a descendant *L* when, for every failed job *J* of workflow *W*, *L*'s own run of *W* (a run listed in
*L*'s done row, never a carried entry) completed *J* with success, *L*'s own done row is a success, and no descendant newer than
*L* has *J* failed, still running or unread. It holds, and says why, when:

* *J* is skipped or absent in *L*'s run. A docs-only push skips shards while its workflow reads success, so a workflow-level
  reading would clear a red nothing reran;
* *J* is failed, still running or unread on a newer descendant (it revokes the green). "Still running" is observable only
  through a row that says so: a clean in-flight run writes no ``--done`` row (only a failing state does), so a newest push with no
  done row says nothing about *J* and does not revoke an earlier green. A run in flight (by any row, or by the run listing) that
  does not list *J* counts as running, whatever its job list shows: the jobs API omits a job until its ``needs`` have finished;
* a done row of the passing commit or a later one cannot be read whole (no commit, an entry this cannot read, fewer runs or
  carried entries listed than counted): what it dropped may be the failure that revokes the green. A plain ``carried: null``
  is a gated run still in flight and is whole;
* *J* is not a full-run job (:data:`FULL_RUN_JOBS`, the jobs whose work runs in full on any push that runs the job). Some always-run
  jobs gate their work steps by step-level ``if`` and end success with the work skipped (the mcpb and constraints resolve gates, the
  write-seam gate, CA-3 live) and the integration-affected job runs the push's own selection, so a later push's green for such a job
  does not say the failing work passed. It clears only when the job reran green on *T* itself. ``pytest-gate`` is an aggregate whose
  own steps run only when the shards do: it counts on *L* only when *L*'s shards completed success too (:data:`GATE_NEEDS`);
* a done row newer than *T*'s is for a sha outside *T* and its descendants: a push with no base link is invisible to the chain
  and could not revoke the green, so the chain is not trusted past a gap;
* *T*'s done row is missing, truncated, carries an unknown carry, or names a failed run with no failed job in its latest attempt;
* any ``gh`` or tuple read fails, runs past the bound, answers in a shape this cannot read, or a job list or run listing ends
  before its own total. Nothing is guessed: it never fails open.

A rerun that went green on *T* itself (a latest attempt newer than the done row's, with no failed job) supersedes the red
with *T* as *L*. A newer descendant whose job is skipped or absent says nothing about *J* and does not revoke an earlier green.

A supersession only lifts the push hold. It writes nothing to the board: the red stays on the board until the engine posts its
clear row, and an ack (which only says the owner has seen it) never clears one. The push script records the lift in the push
record (``skips``: ``red-superseded``), so it can be read after the board's rows expire.

On a supersession the one marker line :data:`MARKER` is printed (``PUSH_RED_SUPERSEDED <T> by <L> jobs=<W: job; ...>``) and the
exit code is 0. Anything else exits 1: with no open red nothing is printed, otherwise one :data:`NOT_MARKER` line gives the reason.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import click

from nexus import ci_reds

#: The line printed on a supersession; ``scripts/git-push-develop.sh`` matches it as an exact line prefix.
MARKER = "PUSH_RED_SUPERSEDED"
#: The line printed when the red stands (or could not be judged), with the reason.
NOT_MARKER = "PUSH_RED_NOT_SUPERSEDED"
#: Rows of a subspace one check reads, newest first: far more than one red writes.
READ_ROWS = 300
#: Seconds the GitHub reads may take in all. The push script bounds the whole step at 20 s.
DEADLINE_S = 14.0
#: More pushes than this since the red and the check reads none of them: a red that old is not one a rerun covered. A carried
#: failure's later runs are read newest first, at most this many.
MAX_DESCENDANTS = 12
MAX_WORKERS = 6
MAX_JOB_PAGES = 10
#: Run and job conclusions that are not a failure.
NOT_A_FAILURE = frozenset({"success", "neutral", "skipped"})
#: The jobs a later push's green may stand for, by workflow name: job-name prefixes whose work runs in full on any push that runs
#: the job. Verified against ``.github/workflows/ci.yml`` by ``tests/test_ci_red_superseded_census.py``, which parses every workflow:
#: ``ruff lint`` has no step-level ``if``; the pytest shards and the lint-marker groups gate only environment steps, never their
#: test step (the shards' carry steps are inert on a develop push: the carry is for a pull request into main). Any other failed job
#: holds (a job that gates its work by changed paths ends success with the work skipped, and a selection is the push's own), unless
#: it reran green on the red's own commit. A new job is not here until the census says it belongs. Service CI's Java job is gated
#: at job level only (a push that does not need it gets a skipped job, never a success), so its success means the suite ran.
FULL_RUN_JOBS: dict[str, tuple[str, ...]] = {"CI": ("ruff lint", "pytest (Python", "pytest (lint markers"),
                                             "Service CI": ("Java tests + jOOQ codegen drift guard",)}
#: An aggregate whose own steps are gated by ``needs.changes.outputs.code == 'true'``, the predicate that also gates the jobs named
#: here: ``(workflow, job)`` counts on *L* only when the named jobs of the same run completed success (so the gate's work ran).
GATE_NEEDS: dict[tuple[str, str], str] = {("CI", "pytest-gate"): "pytest (Python"}

#: Job states on a newer run that revoke an older green.
BLOCKING = ("failed", "running", "unread")
#: The file of each :data:`FULL_RUN_JOBS` workflow, for its run listing (the census checks each file's ``name:``).
WORKFLOW_FILES: dict[str, str] = {"CI": "ci.yml", "Service CI": "service-ci.yml"}
#: The branch whose push runs the listing reads: the red this lifts is develop's.
DEVELOP_BRANCH = "develop"

#: ``is_ancestor(a, b)``: commit *a* is *b* or an ancestor of it; raises :class:`Unreadable` when that cannot be told.
Ancestry = Callable[[str, str], bool]
Gh = Callable[[list[str], float], str]
JobsOf = Callable[[int], Sequence[Mapping[str, Any]]]
#: ``runs_of(workflow, after)``: the workflow's develop push runs with a run id above *after* (a conclusion of None: not
#: finished); raises :class:`Unreadable` when the whole of that range cannot be listed.
RunsOf = Callable[[str, int], Sequence["RunRef"]]


class Holds(Exception):
    """The red stands, for a reason that is the message."""


class Unreadable(Holds):
    """Something this reads could not be read (a failed or late ``gh`` call, an unexpected shape)."""


@dataclass(frozen=True)
class RunRef:
    run_id: int
    attempt: int
    workflow: str
    conclusion: str | None
    sha: str   # the commit the run belongs to (a carried entry's own sha, not the row's)


@dataclass(frozen=True)
class Done:
    sha: str
    outcome: str | None
    runs: tuple[RunRef, ...]
    carried: tuple[RunRef, ...] | None   # None: the row's carry is unknown (explicit null, or an unreadable list)
    carried_n: int
    n: int | None
    gap: str = ""   # why the row does not list all it counts; "" for a whole row, a plain ``carried: null`` included


@dataclass(frozen=True)
class Verdict:
    state: str            # "no-red", "superseded" or "holds"
    tip: str = ""
    by: str = ""
    jobs: tuple[str, ...] = ()
    reason: str = ""

    @property
    def superseded(self) -> bool:
        return self.state == "superseded"

    def line(self) -> str:
        if self.state == "superseded":
            return f"{MARKER} {self.tip} by {self.by} jobs={'; '.join(self.jobs)}"
        if self.state == "holds":
            return f"{NOT_MARKER} {self.tip[:12]} {self.reason}"
        return ""


# ── the rows ─────────────────────────────────────────────────────────────────────────────────────

def _sha_of(row: Any) -> str:
    return str((row.dims or {}).get("sha") or "").lower()


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_done(row: Any) -> Done:
    """The done row as :class:`Done`; raises :class:`Unreadable` for a body that is not a done body."""
    sha = _sha_of(row)
    body = ci_reds.json_body(row)
    runs_raw = body.get("runs")
    if not sha or not isinstance(runs_raw, list):
        raise Unreadable(f"the done row of {sha[:7] or '?'} has no readable runs")
    runs: list[RunRef] = []
    for entry in runs_raw:
        if not (isinstance(entry, list) and len(entry) >= 4 and _int(entry[0]) is not None and _int(entry[1]) is not None
                and isinstance(entry[2], str) and (entry[3] is None or isinstance(entry[3], str))):
            raise Unreadable(f"the done row of {sha[:7]} has a run entry this cannot read: {str(entry)[:80]}")
        runs.append(RunRef(entry[0], entry[1], entry[2], entry[3], sha))
    carried: tuple[RunRef, ...] | None = ()
    if "carried" in body:
        carried_raw = body["carried"]
        carried = None
        if isinstance(carried_raw, list):
            refs: list[RunRef] = []
            for entry in carried_raw:
                if not (isinstance(entry, list) and len(entry) >= 4 and isinstance(entry[0], str) and _int(entry[1]) is not None
                        and (entry[2] is None or isinstance(entry[2], str)) and isinstance(entry[3], str)):
                    break
                refs.append(RunRef(entry[1], 1, entry[0], entry[2], entry[3].lower()))
            else:
                carried = tuple(refs)
    n, carried_n = _int(body.get("n")), _int(body.get("carried_n"))
    gap = ""
    if (body.get("n") is not None and n is None) or (body.get("carried_n") is not None and carried_n is None):
        gap = "has a count this cannot read"
    elif n is not None and n > len(runs):
        gap = f"lists {len(runs)} of {n} runs"
    elif body.get("carried") is not None and carried is None:
        gap = "has a carried list this cannot read"
    elif (carried_n or 0) > len(carried or ()):
        gap = f"lists {len(carried or ())} of {carried_n} carried workflows"
    return Done(sha, (row.dims or {}).get("outcome"), tuple(runs), carried, carried_n or 0, n, gap)


def _gaps(done_rows: Sequence[Any]) -> list[tuple[str, str]]:
    """``(sha, why)`` for each done row that cannot be read whole (``sha`` is "" for a row that names no commit)."""
    gaps: list[tuple[str, str]] = []
    for row in done_rows:
        sha = _sha_of(row)
        if not sha:
            gaps.append(("", "a done row names no commit"))
            continue
        try:
            gap = parse_done(row).gap
        except Unreadable as exc:
            gaps.append((sha, str(exc)))
            continue
        if gap:
            gaps.append((sha, f"the done row of {sha[:7]} {gap}"))
    return gaps


def newest_done(done_rows: Sequence[Any]) -> dict[str, Any]:
    """The newest ``--done`` row of each sha."""
    newest: dict[str, Any] = {}
    for row in sorted(done_rows, key=lambda r: (r.created_at or "", r.id)):
        sha = _sha_of(row)
        if sha:
            newest[sha] = row
    return newest


def descendants(tip: str, push_rows: Sequence[Any]) -> list[str]:
    """The shas pushed after *tip*, in push-chain order: each push row links its ``base`` to its ``sha`` (the earliest row of a
    sha wins), and children are visited in time order, depth first, as the engine's ``PushChain`` orders its nodes."""
    earliest: dict[str, Any] = {}
    for row in sorted(push_rows, key=lambda r: (r.created_at or "", r.id)):
        sha = _sha_of(row)
        if sha and sha not in earliest:
            earliest[sha] = row
    children: dict[str, list[str]] = {}
    for sha, row in earliest.items():
        base = str(ci_reds.json_body(row).get("base") or "").lower()
        if base and base != sha:
            children.setdefault(base, []).append(sha)
    order: list[str] = []
    seen = {tip}
    stack = [tip]
    while stack:
        sha = stack.pop()
        if sha != tip:
            order.append(sha)
        kids = [k for k in children.get(sha, []) if k not in seen]
        seen.update(kids)
        stack.extend(reversed(kids))
    return order


# ── the jobs ─────────────────────────────────────────────────────────────────────────────────────

def _job_state(job: Mapping[str, Any]) -> str:
    if job.get("status") != "completed":
        return "running"
    conclusion = job.get("conclusion")
    if conclusion == "success":
        return "success"
    if conclusion in ("skipped", "neutral"):
        return "skipped"
    return "failed"


class _Reads:
    """The job lists of a set of runs, fetched together under one deadline. A run whose read failed keeps its error."""

    def __init__(self, jobs_of: JobsOf, runs_of: RunsOf | None = None) -> None:
        self._jobs_of = jobs_of
        self.runs_of = runs_of
        self._got: dict[int, list[Mapping[str, Any]] | Unreadable] = {}

    def fetch(self, run_ids: Sequence[int]) -> None:
        todo = sorted({r for r in run_ids if r not in self._got})
        if not todo:
            return

        def one(run_id: int) -> list[Mapping[str, Any]] | Unreadable:
            try:
                return list(self._jobs_of(run_id))
            except Unreadable as exc:
                return exc
            except Exception as exc:  # noqa: BLE001 -- any failure of a read is unreadable, never a pass
                return Unreadable(f"run {run_id}: {type(exc).__name__}: {exc}"[:240])

        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(todo))) as pool:
            for run_id, got in zip(todo, pool.map(one, todo), strict=True):
                self._got[run_id] = got

    def newer_runs(self, workflow: str, after: int) -> list[RunRef]:
        assert self.runs_of is not None   # the carried rule, the only caller, is not run without a listing
        try:
            return list(self.runs_of(workflow, after))
        except Unreadable:
            raise
        except Exception as exc:  # noqa: BLE001 -- any failure of a read is unreadable, never a pass
            raise Unreadable(f"the runs of {workflow}: {type(exc).__name__}: {exc}"[:240]) from exc

    def get(self, run: RunRef) -> list[Mapping[str, Any]]:
        got = self._got[run.run_id]
        if isinstance(got, Unreadable):
            raise got
        for job in got:
            if not isinstance(job, Mapping) or not isinstance(job.get("name"), str):
                raise Unreadable(f"run {run.run_id}: a job entry this cannot read")
            head = job.get("head_sha")
            if not isinstance(head, str) or head.lower() != run.sha:
                raise Unreadable(f"run {run.run_id} is for {str(head)[:7]}, not {run.sha[:7]}")
        return got


def _gh_page(gh: Gh, path: str, key: str, what: str, end: float, deadline_s: float,
             clock: Callable[[], float]) -> tuple[list[dict[str, Any]], int]:
    """One page of a ``gh api`` list: its *key* entries and the ``total_count``, read before *end*."""
    left = end - clock()
    if left <= 0:
        raise Unreadable(f"reading {what} ran past the {deadline_s:g}s bound")
    text = gh(["api", path], left)
    try:
        got = json.loads(text)
    except ValueError as exc:
        raise Unreadable(f"{what} are not JSON") from exc
    listed = got.get(key) if isinstance(got, dict) else None
    total = _int(got.get("total_count")) if isinstance(got, dict) else None
    if not isinstance(listed, list) or total is None or not all(isinstance(entry, dict) for entry in listed):
        raise Unreadable(f"{what} are in a shape this cannot read")
    return listed, total


def gh_jobs(gh: Gh, deadline_s: float = DEADLINE_S, clock: Callable[[], float] = time.monotonic,
            repo: str = "{owner}/{repo}") -> JobsOf:
    """A :data:`JobsOf` over ``gh api``: the jobs of a run's latest attempt, every page, all within *deadline_s*."""
    end = clock() + deadline_s

    def jobs_of(run_id: int) -> list[Mapping[str, Any]]:
        jobs: list[Mapping[str, Any]] = []
        for page in range(1, MAX_JOB_PAGES + 1):
            path = f"repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100&page={page}"
            listed, total = _gh_page(gh, path, "jobs", f"the jobs of run {run_id}", end, deadline_s, clock)
            jobs += listed
            if len(jobs) >= total:
                return jobs
            if not listed:
                raise Unreadable(f"run {run_id} listed {len(jobs)} of {total} jobs")
        raise Unreadable(f"run {run_id} has more than {MAX_JOB_PAGES} pages of jobs")

    return jobs_of


def gh_runs(gh: Gh, deadline_s: float = DEADLINE_S, clock: Callable[[], float] = time.monotonic,
            repo: str = "{owner}/{repo}", branch: str = DEVELOP_BRANCH) -> RunsOf:
    """A :data:`RunsOf` over ``gh api``. The listing is newest first, so it is paged only back to the run asked about (which
    ``--paginate`` cannot do: the workflow's whole history is over a thousand runs); one that never gets there is unreadable.
    A page is fetched once for the life of the returned callable (one evaluation), so several failed jobs of a workflow share it."""
    end = clock() + deadline_s
    pages: dict[str, tuple[list[dict[str, Any]], int]] = {}

    def runs_of(workflow: str, after: int) -> list[RunRef]:
        file = WORKFLOW_FILES.get(workflow)
        if file is None:
            raise Unreadable(f"no workflow file is known for {workflow!r}, so its runs cannot be listed")
        what = f"the {branch} push runs of {workflow}"
        newer: list[RunRef] = []
        seen = 0
        for page in range(1, MAX_JOB_PAGES + 1):
            path = f"repos/{repo}/actions/workflows/{file}/runs?branch={branch}&event=push&per_page=100&page={page}"
            if path not in pages:
                pages[path] = _gh_page(gh, path, "workflow_runs", what, end, deadline_s, clock)
            listed, total = pages[path]
            reached = False
            for entry in listed:
                run_id, attempt = _int(entry.get("id")), _int(entry.get("run_attempt"))
                sha, status, conclusion = entry.get("head_sha"), entry.get("status"), entry.get("conclusion")
                if (run_id is None or attempt is None or not isinstance(sha, str) or not isinstance(status, str)
                        or not (conclusion is None or isinstance(conclusion, str))):
                    raise Unreadable(f"{what} have an entry this cannot read")
                if run_id <= after:
                    reached = True
                else:
                    newer.append(RunRef(run_id, attempt, workflow, conclusion if status == "completed" else None, sha.lower()))
            if reached:
                return newer
            seen += len(listed)
            if not listed or seen >= total:
                raise Unreadable(f"{what} do not reach back to run {after}")
        raise Unreadable(f"{what} run past {MAX_JOB_PAGES} pages before run {after}")

    return runs_of


def default_gh(args: list[str], timeout: float) -> str:
    """``gh`` bounded by *timeout* seconds; every failure is :class:`Unreadable`."""
    from nexus.bounded_subprocess import run_bounded  # noqa: PLC0415 -- deferred: CLI startup cost

    try:
        return run_bounded(["gh", *args], timeout=timeout, check=True, stdin=subprocess.DEVNULL).stdout
    except subprocess.CalledProcessError as exc:
        seen = (str(exc.stderr or exc.stdout or "").strip().splitlines() or [f"exit {exc.returncode}"])[-1]
        raise Unreadable(f"gh {args[0]} failed: {seen[:200]}") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unreadable(f"gh {args[0]} failed: {type(exc).__name__}: {exc}"[:300]) from exc


def git_is_ancestor(ancestor: str, descendant: str) -> bool:
    """An :data:`Ancestry` over ``git merge-base --is-ancestor`` in the repository the command runs in."""
    from nexus.bounded_subprocess import run_bounded  # noqa: PLC0415 -- deferred: CLI startup cost

    what = f"whether {ancestor[:7]} is an ancestor of {descendant[:7]}"
    try:
        got = run_bounded(["git", "merge-base", "--is-ancestor", ancestor, descendant], timeout=5.0, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unreadable(f"git could not say {what}: {type(exc).__name__}: {exc}"[:300]) from exc
    if got.returncode not in (0, 1):
        raise Unreadable(f"git could not say {what}: {str(got.stderr or '').strip()[:160]}")
    return got.returncode == 0


# ── the rule ─────────────────────────────────────────────────────────────────────────────────────

def _failed_jobs_of_tip(tip: str, done: Done, reads: _Reads) -> tuple[dict[tuple[str, str], set[str]], list[str]]:
    """``(F, self_green)``: the failed jobs of the tip's failed runs, ``(workflow, job)`` to the commits it failed on (the tip,
    or a carried entry's own), and the workflows whose failed run reran green on the tip itself. Raises :class:`Holds` for a run that cannot be explained."""
    if done.carried is None:
        raise Holds(f"the done row of {tip[:7]} has an unknown carry, so a failing carried workflow cannot be ruled out")
    if done.gap:
        raise Holds(f"the done row of {tip[:7]} {done.gap}")
    failing = [r for r in (*done.runs, *done.carried) if r.conclusion not in NOT_A_FAILURE]
    if not failing:
        raise Holds(f"the done row of {tip[:7]} names no failed run, so the open red is not explained by it")
    reads.fetch([r.run_id for r in failing])
    failed: dict[tuple[str, str], set[str]] = {}
    self_green: list[str] = []
    for run in failing:
        jobs = reads.get(run)
        if not jobs:
            raise Holds(f"run {run.run_id} ({run.workflow}) of {tip[:7]} has no jobs: nothing says what failed")
        states = [_job_state(j) for j in jobs]
        bad = [str(j["name"]) for j, s in zip(jobs, states, strict=True) if s == "failed"]
        if bad:
            for name in bad:
                failed.setdefault((run.workflow, name), set()).add(run.sha)
        elif run.conclusion is None:
            continue   # in flight with nothing failed yet: it adds no failed job; a later failure holds the next push by itself
        elif "running" in states:
            raise Holds(f"a rerun of run {run.run_id} ({run.workflow}) of {tip[:7]} is still running")
        elif max(_int(j.get("run_attempt")) or 0 for j in jobs) > run.attempt:
            self_green.append(f"{run.workflow} (run {run.run_id} attempt {max(_int(j.get('run_attempt')) or 0 for j in jobs)})")
        else:
            raise Holds(f"run {run.run_id} ({run.workflow}) of {tip[:7]} failed but its latest attempt shows no failed job")
    if not failed and not self_green:
        raise Holds(f"no failed job is known on {tip[:7]} yet: its failing runs have not failed a job")
    for (workflow, name), commits in failed.items():
        allowed = (*FULL_RUN_JOBS.get(workflow, ()), *(j for w, j in GATE_NEEDS if w == workflow))
        if not name.startswith(allowed):
            raise Holds(f"{workflow}: {name} is not a full-run job (it may end success with its work skipped, or run only the "
                        f"push's own selection), so a later push's green does not show it passing here; rerun it on "
                        f"{', '.join(sorted(c[:7] for c in commits))}")
    return failed, self_green


def _own_run(done: Done, workflow: str) -> RunRef | None:
    """The newest run of *workflow* in the row's own ``runs`` (a carried entry is another commit's run, never listed there)."""
    own = [r for r in done.runs if r.workflow == workflow]
    return max(own, key=lambda r: r.run_id) if own else None


def _job_status(sha: str, done: Done | None, workflow: str, job: str, reads: _Reads, unread: list[str]) -> str:
    """One failed job of *workflow* on descendant *sha*: ``success``, ``skipped``, ``failed``, ``running``, ``unbacked``
    (an aggregate green whose companion jobs did not succeed there), ``absent`` (no own run of the workflow, or no such job) or ``unread``."""
    if done is None:
        return "absent"
    run = _own_run(done, workflow)
    if run is None:
        return "absent"
    return _run_status(run, job, reads, unread)


def _run_status(run: RunRef, job: str, reads: _Reads, unread: list[str]) -> str:
    """:func:`_job_status` of one run of the workflow."""
    try:
        jobs = reads.get(run)
    except Unreadable as exc:
        if str(exc) not in unread:
            unread.append(str(exc))
        return "unread"
    states = [_job_state(j) for j in jobs if j["name"] == job]
    if not states:
        # The jobs API omits a job whose needs have not finished (a run waiting on its concurrency group lists none), and between
        # the last of those finishing and the job being listed every listed job reads completed. So a run in flight that does not
        # list the job has not said anything about it yet, and that holds.
        return "running" if run.conclusion is None else "absent"
    for bad in ("running", "failed"):
        if bad in states:
            return bad
    if not all(s == "success" for s in states):
        return "skipped"
    needs = GATE_NEEDS.get((run.workflow, job))
    if needs is not None:
        backing = [_job_state(j) for j in jobs if str(j.get("name", "")).startswith(needs)]
        if not backing or any(s != "success" for s in backing):
            return "unbacked"   # the aggregate's work steps are gated on code having run: its shards did not, so its green is not one
    return "success"


def evaluate(owner_rows: Sequence[Any], push_rows: Sequence[Any], done_rows: Sequence[Any], jobs_of: JobsOf, *,
             onto: str = "", is_ancestor: Ancestry | None = None, runs_of: RunsOf | None = None) -> Verdict:
    """The verdict for the open red of *owner_rows*, from the rows of ``--owner``, ``--push`` and ``--done`` and the job lists
    *jobs_of* gives (a run id to the jobs of its latest attempt; raises :class:`Unreadable`). *onto* is the commit being pushed
    onto; without *is_ancestor* and *runs_of* a carried failure is judged by the push chain alone."""
    reds, _acks = ci_reds.split(list(owner_rows))
    if not reds or reds[-1].cleared is not None:
        return Verdict("no-red")
    tip = _sha_of(reds[-1].rows[-1][1])
    try:
        return _supersession(tip, push_rows, done_rows, _Reads(jobs_of, runs_of), onto.lower() or tip, is_ancestor)
    except Holds as exc:
        return Verdict("holds", tip, reason=str(exc))


def _supersession(tip: str, push_rows: Sequence[Any], done_rows: Sequence[Any], reads: _Reads, onto: str,
                  is_ancestor: Ancestry | None) -> Verdict:
    if not tip:
        raise Holds("the newest owner row names no tip")
    newest = newest_done(done_rows)
    if tip not in newest:
        raise Holds(f"no done row for {tip[:7]}, so its failed jobs are not known")
    failed, self_green = _failed_jobs_of_tip(tip, parse_done(newest[tip]), reads)
    if not failed:
        return Verdict("superseded", tip, tip, tuple(self_green))
    labels = tuple(f"{w}: {j}" for w, j in failed)
    covered: dict[tuple[str, str], RunRef] = {}
    notes: list[str] = []
    if is_ancestor is not None and reads.runs_of is not None:
        runs, gaps = _runs_on_the_board(done_rows), _gaps(done_rows)
        for (workflow, job), commits in failed.items():
            if tip in commits:
                continue   # the tip's own failure: what reruns it was pushed after the tip, which the push chain below reads
            try:
                run, why = _passed_since(workflow, job, commits, onto, runs, gaps, reads, is_ancestor)
            except Unreadable as exc:
                run, why = None, f"{workflow}: {job}: {exc}"   # this rule only adds lifts: the chain below still judges the job
            if run is None:
                notes.append(why)
            else:
                covered[(workflow, job)] = run
    wanted = [wj for wj in failed if wj not in covered]
    if not wanted:
        return Verdict("superseded", tip, max(covered.values(), key=lambda r: r.run_id).sha, labels)
    try:
        by = _green_after_the_tip(tip, wanted, newest, push_rows, done_rows, reads)
    except Holds as exc:
        raise Holds("; ".join((str(exc), *notes))) from exc
    return Verdict("superseded", tip, by, labels)


def _runs_on_the_board(done_rows: Sequence[Any]) -> list[RunRef]:
    """Every run the ``--done`` rows list, a row's own and its carried entries, once each, newest (highest run id) first.
    A row that cannot be read lists nothing (:func:`_gaps` names it). A run any row has in flight is in flight."""
    by_id: dict[int, RunRef] = {}
    for row in done_rows:
        try:
            done = parse_done(row)
        except Unreadable:
            continue
        for run in (*done.runs, *(done.carried or ())):
            if run.run_id not in by_id or run.conclusion is None:
                by_id[run.run_id] = run
    return [by_id[run_id] for run_id in sorted(by_id, reverse=True)]


def _passed_since(workflow: str, job: str, commits: set[str], onto: str, runs: Sequence[RunRef],
                  gaps: Sequence[tuple[str, str]], reads: _Reads, is_ancestor: Ancestry) -> tuple[RunRef | None, str]:
    """The run that shows *job* passing on a commit descending from every one of *commits* (where it failed) and either *onto*
    or an ancestor of it, with no run of it on that commit or a later one failed, running or unread, on the board or in the
    workflow's run listing, and no done row of those commits missing anything. ``(None, why)`` without one."""
    between: list[RunRef] = []
    for run in runs:
        if (run.workflow == workflow and run.sha not in commits and all(is_ancestor(c, run.sha) for c in commits)
                and is_ancestor(run.sha, onto)):
            between.append(run)
            if len(between) == MAX_DESCENDANTS:
                break
    reads.fetch([r.run_id for r in between])
    unread: list[str] = []
    states = [(run, _run_status(run, job, reads, unread)) for run in between]
    revoked = ""
    for run, state in states:
        if state != "success":
            continue
        later = next(((o, s) for o, s in states if o is not run and s in BLOCKING and is_ancestor(run.sha, o.sha)), None)
        if later is not None:
            revoked = f"{workflow}: {job} passed on {run.sha[:7]} but {later[1]} on a newer run ({later[0].sha[:7]})"
            continue
        # What hides or follows the newest unrevoked pass does the same to any older one, so the answer is this one's.
        why_not = (next((why for at, why in gaps if not at or (is_ancestor(run.sha, at) and is_ancestor(at, onto))), "")
                   or _listed_since(job, run, onto, reads, unread, is_ancestor))
        if not why_not:
            return run, ""
        revoked = f"{workflow}: {job} passed on {run.sha[:7]} but {why_not}"
        break
    since = ", ".join(sorted(c[:7] for c in commits))
    why = revoked or f"{workflow}: {job} failed on {since} and no run on the board passed it between there and {onto[:7]}"
    return None, f"{why} (could not read: {unread[0]})" if unread else why


def _listed_since(job: str, passed: RunRef, onto: str, reads: _Reads, unread: list[str], is_ancestor: Ancestry) -> str:
    """What GitHub's run listing has against *passed*: a newer run of the workflow, on that commit or a later one up to *onto*,
    that failed or has not finished and has *job* failed, running or unread. "" when there is none."""
    newer = [r for r in reads.newer_runs(passed.workflow, passed.run_id)
             if r.conclusion not in NOT_A_FAILURE and is_ancestor(passed.sha, r.sha) and is_ancestor(r.sha, onto)]
    if len(newer) > MAX_DESCENDANTS:
        return f"{len(newer)} newer runs on develop failed or are unfinished, more than the {MAX_DESCENDANTS} this reads"
    reads.fetch([r.run_id for r in newer])
    for run in newer:
        state = _run_status(run, job, reads, unread)
        if state in BLOCKING:
            return f"{state} on a newer develop run ({run.sha[:7]}, run {run.run_id})"
    return ""


def _green_after_the_tip(tip: str, wanted: Sequence[tuple[str, str]], newest: Mapping[str, Any], push_rows: Sequence[Any],
                         done_rows: Sequence[Any], reads: _Reads) -> str:
    """The push after *tip*, by the push chain, on which every job of *wanted* passed and no newer push revokes it; raises
    :class:`Holds` without one."""
    later = descendants(tip, push_rows)
    if not later:
        raise Holds(f"no push has been recorded after {tip[:7]}")
    if len(later) > MAX_DESCENDANTS:
        raise Holds(f"{len(later)} pushes landed after {tip[:7]}, more than the {MAX_DESCENDANTS} this reads")
    _no_gap_in_the_chain(tip, newest[tip], later, done_rows)
    workflows = {w for w, _j in wanted}
    dones: dict[str, Done | None] = {}
    unread: list[str] = []
    for sha in later:
        try:
            dones[sha] = parse_done(newest[sha]) if sha in newest else None
        except Unreadable as exc:
            dones[sha] = None
            unread.append(str(exc))
    reads.fetch([r.run_id for d in dones.values() if d is not None for r in (_own_run(d, w) for w in workflows) if r is not None])
    gaps = _gaps(done_rows)
    status = {sha: {wj: _job_status(sha, dones[sha], wj[0], wj[1], reads, unread) for wj in wanted} for sha in later}
    for i, sha in enumerate(later):
        done = dones[sha]
        if done is None or done.outcome != "success" or any(s != "success" for s in status[sha].values()):
            continue
        if any(s in BLOCKING for newer in later[i + 1:] for s in status[newer].values()):
            continue
        since = set(later[i:])
        gap = next((why for at, why in gaps if not at or at in since), "")
        if gap:
            if gap not in unread:
                unread.append(gap)
            continue
        return sha
    raise Holds(_why_not(tip, later, dones, status, unread))


def _no_gap_in_the_chain(tip: str, tip_row: Any, later: Sequence[str], done_rows: Sequence[Any]) -> None:
    """Raises :class:`Holds` when a done row newer than *tip*'s newest is for a sha that is neither *tip* nor one of *later*: a push
    the chain does not reach (no base link, or one after a gap) could not revoke the green, so the lift is not trusted."""
    since = ci_reds.instant(tip_row.created_at)
    if since is None:
        raise Holds(f"the done row of {tip[:7]} has no readable time")
    known = {tip, *later}
    for row in done_rows:
        sha = _sha_of(row)
        at = ci_reds.instant(row.created_at)
        if at is None:
            raise Holds(f"a done row of {sha[:7] or '?'} has no readable time")
        if at > since and sha not in known:
            raise Holds(f"a done row at {row.created_at} is for {sha[:7]}, which the push chain does not connect to {tip[:7]} "
                        "(a push with no recorded base): the chain is not trusted past that gap")


def _why_not(tip: str, later: list[str], dones: Mapping[str, Done | None], status: Mapping[str, Mapping[tuple[str, str], str]],
             unread: list[str]) -> str:
    if unread:
        more = f" (+{len(unread) - 1} more)" if len(unread) > 1 else ""
        return f"could not read: {unread[0]}{more}; the red stands"
    newest_sha = later[-1]
    if dones[newest_sha] is None:
        return f"no push after {tip[:7]} has every failed job green: {newest_sha[:7]}, the newest, has no done row yet"
    worst = next(((wj, s) for wj, s in status[newest_sha].items() if s != "success"), None)
    if worst is not None:
        (workflow, job), state = worst
        return f"no push after {tip[:7]} has every failed job green: on {newest_sha[:7]}, {workflow}: {job} is {state}"
    done = dones[newest_sha]
    return (f"the failed jobs are green on {newest_sha[:7]} but its done row is not a success"
            f" (outcome {done.outcome if done else 'unknown'})")


# ── the command ──────────────────────────────────────────────────────────────────────────────────

def main(argv: Sequence[str] | None = None, *, store: Any = None, gh: Gh | None = None, out: Any = None,
         is_ancestor: Ancestry | None = None) -> int:
    """``python -m nexus.ci_red_superseded --base nexus-develop --onto <sha>``: 0 and the :data:`MARKER` line when the open red is
    superseded; 1 otherwise (a :data:`NOT_MARKER` line gives the reason, and an absent red prints nothing)."""
    parser = argparse.ArgumentParser(prog="python -m nexus.ci_red_superseded", description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--base", required=True, help="The board topic base, <repo>-<branch> (nexus-develop).")
    parser.add_argument("--onto", default="", help="The commit being pushed onto (origin's develop tip); the red's tip without it.")
    parser.add_argument("--budget-s", type=float, default=DEADLINE_S, help="Seconds the GitHub reads may take in all.")
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if store is None:
            from nexus.db.t2.http_tuple_store import HttpTupleStore  # noqa: PLC0415 -- deferred: startup cost

            store = HttpTupleStore()
        rows = {kind: list(store.rd(f"board/ci/{args.base}--{kind}", {"topic": f"{args.base}--{kind}"}, n=READ_ROWS, order="desc"))
                for kind in ("owner", "push", "done")}
    except Exception as exc:  # noqa: BLE001 -- a board that cannot be read never supersedes a red
        click.echo(f"{NOT_MARKER} - could not read board/ci/{args.base}: {type(exc).__name__}: {exc}"[:400], file=out)
        return 1
    verdict = evaluate(rows["owner"], rows["push"], rows["done"], gh_jobs(gh or default_gh, args.budget_s), onto=args.onto,
                       is_ancestor=is_ancestor or git_is_ancestor, runs_of=gh_runs(gh or default_gh, args.budget_s))
    line = verdict.line()
    if line:
        click.echo(line, file=out)
    return 0 if verdict.superseded else 1


if __name__ == "__main__":
    raise SystemExit(main())
