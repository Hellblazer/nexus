# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the local PostgreSQL 17 to 19 migration refuses before anything is stopped (nexus-3rc7t.10).

:func:`run_prechecks` evaluates every check and returns every :class:`Refusal`, so a user reads all that stands in
the way at once. Nothing here changes anything. A check that cannot look (a query that fails, a path that cannot be
read) is a refusal, never a pass. What the host says (SQL, environment, euid, platform, pinned tag, engine state,
disk) is injected through :class:`PrecheckInputs`; the rest is read from the paths it names.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import structlog

from nexus.daemon.pg_bundle_next import replaced_bundle_root, staged_is_from
from nexus.daemon.pg_bundle_source import PG17_VARIANT_VECTOR
from nexus.db import pg_bundle
from nexus.db.pg_provision import (
    CREDENTIALS_FILENAME,
    NEXUS_DB_NAME,
    SUPERUSER_PASS_KEY,
    PgBinaries,
    _read_credentials,
    _run,
)
from nexus.db.pg_upgrade.recovery_pair import preflight_pair
from nexus.db.pg_upgrade.state import PRE_SWAP_PHASES, MigrationState, MigrationStateError, Phase, read_state

_log = structlog.get_logger(__name__)

SOURCE_MAJOR: int = 17
TARGET_MAJOR: int = 19

#: The first published engine release that runs on both majors (1.0.0 and 1.0.1 were never published).
MIN_ENGINE_VERSION: tuple[int, int, int] = (1, 0, 2)

#: Room for the new cluster's analyze and WAL, on top of the copy and the new bundle tree.
DATA_HEADROOM_BYTES: int = 1024**3

#: Room in the work directory for pg_upgrade's logs and its schema dumps.
LOG_SPACE_BYTES: int = 256 * 1024**2

_OVERRIDE_VARS: tuple[str, ...] = ("NEXUS_PG_BIN", pg_bundle.BUNDLE_ENV)
_TAG_RE = re.compile(r"engine-service-v(\d+)\.(\d+)\.(\d+)")
_IDENTITY_RE = re.compile(r"sha256=[0-9a-f]{64}\n?")
#: Needed in the 19 tree besides the four every cluster needs (:class:`PgBinaries`): pg_upgrade itself and the
#: rest of what it checks its new binary directory for (``check_bin_dir`` in PostgreSQL 19's ``exec.c``).
_UPGRADE_TOOLS: tuple[str, ...] = (
    "pg_upgrade", "postgres", "pg_controldata", "pg_resetwal", "pg_dump", "pg_dumpall", "pg_restore", "vacuumdb",
)
#: The same for the 17 tree: what pg_upgrade checks its old binary directory for besides ``pg_ctl``, which the
#: rollback's source check also runs (``postgres``, ``pg_controldata``). pg_upgrade and vacuumdb run from the 19 tree.
_SOURCE_TOOLS: tuple[str, ...] = ("postgres", "pg_controldata", "pg_resetwal")
_QUERY_TIMEOUT_S: float = 60.0
_MOUNTINFO = Path("/proc/self/mountinfo")
_MOUNTINFO_ESCAPE = re.compile(r"\\([0-7]{3})")

_PREPARED_SQL = "SELECT gid || ' (database ' || database || ')' FROM pg_catalog.pg_prepared_xacts ORDER BY 1"
_SLOTS_SQL = "SELECT slot_name FROM pg_catalog.pg_replication_slots ORDER BY 1"
#: Every state but the three the engine calls terminal (``ReembedJobRepository.TERMINAL_STATES``), so a state added
#: later refuses until it is judged.
_REEMBED_SQL = (
    "SELECT job_id::text || ' (' || state || ', tenant ' || tenant_id || ')' FROM nexus.reembed_jobs "
    "WHERE state NOT IN ('done', 'done_with_skips', 'aborted') ORDER BY started_at, job_id"
)


@dataclass(frozen=True)
class Refusal:
    """One reason the migration will not start: *check* names it, *remedy* says what to do."""

    check: str
    reason: str
    remedy: str


def free_bytes(path: Path) -> int:
    """Bytes this user can still write on the filesystem holding *path*."""
    return shutil.disk_usage(path).free


