# SPDX-License-Identifier: AGPL-3.0-or-later
"""Release-PR carry: after a fully green run, a changelog-only push to a release PR carries the shard legs and the integration
family instead of rerunning all 40 checks.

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

Only the pytest shard legs and the integration family are carried. The lint family and the changelog readers always
rerun (the changelog lints and readers read the files this push changed). Everything else in ci.yml reruns as before.

A unit is carried only when ALL of these hold:

* the event is a ``pull_request`` ``synchronize`` into ``main`` and the switch is on;
* every changed path between ``before`` and ``head`` is in the allowlist;
* the previous head's check runs (this workflow's check suites only, read in full) are complete, and the base that run
  tested equals the base this run tests: a moved ``main`` is a full run (see below);
* the previous head's ``pytest-gate`` job concluded ``success``, and so did its verdict and whole-run steps (below);
* the previous head's ``test-carry-changed`` check runs (both Pythons) are ``success``, never ``skipped``;
* the unit's own check run on the previous head concluded ``success``.

A carried unit still starts: its first step sees its name in the ``carry_units`` output and every later step is skipped, so
the job ends ``success`` and leaves a check run. No walk back is needed: the carry is sound by induction on the push. A
unit is carried at N only if it is ``success`` at N-1 (a real run, or itself carried by the same rule), the diff N-1..N is a
changelog, and the changelog readers ran and passed at N in ``test-carry-changed``.

The readers are a census (:func:`readers`): every ``test_*.py`` under ``tests/`` whose text contains ``changelog``, any case.
They run in ``test-carry-changed`` on 3.12 and 3.13 with an executed floor (:func:`run_changed`).

The base a run tested is recorded by the run itself. ``pull_requests[].base.sha`` on a check run is the PR's CURRENT base (a
2026-12-08 run reports a 2026-12-15 base), so it cannot say what was tested. The ``changes`` job of every pull-request run
into main takes the FIRST PARENT of the merge commit it checked out (``refs/pull/N/merge``: the base tip that merge was built
on, which is what the tests ran against; ``origin/main`` as fetched could be newer than the merge) and uploads an artifact
named ``carry-base-<sha>``. A carry needs the previous head's pull-request runs to hold exactly one such non-expired artifact
and its sha to equal this run's own tested base; missing, unreadable, several or different is a full run.

The previous run must have COMPLETED green (the limit of this carry). It carries from a previous head whose ``pytest-gate`` job
concluded ``success`` and whose two whole-run steps, the verdict (:data:`VERIFY_STEP`) and the whole-run fan-in
(:data:`WHOLE_RUN_STEP`), both ended ``success`` (read by the gate check run's id from ``GET /actions/jobs/{id}``). The fan-in
needs every shard's report, which a carry does not produce, so a carry cannot re-judge it: it stands on the previous head's
judgement, by induction (a carried head's own gate steps end ``success`` only because the head before it was proven the same
way). The fan-in is skipped whenever the verdict fails, so a red shard, lint group or integration shard on the previous head, a
gate that was cancelled, timed out, skipped or absent, or a run cut off part way (the 8.9.0 changelog push came 13 minutes into a
run, with legs cancelled) is a full run. A failed unit never explains a failed gate; the earlier "explained by a failed unit"
rule is gone. What this narrows: a carry needs a fully green previous run, and it never reruns one red shard on its own.

``pytest-gate`` accepts the carried units only against the proof this writes (``carry_proof``) and re-reads each proof check
run by id from the API: ``success`` and the recorded head sha. The whole-run fan-in needs every shard's report, so it does
not run on a carry. Every doubt, an API failure included, is a full run.

Shadow mode (``release_pr_carry.py shadow``, nexus-zzbtl.12; report only, owner: release): while the switch is off, ci.yml
still runs the decision on the real evidence with the switch forced on, and records the answer: the step summary and one JSON
line, ``carry-shadow-<head sha>`` (``would_carry``, ``carried``, ``rerun``, ``reason``, ``notes``, ``error``, ``run_id``, ``run_attempt``). It changes
nothing: it has no step output, nothing reads it, every job runs, and a failure in it (an exception, an unwritable file, a bad
argument) is a note and exit 0. With the switch on the real decision runs and the shadow does not.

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
#: The two ``pytest-gate`` steps (ci.yml) whose success on the previous head says the whole run was judged: the verdict over
#: every job's result, and the whole-run fan-in (DDL ratchet, storage-touch, shard collection). The fan-in is skipped whenever
#: the verdict step fails, so a ``success`` here means no shard, no lint group and no integration shard was red there.
VERIFY_STEP: str = "Verify the pytest suite or its legitimate skip"
WHOLE_RUN_STEP: str = "Whole-run gate (DDL/bytes fan-in, storage-touch fan-in, shard collection; every one evaluated)"
#: The job (ci.yml ``test-carry-changed``, not a required check) that runs the changelog readers, one check run per Python.
CHANGED_JOBS: tuple[str, ...] = tuple(f"pytest (carry: changelog readers, Python {py})" for py in PYTHONS_MAIN)
#: ci.yml's file name, for the workflow-run lookup that names this workflow's check suites.
WORKFLOW_FILE: str = "ci.yml"

#: Characters a shell word, a glob or a matrix cannot carry safely. A changed path or a reader with one is a full run.
_UNSAFE_PATH = re.compile(r"[\s'\"`$\\;&|<>*?()\[\]{}!~#%]")

RowsFor = Callable[[str], list[dict]]
GateSteps = Callable[[int], list[dict]]


class IncompleteCheckRuns(Exception):
    """The API said there are more check runs than it returned: a partial read must never decide a carry."""


def leg_name(python: str, shard: int) -> str:
    """The check-run name of one ``test`` matrix leg (ci.yml ``test`` job ``name:``)."""
    return f"pytest (Python {python}, shard {shard}/{SHARDS})"


def is_carry_path(path: str) -> bool:
    """A path whose change leaves a carried green result standing: a changelog, and nothing else."""
    p = path  # never stripped: " CHANGELOG.md" and a name ending in a newline are not the changelog
    if _UNSAFE_PATH.search(p):
        return False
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
        # No except: a file that cannot be read raises, and decide() turns that into a full run, never a silent skip.
        if "changelog" in p.read_text(encoding="utf-8", errors="replace").lower():
            out.append(p.relative_to(repo).as_posix())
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


def bases_from_artifacts(artifacts: Iterable[dict]) -> list[str]:
    """The tested-base shas named by a run's non-expired ``carry-base-<sha>`` artifacts (GET /actions/runs/{id}/artifacts)."""
    out = []
    for a in artifacts:
        m = re.fullmatch(r"carry-base-([0-9a-f]{40})", str(a.get("name", "")))
        if m and not a.get("expired"):
            out.append(m.group(1))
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


