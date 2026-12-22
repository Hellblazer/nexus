# SPDX-License-Identifier: AGPL-3.0-or-later
"""service-ci.yml's develop-pass step, executed verbatim (nexus-m6m69).

On a pull request into main the Java suite skips when a develop push run already passed it with the same service/ tree,
service-ci.yml and maven-cache action. Each case builds a scratch repository and runs the step's own script with its
expressions substituted. The ``gh`` stand-in feeds API-shaped JSON through the step's own ``--jq`` programs, with real jq."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SERVICE_CI = ROOT / ".github" / "workflows" / "service-ci.yml"
_EXPR = re.compile(r"\$\{\{\s*(.+?)\s*\}\}")
JAVA = "Java tests + jOOQ codegen drift guard"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None and not os.environ.get("CI"), reason="jq is not installed")

_GH_STUB = """#!/usr/bin/env bash
# gh api -X GET <path> [-f k=v]... --jq <program>: prints the canned reply for the path through jq, or fails.
printf '%s\\n' "$*" >> "$GH_DIR/calls"
path="$4"; prog=""
while [ $# -gt 0 ]; do [ "$1" = --jq ] && prog="$2"; shift; done
case "$path" in
  */workflows/service-ci.yml/runs) f="$GH_DIR/runs.json" ;;
  */actions/runs/*/jobs) r="${path%/jobs}"; f="$GH_DIR/jobs-${r##*/}.json" ;;
  *) f=/nonexistent ;;
esac
[ -f "$f" ] || { echo "HTTP 502" >&2; exit 1; }
jq -r "$prog" "$f"
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def _step() -> dict:
    doc = yaml.safe_load(SERVICE_CI.read_text(encoding="utf-8"))
    (step,) = [s for s in doc["jobs"]["changes"]["steps"] if s.get("id") == "develop_pass"]
    return step


def _commit(repo: Path, path: str, text: str) -> str:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"touch {path}")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """main holds an older engine; develop changed service/ and is merged into main, as GitHub's pull request checkout is."""
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.com")
    _git(r, "config", "user.name", "T")
    for path in ("service/Main.java", ".github/workflows/service-ci.yml", ".github/actions/maven-cache/action.yml"):
        _commit(r, path, "v1\n")
    _git(r, "checkout", "-q", "-b", "develop")
    _commit(r, "service/Main.java", "v2\n")
    _commit(r, "src/client.py", "X = 1\n")
    _git(r, "checkout", "-q", "main")
    _commit(r, "RELEASE", "8.10.9\n")
    _git(r, "merge", "-q", "--no-ff", "--no-edit", "develop")
    return r


def _tested(repo: Path) -> str:
    """The develop commit that changed service/, one behind develop's tip."""
    return _git(repo, "rev-parse", "develop~1")


