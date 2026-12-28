# SPDX-License-Identifier: AGPL-3.0-or-later
"""Census of the workflow jobs ``nexus.ci_red_superseded`` lets a later push's green stand for (``FULL_RUN_JOBS``).

A job that ends success with its work skipped (an always-run job whose work steps carry a step-level ``if`` on changed paths or
on a selection) must not be on that list: the hold would lift over a red nothing reran. This parses every workflow with PyYAML,
checks that each listed job exists, and that none of its steps carries an ``if`` that reads a ``needs.*`` output, another step's
output (outside the named environment steps below) or the event's payload. A new gated step on a listed job turns it red; a new
job is on no list until it is added here and in the module together. Directive: T2
``nexus/sam-directive-release-time-low-hanging-fruit-2026-12-16`` (confirmation r2).
"""
from __future__ import annotations

import copy
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from nexus import ci_red_superseded as sup

WORKFLOWS = Path(os.environ.get("NX_CENSUS_WORKFLOWS", Path(__file__).resolve().parents[1] / ".github" / "workflows"))

#: The step outputs a listed job's step ``if`` may read: environment probes, never what the push changed. ``steps.carry`` is the
#: release-PR carry (nexus-zzbtl.9): it is true only for a ``pull_request`` ``synchronize`` into ``main`` (scripts/release_pr_carry.py),
#: and the runs the hold reads are develop pushes.
ENVIRONMENT_REFS = frozenset({
    "steps.carry.outputs.carried",        # pull_request into main only; never true on a develop push
    "steps.sharedvenv.outputs.used",      # the pool's shared venv was found: a setup step is skipped
    # Host-dependent: it arms an extra PID-namespace step on qwent shards only (a probe of the runner, not of the push). Accepted as
    # narrow: it adds a check and gates none of the shard's test work.
    "steps.pidns.outputs.on_qwent",
    "steps.verdict.outcome",              # a report step that follows the gate's own verdict
    "steps.jooqcache.outputs.dir",        # the Java job: set on a pool runner only; gates a diagnostic of the host cache
})
_NEEDS = re.compile(r"needs\.[\w.-]+")
_STEP_OUT = re.compile(r"steps\.\w+\.(?:outputs\.\w+|outcome|conclusion)")
_EVENT = re.compile(r"github\.event\.")
#: Other things a step ``if`` can read that are not a plain environment probe: file contents (``hashFiles(``), repository variables
#: (``vars.``) and the job's ``env.``. None may gate a listed job's step, save the one named report step below.
_OTHER = re.compile(r"hashFiles\(|\bvars\.|\benv\.")
_MATRIX = re.compile(r"\bmatrix\.[\w.-]+(?: *[=!]=+ *(?:'[^']*'|\d+))?")
#: ``matrix.`` stays allowed only for the splits the listed jobs already have: the lint-marker group that owns the ratchet report
#: steps, and the one Python version that uploads the DDL report. Any other matrix predicate is a violation.
MATRIX_SPLITS = frozenset({"matrix.group == 1", "matrix.python-version == '3.12'"})
#: ``(job id, step name)`` of a report step that may read ``hashFiles(``: it saves the ratchet history after the run and gates no work.
REPORT_STEPS = frozenset({("test-lint", "Save the ratchet histories")})
GATE_PREDICATE = "needs.changes.outputs.code"


def _workflows() -> dict[str, dict[str, Any]]:
    """Every workflow by its ``name:``; a file that does not parse fails the census."""
    found: dict[str, dict[str, Any]] = {}
    for path in sorted(WORKFLOWS.glob("*.yml")):
        doc = yaml.safe_load(path.read_text())
        assert isinstance(doc, dict) and isinstance(doc.get("jobs"), dict), f"{path.name} is not a workflow"
        found[str(doc.get("name", path.stem))] = doc
    return found


def _jobs(workflow: Mapping[str, Any], prefix: str) -> list[tuple[str, Mapping[str, Any]]]:
    return [(jid, job) for jid, job in workflow["jobs"].items() if str(job.get("name", jid)).startswith(prefix)]