def decide(*, event: str, action: str, base_ref: str, tested_base: str, enabled: bool, head: str, before: str,
           rows_for: RowsFor, bases_for: Callable[[str], list[str]], changed_between: Callable[[str, str], "list[str] | None"],
           integration_affected: Callable[[list[str]], bool],
           readers_for: Callable[[], list[str]] = lambda: [],
           gate_steps_for: GateSteps = lambda _job_id: []) -> Decision:
    """What this push carries. Any doubt, an exception included, is :meth:`Decision.full`.

    ``gate_steps_for(job_id)`` returns the steps (``name``, ``conclusion``) of the previous head's ``pytest-gate`` job; the
    default returns none, so a caller that passes no reader gets a full run, never a carry.
    """
    if not enabled:
        return Decision.full("carry is off (NX_RELEASE_PR_CARRY is not 'on'): full run")
    if event != "pull_request" or action != "synchronize" or base_ref != "main":
        return Decision.full(f"not a synchronize of a pull request into main ({event}/{action}/{base_ref or 'no base'}): full run")
    if not before or before == ZERO_SHA or not head:
        return Decision.full(f"no usable previous head ({before!r}): full run")
    if not re.fullmatch(r"[0-9a-f]{40}", tested_base or "") or tested_base == ZERO_SHA:
        return Decision.full(f"this run recorded no tested base ({tested_base!r}): full run")
    try:
        return _decide(head, before, tested_base, rows_for, bases_for, changed_between, integration_affected, readers_for,
                       gate_steps_for)
    except Exception as exc:  # noqa: BLE001 - any failure to read the evidence answers "run everything"
        return Decision.full(f"could not read the evidence ({type(exc).__name__}: {exc}): full run")


