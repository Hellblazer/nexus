# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shape of ci.yml's release-PR carry (nexus-zzbtl.9; owner: release).

The behaviour is scripts/release_pr_carry.py (tests/scripts/test_release_pr_carry.py). This pins the wiring around
it: no job or required check is renamed, a job that can be skipped as a carry is accepted by ``pytest-gate`` only on
proof that the previous head's same job concluded ``success``, and the kill switch is read.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

CI_YML = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"
DOC = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))
JOBS: dict = DOC["jobs"]
TEXT = CI_YML.read_text(encoding="utf-8")

#: job id -> display name, read from ci.yml before the carry was added. Branch protection names check runs by these
#: strings, so a rename leaves a required check "Expected" forever. A new job is allowed; a changed name is not.
PINNED_NAMES: dict[str, str] = {
    "lint": "ruff lint",
    "release-ledger-gate": "PR-to-main wire-contract ledger gate (nexus-55r6o)",
    "changes": "doc-only fast lane predicate",
    "service-jar": "service jar (pytest substrate)",
    "test": "pytest (Python ${{ matrix.python-version }}, shard ${{ matrix.shard }}/6)",
    "test-lint": "pytest (lint markers, group ${{ matrix.group }}/2)",
    "test-docs-readers": "pytest (docs readers)",
    "test-class-a-report": "class-A report (lint-marked checks)",
    "test-integration-affected": ("${{ strategy.job-total > 1 && format('pytest (integration, affected, shard {0}/{1})', "
                                  "matrix.shard, strategy.job-total) || 'pytest (integration, affected)' }}"),
    "integration-release-floor": "integration release floor (all shards)",
    "plugin-ledger-gate": "plugin ledger gate",
    "pytest-gate": "pytest-gate",
    "ca3-pgvector-bundle": "CA-3 live (PG from source + pgvector, ${{ matrix.target.arch }})",
    "ca3-pgvector-bundle-macos": "CA-3 live (PG from source + pgvector, mac-arm64)",
    "engine-service-build": "engine-service native build (PR trip-wire)",
    "write-seam-gate": "write-seam behavioural gate (nexus-h29w1)",
    "mcpb-resolve-gate": "mcpb lock resolve gate (nexus-zzkko)",
    "constraints-resolve-gate": "install constraints resolve gate (nexus-imhgf)",
}

#: job id -> the ``changes`` output that, when ``true``, skips it as a carry (the job-level ``if`` must read it).
CARRY_SKIP_FLAGS: dict[str, str] = {
    "test": "test_run",
    "test-lint": "lint_carry",
    "test-integration-affected": "integration_carry",
    "integration-release-floor": "integration_carry",
}


def _gate_script() -> str:
    steps = JOBS["pytest-gate"]["steps"]
    return next(s["run"] for s in steps if s.get("id") == "verdict")


def _carry_step() -> dict:
    steps = JOBS["changes"]["steps"]
    found = [s for s in steps if "release_pr_carry.py" in s.get("run", "")]
    assert len(found) == 1, "the changes job must run scripts/release_pr_carry.py exactly once"
    return found[0]


def test_no_job_is_renamed_and_none_is_dropped():
    assert {k: JOBS[k].get("name") for k in PINNED_NAMES if k in JOBS} == PINNED_NAMES
    assert not (set(PINNED_NAMES) - set(JOBS)), "a pinned job went missing"


def test_pytest_gate_still_fans_in_every_job_it_judged_before():
    needs = set(JOBS["pytest-gate"]["needs"])
    assert {"changes", "test", "test-lint", "test-docs-readers", "release-ledger-gate", "test-integration-affected",
            "integration-release-floor", "mcpb-resolve-gate", "constraints-resolve-gate", "plugin-ledger-gate"} <= needs
    assert JOBS["pytest-gate"]["if"] == "always()"


def test_the_test_matrix_keeps_its_six_shards_and_its_job_name():
    assert JOBS["test"]["strategy"]["matrix"]["shard"] == [1, 2, 3, 4, 5, 6]
    assert JOBS["test-lint"]["strategy"]["matrix"]["group"] == [1, 2]


def test_the_kill_switch_is_read_and_off_means_todays_behaviour():
    step = _carry_step()
    assert "vars.NX_RELEASE_PR_CARRY != 'off'" in step["run"], "unset means on, the string off means today's behaviour (NX_CI_POOL's convention)"
    assert "--enabled" in step["run"]


