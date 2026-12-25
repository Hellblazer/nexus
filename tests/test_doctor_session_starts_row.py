# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``Unfinished session starts`` row of ``nx doctor`` (nexus-fban1). Its place in the health sweep is held by
``test_doctor_setup_row.py``'s one real sweep."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from nexus.doctor_session_starts import check_unfinished_session_starts
from nexus.hooks import session_start_runs as runs_mod

LABEL = "Unfinished session starts"
REPO = Path(__file__).resolve().parents[1]
DAY = 86400.0


@pytest.fixture
def config(tmp_path: Path, monkeypatch) -> Path:
    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(directory))
    return directory


@pytest.fixture(scope="module")
def dead_pid() -> Iterator[int]:
    child = subprocess.Popen([sys.executable, "-c", "pass"])  # noqa: S603 -- this interpreter, a fixed script
    child.wait(timeout=60)
    yield child.pid  # *child* stays referenced: Windows gives a pid out again once its last handle is closed


@pytest.fixture
def marker(config: Path, dead_pid: int):
    def write(*, age: float = 60, source: str = "clear", session: str = "abcd1234-x", pid: int = 7,
              hook_pid: int | None = None) -> Path:
        return runs_mod.write_marker(config, session_id=session, source=source, claude_pid=pid, timeout_s=40,
                                     now=time.time() - age, hook_pid=dead_pid if hook_pid is None else hook_pid)

    return write


def _report(config: Path, path: Path) -> None:
    """Move one lost start to the history, as whoever reports it does."""
    runs = [r for r in runs_mod.unfinished_runs(config, now=time.time()) if r.path == path]
    assert len(runs_mod.claim(config, runs)) == 1


def _stamp(config: Path, error: str | None = None) -> None:
    """What a session start that takes part records."""
    watch = runs_mod.StartWatch.begin(
        session_id="s", source="startup", env={"CLAUDE_PLUGIN_ROOT": str(REPO / "conexus"), "CLAUDE_PID": "7"})
    watch.finish()
    assert runs_mod.last_start(config) is not None
    if error:
        (config / runs_mod.LAST_START_NAME).write_text(f'{{"at": {time.time()}, "error": "{error}"}}', encoding="utf-8")


def _row():
    (row,) = check_unfinished_session_starts()
    assert row.label == LABEL
    return row


def test_a_detector_that_never_ran_says_so(config: Path) -> None:
    row = _row()
    assert (row.ok, row.warn, row.fix_suggestions) == (True, False, [])
    assert row.detail == "no session start recorded"


def test_no_lost_start_is_a_pass_that_names_the_last_start(config: Path) -> None:
    _stamp(config)
    row = _row()
    assert (row.ok, row.warn) == (True, False)
    assert row.detail.startswith("none in the last 7 days; last session start recorded 2")


def test_a_running_start_is_not_lost(config: Path, marker) -> None:
    _stamp(config)
    marker(age=10 * DAY, hook_pid=os.getpid())
    assert _row().ok


def test_the_lost_starts_of_the_last_week_warn_and_the_latest_is_named(config: Path, marker) -> None:
    _report(config, marker(age=30 * DAY, pid=1, session="ancient0-x"))
    _report(config, marker(age=2 * DAY, pid=2, source="resume", session="reported-x"))
    unreported = marker(age=3600, pid=3, source="startup", session="newest00-x")

    row = _row()
    assert (row.ok, row.warn, row.fatal) == (False, True, False)
    assert row.detail.startswith("2 in the last 7 days; latest startup, session newest00, ")
    assert row.fix_suggestions and str(config / "logs" / "hook.log") in row.fix_suggestions[0]
    assert unreported.exists(), "doctor changes nothing: the next prompt or start still reports it"


def test_a_full_history_says_at_least(config: Path, marker) -> None:
    for i in range(runs_mod.HISTORY_LIMIT + 3):
        _report(config, marker(age=3600 - i, pid=i + 1))
    assert _row().detail.startswith(f"at least {runs_mod.HISTORY_LIMIT} in the last 7 days; ")


def test_a_start_that_could_not_write_its_marker_warns(config: Path) -> None:
    _stamp(config, error="PermissionError: denied")
    row = _row()
    assert (row.ok, row.warn) == (False, True)
    assert "could not write its marker" in row.detail and "PermissionError: denied" in row.detail


@pytest.mark.parametrize("name", [runs_mod.RUNS_DIR_NAME, f"{runs_mod.RUNS_DIR_NAME}/{runs_mod.HISTORY_DIR_NAME}"])
def test_markers_that_cannot_be_read_warn(config: Path, name: str) -> None:
    path = config / name
    path.parent.mkdir(exist_ok=True)
    path.write_text("a file where a directory goes", encoding="utf-8")
    row = _row()
    assert (row.ok, row.warn) == (False, True)
    assert row.detail.startswith(f"cannot read {path}: ")
