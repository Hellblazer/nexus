# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify the restored PostgreSQL 17 pair and read the live PostgreSQL 19 identity."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from nexus._winsec import grant_user_tree_access
from nexus.bounded_subprocess import run_bounded
from nexus.db import pg_bundle, pg_provision
from nexus.db.admin_sql import AdminCredentials, resolve_admin_credentials
from nexus.db.pg_bundle import bundle_major as _bundle_major
from nexus.db.pg_upgrade.private_server import PrivateServerError, private_port, server_lifetime, windows_start
from nexus.db.pg_upgrade.state import IllegalTransition, MigrationState, MigrationStateError

_SOURCE_MAJOR: int = 17
# PG_CONTROL_VERSION in PostgreSQL 17's pg_control.h.
_SOURCE_CONTROL_VERSION: str = "1700"
_STOPPED: int = 3
_PORT: int = 5432  # The socket directory is unique and TCP is disabled.
_CTL_WAIT: int = 120
_VECTOR_VERSION_SQL: str = "SELECT extversion FROM pg_catalog.pg_extension WHERE extname = 'vector'"
_QUERY: str = (
    "SELECT pg_catalog.current_database(), "
    "pg_catalog.current_setting('server_version_num')::integer / 10000, "
    "pg_catalog.current_setting('data_checksums'), pg_catalog.pg_is_in_recovery(), "
    f"({_VECTOR_VERSION_SQL})"
)


class SourceVerificationError(MigrationStateError):
    """The source pair did not pass verification and must remain fenced."""


def verify_stopped_source(record: MigrationState) -> None:
    """Verify the restored 17 identity offline, without starting a private server."""
    bins = _verify_bundle(record)
    if not _is_stopped(bins, record.data_path):
        raise SourceVerificationError("cannot confirm that the restored PostgreSQL 17 cluster is stopped")
    _verify_control_data(bins, record)


def verify_source(config_dir: Path, record: MigrationState) -> None:
    """Verify 17 at its restored data and bundle paths, then leave it stopped.

    The caller holds the service spawn lock and has already restored the source
    directory names. Failures contain only the verification step that failed.
    """
    if record.source_major != _SOURCE_MAJOR:
        raise SourceVerificationError("private rollback verification requires PostgreSQL 17")
    bins = _verify_bundle(record)
    pgdata = record.data_path
    status = _ctl(bins, pgdata, "status", timeout=30)
    if status.returncode == 0:
        raise SourceVerificationError("the rollback source PostgreSQL cluster is already running")
    if status.returncode != _STOPPED:
        raise SourceVerificationError("could not confirm that the rollback source PostgreSQL cluster is stopped")

    _verify_control_data(bins, record)
    credentials = resolve_admin_credentials(config_dir / pg_provision.CREDENTIALS_FILENAME)
    if credentials is None:
        raise SourceVerificationError("the rollback source needs the saved PostgreSQL administrator credentials")

    try:
        windows = bins.pg_ctl.suffix == ".exe"
        port = private_port({credentials.port}) if windows else _PORT
        with tempfile.TemporaryDirectory(prefix="nx-pg17-", dir=None if windows else "/tmp") as scratch:
            socket_dir = Path(scratch)
            grant_user_tree_access(socket_dir)
            hba = socket_dir / "pg_hba.conf"
            rule = "host nexus all 127.0.0.1/32" if windows else "local nexus all"
            hba.write_text(f"{rule} scram-sha-256\n", encoding="ascii")
            host = "127.0.0.1" if windows else str(socket_dir)
            with server_lifetime(
                lambda: _start_source(bins, pgdata, hba, port), lambda: _stop_source(bins, pgdata),
            ):
                _verify_connection(bins, host, port, credentials, record)
    except PrivateServerError as exc:
        raise SourceVerificationError(str(exc)) from None
    except OSError:
        raise SourceVerificationError("could not prepare or clean up private PostgreSQL verification files") from None


def source_vector_version(query: Callable[[str], Sequence[str]]) -> str:
    """The ``vector`` extension's version in the nexus database that *query* reads, for ``state.begin``."""
    rows = [row.strip() for row in query(_VECTOR_VERSION_SQL)]
    if len(rows) != 1 or not rows[0]:
        raise SourceVerificationError("could not read the source cluster's vector extension version")
    return rows[0]


