# SPDX-License-Identifier: AGPL-3.0-or-later
"""The docs-readers proof carried across a rebase (Sam, 2026-12-16, "yes" to the rebase carry; halcyon's session 86b97bec).

``scripts/push_check_gate.py`` takes a docs-readers proof for a tree other than the tip's when the proof's own commit (``head``,
stamped by ``scripts/watched_pytest.py``) and the tip differ only by upstream commits: the same own patches, in the same order, on
a base that moved forward. Every case here runs the real gate over real throwaway repositories; the commands the gate runs for
other legs are skipped by name, and the selection of docs-reader files is replaced by a fixed pair.
"""
from __future__ import annotations

import importlib.util
import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("push_check_gate_carry_under_test", REPO_ROOT / "scripts" / "push_check_gate.py")
assert _spec and _spec.loader
gate = importlib.util.module_from_spec(_spec)
sys.modules["push_check_gate_carry_under_test"] = gate
_spec.loader.exec_module(gate)

FILES = ["tests/test_a.py", "tests/test_b.py"]
SKIPS = {n: "not this test" for n in ("file-size", "changelog", "changelog-coverage", "context-budget", "cloud-leg")}
_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e.com",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


class Repo:
    """A throwaway repository: ``develop`` is the upstream, the proof's head lives on ``work``, the tip on whatever the test makes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir()
        self.git("init", "-q", "-b", "develop")
        self.commit({"scripts/file_size_ratchet.py": "# arms the gate\n", "scripts/select_docs_reader_tests.py": "# stub\n",
                     "docs/a.md": "a\n", "docs/b.md": "b\n", "tests/test_a.py": "def test_a(): pass\n",
                     "tests/test_b.py": "def test_b(): pass\n", "tests/db/conftest.py": "# fixtures\n"}, "base")

    def git(self, *args: str, check: bool = True) -> str:
        proc = subprocess.run(["git", "-C", str(self.path), *args], capture_output=True, text=True, env=_ENV, check=False)
        assert not check or proc.returncode == 0, proc.stderr
        return proc.stdout.strip()

    def commit(self, files: dict[str, str], message: str) -> str:
        for rel, text in files.items():
            (self.path / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.path / rel).write_text(text)
        self.git("add", *files)
        self.git("commit", "-q", "-m", message)
        return self.rev("HEAD")

    def rev(self, name: str) -> str:
        return self.git("rev-parse", name)

    def tree(self, name: str) -> str:
        return self.git("rev-parse", f"{name}^{{tree}}")

    def checkout(self, name: str, *, new_from: str | None = None) -> None:
        self.git("checkout", "-q", *(["-b", name, new_from] if new_from else [name]))


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    # The selector reads the tip's own tree, as the real one does: a test file the tip has is a file the proof must name.
    monkeypatch.setattr(gate, "docs_reader_files", lambda tree, python: sorted(f"tests/{p.name}" for p in (tree / "tests").glob("test_*.py")))
    return Repo(tmp_path / "repo")


def _proof(head: str, tree: str, **over: object) -> dict:
    command = ["uv", "run", "pytest", "-o", "addopts=", "-m", gate.DOCS_READERS_MARKERS, *FILES, "-v", "-o", "faulthandler_timeout=180"]
    return {"state": "passed", "exit_code": 0, "command": command, "tree": tree, "tree_dirty": False, "head": head,
            "summary": "1600 passed in 100.0s", "started_at": 1795000000.0, "elapsed_s": 900.0, "host": "chas", **over}


def _run(repo: Repo, base: str, tip: str, proof: dict | list[dict] | None, tmp_path: Path,
         skips: dict[str, str] | None = None) -> tuple[int, str, str]:
    import json  # noqa: PLC0415

    given = [] if proof is None else proof if isinstance(proof, list) else [proof]
    proofs = []
    for i, body in enumerate(given):
        path = tmp_path / ("docs.json" if len(given) == 1 else f"docs{i}.json")
        path.write_text(json.dumps(body))
        proofs.append(path)
    out, err = io.StringIO(), io.StringIO()
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    code = gate.run_gate(repo.path, base, tip, proofs, {**SKIPS, **(skips or {})}, work, sys.executable, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


class Rebased:
    """Own commit (default ``docs/own.md``) proved on ``work`` over the old base; the upstream then moved on by one commit and the own
    commit was cherry-picked onto it (``tip``). ``old_base`` is where the proof's head forked, ``base`` the upstream now."""

    def __init__(self, repo: Repo, own: str = "docs/own.md") -> None:
        self.repo = repo
        self.old_base = repo.rev("develop")
        repo.checkout("work", new_from="develop")
        self.head = repo.commit({own: "own\n"}, "own docs")
        repo.checkout("develop")
        self.base = repo.commit({"docs/upstream.md": "upstream\n"}, "upstream moves")
        repo.checkout("rebased", new_from="develop")
        repo.git("cherry-pick", self.head)
        self.tip = repo.rev("HEAD")

    @property
    def proof(self) -> dict:
        return _proof(self.head, self.repo.tree(self.head))


