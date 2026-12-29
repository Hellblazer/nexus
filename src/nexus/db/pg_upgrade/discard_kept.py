# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline disposal of the PG19 artifacts of a verified rollback (nexus-357zy).

A partial removal can lose PG_VERSION or an extraction marker. Persist the identities of
the approved entries before the first removal, so retries can only shrink that exact set.
The receipt supplies no paths. Reconstruct all three roots from the install on every run.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from nexus.daemon import binary_install
from nexus.db import pg_bundle
from nexus.db.pg_upgrade import prechecks, recovery_pair, source_check, start_fence, state
from nexus.db.pg_upgrade.local_steps import LocalSteps
from nexus.db.pg_upgrade.state import MigrationState, MigrationStateError, Phase

_RECEIPT: str = "pg19-discard.json"


@dataclass(frozen=True)
class Preview:
    record: MigrationState
    targets: tuple[tuple[Path, int], ...]
    entries: frozenset[str]
    resuming: bool


def _info(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _plain(path: Path, *, directory: bool) -> os.stat_result:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise MigrationStateError(f"unsafe cleanup path (link, junction or unexpected type): {path}")
    return info


def check_root(root: Path) -> None:
    """Check both parents before the job opens its lock file."""
    _plain(root, directory=True)
    _plain(root / "service", directory=True)


def _receipt(root: Path) -> Path:
    return root / "service" / _RECEIPT


def interrupted(root: Path) -> bool:
    return _info(_receipt(root)) is not None


def _walk(
    path: Path, *, bundle: bool, inventory: set[str] | None = None, approved: frozenset[str] | None = None,
) -> int:
    """Fingerprint every name and object, including empty directories. Never traverse a mount."""
    if sys.platform.startswith("linux"):
        base = str(path.resolve(strict=True))
        if any(m == base or m.startswith(base + os.sep) for m in prechecks.mount_targets(prechecks.read_mountinfo())):
            raise MigrationStateError(f"mount in cleanup path: {path}")
    device = path.parent.stat().st_dev

    def visit(item: Path) -> int:
        info = item.lstat()
        directory = stat.S_ISDIR(info.st_mode)
        link = None
        if bundle and sys.platform != "win32" and stat.S_ISLNK(info.st_mode):
            # Shipped POSIX bundles link library sonames. Never descend through a link.
            # Its target may already be gone when retrying a partially removed tree.
            link = os.readlink(item)
            if os.path.isabs(link) or not item.resolve().is_relative_to(path.resolve()) or item.is_dir():
                raise MigrationStateError(f"unsafe bundle link: {item}")
        else:
            info = _plain(item, directory=directory)
        if info.st_dev != device or not info.st_ino:
            raise MigrationStateError(f"cannot verify a single filesystem for {item}")
        # Removing children changes directory times. The directory identity must remain.
        content = None if directory or link is not None else binary_install.compute_sha256(item)
        key = (str(item), info.st_dev, info.st_ino, link, content, None if directory else (info.st_size, info.st_mtime_ns))
        token = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        if inventory is not None:
            inventory.add(token)
        if approved is not None and token not in approved:
            raise MigrationStateError(f"unapproved or changed file during cleanup: {item}")
        if directory:
            size = sum(visit(child) for child in list(item.iterdir()))
        else:
            size = max(info.st_size, getattr(info, "st_blocks", 0) * 512)
        if approved is not None:
            latest = item.lstat()
            if not os.path.samestat(info, latest) or (not directory and (
                latest.st_size != info.st_size or latest.st_mtime_ns != info.st_mtime_ns
            )):
                raise MigrationStateError(f"file changed during cleanup: {item}")
            if directory:
                item.rmdir()  # An unexpected new entry must stop cleanup, never be removed.
            else:
                item.unlink()
        return size

    _plain(path, directory=True)
    return visit(path)


def _record_digest(root: Path) -> str:
    return hashlib.sha256(state.state_path(root).read_bytes()).hexdigest()


def _verify_original(root: Path, record: MigrationState, pending: Path) -> None:
    data, tree = record.data_next_path, record.tree_next_path
    if not record.target_system_identifier or not record.smoke_passed:
        raise MigrationStateError("the rollback did not record a verified PostgreSQL 19 copy")
    names = {binary_install.pg_bundle_dest(root).name, binary_install._PG_SIDECAR_NAME}
    if {p.name for p in pending.iterdir()} != names:
        raise MigrationStateError(f"unexpected files or incomplete recovery pair in {pending}")
    recovery_pair.preflight_pair(root, record)
    if pg_bundle._recorded_identity(tree) != f"sha256={record.target_archive_digest}\n":
        raise MigrationStateError("staged bundle identity differs from the rollback record")
    if (data / "PG_VERSION").read_text(encoding="ascii").strip() != "19":
        raise MigrationStateError(f"{data} is not a PostgreSQL 19 copy")
    if source_check.target_identifier(tree, data) != record.target_system_identifier:
        raise MigrationStateError("staged PostgreSQL 19 cluster differs from the rollback record")


def _protect_source(record: MigrationState) -> None:
    """The restored cluster may have acquired new tablespaces or relocated WAL after rollback."""
    data = record.data_path
    _plain(data / "pg_tblspc", directory=True)
    if any((data / "pg_tblspc").iterdir()):
        raise MigrationStateError("PostgreSQL 17 has external tablespaces; cannot discard the kept files")
    # A WAL link through postgres.next/../wal17 needs postgres.next even though
    # its final destination lies outside the copy. Reject relocated storage outright.
    # The source bundle may contain its own POSIX library aliases.
    stack = [data, record.tree_path]
    while stack:
        for child in stack.pop().iterdir():
            info = child.lstat()
            if stat.S_ISLNK(info.st_mode) or child.is_junction():
                if child.is_relative_to(data) or child.is_junction():
                    raise MigrationStateError(f"cannot confirm PostgreSQL 17 storage behind a link or junction: {child}")
                target = child.readlink()
                if target.is_absolute() or ".." in target.parts or not child.resolve().is_relative_to(record.tree_path.resolve()):
                    raise MigrationStateError(f"cannot confirm PostgreSQL 17 bundle link stays inside its tree: {child}")
            elif stat.S_ISDIR(info.st_mode):
                stack.append(child)


def preview(root: Path, steps: LocalSteps) -> Preview:
    """Validate the restored source and all targets before asking for consent, and again under lock."""
    check_root(root)
    record = state.read_state(root)
    if record is None or record.phase is not Phase.ROLLED_BACK:
        raise MigrationStateError("--discard-kept requires a completed rollback (rolled_back) to PostgreSQL 17")
    if (record.source_major, record.target_major) != (17, 19) or (
        record.data_path != steps.data() or record.tree_path != steps.tree()
    ):
        raise MigrationStateError("rollback record does not match the configured PostgreSQL 17 installation")
    data, tree = record.data_path, record.tree_path
    pending = root / "service/pg19-pending"
    paths = record.data_next_path, record.tree_next_path, pending
    for path in (data, tree):
        _plain(path, directory=True)
    if any(_info(p) for p in (record.data_retained_path, record.tree_retained_path)):
        raise MigrationStateError("unexpected retained PostgreSQL 17 directory")
    if steps.service_running() or steps.source_running() or start_fence.live_server(data) is not None:
        raise MigrationStateError("stop the service and PostgreSQL 17 first with nx daemon service stop --with-pg")
    entries: set[str] = set()
    targets = []
    for path in paths:
        if _info(path) is None:
            continue
        _plain(path, directory=True)
        resolved = path.resolve(strict=True)
        if (any(other.resolve().is_relative_to(resolved) for other in (root, data, tree, *paths) if other != path)
                or any(resolved.is_relative_to(other.resolve()) for other in (data, tree))):
            raise MigrationStateError(f"overlapping rollback paths at {path}")
        targets.append((path, _walk(path, inventory=entries, bundle=path == record.tree_next_path)))
    if _info(record.data_next_path) and start_fence.live_server(record.data_next_path) is not None:
        raise MigrationStateError("the PostgreSQL 19 copy is still running")
    _protect_source(record)
    source_check.verify_stopped_source(record)
    retry = interrupted(root)
    if retry:
        receipt = _receipt(root)
        _plain(receipt, directory=False)
        saved = json.loads(receipt.read_bytes())
        if not (isinstance(saved, dict) and saved.get("record") == _record_digest(root)
                and isinstance(saved.get("entries"), list) and entries.issubset(saved["entries"])):
            raise MigrationStateError("the approved rollback files changed during interrupted cleanup")
    elif targets:
        if len(targets) != len(paths):
            raise MigrationStateError("incomplete PostgreSQL 19 copy, bundle or pending archive")
        _verify_original(root, record, pending)
    return Preview(record, tuple(targets), frozenset(entries), retry)


def _remove(path: Path, approved: Preview) -> None:
    for cluster in (approved.record.data_path, approved.record.data_next_path):
        if _info(cluster) and start_fence.live_server(cluster) is not None:
            raise MigrationStateError(f"PostgreSQL started during cleanup: {cluster}")
    _walk(path, bundle=path == approved.record.tree_next_path, approved=approved.entries)
    state.fsync_dir(path.parent)


def remove(root: Path, approved: Preview) -> None:
    """Caller owns the job and spawn locks and has revalidated the approved preview."""
    receipt = _receipt(root)
    if not approved.resuming:
        binary_install._atomic_write_json(receipt, {"record": _record_digest(root), "entries": sorted(approved.entries)})
        with receipt.open("rb+") as stream:
            os.fsync(stream.fileno())
        state.fsync_dir(receipt.parent)
    for path, _ in approved.targets:
        _remove(path, approved)
    receipt.unlink()
    state.fsync_dir(receipt.parent)
