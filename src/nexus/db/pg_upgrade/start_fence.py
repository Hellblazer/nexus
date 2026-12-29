# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PostgreSQL start fence of the major-version upgrade, and the abandoning of a dead run (nexus-3rc7t.9).

Every PostgreSQL starter runs inside :func:`pg_start`: the storage service's supervisor and its PostgreSQL
restart, ``provision()``, the replacement quiesce's restart, and the bundle swap, refresh and install entries. It
takes the service's spawn lock (``ServiceRegistry.fenced_start``) and asks
:func:`nexus.db.pg_upgrade.state.start_refusal`. The one exemption is the job's own start of 17 for its source
record, proven by the job's hold of that lock.

The job holds the lock from the drain until admission, so a start that takes it itself knows no job is running.
When the record says the run died before the swap, that start abandons it: stops what the run left running
(by the pids the job recorded and by each data directory's ``postmaster.pid``, each only while the process still
works in the recorded directory, never by name), checks the 17 cluster, discards ``pg-bundle.next`` and, when the
run had got as far as writing it, ``postgres.next``, records ``rolled_back`` and goes on. Any step that cannot be done keeps the fence.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import structlog

from nexus._install import winproc_core
from nexus._install.layout_core import exe_name
from nexus._mineru_health import inspect_process_cwd
from nexus.bounded_subprocess import run_bounded
from nexus.daemon.replace_guard import replace_with_retry
from nexus.daemon.service_registry import (
    ServiceRegistry,
    SpawnLockBusyError,
    SpawnLockHold,
    StartFencedError,
    ancestor_pids,
    pid_alive,
    pid_running,
    terminate_pids,
    wait_for_exit,
)
from nexus.db import pg_bundle
from nexus.db.pg_upgrade import state as st
from nexus.util.process_group import group_member_pids, leads_own_group, safe_killpg_group
from nexus.util.win_job import IS_WINDOWS as WINDOWS

_log = structlog.get_logger(__name__)

#: The tier whose spawn lock every PostgreSQL starter takes (``storage_service_daemon._REGISTRY_TIER``).
_TIER = st.SPAWN_LOCK_TIER
#: Fenced, and nothing swapped yet: the source cluster and tree are where they were.
_ABANDONABLE: tuple[st.Phase, ...] = st.PRE_SWAP_PHASES[st.PRE_SWAP_PHASES.index(st.Phase.FENCED):]
_JOB_PROCESSES = "pg-major-job-processes.json"
#: The largest process id there is (``pid_t``): a bigger number names no process and overflows ``os.kill``.
_MAX_PID = 2**31 - 1
_STOP_GRACE_S = 30.0
_PG_STOP_WAIT_S = 60


def pg_start(
    config_dir: Path | None = None,
    *,
    wait: bool = True,
    job_hold: SpawnLockHold | None = None,
    lock: Callable[[int], None] | None = None,
) -> contextlib.AbstractContextManager[None]:
    """The fence around one PostgreSQL start, or one change of the bundle it starts from.

    Raises :class:`StartFencedError` when an unfinished upgrade forbids it. *job_hold* is the job's own hold of the
    spawn lock: with it, the start of the source cluster is permitted before the swap. *wait* and *lock* are
    ``ServiceRegistry.fenced_start``'s.
    """
    if config_dir is None:
        from nexus import config  # noqa: PLC0415 - deferred, keeps the import cheap for callers

        config_dir = config.nexus_config_dir()
    root = Path(config_dir).absolute()
    registry = ServiceRegistry(dir=root, tier=_TIER)
    return registry.fenced_start(
        lambda: _refusal(root, registry.spawn_lock_path(), job_hold),
        recover=lambda: _abandon_dead_run(root),
        wait=wait,
        lock=lock,
    )


def refuse_if_fenced(config_dir: Path) -> None:
    """The early check of an entry that starts or replaces something later: raise :class:`StartFencedError` before
    anything is downloaded or stopped, and abandon a dead run as a start would. Never waits: a holder that refuses
    nothing is another start, and what follows takes the lock itself."""
    with contextlib.suppress(SpawnLockBusyError), pg_start(config_dir, wait=False):
        pass


