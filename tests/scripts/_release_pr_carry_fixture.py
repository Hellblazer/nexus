# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared fixtures of the release-PR carry tests (tests/scripts/test_release_pr_carry*.py; nexus-zzbtl.9, .11, .12).

The script is loaded once here, so every carry test file drives and patches one module object. Check-run rows and a ``World``
(check runs per sha, the paths each range changed) stand in for the API and git.
"""
from __future__ import annotations

import importlib.util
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


def _wire_cli_evidence(monkeypatch: pytest.MonkeyPatch, world: World, readers_=lambda repo: list(READERS)) -> None:
    """Make the CLI read ``world`` where it would read the API and git: evidence that carries when the switch is on."""
    monkeypatch.setenv("GH_TOKEN", "tok")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(carry, "api_evidence", lambda repository, token, workflow=carry.WORKFLOW_FILE: (world.rows_for, world.bases_for))
    monkeypatch.setattr(carry, "api_gate_steps", lambda repository, token: world.steps_for)
    monkeypatch.setattr(carry, "git_changed_between", lambda repo: world.changed_between)
    monkeypatch.setattr(carry, "selector_integration_affected", lambda repo: world.integration_affected)
    monkeypatch.setattr(carry, "readers", readers_)
