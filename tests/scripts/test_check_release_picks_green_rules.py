# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl; scripts/check_release_picks_green.py,.claude/skills/release/SKILL.md
# class: A
"""The two rules the first reviewers refused the picks gate for (nexus-zzbtl), and the reads they found unreached.

Java is read as the engine skill reads it (``ci_service_verdict.java_green_for_tree``): Service CI is its own workflow, path-filtered
to ``service/**``, so most develop commits have no run, and an earlier run on an identical ``service/`` tree counts. A pick is judged
by the RELEASE tree against its covering commit D, limited to what the pick's develop twin changed: a line the release carries and D
lacks is content CI never tested; a series of picks where a later one rewrites an earlier one's lines passes, because the release
does not carry the old line either. The real git repository and the injected ``gh_json`` are in ``_release_picks_harness``.
"""
from __future__ import annotations

import pytest
from _release_picks_harness import Gh as _Gh
from _release_picks_harness import Repo as _Repo
from _release_picks_harness import run as _run
from _release_picks_harness import short as _short
from _release_picks_harness import vcs as _vcs

import check_release_picks_green as gate


@pytest.fixture
def repo(tmp_path):
    return _Repo(tmp_path / "clone")


def _untested(z: str) -> str:
    return f"release carries content CI at {_short(z)} did not test"


# ---- Java by service/ tree ---------------------------------------------------------------------------------------------------

def test_a_cut_point_with_service_behind_it_and_no_java_run_of_its_own_passes_on_a_green_run_of_the_same_service_tree(repo, capsys):
    s = repo.develop("service/a.java", "a\n")
    fork = repo.develop("b.txt", "b\n")  # no service/ change: Service CI never ran on it
    gh = _Gh()
    gh.service(s)  # Service CI ran on the earlier commit with the identical service/ tree
    gh.green(fork)
    repo.checkout("release", new_from="develop")
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"2 commits covered by the cut point {_short(fork)} (green)" in out


def test_a_red_service_run_on_the_same_service_tree_refuses_the_cut_point(repo, capsys):
    s = repo.develop("service/a.java", "a\n")
    fork = repo.develop("b.txt", "b\n")
    gh = _Gh()
    gh.service(s, java="failure")
    gh.green(fork)
    repo.checkout("release", new_from="develop")
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(fork)}: the cut point {_short(fork)}: Java red" in out


def test_a_service_run_on_an_older_service_tree_does_not_cover_the_cut_point(repo, capsys):
    s = repo.develop("service/a.java", "a\n")
    repo.develop("service/a.java", "a2\n")  # a newer service/ tree with no Service CI run
    fork = repo.develop("b.txt", "b\n")
    gh = _Gh()
    gh.service(s)
    gh.green(fork)
    repo.checkout("release", new_from="develop")
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(fork)}: the cut point {_short(fork)}: Java job missing" in out


def test_a_same_tree_service_run_still_going_says_to_wait(repo, capsys):
    s = repo.develop("service/a.java", "a\n")
    fork = repo.develop("b.txt", "b\n")
    gh = _Gh()
    gh.service(s, java=None, status="in_progress")
    gh.green(fork)
    repo.checkout("release", new_from="develop")
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"the cut point {_short(fork)}: Java still running" in out


def test_a_pick_whose_covering_commit_has_no_service_run_of_its_own_passes_on_the_same_tree(repo, capsys):
    x = repo.develop("service/a.java", "a\n")  # Service CI ran here; the CI run did not (a batched push)
    d = repo.develop("b.txt", "b\n")
    gh = _Gh()
    gh.service(x)
    gh.green(d)
    repo.release_from_main()
    repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"covering={_short(d)}" in out


# ---- a pick is judged by the release tree against its covering commit -------------------------------------------------------

def test_a_pick_the_release_carries_unchanged_passes_even_when_a_later_commit_edits_beside_it(repo, capsys):
    repo.shared_file("f.txt", "".join(f"{n}\n" for n in range(1, 9)))
    x = repo.develop("f.txt", "1\n2\n3\n4\nX\n5\n6\n7\n8\n", "insert X")
    z = repo.develop("f.txt", "1\n2\n3\n4\nX\nfive\n6\n7\n8\n", "reword the line after it")
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"covering={_short(z)}  ok" in out


def test_a_two_commit_series_where_the_second_rewrites_the_first_passes_when_both_are_picked(repo, capsys):
    repo.shared_file("f.txt", "head\ntail\n")
    one = repo.develop("f.txt", "head\nA\ntail\n", "add A")
    two = repo.develop("f.txt", "head\nB\ntail\n", "rewrite A to B")
    gh = _Gh()
    gh.green(two)  # a batched push: one run, on the second commit
    repo.release_from_main()
    repo.pick(one)
    repo.pick(two)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert "2 commits examined (0 at the cut point, 2 picks from develop, 0 release-only)" in out


