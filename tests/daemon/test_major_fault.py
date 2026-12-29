# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test the crash barriers independently from the PG migration job."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexus.daemon.service_registry import pid_running
from nexus.util.process_group import group_member_pids, safe_killpg_group
from tests import _child_process
from tests._child_process import group_alive
from tests.daemon._major_fault import (
    _copy_worker, _freeze, _group_states, _is_pg_upgrade_copy, at_boundary, copy_started, crash_at,
)


def test_copy_barrier_requires_a_large_relation_in_the_new_cluster(
    tmp_path: Path,
) -> None:
    source = tmp_path / "postgres/base/16384"
    target = tmp_path / "postgres.next/base/16384"
    for directory in (source, target):
        directory.mkdir(parents=True)
    with (source / "16385").open("wb") as relation:
        relation.truncate(32 << 20)
    (target / "16385").touch()
    assert not copy_started(tmp_path)
    with (target / "16385").open("wb") as relation:
        relation.truncate(32 << 20)
    assert copy_started(tmp_path)


def test_barrier_holds_child_until_commit_then_crashes(tmp_path: Path) -> None:
    marker = tmp_path / "marker"
    script = """
import sys
from pathlib import Path
from tests.daemon._major_fault import barrier
barrier(Path(sys.argv[1]))
raise AssertionError("resumed past barrier")
"""
    seen = []
    crash_at(
        [sys.executable, "-c", script, str(marker)],
        dict(os.environ),
        marker,
        lambda: seen.append(marker.read_text(encoding="utf-8")),
        timeout=10,
    )
    assert len(seen) == 1 and int(seen[0]) > 1


def test_child_exit_is_not_a_crash(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="barrier"):
        crash_at(
            [sys.executable, "-c", "pass"],
            dict(os.environ),
            tmp_path / "marker",
            lambda: None,
            timeout=5,
        )


def test_resume_evidence_captures_groups_received_by_engine(tmp_path: Path) -> None:
    from tests.daemon import _major_fault  # noqa: PLC0415

    marker = tmp_path / "live.json"
    result = SimpleNamespace(omitted=["omitted-model"])
    engine = SimpleNamespace(check_engine=lambda *a, **kw: result)
    original = engine.check_engine

    def live(major, *, config_dir, expected_version):
        assert (major, config_dir, expected_version) == (19, tmp_path, "1.0.4")
        return engine.check_engine(1234, sql_groups={"recorded-model"})

    engine.smoke_live = live
    observe = _major_fault.observe_live(engine, "resume", marker)
    assert observe(19, config_dir=tmp_path, expected_version="1.0.4") is result
    assert engine.check_engine is original
    assert json.loads(marker.read_text(encoding="utf-8")) == {"provided": ["recorded-model"], "omitted": ["omitted-model"]}


def test_copy_barrier_handles_a_catalog_file_removed_after_listing(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "postgres.next/base/1"
    target.mkdir(parents=True)
    relation = target / "24576"
    with relation.open("wb") as stream:
        stream.truncate(20 << 20)
    original = Path.glob

    def entries(directory, pattern):
        if directory == target.parent and pattern == "*/*":
            return iter([target / "2187", relation])
        return original(directory, pattern)

    monkeypatch.setattr(Path, "glob", entries)
    assert copy_started(tmp_path)


def test_the_reverse_barrier_stops_before_the_17_data_goes_back() -> None:
    forward = ("retire_data", "promote_data", "retire_tree", "promote_tree")
    undone = ("undo_promote_tree", "undo_retire_tree", "undo_promote_data", "undo_retire_data")
    writes = [("rolling_back", forward + undone[:count]) for count in range(len(undone) + 1)]

    stops = [renames for phase, renames in writes if at_boundary("reverse", phase, renames)]

    assert stops == [forward + undone]  # the intent for the last move: the data slot is empty
    assert not at_boundary("reverse", "swapping", forward)
    assert at_boundary("between", "swapping", forward[:2])
    assert not at_boundary("between", "rolling_back", forward[:2])


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX fault cell")
def test_the_live_copy_barrier_leaves_pg_upgrade_running_and_recorded(tmp_path: Path) -> None:
    """The job dies while its pg_upgrade lives on, with the job's own record naming it."""
    program = tmp_path / "pg_upgrade"
    program.write_text("#!/bin/sh\nexec sleep 120\n", encoding="utf-8")
    program.chmod(0o755)
    relation = tmp_path / "postgres.next/base/16384/16385"
    relation.parent.mkdir(parents=True)
    with relation.open("wb") as stream:
        stream.truncate(32 << 20)
    marker = tmp_path / "marker"
    script = """
import os
import subprocess
import sys
from pathlib import Path

from nexus.db.pg_upgrade import runner, start_fence
from tests.daemon._major_fault import _hold_copy

root, marker = Path(sys.argv[1]), Path(sys.argv[2])
_hold_copy(root, marker)
child, _ = runner.spawn_program(
    [str(root / "pg_upgrade"), "--copy"], cwd=root, env=dict(os.environ), stdout=subprocess.DEVNULL,
)
start_fence.record_job_process(root, child.pid, root)
raise AssertionError("resumed past barrier")
"""
    record = tmp_path / "service/pg-major-job-processes.json"
    seen: list[int] = []

    def checkpoint() -> None:
        row, = json.loads(record.read_text(encoding="utf-8"))
        seen.append(row["pid"])

    try:
        crash_at(
            [sys.executable, "-c", script, str(tmp_path), str(marker)],
            dict(os.environ), marker, checkpoint, timeout=30,
        )
        assert pid_running(seen[0])
        state = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(seen[0])], capture_output=True, text=True, check=True, timeout=30, encoding="utf-8"
        ).stdout.strip()
        assert state.startswith("T"), state  # frozen: it cannot finish before the recovery looks
    finally:
        if seen and pid_running(seen[0]):
            safe_killpg_group(seen[0])


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX fault cell")
def test_a_worker_the_first_stop_missed_is_stopped_by_a_later_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """On macOS a group SIGSTOP can miss a child that is still exec'ing. Stood in for by a first stop that reaches
    the leader only."""
    sent: list[int] = []
    real = _child_process.signal_group

    def first_misses(proc: subprocess.Popen, sig: int) -> None:
        sent.append(sig)
        os.kill(proc.pid, sig) if len(sent) == 1 else real(proc, sig)

    monkeypatch.setattr(_child_process, "signal_group", first_misses)
    child = subprocess.Popen(
        ["sh", "-c", "sleep 60 & echo forked; wait"], stdout=subprocess.PIPE, start_new_session=True,
    )
    try:
        assert child.stdout is not None
        child.stdout.readline()

        assert _freeze(child)

        states = _group_states(child.pid)
        assert len(sent) > 1 and len(states) == 2 and all(state.startswith("T") for state in states), states
    finally:
        safe_killpg_group(child.pid)  # this test's own group
        child.wait(timeout=10)
        if child.stdout is not None:
            child.stdout.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX fault cell")
