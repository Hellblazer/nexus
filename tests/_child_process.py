# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The one place a test starts and stops an engine or PostgreSQL child, on POSIX and Windows.

Before this module, ``tests/_engine_substrate.py``, ``tests/db/_service_fixture.py`` and about
twenty per-file integration fixtures each spawned the engine JVM with ``preexec_fn=os.setsid``
and stopped it with ``os.killpg(os.getpgid(pid), ...)``, and each resolved Java as
``Path(JAVA_HOME) / "bin" / "java"``. None of that exists on Windows: ``preexec_fn`` raises,
``os.killpg`` and ``os.getpgid`` are absent, and the JDK's launcher is ``java.exe``, so every
java-gated suite skipped there with Java installed (T2 ``nexus_rdr/224-win-batch-final-windows``).

POSIX behaviour is unchanged from those copies: the child is spawned with
``preexec_fn=os.setsid``, stopped with ``SIGTERM`` to its process group, waited for, and sent
``SIGKILL`` to the group if it outlives the grace window.

Windows uses what the product's own engine supervisor uses (``nexus.util.process_group``):
``CREATE_NEW_PROCESS_GROUP`` at spawn, then a Job Object with ``KILL_ON_JOB_CLOSE`` assigned right
after ``Popen`` returns. Closing the job is the tree kill. There is no graceful signal to send a
JVM there short of ``CTRL_BREAK`` through a console helper, which a test teardown does not need,
so the "graceful" stop is the job kill followed by a wait.

``tests/test_child_process_spawn_lint.py`` rejects a ``preexec_fn=os.setsid``, an ``os.killpg``
or a bare ``"bin" / "java"`` anywhere else in ``tests/`` outside a frozen allowlist.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import structlog

from nexus._install.layout_core import exe_name
from nexus._winsec import grant_user_tree_access
from nexus.util import process_group, win_job

_log = structlog.get_logger(__name__)

#: True where process groups exist (every POSIX host). Windows has no ``os.killpg``.
_POSIX: bool = getattr(os, "killpg", None) is not None

#: A pid no process can ever have, for a fake ``Popen`` or a pid file that code under test may
#: hand to a real ``kill``/``killpg``/``getpgid``. Linux caps ``pid_max`` at 2^22 (4194304),
#: macOS at 99999, and a Windows pid is a multiple of 4, so 2^22 + 1 exists nowhere. A literal
#: like 4321 or 42500 is a LIVE process on a box whose pid counter has just wrapped: on
#: 2026-10-30 chas wrapped at about 19:27Z, and at 19:30:44Z shard 1's runner was SIGKILLed
#: (develop lost runner at 7eb199896, labrun alloc 519d15ab); shards 2 and 6 of that run each
#: carried a test that sent a real SIGKILL to the process group of a fake worker's pid 4321.
NEVER_ALIVE_PID: int = 2**22 + 1

#: pid -> Windows job handle for children spawned by :func:`popen_in_group`. Always empty on
#: POSIX, where the process group is the containment.
_JOBS: dict[int, int] = {}


_PR_SET_CHILD_SUBREAPER = 36
_PR_GET_CHILD_SUBREAPER = 37


@contextlib.contextmanager
def orphans_held() -> Iterator[None]:
    """Linux: a process orphaned while the block runs, by something this test started, comes to this process instead
    of pid 1, and stays a zombie once it exits, as under a pid 1 that never collects. When the block ends the
    subreaper flag goes back to what it was and every zombie child of this process is collected (one a ``Popen``
    still tracks included). One still running then stays this process's child and is not collected here. Elsewhere
    (no subreaper) nothing changes."""
    if sys.platform != "linux":
        yield
        return
    import ctypes  # noqa: PLC0415 -- Linux only here

    libc = ctypes.CDLL(None, use_errno=True)

    def prctl(option: int, argument: Any) -> None:
        unused = ctypes.c_ulong(0)
        if libc.prctl(option, argument, unused, unused, unused) != 0:
            raise OSError(ctypes.get_errno(), f"prctl({option}) failed")

    before = ctypes.c_int(0)
    prctl(_PR_GET_CHILD_SUBREAPER, ctypes.byref(before))
    prctl(_PR_SET_CHILD_SUBREAPER, ctypes.c_ulong(1))
    try:
        yield
    finally:
        prctl(_PR_SET_CHILD_SUBREAPER, ctypes.c_ulong(before.value))
        with contextlib.suppress(ChildProcessError):
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass


