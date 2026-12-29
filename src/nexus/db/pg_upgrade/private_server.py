# SPDX-License-Identifier: AGPL-3.0-or-later
"""A PostgreSQL server of the migration's own, and the psql runner it is read with (nexus-3rc7t.11).

Validation of a migrated cluster runs on a server that nothing else is using: a port of its own, chosen by binding
port 0 and never the live cluster's, a private socket directory, no autovacuum, and a cluster that must not already
be running. :class:`PrivateServer` starts and stops it and keeps its log. :class:`PsqlRunner` is the
:class:`QueryRunner` over it; the same runner reads the source cluster when the manifest is taken.

**No server left behind.** A SIGINT, SIGTERM or SIGHUP stops the server and removes its socket directory before the signal
is passed on (main thread only: elsewhere no handler can be set).
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

import structlog

from nexus.bounded_subprocess import run_bounded
from nexus.db import pg_provision
from nexus.db.pg_upgrade import runner
from nexus.util import win_job

_log = structlog.get_logger(__name__)

#: The server's log, in the work directory. Never removed here: a failed validation is diagnosed from it.
LOG_NAME: str = "private-server.log"

#: How long ``pg_ctl`` waits for the server to accept or to stop connections.
_CTL_WAIT_S: int = 300

#: One statement's bound. ``bt_index_check`` with the heap check reads a whole table, so it is generous.
_STATEMENT_TIMEOUT_S: float = 3600.0

#: ``pg_ctl status``: no server is running in the data directory.
_NOT_RUNNING: int = 3

_SOCKET_ROOT: Path = Path("/tmp")

#: What every session is set to, so two clusters render the same values the same way, a role that row security
#: applies to gets an error instead of a filtered answer, and no name resolves through a search path.
_SESSION: Mapping[str, str] = {
    "row_security": "off",
    "statement_timeout": "0",
    "search_path": "pg_catalog",
    "TimeZone": "UTC",
    "DateStyle": "ISO",
    "bytea_output": "hex",
    "extra_float_digits": "1",
    "client_min_messages": "warning",
}

_SQLSTATE = re.compile(r"(?:ERROR|FATAL|PANIC):\s+([0-9A-Z]{5}):\s*(.*)")


class SqlError(Exception):
    """The server ran the statement and refused it."""

    def __init__(self, message: str, sqlstate: str = "") -> None:
        super().__init__(f"{sqlstate}: {message}" if sqlstate else message)
        self.sqlstate = sqlstate


class RunnerError(Exception):
    """No answer came back: the server is gone, the statement timed out, or psql could not run."""


class PrivateServerError(Exception):
    """The private server could not be started, or could not be stopped."""


class QueryRunner(Protocol):
    """What validation reads a cluster through. Each method runs in *database*, one session per call.

    *without_indexes* (quoted, qualified names) are dropped for the one statement, inside a transaction that is
    rolled back, so the planner has to do without them and the cluster keeps them.
    """

    def rows(
        self, database: str, sql: str, settings: Mapping[str, str] | None = None,
        *, without_indexes: Sequence[str] = (),
    ) -> list[dict[str, Any]]:
        """The rows of one ``SELECT``, in its order, each a column-name to value mapping."""
        ...

    def explain(
        self, database: str, sql: str, settings: Mapping[str, str] | None = None,
        *, without_indexes: Sequence[str] = (),
    ) -> list[Any]:
        """The JSON plan of one ``SELECT``."""
        ...

    def execute(self, database: str, sql: str) -> None:
        """Run a statement whose result is not read."""
        ...


def _clean_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The inherited environment without any ``PG*`` variable, plus *extra*. ``PGHOSTADDR`` or ``PGSERVICE`` would
    send a connection somewhere else, which here means the live cluster."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    env.update(extra or {})
    return env


class PsqlRunner:
    """A :class:`QueryRunner` over ``psql``, over loopback TCP with the password in the child environment only."""

    def __init__(
        self,
        psql: Path,
        *,
        port: int,
        user: str,
        password: str,
        host: str = "127.0.0.1",
        timeout: float = _STATEMENT_TIMEOUT_S,
        run: Callable[..., subprocess.CompletedProcess] = run_bounded,
    ) -> None:
        self._psql = psql
        self._port = port
        self._user = user
        self._password = password
        self._host = host
        self._timeout = timeout
        self._run = run

    def rows(
        self, database: str, sql: str, settings: Mapping[str, str] | None = None,
        *, without_indexes: Sequence[str] = (),
    ) -> list[dict[str, Any]]:
        out = self._script(database, f"SELECT row_to_json(_nxv) FROM (\n{sql}\n) _nxv", settings, without_indexes)
        return [json.loads(line) for line in out.splitlines() if line.strip()]

    def explain(
        self, database: str, sql: str, settings: Mapping[str, str] | None = None,
        *, without_indexes: Sequence[str] = (),
    ) -> list[Any]:
        return json.loads(self._script(database, f"EXPLAIN (FORMAT JSON, COSTS OFF)\n{sql}", settings, without_indexes))

    def execute(self, database: str, sql: str) -> None:
        self._script(database, sql, None)

    def _script(
        self, database: str, sql: str, settings: Mapping[str, str] | None, without_indexes: Sequence[str] = (),
    ) -> str:
        argv = [
            str(self._psql), "-X", "-w", "-q", "-t", "-A", "-h", self._host, "-p", str(self._port),
            "-U", self._user, "-d", database, "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose", "-f", "-",
        ]
        env = pg_provision._bundle_lib_env(argv, _clean_env({"PGPASSWORD": self._password, "PGCLIENTENCODING": "UTF8"}))
        session = {**_SESSION, **(settings or {})}
        preamble = "".join(f"SET {name} = {pg_provision._sql_literal(value)};\n" for name, value in session.items())
        body = f"{sql.rstrip().rstrip(';')};\n"
        if without_indexes:
            # A statement refused inside it ends the session, which rolls the drop back too.
            drops = "".join(f"DROP INDEX {name};\n" for name in without_indexes)
            body = f"BEGIN;\n{drops}{body}ROLLBACK;\n"
        script = f"{preamble}{body}"
        try:
            done = self._run(argv, env=env, input=script, timeout=self._timeout)
        except subprocess.TimeoutExpired:
            raise RunnerError(f"psql did not finish within {self._timeout:.0f} s") from None
        except OSError as exc:
            raise RunnerError(f"psql could not run: {type(exc).__name__}: {exc}") from None
        if done.returncode == 0:
            return done.stdout
        stderr = (done.stderr or "").strip()
        # 3 is a statement of the script refused under ON_ERROR_STOP; 1 and 2 are psql's own failure and a lost or
        # refused connection, after which no later answer would mean anything.
        if done.returncode == 3:
            found = _SQLSTATE.search(stderr)
            if found:
                raise SqlError(found.group(2).strip(), found.group(1))
            raise SqlError(stderr[-500:])
        raise RunnerError(f"psql exit {done.returncode}: {stderr[-500:]}")


class _Terminated(KeyboardInterrupt):
    """A SIGINT, SIGTERM or SIGHUP, raised so the private server is stopped on the way out."""


class _StopSignals:
    """SIGINT, SIGTERM and SIGHUP while a private server is up: raised as :class:`_Terminated`, or only noted inside
    :meth:`held`. :meth:`release` puts the earlier handlers back and sends the signal again, so the process ends, or
    its own handler runs, as it would have. An ignored signal stays ignored (``nohup``)."""

    def __init__(self) -> None:
        self.received: int | None = None
        self._holds = 0
        self._previous: dict[int, Any] = {}

    def install(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            signum = getattr(signal, name, None)
            if signum is not None and signal.getsignal(signum) != signal.SIG_IGN:
                self._previous[signum] = signal.signal(signum, self._handle)

    def _handle(self, signum: int, _frame: object) -> None:
        if self.received is not None:
            return  # the cleanup the first one began is not interrupted by a second
        self.received = signum
        if not self._holds:
            raise _Terminated(signum)

    @contextlib.contextmanager
    def held(self) -> Iterator[None]:
        self._holds += 1
        try:
            yield
        finally:
            self._holds -= 1

    def deliver(self) -> None:
        """Raise for a signal that arrived while held."""
        if self.received is not None:
            raise _Terminated(self.received)

    def release(self) -> None:
        previous, self._previous = self._previous, {}
        for signum, handler in previous.items():
            signal.signal(signum, signal.SIG_DFL if handler is None else handler)
        received, self.received = self.received, None
        if received is not None:
            _log.warning("pg_validate_server_terminated", signum=received)
            handler = previous[received]
            if received == signal.SIGINT and callable(handler):
                # On Windows raise_signal(SIGINT) can deliver Ctrl-C asynchronously.
                handler(received, None)
            else:
                signal.raise_signal(received)


def private_port(avoid: Iterable[int], find: Callable[[], int] | None = None) -> int:
    """Get a spare loopback port, excluding even a stopped cluster's reserved port."""
    excluded = frozenset(avoid)
    find = find or pg_provision._find_free_port
    for _ in range(50):
        port = find()
        if port not in excluded:
            return port
    raise PrivateServerError(f"no free port outside {sorted(excluded)}")


