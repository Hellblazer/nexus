# SPDX-License-Identifier: AGPL-3.0-or-later
"""Release-PR carry (scripts/release_pr_carry.py, nexus-zzbtl.9; owner: release).

A commit pushed to a release pull request (into main) that changes only changelog files reruns the jobs that failed on the
previous head, the lint family and the changelog readers; jobs that passed there are carried. A tests/ path, or any other path,
is a full run. Every doubt answers a full run. The pure decision is driven here from check-run fixtures: no network, no git.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "release_pr_carry.py"

_spec = importlib.util.spec_from_file_location("release_pr_carry", SCRIPT)
carry = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
sys.modules["release_pr_carry"] = carry
_spec.loader.exec_module(carry)  # type: ignore[union-attr]

HEAD, B0, B1 = "h" * 40, "b" * 40, "c" * 40
BASE = "a" * 40
PYS = ("3.12", "3.13")
LEGS = [carry.leg_name(py, s) for py in PYS for s in range(1, 7)]
LINT = [f"pytest (lint markers, group {g}/2)" for g in (1, 2)]
INTEG = [f"pytest (integration, affected, shard {s}/3)" for s in (1, 2, 3)] + ["integration release floor (all shards)"]
CHANGED = list(carry.CHANGED_JOBS)
CARRIED_ALL = LEGS + INTEG
READERS = ("tests/test_engine_version.py", "tests/test_changelog_rls_lint.py")
CL = ["changelog/unreleased/nexus-1.md", "CHANGELOG.md"]
_ids = iter(range(1, 10**6))


def row(name: str, conclusion: str | None = "success", status: str = "completed", rid: int | None = None) -> dict:
    """A check run as the API returns it: ``pull_requests[].base`` is the PR's CURRENT base (the event's), whatever was tested."""
    prs = [{"number": 7, "base": {"ref": "main", "sha": BASE}, "head": {"ref": "release", "sha": B0}}]
    return {"id": rid if rid is not None else next(_ids), "name": name, "status": status, "conclusion": conclusion,
            "pull_requests": prs}


def artifacts_listing(*names: str, expired: bool = False) -> list[dict]:
    """``GET /actions/runs/{id}/artifacts`` ``artifacts`` as the API returns them."""
    return [{"id": 9000 + i, "node_id": f"MDg6QXJ0aWZhY3Q{i}", "name": n, "size_in_bytes": 41, "url": f"https://api.github.com/x/{i}",
             "archive_download_url": f"https://api.github.com/x/{i}/zip", "expired": expired, "created_at": "2026-12-15T10:00:00Z",
             "expires_at": "2027-01-14T10:00:00Z", "workflow_run": {"id": 55, "head_sha": B0}} for i, n in enumerate(names)]


GREEN_STEPS = [{"name": n, "conclusion": "success"} for n in
               ("Set up job", carry.VERIFY_STEP, "Check out the ratchet and its ceilings", carry.WHOLE_RUN_STEP, "Complete job")]
TESTED = [*artifacts_listing("ddl-report-shard-1", f"carry-base-{BASE}", "ddl-report-shard-2")]


def full_run(changed: str | None = "success", **overrides: str | None) -> list[dict]:
    """A finished run: every unit as given (green by default), the lint family, the changed jobs, the jobs that always run."""
    rows = [row(n, overrides.get(n, "success")) for n in CARRIED_ALL + LINT]
    rows += [row("doc-only fast lane predicate"), row("service jar (pytest substrate)"), row("pytest-gate")]
    if changed is not None:
        rows += [row(n, changed) for n in CHANGED]
    return rows


class World:
    """Check-runs per sha and the paths each range changed."""

    def __init__(self, runs: dict[str, list[dict]], changed: dict[tuple[str, str], list[str] | None], integration: bool = False,
                 artifacts: list[dict] | None = None, gate_steps: list[dict] | None = None):
        self.runs, self.changed, self.integration = runs, changed, integration
        self.artifacts = TESTED if artifacts is None else artifacts
        self.gate_steps = GREEN_STEPS if gate_steps is None else gate_steps
        self.api_calls = 0
        self.step_reads: list[int] = []

    def steps_for(self, job_id: int) -> list[dict]:
        self.api_calls += 1
        self.step_reads.append(job_id)
        return self.gate_steps

    def bases_for(self, sha: str) -> list[str]:
        self.api_calls += 1
        return carry.bases_from_artifacts(self.artifacts)

    def rows_for(self, sha: str) -> list[dict]:
        self.api_calls += 1
        return self.runs.get(sha, [])

    def changed_between(self, a: str, b: str) -> list[str] | None:
        return self.changed.get((a, b))

    def integration_affected(self, files: list[str]) -> bool:
        return self.integration


def decide(world: World, readers=lambda: list(READERS), **kw):
    args = dict(event="pull_request", action="synchronize", base_ref="main", tested_base=BASE, enabled=True, head=HEAD, before=B0)
    args.update(kw)
    return carry.decide(rows_for=world.rows_for, bases_for=world.bases_for, changed_between=world.changed_between,
                        integration_affected=world.integration_affected, readers_for=readers,
                        gate_steps_for=world.steps_for, **args)


def simple(paths: list[str], runs: list[dict] | None = None, **kw):
    w = World({B0: full_run() if runs is None else runs}, {(B0, HEAD): paths}, **kw)
    return decide(w), w


# --- pagination and the workflow filter --------------------------------------------------------------------

def _pager(rows: list[dict], page_size: int, total: int | None = None):
    def fetch(page: int) -> dict:
        lo = (page - 1) * page_size
        return {"total_count": len(rows) if total is None else total, "check_runs": rows[lo:lo + page_size]}
    return fetch


def test_check_runs_are_read_past_the_first_30_rows():
    rows = [row(f"job {i}") for i in range(75)]
    assert [r["name"] for r in carry.collect_check_runs(_pager(rows, 30))] == [r["name"] for r in rows]


def test_a_page_that_stops_short_of_total_count_is_an_error_not_a_partial_read():
    rows = [row(f"job {i}") for i in range(40)]
    with pytest.raises(carry.IncompleteCheckRuns):
        carry.collect_check_runs(_pager(rows, 30, total=90))


def test_a_pass_on_row_31_or_later_still_counts():
    rows = [row(f"filler {i}") for i in range(45)] + full_run()
    w = World({B0: carry.collect_check_runs(_pager(rows, 30))}, {(B0, HEAD): ["CHANGELOG.md"]})
    assert decide(w).carry is True


def _suite_row(name: str, suite: int, slug: str = "github-actions", conclusion: str = "success") -> dict:
    r = row(name, conclusion)
    r["app"] = {"slug": slug}
    r["check_suite"] = {"id": suite}
    return r


def test_only_check_runs_of_this_workflows_suites_count():
    mine = _suite_row("pytest (lint markers, group 1/2)", 100)
    other_workflow = _suite_row("pytest (lint markers, group 2/2)", 200)
    other_app = _suite_row("pytest-gate", 100, slug="some-other-app")
    kept = carry.filter_check_runs([mine, other_workflow, other_app], [100])
    assert kept == [mine]


def test_a_same_named_green_run_from_another_workflow_does_not_prove_a_unit():
    """The leg is red in this workflow; a green run of the same name from elsewhere must not hide that."""
    leg = LEGS[0]
    red_here = _suite_row(leg, 100, conclusion="failure")
    green_there = _suite_row(leg, 200)
    green_there["id"] = red_here["id"] + 50  # the newer id would win a name-only `_latest`
    runs = [r for r in full_run() if r["name"] != leg]
    kept = carry.filter_check_runs([red_here, green_there] + runs, [100])
    assert [r["conclusion"] for r in kept if r["name"] == leg] == ["failure"]


def test_the_api_side_asks_for_this_workflows_pull_request_runs_and_their_artifacts():
    calls: list[str] = []

    def fake_get(api: str, token: str, path: str) -> dict:
        calls.append(path)
        if "/actions/workflows/" in path:
            return {"workflow_runs": [{"id": 55, "head_sha": B0, "check_suite_id": 100}, {"id": 56, "head_sha": "x" * 40, "check_suite_id": 101}]}
        if "/artifacts" in path:
            return {"total_count": 2, "artifacts": artifacts_listing(f"carry-base-{BASE}", "ddl-report-shard-1")}
        return {"total_count": 2, "check_runs": [_suite_row("a", 100), _suite_row("b", 999)]}

    orig = carry._get
    carry._get = fake_get
    try:
        rows_for, bases_for = carry.api_evidence("o/r", "tok")
        rows, bases = rows_for(B0), bases_for(B0)
    finally:
        carry._get = orig
    assert [r["name"] for r in rows] == ["a"]
    assert bases == [BASE]
    assert "event=pull_request" in calls[0] and f"head_sha={B0}" in calls[0] and "ci.yml" in calls[0]
    assert any(c.startswith("/repos/o/r/actions/runs/55/artifacts") for c in calls) and not any("/runs/56/" in c for c in calls)


def test_a_workflow_run_listing_that_stops_short_of_total_count_is_an_error():
    """More than one page of runs for a head sha would hide a run's check suite or artifacts: never a partial read."""
    def fake_get(api: str, token: str, path: str) -> dict:
        if "/actions/workflows/" in path:
            return {"total_count": 130, "workflow_runs": [{"id": 55, "head_sha": B0, "check_suite_id": 100}]}
        # everything downstream of the run listing is complete, so only the run-listing guard can raise
        return {"total_count": 1, "check_runs": [_suite_row("a", 100)], "artifacts": artifacts_listing(f"carry-base-{BASE}")}

    orig = carry._get
    carry._get = fake_get
    try:
        rows_for, bases_for = carry.api_evidence("o/r", "tok")
        with pytest.raises(carry.IncompleteCheckRuns):
            rows_for(B0)
        with pytest.raises(carry.IncompleteCheckRuns):
            bases_for(B0)
    finally:
        carry._get = orig


