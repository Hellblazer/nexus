# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``initdb`` command line and the nexus-managed ``postgresql.conf`` block.

Moved out of :mod:`nexus.db.pg_provision`, which re-exports every name here:
callers and tests read and patch them there (nexus-3rc7t.3). A test that fakes
``os`` or ``time`` under one of these functions patches this module.
"""
from __future__ import annotations

import contextlib
import glob
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from nexus.daemon.replace_guard import replace_with_retry
from nexus.db.pg_upgrade.floor import PG_VERSION_MARKER

if TYPE_CHECKING:
    from nexus.db.pg_provision import PgBinaries

_log = structlog.get_logger(__name__)


def _initdb_argv(
    bins: PgBinaries,
    pgdata: Path,
    os_user: str,
    *,
    auth: str,
    pwfile: str | None = None,
    data_checksums: bool | None = None,
) -> list[str]:
    """The ``initdb`` command line for a cluster nx creates: the one place its options live.

    :func:`nexus.db.pg_provision._init_cluster` builds its command here, and so does the pg_upgrade
    command (``nx daemon service pg-upgrade``), which needs the same encoding,
    locale and superuser name with ``--auth=trust`` and no password file, so the
    cluster it creates is the one ``pg_upgrade`` can fill (nexus-j738q).

    *data_checksums* ``None`` passes no flag, so ``initdb`` takes its own default:
    off on PostgreSQL 17, on from 18. A new install passes ``None``. A major
    version upgrade passes the source cluster's setting, because ``pg_upgrade``
    refuses a mismatch (nexus-3rc7t.4). ``--no-data-checksums`` exists only from
    PostgreSQL 18, so ``False`` is for a new cluster of 18 or later.
    """
    argv = [
        str(bins.initdb),
        "-D", str(pgdata),
        "--no-locale", "-E", "UTF8",
        f"--auth={auth}",
    ]
    if pwfile is not None:
        argv.append(f"--pwfile={pwfile}")
    if data_checksums is not None:
        argv.append("--data-checksums" if data_checksums else "--no-data-checksums")
    argv += ["--username", os_user]
    return argv


#: ``max_locks_per_transaction`` the managed block sets (nexus-o26hs). The engine's
#: RDR-225 walk creates models x tenants x 2 leaf partitions in one transaction, and
#: its boot preflight (WalkLockPreflight) refuses when their locks would not fit the
#: lock table: at PostgreSQL's default of 64 that is about 48 tenants at four models,
#: at 128 about 99. Each step of 64 costs the cluster about 1.5 MB of shared memory.
#: Takes effect at the next PostgreSQL start: every path that starts the cluster
#: (provision, the supervisor's ``_ensure_pg_running``, the replace quiesce)
#: rewrites the managed block first, so ``nx daemon service stop --with-pg`` then
#: ``nx daemon service start`` applies it to an existing install.
#: This is the value for a PostgreSQL 17 cluster; :func:`managed_max_locks` picks by major.
MANAGED_MAX_LOCKS_PER_TRANSACTION: int = 128

#: The value for PostgreSQL 19 and later (nexus-3rc7t.4). At 128, PostgreSQL 19 ran out
#: of locks at a count the preflight had admitted, with 2% to spare, where 17 ran past
#: it (RDR-272 F13); 256 passed. About 6 MB more shared memory.
_MANAGED_MAX_LOCKS_PG19: int = 256

#: An active (uncommented) ``max_locks_per_transaction`` directive, ``=`` optional,
#: any case, as PostgreSQL's conf parser accepts it.
_MAX_LOCKS_DIRECTIVE = re.compile(r"^\s*max_locks_per_transaction(\s*=|\s)", re.IGNORECASE)
_MAX_LOCKS_VALUE = re.compile(r"^\s*max_locks_per_transaction\s*=?\s*'?(\d+)'?\s*(#.*)?$", re.IGNORECASE)


def managed_max_locks(major: int | None) -> int:
    """The ``max_locks_per_transaction`` nx sets for a cluster of PostgreSQL *major*;
    ``None``, a major that could not be read, gets the lower PostgreSQL 17 value."""
    if major is not None and major >= 19:
        return _MANAGED_MAX_LOCKS_PG19
    return MANAGED_MAX_LOCKS_PER_TRANSACTION


def _data_directory_major(pgdata: Path) -> int | None:
    """The major in *pgdata*'s ``PG_VERSION``, or ``None``, logged, when it cannot be read."""
    try:
        text = (pgdata / PG_VERSION_MARKER).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        _log.warning("pg_conf_cluster_major_unknown", pgdata=str(pgdata), error=repr(exc))
        return None
    head = text.split(".", 1)[0]
    if not (head.isascii() and head.isdigit()):
        _log.warning("pg_conf_cluster_major_unknown", pgdata=str(pgdata), error=f"not a version: {text[:40]!r}")
        return None
    return int(head)


