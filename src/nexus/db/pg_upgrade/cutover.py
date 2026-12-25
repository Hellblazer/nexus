# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cut over a validated local cluster, or restore the retained source (nexus-3rc7t.16).

The job serializes migration commands. It calls cutover and rollback with
both servers stopped under the spawn lock, inside quiesced(restart_after=False).
Release that lock before start_and_verify. The private engine smoke belongs
to validation, before handing the stopped target to cutover.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path
from shutil import rmtree
from typing import Protocol

from nexus.daemon.replace_guard import replace_with_retry
from nexus.db.pg_provision import CREDENTIALS_FILENAME, _read_credentials
from nexus.db.pg_upgrade import state
from nexus.db.pg_upgrade.recovery_pair import move_pair, preflight_pair, require_promoted_pair
from nexus.db.pg_upgrade.source_check import verify_source
from nexus.db.pg_upgrade.state import Action, IllegalTransition, MigrationState, NextAction, Phase


class Verdict(Protocol):
    @property
    def ok(self) -> bool: ...


class VerifiedBackup(Protocol):
    """Returned only after archive digest and scratch restore counts match."""

    @property
    def major(self) -> int: ...

    @property
    def system_identifier(self) -> str: ...

    @property
    def created_at(self) -> float: ...


def _current(root: Path) -> tuple[MigrationState, NextAction]:
    record, plan = state.resume(root)
    if record is None or plan.action is Action.HALT:
        raise IllegalTransition(plan.reason or "no PostgreSQL upgrade to resume")
    data = _read_credentials(root / CREDENTIALS_FILENAME).get("PG_DATA")
    if (not data or Path(data) != record.data_path or record.tree_path != root / "pg-bundle"
            or (record.source_major, record.target_major) != (17, 19)):
        raise IllegalTransition("upgrade paths or versions disagree with the local installation")
    paths = (
        record.data_path, record.data_retained_path, record.data_next_path,
        record.tree_path, record.tree_retained_path, record.tree_next_path, root / "service",
    )
    for path in (*paths, root / "service/pg17-retained"):
        if path.is_symlink() or path.is_mount() or (path.exists() and not path.is_dir()):
            raise IllegalTransition(f"unsafe upgrade path: {path}")
    resolved = [p.resolve() for p in paths]
    if any(p.is_relative_to(q) or q.is_relative_to(p)
           for i, p in enumerate(resolved) for q in resolved[:i]):
        raise IllegalTransition("overlapping upgrade directories")
    return record, plan


def _rename(root: Path, record: MigrationState, plan: NextAction) -> None:
    # On resume the previous process may have died before syncing the last rename.
    for parent in {record.data_path.parent, record.tree_path.parent}:
        state.fsync_dir(parent)
    for step in plan.renames:
        state.record_rename(root, step)
        if step.target.exists() or step.target.is_symlink():
            raise IllegalTransition(f"refusing to replace an occupied directory: {step.target}")
        replace_with_retry(step.source, step.target, raise_original=True)
        state.fsync_dir(step.source.parent)


def rollback(config_dir: Path, *, discard_writes: bool = False) -> MigrationState:
    """Restore and verify 17 before permitting a restart. Keep 19 at .next."""
    root = config_dir.absolute()
    record, plan = _current(root)
    if record.phase is Phase.ROLLED_BACK:
        return record
    if record.phase in (Phase.ADMITTED, Phase.RETAINED) and not discard_writes:
        raise IllegalTransition(
            "Rollback loses every write made on PostgreSQL 19. "
            "Use --rollback --discard-writes-since-upgrade to accept that loss."
        )
    if record.phase not in state.PRE_SWAP_PHASES:
        if record.phase is not Phase.ROLLING_BACK:
            state.advance(root, Phase.ROLLING_BACK, discard_writes=discard_writes)
            record, plan = _current(root)
        if plan.action is not Action.ROLL_BACK:
            raise IllegalTransition("cannot resume rollback")
        _rename(root, record, plan)
        if record.admitted_at is not None:
            move_pair(root, record, forward=False)
    verify_source(root, record)
    return state.advance(root, Phase.ROLLED_BACK)


