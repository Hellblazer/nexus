# SPDX-License-Identifier: AGPL-3.0-or-later
"""The client-side holder check (RDR-253 "A holder that no longer exists"): a registry file naming the holder's pid
with the holder's startedAt, then a pid probe whose OS start time is compared with the binding's proc_start, both as
UTC instants to the second. Tenant-free: the machine is a FakeProcesses table except for the one test of the real
``ps`` probe."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from nexus.identity import holder as holder_mod
from nexus.identity.holder import (
    GONE, OTHER_HOST, RUNNING, UNKNOWN, check_holder, holder_process, normalise_instant, os_start_time,
    read_registry_entry, probe_registry_entry, REGISTRY_ABSENT, REGISTRY_UNREADABLE,
)
from tests.identity.fakes import HOST, FakeProcesses, ps_style

T0 = "2026-11-17T08:00:00Z"


def _holder(pid: int = 500, started_at: int = 500_000, proc_start: str | None = T0, host: str = HOST) -> dict:
    return {"host": host, "pid": pid, "started_at": started_at, "proc_start": proc_start}


@pytest.fixture
def procs(tmp_path: Path) -> FakeProcesses:
    return FakeProcesses(tmp_path / "sessions")


def test_a_running_holder_with_a_matching_start_is_not_gone(procs: FakeProcesses) -> None:
    procs.start(500, T0, started_at=500_000)
    assert check_holder(_holder(), procs=procs).state == RUNNING


def test_no_registry_file_and_no_process_is_gone(procs: FakeProcesses) -> None:
    """The process exited cleanly, or the machine rebooted (--revive: no registry files at all, no processes)."""
    verdict = check_holder(_holder(), procs=procs)
    assert verdict.state == GONE and "no registry file" in verdict.reason and "not running" in verdict.reason


def test_a_running_process_with_no_registry_file_is_unknown_not_gone(procs: FakeProcesses) -> None:
    """A registry file can be missing for a moment (a torn rewrite, a temp cleanup): the file alone never records a live
    session gone, and an unleased holder has no engine backstop (nexus-hczdo.2.1)."""
    procs.start(500, T0, started_at=500_000, registry=False)
    assert check_holder(_holder(), procs=procs).state == UNKNOWN
    assert check_holder(_holder(proc_start=None), procs=procs).state == UNKNOWN, "no recorded start time to compare"
    procs.os_start_unreadable = {500}
    assert check_holder(_holder(), procs=procs).state == UNKNOWN, "the start time cannot be read here"


def test_a_reused_pid_with_no_registry_file_is_gone(procs: FakeProcesses) -> None:
    procs.start(500, "2026-11-17T09:30:00Z", started_at=900_000, registry=False)
    verdict = check_holder(_holder(proc_start=T0), procs=procs)
    assert verdict.state == GONE and "reused" in verdict.reason


def test_an_unreadable_registry_file_is_unknown_whatever_the_process_says(procs: FakeProcesses,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """A torn (non-JSON) rewrite, a permission error and another pid's content all say nothing about the process: UNKNOWN,
    for a running pid and for a pid that is not running alike."""
    path = procs.sessions_dir / "500.json"
    for body in ("{\"pid\": 500, \"startedAt\":", "[1, 2]", "{\"pid\": 501, \"startedAt\": 500000}", ""):
        path.write_text(body, encoding="utf-8")
        procs.procs[500] = T0
        assert check_holder(_holder(), procs=procs).state == UNKNOWN, body
        del procs.procs[500]
        assert check_holder(_holder(), procs=procs).state == UNKNOWN, body
    path.write_text("{}", encoding="utf-8")
    real = Path.read_text

    def deny(self: Path, *a: object, **k: object) -> str:
        if self == path:
            raise PermissionError(13, "Permission denied")
        return real(self, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", deny)
    procs.procs[500] = T0
    verdict = check_holder(_holder(), procs=procs)
    assert verdict.state == UNKNOWN and "cannot be read" in verdict.reason
    assert probe_registry_entry(500, procs.sessions_dir) == (None, REGISTRY_UNREADABLE)
    assert probe_registry_entry(501, procs.sessions_dir) == (None, REGISTRY_ABSENT)


def test_a_present_file_without_an_integer_started_at_is_unknown_not_a_restart(procs: FakeProcesses) -> None:
    """A schema drift or a torn write that leaves ``{}`` must not read as "now has startedAt None, restarted": the holder is
    unknown while its pid runs, and a file with a different INTEGER startedAt is still the restart signal."""
    path = procs.sessions_dir / "500.json"
    procs.procs[500] = T0
    for body in ("{}", '{"pid": 500, "sessionId": "x"}', '{"pid": 500, "startedAt": "500000"}', '{"pid": 500, "startedAt": null}'):
        path.write_text(body, encoding="utf-8")
        assert check_holder(_holder(), procs=procs).state == UNKNOWN, body
        assert probe_registry_entry(500, procs.sessions_dir) == (None, REGISTRY_UNREADABLE), body
    path.write_text('{"pid": 500, "startedAt": 777000}', encoding="utf-8")
    verdict = check_holder(_holder(started_at=500_000), procs=procs)
    assert verdict.state == GONE and "restarted" in verdict.reason


def test_a_crashed_holder_leaves_its_file_and_is_still_gone(procs: FakeProcesses) -> None:
    """A crashed process leaves its registry file behind; the pid probe, not file presence, decides."""
    procs.start(500, T0, started_at=500_000)
    procs.stop(500, keep_registry=True)
    assert (procs.sessions_dir / "500.json").exists()
    verdict = check_holder(_holder(), procs=procs)
    assert verdict.state == GONE and "not running" in verdict.reason


def test_a_pid_reused_after_a_crash_with_a_different_start_time_is_gone(procs: FakeProcesses) -> None:
    """The holder crashed; another process took pid 500 and Claude wrote a registry file for it with the SAME
    startedAt by coincidence of nothing: the binding's proc_start is what tells them apart."""
    procs.start(500, "2026-11-17T09:30:00Z", started_at=500_000)
    verdict = check_holder(_holder(proc_start=T0), procs=procs)
    assert verdict.state == GONE and "reused" in verdict.reason