def _verify_bundle(record: MigrationState) -> pg_provision.PgBinaries:
    tree = record.tree_path
    digest = record.source_tree_digest
    marker = pg_bundle._recorded_identity(tree)  # noqa: SLF001 - use the bundle extractor's marker reader
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or marker not in {f"sha256={digest}", f"sha256={digest}\n"}:
        raise SourceVerificationError("the restored PostgreSQL bundle digest differs from the migration record")
    bins = pg_provision.PgBinaries.from_dir(pg_bundle.bundle_bin_dir(tree))
    if not bins.all_present() or any(
        not (bins.bin_dir / f"{name}{bins.pg_ctl.suffix}").is_file() for name in ("postgres", "pg_controldata")
    ):
        raise SourceVerificationError("the restored PostgreSQL bundle is incomplete")
    if _bundle_major(bins.bin_dir) != _SOURCE_MAJOR:
        raise SourceVerificationError("the restored PostgreSQL bundle did not report major version 17")
    return bins


def live_target_identifier(record: MigrationState) -> str:
    """The system identifier of the promoted cluster, at the data and bundle paths."""
    return target_identifier(record.tree_path, record.data_path)


def target_identifier(tree: Path, data: Path) -> str:
    """The system identifier of the PostgreSQL 19 cluster at *data*, read with the bundle extracted at *tree*, under
    the same C locale as rollback. Raises :class:`IllegalTransition` when the control data cannot be trusted."""
    failure = "could not read trustworthy PostgreSQL 19 control data"
    bins = pg_provision.PgBinaries.from_dir(pg_bundle.bundle_bin_dir(tree))
    tool = bins.bin_dir / f"pg_controldata{bins.pg_ctl.suffix}"
    try:
        result = _run([str(tool), str(data)], failure=failure)
    except (SourceVerificationError, UnicodeError):
        raise IllegalTransition(failure) from None
    # A bad CRC can still produce plausible fields. Reject warnings and ambiguous output.
    if result.returncode or result.stderr.strip():
        raise IllegalTransition(failure)
    fields = [line.split(":", 1) for line in result.stdout.splitlines() if ":" in line]
    versions = [value.strip() for key, value in fields if key == "pg_control version number"]
    identifiers = [value.strip() for key, value in fields if key == "Database system identifier"]
    # PG_CONTROL_VERSION in PostgreSQL 19's catalog/pg_control.h.
    if versions != ["1905"] or len(identifiers) != 1:
        raise IllegalTransition(failure)
    identifier = identifiers[0]
    if not re.fullmatch(r"[1-9][0-9]{0,19}", identifier) or int(identifier) >= 2**64:
        raise IllegalTransition(failure)
    return identifier


def _verify_control_data(bins: pg_provision.PgBinaries, record: MigrationState) -> None:
    if pg_bundle._data_major(record.data_path) != _SOURCE_MAJOR:  # noqa: SLF001 - use the provisioning version reader
        raise SourceVerificationError("the restored PostgreSQL data directory did not report major version 17")
    result = _run(
        [str(bins.bin_dir / f"pg_controldata{bins.pg_ctl.suffix}"), str(record.data_path)],
        failure="could not read PostgreSQL 17 control data",
    )
    # pg_controldata reports a bad CRC on stderr and can still print the fields.
    if result.returncode or result.stderr.strip():
        raise SourceVerificationError("could not read trustworthy PostgreSQL 17 control data")
    fields = dict(line.split(":", 1) for line in result.stdout.splitlines() if ":" in line)
    if fields.get("pg_control version number", "").strip() != _SOURCE_CONTROL_VERSION:
        raise SourceVerificationError("the restored PostgreSQL control file version is not the version for 17")
    identifier = fields.get("Database system identifier", "").strip()
    if not re.fullmatch(r"[0-9]+", identifier) or identifier != record.system_identifier:
        raise SourceVerificationError("the restored PostgreSQL system identifier differs from the migration record")
    if fields.get("Data page checksum version", "").strip() != str(int(record.data_checksums)):
        raise SourceVerificationError("the restored PostgreSQL data checksums differ from the migration record")