def test_an_artifact_listing_that_stops_short_of_total_count_is_an_error():
    def fake_get(api: str, token: str, path: str) -> dict:
        if "/actions/workflows/" in path:
            return {"workflow_runs": [{"id": 55, "head_sha": B0, "check_suite_id": 100}]}
        return {"total_count": 120, "artifacts": artifacts_listing(f"carry-base-{BASE}")}

    orig = carry._get
    carry._get = fake_get
    try:
        with pytest.raises(carry.IncompleteCheckRuns):
            carry.api_evidence("o/r", "tok")[1](B0)
    finally:
        carry._get = orig


# --- the path allowlist -------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["changelog/unreleased/nexus-1.md", "CHANGELOG.md", "conexus/CHANGELOG.md"])
def test_allowlisted_paths(path: str):
    assert carry.is_carry_path(path)


@pytest.mark.parametrize("path", [
    "tests/test_a.py", "tests/scripts/test_a.py", "tests/db/test_deep.py",
    "tests/conftest.py", "tests/scripts/conftest.py", "tests/_helper.py", "tests/db/_substrate.py",
    "tests/data.json", "tests/test_a.txt", "tests/test_dir/fixture.py", "changelog/unreleased/sub/x.md",
    "changelog/unreleased/x.txt", "changelog/unreleased/.md", "docs/a.md", "src/nexus/a.py", ".github/workflows/ci.yml",
    "pyproject.toml", "conexus/PENDING_RELEASE.md", "scripts/x.py", "service/pom.xml", "README.md", "docs/CHANGELOG.md",
])
def test_everything_else_is_not_allowlisted(path: str):
    assert not carry.is_carry_path(path)


@pytest.mark.parametrize("path", [" CHANGELOG.md", "CHANGELOG.md ", "CHANGELOG.md\n", "\tconexus/CHANGELOG.md", "changelog/unreleased/x.md\n",
                                  " changelog/unreleased/x.md", "changelog/unreleased/x y.md", "changelog/unreleased/x\ny.md",
                                  "changelog/unreleased/x;y.md", "changelog/unreleased/$(x).md"])
def test_a_path_is_never_stripped_or_unsafe_before_the_allowlist_reads_it(path: str):
    """``git diff -z`` names a path exactly: a leading space or a trailing newline is part of its name, not the changelog."""
    assert not carry.is_carry_path(path)
    d, _ = simple(["CHANGELOG.md", path])
    _full(d)


