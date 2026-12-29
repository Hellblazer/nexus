# SPDX-License-Identifier: AGPL-3.0-or-later
"""Windows migration process ownership and recovery, including the spawn barrier."""
from __future__ import annotations

import io
import subprocess
import sys
from types import SimpleNamespace

import pytest

from nexus.daemon.service_registry import pid_running
from nexus.db.pg_upgrade import engine_smoke, prechecks, runner, start_fence
from nexus.db.pg_upgrade.state import MigrationStateError
from tests._module_seam import setattr_in


@pytest.mark.parametrize("assigned", [True, False])
def test_windows_spawn_waits_for_job_before_running_target(tmp_path, monkeypatch, assigned):
    events = []
    monkeypatch.setenv("PGHOSTADDR", "192.0.2.1")

    class Pipe(io.BytesIO):
        def write(self, data):
            events.append("go")
            return super().write(data)

    def launch(argv, **kwargs):
        assert argv[-1].endswith("pg_upgrade.exe")
        assert kwargs["env"]["PGHOSTADDR"] == "127.0.0.1"
        assert kwargs["stdin"] == subprocess.PIPE
        assert kwargs["creationflags"] & 0x200
        return SimpleNamespace(
            stdin=Pipe(), stdout=io.BytesIO(b"ok\n"), pid=111,
            poll=lambda: None, kill=lambda: events.append("kill"), wait=lambda **kw: 0,
        )

    def contain(proc):
        events.append("contain")
        return 222 if assigned else None

    monkeypatch.setattr(runner, "WINDOWS", True)
    monkeypatch.setattr(runner, "contain", contain)
    monkeypatch.setattr(runner, "release", lambda job: events.append(job))
    setattr_in(monkeypatch, runner, "subprocess.Popen", launch)
    kwargs = dict(cwd=tmp_path, password=None, timeout=5, log_path=tmp_path / "log")
    if assigned:
        assert runner.run_program([str(tmp_path / "pg_upgrade.exe")], **kwargs) == "ok"
        assert events == ["contain", "go", 222]
    else:
        with pytest.raises(runner.ProgramFailed, match="contain"):
            runner.run_program([str(tmp_path / "pg_upgrade.exe")], **kwargs)
        assert "go" not in events and "kill" in events


def test_engine_asks_for_graceful_stop_before_releasing_job(monkeypatch):
    events = []
    monkeypatch.setattr(engine_smoke, "request_graceful_stop", events.append)
    monkeypatch.setattr(engine_smoke, "release", lambda job: events.append(("release", job)))
    child = SimpleNamespace(pid=33, poll=lambda: 0 if "wait" in events else None,
                            wait=lambda timeout: events.append("wait"))
    engine_smoke._stop(child, 44)
    assert events == [33, "wait", ("release", 44)]


def test_windows_recovery_keeps_record_on_ambiguous_pid(tmp_path, monkeypatch):
    monkeypatch.setattr(start_fence, "WINDOWS", True)
    start_fence.record_job_process(tmp_path, 1001, tmp_path)
    monkeypatch.setattr(start_fence, "wait_for_exit", lambda pids, **kw: pids)
    with pytest.raises(MigrationStateError, match="1001"):
        start_fence.stop_job_processes(tmp_path)
    assert start_fence.job_processes_path(tmp_path).exists()
    monkeypatch.setattr(start_fence, "wait_for_exit", lambda pids, **kw: [])
    start_fence.stop_job_processes(tmp_path)
    assert not start_fence.job_processes_path(tmp_path).exists()


@pytest.mark.parametrize("image, arg", [("postgres.exe", "data"), ("other.exe", "data"),
                                        ("postgres.exe", "other"), ("postgres.exe", None)])
def test_windows_postmaster_requires_verified_image_and_data(tmp_path, monkeypatch, image, arg):
    data = tmp_path / "data"
    data.mkdir()
    (data / "postmaster.pid").write_text("101\n", encoding="ascii")
    api = SimpleNamespace(
        open_process=lambda pid: (123, 0), image_path=lambda h: image,
        command_line=lambda h: f'postgres -D "{tmp_path / arg}"' if arg else None, close=lambda h: None,
    )
    monkeypatch.setattr(start_fence, "WINDOWS", True)
    monkeypatch.setattr(start_fence, "pid_running", lambda pid: True)
    monkeypatch.setattr(start_fence.winproc_core, "ctypes_win_info_api", lambda: api)
    if image == "postgres.exe" and arg == "data":
        assert start_fence.live_server(data) == 101
    else:
        with pytest.raises(MigrationStateError, match="101"):
            start_fence.live_server(data)


@pytest.mark.skipif(sys.platform != "win32", reason="requires native Job Object containment")
def test_timeout_stops_launcher_and_its_child(tmp_path):
    child = tmp_path / "child"
    code = "import os,time; open('child','w').write(str(os.getpid())); time.sleep(120)"
    pids = []
    with pytest.raises(runner.ProgramFailed, match="did not finish"):
        runner.run_program([sys.executable, "-I", "-c", code], cwd=tmp_path, password=None, timeout=5,
                           log_path=tmp_path / "run.log", on_spawn=pids.append)
    assert not pid_running(pids[0])
    assert not pid_running(int(child.read_text(encoding="utf-8")))


@pytest.mark.parametrize("operation", ["smoke", "discard", "live"])
def test_junction_never_opened_as_data(tmp_path, operation):
    class Junction(type(tmp_path)):
        def is_junction(self):
            return True

    data = Junction(tmp_path / "data")
    data.mkdir()
    version = data / "PG_VERSION"
    version.write_text("19", encoding="ascii")
    with pytest.raises(RuntimeError, match="directory|junction"):
        if operation == "smoke":
            engine_smoke._require_major(data, 19)
        elif operation == "discard":
            start_fence._discard(data)
        else:
            start_fence.live_server(data)
    assert version.read_text(encoding="utf-8") == "19"


def test_windows_mount_reader_never_opens_proc(monkeypatch):
    setattr_in(monkeypatch, prechecks, "sys.platform", "win32")
    with pytest.raises(OSError, match="mount table"):
        prechecks.read_mountinfo()


def test_direct_windows_spawn_resolves_child_before_launcher(tmp_path, monkeypatch):
    resolved = str(tmp_path / "pg_ctl.exe")
    monkeypatch.setattr(runner, "WINDOWS", True)
    monkeypatch.setattr(runner, "argv_off_cwd", lambda argv: [resolved, *argv[1:]] if argv[0] == "pg_ctl" else argv)

    def launch(argv, **kwargs):
        assert argv[1:3] == ["-I", "-c"]  # isolated, with site initialization for install leases
        assert argv[-2:] == [resolved, "--version"]
        raise OSError("checked launch")

    setattr_in(monkeypatch, runner, "subprocess.Popen", launch)
    with pytest.raises(OSError, match="checked launch"):
        runner.spawn_program(["pg_ctl", "--version"], cwd=tmp_path, env={}, stdout=subprocess.PIPE)
