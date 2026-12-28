# SPDX-License-Identifier: AGPL-3.0-or-later
"""``verify_backup``: does a local ``nx backup`` archive restore, whole? (nexus-3rc7t.38)

PG19 ``--finalize`` deletes the PostgreSQL 17 copy only on a backup this passes. It restores the archive into a
PostgreSQL cluster made for the purpose (its own directory, port and socket directory, thrown away afterwards)
and holds the result to the manifest ``nx backup`` wrote beside the archive: the SHA-256, the PostgreSQL major
and every table's row count. It never touches a running cluster: all it reads is the archive and its manifest.

**Fail closed.** :func:`verify_backup` returns only for a backup that restored and matched. Everything else, an
unforeseen error included, raises :class:`BackupVerificationError` naming every failure. Only an interrupt
propagates as itself (the scratch cluster is stopped first).

**No server left behind.** The scratch cluster holds a copy of the data. A SIGTERM or SIGHUP stops and removes it
before the signal is passed on (main thread only: elsewhere no handler can be set). A verifier that was killed
outright leaves it running, and the next :func:`verify_backup` with the same work directory stops and removes it.

It runs no backup, and does not import the module that does.
"""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import structlog

from nexus.backup.manifest import (
    BackupManifest,
    ManifestError,
    count_tables,
    manifest_path,
    read_manifest,
    sha256_file,
)
from nexus.bounded_subprocess import run_bounded
from nexus.redact import redact_credentials

_log = structlog.get_logger(__name__)

#: The scratch cluster's superuser. Every role the dump names is created beside it, without login, and a
#: superuser where the source's was.
_SUPERUSER = "nx_verify"
_DBNAME = "nx_restored"
#: ``pg_restore`` rebuilds every index, HNSW included, so this is a backstop for a hang, not a budget.
_RESTORE_TIMEOUT_S = 6 * 3600.0
_PSQL_TIMEOUT_S = 3600.0
_STOP_TIMEOUT_S = 120.0
#: No process id is larger (``pid_t``), and ``os.kill`` raises on a larger number.
_MAX_PID = 2**31 - 1
#: Start attempts: the port is free when chosen and may be taken before the server binds it.
_START_ATTEMPTS = 3
_SOCKET_ROOT = Path("/tmp")
_SOCKET_PREFIX = "nxbv."
#: In the scratch directory: where its socket directory is, for whoever removes it.
_SOCKET_RECORD = "socket_dir"
_SCRATCH_PREFIX = "backup-verify-"
#: A scratch directory's name carries the pid of the verifier that owns it, from the moment it exists.
_SCRATCH_NAME = re.compile(r"backup-verify-(\d+)-\w+")
#: A postmaster's command line, as ``pg_ctl`` starts it.
_POSTMASTER = re.compile(r'(?:^|/)postgres(?:\.exe)?"?\s+-D\s')
#: A cluster that is thrown away needs no durability.
_SCRATCH_CONF = """
listen_addresses = '127.0.0.1'
fsync = off
full_page_writes = off
synchronous_commit = off
autovacuum = off
wal_level = minimal
max_wal_size = '128MB'
max_wal_senders = 0
logging_collector = off
max_locks_per_transaction = 256
maintenance_work_mem = '256MB'
"""
_DETAIL_LINES = 12


@dataclass(frozen=True)
class Failure:
    """One reason a backup did not verify. *code* is stable and is one of:

    ``archive_missing``, ``manifest_missing``, ``manifest_unreadable``, ``nothing_to_verify`` (the manifest lists
    no table), ``sha256_mismatch``, ``pg_tools_unavailable``, ``pg_tools_too_old`` (than the dumped cluster),
    ``pg_major_mismatch`` (the manifest against the archive's own header), ``scratch_cluster_failed``,
    ``restore_failed``, ``count_failed``, ``table_missing``, ``table_unexpected``, ``row_count_mismatch``,
    ``scratch_cleanup_failed``, ``verify_error`` (anything unforeseen).
    """

    code: str
    detail: str


class BackupVerificationError(Exception):
    """The backup did not verify. ``failures`` holds every reason, each a :class:`Failure`."""

    def __init__(self, archive: Path, failures: Sequence[Failure]) -> None:
        self.archive = archive
        self.failures = tuple(failures)
        reasons = "\n".join(f"  {f.code}: {f.detail}" for f in self.failures)
        super().__init__(f"the backup {archive} did not verify:\n{reasons}")