# --- the decision -------------------------------------------------------------------------------------------

def test_a_changelog_only_commit_carries_every_leg_and_the_integration_family_and_reruns_lint():
    d, _ = simple(CL)
    assert d.carry is True
    assert set(d.carried) == set(CARRIED_ALL) and len(d.carried) == 16
    assert d.rerun == (), "lint is not a carried unit; it simply runs (it is never named in carry_units)"
    assert not set(LINT) & set(d.carried) and not set(LINT) & set(d.proof)
    assert d.changed_files == READERS
    assert set(d.proof) == set(CARRIED_ALL)
    assert all(v["conclusion"] == "success" and v["sha"] == B0 and v["id"] for v in d.proof.values())


@pytest.mark.parametrize("path", ["tests/test_a.py", "tests/scripts/test_b.py", "tests/conftest.py", "tests/_helper.py",
                                  "src/nexus/cli.py", ".github/workflows/ci.yml", "service/pom.xml", "docs/a.md",
                                  "scripts/x.py", "pyproject.toml"])
def test_a_path_outside_the_changelog_allowlist_forces_a_full_run(path: str):
    """A tests/ file included: a changed test file moves pytest-split's partition, so a failed leg's tests can land in a carried shard."""
    d, w = simple(["CHANGELOG.md", path])
    assert d.carry is False and d.carried == () and d.proof == {} and d.changed_files == ()
    assert "outside the changelog allowlist" in d.reason


def test_a_tests_only_push_is_a_full_run():
    d, _ = simple(["tests/test_a.py"])
    assert d.carry is False and d.proof == {}


def test_a_failed_shard_reruns_and_only_it():
    bad = carry.leg_name("3.12", 4)
    d, _ = simple(CL, full_run(**{bad: "failure"}))
    assert d.carry is True
    assert d.rerun == (bad,)
    assert bad not in d.carried and bad not in d.proof
    assert len(d.carried) == 15


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped", "neutral", "action_required"])
def test_only_success_carries(conclusion: str):
    bad = carry.leg_name("3.13", 2)
    d, _ = simple(["CHANGELOG.md"], full_run(**{bad: conclusion}))
    assert bad in d.rerun and bad not in d.proof


def test_a_red_lint_group_does_not_block_a_carry_because_lint_always_reruns():
    d, _ = simple(["CHANGELOG.md"], full_run(**{LINT[1]: "failure"}))
    assert d.carry is True and set(CARRIED_ALL) == set(d.carried)
    assert any("lint" in n for n in d.notes)


@pytest.mark.parametrize("bad", [INTEG[2], INTEG[3]], ids=["a shard", "the floor"])
def test_a_failed_integration_shard_or_floor_reruns_the_family(bad: str):
    d, _ = simple(["CHANGELOG.md"], full_run(**{bad: "failure"}))
    assert set(d.rerun) == set(INTEG)
    assert set(LEGS) <= set(d.carried)


def test_integration_reruns_when_the_selector_finds_an_affected_integration_file():
    d, _ = simple(["CHANGELOG.md"], integration=True)
    assert d.carry is True and set(d.rerun) == set(INTEG) and set(LEGS) == set(d.carried)


def test_the_previous_run_still_in_progress_forces_a_full_run():
    runs = full_run()
    runs[3] = row(LEGS[3], None, "in_progress")
    d, _ = simple(["CHANGELOG.md"], runs)
    assert d.carry is False and "in progress" in d.reason and d.carried == ()


def test_a_queued_job_counts_as_in_progress():
    d, _ = simple(["CHANGELOG.md"], full_run() + [row("plugin ledger gate", None, "queued")])
    assert d.carry is False


def test_no_check_runs_on_the_previous_head_forces_a_full_run():
    d, _ = simple(["CHANGELOG.md"], [])
    assert d.carry is False and "no check" in d.reason


def _with_gate(conclusion: str | None, **over: str | None) -> list[dict]:
    """A full green run whose pytest-gate check run concluded ``conclusion`` (None: no gate check run at all)."""
    runs = [r for r in full_run(**over) if r["name"] != "pytest-gate"]
    return runs if conclusion is None else runs + [row("pytest-gate", conclusion)]


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped", "neutral", "action_required", None])
def test_a_previous_gate_that_did_not_conclude_success_is_a_full_run(conclusion: str | None):
    """Every doubt is a full run: a carry skips the whole-run fan-in, so it must stand on a gate that judged the whole run."""
    d, w = simple(["CHANGELOG.md"], _with_gate(conclusion))
    _full(d)
    assert "pytest-gate" in d.reason and w.step_reads == [], "no step read is needed to refuse"


def test_a_failed_gate_is_a_full_run_even_when_a_failed_unit_would_explain_it():
    """A red shard skips the fan-in on that head: its whole-run checks were never judged, so a unit's failure explains nothing."""
    bad = carry.leg_name("3.12", 1)
    d, _ = simple(["CHANGELOG.md"], _with_gate("failure", **{bad: "failure"}))
    _full(d)


@pytest.mark.parametrize("step", [carry.VERIFY_STEP, carry.WHOLE_RUN_STEP])
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", None])
def test_a_previous_gate_whose_verdict_or_whole_run_step_was_not_success_is_a_full_run(step: str, conclusion: str | None):
    """A unit failed together with a whole-run step failed (the review's case): the gate step said success or not, and only
    success carries. ``skipped`` is what the fan-in reads on a head with a red shard."""
    steps = [{"name": s["name"], "conclusion": conclusion if s["name"] == step else s["conclusion"]} for s in GREEN_STEPS]
    d, _ = simple(["CHANGELOG.md"], gate_steps=steps)
    _full(d)
    assert step.split(" (")[0] in d.reason


@pytest.mark.parametrize("steps", [[], [{"name": "Set up job", "conclusion": "success"}],
                                   GREEN_STEPS + [{"name": carry.WHOLE_RUN_STEP, "conclusion": "failure"}]],
                         ids=["no steps", "neither gate step listed", "a second whole-run step that failed"])
