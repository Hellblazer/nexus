# SPDX-License-Identifier: AGPL-3.0-or-later
"""``apply_on_stopped_substrate`` writes only while the substrate's engine is down (nexus-clfse.2 step 6).

halcyon's ruling (2026-11-27): a fixture never writes the data-move ledger against a running engine. A gate that must re-open
a move boots the substrate, stops the engine, applies its SQL, and restarts it on the same PGDATA. The refusal lives in
``tests/_engine_substrate.py`` so a caller cannot forget it: the write checks, each time, that the engine pid is gone AND its
port is closed. These tests use stand-ins for the engine (a process, a listening socket) and a recording ``psql``; no
Postgres and no jar.
"""
from __future__ import annotations

import socket
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests import _engine_substrate as es
from tests._child_process import popen_in_group

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups and a shell psql stand-in")


def _listening_child() -> tuple[subprocess.Popen, int]:
    """A child process that listens on a free port, as the engine does, and the port."""
    code = (
        "import socket, sys, time\n"
        "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(8)\n"
        "print(s.getsockname()[1], flush=True)\n"
        "time.sleep(120)\n"
    )
    proc = popen_in_group([sys.executable, "-c", code], popen=subprocess.Popen, stdout=subprocess.PIPE, text=True)
    port = int(proc.stdout.readline())
    return proc, port


def _recording_psql(tmp_path: Path) -> tuple[Path, Path]:
    """A pg_bin whose psql records its stdin, so the test sees what would have been run."""
    bin_dir = tmp_path / "pg_bin"
    bin_dir.mkdir()
    record = tmp_path / "psql.in"
    psql = bin_dir / "psql"
    psql.write_text(f"#!/bin/sh\ncat > '{record}'\necho applied\n")
    psql.chmod(psql.stat().st_mode | stat.S_IEXEC)
    return bin_dir, record


def _state(proc: subprocess.Popen, port: int, bin_dir: Path) -> dict:
    return {"svc": proc, "svc_port": port, "pg_bin": bin_dir, "pg_port": 1, "pg_user": "u", "pg_dbname": "d"}


def test_a_live_engine_refuses_the_write(tmp_path: Path) -> None:
    proc, port = _listening_child()
    bin_dir, record = _recording_psql(tmp_path)
    try:
        assert "still alive" in (es.engine_is_stopped(_state(proc, port, bin_dir)) or "")
        with pytest.raises(RuntimeError, match="refusing to write.*still alive"):
            es.apply_on_stopped_substrate(_state(proc, port, bin_dir), "DELETE FROM nexus.data_moves")
        assert not record.exists(), "a refused write reached psql"
    finally:
        es.stop_group(proc, grace_s=5)


def test_a_dead_engine_whose_port_still_answers_refuses_the_write(tmp_path: Path) -> None:
    holder, port = _listening_child()              # something else holds the port
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    bin_dir, record = _recording_psql(tmp_path)
    try:
        assert "still answers" in (es.engine_is_stopped(_state(gone, port, bin_dir)) or "")
        with pytest.raises(RuntimeError, match="refusing to write.*still answers"):
            es.apply_on_stopped_substrate(_state(gone, port, bin_dir), "DELETE FROM nexus.data_moves")
        assert not record.exists()
    finally:
        es.stop_group(holder, grace_s=5)


def test_stop_engine_proves_the_pid_gone_and_the_port_closed_and_then_the_write_runs(tmp_path: Path) -> None:
    proc, port = _listening_child()
    bin_dir, record = _recording_psql(tmp_path)
    state = _state(proc, port, bin_dir)
    assert es.engine_is_stopped(state) is not None, "non-vacuity: the stand-in engine is up before the stop"
    es.stop_engine(state)
    assert es.engine_is_stopped(state) is None
    assert es._port_closed(port)
    out = es.apply_on_stopped_substrate(state, "SELECT 1;")
    assert out == "applied"
    assert record.read_text() == "SELECT 1;"


def test_restart_refuses_a_running_engine(tmp_path: Path) -> None:
    proc, port = _listening_child()
    try:
        with pytest.raises(RuntimeError, match="still running"):
            es.restart_engine({"svc": proc, "svc_port": port})
    finally:
        es.stop_group(proc, grace_s=5)
