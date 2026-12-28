# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cut over a validated local cluster, or restore the retained source (nexus-3rc7t.16).

The job serializes migration commands. It calls cutover and rollback with
both servers stopped under the spawn lock, inside quiesced(restart_after=False);
both refuse without the lock or with a server running on a data directory.
Release that lock before start_and_verify, which refuses a held one. finalize
takes it for its last checks and the deletion, and refuses a server running on
the retained data directory. The private engine smoke belongs to validation,
before handing the stopped target to cutover.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from shutil import rmtree
from typing import Protocol

from nexus.daemon.replace_guard import replace_with_retry
from nexus.daemon.service_registry import ServiceRegistry
from nexus.db.pg_provision import CREDENTIALS_FILENAME, _read_credentials
from nexus.db.pg_upgrade import state
from nexus.db.pg_upgrade.recovery_pair import move_pair, pair_has_moved, preflight_pair, require_promoted_pair
from nexus.db.pg_upgrade.source_check import live_target_identifier, target_identifier, verify_source
from nexus.db.pg_upgrade.start_fence import live_server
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
        if path.is_symlink() or path.is_junction() or path.is_mount() or (path.exists() and not path.is_dir()):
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
        if step.target.exists() or step.target.is_symlink() or step.target.is_junction():
            raise IllegalTransition(f"refusing to replace an occupied directory: {step.target}")
        replace_with_retry(step.source, step.target, raise_original=True)
        state.fsync_dir(step.source.parent)


def _require_job(root: Path) -> None:
    if not state.holds_spawn_lock(root):
        raise IllegalTransition("this step needs the service spawn lock, which the upgrade job does not hold")


def _require_no_server(*directories: Path) -> None:
    """No data directory may move, be recorded as restored or be deleted under a running server."""
    for data in directories:
        if (pid := live_server(data)) is not None:
            raise IllegalTransition(f"PostgreSQL is still running on {data} (pid {pid}): stop it and run this again")


def _require_stopped(record: MigrationState) -> None:
    """Every data directory of both clusters, as a swap or a rollback needs them."""
    _require_no_server(record.data_path, record.data_next_path, record.data_retained_path)


def _job_lock(root: Path) -> AbstractContextManager[object]:
    """The spawn lock, taken without waiting unless this thread holds it already."""
    if state.holds_spawn_lock(root):
        return nullcontext()
    return ServiceRegistry(dir=root, tier=state.SPAWN_LOCK_TIER).try_hold_spawn_lock()


def rollback(config_dir: Path, *, discard_writes: bool = False) -> MigrationState:
    """Restore and verify 17 before permitting a restart. Keep 19 at .next."""
    root = config_dir.absolute()
    _require_job(root)
    record, plan = _current(root)
    if record.phase is Phase.ROLLED_BACK:
        return record
    _require_stopped(record)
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
        # The files too: a record that lost its admission time must not leave the 19 pair in place.
        if record.admitted_at is not None or pair_has_moved(root):
            move_pair(root, record, forward=False)
    verify_source(root, record)
    return state.advance(root, Phase.ROLLED_BACK)


def cutover(config_dir: Path, verdict: Verdict | None = None) -> MigrationState:
    """Start with a fresh validation verdict or resume a committed swap direction."""
    root = config_dir.absolute()
    _require_job(root)
    record, plan = _current(root)
    if record.phase is Phase.VALIDATED and verdict is None:
        raise IllegalTransition("a fresh validation verdict is required")
    if record.phase not in (Phase.VALIDATED, Phase.SWAPPING, Phase.SWAPPED, Phase.ADMITTED):
        raise IllegalTransition(f"cannot cut over from {record.phase}")
    _require_stopped(record)
    try:
        if record.phase is Phase.VALIDATED:
            if verdict is None or verdict.ok is not True:
                raise IllegalTransition("PostgreSQL 19 validation failed")
            preflight_pair(root, record)
            # Without a recorded smoke there is nothing to compare: advance refuses that case itself.
            if record.smoke_passed and (
                target_identifier(record.tree_next_path, record.data_next_path) != record.target_system_identifier
            ):
                raise IllegalTransition("the staged PostgreSQL 19 cluster is not the one the engine check passed on")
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
    if state.holds_spawn_lock(root):
        raise IllegalTransition("release the service spawn lock first: the service start would wait on this job")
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

    Bind the backup to the smoke-tested and live target. A caller ID can
    only veto removal. After interruption the durable authorization stands
    for the verified backup, but the live target must still match.
    """
    root = config_dir.absolute()
    record, plan = _current(root)
    if plan.action is Action.DONE:
        return record
    retained = (record.data_retained_path, record.tree_retained_path, root / "service/pg17-retained")
    if plan.action not in (Action.AWAIT_FINALIZE, Action.FINISH_FINALIZE):
        raise IllegalTransition("finalize requires a successful service start on PostgreSQL 19")
    target = record.target_system_identifier
    if not record.smoke_passed or not target:
        raise IllegalTransition("missing PostgreSQL 19 smoke target identifier")
    backup: str | None = None
    if plan.action is Action.AWAIT_FINALIZE:
        admitted = record.admitted_at
        if (archive is None or verify_backup is None
                or admitted is None or not math.isfinite(admitted)):
            raise IllegalTransition("finalize requires a verified post-admission nx backup")
        if plan.reason or any(archive.resolve().is_relative_to(path.resolve()) for path in retained):
            raise IllegalTransition("finalize requires an intact retained copy and a backup outside it")
        proof = verify_backup(archive)
        if (proof is None or proof.major != record.target_major
                or not math.isfinite(proof.created_at) or proof.created_at <= admitted):
            raise IllegalTransition("the verified backup is not from this post-admission PostgreSQL 19 cluster")
        backup = getattr(proof, "system_identifier", None)
        if not backup:
            raise IllegalTransition("missing PostgreSQL 19 backup identifier")
    # The restore check above can take minutes and needs no lock. From here no start and no other command may move.
    with _job_lock(root):
        if _current(root)[0] != record:
            raise IllegalTransition("upgrade changed during backup verification")
        _require_no_server(record.data_retained_path)  # the live 19 on data_path stays up
        live = live_target_identifier(record)
        if live != target:
            if live == backup:
                raise IllegalTransition("smoke target identifier differs from the live cluster and backup")
            raise IllegalTransition("live PostgreSQL 19 identifier differs from the smoke target")
        if backup is not None and backup != target:
            raise IllegalTransition("backup identifier differs from the smoke target and live cluster")
        if target_system_identifier is not None and target_system_identifier != target:
            raise IllegalTransition("caller identifier differs from the smoke target")
        if plan.action is Action.AWAIT_FINALIZE:
            state.begin_finalize(root)
        for path in retained:
            try:
                path.lstat()
            except FileNotFoundError:
                pass
            else:
                rmtree(path)
            state.fsync_dir(path.parent)
        return state.advance(root, Phase.FINALIZED)