def _step_if_violations(workflows: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Each step-level ``if`` of a listed job that reads what the push changed or selected."""
    bad: list[str] = []
    for wf_name, prefixes in sup.FULL_RUN_JOBS.items():
        for prefix in prefixes:
            for jid, job in _jobs(workflows[wf_name], prefix):
                for i, step in enumerate(job.get("steps") or []):
                    cond = str(step.get("if", ""))
                    other = [] if (jid, step.get("name")) in REPORT_STEPS else _OTHER.findall(cond)
                    refs = [*_NEEDS.findall(cond), *_EVENT.findall(cond), *other,
                            *(r for r in _STEP_OUT.findall(cond) if r not in ENVIRONMENT_REFS),
                            *(r for r in _MATRIX.findall(cond) if r not in MATRIX_SPLITS)]
                    if refs:
                        bad.append(f"{wf_name}/{jid} step {i} ({step.get('name') or step.get('uses') or 'run'}): if reads {sorted(set(refs))}")
    return bad


def test_every_workflow_parses_and_every_listed_workflow_and_job_exists() -> None:
    workflows = _workflows()
    assert len(workflows) >= 10, f"only {len(workflows)} workflows read: the census is looking at the wrong directory"
    for wf_name, prefixes in sup.FULL_RUN_JOBS.items():
        assert wf_name in workflows, f"no workflow named {wf_name!r}"
        for prefix in prefixes:
            assert _jobs(workflows[wf_name], prefix), f"{wf_name}: no job name starts with {prefix!r}: it would never match"
    for (wf_name, job_name), companion in sup.GATE_NEEDS.items():
        assert _jobs(workflows[wf_name], job_name), f"{wf_name}: no job {job_name!r}"
        assert any(companion.startswith(p) for p in sup.FULL_RUN_JOBS[wf_name]), f"the companion {companion!r} is not a full-run job"


def test_the_run_listing_asks_each_listed_workflows_own_file() -> None:
    """A carried pass is checked against ``actions/workflows/<file>/runs``: a wrong file would list another workflow's runs."""
    assert set(sup.WORKFLOW_FILES) == set(sup.FULL_RUN_JOBS)
    for wf_name, file in sup.WORKFLOW_FILES.items():
        assert yaml.safe_load((WORKFLOWS / file).read_text())["name"] == wf_name, file


def test_no_listed_job_gates_a_step_on_what_the_push_changed_or_selected() -> None:
    assert _step_if_violations(_workflows()) == []


def test_the_census_goes_red_when_a_listed_job_gains_a_gated_step() -> None:
    """The mutant: a step-level ``if`` on a changed-path output, added to each listed job in a copy of the parsed workflow."""
    workflows = copy.deepcopy(_workflows())
    assert _step_if_violations(workflows) == []
    for wf_name, prefixes in sup.FULL_RUN_JOBS.items():
        for prefix in prefixes:
            mutant = copy.deepcopy(workflows)
            _jid, job = _jobs(mutant[wf_name], prefix)[0]
            job["steps"].append({"name": "work", "if": "steps.x.outputs.changed == 'true'", "run": "true"})
            assert any("steps.x.outputs.changed" in v for v in _step_if_violations(mutant)), prefix
            mutant = copy.deepcopy(workflows)
            _jid, job = _jobs(mutant[wf_name], prefix)[0]
            job["steps"][-1]["if"] = "needs.changes.outputs.code == 'true'"
            assert any("needs.changes.outputs.code" in v for v in _step_if_violations(mutant)), prefix
            for cond, token in (("hashFiles('paths.txt') != ''", "hashFiles("), ("vars.NX_ONLY == 'on'", "vars."),
                                ("env.CHANGED == 'true'", "env."), ("matrix.shard == 1", "matrix.shard == 1")):
                mutant = copy.deepcopy(workflows)
                _jid, job = _jobs(mutant[wf_name], prefix)[0]
                job["steps"].append({"name": "work", "if": cond, "run": "true"})
                assert any(token in v for v in _step_if_violations(mutant)), (prefix, cond)


def test_the_aggregate_gate_is_gated_by_exactly_the_predicate_that_gates_its_companion_jobs() -> None:
    """pytest-gate's work steps run when ``code`` is true and the shards run when ``code`` is true: its green beside green shards
    means its work ran. A step of the gate on any other ``needs`` output breaks that."""
    workflows = _workflows()
    for (wf_name, job_name), companion in sup.GATE_NEEDS.items():
        (_gid, gate), = _jobs(workflows[wf_name], job_name)
        gated = 0
        for step in gate["steps"]:
            refs = set(_NEEDS.findall(str(step.get("if", ""))))
            assert refs <= {GATE_PREDICATE}, f"{job_name}: a step is gated on {sorted(refs - {GATE_PREDICATE})}"
            gated += bool(refs)
        assert gated >= 1, "the gate's work steps are no longer gated: this companion rule has nothing to say"
        assert any(not str(s.get("if", "")) for s in gate["steps"]), "the gate has no ungated step"
        for _jid, job in _jobs(workflows[wf_name], companion):
            assert f"{GATE_PREDICATE} == 'true'" in str(job.get("if")), f"{companion} jobs are not gated on {GATE_PREDICATE}"


def test_a_job_outside_the_list_is_not_there_by_accident() -> None:
    """The jobs the confirmation named as gated end success with their work skipped; each is a real job and none is listed."""
    workflows = _workflows()["CI"]
    for name in ("mcpb lock resolve gate", "install constraints resolve gate", "write-seam behavioural gate", "CA-3 live"):
        (jobs) = _jobs(workflows, name)
        assert jobs, f"{name}: no such job any more (drop it from this list)"
        assert not any(name.startswith(p) or p.startswith(name) for p in sup.FULL_RUN_JOBS["CI"])
        assert any("if" in step for _jid, job in jobs for step in job["steps"]), f"{name} no longer gates a step: it may be a full-run job now"
