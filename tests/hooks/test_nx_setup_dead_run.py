# SPDX-License-Identifier: AGPL-3.0-or-later
"""A setup run that has exited and that nothing has collected is dead (nexus-lyfv5).

``kill(pid, 0)`` succeeds for a zombie. The setup run is detached, so once its starter has exited its parent is
pid 1 or a subreaper, and where that process is slow to collect it, or never does (a container whose pid 1 does
not reap), ``status`` called the dead run ``running`` and ``setup`` refused to reclaim its lock. Linux only: the
product reads ``/proc``, and macOS has no subreaper or non-reaping pid 1 to leave one behind.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.hooks.test_nx_setup import _load_module, _make_stale_lock

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or sys.platform != "linux", reason="the product tells a zombie from /proc, which is Linux's"
)


@pytest.fixture
def zombie() -> Iterator[int]:
    """The pid of a child that has exited and has not been collected."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)  # blocks until it has exited; leaves it uncollected
        os.kill(proc.pid, 0)  # still answers, or the case below tests nothing
        yield proc.pid
    finally:
        proc.wait(timeout=30)


def _stale_running_record(setup: Path, pid: int | None) -> dict[str, Any]:
    _make_stale_lock(setup, age=120.0)
    record: dict[str, Any] = {"state": "running", "mode": "local", "stage": "init"}
    if pid is not None:
        record["pid"] = pid
    (setup / "status.json").write_text(json.dumps(record), encoding="utf-8")
    return record


def test_an_exited_run_nothing_has_collected_reads_as_interrupted_and_is_reclaimed(tmp_path: Path, zombie: int) -> None:
    mod = _load_module()
    setup = tmp_path / "setup"
    _stale_running_record(setup, zombie)
    view = mod.status_view(setup)
    assert (view["state"], view["live"], view.get("holder")) == ("interrupted", False, None), view
    assert mod.acquire_lock(setup), "the dead run's lock was not reclaimed"


#: A child that names itself so that a parse stopping at the first ``)`` reads it as a zombie while it runs.
_NAMED_LIKE_A_ZOMBIE = (
    "import ctypes, time; ctypes.CDLL(None).prctl(15, b'x) Z (', 0, 0, 0); print('named', flush=True); time.sleep(120)"
)


def test_the_state_is_read_after_the_process_name_even_one_holding_a_parenthesis(tmp_path: Path) -> None:
    mod = _load_module()
    setup = tmp_path / "setup"
    proc = subprocess.Popen(
        [sys.executable, "-c", _NAMED_LIKE_A_ZOMBIE], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding="utf-8",
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "named"
        assert b"(x) Z () " in Path(f"/proc/{proc.pid}/stat").read_bytes(), "the child did not take the name"
        _stale_running_record(setup, proc.pid)
        view = mod.status_view(setup)
        assert (view["state"], view.get("holder")) == ("running", f"process {proc.pid}"), view
        proc.kill()
        os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
        view = mod.status_view(setup)
        assert (view["state"], view.get("holder")) == ("interrupted", None), view
    finally:
        proc.kill()
        proc.wait(timeout=30)
        if proc.stdout is not None:
            proc.stdout.close()


def test_an_exited_build_nothing_has_collected_does_not_hold_the_lock(tmp_path: Path, zombie: int) -> None:
    mod = _load_module()
    setup = tmp_path / "setup"
    _stale_running_record(setup, None)
    child = setup / "lock" / "child"
    child.write_text(str(zombie), encoding="utf-8")
    os.utime(child, (time.time(), time.time()))
    view = mod.status_view(setup)
    assert (view["state"], view["live"], view.get("holder")) == ("interrupted", False, None), view
    assert mod.acquire_lock(setup), "the dead build held the lock"
