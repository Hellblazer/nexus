# SPDX-License-Identifier: AGPL-3.0-or-later
"""``test_embed_parity._start_service`` tears its child down when the port wait fails.

The parity gate spawns the engine JVM through ``tests.db._service_port.spawn_service_on_own_port``,
which waits for the engine's port file. Before nexus-f9bgu's residuals pass, a port-wait timeout raised
without stopping the child, so every failed boot leaked a JVM (and its whole group). This
runs on every host with no JVM: ``jar_argv`` is swapped for a Python child that starts a
grandchild in its group and never writes a port file, so the wait times out.
"""
from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path

import pytest

from tests._child_process import kill_group, pid_alive
import tests.db._service_port as sp
import tests.db.test_embed_parity as parity


def _child_script(pidfile: Path) -> str:
    tmp = f"{pidfile}.tmp"
    return (
        "import os, subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
        f"open({tmp!r}, 'w').write(str(p.pid))\n"
        f"os.replace({tmp!r}, {str(pidfile)!r})\n"
        "time.sleep(600)\n"
    )


def _gone_within(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    return not pid_alive(pid)


def test_a_port_wait_timeout_stops_the_spawned_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pidfile = tmp_path / "grandchild.pid"
    monkeypatch.setattr(parity, "jar_argv", lambda _java, _jar: [sys.executable, "-c", _child_script(pidfile)])
    # The wait's clock stands still until the child has started its grandchild, so the timeout cannot fire before
    # the group has a second member, however slowly the child starts. (30 s of real time ends the wait anyway, and
    # the pidfile read below then fails.)
    started = time.monotonic()
    real_wait = sp.wait_for_port_file

    def _clock() -> float:
        return time.monotonic() if pidfile.exists() or time.monotonic() - started > 30 else 0.0

    monkeypatch.setattr(sp, "wait_for_port_file", lambda path, **kw: real_wait(path, **{**kw, "clock": _clock}))
    spawned = []
    try:
        # The child never writes a port file, so the wait for it times out once the clock moves.
        with pytest.raises(TimeoutError, match="wrote no port") as caught:
            parity._start_service({"port": 1, "dbname": "x", "user": "u"}, "tok", timeout=3.0)
        proc = caught.value.proc
        spawned.append(proc)
        grandchild = int(pidfile.read_text())
        # Non-vacuity: the grandchild is a distinct process, so its death is the group's.
        assert grandchild != proc.pid
        assert proc.poll() is not None, "the spawned child outlived the failed port wait"
        assert _gone_within(grandchild, 10), "a process in the spawned group outlived the failed port wait"
    finally:
        # A red run must not leak what it found: the group, then the grandchild by pid
        # (it outlives a leader-only kill). os.kill with SIGTERM is TerminateProcess on
        # Windows, which is the intent here.
        for proc in spawned:
            if proc.poll() is None:
                kill_group(proc)
                proc.wait(timeout=10)
        if pidfile.exists():
            stray = int(pidfile.read_text())
            if pid_alive(stray):
                os.kill(stray, signal.SIGTERM)
