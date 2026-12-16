# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-zzbtl.4: at the engine freeze, cancel the develop Service CI runs that are in progress or pending on a STRICT
ancestor of ``TAG_SHA`` whose ``service/`` tree differs from ``TAG_SHA``'s, so the cut's run never queues behind them (Sam,
2026-12-15, rule 4).

Never ``TAG_SHA``'s own run, never a run on an ancestor that shares ``TAG_SHA``'s ``service/`` tree (it covers the cut: it is
reported ``kept``), never a run on a non-ancestor (a sibling branch, or a later develop commit), never a completed run, a pull
request's run or a dispatched run, never another workflow (``ci.yml``). A clone that cannot answer (``TAG_SHA`` missing, not a
repository, a git read failing) is unreadable: nothing is cancelled and the result is ``None``, never an empty list. A run older
than 24 hours is ``stale``. ``dry_run`` lists what it would cancel (run id, sha, status, age) and cancels nothing. The pure core (:func:`nexus.ci_service_verdict.superseded_runs`) takes runs and
an is-ancestor callable; the layer over ``gh`` and ``git`` is tested with the subprocess seam stubbed and a real repository.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from nexus import ci_service_verdict as sv

from tests.test_ci_service_verdict import NOW, REPO, VCS, _commit, _Gh, _run, _runs, _vcs, sha

T = sha(0x7A6)
ANC = sha(0xA01)
ANC2 = sha(0xA02)
SIBLING = sha(0x51B)
LATER = sha(0x1A7)


def _ancestors(*known: str) -> Any:
    return lambda candidate, tag: candidate in known and tag == T


def _ids(selected: list[sv.RunRecord]) -> list[int]:
    return sorted(r.run_id for r in selected)


# ---- the pure core ---------------------------------------------------------------------------------------------------------

def test_in_progress_and_pending_runs_on_strict_ancestors_are_selected() -> None:
    runs = _runs(
        _run(1, conclusion=None, head=ANC, status="in_progress"),
        _run(2, conclusion=None, head=ANC2, status="queued"),
        _run(3, conclusion=None, head=ANC2, status="pending"),
        _run(4, conclusion=None, head=ANC2, status="waiting"),
    )
    assert _ids(sv.superseded_runs(runs, T, _ancestors(ANC, ANC2))) == [1, 2, 3, 4]


def test_an_ancestor_run_covering_the_tag_shas_tree_is_kept_not_cancelled() -> None:
    runs = _runs(
        _run(1, conclusion=None, head=ANC, status="in_progress"),      # shares TAG_SHA's service/ tree: it is the cut's run
        _run(2, conclusion=None, head=ANC2, status="in_progress"),     # another tree: cancelled
    )
    covers = lambda c: c == ANC  # noqa: E731
    assert _ids(sv.superseded_runs(runs, T, _ancestors(ANC, ANC2), covers)) == [2]
    cancel, kept = sv.split_ancestor_runs(runs, T, _ancestors(ANC, ANC2), covers)
    assert _ids(cancel) == [2] and _ids(kept) == [1]


def test_the_tag_shas_own_run_is_never_selected_even_though_a_commit_is_its_own_ancestor() -> None:
    runs = _runs(_run(1, conclusion=None, head=T, status="in_progress"))
    assert sv.superseded_runs(runs, T, lambda c, t: True) == []


def test_a_sibling_or_a_later_commit_is_never_selected() -> None:
    runs = _runs(_run(1, conclusion=None, head=SIBLING, status="in_progress"), _run(2, conclusion=None, head=LATER, status="queued"))
    assert sv.superseded_runs(runs, T, _ancestors(ANC)) == []


def test_a_completed_run_is_never_selected() -> None:
    runs = _runs(_run(1, conclusion="success", head=ANC), _run(2, conclusion="cancelled", head=ANC), _run(3, conclusion="failure", head=ANC))
    assert sv.superseded_runs(runs, T, _ancestors(ANC)) == []


