# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl; scripts/check_release_picks_green.py,.claude/skills/release/SKILL.md
# class: A
"""The release-lane gate: a commit on the release branch needs a develop twin that a develop CI run already judged green.

On release 8.9.x/8.10.2 commits were cherry-picked into the release branch before develop CI had run on them, release-PR CI went
red, and the preflight and battery reran (0.7 to 1.2 h). ``scripts/check_release_picks_green.py`` refuses that push. These tests use
a real throw-away git repository for the history side and an injected ``gh_json`` for the GitHub side (as the ci_service_verdict
tests do), so nothing here reads the network. ``scripts/`` is on ``pythonpath``, so the module imports directly.
"""
from __future__ import annotations

import pytest
from _release_picks_harness import JAVA, PYTEST_GATE, REPO
from _release_picks_harness import Gh as _Gh
from _release_picks_harness import Repo as _Repo
from _release_picks_harness import run as _run
from _release_picks_harness import short as _short
from _release_picks_harness import vcs as _vcs

import check_release_picks_green as gate

assert JAVA and REPO  # re-exported for readers of this file


@pytest.fixture
def repo(tmp_path):
    return _Repo(tmp_path / "clone")


# ---- the pass cases --------------------------------------------------------------------------------------------------------

def test_a_pick_whose_develop_twin_has_a_green_covering_run_passes(repo, capsys):
    x = repo.develop("a.txt", "a\n", "fix a")
    gh = _Gh()
    gh.green(x)
    repo.release_from_main()
    repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert "1 commits examined (0 at the cut point, 1 picks from develop, 0 release-only)" in out
    assert _short(x) in out


def test_a_cut_with_no_picks_and_a_green_cut_point_passes_and_is_judged_once(repo, capsys):
    repo.develop("a.txt", "a\n")
    tip = repo.develop("b.txt", "b\n")  # the first commit has no run of its own: the cut point speaks for both
    gh = _Gh()
    gh.green(tip)
    repo.checkout("release", new_from="develop")
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"2 commits covered by the cut point {_short(tip)} (green)" in out
    assert "2 commits examined (2 at the cut point, 0 picks from develop, 0 release-only)" in out
    assert "twin=" not in out, "the commits behind the cut point are not mapped one by one"


def test_zero_commits_is_a_legitimate_pass_and_says_so(repo, capsys):
    repo.checkout("release", new_from="main")
    code, out, _ = _run(repo, _Gh(), capsys)
    assert code == 0
    assert "0 commits examined (0 at the cut point, 0 picks from develop, 0 release-only)" in out
    assert "nothing to check" in out


def test_a_batched_push_passes_when_the_green_run_is_on_a_later_descendant(repo, capsys):
    x = repo.develop("a.txt", "a\n")  # pushed in one batch with the next: no run of its own
    y = repo.develop("b.txt", "b\n")
    gh = _Gh()
    gh.green(y)
    repo.release_from_main()
    repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"twin={_short(x)}  covering={_short(y)}" in out


def test_a_cancelled_run_judges_nothing_so_the_walk_goes_on_to_the_next_run(repo, capsys):
    x = repo.develop("a.txt", "a\n")
    y = repo.develop("b.txt", "b\n")
    gh = _Gh()
    gh.run(x, conclusion="cancelled")  # a superseded run: no verdict
    gh.green(y)
    repo.release_from_main()
    repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"covering={_short(y)}" in out


def test_a_service_commit_passes_with_java_green(repo, capsys):
    x = repo.develop("service/a.java", "a\n")
    gh = _Gh()
    gh.green(x, java="success")
    repo.release_from_main()
    repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out


def test_a_commit_that_does_not_touch_service_ignores_a_red_java_job(repo, capsys):
    x = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.green(x, java="failure")
    repo.release_from_main()
    repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out


# ---- the refusal cases -----------------------------------------------------------------------------------------------------

def test_no_covering_run_yet_refuses(repo, capsys):
    x = repo.develop("a.txt", "a\n")
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, _Gh(), capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: no covering run yet" in out


