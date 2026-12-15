# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shape of ci.yml's release-PR carry (nexus-zzbtl.9; owner: release).

The behaviour is scripts/release_pr_carry.py (tests/scripts/test_release_pr_carry.py). This pins the wiring around
it: no job or required check is renamed, no matrix block holds a carry expression, a unit that can be carried looks itself up
first and skips every later step (so it still ends ``success``), ``pytest-gate`` accepts a carried unit only on proof that the
previous head's same unit concluded ``success``, and the carry is off unless the repository variable says ``on``.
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

GUARD = "steps.carry.outputs.carried != 'true'"

#: job id -> the check-run name its first step looks itself up under in the ``carry_units`` output.
CARRY_UNITS: dict[str, str] = {
    "test": "pytest (Python ${{ matrix.python-version }}, shard ${{ matrix.shard }}/6)",
    "test-lint": "pytest (lint markers, group ${{ matrix.group }}/2)",
    "test-integration-affected": "pytest (integration, affected, shard ${{ matrix.shard }}/${{ strategy.job-total }})",
    "integration-release-floor": "integration release floor (all shards)",
}


def _gate_step() -> dict:
    return next(s for s in JOBS["pytest-gate"]["steps"] if s.get("id") == "verdict")


def _gate_script() -> str:
    return _gate_step()["run"]


def _carry_step() -> dict:
    found = [s for s in JOBS["changes"]["steps"] if "release_pr_carry.py" in s.get("run", "")]
    assert len(found) == 1, "the changes job must run scripts/release_pr_carry.py exactly once"
    return found[0]


def test_no_job_is_renamed_and_none_is_dropped():
    assert {k: JOBS[k].get("name") for k in PINNED_NAMES if k in JOBS} == PINNED_NAMES
    assert not (set(PINNED_NAMES) - set(JOBS)), "a pinned job went missing"


def test_pytest_gate_still_fans_in_every_job_it_judged_before_and_the_changed_job():
    needs = set(JOBS["pytest-gate"]["needs"])
    assert {"changes", "test", "test-lint", "test-docs-readers", "release-ledger-gate", "test-integration-affected",
            "integration-release-floor", "mcpb-resolve-gate", "constraints-resolve-gate", "plugin-ledger-gate",
            "test-carry-changed"} <= needs
    assert JOBS["pytest-gate"]["if"] == "always()"


def test_the_matrices_are_literal_as_before_and_carry_no_carry_expression():
    assert JOBS["test"]["strategy"]["matrix"]["shard"] == [1, 2, 3, 4, 5, 6]
    assert JOBS["test-lint"]["strategy"]["matrix"]["group"] == [1, 2]
    assert set(JOBS["test"]["strategy"]["matrix"]) == {"shard", "python-version"}, "no exclude and no include"
    assert set(JOBS["test-lint"]["strategy"]["matrix"]) == {"group"}
    for job in JOBS.values():
        matrix = (job.get("strategy") or {}).get("matrix")
        assert not re.search(r"carry|test_exclude|test_include|changed_files", str(matrix)), matrix


def test_carry_is_off_unless_the_repository_variable_says_on():
    run = _carry_step()["run"]
    assert "vars.NX_RELEASE_PR_CARRY == 'on'" in run
    assert "!= 'off'" not in run
    assert '--enabled "${{ vars.NX_RELEASE_PR_CARRY == \'on\' }}"' in run


