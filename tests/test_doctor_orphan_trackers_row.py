# SPDX-License-Identifier: AGPL-3.0-or-later
"""`nx doctor --check-resources`: the orphan multiprocessing tracker row (8.8.0 shakedown).

The row printed a green check for any count under 100, so two leaked processes (ppid 1, six days old) read as healthy.
Any orphan is a warning that names the owner, the pids and a `kill -TERM` for them; zero stays green; 1000 and up stays
urgent. The census is the caller's own processes: another user's pid is neither counted nor named, and no row prints a
pattern-matching kill.
"""
from __future__ import annotations

import subprocess

import pytest
from click.testing import CliRunner

from nexus.cli import main
from nexus import orphan_trackers
from nexus.commands import doctor as doctor_cmd
from nexus.daemon import service_registry
from nexus.util import nx_argv

_PS_HEADER = "  PID  PPID   UID     ELAPSED COMMAND\n"
# The canned `ps` rows are POSIX output, so the caller's uid is pinned rather than read: on Windows the identity is a
# SID, not a number, and the census there returns before any `ps` (see the last test).
_ME = 501
_OTHER = _ME + 1


@pytest.fixture(autouse=True)
def _posix_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    """The census runs its POSIX branch as uid `_ME` on every host, Windows included (where `argv_off_cwd` would
    otherwise resolve `ps` on PATH and, finding none, end the census)."""
    monkeypatch.setattr(service_registry, "service_identity", lambda *a, **kw: str(_ME))
    monkeypatch.setattr(nx_argv, "argv_off_cwd", lambda argv, **kw: list(argv))
    real = orphan_trackers.orphan_tracker_pids
    monkeypatch.setattr(orphan_trackers, "orphan_tracker_pids", lambda *, platform=None: real(platform=platform or "linux"))


def _ps(rows: list[tuple]) -> str:
    """Rows are (pid, ppid, etime, command) of the caller's, or (pid, ppid, etime, command, uid)."""
    out = _PS_HEADER
    for row in rows:
        pid, ppid, etime, cmd, *uid = row
        out += f"{pid:>5} {ppid:>5} {(uid[0] if uid else _ME):>5} {etime:>11} {cmd}\n"
    return out


_TRACKER = "/usr/bin/python3 -c from multiprocessing.resource_tracker import main;main(7)"
_SPAWN = "/usr/bin/python3 -c from multiprocessing.spawn import spawn_main; spawn_main(tracker_fd=9) --multiprocessing-fork"


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch):
    """`nx doctor --check-resources` with `ps` replaced by canned output; the SemLock probe says `probe`."""

    def go(ps_text: str, probe: tuple[bool, str] = (True, "POSIX named-semaphore namespace has headroom")):
        monkeypatch.setattr(doctor_cmd, "_probe_semaphore_namespace", lambda: probe)
        real = subprocess.check_output

        def check_output(argv, *a, **kw):
            if isinstance(argv, (list, tuple)) and "ps" in list(argv)[:3]:
                return ps_text
            return real(argv, *a, **kw)

        monkeypatch.setattr(subprocess, "check_output", check_output)
        return CliRunner().invoke(main, ["doctor", "--check-resources"])

    return go


def _row(output: str) -> list[str]:
    return [line for line in output.splitlines() if "orphan multiprocessing trackers" in line]


def _no_pattern_kill(output: str) -> None:
    for banned in ("xargs kill", "awk", "pkill", "killall", "sweep_orphan_resource_trackers", "grep 'chroma"):
        assert banned not in output, f"{banned!r} in:\n{output}"


def test_two_old_orphans_are_a_warning_that_names_the_owner_the_pids_and_a_kill(run) -> None:
    result = run(_ps([
        (4101, 1, "6-02:11:09", _TRACKER),
        (4102, 1, "6-02:11:08", _SPAWN),
        (4200, 77, "6-00:00:01", _TRACKER),   # has a live parent: not an orphan
    ]))
    assert result.exit_code == 0, result.output
    rows = _row(result.output)
    assert len(rows) == 1, result.output
    assert rows[0].startswith("[!]") and ": 2" in rows[0], rows[0]
    assert "[✓] orphan" not in result.output
    assert "owner" in rows[0]
    assert "4101" in result.output and "4102" in result.output and "4200" not in result.output
    assert "kill -TERM 4101 4102" in result.output, "a copy-ready command for the listed pids"
    _no_pattern_kill(result.output)