def test_an_in_place_restart_changes_started_at_and_is_gone(procs: FakeProcesses) -> None:
    """/restart keeps the pid and the OS start time and writes a new startedAt (253-research-10 (1))."""
    procs.start(500, T0, started_at=777_000)
    verdict = check_holder(_holder(started_at=500_000), procs=procs)
    assert verdict.state == GONE and "restarted" in verdict.reason


@pytest.mark.skipif(os.name != "posix", reason="the POSIX ps probe: argv_off_cwd finds no ps on Windows")
def test_ps_is_run_under_utc_so_a_local_zone_never_reaches_the_comparison(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``ps`` stand-in that prints local time (Pacific, 8 hours behind) unless the probe's environment says
    ``TZ=UTC``: the probe must say it, and the instant it returns is the UTC one. Without the variable this reads
    ``2026-11-17T00:00:00Z`` and finds every holder gone."""
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    seen: list[dict] = []

    class _Done:
        def __init__(self, out: str) -> None:
            self.stdout = out

    def fake_ps(argv, *, timeout, env, **kw):
        seen.append(env)
        local = env.get("TZ") != "UTC"
        return _Done("Tue Nov 17 00:00:00 2026\n" if local else ps_style(T0) + "\n")

    assert os_start_time(500, platform="darwin", run=fake_ps) == T0
    assert seen[0]["TZ"] == "UTC" and seen[0]["LC_ALL"] == "C"


def test_the_real_ps_probe_reads_this_process_in_utc_under_any_local_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    """A real ``ps`` against the test's own pid: ``os_start_time`` forces TZ=UTC, so the answer is the same
    instant in any zone, and equals the process start time Python computes from the OS."""
    if os.name != "posix":
        pytest.skip("ps")
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    tokyo = os_start_time(os.getpid())
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    la = os_start_time(os.getpid())
    assert tokyo is not None and tokyo == la
    utc_ps = subprocess.run(["ps", "-o", "lstart=", "-p", str(os.getpid())], capture_output=True, text=True,
                            env={**os.environ, "TZ": "UTC", "LC_ALL": "C"}).stdout
    assert tokyo == normalise_instant(utc_ps)


def test_a_start_time_that_cannot_be_read_is_unknown_never_gone(procs: FakeProcesses) -> None:
    procs.start(500, T0, started_at=500_000)
    procs.os_start = lambda pid: None  # type: ignore[method-assign]
    assert check_holder(_holder(), procs=procs).state == UNKNOWN


def test_windows_reads_the_process_creation_time_as_a_fixed_utc_instant() -> None:
    """No ps on Windows: the start time is the process creation FILETIME, floored to the second, the same instant on
    every call (``process_age_seconds`` moves; this does not), so the pending file, ``proc_start`` and the in-place
    ``/restart`` rebind work there."""
    unix = 1_794_902_400 + 0.7                         # 2026-11-17T08:00:00Z plus a fraction
    filetime = int((unix + 11_644_473_600) * 10_000_000)

    class _Api:
        def open_process(self, pid): return (7, 0) if pid == 1234 else (None, 5)
        def close(self, handle): pass
        def creation_filetime(self, handle): return filetime

    assert os_start_time(1234, platform="win32", win_api=_Api()) == T0
    assert os_start_time(1234, platform="win32", win_api=_Api()) == T0
    assert os_start_time(999, platform="win32", win_api=_Api()) is None


def test_a_holder_of_another_claude_config_dir_is_judged_by_the_pid_probe_and_start_time_alone(
        procs: FakeProcesses, tmp_path: Path) -> None:
    """A Claude under another CLAUDE_CONFIG_DIR writes its registry file somewhere this reader does not look. With an
    identity directory the registry is consulted only for a holder whose token file names THIS directory; any other
    holder (another directory recorded, or no token file) is judged by the two legs that need no directory: a dead pid
    or a reused one is gone, anything else is unknown, never gone."""
    from nexus.identity.token_file import TokenFile, token_path, write_token_file

    d = tmp_path / "identity"

    def token(registry_dir):
        write_token_file(token_path(d, 500, 500_000), TokenFile(
            identity="i1", generation=1, token=None, expires_at=None, session_id="s", pid=500, started_at=500_000,
            proc_start=T0, host=HOST, registry_dir=registry_dir))

    other = str(tmp_path / "other-profile" / "sessions")
    procs.start(500, T0, started_at=500_000, registry=False)                  # running, its file is in another profile
    assert check_holder(_holder(), procs=procs, identity_dir=d).state == UNKNOWN              # no token file
    token(other)
    assert check_holder(_holder(), procs=procs, identity_dir=d).state == UNKNOWN              # another profile's
    procs.procs[500] = "2026-11-17T09:30:00Z"                                                  # the pid was reused
    assert check_holder(_holder(), procs=procs, identity_dir=d).state == GONE
    procs.stop(500)                                                                            # dead: gone, whatever the dir
    assert check_holder(_holder(), procs=procs, identity_dir=d).state == GONE
    token(str(procs.sessions_dir))
    assert check_holder(_holder(), procs=procs, identity_dir=d).state == GONE                 # this reader's own: registry legs


def test_a_stale_same_pid_file_in_this_readers_dir_does_not_vouch_for_a_holder_of_another_dir(
        procs: FakeProcesses, tmp_path: Path) -> None:
    """The holder's token file names another profile. A leftover registry file with the same pid (another process, long
    gone) sits in THIS reader's directory with the holder's startedAt: reading it would call the holder alive or dead
    by the leftover's say. The gate applies before the registry is read, so only the pid probe speaks."""
    from nexus.identity.token_file import TokenFile, token_path, write_token_file

    d = tmp_path / "identity"
    write_token_file(token_path(d, 500, 500_000), TokenFile(
        identity="i1", generation=1, token=None, expires_at=None, session_id="s", pid=500, started_at=500_000,
        proc_start=T0, host=HOST, registry_dir=str(tmp_path / "other-profile" / "sessions")))
    procs.write_registry(500, 500_000, T0)                  # the leftover: same pid, same startedAt, in this directory
    procs.procs[500] = T0                                   # and the pid is running (the other profile's holder)
    assert check_holder(_holder(), procs=procs, identity_dir=d).state == UNKNOWN
    procs.stop(500)                                         # the leftover's file is still there; the holder is dead
    assert check_holder(_holder(), procs=procs, identity_dir=d).state == GONE
    # without the gate (no identity directory) the file is believed, as before
    procs.procs[500] = T0
    assert check_holder(_holder(), procs=procs).state == RUNNING


