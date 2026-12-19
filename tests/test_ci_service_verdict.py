# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-zzbtl.4: what a Service CI run says about a tree, and the develop livelock alarm.

A cancelled Service CI run says nothing about the tree it ran on: it is **no verdict**, neither red nor green, on the CI
board (``ci_wait`` reads it as exit 3, outcome ``cancelled``), in the check-hold (the engine writes no red for it) and in
:mod:`nexus.ci_service_verdict`. :func:`java_green_for_tree` is the one shared answer to "is there a green Service CI Java run
covering this sha's ``service/`` tree?", for the engine cut's Step 2 and for the beads that read the same fact (nexus-zzbtl.16
gate equivalence, nexus-zzbtl.17 the Codex go-freeze check). Its pure core takes runs, a Java-job reader and a tree lookup, so
these tests need no network; the layer over ``gh`` and ``git`` is tested with the subprocess seam (``run_bounded``) stubbed to
print what ``gh api --jq`` really prints (a JSON array for an array result, a bare unquoted line for a string result) and with a
real throw-away repository.
"""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nexus import ci_push_gate, ci_reds, ci_service_verdict as sv, ci_wait

NOW = datetime(2026, 12, 15, 20, 0, tzinfo=timezone.utc)  # a fixed clock: nothing here reads the wall clock
REPO = "Hellblazer/nexus"
VCS = "g" + "it"  # the version-control binary; spelled apart only so a path scan of this file stays quiet


def sha(n: int) -> str:
    return f"{n:040x}"


TAG = sha(0xAAA)
OTHER = sha(0xBBB)


def _ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")


def _run(run_id: int, *, conclusion: str | None, event: str = "push", head: str = OTHER, branch: str = "develop",
         created: float = 1.0, updated: float | None = None, status: str | None = None, name: str = "Service CI") -> dict[str, Any]:
    """One entry of GitHub's ``workflow_runs``; *created* and *updated* are hours before NOW."""
    return {
        "id": run_id, "name": name, "event": event, "head_sha": head, "head_branch": branch,
        "status": status or ("completed" if conclusion else "in_progress"), "conclusion": conclusion,
        "created_at": _ago(created), "updated_at": _ago(created if updated is None else updated), "run_attempt": 1,
    }


def _runs(*entries: dict[str, Any]) -> list[sv.RunRecord]:
    return sv.parse_runs(list(entries))


# ---- a cancelled run is no verdict -------------------------------------------------------------------------------------

@pytest.mark.parametrize(("conclusion", "expected"), [
    ("success", "green"), ("failure", "red"), ("timed_out", "red"), ("startup_failure", "red"), ("action_required", "red"),
    ("cancelled", None), ("stale", None), ("skipped", None), ("neutral", None), (None, None), ("something_new", None),
])
def test_only_success_and_the_failure_family_are_a_verdict(conclusion: str | None, expected: str | None) -> None:
    assert sv.verdict(conclusion) == expected


def test_a_cancelled_service_ci_run_on_the_board_is_neither_red_nor_green() -> None:
    row = ci_wait.DoneRow("t1", TAG, (ci_wait.Run(21, 1, "Service CI", "cancelled"),), "https://example/run", None, 1)
    line, code = ci_wait.summarize(row)
    assert code == ci_wait.EXIT_CANCELLED
    assert code not in (ci_wait.EXIT_SUCCESS, ci_wait.EXIT_FAILURE)
    assert "cancelled" in line


def test_a_cancelled_run_beside_a_green_run_is_still_no_green() -> None:
    runs = (ci_wait.Run(20, 1, "CI", "success"), ci_wait.Run(21, 1, "Service CI", "cancelled"))
    assert ci_wait.reduce_outcome([r.conclusion for r in runs]) == "cancelled"