def test_a_run_in_progress_refuses(repo, capsys):
    x = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.run(x, conclusion=None, status="in_progress")
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: in progress" in out


def test_a_red_run_refuses(repo, capsys):
    x = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.run(x, conclusion="failure")
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: red" in out


def test_a_green_run_with_no_pytest_gate_check_refuses(repo, capsys):
    x = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.run(x)
    gh.checks[x] = [{"name": "ruff", "status": "completed", "conclusion": "success"}]
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: pytest-gate missing" in out


def test_a_red_pytest_gate_refuses(repo, capsys):
    x = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.run(x)
    gh.checks[x] = [{"name": PYTEST_GATE, "status": "completed", "conclusion": "failure"}]
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: pytest-gate red" in out


def test_a_service_commit_with_java_red_refuses(repo, capsys):
    x = repo.develop("service/a.java", "a\n")
    gh = _Gh()
    gh.green(x, java="failure")
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: Java red" in out


def test_a_service_commit_with_no_service_ci_run_on_its_tree_refuses(repo, capsys):
    x = repo.develop("service/a.java", "a\n")
    gh = _Gh()
    gh.green(x)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: Java job missing" in out


def test_a_later_commit_that_reverts_the_pick_refuses_even_when_a_green_run_lands_after_it(repo, capsys):
    x = repo.develop("a.txt", "a\n")
    repo.checkout("develop")
    _vcs(repo.path, "revert", "--no-edit", x)
    z = repo.develop("c.txt", "c\n")  # the first commit with a run: after the revert
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: release carries content CI at {_short(z)} did not test" in out


def test_a_pick_rewritten_by_a_later_commit_refuses(repo, capsys):
    x = repo.develop("a.txt", "one\n")
    z = repo.develop("a.txt", "two\n")  # the line the pick added is gone
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: release carries content CI at {_short(z)} did not test" in out


def test_the_walk_is_by_ancestry_never_by_time(repo, capsys):
    x = repo.develop("a.txt", "a\n")
    repo.checkout("side", new_from="main")
    s = repo.commit("side.txt", "s\n", "side commit")  # a green run, but not a descendant of x
    repo.checkout("develop")
    _vcs(repo.path, "merge", "-q", "--no-ff", "-m", "merge side", "side")  # the merge has no run
    gh = _Gh()
    gh.green(s)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: no covering run yet" in out


def test_every_refused_sha_is_named_in_the_closing_list(repo, capsys):
    a = repo.develop("a.txt", "a\n")
    b = repo.develop("b.txt", "b\n")
    repo.release_from_main()
    pa, pb = repo.pick(a), repo.pick(b)
    code, out, _ = _run(repo, _Gh(), capsys)
    assert code == 1
    assert "2 commits examined (0 at the cut point, 2 picks from develop, 0 release-only)" in out
    assert out.count("REFUSED") == 2
    assert _short(pa) in out and _short(pb) in out


# ---- the mapping -----------------------------------------------------------------------------------------------------------

def test_a_release_only_commit_is_listed_and_not_refused(repo, capsys):
    repo.release_from_main()
    own = repo.commit("fix.txt", "release fix\n", "a fix written on the release branch")
    code, out, _ = _run(repo, _Gh(), capsys)
    assert code == 0, out
    assert f"{_short(own)}  release-only, judged by release-PR CI" in out
    assert "1 commits examined (0 at the cut point, 0 picks from develop, 1 release-only)" in out


def test_a_cherry_pick_trailer_maps_a_pick_whose_patch_changed(repo, capsys):
    x = repo.develop("a.txt", "a\n", "fix a")
    repo.develop("b.txt", "b\n")
    gh = _Gh()
    gh.green(x)
    repo.release_from_main()
    # a conflict-resolved pick: a different patch than develop's, but it names its source
    repo.commit("a.txt", "a edited for the release\n", f"fix a\n\n(cherry picked from commit {x})")
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"twin={_short(x)}" in out
    assert "1 commits examined (0 at the cut point, 1 picks from develop, 0 release-only)" in out


