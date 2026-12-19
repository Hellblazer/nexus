# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.17; scripts/check_release_go.py
# class: U
"""The release go reads the engine TAG_SHA and the client cut point the way the skills read them, in report mode.

``--tag-sha``: the engine skill's Step 1b (every latest check-run success or skipped, total above 0) plus the Java tree verdict
of ``nexus.ci_service_verdict``. ``--client-sha``: the develop sha the release branch is cut from, judged by the picks gate's
``judge_cut``. The check-run read of TAG_SHA is faked at the ``run_bounded`` process boundary, the Java verdict by its own seams,
and the client side runs over a real throw-away git repository with the picks harness's ``Gh`` fake. No test reads the network.
"""
from __future__ import annotations

import json
import subprocess

import pytest
from _release_picks_harness import REPO
from _release_picks_harness import Gh as _Gh
from _release_picks_harness import Repo as _Repo
from _release_picks_harness import vcs

import check_release_go as go
from nexus import ci_service_verdict as sv

TAG = "a" * 40
CLIENT = "b" * 40
JAVA = sv.JAVA_JOB
DETECT = "service change detection"
JAVA_GREEN = sv.TreeVerdict(sv.GREEN, covering_sha="c" * 40, run_id=77)
OK = "RELEASE_GO_FREEZE_OK "
REPORT = "RELEASE_GO_FREEZE_REPORT "


def check(sha, name, suite=1, conclusion="success", status="completed", app="github-actions"):
    return {"head_sha": sha, "name": name, "check_suite": {"id": suite}, "app": {"slug": app},
            "status": status, "conclusion": conclusion}


def green(sha):
    """Three Actions suites and a non-Actions app, all green or skipped."""
    return [check(sha, "pytest-gate", 1), check(sha, "ruff lint", 1, "skipped"), check(sha, DETECT, 2),
            check(sha, JAVA, 2), check(sha, "Analyze (python)", 3), check(sha, "CA-3", 4, app="other-app")]


def pages(*batches):
    return json.dumps([{"total_count": sum(map(len, batches)), "check_runs": batch} for batch in batches])


@pytest.fixture
def github(monkeypatch):
    """Serve gh's --slurp output for the TAG_SHA check-runs at the process boundary."""
    replies = {TAG: pages(green(TAG))}
    reads = []

    def run(argv, *, timeout, check, stdin):
        assert argv[:2] == ["gh", "api"]
        assert "--paginate" in argv and "--slurp" in argv
        assert 0 < timeout <= 30 and check and stdin == subprocess.DEVNULL
        endpoint = next(arg for arg in argv if arg.startswith("repos/"))
        assert endpoint.endswith("/check-runs?per_page=100&filter=latest")
        sha = endpoint.split("/")[4]
        reads.append(endpoint)
        reply = replies[sha]
        if isinstance(reply, Exception):
            raise reply
        return subprocess.CompletedProcess(argv, 0, stdout=reply)

    monkeypatch.setattr(go, "run_bounded", run)
    return replies, reads


def line_of(capsys, argv, **seams):
    seams.setdefault("java_for_tree", lambda repo, sha: JAVA_GREEN)
    assert go.main(argv, **seams) == 0  # report mode: the exit code never carries a finding
    output = capsys.readouterr()
    assert not output.err
    line, = output.out.splitlines()
    return line


def tag_line(capsys, java=JAVA_GREEN, tag=TAG, extra=()):
    return line_of(capsys, ["--tag-sha", tag, *extra], java_for_tree=lambda repo, sha: java)


# ---- TAG_SHA: Step 1b over every latest check-run --------------------------------------------------------------------------

def test_tag_all_check_runs_green_or_skipped_across_suites_and_apps_is_ok(github, capsys):
    line = tag_line(capsys)
    assert line.startswith(OK + "owner=release") and TAG in line
    assert "examined=6 skipped=1" in line and "Java green" in line


@pytest.mark.parametrize("app", ["github-actions", "other-app"])
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "neutral", "timed_out", "action_required"])
def test_tag_a_bad_run_in_a_third_suite_or_another_app_reports_and_is_named(github, capsys, app, conclusion):
    replies, _ = github
    replies[TAG] = pages(green(TAG), [check(TAG, "CodeQL", 9, conclusion, app=app)])
    line = tag_line(capsys)
    assert line.startswith(REPORT) and f"CodeQL {conclusion}" in line


def test_tag_with_no_check_runs_is_not_green(github, capsys):
    replies, _ = github
    replies[TAG] = pages([])
    line = tag_line(capsys)
    assert line.startswith(REPORT) and "pending: no check-runs" in line, "CI that has not started is pending, not a verdict on the commit"


