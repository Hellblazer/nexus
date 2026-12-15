# SPDX-License-Identifier: AGPL-3.0-or-later
"""Release-PR carry: a changelog-only push to a release PR reruns what failed, not all 40 checks.

nexus-zzbtl.9 (Sam, 2026-12-15, T2 nexus/release-process-deep-cut-analysis-2026-12-15 section 3 and 6; owner: release).
On 2026-12-15 a CHANGELOG-only commit pushed to the 8.9.0 release PR cancelled a run at 13 min and restarted every check,
because the ``changes`` job diffs against ``main`` and the diff still held code. This reads the previous head's check runs
and decides, per unit, whether that unit's green result still stands.

Default OFF: the carry runs only when the repository variable ``NX_RELEASE_PR_CARRY`` is ``on`` (ci.yml passes
``--enabled true`` then). Anything else is today's behaviour, a full run.

Scope (Sam, via halcyon, 2026-12-15): CHANGELOG-ONLY. The allowlist is exactly ``changelog/unreleased/*.md``,
``CHANGELOG.md`` and ``conexus/CHANGELOG.md``. A path under ``tests/`` (a ``test_*.py`` included), or anywhere else, is a
full run: a changed test file moves pytest-split's duration-balanced partition, so a failed leg's tests can land in a carried
shard and never rerun. A tests-only fix gets a full run until a node-id carry is built.

Only the pytest shard legs and the integration family are carried. The lint family always reruns (its changelog lints read
the files this push changed). Everything else in ci.yml reruns as before.

A unit is carried only when ALL of these hold:

* the event is a ``pull_request`` ``synchronize`` into ``main`` and the switch is on;
* every changed path between ``before`` and ``head`` is in the allowlist;
* the previous head's check runs (this workflow's check suites only, read in full) are complete, and each proof row names
  base ref ``main`` and the base sha of this event: a moved ``main`` or a re-targeted PR is a full run;
* the previous head's ``test-carry-changed`` check runs (both Pythons) are ``success``, never ``skipped``;
* the unit's own check run on the previous head concluded ``success``.

A carried unit still starts: its first step sees its name in the ``carry_units`` output and every later step is skipped, so
the job ends ``success`` and leaves a check run. No walk back is needed: the carry is sound by induction on the push. A
unit is carried at N only if it is ``success`` at N-1 (a real run, or itself carried by the same rule), the diff N-1..N is a
changelog, and the changelog readers ran and passed at N in ``test-carry-changed``.

The readers are a census (:func:`readers`): every ``test_*.py`` under ``tests/`` whose text contains ``changelog``, any case.
They run in ``test-carry-changed`` on 3.12 and 3.13 with an executed floor (:func:`run_changed`).

``pytest-gate`` accepts the carried units only against the proof this writes (``carry_proof``) and re-reads each proof check
run by id from the API: ``success`` and the recorded head sha. The whole-run DDL, storage-touch and shard-collection fan-in
needs every shard's report, so it does not run on a carry. On a release PR the next full run is after the tag. Every doubt,
an API failure included, is a full run.

Standard library only: it runs under the runner's bare python3.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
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
#: The job (ci.yml ``test-carry-changed``, not a required check) that runs the changelog readers, one check run per Python.
CHANGED_JOBS: tuple[str, ...] = tuple(f"pytest (carry: changelog readers, Python {py})" for py in PYTHONS_MAIN)
#: ci.yml's file name, for the workflow-run lookup that names this workflow's check suites.
WORKFLOW_FILE: str = "ci.yml"

#: Characters a shell word, a glob or a matrix cannot carry safely. A changed path or a reader with one is a full run.
_UNSAFE_PATH = re.compile(r"[\s'\"`$\\;&|<>*?()\[\]{}!~#%]")
_FAILED = frozenset({"failure", "timed_out", "cancelled", "action_required", "startup_failure", "stale"})

RowsFor = Callable[[str], list[dict]]


class IncompleteCheckRuns(Exception):
    """The API said there are more check runs than it returned: a partial read must never decide a carry."""


def leg_name(python: str, shard: int) -> str:
    """The check-run name of one ``test`` matrix leg (ci.yml ``test`` job ``name:``)."""
    return f"pytest (Python {python}, shard {shard}/{SHARDS})"


def is_carry_path(path: str) -> bool:
    """A path whose change leaves a carried green result standing: a changelog, and nothing else."""
    p = path.strip()
    if p in ("CHANGELOG.md", "conexus/CHANGELOG.md"):
        return True
    if p.startswith("changelog/unreleased/"):
        rest = p[len("changelog/unreleased/"):]
        return "/" not in rest and rest.endswith(".md") and len(rest) > 3
    return False


def readers(repo: Path) -> list[str]:
    """The changelog readers: ``tests/**/test_*.py`` whose text contains ``changelog``, any case.

    The same census as ``grep -rli changelog tests --include='test_*.py'`` (tests/scripts/test_release_pr_carry.py runs both
    and compares). Deliberately broad: a path built indirectly (``root / "changelog" / "unreleased"``, a name variable, a
    split ``"conexus", "CHANGELOG.md"``) still names the word, and a helper module such as ``tests/_changelog.py`` is
    imported by a name that holds it. A reader that names the file only through an unrelated helper module is not caught.
    """
    out = []
    for p in sorted((repo / "tests").rglob("test_*.py")):
        try:
            if "changelog" in p.read_text(encoding="utf-8", errors="replace").lower():
                out.append(p.relative_to(repo).as_posix())
        except OSError:
            continue
    return out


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


def filter_check_runs(rows: Iterable[dict], suite_ids: Iterable[int]) -> list[dict]:
    """Only check runs of GitHub Actions in one of this workflow's check suites: a same-named run elsewhere does not count."""
    suites = set(suite_ids)
    return [r for r in rows if (r.get("app") or {}).get("slug") == "github-actions"
            and (r.get("check_suite") or {}).get("id") in suites]


