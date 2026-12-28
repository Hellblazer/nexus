# SPDX-License-Identifier: AGPL-3.0-or-later
"""How the upgrade commands run PostgreSQL programs: interrupts, child environments, and one streamed child.

Shared by the below-17 repair (:mod:`nexus.db.pg_cluster_upgrade`) and the 17 to 19 job (nexus-3rc7t.15).
"""
from __future__ import annotations

import contextlib
import os
import signal
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import BinaryIO

import structlog

from nexus.daemon.service_registry import service_identity
from nexus.db import pg_provision
from nexus.util.nx_argv import argv_off_cwd, console_python
from nexus.util.process_group import contain, release, safe_killpg_group
from nexus.util.win_job import CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW, IS_WINDOWS as WINDOWS

_log = structlog.get_logger(__name__)


class Interrupted(KeyboardInterrupt):
    """A termination signal delivered during an upgrade, raised so the run unwinds through its cleanup."""


FATAL_SIGNALS = tuple(getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, name))


@contextlib.contextmanager
def signals_blocked() -> Iterator[None]:
    """Block the fatal signals while handlers are swapped, so a second signal cannot land between two
    ``signal.signal`` calls (review r2). A pending one is delivered when the mask is restored."""
    mask = getattr(signal, "pthread_sigmask", None)
    if mask is None:  # no POSIX signal masks (Windows)
        yield
        return
    previous = mask(signal.SIG_BLOCK, FATAL_SIGNALS)
    try:
        yield
    finally:
        mask(signal.SIG_SETMASK, previous)


@contextlib.contextmanager
def interrupts_raise() -> Iterator[None]:
    """For the block: SIGINT, SIGTERM and SIGHUP raise :class:`Interrupted` in the main thread.

    A signal whose disposition is already "ignore" is left alone (``nohup`` asked for exactly that).
    Off the main thread ``signal.signal`` refuses, and the block runs without handlers.
    """
    def handler(signum: int, _frame: object) -> None:
        raise Interrupted(signal.Signals(signum).name)

    saved: dict[int, object] = {}
    with signals_blocked():
        for sig in FATAL_SIGNALS:
            try:
                if signal.getsignal(sig) == signal.SIG_IGN:
                    continue
                saved[sig] = signal.signal(sig, handler)
            except (ValueError, OSError):
                break
    try:
        yield
    finally:
        with signals_blocked():
            for sig, previous in saved.items():
                with contextlib.suppress(ValueError, OSError):
                    signal.signal(sig, previous if previous is not None else signal.SIG_DFL)  # type: ignore[arg-type]


@contextlib.contextmanager
def interrupts_held() -> Iterator[None]:
    """For the block: SIGINT, SIGTERM and SIGHUP are ignored, so a cleanup cannot be cut in half."""
    saved: dict[int, object] = {}
    with signals_blocked():
        for sig in FATAL_SIGNALS:
            try:
                saved[sig] = signal.signal(sig, signal.SIG_IGN)
            except (ValueError, OSError):
                break
    try:
        yield
    finally:
        with signals_blocked():
            for sig, previous in saved.items():
                with contextlib.suppress(ValueError, OSError):
                    signal.signal(sig, previous if previous is not None else signal.SIG_DFL)  # type: ignore[arg-type]


def child_env(password: str | None = None) -> dict[str, str]:
    """A CHILD environment: the inherited one without any PGPASSWORD, plus *password* when given."""
    env = {k: v for k, v in os.environ.items() if k != "PGPASSWORD"}
    if password:
        env["PGPASSWORD"] = password
    return env


def pg_env(password: str | None = None) -> dict[str, str]:
    """A child environment with no inherited ``PG*`` variable at all (``PGHOSTADDR`` or ``PGSERVICE`` would send a
    program to another server), messages in the C locale, and *password* as ``PGPASSWORD`` when given."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    env["LC_ALL"] = "C"
    if password:
        env["PGPASSWORD"] = password
    return env


class ProgramFailed(RuntimeError):
    """A program exited non-zero, timed out or could not start. The message carries the scrubbed tail."""


# Only the CLI owns the kill-on-close Job Object. Block the launcher until assignment
# succeeds, so even an immediate crash cannot leave an uncontained pg_upgrade or JVM.
# Ignore the group's CTRL_BREAK in the launcher while its child shuts down.
_WINDOWS_LAUNCHER: str = """
import signal, subprocess, sys
signal.signal(signal.SIGBREAK, signal.SIG_IGN)
if sys.stdin.buffer.read(1) != b'1':
    sys.exit(1)
sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL))
"""


def spawn_program(
    argv: Sequence[str], *, cwd: Path, env: dict[str, str], stdout: int | BinaryIO,
) -> tuple[subprocess.Popen[bytes], int | None]:
    """Spawn an isolated program. The caller owns the returned Windows job until release."""
    if not WINDOWS:
        return subprocess.Popen(
            argv_off_cwd(argv), cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.STDOUT,
            start_new_session=True,
        ), None
    # A venv's python.exe may itself spawn a child before assignment. Use the real interpreter.
    python = console_python(getattr(sys, "_base_executable", sys.executable))
    proc = subprocess.Popen(
        argv_off_cwd([python, "-I", "-S", "-c", _WINDOWS_LAUNCHER, *argv_off_cwd(argv)]),
        cwd=cwd, env=env,
        stdin=subprocess.PIPE, stdout=stdout, stderr=subprocess.STDOUT,
        creationflags=CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
    )
    job = None
    try:
        assert proc.stdin is not None
        with proc.stdin:
            job = contain(proc)
            if job is None:
                raise ProgramFailed("could not contain the migration program in a Windows Job Object")
            proc.stdin.write(b"1")
        return proc, job
    except BaseException:
        if job is None:
            proc.kill()
        else:
            release(job)
        proc.wait(timeout=30)
        raise


def run_program(
    argv: Sequence[str],
    *,
    cwd: Path,
    password: str | None,
    timeout: float,
    log_path: Path,
    on_line: Callable[[str], None] | None = None,
    on_spawn: Callable[[int], None] | None = None,
) -> str:
    """Run one PostgreSQL program in its own process group, stream its output (scrubbed of *password*) to
    *on_line* and to *log_path*, and return it. *on_spawn* gets the pid before anything is read.

    Raises :class:`ProgramFailed` on a non-zero exit, a timeout or a failed start. On any other exception
    (an interrupt included) the whole group is killed and reaped before it propagates.
    """
    name = Path(argv[0]).name
    env = pg_provision._bundle_lib_env(list(argv), pg_env(password))  # noqa: SLF001 - relocatable bundle libraries
    if WINDOWS and name.lower() == "pg_upgrade.exe":
        # Both managed clusters listen only on IPv4 loopback. Avoid a
        # localhost lookup that also offers ::1 to libpq's parallel checks.
        env["PGHOSTADDR"] = "127.0.0.1"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []

    def scrub(text: str) -> str:
        return text.replace(password, "***") if password else text

    try:
        proc, job = spawn_program(argv, cwd=cwd, env=env, stdout=subprocess.PIPE)
    except OSError as exc:
        raise ProgramFailed(f"{name} could not start: {exc}") from None
    try:
        if on_spawn is not None:
            on_spawn(proc.pid)

        def read() -> None:
            assert proc.stdout is not None
            with log_path.open("a", encoding="utf-8") as log:
                for raw in proc.stdout:
                    line = scrub(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
                    lines.append(line)
                    log.write(line + "\n")
                    log.flush()
                    if on_line is not None:
                        on_line(line)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ProgramFailed(f"{name} did not finish within {timeout:.0f} s (log: {log_path})") from None
    except BaseException:
        if job is None:
            _kill(proc)
        raise
    finally:
        if job is not None:
            release(job)
            proc.wait(timeout=30)
    # A server the program left running may hold the pipe open, so the wait for the last lines is bounded.
    reader.join(timeout=30)
    if code != 0:
        tail = "\n".join(lines[-25:])
        raise ProgramFailed(f"{name} exited {code} (log: {log_path}):\n{tail}")
    return "\n".join(lines)


def _kill(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        safe_killpg_group(proc.pid)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=30)


@contextlib.contextmanager
def unix_socket_to_tcp(path: Path, host: str, port: int) -> Iterator[None]:
    """For the block, serve a Unix socket at *path* whose connections go to ``host:port``.

    ``pg_upgrade --check`` of a RUNNING cluster finds its socket directory in ``postmaster.pid``; nx clusters
    listen on TCP only (``unix_socket_directories = ''``), so it connects to the default socket path and finds
    nothing (measured 2026-12-25 with the 17.12 and 19.0 bundles; ``PGHOST`` is discarded, and ``PGHOSTADDR``
    breaks the new cluster's own socket). This puts a socket there for the check. Every byte goes to the same
    TCP port any local user can already reach, and the server still asks for the password.

    Raises :class:`ProgramFailed` when something else already serves *path*.
    """
    _clear_stale_socket(path)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous = os.umask(0o077)
    try:
        server.bind(str(path))
    except OSError as exc:
        server.close()
        raise ProgramFailed(f"cannot listen on {path}: {exc}") from None
    finally:
        os.umask(previous)
    stop = threading.Event()
    peers: list[socket.socket] = []

    def pump(source: socket.socket, sink: socket.socket) -> None:
        with contextlib.suppress(OSError):
            while data := source.recv(65536):
                sink.sendall(data)
        with contextlib.suppress(OSError):
            sink.shutdown(socket.SHUT_WR)

    def serve() -> None:
        while not stop.is_set():
            try:
                client, _ = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            client.settimeout(None)
            try:
                upstream = socket.create_connection((host, port), timeout=10)
            except OSError as exc:
                _log.warning("pg_upgrade_socket_forward_failed", error=str(exc))
                client.close()
                continue
            upstream.settimeout(None)
            peers.extend((client, upstream))
            for source, sink in ((client, upstream), (upstream, client)):
                threading.Thread(target=pump, args=(source, sink), daemon=True).start()

    server.listen(16)
    server.settimeout(0.2)
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)
        for conn in (server, *peers):
            with contextlib.suppress(OSError):
                conn.close()
        with contextlib.suppress(FileNotFoundError):
            path.unlink()


def _clear_stale_socket(path: Path) -> None:
    """Remove a socket file nothing listens on; refuse one that answers, or that is another user's."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.settimeout(5)
        probe.connect(str(path))
    except ConnectionRefusedError:
        pass
    except OSError as exc:
        raise ProgramFailed(f"{path} exists and cannot be checked: {exc}") from None
    else:
        raise ProgramFailed(f"another server is listening on {path}: stop it, then run this again")
    finally:
        probe.close()
    if sys.platform != "win32" and str(info.st_uid) != service_identity():
        raise ProgramFailed(f"{path} belongs to another user: remove it, then run this again")
    path.unlink(missing_ok=True)