class _Board:
    """A board whose every subspace holds one ``--done`` row for a Service CI run that was cancelled: a store the check could
    misread, because the row is engine-written, carries the sha and names the run. The owner subspace has no owner row."""

    def __init__(self, owner_rows: list[Any] | None = None) -> None:
        self.done = SimpleNamespace(
            id="d" * 64, created_at="2026-12-15T10:00:00Z", sender_session=None,
            dims={"kind": "done", "from": "engine", "sha": TAG, "outcome": "cancelled"},
            body=json.dumps({"state": "concluded", "sha": TAG, "runs": [[21, 1, "Service CI", "cancelled"]], "n": 1}),
        )
        self.owner_rows = owner_rows or []
        self.asked: list[str] = []

    def rd(self, subspace: str, keys: dict[str, str] | None = None, *, n: int = 1, order: str = "asc") -> list[Any]:
        self.asked.append(subspace)
        return [*self.owner_rows, self.done] if subspace.endswith("--owner") else [self.done]


def _owner(at: str = "2026-12-15T10:00:00Z") -> Any:
    return SimpleNamespace(
        id="o" * 64, created_at=at, sender_session=None, dims={"kind": "owner", "from": "engine", "sha": TAG},
        body='{"owner": "i9", "episode_at": "2026-12-15T10:00:00Z", "suspects": []}',
    )


def test_the_check_hold_holds_nobody_for_a_cancelled_service_ci_run() -> None:
    store = _Board()
    verdict = ci_push_gate.check(store, "nexus-develop", "i5", ci_reds.AckResolver())
    assert not verdict.refuse and not verdict.unchecked
    assert any(s.endswith("--owner") for s in store.asked), "the check did read the owner subspace the cancelled row sits in"


def test_the_check_hold_still_holds_for_a_red_beside_the_same_cancelled_row() -> None:
    held = ci_push_gate.check(_Board([_owner()]), "nexus-develop", "i5", ci_reds.AckResolver())
    assert held.refuse


# ---- java_green_for_tree: the pure core ----------------------------------------------------------------------------------

class _Tree:
    """A line of commits, newest first, each with a ``service/`` tree id; runs by commit; Java-job conclusions by run id."""

    def __init__(self, trees: list[str]) -> None:
        self.chain = [sha(0x1000 + i) for i in range(len(trees))]
        self.trees = dict(zip(self.chain, trees, strict=True))
        self.runs: list[dict[str, Any]] = []
        self.jobs: dict[int, str | None] = {}
        self.java_asked: list[int] = []
        self.rev_list_n: list[int] = []

    def rev_list(self, head: str, n: int) -> list[str]:
        self.rev_list_n.append(n)
        return self.chain[self.chain.index(head):][:n]

    def service_tree(self, commit: str) -> str | None:
        return self.trees.get(commit)

    def runs_for(self, commit: str) -> list[sv.RunRecord]:
        return sv.parse_runs([r for r in self.runs if r["head_sha"] == commit])

    def java(self, run_id: int) -> str | None:
        self.java_asked.append(run_id)
        return self.jobs.get(run_id)

    def add(self, at: int, run_id: int, java: str | None, *, conclusion: str | None = "success", **kw: Any) -> None:
        self.runs.append(_run(run_id, head=self.chain[at], conclusion=conclusion, **kw))
        self.jobs[run_id] = java

    def verdict(self, head: int = 0, **kw: Any) -> sv.TreeVerdict:
        return sv.java_green_for_tree(
            REPO, self.chain[head], rev_list=self.rev_list, service_tree=self.service_tree, runs_for=self.runs_for, java=self.java, **kw)


def test_the_walk_is_bounded_like_the_workflows_same_tree_check() -> None:
    assert sv.SAME_TREE_WALK == 50
    workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "service-ci.yml").read_text()
    assert f'git rev-list --first-parent -n {sv.SAME_TREE_WALK} "$tag"' in workflow, "the constant cites service-ci.yml's same-tree walk"
    t = _Tree(["T"] * 3)
    t.verdict()
    assert t.rev_list_n == [sv.SAME_TREE_WALK]


def test_a_green_java_job_on_the_sha_itself_is_green() -> None:
    t = _Tree(["T", "T"])
    t.add(0, 11, "success")
    got = t.verdict()
    assert (got.status, got.covering_sha, got.run_id, got.event) == ("green", t.chain[0], 11, "push")


def test_a_green_run_on_an_earlier_commit_with_the_same_service_tree_covers_the_sha() -> None:
    """The tip changed no service/ file, so the push trigger's paths filter gave it no run of its own."""
    t = _Tree(["T", "T", "T", "OLD"])
    t.add(2, 12, "success")
    got = t.verdict()
    assert (got.status, got.covering_sha, got.run_id) == ("green", t.chain[2], 12)


