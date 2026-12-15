# SPDX-License-Identifier: AGPL-3.0-or-later
"""Release-PR carry: a tests-only or changelog-only push to a release PR reruns what failed, not all 40 checks.

nexus-zzbtl.9 (Sam, 2026-12-15, T2 nexus/release-process-deep-cut-analysis-2026-12-15 section 3 and 6; owner: release).
On 2026-12-15 a CHANGELOG-only commit pushed to the 8.9.0 release PR cancelled a run at 13 min and restarted every check,
because the ``changes`` job diffs against ``main`` and the diff still held code. This reads the previous head's check runs
and decides, per job, whether that job's green result still stands.

A unit is carried (skipped, its verdict taken from an earlier run) only when ALL of these hold:

* the event is a ``pull_request`` ``synchronize`` into ``main`` and the kill switch is not ``off``;
* every path changed between ``before`` and ``head`` is in the allowlist (:func:`is_carry_path`): a test file
  ``tests/**/test_*.py`` (never ``conftest.py`` or a helper such as ``tests/_x.py``), a changelog fragment, or a changelog;
* the previous head's check runs were read in full (paginated) and none is still queued or running;
* the unit's own check run concluded ``success`` on the nearest ancestor that really ran it, and nothing outside the
  allowlist changed between that ancestor and ``head``.

A carry run does not start the carried legs, so they leave no check run of their own. The next push therefore walks back
along the first-parent chain (at most :data:`MAX_WALK` commits) to the last real run of the job; a walk that ends without
one reruns the job. Every doubt, an API failure included, is a full run.

Units: each Python-by-shard leg of the ``test`` matrix; the two lint groups together; the three integration shards with
their floor together. A changed test file runs in one extra ``test`` leg (``shard`` named ``changed``) and makes the lint
family rerun; the integration family reruns when ``select_affected_integration_tests.py`` selects anything.

``pytest-gate`` accepts a skipped carried job only against the proof this writes (``carry_proof``): the unit's name and
the ``success`` it concluded with on an earlier sha. The whole-run DDL fan-in needs every shard's report, so it does not
run on a carry; the next full run judges it.

Standard library only: it runs under the runner's bare python3. Kill switch: repository variable
``NX_RELEASE_PR_CARRY`` set to ``off`` (ci.yml passes ``--enabled false``).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

ZERO_SHA: str = "0" * 40
#: Ancestors walked past ``before`` looking for the last real run of a job.
MAX_WALK: int = 5
SHARDS: int = 6
PYTHONS_MAIN: tuple[str, ...] = ("3.12", "3.13")
LINT_NAMES: tuple[str, ...] = tuple(f"pytest (lint markers, group {g}/2)" for g in (1, 2))
INTEGRATION_NAMES: tuple[str, ...] = tuple(f"pytest (integration, affected, shard {s}/3)" for s in (1, 2, 3)) + (
    "integration release floor (all shards)",)
GATE_NAME: str = "pytest-gate"
#: The extra ``test`` leg that runs the changed test files.
CHANGED_SHARD: str = "changed"

_UNSAFE_PATH = re.compile(r"[\s'\"`$\\;&|<>*?()]")
_FAILED = frozenset({"failure", "timed_out", "cancelled", "action_required", "startup_failure", "stale"})

RowsFor = Callable[[str], list[dict]]


class IncompleteCheckRuns(Exception):
    """The API said there are more check runs than it returned: a partial read must never decide a carry."""


def leg_name(python: str, shard: int) -> str:
    """The check-run name of one ``test`` matrix leg (ci.yml ``test`` job ``name:``)."""
    return f"pytest (Python {python}, shard {shard}/{SHARDS})"


def is_carry_path(path: str) -> bool:
    """A path whose change leaves a carried green result standing."""
    p = path.strip()
    if p in ("CHANGELOG.md", "conexus/CHANGELOG.md"):
        return True
    if p.startswith("changelog/unreleased/"):
        rest = p[len("changelog/unreleased/"):]
        return "/" not in rest and rest.endswith(".md") and len(rest) > 3
    if p.startswith("tests/"):
        base = p.rsplit("/", 1)[-1]
        # conftest.py and tests/_*.py helpers move every test: a full run. Only a file pytest collects by name carries.
        return base.startswith("test_") and base.endswith(".py")
    return False


def pick_test_files(paths: Iterable[str]) -> list[str]:
    return sorted(p for p in paths if p.startswith("tests/") and p.rsplit("/", 1)[-1].startswith("test_"))


def collect_check_runs(fetch_page: Callable[[int], dict], max_pages: int = 30) -> list[dict]:
    """Every check run of a commit. ``fetch_page(n)`` returns one API page (``total_count`` and ``check_runs``)."""
    rows: list[dict] = []
    total: int | None = None
    for page in range(1, max_pages + 1):
        body = fetch_page(page)
        batch = body.get("check_runs") or []
        total = body.get("total_count", total)
        rows.extend(batch)
        if total is not None and len(rows) >= total:
            return rows
        if not batch:
            break
    raise IncompleteCheckRuns(f"read {len(rows)} of {total} check runs")


def _latest(rows: Iterable[dict]) -> dict[str, dict]:
    """The newest check run of each name (a rerun adds a run of the same name with a higher id)."""
    out: dict[str, dict] = {}
    for r in rows:
        n = r.get("name", "")
        if n not in out or int(r.get("id") or 0) > int(out[n].get("id") or 0):
            out[n] = r
    return out


@dataclass(frozen=True)
class Decision:
    carry: bool = False
    reason: str = ""
    rerun: tuple[str, ...] = ()
    proof: dict = field(default_factory=dict)
    test_exclude: tuple[dict, ...] = ()
    test_include: tuple[dict, ...] = ()
    test_files: tuple[str, ...] = ()
    test_run: bool = True
    lint_carry: bool = False
    integration_carry: bool = False
    notes: tuple[str, ...] = ()

    @classmethod
    def full(cls, reason: str) -> "Decision":
        return cls(reason=reason)


@dataclass(frozen=True)
class _Unit:
    names: tuple[str, ...]
    kind: str  # "leg" | "lint" | "integration"
    leg: tuple[str, int] | None = None


def _units(pythons: tuple[str, ...]) -> list[_Unit]:
    legs = [_Unit((leg_name(py, s),), "leg", (py, s)) for py in pythons for s in range(1, SHARDS + 1)]
    return legs + [_Unit(LINT_NAMES, "lint"), _Unit(INTEGRATION_NAMES, "integration")]


def decide(*, event: str, action: str, base_ref: str, enabled: bool, head: str, before: str, rows_for: RowsFor,
           changed_between: Callable[[str, str], "list[str] | None"], parent_of: Callable[[str], "str | None"],
           integration_affected: Callable[[list[str]], bool], exists: Callable[[str], bool] = lambda p: True) -> Decision:
    """What this push carries. Any doubt, an exception included, is :meth:`Decision.full`."""
    if not enabled:
        return Decision.full("kill switch off (NX_RELEASE_PR_CARRY=off): full run")
    if event != "pull_request" or action != "synchronize" or base_ref != "main":
        return Decision.full(f"not a synchronize of a pull request into main ({event}/{action}/{base_ref or 'no base'}): full run")
    if not before or before == ZERO_SHA or not head:
        return Decision.full(f"no usable previous head ({before!r}): full run")
    try:
        return _decide(head, before, rows_for, changed_between, parent_of, integration_affected, exists)
    except Exception as exc:  # noqa: BLE001 - any failure to read the evidence answers "run everything"
        return Decision.full(f"could not read the evidence ({type(exc).__name__}: {exc}): full run")


def _decide(head: str, before: str, rows_for: RowsFor, changed_between, parent_of, integration_affected, exists) -> Decision:
    cache: dict[str, dict[str, dict]] = {}
    raw0 = rows_for(before)
    if not raw0:
        return Decision.full(f"no check runs on the previous head {before[:12]}: full run")
    open_ = sorted(r.get("name", "?") for r in raw0 if r.get("status") != "completed")
    if open_:
        return Decision.full(f"previous head {before[:12]} still in progress ({', '.join(open_[:3])}): full run")
    cache[before] = _latest(raw0)

    diff: dict[str, "list[str] | None"] = {}

    def changed(sha: str) -> "list[str] | None":
        if sha not in diff:
            diff[sha] = changed_between(sha, head)
        return diff[sha]

    top = changed(before)
    if not top:
        return Decision.full(f"no readable change list between {before[:12]} and {head[:12]}: full run")
    outside = [p for p in top if not is_carry_path(p)]
    if outside:
        return Decision.full(f"{len(outside)} path(s) outside the carry allowlist, e.g. {outside[0]}: full run")
    if any(_UNSAFE_PATH.search(p) for p in top):
        return Decision.full("a changed path has characters the matrix cannot carry safely: full run")

    units = _units(PYTHONS_MAIN)
    names = [n for u in units for n in u.names]
    failed_before = [n for n in names if (cache[before].get(n) or {}).get("conclusion") in _FAILED]
    gate = cache[before].get(GATE_NAME)
    if gate is not None and gate.get("conclusion") == "failure" and not failed_before:
        return Decision.full(f"{GATE_NAME} failed on {before[:12]} with no failed carry unit to explain it "
                             "(a whole-run check a carry skips): full run")

    def rows_at(sha: str) -> dict[str, dict]:
        if sha not in cache:
            cache[sha] = _latest(rows_for(sha))
        return cache[sha]

    proof: dict[str, dict] = {}
    rerun: list[str] = []
    notes: list[str] = []
    carried_legs: list[tuple[str, int]] = []
    carried_files: set[str] = set()
    lint_carry = integration_carry = False

    for u in units:
        verdict = _judge(u, before, rows_at, parent_of)
        if isinstance(verdict, str):
            rerun += u.names
            notes.append(f"rerun {u.names[0] if u.kind == 'leg' else u.kind}: {verdict}")
            continue
        sha, runs = verdict
        paths = changed(sha)
        if not paths:
            rerun += u.names
            notes.append(f"rerun {u.kind}: no readable change list since {sha[:12]}")
            continue
        out = [p for p in paths if not is_carry_path(p) or _UNSAFE_PATH.search(p)]
        if out:
            rerun += u.names
            notes.append(f"rerun {u.kind}: {out[0]} changed since the run at {sha[:12]}")
            continue
        files = pick_test_files(paths)
        if u.kind == "lint" and files:
            rerun += u.names
            notes.append(f"rerun lint: {len(files)} test file(s) changed since {sha[:12]}")
            continue
        if u.kind == "integration" and integration_affected(paths):
            rerun += u.names
            notes.append(f"rerun integration: the change since {sha[:12]} selects integration tests")
            continue
        for n in u.names:
            proof[n] = {"sha": sha, "conclusion": runs[n]["conclusion"], "id": runs[n].get("id")}
        notes.append(f"carry {u.names[0] if u.kind == 'leg' else u.kind} from {sha[:12]}")
        if u.kind == "leg":
            carried_legs.append(u.leg)  # type: ignore[arg-type]
            carried_files.update(files)
        elif u.kind == "lint":
            lint_carry = True
        else:
            integration_carry = True

    run_files = tuple(f for f in sorted(carried_files) if exists(f))
    include: tuple[dict, ...] = ()
    if carried_legs and run_files:
        include = ({"shard": CHANGED_SHARD, "python-version": PYTHONS_MAIN[0], "files": " ".join(run_files)},)
    exclude = tuple({"shard": s, "python-version": py} for py, s in sorted(carried_legs))
    total_legs = len(PYTHONS_MAIN) * SHARDS
    carry = bool(proof)
    reason = (f"carry from {before[:12]}: {len(proof)} job(s) carried, {len(rerun)} rerun" if carry
              else f"nothing could be carried from {before[:12]}: full run")
    return Decision(carry=carry, reason=reason, rerun=tuple(rerun), proof=proof, test_exclude=exclude,
                    test_include=include, test_files=run_files, test_run=len(exclude) < total_legs or bool(include),
                    lint_carry=lint_carry, integration_carry=integration_carry, notes=tuple(notes))


def _judge(u: _Unit, before: str, rows_at, parent_of) -> "tuple[str, dict[str, dict]] | str":
    """The sha and check runs of the nearest real run of this unit, if it passed; else the reason it reruns."""
    sha: str | None = before
    for _ in range(MAX_WALK + 1):
        if sha is None:
            break
        latest = rows_at(sha)
        if any(n in latest for n in u.names):
            bad = [n for n in u.names if (latest.get(n) or {}).get("status") != "completed"
                   or (latest.get(n) or {}).get("conclusion") != "success"]
            if bad:
                r = latest.get(bad[0]) or {}
                return f"{bad[0]} was {r.get('conclusion') or r.get('status') or 'absent'} at {sha[:12]}"
            return sha, {n: latest[n] for n in u.names}
        sha = parent_of(sha)
    return f"no real run within {MAX_WALK} commits of the previous head"


def render_outputs(d: Decision) -> dict[str, str]:
    """The GITHUB_OUTPUT values: one line each, JSON where a matrix or the gate reads structure."""
    def j(v: object) -> str:
        return json.dumps(v, separators=(",", ":"), sort_keys=True)
    return {
        "carry": "true" if d.carry else "false",
        "carry_reason": " ".join(d.reason.split()),
        "carry_rerun": j(list(d.rerun)),
        "carry_proof": j(d.proof),
        "test_run": "true" if d.test_run else "false",
        "test_exclude": j(list(d.test_exclude)),
        "test_include": j(list(d.test_include)),
        "lint_carry": "true" if d.lint_carry else "false",
        "integration_carry": "true" if d.integration_carry else "false",
    }


def summary_markdown(d: Decision) -> str:
    lines = ["### Release-PR carry (nexus-zzbtl.9, owner: release)", "", f"{d.reason}", ""]
    lines += [f"- {n}" for n in d.notes] or ["- every job runs"]
    if d.test_files:
        lines += ["", f"Changed test files run in the `changed` leg: {' '.join(d.test_files)}"]
    return "\n".join(lines) + "\n"


# --- the thin side: git, the GitHub API, GITHUB_OUTPUT -----------------------------------------------------

def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def _reachable(repo: Path, sha: str) -> bool:
    return bool(sha) and sha != ZERO_SHA and subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True).returncode == 0


def git_changed_between(repo: Path) -> Callable[[str, str], "list[str] | None"]:
    def changed(a: str, b: str) -> "list[str] | None":
        if not (_reachable(repo, a) and _reachable(repo, b)):
            return None
        # --no-renames: a rename's source counts too. -z: no quoting of a non-ASCII path.
        return [p for p in _git(repo, "diff", "--no-renames", "--name-only", "-z", a, b).split("\0") if p]
    return changed


def git_parent_of(repo: Path) -> Callable[[str], "str | None"]:
    def parent(sha: str) -> "str | None":
        r = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", f"{sha}^"], capture_output=True, text=True)
        return r.stdout.strip() or None if r.returncode == 0 else None
    return parent


def selector_integration_affected(repo: Path) -> Callable[[list[str]], bool]:
    def affected(paths: list[str]) -> bool:
        out = subprocess.run([sys.executable, str(repo / "scripts" / "select_affected_integration_tests.py"), "--repo", str(repo)],
                             input="\n".join(paths) + "\n", check=True, capture_output=True, text=True).stdout
        return bool(out.strip())
    return affected


def api_rows_for(repository: str, token: str, api: str = "https://api.github.com") -> RowsFor:
    def rows_for(sha: str) -> list[dict]:
        def fetch(page: int) -> dict:
            req = urllib.request.Request(f"{api}/repos/{repository}/commits/{sha}/check-runs?per_page=100&page={page}",
                                         headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 - the GitHub API
                return json.load(resp)
        return collect_check_runs(fetch)
    return rows_for


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="release_pr_carry.py")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--event", required=True)
    ap.add_argument("--action", default="")
    ap.add_argument("--base-ref", default="")
    ap.add_argument("--head", default="")
    ap.add_argument("--before", default="")
    ap.add_argument("--enabled", default="true", help="false when the kill switch NX_RELEASE_PR_CARRY is off")
    ap.add_argument("--output", required=True, help="file to append the outputs to ($GITHUB_OUTPUT)")
    ap.add_argument("--summary", default="", help="file to append the report to ($GITHUB_STEP_SUMMARY)")
    a = ap.parse_args(argv)
    repo = Path(a.repo)
    token, repository = os.environ.get("GH_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")

    def no_api(_sha: str) -> list[dict]:
        raise RuntimeError("no GH_TOKEN or GITHUB_REPOSITORY: cannot read the previous head's check runs")

    d = decide(event=a.event, action=a.action, base_ref=a.base_ref, enabled=a.enabled.lower() != "false", head=a.head,
               before=a.before, rows_for=api_rows_for(repository, token) if token and repository else no_api,
               changed_between=git_changed_between(repo), parent_of=git_parent_of(repo),
               integration_affected=selector_integration_affected(repo), exists=lambda p: (repo / p).is_file())
    sys.stdout.write(f"release-PR carry: {d.reason}\n")
    for n in d.notes:
        sys.stdout.write(f"  {n}\n")
    with open(a.output, "a", encoding="utf-8") as f:
        for k, v in render_outputs(d).items():
            f.write(f"{k}={v}\n")
    if a.summary:
        with open(a.summary, "a", encoding="utf-8") as f:
            f.write(summary_markdown(d))
    return 0


if __name__ == "__main__":
    sys.exit(main())
