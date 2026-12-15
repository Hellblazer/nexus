# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether a release PR's CI is running, for a develop push to be told (release deep cut 2.3, nexus-zzbtl.10).

A develop push starts CI runs that take the runners a release PR's CI needs: on 2026-12-15 half the shards of the final
release-PR run waited about 14 minutes. ``nx ci check-hold --release-pr-ci`` (which ``scripts/git-push-develop.sh`` passes)
reads the open PRs into ``main`` from a ``release/*`` branch and the pull_request runs on each PR's head, and prints one
:data:`REPORT` line per run that is still queued or running. Report mode, owner release: the push goes on. Holding the push is
a later decision of the release owner.

The probe reads GitHub through ``gh`` in the current directory's repository. It raises :class:`ProbeError` for a ``gh`` that
is missing, fails, runs past its bound, or answers with something other than the expected JSON; the caller warns and goes on.
"""
from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

#: The marker of a report line; ``scripts/git-push-develop.sh`` prints it in the push summary.
REPORT = "PUSH_HOLD_REPORT"
#: The head-branch prefix of a release PR.
RELEASE_PREFIX = "release/"
#: The base a release PR merges into.
RELEASE_BASE = "main"
#: Run statuses that hold a runner or wait for one (GitHub Actions ``status``; ``completed`` is the only other).
IN_FLIGHT = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})
#: Seconds the whole probe may take, across its ``gh`` calls. The push script bounds all of ``nx ci check-hold`` at 20 s and
#: the red-hold read runs first, so the report never spends the hold's budget.
DEADLINE_S = 5.0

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


def report_lines(running: Sequence[Running]) -> list[str]:
    """One :data:`REPORT` line per run."""
    return [f"{REPORT} release-pr-ci {r.run_id} PR #{r.pr} ({r.branch}) has CI run {r.workflow} {r.status} ({r.url}); develop "
            "pushes take runners from it. Report mode, owner release: this push goes on; hold your next develop push until "
            f"`gh run watch {r.run_id}` ends." for r in running]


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


def probe(gh: Gh = _gh, deadline_s: float = DEADLINE_S, clock: Callable[[], float] = time.monotonic) -> list[Running]:
    """The in-flight runs of the open release PRs into main, read through *gh* within *deadline_s* in all. Raises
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
    return evaluate(prs, runs_by_sha)