def test_a_rebase_onto_upstream_commits_carries_the_proof_and_says_so(repo: Repo, tmp_path: Path) -> None:
    r = Rebased(repo)
    assert repo.tree(r.head) != repo.tree(r.tip), "the premise: the rebased tree is not the proved tree"
    code, out, err = _run(repo, r.base, r.tip, r.proof, tmp_path)
    assert code == 0, out + err
    carried = [ln for ln in out.splitlines() if ln.startswith("PUSH_PROOF_CARRIED docs-readers")]
    assert len(carried) == 1, out
    assert f"from tree {repo.tree(r.head)[:12]} to tree {repo.tree(r.tip)[:12]}, 1 upstream commit" in carried[0]
    assert "not shown over upstream" in carried[0]
    assert "PUSH_PROOF_ACCEPTED docs-readers" in out, "the push record still gets its proof line"
    assert "docs-readers(proof)" in err


def test_a_rebase_over_several_upstream_commits_counts_them(repo: Repo, tmp_path: Path) -> None:
    r = Rebased(repo)
    repo.checkout("develop")
    base = repo.commit({"docs/upstream2.md": "more\n"}, "upstream moves again")
    repo.checkout("rebased2", new_from="develop")
    repo.git("cherry-pick", r.head)
    code, out, err = _run(repo, base, repo.rev("HEAD"), r.proof, tmp_path)
    assert code == 0 and ", 2 upstream commits" in out, out + err


