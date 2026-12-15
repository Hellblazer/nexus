#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.17; .github/workflows/ci.yml,.github/workflows/service-ci.yml
# class: A
"""Report CI and Service CI evidence for both commits named at the release go.

The 8.9.0 go preceded the last engine and client changes by hours. The release
owner now names two immutable commits at the go. Check each SHA directly, once,
without waiting for CI, resolving a moving ref or borrowing a parent's verdict.

    uv run python scripts/check_release_go.py --tag-sha <engine> --client-sha <client>

Report mode (owner release). A finding prints RELEASE_GO_FREEZE_REPORT and exits
zero. Only RELEASE_GO_FREEZE_OK means both commits have the required evidence.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nexus.bounded_subprocess import run_bounded

# The check-runs API names jobs, not workflows. Locate the two suites by their
# required jobs, then include siblings (a red lint job can coexist with a green
# pytest-gate). Never mix the detector and Java job from different suites.
WORKFLOWS: dict[str, tuple[str, ...]] = {
    "CI": ("pytest-gate",),
    "Service CI": ("service change detection", "Java tests + jOOQ codegen drift guard"),
}
READ_TIMEOUT_S = 5


def _read(sha: str) -> list[dict]:
    endpoint = f"repos/Hellblazer/nexus/commits/{sha}/check-runs?per_page=100&filter=latest"
    result = run_bounded(["gh", "api", endpoint, "--paginate", "--slurp"],
                         timeout=READ_TIMEOUT_S, check=True, stdin=subprocess.DEVNULL)
    pages = json.loads(result.stdout)
    if not isinstance(pages, list) or not pages:
        raise ValueError("no check-run pages")
    runs = []
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("check_runs"), list):
            raise ValueError("invalid check-run page")
        runs.extend(page["check_runs"])
    if any(page.get("total_count") != len(runs) for page in pages):
        raise ValueError("incomplete or changing check-run pages")
    for run in runs:
        if not isinstance(run, dict) or run.get("head_sha") != sha:
            raise ValueError("check-run does not match the frozen commit")
    return runs


def _evaluate(runs: list[dict]) -> tuple[bool, str]:
    suites: dict[int, list[dict]] = {}
    for run in runs:
        if not isinstance(run.get("app"), dict) or run["app"].get("slug") != "github-actions":
            continue
        suite = run.get("check_suite")
        if not isinstance(suite, dict) or type(suite.get("id")) is not int or not isinstance(run.get("name"), str):
            raise ValueError("invalid Actions check-run")
        suites.setdefault(suite["id"], []).append(run)

    problems: list[str] = []
    examined = skipped = 0
    for workflow, required in WORKFLOWS.items():
        found = False
        for jobs in suites.values():
            names = {job["name"] for job in jobs}
            if names.isdisjoint(required):
                continue
            found = True
            examined += len(jobs)
            for name in required:
                if name not in names:
                    problems.append(f"{workflow} missing {name}")
            for job in jobs:
                name, status, conclusion = job["name"], job.get("status"), job.get("conclusion")
                # Path-filtered siblings legitimately skip. The required jobs
                # themselves must actually have completed successfully.
                if status != "completed":
                    problems.append(f"{workflow} {name} {status or 'unknown status'}")
                elif conclusion == "skipped" and name not in required:
                    skipped += 1
                elif conclusion != "success":
                    problems.append(f"{workflow} {name} {conclusion or 'unknown conclusion'}")
        if not found:
            problems.append(f"{workflow} missing")
    summary = ", ".join(problems) if problems else "green"
    return not problems, f"{summary} (examined={examined} skipped={skipped})"


def _check(sha: str) -> tuple[bool, str]:
    try:
        return _evaluate(_read(sha))
    except subprocess.TimeoutExpired:
        return False, "GitHub read timed out"
    except subprocess.CalledProcessError as exc:
        return False, f"gh exited {exc.returncode}"
    except OSError as exc:
        return False, f"cannot run gh ({type(exc).__name__})"
    except ValueError as exc:
        return False, f"unverified ({exc})"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag-sha", help="frozen engine TAG_SHA (40 hex digits)")
    parser.add_argument("--client-sha", help="frozen client release commit (40 hex digits)")
    args = parser.parse_args(argv)
    results: dict[str, tuple[bool, str]] = {}
    details = []
    clean = True
    for flag, sha in (("--tag-sha", args.tag_sha), ("--client-sha", args.client_sha)):
        if not sha or not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
            clean = False
            details.append(f"{flag} needs a full commit SHA")
            continue
        sha = sha.lower()
        if sha not in results:
            results[sha] = _check(sha)
        ok, summary = results[sha]
        clean = clean and ok
        details.append(f"{flag} {sha} {summary}")
    label = "OK" if clean else "REPORT"
    sys.stdout.write(f"RELEASE_GO_FREEZE_{label} owner=release " + " | ".join(" ".join(d.split()) for d in details) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