def test_the_carry_step_reads_before_and_head_and_the_event_shape():
    run = _carry_step()["run"]
    for needle in ("github.event.before", "github.event.pull_request.head.sha", "github.event.action", "github.base_ref",
                   "--event", "--action", "--base-ref", "--head", "--before", "--output"):
        assert needle in run, needle
    assert _carry_step()["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert JOBS["changes"]["permissions"]["checks"] == "read"


def test_the_carry_step_runs_after_the_integration_selection_and_never_continues_on_error():
    steps = JOBS["changes"]["steps"]
    assert [s.get("id") for s in steps].index("integration") < steps.index(_carry_step())
    assert not _carry_step().get("continue-on-error"), "a crashed carry must fail the job, never read as empty outputs"


@pytest.mark.parametrize("output", ["carry", "carry_proof", "carry_units", "carry_rerun", "test_changed_files"])
def test_every_carry_output_is_declared_on_the_changes_job(output: str):
    declared = JOBS["changes"]["outputs"]
    assert declared[output] == f"${{{{ steps.carry.outputs.{output} }}}}"


# --- a carried unit starts, finds its name, skips every later step and ends success ------------------------

@pytest.mark.parametrize("job,unit", sorted(CARRY_UNITS.items()))
def test_a_carry_capable_job_looks_itself_up_first_and_guards_every_later_step(job: str, unit: str):
    steps = JOBS[job]["steps"]
    first = steps[0]
    assert first["id"] == "carry" and first["env"]["NX_UNIT"] == unit
    assert first["env"]["NX_CARRY_UNITS"] == "${{ needs.changes.outputs.carry_units }}"
    assert "changes" in JOBS[job]["needs"]
    unguarded = [str(s.get("name") or s.get("uses")) for s in steps[1:] if GUARD not in str(s.get("if", ""))]
    assert not unguarded, f"{job}: steps that would run on a carried unit: {unguarded}"


@pytest.mark.parametrize("job", sorted(CARRY_UNITS))
def test_the_first_step_names_itself_by_the_job_name_so_the_proof_lookup_matches(job: str):
    """The unit name a step looks up is the check-run name the script's proof is keyed by."""
    name = JOBS[job]["name"]
    unit = CARRY_UNITS[job]
    if job == "test-integration-affected":
        assert "format('pytest (integration, affected, shard {0}/{1})'" in name
    else:
        assert unit == name


@pytest.mark.parametrize("units,unit,expected", [
    ('["pytest (Python 3.12, shard 1/6)"]', "pytest (Python 3.12, shard 1/6)", "carried=true"),
    ('["pytest (Python 3.12, shard 1/6)"]', "pytest (Python 3.12, shard 2/6)", "carried=false"),
    ("", "pytest (Python 3.12, shard 1/6)", "carried=false"),
    ("[]", "pytest (Python 3.12, shard 1/6)", "carried=false"),
])
def test_the_lookup_step_answers_true_only_for_a_named_unit(units: str, unit: str, expected: str):
    env = dict(os.environ, NX_CARRY_UNITS=units, NX_UNIT=unit)
    out = subprocess.run(["bash", "-c", JOBS["test"]["steps"][0]["run"].replace("| tee -a \"$GITHUB_OUTPUT\"", "")],
                         env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == expected


def test_the_whole_run_fan_in_and_its_download_are_skipped_when_shards_were_carried():
    steps = JOBS["pytest-gate"]["steps"]
    fan = next(s for s in steps if str(s.get("name", "")).startswith("Whole-run gate"))
    dl = next(s for s in steps if str(s.get("name", "")).startswith("Fetch every shard's DDL report"))
    assert "needs.changes.outputs.carry != 'true'" in fan["if"]
    assert "needs.changes.outputs.carry != 'true'" in dl["if"]


# --- the changed-test-files job -----------------------------------------------------------------------------

def test_the_changed_files_job_runs_only_on_a_carry_with_files_and_is_not_a_required_name():
    job = JOBS["test-carry-changed"]
    assert "test-carry-changed" not in PINNED_NAMES
    assert job["name"] == "pytest (carry: changed test files)"
    assert "needs.changes.outputs.carry == 'true'" in job["if"] and "needs.changes.outputs.test_changed_files != ''" in job["if"]
    assert set(job["needs"]) == {"changes", "service-jar"}
    assert job["env"]["NX_CARRY_FILES"] == "${{ needs.changes.outputs.test_changed_files }}"
    assert job["env"]["NX_T2_SUBSTRATE_EXPECTED"] == "1"
    steps = job["steps"]
    assert any("download-artifact" in str(s.get("uses")) and s["with"]["name"] == "service-jar" for s in steps)
    run = steps[-1]["run"]
    assert "pytest $NX_CARRY_FILES" in run and '"$rc" -eq 5' in run


# --- pytest-gate's non-vacuity on a carry -------------------------------------------------------------------

def test_the_gate_reads_the_carry_proof_and_demands_success_on_the_previous_head():
    env = _gate_step()["env"]
    assert env["NX_CARRY_PROOF"] == "${{ needs.changes.outputs.carry_proof }}"
    assert env["NX_CARRY_UNITS"] == "${{ needs.changes.outputs.carry_units }}"
    assert '.get("conclusion") != "success"' in _gate_script()


def test_the_gate_has_no_default_pass_for_a_carry():
    """An unproven carry must reach an ``exit 1``: the check is a Python snippet that exits nonzero."""
    m = re.search(r"python3 - <<'PY'(.*?)\nPY\n", _gate_script(), re.S)
    assert m, "the gate carries its proof check as an inline python3 snippet"
    body = m.group(1)
    assert "sys.exit(1)" in body and "NX_CARRY_UNITS" in body and "NX_CARRY_PROOF" in body


def test_the_changes_job_header_names_the_owner_and_the_switch():
    assert re.search(r"owner:? release", TEXT, re.I)
    assert "NX_RELEASE_PR_CARRY" in TEXT


# --- the verdict step, executed -----------------------------------------------------------------------------

UNITS = list(CARRY_UNITS.values())
ALL_NAMES = ([f"pytest (Python {py}, shard {s}/6)" for py in ("3.12", "3.13") for s in range(1, 7)]
             + [f"pytest (lint markers, group {g}/2)" for g in (1, 2)]
             + [f"pytest (integration, affected, shard {s}/3)" for s in (1, 2, 3)] + ["integration release floor (all shards)"])


def _run_gate(**over: str) -> tuple[int, str]:
    """Run pytest-gate's verdict step under bash with its ``${{ }}`` references filled from ``vals``."""
    proof = {n: {"sha": "a" * 40, "conclusion": "success", "id": 1} for n in ALL_NAMES}
    vals = {
        "needs.changes.result": "success", "needs.changes.outputs.code": "true", "needs.changes.outputs.carry": "true",
        "needs.changes.outputs.test_changed_files": "tests/test_a.py", "needs.test-carry-changed.result": "success",
        "needs.changes.outputs.integration_any": "true", "needs.changes.outputs.integration_shards": "[1,2,3]",
        "needs.changes.outputs.plugin": "false", "needs.test.result": "success", "needs.test-lint.result": "success",
        "needs.test-docs-readers.result": "skipped", "needs.release-ledger-gate.result": "success",
        "needs.test-integration-affected.result": "success", "needs.integration-release-floor.result": "success",
        "needs.mcpb-resolve-gate.result": "success", "needs.constraints-resolve-gate.result": "success",
        "needs.plugin-ledger-gate.result": "success", "github.event_name": "pull_request", "github.base_ref": "main",
    }
    vals.update({k.replace("__", "."): v for k, v in over.items() if not k.startswith("NX_")})
    script = re.sub(r"\$\{\{\s*([\w.\-]+)\s*\}\}", lambda m: vals[m.group(1)], _gate_script())
    env = dict(os.environ, NX_CARRY_PROOF=json.dumps(proof), NX_CARRY_UNITS=json.dumps(ALL_NAMES))
    env.update({k: v for k, v in over.items() if k.startswith("NX_")})
    r = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def test_the_gate_passes_a_carry_with_proof_and_a_green_changed_job():
    rc, out = _run_gate()
    assert rc == 0, out
    assert "carry proven: 18 carried unit(s)" in out


def test_the_gate_passes_a_carry_with_no_changed_files_when_the_changed_job_skipped():
    rc, out = _run_gate(**{"needs__changes__outputs__test_changed_files": "", "needs__test-carry-changed__result": "skipped"})
    assert rc == 0, out


def test_the_gate_fails_a_carry_whose_proof_is_missing_or_not_success():
    rc, out = _run_gate(NX_CARRY_PROOF="{}")
    assert rc == 1 and "carry claimed but not proven" in out
    rc, out = _run_gate(NX_CARRY_PROOF=json.dumps({n: {"sha": "a", "conclusion": "failure"} for n in ALL_NAMES}))
    assert rc == 1
    rc, out = _run_gate(NX_CARRY_PROOF=json.dumps({n: {"sha": "a", "conclusion": "success"} for n in ALL_NAMES[1:]}))
    assert rc == 1 and ALL_NAMES[0] in out, "a carried unit with no proof entry fails"


@pytest.mark.parametrize("result", ["skipped", "failure", "cancelled"])
def test_the_gate_fails_a_carry_whose_changed_test_files_did_not_pass(result: str):
    rc, out = _run_gate(**{"needs__test-carry-changed__result": result})
    assert rc == 1 and "test-carry-changed" in out


def test_the_gate_fails_a_changed_job_that_ran_when_nothing_was_carried():
    rc, out = _run_gate(**{"needs__changes__outputs__carry": "false", "needs__test-carry-changed__result": "success"})
    assert rc == 1


def test_the_gate_still_demands_success_when_nothing_is_carried():
    rc, out = _run_gate(**{"needs__changes__outputs__carry": "false", "needs__changes__outputs__test_changed_files": "",
                          "needs__test-carry-changed__result": "skipped"})
    assert rc == 0, out
    rc, out = _run_gate(**{"needs__changes__outputs__carry": "false", "needs__changes__outputs__test_changed_files": "",
                          "needs__test-carry-changed__result": "skipped", "needs__test__result": "skipped"})
    assert rc == 1