def test_a_gate_with_no_proof_in_its_steps_is_a_full_run(steps: list[dict]):
    d, _ = simple(["CHANGELOG.md"], gate_steps=steps)
    _full(d)


def test_a_gate_whose_steps_cannot_be_read_is_a_full_run():
    w = World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]})

    def boom(job_id: int):
        raise OSError("HTTP 502")
    d = carry.decide(event="pull_request", action="synchronize", base_ref="main", tested_base=BASE, enabled=True, head=HEAD, before=B0,
                     rows_for=w.rows_for, bases_for=w.bases_for, changed_between=w.changed_between,
                     integration_affected=w.integration_affected, readers_for=lambda: list(READERS), gate_steps_for=boom)
    _full(d)
    assert "OSError" in d.reason


def test_a_caller_that_passes_no_gate_step_reader_never_carries():
    w = World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]})
    d = carry.decide(event="pull_request", action="synchronize", base_ref="main", tested_base=BASE, enabled=True, head=HEAD, before=B0,
                     rows_for=w.rows_for, bases_for=w.bases_for, changed_between=w.changed_between,
                     integration_affected=w.integration_affected, readers_for=lambda: list(READERS))
    _full(d)


def test_the_gate_steps_are_read_by_the_id_of_the_latest_gate_check_run():
    runs = [r for r in full_run() if r["name"] != "pytest-gate"] + [row("pytest-gate", "success", rid=77), row("pytest-gate", "failure", rid=70)]
    d, w = simple(["CHANGELOG.md"], runs)
    assert d.carry is True and w.step_reads == [77]


# --- the previous run was cut off part way (the 8.9.0 shape) ---------------------------------------------

def _cut_off_run(gate: str | None, in_progress: bool = False) -> list[dict]:
    """A changelog push 13 minutes into a run: the first legs had finished green, the rest and the integration family were
    cancelled, the changelog readers were green, and the gate was cancelled or skipped or red."""
    cancelled = {n: "cancelled" for n in LEGS[6:] + INTEG}
    runs = _with_gate(gate, **cancelled)
    if in_progress:
        runs = [r if r["name"] not in LEGS[6:] else row(r["name"], None, "in_progress") for r in runs]
    return runs


@pytest.mark.parametrize("gate", ["cancelled", "skipped", "failure", None])
@pytest.mark.parametrize("in_progress", [False, True], ids=["legs cancelled", "legs still running"])
def test_a_run_cut_off_part_way_is_never_carried(gate: str | None, in_progress: bool):
    """The previous run must have completed: legs that were cancelled or are still running prove nothing, and the six green
    legs of a cut-off run do not carry because the whole-run fan-in never judged them."""
    d, _ = simple(["changelog/unreleased/nexus-1.md", "CHANGELOG.md"], _cut_off_run(gate, in_progress))
    _full(d)
def test_the_latest_check_run_of_a_name_wins():
    """A rerun adds a second check run of the same name: the later id is the verdict."""
    leg = carry.leg_name("3.12", 5)
    d, _ = simple(["CHANGELOG.md"], full_run() + [row(leg, "failure")])
    assert d.rerun == (leg,)
    d, _ = simple(["CHANGELOG.md"], [row(leg, "failure")] + full_run())
    assert d.rerun == ()


# --- the changelog readers ---------------------------------------------------------------------------------

def test_the_readers_run_when_a_leg_is_carried_and_not_when_every_leg_reruns():
    d, _ = simple(["CHANGELOG.md"])
    assert d.changed_files == READERS
    d, _ = simple(["CHANGELOG.md"], full_run(**{n: "failure" for n in LEGS}))
    assert d.changed_files == (), "the legs that rerun run the readers themselves"


def test_an_empty_reader_census_is_a_full_run_not_a_vacuous_carry():
    d = decide(World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}), readers=lambda: [])
    assert d.carry is False and "census found no file" in d.reason


def test_a_reader_with_a_shell_metacharacter_is_a_full_run():
    d = decide(World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}), readers=lambda: ["tests/test_a b.py"])
    assert d.carry is False
    d = decide(World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}), readers=lambda: ["tests/test_[a].py"])
    assert d.carry is False


@pytest.mark.parametrize("ch", list(" '\"`$\\;&|<>*?()[]{}!~#%\t\n"))
def test_the_unsafe_path_set_covers_every_shell_and_glob_metacharacter(ch: str):
    assert carry._UNSAFE_PATH.search(f"tests/test_a{ch}b.py")


def _grep_census() -> list[str]:
    out = subprocess.run(["grep", "-rli", "changelog", "tests", "--include=test_*.py"], cwd=REPO_ROOT, capture_output=True,
                         text=True).stdout
    return sorted(out.split())


def test_the_reader_census_is_the_fixed_grep_and_holds_the_known_readers():
    got = carry.readers(REPO_ROOT)
    assert got == _grep_census(), "readers() and `grep -rli changelog tests --include='test_*.py'` are one census"
    assert len(got) >= 150, f"the census found {len(got)} files; a sweep that finds almost nothing is a failure"
    for known in ("tests/test_engine_version.py", "tests/test_bivz3_15_changelog_and_docs.py"):
        assert known in got
    assert [p for p in got if p.startswith("tests/test_changelog_") and p.endswith("_lint.py")], "the changelog lint tests"
    assert all(Path(REPO_ROOT / p).is_file() for p in got)


def test_the_reader_census_catches_a_path_built_indirectly(tmp_path: Path):
    t = tmp_path / "tests"
    t.mkdir()
    (t / "test_direct.py").write_text('p = "CHANGELOG.md"\n')
    (t / "test_split.py").write_text('root = Path(".")\nfragments = root / "changelog" / "unreleased"\n')
    (t / "test_upper.py").write_text('q = "ChangeLog"\n')
    (t / "test_helper.py").write_text("from tests._changelog import fragments\n")
    (t / "test_unrelated.py").write_text("def test_x():\n    assert 1\n")
    (t / "_changelog.py").write_text("# a helper, not collected\n")
    sub = t / "deep"
    sub.mkdir()
    (sub / "test_deep.py").write_text("name = 'conexus/CHANGELOG.md'\n")
    got = carry.readers(tmp_path)
    assert got == ["tests/deep/test_deep.py", "tests/test_direct.py", "tests/test_helper.py", "tests/test_split.py",
                   "tests/test_upper.py"]