@dataclass(frozen=True)
class VerifiedBackup:
    """What a backup that verified is a backup of.

    * ``major``: the PostgreSQL major of the dumped cluster (checked against the archive's own header).
    * ``system_identifier``: the dumped cluster's, as ``pg_control_system()`` reported it. From the manifest: a
      restored copy has an identifier of its own, so compare this with one read from the live cluster.
    * ``created_at``: epoch seconds, taken just before the dumped snapshot was, so it is never later than the data.
    * ``tables_checked`` / ``rows_checked``: what was restored and compared; never zero tables.
    """

    major: int
    system_identifier: str
    created_at: float
    tables_checked: int
    rows_checked: int


class _Stop(Exception):
    """Verification cannot go on; carries the one failure."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.failure = Failure(code, detail)


def _tail(text: str | None) -> str:
    lines = redact_credentials((text or "").strip()).splitlines()
    return "\n".join(lines[:_DETAIL_LINES])


class _ScratchCluster:
    """A new cluster in *root*, served on a port of its own with a private socket directory, until :meth:`stop`."""

    def __init__(self, bins: object, root: Path) -> None:
        self.bins = bins
        self.root = root
        self.pgdata = root / "data"
        self.port = 0
        self.socket_dir: Path | None = None
        self._password = secrets.token_hex(24)

    def start(self) -> None:
        from nexus.db import pg_provision as pgp  # noqa: PLC0415 - deferred: heavy import

        pgp._init_cluster(self.bins, self.pgdata, _SUPERUSER, superuser_password=self._password)  # noqa: SLF001
        sockets = ""
        if os.name != "nt":
            # short: a unix socket path has about 100 bytes to fit in
            self.socket_dir = Path(tempfile.mkdtemp(
                prefix=_SOCKET_PREFIX, dir=_SOCKET_ROOT if _SOCKET_ROOT.is_dir() else None,
            ))
            (self.root / _SOCKET_RECORD).write_text(str(self.socket_dir), encoding="utf-8")
            sockets = str(self.socket_dir).replace("'", "''")
        conf = self.pgdata / "postgresql.conf"
        base = conf.read_text(encoding="utf-8")
        for attempt in range(1, _START_ATTEMPTS + 1):
            self.port = pgp._find_free_port()  # noqa: SLF001 - bound on port 0
            conf.write_text(
                f"{base}{_SCRATCH_CONF}port = {self.port}\nunix_socket_directories = '{sockets}'\n",
                encoding="utf-8",
            )
            try:
                pgp._start_cluster(self.bins, self.pgdata, self.port)  # noqa: SLF001
                return
            except (subprocess.SubprocessError, pgp.PgStartError):
                if attempt == _START_ATTEMPTS:
                    raise

    def env(self) -> dict[str, str]:
        """No inherited ``PG*`` variable: ``PGHOSTADDR`` or ``PGSERVICE`` would point a connection at another
        server."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        env["PGPASSWORD"] = self._password
        env["PGCLIENTENCODING"] = "UTF8"
        return env

    def client(self, tool: Path, *args: str, timeout: float, script: str | None = None) -> subprocess.CompletedProcess:
        from nexus.db.pg_provision import _bundle_lib_env  # noqa: PLC0415 - as above

        argv = [str(tool), "-w", "-h", "127.0.0.1", "-p", str(self.port), "-U", _SUPERUSER, *args]
        return run_bounded(
            argv, input=script, timeout=timeout, env=_bundle_lib_env(argv, self.env()), kill_on_interrupt=True,
        )

    def psql(self, database: str, script: str) -> str:
        proc = self.client(
            self.bins.psql, "-X", "-q", "-t", "-A", "-d", database, "-v", "ON_ERROR_STOP=1", "-f", "-",
            timeout=_PSQL_TIMEOUT_S, script=script,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"psql exit {proc.returncode}: {_tail(proc.stderr)}")
        return proc.stdout

    def stop(self) -> str | None:
        """Stop the server and remove its directories. None when done, else what was left and why."""
        return _remove_scratch(self.root)