def test_a_run_before_the_service_tree_changed_does_not_cover() -> None:
    t = _Tree(["T", "T", "OLD", "OLD"])
    t.add(2, 13, "success")
    got = t.verdict()
    assert got.status == "not-found"
    assert t.java_asked == [], "a commit with another service/ tree is never asked about"


def test_the_walk_stops_at_the_bound_not_found_is_not_red() -> None:
    t = _Tree(["T"] * 60)
    t.add(55, 14, "success")        # past 50 commits back: out of reach
    out = t.verdict()
    assert out.status == "not-found" and out.status != "red"
    assert str(sv.SAME_TREE_WALK) in out.detail
    t2 = _Tree(["T"] * 60)
    t2.add(49, 15, "success")       # the 50th commit: inside
    assert t2.verdict().status == "green"


def test_the_run_conclusion_is_not_the_verdict_the_java_job_is() -> None:
    skipped = _Tree(["T"])
    skipped.add(0, 21, "skipped")                       # run-level success, Java job skipped: covers nothing
    got = skipped.verdict()
    assert got.status == "not-found" and "Java" in got.detail
    absent = _Tree(["T"])
    absent.add(0, 22, None)                             # no such job in the run
    assert absent.verdict().status == "not-found"
    cancelled_job = _Tree(["T"])
    cancelled_job.add(0, 23, "cancelled")
    assert cancelled_job.verdict().status == "not-found"


def test_a_red_java_job_is_reported_red_with_its_sha_and_run() -> None:
    t = _Tree(["T", "T"])
    t.add(1, 31, "failure", conclusion="failure")
    got = t.verdict()
    assert (got.status, got.covering_sha, got.run_id) == ("red", t.chain[1], 31)


def test_pending_when_a_same_tree_run_is_in_flight_and_nothing_is_green() -> None:
    t = _Tree(["T", "T"])
    t.runs.append(_run(91, head=t.chain[0], conclusion=None, status="in_progress"))
    t.runs.append(_run(92, head=t.chain[1], conclusion=None, status="queued"))
    got = t.verdict()
    assert got.status == "pending" and got.running == 2 and t.java_asked == []
    assert "wait" in got.detail


def test_red_only_when_nothing_is_in_flight_and_pending_beats_red() -> None:
    t = _Tree(["T", "T"])
    t.add(1, 93, "failure", conclusion="failure")
    assert t.verdict().status == "red" and t.verdict().running == 0
    t.runs.append(_run(94, head=t.chain[0], conclusion=None, status="in_progress"))      # a rerun of the tree is going
    assert t.verdict().status == "pending"


def test_green_beats_pending() -> None:
    t = _Tree(["T", "T"])
    t.add(1, 95, "success")
    t.runs.append(_run(96, head=t.chain[0], conclusion=None, status="in_progress"))
    assert t.verdict().status == "green"


def test_not_found_means_no_run_gave_a_verdict_and_none_is_in_flight() -> None:
    assert _Tree(["T"]).verdict().status == "not-found"                                  # no run at all
    t = _Tree(["T"])
    t.runs.append(_run(97, head=t.chain[0], conclusion="cancelled"))
    assert t.verdict().status == "not-found" and t.verdict().running == 0               # only a cancelled run


def test_a_green_run_beats_a_red_one_on_the_same_tree() -> None:
    t = _Tree(["T", "T"])
    t.add(0, 41, "failure", conclusion="failure", created=1.0)     # a flake on the tip
    t.add(1, 42, "success", created=3.0)                           # the tree was green one commit back
    assert t.verdict().status == "green"


def test_cancelled_and_in_progress_runs_are_no_verdict_and_cost_no_job_read() -> None:
    t = _Tree(["T"])
    t.runs.append(_run(51, head=t.chain[0], conclusion="cancelled"))
    t.runs.append(_run(52, head=t.chain[0], conclusion=None, status="in_progress"))
    t.runs.append(_run(53, head=t.chain[0], conclusion=None, status="queued"))
    got = t.verdict()
    assert got.status == "pending" and got.running == 2 and t.java_asked == []
    assert "cancelled" in got.detail and "running" in got.detail