def _configure_cluster(pgdata: Path, port: int) -> None:
    """Append port, listen_addresses, (empty) unix_socket_directories and
    max_locks_per_transaction.

    We run TCP-only (``listen_addresses = '127.0.0.1'``; all clients connect via
    ``-h 127.0.0.1``). Omitting ``-k`` from pg_ctl does NOT suppress the Unix
    socket — Postgres still opens one in the config-default
    ``unix_socket_directories``, which on Debian/PGDG is the postgres-owned
    ``/var/run/postgresql``. A non-``postgres`` OS user then fails at startup
    (``could not create lock file …/.s.PGSQL.<port>.lock: Permission denied``).
    Setting it empty disables the socket entirely, which also sidesteps the
    macOS 104-char socket-path limit that motivated dropping ``-k``. (nexus-6laob)

    ``max_locks_per_transaction`` (:func:`managed_max_locks` of the major in the data
    directory's ``PG_VERSION``) is written only when the conf outside the block does not already set it: the block
    comes last and PostgreSQL takes the last value, so ours would override, and
    could lower, the user's own (nexus-o26hs). Only this file is read: a value set
    in an ``include``d file is not seen, and the block would override it. A value
    raised by hand on the managed line is kept when it is above that value.
    """
    conf_path = pgdata / "postgresql.conf"
    conf_text = conf_path.read_text(encoding="utf-8") if conf_path.exists() else ""
    # Drop the entire prior nexus-managed block so re-running is idempotent.
    # The block is delimited by BEGIN/END sentinels — filtering only the comment
    # lines (the old behaviour) left the value lines to accumulate on every
    # re-run, duplicating directives (nexus-6laob).
    begin, end = "# nexus-managed: BEGIN", "# nexus-managed: END"
    lines: list[str] = []
    skipping = False
    # A value raised by hand on the managed line itself (where the engine's refusal
    # sends a reader of postgresql.conf) is kept rather than reset (nexus-o26hs).
    max_locks = managed_max_locks(_data_directory_major(pgdata))
    for l in conf_text.splitlines():
        if l == begin:
            skipping = True
            continue
        if l == end:
            skipping = False
            continue
        if skipping:
            if m := _MAX_LOCKS_VALUE.match(l):
                max_locks = max(max_locks, int(m.group(1)))
            continue
        # Drop stale pre-sentinel managed comment lines (e.g. "# nexus-managed:
        # port") left by an older nexus. Their value lines (port =, listen_
        # addresses =) are left untouched — PG last-wins makes the new block
        # authoritative, and we must not clobber a user's own directive.
        if l.startswith("# nexus-managed:"):
            continue
        lines.append(l)
    if skipping:
        # An earlier write was truncated mid-block (BEGIN without END). Don't
        # silently swallow everything after it — surface the anomaly.
        _log.warning("pg_conf_unterminated_managed_block", path=str(conf_path))
    lines += [
        begin,
        f"port = {port}",
        f"listen_addresses = '127.0.0.1'",
        # Omitting -k does NOT disable the Unix socket; empty disables it (see
        # docstring). Required for non-postgres OS users on Debian/Ubuntu.
        f"unix_socket_directories = ''",
    ]
    if not any(_MAX_LOCKS_DIRECTIVE.match(l) for l in lines):
        lines.append(f"max_locks_per_transaction = {max_locks}")
    lines.append(end)
    _replace_conf(conf_path, "\n".join(lines) + "\n")


#: Age past which a staged conf file is taken to be a killed writer's (nexus-bt46b).
_STALE_STAGING_S: float = 600.0

def _replace_retrying(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
    """``os.replace`` for every atomic temp-then-replace write here and in
    :mod:`nexus.db.pg_provision`.

    On Windows a handle another process holds for a moment (a scanner on the file
    just written, WinError 5 or 32) is retried on
    :data:`~nexus.daemon.replace_guard.RETRY_DELAYS_S`, then the original error
    is raised; POSIX is one bare call (Windows flake run 46740296752).
    """
    replace_with_retry(src, dst, sleep=time.sleep, replace=os.replace, raise_original=True)


def _replace_conf(conf_path: Path, text: str) -> None:
    """Write *text* to *conf_path* whole or not at all (nexus-bt46b).

    Staged in a uniquely named file beside the conf and swapped in with
    ``os.replace``, so a crash, a full disk, a concurrent reader or a second
    writer never meets a truncated conf, which PostgreSQL would start on with
    its defaults; two writers each publish a whole file and the last one wins.
    A symlinked conf is written through to its target, as a plain write would
    be. The staged file takes the conf's mode, and its owner when run as root.
    A conf this process may not write is refused as a plain write would be: a
    rename would replace a file its owner made read-only.
    """
    target = Path(os.path.realpath(conf_path))
    if target.exists() and not os.access(target, os.W_OK):
        raise PermissionError(f"{target} is not writable")
    prefix = f".{target.name}."
    # A staged file a killed writer left behind; a live writer's is seconds old.
    cutoff = time.time() - _STALE_STAGING_S
    for stale in target.parent.glob(f"{glob.escape(prefix)}*"):
        with contextlib.suppress(OSError):
            if stale.is_file() and stale.stat().st_mtime < cutoff:
                stale.unlink()
    fd, staged = tempfile.mkstemp(dir=target.parent, prefix=prefix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if target.exists():
            shutil.copymode(target, staged)
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                st = os.stat(target)
                os.chown(staged, st.st_uid, st.st_gid)
        _replace_retrying(staged, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(staged)
        raise


def apply_managed_conf_before_start(pgdata: Path, port: int) -> bool:
    """Rewrite the managed postgresql.conf block before a cold start of an
    existing cluster (nexus-o26hs); True when it was written.

    For the start paths outside :func:`nexus.db.pg_provision.provision` (the supervisor, the replace
    quiesce). The block only carries settings PostgreSQL also runs without, so a
    conf that cannot be read or written is logged and the start goes on, as it
    did before these paths rewrote it. A data directory with no conf is left for
    :func:`nexus.db.pg_provision._start_cluster` to report.
    """
    if not (pgdata / "postgresql.conf").is_file():
        return False
    try:
        _configure_cluster(pgdata, port)
    except (OSError, UnicodeDecodeError) as exc:
        _log.warning("pg_conf_managed_block_not_applied", pgdata=str(pgdata), error=repr(exc))
        return False
    return True
