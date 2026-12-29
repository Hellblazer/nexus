# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Windows pg_ctl launcher owns every descendant until startup succeeds."""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from nexus.daemon.service_registry import pid_running, wait_for_exit
from nexus.db.pg_upgrade import private_server as ps, runner, source_check
from nexus.util import win_job
from tests._module_seam import setattr_in


@pytest.mark.parametrize("source", [False, True], ids=["private", "rollback"])
@pytest.mark.parametrize("outcome", ["ready", "refused", "timeout", "interrupt", "cannot_release"])
def test_job_closes_armed_until_pg_ctl_reports_ready(tmp_path, monkeypatch, source, outcome):
    events = []
    key = 4321

    def wait(timeout):
        if events[-1] == "close":
            events.append("reap")
            return 1
        events.append("wait")
        if outcome == "timeout":
            raise subprocess.TimeoutExpired("pg_ctl.exe", timeout)
        if outcome == "interrupt":
            raise KeyboardInterrupt
        return int(outcome == "refused")

    def spawn(argv, *, cwd, env, stdout):
        assert argv[-1] == "start" and argv[0].endswith("pg_ctl.exe")
        assert stdout == subprocess.DEVNULL
        assert not any(k.startswith("PG") for k in env)
        events.append("spawn")
        return SimpleNamespace(wait=wait), key

    def disarm(job):
        assert job == key
        events.append("disarm")
        return outcome != "cannot_release"

    def close(job):
        assert job == key
        events.append("close")
        return True

    setattr_in(monkeypatch, ps, "sys.platform", "win32")
    monkeypatch.setattr(runner, "spawn_program", spawn)
    monkeypatch.setattr(win_job, "clear_kill_on_close", disarm)
    monkeypatch.setattr(win_job, "close_job", close)
    monkeypatch.setenv("PGHOSTADDR", "192.0.2.1")
    bins = SimpleNamespace(pg_ctl=tmp_path / "pg_ctl.exe")

    def start():
        if source:
            return source_check._ctl(bins, tmp_path, "-w", "start")
        return ps.PrivateServer(bins, tmp_path, tmp_path)._ctl("-w", "start")

    if outcome in ("ready", "refused"):
        assert start().returncode == int(outcome == "refused")
    elif outcome == "interrupt":
        with pytest.raises(KeyboardInterrupt):
            start()
    else:
        with pytest.raises(source_check.SourceVerificationError if source else ps.PrivateServerError):
            start()

    assert events[:2] == ["spawn", "wait"]
    assert ("disarm" in events) == (outcome in ("ready", "cannot_release"))
    assert events.count("close") == 1
    assert events.index("close") > events.index("disarm" if "disarm" in events else "wait")
    if outcome in ("timeout", "interrupt"):
        assert events[-1] == "reap"


@pytest.mark.skipif(sys.platform != "win32", reason="requires native Job Objects")
def test_windows_timeout_kills_postmaster_before_it_can_publish_a_pid(tmp_path):
    # The would-be postmaster is still starting. pg_ctl status cannot see it.
    ready = tmp_path / "child"
    child = f"import os,time,pathlib; pathlib.Path({str(ready)!r}).write_text(str(os.getpid()), encoding='ascii'); time.sleep(60)"
    ctl = f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{child!r}]); time.sleep(60)"
    with pytest.raises(subprocess.TimeoutExpired):
        ps.windows_start([sys.executable, "-c", ctl], env=dict(os.environ), timeout=5)
    pid = int(ready.read_text(encoding="utf-8"))
    assert not wait_for_exit([pid], timeout_s=5)
    assert not pid_running(pid)