def _latest(rows: Iterable[dict]) -> dict[str, dict]:
    """The newest check run of each name (a rerun adds a run of the same name with a higher id)."""
    out: dict[str, dict] = {}
    for r in rows:
        n = r.get("name", "")
        if n not in out or int(r.get("id") or 0) > int(out[n].get("id") or 0):
            out[n] = r
    return out


def _on_base(row: dict, base_sha: str) -> bool:
    """The check run belongs to a pull request whose base is ``main`` at exactly this sha."""
    return any((pr.get("base") or {}).get("ref") == "main" and (pr.get("base") or {}).get("sha") == base_sha
               for pr in row.get("pull_requests") or [])


@dataclass(frozen=True)
class Decision:
    carry: bool = False
    reason: str = ""
    rerun: tuple[str, ...] = ()
    #: check-run name -> {"sha", "conclusion", "id"} of the previous head's success each carried unit stands on.
    proof: dict = field(default_factory=dict)
    #: names of the carried check runs (what each unit's first step looks itself up in).
    carried: tuple[str, ...] = ()
    #: the changelog readers, for ``test-carry-changed``; empty when no shard leg is carried.
    changed_files: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    @classmethod
    def full(cls, reason: str) -> "Decision":
        return cls(reason=reason)


@dataclass(frozen=True)
class _Unit:
    names: tuple[str, ...]
    kind: str  # "leg" | "integration"


def _units(pythons: tuple[str, ...]) -> list[_Unit]:
    legs = [_Unit((leg_name(py, s),), "leg") for py in pythons for s in range(1, SHARDS + 1)]
    return legs + [_Unit(INTEGRATION_NAMES, "integration")]


def decide(*, event: str, action: str, base_ref: str, base_sha: str, enabled: bool, head: str, before: str,
           rows_for: RowsFor, changed_between: Callable[[str, str], "list[str] | None"],
           integration_affected: Callable[[list[str]], bool],
           readers_for: Callable[[], list[str]] = lambda: []) -> Decision:
    """What this push carries. Any doubt, an exception included, is :meth:`Decision.full`."""
    if not enabled:
        return Decision.full("carry is off (NX_RELEASE_PR_CARRY is not 'on'): full run")
    if event != "pull_request" or action != "synchronize" or base_ref != "main":
        return Decision.full(f"not a synchronize of a pull request into main ({event}/{action}/{base_ref or 'no base'}): full run")
    if not before or before == ZERO_SHA or not head:
        return Decision.full(f"no usable previous head ({before!r}): full run")
    if not base_sha or base_sha == ZERO_SHA:
        return Decision.full("no base sha for this event: full run")
    try:
        return _decide(head, before, base_sha, rows_for, changed_between, integration_affected, readers_for)
    except Exception as exc:  # noqa: BLE001 - any failure to read the evidence answers "run everything"
        return Decision.full(f"could not read the evidence ({type(exc).__name__}: {exc}): full run")


