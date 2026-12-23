# SPDX-License-Identifier: AGPL-3.0-or-later
"""Start a swapped-in PostgreSQL bundle on a throwaway cluster (nexus-lyfv5).

A swapped bundle is proven by a start before the old one is deleted. When the run stopped the install's PostgreSQL,
starting it again is that start. When it was not running, starting it would write to the user's data directory (a
start and a stop add a shutdown checkpoint), so the new binaries are started on an empty cluster in a temporary
directory instead, and the extensions the install uses are created there.
"""
from __future__ import annotations

import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path

from nexus.db import pg_provision as pp

#: ``vector`` must be in every bundle; the others are created when the bundle carries them.
_EXTENSIONS = ("vector", "pg_background", "pg_trgm")


def probe_bundle(bins: pp.PgBinaries, work_dir: Path) -> None:
    """``initdb``, start, ``CREATE EXTENSION``, stop, under *work_dir*. Raises when any step fails, with what the tool
    said; either way the server it started is stopped and what it wrote is removed."""
    root = Path(tempfile.mkdtemp(prefix="pg-probe-", dir=work_dir))
    pgdata = root / "data"
    user = pp.bootstrap_superuser()
    password = secrets.token_hex(24)
    share = bins.bin_dir.parent / "share"
    try:
        with pp.superuser_auth(password):
            pp._init_cluster(bins, pgdata, user, superuser_password=password)  # noqa: SLF001
            port = pp._find_free_port()  # noqa: SLF001
            pp._configure_cluster(pgdata, port)  # noqa: SLF001
            try:
                pp._start_cluster(bins, pgdata, port)  # noqa: SLF001
                for name in _EXTENSIONS:
                    if name == "vector" or any(
                        (d / f"{name}.control").is_file()
                        for d in (share / "postgresql" / "extension", share / "extension")
                    ):
                        pp._psql(bins, port, "postgres", user, f"CREATE EXTENSION {name}")  # noqa: SLF001
            finally:
                pp._run(  # noqa: SLF001 - a server that never started makes this a no-op
                    [str(bins.pg_ctl), "-D", str(pgdata), "-m", "immediate", "stop"], check=False, timeout=60,
                )
    except subprocess.CalledProcessError as exc:  # its own text is the argument list, not the reason
        said = exc.stderr or exc.output or ""
        said = said.decode("utf-8", "replace") if isinstance(said, bytes) else said
        raise RuntimeError(f"{Path(exc.cmd[0]).stem} failed (exit {exc.returncode}): {said.strip()[-600:]}") from exc
    finally:
        shutil.rmtree(root, ignore_errors=True)