def test_a_trailer_naming_a_commit_that_is_not_on_develop_refuses_on_its_own_line(repo, capsys):
    repo.checkout("elsewhere", new_from="main")
    stray = repo.commit("s.txt", "s\n", "stray")
    repo.release_from_main()
    pick = repo.commit("t.txt", "t\n", f"fix\n\n(cherry picked from commit {stray})")
    code, out, _ = _run(repo, _Gh(), capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: pick from {_short(stray)}, which is not on develop" in out
    assert gate.RELEASE_ONLY not in out
    assert "1 commits examined (0 at the cut point, 1 picks from develop, 0 release-only)" in out


def test_a_trailer_naming_a_commit_this_clone_lacks_exits_2_and_says_to_fetch(repo, capsys):
    repo.release_from_main()
    repo.commit("t.txt", "t\n", "fix\n\n(cherry picked from commit " + "d" * 40 + ")")
    code, out, err = _run(repo, _Gh(), capsys)
    assert code == 2
    assert "fetch origin develop first" in err
    assert "commits examined" not in out


def test_a_patch_id_match_maps_a_pick_with_no_trailer(repo, capsys):
    repo.develop("z.txt", "z\n")  # x's parent is not main's tip, so the pick is a new commit even in the same second
    x = repo.develop("a.txt", "a\n", "fix a")
    repo.develop("b.txt", "b\n")
    gh = _Gh()
    gh.green(x)
    repo.release_from_main()
    pick = repo.pick(x, trailer=False)
    assert pick != x
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"{_short(pick)}  twin={_short(x)}" in out


# ---- gh and git that cannot be read ----------------------------------------------------------------------------------------

def test_an_unreadable_gh_exits_2_never_a_pass(repo, capsys):
    x = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.green(x)
    gh.fail = True
    repo.release_from_main()
    repo.pick(x)
    code, out, err = _run(repo, gh, capsys)
    assert code == 2
    assert "UNREADABLE" in err
    assert "commits examined" not in out


def test_an_unreadable_ref_exits_2(repo, capsys):
    code, _, err = _run(repo, _Gh(), capsys, release="no-such-ref")
    assert code == 2
    assert "UNREADABLE" in err


def test_a_check_run_page_beyond_the_first_is_read(repo, capsys):
    x = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.run(x)
    filler = [{"name": f"job-{i}", "status": "completed", "conclusion": "success"} for i in range(100)]
    gh.checks[x] = filler + [{"name": PYTEST_GATE, "status": "completed", "conclusion": "success"}]  # page 2 holds the gate
    repo.release_from_main()
    repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert any("page=2" in c for c in gh.calls)


def test_a_red_pytest_gate_on_the_second_page_is_not_missed(repo, capsys):
    x = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.run(x)
    filler = [{"name": f"job-{i}", "status": "completed", "conclusion": "success"} for i in range(100)]
    gh.checks[x] = filler + [{"name": PYTEST_GATE, "status": "completed", "conclusion": "failure"}]  # page 2
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: pytest-gate red" in out


def test_the_defaults_are_head_origin_main_origin_develop():
    args = gate.build_parser().parse_args([])
    assert (args.release_ref, args.base, args.develop, args.repo) == ("HEAD", "origin/main", "origin/develop", "Hellblazer/nexus")


# ---- the cut point: judged once; only what comes after it is judged per commit -------------------------------------------------

def _cut_at_develop(repo: _Repo) -> None:
    repo.checkout("release", new_from="develop")


def test_a_cut_point_with_no_run_of_its_own_refuses_naming_it_even_when_a_later_commit_is_green(repo, capsys):
    fork = repo.develop("a.txt", "a\n")
    _cut_at_develop(repo)
    later = repo.develop("b.txt", "b\n")  # develop moves on; the release stays cut at the older commit
    gh = _Gh()
    gh.green(later)
    repo.checkout("release")
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(fork)}: the cut point {_short(fork)} has no CI run of its own; cut at a commit that has one" in out