def _decide(head: str, before: str, tested_base: str, rows_for: RowsFor, bases_for, changed_between, integration_affected,
            readers_for, gate_steps_for) -> Decision:
    raw = rows_for(before)
    if not raw:
        return Decision.full(f"no check runs of this workflow on the previous head {before[:12]}: full run")
    open_ = sorted(r.get("name", "?") for r in raw if r.get("status") != "completed")
    if open_:
        return Decision.full(f"previous head {before[:12]} still in progress ({', '.join(open_[:3])}): full run")
    latest = _latest(raw)
    bases = sorted(set(bases_for(before)))
    if bases != [tested_base]:
        return Decision.full(f"previous head {before[:12]} tested base {bases or 'unrecorded'}, this run tests {tested_base[:12]}: full run")

    paths = changed_between(before, head)
    if not paths:
        return Decision.full(f"no readable change list between {before[:12]} and {head[:12]}: full run")
    outside = [p for p in paths if not is_carry_path(p)]
    if outside:
        return Decision.full(f"{len(outside)} path(s) outside the changelog allowlist, e.g. {outside[0]}: full run")

    # Every changed-readers job of the previous push must have succeeded (not skipped: skipped is a cancel race too), so that
    # push's readers are proven.
    for name in CHANGED_JOBS:
        r = latest.get(name)
        if r is None or r.get("conclusion") != "success":
            return Decision.full(f"{name!r} was {(r or {}).get('conclusion') or 'absent'} on {before[:12]}: its readers are not proven, full run")
    units = _units(PYTHONS_MAIN)
    # The previous head's whole run must have been judged and passed. A carry skips the fan-in, so it cannot re-judge what the
    # previous head left unjudged: a gate that was cancelled, timed out, skipped or absent, or whose verdict or whole-run step
    # did not end success (a red shard skips the fan-in, so a failed unit never explains a failed gate), is a full run.
    gate = latest.get(GATE_NAME)
    if gate is None or gate.get("conclusion") != "success":
        return Decision.full(f"{GATE_NAME} was {(gate or {}).get('conclusion') or 'absent'} on {before[:12]}: "
                             "the previous run did not complete green, full run")
    if not gate.get("id"):
        return Decision.full(f"{GATE_NAME} check run of {before[:12]} has no id to read its steps by: full run")
    conclusions: dict[str, list[str | None]] = {}
    for st in gate_steps_for(int(gate["id"])):
        conclusions.setdefault(str(st.get("name", "")), []).append(st.get("conclusion"))
    for step in (VERIFY_STEP, WHOLE_RUN_STEP):
        got = conclusions.get(step)
        if not got or any(c != "success" for c in got):
            return Decision.full(f"{GATE_NAME} step {step.split(' (')[0]!r} was {'/'.join(map(str, got)) if got else 'absent'} on "
                                 f"{before[:12]}: the whole run was not judged green, full run")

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
    lines = ["### Release-PR carry (nexus-zzbtl.9, owner: release)", "", _flat(d.reason), ""]
    lines += [f"- {_flat(n)}" for n in d.notes] or ["- every job runs"]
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