def test_a_holder_on_another_host_is_judged_by_its_lease_alone(procs: FakeProcesses) -> None:
    verdict = check_holder(_holder(host="elsewhere"), procs=procs)
    assert verdict.state == OTHER_HOST


def test_a_binding_with_no_start_time_is_running_when_the_pid_is(procs: FakeProcesses) -> None:
    procs.start(500, T0, started_at=500_000)
    assert check_holder(_holder(proc_start=None), procs=procs).state == RUNNING


def test_holder_process_is_the_four_fields_the_engine_compares() -> None:
    held = _holder() | {"session_id": "s", "pane": "p"}
    assert holder_process(held) == {"host": HOST, "pid": 500, "started_at": 500_000, "proc_start": T0}


def test_normalise_instant_reads_ps_and_iso_forms() -> None:
    assert normalise_instant(ps_style(T0)) == T0
    assert normalise_instant("Fri Nov  3 05:06:07 2026") == "2026-11-03T05:06:07Z"  # padded day, as ps prints it
    assert normalise_instant("2026-11-17T08:00:00Z") == T0
    assert normalise_instant("2026-11-17T00:00:00-08:00") == T0
    assert normalise_instant("") is None and normalise_instant(None) is None and normalise_instant("not a time") is None


def test_the_one_liveness_probe_is_pid_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default ProcessTable answers liveness through service_registry.pid_alive and nothing else."""
    seen: list[int] = []
    import nexus.daemon.service_registry as reg

    monkeypatch.setattr(reg, "pid_alive", lambda pid, **kw: seen.append(pid) or True)
    assert holder_mod.Processes(sessions_dir=Path("/nonexistent"), host=HOST).alive(321) is True
    assert seen == [321]