def _stop_postmaster(pgdata: Path) -> str | None:
    """Stop the postmaster serving *pgdata*, by the pid in its ``postmaster.pid``. That pid is signalled only when
    the file names this data directory and the process is a postmaster started on it. None when none is running,
    else why one may be (a file that cannot be read or understood is such a case)."""
    from nexus.daemon import service_registry as registry  # noqa: PLC0415 - deferred: heavy import

    try:
        lines = (pgdata / "postmaster.pid").read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"cannot read {pgdata / 'postmaster.pid'}: {type(exc).__name__}"
    try:
        pid, datadir = int(lines[0]), Path(lines[1])
    except (IndexError, ValueError):
        # half written, so it does not say that none is running
        return f"{pgdata / 'postmaster.pid'} does not name a process and its data directory; a server may be running"
    standalone, pid = pid < 0, abs(pid)  # a standalone backend writes its pid negated
    if pid == 0 or pid > _MAX_PID:
        return f"{pgdata / 'postmaster.pid'} names no process; a server may be running"
    if not registry.pid_running(pid):
        return None
    if datadir.resolve() != pgdata.resolve():
        return f"{pgdata / 'postmaster.pid'} names another data directory ({datadir}); pid {pid} was left alone"
    command = registry.process_command(pid).replace("\\", "/")
    if not command:
        if not registry.pid_running(pid):
            return None
        return f"the command line of pid {pid} cannot be read; it was left alone"
    # the scratch directory's own name is unique, however the path to it is spelled
    if (not standalone and _POSTMASTER.search(command) is None) or pgdata.parent.name not in command:
        return None  # the postmaster is gone and its pid has been given to another process
    try:
        if os.name != "nt":
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGQUIT)  # PostgreSQL's immediate shutdown
            if not registry.wait_for_exit([pid], timeout_s=_STOP_TIMEOUT_S):
                return None
        registry.hard_kill_pid(pid)
    except OSError as exc:
        return f"the postmaster pid {pid} of {pgdata} cannot be signalled: {type(exc).__name__}"
    if registry.wait_for_exit([pid], timeout_s=_STOP_TIMEOUT_S):
        return f"the postmaster pid {pid} of {pgdata} is still running"
    return None


def _remove_scratch(root: Path) -> str | None:
    """Stop the server of the scratch directory *root* and remove it and its socket directory. None when done, else
    what was left and why; a directory whose server may still run stays."""
    left = _stop_postmaster(root / "data")
    if left is not None:
        return f"{left}. Once no PostgreSQL is running on it, delete {root}"
    with contextlib.suppress(OSError):
        sockets = Path((root / _SOCKET_RECORD).read_text(encoding="utf-8").strip())
        if sockets.name.startswith(_SOCKET_PREFIX) and not sockets.is_symlink():
            shutil.rmtree(sockets)
    with contextlib.suppress(OSError):
        shutil.rmtree(root)
    return f"{root} could not be removed" if root.exists() else None


def dead_scratch(base: Path) -> list[Path]:
    """What a verifier that was killed left under *base*: the scratch directories whose owning pid is not running."""
    from nexus.daemon.service_registry import pid_running  # noqa: PLC0415 - as above

    found = []
    for root in sorted(base.glob(f"{_SCRATCH_PREFIX}*")):
        named = _SCRATCH_NAME.fullmatch(root.name)
        if named is not None and not root.is_symlink() and root.is_dir() and not pid_running(int(named[1])):
            found.append(root)
    return found


def sweep_dead_scratch(base: Path) -> None:
    """Remove :func:`dead_scratch` of *base*, stopping a server still on one."""
    for root in dead_scratch(base):
        left = _remove_scratch(root)
        if left is None:
            _log.info("backup_verify_leftover_removed", root=str(root))
        else:
            _log.warning("backup_verify_leftover_kept", detail=left)


class _Terminated(KeyboardInterrupt):
    """A SIGTERM or SIGHUP, raised so the scratch cluster is stopped on the way out."""


class _ScratchSignals:
    """What the handlers of :func:`_scratch_signals` saw. Inside :meth:`held` a signal is only noted."""

    def __init__(self) -> None:
        self.received: int | None = None
        self._holds = 0

    def handle(self, signum: int, _frame: object) -> None:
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


@contextlib.contextmanager
def _scratch_signals() -> Iterator[_ScratchSignals]:
    """SIGTERM and SIGHUP raise (or are held) while inside; on the way out the earlier handlers are put back and the
    signal is sent again, so the process ends, or its own handler runs, as it would have. An ignored signal stays
    ignored (``nohup``)."""
    signals = _ScratchSignals()
    previous: dict[int, object] = {}
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP"):
            signum = getattr(signal, name, None)
            if signum is not None and signal.getsignal(signum) != signal.SIG_IGN:
                previous[signum] = signal.signal(signum, signals.handle)
    try:
        yield signals
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, signal.SIG_DFL if handler is None else handler)
        if signals.received is not None:
            _log.warning("backup_verify_terminated", signum=signals.received)
            signal.raise_signal(signals.received)