@contextlib.contextmanager
def server_lifetime(start: Callable[[], None], stop: Callable[[], None]) -> Iterator[None]:
    """Defer interrupts during startup and shutdown. Always stop before passing a signal on."""
    signals = _StopSignals()
    signals.install()
    try:
        try:
            with signals.held():
                start()
            signals.deliver()
            yield
        finally:
            with signals.held():
                stop()
    finally:
        signals.release()


def windows_start(
    argv: list[str], *, env: dict[str, str], timeout: float,
) -> subprocess.CompletedProcess[str]:
    """Contain pg_ctl and its postmaster until pg_ctl -w confirms readiness.

    Before the PID file exists, status cannot tell a late start from a stopped
    cluster. The gated launcher puts the whole tree in the job before pg_ctl
    runs. After readiness the ordinary stop and crash recovery own the server.
    """
    try:
        proc, job = runner.spawn_program(argv, cwd=Path.cwd(), env=env, stdout=subprocess.DEVNULL)
    except runner.ProgramFailed as exc:
        raise subprocess.SubprocessError(str(exc)) from None
    try:
        code = proc.wait(timeout=timeout)
        if code == 0 and not win_job.clear_kill_on_close(job):
            raise subprocess.SubprocessError("could not release the private PostgreSQL server from its startup job")
        return subprocess.CompletedProcess(argv, code, "", "")
    finally:
        if not win_job.close_job(job):
            raise subprocess.SubprocessError("could not close the private PostgreSQL startup job")
        proc.wait(timeout=30)