def test_tag_failure_on_the_second_page_of_a_long_list_reports(github, capsys):
    replies, reads = github
    first = [check(TAG, f"job {i}", 1) for i in range(100)]
    second = [check(TAG, f"later {i}", 1) for i in range(30)] + [check(TAG, "last gate", 2, "failure")]
    replies[TAG] = pages(first, second)
    line = tag_line(capsys)
    assert line.startswith(REPORT) and "last gate failure" in line and "examined=131" in line
    assert len(reads) == 1


@pytest.mark.parametrize("claimed", [4, 2])
def test_tag_a_page_whose_total_count_disagrees_reports(github, capsys, claimed):
    replies, _ = github
    replies[TAG] = json.dumps([{"total_count": claimed, "check_runs": green(TAG)[:3]}])
    line = tag_line(capsys)
    assert line.startswith(REPORT) and "incomplete" in line


def test_tag_a_run_still_going_reports_how_many_are_in_flight(github, capsys):
    replies, _ = github
    replies[TAG] = pages(green(TAG), [check(TAG, "slow job", 5, None, "in_progress")])
    line = tag_line(capsys)
    assert line.startswith(REPORT) and "1 in flight" in line and "slow job in_progress" in line


def test_tag_a_skipped_required_style_job_is_green_under_step_1b(github, capsys):
    replies, _ = github
    replies[TAG] = pages(green(TAG)[:3], [check(TAG, JAVA, 2, "skipped")])
    assert tag_line(capsys).startswith(OK)


@pytest.mark.parametrize(("java", "text"), [
    (sv.TreeVerdict(sv.PENDING, detail="a same-tree run is in flight: wait"), "still running"),
    (sv.TreeVerdict(sv.RED, covering_sha="d" * 40, run_id=91), "Java red"),
    (sv.TreeVerdict(sv.NOT_FOUND, detail="no run in 3 commits"), "no Java verdict for this service/ tree: dispatch Service CI"),
    (sv.TreeVerdict(sv.UNREADABLE, detail="git rev-list failed"), "unreadable: git rev-list failed; the commit must be in this clone, git fetch first"),
])
def test_tag_step_1b_green_but_java_tree_verdict_not_green_reports(github, capsys, java, text):
    line = tag_line(capsys, java)
    assert line.startswith(REPORT) and text in line
    if java.run_id:
        assert f"run {java.run_id}" in line and java.covering_sha[:12] in line


def test_tag_java_red_and_a_red_check_run_are_both_reported(github, capsys):
    replies, _ = github
    replies[TAG] = pages(green(TAG), [check(TAG, "CodeQL", 9, "failure")])
    line = tag_line(capsys, sv.TreeVerdict(sv.RED, covering_sha="d" * 40, run_id=91))
    assert "CodeQL failure" in line and "Java red" in line


def test_tag_java_read_is_given_the_repo_and_the_full_sha(github, capsys):
    seen = []

    def java(repo, sha):
        seen.append((repo, sha))
        return JAVA_GREEN

    line = line_of(capsys, ["--tag-sha", TAG.upper(), "--repo", "Other/repo"], java_for_tree=java)
    assert line.startswith(OK) and seen == [("Other/repo", TAG)]
    assert github[1] == [f"repos/Other/repo/commits/{TAG}/check-runs?per_page=100&filter=latest"]


def test_tag_java_reader_that_raises_reads_unreadable_and_never_ok(github, capsys):
    def java(repo, sha):
        raise sv.GhUnreadableError("gh api: exit 1")

    line = line_of(capsys, ["--tag-sha", TAG], java_for_tree=java)
    assert line.startswith(REPORT) and "unreadable" in line


# ---- the Java verdict through the real java_green_for_tree and its seams ---------------------------------------------------

def _java_for_tree(runs_by_sha, conclusions):
    """The real verdict over a fake clone: TAG and its parent share one service/ tree and only the parent has a run."""
    chain = [TAG, "e" * 40]
    return lambda repo, sha: sv.java_green_for_tree(
        repo, sha, rev_list=lambda head, n: chain, service_tree=lambda c: "tree1",
        runs_for=lambda c: runs_by_sha.get(c, []), java=lambda run_id: conclusions[run_id])


def _service_run(run_id, sha, conclusion):
    return sv.parse_runs([{"id": run_id, "name": "Service CI", "event": "push", "head_sha": sha, "head_branch": "develop",
                           "status": "completed", "conclusion": conclusion, "created_at": "2026-12-16T10:00:00Z",
                           "updated_at": "2026-12-16T10:00:00Z"}])