def _refusal(config_dir: Path, lock_path: Path, job_hold: SpawnLockHold | None) -> str | None:
    why = st.start_refusal(config_dir)
    if why is None or job_hold is None or not job_hold.held:
        return why
    if os.path.realpath(job_hold.path) != os.path.realpath(lock_path):
        return why
    try:
        record = st.read_state(config_dir)
    except st.MigrationStateError:
        return why
    return None if record is not None and record.phase in st.PRE_SWAP_PHASES else why


@contextlib.contextmanager
def pg_bundle_change(config_dir: Path, *, archive: Path | None = None) -> Iterator[None]:
    """:func:`pg_start` around one change of the extracted bundle or its recovery pair, which an admitted upgrade
    also forbids until it is finalized (:func:`nexus.db.pg_upgrade.state.bundle_change_refusal`). This is the check
    that counts: the job cannot move while the lock is held. Raises ``PgBundleFrozenError``."""
    with pg_start(config_dir):
        _refuse_frozen(config_dir, archive)
        yield


def refuse_bundle_change(config_dir: Path, archive: Path | None = None) -> None:
    """:func:`refuse_if_fenced`, and the refusal :func:`pg_bundle_change` would give, before anything is downloaded,
    staged or stopped."""
    refuse_if_fenced(config_dir)
    _refuse_frozen(config_dir, archive)


def _refuse_frozen(config_dir: Path, archive: Path | None) -> None:
    why = st.bundle_change_refusal(Path(config_dir).absolute(), archive)
    if why is not None:
        raise pg_bundle.PgBundleFrozenError(why)


# -- what the job leaves for the next start -----------------------------------


def job_processes_path(config_dir: Path) -> Path:
    return st.state_path(config_dir).with_name(_JOB_PROCESSES)


def record_job_process(config_dir: Path, pid: int, cwd: Path) -> None:
    """Durably note a process the job started and the absolute directory it works in, before the job depends on it. A
    PostgreSQL server needs no entry: its data directory names it. A process that leads its own group (spawn it
    with ``start_new_session=True``) is stopped with its children."""
    path = job_processes_path(config_dir)
    row = {"pid": pid, "cwd": str(cwd)}
    if not _is_job_process(row):  # what the reader would refuse is never written
        raise st.MigrationStateError(
            f"the upgrade's process record {path} cannot take pid {pid!r} in {str(cwd)!r}: "
            "it needs a process id and an absolute directory"
        )
    rows = [*_job_processes(config_dir), row]
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    with temp.open("w", encoding="utf-8") as stream:
        json.dump(rows, stream)
        stream.flush()
        os.fsync(stream.fileno())
    replace_with_retry(temp, path, raise_original=True)
    st.fsync_dir(path.parent)


def clear_job_processes(config_dir: Path) -> None:
    path = job_processes_path(config_dir)
    try:
        path.unlink()
    except FileNotFoundError:
        return
    st.fsync_dir(path.parent)


def stop_job_processes(config_dir: Path) -> None:
    """Stop the processes the record names, then clear it. The caller holds the job lock, so no live job owns them."""
    _stop_recorded(config_dir)
    clear_job_processes(config_dir)


def _stop_recorded(config_dir: Path) -> None:
    rows = _job_processes(config_dir)
    if WINDOWS:
        # The dead CLI held the only job handles. Windows closes them on exit and
        # terminates each entire tree. Never signal a possibly recycled launcher PID.
        if survivors := wait_for_exit([r["pid"] for r in rows], timeout_s=_STOP_GRACE_S):
            raise st.MigrationStateError(f"cannot verify Windows upgrade processes have exited: {survivors}")
        return
    for row in rows:
        pid, cwd = row["pid"], Path(row["cwd"])
        if _works_in(pid, cwd):
            _stop_job_process(pid)
        elif not pid_running(pid):
            _stop_workers(pid, cwd)