def tree_bytes(root: Path) -> int:
    """Bytes under *root*, the larger of each file's length and its allocation. Raises ``OSError`` when *root* or
    a directory under it cannot be read; a file removed while it is measured (the server is running) is skipped."""

    def unreadable(exc: OSError) -> None:
        if not isinstance(exc, FileNotFoundError) or Path(exc.filename) == root:
            raise exc

    total = 0
    for directory, _subdirs, files in os.walk(root, onerror=unreadable):
        for name in files:
            try:
                info = os.lstat(os.path.join(directory, name))
            except FileNotFoundError:
                continue
            total += max(info.st_size, getattr(info, "st_blocks", 0) * 512)
    return total


def read_mountinfo() -> str:
    """This process's mount table (Linux)."""
    return os.fsdecode(_MOUNTINFO.read_bytes())


def mount_targets(mountinfo: str) -> frozenset[str]:
    """The mount points of a ``/proc/<pid>/mountinfo`` text: the fifth field, with its octal escapes (space,
    tab, newline, backslash) decoded. A text that lists none was not read."""
    targets = frozenset(
        _MOUNTINFO_ESCAPE.sub(lambda match: chr(int(match[1], 8)), line.split(" ")[4])
        for line in mountinfo.split("\n")
        if line
    )
    if not targets:
        raise ValueError("the mount table lists no mounts")
    return targets