def test_a_cut_point_run_in_progress_refuses_naming_it(repo, capsys):
    fork = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.run(fork, conclusion=None, status="in_progress")
    _cut_at_develop(repo)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(fork)}: the cut point {_short(fork)} has a CI run in progress" in out


def test_a_red_cut_point_refuses_naming_it(repo, capsys):
    fork = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.run(fork, conclusion="failure")
    _cut_at_develop(repo)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(fork)}: the cut point {_short(fork)} is red" in out


def test_a_cut_point_without_pytest_gate_refuses(repo, capsys):
    fork = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.run(fork)
    gh.checks[fork] = []
    _cut_at_develop(repo)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(fork)}: the cut point {_short(fork)}: pytest-gate missing" in out


def test_a_cut_that_carries_service_changes_needs_the_java_job_green_at_the_cut_point(repo, capsys):
    repo.develop("service/a.java", "a\n")
    fork = repo.develop("b.txt", "b\n")
    gh = _Gh()
    gh.green(fork, java="failure")  # service/ is somewhere behind the cut point, not in the tip commit
    _cut_at_develop(repo)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(fork)}: the cut point {_short(fork)}: Java red" in out


def test_a_cut_without_service_changes_ignores_a_red_java_job_at_the_cut_point(repo, capsys):
    fork = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.green(fork, java="failure")
    _cut_at_develop(repo)
    code, _, _ = _run(repo, gh, capsys)
    assert code == 0


def test_picks_after_the_cut_point_are_still_mapped_and_judged_one_by_one(repo, capsys):
    fork = repo.develop("a.txt", "a\n")
    later = repo.develop("b.txt", "b\n")  # develop moved on after the cut
    gh = _Gh()
    gh.green(fork)
    gh.green(later)
    repo.checkout("release", new_from=fork)
    pick = repo.pick(later)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"1 commits covered by the cut point {_short(fork)} (green)" in out
    assert f"{_short(pick)}  twin={_short(later)}  covering={_short(later)}  ok" in out
    assert "2 commits examined (1 at the cut point, 1 picks from develop, 0 release-only)" in out


def test_a_pick_after_the_cut_point_with_no_run_refuses_while_the_cut_point_stays_green(repo, capsys):
    fork = repo.develop("a.txt", "a\n")
    later = repo.develop("b.txt", "b\n")
    gh = _Gh()
    gh.green(fork)
    repo.checkout("release", new_from=fork)
    pick = repo.pick(later)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: no covering run yet" in out
    assert "REFUSED " + _short(fork) not in out


def test_a_pick_after_the_cut_point_that_a_later_commit_reverted_still_refuses(repo, capsys):
    fork = repo.develop("a.txt", "a\n")
    x = repo.develop("b.txt", "b\n")
    _vcs(repo.path, "revert", "--no-edit", x)
    z = repo.develop("c.txt", "c\n")
    gh = _Gh()
    gh.green(fork)
    gh.green(z)
    repo.checkout("release", new_from=fork)
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: release carries content CI at {_short(z)} did not test" in out


def test_a_release_only_fix_on_a_cut_branch_is_listed_and_not_refused(repo, capsys):
    fork = repo.develop("a.txt", "a\n")
    gh = _Gh()
    gh.green(fork)
    _cut_at_develop(repo)
    own = repo.commit("fix.txt", "release fix\n", "a fix written on the release branch")
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"{_short(own)}  {gate.RELEASE_ONLY}" in out
    assert "2 commits examined (1 at the cut point, 0 picks from develop, 1 release-only)" in out


# ---- a red covering run superseded by a later green one (the 8.10.4 RDR-260 guard picks) ------------------------------------