def _decide(head: str, before: str, base_sha: str, rows_for: RowsFor, changed_between, integration_affected,
            readers_for) -> Decision:
    raw = rows_for(before)
    if not raw:
        return Decision.full(f"no check runs of this workflow on the previous head {before[:12]}: full run")
    open_ = sorted(r.get("name", "?") for r in raw if r.get("status") != "completed")
    if open_:
        return Decision.full(f"previous head {before[:12]} still in progress ({', '.join(open_[:3])}): full run")
    latest = _latest(raw)

    paths = changed_between(before, head)
    if not paths:
        return Decision.full(f"no readable change list between {before[:12]} and {head[:12]}: full run")
    outside = [p for p in paths if not is_carry_path(p)]
    if outside:
        return Decision.full(f"{len(outside)} path(s) outside the changelog allowlist, e.g. {outside[0]}: full run")

    # Every changed-readers job of the previous push must have succeeded (not skipped: skipped is a cancel race too), so that
    # push's readers are proven, and its rows must sit on this event's base.
    for name in CHANGED_JOBS:
        r = latest.get(name)
        if r is None or r.get("conclusion") != "success":
            return Decision.full(f"{name!r} was {(r or {}).get('conclusion') or 'absent'} on {before[:12]}: its readers are not proven, full run")
        if not _on_base(r, base_sha):
            return Decision.full(f"{name!r} on {before[:12]} does not name base main at {base_sha[:12]}: full run")
    units = _units(PYTHONS_MAIN)
    names = [n for u in units for n in u.names] + list(LINT_NAMES)
    failed_before = [n for n in names if (latest.get(n) or {}).get("conclusion") in _FAILED]
    gate = latest.get(GATE_NAME)
    if gate is not None and gate.get("conclusion") == "failure" and not failed_before:
        return Decision.full(f"{GATE_NAME} failed on {before[:12]} with no failed unit to explain it "
                             "(a whole-run check a carry skips): full run")

    proof: dict[str, dict] = {}
    rerun: list[str] = []
    notes: list[str] = ["rerun lint: the lint family always reruns on a carry (its changelog lints read this push's files)"]
    carried_leg = False
    for u in units:
        bad = [n for n in u.names if (latest.get(n) or {}).get("conclusion") != "success"]
        label = u.names[0] if u.kind == "leg" else u.kind
        if bad:
            r = latest.get(bad[0]) or {}
            rerun += u.names
            notes.append(f"rerun {label}: {bad[0]} was {r.get('conclusion') or 'absent'} on {before[:12]}")
        elif not all(_on_base(latest[n], base_sha) for n in u.names):
            return Decision.full(f"{label}: its check run on {before[:12]} does not name base main at {base_sha[:12]}: full run")
        elif u.kind == "integration" and integration_affected(paths):
            rerun += u.names
            notes.append("rerun integration: the change selects integration tests")
        else:
            for n in u.names:
                proof[n] = {"sha": before, "conclusion": latest[n]["conclusion"], "id": latest[n].get("id")}
            notes.append(f"carry {label} from {before[:12]}")
            carried_leg = carried_leg or u.kind == "leg"
    files: tuple[str, ...] = ()
    if carried_leg:
        files = tuple(readers_for())
        if not files:
            return Decision.full("the changelog-reader census found no file: full run")
        if any(_UNSAFE_PATH.search(f) for f in files):
            return Decision.full("a changelog reader has a character a shell word cannot carry safely: full run")
    reason = (f"carry from {before[:12]}: {len(proof)} job(s) carried, {len(rerun)} rerun" if proof
              else f"nothing could be carried from {before[:12]}: full run")
    return Decision(carry=bool(proof), reason=reason, rerun=tuple(rerun), proof=proof, carried=tuple(proof),
                    changed_files=files, notes=tuple(notes))


def render_outputs(d: Decision) -> dict[str, str]:
    """The GITHUB_OUTPUT values: one line each, JSON where a step or the gate reads structure."""
    def j(v: object) -> str:
        return json.dumps(v, separators=(",", ":"), sort_keys=True)
    return {
        "carry": "true" if d.carry else "false",
        "carry_reason": " ".join(d.reason.split()),
        "carry_proof": j(d.proof),
        "carry_units": j(list(d.carried)),
        "test_changed_files": " ".join(d.changed_files),
    }


def summary_markdown(d: Decision) -> str:
    lines = ["### Release-PR carry (nexus-zzbtl.9, owner: release)", "", f"{d.reason}", ""]
    lines += [f"- {n}" for n in d.notes] or ["- every job runs"]
    if d.changed_files:
        lines += ["", f"{len(d.changed_files)} changelog reader file(s) run in `test-carry-changed`."]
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


