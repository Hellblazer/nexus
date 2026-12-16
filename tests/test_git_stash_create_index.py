# SPDX-License-Identifier: AGPL-3.0-or-later
"""``git stash create`` writes no ref, no tree contents and no HEAD (RDR-260, nexus-h0krx.19).

The subagent git guard lets ``stash create`` and ``hash-object -w`` pass from the main checkout. This runs the real git in a scratch
repository, never a nexus checkout: after ``stash create`` over a touched-but-unchanged file and a modified one, ``git ls-files -s``
(modes, object ids, stages) and every ref are the same, ``refs/stash`` does not exist, and HEAD has not moved. The index file may be
rewritten with fresh stat data under ``index.lock`` (as ``git status`` does); the test does not compare its bytes.
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import time


def _git(repo: pathlib.Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"})
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=check, env=env)


def _state(repo: pathlib.Path) -> dict[str, str]:
    return {
        "index": _git(repo, "ls-files", "-s").stdout,
        "refs": _git(repo, "for-each-ref").stdout,
        "head": _git(repo, "rev-parse", "HEAD").stdout,
        "stash-ref": _git(repo, "rev-parse", "--verify", "-q", "refs/stash", check=False).stdout,
    }


def test_stash_create_leaves_the_index_entries_and_every_ref_alone(tmp_path: pathlib.Path) -> None:
    repo = tmp_path / "scratch-repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "same.txt").write_text("one\n", encoding="utf-8")
    (repo / "changed.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "same.txt", "changed.txt")
    _git(repo, "commit", "-q", "-m", "first")
    before = _state(repo)
    assert before["stash-ref"] == ""
    (repo / "changed.txt").write_text("two\n", encoding="utf-8")  # a dirty tracked file, so stash create has a commit to build
    future = time.time() + 5
    os.utime(repo / "same.txt", (future, future))  # touched, content unchanged: the stat data of its index entry is stale

    made = _git(repo, "stash", "create").stdout.strip()

    assert _git(repo, "cat-file", "-t", made).stdout.strip() == "commit", "stash create printed the commit it built"
    assert _state(repo) == before, "stash create moved an index entry, a ref or HEAD, or made refs/stash"
    assert (repo / "changed.txt").read_text(encoding="utf-8") == "two\n", "the working tree is left as it was"
    assert not (repo / ".git" / "index.lock").exists()


def test_hash_object_w_writes_an_object_and_no_ref(tmp_path: pathlib.Path) -> None:
    repo = tmp_path / "scratch-repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "f.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-q", "-m", "first")
    (repo / "g.txt").write_text("new content\n", encoding="utf-8")
    before = _state(repo)

    oid = _git(repo, "hash-object", "-w", "g.txt").stdout.strip()

    assert _git(repo, "cat-file", "-t", oid).stdout.strip() == "blob"
    assert _state(repo) == before