def test_an_unreadable_test_file_is_a_full_run_not_a_silent_skip(tmp_path: Path):
    t = tmp_path / "tests"
    t.mkdir()
    (t / "test_ok.py").write_text("CHANGELOG.md\n")
    (t / "test_bad.py").write_bytes(b"x")
    (t / "test_bad.py").chmod(0)
    try:
        if (t / "test_bad.py").is_file() and not os.access(t / "test_bad.py", os.R_OK):
            with pytest.raises(OSError):
                carry.readers(tmp_path)
            d = decide(World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}), readers=lambda: carry.readers(tmp_path))
            assert d.carry is False and "could not read the evidence" in d.reason
        else:
            pytest.skip("running as a user that can read a mode-0 file")
    finally:
        (t / "test_bad.py").chmod(0o644)


# --- the previous push's changelog-readers run -------------------------------------------------------------

def test_a_green_changed_job_on_the_previous_head_allows_a_carry():
    d, _ = simple(["CHANGELOG.md"], full_run(changed="success"))
    assert d.carry is True


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped", "neutral", "action_required", None])
def test_anything_but_success_on_the_previous_head_forces_a_full_run(conclusion: str | None):
    """Skipped is a cancel race too: only a recorded success proves the readers ran."""
    d, _ = simple(["CHANGELOG.md"], full_run(changed=conclusion))
    assert d.carry is False and "not proven" in d.reason


@pytest.mark.parametrize("which", [0, 1])
def test_each_python_of_the_changed_job_must_be_green(which: int):
    runs = [r for r in full_run() if r["name"] != CHANGED[which]] + [row(CHANGED[which], "failure")]
    d, _ = simple(["CHANGELOG.md"], runs)
    assert d.carry is False


def test_a_previous_head_without_a_changed_job_forces_a_full_run():
    d, _ = simple(["CHANGELOG.md"], full_run(changed=None))
    assert d.carry is False and "absent" in d.reason


# --- the base: what the previous head's run tested, from its carry-base artifact --------------------------

def test_bases_come_from_non_expired_carry_base_artifacts_only():
    other = "9" * 40
    arts = artifacts_listing(f"carry-base-{BASE}", "ddl-report-shard-1", "carry-base-notasha", f"carry-base-{other}-x")
    assert carry.bases_from_artifacts(arts) == [BASE]
    assert carry.bases_from_artifacts(artifacts_listing(f"carry-base-{BASE}", expired=True)) == []


def test_a_previous_head_that_tested_the_same_base_carries():
    d, _ = simple(["CHANGELOG.md"])
    assert d.carry is True


@pytest.mark.parametrize("artifacts", [
    artifacts_listing(f"carry-base-{'9' * 40}"),
    artifacts_listing(f"carry-base-{BASE}", f"carry-base-{'9' * 40}"),
    artifacts_listing("ddl-report-shard-1"),
    artifacts_listing(f"carry-base-{BASE}", expired=True),
    [],
], ids=["moved base", "two bases", "no base artifact", "expired", "no artifacts"])
def test_a_previous_head_whose_tested_base_is_missing_or_different_is_a_full_run(artifacts: list[dict]):
    w = World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}, artifacts=artifacts)
    d = decide(w)
    assert d.carry is False and d.proof == {} and "base" in d.reason


def test_the_check_run_pull_request_base_is_not_evidence():
    """The API reports the PR's CURRENT base on an old run (a 2026-12-08 run names a 2026-12-15 base): a row that names the
    event's base proves nothing about what that run tested, so the artifact alone decides."""
    runs = full_run()
    assert all(r["pull_requests"][0]["base"]["sha"] == BASE for r in runs)
    d, _ = simple(["CHANGELOG.md"], runs, artifacts=artifacts_listing(f"carry-base-{'8' * 40}"))
    assert d.carry is False


@pytest.mark.parametrize("tested", ["", carry.ZERO_SHA, "abc", "Z" * 40])
def test_a_run_that_recorded_no_tested_base_is_a_full_run_and_reads_nothing(tested: str):
    w = World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]})
    d = decide(w, tested_base=tested)
    assert d.carry is False and w.api_calls == 0


def test_an_unreadable_artifact_listing_is_a_full_run():
    w = World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]})

    def boom(sha: str):
        raise OSError("HTTP 500")
    d = carry.decide(event="pull_request", action="synchronize", base_ref="main", tested_base=BASE, enabled=True, head=HEAD,
                     before=B0, rows_for=w.rows_for, bases_for=boom, changed_between=w.changed_between,
                     integration_affected=w.integration_affected, readers_for=lambda: list(READERS), gate_steps_for=w.steps_for)
    assert d.carry is False and "OSError" in d.reason


# --- a chain of carries: induction, no walk back -----------------------------------------------------------

def test_two_changelog_pushes_in_a_row_stand_on_the_previous_carried_success():
    """H0 ran everything. H1 carried it (changelog) and ran the readers. H2 (changelog) stands on H1's carried successes."""
    h0, h1, h2 = "0" * 40, "1" * 40, "2" * 40
    w = World({h1: full_run(changed="success")}, {(h1, h2): ["CHANGELOG.md", "changelog/unreleased/x.md"]})
    d = carry.decide(event="pull_request", action="synchronize", base_ref="main", tested_base=BASE, enabled=True, head=h2, before=h1,
                     rows_for=w.rows_for, bases_for=w.bases_for, changed_between=w.changed_between, integration_affected=w.integration_affected,
                     readers_for=lambda: list(READERS), gate_steps_for=w.steps_for)
    assert d.carry is True and set(d.carried) == set(CARRIED_ALL)
    assert {v["sha"] for v in d.proof.values()} == {h1}
    assert d.changed_files == READERS
    assert w.api_calls == 3, "its check runs, its tested base and its gate's steps, all of the previous head, never an ancestor"
    assert h0 not in w.runs


