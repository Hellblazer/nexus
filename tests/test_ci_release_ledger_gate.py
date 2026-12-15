# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-55r6o; .github/workflows/ci.yml,scripts/check_engine_release_floor.py
# class: A
"""nexus-55r6o: ci.yml must catch a blocking wire-contract-ledger
entry on any PR targeting main, before any tag exists, not just at publish
time.

Root cause this closes: release.yml's `--paired-deploy-auto` invocation of
`check_client_lag_ledger` has no CI-side bypass by design -- a non-additive
`docs/wire-contract-pending.md` `## Unshipped` entry fails that step CLOSED
on the tagged commit's FROZEN tree. A `workflow_dispatch` retry of the SAME
tag cannot pick up a ledger fix (`actions/checkout` pins `ref: inputs.tag`,
an immutable tag), so the only real remedies are (a) cut a fresh tag, or (b)
this job: run the identical ledger-only check on the PR that promotes to
main, while the tree is still mutable. Fires on ANY PR targeting main
(matching ci.yml's existing release-boundary precedent at the `test`
matrix's python-version expression), not just `release/*`-named branches --
a hand-named branch releasing to main is not exempt from either the full
pytest matrix or this gate. See `bd show nexus-55r6o`.

Shape pins, same discipline as `test_release_workflow_ci_evidence.py`: the
workflow is not executable in CI-of-CI, so these assertions on the parsed
YAML + raw text hold the load-bearing properties.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from tests._workflow_steps import find_step, load_workflow, run_step, step_index

WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "ci.yml"
JOB_NAME = "release-ledger-gate"
FANIN_JOB_NAME = "pytest-gate"


def _text() -> str:
    return WORKFLOW.read_text()


def _doc() -> dict:
    return yaml.safe_load(_text())


def test_workflow_parses_as_yaml() -> None:
    _doc()


def test_job_exists() -> None:
    doc = _doc()
    assert JOB_NAME in doc["jobs"], (
        f"ci.yml must carry a '{JOB_NAME}' job -- the pre-tag ledger check "
        "moved into PR-gated CI targeting main (nexus-55r6o)"
    )


#: The exact composed condition, matching ci.yml:389's existing
#: release-boundary precedent (`github.event_name == 'pull_request' &&
#: github.base_ref == 'main'`) verbatim -- deliberately NOT narrowed to
#: release/*-named head branches (a hand-named branch releasing to main
#: would otherwise silently skip the one gate built to catch it pre-tag).
_EXPECTED_CONDITION = "github.event_name == 'pull_request' && github.base_ref == 'main'"


def test_job_fires_on_every_pr_to_main() -> None:
    """The job-level `if:` must be the exact composed condition -- not just
    both clauses present under any connective. A substring-presence check on
    each clause alone would pass if `&&` were swapped for `||` (verified:
    mutating the connective to `||` and re-running this test goes red only
    with an exact-string / connective-aware assertion, never with a
    substring-only one), which would fire this job on EVERY pull_request
    event (any target branch) rather than scoping it to main -- a much
    bigger cost regression than the release/*-narrowing this test replaces."""
    job = _doc()["jobs"][JOB_NAME]
    condition = job.get("if", "").strip()
    assert condition == _EXPECTED_CONDITION
    # Belt-and-suspenders on the connective specifically, independent of
    # the exact-string check above: exactly one `&&`, zero `||`.
    assert condition.count("&&") == 1
    assert "||" not in condition
    # And the release/*-narrowing this replaces must be gone, not just
    # additionally-present alongside the broader condition.
    assert "release/" not in condition
    assert "head_ref" not in condition


def test_job_invokes_ledger_only_flag() -> None:
    """Must run the tree-static ledger check, not the network-probing
    default path or the paired-deploy modes."""
    job = _doc()["jobs"][JOB_NAME]
    run_lines = "\n".join(
        step.get("run", "") for step in job["steps"] if "run" in step
    )
    assert "check_engine_release_floor.py --ledger-only" in run_lines


def test_job_never_invokes_the_network_probing_paired_deploy_flags() -> None:
    """The whole design point (per AGENTS.md / the bead): cloud state at PR
    time is not publish-time state -- this job must never reach for
    --paired-deploy or --paired-deploy-auto, which probe the live managed
    service."""
    job = _doc()["jobs"][JOB_NAME]
    run_lines = "\n".join(
        step.get("run", "") for step in job["steps"] if "run" in step
    )
    assert "--paired-deploy" not in run_lines


def test_job_has_no_needs_dependency() -> None:
    """Standalone, cheap job -- no fan-in wiring, and critically no
    dependency on the doc-only `changes` predicate (a release PR always
    touches version-surface files, so gating on `changes` would be a no-op
    at best and a footgun at worst if that predicate's shape ever changes)."""
    job = _doc()["jobs"][JOB_NAME]
    assert "needs" not in job


def test_job_carries_a_timeout() -> None:
    job = _doc()["jobs"][JOB_NAME]
    assert job.get("timeout-minutes"), (
        "every job needs an explicit timeout -- an unbounded job can hang "
        "a release PR indefinitely"
    )


def test_job_makes_no_network_calls() -> None:
    """No curl/wget/gh-api-style egress in this job's steps -- the ledger
    check is git/filesystem-only by design (see check_client_lag_ledger)."""
    job = _doc()["jobs"][JOB_NAME]
    run_lines = "\n".join(
        step.get("run", "") for step in job["steps"] if "run" in step
    ).lower()
    for forbidden in ("curl ", "wget ", "gh release", "gh api"):
        assert forbidden not in run_lines, (
            f"unexpected network call ({forbidden!r}) in the pre-tag ledger "
            "gate -- this check must stay tree-static"
        )


# ── nexus-55r6o critic round: merge-blocking wiring, not advisory ─────────
#
# code-review found the job standalone (no branch-protection entry, no
# pytest-gate `needs:`) -- a red release-ledger-gate could not actually
# block a merge. THE FIX: wire it into pytest-gate's `needs:`, since
# pytest-gate IS main's required branch-protection check
# (scripts/check_release_ci_evidence.py's REQUIRED_CHECK_CONTEXTS ==
# ("pytest-gate",)). These tests pin BOTH halves of that wiring: the needs
# edge exists, AND the fan-in's shell logic actually enforces (not just
# references) the release-ledger-gate result -- requiring success on a
# main-targeting PR, tolerating skipped everywhere else (the same
# "skipped == success for branch protection" idiom the code==false branch
# above already uses for the other three legs).


def test_release_ledger_gate_is_in_pytest_gate_needs() -> None:
    """The load-bearing edge: without this, a red release-ledger-gate is
    invisible to the only check branch protection actually requires."""
    fanin = _doc()["jobs"][FANIN_JOB_NAME]
    assert JOB_NAME in fanin["needs"], (
        f"'{JOB_NAME}' must be a needs: dependency of '{FANIN_JOB_NAME}' -- "
        "without this edge, release-ledger-gate is advisory-only: a release "
        "PR can merge with it red (nexus-55r6o substantive-critic Critical "
        "finding)"
    )


_GH_EXPR_RE = re.compile(r"\$\{\{\s*(.+?)\s*\}\}")

#: A clean, code-changed, non-main baseline -- every leg succeeds, and
#: release-ledger-gate legitimately skipped (its own job-level `if:` is
#: false off a main-targeting PR). Individual tests override just the keys
#: they're exercising.
_BASE_VALUES = {
    "needs.changes.result": "success",
    "needs.changes.outputs.code": "true",
    "needs.test.result": "success",
    "needs.test-lint.result": "success",
    # nexus-q99w4: the docs-reader leg runs only on a doc-only diff.
    "needs.test-docs-readers.result": "skipped",
    "needs.release-ledger-gate.result": "skipped",
    # nexus-rpaat: no integration tests affected, so that job skipped.
    "needs.changes.outputs.integration_any": "false",
    "needs.test-integration-affected.result": "skipped",
    # nexus-jh1f2 cut 4: one integration shard, so the whole-family floor job skips.
    "needs.changes.outputs.integration_shards": "[1]",
    "needs.integration-release-floor.result": "skipped",
    # nexus-zzkko: the always-run mcpb resolve gate (resolves only when its inputs changed).
    "needs.mcpb-resolve-gate.result": "success",
    "needs.constraints-resolve-gate.result": "success",
    # RDR-258 Phase 4: the plugin ledger job runs only when the plugin surface changed (or on a PR into main).
    "needs.plugin-ledger-gate.result": "skipped",
    "needs.changes.outputs.plugin": "false",
    # nexus-zzbtl.9: no release-PR carry, so every job runs and none is accepted as skipped.
    "needs.changes.outputs.carry": "false",
    "needs.changes.outputs.test_run": "true",
    "needs.changes.outputs.lint_carry": "false",
    "needs.changes.outputs.integration_carry": "false",
    "github.event_name": "push",
    "github.base_ref": "",
}


def _find_step(job: dict, name_prefix: str) -> dict:
    for step in job["steps"]:
        if step.get("name", "").startswith(name_prefix):
            return step
    raise AssertionError(
        f"no step named like {name_prefix!r} found in job {FANIN_JOB_NAME!r} "
        "-- the workflow was restructured; update this test's pointer"
    )


def _render(run_text: str, values: dict[str, str]) -> str:
    """Substitute every ``${{ <expr> }}`` the same way GitHub Actions
    inlines them before invoking the shell -- same discipline as
    test_dorny_guard_shell_logic.py's identically-named helper: this
    exercises the ACTUAL run: text, not a hand-copied duplicate that could
    drift from it."""
    def repl(m: re.Match[str]) -> str:
        expr = m.group(1).strip()
        if expr not in values:
            raise KeyError(
                f"script references {expr!r} but the test fixture supplied "
                f"no value for it (have: {sorted(values)}) -- the fan-in's "
                "run: block changed shape; update _BASE_VALUES"
            )
        return values[expr]

    return _GH_EXPR_RE.sub(repl, run_text)


def _pytest_gate_script(**overrides: str) -> str:
    job = _doc()["jobs"][FANIN_JOB_NAME]
    step = _find_step(job, "Verify the pytest suite")
    values = {**_BASE_VALUES, **overrides}
    if (values["github.event_name"], values["github.base_ref"]) == ("pull_request", "main"):
        if "needs.plugin-ledger-gate.result" not in overrides:
            values["needs.plugin-ledger-gate.result"] = "success"  # it always runs there; its cases: test_plugin_ledger_gate_wiring
    return _render(step["run"], values)


def _run(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True,
    )


def test_fanin_requires_release_ledger_success_on_main_pr() -> None:
    """A PR targeting main with release-ledger-gate reporting anything but
    success must fail the fan-in -- this is the actual merge-blocking
    mechanism, exercised as real bash, not just present in the YAML text."""
    for bad_result in ("skipped", "failure", "cancelled"):
        proc = _run(_pytest_gate_script(**{
            "github.event_name": "pull_request",
            "github.base_ref": "main",
            "needs.release-ledger-gate.result": bad_result,
        }))
        assert proc.returncode == 1, (bad_result, proc.stdout, proc.stderr)
        assert "release-ledger-gate" in proc.stdout + proc.stderr


def test_fanin_passes_on_main_pr_when_release_ledger_succeeds() -> None:
    proc = _run(_pytest_gate_script(**{
        "github.event_name": "pull_request",
        "github.base_ref": "main",
        "needs.release-ledger-gate.result": "success",
    }))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert "pytest-gate: PASS" in proc.stdout


def test_fanin_tolerates_release_ledger_skip_off_main_pr() -> None:
    """The idiom under test: `skipped` is CORRECT (not a failure) whenever
    release-ledger-gate's own `if:` legitimately did not fire -- develop
    push, or a PR targeting develop."""
    for event_name, base_ref in (("push", ""), ("pull_request", "develop")):
        proc = _run(_pytest_gate_script(**{
            "github.event_name": event_name,
            "github.base_ref": base_ref,
            "needs.release-ledger-gate.result": "skipped",
        }))
        assert proc.returncode == 0, (event_name, base_ref, proc.stdout, proc.stderr)


def test_fanin_still_fails_on_genuine_release_ledger_failure_off_main_pr() -> None:
    """Tolerating `skipped` off a main PR must not widen into tolerating a
    genuine failure there too -- a red release-ledger-gate on, say, a
    develop-bound PR (if it ever ran there) must still fail the fan-in."""
    proc = _run(_pytest_gate_script(**{
        "github.event_name": "pull_request",
        "github.base_ref": "develop",
        "needs.release-ledger-gate.result": "failure",
    }))
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "release-ledger-gate" in proc.stdout + proc.stderr


def test_fanin_blocks_a_main_pr_when_the_mcpb_resolve_gate_did_not_succeed() -> None:
    """nexus-zzkko (Sam 2026-10-24): the release PR cannot merge with Desktop bundle pins that
    do not resolve. Exercised as real bash, like the release-ledger case above."""
    for bad_result in ("failure", "cancelled", "skipped"):
        proc = _run(_pytest_gate_script(**{
            "github.event_name": "pull_request",
            "github.base_ref": "main",
            "needs.release-ledger-gate.result": "success",
            "needs.mcpb-resolve-gate.result": bad_result,
        }))
        assert proc.returncode == 1, (bad_result, proc.stdout, proc.stderr)
        assert "mcpb-resolve-gate" in proc.stdout + proc.stderr


def test_fanin_only_warns_on_a_failed_mcpb_resolve_off_the_release_pr() -> None:
    proc = _run(_pytest_gate_script(**{"needs.mcpb-resolve-gate.result": "failure"}))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert "::warning::mcpb-resolve-gate" in proc.stdout + proc.stderr


def test_fanin_blocks_a_main_pr_when_the_constraints_resolve_gate_did_not_succeed() -> None:
    """nexus-imhgf: the release PR cannot merge with an install lock that does not resolve on every supported
    target. Same rule as the mcpb resolve gate, exercised as real bash."""
    for bad_result in ("failure", "cancelled", "skipped"):
        proc = _run(_pytest_gate_script(**{
            "github.event_name": "pull_request",
            "github.base_ref": "main",
            "needs.release-ledger-gate.result": "success",
            "needs.constraints-resolve-gate.result": bad_result,
        }))
        assert proc.returncode == 1, (bad_result, proc.stdout, proc.stderr)
        assert "constraints-resolve-gate" in proc.stdout + proc.stderr


def test_fanin_only_warns_on_a_failed_constraints_resolve_off_the_release_pr() -> None:
    proc = _run(_pytest_gate_script(**{"needs.constraints-resolve-gate.result": "failure"}))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert "::warning::constraints-resolve-gate" in proc.stdout + proc.stderr


@pytest.mark.parametrize(("filter_output", "exit_code"), [("true", 0), ("false", 0), ("", 1), ("garbage", 1), ("TRUE", 1)])
def test_the_constraints_resolve_guard_step_fails_loud_on_an_unusable_filter_output(filter_output: str, exit_code: int) -> None:
    """nexus-imhgf: run the guard step's own `run:` body with the paths filter's output set to each value. Only true
    and false are answers; an empty or malformed output must fail the job, never read as 'nothing changed' and skip
    the resolve under a green check."""
    job = load_workflow("ci.yml")["jobs"]["constraints-resolve-gate"]
    guard = find_step(job, "Verify the constraints predicate is usable")
    proc = run_step(guard, {"steps.changes.outputs.constraints": filter_output})
    assert proc.returncode == exit_code, (filter_output, proc.stdout, proc.stderr)
    if exit_code:
        assert "::error::" in proc.stdout + proc.stderr


def test_the_constraints_resolve_job_always_reports_and_resolves_only_when_the_filter_says_so() -> None:
    """Actions evaluates these, so they stay structural: the job has no job-level `if` (pytest-gate sees a result
    whether or not the lock inputs changed), the guard runs unconditionally and before the resolve, and the resolve
    is conditioned on the filter's `true`."""
    doc = load_workflow("ci.yml")
    job = doc["jobs"]["constraints-resolve-gate"]
    assert "if" not in job, "the job itself always runs"
    assert "constraints-resolve-gate" in doc["jobs"]["pytest-gate"]["needs"]
    filt = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("dorny/paths-filter@"))
    paths = yaml.safe_load(filt["with"]["filters"])["constraints"]
    assert set(paths) >= {"src/nexus/_install/constraints.txt", "src/nexus/_install/overrides.txt", "uv.lock",
                          "pyproject.toml", "tests/e2e/constraints-resolve-gate.sh", "tests/e2e/lib/python.sh"}
    guard = find_step(job, "Verify the constraints predicate is usable")
    resolve = find_step(job, "tests/e2e/constraints-resolve-gate.sh")
    assert "if" not in guard, "the fail-loud step runs every time"
    assert resolve["if"] == "steps.changes.outputs.constraints == 'true'"
    assert step_index(job, "Verify the constraints predicate is usable") < step_index(job, "tests/e2e/constraints-resolve-gate.sh")