def api_evidence(repository: str, token: str, workflow: str = WORKFLOW_FILE, api: str = "https://api.github.com") -> tuple[RowsFor, Callable[[str], list[str]]]:
    """``(rows_for, bases_for)`` for one commit: this workflow's check runs, and the bases its pull-request runs recorded."""
    cache: dict[str, list[dict]] = {}

    def runs(sha: str) -> list[dict]:
        if sha not in cache:
            q = urllib.parse.urlencode({"head_sha": sha, "event": "pull_request", "per_page": "100"})
            body = _get(api, token, f"/repos/{repository}/actions/workflows/{workflow}/runs?{q}")
            listed = body.get("workflow_runs") or []
            if len(listed) < body.get("total_count", len(listed)):
                raise IncompleteCheckRuns(f"read {len(listed)} of {body.get('total_count')} workflow runs of {sha[:12]}")
            cache[sha] = [r for r in listed if r.get("head_sha") == sha]
        return cache[sha]

    def rows_for(sha: str) -> list[dict]:
        suites = [r["check_suite_id"] for r in runs(sha) if r.get("check_suite_id")]
        if not suites:
            return []
        rows = collect_check_runs(lambda page: _get(api, token, f"/repos/{repository}/commits/{sha}/check-runs?per_page=100&page={page}"))
        return filter_check_runs(rows, suites)

    def bases_for(sha: str) -> list[str]:
        found: list[str] = []
        for r in runs(sha):
            body = _get(api, token, f"/repos/{repository}/actions/runs/{r['id']}/artifacts?per_page=100")
            arts = body.get("artifacts") or []
            if len(arts) < body.get("total_count", len(arts)):
                raise IncompleteCheckRuns(f"read {len(arts)} of {body.get('total_count')} artifacts of run {r['id']}")
            found += bases_from_artifacts(arts)
        return found
    return rows_for, bases_for


def api_gate_steps(repository: str, token: str, api: str = "https://api.github.com") -> GateSteps:
    """``gate_steps_for``: the steps of one Actions job. A check run of GitHub Actions has the job's id, so the gate's check run
    id names its job (``GET /actions/jobs/{id}``, one job, so nothing to page). The answer must be that job, named
    ``pytest-gate``; anything else raises, and a raise is a full run."""
    def steps_for(job_id: int) -> list[dict]:
        body = _get(api, token, f"/repos/{repository}/actions/jobs/{job_id}")
        if int(body.get("id") or 0) != job_id or body.get("name") != GATE_NAME:
            raise ValueError(f"job {job_id} is {body.get('name')!r} (id {body.get('id')}), not {GATE_NAME}")
        steps = body.get("steps")
        if not isinstance(steps, list):
            raise ValueError(f"job {job_id} lists no steps")
        return steps
    return steps_for


# --- running the readers, with a floor ---------------------------------------------------------------------

#: The marks whose tests another CI job owns and the default ``-m`` deselects: ``integration`` (the integration family, which a
#: carry may carry from the previous head only after it passed there) and ``lint`` (the lint family, which always reruns). A
#: reader file wholly made of these has no default-run test, so it is exempt from the per-file floor. ``slow`` and
#: ``quarantine`` are not exempt: no PR job runs them, so a file with only those would prove nothing, and none of the
#: 52 default-run-empty readers measured on 2026-12-15 is anything but integration or lint.
OWNED_MARKS: str = "integration or lint"


def _passed_by_file(junit: Path) -> dict[str, int]:
    """Passed test cases per file (junit_family=xunit1 puts ``file`` on every testcase)."""
    out: dict[str, int] = {}
    if not junit.is_file():
        return out
    for tc in ET.parse(junit).getroot().iter("testcase"):
        f = tc.get("file") or ""
        out.setdefault(f, 0)
        if not any(c.tag in ("skipped", "failure", "error") for c in tc):
            out[f] += 1
    return out


def _collected_by_file(files: list[str], cwd: Path, *extra: str) -> dict[str, int]:
    r = subprocess.run([sys.executable, "-m", "pytest", *files, "--collect-only", "-q", "-o", "addopts=", *extra],
                       cwd=cwd, capture_output=True, text=True)
    out: dict[str, int] = {}
    for line in r.stdout.splitlines():
        if "::" in line:
            f = line.split("::", 1)[0]
            out[f] = out.get(f, 0) + 1
    return out