def test_a_leg_that_failed_and_was_rerun_green_is_carried_on_the_rerun():
    """The previous head holds two check runs of one leg: an older red and a newer green. The newer one is the proof, by id."""
    leg = carry.leg_name("3.12", 2)
    older, newer = 5_000_001, 5_000_009
    runs = [r for r in full_run() if r["name"] != leg] + [row(leg, "success", rid=newer), row(leg, "failure", rid=older)]
    d, _ = simple(["CHANGELOG.md"], runs)
    assert d.carry is True and leg in d.carried and d.rerun == ()
    assert d.proof[leg]["id"] == newer and d.proof[leg]["sha"] == B0


def test_a_chain_where_the_previous_carry_left_a_leg_red_reruns_it():
    bad = carry.leg_name("3.12", 6)
    d, _ = simple(["CHANGELOG.md"], full_run(changed="success", **{bad: "failure"}))
    assert d.rerun == (bad,) and bad not in d.carried


# --- every other way to a full run -------------------------------------------------------------------------

def _full(d) -> None:
    assert d.carry is False and d.carried == () and d.proof == {} and d.rerun == () and d.changed_files == ()


def test_carry_is_off_unless_switched_on():
    w = World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]})
    d = decide(w, enabled=False)
    _full(d)
    assert w.api_calls == 0, "a switched-off carry must not even read the API"


@pytest.mark.parametrize("kw", [
    {"event": "push"}, {"event": "workflow_dispatch"}, {"action": "opened"}, {"action": "reopened"},
    {"action": "edited"}, {"base_ref": "develop"}, {"base_ref": ""},
])
def test_only_a_synchronize_into_main_can_carry(kw: dict):
    w = World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]})
    _full(decide(w, **kw))
    assert w.api_calls == 0


@pytest.mark.parametrize("before", ["", carry.ZERO_SHA])
def test_an_unusable_before_sha_is_a_full_run(before: str):
    w = World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]})
    _full(decide(w, before=before))


def test_an_api_failure_is_a_full_run():
    def boom(sha: str):
        raise OSError("HTTP 502")
    w = World({}, {(B0, HEAD): ["CHANGELOG.md"]})
    d = carry.decide(event="pull_request", action="synchronize", base_ref="main", tested_base=BASE, enabled=True, head=HEAD, before=B0,
                     rows_for=boom, bases_for=w.bases_for, changed_between=w.changed_between, integration_affected=w.integration_affected,
                     gate_steps_for=w.steps_for)
    _full(d)
    assert "OSError" in d.reason


def test_an_unreadable_diff_is_a_full_run():
    _full(decide(World({B0: full_run()}, {(B0, HEAD): None})))


def test_an_empty_diff_is_a_full_run():
    _full(decide(World({B0: full_run()}, {(B0, HEAD): []})))


# --- the outputs --------------------------------------------------------------------------------------------

def test_a_full_run_writes_the_neutral_outputs():
    out = carry.render_outputs(carry.Decision.full("because"))
    assert out["carry"] == "false"
    assert json.loads(out["carry_units"]) == [] and json.loads(out["carry_proof"]) == {}
    assert out["test_changed_files"] == ""
    assert "carry_rerun" not in out


def test_a_carry_writes_what_each_unit_and_the_gate_read():
    leg1 = carry.leg_name("3.12", 1)
    d, _ = simple(["CHANGELOG.md"], full_run(**{leg1: "failure"}))
    out = carry.render_outputs(d)
    assert out["carry"] == "true"
    units = json.loads(out["carry_units"])
    assert carry.leg_name("3.13", 6) in units and leg1 not in units
    assert out["test_changed_files"] == " ".join(READERS)
    proof = json.loads(out["carry_proof"])
    assert proof[carry.leg_name("3.13", 6)]["conclusion"] == "success"
    assert all(set(v) >= {"sha", "conclusion", "id"} for v in proof.values())
    assert set(units) == set(proof)
    assert set(out) == {"carry", "carry_reason", "carry_proof", "carry_units", "test_changed_files"}
    assert not any("\n" in v for v in out.values()), "a GITHUB_OUTPUT value must be one line"


def _wire_cli_evidence(monkeypatch: pytest.MonkeyPatch, world: World, readers_=lambda repo: list(READERS)) -> None:
    """Make the CLI read ``world`` where it would read the API and git: evidence that carries when the switch is on."""
    monkeypatch.setenv("GH_TOKEN", "tok")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(carry, "api_evidence", lambda repository, token, workflow=carry.WORKFLOW_FILE: (world.rows_for, world.bases_for))
    monkeypatch.setattr(carry, "api_gate_steps", lambda repository, token: world.steps_for)
    monkeypatch.setattr(carry, "git_changed_between", lambda repo: world.changed_between)
    monkeypatch.setattr(carry, "selector_integration_affected", lambda repo: world.integration_affected)
    monkeypatch.setattr(carry, "readers", readers_)


def _cli(tmp_path: Path, *extra: str) -> tuple[int, dict[str, str]]:
    out = tmp_path / "out"
    out.write_text("")
    rc = carry.main(["--repo", str(tmp_path), "--event", "pull_request", "--action", "synchronize", "--base-ref", "main",
                     "--tested-base", BASE, "--head", HEAD, "--before", B0, "--output", str(out), *extra])
    return rc, dict(line.split("=", 1) for line in out.read_text().splitlines())


def test_the_cli_is_off_by_default_even_on_evidence_that_would_carry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """With no --enabled the CLI must answer a full run on evidence that carries when ``--enabled true`` is given."""
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}))
    rc, off = _cli(tmp_path)
    assert rc == 0 and off["carry"] == "false" and off["carry_units"] == "[]"
    rc, on = _cli(tmp_path, "--enabled", "true")
    assert on["carry"] == "true" and len(json.loads(on["carry_units"])) == 16, "the same evidence carries when the switch is on"
    rc, still_off = _cli(tmp_path, "--enabled", "false")
    assert still_off["carry"] == "false"
    rc, other = _cli(tmp_path, "--enabled", "on")
    assert other["carry"] == "false", "only the string true switches it on; ci.yml passes true"