def _run_pg_restore_info(pg_restore: Path, *args: str) -> str:
    """``pg_restore --version`` or ``-l``: its standard output, or :class:`_Stop`."""
    from nexus.db import pg_provision as pgp  # noqa: PLC0415 - deferred: heavy import

    try:
        return pgp._run([str(pg_restore), *args], timeout=_STOP_TIMEOUT_S).stdout or ""  # noqa: SLF001
    except subprocess.CalledProcessError as exc:
        raise _Stop("restore_failed", f"pg_restore {args[0]} exit {exc.returncode}: {_tail(exc.stderr)}") from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise _Stop("pg_tools_unavailable", f"{pg_restore} does not run: {type(exc).__name__}") from None


def _find_tools(config_dir: Path | None, archive: Path, manifest: BackupManifest) -> tuple[object, Path]:
    """The bundle's binaries and ``pg_restore``, new enough for the dump, with the archive's header read by it."""
    from nexus.db import pg_provision as pgp  # noqa: PLC0415 - deferred: heavy import

    try:
        bins = pgp.discover_pg_binaries(config_dir)
    except pgp.PgBinaryNotFoundError as exc:
        raise _Stop("pg_tools_unavailable", str(exc)) from None
    pg_restore = bins.bin_dir / f"pg_restore{'.exe' if os.name == 'nt' else ''}"
    version = _run_pg_restore_info(pg_restore, "--version")
    found = re.search(r"\(PostgreSQL\)\s+(\d+)", version)
    if found is None:
        raise _Stop("pg_tools_unavailable", f"{pg_restore} --version said {version.strip()!r}")
    if int(found.group(1)) < manifest.pg_major:
        raise _Stop(
            "pg_tools_too_old",
            f"the dump is of PostgreSQL {manifest.pg_major} and {pg_restore} is PostgreSQL {found.group(1)}",
        )
    header = re.search(r"Dumped from database version:\s+(\d+)", _run_pg_restore_info(pg_restore, "-l", str(archive)))
    if header is None or int(header.group(1)) != manifest.pg_major:
        dumped = header.group(1) if header else "unknown"
        raise _Stop(
            "pg_major_mismatch",
            f"the manifest says PostgreSQL {manifest.pg_major}, the archive says it was dumped from {dumped}",
        )
    return bins, pg_restore