def group_popen_kwargs() -> dict[str, Any]:
    """``Popen`` kwargs that put the child in its own group.

    POSIX: ``preexec_fn=os.setsid``, the exact form the copies this replaced used. Windows:
    ``creationflags=CREATE_NEW_PROCESS_GROUP``.
    """
    if _POSIX:
        return {"preexec_fn": os.setsid}
    return {"creationflags": win_job.CREATE_NEW_PROCESS_GROUP}


@contextlib.contextmanager
def terminal_signals_default() -> Iterator[None]:
    """Run the body with SIGINT and SIGHUP at their default dispositions, then put back the prior ones.

    A suite started with ``&`` from a non-interactive shell (a pool launcher) inherits
    SIGINT=SIG_IGN, and one started under ``nohup`` inherits SIGHUP=SIG_IGN. A child inherits
    both across exec, where bash cannot trap a signal that was ignored on entry (nexus-frfeh
    for INT, nexus-ys8a4 for HUP). A test that sends the child either signal, or asserts on
    the disposition, wraps its spawn in this. ``signal.getsignal`` returns ``None`` for a
    handler not installed from Python and ``signal.signal`` raises ``ValueError`` off the main
    thread; in either case that signal is left as it is. Windows has no SIGHUP.
    """
    restore: list[tuple[signal.Signals, Any]] = []
    try:
        for sig in (signal.SIGINT, getattr(signal, "SIGHUP", None)):
            if sig is None:
                continue
            before = signal.getsignal(sig)
            try:
                signal.signal(sig, signal.SIG_DFL)
            except ValueError:
                continue
            if before is not None:
                restore.append((sig, before))
        yield
    finally:
        for sig, before in restore:
            signal.signal(sig, before)


def popen_in_group(
    argv: list[str], *, popen: Callable[..., subprocess.Popen] | None = None, **kwargs: Any,
) -> subprocess.Popen:
    """``subprocess.Popen(argv, **kwargs)`` in a new process group, contained on Windows.

    On Windows the child goes into a fresh Job Object right after spawn; :func:`kill_group`
    and :func:`stop_group` close it. When the job cannot be created or assigned, stopping falls
    back to terminating the one process (``process_group.kill_tree``'s degraded reach).

    *popen* is the caller's own ``subprocess.Popen`` binding, so a test that patches the
    caller's module still intercepts the spawn.
    """
    proc = (popen or subprocess.Popen)(argv, **kwargs, **group_popen_kwargs())
    job = process_group.contain(proc)
    if job is not None:
        _JOBS[proc.pid] = job
    if is_engine_jvm_argv(argv):
        _record_engine_child(proc)
    return proc


#: The engine jar's file-name prefix (``nexus-service-1.0-SNAPSHOT.jar`` in a build, a versioned name elsewhere).
_ENGINE_JAR_PREFIX = "nexus-service"


def is_engine_jvm_argv(argv: Any) -> bool:
    """Is *argv* a JVM launch of the engine jar: a list holding ``-jar`` followed by a path whose file name
    starts with :data:`_ENGINE_JAR_PREFIX`? Shaped like :func:`tests.db._service_fixture.jar_argv` and
    :func:`tests._engine_substrate.engine_argv`."""
    if not isinstance(argv, (list, tuple)):
        return False
    toks = [str(a) for a in argv]
    try:
        jar = toks[toks.index("-jar") + 1]
    except (ValueError, IndexError):
        return False
    return Path(jar.replace("\\", "/")).name.startswith(_ENGINE_JAR_PREFIX)


def _record_engine_child(proc: subprocess.Popen) -> None:
    """Record an engine JVM for the crash sweep, whatever fixture started it (nexus-qsqc6). Best effort: a
    record that cannot be written warns and never fails the spawn."""
    from tests._engine_substrate import record_integration_child  # noqa: PLC0415 — deferred: _engine_substrate imports this module

    try:
        record_integration_child(proc)
    except Exception as exc:  # noqa: BLE001 - the spawn already happened; losing the record must not lose the proc
        warnings.warn(f"nexus tests: could not record engine pid {proc.pid} for the crash sweep ({exc})", stacklevel=3)


def _signal_group(proc: subprocess.Popen, sig: int) -> None:
    # The product's primitive, not a raw killpg(getpgid(pid)): it refuses a pgid of 0 or 1, the caller's own
    # group, and a handle that says it was reaped (its pid may be someone else's by now), nexus-xzorj.
    process_group.safe_killpg(proc, sig)


