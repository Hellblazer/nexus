# SPDX-License-Identifier: AGPL-3.0-or-later
"""Release-PR carry: a tests-only or changelog-only push to a release PR reruns what failed, not all 40 checks.

nexus-zzbtl.9 (Sam, 2026-12-15, T2 nexus/release-process-deep-cut-analysis-2026-12-15 section 3 and 6; owner: release).
On 2026-12-15 a CHANGELOG-only commit pushed to the 8.9.0 release PR cancelled a run at 13 min and restarted every check,
because the ``changes`` job diffs against ``main`` and the diff still held code. This reads the previous head's check runs
and decides, per unit, whether that unit's green result still stands.

Default OFF: the carry runs only when the repository variable ``NX_RELEASE_PR_CARRY`` is ``on`` (ci.yml passes
``--enabled true`` then). Anything else is today's behaviour, a full run.

A unit is carried only when ALL of these hold:

* the event is a ``pull_request`` ``synchronize`` into ``main`` and the switch is on;
* every path changed between ``before`` and ``head`` is in the allowlist (:func:`is_carry_path`): a test file
  ``tests/**/test_*.py`` (never ``conftest.py`` or a helper such as ``tests/_x.py``), a changelog fragment, or a changelog;
* the previous head's check runs were read in full (paginated), none is still queued or running, and its
  :data:`CHANGED_JOB` check run is ``success`` or ``skipped`` (a carry's changed-test run that failed must not be carried past);
* the unit's own check run on the previous head concluded ``success``.

A carried unit still starts: its first step sees its name in the ``carry_units`` output and every later step is skipped, so
the job ends ``success`` and leaves a check run. That is why no walk back is needed. The carry is sound by induction on the
push: a unit is carried at N only if it is ``success`` at N-1 (a real run, or itself carried, by the same rule), the diff
N-1..N is inside the allowlist, and N's changed test files run and must pass in the ``test-carry-changed`` job that
``pytest-gate`` requires. A real run's ``success`` is proof on its own; a carried ``success`` is proof because the three
conditions held at its own push. Nothing in a check run tells a carry from a real run, and nothing needs to.

Units: each Python-by-shard leg of the ``test`` matrix; the two lint groups together; the three integration shards with
their floor together. A changed test file makes the lint family rerun; the integration family reruns when
``select_affected_integration_tests.py`` selects anything; every other changed test file runs in ``test-carry-changed``.

``pytest-gate`` accepts the carried units only against the proof this writes (``carry_proof``): each unit's name and the
``success`` it concluded with on the previous head. The whole-run DDL, storage-touch and shard-collection fan-in needs every
shard's report, so it does not run on a carry; the next full run judges it. Every doubt, an API failure included, is a full run.

Standard library only: it runs under the runner's bare python3.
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
SHARDS: int = 6
PYTHONS_MAIN: tuple[str, ...] = ("3.12", "3.13")
LINT_NAMES: tuple[str, ...] = tuple(f"pytest (lint markers, group {g}/2)" for g in (1, 2))
INTEGRATION_NAMES: tuple[str, ...] = tuple(f"pytest (integration, affected, shard {s}/3)" for s in (1, 2, 3)) + (
    "integration release floor (all shards)",)
GATE_NAME: str = "pytest-gate"
#: The job (ci.yml ``test-carry-changed``, not a required check) that runs the test files a carry's push changed.
CHANGED_JOB: str = "pytest (carry: changed test files)"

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
    #: check-run name -> {"sha", "conclusion", "id"} of the previous head's success each carried unit stands on.
    proof: dict = field(default_factory=dict)
    #: names of the carried check runs (what each unit's first step looks itself up in).
    carried: tuple[str, ...] = ()
    #: test files the push changed, for ``test-carry-changed``; empty when no leg is carried or none changed.
    changed_files: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    @classmethod
    def full(cls, reason: str) -> "Decision":
        return cls(reason=reason)


@dataclass(frozen=True)
class _Unit:
    names: tuple[str, ...]
    kind: str  # "leg" | "lint" | "integration"


def _units(pythons: tuple[str, ...]) -> list[_Unit]:
    legs = [_Unit((leg_name(py, s),), "leg") for py in pythons for s in range(1, SHARDS + 1)]
    return legs + [_Unit(LINT_NAMES, "lint"), _Unit(INTEGRATION_NAMES, "integration")]


def decide(*, event: str, action: str, base_ref: str, enabled: bool, head: str, before: str, rows_for: RowsFor,
           changed_between: Callable[[str, str], "list[str] | None"],
           integration_affected: Callable[[list[str]], bool], exists: Callable[[str], bool] = lambda p: True) -> Decision:
    """What this push carries. Any doubt, an exception included, is :meth:`Decision.full`."""
    if not enabled:
        return Decision.full("carry is off (NX_RELEASE_PR_CARRY is not 'on'): full run")
    if event != "pull_request" or action != "synchronize" or base_ref != "main":
        return Decision.full(f"not a synchronize of a pull request into main ({event}/{action}/{base_ref or 'no base'}): full run")
    if not before or before == ZERO_SHA or not head:
        return Decision.full(f"no usable previous head ({before!r}): full run")
    try:
        return _decide(head, before, rows_for, changed_between, integration_affected, exists)
    except Exception as exc:  # noqa: BLE001 - any failure to read the evidence answers "run everything"
        return Decision.full(f"could not read the evidence ({type(exc).__name__}: {exc}): full run")


def _decide(head: str, before: str, rows_for: RowsFor, changed_between, integration_affected, exists) -> Decision:
    raw = rows_for(before)
    if not raw:
        return Decision.full(f"no check runs on the previous head {before[:12]}: full run")
    open_ = sorted(r.get("name", "?") for r in raw if r.get("status") != "completed")
    if open_:
        return Decision.full(f"previous head {before[:12]} still in progress ({', '.join(open_[:3])}): full run")
    latest = _latest(raw)

    paths = changed_between(before, head)
    if not paths:
        return Decision.full(f"no readable change list between {before[:12]} and {head[:12]}: full run")
    outside = [p for p in paths if not is_carry_path(p)]
    if outside:
        return Decision.full(f"{len(outside)} path(s) outside the carry allowlist, e.g. {outside[0]}: full run")
    if any(_UNSAFE_PATH.search(p) for p in paths):
        return Decision.full("a changed path has characters a shell word cannot carry safely: full run")

    units = _units(PYTHONS_MAIN)
    # The previous push's changed-test run is the one place its changed files were judged; a carry must not step past a red one.
    changed_job = latest.get(CHANGED_JOB)
    if changed_job is None:
        return Decision.full(f"previous head {before[:12]} has no {CHANGED_JOB!r} check run (a push from before the carry): full run")
    if changed_job.get("conclusion") not in ("success", "skipped"):
        return Decision.full(f"{CHANGED_JOB!r} was {changed_job.get('conclusion')} on {before[:12]}: its files are not proven, full run")
    names = [n for u in units for n in u.names]
    failed_before = [n for n in names if (latest.get(n) or {}).get("conclusion") in _FAILED]
    gate = latest.get(GATE_NAME)
    if gate is not None and gate.get("conclusion") == "failure" and not failed_before:
        return Decision.full(f"{GATE_NAME} failed on {before[:12]} with no failed carry unit to explain it "
                             "(a whole-run check a carry skips): full run")

    files = pick_test_files(paths)
    proof: dict[str, dict] = {}
    rerun: list[str] = []
    notes: list[str] = []
    carried_leg = False
    for u in units:
        bad = [n for n in u.names if (latest.get(n) or {}).get("conclusion") != "success"]
        label = u.names[0] if u.kind == "leg" else u.kind
        if bad:
            r = latest.get(bad[0]) or {}
            rerun += u.names
            notes.append(f"rerun {label}: {bad[0]} was {r.get('conclusion') or 'absent'} on {before[:12]}")
        elif u.kind == "lint" and files:
            rerun += u.names
            notes.append(f"rerun lint: {len(files)} test file(s) changed")
        elif u.kind == "integration" and integration_affected(paths):
            rerun += u.names
            notes.append("rerun integration: the change selects integration tests")
        else:
            for n in u.names:
                proof[n] = {"sha": before, "conclusion": latest[n]["conclusion"], "id": latest[n].get("id")}
            notes.append(f"carry {label} from {before[:12]}")
            carried_leg = carried_leg or u.kind == "leg"
    run_files = tuple(f for f in files if exists(f)) if carried_leg else ()
    reason = (f"carry from {before[:12]}: {len(proof)} job(s) carried, {len(rerun)} rerun" if proof
              else f"nothing could be carried from {before[:12]}: full run")
    return Decision(carry=bool(proof), reason=reason, rerun=tuple(rerun), proof=proof, carried=tuple(proof),
                    changed_files=run_files, notes=tuple(notes))


def render_outputs(d: Decision) -> dict[str, str]:
    """The GITHUB_OUTPUT values: one line each, JSON where a step or the gate reads structure."""
    def j(v: object) -> str:
        return json.dumps(v, separators=(",", ":"), sort_keys=True)
    return {
        "carry": "true" if d.carry else "false",
        "carry_reason": " ".join(d.reason.split()),
        "carry_rerun": j(list(d.rerun)),
        "carry_proof": j(d.proof),
        "carry_units": j(list(d.carried)),
        "test_changed_files": " ".join(d.changed_files),
    }


def summary_markdown(d: Decision) -> str:
    lines = ["### Release-PR carry (nexus-zzbtl.9, owner: release)", "", f"{d.reason}", ""]
    lines += [f"- {n}" for n in d.notes] or ["- every job runs"]
    if d.changed_files:
        lines += ["", f"Changed test files run in `test-carry-changed`: {' '.join(d.changed_files)}"]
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
    ap.add_argument("--enabled", default="false", help="true only when the repository variable NX_RELEASE_PR_CARRY is on")
    ap.add_argument("--output", required=True, help="file to append the outputs to ($GITHUB_OUTPUT)")
    ap.add_argument("--summary", default="", help="file to append the report to ($GITHUB_STEP_SUMMARY)")
    a = ap.parse_args(argv)
    repo = Path(a.repo)
    token, repository = os.environ.get("GH_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")

    def no_api(_sha: str) -> list[dict]:
        raise RuntimeError("no GH_TOKEN or GITHUB_REPOSITORY: cannot read the previous head's check runs")

    d = decide(event=a.event, action=a.action, base_ref=a.base_ref, enabled=a.enabled.lower() == "true", head=a.head,
               before=a.before, rows_for=api_rows_for(repository, token) if token and repository else no_api,
               changed_between=git_changed_between(repo),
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
