# SPDX-License-Identifier: AGPL-3.0-or-later
"""Move the recovery archive and receipt when admitting PostgreSQL 19 (nexus-3rc7t.16).

The caller holds the service spawn lock and records the direction before
moving either pair. Both generations remain recoverable across the four
file renames. The recorded digests and file locations identify the last
completed rename, including when rollback starts part way through promotion.
"""

from __future__ import annotations

import json
import re
import stat
from pathlib import Path

from nexus.daemon.binary_install import _PG_SIDECAR_NAME, compute_sha256, pg_bundle_dest
from nexus.daemon.replace_guard import replace_with_retry
from nexus.db.pg_upgrade.state import MigrationState, MigrationStateError, fsync_dir

type _Rename = tuple[Path, Path]


def preflight_pair(config_dir: Path, record: MigrationState) -> None:
    """Require the original 17 and staged 19 recovery pairs before admission."""
    _, position = _validated_moves(config_dir, record)
    if position != 0:
        raise MigrationStateError("the PostgreSQL recovery pair has already started moving")


def pair_has_moved(config_dir: Path) -> bool:
    """Whether anything of the 17 pair has been set aside, which only admission does. The first move goes there, so
    this is true from then until a rollback has put the pair back."""
    active = pg_bundle_dest(config_dir)
    retained = active.parent / "pg17-retained"
    try:
        return any(_mode(retained / name) is not None for name in (active.name, _PG_SIDECAR_NAME))
    except OSError as exc:  # "could not look" is not "nothing moved"
        raise MigrationStateError(f"cannot examine {retained}: {exc}") from exc


def require_promoted_pair(config_dir: Path, record: MigrationState) -> None:
    """Refuse engine startup until all archive and receipt moves are complete."""
    moves, position = _validated_moves(config_dir, record)
    if position != len(moves):
        raise MigrationStateError("resume admission to finish moving the recovery pair before starting 19")


def move_pair(config_dir: Path, record: MigrationState, *, forward: bool) -> None:
    """Finish promoting the 19 recovery pair, or restore the 17 pair on rollback.

    Verify the bytes and receipts of both generations before moving anything.
    An interrupted promotion can be undone directly from any intermediate step.
    """
    moves, position = _validated_moves(config_dir, record)
    pending = moves[2][0].parent
    retained = moves[0][1].parent
    service = moves[0][0].parent
    # A process can have died after rename and before either fsync, including
    # on the last step. Settle that rename before moving on or returning.
    for directory in (pending, retained, service):
        if directory.is_dir():
            fsync_dir(directory)
    remaining = moves[position:] if forward else tuple((dst, src) for src, dst in reversed(moves[:position]))
    for src, dst in remaining:
        if not dst.parent.is_dir():
            dst.parent.mkdir()
            fsync_dir(service)
        if _mode(dst) is not None:
            raise MigrationStateError(f"the PostgreSQL recovery path is already occupied: {dst}")
        replace_with_retry(src, dst)
        fsync_dir(dst.parent)
        fsync_dir(src.parent)


def _validated_moves(config_dir: Path, record: MigrationState) -> tuple[tuple[_Rename, ...], int]:
    source = record.source_tree_digest
    target = record.target_archive_digest
    if (
        (record.source_major, record.target_major) != (17, 19)
        or not re.fullmatch(r"[0-9a-f]{64}", source)
        or target is None
        or not re.fullmatch(r"[0-9a-f]{64}", target)
        or source == target
    ):
        raise MigrationStateError("the PostgreSQL recovery pair needs distinct recorded digests for 17 and 19")

    active_archive = pg_bundle_dest(config_dir)
    service = active_archive.parent
    pending = service / "pg19-pending"
    retained = service / "pg17-retained"
    archive_name = active_archive.name
    active_receipt = service / _PG_SIDECAR_NAME
    pending_archive = pending / archive_name
    pending_receipt = pending / _PG_SIDECAR_NAME
    moves = (
        (active_archive, retained / archive_name),
        (active_receipt, retained / _PG_SIDECAR_NAME),
        (pending_archive, active_archive),
        (pending_receipt, active_receipt),
    )

    try:
        _check_directory(config_dir, required=True)
        _check_directory(service, required=True)
        _check_directory(pending, required=False)
        _check_directory(retained, required=False)
        actual = {}
        for file in dict.fromkeys(path for move in moves for path in move):
            digest = _file_digest(file, archive_name)
            if digest is not None:
                if digest not in (source, target):
                    raise MigrationStateError(f"the PostgreSQL recovery digest at {file} differs from the record")
                actual[file] = digest
    except OSError as exc:
        raise MigrationStateError(f"cannot read the PostgreSQL recovery pair: {exc}") from exc

    expected = {
        active_archive: source, active_receipt: source, pending_archive: target, pending_receipt: target,
    }
    for position, (src, dst) in enumerate(moves):
        if actual == expected:
            return moves, position
        expected[dst] = expected.pop(src)
    if actual == expected:
        return moves, len(moves)
    raise MigrationStateError(
        f"the PostgreSQL recovery files in {service}, {pending} and {retained} do not match a completed move step"
    )


def _mode(path: Path) -> int | None:
    try:
        return path.lstat().st_mode
    except FileNotFoundError:
        return None


def _check_directory(path: Path, *, required: bool) -> None:
    mode = _mode(path)
    if mode is None and not required:
        return
    if mode is None or not stat.S_ISDIR(mode) or path.is_junction():
        raise MigrationStateError(f"the PostgreSQL recovery directory must be a regular directory: {path}")


def _file_digest(path: Path, archive_name: str) -> str | None:
    mode = _mode(path)
    if mode is None:
        return None
    if not stat.S_ISREG(mode):
        raise MigrationStateError(f"the PostgreSQL recovery file must be a regular file: {path}")
    if path.name == archive_name:
        return compute_sha256(path)
    try:
        receipt = json.loads(path.read_bytes())
    except (ValueError, RecursionError) as exc:
        raise MigrationStateError(f"cannot read the PostgreSQL recovery receipt {path}: {exc}") from exc
    if (
        not isinstance(receipt, dict)
        or receipt.get("asset") != archive_name
        or not isinstance(digest := receipt.get("sha256"), str)
    ):
        raise MigrationStateError(f"the PostgreSQL recovery receipt {path} must name {archive_name} and its digest")
    return digest
