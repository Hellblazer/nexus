# SPDX-License-Identifier: AGPL-3.0-or-later
"""The release workflow record a qualification checks against (RDR-272, nexus-qouqu.1.21).

A held tag's workflow stops its promote-release job at the absent manifest.json; publication is a rerun
of that job (docs/engine-qualifications/README.md, Candidate archives). So a held run is accepted with a
promote-release job that failed or succeeded, and with every other non-skipped job succeeded. Every build
and sign job the held flow needs must have run. An ordinary tag keeps the all-success rule.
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
ENGINE = (
    "Build + smoke + publish native nexus-service (linux-amd64)",
    "Build + smoke + publish native nexus-service (linux-arm64)",
    "Build + smoke + publish native nexus-service (mac-arm64)",
    "Build + smoke + sign + publish engine (windows-x64)",
)
BUNDLES = tuple(f"Build + sign + publish PG bundle {p} ({a})" for a in ARCHES for p in PAIRS)
OTHER_SUCCESS = (
    "jOOQ codegen (linux, Docker)",
    "Create GitHub Release (engine-service-v* tag only)",
    "Smoke the mac-arm64 binary (hellmini)",
    "Smoke the native data-move boot (linux-amd64)",
    "Smoke the native data-move boot (linux-arm64)",
)
SKIPPED = (
    "rehearse-held-windows",
    "rehearse-held",
    "held-result",
    "Engine bundle canary (after the release is promoted)",
)


def _run(*, promote: str = "failure", drop=(), skip=(), fail=(), commit: str = COMMIT, branch: str = HELD) -> dict:
    jobs = [{"name": n, "conclusion": "success"} for n in ENGINE + BUNDLES + OTHER_SUCCESS if n not in drop]
    jobs += [{"name": n, "conclusion": "skipped"} for n in SKIPPED]
    jobs += [{"name": n, "conclusion": "skipped"} for n in skip]
    jobs += [{"name": n, "conclusion": "failure"} for n in fail]
    jobs.append({"name": PROMOTE, "conclusion": promote})
    return {"name": "Engine Service Native Release", "head_sha": commit, "head_branch": branch,
            "status": "completed", "conclusion": "failure", "jobs": jobs}


def _ordinary(*, conclusion: str = "success", commit: str = COMMIT) -> dict:
    return {"name": "Engine Service Native Release", "head_sha": commit, "head_branch": ORDINARY,
            "status": "completed", "conclusion": conclusion,
            "jobs": [{"name": "jOOQ codegen (linux, Docker)", "conclusion": "success"},
                     {"name": PROMOTE, "conclusion": conclusion}]}


# ── which rule applies ──────────────────────────────────────────────────────


def test_a_listed_tag_is_held_and_an_unlisted_tag_is_not() -> None:
    assert eq.candidate(HELD) is True
    assert eq.candidate(ORDINARY) is False


# ── held rule: accepted runs ────────────────────────────────────────────────


@pytest.mark.parametrize("promote", ["failure", "success"])
def test_a_held_run_with_only_promote_not_succeeding_is_accepted(promote: str) -> None:
    assert contents.ci_problems([_run(promote=promote)], COMMIT, HELD, held=True) == []


def test_the_real_run_shape_is_accepted() -> None:
    """Run 52976573248: promote-release is its only non-skipped failure."""
    assert contents.ci_problems([_run()], COMMIT, HELD, held=True) == []


# ── held rule: refused runs ─────────────────────────────────────────────────


def test_a_held_run_with_a_second_failing_job_is_refused() -> None:
    problems = contents.ci_problems([_run(fail=("Smoke the mac-arm64 binary (hellmini)",))], COMMIT, HELD, held=True)
    assert problems and any("Smoke the mac-arm64 binary (hellmini)" in p for p in problems)


def test_a_held_run_with_a_required_build_job_skipped_is_refused() -> None:
    skipped_build = BUNDLES[-1]
    run = _run(skip=(skipped_build,), drop=(skipped_build,))
    problems = contents.ci_problems([run], COMMIT, HELD, held=True)
    assert problems and any("required" in p and skipped_build in p for p in problems)


def test_a_held_run_with_an_engine_build_missing_is_refused() -> None:
    missing = ENGINE[0]
    problems = contents.ci_problems([_run(drop=(missing,))], COMMIT, HELD, held=True)
    assert problems and any(missing in p or "no build job" in p for p in problems)


def test_a_held_run_whose_promote_job_was_skipped_is_refused() -> None:
    problems = contents.ci_problems([_run(promote="skipped")], COMMIT, HELD, held=True)
    assert problems


def test_a_held_run_at_another_commit_is_refused() -> None:
    problems = contents.ci_problems([_run(commit="a" * 40)], COMMIT, HELD, held=True)
    assert problems


def test_a_held_run_on_another_branch_is_refused() -> None:
    problems = contents.ci_problems([_run(branch="develop")], COMMIT, HELD, held=True)
    assert problems


def test_a_held_record_without_jobs_is_refused() -> None:
    run = _run()
    del run["jobs"]
    assert contents.ci_problems([run], COMMIT, HELD, held=True)


# ── ordinary rule is unchanged ──────────────────────────────────────────────


def test_an_ordinary_green_run_is_accepted() -> None:
    assert contents.ci_problems([_ordinary()], COMMIT, ORDINARY, held=False) == []


def test_an_ordinary_run_with_a_failed_promote_is_refused() -> None:
    assert contents.ci_problems([_ordinary(conclusion="failure")], COMMIT, ORDINARY, held=False)


def test_no_run_on_the_tag_branch_is_refused_in_both_rules() -> None:
    assert contents.ci_problems([_ordinary()], COMMIT, HELD, held=True)
    assert contents.ci_problems([_run(branch="develop")], COMMIT, HELD, held=True)