class PrivateServer:
    """``with PrivateServer(bins, pgdata, workdir) as server:`` runs *pgdata* on ``server.port`` until the block ends.

    *avoid_ports* are ports the new one must differ from (the live cluster's, which is free while that cluster is
    stopped and so could be handed out). Raises :class:`PrivateServerError` when *pgdata* already has a running
    server, when the start fails, and when the server is still running after both stop modes.
    """

    def __init__(
        self,
        bins: Any,
        pgdata: Path,
        workdir: Path,
        *,
        avoid_ports: Iterable[int] = (),
        port_finder: Callable[[], int] | None = None,
        run: Callable[..., subprocess.CompletedProcess] = run_bounded,
    ) -> None:
        self._pg_ctl = bins.pg_ctl
        self._pgdata = pgdata
        self._workdir = workdir
        self._avoid = frozenset(avoid_ports)
        self._find_port = port_finder or pg_provision._find_free_port
        self._run = run
        self.log_path = workdir / LOG_NAME
        self.port = 0
        self.socket_dir: Path | None = None

    def __enter__(self) -> PrivateServer:
        if not (self._pgdata / "PG_VERSION").is_file():
            raise PrivateServerError(f"{self._pgdata} holds no PostgreSQL cluster")
        self._workdir.mkdir(parents=True, exist_ok=True)
        state = self._status()
        if state == 0:
            raise PrivateServerError(f"a server is already running in {self._pgdata}; it is not this one to use")
        if state != _NOT_RUNNING:
            raise PrivateServerError(f"pg_ctl status on {self._pgdata} returned {state}")
        self.port = private_port(self._avoid, self._find_port)
        self._lifetime = server_lifetime(self._start, self.stop)
        self._lifetime.__enter__()
        return self

    def _start(self) -> None:
        options = f"-p {self.port} -c listen_addresses=127.0.0.1 -c autovacuum=off -c logging_collector=off"
        if sys.platform != "win32":
            # A short directory: a unix socket path has about 100 bytes to fit in.
            self.socket_dir = Path(tempfile.mkdtemp(prefix="nxv.", dir=_SOCKET_ROOT if _SOCKET_ROOT.is_dir() else None))
            options += f" -c unix_socket_directories={shlex.quote(str(self.socket_dir))}"
        else:
            options += " -c unix_socket_directories="
        done = self._ctl("-l", str(self.log_path), "-o", options, "-w", "-t", str(_CTL_WAIT_S), "start")
        if done.returncode != 0:
            raise PrivateServerError(
                f"the private server did not start (pg_ctl exit {done.returncode}): "
                f"{(done.stderr or '').strip()[-300:]}\nLog {self.log_path}:\n{self._log_tail()}"
            )

        _log.info("pg_validate_server_started", port=self.port, pgdata=str(self._pgdata))

    def __exit__(self, *exc: Any) -> None:
        self._lifetime.__exit__(*exc)

    def stop(self) -> None:
        """Stop the server this object started: ``fast``, then ``immediate``. Raises when it is still running."""
        try:
            for mode in ("fast", "immediate"):
                if self._status() == _NOT_RUNNING:
                    return
                done = self._ctl("-m", mode, "-w", "-t", str(_CTL_WAIT_S), "stop")
                if done.returncode != 0:
                    _log.warning("pg_validate_server_stop_failed", mode=mode, stderr=(done.stderr or "")[-300:])
            if self._status() != _NOT_RUNNING:
                raise PrivateServerError(f"the private server in {self._pgdata} is still running after a stop")
        finally:
            if self.socket_dir is not None:
                shutil.rmtree(self.socket_dir, ignore_errors=True)

    def _status(self) -> int:
        return self._ctl("status").returncode

    def _ctl(self, *args: str) -> subprocess.CompletedProcess:
        argv = [str(self._pg_ctl), "-D", str(self._pgdata), *args]
        env = pg_provision._bundle_lib_env(argv, _clean_env())
        try:
            if sys.platform == "win32" and args[-1] == "start" and self._run is run_bounded:
                return windows_start(argv, env=env, timeout=_CTL_WAIT_S + 60)
            return self._run(argv, env=env, timeout=_CTL_WAIT_S + 60)
        except (subprocess.SubprocessError, OSError) as exc:
            raise PrivateServerError(f"pg_ctl {args[-1]} could not finish: {type(exc).__name__}") from None

    def _log_tail(self, lines: int = 20) -> str:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "(no log)"
        return "\n".join(text.splitlines()[-lines:])
