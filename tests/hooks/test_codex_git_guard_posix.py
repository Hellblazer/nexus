# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-e7rm4; src/nexus/hooks/codex_git_guard.py
"""The Codex Git guard's cases that need a shell-script ``git`` and a POSIX process-group kill (nexus-e7rm4): the module skips on
win32, and the Windows set leaves it out (windows-pg-bundle-rehearsal.yml). The other cases stay in test_codex_git_guard.py."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from nexus.hooks import codex_git_guard as guard
from tests.hooks.test_codex_git_guard import Layout, _isolated, codex_answer, denies, layout, payload  # noqa: F401 -- _isolated and layout are fixtures

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the stub is a shell script and the group kill is POSIX")


def _hanging_git(tmp_path: Path) -> tuple[Path, Path]:
    """A ``git`` that records its pid and then outlives any limit this file sets (a shell stub: the process waits, not Python)."""
    bin_dir = tmp_path / "stub-bin"
    bin_dir.mkdir()
    pidfile = tmp_path / "stub-git.pid"
    git = bin_dir / "git"
    git.write_text(f'#!/bin/sh\necho $$ > "{pidfile}"\nexec sleep 60\n', encoding="utf-8")
    git.chmod(0o755)
    return bin_dir, pidfile


def _running(pid: int) -> bool:
    """Whether *pid* is a live process: a zombie waiting to be reaped does not count."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, encoding="utf-8", check=False).stdout.strip()
    return bool(state) and not state.startswith("Z")


def test_hitting_the_limit_kills_the_git_process_the_script_started(layout: Layout, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The state rules ask git about the checkout. A git that outlives the limit is killed with the script, not left running."""
    bin_dir, pidfile = _hanging_git(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(guard, "GUARD_TIMEOUT_S", 1.0)
    result = guard.run(payload("git checkout -- f", layout.dirty))
    assert result.stdout is not None and "no answer within" in json.loads(result.stdout)["systemMessage"]
    assert pidfile.exists(), "non-vacuity: the script did start the stub git"
    pid = int(pidfile.read_text(encoding="utf-8").strip())
    for _ in range(80):  # the kill is sent before run() returns; this waits only for the orphan to be reaped
        if not _running(pid):
            break
        threading.Event().wait(0.05)
    assert not _running(pid), f"the stub git ({pid}) is still running after the limit"


def test_hitting_the_limit_leaves_the_later_commands_on_the_line_unchecked(layout: Layout, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The cost of the limit, stated in the verb's docstring: a force push that follows a slow probe on one line is not read."""
    line = "git checkout -- f && git push --force origin develop"
    assert denies(codex_answer(payload(line, layout.clean))), "non-vacuity: with git answering, the line is denied"
    bin_dir, _ = _hanging_git(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(guard, "GUARD_TIMEOUT_S", 1.0)
    result = guard.run(payload(line, layout.clean))
    assert result.stdout is not None and set(json.loads(result.stdout)) == {"systemMessage"}