def test_tag_with_no_service_ci_run_of_its_own_is_green_by_a_same_tree_ancestor(github, capsys):
    ancestor = "e" * 40
    java = _java_for_tree({ancestor: _service_run(5, ancestor, "success")}, {5: "success"})
    line = line_of(capsys, ["--tag-sha", TAG], java_for_tree=java)
    assert line.startswith(OK) and f"run 5 on {ancestor[:12]}" in line


def test_tag_whose_same_tree_ancestor_run_was_only_cancelled_is_not_found(github, capsys):
    ancestor = "e" * 40
    java = _java_for_tree({ancestor: _service_run(5, ancestor, "cancelled")}, {})
    line = line_of(capsys, ["--tag-sha", TAG], java_for_tree=java)
    assert line.startswith(REPORT) and "dispatch Service CI" in line


# ---- the client cut point through the picks gate ---------------------------------------------------------------------------

@pytest.fixture
def repo(tmp_path):
    return _Repo(tmp_path / "clone")


def client_line(capsys, repo, gh, sha, *extra):
    argv = ["--client-sha", sha, "--base", "main", "--develop", "develop", "--repo", REPO, *extra]
    return line_of(capsys, argv, gh_json=gh, cwd=repo.path)


def test_client_green_cut_point_is_ok_and_prints_the_cut_line_verbatim(github, repo, capsys):
    repo.develop("a.txt", "a\n")
    tip = repo.develop("b.txt", "b\n")
    gh = _Gh()
    gh.green(tip)
    line = client_line(capsys, repo, gh, tip)
    assert line.startswith(OK) and f"2 commits covered by the cut point {tip[:12]} (green)" in line
    assert not github[1], "a client-only cut never reads TAG_SHA"


def test_client_cut_point_with_no_ci_run_of_its_own_reports_the_refusal(github, repo, capsys):
    tip = repo.develop("a.txt", "a\n")
    line = client_line(capsys, repo, _Gh(), tip)
    assert line.startswith(REPORT)
    assert f"(refused: the cut point {tip[:12]} has no CI run of its own; cut at a commit that has one)" in line


def test_client_cut_with_service_changes_needs_java_green_at_the_cut_point(github, repo, capsys):
    repo.develop("service/a.java", "a\n")
    tip = repo.develop("b.txt", "b\n")
    gh = _Gh()
    gh.green(tip, java="failure")
    line = client_line(capsys, repo, gh, tip)
    assert line.startswith(REPORT) and "Java red" in line


def test_client_sha_not_on_develop_reports(github, repo, capsys):
    repo.develop("a.txt", "a\n")
    repo.checkout("release", new_from="main")
    stray = repo.commit("r.txt", "r\n", "release only")
    gh = _Gh()
    gh.green(stray)
    line = client_line(capsys, repo, gh, stray)
    assert line.startswith(REPORT) and "not on develop" in line


def test_client_sha_equal_to_base_adds_no_commit(github, repo, capsys):
    repo.develop("a.txt", "a\n")
    base = vcs(repo.path, "rev-parse", "main")
    line = client_line(capsys, repo, _Gh(), base)
    assert line.startswith(REPORT) and "adds no commit over main" in line


def test_client_sha_this_clone_lacks_reports_unreadable_and_says_to_fetch(github, repo, capsys):
    repo.develop("a.txt", "a\n")
    line = client_line(capsys, repo, _Gh(), CLIENT)
    assert line.startswith(REPORT) and "unreadable" in line and "git fetch" in line


def test_client_gh_failure_reports_unreadable(github, repo, capsys):
    tip = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.green(tip)
    gh.fail = True
    line = client_line(capsys, repo, gh, tip)
    assert line.startswith(REPORT) and "unreadable" in line


def test_both_flags_read_both_sides_and_ok_needs_both(github, repo, capsys):
    tip = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.green(tip)
    argv = ["--tag-sha", TAG, "--client-sha", tip, "--base", "main", "--develop", "develop", "--repo", REPO]
    line = line_of(capsys, argv, gh_json=gh, cwd=repo.path)
    assert line.startswith(OK) and "--tag-sha" in line and "--client-sha" in line and len(github[1]) == 1
    bad = line_of(capsys, argv, gh_json=_Gh(), cwd=repo.path)
    assert bad.startswith(REPORT) and "--tag-sha" in bad and "no CI run of its own" in bad


# ---- which flags are required ----------------------------------------------------------------------------------------------

def test_only_tag_sha_never_touches_the_client_side(github, capsys):
    def gh_json(path):
        raise AssertionError(f"the client side read {path}")

    line = line_of(capsys, ["--tag-sha", TAG], gh_json=gh_json)
    assert line.startswith(OK) and "--client-sha" not in line


