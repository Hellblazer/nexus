# SPDX-License-Identifier: AGPL-3.0-or-later
"""Release-PR carry (scripts/release_pr_carry.py, nexus-zzbtl.9; owner: release).

A commit pushed to a release pull request (into main) that touches only test files and changelog files reruns the
jobs that failed on the previous head plus the changed test files; jobs that passed there are carried. Every doubt
answers a full run. The pure decision is driven here from check-run fixtures: no network, no git.
"""
from __future__ import annotations

import importlib.util
import json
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
PYS = ("3.12", "3.13")
LEGS = [carry.leg_name(py, s) for py in PYS for s in range(1, 7)]
LINT = [f"pytest (lint markers, group {g}/2)" for g in (1, 2)]
INTEG = [f"pytest (integration, affected, shard {s}/3)" for s in (1, 2, 3)] + ["integration release floor (all shards)"]
EVERYTHING = LEGS + LINT + INTEG
CHANGED = carry.CHANGED_JOB
_ids = iter(range(1, 10**6))


def row(name: str, conclusion: str | None = "success", status: str = "completed") -> dict:
    return {"id": next(_ids), "name": name, "status": status, "conclusion": conclusion}


def full_run(changed_job: str | None = "skipped", **overrides: str | None) -> list[dict]:
    """A finished run: every carry unit as given (green by default), the jobs that always run, the gate green.

    A carried unit and a real one look the same here, as on GitHub: a check run that concluded success.
    """
    rows = [row(n, overrides.get(n, "success")) for n in EVERYTHING]
    rows += [row("doc-only fast lane predicate"), row("service jar (pytest substrate)"), row("pytest-gate")]
    if changed_job is not None:
        rows.append(row(CHANGED, changed_job))
    return rows


class World:
    """Check-runs per sha and the paths each range changed."""

    def __init__(self, runs: dict[str, list[dict]], changed: dict[tuple[str, str], list[str] | None], integration: bool = False):
        self.runs, self.changed, self.integration = runs, changed, integration
        self.api_calls = 0

    def rows_for(self, sha: str) -> list[dict]:
        self.api_calls += 1
        return self.runs.get(sha, [])

    def changed_between(self, a: str, b: str) -> list[str] | None:
        return self.changed.get((a, b))

    def integration_affected(self, files: list[str]) -> bool:
        return self.integration


def decide(world: World, **kw):
    args = dict(event="pull_request", action="synchronize", base_ref="main", enabled=True, head=HEAD, before=B0)
    args.update(kw)
    return carry.decide(rows_for=world.rows_for, changed_between=world.changed_between,
                        integration_affected=world.integration_affected, **args)


def simple(paths: list[str], runs: list[dict] | None = None, **kw):
    w = World({B0: full_run() if runs is None else runs}, {(B0, HEAD): paths}, **kw)
    return decide(w), w


# --- pagination ---------------------------------------------------------------------------------------------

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


# --- the path allowlist -------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", [
    "tests/test_a.py", "tests/scripts/test_a.py", "tests/db/test_deep.py",
    "changelog/unreleased/nexus-1.md", "CHANGELOG.md", "conexus/CHANGELOG.md",
])
def test_allowlisted_paths(path: str):
    assert carry.is_carry_path(path)


@pytest.mark.parametrize("path", [
    "tests/conftest.py", "tests/scripts/conftest.py", "tests/_helper.py", "tests/db/_substrate.py",
    "tests/data.json", "tests/test_a.txt", "tests/test_dir/fixture.py", "changelog/unreleased/sub/x.md",
    "changelog/unreleased/x.txt", "docs/a.md", "src/nexus/a.py", ".github/workflows/ci.yml", "pyproject.toml",
    "conexus/PENDING_RELEASE.md", "scripts/x.py", "service/pom.xml",
])
def test_everything_else_is_not_allowlisted(path: str):
    assert not carry.is_carry_path(path)


# --- the decision -------------------------------------------------------------------------------------------

def test_a_changelog_only_commit_carries_every_unit():
    d, _ = simple(["changelog/unreleased/nexus-1.md", "CHANGELOG.md"])
    assert d.carry is True
    assert d.rerun == ()
    assert set(d.carried) == set(EVERYTHING) and len(d.carried) == 18
    assert d.changed_files == ()
    assert set(d.proof) == set(EVERYTHING)
    assert all(v["conclusion"] == "success" and v["sha"] == B0 for v in d.proof.values())


@pytest.mark.parametrize("path", ["tests/conftest.py", "tests/_helper.py", "src/nexus/cli.py", ".github/workflows/ci.yml",
                                  "service/pom.xml", "docs/a.md", "scripts/x.py", "pyproject.toml"])
