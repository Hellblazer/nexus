# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shape of ci.yml's release-PR carry (nexus-zzbtl.9; owner: release).

The behaviour is scripts/release_pr_carry.py (tests/scripts/test_release_pr_carry.py). This pins the wiring around
it: no job or required check is renamed, no matrix block holds a carry expression, a unit that can be carried looks itself up
first and skips every later step (so it still ends ``success``), ``pytest-gate`` accepts a carried unit only on proof that the
previous head's same unit concluded ``success`` and re-reads that check run by id, and the carry is off unless the repository
variable says ``on``.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CI_YML = ROOT / ".github" / "workflows" / "ci.yml"
_spec = importlib.util.spec_from_file_location("release_pr_carry_shape_under_test", ROOT / "scripts" / "release_pr_carry.py")
carry = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
sys.modules["release_pr_carry_shape_under_test"] = carry
_spec.loader.exec_module(carry)  # type: ignore[union-attr]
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
HOST_PROBE = "Host binaries present (labrun-owz)"

#: job id -> the check-run name its first step looks itself up under in the ``carry_units`` output.
CARRY_UNITS: dict[str, str] = {
    "test": "pytest (Python ${{ matrix.python-version }}, shard ${{ matrix.shard }}/6)",
    "test-integration-affected": "pytest (integration, affected, shard ${{ matrix.shard }}/${{ strategy.job-total }})",
    "integration-release-floor": "integration release floor (all shards)",
}


def _split_top(expr: str, op: str) -> list[str]:
    """Split a ``${{ }}`` expression at a top-level ``op`` (outside parentheses and single-quoted strings)."""
    parts, depth, quoted, cur, i = [], 0, False, "", 0
    while i < len(expr):
        ch = expr[i]
        if quoted:
            cur += ch
            if ch == "'":
                if expr[i + 1:i + 2] == "'":
                    cur += "'"
                    i += 1
                else:
                    quoted = False
        elif ch == "'":
            quoted, cur = True, cur + ch
        elif ch == "(":
            depth, cur = depth + 1, cur + ch
        elif ch == ")":
            depth, cur = depth - 1, cur + ch
        elif depth == 0 and expr.startswith(op, i):
            parts.append(cur)
            cur, i = "", i + len(op) - 1
        else:
            cur += ch
        i += 1
    parts.append(cur)
    return parts


def _guarded(cond: str, guard: str) -> bool:
    """True when the step condition cannot be true on a carried unit: every top-level ``||`` branch has ``guard`` as a ``&&`` term."""
    e = cond.strip()
    if e.startswith("${{") and e.endswith("}}"):
        e = e[3:-2].strip()
    if not e:
        return False
    return all(any(term.strip() == guard for term in _split_top(branch, "&&")) for branch in _split_top(e, "||"))


@pytest.mark.parametrize("cond,ok", [
    ("steps.carry.outputs.carried != 'true'", True),
    ("always() && steps.carry.outputs.carried != 'true'", True),
    ("${{ !cancelled() && matrix.python-version == '3.12' && steps.carry.outputs.carried != 'true' }}", True),
    ("(a || b) && steps.carry.outputs.carried != 'true'", True),
    ("a || steps.carry.outputs.carried != 'true'", False),
    ("a && steps.carry.outputs.carried != 'true' || b", False),
    ("failure() || always() && steps.carry.outputs.carried != 'true'", False),
    ("a && steps.carry.outputs.carried != 'true' || b && steps.carry.outputs.carried != 'true'", True),
    ("a && (b || steps.carry.outputs.carried != 'true')", False),
    ("a && 'x || y' == z", False),
    ("", False),
    ("always()", False),
])
def test_the_guard_parser_rejects_a_top_level_or_that_bypasses_the_guard(cond: str, ok: bool):
    assert _guarded(cond, GUARD) is ok



def _gate_step() -> dict:
    return next(s for s in JOBS["pytest-gate"]["steps"] if s.get("id") == "verdict")


def _gate_script() -> str:
    return _gate_step()["run"]


def _carry_step() -> dict:
    found = [s for s in JOBS["changes"]["steps"] if s.get("id") == "carry"]
    assert len(found) == 1 and "release_pr_carry.py" in found[0]["run"], "the changes job's carry decision is one step, id carry"
    assert "shadow" not in found[0]["run"]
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


def test_no_unused_carry_rerun_output():
    assert "carry_rerun" not in JOBS["changes"]["outputs"] and "carry_rerun" not in TEXT


