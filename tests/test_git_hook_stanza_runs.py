# SPDX-License-Identifier: AGPL-3.0-or-later
"""The index hook's stanza, run by a real POSIX shell with a stand-in ``nx`` (nexus-c1r07).

Git runs the hook as ``#!/bin/sh``, which is dash on Debian and Ubuntu. Two failures were silent or noisy there and on
a fresh account: the log redirect into a missing ``~/.config/nexus`` failed, so ``nx index repo`` never ran, and the
stanza ended in ``disown``, which dash does not have.

The stand-in blocks on a FIFO until the test releases it, so "the hook returned while the indexer was still running" is
read from the two processes and not from a clock.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from nexus.commands.hooks import _install_hook
from tests._settle import settle

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="runs the stanza under a POSIX sh and blocks on a FIFO")

STAND_IN_NX = """#!/bin/sh
echo "$@" > "$NX_STARTED"
cat "$NX_GATE" > /dev/null
echo "stand-in finished"
"""

DASH = shutil.which("dash")
SHELLS = [
    pytest.param("/bin/sh", id="sh"),
    pytest.param(DASH or "dash", id="dash", marks=pytest.mark.skipif(DASH is None, reason="dash is not installed")),
]


class HookRun:
    """A repo with the post-commit stanza installed, an empty account home, and the blocked stand-in ``nx``."""

    def __init__(self, tmp: Path) -> None:
        self.repo = tmp / "repo"
        self.repo.mkdir()
        self.home = tmp / "home"
        self.home.mkdir()
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "nx").write_text(STAND_IN_NX)
        (bin_dir / "nx").chmod(0o755)
        self.started = tmp / "nx-started"
        self.gate = tmp / "nx-gate"
        os.mkfifo(self.gate)
        self.env = {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.home), "GIT_CONFIG_NOSYSTEM": "1",
            "NX_STARTED": str(self.started), "NX_GATE": str(self.gate),
        }
        self.git("init", "-q", "-b", "main")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
        self.hooks_dir = self.repo / ".git" / "hooks"
        self.hooks_dir.mkdir(exist_ok=True)
        _install_hook(self.hooks_dir, "post-commit")
        self.log = self.home / ".config" / "nexus" / "index.log"
        #: A hook ran and its stand-in may still be blocked on the gate.
        self.may_be_blocked = False

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True, text=True)

    def release(self) -> bool:
        """Let the stand-in finish; False when nothing is reading the gate."""
        try:
            fd = os.open(self.gate, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            return False
        os.close(fd)
        self.may_be_blocked = False
        return True

    def run(self, shell: str, cwd: Path | None = None) -> tuple[int, str, str]:
        """Run the installed hook as git would, capturing its output: a child still holding the pipes, or a hook that
        waits for ``nx``, does not return."""
        self.may_be_blocked = True
        proc = subprocess.Popen(
            [shell, str(self.hooks_dir / "post-commit")], cwd=cwd or self.repo, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            out, err = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            self.release()
            proc.kill()
            proc.communicate(timeout=30)
            pytest.fail("the hook did not return while nx was still running")
        return proc.returncode, out, err

    def finish_indexer(self) -> str:
        """Wait for the stand-in to start, release it, and return the arguments it was run with."""
        settle(lambda: not self.started.exists() and "the hook never ran nx", 20.0, what="the detached indexer")
        settle(lambda: not self.release() and "nx is not waiting on its gate", 20.0, what="the stand-in's gate")
        return self.started.read_text().strip()


@pytest.fixture()
def hook(tmp_path: Path) -> Iterator[HookRun]:
    """A :class:`HookRun` that leaves no stand-in blocked behind it, however the test ended."""
    run = HookRun(tmp_path)
    yield run
    if run.may_be_blocked:
        with contextlib.suppress(pytest.fail.Exception):   # no stand-in ever started: nothing to release
            settle(lambda: not run.release(), 5.0)


@pytest.mark.parametrize("shell", SHELLS)
def test_the_hook_detaches_the_indexer_and_logs_on_an_account_with_no_config_dir(hook: HookRun, shell: str) -> None:
    rc, out, err = hook.run(shell)
    assert (rc, out, err) == (0, "", "")
    assert "stand-in finished" not in hook.log.read_text(), "the hook returned before nx did"
    assert hook.finish_indexer() == f"index repo {hook.repo.resolve()} --since-head --on-locked=skip"
    settle(lambda: "stand-in finished" not in hook.log.read_text() and "nx's output is not in the log", 20.0)
    assert f"=== nx index post-commit {hook.repo.resolve()} " in hook.log.read_text()


@pytest.mark.parametrize("shell", SHELLS)
def test_a_log_that_cannot_be_written_does_not_stop_the_indexer(hook: HookRun, shell: str) -> None:
    (hook.home / ".config").write_text("a file where the directory would go")
    assert hook.run(shell) == (0, "", f"nx: cannot write {hook.log}; this hook runs without a log\n")
    assert hook.finish_indexer().startswith("index repo ")


@pytest.mark.parametrize("shell", SHELLS)
def test_the_log_goes_to_nexus_config_dir_when_it_is_set(hook: HookRun, tmp_path: Path, shell: str) -> None:
    config = tmp_path / "relocated config"
    hook.env["NEXUS_CONFIG_DIR"] = str(config)
    assert hook.run(shell) == (0, "", "")
    hook.finish_indexer()
    assert f"=== nx index post-commit {hook.repo.resolve()} " in (config / "index.log").read_text()
    assert not (hook.home / ".config").exists()


@pytest.mark.parametrize("shell", SHELLS)
def test_a_big_log_is_rotated_even_when_it_cannot_be_written(hook: HookRun, shell: str) -> None:
    """Renaming needs only the directory, so the rotation must come before the write test: a big read-only log is
    moved aside and a new one takes its place."""
    size = 4 * 1024 * 1024 + 1
    hook.log.parent.mkdir(parents=True)
    hook.log.write_bytes(b"x" * size)
    hook.log.chmod(0o444)
    assert hook.run(shell) == (0, "", "")
    hook.finish_indexer()
    assert hook.log.with_name("index.log.1").stat().st_size == size
    assert hook.log.read_text().startswith("=== nx index post-commit ")


@pytest.mark.parametrize("shell", SHELLS)
def test_a_linked_worktree_skip_is_recorded_on_an_account_with_no_config_dir(
    hook: HookRun, tmp_path: Path, shell: str,
) -> None:
    linked = tmp_path / "linked"
    hook.git("worktree", "add", "-q", "-b", "side", str(linked))
    shutil.rmtree(hook.home / ".config", ignore_errors=True)   # `worktree add` itself may have run a hook
    assert hook.run(shell, cwd=linked) == (0, "", "")
    # The hook writes its header before it dispatches, so one header line, the skip's, means nx was never started.
    headers = [ln for ln in hook.log.read_text().splitlines() if ln.startswith("=== nx index post-commit")]
    assert len(headers) == 1 and "SKIPPED (linked worktree" in headers[0], headers
    hook.may_be_blocked = False   # the skip starts no stand-in
