# SPDX-License-Identifier: AGPL-3.0-or-later
"""`nx doctor --check-resources`: the orphan multiprocessing tracker row (8.8.0 shakedown).

The row printed a green check for any count under 100, so two leaked processes (ppid 1, six days old) read as
healthy. Any orphan is a warning that names the pids and the reap command; zero stays green; 1000 and up stays urgent.
"""
from __future__ import annotations

import subprocess

import pytest
from click.testing import CliRunner

from nexus.cli import main
from nexus.commands import doctor as doctor_cmd

_PS_HEADER = "  PID  PPID     ELAPSED COMMAND\n"


def _ps(rows: list[tuple[int, int, str, str]]) -> str:
    return _PS_HEADER + "".join(f"{pid:>5} {ppid:>5} {etime:>11} {cmd}\n" for pid, ppid, etime, cmd in rows)


_TRACKER = "/usr/bin/python3 -c from multiprocessing.resource_tracker import main;main(7)"
_SPAWN = "/usr/bin/python3 -c from multiprocessing.spawn import spawn_main; spawn_main(tracker_fd=9) --multiprocessing-fork"


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch):
    """`nx doctor --check-resources` with the semaphore probe healthy and `ps` replaced by canned output."""

    def go(ps_text: str):
        monkeypatch.setattr(doctor_cmd, "_probe_semaphore_namespace", lambda: (True, "POSIX named-semaphore namespace has headroom"))
        real = subprocess.check_output

        def check_output(argv, *a, **kw):
            if list(argv)[:1] == ["ps"] or (isinstance(argv, (list, tuple)) and "ps" in list(argv)[:3]):
                return ps_text
            return real(argv, *a, **kw)

        monkeypatch.setattr(subprocess, "check_output", check_output)
        return CliRunner().invoke(main, ["doctor", "--check-resources"])

    return go


def _row(output: str) -> list[str]:
    return [line for line in output.splitlines() if "orphan multiprocessing trackers" in line]


def test_two_old_orphans_are_a_warning_that_names_the_pids(run) -> None:
    result = run(_ps([
        (4101, 1, "6-02:11:09", _TRACKER),
        (4102, 1, "6-02:11:08", _SPAWN),
        (4200, 77, "6-00:00:01", _TRACKER),   # has a live parent: not an orphan
    ]))
    assert result.exit_code == 0, result.output
    rows = _row(result.output)
    assert len(rows) == 1, result.output
    row = rows[0]
    assert row.startswith("[!]"), row
    assert "[✓] orphan" not in result.output
    assert ": 2" in row
    assert "4101" in result.output and "4102" in result.output and "4200" not in result.output
    assert "sweep_orphan_resource_trackers" in result.output, "the reap command is printed"


def test_zero_orphans_stay_green(run) -> None:
    result = run(_ps([(4200, 77, "6-00:00:01", _TRACKER)]))
    assert result.exit_code == 0, result.output
    assert _row(result.output) == ["[✓] orphan multiprocessing trackers: 0"]


def test_a_tracker_younger_than_the_parse_floor_is_not_counted(run) -> None:
    """An in-flight worker whose parent has not attached yet (under 60 s) is not an orphan."""
    result = run(_ps([(4301, 1, "00:12", _TRACKER)]))
    assert _row(result.output) == ["[✓] orphan multiprocessing trackers: 0"]


def test_the_pid_list_is_capped_and_says_how_many_more(run) -> None:
    rows = [(5000 + i, 1, "2-00:00:00", _SPAWN) for i in range(13)]
    result = run(_ps(rows))
    row = _row(result.output)[0]
    assert row.startswith("[!]") and ": 13" in row
    listed = [pid for pid in range(5000, 5013) if str(pid) in result.output]
    assert len(listed) == 10 and listed == list(range(5000, 5010)), listed
    assert "+3 more" in result.output


def test_a_thousand_stays_urgent_and_names_the_reap_command(run) -> None:
    rows = [(10000 + i, 1, "2-00:00:00", _SPAWN) for i in range(1000)]
    result = run(_ps(rows))
    assert result.exit_code == 0
    assert "URGENT" in result.output and "sweep_orphan_resource_trackers" in result.output
    assert "+990 more" in result.output


def test_a_count_that_cannot_be_read_prints_no_orphan_row(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor_cmd, "_probe_semaphore_namespace", lambda: (True, "ok"))
    monkeypatch.setattr(doctor_cmd, "_orphan_tracker_pids", lambda **kw: None)
    result = CliRunner().invoke(main, ["doctor", "--check-resources"])
    assert result.exit_code == 0 and not _row(result.output)