def test_a_red_pick_whose_fix_is_also_picked_passes_at_the_fixs_green_run(repo, capsys):
    x = repo.develop("a.txt", "a\nbug\n", "guard")
    fix = repo.develop("a.txt", "a\nfixed\n", "fix the guard")
    gh = _Gh()
    gh.run(x, conclusion="failure")
    gh.green(fix)
    repo.release_from_main()
    pick = repo.pick(x)
    repo.pick(fix)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"{_short(pick)}  twin={_short(x)}  covering={_short(fix)}  ok (red at {_short(x)}, superseded by {_short(fix)}" in out


def test_a_red_pick_whose_green_fix_is_not_picked_refuses_naming_the_fix(repo, capsys):
    x = repo.develop("a.txt", "a\nb\n", "guard")
    fix = repo.develop("a.txt", "a\nb\nc\n", "fix the guard")  # keeps every line of x, so only the unpicked fix can refuse
    gh = _Gh()
    gh.run(x, conclusion="failure")
    gh.green(fix)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1, out
    assert (
        f"REFUSED {_short(pick)}: red (CI run concluded failure on {_short(x)}); not superseded: "
        f"{_short(fix)} landed between the red run on {_short(x)} and the green run on {_short(fix)} and the release does not carry it"
    ) in out


def test_a_red_pick_whose_change_is_gone_at_the_green_run_refuses(repo, capsys):
    x = repo.develop("a.txt", "a\nbug\n", "guard")
    fix = repo.develop("a.txt", "a\nfixed\n", "fix the guard")
    gh = _Gh()
    gh.run(x, conclusion="failure")
    gh.green(fix)
    repo.release_from_main()
    pick = repo.pick(x)  # the release carries "bug", which CI at the fix never tested
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1, out
    assert f"REFUSED {_short(pick)}: red (CI run concluded failure on {_short(x)}); not superseded: at {_short(fix)}: release carries content" in out


def test_a_red_pick_whose_fix_is_in_another_file_and_not_picked_refuses(repo, capsys):
    x = repo.develop("a.txt", "a\n", "guard")
    fix = repo.develop("test_b.txt", "b\n", "fix the test the guard broke")  # shares no path with x: still the fix
    gh = _Gh()
    gh.run(x, conclusion="failure")
    gh.green(fix)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1, out
    assert f"REFUSED {_short(pick)}: red (CI run concluded failure on {_short(x)}); not superseded: {_short(fix)} landed between" in out


def test_a_red_pick_whose_other_file_fix_is_picked_passes(repo, capsys):
    x = repo.develop("a.txt", "a\n", "guard")
    fix = repo.develop("test_b.txt", "b\n", "fix the test the guard broke")
    gh = _Gh()
    gh.run(x, conclusion="failure")
    gh.green(fix)
    repo.release_from_main()
    repo.pick(x)
    repo.pick(fix)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"superseded by {_short(fix)}" in out


def test_a_commit_batched_before_the_red_run_in_other_files_need_not_be_carried(repo, capsys):
    x = repo.develop("a.txt", "a\n", "guard")
    batched = repo.develop("c.txt", "c\n", "pushed with the guard, other files")
    fix = repo.develop("a.txt", "a\nb\n", "fix the guard")
    gh = _Gh()
    gh.run(batched, conclusion="failure")
    gh.green(fix)
    repo.release_from_main()
    repo.pick(x)
    repo.pick(fix)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"red at {_short(batched)}, superseded by {_short(fix)}" in out


def test_a_red_pick_superseded_by_a_green_run_whose_pytest_gate_is_red_refuses(repo, capsys):
    x = repo.develop("a.txt", "a\n", "guard")
    fix = repo.develop("a.txt", "a\nb\n", "fix")
    gh = _Gh()
    gh.run(x, conclusion="failure")
    gh.run(fix)
    gh.checks[fix] = [{"name": PYTEST_GATE, "status": "completed", "conclusion": "failure"}]
    repo.release_from_main()
    pick = repo.pick(x)
    repo.pick(fix)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1, out
    assert f"REFUSED {_short(pick)}: red (CI run concluded failure on {_short(x)}); not superseded: at {_short(fix)}: pytest-gate red" in out