def _stop_workers(pgid: int, cwd: Path) -> None:
    """The recorded program is gone and workers of its group may not be. A group id is not given out again while it
    has a member, and the group is signalled only when a member works in the recorded directory, so a number that
    was freed and taken again is left alone."""
    if not hasattr(os, "killpg"):
        return
    members = group_member_pids(pgid)
    if members is None:
        raise st.MigrationStateError(f"the process table cannot be read, so workers of process {pgid} cannot be found")
    if not (workers := [pid for pid in members if _works_in(pid, cwd)]):
        return
    _log.warning("pg_major_stopping_job_workers", pgid=pgid, pids=workers)
    safe_killpg_group(pgid, signal.SIGTERM)
    wait_for_exit(workers, timeout_s=_STOP_GRACE_S)
    safe_killpg_group(pgid)
    if wait_for_exit(workers):
        raise st.MigrationStateError(f"could not stop the workers of process {pgid}, left running by the upgrade")


def _job_processes(config_dir: Path) -> list[dict]:
    """The recorded processes, ``[]`` when there is no record. Anything but a JSON list of pid and absolute directory
    raises: a record that cannot be understood must not read as "nothing is running"."""
    path = job_processes_path(config_dir)
    try:
        rows = json.loads(path.read_bytes())
    except FileNotFoundError:
        return []
    except (OSError, ValueError, RecursionError) as exc:
        raise st.MigrationStateError(f"the upgrade's process record {path} cannot be read ({type(exc).__name__})") from exc
    if type(rows) is not list or not all(_is_job_process(row) for row in rows):
        raise st.MigrationStateError(f"the upgrade's process record {path} cannot be read (not a list of pid and cwd)")
    return rows


def _is_job_process(row: object) -> bool:
    if type(row) is not dict:
        return False
    pid, cwd = row.get("pid"), row.get("cwd")
    return type(pid) is int and 1 < pid <= _MAX_PID and type(cwd) is str and os.path.isabs(cwd)


# -- abandoning ----------------------------------------------------------------


def _abandon_dead_run(config_dir: Path) -> None:
    """Called only while this process holds the spawn lock it took itself: no job is alive."""
    try:
        record = st.read_state(config_dir)
    except st.MigrationStateError:
        return  # the refusal names it
    if record is None or record.phase not in _ABANDONABLE:
        return
    from nexus.db.pg_upgrade import source_check  # noqa: PLC0415 - deferred: pg_provision, and a dead run only

    _log.warning("pg_major_dead_run_found", phase=record.phase.value, config_dir=str(config_dir))
    try:
        _stop_leftovers(config_dir, record)
        plan = st.next_action(record, st.observe_layout(record))
        if plan.action is not st.Action.RESTART:
            raise st.MigrationStateError(plan.reason)
        source_check.verify_source(config_dir, record)
        for path in plan.discard:
            _discard(path)
        st.advance(config_dir, st.Phase.ROLLED_BACK)
        clear_job_processes(config_dir)
    except (st.MigrationStateError, OSError) as exc:
        _log.error("pg_major_dead_run_kept_fenced", error=str(exc))
        # Without the record's path, so that the reason and its remedy fit the supervisor's 600-character line.
        refusal = st.start_refusal(config_dir, name_record=False)
        raise StartFencedError(f"{refusal} It could not be abandoned: {exc}") from exc
    _log.warning(
        "pg_major_dead_run_abandoned", phase=record.phase.value, discarded=[str(p) for p in plan.discard],
        note="the upgrade stopped before the swap; PostgreSQL 17 starts again and the upgrade runs only on request",
    )


def _discard(path: Path) -> None:
    if path.is_junction():
        raise st.MigrationStateError(f"cannot discard a directory junction: {path}")
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path)
    st.fsync_dir(path.parent)


def _stop_leftovers(config_dir: Path, record: st.MigrationState) -> None:
    _stop_recorded(config_dir)
    for data, tree in ((record.data_next_path, record.tree_next_path), (record.data_path, record.tree_path)):
        if (pid := live_server(data)) is not None:
            _stop_server(tree if tree.is_dir() else record.tree_path, data, pid)


def live_server(data: Path) -> int | None:
    """The pid of the PostgreSQL running on *data*, or ``None``: the one ``postmaster.pid`` names, while it is a
    live process of this user working there. Raises :class:`~nexus.db.pg_upgrade.state.MigrationStateError` when the
    file names no process, or a live process's directory cannot be read."""
    if data.is_junction():
        raise st.MigrationStateError(f"cannot inspect PostgreSQL through a directory junction: {data}")
    pid = _postmaster_pid(data)
    if WINDOWS and pid is not None:
        return _windows_postmaster(pid, data)
    return pid if pid is not None and _works_in(pid, data) else None