def test_another_users_orphan_is_not_counted_or_named(run) -> None:
    result = run(_ps([
        (4101, 1, "6-02:11:09", _TRACKER),
        (4900, 1, "6-02:11:09", _TRACKER, _OTHER),
        (4901, 1, "6-02:11:08", _SPAWN, 0),
    ]))
    assert ": 1" in _row(result.output)[0]
    assert "4101" in result.output and "4900" not in result.output and "4901" not in result.output
    assert "kill -TERM 4101" in result.output


def test_only_another_users_orphans_read_as_none(run) -> None:
    result = run(_ps([(4900, 1, "6-02:11:09", _TRACKER, _OTHER)]))
    assert _row(result.output) == ["[✓] orphan multiprocessing trackers: 0"]
    assert "kill" not in result.output


def test_zero_orphans_stay_green(run) -> None:
    result = run(_ps([(4200, 77, "6-00:00:01", _TRACKER)]))
    assert result.exit_code == 0, result.output
    assert _row(result.output) == ["[✓] orphan multiprocessing trackers: 0"]


def test_a_tracker_younger_than_the_parse_floor_is_not_counted(run) -> None:
    """An in-flight worker whose parent has not attached yet (under 60 s) is not an orphan."""
    result = run(_ps([(4301, 1, "00:12", _TRACKER)]))
    assert _row(result.output) == ["[✓] orphan multiprocessing trackers: 0"]


def test_the_pid_list_and_the_kill_are_capped_at_ten(run) -> None:
    result = run(_ps([(5000 + i, 1, "2-00:00:00", _SPAWN) for i in range(13)]))
    row = _row(result.output)[0]
    assert row.startswith("[!]") and ": 13" in row
    listed = [pid for pid in range(5000, 5013) if str(pid) in result.output]
    assert listed == list(range(5000, 5010)), listed
    assert "+3 more" in result.output
    assert "kill -TERM " + " ".join(str(p) for p in range(5000, 5010)) in result.output
    _no_pattern_kill(result.output)


def test_a_thousand_stays_urgent(run) -> None:
    result = run(_ps([(10000 + i, 1, "2-00:00:00", _SPAWN) for i in range(1000)]))
    assert result.exit_code == 0
    assert "URGENT" in result.output and "+990 more" in result.output
    assert "kill -TERM 10000 10001" in result.output
    _no_pattern_kill(result.output)


def test_a_failed_semlock_probe_names_the_pids_and_prints_no_pattern_kill(run) -> None:
    result = run(
        _ps([(4101, 1, "6-02:11:09", _TRACKER)]),
        probe=(False, "[Errno 28] No space left on device"),
    )
    assert result.exit_code == 2, result.output
    assert "4101" in result.output and "kill -TERM 4101" in result.output
    _no_pattern_kill(result.output)


def test_the_census_asks_for_the_uid_column(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    real = subprocess.check_output

    def check_output(argv, *a, **kw):
        if isinstance(argv, (list, tuple)) and "ps" in list(argv)[:3]:
            seen.append(list(argv))
            return _PS_HEADER
        return real(argv, *a, **kw)

    monkeypatch.setattr(subprocess, "check_output", check_output)
    assert doctor_cmd._orphan_tracker_pids(platform="linux") == []
    assert seen and "pid,ppid,uid,etime,command" in seen[0]


def test_a_count_that_cannot_be_read_prints_no_orphan_row(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor_cmd, "_probe_semaphore_namespace", lambda: (True, "ok"))
    monkeypatch.setattr(doctor_cmd, "_orphan_tracker_pids", lambda **kw: None)
    result = CliRunner().invoke(main, ["doctor", "--check-resources"])
    assert result.exit_code == 0 and not _row(result.output)


def test_windows_has_no_census_and_runs_no_ps(monkeypatch: pytest.MonkeyPatch) -> None:
    def check_output(argv, *a, **kw):
        raise AssertionError(f"ran {argv!r} on Windows")

    monkeypatch.setattr(subprocess, "check_output", check_output)
    assert doctor_cmd._orphan_tracker_pids(platform="win32") is None