def signal_group(proc: subprocess.Popen, sig: int) -> None:
    """Send *sig* to *proc*'s whole group, as a terminal does for Ctrl-C (INT) or a closed window (HUP).

    POSIX only: Windows has no process-group signals, so a caller skips there.
    """
    if not _POSIX:
        raise NotImplementedError("process-group signals do not exist on Windows")
    _signal_group(proc, sig)


def kill_group(proc: subprocess.Popen) -> None:
    """Kill *proc* and everything in its group now. Does not wait.

    POSIX: ``SIGKILL`` to the process group. Windows: close the child's job, which terminates
    every process in it; without a job, terminate the one process.
    """
    if _POSIX:
        _signal_group(proc, signal.SIGKILL)
        return
    process_group.kill_tree(proc, _JOBS.pop(proc.pid, None))


def stop_group(proc: subprocess.Popen, *, grace_s: float = 5.0) -> None:
    """Stop *proc*'s group: ``SIGTERM``, wait *grace_s*, then ``SIGKILL`` (POSIX).

    Windows has no graceful stop to send, so the job is killed and the process reaped, with
    the same wait.
    """
    if _POSIX:
        _signal_group(proc, signal.SIGTERM)
        try:
            proc.wait(timeout=grace_s)
        except subprocess.TimeoutExpired:
            _signal_group(proc, signal.SIGKILL)
        return
    kill_group(proc)
    try:
        proc.wait(timeout=grace_s)
    except subprocess.TimeoutExpired:
        pass


def pid_alive(pid: int) -> bool:
    """Is *pid* alive? POSIX: ``kill(pid, 0)``, EPERM counting as alive. Windows: the
    product's ``service_registry.pid_alive``; ``os.kill(pid, 0)`` there is
    ``CTRL_C_EVENT`` to the target's console group, not a probe."""
    if not _POSIX:
        from nexus.daemon.service_registry import pid_alive as _registry_pid_alive  # noqa: PLC0415 — deferred: Windows path only

        return _registry_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def group_alive(pgid: int) -> bool:
    """Any member of process group *pgid* alive? ``kill -0 -- -PGID``, EPERM counting as
    alive. Windows has no process groups, so the recorded leader pid is probed instead."""
    if not _POSIX:
        return pid_alive(pgid)
    # A probe, not a signal: the lease reader (tests/db/_service_fixture.py) mirrors the shell lib's
    # ``kill -0 -- -PGID``, where 0 reads as held (the caller's own group) and the failure direction is always
    # "still held". Refusing pgid <= 1 here would change that answer; every test that SIGNALS a group goes
    # through ``process_group.safe_killpg``, which refuses it (nexus-xzorj).
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _command_text(pid: int) -> str:
    """The live command line of *pid* as one string, ``""`` when the process is gone or its command line cannot
    be read. Windows: the kernel's argv, never the image-path fallback ``service_registry.process_command``
    returns there, which carries no argument and so can never hold a per-test token."""
    from nexus.daemon import service_registry  # noqa: PLC0415 — deferred: the daemon package pulls more than this helper module needs

    if _POSIX:
        return service_registry.process_command(pid)
    return " ".join(service_registry.process_argv(pid))


def _identity_tokens(expect: tuple[str, ...]) -> tuple[str, ...]:
    """Validate the tokens of :func:`pid_is`. Each must be non-empty (an empty one matches everything), and at
    least one must hold a path separator: a bare ``sleep 30`` or ``time.sleep(120)`` is the command line of
    every such process on the box, so it cannot say that THIS process is the one a test spawned. A path under
    the test's own tmp dir does; so does a script path paired with a per-run nonce from the same command line."""
    if not expect or not all(isinstance(t, str) and t for t in expect):
        raise ValueError("pid_is needs at least one non-empty identity token")
    # A path token must name something: a lone separator is in every command line on the box.
    if not any(("/" in t or "\\" in t) and t.strip("/\\") for t in expect):
        raise ValueError(f"an identity token must hold a path unique to the spawned process, got {expect!r}")
    return expect