def test_only_service_ci_develop_push_runs_are_selected() -> None:
    runs = _runs(
        _run(1, conclusion=None, head=ANC, status="in_progress", name="CI"),                                # ci.yml
        _run(2, conclusion=None, head=ANC, status="in_progress", event="pull_request", branch="feature/x"),  # a PR's run
        _run(3, conclusion=None, head=ANC, status="in_progress", event="workflow_dispatch", branch="cut/x"),  # a dispatch
        _run(4, conclusion=None, head=ANC, status="in_progress", branch="main"),                            # not develop
        _run(5, conclusion=None, head=ANC, status="in_progress", name="windows-pg-bundle-rehearsal"),
        _run(6, conclusion=None, head=ANC, status="in_progress"),                                            # the one
    )
    assert _ids(sv.superseded_runs(runs, T, _ancestors(ANC))) == [6]


def test_a_sha_that_is_not_a_full_commit_id_is_never_selected_and_never_reaches_the_ancestry_check() -> None:
    asked: list[str] = []

    def ancestor(c: str, t: str) -> bool:
        asked.append(c)
        return True

    runs = _runs(_run(1, conclusion=None, head="abc123", status="in_progress"))
    assert sv.superseded_runs(runs, T, ancestor) == [] and asked == []


@pytest.mark.parametrize("bad", ["", "abc1234", "A" * 40])
def test_the_tag_sha_must_be_a_full_40_hex_sha(bad: str) -> None:
    with pytest.raises(ValueError, match="40"):
        sv.superseded_runs([], bad, lambda c, t: True)


# ---- the layers over gh and git ---------------------------------------------------------------------------------------------

@pytest.fixture
def history(tmp_path: Path) -> dict[str, Any]:
    """develop: c1 - c2 - T - L; a sibling S branched from c1."""
    r = tmp_path / "clone"
    r.mkdir()
    _vcs(r, "init", "-q", "-b", "develop")
    c1 = _commit(r, "service/a.txt", "1")
    _vcs(r, "checkout", "-q", "-b", "side")
    s = _commit(r, "service/s.txt", "s")
    _vcs(r, "checkout", "-q", "develop")
    c2 = _commit(r, "service/a.txt", "2")
    t = _commit(r, "service/a.txt", "3")
    later = _commit(r, "service/a.txt", "4")
    return {"repo": r, "c1": c1, "c2": c2, "t": t, "later": later, "s": s}


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch, history: dict[str, Any]) -> _Gh:
    fake = _Gh()
    h = history
    fake.listing = [
        _run(10, conclusion=None, head=h["c1"], status="in_progress", created=2.0),
        _run(11, conclusion=None, head=h["c2"], status="queued", created=1.5),
        _run(12, conclusion=None, head=h["t"], status="in_progress", created=1.0),          # the tag's own run
        _run(13, conclusion=None, head=h["later"], status="queued", created=0.5),            # a later commit
        _run(14, conclusion=None, head=h["s"], status="in_progress", created=1.0, branch="develop"),  # a sibling's push
        _run(15, conclusion="success", head=h["c1"], created=3.0),                           # completed
        _run(16, conclusion=None, head=h["c2"], status="in_progress", name="CI"),            # another workflow
    ]
    monkeypatch.setattr(sv, "run_bounded", fake)
    return fake


def _posts(gh: _Gh) -> list[str]:
    return [c[-1] for c in gh.calls if "-X" in c]


def test_a_dry_run_lists_run_sha_status_and_age_and_cancels_nothing(history: dict[str, Any], gh: _Gh) -> None:
    got = sv.cancel_superseded(REPO, history["t"], dry_run=True, now=NOW, cwd=history["repo"])
    assert got is not None
    assert [(s.run_id, s.head_sha, s.status, s.age_minutes, s.outcome) for s in got] == [
        (10, history["c1"], "in_progress", 120, "would-cancel"),
        (11, history["c2"], "queued", 90, "would-cancel"),
    ]
    assert _posts(gh) == []


