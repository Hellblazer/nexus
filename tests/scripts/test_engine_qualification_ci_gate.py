# SPDX-License-Identifier: AGPL-3.0-or-later
"""The release workflow record a qualification checks against (RDR-272, nexus-qouqu.1.21).

A held tag's workflow stops its promote-release job at the absent manifest.json; publication is a rerun
of that job (docs/engine-qualifications/README.md, Candidate archives). So the one push run of the release
workflow in a held record is accepted only as that stop left it: completed with conclusion failure, its one
promote-release job failed, every build, sign and smoke job succeeded, and nothing skipped but the rehearsal jobs and the
bundle canary. Any other run in the record, and every run of an ordinary tag, must have succeeded at the
commit.
"""
from __future__ import annotations

import pytest

import engine_qualification as eq
import engine_qualification_evidence as contents

COMMIT = "72e811e41181ea7eb40e0e31f8727ed67b8d7f5c"
HELD = "engine-service-v1.0.5"
ORDINARY = "engine-service-v1.0.4"
PAIRS = ("17.12/0.8.7", "17.12/1.0.0", "19.0/1.0.0")
ARCHES = ("linux-amd64", "linux-arm64", "mac-arm64", "windows-x64")
PROMOTE = "Promote GitHub Release (all assets present, engine-service-v* tag only)"

# The jobs of run 52976573248 as the release workflow named them.
RELEASE_PATH = ".github/workflows/engine-service-release.yml"
ENGINE = (
    "Build + smoke + publish native nexus-service (linux-amd64)",
    "Build + smoke + publish native nexus-service (linux-arm64)",
    "Build + smoke + publish native nexus-service (mac-arm64)",
    "Build + smoke + sign + publish engine (windows-x64)",
)
BUNDLES = tuple(f"Build + sign + publish PG bundle {p} ({a})" for a in ARCHES for p in PAIRS)
SMOKES = (
    "Smoke the mac-arm64 binary (hellmini)",
    "Smoke the native data-move boot (linux-amd64)",
    "Smoke the native data-move boot (linux-arm64)",
)
OTHER_SUCCESS = (
    "jOOQ codegen (linux, Docker)",
    "Create GitHub Release (engine-service-v* tag only)",
)
SKIPPED = (
    "rehearse-held-windows",
    "rehearse-held",
    "held-result",
    "Engine bundle canary (after the release is promoted)",
)


def _run(*, promote: str = "failure", drop=(), skip=(), fail=(), commit: str = COMMIT, branch: str = HELD,
         status: str = "completed", event: str = "push") -> dict:
    jobs = [{"name": n, "conclusion": "success"} for n in ENGINE + BUNDLES + SMOKES + OTHER_SUCCESS
            if n not in (*drop, *skip, *fail)]
    jobs += [{"name": n, "conclusion": "skipped"} for n in SKIPPED]
    jobs += [{"name": n, "conclusion": "skipped"} for n in skip]
    jobs += [{"name": n, "conclusion": "failure"} for n in fail]
    jobs.append({"name": PROMOTE, "conclusion": promote})
    return {"name": "Engine Service Native Release", "path": RELEASE_PATH, "event": event, "head_sha": commit,
            "head_branch": branch, "status": status, "conclusion": "failure", "jobs": jobs}


def _other(*, name: str = "Service CI", path: str = ".github/workflows/service-ci.yml", conclusion: str = "success",
           commit: str = COMMIT, event: str = "push") -> dict:
    """A run a record carries beside the release run, as the v1.0.4 record did."""
    return {"name": name, "path": path, "event": event, "head_sha": commit, "head_branch": "develop",
            "status": "completed", "conclusion": conclusion, "jobs": [{"name": "test", "conclusion": conclusion}]}


def _ordinary(*, conclusion: str = "success", commit: str = COMMIT) -> dict:
    return {"name": "Engine Service Native Release", "path": RELEASE_PATH, "event": "push", "head_sha": commit,
            "head_branch": ORDINARY, "status": "completed", "conclusion": conclusion,
            "jobs": [{"name": "jOOQ codegen (linux, Docker)", "conclusion": "success"},
                     {"name": PROMOTE, "conclusion": conclusion}]}


def _held(*runs: dict) -> list[str]:
    return contents.ci_problems(list(runs), COMMIT, HELD, held=True)


# ── which rule applies ──────────────────────────────────────────────────────


def test_a_listed_tag_is_held_and_an_unlisted_tag_is_not() -> None:
    assert eq.candidate(HELD) is True
    assert eq.candidate(ORDINARY) is False


# ── held rule: accepted runs ────────────────────────────────────────────────


def test_the_real_run_shape_is_accepted() -> None:
    """Run 52976573248: promote-release failed, the rehearsal jobs and the canary skipped, all else green."""
    assert _held(_run()) == []