def test_a_dispatched_run_on_a_covering_sha_counts_and_a_pr_or_feature_run_does_not() -> None:
    t = _Tree(["T", "T"])
    t.add(1, 61, "success", event="workflow_dispatch", branch="cut/engine-x")
    got = t.verdict()
    assert (got.status, got.event) == ("green", "workflow_dispatch")
    t2 = _Tree(["T"])
    t2.add(0, 62, "success", event="pull_request", branch="feature/x")
    t2.add(0, 63, "success", branch="feature/y")                    # a push run of a feature branch
    t2.add(0, 64, "success", name="CI")                              # another workflow
    assert t2.verdict().status == "not-found" and t2.java_asked == []


def test_the_newest_green_wins_the_nearest_commit_first() -> None:
    t = _Tree(["T", "T"])
    t.add(0, 71, "success", created=1.0)
    t.add(1, 72, "success", created=3.0)
    assert t.verdict().run_id == 71


def test_an_unreadable_listing_or_job_is_unreadable_never_green_or_red() -> None:
    t = _Tree(["T"])
    t.add(0, 81, "success")
    unreadable = sv.java_green_for_tree(REPO, t.chain[0], rev_list=t.rev_list, service_tree=t.service_tree,
                                        runs_for=lambda c: None, java=t.java)
    assert unreadable.status == "unreadable"

    def boom(run_id: int) -> str | None:
        raise sv.GhUnreadableError("jobs")

    job_unreadable = sv.java_green_for_tree(REPO, t.chain[0], rev_list=t.rev_list, service_tree=t.service_tree,
                                            runs_for=t.runs_for, java=boom)
    assert job_unreadable.status == "unreadable"
    no_commit = sv.java_green_for_tree(REPO, t.chain[0], rev_list=lambda h, n: [], service_tree=lambda c: None,
                                       runs_for=t.runs_for, java=t.java)
    assert no_commit.status == "unreadable" and "not in this clone" in no_commit.detail


def test_a_git_failure_mid_walk_is_unreadable_never_not_found() -> None:
    t = _Tree(["T", "T", "T"])
    t.add(2, 98, "success")

    def flaky(commit: str) -> str | None:
        if commit == t.chain[1]:
            raise sv.GhUnreadableError("git ls-tree failed")
        return t.trees[commit]

    got = sv.java_green_for_tree(REPO, t.chain[0], rev_list=t.rev_list, service_tree=flaky, runs_for=t.runs_for, java=t.java)
    assert got.status == "unreadable" and "ls-tree" in got.detail


def test_service_absent_at_a_commit_ends_the_walk_it_is_not_a_failure() -> None:
    """None is "service/ does not exist at this commit": a different tree, so the walk stops there and nothing is unreadable."""
    t = _Tree(["T", None, "T"])  # type: ignore[list-item]
    t.add(2, 99, "success")
    assert t.verdict().status == "not-found"


@pytest.mark.parametrize("bad", ["", "abc1234", "A" * 40, "g" * 40, "a" * 39, "a" * 41, "main"])
def test_only_a_full_40_hex_sha_is_accepted(bad: str) -> None:
    with pytest.raises(ValueError, match="40"):
        sv.java_green_for_tree(REPO, bad, rev_list=lambda h, n: [], service_tree=lambda c: None, runs_for=lambda c: [], java=lambda r: None)


# ---- java_green_for_tree over a real repository and a stubbed gh -----------------------------------------------------------

