# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``Killed session starts`` row of ``nx doctor`` (nexus-fban1)."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from nexus.doctor_session_starts import check_killed_session_starts
from nexus.hooks import session_start_runs as runs_mod

LABEL = "Killed session starts"
DAY = 86400.0


@pytest.fixture
def config(tmp_path: Path, monkeypatch) -> Path:
    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(directory))
    return directory


def _marker(config: Path, *, age: float, source: str = "clear", session: str = "abcd1234-x", pid: int = 7) -> Path:
    return runs_mod.write_marker(config, session_id=session, source=source, claude_pid=pid, timeout_s=40,
                                 now=time.time() - age)


def _reported(config: Path, **kwargs) -> None:
    """A kill a later start has already reported: it is in the history."""
    path = _marker(config, **kwargs)
    runs = [r for r in runs_mod.killed_runs(config, now=time.time()) if r.path == path]
    assert len(runs_mod.claim(config, runs)) == 1


def _row():
    (row,) = check_killed_session_starts()
    assert row.label == LABEL
    return row


def test_no_kills_is_a_pass(config: Path) -> None:
    row = _row()
    assert (row.ok, row.warn, row.fix_suggestions) == (True, False, [])
    assert row.detail == "none in the last 7 days"


def test_a_running_start_is_not_a_kill(config: Path) -> None:
    _marker(config, age=5)
    assert _row().ok


def test_kills_of_the_last_week_warn_and_the_latest_is_named(config: Path) -> None:
    _reported(config, age=30 * DAY, pid=1, session="ancient0-x")
    _reported(config, age=2 * DAY, pid=2, source="resume", session="reported-x")
    unreported = _marker(config, age=3600, pid=3, source="startup", session="newest00-x")

    row = _row()
    assert (row.ok, row.warn, row.fatal) == (False, True, False)
    assert row.detail.startswith("2 in the last 7 days; latest startup, session newest00, ")
    assert row.fix_suggestions and str(config / "logs" / "hook.log") in row.fix_suggestions[0]
    assert unreported.exists(), "doctor changes nothing: the next session start still reports it"


def test_a_full_history_says_at_least(config: Path) -> None:
    for i in range(runs_mod.HISTORY_LIMIT + 3):
        _reported(config, age=3600 - i, pid=i + 1)
    assert _row().detail.startswith(f"at least {runs_mod.HISTORY_LIMIT} in the last 7 days; ")


def test_the_row_is_in_the_health_sweep(config: Path, tmp_path: Path, monkeypatch) -> None:
    from nexus.health import run_health_checks  # noqa: PLC0415

    monkeypatch.chdir(tmp_path)
    _reported(config, age=60)
    results, _local = run_health_checks()
    (row,) = [r for r in results if r.label == LABEL]
    assert row.warn and row.detail.startswith("1 in the last 7 days; ")
