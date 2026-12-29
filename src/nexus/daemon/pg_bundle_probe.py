# SPDX-License-Identifier: AGPL-3.0-or-later
"""Start a swapped-in PostgreSQL bundle on a throwaway cluster (nexus-lyfv5).

A swapped bundle is proven by a start before the old one is deleted. When the run stopped the install's PostgreSQL,
starting it again is that start. When it was not running, starting it would write to the user's data directory (a
start and a stop add a shutdown checkpoint), so the new binaries are started on an empty cluster in a temporary
directory instead, and the extensions the install uses are created there.
"""
from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

import structlog

from nexus.db import pg_provision as pp
from nexus.util import process_group

_log = structlog.get_logger(__name__)

#: ``vector`` must be in every bundle; the others are created when the bundle carries them.
_EXTENSIONS = ("vector", "pg_background", "pg_trgm")


@contextlib.contextmanager
def _without_libpq_environment() -> Iterator[None]:
    """Run with no ``PG*`` variable: a ``PGHOSTADDR`` or ``PGOPTIONS`` of the operator's would decide the trial's
    outcome. The password the trial sets for itself is added to each client's own environment."""
    held = {name: os.environ.pop(name) for name in [n for n in os.environ if n.startswith("PG")]}
    try:
        yield
    finally:
        os.environ.update(held)


def probe_bundle(bins: pp.PgBinaries, work_dir: Path) -> None:
    """``initdb``, start, ``CREATE EXTENSION``, stop, under *work_dir*. Raises when any step fails, with what the tool
    said and the end of the trial server's log; either way the server it started is stopped and what it wrote is
    removed."""
    user = pp.bootstrap_superuser()
    password = secrets.token_hex(24)
    share = bins.bin_dir.parent / "share"
    root = Path(tempfile.mkdtemp(prefix="pg-probe-", dir=work_dir))
    pgdata = root / "data"
    try:
        with _without_libpq_environment(), pp.superuser_auth(password):
            pp._init_cluster(bins, pgdata, user, superuser_password=password)  # noqa: SLF001
            port = pp._find_free_port()  # noqa: SLF001
            pp._configure_cluster(pgdata, port)  # noqa: SLF001
            with _trial_server(bins, pgdata, port):
                for name in _EXTENSIONS:
                    if name == "vector" or any(
                        (d / f"{name}.control").is_file()
                        for d in (share / "postgresql" / "extension", share / "extension")
                    ):
                        pp._psql(bins, port, "postgres", user, f"CREATE EXTENSION {name}")  # noqa: SLF001
    except Exception as exc:
        said = str(exc)
        if isinstance(exc, subprocess.CalledProcessError):  # its own text is the argument list, not the reason
            out = exc.stderr or exc.output or ""
            out = out.decode("utf-8", "replace") if isinstance(out, bytes) else out
            said = f"{Path(exc.cmd[0]).stem} failed (exit {exc.returncode}): {out.strip()[-600:]}"
        log = pgdata / "pg.log"
        if log.is_file():  # read now: it goes with the temporary directory
            said = f"{said}\nThe trial server's log ends:\n{pp._log_tail(log, lines=15)}"  # noqa: SLF001
        raise RuntimeError(said) from exc
    finally:
        shutil.rmtree(root, ignore_errors=True)


@contextlib.contextmanager
def _trial_server(bins: pp.PgBinaries, pgdata: Path, port: int) -> Iterator[None]:
    """On Windows, keep the trial postmaster in the caller's job even after pg_ctl exits.

    Only the Windows start path calls the popen hook. Its launcher waits for job assignment
    before starting pg_ctl. A crash closes the handle, as does unwinding after a failed stop.
    """
    with contextlib.ExitStack() as owner:
        def spawn(
            cmd: list[str], *, env: dict[str, str], stdout: BinaryIO, **kwargs: object,
        ) -> subprocess.Popen[bytes]:
            from nexus.db.pg_upgrade import runner  # noqa: PLC0415 - Windows only

            proc, job = runner.spawn_program(cmd, cwd=Path.cwd(), env=env, stdout=stdout)
            owner.callback(process_group.release, job)
            return proc

        try:
            pp._start_cluster(bins, pgdata, port, popen=spawn)  # noqa: SLF001
            yield
        finally:
            _stop(bins, pgdata)


def _stop(bins: pp.PgBinaries, pgdata: Path) -> None:
    """Stop the trial server; one that never started makes this a no-op. A stop that fails or times out is logged, so
    it does not replace what the trial found."""
    try:
        pp._run([str(bins.pg_ctl), "-D", str(pgdata), "-m", "immediate", "stop"], check=False, timeout=60)  # noqa: SLF001
    except Exception as exc:  # noqa: BLE001 - the trial's own result stands
        _log.warning("pg_bundle_probe_stop_failed", pgdata=str(pgdata), error=str(exc))
