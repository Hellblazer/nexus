#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
# owner: release
# guards: nexus-zzbtl.17; .github/workflows/ci.yml,.github/workflows/service-ci.yml
# class: A
"""Report CI and Service CI evidence for the two commits named at the release go.

The 8.9.0 go preceded the last engine and client changes by hours. The release owner now names the commits at the go, and
this script reads each one directly, once, without waiting for CI and without resolving a moving ref.

    uv run python scripts/check_release_go.py --tag-sha <engine> --client-sha <client>

Each flag is optional (a client-only cut names only ``--client-sha``) and at least one is required.

``--tag-sha`` is the engine ``TAG_SHA``. It is read as the engine skill's Step 1b reads it: every latest check-run on the
commit, from any app and any suite, is completed with conclusion ``success`` or ``skipped``, and there is at least one. A run
that is not completed counts as in flight and the report says how many. The Java job is read through
:func:`nexus.ci_service_verdict.java_green_for_tree`, so a commit whose push touched no ``service/`` file is covered by a green
Java job on an ancestor with the same ``service/`` tree. ``TAG_SHA`` is clean only when both hold.

``--client-sha`` is the develop sha the release branch is cut from (never a PR head or a prep commit). It is read through the
release-picks gate: it must be an ancestor of ``--develop``, add at least one commit over ``--base``, and its cut-point verdict
(``Checker.judge_cut``) is printed verbatim. Both refs are resolved with git in the current clone.

Report mode (owner release). A finding prints RELEASE_GO_FREEZE_REPORT and the exit status is still zero. Only
RELEASE_GO_FREEZE_OK means every named commit has the required evidence.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_release_picks_green as picks
from nexus import ci_service_verdict as sv
from nexus.bounded_subprocess import run_bounded

READ_TIMEOUT_S = 30
STDERR_CAP = 120
GOOD = frozenset({"success", "skipped"})

JavaForTree = Callable[[str, str], sv.TreeVerdict]


def _first_stderr(exc: subprocess.CalledProcessError) -> str:
    err = exc.stderr
    if isinstance(err, bytes):
        err = err.decode(errors="replace")
    lines = (err or "").strip().splitlines()
    return lines[0][:STDERR_CAP] if lines else ""


def _read(sha: str, repo: str) -> list[dict[str, Any]]:
    endpoint = f"repos/{repo}/commits/{sha}/check-runs?per_page=100&filter=latest"
    result = run_bounded(["gh", "api", endpoint, "--paginate", "--slurp"],
                         timeout=READ_TIMEOUT_S, check=True, stdin=subprocess.DEVNULL)
    pages = json.loads(result.stdout)
    if not isinstance(pages, list) or not pages:
        raise ValueError("no check-run pages")
    runs: list[dict[str, Any]] = []
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("check_runs"), list):
            raise ValueError("invalid check-run page")
        runs.extend(page["check_runs"])
    if any(page.get("total_count") != len(runs) for page in pages):
        raise ValueError("incomplete or changing check-run pages")
    for run in runs:
        if not isinstance(run, dict) or run.get("head_sha") != sha:
            raise ValueError("check-run does not match the named commit")
    return runs


def _step_1b(runs: list[dict[str, Any]]) -> tuple[list[str], str]:
    """Problems and the counts line for engine Step 1b: every latest check-run success or skipped, and at least one."""
    if not runs:
        return ["pending: no check-runs on this commit yet (CI has not started on it, or the sha is not one CI saw)"], "examined=0 skipped=0"
    problems: list[str] = []
    in_flight = skipped = 0
    for run in runs:
        name = run.get("name") if isinstance(run.get("name"), str) else "unnamed check-run"
        if run.get("status") != "completed":
            in_flight += 1
            problems.append(f"{name} {run.get('status') or 'unknown status'}")
        elif run.get("conclusion") not in GOOD:
            problems.append(f"{name} {run.get('conclusion') or 'unknown conclusion'}")
        elif run.get("conclusion") == "skipped":
            skipped += 1
    if in_flight:
        problems.append(f"{in_flight} in flight")
    return problems, f"examined={len(runs)} skipped={skipped}"


def _java(v: sv.TreeVerdict) -> str | None:
    """A refusal text for the Java tree verdict, or None when green."""
    covering = (v.covering_sha or "")[:picks.SHORT]
    if v.status == sv.GREEN:
        return None
    if v.status == sv.PENDING:
        return f"Java still running, wait ({v.detail})"
    if v.status == sv.RED:
        return f"Java red (Service CI run {v.run_id} on {covering} with the same service/ tree)"
    if v.status == sv.NOT_FOUND:
        return f"no Java verdict for this service/ tree: dispatch Service CI ({v.detail})"
    return f"unreadable: {v.detail}; the commit must be in this clone, git fetch first"


def _java_green_text(v: sv.TreeVerdict) -> str:
    return f"Java green (Service CI run {v.run_id} on {(v.covering_sha or '')[:picks.SHORT]})"


def _tag(sha: str, repo: str, java_for_tree: JavaForTree) -> tuple[bool, str]:
    problems: list[str] = []
    counts = ""
    try:
        found, counts = _step_1b(_read(sha, repo))
        problems.extend(found)
    except subprocess.TimeoutExpired:
        problems.append("GitHub read timed out")
    except subprocess.CalledProcessError as exc:
        problems.append(" ".join(f"gh exited {exc.returncode}: {_first_stderr(exc)}".split()))
    except OSError as exc:
        problems.append(f"cannot run gh ({type(exc).__name__})")
    except ValueError as exc:  # JSONDecodeError is a ValueError
        problems.append(f"unverified ({exc})")
    java_text = ""
    try:
        verdict = java_for_tree(repo, sha)
        refusal = _java(verdict)
        if refusal:
            problems.append(refusal)
        else:
            java_text = _java_green_text(verdict)
    except (sv.GhUnreadableError, OSError, subprocess.SubprocessError, ValueError) as exc:
        problems.append(f"unreadable: {exc}; the commit must be in this clone, git fetch first")
    if problems:
        return False, ", ".join(problems) + (f" ({counts})" if counts else "")
    return True, f"check-runs green ({counts}), {java_text}"


def _client(sha: str, repo: str, base: str, develop: str, gh_json: picks.GhJson, cwd: Path | None) -> tuple[bool, str]:
    try:
        resolved = []
        for ref in (base, develop):
            try:
                resolved.append(picks._resolve(ref, cwd))
            except picks.GhUnreadableError as exc:
                raise picks.GhUnreadableError(f"cannot resolve {ref} in this clone (git fetch first): {exc}") from exc
        base_sha, develop_sha = resolved
        if picks._run_git(["cat-file", "-e", f"{sha}^{{commit}}"], cwd, None, None).returncode != 0:
            return False, f"unreadable: {sha[:picks.SHORT]} is not in this clone; git fetch first"
        if not picks._is_ancestor(sha, develop_sha, cwd):
            return False, f"{sha[:picks.SHORT]} is not on develop ({develop})"
        covered = len(picks._git_text(["rev-list", "--no-merges", f"{base_sha}..{sha}"], cwd).split())
        if covered == 0:
            return False, f"{sha[:picks.SHORT]} adds no commit over {base}"
        cut = picks.Checker(gh_json, repo, cwd, develop_sha, sha).judge_cut(base_sha, sha, covered)
        return cut.refusal is None, cut.line()
    except picks.GhUnreadableError as exc:
        return False, f"unreadable: {exc}"


def main(argv: list[str] | None = None, *, gh_json: picks.GhJson | None = None, cwd: Path | None = None,
         java_for_tree: JavaForTree | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tag-sha", help="the engine TAG_SHA (40 hex digits)")
    parser.add_argument("--client-sha", help="the develop sha the release branch is cut from (40 hex digits)")
    parser.add_argument("--base", default="origin/main", help="the release base the cut point is counted from")
    parser.add_argument("--develop", default="origin/develop", help="develop, which the client sha must be on")
    parser.add_argument("--repo", default=sv.DEFAULT_REPO)
    args = parser.parse_args(argv)
    java = java_for_tree or (lambda repo, sha: sv.java_green_for_tree(repo, sha, cwd=cwd))
    reader = gh_json or picks._default_gh_json
    details: list[str] = []
    clean = True
    if args.tag_sha is None and args.client_sha is None:
        clean = False
        details.append("name --tag-sha, --client-sha or both")
    for flag, sha in (("--tag-sha", args.tag_sha), ("--client-sha", args.client_sha)):
        if sha is None:
            continue
        if not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
            clean = False
            details.append(f"{flag} needs a full commit SHA")
            continue
        sha = sha.lower()
        if flag == "--tag-sha":
            ok, summary = _tag(sha, args.repo, java)
        else:
            ok, summary = _client(sha, args.repo, args.base, args.develop, reader, cwd)
        clean = clean and ok
        details.append(f"{flag} {sha} {summary}")
    label = "OK" if clean else "REPORT"
    sys.stdout.write(f"RELEASE_GO_FREEZE_{label} owner=release " + " | ".join(" ".join(d.split()) for d in details) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