def test_a_red_service_pick_superseded_by_a_green_run_with_java_red_refuses(repo, capsys):
    x = repo.develop("service/a.java", "a\n", "guard")
    fix = repo.develop("service/a.java", "a\nb\n", "fix")
    gh = _Gh()
    gh.run(x, conclusion="failure")
    gh.green(fix, java="failure")
    repo.release_from_main()
    pick = repo.pick(x)
    repo.pick(fix)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1, out
    assert f"REFUSED {_short(pick)}: red (CI run concluded failure on {_short(x)}); not superseded: at {_short(fix)}: Java red" in out


def test_a_red_with_no_later_green_run_still_refuses(repo, capsys):
    x = repo.develop("a.txt", "a\n", "guard")
    y = repo.develop("a.txt", "a\nb\n", "next")
    gh = _Gh()
    gh.run(x, conclusion="failure")
    gh.run(y, conclusion="failure")
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1, out
    assert f"REFUSED {_short(pick)}: red (CI run concluded failure on {_short(x)}); not superseded: no later green run" in out


# ---- --not-a-fix: the release owner names a commit between the red run and the green run as unrelated -------------------------

def _guard_with_unrelated_between(repo):
    x = repo.develop("a.txt", "a\n", "guard")
    unrelated = repo.develop("other.txt", "o\n", "an unrelated push between the red run and the green run")
    fix = repo.develop("a.txt", "a\nb\n", "fix the guard")
    gh = _Gh()
    gh.run(x, conclusion="failure")
    gh.green(fix)
    repo.release_from_main()
    pick = repo.pick(x)
    repo.pick(fix)
    return x, unrelated, fix, pick, gh


def test_a_named_unrelated_between_commit_lets_the_supersede_pass_and_is_recorded(repo, capsys):
    x, unrelated, fix, pick, gh = _guard_with_unrelated_between(repo)
    code, out, _ = _run(repo, gh, capsys, extra=("--not-a-fix", unrelated, "touches other.txt only; the red was a.txt"))
    assert code == 0, out
    assert f"superseded by {_short(fix)}; the release carries every push between except not-a-fix {_short(unrelated)}" in out
    assert f"; 1 not-a-fix judged by the release owner: {_short(unrelated)}\n" in out
    assert f"NOT-A-FIX {_short(unrelated)}: touches other.txt only; the red was a.txt (the release owner's recorded judgment)" in out


def test_without_the_flag_the_unrelated_between_commit_refuses(repo, capsys):
    x, unrelated, fix, pick, gh = _guard_with_unrelated_between(repo)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1, out
    assert f"not superseded: {_short(unrelated)} landed between" in out


def test_naming_the_pick_itself_as_not_a_fix_refuses(repo, capsys):
    x, unrelated, fix, pick, gh = _guard_with_unrelated_between(repo)
    code, out, _ = _run(repo, gh, capsys, extra=("--not-a-fix", x, "trying to excuse the guard"))
    assert code == 1, out
    assert f"REFUSED --not-a-fix {_short(x)}: the release carries it as a pick; a pick is never excused" in out


def test_naming_the_green_commit_as_not_a_fix_refuses(repo, capsys):
    x = repo.develop("a.txt", "a\n", "guard")
    fix = repo.develop("other.txt", "o\n", "the green push, not picked")
    gh = _Gh()
    gh.run(x, conclusion="failure")
    gh.green(fix)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys, extra=("--not-a-fix", fix, "the green commit is never excused"))
    assert code == 1, out
    assert f"REFUSED {_short(pick)}: red" in out and f"{_short(fix)} landed between" in out
    assert f"REFUSED --not-a-fix {_short(fix)}: no supersede met it strictly between a red run and its green run" in out


def test_a_not_a_fix_without_a_reason_refuses(repo, capsys):
    x, unrelated, fix, pick, gh = _guard_with_unrelated_between(repo)
    code, out, _ = _run(repo, gh, capsys, extra=("--not-a-fix", unrelated, "  "))
    assert code == 1, out
    assert f"REFUSED --not-a-fix {_short(unrelated)}: a reason is required" in out
