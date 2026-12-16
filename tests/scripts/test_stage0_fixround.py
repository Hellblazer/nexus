# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Phase 1 phase-review fix round of stage 0 (nexus-zzbtl.5): behaviours the review found missing in scripts/stage0_checks.py.

Each test here fails without its fix. They are in their own file because test_stage0_checks.py is near its size cap.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import stage0_checks as s0

REPO = Path(__file__).resolve().parents[2]
_TICK = threading.Event()   # never set: a bounded pause between polls that sleep_ratchet.py does not count
_GIT_ID = ["-c", "user.email=t@t", "-c", "user.name=t"]


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *_GIT_ID, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture()
def clone(tmp_path: Path) -> tuple[Path, str]:
    """A work repository one commit ahead of its origin/develop: (work, tip sha)."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git("init", "-q", "--bare", "--initial-branch=develop", cwd=origin)
    work = tmp_path / "work"
    work.mkdir()
    _git("init", "-q", "--initial-branch=develop", cwd=work)
    _git("remote", "add", "origin", str(origin), cwd=work)
    (work / "base").write_text("base")
    _git("add", "base", cwd=work)
    _git("commit", "-q", "-m", "base", cwd=work)
    _git("push", "-q", "-u", "origin", "develop", cwd=work)
    (work / "note.md").write_text("note")
    _git("add", "note.md", cwd=work)
    _git("commit", "-q", "-m", "note", cwd=work)
    return work, _git("rev-parse", "HEAD", cwd=work)


# ── F3: a signal ends the process with 128 + the signal ──────────────────────

_WEDGED_RUN = '''
import os, sys
sys.path.insert(0, {scripts!r})
import push_check_gate as gate
import stage0_checks as s0

def wedge(ctx):    # a leg that runs a child that never ends, as the real legs run theirs (the handler kills it, which ends the leg)
    open({ready!r}, "w").write("ready")
    gate._run_child(["sleep", "120"], ctx.repo, os.environ.copy(), 130)
    return s0.LegResult(True)

sys.exit(s0.main(["--repo", {work!r}, "--tip", {tip!r}, "--base", "refs/remotes/origin/develop"],
                 legs_factory=lambda _ctx: ([s0.Leg("wedge", s0.CHEAP, wedge)], {{}})))
'''


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_the_process_exits_128_plus_the_signal_not_stage_0s_own_error_code(clone, tmp_path: Path, sig: signal.Signals) -> None:
    """A real signal to a real stage 0 process with a leg that never ends. Exit 2 means "stage 0 could not run" and the push script goes on
    after it in report mode; 128 + the signal is what a shell reports for a process the signal stopped, and the push script stops on it."""
    work, tip = clone
    ready = tmp_path / "ready"
    code = _WEDGED_RUN.format(scripts=str(REPO / "scripts"), ready=str(ready), work=str(work), tip=tip)
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        end = time.monotonic() + 60
        while not ready.exists() and time.monotonic() < end and proc.poll() is None:
            _TICK.wait(0.05)
        assert ready.exists(), "the wedged leg never started"
        proc.send_signal(sig)
        out, err = proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
    assert proc.returncode == 128 + sig, out + err
    assert s0.signal_exit(sig) == 128 + sig
