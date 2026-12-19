# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether a release PR's CI is running, for a develop push to be told (release deep cut 2.3, nexus-zzbtl.10).

A develop push starts CI runs that take the runners a release PR's CI needs: on 2026-12-15 half the shards of the final
release-PR run waited about 14 minutes. ``nx ci check-hold --release-pr-ci`` (which ``scripts/git-push-develop.sh`` passes)
reads the open PRs into ``main`` from a ``release/*`` branch and the pull_request runs on each PR's head, and prints one
:data:`REPORT` line per run that is still queued or running, then a count line (PRs, runs examined, in flight) so a quiet pass
shows what it read. Report mode, owner release: the push goes on. Holding the push is
a later decision of the release owner.

The probe reads GitHub through ``gh`` in the current directory's repository (``GH_REPO`` points it elsewhere, as for any ``gh``
call). It raises :class:`ProbeError` for a ``gh`` that
is missing, fails, runs past its bound, or answers with something other than the expected JSON; the caller warns and goes on.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

#: The marker of a report line; ``scripts/git-push-develop.sh`` prints it in the push summary.
REPORT = "PUSH_HOLD_REPORT"
#: The word after :data:`REPORT` on the count line (``release-pr-ci`` is followed by a run id on a run's line).
COUNT_TOPIC = "release-pr-ci-count"
#: The head-branch prefix of a release PR.
RELEASE_PREFIX = "release/"
#: The base a release PR merges into.
RELEASE_BASE = "main"
#: Run statuses that hold a runner or wait for one (GitHub Actions ``status``; ``completed`` is the only other).
IN_FLIGHT = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})
#: Seconds the whole probe may take, across its ``gh`` calls, when the push script gave no budget.
DEADLINE_S = 5.0
#: The environment variable ``scripts/git-push-develop.sh`` sets to its bound on all of ``nx ci check-hold`` (``NX_PUSH_GATE_TIMEOUT_S``,
#: 20 s by default). The command measures the probe against what is left of it, from its own start.
BUDGET_ENV = "NX_PUSH_GATE_BUDGET_S"
#: Seconds kept back from that budget for Python's start-up before the command's clock begins and for printing what follows.
MARGIN_S = 3.0

Gh = Callable[[list[str], float], str]


class ProbeError(Exception):
    """The release-PR CI could not be read."""


@dataclass(frozen=True)
class Running:
    """One release-PR CI run that is queued or running."""

    pr: int
    branch: str
    run_id: int
    workflow: str
    status: str
    url: str


@dataclass(frozen=True)
class Probed:
    """What one probe read: the in-flight runs, and the counts that say the probe looked (a quiet pass is not an empty read)."""

    running: list[Running]
    release_prs: int
    runs_examined: int

    def count_line(self) -> str:
        return f"release-PR CI: {self.release_prs} release PRs, {self.runs_examined} runs examined, {len(self.running)} in flight"


def probe_deadline(budget_s: float | None, elapsed_s: float) -> float:
    """Seconds the probe may take: :data:`DEADLINE_S`, or less when the push script's *budget_s* for the whole command (None:
    none given) has *elapsed_s* gone and :data:`MARGIN_S` to keep. Zero or less means no time is left, so do not probe."""
    if budget_s is None:
        return DEADLINE_S
    return min(DEADLINE_S, budget_s - elapsed_s - MARGIN_S)


def _is_release_pr(pr: Mapping[str, Any]) -> bool:
    return str(pr.get("headRefName") or "").startswith(RELEASE_PREFIX) and str(pr.get("baseRefName") or RELEASE_BASE) == RELEASE_BASE


def evaluate(prs: Sequence[Mapping[str, Any]], runs_by_sha: Mapping[str, Sequence[Mapping[str, Any]]]) -> list[Running]:
    """The in-flight runs of the release PRs in *prs*, in PR order then run order. *runs_by_sha* maps a PR head sha to the
    pull_request runs on it."""
    found: list[Running] = []
    for pr in prs:
        if not _is_release_pr(pr):
            continue
        for run in runs_by_sha.get(str(pr.get("headRefOid") or ""), ()):
            status = str(run.get("status") or "")
            if status not in IN_FLIGHT:
                continue
            try:   # a malformed row is skipped, so it never costs the other rows their report
                found.append(Running(int(pr["number"]), str(pr["headRefName"]), int(run["id"]), str(run.get("name") or "?"),
                                     status, str(run.get("html_url") or "")))
            except (KeyError, TypeError, ValueError):
                continue
    return found


_CONTROL_RUNS = re.compile(r"[\s\x00-\x1f\x7f-\x9f\u2028\u2029]+")


def _one_line(text: str) -> str:
    """*text* on one line: a workflow name or URL is data from GitHub, and a newline in it must not start a line of its own
    (the push script reads the command's output line by line and acts on a ``PUSH_RED_FIX_APPLIED`` prefix)."""
    return _CONTROL_RUNS.sub(" ", text).encode("utf-8", "replace").decode("utf-8").strip()   # a lone surrogate would make click.echo raise


def report_lines(running: Sequence[Running]) -> list[str]:
    """One :data:`REPORT` line per run."""
    return [f"{REPORT} release-pr-ci {r.run_id} PR #{r.pr} ({_one_line(r.branch)}) has CI run {_one_line(r.workflow)} "
            f"{_one_line(r.status)} ({_one_line(r.url)}); develop pushes take runners from it. Report mode, owner release: this "
            f"push goes on; hold your next develop push until `gh run watch {r.run_id}` ends." for r in running]


def _gh(args: list[str], timeout: float) -> str:
    from nexus.bounded_subprocess import run_bounded  # noqa: PLC0415 -- deferred: CLI startup cost

    try:
        return run_bounded(["gh", *args], timeout=timeout, check=True, stdin=subprocess.DEVNULL).stdout
    except subprocess.CalledProcessError as exc:
        seen = (str(exc.stderr or exc.stdout or "").strip().splitlines() or [f"exit {exc.returncode}"])[-1]
        raise ProbeError(f"gh {args[0]} {args[1] if len(args) > 1 else ''} failed: {seen[:200]}") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProbeError(f"gh {args[0]} failed: {type(exc).__name__}: {exc}"[:300]) from exc


def _json_list(text: str, what: str) -> list[Mapping[str, Any]]:
    try:
        got = json.loads(text)
    except ValueError as exc:
        raise ProbeError(f"{what}: not JSON") from exc
    if not isinstance(got, list) or not all(isinstance(x, dict) for x in got):
        raise ProbeError(f"{what}: not a JSON list of objects")
    return got


def probe(gh: Gh = _gh, deadline_s: float = DEADLINE_S, clock: Callable[[], float] = time.monotonic) -> Probed:
    """The open release PRs into main and their in-flight runs, read through *gh* within *deadline_s* in all. Raises
    :class:`ProbeError`."""
    end = clock() + deadline_s

    def call(args: list[str]) -> str:
        left = end - clock()
        if left <= 0:
            raise ProbeError(f"the probe ran past its {deadline_s:g}s deadline")
        return gh(args, left)

    prs = _json_list(call(["pr", "list", "--base", RELEASE_BASE, "--state", "open", "--limit", "50",
                           "--json", "number,headRefName,headRefOid,baseRefName"]), "gh pr list")
    runs_by_sha: dict[str, list[Mapping[str, Any]]] = {}
    for pr in prs:
        sha = str(pr.get("headRefOid") or "")
        if not _is_release_pr(pr) or not sha or sha in runs_by_sha:
            continue
        runs_by_sha[sha] = _json_list(call(["api", f"repos/{{owner}}/{{repo}}/actions/runs?head_sha={sha}&event=pull_request&per_page=50",
                                          "--jq", "[.workflow_runs[] | {id, name, status, html_url}]"]), "gh api actions/runs")
    return Probed(evaluate(prs, runs_by_sha), sum(1 for pr in prs if _is_release_pr(pr)),
                  sum(len(runs) for runs in runs_by_sha.values()))