def test_for_real_it_cancels_exactly_the_strict_ancestors_runs(history: dict[str, Any], gh: _Gh) -> None:
    got = sv.cancel_superseded(REPO, history["t"], dry_run=False, now=NOW, cwd=history["repo"])
    assert got is not None and [(s.run_id, s.outcome) for s in got] == [(10, "cancelled"), (11, "cancelled")]
    assert _posts(gh) == [f"repos/{REPO}/actions/runs/10/cancel", f"repos/{REPO}/actions/runs/11/cancel"]


def test_a_refused_cancel_is_reported_not_raised_and_the_rest_go_on(history: dict[str, Any], gh: _Gh) -> None:
    gh.cancel_status[10] = 409                    # the run finished while we looked
    got = sv.cancel_superseded(REPO, history["t"], dry_run=False, now=NOW, cwd=history["repo"])
    assert got is not None
    assert got[0].outcome.startswith("failed") and got[1].outcome == "cancelled"


def test_only_service_cis_run_list_is_read_never_ci_yml(history: dict[str, Any], gh: _Gh) -> None:
    sv.cancel_superseded(REPO, history["t"], dry_run=True, now=NOW, cwd=history["repo"])
    reads = [c[2] for c in gh.calls if c[:2] == ["gh", "api"] and "-X" not in c]
    assert reads == [f"repos/{REPO}/actions/workflows/service-ci.yml/runs?per_page=100&branch=develop&event=push"]


def test_a_commit_missing_from_the_clone_is_not_cancelled(history: dict[str, Any], gh: _Gh) -> None:
    gh.listing = [_run(20, conclusion=None, head=sha(0xDEAD), status="in_progress")]
    assert sv.cancel_superseded(REPO, history["t"], dry_run=False, now=NOW, cwd=history["repo"]) == []
    assert _posts(gh) == []


def test_an_unreadable_listing_is_none_and_cancels_nothing(history: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, "", "HTTP 502")

    monkeypatch.setattr(sv, "run_bounded", broken)
    assert sv.cancel_superseded(REPO, history["t"], dry_run=False, now=NOW, cwd=history["repo"]) is None


@pytest.fixture
def covered(tmp_path: Path) -> dict[str, Any]:
    """develop: c1 (service) - t0 (service) - d1 (docs) - T (docs): t0 shares T's service/ tree, c1 does not."""
    r = tmp_path / "clone2"
    r.mkdir()
    _vcs(r, "init", "-q", "-b", "develop")
    c1 = _commit(r, "service/a.txt", "1")
    t0 = _commit(r, "service/a.txt", "2")
    d1 = _commit(r, "docs/x.md", "x")
    t = _commit(r, "docs/y.md", "y")
    return {"repo": r, "c1": c1, "t0": t0, "d1": d1, "t": t}