def _restore_and_count(
    cluster: _ScratchCluster, pg_restore: Path, archive: Path, manifest: BackupManifest,
) -> dict[str, int]:
    roles = "".join(
        f'CREATE ROLE "{role.replace(chr(34), chr(34) * 2)}" NOLOGIN{" SUPERUSER" if role in manifest.superusers else ""};\n'
        for role in manifest.roles if role != _SUPERUSER
    )
    try:
        cluster.psql("postgres", f"{roles}CREATE DATABASE {_DBNAME} TEMPLATE template0;\n")
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise _Stop("scratch_cluster_failed", f"could not prepare the scratch database: {exc}") from None
    try:
        done = cluster.client(pg_restore, "-d", _DBNAME, "--exit-on-error", str(archive), timeout=_RESTORE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise _Stop("restore_failed", f"pg_restore did not finish: {type(exc).__name__}") from None
    if done.returncode != 0:
        raise _Stop("restore_failed", f"pg_restore exit {done.returncode}: {_tail(done.stderr)}")
    try:
        return count_tables(lambda script: cluster.psql(_DBNAME, script))
    except (OSError, RuntimeError, ValueError, ManifestError, subprocess.SubprocessError) as exc:
        raise _Stop("count_failed", f"could not count the restored tables: {exc}") from None


def _compare(expected: BackupManifest, restored: dict[str, int]) -> list[Failure]:
    failures = [
        Failure("table_missing", f"{name}: {rows} rows in the manifest, not in the restored copy")
        for name, rows in sorted(expected.tables.items()) if name not in restored
    ]
    failures += [
        Failure("table_unexpected", f"{name}: {rows} rows in the restored copy, not in the manifest")
        for name, rows in sorted(restored.items()) if name not in expected.tables
    ]
    failures += [
        Failure("row_count_mismatch", f"{name}: {rows} rows in the manifest, {restored[name]} restored")
        for name, rows in sorted(expected.tables.items()) if name in restored and restored[name] != rows
    ]
    return failures


def verify_backup(archive: Path, *, config_dir: Path | None = None, work_dir: Path | None = None) -> VerifiedBackup:
    """Restore *archive* into a throwaway cluster and hold it to the manifest beside it.

    Returns a :class:`VerifiedBackup` when it restored and matched; raises :class:`BackupVerificationError` for
    anything else. *config_dir* says where the PostgreSQL bundle is (as in ``discover_pg_binaries``; None is this
    process's own, and ``NEXUS_PG_BIN`` wins). The scratch cluster is made under *work_dir* (default: the config
    dir) and needs about the live database's size of free space there.
    """
    archive = Path(archive)
    failures: list[Failure] = []
    verified: VerifiedBackup | None = None
    try:
        base = _scratch_base(config_dir, work_dir)
        sweep_dead_scratch(base)
        manifest = _read(archive)
        bins, pg_restore = _find_tools(config_dir, archive.resolve(), manifest)
        restored = _in_scratch_cluster(bins, pg_restore, archive.resolve(), manifest, base, failures)
        failures += _compare(manifest, restored)
        verified = VerifiedBackup(
            major=manifest.pg_major, system_identifier=manifest.system_identifier,
            created_at=datetime.fromisoformat(manifest.created_at).timestamp(),
            tables_checked=len(restored), rows_checked=sum(restored.values()),
        )
    except _Stop as stop:
        failures.insert(0, stop.failure)
    except Exception as exc:  # noqa: BLE001 - fail closed: an unforeseen error is a named failure, never a pass
        failures.insert(0, Failure("verify_error", f"{type(exc).__name__}: {redact_credentials(str(exc))}"))

    if failures or verified is None or verified.tables_checked == 0:
        if not failures:
            failures = [Failure("nothing_to_verify", "no table was compared")]
        _log.warning("backup_verify_failed", archive=str(archive), failures=[f.code for f in failures])
        raise BackupVerificationError(archive, failures)
    _log.info("backup_verified", archive=str(archive), tables=verified.tables_checked, rows=verified.rows_checked)
    return verified


def _read(archive: Path) -> BackupManifest:
    """The manifest of an archive that is there, lists something and still has the bytes it records."""
    if not archive.is_file():
        raise _Stop("archive_missing", f"no file at {archive}")
    try:
        manifest = read_manifest(archive)
    except FileNotFoundError:
        raise _Stop(
            "manifest_missing",
            f"no {manifest_path(archive).name} beside {archive.name}: only a local `nx backup` dump has one",
        ) from None
    except ManifestError as exc:
        raise _Stop("manifest_unreadable", f"{manifest_path(archive)}: {exc}") from None
    if not manifest.tables:
        raise _Stop("nothing_to_verify", "the manifest lists no table")
    actual = sha256_file(archive)
    if actual != manifest.archive_sha256:
        raise _Stop(
            "sha256_mismatch", f"the archive's SHA-256 is {actual}, the manifest records {manifest.archive_sha256}",
        )
    return manifest


def _scratch_base(config_dir: Path | None, work_dir: Path | None) -> Path:
    """Where scratch clusters are made: *work_dir*, else the config directory."""
    if work_dir is not None:
        return work_dir
    from nexus import config as _config  # noqa: PLC0415 - read through the module, so a test's env is seen

    return config_dir if config_dir is not None else _config.nexus_config_dir()


def _in_scratch_cluster(
    bins: object, pg_restore: Path, archive: Path, manifest: BackupManifest, base: Path, failures: list[Failure],
) -> dict[str, int]:
    """Make the scratch cluster under *base*, restore and count in it, and drop it whatever happened. A cluster that
    could not be dropped is added to *failures* and its directory left in place."""
    with _scratch_signals() as signals:
        try:
            base.mkdir(parents=True, exist_ok=True)
            root = Path(tempfile.mkdtemp(prefix=f"{_SCRATCH_PREFIX}{os.getpid()}-", dir=base))
        except OSError as exc:
            raise _Stop("scratch_cluster_failed", f"cannot make a directory under {base}: {exc}") from None
        cluster = _ScratchCluster(bins, root)
        try:
            try:
                # held: a signal taken in the middle of initdb or pg_ctl would leave a server whose pid is not
                # yet written anywhere
                with signals.held():
                    cluster.start()
            except Exception as exc:  # noqa: BLE001 - initdb or start, whatever way it failed
                detail = f"{exc} {_tail(getattr(exc, 'stderr', None))}".strip()
                raise _Stop("scratch_cluster_failed", redact_credentials(detail)) from None
            signals.deliver()
            return _restore_and_count(cluster, pg_restore, archive, manifest)
        finally:
            with signals.held():
                left_running = cluster.stop()
                if left_running is not None:
                    _log.warning("backup_verify_scratch_left", detail=left_running)
                    failures.append(Failure("scratch_cleanup_failed", left_running))