def test_the_first_of_that_series_picked_alone_refuses(repo, capsys):
    repo.shared_file("f.txt", "head\ntail\n")
    one = repo.develop("f.txt", "head\nA\ntail\n", "add A")
    two = repo.develop("f.txt", "head\nB\ntail\n", "rewrite A to B")
    gh = _Gh()
    gh.green(two)
    repo.release_from_main()
    pick = repo.pick(one)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: {_untested(two)}: f.txt:A" in out


def test_a_refusal_names_the_first_line_the_release_carries_and_ci_did_not_test(repo, capsys):
    x = repo.develop("a.txt", "one\n")
    z = repo.develop("a.txt", "two\n")
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: {_untested(z)}: a.txt:one (1 of " in out


def test_the_line_in_the_refusal_is_cut_to_80_characters(repo, capsys):
    x = repo.develop("a.txt", "x" * 200 + "\n")
    z = repo.develop("a.txt", "gone\n")
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    repo.pick(x)
    _, out, _ = _run(repo, gh, capsys)
    assert "a.txt:" + "x" * 80 + " (" in out
    assert "x" * 81 not in out


def test_a_pick_whose_file_a_later_commit_removed_refuses(repo, capsys):
    x = repo.develop("a.txt", "a\n")
    repo.checkout("develop")
    repo.remove("a.txt", "revert by deletion")
    z = repo.develop("c.txt", "c\n")
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: {_untested(z)}: a.txt:(absent at D" in out


def test_a_deletion_only_pick_that_a_later_commit_puts_back_refuses(repo, capsys):
    repo.shared_file("f.txt", "head\nmid\ntail\n")
    x = repo.develop("f.txt", "head\ntail\n", "delete mid")
    z = repo.develop("f.txt", "head\nmid\ntail\n", "put mid back")
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: {_untested(z)}: f.txt:-mid" in out


def test_a_deletion_only_pick_that_stays_deleted_passes(repo, capsys):
    repo.shared_file("f.txt", "head\nmid\ntail\n")
    x = repo.develop("f.txt", "head\ntail\n", "delete mid")
    z = repo.develop("g.txt", "g\n")
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out


def test_a_duplicate_line_pick_that_a_later_commit_reverts_refuses(repo, capsys):
    repo.shared_file("f.txt", "head\nsame\ntail\n")
    x = repo.develop("f.txt", "head\nsame\nsame\ntail\n", "a second copy of a line the file already has")
    z = repo.develop("f.txt", "head\nsame\ntail\n", "back to one copy")
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: {_untested(z)}: f.txt:same" in out


def test_two_picks_that_add_the_same_line_each_covered_by_its_own_run_pass(repo, capsys):
    repo.shared_file("f.txt", "head\nmid\ntail\n")
    one = repo.develop("f.txt", "head\n}\nmid\ntail\n", "add a brace")
    two = repo.develop("f.txt", "head\n}\nmid\n}\ntail\n", "add another brace")
    gh = _Gh()
    gh.green(one)  # CI's tree at `one` holds one brace; the release, with both picks, holds two
    gh.green(two)
    repo.release_from_main()
    repo.pick(one)
    repo.pick(two)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out


def test_blank_lines_and_indentation_do_not_make_a_line_untested(repo, capsys):
    repo.shared_file("f.txt", "a\nb\nc\nd\n")
    x = repo.develop("f.txt", "a\nb\n\nnew line  \nc\nd\n")
    z = repo.develop("f.txt", "a\nB\n        new line\nc\nd\n")  # re-indented, blank dropped, a neighbour changed
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out


def test_a_file_the_pick_deletes_that_a_later_commit_re_adds_refuses(repo, capsys):
    repo.shared_file("gone.txt", "old\n")
    repo.checkout("develop")
    x = repo.remove("gone.txt", "delete gone.txt")
    z = repo.develop("gone.txt", "back again\n", "someone re-adds it")
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: {_untested(z)}: gone.txt:" in out


def _binary_cut(repo: _Repo) -> None:
    repo.checkout("main")
    repo.commit_bytes("blob.bin", b"\x00v0", "add blob")
    repo.checkout("develop")
    _vcs(repo.path, "merge", "-q", "--ff-only", "main")


def test_a_binary_pick_that_a_later_commit_reverts_refuses(repo, capsys):
    _binary_cut(repo)
    x = repo.commit_bytes("blob.bin", b"\x00v1", "change blob")
    z = repo.commit_bytes("blob.bin", b"\x00v0", "revert the blob")
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: {_untested(z)}: blob.bin:(binary" in out


def test_a_binary_pick_that_a_later_picked_commit_regenerates_passes(repo, capsys):
    _binary_cut(repo)
    one = repo.commit_bytes("blob.bin", b"\x00v1", "change blob")
    two = repo.commit_bytes("blob.bin", b"\x00v2", "regenerate blob")  # a generated manifest
    gh = _Gh()
    gh.green(two)
    repo.release_from_main()
    repo.pick(one)
    repo.pick(two)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out


def test_a_binary_pick_the_release_carries_while_ci_has_a_later_version_refuses(repo, capsys):
    _binary_cut(repo)
    one = repo.commit_bytes("blob.bin", b"\x00v1", "change blob")
    two = repo.commit_bytes("blob.bin", b"\x00v2", "regenerate blob")
    gh = _Gh()
    gh.green(two)
    repo.release_from_main()
    pick = repo.pick(one)  # the release carries v1; CI tested v2
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"{_untested(two)}: blob.bin:(binary" in out and _short(pick) in out


def test_the_patch_reader_separates_added_removed_binary_and_deleted_paths():
    patch = (
        "diff --git a/t.txt b/t.txt\n--- a/t.txt\n+++ b/t.txt\n@@ -1 +1,2 @@\n-gone\n+++ not a header\n+plain\n"
        "diff --git a/b.bin b/b.bin\nindex 1..2 100644\nBinary files a/b.bin and b/b.bin differ\n"
        "diff --git a/d.txt b/d.txt\ndeleted file mode 100644\n--- a/d.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n"
        "diff --git a/n.txt b/n.txt\nnew file mode 100644\n--- /dev/null\n+++ b/n.txt\n@@ -0,0 +1 @@\n+fresh\n"
    )
    changes = gate._patch_changes(patch)
    assert changes["t.txt"].added == ["++ not a header", "plain"] and changes["t.txt"].removed == ["gone"]
    assert changes["b.bin"].binary and not changes["b.bin"].added
    assert changes["d.txt"].deleted and changes["n.txt"].added == ["fresh"]


# ---- an unmapped pick -------------------------------------------------------------------------------------------------------

def test_a_pick_with_no_trailer_and_no_patch_id_match_stays_release_only(repo, capsys):
    repo.release_from_main()
    own = repo.commit("fix.txt", "release fix\n", "written on the release branch")
    code, out, _ = _run(repo, _Gh(), capsys)
    assert code == 0, out
    assert f"{_short(own)}  {gate.RELEASE_ONLY}" in out


# ---- the check-run reads the first reviewer found unreached ----------------------------------------------------------------

def _green_pick(repo: _Repo, gh: _Gh) -> str:
    x = repo.develop("a.txt", "a\n")
    gh.run(x)
    repo.release_from_main()
    repo.pick(x)
    return x


def test_fewer_check_runs_than_total_count_exits_2(repo, capsys):
    gh = _Gh()
    x = _green_pick(repo, gh)
    gh.raw_checks[x] = {"total_count": 150, "check_runs": [{"name": "job", "status": "completed", "conclusion": "success"}] * 40}
    code, _, err = _run(repo, gh, capsys)
    assert code == 2
    assert "read 40 of 150" in err


def test_more_pages_than_the_cap_exits_2(repo, capsys, monkeypatch):
    monkeypatch.setattr(gate, "MAX_CHECK_RUN_PAGES", 2)
    gh = _Gh()
    x = _green_pick(repo, gh)
    gh.checks[x] = [{"name": f"job-{i}", "status": "completed", "conclusion": "success"} for i in range(250)]
    code, _, err = _run(repo, gh, capsys)
    assert code == 2
    assert "more than 2 pages" in err


@pytest.mark.parametrize("payload", [["not", "a", "mapping"], {"check_runs": "nope"}, {"total_count": 1}])
def test_a_check_runs_answer_of_an_unexpected_shape_exits_2(repo, capsys, payload):
    gh = _Gh()
    x = _green_pick(repo, gh)
    gh.raw_checks[x] = payload
    code, _, err = _run(repo, gh, capsys)
    assert code == 2
    assert "unexpected shape" in err


def test_a_ci_runs_answer_of_an_unexpected_shape_exits_2(repo, capsys):
    class Odd(_Gh):
        def __call__(self, path):
            return {"workflow_runs": "nope"} if "/workflows/ci.yml/runs" in path else super().__call__(path)

    x = repo.develop("b.txt", "b\n")
    repo.release_from_main()
    repo.pick(x)
    code, _, err = _run(repo, Odd(), capsys)
    assert code == 2
    assert "unexpected shape" in err