def _get(api: str, token: str, path: str) -> dict:
    req = urllib.request.Request(f"{api}{path}", headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 - the GitHub API
        return json.load(resp)


def api_rows_for(repository: str, token: str, workflow: str = WORKFLOW_FILE, api: str = "https://api.github.com") -> RowsFor:
    """The check runs of one commit that belong to this workflow's own check suites (``workflow`` runs on that head sha)."""
    def rows_for(sha: str) -> list[dict]:
        q = urllib.parse.urlencode({"head_sha": sha, "event": "pull_request", "per_page": "100"})
        runs = _get(api, token, f"/repos/{repository}/actions/workflows/{workflow}/runs?{q}").get("workflow_runs") or []
        suites = [r["check_suite_id"] for r in runs if r.get("head_sha") == sha and r.get("check_suite_id")]
        if not suites:
            return []
        rows = collect_check_runs(lambda page: _get(api, token, f"/repos/{repository}/commits/{sha}/check-runs?per_page=100&page={page}"))
        return filter_check_runs(rows, suites)
    return rows_for


# --- running the readers, with a floor ---------------------------------------------------------------------

def _passed(junit: Path) -> int:
    """Test cases that ran and neither skipped, failed nor errored."""
    if not junit.is_file():
        return 0
    return sum(1 for tc in ET.parse(junit).getroot().iter("testcase")
               if not any(c.tag in ("skipped", "failure", "error") for c in tc))


def run_changed(files: list[str], cwd: Path, workers: int = 1) -> int:
    """Run the named files under the repo's default marker selection and fail unless at least one test passed.

    Exit 5 (every test deselected by the default ``-m``) is accepted only when the same files hold tests of the marks another
    job owns (integration, slow, lint, quarantine); files that collect nothing at all are a failure. A file that no longer
    exists is not run; if every named file is gone there is nothing to run and the run passes.
    """
    present = [f for f in files if (cwd / f).is_file()]
    if not present:
        sys.stdout.write("every named file was deleted: nothing to run\n")
        return 0
    junit = cwd / "carry-junit.xml"
    junit.unlink(missing_ok=True)
    cmd = [sys.executable, "-m", "pytest", *present, "-q", "--durations=25", f"--junitxml={junit}"]
    if workers > 1:
        cmd += ["-n", str(workers)]
    rc = subprocess.run(cmd, cwd=cwd).returncode
    if rc not in (0, 5):
        return rc
    passed = _passed(junit)
    if rc == 0 and passed >= 1:
        sys.stdout.write(f"executed floor: {passed} test(s) passed\n")
        return 0
    if rc == 5:
        owned = subprocess.run([sys.executable, "-m", "pytest", *present, "--collect-only", "-q", "-o", "addopts=",
                                "-m", "integration or slow or lint or quarantine"], cwd=cwd, capture_output=True, text=True)
        if "::" in owned.stdout:
            sys.stdout.write("every test in these files is owned by another job's marks (integration, slow, lint, quarantine)\n")
            return 0
    sys.stdout.write(f"::error::executed floor: {passed} test(s) passed in {len(present)} file(s) (pytest exit {rc}); a run that "
                     "proves nothing is not a pass\n")
    return 1


def main_run_changed(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="release_pr_carry.py run-changed")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    return run_changed(a.files, Path(a.repo), a.workers)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "run-changed":
        return main_run_changed(argv[1:])
    ap = argparse.ArgumentParser(prog="release_pr_carry.py")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--event", required=True)
    ap.add_argument("--action", default="")
    ap.add_argument("--base-ref", default="")
    ap.add_argument("--base-sha", default="", help="github.event.pull_request.base.sha")
    ap.add_argument("--head", default="")
    ap.add_argument("--before", default="")
    ap.add_argument("--enabled", default="false", help="true only when the repository variable NX_RELEASE_PR_CARRY is on")
    ap.add_argument("--workflow", default=WORKFLOW_FILE)
    ap.add_argument("--output", required=True, help="file to append the outputs to ($GITHUB_OUTPUT)")
    ap.add_argument("--summary", default="", help="file to append the report to ($GITHUB_STEP_SUMMARY)")
    a = ap.parse_args(argv)
    repo = Path(a.repo)
    token, repository = os.environ.get("GH_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")

    def no_api(_sha: str) -> list[dict]:
        raise RuntimeError("no GH_TOKEN or GITHUB_REPOSITORY: cannot read the previous head's check runs")

    d = decide(event=a.event, action=a.action, base_ref=a.base_ref, base_sha=a.base_sha, enabled=a.enabled.lower() == "true",
               head=a.head, before=a.before,
               rows_for=api_rows_for(repository, token, a.workflow) if token and repository else no_api,
               changed_between=git_changed_between(repo), integration_affected=selector_integration_affected(repo),
               readers_for=lambda: readers(repo))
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
