# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.17; scripts/check_release_go.py
# class: U
"""The release go needs fresh evidence for both named commits, even in report mode."""
from __future__ import annotations

import json
import subprocess

import pytest

import check_release_go as go

TAG = "a" * 40
CLIENT = "b" * 40
JAVA = "Java tests + jOOQ codegen drift guard"
DETECT = "service change detection"


def job(sha, name, suite, conclusion="success", status="completed"):
    return {"head_sha": sha, "name": name, "check_suite": {"id": suite}, "app": {"slug": "github-actions"},
            "status": status, "conclusion": conclusion}


def green(sha):
    return [job(sha, "pytest-gate", 1), job(sha, DETECT, 2), job(sha, JAVA, 2)]


def pages(*batches):
    return json.dumps([{"total_count": sum(map(len, batches)), "check_runs": batch} for batch in batches])


@pytest.fixture
def github(monkeypatch):
    """Serve gh's --slurp output at the process boundary. Never let tests query the live repo."""
    replies = {sha: pages(green(sha)) for sha in (TAG, CLIENT)}
    reads = []

    def run(argv, *, timeout, check, stdin):
        assert argv[:2] == ["gh", "api"]
        assert "--paginate" in argv and "--slurp" in argv
        assert 0 < timeout <= 10 and check and stdin == subprocess.DEVNULL
        endpoint = next(arg for arg in argv if arg.startswith("repos/"))
        sha = endpoint.split("/")[4]
        assert endpoint == f"repos/Hellblazer/nexus/commits/{sha}/check-runs?per_page=100&filter=latest"
        reads.append(sha)
        reply = replies[sha]
        if isinstance(reply, Exception):
            raise reply
        return subprocess.CompletedProcess(argv, 0, stdout=reply)

    monkeypatch.setattr(go, "run_bounded", run)
    return replies, reads


def verdict(capsys, tag=TAG, client=CLIENT):
    args = ["--tag-sha", tag, "--client-sha", client]
    assert go.main(args) == 0  # findings are advisory
    output = capsys.readouterr()
    assert not output.err
    line, = output.out.splitlines()
    return line


def test_both_frozen_commits_green_including_later_pages(github, capsys):
    replies, reads = github
    checks = green(CLIENT)
    replies[CLIENT] = pages(checks[:1] + [job(CLIENT, "optional", 1, "skipped")],
                            checks[1:] + [job(CLIENT, "other workflow", 3, "failure")])
    line = verdict(capsys)
    assert line.startswith("RELEASE_GO_FREEZE_OK ") and TAG in line and CLIENT in line
    assert "examined=4 skipped=1" in line  # three required jobs, one skipped sibling, no unrelated job
    assert sorted(reads) == [TAG, CLIENT]


@pytest.mark.parametrize("sha", [TAG, CLIENT])
@pytest.mark.parametrize("index", [0, 1, 2])
def test_one_pending_on_either_commit_reports_even_beside_an_older_success(github, capsys, sha, index):
    replies, _ = github
    checks = green(sha)
    pending = dict(checks[index], status="in_progress", conclusion=None)
    replies[sha] = pages(checks, [pending])
    line = verdict(capsys)
    assert line.startswith("RELEASE_GO_FREEZE_REPORT ")
    assert sha in line and pending["name"] in line and "in_progress" in line


def test_missing_service_and_failing_ci_sibling_both_reported(github, capsys):
    replies, _ = github
    replies[TAG] = pages(green(TAG)[:1])
    replies[CLIENT] = pages(green(CLIENT), [job(CLIENT, "ruff lint", 1, "failure")])
    line = verdict(capsys)
    assert line.startswith("RELEASE_GO_FREEZE_REPORT ")
    assert "Service CI" in line and "missing" in line and "ruff lint" in line and "failure" in line


@pytest.mark.parametrize("conclusion", ["cancelled", "skipped", "neutral", "timed_out", None])
def test_java_must_have_actually_passed(github, capsys, conclusion):
    replies, _ = github
    replies[TAG] = pages(green(TAG)[:2] + [job(TAG, JAVA, 2, conclusion)])
    line = verdict(capsys)
    assert line.startswith("RELEASE_GO_FREEZE_REPORT ") and JAVA in line


@pytest.mark.parametrize("bad", [
    pages([]), "broken", '[{}]', '[{"check_runs": [], "total_count": 1}]',
    pages(green(CLIENT)), pages(green(TAG)[:2] + [job(TAG, JAVA, 3)]),
    pages(green(TAG)[:2] + [dict(job(TAG, JAVA, 2), app={"slug": "other"})]),
    subprocess.CalledProcessError(1, ["gh"], stderr="error\nmore"),
    subprocess.TimeoutExpired(["gh"], 5), FileNotFoundError("gh"),
])
def test_unproven_commit_never_reads_green_and_other_commit_still_checked(github, capsys, bad):
    replies, reads = github
    replies[TAG] = bad
    assert verdict(capsys).startswith("RELEASE_GO_FREEZE_REPORT ")
    assert sorted(reads) == [TAG, CLIENT]


def test_same_frozen_sha_read_once(github, capsys):
    _, reads = github
    assert verdict(capsys, client=TAG).startswith("RELEASE_GO_FREEZE_OK ")
    assert reads == [TAG]


def test_incomplete_pagination_cannot_pass_on_first_page_success(github, capsys):
    replies, _ = github
    replies[TAG] = json.dumps([{"total_count": 4, "check_runs": green(TAG)}])
    line = verdict(capsys)
    assert line.startswith("RELEASE_GO_FREEZE_REPORT ") and "incomplete" in line


def test_both_workflows_required_even_if_one_commit_is_used_twice(github, capsys):
    replies, _ = github
    replies[TAG] = pages(green(TAG)[1:])
    line = verdict(capsys, client=TAG)
    assert line.startswith("RELEASE_GO_FREEZE_REPORT ") and "CI missing" in line


def test_invalid_one_still_examines_the_other(github, capsys):
    _, reads = github
    line = verdict(capsys, tag="HEAD")
    assert line.startswith("RELEASE_GO_FREEZE_REPORT ") and "--tag-sha" in line
    assert reads == [CLIENT]


def test_missing_and_moving_inputs_report_without_resolving_refs(github, capsys):
    _, reads = github
    assert go.main([]) == 0
    line, = capsys.readouterr().out.splitlines()
    assert line.startswith("RELEASE_GO_FREEZE_REPORT ") and "--tag-sha" in line and "--client-sha" in line
    assert verdict(capsys, "develop", CLIENT[:10]).startswith("RELEASE_GO_FREEZE_REPORT ")
    assert not reads