def _run(repo: Path, runs: list[dict] | None, jobs: dict[int, list[tuple[str, str | None]] | None] | None = None, *,
         event: str = "pull_request", base_ref: str = "main", service: str = "true", same: str = "false") -> tuple[str, str, list[str]]:
    """Run the step. *runs* is the API's list, newest first (None: the call fails); *jobs* maps a run to its jobs."""
    values = {
        "github.event_name": event, "github.base_ref": base_ref, "github.repository": "Hellblazer/nexus",
        "steps.filter.outputs.service": service, "steps.release_tag.outputs.same": same,
    }
    gh = repo.parent / "gh"
    bindir = repo.parent / "bin"
    for d in (gh, bindir):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir()
    (bindir / "gh").write_text(_GH_STUB)
    (bindir / "gh").chmod(0o755)
    (gh / "calls").write_text("")
    if runs is not None:
        (gh / "runs.json").write_text(json.dumps({"workflow_runs": runs}))
    for run, listed in (jobs or {}).items():
        if listed is not None:
            (gh / f"jobs-{run}.json").write_text(json.dumps({"jobs": [{"name": n, "conclusion": c} for n, c in listed]}))
    out = repo.parent / "gh_output"
    out.write_text("")
    step = _step()
    env = {**os.environ, "GITHUB_OUTPUT": str(out), "GH_DIR": str(gh), "JAVA_CHECK": step["env"]["JAVA_CHECK"],
           "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}
    proc = subprocess.run(["bash", "-c", _EXPR.sub(lambda m: values[m.group(1).strip()], step["run"])],
                          cwd=repo, env=env, capture_output=True, text=True, check=True)
    (line,) = out.read_text().splitlines()
    return line.removeprefix("passed="), proc.stdout, (gh / "calls").read_text().splitlines()


def _r(run: int, sha: str, conclusion: str = "success", event: str = "push", branch: str = "develop") -> dict:
    return {"id": run, "head_sha": sha, "conclusion": conclusion, "event": event, "head_branch": branch}


GREEN = [("service change detection", "success"), (JAVA, "success")]


def test_the_job_name_the_step_looks_for_is_the_java_jobs_name() -> None:
    doc = yaml.safe_load(SERVICE_CI.read_text(encoding="utf-8"))
    assert doc["jobs"]["java-test-and-drift-guard"]["name"] == _step()["env"]["JAVA_CHECK"] == JAVA


def test_the_detection_job_may_read_runs_and_keeps_the_workflows_other_permissions() -> None:
    doc = yaml.safe_load(SERVICE_CI.read_text(encoding="utf-8"))
    assert doc["jobs"]["changes"]["permissions"] == {**doc["permissions"], "actions": "read"}


def test_the_step_compares_every_path_the_filter_treats_as_an_input() -> None:
    doc = yaml.safe_load(SERVICE_CI.read_text(encoding="utf-8"))
    (filt,) = [s for s in doc["jobs"]["changes"]["steps"] if s.get("id") == "filter"]
    paths = [p.removesuffix("/**") for p in yaml.safe_load(filt["with"]["filters"])["service"]]
    (listed,) = re.findall(r"for path in (.+?); do", _step()["run"])
    assert sorted(listed.split()) == sorted(paths)


def test_a_green_develop_run_on_the_same_inputs_skips_and_names_its_commit_and_run(repo: Path) -> None:
    sha = _tested(repo)
    passed, stdout, _ = _run(repo, [_r(7, sha)], {7: GREEN})
    assert passed == "true", stdout
    assert sha in stdout and "/actions/runs/7" in stdout


@pytest.mark.parametrize("path", ["service/Main.java", ".github/workflows/service-ci.yml", ".github/actions/maven-cache/action.yml"])
def test_a_difference_in_any_input_runs_the_suite(repo: Path, path: str) -> None:
    sha = _tested(repo)
    _commit(repo, path, "v3\n")
    passed, stdout, calls = _run(repo, [_r(7, sha)], {7: GREEN})
    assert passed == "false"
    assert "no completed develop run has these inputs" in stdout
    assert len(calls) == 1


def test_the_merge_result_is_compared_not_the_pull_requests_head(repo: Path) -> None:
    """main changed service/ too: develop passed on its own tree, which is not the tree this pull request merges to."""
    _git(repo, "checkout", "-q", "-B", "main", "main~1")
    _commit(repo, "service/Hotfix.java", "h\n")
    _git(repo, "merge", "-q", "--no-ff", "--no-edit", "develop")
    assert _run(repo, [_r(7, _tested(repo))], {7: GREEN})[0] == "false"


@pytest.mark.parametrize("java", ["skipped", "cancelled", None])
def test_a_run_without_a_java_verdict_is_not_evidence(repo: Path, java: str | None) -> None:
    jobs = [("service change detection", "success")] + ([(JAVA, java)] if java else [])
    passed, stdout, _ = _run(repo, [_r(7, _tested(repo))], {7: jobs})
    assert passed == "false"
    assert "no Java verdict" in stdout


def test_a_cancelled_run_is_passed_over_for_an_older_green_one(repo: Path) -> None:
    sha = _tested(repo)
    passed, stdout, _ = _run(repo, [_r(9, sha, "cancelled"), _r(7, sha)], {9: [(JAVA, "cancelled")], 7: GREEN})
    assert passed == "true"
    assert "/actions/runs/7" in stdout


@pytest.mark.parametrize(("conclusion", "java"), [
    ("failure", "failure"), ("timed_out", "timed_out"), ("cancelled", "failure"), ("cancelled", "timed_out"), ("failure", "success")])
def test_a_newer_run_that_is_not_green_outweighs_an_older_green_one(repo: Path, conclusion: str, java: str) -> None:
    sha = _tested(repo)
    passed, stdout, _ = _run(repo, [_r(9, sha, conclusion), _r(7, sha)], {9: [(JAVA, java)], 7: GREEN})
    assert passed == "false"
    assert "run 9" in stdout and "is not green" in stdout


@pytest.mark.parametrize("other", [{"event": "pull_request"}, {"event": "workflow_dispatch"}, {"branch": "feature/x"}])
def test_only_a_push_run_on_develop_counts(repo: Path, other: dict) -> None:
    assert _run(repo, [_r(7, _tested(repo), **other)], {7: GREEN})[0] == "false"


def test_a_failed_run_listing_runs_the_suite(repo: Path) -> None:
    passed, stdout, _ = _run(repo, None)
    assert passed == "false"
    assert "cannot list" in stdout


def test_a_failed_job_listing_runs_the_suite(repo: Path) -> None:
    """The newest run with these inputs cannot be read, so it may be red: an older green one does not stand in for it."""
    sha = _tested(repo)
    passed, stdout, _ = _run(repo, [_r(9, sha), _r(7, sha)], {9: None, 7: GREEN})
    assert passed == "false"
    assert "cannot read the jobs of develop run 9" in stdout


def test_no_runs_at_all_runs_the_suite(repo: Path) -> None:
    assert _run(repo, [])[0] == "false"


def test_a_commit_missing_from_the_checkout_is_passed_over(repo: Path) -> None:
    missing = _r(9, "f" * 40)
    assert _run(repo, [missing], {9: GREEN})[0] == "false"
    passed, stdout, _ = _run(repo, [missing, _r(7, _tested(repo))], {9: GREEN, 7: GREEN})
    assert passed == "true"
    assert "/actions/runs/7" in stdout


def test_the_lookups_ask_for_completed_develop_pushes_and_the_latest_attempt(repo: Path) -> None:
    _, _, (runs, jobs) = _run(repo, [_r(7, _tested(repo))], {7: GREEN})
    for want in ("-X GET", "branch=develop", "event=push", "status=completed", "per_page=100"):
        assert want in runs
    for want in ("-X GET", "filter=latest", "per_page=100"):
        assert want in jobs


@pytest.mark.parametrize("kw", [{"event": "push", "base_ref": ""}, {"event": "workflow_dispatch", "base_ref": ""}, {"base_ref": "develop"},
                                {"service": "false"}, {"same": "true"}])
def test_the_lookup_happens_only_for_a_pull_request_into_main_that_would_run_the_suite(repo: Path, kw: dict) -> None:
    passed, _, calls = _run(repo, [_r(7, _tested(repo))], {7: GREEN}, **kw)
    assert passed == "false"
    assert calls == []