def run_changed(files: list[str], cwd: Path, workers: int = 1) -> int:
    """Run the named files under the repo's default marker selection; every file must have run.

    Each file that exists must have at least one test that passed, or hold only integration- and lint-marked tests
    (:data:`OWNED_MARKS`). A file that no longer exists is not run; if every named file is gone there is nothing to run and
    the run passes. The floor is per file, not one pass across the census: 1 passed of ~5800 would prove nothing.
    """
    present = [f for f in files if (cwd / f).is_file()]
    if not present:
        sys.stdout.write("every named file was deleted: nothing to run\n")
        return 0
    junit = cwd / "carry-junit.xml"
    junit.unlink(missing_ok=True)
    cmd = [sys.executable, "-m", "pytest", *present, "-q", "--durations=25", "-o", "junit_family=xunit1", f"--junitxml={junit}"]
    if workers > 1:
        cmd += ["-n", str(workers)]
    rc = subprocess.run(cmd, cwd=cwd).returncode
    if rc not in (0, 5):
        return rc
    passed = _passed_by_file(junit)
    empty = [f for f in present if passed.get(f, 0) < 1]
    if empty:
        every = _collected_by_file(empty, cwd)
        owned = _collected_by_file(empty, cwd, "-m", OWNED_MARKS)
        empty = [f for f in empty if not (every.get(f, 0) > 0 and owned.get(f, 0) == every[f])]
    if empty:
        sys.stdout.write(f"::error::executed floor: {len(empty)} reader file(s) had no passing test and are not wholly "
                         f"integration- or lint-marked (pytest exit {rc}): {' '.join(empty[:20])}\n")
        return 1
    sys.stdout.write(f"executed floor: {sum(passed.values())} test(s) passed across {len(present)} file(s), every file ran\n")
    return 0


def main_run_changed(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="release_pr_carry.py run-changed")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    return run_changed(a.files, Path(a.repo), a.workers)


def _flat(text: str) -> str:
    """One line: a changed path in a reason or a note may hold a newline, and a line of stdout can be a workflow command."""
    return " ".join(str(text).split())