def pid_is(pid: object, *expect: str) -> bool:
    """Is *pid* a live process whose command line contains EVERY token of *expect*? ``False`` for anything that is
    not a positive int other than this process, for a process that is gone and for one whose command cannot be
    read. A token must be non-empty and one must hold a path separator (see :func:`_identity_tokens`), so a
    generic command line cannot vouch for a stranger.

    Windows compares case-folded with ``/`` and ``\\`` alike, because a path there is spelt either way. A process
    whose command line the kernel will not show us reads as not matching: nothing is signalled that we could not
    identify. That cannot hide a cleanup of a process a test spawned itself, which this user can always read.
    """
    tokens = _identity_tokens(expect)
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or pid == os.getpid():
        return False
    command = _command_text(pid)
    if not command:
        return False
    if not _POSIX:
        command = command.replace("\\", "/").casefold()
        tokens = tuple(t.replace("\\", "/").casefold() for t in tokens)
    return all(t in command for t in tokens)


def kill_if_identity(pid: object, *expect: str, sig: int = process_group.KILL_SIGNAL) -> bool:
    """Signal the ONE process *pid* only when it is still the process a test spawned: its live command
    line contains every token of *expect* (a path under the test's own tmp dir, or the script it ran plus a
    nonce from the same command line).

    For a kill whose pid came from a status or pid file, which outlives its process: by the time the test
    cleans up, the process may have exited and the number may belong to anything, a process of another
    test in this job (labrun gives each CI job its own PID namespace, where low pids are real processes)
    or of another job on a shared pool user. ``True`` when a signal was sent; ``False`` when nothing was
    (see :func:`pid_is`; or it exited since the read). Signals the process alone, not its group
    (nexus-xzorj); on Windows that is ``TerminateProcess`` of the one process.
    """
    if not pid_is(pid, *expect):
        return False
    try:
        os.kill(pid, sig)  # type: ignore[arg-type] — pid_is proved an int
    except OSError:  # exited since the read, or not ours to signal
        return False
    return True


def java_executable() -> Path:
    """The ``java`` launcher a test should run: ``$JAVA_HOME/bin/java`` (``java.exe`` on
    Windows) when ``JAVA_HOME`` is set, otherwise ``java`` from ``PATH`` (which honours
    ``PATHEXT``), otherwise the bare name."""
    home = os.environ.get("JAVA_HOME", "")
    if home:
        return Path(home) / "bin" / exe_name("java")
    return Path(shutil.which("java") or "java")


def java_available() -> bool:
    """Is :func:`java_executable` runnable? With ``JAVA_HOME`` set, the launcher under it must
    exist; without it, ``java`` must be on ``PATH``."""
    if os.environ.get("JAVA_HOME", ""):
        return java_executable().exists()
    return shutil.which("java") is not None


def pg_data_tempdir(prefix: str, *, parent_dir: str | None = None) -> str:
    """A directory for a throwaway PostgreSQL cluster of an integration fixture,
    provisioned the way the product provisions its own (``nexus.db.pg_provision``).

    With no *parent_dir* it is created under the substrate's root
    (``tests._engine_substrate.integration_cluster_dir``): tmpfs on Linux with the
    same gates and loud fallback, else the tempdir, and recorded so the sweep
    reaps it if the process is killed (nexus-942h9). The fixture appends
    :func:`integration_pg_conf` to ``postgresql.conf``. A caller that needs
    durability semantics, or a place of its own, passes *parent_dir*.

    On Windows, ``initdb`` and ``postgres`` drop to a restricted token on which Administrators
    is deny-only, and ``mkdtemp``'s ``0o700`` ACL grants only SYSTEM, Administrators and OWNER
    RIGHTS, so under an elevated session ``initdb`` fails with Permission denied.
    ``grant_user_tree_access`` adds an inheritable ACE for the user's own SID. POSIX: plain
    ``mkdtemp``.
    """
    if parent_dir is None:
        from tests._engine_substrate import integration_cluster_dir  # noqa: PLC0415 — deferred: _engine_substrate imports this module

        return integration_cluster_dir(prefix)
    path = tempfile.mkdtemp(prefix=prefix, dir=parent_dir)
    grant_user_tree_access(path)
    return path