def test_a_path_outside_the_allowlist_forces_a_full_run(path: str):
    d, _ = simple(["tests/test_a.py", path])
    assert d.carry is False and d.carried == () and d.proof == {} and d.changed_files == ()


def test_a_failed_shard_reruns_and_only_it():
    bad = carry.leg_name("3.12", 4)
    d, _ = simple(["changelog/unreleased/nexus-1.md"], full_run(**{bad: "failure"}))
    assert d.carry is True
    assert d.rerun == (bad,)
    assert bad not in d.carried and bad not in d.proof
    assert len(d.carried) == 17


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped", "neutral", "action_required"])
def test_only_success_carries(conclusion: str):
    bad = carry.leg_name("3.13", 2)
    d, _ = simple(["CHANGELOG.md"], full_run(**{bad: conclusion}))
    assert bad in d.rerun and bad not in d.proof


def test_a_failed_lint_group_reruns_the_whole_lint_family():
    d, _ = simple(["CHANGELOG.md"], full_run(**{LINT[1]: "failure"}))
    assert set(d.rerun) == set(LINT)
    assert not set(LINT) & set(d.carried)
    assert set(INTEG) <= set(d.carried) and len(d.carried) == 16


@pytest.mark.parametrize("bad", [INTEG[2], INTEG[3]], ids=["a shard", "the floor"])
def test_a_failed_integration_shard_or_floor_reruns_the_family(bad: str):
    d, _ = simple(["CHANGELOG.md"], full_run(**{bad: "failure"}))
    assert set(d.rerun) == set(INTEG)
    assert set(LINT) <= set(d.carried)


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


def test_a_failed_gate_that_no_unit_explains_forces_a_full_run():
    """pytest-gate runs the whole-run DDL fan-in only on a full run: a red there, with every unit green, must not be carried."""
    runs = [r for r in full_run() if r["name"] != "pytest-gate"] + [row("pytest-gate", "failure")]
    d, _ = simple(["CHANGELOG.md"], runs)
    assert d.carry is False and "pytest-gate" in d.reason


def test_a_failed_gate_that_a_failed_unit_explains_still_carries_the_rest():
    bad = carry.leg_name("3.12", 1)
    runs = [r for r in full_run(**{bad: "failure"}) if r["name"] != "pytest-gate"] + [row("pytest-gate", "failure")]
    d, _ = simple(["CHANGELOG.md"], runs)
    assert d.carry is True and d.rerun == (bad,)


def test_the_latest_check_run_of_a_name_wins():
    """A rerun adds a second check run of the same name: the later id is the verdict."""
    leg = carry.leg_name("3.12", 5)
    d, _ = simple(["CHANGELOG.md"], full_run() + [row(leg, "failure")])
    assert d.rerun == (leg,)
    d, _ = simple(["CHANGELOG.md"], [row(leg, "failure")] + full_run())
    assert d.rerun == ()


def test_changed_test_files_run_in_the_changed_job_and_make_lint_rerun_but_not_the_legs():
    d, _ = simple(["tests/test_a.py", "tests/scripts/test_b.py", "CHANGELOG.md"])
    assert d.carry is True
    assert d.changed_files == ("tests/scripts/test_b.py", "tests/test_a.py")
    assert set(LEGS) <= set(d.carried)
    assert set(d.rerun) == set(LINT)
    assert set(INTEG) <= set(d.carried)


def test_integration_reruns_when_the_selector_finds_an_affected_integration_file():
    d, _ = simple(["tests/test_a.py"], integration=True)
    assert d.carry is True and set(d.rerun) == set(LINT) | set(INTEG)


def test_a_deleted_test_file_is_allowed_but_is_not_run():
    w = World({B0: full_run()}, {(B0, HEAD): ["tests/test_gone.py"]})
    d = decide(w, exists=lambda p: False)
    assert d.carry is True and d.changed_files == ()


def test_no_changed_job_run_when_every_leg_reruns_anyway():
    runs = full_run(**{n: "failure" for n in LEGS})
    d, _ = simple(["tests/test_a.py"], runs)
    assert d.changed_files == (), "the legs that rerun run the changed files themselves"


def test_a_test_path_with_whitespace_forces_a_full_run():
    d, _ = simple(["tests/test a.py"])
    assert d.carry is False


# --- the previous push's changed-test run ------------------------------------------------------------------

@pytest.mark.parametrize("conclusion", ["success", "skipped"])
def test_a_green_or_skipped_changed_job_on_the_previous_head_allows_a_carry(conclusion: str):
    d, _ = simple(["CHANGELOG.md"], full_run(changed_job=conclusion))
    assert d.carry is True


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
def test_a_red_changed_job_on_the_previous_head_forces_a_full_run(conclusion: str):
    """Its files were never proven, and the next push's diff does not include them: carrying past it would lose the failure."""
    d, _ = simple(["CHANGELOG.md"], full_run(changed_job=conclusion))
    assert d.carry is False and "not proven" in d.reason