def _add_decision_args(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--repo", default=".")
    ap.add_argument("--event", required=True)
    ap.add_argument("--action", default="")
    ap.add_argument("--base-ref", default="")
    ap.add_argument("--tested-base", default="", help="first parent of the merge commit this run checked out")
    ap.add_argument("--head", default="")
    ap.add_argument("--before", default="")
    ap.add_argument("--workflow", default=WORKFLOW_FILE)
    ap.add_argument("--summary", default="", help="file to append the report to ($GITHUB_STEP_SUMMARY)")


def _decide_from_cli(a: argparse.Namespace, enabled: bool) -> Decision:
    repo = Path(a.repo)
    token, repository = os.environ.get("GH_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")

    def no_api(_sha: str):
        raise RuntimeError("no GH_TOKEN or GITHUB_REPOSITORY: cannot read the previous head's check runs")

    rows_for, bases_for = api_evidence(repository, token, a.workflow) if token and repository else (no_api, no_api)
    steps_for: GateSteps = api_gate_steps(repository, token) if token and repository else no_api
    return decide(event=a.event, action=a.action, base_ref=a.base_ref, tested_base=a.tested_base, enabled=enabled,
                  head=a.head, before=a.before, rows_for=rows_for, bases_for=bases_for,
                  changed_between=git_changed_between(repo), integration_affected=selector_integration_affected(repo),
                  readers_for=lambda: readers(repo), gate_steps_for=steps_for)


def shadow_record(a: argparse.Namespace, d: "Decision | None", error: str = "") -> dict:
    """What a shadow run writes to its JSON file: one flat record per release-PR run, so the results can be counted later."""
    return {"head": a.head, "before": a.before, "tested_base": a.tested_base, "switch": "off",
            "would_carry": bool(d and d.carry), "carried": list(d.carried) if d else [], "rerun": list(d.rerun) if d else [],
            "reason": _flat(d.reason) if d else "", "notes": [_flat(n) for n in d.notes] if d else [],
            "error": _flat(error), "run_id": _flat(os.environ.get("GITHUB_RUN_ID", "")),
            "run_attempt": _flat(os.environ.get("GITHUB_RUN_ATTEMPT", ""))}


def shadow_markdown(rec: dict) -> str:
    head = "would carry" if rec["would_carry"] else "would run everything"
    lines = ["### Release-PR carry, shadow mode (nexus-zzbtl.12; report only, owner: release)", "",
             f"The switch NX_RELEASE_PR_CARRY is off, so every job ran. On the evidence read now the carry {head}.", ""]
    if rec["error"]:
        lines += [f"Note: the shadow computation failed and recorded nothing: {rec['error']}", ""]
    else:
        lines += [f"reason: {rec['reason']}", f"carried: {len(rec['carried'])} unit(s)", f"rerun: {len(rec['rerun'])} unit(s)", ""]
        lines += [f"- {n}" for n in rec["notes"]]
    return "\n".join(lines) + "\n"


def main_shadow(argv: list[str]) -> int:
    """Report what the carry would do while its switch is off. It writes a JSON record and a summary and nothing a job reads.

    Every failure is a note: an exception in the computation, a file that cannot be written, a bad argument. The exit
    status is always 0, and ci.yml also runs the step with continue-on-error.
    """
    ap = argparse.ArgumentParser(prog="release_pr_carry.py shadow", exit_on_error=False)
    _add_decision_args(ap)
    ap.add_argument("--json", required=True, help="file to write the record to (uploaded as the artifact carry-shadow-<sha>)")
    try:
        a = ap.parse_args(argv)
    except (SystemExit, argparse.ArgumentError) as exc:
        sys.stdout.write(f"release-PR carry shadow: bad arguments, nothing recorded ({_flat(repr(exc))})\n")
        return 0
    d: Decision | None = None
    error = ""
    try:
        d = _decide_from_cli(a, enabled=True)
    except Exception as exc:  # noqa: BLE001 - a shadow is a report; its failure is a note
        error = f"{type(exc).__name__}: {exc}"
    rec = shadow_record(a, d, error)
    sys.stdout.write(f"release-PR carry shadow: {'would carry' if rec['would_carry'] else 'would run everything'}"
                     f"{' (' + rec['reason'] + ')' if rec['reason'] else ''}{' [error: ' + rec['error'] + ']' if error else ''}\n")
    for path, text in ((a.json, json.dumps(rec, sort_keys=True) + "\n"), (a.summary, shadow_markdown(rec))):
        if not path:
            continue
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(text)
        except OSError as exc:
            sys.stdout.write(f"release-PR carry shadow: could not write {path}: {_flat(str(exc))}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "run-changed":
        return main_run_changed(argv[1:])
    if argv and argv[0] == "shadow":
        return main_shadow(argv[1:])
    ap = argparse.ArgumentParser(prog="release_pr_carry.py")
    _add_decision_args(ap)
    ap.add_argument("--enabled", default="false", help="true only when the repository variable NX_RELEASE_PR_CARRY is on")
    ap.add_argument("--output", required=True, help="file to append the outputs to ($GITHUB_OUTPUT)")
    a = ap.parse_args(argv)
    d = _decide_from_cli(a, enabled=a.enabled.lower() == "true")
    sys.stdout.write(f"release-PR carry: {_flat(d.reason)}\n")
    for n in d.notes:
        sys.stdout.write(f"  {_flat(n)}\n")
    with open(a.output, "a", encoding="utf-8") as f:
        for k, v in render_outputs(d).items():
            f.write(f"{k}={v}\n")
    if a.summary:
        with open(a.summary, "a", encoding="utf-8") as f:
            f.write(summary_markdown(d))
    return 0


if __name__ == "__main__":
    sys.exit(main())