def _start_source(bins: pg_provision.PgBinaries, pgdata: Path, hba: Path, port: int) -> None:
    # Override endpoint and side-effect settings even if the retained configuration named production values.
    windows = bins.pg_ctl.suffix == ".exe"
    settings = (
        f"data_directory={pgdata.as_posix()}",
        "listen_addresses=127.0.0.1" if windows else "listen_addresses=",
        "unix_socket_directories=" if windows else f"unix_socket_directories={hba.parent}",
        "unix_socket_permissions=0700",
        f"hba_file={hba.as_posix()}",
        "autovacuum=off",
        "archive_mode=off",
        "primary_conninfo=",
        "restore_command=",
        "max_logical_replication_workers=0",
        "logging_collector=off",
        "log_destination=stderr",
        "default_transaction_read_only=on",
    )
    join = subprocess.list2cmdline if windows else shlex.join
    options = join(["-p", str(port), *(arg for setting in settings for arg in ("-c", setting))])
    result = _ctl(
        bins, pgdata, "-p", str(bins.bin_dir / f"postgres{bins.pg_ctl.suffix}"), "-l", os.devnull, "-o", options,
        "-w", "-t", str(_CTL_WAIT), "start",
    )
    if result.returncode:
        raise SourceVerificationError("could not start the private PostgreSQL 17 rollback probe")


def _verify_connection(
    bins: pg_provision.PgBinaries, host: str, port: int, credentials: AdminCredentials, record: MigrationState,
) -> None:
    failure = "the authenticated PostgreSQL query against the private rollback source failed"
    result = _run(
        [str(bins.psql), "-X", "-w", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-h", host,
         "-p", str(port), "-U", credentials.user, "-d", pg_provision.NEXUS_DB_NAME, "-c", _QUERY],
        failure=failure,
        env={"PGPASSWORD": credentials.password, "PGCONNECT_TIMEOUT": "10", "PGREQUIREAUTH": "scram-sha-256"},
    )
    if result.returncode:
        raise SourceVerificationError(failure)
    checksums = "on" if record.data_checksums else "off"
    properties, _, vector = result.stdout.strip().rpartition("|")
    if properties != f"{pg_provision.NEXUS_DB_NAME}|{_SOURCE_MAJOR}|{checksums}|f":
        raise SourceVerificationError("the private PostgreSQL query returned unexpected source cluster properties")
    if not record.source_vector_version or vector != record.source_vector_version:
        raise SourceVerificationError(
            "the restored cluster's vector extension version differs from the migration record"
        )


def _stop_source(bins: pg_provision.PgBinaries, pgdata: Path) -> None:
    for mode in ("fast", "immediate"):
        if _is_stopped(bins, pgdata):
            return
        try:
            _ctl(bins, pgdata, "-m", mode, "-w", "-t", str(_CTL_WAIT), "stop")
        except SourceVerificationError:
            # Status, not pg_ctl stop's exit, decides whether the cluster is still running.
            pass
    if not _is_stopped(bins, pgdata):
        raise SourceVerificationError("could not stop the private PostgreSQL 17 rollback probe")


def _is_stopped(bins: pg_provision.PgBinaries, pgdata: Path) -> bool:
    try:
        return _ctl(bins, pgdata, "status", timeout=30).returncode == _STOPPED
    except SourceVerificationError:
        return False


def _ctl(
    bins: pg_provision.PgBinaries, pgdata: Path, *args: str, timeout: float = _CTL_WAIT + 30,
) -> subprocess.CompletedProcess[str]:
    return _run(
        [str(bins.pg_ctl), "-D", str(pgdata), *args],
        timeout=timeout,
        failure=f"could not run pg_ctl {args[-1]} for the private PostgreSQL 17 rollback probe",
    )


def _run(
    argv: list[str], *, failure: str, env: Mapping[str, str] | None = None, timeout: float = 60,
) -> subprocess.CompletedProcess[str]:
    # PGHOSTADDR, PGSERVICE and PGOPTIONS from the parent must not affect the probe.
    clean_env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    clean_env.update(env or {})
    clean_env["LC_ALL"] = "C"
    try:
        child_env = pg_provision._bundle_lib_env(argv, clean_env)  # noqa: SLF001 - relocatable bundle libraries
        if Path(argv[0]).name == "pg_ctl.exe" and argv[-1] == "start":
            return windows_start(argv, env=child_env, timeout=timeout)
        return run_bounded(argv, env=child_env, timeout=timeout, kill_on_interrupt=True)
    except (OSError, subprocess.SubprocessError):
        raise SourceVerificationError(failure) from None