def test_the_carry_step_reads_before_and_head_and_the_event_shape():
    run = _carry_step()["run"]
    for needle in ("github.event.before", "github.event.pull_request.head.sha", "github.event.action", "github.base_ref",
                   "--event", "--action", "--base-ref", "--head", "--before", "--output"):
        assert needle in run, needle
    assert _carry_step()["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert JOBS["changes"]["permissions"]["checks"] == "read"


def test_the_carry_step_runs_after_the_integration_selection_and_never_continues_on_error():
    steps = JOBS["changes"]["steps"]
    ids = [s.get("id") for s in steps]
    assert ids.index("integration") < next(i for i, s in enumerate(steps) if "release_pr_carry.py" in s.get("run", ""))
    assert not _carry_step().get("continue-on-error"), "a crashed carry must fail the job, never read as an empty (skip) output"


@pytest.mark.parametrize("output", ["carry", "carry_proof", "carry_rerun", "test_run", "test_exclude", "test_include",
                                    "lint_carry", "integration_carry"])
def test_every_carry_output_is_declared_on_the_changes_job(output: str):
    declared = JOBS["changes"]["outputs"]
    assert output in declared, output
    assert declared[output].endswith(f"{output} }}}}"), declared[output]


@pytest.mark.parametrize("job,flag", sorted(CARRY_SKIP_FLAGS.items()))
def test_a_job_that_can_carry_skip_reads_its_flag_in_its_if(job: str, flag: str):
    cond = JOBS[job]["if"]
    assert f"needs.changes.outputs.{flag}" in cond, (job, cond)
    assert "changes" in JOBS[job]["needs"], "the flag is a `changes` output, so the job must need it"


def test_the_test_matrix_takes_its_excluded_and_extra_legs_from_changes():
    m = JOBS["test"]["strategy"]["matrix"]
    assert "needs.changes.outputs.test_exclude" in str(m["exclude"])
    assert "needs.changes.outputs.test_include" in str(m["include"])
    assert JOBS["test"]["strategy"]["fail-fast"] is False


def test_the_changed_files_leg_runs_only_those_files_and_skips_the_shard_floor():
    steps = JOBS["test"]["steps"]
    run = next(s for s in steps if str(s.get("name", "")).startswith("Run tests (shard"))
    assert "NX_CARRY_FILES" in run["env"] and "matrix.files" in run["env"]["NX_CARRY_FILES"]
    assert 'if [ -n "${NX_CARRY_FILES:-}" ]' in run["run"]
    floor = next(s for s in steps if "Executed-count floor" in str(s.get("name", "")))
    assert "matrix.shard != 'changed'" in floor["if"]


def test_the_whole_run_fan_in_is_skipped_when_shards_were_carried():
    step = next(s for s in JOBS["pytest-gate"]["steps"] if str(s.get("name", "")).startswith("Whole-run gate"))
    assert "needs.changes.outputs.carry != 'true'" in step["if"]


# --- pytest-gate's non-vacuity on a carry skip --------------------------------------------------------------

def test_the_gate_reads_the_carry_proof_and_demands_success_on_the_previous_head():
    step = next(s for s in JOBS["pytest-gate"]["steps"] if s.get("id") == "verdict")
    assert "needs.changes.outputs.carry_proof" in step["env"]["NX_CARRY_PROOF"]
    assert "needs.changes.outputs.test_exclude" in step["env"]["NX_CARRY_EXCLUDE"]
    script = _gate_script()
    assert '.get("conclusion") != "success"' in script
    assert "carry" in script and "NX_CARRY_PROOF" in script


@pytest.mark.parametrize("job,flag", sorted(CARRY_SKIP_FLAGS.items()))
def test_the_gate_accepts_a_skipped_result_for_a_carry_job_only_under_its_flag(job: str, flag: str):
    step = next(s for s in JOBS["pytest-gate"]["steps"] if s.get("id") == "verdict")
    assert f"needs.changes.outputs.{flag}" in _gate_script() or f"needs.changes.outputs.{flag}" in str(step.get("env")), (job, flag)


def test_the_gate_has_no_default_pass_for_a_carry_skip():
    """An unproven skip must reach an ``exit 1``: the assert block is a Python snippet that exits nonzero."""
    script = _gate_script()
    m = re.search(r"python3 - <<'PY'(.*?)\nPY\n", script, re.S)
    assert m, "the gate carries its proof check as an inline python3 snippet"
    body = m.group(1)
    assert "sys.exit(1)" in body or "raise SystemExit(1)" in body
    assert "success" in body
    # the legs a carry excluded, and the lint and integration families, are each looked up in the proof
    for needle in ("NX_CARRY_EXCLUDE", "lint markers", "integration, affected", "integration release floor"):
        assert needle in body, needle


def test_the_changes_job_header_names_the_owner_and_the_kill_switch():
    assert re.search(r"owner:? release", TEXT, re.I)
    assert "NX_RELEASE_PR_CARRY" in TEXT


# --- the verdict step, executed -----------------------------------------------------------------------------

def _run_gate(**over: str) -> tuple[int, str]:
    """Run pytest-gate's verdict step under bash with its ``${{ }}`` references filled from ``vals``."""
    legs = [{"shard": s, "python-version": py} for py in ("3.12", "3.13") for s in range(1, 7)]
    names = [f"pytest (Python {leg['python-version']}, shard {leg['shard']}/6)" for leg in legs]
    names += [f"pytest (lint markers, group {g}/2)" for g in (1, 2)]
    names += [f"pytest (integration, affected, shard {s}/3)" for s in (1, 2, 3)] + ["integration release floor (all shards)"]
    proof = {n: {"sha": "a" * 40, "conclusion": "success", "id": 1} for n in names}
    vals = {
        "needs.changes.result": "success", "needs.changes.outputs.code": "true", "needs.changes.outputs.carry": "true",
        "needs.changes.outputs.test_run": "false", "needs.changes.outputs.lint_carry": "true",
        "needs.changes.outputs.integration_carry": "true", "needs.changes.outputs.integration_any": "true",
        "needs.changes.outputs.integration_shards": "[1,2,3]", "needs.changes.outputs.plugin": "false",
        "needs.test.result": "skipped", "needs.test-lint.result": "skipped", "needs.test-docs-readers.result": "skipped",
        "needs.release-ledger-gate.result": "success", "needs.test-integration-affected.result": "skipped",
        "needs.integration-release-floor.result": "skipped", "needs.mcpb-resolve-gate.result": "success",
        "needs.constraints-resolve-gate.result": "success", "needs.plugin-ledger-gate.result": "success",
        "github.event_name": "pull_request", "github.base_ref": "main",
    }
    vals.update({k.replace("__", "."): v for k, v in over.items()})
    script = re.sub(r"\$\{\{\s*([\w.\-]+)\s*\}\}", lambda m: vals[m.group(1)], _gate_script())
    env = dict(os.environ, NX_CARRY_PROOF=json.dumps(proof), NX_CARRY_EXCLUDE=json.dumps(legs), NX_CARRY_LINT="true",
               NX_CARRY_INTEGRATION="true")
    env.update({k: v for k, v in over.items() if k.startswith("NX_")})
    r = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def test_the_gate_passes_a_release_pr_that_carried_everything_with_proof():
    rc, out = _run_gate()
    assert rc == 0, out
    assert "carry proven: 18 skipped job(s)" in out


def test_the_gate_fails_a_carry_whose_proof_is_missing_or_not_success():
    rc, out = _run_gate(NX_CARRY_PROOF="{}")
    assert rc == 1 and "carry claimed but not proven" in out
    rc, out = _run_gate(NX_CARRY_PROOF=json.dumps({"pytest (lint markers, group 1/2)": {"sha": "a", "conclusion": "failure"}}))
    assert rc == 1


@pytest.mark.parametrize("over", [
    {"needs__changes__outputs__carry": "false"},
    {"needs__changes__outputs__test_run": "true"},
    {"needs__changes__outputs__lint_carry": "false"},
    {"needs__changes__outputs__integration_carry": "false"},
], ids=["no-carry", "legs-should-have-run", "lint-not-carried", "integration-not-carried"])
def test_the_gate_fails_a_skipped_job_that_no_carry_covers(over: dict):
    rc, out = _run_gate(**over)
    assert rc == 1, out


def test_the_gate_still_demands_success_when_nothing_is_carried():
    rc, out = _run_gate(**{"needs__changes__outputs__carry": "false", "needs__changes__outputs__test_run": "true",
                          "needs__changes__outputs__lint_carry": "false", "needs__changes__outputs__integration_carry": "false",
                          "needs__test__result": "success", "needs__test-lint__result": "success",
                          "needs__test-integration-affected__result": "success",
                          "needs__integration-release-floor__result": "success"})
    assert rc == 0, out