def test_the_cli_prints_one_line_per_reason_whatever_a_path_holds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """A changed path with a newline in it must not start a second stdout line (a line can be a workflow command)."""
    evil = "x\n::set-output name=carry::true"
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md", evil]}))
    summary = tmp_path / "summary"
    out = tmp_path / "out"
    rc = carry.main(["--repo", str(tmp_path), "--event", "pull_request", "--action", "synchronize", "--base-ref", "main",
                     "--tested-base", BASE, "--head", HEAD, "--before", B0, "--enabled", "true", "--output", str(out),
                     "--summary", str(summary)])
    assert rc == 0
    printed = capsys.readouterr().out
    assert all(not line.startswith("::") for line in printed.splitlines()), printed
    assert "::" in printed and "carry=false" in out.read_text()
    assert not any(line.startswith("::") for line in summary.read_text().splitlines())


def test_the_cli_writes_a_full_run_when_off_and_a_report(tmp_path: Path):
    out, summary = tmp_path / "out", tmp_path / "summary"
    rc = carry.main(["--repo", str(tmp_path), "--event", "pull_request", "--action", "synchronize", "--base-ref", "main",
                     "--tested-base", BASE, "--head", HEAD, "--before", B0, "--enabled", "false", "--output", str(out),
                     "--summary", str(summary)])
    assert rc == 0
    lines = dict(line.split("=", 1) for line in out.read_text().splitlines())
    assert lines["carry"] == "false" and lines["carry_units"] == "[]"
    assert "carry" in summary.read_text().lower()


def test_the_cli_with_no_token_is_a_full_run_not_a_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    out = tmp_path / "out"
    rc = carry.main(["--repo", str(tmp_path), "--event", "pull_request", "--action", "synchronize", "--base-ref", "main",
                     "--tested-base", BASE, "--head", HEAD, "--before", B0, "--enabled", "true", "--output", str(out)])
    assert rc == 0
    assert "carry=false" in out.read_text().splitlines()


# --- the gate's steps, from the jobs API ----------------------------------------------------------------------

def _job(job_id: int = 41, name: str = "pytest-gate", steps: object = None) -> dict:
    return {"id": job_id, "name": name, "steps": GREEN_STEPS if steps is None else steps}


def _steps_via(monkeypatch: pytest.MonkeyPatch, body: dict, job_id: int = 41):
    calls: list[str] = []
    monkeypatch.setattr(carry, "_get", lambda api, token, path: (calls.append(path), body)[1])
    return carry.api_gate_steps("o/r", "tok")(job_id), calls


def test_the_gate_steps_are_read_from_the_jobs_endpoint_by_the_check_run_id(monkeypatch: pytest.MonkeyPatch):
    steps, calls = _steps_via(monkeypatch, _job(41))
    assert [s["name"] for s in steps] == [s["name"] for s in GREEN_STEPS]
    assert calls == ["/repos/o/r/actions/jobs/41"]


@pytest.mark.parametrize("body", [_job(99), _job(41, name="some other job"), {"id": 41, "name": "pytest-gate"},
                                  {"id": 41, "name": "pytest-gate", "steps": "x"}],
                         ids=["another job id", "another job name", "no steps", "steps not a list"])
def test_a_jobs_answer_that_is_not_the_gate_job_raises_so_the_decision_is_a_full_run(monkeypatch: pytest.MonkeyPatch, body: dict):
    with pytest.raises(ValueError):
        _steps_via(monkeypatch, body)


# --- shadow mode: what the carry would do while its switch is off ------------------------------------------

def _shadow(tmp_path: Path, *extra: str) -> tuple[int, dict | None, str]:
    rec, summary = tmp_path / "shadow.json", tmp_path / "summary.md"
    rc = carry.main(["shadow", "--repo", str(tmp_path), "--event", "pull_request", "--action", "synchronize", "--base-ref", "main",
                     "--tested-base", BASE, "--head", HEAD, "--before", B0, "--json", str(rec), "--summary", str(summary), *extra])
    return rc, (json.loads(rec.read_text()) if rec.exists() else None), (summary.read_text() if summary.exists() else "")


def test_shadow_records_would_carry_on_evidence_that_carries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}))
    rc, rec, summary = _shadow(tmp_path)
    assert rc == 0 and rec is not None
    assert rec["would_carry"] is True and len(rec["carried"]) == 16 and rec["rerun"] == [] and rec["error"] == ""
    assert rec["head"] == HEAD and rec["before"] == B0 and rec["switch"] == "off" and rec["reason"].startswith("carry from ")
    assert "would carry" in summary and "shadow" in summary.lower()
    assert list(tmp_path.glob("*")) and not (tmp_path / "out").exists(), "no GITHUB_OUTPUT: nothing a job could read"


def test_shadow_records_would_run_everything_with_the_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md", "src/nexus/a.py"]}))
    rc, rec, summary = _shadow(tmp_path)
    assert rc == 0 and rec["would_carry"] is False and rec["carried"] == []
    assert "outside the changelog allowlist" in rec["reason"] and "would run everything" in summary