@pytest.mark.parametrize("other", [
    _other(),
    _other(name="CI", path=".github/workflows/ci.yml"),
    # A green dispatch of the release workflow is not the tag's push run.
    _other(name="Engine Service Native Release", path=RELEASE_PATH, event="workflow_dispatch"),
], ids=["service-ci", "ci", "release-dispatch"])
def test_a_green_run_beside_the_release_run_is_accepted(other: dict) -> None:
    assert _held(_run(), other) == []


# ── held rule: the release run ──────────────────────────────────────────────


def test_a_held_record_without_a_release_push_run_is_refused() -> None:
    assert any("push run" in p for p in _held(_other()))


def test_a_held_record_with_two_release_push_runs_is_refused() -> None:
    assert any("push run" in p for p in _held(_run(), _run()))


@pytest.mark.parametrize("status", ["in_progress", "queued"])
def test_a_held_run_that_has_not_completed_is_refused(status: str) -> None:
    assert any(status in p for p in _held(_run(status=status)))


@pytest.mark.parametrize("conclusion", ["cancelled", "success", "timed_out", None])
def test_a_held_run_that_did_not_conclude_failure_is_refused(conclusion: str | None) -> None:
    """Its jobs read as the documented stop; the run itself did not."""
    run = _run()
    run["conclusion"] = conclusion
    assert _held(run) == [f"the held run concluded {conclusion}, not failure"]


def test_a_held_run_with_no_promote_job_is_refused() -> None:
    run = _run()
    run["jobs"] = [job for job in run["jobs"] if job["name"] != PROMOTE]
    assert any("promote" in p for p in _held(run))


def test_a_held_run_with_two_promote_jobs_is_refused() -> None:
    run = _run()
    run["jobs"].append({"name": PROMOTE, "conclusion": "failure"})
    assert any("promote" in p for p in _held(run))


@pytest.mark.parametrize("promote", ["success", "skipped", "cancelled"])
def test_a_held_run_whose_promote_job_did_not_fail_is_refused(promote: str) -> None:
    assert any("promote" in p and promote in p for p in _held(_run(promote=promote)))


@pytest.mark.parametrize("name", SMOKES + (BUNDLES[-1], ENGINE[0]))
def test_a_held_run_missing_a_build_or_smoke_job_is_refused(name: str) -> None:
    assert any("required" in p and name in p for p in _held(_run(drop=(name,))))


@pytest.mark.parametrize("name", SMOKES + (BUNDLES[-1], ENGINE[0]))
def test_a_held_run_with_a_build_or_smoke_job_skipped_is_refused(name: str) -> None:
    assert any("required" in p and name in p for p in _held(_run(skip=(name,))))


@pytest.mark.parametrize("name", [
    "Smoke a new platform (linux-riscv64)",
    "Build + sign + publish PG bundle ${{ matrix.variant }} (freebsd-amd64)",
])
def test_a_held_run_with_an_unknown_skipped_job_is_refused(name: str) -> None:
    assert any(name in p for p in _held(_run(skip=(name,))))


def test_a_held_run_with_a_second_failing_job_is_refused() -> None:
    name = "Create GitHub Release (engine-service-v* tag only)"
    assert any(name in p for p in _held(_run(fail=(name,))))


def test_a_held_run_at_another_commit_is_refused() -> None:
    assert _held(_run(commit="a" * 40))


def test_a_held_run_on_another_branch_is_refused() -> None:
    assert _held(_run(branch="develop"))


def test_a_held_record_without_jobs_is_refused() -> None:
    run = _run()
    del run["jobs"]
    assert _held(run)


# ── held rule: the other runs in the record ─────────────────────────────────


@pytest.mark.parametrize("other", [_other(conclusion="failure"), _other(commit="a" * 40)],
                         ids=["failed", "another-commit"])
def test_another_run_that_is_not_green_at_the_commit_is_refused(other: dict) -> None:
    assert any("Service CI" in p for p in _held(_run(), other))


# ── ordinary rule is unchanged ──────────────────────────────────────────────


def test_an_ordinary_green_run_is_accepted() -> None:
    assert contents.ci_problems([_ordinary()], COMMIT, ORDINARY, held=False) == []


def test_an_ordinary_run_with_a_failed_promote_is_refused() -> None:
    assert contents.ci_problems([_ordinary(conclusion="failure")], COMMIT, ORDINARY, held=False)


def test_no_run_on_the_tag_branch_is_refused_in_both_rules() -> None:
    assert contents.ci_problems([_ordinary()], COMMIT, HELD, held=True)
    assert contents.ci_problems([_run(branch="develop")], COMMIT, HELD, held=True)