def test_an_own_patch_changed_after_the_proof_is_refused(repo: Repo, tmp_path: Path) -> None:
    r = Rebased(repo)
    repo.commit({"docs/own.md": "own, edited after the proof\n"}, "own docs")
    repo.git("reset", "-q", "--soft", "HEAD~2")
    repo.git("commit", "-q", "-m", "own docs (edited)")
    code, out, err = _run(repo, r.base, repo.rev("HEAD"), r.proof, tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out
    assert "PUSH_REFUSED_DOCS_READERS" in out and "own commits are not the proof's" in out, out


def test_a_whitespace_only_change_to_an_own_patch_is_still_a_change(repo: Repo, tmp_path: Path) -> None:
    """patch-id strips whitespace by default; a table's alignment is content to a docs reader."""
    r = Rebased(repo)
    repo.commit({"docs/own.md": "own \n"}, "own docs, trailing space")
    repo.git("reset", "-q", "--soft", "HEAD~2")
    repo.git("commit", "-q", "-m", "own docs (spaced)")
    code, out, _ = _run(repo, r.base, repo.rev("HEAD"), r.proof, tmp_path)
    assert code != 0 and "own commits are not the proof's" in out, out


def test_an_extra_own_commit_after_the_proof_is_refused(repo: Repo, tmp_path: Path) -> None:
    r = Rebased(repo)
    tip = repo.commit({"docs/extra.md": "added after the proof\n"}, "extra")
    code, out, _ = _run(repo, r.base, tip, r.proof, tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out
    assert "own commits are not the proof's" in out and "2 own patch" in out and "1 in the proof" in out, out


def test_a_missing_own_commit_is_refused(repo: Repo, tmp_path: Path) -> None:
    """The proof saw two own commits; the tip carries one of them."""
    r = Rebased(repo)
    repo.checkout("work")
    head2 = repo.commit({"docs/own2.md": "second\n"}, "own docs 2")
    repo.checkout("rebased")
    code, out, _ = _run(repo, r.base, r.tip, _proof(head2, repo.tree(head2)), tmp_path)
    assert code != 0 and "own commits are not the proof's" in out, out


def test_own_commits_in_a_different_order_are_refused(repo: Repo, tmp_path: Path) -> None:
    repo.checkout("work", new_from="develop")
    first = repo.commit({"docs/one.md": "1\n"}, "one")
    head = repo.commit({"docs/two.md": "2\n"}, "two")
    repo.checkout("develop")
    base = repo.commit({"docs/upstream.md": "up\n"}, "upstream")
    repo.checkout("swapped", new_from="develop")
    repo.git("cherry-pick", head)
    repo.git("cherry-pick", first)
    code, out, _ = _run(repo, base, repo.rev("HEAD"), _proof(head, repo.tree(head)), tmp_path)
    assert code != 0 and "own commits are not the proof's" in out, out


def test_a_proof_whose_base_is_not_behind_the_tips_is_refused(repo: Repo, tmp_path: Path) -> None:
    """The proof forked from a base NEWER than anything the tip builds on: the upstream between them is not what the proof saw."""
    repo.checkout("develop")
    newer = repo.commit({"docs/newer.md": "newer\n"}, "a newer base")
    repo.checkout("work", new_from="develop")
    head = repo.commit({"docs/own.md": "own\n"}, "own docs")
    repo.checkout("elder", new_from=f"{newer}~1")
    repo.git("cherry-pick", head)
    tip = repo.rev("HEAD")
    code, out, _ = _run(repo, newer, tip, _proof(head, repo.tree(head)), tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out
    assert "is not an ancestor of the tip's base" in out, out


def test_a_dirty_proof_is_not_carried(repo: Repo, tmp_path: Path) -> None:
    r = Rebased(repo)
    code, out, _ = _run(repo, r.base, r.tip, {**r.proof, "tree_dirty": True}, tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and "not clean" in out, out


@pytest.mark.parametrize(("over", "fragment"), [
    ({"state": "failed", "exit_code": 1}, "did not pass"),
    ({"summary": "3 failed, 1600 passed in 1s"}, "failures"),
    ({"summary": "2 passed in 1s"}, "the floor"),
    ({"command": ["uv", "run", "pytest", "-o", "addopts=", "-m", gate.DOCS_READERS_MARKERS, FILES[0], "-k", "docs"]}, "does not name"),
])
def test_a_carried_proof_still_has_to_be_a_whole_green_run(repo: Repo, tmp_path: Path, over: dict, fragment: str) -> None:
    r = Rebased(repo)
    code, out, _ = _run(repo, r.base, r.tip, {**r.proof, **over}, tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and fragment in out, out


def test_a_proof_whose_head_is_not_in_this_repository_is_refused_by_name(repo: Repo, tmp_path: Path) -> None:
    r = Rebased(repo)
    unknown = "ab" * 20
    code, out, _ = _run(repo, r.base, r.tip, _proof(unknown, repo.tree(r.head)), tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out
    assert f"its head commit {unknown[:12]} is not in this repository" in out, out


def test_a_proof_whose_tree_is_not_its_heads_tree_is_refused(repo: Repo, tmp_path: Path) -> None:
    r = Rebased(repo)
    code, out, _ = _run(repo, r.base, r.tip, _proof(r.head, repo.tree(r.base)), tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and "is not the tree of its head" in out, out


def test_a_proof_with_no_head_keeps_the_exact_tree_rule(repo: Repo, tmp_path: Path) -> None:
    r = Rebased(repo)
    legacy = {k: v for k, v in r.proof.items() if k != "head"}
    code, out, _ = _run(repo, r.base, r.tip, legacy, tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out
    assert f"it ran on tree {repo.tree(r.head)[:12]}, the tip's tree is {repo.tree(r.tip)[:12]}" in out, out
    exact = {**legacy, "tree": repo.tree(r.tip)}
    code, out, _ = _run(repo, r.base, r.tip, exact, tmp_path)
    assert code == 0 and "PUSH_PROOF_ACCEPTED docs-readers" in out and "PUSH_PROOF_CARRIED" not in out, out


def test_a_proof_of_the_tips_own_tree_is_accepted_as_before_and_is_not_called_carried(repo: Repo, tmp_path: Path) -> None:
    r = Rebased(repo)
    code, out, _ = _run(repo, r.base, r.tip, _proof(r.tip, repo.tree(r.tip)), tmp_path)
    assert code == 0 and "PUSH_PROOF_ACCEPTED docs-readers" in out and "PUSH_PROOF_CARRIED" not in out, out


def test_a_merge_among_the_own_commits_is_refused(repo: Repo, tmp_path: Path) -> None:
    repo.checkout("work", new_from="develop")
    repo.commit({"docs/one.md": "1\n"}, "one")
    repo.checkout("side", new_from="develop")
    repo.commit({"docs/side.md": "s\n"}, "side")
    repo.checkout("work")
    repo.git("merge", "-q", "--no-ff", "-m", "merge side", "side")
    head = repo.rev("HEAD")
    repo.checkout("develop")
    base = repo.commit({"docs/upstream.md": "up\n"}, "upstream")
    repo.checkout("replayed", new_from="develop")
    repo.git("merge", "-q", "--no-ff", "-m", "merge work", "work")
    code, out, _ = _run(repo, base, repo.rev("HEAD"), _proof(head, repo.tree(head)), tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and "holds a merge commit" in out, out


def test_no_proof_still_refuses_and_names_the_command(repo: Repo, tmp_path: Path) -> None:
    r = Rebased(repo)
    code, out, _ = _run(repo, r.base, r.tip, None, tmp_path)
    assert code != 0 and "needs a proof of a green run on this tree and has none" in out and "produce it:" in out




# ── a refusal for every way the carry can fail, and what is not carried at all ──

@pytest.mark.parametrize(("head", "fragment"), [
    ("abc123", "is not a full lowercase commit sha"),
    (("AB" * 20), "is not a full lowercase commit sha"),
    (12345, "is not a full lowercase commit sha"),
    (["a" * 40], "is not a full lowercase commit sha"),
    ("", "it ran on tree"),                    # an empty head is no head: today's exact-tree message
])
def test_a_malformed_head_is_refused(repo: Repo, tmp_path: Path, head: object, fragment: str) -> None:
    r = Rebased(repo)
    code, out, _ = _run(repo, r.base, r.tip, {**r.proof, "head": head}, tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and fragment in out, out


def test_a_head_with_no_history_in_common_with_the_base_is_refused(repo: Repo, tmp_path: Path) -> None:
    r = Rebased(repo)
    repo.git("checkout", "-q", "--orphan", "unrelated")
    repo.git("rm", "-rfq", ".")
    orphan = repo.commit({"docs/own.md": "own\n", "tests/test_a.py": "def test_a(): pass\n"}, "an unrelated root")
    repo.checkout("rebased")
    code, out, _ = _run(repo, r.base, r.tip, _proof(orphan, repo.tree(orphan)), tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and "shares no history with the base" in out, out


def test_a_head_with_no_commit_of_its_own_is_refused(repo: Repo, tmp_path: Path) -> None:
    """A proof of the old base itself: nothing of the tip's own work was ever run."""
    r = Rebased(repo)
    code, out, _ = _run(repo, r.base, r.tip, _proof(r.old_base, repo.tree(r.old_base)), tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and "has no commit of its own" in out, out


def test_a_git_that_cannot_compute_patch_ids_refuses_and_says_so(repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil  # noqa: PLC0415

    r = Rebased(repo)
    real = shutil.which("git")
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "git").write_text(f'#!/bin/sh\nfor a in "$@"; do [ "$a" = "--verbatim" ] && exit 129; done\nexec {real} "$@"\n')
    (shim / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ['PATH']}")
    code, out, _ = _run(repo, r.base, r.tip, r.proof, tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and "could not compute the patch ids" in out and "2.38" in out, out


def test_a_write_seam_proof_of_another_tree_is_never_carried_whatever_its_head(repo: Repo, tmp_path: Path) -> None:
    """Only the docs-readers leg carries. The tip touches a write-seam path; the proof is a clean seam run of its own commit's tree."""
    r = Rebased(repo, own="tests/db/conftest.py")
    command = ["uv", "run", "pytest", "-o", "addopts=", "-m", "integration", *gate.WRITE_SEAM_TESTS, "-v"]
    proof = _proof(r.head, repo.tree(r.head), command=command, summary="8 passed in 90.0s")
    code, out, _ = _run(repo, r.base, r.tip, proof, tmp_path, skips={"docs-readers": "not this test"})
    assert code != 0 and "PUSH_REFUSED_WRITE_SEAM" in out and "PUSH_PROOF_CARRIED" not in out
    assert f"it ran on tree {repo.tree(r.head)[:12]}, the tip's tree is {repo.tree(r.tip)[:12]}" in out and "not carried" not in out, out


def test_a_docs_reader_test_file_added_upstream_refuses_the_proof(repo: Repo, tmp_path: Path) -> None:
    """The proof must name every file the tip's selector picks; the new reader was never run."""
    r = Rebased(repo)
    repo.checkout("develop")
    base = repo.commit({"tests/test_new_reader.py": "def test_new(): pass\n"}, "upstream adds a docs reader")
    repo.checkout("rebased2", new_from="develop")
    repo.git("cherry-pick", r.head)
    code, out, _ = _run(repo, base, repo.rev("HEAD"), r.proof, tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and "does not name 1 of the 3 files of the leg (first: tests/test_new_reader.py)" in out, out


LONG = "".join(f"line {i}\n" for i in range(1, 101))


def _own_edit_of_an_existing_file(repo: Repo) -> tuple[str, str]:
    """``docs/long.md`` (100 lines) on develop; the own commit rewrites line 50 on ``work``. Returns (old base, head)."""
    repo.commit({"docs/long.md": LONG}, "a long doc")
    old_base = repo.rev("develop")
    repo.checkout("work", new_from="develop")
    head = repo.commit({"docs/long.md": LONG.replace("line 50\n", "line 50, mine\n")}, "own edit")
    repo.checkout("develop")
    return old_base, head


def test_an_own_patch_to_an_existing_file_carries_across_an_upstream_line_shift_far_from_it(repo: Repo, tmp_path: Path) -> None:
    _old, head = _own_edit_of_an_existing_file(repo)
    base = repo.commit({"docs/long.md": "a new first line\n" + LONG}, "upstream inserts at the top, 49 lines above the edit")
    repo.checkout("rebased", new_from="develop")
    repo.git("cherry-pick", head)
    code, out, err = _run(repo, base, repo.rev("HEAD"), _proof(head, repo.tree(head)), tmp_path)
    assert code == 0 and "PUSH_PROOF_CARRIED docs-readers" in out, out + err


def test_an_upstream_edit_within_the_context_lines_of_an_own_patch_refuses_the_carry(repo: Repo, tmp_path: Path) -> None:
    """The patch id hashes the three context lines around a hunk, so a clean cherry-pick over an edited context line is another patch."""
    _old, head = _own_edit_of_an_existing_file(repo)
    base = repo.commit({"docs/long.md": LONG.replace("line 47\n", "line 47, upstream\n")}, "upstream edits a context line")
    repo.checkout("rebased", new_from="develop")
    repo.git("cherry-pick", head)
    code, out, _ = _run(repo, base, repo.rev("HEAD"), _proof(head, repo.tree(head)), tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and "or the lines around it changed" in out, out


def test_a_binary_own_file_changed_after_the_proof_is_refused(repo: Repo, tmp_path: Path) -> None:
    """On git 2.53 a changed binary file already changes the patch id (the diff's index line); the carry reads ``--binary`` diffs as
    a guard for a git that hashes no index line. This pins the refusal, whichever of the two makes it."""
    repo.checkout("work", new_from="develop")
    (repo.path / "docs").mkdir(exist_ok=True)
    (repo.path / "docs" / "figure.bin").write_bytes(b"\x00\x01proved")
    repo.git("add", "docs/figure.bin")
    repo.git("commit", "-q", "-m", "own figure")
    head = repo.rev("HEAD")
    repo.checkout("develop")
    base = repo.commit({"docs/upstream.md": "up\n"}, "upstream")
    repo.checkout("rebased", new_from="develop")
    (repo.path / "docs" / "figure.bin").write_bytes(b"\x00\x01swapped")
    repo.git("add", "docs/figure.bin")
    repo.git("commit", "-q", "-m", "own figure")
    code, out, _ = _run(repo, base, repo.rev("HEAD"), _proof(head, repo.tree(head)), tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and "own commits are not the proof's" in out, out


@pytest.mark.parametrize("carried_first", [True, False])
def test_a_proof_of_the_tips_own_tree_outranks_a_carried_one_whatever_the_order(repo: Repo, tmp_path: Path, carried_first: bool) -> None:
    r = Rebased(repo)
    carried, exact = r.proof, _proof(r.tip, repo.tree(r.tip))
    code, out, _ = _run(repo, r.base, r.tip, [carried, exact] if carried_first else [exact, carried], tmp_path)
    assert code == 0 and "PUSH_PROOF_CARRIED" not in out, out
    accepted = next(ln for ln in out.splitlines() if ln.startswith("PUSH_PROOF_ACCEPTED"))
    assert f"tree={repo.tree(r.tip)[:12]}" in accepted and accepted.endswith(f"file=docs{1 if carried_first else 0}.json"), out


def test_a_refused_carry_beside_a_carried_one_still_carries(repo: Repo, tmp_path: Path) -> None:
    r = Rebased(repo)
    code, out, _ = _run(repo, r.base, r.tip, [{**r.proof, "tree_dirty": True}, r.proof], tmp_path)
    assert code == 0 and "PUSH_PROOF_CARRIED docs-readers" in out, out


def test_a_mode_only_own_change_cannot_stand_in_for_another_when_the_base_did_not_move(repo: Repo, tmp_path: Path) -> None:
    """Same base, so the trees must be the same: the guard that refuses before any patch id is read."""
    repo.checkout("work", new_from="develop")
    (repo.path / "docs" / "a.md").chmod(0o755)
    repo.git("commit", "-q", "-am", "own mode change")
    head = repo.rev("HEAD")
    repo.checkout("develop")
    repo.checkout("other", new_from="develop")
    (repo.path / "docs" / "b.md").chmod(0o755)
    repo.git("commit", "-q", "-am", "own mode change")
    code, out, _ = _run(repo, repo.rev("develop"), repo.rev("HEAD"), _proof(head, repo.tree(head)), tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out
    assert "share their base" in out and "yet their trees differ" in out, out


def test_a_mode_change_of_another_file_is_not_the_proofs_own_patch_even_over_a_moved_base(repo: Repo, tmp_path: Path) -> None:
    """On git 2.53 ``patch-id --verbatim`` already tells a mode change of one file from another's; the carry also compares each own
    commit's paths and modes as a guard for other gits. This pins the refusal, whichever of the two makes it."""
    repo.checkout("work", new_from="develop")
    (repo.path / "docs" / "a.md").chmod(0o755)
    repo.git("commit", "-q", "-am", "own mode change")
    head = repo.rev("HEAD")
    repo.checkout("develop")
    base = repo.commit({"docs/upstream.md": "up\n"}, "upstream")
    repo.checkout("other", new_from="develop")
    (repo.path / "docs" / "b.md").chmod(0o755)
    repo.git("commit", "-q", "-am", "own mode change")
    code, out, _ = _run(repo, base, repo.rev("HEAD"), _proof(head, repo.tree(head)), tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and "own commits are not the proof's" in out, out


def test_an_empty_own_commit_on_one_side_only_is_refused_naming_the_difference(repo: Repo, tmp_path: Path) -> None:
    """An empty commit has no patch id, so the id sequences match; only the per-commit paths and modes see it."""
    r = Rebased(repo)
    repo.git("commit", "-q", "--allow-empty", "-m", "an empty commit after the proof")
    code, out, _ = _run(repo, r.base, repo.rev("HEAD"), r.proof, tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out
    assert "2 own commit(s) at the tip against 1 in the proof" in out and "an empty commit was added or dropped" in out, out
    assert "lines around it changed" not in out, out


def test_an_own_commit_that_touches_other_paths_with_the_same_patch_text_is_named_by_its_paths(repo: Repo, tmp_path: Path) -> None:
    """Same patch ids, a different empty-vs-touching split: the tip's second own commit is empty where the proof's touched a file."""
    repo.checkout("work", new_from="develop")
    repo.git("commit", "-q", "--allow-empty", "-m", "empty first")
    repo.commit({"docs/own.md": "own\n"}, "own docs")
    head = repo.rev("HEAD")
    repo.checkout("develop")
    base = repo.commit({"docs/upstream.md": "up\n"}, "upstream")
    repo.checkout("swapped", new_from="develop")
    repo.commit({"docs/own.md": "own\n"}, "own docs")
    repo.git("commit", "-q", "--allow-empty", "-m", "empty last")
    code, out, _ = _run(repo, base, repo.rev("HEAD"), _proof(head, repo.tree(head)), tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and "own commit 1 of 2 touches" in out and "other paths, modes or statuses" in out, out


def test_a_carry_module_that_cannot_load_leaves_the_exact_tree_refusal_and_says_why(repo: Repo, tmp_path: Path,
                                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    r = Rebased(repo)
    monkeypatch.setitem(sys.modules, "_push_proof_carry", None)           # an import of it now raises ImportError
    code, out, _ = _run(repo, r.base, r.tip, r.proof, tmp_path)
    assert code != 0 and "PUSH_PROOF_CARRIED" not in out and "PUSH_PROOF_ACCEPTED" not in out
    assert f"it ran on tree {repo.tree(r.head)[:12]}, the tip's tree is {repo.tree(r.tip)[:12]}" in out, out
    assert "scripts/_push_proof_carry.py did not load (ModuleNotFoundError" in out, out
    exact, _, _ = _run(repo, r.base, r.tip, _proof(r.tip, repo.tree(r.tip)), tmp_path)
    assert exact == 0, "a proof of the tip's own tree needs no carry module"


def test_a_write_seam_proof_is_never_told_that_the_carry_module_did_not_load(repo: Repo, tmp_path: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    r = Rebased(repo, own="tests/db/conftest.py")
    monkeypatch.setitem(sys.modules, "_push_proof_carry", None)
    command = ["uv", "run", "pytest", "-o", "addopts=", "-m", "integration", *gate.WRITE_SEAM_TESTS, "-v"]
    proof = _proof(r.head, repo.tree(r.head), command=command, summary="8 passed in 90.0s")
    code, out, _ = _run(repo, r.base, r.tip, proof, tmp_path, skips={"docs-readers": "not this test"})
    assert code != 0 and "PUSH_REFUSED_WRITE_SEAM" in out and "did not load" not in out, out