def test_a_previous_head_without_a_changed_job_forces_a_full_run():
    d, _ = simple(["CHANGELOG.md"], full_run(changed_job=None))
    assert d.carry is False


# --- a chain of carries: induction, no walk back -----------------------------------------------------------

def test_two_carries_in_a_row_stand_on_the_previous_carried_success():
    """H0 ran everything. H1 carried it all and ran its changed test file. H2's before is H1: H1's carried successes are the proof."""
    h0, h1, h2 = "0" * 40, "1" * 40, "2" * 40
    w = World({h1: full_run(changed_job="success")}, {(h1, h2): ["CHANGELOG.md", "tests/test_b.py"]})
    d = carry.decide(event="pull_request", action="synchronize", base_ref="main", enabled=True, head=h2, before=h1,
                     rows_for=w.rows_for, changed_between=w.changed_between, integration_affected=w.integration_affected)
    assert d.carry is True and set(d.carried) >= set(LEGS)
    assert {v["sha"] for v in d.proof.values()} == {h1}
    assert d.changed_files == ("tests/test_b.py",), "only the files of the last push: H1's own ran, and passed, in H1's run"
    assert w.api_calls == 1, "one read: the previous head, never an ancestor"
    assert h0 not in w.runs


def test_a_leg_rerun_on_the_previous_carry_and_green_is_carried_again():
    leg = carry.leg_name("3.12", 2)
    w = World({B0: full_run(changed_job="success")}, {(B0, HEAD): ["CHANGELOG.md"]})
    d = decide(w)
    assert leg in d.carried and d.rerun == ()


def test_a_chain_where_the_previous_carry_left_a_leg_red_reruns_it():
    bad = carry.leg_name("3.12", 6)
    d, _ = simple(["CHANGELOG.md"], full_run(changed_job="success", **{bad: "failure"}))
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
    d = carry.decide(event="pull_request", action="synchronize", base_ref="main", enabled=True, head=HEAD, before=B0,
                     rows_for=boom, changed_between=w.changed_between, integration_affected=w.integration_affected)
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
    assert json.loads(out["carry_units"]) == [] and json.loads(out["carry_proof"]) == {} and json.loads(out["carry_rerun"]) == []
    assert out["test_changed_files"] == ""


def test_a_carry_writes_what_each_unit_and_the_gate_read():
    leg1 = carry.leg_name("3.12", 1)
    d, _ = simple(["tests/test_a.py"], full_run(**{leg1: "failure"}))
    out = carry.render_outputs(d)
    assert out["carry"] == "true"
    units = json.loads(out["carry_units"])
    assert carry.leg_name("3.13", 6) in units and leg1 not in units
    assert out["test_changed_files"] == "tests/test_a.py"
    proof = json.loads(out["carry_proof"])
    assert proof[carry.leg_name("3.13", 6)]["conclusion"] == "success"
    assert all(set(v) >= {"sha", "conclusion", "id"} for v in proof.values())
    assert set(units) == set(proof)
    assert not any("\n" in v for v in out.values()), "a GITHUB_OUTPUT value must be one line"


def test_the_cli_is_off_by_default(tmp_path: Path):
    out = tmp_path / "out"
    rc = carry.main(["--repo", str(tmp_path), "--event", "pull_request", "--action", "synchronize", "--base-ref", "main",
                     "--head", HEAD, "--before", B0, "--output", str(out)])
    assert rc == 0
    assert "carry=false" in out.read_text().splitlines()


def test_the_cli_writes_a_full_run_when_off_and_a_report(tmp_path: Path):
    out, summary = tmp_path / "out", tmp_path / "summary"
    rc = carry.main(["--repo", str(tmp_path), "--event", "pull_request", "--action", "synchronize", "--base-ref", "main",
                     "--head", HEAD, "--before", B0, "--enabled", "false", "--output", str(out), "--summary", str(summary)])
    assert rc == 0
    lines = dict(line.split("=", 1) for line in out.read_text().splitlines())
    assert lines["carry"] == "false" and lines["carry_units"] == "[]"
    assert "carry" in summary.read_text().lower()


def test_the_cli_with_no_token_is_a_full_run_not_a_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    out = tmp_path / "out"
    rc = carry.main(["--repo", str(tmp_path), "--event", "pull_request", "--action", "synchronize", "--base-ref", "main",
                     "--head", HEAD, "--before", B0, "--enabled", "true", "--output", str(out)])
    assert rc == 0
    assert "carry=false" in out.read_text().splitlines()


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