def _windows_postmaster(pid: int, data: Path) -> int | None:
    """Windows has no cwd probe. Check postgres.exe and pg_ctl's explicit -D on one process handle."""
    if not pid_running(pid):
        return None
    api = winproc_core.ctypes_win_info_api()
    handle, _ = api.open_process(pid)
    if handle:
        try:
            image = api.image_path(handle)
            argv = winproc_core.split_command_line(api.command_line(handle) or "")
            if image and Path(image).name.lower() == "postgres.exe" and argv.count("-D") == 1:
                index = argv.index("-D") + 1
                if index < len(argv):
                    directory = Path(argv[index])
                    if directory.is_absolute() and directory.resolve() == data.resolve():
                        return pid
        finally:
            api.close(handle)
    if not pid_running(pid):
        return None
    raise st.MigrationStateError(f"cannot verify process {pid} as the PostgreSQL server for {data}")


def _works_in(pid: int, directory: Path) -> bool:
    """Whether *pid* is a running process of this user working in *directory*. A recycled pid is another user's or
    works somewhere else."""
    if pid <= 1 or pid == os.getpid() or pid in ancestor_pids(os.getpid()):
        return False
    if not (pid_alive(pid, own_user_only=True) and pid_running(pid)):
        return False
    cwd, _ = inspect_process_cwd(pid)
    if cwd is None:
        if not pid_running(pid):
            return False
        raise st.MigrationStateError(
            f"process {pid} is running and its working directory cannot be read, so it may be the upgrade's"
        )
    if os.path.realpath(cwd) == os.path.realpath(directory):
        return True
    _log.info("pg_major_recorded_pid_reused", pid=pid, recorded=str(directory), now=cwd)
    return False


def _stop_job_process(pid: int) -> None:
    _log.warning("pg_major_stopping_job_process", pid=pid)
    if leads_own_group(pid):
        safe_killpg_group(pid, signal.SIGTERM)
        wait_for_exit([pid], timeout_s=_STOP_GRACE_S)
        safe_killpg_group(pid)  # whatever of its group is left
    else:
        terminate_pids([pid], grace_s=_STOP_GRACE_S)
    if wait_for_exit([pid]):
        raise st.MigrationStateError(f"could not stop process {pid}, left running by the upgrade")


def _postmaster_pid(data: Path) -> int | None:
    """The pid in *data*'s ``postmaster.pid``, ``None`` when there is no file. An empty or unreadable first line raises,
    as PostgreSQL refuses it: a server may be starting. A standalone backend writes its pid negated."""
    lock = data / "postmaster.pid"
    try:
        first = lock.read_text(encoding="ascii", errors="replace").split("\n", 1)[0]
    except FileNotFoundError:
        return None
    try:
        pid = int(first)
    except ValueError:
        pid = 0
    if pid == 0 or abs(pid) > _MAX_PID:
        raise st.MigrationStateError(f"{lock} names no process: remove it once no PostgreSQL is running there")
    return abs(pid)


def _stop_server(tree: Path, data: Path, pid: int) -> None:
    from nexus.db.pg_provision import _bundle_lib_env  # noqa: PLC0415 - deferred, heavy

    _log.warning("pg_major_stopping_server", pid=pid, data=str(data))
    if tree.is_junction():
        raise st.MigrationStateError(f"cannot run pg_ctl through a directory junction: {tree}")
    pg_ctl = str(pg_bundle.bundle_bin_dir(tree) / exe_name("pg_ctl"))
    for mode in ("fast", "immediate"):
        argv = [pg_ctl, "-D", str(data), "-m", mode, "-w", "-t", str(_PG_STOP_WAIT_S), "stop"]
        try:
            run_bounded(argv, env=_bundle_lib_env(argv, dict(os.environ)), timeout=_PG_STOP_WAIT_S + 30)
        except (OSError, subprocess.SubprocessError) as exc:
            _log.warning("pg_major_server_stop_failed", mode=mode, error=str(exc))
        if not wait_for_exit([pid]):
            return
    raise st.MigrationStateError(f"could not stop the PostgreSQL left running on {data}")