def stop_and_remove_cluster(
    pg_ctl: str | os.PathLike[str],
    pgdata: str | os.PathLike[str],
    *,
    remove_dir: str | os.PathLike[str] | None = None,
    run: Callable[..., Any] = subprocess.run,
) -> None:
    """Teardown of a cluster made by :func:`pg_data_tempdir`: ``pg_ctl stop -m immediate``, then remove
    the directory. The removal is in a ``finally``: a ``pg_ctl`` that hangs past its 30 s timeout
    (``TimeoutExpired``) or cannot be launched must not leave the directory on the run's shared tmpfs
    root, where it holds RAM until the crash sweep (nexus-szyun). The exception still propagates, so a
    stuck postmaster is a loud teardown error, not a silent one.

    A timed-out stop and a stop that exits non-zero are both logged: the removal that follows then runs
    under a postmaster that may still be alive. It exits by itself once its ``postmaster.pid`` is gone, and nothing here waits for that.

    *remove_dir* is the directory to remove when it is not *pgdata* itself: ``pg_provision.provision(dir)``
    puts the cluster at ``<dir>/postgres`` and its credentials beside it, so a test that provisions on a
    :func:`pg_data_tempdir` dir stops ``<dir>/postgres`` and removes ``<dir>`` (nexus-0ajjm)."""
    try:
        done = run(
            [str(pg_ctl), "-D", str(pgdata), "stop", "-m", "immediate"],
            capture_output=True, text=True, timeout=30, check=False,
        )
        code = getattr(done, "returncode", 0)
        if code != 0:
            # A wrong -D, a postmaster that is not ours, a pg_ctl that cannot signal: the removal below still runs.
            _log.warning(
                "stop_and_remove_cluster.stop_failed", pgdata=str(pgdata), removing=str(remove_dir or pgdata),
                returncode=code, stderr=str(getattr(done, "stderr", "") or "")[-300:],
            )
    except subprocess.TimeoutExpired:
        _log.warning("stop_and_remove_cluster.stop_timed_out", pgdata=str(pgdata), removing=str(remove_dir or pgdata))
        raise
    finally:
        shutil.rmtree(remove_dir if remove_dir is not None else pgdata, ignore_errors=True)


def integration_pg_conf(pgdata: str) -> str:
    """The ``postgresql.conf`` lines an integration cluster made by
    :func:`pg_data_tempdir` appends: fsync off, and the WAL cap and mmap DSM when it
    lives on tmpfs (the substrate's conf, nexus-942h9)."""
    from tests._engine_substrate import integration_cluster_conf  # noqa: PLC0415 — deferred: _engine_substrate imports this module

    return integration_cluster_conf(pgdata)


def apply_reloadable_throwaway_conf(
    pg_ctl: str | os.PathLike[str],
    config_dir: str | os.PathLike[str],
    *,
    run: Callable[..., Any] = subprocess.run,
) -> str:
    """Give a cluster that ``pg_provision.provision(config_dir)`` already started the throwaway settings that a
    reload can apply (nexus-0ajjm): append :func:`tests._engine_substrate.reloadable_cluster_conf` to
    ``<config_dir>/postgres/postgresql.conf`` and ``pg_ctl reload``. ``wal_level`` and ``dynamic_shared_memory_type``
    need a restart, so those clusters keep provision's values. A reload that exits non-zero is logged, not raised: the
    cluster still works, only slower. Returns the text appended."""
    from tests._engine_substrate import reloadable_cluster_conf  # noqa: PLC0415 — deferred: _engine_substrate imports this module

    pgdata = Path(config_dir) / "postgres"
    conf_path = pgdata / "postgresql.conf"
    if not conf_path.is_file():  # not a provisioned cluster: appending would create a conf nothing reads
        raise FileNotFoundError(str(conf_path))
    conf = reloadable_cluster_conf(str(config_dir))
    with open(conf_path, "a", encoding="utf-8") as f:
        f.write("\n# nexus-0ajjm: throwaway settings, applied by reload\n" + conf)
    done = run([str(pg_ctl), "-D", str(pgdata), "reload"], capture_output=True, text=True, timeout=30, check=False)
    code = getattr(done, "returncode", 0)
    if code != 0:
        _log.warning("apply_reloadable_throwaway_conf.reload_failed", pgdata=str(pgdata), returncode=code,
                     stderr=str(getattr(done, "stderr", "") or "")[-300:])
    return conf


__all__ = [
    "apply_reloadable_throwaway_conf",
    "group_alive",
    "group_popen_kwargs",
    "java_available",
    "integration_pg_conf",
    "java_executable",
    "kill_group",
    "NEVER_ALIVE_PID",
    "pg_data_tempdir",
    "pid_alive",
    "popen_in_group",
    "stop_and_remove_cluster",
    "stop_group",
]