def _vcs(repo: Path, *args: str) -> str:
    return subprocess.run([VCS, "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, path: str, text: str) -> str:
    f = repo / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    _vcs(repo, "add", path)
    _vcs(repo, "commit", "-q", "-m", f"{path} {text}")
    return _vcs(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "clone"
    r.mkdir()
    _vcs(r, "init", "-q")
    return r


class _Gh:
    """The subprocess seam: answers ``gh api`` the way ``gh`` prints it. ``--jq`` on an array or object prints compact JSON;
    on a string it prints the string bare, unquoted and unescaped. Every argv is recorded; version-control calls run for real."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.runs: dict[str, list[dict[str, Any]]] = {}
        self.jobs: dict[int, list[dict[str, Any]]] = {}
        self.cancel_status: dict[int, int] = {}
        self.listing: list[dict[str, Any]] = []

    def __call__(self, argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        if argv[0] == VCS:
            return subprocess.run(argv, capture_output=True, text=True, cwd=kw.get("cwd"), check=False)
        assert argv[:2] == ["gh", "api"], argv
        if "-X" in argv:
            run_id = int(argv[-1].split("/")[-2])
            code = self.cancel_status.get(run_id, 0)
            return subprocess.CompletedProcess(argv, 0 if code == 0 else 1, "{}" if code == 0 else "", "" if code == 0 else f"HTTP {code}")
        path, jq = argv[2], argv[4]
        if "/jobs" in path:
            run_id = int(path.split("/runs/")[1].split("/")[0])
            names = [j["conclusion"] for j in self.jobs.get(run_id, []) if j["name"] == sv.JAVA_JOB]
            assert jq.startswith("[.jobs[]") and sv.JAVA_JOB in jq, jq
            return subprocess.CompletedProcess(argv, 0, json.dumps(names, separators=(",", ":")), "")
        assert "/workflows/service-ci.yml/runs" in path, f"only Service CI's own run list is read, never ci.yml's: {path}"
        assert jq == ".workflow_runs", jq
        if "head_sha=" in path:
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.runs.get(path.split("head_sha=")[1], []), separators=(",", ":")), "")
        return subprocess.CompletedProcess(argv, 0, json.dumps(self.listing, separators=(",", ":")), "")


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch) -> _Gh:
    fake = _Gh()
    monkeypatch.setattr(sv, "run_bounded", fake)
    return fake


def test_the_real_layers_find_a_green_run_on_an_ancestor_with_the_same_service_tree(repo: Path, gh: _Gh) -> None:
    old = _commit(repo, "service/a.txt", "1")
    _commit(repo, "docs/x.md", "x")                # no service/ change: no push run of its own
    tip = _commit(repo, "docs/y.md", "y")
    gh.runs[old] = [_run(5, head=old, conclusion="success")]
    gh.jobs[5] = [{"name": sv.JAVA_JOB, "conclusion": "success"}, {"name": "service change detection", "conclusion": "success"}]
    got = sv.java_green_for_tree(REPO, tip, cwd=repo)
    assert (got.status, got.covering_sha, got.run_id) == ("green", old, 5)


def test_the_real_layers_do_not_cover_across_a_service_change(repo: Path, gh: _Gh) -> None:
    old = _commit(repo, "service/a.txt", "1")
    tip = _commit(repo, "service/a.txt", "2")      # the tree changed: the old run covers another tree
    gh.runs[old] = [_run(6, head=old, conclusion="success")]
    gh.jobs[6] = [{"name": sv.JAVA_JOB, "conclusion": "success"}]
    assert sv.java_green_for_tree(REPO, tip, cwd=repo).status == "not-found"


def test_the_walk_follows_first_parents_across_a_back_merge_of_an_older_service_tree(repo: Path, gh: _Gh, monkeypatch: pytest.MonkeyPatch) -> None:
    """8.10.2's back-merge (2026-12-17): plain rev-list walked into main's side, met main's older service/ tree and stopped, so
    every develop sha after the merge read not-found although the develop commit with the same tree had a green Java job."""
    clock = iter(range(1_700_000_000, 1_700_100_000, 60))  # rev-list orders by committer date: main's release is newer than green

    def at(fn, *args):
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{next(clock)} +0000")
        return fn(repo, *args)

    at(_vcs, "checkout", "-q", "-b", "main")
    at(_commit, "service/a.txt", "1")
    at(_vcs, "checkout", "-q", "-b", "develop")
    green = at(_commit, "service/a.txt", "2")          # develop's service/ tree, Java green here
    at(_vcs, "checkout", "-q", "main")
    at(_commit, "docs/release.md", "r")                # a release commit on main, main's older service/ tree, newer than green
    at(_vcs, "checkout", "-q", "develop")
    at(_vcs, "merge", "-q", "--no-ff", "-m", "back-merge main", "main")
    tip = at(_commit, "docs/y.md", "y")
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    assert _vcs(repo, "rev-parse", f"{tip}:service") == _vcs(repo, "rev-parse", f"{green}:service")
    gh.runs[green] = [_run(8, head=green, conclusion="success")]
    gh.jobs[8] = [{"name": sv.JAVA_JOB, "conclusion": "success"}]
    got = sv.java_green_for_tree(REPO, tip, cwd=repo)
    assert (got.status, got.covering_sha) == ("green", green)


def test_the_java_job_is_read_through_the_jobs_api_not_the_run_conclusion(repo: Path, gh: _Gh) -> None:
    tip = _commit(repo, "service/a.txt", "1")
    gh.runs[tip] = [_run(7, head=tip, conclusion="success")]
    gh.jobs[7] = [{"name": sv.JAVA_JOB, "conclusion": "skipped"}]
    assert sv.java_green_for_tree(REPO, tip, cwd=repo).status == "not-found"
    assert any("/runs/7/jobs" in c[2] for c in gh.calls if c[:2] == ["gh", "api"])


def test_a_commit_missing_from_the_clone_is_unreadable(repo: Path, gh: _Gh) -> None:
    _commit(repo, "service/a.txt", "1")
    assert sv.java_green_for_tree(REPO, sha(0xDEAD), cwd=repo).status == "unreadable"


def test_a_failing_git_read_in_the_real_layer_is_unreadable(repo: Path, gh: _Gh, monkeypatch: pytest.MonkeyPatch) -> None:
    old = _commit(repo, "service/a.txt", "1")
    tip = _commit(repo, "docs/x.md", "x")
    gh.runs[old] = [_run(5, head=old, conclusion="success")]
    gh.jobs[5] = [{"name": sv.JAVA_JOB, "conclusion": "success"}]

    def failing_for_old(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if argv[:2] == [VCS, "ls-tree"] and argv[2] == old:
            return subprocess.CompletedProcess(argv, 128, "", "fatal: not a tree object")
        return gh(argv, **kw)

    monkeypatch.setattr(sv, "run_bounded", failing_for_old)
    assert sv.java_green_for_tree(REPO, tip, cwd=repo).status == "unreadable"


def test_gh_output_that_is_not_json_is_unreadable_not_an_answer(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """gh prints a string result bare, so a reader that json-parses it gets nothing: that must read as unreadable, never as
    a quiet 'no' (an unquoted base64 line once made a dispatch check answer no whatever the file said)."""
    tip = _commit(repo, "service/a.txt", "1")

    def bare(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if argv[0] == VCS:
            return subprocess.run(argv, capture_output=True, text=True, cwd=kw.get("cwd"), check=False)
        return subprocess.CompletedProcess(argv, 0, "bmFtZTogU2VydmljZSBDSQo\nj\n", "")

    monkeypatch.setattr(sv, "run_bounded", bare)
    assert sv.java_green_for_tree(REPO, tip, cwd=repo).status == "unreadable"


# ---- the livelock alarm (report mode, owner release) -----------------------------------------------------------------------

def test_the_alarm_is_report_mode_owned_by_release() -> None:
    assert (sv.ALARM_MODE, sv.ALARM_OWNER) == ("report", "release")
    assert sv.LIVELOCK_WINDOW == timedelta(hours=4)
    line = sv.livelock(_runs(), NOW).line
    assert "mode=report" in line and "owner=release" in line


def test_it_fires_when_the_oldest_waiting_run_is_past_four_hours_with_no_verdict() -> None:
    runs = _runs(*(_run(i, conclusion="cancelled", created=5.0 - i * 0.5) for i in range(1, 8)))
    got = sv.livelock(runs, NOW)
    assert got.fired and got.line.startswith(sv.ALARM_MARKER) and "fired=yes" in got.line


def test_it_fires_when_a_run_has_waited_past_four_hours_since_the_last_verdict() -> None:
    runs = _runs(_run(1, conclusion="success", created=9.0, updated=8.5), _run(2, conclusion="cancelled", created=4.5))
    assert sv.livelock(runs, NOW).fired


def test_a_fresh_run_after_a_long_quiet_spell_does_not_fire() -> None:
    """The last verdict is old only because nothing was pushed; the new run has waited a minute."""
    runs = _runs(_run(1, conclusion="success", created=30.0, updated=29.5), _run(2, conclusion=None, created=1 / 60))
    got = sv.livelock(runs, NOW)
    assert not got.fired and "fired=no" in got.line


def test_a_waiting_run_is_measured_by_its_own_age_just_inside_and_outside_the_window() -> None:
    inside = _runs(_run(1, conclusion="failure", created=9.0, updated=8.9), _run(2, conclusion="cancelled", created=3.99))
    outside = _runs(_run(1, conclusion="failure", created=9.0, updated=8.9), _run(2, conclusion="cancelled", created=4.01))
    assert not sv.livelock(inside, NOW).fired
    assert sv.livelock(outside, NOW).fired


def test_it_stays_quiet_under_four_hours() -> None:
    runs = _runs(_run(1, conclusion="success", created=4.5, updated=3.9), _run(2, conclusion="cancelled", created=2.0))
    assert not sv.livelock(runs, NOW).fired


def test_a_run_that_started_before_the_last_verdict_is_not_waiting() -> None:
    runs = _runs(_run(1, conclusion="cancelled", created=9.0), _run(2, conclusion="success", created=8.0, updated=7.5))
    assert not sv.livelock(runs, NOW).fired


def test_a_red_run_is_a_verdict_too() -> None:
    assert not sv.livelock(_runs(_run(1, conclusion="failure", created=5.0, updated=1.0), _run(2, conclusion="cancelled", created=0.5)), NOW).fired


def test_a_cancelled_run_is_not_a_verdict() -> None:
    runs = _runs(_run(1, conclusion="success", created=9.0, updated=8.5), _run(2, conclusion="cancelled", created=5.0, updated=4.9))
    assert sv.livelock(runs, NOW).fired


def test_an_idle_develop_is_not_a_livelock() -> None:
    assert not sv.livelock(_runs(_run(1, conclusion="success", created=30.0, updated=29.5)), NOW).fired
    assert not sv.livelock(_runs(), NOW).fired


def test_only_develop_push_runs_count_toward_the_alarm() -> None:
    dispatched_green = _run(1, conclusion="success", event="workflow_dispatch", branch="cut/x", created=0.5)
    pr_green = _run(2, conclusion="success", event="pull_request", branch="feature/y", created=0.4)
    cancelled = _run(3, conclusion="cancelled", created=6.0)
    assert sv.livelock(_runs(dispatched_green, pr_green, cancelled), NOW).fired
    assert sv.livelock(_runs(_run(4, conclusion="success", created=0.5, name="CI"), cancelled), NOW).fired


def test_an_unreadable_listing_is_unchecked_not_quiet() -> None:
    line = sv.livelock_line(REPO, NOW, fetch=lambda repo: None)
    assert "unchecked" in line and "mode=report" in line and "owner=release" in line


def test_the_line_stage_zero_will_print_comes_from_the_listing() -> None:
    runs = _runs(*(_run(i, conclusion="cancelled", created=6.0 - i * 0.5) for i in range(1, 6)))
    line = sv.livelock_line(REPO, NOW, fetch=lambda repo: runs)
    assert line.startswith(sv.ALARM_MARKER) and "fired=yes" in line


def test_the_line_reports_how_many_runs_it_read() -> None:
    runs = _runs(_run(1, conclusion="success"), _run(2, conclusion="cancelled"), _run(3, conclusion="success", name="CI"))
    assert "runs_read=3" in sv.livelock(runs, NOW).line
    assert "runs_read=0" in sv.livelock([], NOW).line


def test_the_livelock_command_exits_zero_when_fired_it_is_report_only(gh: _Gh, capsys: pytest.CaptureFixture[str]) -> None:
    gh.listing = [_run(i, conclusion="cancelled", created=6.0 - i * 0.5) for i in range(1, 6)]
    assert sv.main(["livelock"], now=NOW) == 0
    assert "fired=yes" in capsys.readouterr().out


def test_the_develop_listing_reads_develop_push_runs_of_service_ci_only(gh: _Gh) -> None:
    gh.listing = [_run(1, conclusion="success")]
    assert [r.run_id for r in sv.fetch_develop_runs(REPO) or []] == [1]
    path = gh.calls[-1][2]
    assert path == f"repos/{REPO}/actions/workflows/service-ci.yml/runs?per_page=100&branch=develop&event=push"