def test_neither_flag_reports_and_reads_nothing(github, capsys):
    line = line_of(capsys, [])
    assert line.startswith(REPORT) and "name --tag-sha, --client-sha or both" in line
    assert not github[1]


def test_a_bad_sha_reports_for_that_flag_only_and_the_other_flag_is_still_examined(github, repo, capsys):
    tip = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.green(tip)
    argv = ["--tag-sha", "HEAD", "--client-sha", tip, "--base", "main", "--develop", "develop", "--repo", REPO]
    line = line_of(capsys, argv, gh_json=gh, cwd=repo.path)
    assert line.startswith(REPORT) and "--tag-sha needs a full commit SHA" in line
    assert f"covered by the cut point {tip[:12]} (green)" in line and not github[1]
    line = line_of(capsys, ["--tag-sha", TAG, "--client-sha", CLIENT[:10]])
    assert line.startswith(REPORT) and "--client-sha needs a full commit SHA" in line and len(github[1]) == 1


# ---- unreadable and unverified reads ---------------------------------------------------------------------------------------

def test_gh_failure_names_the_first_stderr_line_capped(github, capsys):
    replies, _ = github
    replies[TAG] = subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 404: Not Found\nmore")
    line = tag_line(capsys)
    assert line.startswith(REPORT) and "gh exited 1: HTTP 404: Not Found" in line and "more" not in line
    replies[TAG] = subprocess.CalledProcessError(1, ["gh"], stderr="x" * 500)
    assert "x" * 120 in tag_line(capsys) and "x" * 121 not in tag_line(capsys)


@pytest.mark.parametrize("bad", [
    "broken", "[]", "[{}]", '[{"check_runs": [], "total_count": 1}]', pages(green(CLIENT)),
    pages([check(TAG, "pytest-gate"), dict(check(TAG, "x"), head_sha=CLIENT)]), pages(["not a run"]),
], ids=["not-json", "no-pages", "page-without-runs", "count-mismatch", "other-sha", "mixed-sha", "run-not-an-object"])
def test_malformed_or_foreign_replies_read_unverified(github, capsys, bad):
    replies, _ = github
    replies[TAG] = bad
    line = tag_line(capsys)
    assert line.startswith(REPORT) and "unverified" in line


@pytest.mark.parametrize("exc", [subprocess.TimeoutExpired(["gh"], 30), FileNotFoundError("gh")])
def test_a_timeout_or_missing_gh_reports(github, capsys, exc):
    replies, _ = github
    replies[TAG] = exc
    assert tag_line(capsys).startswith(REPORT)


# ---- the same read through a real `gh` on PATH (nexus-zzbtl.17: the `github` fixture above replaces run_bounded itself) ----------

def _fake_gh(tmp_path, monkeypatch, body: str, exit_code: int = 0, stderr: str = ""):
    """A `gh` executable that records its argv, prints *body* and exits *exit_code*: the process boundary run_bounded really crosses."""
    import os
    import stat

    bindir = tmp_path / "ghbin"
    bindir.mkdir()
    (tmp_path / "body.json").write_text(body)
    gh = bindir / "gh"
    gh.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{tmp_path}/argv"\ncat "{tmp_path}/body.json"\nprintf "%s" "{stderr}" >&2\nexit {exit_code}\n')
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return tmp_path / "argv"


def test_a_real_gh_process_with_green_runs_is_ok_and_is_asked_the_slurped_paginated_read(tmp_path, monkeypatch, capsys):
    argv = _fake_gh(tmp_path, monkeypatch, pages(green(TAG)))
    line = tag_line(capsys)
    assert line.startswith(OK) and "examined=6 skipped=1" in line
    asked = argv.read_text().splitlines()
    assert asked == [f"api repos/{sv.DEFAULT_REPO}/commits/{TAG}/check-runs?per_page=100&filter=latest --paginate --slurp"]


def test_a_real_gh_process_that_answers_no_runs_reports_pending(tmp_path, monkeypatch, capsys):
    _fake_gh(tmp_path, monkeypatch, pages([]))
    line = tag_line(capsys)
    assert line.startswith(REPORT) and "pending: no check-runs" in line and "examined=0" in line


def test_a_real_gh_process_that_fails_reports_its_exit_and_first_stderr_line(tmp_path, monkeypatch, capsys):
    _fake_gh(tmp_path, monkeypatch, "", exit_code=4, stderr="HTTP 403: rate limit exceeded")
    line = tag_line(capsys)
    assert line.startswith(REPORT) and "gh exited 4: HTTP 403: rate limit exceeded" in line
