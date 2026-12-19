# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.15; .github/workflows/local-service-gate-nightly.yml,tests/e2e/dual-embedder-gate.sh
# class: U
"""nexus-zzbtl.15: the dual-embedder gate runs in the nightly local-service workflow, with the existing VOYAGE_API_KEY.

The release battery dropped its dual leg (the gate had caught only its own flakes), and dual had no other scheduled run:
RDR-210 P5.2 said "release battery and by hand only, never nightly". Sam's deep-cut ruling moved it to the nightly. The
nightly runs from main's schedule and checks out develop, so it starts after the next client release lands the workflow
on main. The step shares the job's jar cache, bundle and ONNX model with the local-service gate step before it.
"""
from __future__ import annotations

import pytest

from tests._workflow_steps import evaluate_if, find_step, load_workflow, step_index

NIGHTLY = load_workflow("local-service-gate-nightly.yml")
JOB = NIGHTLY["jobs"]["gate"]
SECRET = "${{ secrets.VOYAGE_API_KEY }}"


def test_the_nightly_runs_the_dual_embedder_gate_with_the_voyage_secret() -> None:
    step = find_step(JOB, "dual-embedder-gate.sh")
    assert step["env"]["VOYAGE_API_KEY"] == SECRET
    assert "tests/e2e/dual-embedder-gate.sh" in step["run"]


def test_the_dual_step_follows_the_local_service_gate_it_shares_a_jar_with() -> None:
    gate = step_index(JOB, "tests/e2e/local-service-gate.sh")
    dual = step_index(JOB, "dual-embedder-gate.sh")
    assert dual > gate, "the dual gate reuses the gate jar and bundle the local-service gate step primed"


@pytest.mark.parametrize(
    ("lsg_conclusion", "cancelled", "runs"),
    [
        ("success", False, True),
        ("failure", False, True),   # a red local-service gate must not hide the dual gate
        ("skipped", False, False),  # a setup step failed before the gate: no jar to share
        ("success", True, False),   # a cancelled run stops
        ("failure", True, False),
    ],
)
def test_the_dual_step_condition_evaluates_as_designed(lsg_conclusion: str, cancelled: bool, runs: bool) -> None:
    gate = find_step(JOB, "tests/e2e/local-service-gate.sh")
    step = find_step(JOB, "dual-embedder-gate.sh")
    assert gate.get("id") == "lsg", "the condition reads the gate step by id"
    got = evaluate_if(step["if"], {"steps.lsg.conclusion": lsg_conclusion}, cancelled=cancelled)
    assert got is runs


def test_the_dual_step_is_a_blocking_step_of_the_nightly_not_a_swallowed_one() -> None:
    step = find_step(JOB, "dual-embedder-gate.sh")
    assert not step.get("continue-on-error"), "an absent key or a red gate must fail the nightly, as the script's own doctrine says"
    assert "|| true" not in step["run"]
    assert "set -euo pipefail" in step["run"]


def test_the_job_timeout_still_covers_the_extra_step() -> None:
    assert JOB["timeout-minutes"] >= 100
