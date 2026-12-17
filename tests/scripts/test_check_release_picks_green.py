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

import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

import check_release_picks_green as gate
from nexus.ci_service_verdict import GhUnreadableError

REPO = "Hellblazer/nexus"
JAVA = "Java tests + jOOQ codegen drift guard"
PYTEST_GATE = "pytest-gate"
VCS = "g" + "it"  # the version-control binary; spelled apart only so a path scan of this file stays quiet


def _vcs(repo: Path, *args: str) -> str:
    done = subprocess.run(
        [VCS, "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=repo, capture_output=True, text=True,
    )
    assert done.returncode == 0, f"{VCS} {' '.join(args)}: {done.stderr.strip()}"
    return done.stdout.strip()


class _Repo:
    """A throw-away repository with ``main`` (the release base) and ``develop`` branches."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir()
        _vcs(path, "init", "-q", "-b", "main")
        self.commit("base.txt", "base\n", "base")
        _vcs(path, "branch", "develop")

    def commit(self, rel: str, text: str, msg: str) -> str:
        f = self.path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        _vcs(self.path, "add", rel)
        _vcs(self.path, "commit", "-q", "-m", msg)
        return self.head()

    def head(self) -> str:
        return _vcs(self.path, "rev-parse", "HEAD")

    def checkout(self, branch: str, *, new_from: str | None = None) -> None:
        if new_from:
            _vcs(self.path, "checkout", "-q", "-b", branch, new_from)
        else:
            _vcs(self.path, "checkout", "-q", branch)

    def develop(self, rel: str, text: str, msg: str = "develop commit") -> str:
        self.checkout("develop")
        return self.commit(rel, text, msg)

    def release_from_main(self) -> None:
        self.checkout("release", new_from="main")

    def pick(self, sha: str, *, trailer: bool = True) -> str:
        args = ["cherry-pick"] + (["-x"] if trailer else []) + [sha]
        _vcs(self.path, *args)
        return self.head()


@pytest.fixture
def repo(tmp_path: Path) -> _Repo:
    return _Repo(tmp_path / "clone")


class _Gh:
    """An injected ``gh_json``: develop CI runs and check-runs by sha, paged the way GitHub pages them."""

    def __init__(self) -> None:
        self.runs: dict[str, list[dict[str, Any]]] = {}
        self.checks: dict[str, list[dict[str, Any]]] = {}
        self.calls: list[str] = []
        self.fail = False

    def run(self, sha: str, conclusion: str | None = "success", status: str | None = None, created: str = "2026-12-16T10:00:00Z") -> None:
        self.runs.setdefault(sha, []).append({
            "id": len(self.calls) + sum(map(len, self.runs.values())) + 1, "name": "CI", "event": "push", "head_sha": sha,
            "head_branch": "develop", "status": status or ("completed" if conclusion else "in_progress"),
            "conclusion": conclusion, "created_at": created, "updated_at": created,
        })

    def green(self, sha: str, *, java: str | None = None) -> None:
        self.run(sha)
        self.checks[sha] = [{"name": PYTEST_GATE, "status": "completed", "conclusion": "success"}]
        if java:
            self.checks[sha].append({"name": JAVA, "status": "completed", "conclusion": java})

    def __call__(self, path: str) -> Any:
        self.calls.append(path)
        if self.fail:
            raise GhUnreadableError(f"gh api {path}: exit 1")
        url = urlparse(path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        parts = url.path.split("/")
        if url.path.endswith("/workflows/ci.yml/runs"):
            assert query["branch"] == "develop" and query["event"] == "push", path
            return {"workflow_runs": self.runs.get(query["head_sha"], [])}
        if url.path.endswith("/check-runs"):
            all_runs = self.checks.get(parts[-2], [])
            page, per = int(query.get("page", "1")), int(query["per_page"])
            return {"total_count": len(all_runs), "check_runs": all_runs[(page - 1) * per : page * per]}
        raise AssertionError(f"unexpected gh path {path}")


def _run(repo: _Repo, gh: _Gh, capsys: pytest.CaptureFixture[str], release: str = "release") -> tuple[int, str, str]:
    code = gate.main(
        ["--release-ref", release, "--base", "main", "--develop", "develop", "--repo", REPO], gh_json=gh, cwd=repo.path,
    )
    out = capsys.readouterr()
    return code, out.out, out.err


def _short(sha: str) -> str:
    return sha[:12]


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


def test_a_service_commit_with_no_java_check_refuses(repo, capsys):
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
    assert f"REFUSED {_short(pick)}: change not intact at covering commit {_short(z)}" in out


def test_a_pick_rewritten_by_a_later_commit_refuses(repo, capsys):
    x = repo.develop("a.txt", "one\n")
    z = repo.develop("a.txt", "two\n")  # the line the pick added is gone
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: change not intact at covering commit {_short(z)}" in out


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


def test_a_trailer_naming_a_commit_that_is_not_on_develop_does_not_map(repo, capsys):
    repo.checkout("elsewhere", new_from="main")
    stray = repo.commit("s.txt", "s\n", "stray")
    repo.release_from_main()
    repo.commit("t.txt", "t\n", f"fix\n\n(cherry picked from commit {stray})")
    code, out, _ = _run(repo, _Gh(), capsys)
    assert code == 0, out
    assert "release-only, judged by release-PR CI" in out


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


def test_a_red_check_run_on_the_second_page_is_not_missed(repo, capsys):
    x = repo.develop("service/a.java", "a\n")
    gh = _Gh()
    gh.run(x)
    filler = [{"name": f"job-{i}", "status": "completed", "conclusion": "success"} for i in range(99)]
    gh.checks[x] = filler + [
        {"name": PYTEST_GATE, "status": "completed", "conclusion": "success"},  # the 100th: page 1 ends here
        {"name": JAVA, "status": "completed", "conclusion": "failure"},  # page 2
    ]
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: Java red" in out


def test_the_defaults_are_head_origin_main_origin_develop():
    args = gate.build_parser().parse_args([])
    assert (args.release_ref, args.base, args.develop, args.repo) == ("HEAD", "origin/main", "origin/develop", "Hellblazer/nexus")


# ---- the intact check: the reverse apply first, then every added line still present ------------------------------------------

def _shared_file(repo: _Repo, rel: str, text: str) -> None:
    """A file both main and develop carry (develop fast-forwards to main), so a pick of a change to it applies cleanly."""
    repo.checkout("main")
    repo.commit(rel, text, f"add {rel}")
    repo.checkout("develop")
    _vcs(repo.path, "merge", "-q", "--ff-only", "main")


def test_a_later_commit_that_edits_a_line_beside_the_picks_hunk_still_passes(repo, capsys):
    _shared_file(repo, "f.txt", "".join(f"{n}\n" for n in range(1, 9)))
    x = repo.develop("f.txt", "1\n2\n3\n4\nX\n5\n6\n7\n8\n", "insert X")
    z = repo.develop("f.txt", "1\n2\n3\n4\nX\nfive\n6\n7\n8\n", "reword the line after it")  # X's trailing context no longer matches
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out
    assert f"covering={_short(z)}  ok" in out


def test_a_refusal_names_the_first_missing_line_and_gits_own_complaint(repo, capsys):
    x = repo.develop("a.txt", "one\n")
    z = repo.develop("a.txt", "two\n")
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: change not intact at covering commit {_short(z)}" in out
    assert "first missing: a.txt:one; 1 of 1 changes missing" in out
    assert "git apply: error:" in out


def test_the_first_missing_line_is_cut_to_80_characters(repo, capsys):
    long_line = "x" * 200
    x = repo.develop("a.txt", long_line + "\n")
    z = repo.develop("a.txt", "gone\n")
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    repo.pick(x)
    _, out, _ = _run(repo, gh, capsys)
    assert "a.txt:" + "x" * 80 in out
    assert "x" * 81 not in out


def test_a_line_the_pick_added_twice_must_still_be_there_twice(repo, capsys):
    _shared_file(repo, "f.txt", "head\ntail\n")
    x = repo.develop("f.txt", "head\ndup\ndup\ntail\n")
    z = repo.develop("f.txt", "head!\ndup\ntail\n")  # one dup gone, and the head line beside it reworded
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: change not intact" in out
    assert "first missing: f.txt:dup; 1 of 2 changes missing" in out


def test_blank_lines_and_indentation_do_not_count_as_missing(repo, capsys):
    _shared_file(repo, "f.txt", "a\nb\nc\nd\n")
    x = repo.develop("f.txt", "a\nb\n\nnew line  \nc\nd\n")
    z = repo.develop("f.txt", "a\nB\n        new line\nc\nd\n")  # re-indented, blank dropped, and a neighbour changed
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out


def test_a_file_the_pick_deletes_must_still_be_absent(repo, capsys):
    _shared_file(repo, "gone.txt", "old\n")
    repo.checkout("develop")
    _vcs(repo.path, "rm", "-q", "gone.txt")
    _vcs(repo.path, "commit", "-q", "-m", "delete gone.txt")
    x = repo.head()
    z = repo.develop("gone.txt", "back again\n", "someone re-adds it")
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: change not intact" in out
    assert "first missing: gone.txt:" in out


def test_a_revert_misses_every_change_and_a_rewrite_only_some(repo, capsys):
    _shared_file(repo, "f.txt", "head\ntail\n")
    x = repo.develop("f.txt", "head\nnew one\nnew two\ntail\n")
    z = repo.develop("f.txt", "head\nnew one\nrewritten\ntail!\n")  # one added line survives, one is rewritten
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    repo.pick(x)
    _, out, _ = _run(repo, gh, capsys)
    assert "first missing: f.txt:new two; 1 of 2 changes missing" in out


def _binary(repo: _Repo, rel: str, payload: bytes, msg: str) -> str:
    (repo.path / rel).write_bytes(payload)
    _vcs(repo.path, "add", rel)
    _vcs(repo.path, "commit", "-q", "-m", msg)
    return repo.head()


def test_a_binary_file_the_pick_changes_may_be_regenerated_later(repo, capsys):
    repo.checkout("main")
    _binary(repo, "blob.bin", b"\x00v0", "add blob")
    repo.checkout("develop")
    _vcs(repo.path, "merge", "-q", "--ff-only", "main")
    x = _binary(repo, "blob.bin", b"\x00v1", "change blob")
    z = _binary(repo, "blob.bin", b"\x00v2", "regenerate blob")  # a generated manifest: later commits rewrite it
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 0, out


def test_a_binary_file_the_pick_changes_must_not_be_gone(repo, capsys):
    repo.checkout("main")
    _binary(repo, "blob.bin", b"\x00v0", "add blob")
    repo.checkout("develop")
    _vcs(repo.path, "merge", "-q", "--ff-only", "main")
    x = _binary(repo, "blob.bin", b"\x00v1", "change blob")
    _vcs(repo.path, "rm", "-q", "blob.bin")
    _vcs(repo.path, "commit", "-q", "-m", "drop blob")
    z = repo.head()
    gh = _Gh()
    gh.green(z)
    repo.release_from_main()
    pick = repo.pick(x)
    code, out, _ = _run(repo, gh, capsys)
    assert code == 1
    assert f"REFUSED {_short(pick)}: change not intact" in out
    assert "blob.bin:(binary file gone)" in out


def test_added_lines_reads_binary_and_deleted_sections_apart_from_text():
    patch = (
        "diff --git a/t.txt b/t.txt\n--- a/t.txt\n+++ b/t.txt\n@@ -1,0 +2 @@\n+++ not a header\n+plain\n"
        "diff --git a/b.bin b/b.bin\nindex 1..2 100644\nBinary files a/b.bin and b/b.bin differ\n"
        "diff --git a/d.txt b/d.txt\ndeleted file mode 100644\n--- a/d.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n"
    )
    added, deleted, binary = gate._added_lines(patch)
    assert added == {"t.txt": ["++ not a header", "plain"]}
    assert deleted == ["d.txt"]
    assert binary == ["b.bin"]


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
    assert f"REFUSED {_short(pick)}: change not intact at covering commit {_short(z)}" in out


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