def test_an_active_same_tree_ancestor_is_kept_and_a_different_tree_one_is_cancelled(covered: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Gh()
    fake.listing = [
        _run(40, conclusion=None, head=covered["c1"], status="in_progress", created=2.0),
        _run(41, conclusion=None, head=covered["t0"], status="in_progress", created=1.0),
    ]
    monkeypatch.setattr(sv, "run_bounded", fake)
    got = sv.cancel_superseded(REPO, covered["t"], dry_run=False, now=NOW, cwd=covered["repo"])
    assert got is not None
    assert [(s.run_id, s.outcome) for s in got] == [(40, "cancelled"), (41, "kept: covers the tree")]
    assert _posts(fake) == [f"repos/{REPO}/actions/runs/40/cancel"]


def test_a_missing_tag_sha_is_unreadable_never_an_empty_answer(history: dict[str, Any], gh: _Gh,
                                                               monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert sv.cancel_superseded(REPO, sha(0xDEAD), dry_run=False, now=NOW, cwd=history["repo"]) is None
    assert _posts(gh) == []
    monkeypatch.chdir(history["repo"])
    assert sv.main(["cancel", sha(0xDEAD)], now=NOW) == 3
    assert "unreadable" in capsys.readouterr().out


def test_a_directory_that_is_not_a_repository_is_unreadable(tmp_path: Path, gh: _Gh) -> None:
    assert sv.cancel_superseded(REPO, T, dry_run=False, now=NOW, cwd=tmp_path) is None
    assert _posts(gh) == []


def test_a_git_failure_reading_the_walk_is_unreadable_not_zero(history: dict[str, Any], gh: _Gh, monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if argv[:2] == [VCS, "ls-tree"]:
            return subprocess.CompletedProcess(argv, 128, "", "fatal")
        return gh(argv, **kw)

    monkeypatch.setattr(sv, "run_bounded", failing)
    assert sv.cancel_superseded(REPO, history["t"], dry_run=False, now=NOW, cwd=history["repo"]) is None
    assert _posts(gh) == []


def test_a_run_older_than_a_day_is_stale_and_its_refused_cancel_does_not_fail_the_command(
        history: dict[str, Any], gh: _Gh, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    gh.listing = [
        _run(50, conclusion=None, head=history["c1"], status="queued", created=30.0),        # 30 h: stale
        _run(51, conclusion=None, head=history["c2"], status="in_progress", created=1.0),
    ]
    got = sv.cancel_superseded(REPO, history["t"], dry_run=True, now=NOW, cwd=history["repo"])
    assert got is not None and [(s.run_id, s.stale) for s in got] == [(50, True), (51, False)]
    monkeypatch.chdir(history["repo"])
    gh.cancel_status[50] = 409                                  # the stale run's cancel is refused
    assert sv.main(["cancel", history["t"]], now=NOW) == 0
    out = capsys.readouterr().out
    assert "stale=yes" in out and out.splitlines()[-1] == "SERVICE_CI_CANCEL dry_run=no n=2 kept=0 stale=1"
    gh.cancel_status.clear()
    gh.cancel_status[51] = 409                                  # a refused cancel of a fresh run is a failure
    assert sv.main(["cancel", history["t"]], now=NOW) == 1


# ---- the command line the cut's Step 2 runs ---------------------------------------------------------------------------------

def test_the_cancel_command_prints_one_line_per_run_and_a_summary(history: dict[str, Any], gh: _Gh, monkeypatch: pytest.MonkeyPatch,
                                                                   capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(history["repo"])
    assert sv.main(["cancel", history["t"], "--dry-run"], now=NOW) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("would-cancel run=10 ") and f"sha={history['c1'][:12]}" in out[0] and "age_min=120" in out[0]
    assert out[-1] == "SERVICE_CI_CANCEL dry_run=yes n=2 kept=0 stale=0"
    assert _posts(gh) == []
    assert sv.main(["cancel", history["t"]], now=NOW) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "SERVICE_CI_CANCEL dry_run=no n=2 kept=0 stale=0"
    assert len(_posts(gh)) == 2


def test_the_green_command_exits_by_status(history: dict[str, Any], gh: _Gh, monkeypatch: pytest.MonkeyPatch,
                                           capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(history["repo"])
    t = history["t"]
    assert sv.main(["green", t]) == 2                                   # nothing covers it yet: not found, not red
    assert "status=not-found" in capsys.readouterr().out
    gh.runs[t] = [_run(29, head=t, conclusion=None, status="in_progress")]
    assert sv.main(["green", t]) == 5                                  # in flight: wait
    out = capsys.readouterr().out
    assert "status=pending" in out and "running=1" in out
    gh.runs[t] = [_run(30, head=t, conclusion="failure")]
    gh.jobs[30] = [{"name": sv.JAVA_JOB, "conclusion": "failure"}]
    assert sv.main(["green", t]) == 1 and "status=red" in capsys.readouterr().out
    gh.runs[t] = [_run(31, head=t, conclusion="success")]
    gh.jobs[31] = [{"name": sv.JAVA_JOB, "conclusion": "success"}]
    assert sv.main(["green", t]) == 0
    assert f"status=green covering={t} run=31" in capsys.readouterr().out
    assert sv.main(["green", "abc1234"]) == 4                           # a short sha is refused