def psql_query(
    psql: Path, *, host: str, port: int, user: str, password: str | None, database: str = NEXUS_DB_NAME,
) -> Callable[[str], list[str]]:
    """A :attr:`PrecheckInputs.query` that runs *psql*: one string per row of a one-column query.

    The child gets no inherited ``PG*`` variable (``PGHOSTADDR`` or ``PGSERVICE`` would point it elsewhere) and the
    password in its environment only. Row security is off, so a role that a policy would filter gets an error and
    not an empty answer.
    """

    def query(sql: str) -> list[str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        env["PGCONNECT_TIMEOUT"] = "10"
        env["PGOPTIONS"] = "-c row_security=off"
        if password:
            env["PGPASSWORD"] = password
        done = _run(
            [str(psql), "-X", "-w", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-h", host, "-p", str(port), "-U", user,
             "-d", database, "-c", sql],
            check=False, env=env, timeout=_QUERY_TIMEOUT_S,
        )
        if done.returncode != 0:
            raise RuntimeError(f"psql failed: {(done.stderr or '').strip()[-300:]}")
        return [line for line in (done.stdout or "").splitlines() if line]

    return query


def _bundle_outdated(config_dir: Path, tag: str) -> bool:
    from nexus.daemon.pg_bundle_refresh import bundle_outdated  # noqa: PLC0415 - deferred, CLI startup cost

    return bundle_outdated(config_dir, tag)


@dataclass(frozen=True)
class PrecheckInputs:
    """What the checks look at. *next_tree* is the staged PostgreSQL 19 tree, *work_dir* the existing directory
    pg_upgrade's work directory is made under, *query* a one-column query against the running 17 cluster's
    ``nexus`` database (:func:`psql_query`),
    *busy_reason* why the engine must not be stopped now (``pg_bundle_refresh.engine_busy_reason``). *pgdata* is the
    recorded ``PG_DATA`` with its links unresolved: a link there is itself a refusal."""

    config_dir: Path
    pgdata: Path
    next_tree: Path
    work_dir: Path
    query: Callable[[str], Sequence[str]]
    environ: Mapping[str, str]
    euid: int | None
    pinned_tag: str | None
    platform: str
    busy_reason: Callable[[], str | None]
    tree_outdated: Callable[[Path, str], bool] = _bundle_outdated
    bin_major: Callable[[Path], int | None] = pg_bundle.bundle_major
    free_bytes: Callable[[Path], int] = free_bytes
    tree_bytes: Callable[[Path], int] = tree_bytes
    stat_path: Callable[..., os.stat_result] = os.stat
    mountinfo: Callable[[], str] = read_mountinfo


def _gib(count: int) -> str:
    return f"{count / 1024**3:.2f} GiB"


def _platform(inputs: PrecheckInputs) -> Refusal | None:
    if inputs.platform != "win32":
        return None
    return Refusal(
        "platform", "this migration does not run on Windows yet",
        f"Windows support comes in a later release; until then keep using the PostgreSQL {SOURCE_MAJOR} cluster.",
    )


def _root(inputs: PrecheckInputs) -> Refusal | None:
    if inputs.euid != 0:
        return None
    return Refusal(
        "root", "nx is running as root, and PostgreSQL's initdb and pg_upgrade refuse to run as root",
        f"run this again as the unprivileged user that owns {inputs.config_dir}.",
    )


def _override(inputs: PrecheckInputs) -> Refusal | None:
    held = [name for name in _OVERRIDE_VARS if inputs.environ.get(name, "").strip()]
    if not held:
        return None
    names = " and ".join(held)
    return Refusal(
        "override", f"{names} is set, so the PostgreSQL that would run is not the one this migration installs",
        f"unset {names} and run this again.",
    )


def _engine_pin(inputs: PrecheckInputs) -> Refusal | None:
    match = _TAG_RE.fullmatch(inputs.pinned_tag or "")
    if match and tuple(int(part) for part in match.groups()) >= MIN_ENGINE_VERSION:
        return None
    wanted = ".".join(str(part) for part in MIN_ENGINE_VERSION)
    if inputs.environ.get("NEXUS_SERVICE_TAG", "").strip():
        remedy = "unset NEXUS_SERVICE_TAG and run this again."
    else:
        remedy = "upgrade nx to a release that pins such an engine, run `nx upgrade`, then run this again."
    return Refusal(
        "engine_pin", f"the pinned engine is {inputs.pinned_tag or 'not set'} and {wanted} or later is needed", remedy,
    )


def _cluster_version(inputs: PrecheckInputs) -> Refusal | None:
    major = pg_bundle._data_major(inputs.pgdata)  # noqa: SLF001 - the swap guard's own reading of PG_VERSION
    if major == SOURCE_MAJOR:
        return None
    if major is None:
        return Refusal(
            "cluster_version", f"there is no PostgreSQL cluster at {inputs.pgdata}",
            "there is nothing to migrate; `nx init` creates a cluster on a new install.",
        )
    if major < SOURCE_MAJOR:
        from nexus.daemon.pg_bundle_source import pg_upgrade_command  # noqa: PLC0415 - this refusal only

        remedy = (
            f"first move it to PostgreSQL {SOURCE_MAJOR} with "
            f"`{pg_upgrade_command(major, inputs.config_dir)}` (--apply upgrades), then run this again."
        )
    else:
        remedy = "there is nothing to migrate."
    return Refusal(
        "cluster_version",
        f"the cluster at {inputs.pgdata} is PostgreSQL {major}, and this migration starts from {SOURCE_MAJOR}", remedy,
    )


def _movable(inputs: PrecheckInputs, check: str, what: str, path: Path) -> Refusal | None:
    """The swap renames *path* aside and renames a new directory to its name, which works only for a plain
    directory that is not a mount point. An absent one is left to the checks that read it.

    On Linux a mount point is one the mount table lists, a bind mount from the same filesystem included.
    Elsewhere it is a directory whose device differs from its parent's, so a same-filesystem bind mount there
    is not detected."""
    try:
        info = inputs.stat_path(path, follow_symlinks=False)
    except FileNotFoundError:
        return None
    real = os.path.realpath(path)
    stop = "stop the service with `nx daemon service stop`"
    again = "then start the service and run this again."
    if stat.S_ISLNK(info.st_mode):
        return Refusal(
            check,
            f"{what} {path} is a symlink to {real}, and the upgrade renames it: the link would move, and the new "
            f"directory would be written on the filesystem of {path.parent}",
            f"{stop}, remove the link {path}, move {real} to {path}, {again}",
        )
    if inputs.platform.startswith("linux"):
        mounted = real in mount_targets(inputs.mountinfo())
    else:
        mounted = info.st_dev != inputs.stat_path(path.parent).st_dev
    if mounted:
        return Refusal(
            check,
            f"{what} {real} is a mount point, and the upgrade renames it, which a mount point does not allow",
            f"{stop}, copy {real} into a plain directory beside it, unmount {real}, give that directory the name "
            f"{path}, {again}",
        )
    return None


def _data_dir_movable(inputs: PrecheckInputs) -> Refusal | None:
    return _movable(inputs, "data_dir_movable", "the data directory", inputs.pgdata)


def _bundle_root_movable(inputs: PrecheckInputs) -> Refusal | None:
    root = pg_bundle.bundle_extract_root(inputs.config_dir)
    return _movable(inputs, "bundle_root_movable", "the PostgreSQL bundle directory", root)


def _absent_tools(bin_dir: Path, tools: Sequence[str], platform: str) -> list[str]:
    suffix = PgBinaries.from_dir(bin_dir, platform=platform).pg_ctl.suffix
    return [name for name in tools if not (bin_dir / f"{name}{suffix}").is_file()]


def _marker_digest(tree: Path) -> str | None:
    """The archive digest (bare hex) the extraction marker of *tree* records; ``None`` when it records none or
    there is no marker."""
    try:
        identity = (tree / pg_bundle._EXTRACT_MARKER).read_text(encoding="utf-8")  # noqa: SLF001
    except FileNotFoundError:
        return None
    return identity.removeprefix("sha256=").removesuffix("\n") if _IDENTITY_RE.fullmatch(identity) else None


def _planned_record(inputs: PrecheckInputs, *, source: str = "", target: str | None = None) -> MigrationState:
    """The record this migration would write, for the names and the check that take one. Nothing writes it."""
    return MigrationState(
        phase=Phase.PLANNED, system_identifier="", source_major=SOURCE_MAJOR, target_major=TARGET_MAJOR,
        source_tree_digest=source, data_path=inputs.pgdata,
        tree_path=pg_bundle.bundle_extract_root(inputs.config_dir), data_checksums=False,
        target_archive_digest=target,
    )


def _source_tree(inputs: PrecheckInputs) -> Refusal | None:
    root = pg_bundle.bundle_extract_root(inputs.config_dir)
    tag = inputs.pinned_tag or "<engine tag>"
    install = (
        f"`nx daemon service install-binary {tag} --config-dir {shlex.quote(str(inputs.config_dir))}`, "
        "then run this again."
    )
    refresh = "run `nx upgrade` with the engine idle to refresh the bundle, then run this again."

    def refused(reason: str, remedy: str) -> Refusal:
        return Refusal("source_tree", reason, remedy)

    if not pg_bundle.is_bundle_extracted(root):
        return refused(
            f"no complete PostgreSQL {SOURCE_MAJOR} bundle is extracted at {root}, and pg_upgrade needs it",
            f"download and extract it with {install}",
        )
    anew = f"move {shlex.quote(str(root))} aside, then download and extract the bundle with {install}"
    bin_dir = pg_bundle.bundle_bin_dir(root)
    if missing := _absent_tools(bin_dir, _SOURCE_TOOLS, inputs.platform):
        return refused(f"the bundle at {root} is incomplete: it has no {', '.join(missing)}", anew)
    major = inputs.bin_major(bin_dir)
    if major != SOURCE_MAJOR:
        found = "reports no version" if major is None else f"is PostgreSQL {major}"
        return refused(f"the bundle at {root} {found}, not PostgreSQL {SOURCE_MAJOR}", anew)
    vector = pg_bundle._vector_default(root)  # noqa: SLF001 - the swap guard's own reading
    if vector != PG17_VARIANT_VECTOR:
        older = bool(vector) and pg_bundle._keeps_vector_line(vector, PG17_VARIANT_VECTOR)  # noqa: SLF001
        return refused(
            f"the bundle at {root} has pgvector {vector or 'unreadable'}, and this migration is tested from "
            f"{PG17_VARIANT_VECTOR} only",
            refresh if older else "this install cannot be migrated by this release; keep using it and report it.",
        )
    if inputs.tree_outdated(inputs.config_dir, inputs.pinned_tag or ""):
        return refused(f"the bundle at {root} is behind the one this release takes", refresh)
    return None


def _tablespaces(inputs: PrecheckInputs) -> Refusal | None:
    held = sorted(os.listdir(inputs.pgdata / "pg_tblspc"))
    if not held:
        return None
    return Refusal(
        "tablespaces", f"the cluster has external tablespaces (pg_tblspc holds {', '.join(held)})",
        "move their objects to pg_default, run DROP TABLESPACE for each, then run this again.",
    )


def _prepared_transactions(inputs: PrecheckInputs) -> Refusal | None:
    held = inputs.query(_PREPARED_SQL)
    if not held:
        return None
    return Refusal(
        "prepared_transactions", f"the cluster holds prepared transactions: {', '.join(held)}",
        "finish each one in its database with COMMIT PREPARED or ROLLBACK PREPARED '<gid>', then run this again.",
    )


def _replication_slots(inputs: PrecheckInputs) -> Refusal | None:
    held = inputs.query(_SLOTS_SQL)
    if not held:
        return None
    return Refusal(
        "replication_slots", f"the cluster has replication slots: {', '.join(held)}",
        "stop what consumes each one, drop it with SELECT pg_drop_replication_slot('<name>'), then run this again.",
    )


def _reembed_jobs(inputs: PrecheckInputs) -> Refusal | None:
    held = inputs.query(_REEMBED_SQL)
    if not held:
        return None
    return Refusal(
        "reembed_jobs",
        f"the engine holds unfinished re-embed jobs: {', '.join(held)}. The migration starts an engine on the copy, "
        "which would carry such a job on there and could spend Voyage credit",
        "let each one finish (`nx collection re-embed --status` shows it; a paused or failed one needs "
        "`nx collection re-embed --resume JOB`), or cancel it with `nx collection re-embed --abort JOB`, then run "
        "this again.",
    )


def _engine_idle(inputs: PrecheckInputs) -> Refusal | None:
    busy = inputs.busy_reason()
    if not busy:
        return None
    return Refusal(
        "engine_idle", f"the engine is not idle: {busy}",
        "wait until `nx daemon service status` shows no background work, then run this again.",
    )


def _target_tree(inputs: PrecheckInputs) -> Refusal | None:
    tree = inputs.next_tree
    remedy = f"move {shlex.quote(str(tree))} aside if it exists and run this again, which stages the bundle anew."

    def refused(reason: str) -> Refusal:
        return Refusal("target_tree", reason, remedy)

    try:
        identity = (tree / pg_bundle._EXTRACT_MARKER).read_text(encoding="utf-8")  # noqa: SLF001
    except FileNotFoundError:
        return refused(f"no staged PostgreSQL {TARGET_MAJOR} bundle is at {tree}")
    if not _IDENTITY_RE.fullmatch(identity):
        return refused(f"the bundle at {tree} is not verified: its marker records no archive digest")
    bin_dir = pg_bundle.bundle_bin_dir(tree)
    missing = PgBinaries.from_dir(bin_dir, platform=inputs.platform).missing_names()
    missing += _absent_tools(bin_dir, _UPGRADE_TOOLS, inputs.platform)
    if not any(p.with_name("amcheck.control").is_file() for p in pg_bundle.pg_background_control_files(tree)):
        missing.append("amcheck")
    if missing:
        return refused(f"the bundle at {tree} is incomplete: it has no {', '.join(missing)}")
    major = inputs.bin_major(bin_dir)
    if major != TARGET_MAJOR:
        found = "reports no version" if major is None else f"is PostgreSQL {major}"
        return refused(f"the bundle at {tree} {found}, not PostgreSQL {TARGET_MAJOR}")
    return None


def _retained_copies(inputs: PrecheckInputs) -> Refusal | None:
    """The swap renames the 17 data directory and tree to these names, and a rename onto one fails half way."""
    record = _planned_record(inputs)
    held: list[str] = []
    for path in (record.data_retained_path, record.tree_retained_path):
        try:
            inputs.stat_path(path, follow_symlinks=False)
        except FileNotFoundError:
            continue
        held.append(str(path))
    if not held:
        return None
    names = " and ".join(held)
    return Refusal(
        "retained_copy",
        f"{names} already exists, and the upgrade renames the PostgreSQL {SOURCE_MAJOR} copy to that name",
        f"move {names} somewhere else (it may hold an earlier PostgreSQL {SOURCE_MAJOR} copy, so keep it until you "
        "know what it is), then run this again.",
    )


def _superuser_password(inputs: PrecheckInputs) -> Refusal | None:
    path = inputs.config_dir / CREDENTIALS_FILENAME
    try:
        recorded = _read_credentials(path).get(SUPERUSER_PASS_KEY)
    except FileNotFoundError:
        recorded = None
    if recorded:
        return None
    return Refusal(
        "superuser_password",
        f"{path} records no {SUPERUSER_PASS_KEY}, and the new cluster is initialized with that password",
        "run `nx init`, which records one for a cluster that still trusts local connections; if it says the cluster "
        "already requires a password, follow what it says. Then run this again.",
    )


def _recovery_pair(inputs: PrecheckInputs) -> Refusal | None:
    """The cutover's own check of both recovery pairs (:func:`~nexus.db.pg_upgrade.recovery_pair.preflight_pair`),
    run now: after the copy, its failure throws the copy away. With no 19 tree staged or no 17 tree extracted there
    is nothing to match them to, and ``target_tree`` or ``source_tree`` refuses."""
    root = pg_bundle.bundle_extract_root(inputs.config_dir)
    target = _marker_digest(inputs.next_tree)
    if target is None or not pg_bundle.is_bundle_extracted(root):
        return None
    install = (
        f"`nx daemon service install-binary {inputs.pinned_tag or '<engine tag>'} "
        f"--config-dir {shlex.quote(str(inputs.config_dir))}`"
    )
    if inputs.config_dir.is_symlink():
        remedy = (
            f"replace the link {inputs.config_dir} with the directory it points to, "
            f"{os.path.realpath(inputs.config_dir)}, then run this again."
        )
    else:
        remedy = (
            f"put the PostgreSQL {SOURCE_MAJOR} recovery pair back with {install}, then run this again, which "
            f"stages the {TARGET_MAJOR} pair anew."
        )
    source = _marker_digest(root)
    if source is None:
        return Refusal(
            "recovery_pair",
            f"the bundle at {root} records no archive digest, so its recovery archive cannot be matched to it",
            f"move {shlex.quote(str(root))} aside, extract the bundle with {install}, then run this again.",
        )
    try:
        preflight_pair(inputs.config_dir, _planned_record(inputs, source=source, target=target))
    except MigrationStateError as exc:
        return Refusal("recovery_pair", str(exc), remedy)
    return None


def copy_space_needed(data_bytes: int) -> int:
    """Bytes the copy of *data_bytes* of data needs beside it: 1.1 times the data and the headroom."""
    return (data_bytes * 11 + 9) // 10 + DATA_HEADROOM_BYTES


def _leftover_copy_bytes(inputs: PrecheckInputs) -> int:
    """Bytes of a 19 copy an earlier run left beside the data directory, which the next run removes once its checks
    pass. Only a record that accounts for the directory counts it."""
    record = read_state(inputs.config_dir)
    if record is None or record.phase not in (Phase.ROLLED_BACK, *PRE_SWAP_PHASES):
        return 0
    copy = record.data_next_path
    return inputs.tree_bytes(copy) if copy.is_dir() else 0


def _earlier_tree_bytes(inputs: PrecheckInputs, *, keeps_staged: bool) -> int:
    """Bytes of the 19 trees that are gone before the copy: the one staging moved aside, and a marked one it will
    replace (the run drops both)."""
    stale = [replaced_bundle_root(inputs.config_dir)]
    if not keeps_staged and _marker_digest(inputs.next_tree) is not None:
        stale.append(inputs.next_tree)
    return sum(inputs.tree_bytes(path) for path in stale if path.is_dir())


def _disk_data(inputs: PrecheckInputs) -> Refusal | None:
    """What is still to be written: the copy, and the 19 tree unless the staged one is of the pinned release (staging
    unpacks another over a tree of any other). What an earlier run left, a data copy or a tree, goes before the copy
    and counts as free for it. It does not for the unpacking, which comes first."""
    data = inputs.tree_bytes(inputs.pgdata)
    need = copy_space_needed(data)
    parts = f"1.1 times the data ({_gib(data)}) and {_gib(DATA_HEADROOM_BYTES)}"
    unstaged = 0
    keeps_staged = staged_is_from(inputs.config_dir, inputs.pinned_tag)
    if not keeps_staged:
        tree = unstaged = inputs.tree_bytes(pg_bundle.bundle_extract_root(inputs.config_dir))
        need += tree
        parts += (
            f", plus the PostgreSQL {TARGET_MAJOR} bundle, not yet unpacked (about {_gib(tree)}, "
            f"the size of the {SOURCE_MAJOR} one)"
        )
    where = inputs.pgdata.parent  # the new data directory is written beside the old one
    now = inputs.free_bytes(where)
    copy = _leftover_copy_bytes(inputs)
    free = now + copy + _earlier_tree_bytes(inputs, keeps_staged=keeps_staged)
    if free >= need:
        if now >= unstaged:
            return None
        earlier = (f"the earlier PostgreSQL {TARGET_MAJOR} copy there" if copy
                   else f"the PostgreSQL {TARGET_MAJOR} bundle staged there from another release")
        return Refusal(
            "disk_data",
            f"{_gib(now)} is free on the filesystem of {where}, and the PostgreSQL {TARGET_MAJOR} bundle (about "
            f"{_gib(unstaged)}) is unpacked before {earlier} is removed",
            f"free at least {_gib(unstaged - now)} there, then run this again.",
        )
    return Refusal(
        "disk_data", f"{_gib(free)} is free on the filesystem of {where} and {_gib(need)} is needed: {parts}",
        f"free at least {_gib(need - free)} there, then run this again.",
    )


def _disk_logs(inputs: PrecheckInputs) -> Refusal | None:
    free = inputs.free_bytes(inputs.work_dir)
    if free >= LOG_SPACE_BYTES:
        return None
    return Refusal(
        "disk_logs",
        f"{_gib(free)} is free in {inputs.work_dir} and pg_upgrade's logs need {_gib(LOG_SPACE_BYTES)}",
        "free space there, then run this again.",
    )


_Check = Callable[[PrecheckInputs], "Refusal | None"]

_AGAIN = "fix what the message names, then run this again."
_START = "start the local service with `nx daemon service start` so PostgreSQL is running, then run this again."

#: ``(name, check, what it reads, what to do when it cannot be read)``, in the order reported.
_CHECKS: tuple[tuple[str, _Check, str, str], ...] = (
    ("platform", _platform, "the platform", _AGAIN),
    ("root", _root, "the user", _AGAIN),
    ("override", _override, "the environment", _AGAIN),
    ("engine_pin", _engine_pin, "the pinned engine", _AGAIN),
    ("cluster_version", _cluster_version, "the cluster's version", _AGAIN),
    ("data_dir_movable", _data_dir_movable, "the data directory", _AGAIN),
    ("source_tree", _source_tree, f"the PostgreSQL {SOURCE_MAJOR} bundle", _AGAIN),
    ("bundle_root_movable", _bundle_root_movable, "the PostgreSQL bundle directory", _AGAIN),
    ("retained_copy", _retained_copies, f"whether a PostgreSQL {SOURCE_MAJOR} copy is already set aside", _AGAIN),
    ("superuser_password", _superuser_password, "the recorded superuser password", _AGAIN),
    ("tablespaces", _tablespaces, "the cluster's tablespaces", _AGAIN),
    ("prepared_transactions", _prepared_transactions, "prepared transactions", _START),
    ("replication_slots", _replication_slots, "replication slots", _START),
    ("reembed_jobs", _reembed_jobs, "re-embed jobs", _START),
    ("engine_idle", _engine_idle, "whether the engine is idle", _AGAIN),
    ("target_tree", _target_tree, f"the PostgreSQL {TARGET_MAJOR} bundle", _AGAIN),
    ("recovery_pair", _recovery_pair, "the PostgreSQL recovery pair", _AGAIN),
    ("disk_data", _disk_data, "the free disk space", _AGAIN),
    ("disk_logs", _disk_logs, "the free space for logs", _AGAIN),
)


#: Every check's name, in the order reported.
CHECK_NAMES: tuple[str, ...] = tuple(name for name, *_ in _CHECKS)


def run_prechecks(inputs: PrecheckInputs, *, only: str | None = None) -> tuple[Refusal, ...]:
    """Every refusal *inputs* draws, in a fixed order; ``()`` when the migration may start. *only* runs one
    check by name (the job's tablespace recheck after the drain)."""
    if only is not None and only not in CHECK_NAMES:
        raise ValueError(f"no precheck named {only!r}")
    refusals: list[Refusal] = []
    for name, check, subject, unreadable in _CHECKS:
        if only is not None and name != only:
            continue
        try:
            refusal = check(inputs)
        except Exception as exc:  # noqa: BLE001 - a check that cannot look refuses; it never passes
            _log.warning("pg_major_precheck_unreadable", check=name, error=type(exc).__name__)
            refusal = Refusal(name, f"could not check {subject}: {type(exc).__name__}: {exc}", unreadable)
        if refusal is not None:
            refusals.append(refusal)
    return tuple(refusals)
