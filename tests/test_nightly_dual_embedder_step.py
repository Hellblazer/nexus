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

from tests._workflow_steps import find_step, load_workflow, step_index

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


def test_a_red_gate_step_does_not_hide_the_dual_gate_and_a_setup_failure_still_skips_it() -> None:
    step = find_step(JOB, "dual-embedder-gate.sh")
    condition = step.get("if", "")
    assert "!cancelled()" in condition, "a red local-service gate must not skip the dual gate"
    gate = find_step(JOB, "tests/e2e/local-service-gate.sh")
    assert gate.get("id") and f"steps.{gate['id']}.conclusion != 'skipped'" in condition, \
        "a setup step that failed before the gate means no jar to share: the dual step must not run then"


def test_the_dual_step_is_a_blocking_step_of_the_nightly_not_a_swallowed_one() -> None:
    step = find_step(JOB, "dual-embedder-gate.sh")
    assert not step.get("continue-on-error"), "an absent key or a red gate must fail the nightly, as the script's own doctrine says"
    assert "|| true" not in step["run"]
    assert "set -euo pipefail" in step["run"]


def test_the_job_timeout_still_covers_the_extra_step() -> None:
    assert JOB["timeout-minutes"] >= 100
