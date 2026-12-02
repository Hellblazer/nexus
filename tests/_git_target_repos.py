# SPDX-License-Identifier: AGPL-3.0-or-later
"""The real repositories the ``target`` mode of the subagent git guard is tested against (RDR-260 Phase 1).

``build(root)`` makes: a primary checkout with ``develop`` checked out and a commit in it; a linked worktree NESTED
inside the primary's directory (nexus keeps its worktrees under ``.claude/worktrees/``) on ``feature/one``; a sibling
linked worktree on ``feature/two`` that holds a stash entry; a second repository that is not the session's; a scratch
directory that is no repository; and a symlink to the primary. The paths are real (symlinks resolved) so a test can
write them into a command.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
from typing import NamedTuple

_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR", "GIT_PREFIX")


class Layout(NamedTuple):
    root: pathlib.Path
    primary: pathlib.Path
    nested: pathlib.Path  # a linked worktree inside the primary's directory
    sibling: pathlib.Path  # a linked worktree beside it
    holder: pathlib.Path  # a plain directory inside the primary that holds worktrees
    other: pathlib.Path  # another repository
    scratch: pathlib.Path  # no repository
    link: pathlib.Path  # a symlink (on Windows without the privilege, a junction) to the primary
    common: pathlib.Path  # the primary's .git
    link_nested: pathlib.Path  # the same to the nested worktree
    bare: pathlib.Path  # a bare repository (``git rev-parse --show-toplevel`` exits 128 in it)


#: Set to 1 to skip the symlink and test the junction fallback on a Windows account that holds the symlink privilege.
NO_SYMLINK_ENV = "NX_TEST_GIT_TARGET_NO_SYMLINK"


def _link(link: pathlib.Path, target: pathlib.Path, missing: pathlib.Path) -> pathlib.Path:
    """A symlink at *link* to the directory *target*; on Windows without the symlink privilege (the CI runner's account), a
    directory junction, which needs none and which ``realpath`` and git both follow. Where neither can be made, *missing*:
    a path that does not exist, and the cases that need a link are dropped by :func:`has_links`, with a count printed."""
    if os.environ.get(NO_SYMLINK_ENV) != "1":
        try:
            link.symlink_to(target, target_is_directory=True)
            return link
        except (OSError, NotImplementedError):
            pass
    if os.name == "nt":
        import _winapi  # noqa: PLC0415 -- Windows only

        try:
            _winapi.CreateJunction(os.fspath(target), os.fspath(link))
            return link
        except OSError:
            pass
    return missing


def _is_link(p: pathlib.Path) -> bool:
    return p.is_symlink() or bool(getattr(p, "is_junction", lambda: False)())


def has_links(layout: "Layout") -> bool:
    """Both links of *layout* exist, as symlinks or junctions."""
    return _is_link(layout.link) and _is_link(layout.link_nested)


def git(cwd: "os.PathLike[str] | str", *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in _ENV_DROP}
    env.update({
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    })
    return subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args], cwd=os.fspath(cwd), capture_output=True, text=True,
        encoding="utf-8", env=env, check=check,
    )


def _init(path: pathlib.Path, branch: str, settings: "dict | None" = None) -> None:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", branch)
    (path / "f.txt").write_text("a\n", encoding="utf-8")
    git(path, "add", "f.txt")
    if settings is not None:
        (path / ".nexus").mkdir()
        (path / ".nexus" / "project.json").write_text(json.dumps({"version": 1, **settings}), encoding="utf-8")
        git(path, "add", ".nexus/project.json")
    git(path, "commit", "-q", "-m", "init")


def build(root: pathlib.Path, settings: "dict | None" = None) -> Layout:
    """*settings* are written to the primary's tracked ``.nexus/project.json`` (committed before any worktree exists)."""
    root = pathlib.Path(os.path.realpath(root))
    primary = root / "primary"
    _init(primary, "develop", settings)
    nested = primary / ".claude" / "worktrees" / "one"
    sibling = root / "wt2"
    git(primary, "worktree", "add", "-q", "-b", "feature/one", os.fspath(nested))
    git(primary, "worktree", "add", "-q", "-b", "feature/two", os.fspath(sibling))
    (sibling / "f.txt").write_text("changed in wt2\n", encoding="utf-8")
    git(sibling, "stash", "push", "-q", "-m", "wt2 work")
    (nested / "f.txt").write_text("changed in nested\n", encoding="utf-8")
    (nested / "untracked.txt").write_text("u\n", encoding="utf-8")
    other = root / "other"
    _init(other, "main")
    scratch = root / "scratch"
    scratch.mkdir()
    link = _link(root / "link_to_primary", primary, root / "no_link")
    bare = root / "bare.git"
    git(root, "clone", "-q", "--bare", os.fspath(other), os.fspath(bare))
    link_nested = _link(root / "link_to_nested", nested, root / "no_link_nested")
    return Layout(root, primary, nested, sibling, primary / ".claude" / "worktrees", other, scratch, link, primary / ".git", link_nested, bare)


def state(repo: pathlib.Path) -> dict[str, str]:
    """HEAD, index, refs, stash, config and worktree list of the primary: what a deny must leave unchanged."""
    def out(*a: str) -> str:
        return git(repo, *a, check=False).stdout

    index = repo / ".git" / "index"
    return {
        "head": out("rev-parse", "HEAD"), "refs": out("for-each-ref"), "stash": out("stash", "list"),
        "worktrees": out("worktree", "list", "--porcelain"), "status": out("status", "--porcelain"),
        "config": (repo / ".git" / "config").read_text(encoding="utf-8"),
        "index": index.read_bytes().hex() if index.exists() else "",
    }