def test_the_carry_step_reads_before_and_head_and_the_event_shape():
    run = _carry_step()["run"]
    for needle in ("github.event.before", "github.event.pull_request.head.sha", "steps.tested.outputs.base",
                   "github.event.action", "--event", "--action", "--base-ref", "--tested-base", "--head",
                   "--before", "--output"):
        assert needle in run, needle
    assert _carry_step()["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert _carry_step()["env"]["NX_BASE_REF"] == "${{ github.base_ref }}"
    assert '--base-ref "$NX_BASE_REF"' in run and "github.base_ref" not in run, "a branch name never goes into the script text"
    assert JOBS["changes"]["permissions"]["checks"] == "read"
    assert JOBS["changes"]["permissions"]["actions"] == "read", "the workflow-run lookup that names this workflow's check suites"


def test_the_carry_step_runs_after_the_integration_selection_and_never_continues_on_error():
    steps = JOBS["changes"]["steps"]
    assert [s.get("id") for s in steps].index("integration") < steps.index(_carry_step())
    assert not _carry_step().get("continue-on-error"), "a crashed carry must fail the job, never read as empty outputs"


@pytest.mark.parametrize("output", ["carry", "carry_proof", "carry_units", "test_changed_files"])
def test_every_carry_output_is_declared_on_the_changes_job(output: str):
    declared = JOBS["changes"]["outputs"]
    assert declared[output] == f"${{{{ steps.carry.outputs.{output} }}}}"


# --- shadow mode (nexus-zzbtl.12): report what the carry would do while its switch is off ---------------------

def _shadow_steps() -> tuple[dict, dict]:
    steps = JOBS["changes"]["steps"]
    run = [s for s in steps if "release_pr_carry.py shadow" in s.get("run", "")]
    up = [s for s in steps if str(s.get("with", {}).get("name", "")).startswith("carry-shadow-")]
    assert len(run) == 1 and len(up) == 1, "one shadow step and one record upload"
    return run[0], up[0]


def test_the_shadow_runs_only_on_a_synchronize_into_main_with_the_switch_off_and_after_the_real_decision():
    shadow, up = _shadow_steps()
    cond = shadow["if"]
    for need in ("github.event_name == 'pull_request'", "github.base_ref == 'main'", "github.event.action == 'synchronize'",
                 "vars.NX_RELEASE_PR_CARRY != 'on'"):
        assert need in cond, need
    steps = JOBS["changes"]["steps"]
    assert steps.index(_carry_step()) < steps.index(shadow) < steps.index(up)
    assert "steps.tested.outputs.base" in shadow["run"] and shadow["env"]["NX_BASE_REF"] == "${{ github.base_ref }}"
    assert "github.base_ref" not in shadow["run"] and "--json" in shadow["run"] and "--summary" in shadow["run"]


def test_the_shadow_cannot_fail_the_job():
    shadow, up = _shadow_steps()
    assert shadow["continue-on-error"] is True and up["continue-on-error"] is True
    assert shadow["timeout-minutes"] <= 5
    assert "--output" not in shadow["run"] and "GITHUB_OUTPUT" not in shadow["run"], "it writes no step output"


def test_the_shadow_changes_nothing_no_output_no_if_no_env_reads_it():
    """The shadow step has no id, no job output names it, and nothing in the workflow refers to it or to its record file."""
    shadow, up = _shadow_steps()
    assert "id" not in shadow and "id" not in up
    assert not re.search(r"carry-shadow|shadow", json.dumps(JOBS["changes"]["outputs"]))
    others = [(j, s.get("name") or s.get("uses")) for j, job in JOBS.items() for s in job.get("steps", [])
              if s is not shadow and s is not up and re.search(r"carry-shadow|carry_shadow|release_pr_carry\.py shadow", json.dumps(s))]
    assert not others, others
    for j, job in JOBS.items():
        assert "carry-shadow" not in str(job.get("if", "")) and "shadow" not in str(job.get("needs", ""))
    assert "shadow" not in re.sub(r"#.*", "", json.dumps(JOBS["pytest-gate"]))
    # a carry decision never reads the shadow record: the artifact names ci.yml really uploads, rendered with a sha, go through the
    # parser the decision uses, and only the carry-base one is a tested base
    sha = "a" * 40
    base_up = [s for s in JOBS["changes"]["steps"] if str(s.get("with", {}).get("name", "")).startswith("carry-base-")]
    assert len(base_up) == 1
    base_name = base_up[0]["with"]["name"].replace("${{ steps.tested.outputs.base }}", sha)
    shadow_name = up["with"]["name"].replace("${{ github.event.pull_request.head.sha }}", sha)
    assert base_name == f"carry-base-{sha}" and shadow_name == f"carry-shadow-{sha}"
    assert carry.bases_from_artifacts([{"name": shadow_name}]) == []
    assert carry.bases_from_artifacts([{"name": base_name}, {"name": shadow_name}]) == [sha]


def test_the_shadow_record_is_uploaded_under_the_head_sha_after_a_failed_shadow_too():
    shadow, up = _shadow_steps()
    assert up["with"]["name"] == "carry-shadow-${{ github.event.pull_request.head.sha }}"
    assert up["with"]["path"] == "carry-shadow.json" and "carry-shadow.json" in shadow["run"]
    assert "hashFiles('carry-shadow.json') != ''" in up["if"] and "!cancelled()" in up["if"]
    assert "actions/upload-artifact@" in up["uses"] and up["with"]["overwrite"] is True, "a rerun of the same sha replaces its record"


def test_the_switch_on_still_runs_the_real_decision_with_no_shadow():
    assert "vars.NX_RELEASE_PR_CARRY == 'on'" in _carry_step()["run"]
    real = _carry_step()
    assert not real.get("if") and "shadow" not in json.dumps(real).lower(), "the real decision step knows nothing of the shadow"
    assert "--enabled" in real["run"] and "--json" not in real["run"]


# --- a carried unit starts, finds its name, skips every later step and ends success ------------------------

@pytest.mark.parametrize("job,unit", sorted(CARRY_UNITS.items()))
def test_a_carry_capable_job_looks_itself_up_first_and_guards_every_later_step(job: str, unit: str):
    steps = JOBS[job]["steps"]
    # The host probe (tests/test_ci_host_probe.py: first and unconditional in every pool job) is the one step ahead of the lookup.
    at = 1 if str(steps[0].get("name", "")).startswith(HOST_PROBE) else 0
    first = steps[at]
    assert all(s.get("id") != "carry" for s in steps[:at] + steps[at + 1:])
    assert first["id"] == "carry" and first["env"]["NX_UNIT"] == unit
    assert first["env"]["NX_CARRY_UNITS"] == "${{ needs.changes.outputs.carry_units }}"
    assert "changes" in JOBS[job]["needs"]
    unguarded = [str(s.get("name") or s.get("uses")) for s in steps[at + 1:] if not _guarded(str(s.get("if", "")), GUARD)]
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


def _lookup(job: str, units: str, matrix: dict[str, object]) -> subprocess.CompletedProcess:
    """Run job's carry lookup step as written in ci.yml, its NX_UNIT rendered for ``matrix``, against a ``carry_units`` string."""
    step = next(s for s in JOBS[job]["steps"] if s.get("id") == "carry")
    unit = _render(step["env"]["NX_UNIT"], **matrix)
    env = dict(os.environ, NX_CARRY_UNITS=units, NX_UNIT=unit)
    return subprocess.run(["bash", "-c", step["run"].replace('| tee -a "$GITHUB_OUTPUT"', "")], env=env, capture_output=True, text=True)


LOOKUP_CASES: list[tuple[str, dict[str, object], str, str]] = [
    # job, matrix, a name this job's lookup must find, another carried unit's name it must not find
    ("test", {"matrix.python-version": "3.12", "matrix.shard": 1}, "pytest (Python 3.12, shard 1/6)", "pytest (Python 3.12, shard 2/6)"),
    ("test-integration-affected", {"matrix.shard": 2, "strategy.job-total": 3}, "pytest (integration, affected, shard 2/3)",
     "pytest (integration, affected, shard 3/3)"),
    ("integration-release-floor", {}, "integration release floor (all shards)", "pytest (integration, affected, shard 1/3)"),
]


@pytest.mark.parametrize("job,matrix,own,other", LOOKUP_CASES, ids=[c[0] for c in LOOKUP_CASES])
def test_the_lookup_step_answers_true_only_for_a_named_unit(job: str, matrix: dict, own: str, other: str):
    """Pinned for every carry-capable job: a lookup that always answers carried skips a job whose result was never earned."""
    def answer(units: str) -> str:
        out = _lookup(job, units, matrix)
        assert out.returncode == 0, out.stderr
        return out.stdout.strip()
    assert answer(json.dumps([own, other])) == "carried=true"
    assert answer(json.dumps([other])) == "carried=false"
    assert answer("") == "carried=false"
    assert answer("[]") == "carried=false"
    assert answer(json.dumps([own + " x"])) == "carried=false", "a name that merely starts with this unit's is not this unit"


def test_every_carry_capable_job_is_a_lookup_case():
    assert {c[0] for c in LOOKUP_CASES} == set(CARRY_UNITS)


def test_the_whole_run_fan_in_skips_itself_and_its_download_is_harmless_when_shards_were_carried():
    steps = JOBS["pytest-gate"]["steps"]
    fan = next(s for s in steps if str(s.get("name", "")).startswith("Whole-run gate"))
    dl = next(s for s in steps if str(s.get("name", "")).startswith("Fetch every shard's DDL report"))
    # The fan-in skips itself on the first line of its run (its `if` is pinned by the DDL and storage-touch wiring lints); the
    # download of a pattern that matches no artifact succeeds with nothing, so it keeps its pinned `if` too.
    assert fan["env"]["NX_CARRY"] == "${{ needs.changes.outputs.carry }}"
    first = fan["run"].splitlines()[0]
    assert first.startswith('if [ "$NX_CARRY" = "true" ]; then') and first.rstrip().endswith("exit 0; fi")
    assert fan["run"].index("exit 0; fi") < fan["run"].index("scripts/ci_gate_fan_in.py")
    assert "carry" not in dl["if"]


# --- the check-run names the script's proof is keyed by ------------------------------------------------------

def _render(template: str, **ctx: object) -> str:
    """Fill ``${{ matrix.x }}`` and ``${{ strategy.job-total }}`` and the one ``format()`` the integration job name uses."""
    def one(m: re.Match) -> str:
        return str(ctx[m.group(1)])
    out = re.sub(r"\$\{\{\s*([\w.\-]+)\s*\}\}", one, template)
    m = re.fullmatch(r"\$\{\{ strategy\.job-total > 1 && format\('([^']*)', matrix\.shard, strategy\.job-total\) \|\| '([^']*)' \}\}", template)
    if m:
        return (m.group(1).format(ctx["matrix.shard"], ctx["strategy.job-total"]) if ctx["strategy.job-total"] > 1 else m.group(2))
    return out


def _literal_pythons(job: dict) -> list[str]:
    raw = job["strategy"]["matrix"]["python-version"]
    if isinstance(raw, list):
        return raw
    return json.loads(re.search(r"fromJSON\('(\[[^']*\])'\)", raw).group(1))  # the release-PR arm: the first fromJSON literal


def test_the_job_names_ci_yml_renders_are_the_names_the_script_keys_its_proof_by():
    test, lint = JOBS["test"], JOBS["test-lint"]
    shards, groups = test["strategy"]["matrix"]["shard"], lint["strategy"]["matrix"]["group"]
    assert len(shards) == carry.SHARDS and len(groups) == len(carry.LINT_NAMES)
    pythons = _literal_pythons(test)
    assert tuple(pythons) == carry.PYTHONS_MAIN, "the release-PR arm of the python matrix"
    legs = {_render(test["name"], **{"matrix.python-version": py, "matrix.shard": s}) for py in pythons for s in shards}
    assert legs == {carry.leg_name(py, s) for py in carry.PYTHONS_MAIN for s in range(1, carry.SHARDS + 1)}
    assert {_render(lint["name"], **{"matrix.group": g}) for g in groups} == set(carry.LINT_NAMES)
    n_int = len(carry.INTEGRATION_NAMES) - 1
    integ = {_render(JOBS["test-integration-affected"]["name"], **{"matrix.shard": s, "strategy.job-total": n_int})
             for s in range(1, n_int + 1)}
    assert integ | {JOBS["integration-release-floor"]["name"]} == set(carry.INTEGRATION_NAMES)
    assert JOBS["pytest-gate"]["name"] == carry.GATE_NAME
    changed = {_render(JOBS["test-carry-changed"]["name"], **{"matrix.python-version": py})
               for py in JOBS["test-carry-changed"]["strategy"]["matrix"]["python-version"]}
    assert changed == set(carry.CHANGED_JOBS)


@pytest.mark.parametrize("job,unit", sorted(CARRY_UNITS.items()))
def test_each_carry_unit_name_a_job_looks_up_is_one_the_script_can_carry(job: str, unit: str):
    names = set(carry.LINT_NAMES) | set(carry.INTEGRATION_NAMES) | {carry.leg_name(py, s) for py in carry.PYTHONS_MAIN for s in range(1, carry.SHARDS + 1)}
    probe = {"matrix.python-version": "3.12", "matrix.shard": 1, "strategy.job-total": 3}
    assert _render(unit, **probe) in names


def test_the_lint_family_is_not_carried_so_its_job_has_no_lookup_and_no_guard():
    """The changelog lints read the files a changelog push changes, so both lint groups always run."""
    assert not [u for u in carry._units(carry.PYTHONS_MAIN) if set(u.names) & set(carry.LINT_NAMES)]
    assert all(s.get("id") != "carry" and "steps.carry" not in str(s.get("if", "")) for s in JOBS["test-lint"]["steps"])


# --- the base each pull-request run tested ------------------------------------------------------------------

def _step(job: str, name_prefix: str) -> dict:
    return next(s for s in JOBS[job]["steps"] if str(s.get("name", "")).startswith(name_prefix))


def test_every_pull_request_run_into_main_records_its_tested_base_before_the_carry_decision():
    steps = JOBS["changes"]["steps"]
    tested, upload = _step("changes", "Record the base this run tests"), _step("changes", "Upload the tested base")
    assert tested["id"] == "tested" and tested["if"] == "github.event_name == 'pull_request' && github.base_ref == 'main'"
    assert steps.index(tested) < steps.index(upload) < steps.index(_carry_step())
    assert upload["if"] == "steps.tested.outputs.base != ''"
    assert upload["with"]["name"] == "carry-base-${{ steps.tested.outputs.base }}" and upload["with"]["overwrite"] is True
    assert "actions/upload-artifact@" in upload["uses"]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def _run_tested_step(repo: Path) -> tuple[int, str, str]:
    out = repo / "gh_out"
    out.write_text("")
    r = subprocess.run(["bash", "-c", _step("changes", "Record the base this run tests")["run"]], cwd=repo,
                       env=dict(os.environ, GITHUB_OUTPUT=str(out)), capture_output=True, text=True)
    return r.returncode, out.read_text(), r.stdout + r.stderr


def test_the_tested_base_is_the_first_parent_of_the_checked_out_merge_commit(tmp_path: Path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a").write_text("a")
    _git(repo, "add", "a")
    _git(repo, "commit", "-q", "-m", "base")
    old_base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "-b", "pr")
    (repo / "b").write_text("b")
    _git(repo, "add", "b")
    _git(repo, "commit", "-q", "-m", "pr")
    _git(repo, "checkout", "-q", "main")
    (repo / "c").write_text("c")
    _git(repo, "add", "c")
    _git(repo, "commit", "-q", "-m", "main moved")
    moved_base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge ref", "pr")  # what refs/pull/N/merge is: parent 1 = the base tip merged onto
    assert _git(repo, "rev-parse", "HEAD^1") == moved_base != old_base
    rc, out, log = _run_tested_step(repo)
    assert rc == 0, log
    assert out.strip() == f"base={moved_base}"
    assert (repo / "carry-base.txt").read_text().strip() == moved_base


def test_a_checkout_that_is_not_a_merge_commit_records_no_base(tmp_path: Path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a").write_text("a")
    _git(repo, "add", "a")
    _git(repo, "commit", "-q", "-m", "one")
    rc, out, log = _run_tested_step(repo)
    assert rc == 0, log
    assert out.strip() == "" and not (repo / "carry-base.txt").exists()


# --- the changelog-readers job ------------------------------------------------------------------------------

SETUP_FIRST, SETUP_LAST, SETUP_SKIPPED = "Host binaries present (labrun-owz)", "Install project + dev deps", "Bytecode to /dev/shm"
NEW_GUARD = "needs.changes.outputs.test_changed_files != ''"


def _swap_guard(step: dict) -> dict:
    s = copy.deepcopy(step)
    cond = str(s.get("if", ""))
    if cond == GUARD:
        s.pop("if")
        s["if"] = NEW_GUARD
    elif cond:
        s["if"] = cond.replace(" && " + GUARD, " && " + NEW_GUARD)
    return s


def _test_job_setup_steps() -> list[dict]:
    steps = JOBS["test"]["steps"]
    names = [str(s.get("name")) for s in steps]
    lo = next(i for i, n in enumerate(names) if n.startswith(SETUP_FIRST))
    hi = next(i for i, n in enumerate(names) if n.startswith(SETUP_LAST))
    return [s for s in steps[lo:hi + 1] if not str(s.get("name", "")).startswith(SETUP_SKIPPED) and s.get("id") != "carry"]


def test_the_readers_job_starts_on_every_release_pr_run_while_carry_is_on_and_not_on_a_carry_alone():
    job = JOBS["test-carry-changed"]
    assert "test-carry-changed" not in PINNED_NAMES
    cond = job["if"]
    for need in ("vars.NX_RELEASE_PR_CARRY == 'on'", "github.event_name == 'pull_request'", "github.base_ref == 'main'",
                 "needs.changes.outputs.code == 'true'"):
        assert need in cond, need
    assert "needs.changes.outputs.carry" not in cond and "test_changed_files" not in cond, "a full run's push must leave a success too"
    assert set(job["needs"]) == {"changes", "service-jar"}
    assert job["env"]["NX_T2_SUBSTRATE_EXPECTED"] == "1"


def test_the_readers_job_matrix_is_a_literal_list_of_the_two_pythons():
    assert JOBS["test-carry-changed"]["strategy"]["matrix"] == {"python-version": ["3.12", "3.13"]}
    assert JOBS["test-carry-changed"]["strategy"]["fail-fast"] is False


def test_the_readers_job_runs_on_the_shard_legs_runner_label():
    assert JOBS["test-carry-changed"]["runs-on"] == JOBS["test"]["runs-on"]
    assert "ubuntu-latest" in JOBS["test"]["runs-on"] and "lab-6c18g" in JOBS["test"]["runs-on"]


def test_the_readers_job_setup_steps_are_the_test_jobs_with_only_the_guard_changed():
    job_steps = JOBS["test-carry-changed"]["steps"]
    expected = [_swap_guard(s) for s in _test_job_setup_steps()]
    assert len(expected) >= 12, "the setup list went missing"
    assert job_steps[:-1] == expected


def test_every_readers_job_step_is_skipped_when_there_are_no_files_so_the_job_still_ends_success():
    # The host probe is the exception: tests/test_ci_host_probe.py requires it first and unconditional in every pool job.
    for s in JOBS["test-carry-changed"]["steps"]:
        if str(s.get("name", "")).startswith(HOST_PROBE):
            assert s["if"] == "runner.environment == 'self-hosted'"
            continue
        assert _guarded(str(s.get("if", "")), NEW_GUARD), s.get("name") or s.get("uses")


def test_the_readers_run_step_passes_the_files_as_an_array_and_never_as_an_unquoted_word():
    run_step = JOBS["test-carry-changed"]["steps"][-1]
    run = run_step["run"]
    assert 'read -r -a files <<< "$NX_CARRY_FILES"' in run
    assert '"${files[@]}"' in run
    assert "run-changed" in run and "scripts/release_pr_carry.py" in run
    stray = [m for m in re.finditer(r"\$NX_CARRY_FILES|\$\{NX_CARRY_FILES", run) if run[max(0, m.start() - 1):m.start()] != '"']
    assert not stray, "$NX_CARRY_FILES unquoted"
    assert run_step["env"]["NX_CARRY_FILES"] == "${{ needs.changes.outputs.test_changed_files }}"
    assert re.search(r"^\s*workers=4$", run, re.M), "-n 4 on every runner: the ~1563 s census does not fit 35 minutes serially on hosted"
    assert JOBS["test-carry-changed"]["timeout-minutes"] == 35


# --- pytest-gate's non-vacuity on a carry -------------------------------------------------------------------

def test_the_gate_can_read_check_runs_and_has_a_token():
    perms = JOBS["pytest-gate"]["permissions"]
    assert perms["checks"] == "read"
    assert _gate_step()["env"]["GH_TOKEN"] == "${{ github.token }}"


def test_the_gate_reads_the_carry_proof_and_demands_success_on_the_previous_head():
    env = _gate_step()["env"]
    assert env["NX_CARRY_PROOF"] == "${{ needs.changes.outputs.carry_proof }}"
    assert env["NX_CARRY_UNITS"] == "${{ needs.changes.outputs.carry_units }}"
    assert '.get("conclusion") != "success"' in _gate_script()


def test_the_gate_steps_the_carry_reads_on_the_previous_head_are_the_steps_ci_yml_names():
    """A renamed step would make every carry read 'absent' and fall back to a full run: safe, but it would turn the carry off for good."""
    names = [str(s.get("name")) for s in JOBS["pytest-gate"]["steps"]]
    assert carry.VERIFY_STEP in names and carry.WHOLE_RUN_STEP in names
    assert carry.GATE_NAME == JOBS["pytest-gate"]["name"]
    assert JOBS["changes"]["permissions"]["actions"] == "read", "GET /actions/jobs/{id}"


def test_the_gate_has_no_default_pass_for_a_carry():
    """An unproven carry must reach an ``exit 1``: the check is a Python snippet that exits nonzero."""
    m = re.search(r"python3 - <<'PY'(.*?)\nPY\n", _gate_script(), re.S)
    assert m, "the gate carries its proof check as an inline python3 snippet"
    body = m.group(1)
    assert "sys.exit(1)" in body and "NX_CARRY_UNITS" in body and "NX_CARRY_PROOF" in body
    assert "check-runs/" in body and "head_sha" in body, "the proof is re-read by id from the API"


def test_the_changes_job_header_names_the_owner_and_the_switch():
    assert re.search(r"owner:? release", TEXT, re.I)
    assert "NX_RELEASE_PR_CARRY" in TEXT


# --- the verdict step, executed -----------------------------------------------------------------------------

CARRIED = ([f"pytest (Python {py}, shard {s}/6)" for py in ("3.12", "3.13") for s in range(1, 7)]
           + [f"pytest (integration, affected, shard {s}/3)" for s in (1, 2, 3)] + ["integration release floor (all shards)"])
SHA = "a" * 40


def _fake_gh(tmp_path: Path, rows: dict[int, str | None]) -> Path:
    """A ``gh`` on PATH that answers ``gh api repos/R/check-runs/<id> --jq ...`` from files, or fails for a missing id."""
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    data = tmp_path / "rows"
    data.mkdir(exist_ok=True)
    for rid, line in rows.items():
        if line is not None:
            (data / str(rid)).write_text(line + "\n")
    gh = d / "gh"
    gh.write_text(f'#!/bin/bash\nid="${{2##*/}}"\n[ -f "{data}/$id" ] && exec cat "{data}/$id"\necho "HTTP 404" >&2\nexit 1\n')
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    return d


def _run_gate(tmp_path: Path, rows: dict[int, str | None] | None = None, proof: dict | None = None, **over: str) -> tuple[int, str]:
    """Run pytest-gate's verdict step under bash with its ``${{ }}`` references filled from ``vals`` and a fake ``gh``."""
    ids = {n: i + 100 for i, n in enumerate(CARRIED)}
    proof = proof if proof is not None else {n: {"sha": SHA, "conclusion": "success", "id": ids[n]} for n in CARRIED}
    rows = rows if rows is not None else {ids[n]: f"{n}\tsuccess\t{SHA}" for n in CARRIED}
    vals = {
        "needs.changes.result": "success", "needs.changes.outputs.code": "true", "needs.changes.outputs.carry": "true",
        "needs.test-carry-changed.result": "success",
        "needs.changes.outputs.integration_any": "true", "needs.changes.outputs.integration_shards": "[1,2,3]",
        "needs.changes.outputs.plugin": "false", "needs.test.result": "success", "needs.test-lint.result": "success",
        "needs.test-docs-readers.result": "skipped", "needs.release-ledger-gate.result": "success",
        "needs.test-integration-affected.result": "success", "needs.integration-release-floor.result": "success",
        "needs.mcpb-resolve-gate.result": "success", "needs.constraints-resolve-gate.result": "success",
        "needs.plugin-ledger-gate.result": "success", "github.event_name": "pull_request", "github.base_ref": "main",
    }
    vals.update({k.replace("__", "."): v for k, v in over.items() if not k.startswith("NX_")})
    script = re.sub(r"\$\{\{\s*([\w.\-]+)\s*\}\}", lambda m: vals[m.group(1)], _gate_script())
    env = dict(os.environ, NX_CARRY_PROOF=json.dumps(proof), NX_CARRY_UNITS=json.dumps(CARRIED), GITHUB_REPOSITORY="o/r",
               PATH=f"{_fake_gh(tmp_path, rows)}:{os.environ['PATH']}")
    env.update({k: v for k, v in over.items() if k.startswith("NX_")})
    r = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def test_the_gate_passes_a_carry_whose_proof_re_reads_as_success_and_whose_readers_passed(tmp_path: Path):
    rc, out = _run_gate(tmp_path)
    assert rc == 0, out
    assert "carry proven: 16 carried unit(s)" in out


def test_the_gate_fails_a_carry_whose_check_run_no_longer_reads_as_success(tmp_path: Path):
    ids = {n: i + 100 for i, n in enumerate(CARRIED)}
    rows = {ids[n]: f"{n}\tsuccess\t{SHA}" for n in CARRIED}
    rows[ids[CARRIED[3]]] = f"{CARRIED[3]}\tfailure\t{SHA}"
    rc, out = _run_gate(tmp_path, rows=rows)
    assert rc == 1 and CARRIED[3] in out


def test_the_gate_fails_a_carry_whose_check_run_is_for_another_head_or_another_name_or_is_gone(tmp_path: Path):
    ids = {n: i + 100 for i, n in enumerate(CARRIED)}
    good = {ids[n]: f"{n}\tsuccess\t{SHA}" for n in CARRIED}
    for bad in (f"{CARRIED[0]}\tsuccess\t{'b' * 40}", f"some other job\tsuccess\t{SHA}", None):
        rc, out = _run_gate(tmp_path, rows={**good, ids[CARRIED[0]]: bad})
        assert rc == 1, bad


def test_the_gate_fails_a_carry_whose_proof_is_missing_or_not_success(tmp_path: Path):
    rc, out = _run_gate(tmp_path, proof={})
    assert rc == 1 and "carry claimed but not proven" in out
    ids = {n: i + 100 for i, n in enumerate(CARRIED)}
    # real check-run ids that DO re-read as success: only the recorded conclusion is wrong, so the failure is the proof's own
    rc, out = _run_gate(tmp_path, proof={n: {"sha": SHA, "conclusion": "failure", "id": ids[n]} for n in CARRIED})
    assert rc == 1 and "carry claimed but not proven" in out
    rc, out = _run_gate(tmp_path, proof={n: {"sha": SHA, "conclusion": "success", "id": ids[n]} for n in CARRIED[1:]})
    assert rc == 1 and CARRIED[0] in out, "a carried unit with no proof entry fails"
    rc, out = _run_gate(tmp_path, proof={n: {"sha": "", "conclusion": "success", "id": ids[n]} for n in CARRIED})
    assert rc == 1 and "carry claimed but not proven" in out, "a proof row with no recorded sha fails"
    rc, out = _run_gate(tmp_path, proof={n: {"sha": SHA, "conclusion": "success"} for n in CARRIED})
    assert rc == 1, "a proof row with no check-run id cannot be re-read"


@pytest.mark.parametrize("result", ["skipped", "failure", "cancelled"])
def test_the_gate_fails_a_carry_whose_readers_job_was_not_a_success(tmp_path: Path, result: str):
    rc, out = _run_gate(tmp_path, **{"needs__test-carry-changed__result": result})
    assert rc == 1 and "test-carry-changed" in out


@pytest.mark.parametrize("result,rc_expected", [("success", 0), ("skipped", 0), ("failure", 1), ("cancelled", 1)])
def test_the_gate_with_no_carry_takes_a_readers_job_that_succeeded_or_skipped_only(tmp_path: Path, result: str, rc_expected: int):
    rc, out = _run_gate(tmp_path, NX_CARRY_UNITS="[]", **{"needs__changes__outputs__carry": "false", "needs__test-carry-changed__result": result})
    assert rc == rc_expected, out


def test_the_gate_still_demands_success_when_nothing_is_carried(tmp_path: Path):
    rc, out = _run_gate(tmp_path, NX_CARRY_UNITS="[]", **{"needs__changes__outputs__carry": "false",
                                                           "needs__test-carry-changed__result": "skipped", "needs__test__result": "skipped"})
    assert rc == 1


@pytest.mark.parametrize("carry_out", ["false", ""])
def test_the_gate_fails_named_carry_units_without_a_carry(tmp_path: Path, carry_out: str):
    """A half-written carry decision (units named, carry not true) is an error, not a non-carry run."""
    rc, out = _run_gate(tmp_path, **{"needs__changes__outputs__carry": carry_out, "needs__test-carry-changed__result": "skipped"})
    assert rc == 1 and "carry units are named" in out


def test_the_gate_takes_empty_or_missing_carry_units_as_no_carry(tmp_path: Path):
    for units in ("[]", ""):
        rc, out = _run_gate(tmp_path, NX_CARRY_UNITS=units, **{"needs__changes__outputs__carry": "false",
                                                                "needs__test-carry-changed__result": "skipped"})
        assert rc == 0, out