def cutover(config_dir: Path, verdict: Verdict | None = None) -> MigrationState:
    """Start with a fresh validation verdict or resume a committed swap direction."""
    root = config_dir.absolute()
    record, plan = _current(root)
    if record.phase is Phase.VALIDATED and verdict is None:
        raise IllegalTransition("a fresh validation verdict is required")
    if record.phase not in (Phase.VALIDATED, Phase.SWAPPING, Phase.SWAPPED, Phase.ADMITTED):
        raise IllegalTransition(f"cannot cut over from {record.phase}")
    try:
        if record.phase is Phase.VALIDATED:
            if verdict is None or verdict.ok is not True:
                raise IllegalTransition("PostgreSQL 19 validation failed")
            preflight_pair(root, record)
            state.advance(root, Phase.SWAPPING)
            record, plan = _current(root)
        if plan.action is Action.SWAP:
            _rename(root, record, plan)
            if record.phase is Phase.SWAPPING:
                state.advance(root, Phase.SWAPPED)
            record, plan = _current(root)
        if plan.action is Action.ADMIT:
            preflight_pair(root, record)
            record = state.advance(root, Phase.ADMITTED)
        if record.phase is not Phase.ADMITTED:
            raise IllegalTransition(f"cannot admit from {record.phase}")
    except Exception:
        # The write may have succeeded before fsync raised. Trust disk, never
        # the previous local phase, when deciding whether reversal is allowed.
        current = state.read_state(root)
        if current is not None and current.admitted_at is None:
            rollback(root)
        raise
    move_pair(root, record, forward=True)
    return record


def start_and_verify(config_dir: Path, *, smoke: Callable[[int], None]) -> MigrationState:
    """After lock release, start and check /version and one search. Smoke raises on failure."""
    root = config_dir.absolute()
    record, _ = _current(root)
    if record.phase is Phase.ROLLED_BACK:
        smoke(record.source_major)
        return record
    if record.phase is not Phase.ADMITTED:
        raise IllegalTransition(f"cannot start the upgraded service from {record.phase}")
    require_promoted_pair(root, record)
    smoke(record.target_major)
    return state.advance(root, Phase.RETAINED)


def finalize(
    config_dir: Path, *, archive: Path | None = None,
    verify_backup: Callable[[Path], VerifiedBackup] | None = None,
    target_system_identifier: str | None = None,
) -> MigrationState:
    """Remove only the retained generation, after a successful scratch restore.

    The caller supplies the current PG19 system identifier independently of
    the backup manifest. MigrationState.system_identifier belongs to PG17.
    A durable authorization survives partial deletion and process death.
    """
    root = config_dir.absolute()
    record, plan = _current(root)
    if plan.action is Action.DONE:
        return record
    retained = (record.data_retained_path, record.tree_retained_path, root / "service/pg17-retained")
    if plan.action is Action.AWAIT_FINALIZE:
        admitted = record.admitted_at
        if (archive is None or verify_backup is None or not target_system_identifier
                or admitted is None or not math.isfinite(admitted)):
            raise IllegalTransition("finalize requires a verified post-admission nx backup")
        if plan.reason or any(archive.resolve().is_relative_to(path.resolve()) for path in retained):
            raise IllegalTransition("finalize requires an intact retained copy and a backup outside it")
        proof = verify_backup(archive)
        if (proof is None or proof.major != record.target_major
                or proof.system_identifier != target_system_identifier
                or not math.isfinite(proof.created_at) or proof.created_at <= admitted):
            raise IllegalTransition("the verified backup is not from this post-admission PostgreSQL 19 cluster")
        if _current(root)[0] != record:
            raise IllegalTransition("upgrade changed during backup verification")
        state.begin_finalize(root)
    elif plan.action is not Action.FINISH_FINALIZE:
        raise IllegalTransition("finalize requires a successful service start on PostgreSQL 19")
    for path in retained:
        try:
            path.lstat()
        except FileNotFoundError:
            pass
        else:
            rmtree(path)
        state.fsync_dir(path.parent)
    return state.advance(root, Phase.FINALIZED)