def test_shadow_ignores_the_switch_and_does_not_need_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The record is the answer the carry would give: it computes with the switch forced on, whatever ci.yml passes."""
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}))
    _, rec, _ = _shadow(tmp_path, "--workflow", "ci.yml")
    assert rec["would_carry"] is True


def test_a_shadow_that_fails_is_a_note_never_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _wire_cli_evidence(monkeypatch, World({}, {}))

    def boom(*a, **k):
        raise RuntimeError("the evidence reader blew up")
    monkeypatch.setattr(carry, "_decide_from_cli", boom)
    rc, rec, summary = _shadow(tmp_path)
    assert rc == 0 and rec["would_carry"] is False and "RuntimeError" in rec["error"]
    assert "failed" in summary and "recorded nothing" in summary


def test_a_shadow_with_no_token_records_a_full_run_not_a_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    rc, rec, _ = _shadow(tmp_path)
    assert rc == 0 and rec["would_carry"] is False


def test_a_shadow_that_cannot_write_its_files_exits_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}))
    missing = tmp_path / "no-such-dir" / "x.json"
    rc = carry.main(["shadow", "--repo", str(tmp_path), "--event", "pull_request", "--head", HEAD, "--before", B0,
                     "--tested-base", BASE, "--json", str(missing), "--summary", str(missing)])
    assert rc == 0 and "could not write" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["shadow"], ["shadow", "--bogus"], ["shadow", "--event"]])
def test_a_shadow_with_bad_arguments_exits_zero(argv: list[str]):
    assert carry.main(argv) == 0


def test_a_shadow_record_is_one_flat_line_whatever_a_path_holds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md", "x\n::error::bad"]}))
    rc, rec, summary = _shadow(tmp_path)
    assert len((tmp_path / "shadow.json").read_text().splitlines()) == 1
    assert not any(line.startswith("::") for line in summary.splitlines())


# --- the git side, against a real repository ---------------------------------------------------------------

def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def test_git_helper_reads_the_range_and_refuses_an_unknown_sha(tmp_path: Path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    shas = []
    for path in ("README.md", "tests/test_a.py", "CHANGELOG.md"):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(path)
        _git(repo, "add", path)
        _git(repo, "commit", "-q", "-m", path)
        shas.append(_git(repo, "rev-parse", "HEAD"))
    changed = carry.git_changed_between(repo)
    assert changed(shas[0], shas[2]) == ["CHANGELOG.md", "tests/test_a.py"]
    assert changed(shas[0], "f" * 40) is None
    assert changed(carry.ZERO_SHA, shas[2]) is None


# --- the executed floor of the changelog-readers run: per file ---------------------------------------------

def _project(tmp_path: Path, files: dict[str, str]) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\naddopts = "-m \'not integration and not lint\'"\nmarkers = ["integration: x", "lint: y", "slow: z"]\n')
    for rel, body in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    return tmp_path


OK = "def test_a():\n    assert True\n"
SKIP = "import pytest\n\n@pytest.mark.skip(reason='x')\ndef test_a():\n    pass\n"


def _marked(mark: str) -> str:
    return f"import pytest\n\n@pytest.mark.{mark}\ndef test_a():\n    assert True\n"


def test_the_floor_passes_files_that_each_ran(tmp_path: Path):
    root = _project(tmp_path, {"tests/test_ok.py": OK, "tests/test_ok2.py": OK})
    assert carry.run_changed(["tests/test_ok.py", "tests/test_ok2.py"], root) == 0


def test_the_floor_fails_a_file_whose_tests_all_skip_even_when_other_files_pass(tmp_path: Path):
    """One pass across the census is not a floor: each file must have a passing test."""
    root = _project(tmp_path, {"tests/test_ok.py": OK, "tests/test_skip.py": SKIP})
    assert carry.run_changed(["tests/test_ok.py", "tests/test_skip.py"], root) == 1


def test_the_floor_fails_a_file_that_collects_no_test(tmp_path: Path):
    root = _project(tmp_path, {"tests/test_ok.py": OK, "tests/test_none.py": "x = 1\n"})
    assert carry.run_changed(["tests/test_ok.py", "tests/test_none.py"], root) == 1


def test_a_red_test_fails_whatever_else_passes(tmp_path: Path):
    root = _project(tmp_path, {"tests/test_ok.py": OK, "tests/test_bad.py": "def test_b():\n    assert False\n"})
    assert carry.run_changed(["tests/test_ok.py", "tests/test_bad.py"], root) != 0


def test_a_file_with_one_passing_and_one_failing_test_fails(tmp_path: Path):
    """The file has a passing test, so the per-file floor alone would pass it: only pytest's own exit code catches the red one."""
    body = "def test_pass():\n    assert True\n\ndef test_fail():\n    assert False\n"
    root = _project(tmp_path, {"tests/test_mixed_result.py": body})
    assert carry.run_changed(["tests/test_mixed_result.py"], root) == 1


@pytest.mark.parametrize("mark", ["integration", "lint"])
def test_a_file_wholly_integration_or_lint_marked_is_exempt(tmp_path: Path, mark: str):
    """Those tests belong to the integration family and the lint family, which have their own jobs."""
    root = _project(tmp_path, {"tests/test_ok.py": OK, "tests/test_owned.py": _marked(mark)})
    assert carry.run_changed(["tests/test_ok.py", "tests/test_owned.py"], root) == 0
    assert carry.run_changed(["tests/test_owned.py"], root) == 0, "pytest exit 5 with only owned files is not a failure"


def test_a_file_that_is_only_partly_owned_still_needs_a_pass(tmp_path: Path):
    body = "import pytest\n\n@pytest.mark.integration\ndef test_a():\n    pass\n\n@pytest.mark.skip\ndef test_b():\n    pass\n"
    root = _project(tmp_path, {"tests/test_mixed.py": body})
    assert carry.run_changed(["tests/test_mixed.py"], root) == 1


def test_a_slow_marked_file_is_not_exempt(tmp_path: Path):
    """No PR job runs slow tests, so a file of only those proves nothing here."""
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\naddopts = "-m \'not slow\'"\nmarkers = ["integration: x", "lint: y", "slow: z"]\n')
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_slow.py").write_text(_marked("slow"))
    assert carry.run_changed(["tests/test_slow.py"], tmp_path) == 1


def test_a_deleted_file_is_not_run_and_only_deleted_files_pass(tmp_path: Path):
    root = _project(tmp_path, {"tests/test_ok.py": OK})
    assert carry.run_changed(["tests/test_gone.py"], root) == 0
    assert carry.run_changed(["tests/test_gone.py", "tests/test_ok.py"], root) == 0


def test_workers_run_the_same_floor(tmp_path: Path):
    root = _project(tmp_path, {"tests/test_ok.py": OK, "tests/test_skip.py": SKIP})
    assert carry.run_changed(["tests/test_ok.py", "tests/test_skip.py"], root, workers=2) == 1
    assert carry.run_changed(["tests/test_ok.py"], root, workers=2) == 0


def test_the_run_changed_subcommand_is_wired(tmp_path: Path):
    root = _project(tmp_path, {"tests/test_ok.py": OK})
    assert carry.main(["run-changed", "--repo", str(root), "tests/test_ok.py"]) == 0
    assert carry.main(["run-changed", "--repo", str(root), "tests/test_ok.py", "tests/test_missing.py"]) == 0
