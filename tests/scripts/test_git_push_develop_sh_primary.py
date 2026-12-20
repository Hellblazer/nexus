# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/git-push-develop.sh reports a primary checkout that is off develop or holds changed files (RDR-260, 2026-12-19).

Subagents may write to the primary checkout under the seatbelt, so the push says when one left it changed. It reports and never
refuses or repairs. Driven like ``test_git_push_develop_sh_join.py``: a real bare origin, with the push made from a real linked
worktree so that the checkout read is the primary and not the one pushing.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_NAME = "_git_push_develop_record_helpers"
if _NAME not in sys.modules:
    _spec = importlib.util.spec_from_file_location(_NAME, Path(__file__).with_name("test_git_push_develop_sh_record.py"))
    assert _spec and _spec.loader
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_NAME] = _mod
    _spec.loader.exec_module(_mod)
_rec = sys.modules[_NAME]
repos, fake_nx = _rec.repos, _rec.fake_nx


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture()
def linked(repos, tmp_path) -> tuple[Path, Path]:
    """``(primary, worktree)``: the primary on develop and clean, the worktree on its own branch."""
    _origin, primary = repos
    worktree = tmp_path / "linked"
    _git(primary, "worktree", "add", "-q", "-b", "feature", str(worktree))
    return primary, worktree


def _push(worktree: Path, fake_nx, *flags: str, env: dict | None = None) -> tuple[list[str], str]:
    """The PUSH_PRIMARY lines of a push that landed, and its stdout."""
    nx_dir, log = fake_nx
    tip = _rec._commit(worktree, "a")
    proc = _rec._run(worktree, "--source", "HEAD", *flags, tip, nx_dir=nx_dir, log=log, env=env)
    assert proc.returncode == 0 and proc.stdout.startswith("PUSH_OK "), proc.stdout + proc.stderr
    assert "PUSH_PRIMARY" not in proc.stdout
    return [line for line in proc.stderr.splitlines() if line.startswith("PUSH_PRIMARY")], proc.stdout


def test_a_clean_primary_on_develop_prints_nothing(linked, fake_nx) -> None:
    assert _push(linked[1], fake_nx)[0] == []


def test_a_detached_primary_is_reported_and_left_alone(linked, fake_nx) -> None:
    primary, worktree = linked
    _git(primary, "checkout", "-q", "--detach")
    (line,) = _push(worktree, fake_nx)[0]
    assert line.startswith("PUSH_PRIMARY_MOVED ") and "a detached HEAD" in line and str(primary.name) in line
    assert _git(primary, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"


def test_a_primary_on_another_branch_is_named(linked, fake_nx) -> None:
    primary, worktree = linked
    _git(primary, "switch", "-q", "-c", "stray")
    (line,) = _push(worktree, fake_nx)[0]
    assert line.startswith("PUSH_PRIMARY_MOVED ") and " is on stray, not develop" in line


@pytest.mark.parametrize("stage", [False, True], ids=["modified", "staged"])
def test_a_changed_tracked_file_is_counted_and_left_alone(linked, fake_nx, stage) -> None:
    primary, worktree = linked
    tracked = primary / _git(primary, "ls-files").splitlines()[0]
    tracked.write_text("changed by a subagent\n")
    if stage:
        _git(primary, "add", tracked.name)
    (line,) = _push(worktree, fake_nx)[0]
    assert line.startswith("PUSH_PRIMARY_CHANGED ") and " has 1 changed tracked file(s)" in line
    assert tracked.read_text() == "changed by a subagent\n"


def test_an_untracked_file_is_not_reported(linked, fake_nx) -> None:
    primary, worktree = linked
    (primary / "scratch.txt").write_text("x\n")
    assert _push(worktree, fake_nx)[0] == []


def test_a_primary_that_cannot_be_read_says_so_and_the_push_stands(linked, fake_nx) -> None:
    primary, worktree = linked
    (primary / ".git" / "index").write_bytes(b"not an index")
    (line,) = _push(worktree, fake_nx)[0]
    assert line.startswith("PUSH_PRIMARY_UNREAD ")


def test_a_failing_worktree_list_says_so_and_the_push_stands(linked, fake_nx, tmp_path) -> None:
    """The script runs under ``set -e`` and ``pipefail``: an unguarded read here would turn a landed push into a failure."""
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "git").write_text(f'#!/bin/sh\ncase "$*" in *"worktree list"*) exit 128;; esac\nexec "{shutil.which("git")}" "$@"\n')
    (shim / "git").chmod(0o755)
    nx_dir, log = fake_nx
    path = _rec._env(linked[1], nx_dir, log, None)["PATH"]
    (line,) = _push(linked[1], fake_nx, env={"PATH": f"{shim}{os.pathsep}{path}"})[0]
    assert line.startswith("PUSH_PRIMARY_UNREAD ") and "(not found)" in line


def test_a_callers_git_dir_does_not_redirect_the_read(linked, fake_nx) -> None:
    _primary, worktree = linked
    git_dir = _git(worktree, "rev-parse", "--absolute-git-dir")
    assert _push(worktree, fake_nx, env={"GIT_DIR": git_dir, "GIT_WORK_TREE": str(worktree)})[0] == []


def test_a_push_to_another_branch_does_not_read_the_primary(linked, fake_nx) -> None:
    primary, worktree = linked
    _git(primary, "push", "-q", "origin", "develop:refs/heads/side")
    _git(primary, "checkout", "-q", "--detach")
    assert _push(worktree, fake_nx, "--branch", "side")[0] == []