def test_the_interrupted_copy_barrier_leaves_the_group_named_and_a_worker_alive(tmp_path: Path) -> None:
    """The leader dies, a frozen worker of its group does not: the job's record still names the group, which is what
    the harness checks after the recovery."""
    program = tmp_path / "pg_upgrade"
    program.write_text("#!/bin/sh\nsleep 120 &\necho forked\nwait\n", encoding="utf-8")
    program.chmod(0o755)
    relation = tmp_path / "postgres.next/base/16384/16385"
    relation.parent.mkdir(parents=True)
    with relation.open("wb") as stream:
        stream.truncate(32 << 20)
    marker = tmp_path / "marker"
    script = """
import os
import subprocess
import sys
from pathlib import Path

from nexus.db.pg_upgrade import runner, start_fence
from tests.daemon._major_fault import _interrupt_copy

root, marker = Path(sys.argv[1]), Path(sys.argv[2])
_interrupt_copy(root, marker)
child, _ = runner.spawn_program(
    [str(root / "pg_upgrade"), "--copy"], cwd=root, env=dict(os.environ), stdout=subprocess.PIPE,
)
child.stdout.readline()  # the worker is forked
start_fence.record_job_process(root, child.pid, root)
raise AssertionError("resumed past barrier")
"""
    record = tmp_path / "service/pg-major-job-processes.json"
    seen: list[int] = []

    def checkpoint() -> None:
        row, = json.loads(record.read_text(encoding="utf-8"))
        seen.append(row["pid"])

    try:
        crash_at(
            [sys.executable, "-c", script, str(tmp_path), str(marker)],
            dict(os.environ), marker, checkpoint, timeout=30,
        )
        assert not pid_running(seen[0]) and group_alive(seen[0])
        workers = group_member_pids(seen[0])
        assert workers
        for worker in workers:
            state = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(worker)], capture_output=True, text=True, check=True, timeout=30,
                encoding="utf-8",
            ).stdout.strip()
            assert state.startswith("T"), state  # frozen: only the recovery can end it
    finally:
        if seen and group_alive(seen[0]):
            safe_killpg_group(seen[0])  # this test's own stand-in pg_upgrade group


def test_copy_detection_includes_contained_windows_command() -> None:
    command = ["python.exe", "-I", "-S", "-c", "launcher", "pg_upgrade.exe", "--copy"]
    assert _is_pg_upgrade_copy(command)
    assert not _is_pg_upgrade_copy([*command[:-1], "--check"])
    assert not _is_pg_upgrade_copy(["pg_ctl.exe", "status"])


def test_windows_worker_must_be_the_recorded_launchers_pg_upgrade(tmp_path: Path) -> None:
    exe = tmp_path / "pg_upgrade.exe"
    images = {1: exe, 2: tmp_path / "postgres.exe", 3: exe}
    assert _copy_worker(10, exe, [(1, 9), (2, 10), (3, 10)], images.get) == 3
    with pytest.raises(AssertionError, match="pg_upgrade"):
        _copy_worker(10, exe, [(1, 9), (2, 10)], images.get)


def test_windows_copy_tracks_the_restricted_postgres_child(tmp_path: Path) -> None:
    exe = tmp_path / "pg_upgrade.exe"
    images = {2: exe, 3: exe, 4: tmp_path / "postgres.exe", 5: exe}
    snapshot = [(5, 1), (3, 2), (2, 10), (4, 3)]
    assert _copy_worker(10, exe, snapshot, images.get) == 3
    with pytest.raises(AssertionError, match="pg_upgrade"):
        _copy_worker(10, exe, [*snapshot, (5, 2)], images.get)
