# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the next start does about a major-version upgrade whose job died (nexus-3rc7t.9).

The starters, the record and the fence's refusals are in ``test_pg_major_fence.py``. The job, and so the recovery
from its death (signals, process directories, ``pg_ctl`` stand-ins with a ``#!`` line), is POSIX only: Windows is
refused the migration, and CI's Windows set does not select this file.
"""
from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import shutil
import sys
import tempfile
import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest

from nexus.daemon import service_registry as sr
from nexus.daemon import storage_service_daemon as ssd
from nexus.daemon.service_registry import SpawnLockBusyError, StartFencedError, pid_running, wait_for_exit
from nexus.db import pg_bundle
from nexus.db.pg_upgrade import source_check, start_fence
from nexus.db.pg_upgrade import state as st
from nexus.db.pg_upgrade.state import Phase
from nexus.util.process_group import safe_killpg_group
from tests._module_seam import setattr_in
from tests.daemon.test_pg_major_fence import ABANDONABLE, STARTERS, _phase, _registry, cfg, drive, record  # noqa: F401
from tests.db._pg_major_fakes import child

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the major-version job, and so its recovery, is POSIX only",
)


# -- abandoning a dead run ----------------------------------------------------


@pytest.fixture
def verified(monkeypatch: pytest.MonkeyPatch) -> list:
    """The 17 cluster passes its check; the list records each check."""
    seen: list = []
    monkeypatch.setattr(source_check, "verify_source", lambda _cfg, found: seen.append(found.phase))
    return seen


@pytest.mark.parametrize("phase", ABANDONABLE, ids=str)
@pytest.mark.parametrize("starter", list(STARTERS))
def test_a_start_after_the_job_died_abandons_the_run_and_starts(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, verified: list, starter: str, phase,
) -> None:
    record(cfg, phase)

    acted, said = drive(starter, cfg, monkeypatch)

    assert acted, said
    assert _phase(cfg) is Phase.ROLLED_BACK
    assert verified == [phase]
    assert not (cfg / "postgres.next").exists() and not (cfg / "pg-bundle.next").exists()
    assert (cfg / "postgres" / "PG_VERSION").read_text(encoding="ascii") == "17\n"


@pytest.mark.parametrize("starter", list(STARTERS))
def test_the_fence_stays_when_17_does_not_verify(cfg: Path, monkeypatch: pytest.MonkeyPatch, starter: str) -> None:
    """The real check, on a tree whose digest is not the recorded one."""
    record(cfg, Phase.COPIED)
    before = st.state_path(cfg).read_bytes()

    acted, said = drive(starter, cfg, monkeypatch)

    assert acted == []
    assert "upgrade is unfinished" in (said or "")
    assert st.state_path(cfg).read_bytes() == before
    assert (cfg / "postgres.next").is_dir() and (cfg / "pg-bundle.next").is_dir()


def test_the_refusal_says_why_the_run_could_not_be_abandoned(cfg: Path) -> None:
    record(cfg, Phase.COPIED)
    with pytest.raises(StartFencedError, match="bundle digest"), start_fence.pg_start(cfg):
        pytest.fail("fenced")


def test_a_missing_source_cluster_keeps_the_fence_and_the_target(cfg: Path, verified: list) -> None:
    record(cfg, Phase.COPIED)
    (cfg / "postgres" / "PG_VERSION").write_text("19\n", encoding="ascii")

    with pytest.raises(StartFencedError, match="not where it was left"), start_fence.pg_start(cfg):
        pytest.fail("fenced")

    assert (cfg / "postgres.next").is_dir() and _phase(cfg) is Phase.COPIED
    assert verified == []


# -- what the dead job left running -------------------------------------------


def test_a_recorded_process_in_its_recorded_directory_is_stopped(cfg: Path, tmp_path: Path, verified: list) -> None:
    record(cfg, Phase.STAGED)
    work = tmp_path / "work"
    work.mkdir()
    with child(work) as left:
        start_fence.record_job_process(cfg, left.pid, work)

        with start_fence.pg_start(cfg):
            pass

        assert wait_for_exit([left.pid], timeout_s=10) == []
    assert _phase(cfg) is Phase.ROLLED_BACK
    assert not start_fence.job_processes_path(cfg).exists()


@contextlib.contextmanager
def orphaned_worker(cwd: Path, *, ignoring_term: bool = False) -> Iterator[tuple[int, int]]:
    """A program that led its own group, forked a worker and died: ``(leader, worker)``. The worker outlives it."""
    trap = "trap '' TERM; " if ignoring_term else ""  # the worker inherits the ignored signal
    leader = subprocess.Popen(
        ["sh", "-c", f"{trap}sleep 60 & echo $!"], cwd=cwd, stdout=subprocess.PIPE, start_new_session=True,
        text=True, encoding="utf-8",
    )
    try:
        assert leader.stdout is not None
        worker = int(leader.stdout.readline())
        leader.wait(timeout=10)  # reaped: nothing answers to the recorded pid any more
        yield leader.pid, worker
    finally:
        safe_killpg_group(leader.pid)  # this test's own group
        if leader.stdout is not None:
            leader.stdout.close()


@pytest.mark.parametrize("works", ["recorded", "elsewhere"])
def test_the_workers_of_a_dead_recorded_program_are_stopped(
    cfg: Path, tmp_path: Path, verified: list, works: str,
) -> None:
    """The group is signalled only when a member works in the recorded directory, so a number that came to name
    another program's group is left alone."""
    record(cfg, Phase.STAGED)
    work, elsewhere = tmp_path / "work", tmp_path / "elsewhere"
    work.mkdir()
    elsewhere.mkdir()
    with orphaned_worker(work if works == "recorded" else elsewhere) as (leader, worker):
        start_fence.record_job_process(cfg, leader, work)
        assert not pid_running(leader) and pid_running(worker)

        with start_fence.pg_start(cfg):
            pass

        assert pid_running(worker) == (works == "elsewhere")
    assert _phase(cfg) is Phase.ROLLED_BACK
    assert not start_fence.job_processes_path(cfg).exists()


@pytest.mark.parametrize("failure", ["table_unreadable", "ps_hangs", "survivors"])
def test_workers_that_cannot_be_dealt_with_keep_the_fence(
    cfg: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verified: list, failure: str,
) -> None:
    record(cfg, Phase.STAGED)
    work = tmp_path / "work"
    work.mkdir()

    def unreadable(*_args: object, **_kwargs: object) -> list:
        raise RuntimeError("no process table") if failure == "table_unreadable" else subprocess.TimeoutExpired("ps", 15)

    with orphaned_worker(work) as (leader, worker):
        start_fence.record_job_process(cfg, leader, work)
        if failure == "survivors":
            monkeypatch.setattr(start_fence, "_STOP_GRACE_S", 0.2)
            monkeypatch.setattr(start_fence, "safe_killpg_group", lambda *_args: None)  # nothing ends them
            expected = "could not stop the workers"
        else:
            monkeypatch.setattr(sr, "all_process_rows", unreadable)
            expected = "process table cannot be read"

        with pytest.raises(StartFencedError, match=expected):
            start_fence.refuse_if_fenced(cfg)

        assert pid_running(worker) and _phase(cfg) is Phase.STAGED
    assert not verified


def test_a_worker_that_ignores_the_first_signal_is_killed(
    cfg: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verified: list,
) -> None:
    record(cfg, Phase.STAGED)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(start_fence, "_STOP_GRACE_S", 0.2)
    with orphaned_worker(work, ignoring_term=True) as (leader, worker):
        start_fence.record_job_process(cfg, leader, work)

        start_fence.refuse_if_fenced(cfg)

        assert not pid_running(worker) and _phase(cfg) is Phase.ROLLED_BACK



def test_a_recorded_pid_now_in_another_directory_is_left_alone(cfg: Path, tmp_path: Path, verified: list) -> None:
    record(cfg, Phase.STAGED)
    work, elsewhere = tmp_path / "work", tmp_path / "elsewhere"
    work.mkdir()
    elsewhere.mkdir()
    with child(elsewhere) as stranger:
        start_fence.record_job_process(cfg, stranger.pid, work)

        with start_fence.pg_start(cfg):
            pass

        assert pid_running(stranger.pid)
    assert _phase(cfg) is Phase.ROLLED_BACK


def test_a_process_whose_directory_cannot_be_read_keeps_the_fence(
    cfg: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verified: list,
) -> None:
    record(cfg, Phase.STAGED)
    with child(tmp_path) as left:
        start_fence.record_job_process(cfg, left.pid, tmp_path)
        monkeypatch.setattr(start_fence, "inspect_process_cwd", lambda _pid: (None, None))

        with pytest.raises(StartFencedError, match="working directory"), start_fence.pg_start(cfg):
            pytest.fail("fenced")

        assert pid_running(left.pid)
    assert _phase(cfg) is Phase.STAGED and verified == []


# -- a record that cannot be understood is not "nothing is running" ------------

_MALFORMED_PROCESS_RECORDS = {
    "empty_object": "{}",
    "empty_string": '""',
    "number": "42",
    "null": "null",
    "object_of_one_process": '{"pid": 101, "cwd": "/tmp"}',
    "list_holding_a_number": "[42]",
    "list_holding_a_string": '["101"]',
    "a_good_row_then_a_bad_one": '[{"pid": 101, "cwd": "/tmp"}, {}]',
    "no_cwd": '[{"pid": 101}]',
    "pid_as_text": '[{"pid": "101", "cwd": "/tmp"}]',
    "pid_as_bool": '[{"pid": true, "cwd": "/tmp"}]',
    "pid_zero": '[{"pid": 0, "cwd": "/tmp"}]',
    "relative_cwd": '[{"pid": 101, "cwd": "work"}]',
    "empty_cwd": '[{"pid": 101, "cwd": ""}]',
    "torn": '[{"pid": 101, "cwd": "/tm',
    "empty_file": "",
    "deeply_nested": "[" * 100_000,
    "pid_above_the_largest": '[{"pid": 2147483648, "cwd": "/tmp"}]',
    "pid_far_too_large": '[{"pid": 1000000000000000000000000000000, "cwd": "/tmp"}]',
}


def _assert_kept_fenced(cfg: Path, verified: list, *, says: str) -> None:
    """A start on a dead COPIED run refuses naming *says*: no start, the record unmoved, the copy kept."""
    before = st.state_path(cfg).read_bytes()
    with pytest.raises(StartFencedError) as refused, start_fence.pg_start(cfg):
        pytest.fail("PostgreSQL was started")
    assert says in str(refused.value)
    assert st.state_path(cfg).read_bytes() == before
    assert (cfg / "postgres.next").is_dir() and (cfg / "pg-bundle.next").is_dir()
    assert verified == []


@pytest.mark.parametrize("content", list(_MALFORMED_PROCESS_RECORDS.values()), ids=list(_MALFORMED_PROCESS_RECORDS))
def test_a_malformed_process_record_keeps_the_fence_and_the_copy(cfg: Path, verified: list, content: str) -> None:
    record(cfg, Phase.COPIED)
    path = start_fence.job_processes_path(cfg)
    path.write_text(content, encoding="utf-8")

    _assert_kept_fenced(cfg, verified, says=str(path))

    assert path.read_text(encoding="utf-8") == content
    with pytest.raises(st.MigrationStateError, match="process record"):
        start_fence.record_job_process(cfg, 102, cfg)


def test_a_valid_process_record_of_a_gone_process_is_abandoned(cfg: Path, tmp_path: Path, verified: list) -> None:
    record(cfg, Phase.COPIED)
    with child(tmp_path) as gone:
        pass
    start_fence.record_job_process(cfg, gone.pid, tmp_path)

    with start_fence.pg_start(cfg):
        pass

    assert _phase(cfg) is Phase.ROLLED_BACK and verified == [Phase.COPIED]
    assert not (cfg / "postgres.next").exists() and not start_fence.job_processes_path(cfg).exists()


_UNWRITABLE = {
    "pid_zero": (0, None), "pid_one": (1, None), "pid_bool": (True, None), "pid_text": ("101", None),
    "pid_above_the_largest": (2**31, None), "pid_far_too_large": (10**30, None), "relative_cwd": (101, Path("work")),
}


@pytest.mark.parametrize("pid,cwd", list(_UNWRITABLE.values()), ids=list(_UNWRITABLE))
def test_what_the_reader_would_refuse_is_never_written(cfg: Path, tmp_path: Path, pid: object, cwd: Path | None) -> None:
    start_fence.record_job_process(cfg, 102, tmp_path)
    before = start_fence.job_processes_path(cfg).read_bytes()

    with pytest.raises(st.MigrationStateError, match="process record"):
        start_fence.record_job_process(cfg, pid, tmp_path if cwd is None else cwd)

    assert start_fence.job_processes_path(cfg).read_bytes() == before


@pytest.mark.parametrize(
    "content", ["", "\n", "postmaster\n", "0\n", "2147483648\n", "-1000000000000000000000000000000\n"],
    ids=["empty", "blank", "words", "zero", "above-the-largest-pid", "far-too-large"],
)
@pytest.mark.parametrize("data", ["postgres", "postgres.next"])
def test_a_postmaster_pid_that_names_no_process_keeps_the_fence(
    cfg: Path, verified: list, data: str, content: str,
) -> None:
    """PostgreSQL itself refuses such a lock file: another server may be starting."""
    record(cfg, Phase.COPIED)
    lock = cfg / data / "postmaster.pid"
    lock.write_text(content, encoding="ascii")

    _assert_kept_fenced(cfg, verified, says=str(lock))


@pytest.fixture
def short_cfg() -> Iterator[Path]:
    """A config directory whose path is exactly 60 characters, which ``tmp_path`` is far past."""
    root = Path(tempfile.mkdtemp(prefix="nx60-", dir="/tmp"))
    yield root / ("c" * (60 - len(str(root)) - 1))
    shutil.rmtree(root)


@pytest.mark.parametrize("data", ["postgres", "postgres.next"])
def test_the_lock_file_refusal_reaches_the_supervisors_error_line_whole(
    short_cfg: Path, verified: list, data: str,
) -> None:
    """The supervisor's last-error line is cut at 600 characters, and the remedy comes last."""
    assert len(str(short_cfg)) == 60
    record(short_cfg, Phase.COPIED)
    (short_cfg / data / "postmaster.pid").write_text("", encoding="ascii")

    with pytest.raises(StartFencedError) as refused, start_fence.pg_start(short_cfg):
        pytest.fail("PostgreSQL was started")

    said = str(refused.value)
    assert len(said) < 600
    assert ssd._reason_text(said) == said
    assert said.endswith("remove it once no PostgreSQL is running there")
    assert "pg-upgrade --apply" in said and "pg-upgrade --rollback" in said


def test_a_standalone_backends_negated_pid_is_a_running_server(cfg: Path, verified: list) -> None:
    record(cfg, Phase.COPIED)
    data = cfg / "postgres"
    with child(data) as backend:
        (data / "postmaster.pid").write_text(f"-{backend.pid}\n", encoding="ascii")

        assert start_fence.live_server(data) == backend.pid


# -- what cannot be stopped keeps the fence -----------------------------------


def test_a_recorded_process_that_will_not_stop_keeps_the_fence(
    cfg: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verified: list,
) -> None:
    record(cfg, Phase.COPIED)
    with child(tmp_path) as left:
        start_fence.record_job_process(cfg, left.pid, tmp_path)
        monkeypatch.setattr(start_fence, "safe_killpg_group", lambda *_a: True)
        monkeypatch.setattr(start_fence, "wait_for_exit", lambda pids, **_kw: list(pids))

        _assert_kept_fenced(cfg, verified, says=f"could not stop process {left.pid}")


@pytest.mark.parametrize("pg_ctl", ["does_nothing", "absent"])
def test_a_server_that_will_not_stop_keeps_the_fence(
    cfg: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verified: list, pg_ctl: str,
) -> None:
    record(cfg, Phase.COPIED)
    log = tmp_path / "pg_ctl.log"
    if pg_ctl == "does_nothing":
        bin_dir = pg_bundle.bundle_bin_dir(cfg / "pg-bundle")
        bin_dir.mkdir(parents=True)
        (bin_dir / "pg_ctl").write_text(f'#!/bin/sh\necho "$@" >> {log}\nexit 1\n', encoding="utf-8")
        (bin_dir / "pg_ctl").chmod(0o700)
    monkeypatch.setattr(start_fence, "wait_for_exit", lambda pids, **_kw: list(pids))
    data = cfg / "postgres"
    with child(data) as server:
        (data / "postmaster.pid").write_text(f"{server.pid}\n{data}\n", encoding="ascii")

        _assert_kept_fenced(cfg, verified, says="could not stop the PostgreSQL left running")

        assert pid_running(server.pid)
    if pg_ctl == "does_nothing":
        assert [line.split("-m ")[1].split()[0] for line in log.read_text(encoding="utf-8").splitlines()] == ["fast", "immediate"]


def _fake_pg_ctl(tree: Path, log: Path) -> None:
    """Stops the pid in ``<-D>/postmaster.pid``, as ``pg_ctl stop`` does."""
    bin_dir = pg_bundle.bundle_bin_dir(tree)
    bin_dir.mkdir(parents=True)
    script = bin_dir / "pg_ctl"
    script.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import os, signal, sys
        data = sys.argv[sys.argv.index("-D") + 1]
        with open({str(log)!r}, "a") as out:
            out.write(" ".join(sys.argv[1:]) + "\\n")
        with open(os.path.join(data, "postmaster.pid")) as handle:
            os.kill(int(handle.readline()), signal.SIGINT)
    """), encoding="utf-8")
    script.chmod(0o700)


@pytest.mark.parametrize("data,tree", [("postgres.next", "pg-bundle.next"), ("postgres", "pg-bundle")])
def test_a_server_left_running_is_stopped_by_its_data_directory(
    cfg: Path, tmp_path: Path, verified: list, data: str, tree: str,
) -> None:
    record(cfg, Phase.COPIED)
    log = tmp_path / "pg_ctl.log"
    _fake_pg_ctl(cfg / tree, log)
    with child(cfg / data) as server:
        (cfg / data / "postmaster.pid").write_text(f"{server.pid}\n{cfg / data}\n", encoding="ascii")

        with start_fence.pg_start(cfg):
            pass

        assert wait_for_exit([server.pid], timeout_s=10) == []
    assert f"-D {cfg / data} -m fast" in log.read_text(encoding="utf-8")
    assert _phase(cfg) is Phase.ROLLED_BACK


def test_a_pid_that_is_now_another_users_does_not_keep_the_fence(
    cfg: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verified: list,
) -> None:
    """After a reboot a stale pid is often a system process: it cannot be signalled, its directory cannot be read,
    and it cannot be the job's."""
    record(cfg, Phase.COPIED)
    with child(tmp_path) as other:
        start_fence.record_job_process(cfg, other.pid, tmp_path)
        (cfg / "postgres" / "postmaster.pid").write_text(f"{other.pid}\n", encoding="ascii")
        real_kill = os.kill

        def kill(pid: int, sig: int) -> None:
            if pid == other.pid:
                raise PermissionError(1, "not permitted")
            real_kill(pid, sig)

        setattr_in(monkeypatch, sr, "os.kill", kill)
        monkeypatch.setattr(start_fence, "inspect_process_cwd", lambda _pid: (None, None))

        with start_fence.pg_start(cfg):
            pass

        assert other.poll() is None
    assert _phase(cfg) is Phase.ROLLED_BACK


def test_a_stale_postmaster_pid_reused_elsewhere_signals_nothing(cfg: Path, tmp_path: Path, verified: list) -> None:
    record(cfg, Phase.COPIED)
    log = tmp_path / "pg_ctl.log"
    _fake_pg_ctl(cfg / "pg-bundle", log)
    with child(tmp_path) as stranger:
        (cfg / "postgres" / "postmaster.pid").write_text(f"{stranger.pid}\n", encoding="ascii")

        with start_fence.pg_start(cfg):
            pass

        assert pid_running(stranger.pid)
    assert not log.exists()


def test_a_child_of_the_job_does_not_keep_the_lock(cfg: Path) -> None:
    """The amendment's question: the job dies while something it spawned lives on."""
    record(cfg, None)
    job = textwrap.dedent("""\
        import subprocess, sys, time
        from pathlib import Path
        from nexus.daemon.service_registry import ServiceRegistry
        hold = ServiceRegistry(dir=Path(sys.argv[1]), tier="storage_service").try_hold_spawn_lock()
        left = subprocess.Popen(
            [sys.executable, "-I", "-c", "import time; time.sleep(120)"], start_new_session=True,
            close_fds=False, stdout=subprocess.DEVNULL,
        )
        print(left.pid, flush=True)
        time.sleep(120)
    """)
    proc = subprocess.Popen([sys.executable, "-c", job, str(cfg)], stdout=subprocess.PIPE)
    left = 0
    try:
        assert proc.stdout is not None
        left = int(proc.stdout.readline())
        with pytest.raises(SpawnLockBusyError):
            _registry(cfg).try_hold_spawn_lock()
        proc.kill()
        proc.wait(timeout=30)

        _registry(cfg).try_hold_spawn_lock().release()
        assert pid_running(left)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=30)
        if left:
            os.kill(left, signal.SIGKILL)


def test_the_per_test_watchdog_is_armed_for_this_file() -> None:
    """A starter that stops refusing waits for ever (tests/daemon/_watchdog.py)."""
    assert signal.getitimer(signal.ITIMER_REAL)[0] > 0, "check WATCHED_MODULES"
