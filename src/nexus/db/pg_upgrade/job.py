# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PostgreSQL 17 to 19 upgrade of a local install: the job ``nx daemon service pg-upgrade`` drives
(nexus-3rc7t.15, RDR-272).

:func:`plan`, :func:`run`, :func:`rollback`, :func:`discard_kept`, :func:`finalize` and :func:`status` are the whole contract. A refusal
raises :class:`PgUpgradeRefused`; a run that started and failed returns a :class:`JobResult` with ``ok`` false.

The copy path of one run: under the service spawn lock, stage the 19 bundle, run the prechecks and ``begin``
the record; record ``fenced``; stop the service; take the source manifest; stop PostgreSQL 17; ``initdb``
``postgres.next``; ``pg_upgrade --check`` then ``--copy``; on a private server update the extensions and the
statistics and validate against the manifest; boot the pinned engine against the copy; swap; release the lock;
start the service on 19 and check it. A failure before the swap records ``rolled_back``, discards the copy and
restarts what was stopped; the 17 cluster was never written to after the drain. ``run`` on a recorded upgrade
resumes it by :func:`nexus.db.pg_upgrade.state.next_action`.

**The 19 copy a rollback leaves is kept.** A rollback after the swap leaves the 19 data directory beside the 17 one
as ``<data>.next``, holding everything written on 19. The next upgrade run removes it only when nothing is left to
refuse it: after its prechecks, and after the service and PostgreSQL 17 have stopped, just before ``initdb``. So a
refused ``--apply`` or ``--check-only`` keeps it, and a staged 19 tree that was already there (one of other bytes is
moved aside while the run stages its own, and put back). It costs as much disk as a second data directory.
:func:`plan` and :func:`status` report its size as ``reclaimable_bytes``, and the disk precheck counts that space as
free for the copy, not for a tree that is still to be unpacked. A staged tree of another release counts as still to be
unpacked, and its space, like that of a tree moved aside, as free for the copy. An explicit --discard-kept can remove these files offline instead.

Each command also publishes its phases to the offline status file (:mod:`nexus.db.pg_upgrade.status`).

One command at a time: ``run``, ``rollback`` and ``finalize`` hold ``service/pg19-job.lock``, which is also how
:func:`status` knows a job is alive. Everything the job does to programs and processes goes through
:class:`nexus.db.pg_upgrade.local_steps.LocalSteps`, passed to :class:`UpgradeJob`.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

import structlog

from nexus._locking import lock_fd, unlock_fd
from nexus._winsec import open_private
from nexus.backup.manifest import MANIFEST_SUFFIX, ManifestError, read_manifest
from nexus.backup import verify as backup_verify
from nexus.backup.verify import BackupVerificationError, VerifiedBackup
from nexus.daemon.binary_install import BinaryVerificationError, resolve_service_tag
from nexus.daemon.pg_bundle_next import StagedBundle, staged_is_from
from nexus.daemon.replace_quiesce import ReplaceBlockedError
from nexus.daemon.service_registry import ServiceRegistry, SpawnLockBusyError, SpawnLockHold, StartFencedError
from nexus.daemon.storage_service_daemon import StorageServiceStartError
from nexus.db import pg_bundle
from nexus.db.pg_upgrade import cutover, engine_smoke, prechecks, source_check, start_fence, state, validate
from nexus.db.pg_upgrade import discard_kept as cleanup
from nexus.db.pg_upgrade.local_steps import VALIDATION_FILE, CheckStopFailed, LocalSteps
from nexus.db.pg_upgrade.runner import interrupts_held, interrupts_raise
from nexus.db.pg_upgrade.state import Action, MigrationState, MigrationStateError, Phase
from nexus.db.pg_upgrade.status import Observation

__all__ = [
    "JobResult", "JobStatus", "PgUpgradeRefused", "Sizes", "UpgradeJob", "UpgradePlan",
    "discard_kept", "finalize", "plan", "rollback", "run", "status",
]

_log = structlog.get_logger(__name__)

SOURCE_MAJOR, TARGET_MAJOR = prechecks.SOURCE_MAJOR, prechecks.TARGET_MAJOR
_LOCK_NAME = "pg19-job.lock"
_LOCK_TRIES = 10
#: Forces the validation of the copy to fail, for the harness that rehearses that path (nexus-3rc7t.27). It can
#: only stop an upgrade before the swap; it can never pass one.
FAIL_VALIDATION_ENV = "NX_TEST_PG_MAJOR_FAIL_VALIDATION"
FAIL_VALIDATION_MARKER = "NX_TEST_PG_MAJOR_VALIDATION_FAILED"
#: How ``quiesced`` notes on the run's own failure that the restart after it failed too.
_RESTART_FAILED = "The restart afterwards also failed"
_SERVING: tuple[Phase, ...] = (Phase.ADMITTED, Phase.RETAINED)
#: The ways on after a check of the copy failed: the run is rolled back, and the same data gives the same answer.
_STAY_AND_REPORT = (
    "Stay on 17 (answer n when `nx upgrade` offers the upgrade) and report the failure with the logs."
)
#: Only for a measured low recall: any other failure names nothing that a rebuild would change.
_REINDEX_AND_RETRY = (
    "Rebuild each index it names on PostgreSQL 17 (`REINDEX INDEX CONCURRENTLY`) and run `--apply` again. If it fails "
    "again, stay on 17 (answer n when `nx upgrade` offers the upgrade) and report the failure with the logs."
)


class PgUpgradeRefused(Exception):
    """The command will not do what was asked, and changed nothing that needs undoing."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class JobResult:
    phase: str
    ok: bool
    message: str
    smoke_omitted_groups: tuple[str, ...] = ()
    #: A check of the copy failed, the run is rolled back and the same data would fail it again. A check that could
    #: not start is not one: its message names what to fix.
    check_failed: bool = False


@dataclass(frozen=True)
class Sizes:
    data_bytes: int
    free_bytes: int
    #: What the upgrade needs on the data directory's filesystem, beyond what is there now: the copy, and the
    #: PostgreSQL 19 tree when the staged one is not of the pinned release (about the 17 tree's size).
    copy_peak_bytes: int
    #: The size of a 19 copy an earlier run left, which the next run removes before it copies.
    reclaimable_bytes: int = 0
    #: What a later ``--finalize`` needs free under the config directory to restore the backup; 0 when no restore
    #: is ahead.
    finalize_bytes: int = 0


@dataclass(frozen=True)
class UpgradePlan:
    current_major: int | None
    target_major: int
    prechecks: tuple[tuple[str, bool, str], ...]
    sizes: Sizes
    state: str | None
    next_action: str
    #: What the check of the copy that rolled the last run back said, when one did.
    last_check_failure: str | None = None


@dataclass(frozen=True)
class JobStatus:
    phase: str | None
    started_at: float | None
    updated_at: float | None
    job_alive: bool
    #: Always ``None``: the retained copy has no expiry and goes only on ``--finalize``.
    retained_until: float | None
    finalize_ready: bool
    reason: str
    #: The size of a 19 copy an earlier run left, which the next run removes before it copies.
    reclaimable_bytes: int = 0


class _ValidationFailed(Exception):
    """A check of the copy failed. *way_on* is what to do about it, ``None`` when the message says so itself."""

    def __init__(self, message: str, way_on: str | None = _STAY_AND_REPORT) -> None:
        super().__init__(message)
        self.way_on = way_on


def _named_indexes(indexes: Iterable[tuple[str, str, float]]) -> str:
    """``(database, index, recall on 17)`` rows as one line of text."""
    return ", ".join(f"{index} in {database} ({recall:.4f})" for database, index, recall in indexes)


def _named_failures(failures: Iterable[validate.Failure], listed_in: Path) -> str:
    """The failed checks as one line: every low recall, since the advice is to rebuild each index it names, and the
    first five of the rest."""
    others, shown = 0, []
    for f in failures:
        others += not f.low_recall
        if f.low_recall or others <= 5:
            shown.append(f"{f.check} {f.database} {f.subject}: {f.detail}")
    if others > 5:
        shown.append(f"and {others - 5} more, all listed in {listed_in}")
    return "; ".join(shown)


class _Stopped(Exception):
    """A refusal met after the drain: the run rolls back and reports it."""


class UpgradeJob:
    """One command against the install under *config_dir*. *steps* does the work outside the record."""

    def __init__(self, config_dir: Path, steps: LocalSteps, *, say: Callable[[str], None] | None = None) -> None:
        self.root = Path(config_dir).absolute()
        self.steps = steps
        self.say = say or (lambda _line: None)
        self._observation: Observation | None = None
        #: How the command ended when its recorded phase does not say: a rollback that stopped part way, or one
        #: whose check of the restarted service failed.
        self._outcome: str | None = None
        #: What this run made and so may remove: the data copy, and whether the staged tree is one it made (``None``
        #: before it staged, when there is nothing of its own to undo).
        self._made_copy = False
        self._made_tree: bool | None = None
        #: The data directory a server stayed live on after a failed run's stop, so the fence was kept.
        self._still_running: Path | None = None

    # -- the commands ----------------------------------------------------------

    def run(self, *, check_only: bool = False) -> JobResult:
        with self._job_lock(), interrupts_raise():
            with self._pre_fence("cleanup"):
                if cleanup.interrupted(self.root):
                    raise PgUpgradeRefused(
                        "cleanup", "finish interrupted cleanup with --discard-kept before --apply or --check-only",
                    )
            # A cluster made on 19 has nothing to upgrade: say so before anything is published, started or staged.
            if self._read() is None and pg_bundle.cluster_major(self.root) == TARGET_MAJOR:
                return JobResult("current", True, "the cluster is already PostgreSQL 19: nothing to do")
            with self._observed("prechecks"):
                return self._ended(self._run(check_only))

    def _run(self, check_only: bool) -> JobResult:
        record = self._read()
        _, next_step = self._resume()
        if check_only:
            return self._check_only(record, next_step)
        match next_step.action:
            case Action.HALT:
                raise PgUpgradeRefused("halt", next_step.reason)
            case Action.START | Action.RESTART:
                return self._fresh(record)
            case Action.SWAP | Action.ADMIT | Action.FINISH_ADMISSION:
                assert record is not None
                return self._finish_swap(record)
            case Action.ROLL_BACK:
                assert record is not None
                self.say("finishing the rollback an earlier run started")
                done = self._roll_back(record, discard_writes=False)
                return JobResult(
                    done.phase, False, f"{done.message} Run `--apply` again to upgrade.", done.smoke_omitted_groups,
                )
            case Action.AWAIT_FINALIZE:
                assert record is not None
                return self._result(record, True, "already upgraded to PostgreSQL 19; `--finalize` removes "
                                                  "the PostgreSQL 17 copy")
            case Action.FINISH_FINALIZE:
                assert record is not None
                return self._result(record, True, "upgraded; run `--finalize` to finish removing the 17 copy")
            case _:
                assert record is not None
                return self._result(record, True, "already upgraded to PostgreSQL 19")

    def discard_kept(self, *, confirm: Callable[[tuple[tuple[Path, int], ...]], bool]) -> JobResult:
        """Offer only an owned, offline PG19 copy. Do not hold the spawn lock across the prompt."""
        with self._pre_fence("discard-kept"):
            cleanup.check_root(self.root)
        with self._job_lock(), interrupts_raise():
            with self._pre_fence("discard-kept"):
                offer = cleanup.preview(self.root, self.steps)
            if not offer.targets and not offer.resuming:
                return JobResult("rolled_back", True, "No kept PostgreSQL 19 files to remove.")
            if offer.targets and confirm(offer.targets) is not True:
                raise PgUpgradeRefused("cancelled", "cleanup declined, nothing removed")
            with self._spawn_hold():
                with self._pre_fence("discard-kept"):
                    if cleanup.preview(self.root, self.steps) != offer:
                        raise PgUpgradeRefused("changed", "rollback files changed during confirmation, retry --discard-kept")
                try:
                    cleanup.remove(self.root, offer)
                except (MigrationStateError, OSError) as exc:
                    raise PgUpgradeRefused("cleanup", f"cleanup incomplete: {exc}. Retry --discard-kept.") from exc
            return JobResult("rolled_back", True, "Removed the kept PostgreSQL 19 files. PostgreSQL 17 remains stopped.")

    def rollback(self, *, discard_writes: bool = False) -> JobResult:
        with self._job_lock(), interrupts_raise(), self._observed("rollback"):
            record = self._read()
            if record is None:
                raise PgUpgradeRefused("nothing_to_roll_back", "no upgrade is recorded")
            if record.phase is Phase.FINALIZED or record.finalize_started_at is not None:
                raise PgUpgradeRefused(
                    "finalized", "the PostgreSQL 17 copy has been removed: restore a backup to go back"
                )
            _, next_step = self._resume()
            if next_step.action is Action.HALT:
                raise PgUpgradeRefused("halt", next_step.reason)
            if record.phase in _SERVING and not discard_writes:
                raise PgUpgradeRefused(
                    "discard_writes_required",
                    "rolling back now loses every write made on PostgreSQL 19; add --discard-writes-since-upgrade "
                    "to accept that",
                )
            return self._ended(self._roll_back(record, discard_writes=discard_writes))

    def finalize(self, *, backup: Path | None = None) -> JobResult:
        with self._job_lock(), interrupts_raise(), self._observed("finalizing"):
            record = self._read()
            if record is None:
                raise PgUpgradeRefused("not_retained", "no upgrade is recorded")
            if record.phase is Phase.FINALIZED:
                return self._ended(self._finalized(record, "already finalized"))
            _, next_step = self._resume()
            if next_step.action is Action.HALT:
                raise PgUpgradeRefused("halt", next_step.reason)
            if next_step.action not in (Action.AWAIT_FINALIZE, Action.FINISH_FINALIZE):
                raise PgUpgradeRefused(
                    "not_retained", f"--finalize follows a successful upgrade; the upgrade is at {record.phase.value}"
                )
            try:
                if next_step.action is Action.FINISH_FINALIZE:
                    self.say("finishing the removal of the PostgreSQL 17 copy")
                    done = cutover.finalize(self.root)
                else:
                    backup_verify.sweep_dead_scratch(self.root)  # what a killed restore check left is free space
                    if short := self._restore_shortfall(record):
                        raise PgUpgradeRefused(
                            "disk", f"{short} Nothing was removed: free the space and run `--finalize` again."
                        )
                    check = self.steps.verify_backup
                    if backup is None:
                        backup, proof = self._newest_verified(record)
                        check = lambda _archive: proof  # noqa: E731 - restored once, a line above
                    else:
                        self.say(f"restoring {backup} into a scratch cluster to check it")

                    def verify(archive: Path) -> VerifiedBackup:
                        proven = check(archive)
                        self.say("the backup restores; removing the PostgreSQL 17 copy")
                        return proven

                    done = cutover.finalize(self.root, archive=backup, verify_backup=verify)
            except BackupVerificationError as exc:
                raise PgUpgradeRefused("backup_rejected", str(exc)) from None
            except SpawnLockBusyError as exc:  # taken without waiting, after a restore check of minutes
                raise PgUpgradeRefused(
                    "lock-busy", f"{exc}\nThe PostgreSQL 17 copy was not removed: run `--finalize` again."
                ) from None
            except (MigrationStateError, OSError) as exc:
                raise PgUpgradeRefused("finalize", str(exc)) from None
            return self._ended(self._finalized(done, "the PostgreSQL 17 copy was removed"))

    def _restore_shortfall(self, record: MigrationState, reclaimable: int = 0) -> str:
        """Why the restore check would not fit under the config directory, or nothing. It restores the backup into a
        scratch cluster there with both clusters still on disk, and running out can stop the running PostgreSQL 19.
        A restore writes more than the data it ends with, so it gets the copy's margin. *reclaimable* counts as
        free."""
        from nexus.health import _human_bytes  # noqa: PLC0415 - defer: health is heavy

        need = prechecks.copy_space_needed(prechecks.tree_bytes(record.data_path))
        free = prechecks.free_bytes(self.root) + reclaimable
        if free >= need:
            return ""
        return (f"--finalize restores the backup into a scratch cluster under {self.root}, which needs 1.1 times the "
                f"live database and 1 GiB more ({_human_bytes(need)}) free there, and {_human_bytes(free)} is free.")

    def _finalized(self, record: MigrationState, message: str) -> JobResult:
        """A finalized upgrade no longer needs the source manifest, which holds embeddings of user text."""
        try:
            self.steps.remove_source_manifest()
        except OSError as exc:
            message += (f". The source manifest under {self.steps.job_dir} could not be removed ({exc}): delete it, "
                        "it holds embeddings of your text")
        return self._result(record, True, message)

    def status(self) -> JobStatus:
        alive = self._job_alive()
        try:
            record = state.read_state(self.root)
        except MigrationStateError as exc:
            return JobStatus("unknown", None, None, alive, None, False, str(exc))
        if record is None:
            return JobStatus(None, None, None, alive, None, False, "no upgrade is recorded")
        ready, reason = self._finalize_readiness(record)
        try:
            reclaimable = self._reclaimable(record)
        except OSError as exc:
            reclaimable = 0
            reason = f"{reason}. The size of the PostgreSQL 19 copy at {record.data_next_path} cannot be read: {exc}"
        if reclaimable:
            reason = f"{reason}. {_kept_copy(record, reclaimable)}"
        times = record.phase_times
        return JobStatus(
            record.phase.value, times.get(Phase.PLANNED.value), max(times.values(), default=None), alive, None,
            ready, reason, reclaimable,
        )

    def plan(self) -> UpgradePlan:
        record = self._read()
        phase = None if record is None else record.phase
        try:
            if phase in (*_SERVING, Phase.FINALIZED):
                current: int | None = TARGET_MAJOR
            elif record is not None and phase is not Phase.ROLLED_BACK:
                current = record.source_major
            else:
                current = pg_bundle.cluster_major(self.root)
            data = self.steps.data()
            sizes = self._sizes(data, record, current)
            checks: tuple[tuple[str, bool, str], ...] = ()
            if current != TARGET_MAJOR and phase in (None, Phase.ROLLED_BACK):
                checks = tuple(self.steps.plan_checks())
        except (OSError, RuntimeError, KeyError, ValueError, subprocess.SubprocessError) as exc:
            raise PgUpgradeRefused("unreadable", f"the install under {self.root} cannot be read: {exc}") from None
        next_action = self._describe_next(record, current)
        if record is not None and sizes.reclaimable_bytes:
            next_action = f"{next_action}. {_kept_copy(record, sizes.reclaimable_bytes)}"
        failed_check = record.check_failure if record is not None and phase is Phase.ROLLED_BACK else None
        return UpgradePlan(
            current, TARGET_MAJOR, checks, sizes, None if phase is None else phase.value, next_action, failed_check,
        )

    # -- a new run -------------------------------------------------------------

    def _check_only(self, record: MigrationState | None, next_step: state.NextAction) -> JobResult:
        if next_step.action is Action.HALT:
            raise PgUpgradeRefused("halt", next_step.reason)
        if next_step.action not in (Action.START, Action.RESTART):
            raise PgUpgradeRefused(
                "in_progress", f"the upgrade is recorded at {record.phase.value if record else '?'}: {next_step.action}"
            )
        self._abandon_if_dead(record)
        with self._spawn_hold():
            self._check_engine_version()
            with self._pre_fence("check"):
                self._clear_leftovers()
            started = self._ensure_source_running()
            try:
                with self._pre_fence("check"):
                    self._stage_and_precheck()
                self.say("pg_upgrade --check against a temporary PostgreSQL 19 cluster")
                self._publish("check")
                try:
                    output = self.steps.live_check()
                except CheckStopFailed as exc:
                    self._made_tree = None  # The next sweep needs this exact pg_ctl.
                    return JobResult("checked", False, str(exc))
                except Exception as exc:  # noqa: BLE001 - every failure of the check is its answer
                    return JobResult("checked", False, f"pg_upgrade --check failed; nothing was changed.\n{exc}")
                return JobResult("checked", True, f"Every check passed. Nothing was changed.\n{output}")
            finally:
                with interrupts_held():
                    self._put_back_staged()
                    if started:
                        self._stop_source()

    def _fresh(self, record: MigrationState | None) -> JobResult:
        self._abandon_if_dead(record)
        failure: Exception | None = None
        with self._spawn_hold() as hold:
            self._check_engine_version()
            with self._pre_fence("error"):
                self._clear_leftovers()
            started = self._ensure_source_running()
            try:
                with self._pre_fence("error"):
                    record, next_step = self._resume()
                    if next_step.action not in (Action.START, Action.RESTART) or (
                        record is not None and record.phase in state.PRE_SWAP_PHASES[1:]
                    ):
                        raise PgUpgradeRefused(
                            "busy", "an earlier run is not cleared yet (a PostgreSQL start was in progress): try again"
                        )
                    staged = self._stage_and_precheck()
                    record = self._begin()
                    state.advance(self.root, Phase.FENCED)
            except BaseException:
                with interrupts_held():
                    self._put_back_staged()
                    if started:
                        self._stop_source()
                raise
            try:
                self._copy_and_swap(record, hold, staged, started=started)
            except PgUpgradeRefused:
                raise
            except Exception as exc:  # noqa: BLE001 - reported with the phase the cleanup left
                failure = exc
        if failure is None:
            return self._admit()
        record = self._read()
        assert record is not None
        if record.phase is Phase.ROLLED_BACK and record.renames:
            return self._check_reversed(record, failure)
        return self._failed(failure)

    def _stage_and_precheck(self):
        try:
            data_next = self.steps.data().with_name(self.steps.data().name + ".next")
            if self._read() is None and os.path.lexists(data_next):
                raise PgUpgradeRefused(
                    "stray_copy", f"{data_next} exists and no upgrade record accounts for it: move it aside"
                )
            self.say("staging the PostgreSQL 19 bundle")
            self._publish("staging")
            made_tree = not self.steps.next_tree().is_dir()
            staged = self.steps.stage()
            self._made_tree = made_tree
        except (BinaryVerificationError, RuntimeError, OSError) as exc:
            raise PgUpgradeRefused("staging", str(exc)) from None
        self.say("running the prechecks")
        self._publish("prechecks")
        if refusals := self.steps.prechecks():
            self._put_back_staged()
            raise PgUpgradeRefused("precheck", _refusal_text(refusals))
        return staged

    def _put_back_staged(self) -> None:
        """Undo this run's staging: the tree it made goes, and one it moved aside comes back."""
        made, self._made_tree = self._made_tree, None
        if made:
            self.steps.discard_staged()
        elif made is not None:
            self.steps.restore_staged()

    def _begin(self) -> MigrationState:
        facts = self.steps.source_facts()
        return state.begin(
            self.root, system_identifier=facts.system_identifier, source_major=SOURCE_MAJOR,
            target_major=TARGET_MAJOR, source_tree_digest=facts.tree_digest, data_path=self.steps.data(),
            tree_path=self.steps.tree(), data_checksums=facts.data_checksums,
            source_vector_version=facts.vector_version,
        )

    def _copy_and_swap(
        self, record: MigrationState, hold: SpawnLockHold, staged: StagedBundle, *, started: bool,
    ) -> None:
        """From ``fenced`` to the four renames. Holds the spawn lock; releases it before anything is restarted. A
        PostgreSQL 17 that this run *started* is stopped again when it fails."""
        quiesced = False  # inside the quiesce, whose exit restarts what it stopped
        abandoned = False  # the handler inside the quiesce ran it, with the spawn lock still held
        try:
            self._publish("stopping")
            with self.steps.quiesce() as quiet:
                quiesced = True
                try:
                    self.say("storage service stopped; reading the source manifest")
                    self._publish("manifest")
                    manifest = self.steps.take_manifest()
                    if refusals := self.steps.tablespace_refusals():
                        raise _Stopped(_refusal_text(refusals))
                    quiet.stop_pg_if_running()
                    if started:
                        quiet.stopped_pg = False  # this run started it, so a failure does not restart it
                    # Nothing is left to refuse the run, so what it replaces goes now and not before.
                    self._discard(record.data_next_path)
                    self._made_copy = True
                    self.steps.drop_replaced_tree()
                    if not staged.reused:
                        self._made_tree = True  # unpacked by this run, whether or not one was there before
                    state.advance(self.root, Phase.STAGED, target_archive_digest=staged.sha256)
                    self._copy_validate_swap(record, manifest)
                except BaseException:
                    with interrupts_held():
                        abandoned = True
                        self._abandon()
                        if started:
                            self._stop_source()  # before the quiesce restarts what it stopped
                        hold.release()
                    raise
                hold.release()
        except ReplaceBlockedError as exc:
            with interrupts_held():
                if not abandoned:
                    self._abandon()
                if started and not quiesced:
                    self._stop_source()
                hold.release()
            raise PgUpgradeRefused("busy", str(exc)) from None
        except BaseException:
            with interrupts_held():
                if not abandoned:
                    self._abandon()
                if started and not quiesced:
                    self._stop_source()
                hold.release()
            raise

    def _copy_validate_swap(self, record: MigrationState, manifest: object) -> None:
        steps, target = self.steps, record.data_next_path
        self.say("creating the PostgreSQL 19 cluster")
        self._publish("initdb")
        steps.init_target(target)
        self.say("pg_upgrade --check")
        self._publish("check")
        steps.pg_upgrade(target, check=True)
        self.say("pg_upgrade --copy")
        self._publish("copy")
        steps.pg_upgrade(target, check=False)
        if dropped := steps.conf_not_carried(target):
            self.say(f"These settings are not carried over to PostgreSQL 19 (also listed under {steps.job_dir}):")
            for line in dropped:
                self.say(f"  {line}")
        state.advance(self.root, Phase.COPIED)
        self.say("updating extensions and statistics")
        self._publish("extensions")
        steps.finish_target(target, analyzing=lambda: self._publish("analyze"))
        self.say("validating the copy against the source manifest")
        self._publish("validating")
        verdict = steps.validate(target, manifest)
        for repair in verdict.repaired:
            self.say(f"rebuilt the damaged index {repair.index} in {repair.database}: {repair.error}")
        low = [(p.database, p.index, p.baseline) for p in verdict.probes if validate.low_on_source(p.baseline)]
        for database, index, recall in low:
            _log.warning("pg_major_hnsw_low_on_source", database=database, index=index, recall_on_17=recall)
        forced = os.environ.get(FAIL_VALIDATION_ENV) == "1"
        if forced:
            self.say(FAIL_VALIDATION_MARKER)
            _log.warning(FAIL_VALIDATION_MARKER)
        if forced or not verdict.ok:
            found = _named_failures(verdict.failures, steps.job_dir / VALIDATION_FILE)
            if forced:
                found = f"forced by {FAIL_VALIDATION_ENV}" + (f"; {found}" if found else "")
            if low:
                found += (f"; already under {validate.HNSW_RECALL_THRESHOLD} on PostgreSQL 17: "
                          f"{_named_indexes(low)}")
            rebuildable = not forced and bool(verdict.failures) and all(f.low_recall for f in verdict.failures)
            raise _ValidationFailed(
                f"PostgreSQL 19 validation failed: {found}", _REINDEX_AND_RETRY if rebuildable else _STAY_AND_REPORT,
            )
        for database, index, recall in low:
            self.say(
                f"HNSW index {index} in {database} recalled only {recall:.4f} on PostgreSQL 17, under "
                f"{validate.HNSW_RECALL_THRESHOLD}. The upgrade keeps it as it was; `REINDEX INDEX CONCURRENTLY` "
                "rebuilds it."
            )
        state.advance(self.root, Phase.VALIDATED)
        self.say("starting the engine against the copy")
        self._publish("smoke")
        try:
            omitted = steps.smoke(target, manifest, verdict)
        except Exception as exc:
            # A check that could not start says what to install or configure; staying on 17 is not the answer.
            fixable = isinstance(exc, (engine_smoke.SmokeSetupError, StorageServiceStartError))
            raise _ValidationFailed(
                f"the engine check on the PostgreSQL 19 copy failed: {exc}", None if fixable else _STAY_AND_REPORT,
            ) from exc
        # Read as the cutover reads it, which refuses to swap a copy with another identifier.
        identifier = source_check.target_identifier(record.tree_next_path, record.data_next_path)
        state.record_smoke(self.root, omitted_groups=omitted, target_system_identifier=identifier)
        self.say("swapping PostgreSQL 19 into place")
        self._publish("swapping")
        cutover.cutover(self.root, verdict)

    def _abandon(self) -> None:
        """Before the swap: stop what the run left, record ``rolled_back`` and discard what this run made. Does
        nothing once the record is past the swap. Never raises: the failure that brought us here is reported."""
        try:
            record = state.read_state(self.root)
            if record is not None and record.phase is Phase.ROLLED_BACK and not record.renames:
                self._discard_own(record)  # the cutover's own pre-swap rollback
            if record is None or record.phase not in state.PRE_SWAP_PHASES:
                return
            self._publish("rollback")
            self.steps.stop_server(record.data_next_path, _tree_for_stop(record))
            if record.phase not in (Phase.PLANNED, Phase.FENCED):
                self.steps.stop_server(record.data_path, _tree_for_stop(record))  # only pg_upgrade's, by now
            if start_fence.live_server(record.data_path) is None:
                cutover.rollback(self.root)  # checks the 17 cluster before recording
            elif record.phase in (Phase.PLANNED, Phase.FENCED):
                state.advance(self.root, Phase.ROLLED_BACK)  # 17 itself, still serving: nothing has written to it
            else:
                # The stop did not take. A running cluster cannot be verified, so the fence stays: the next start
                # stops it, checks 17 and only then records the run as abandoned.
                self._still_running = record.data_path
                raise MigrationStateError(
                    f"PostgreSQL is still running on {record.data_path} after the stop: stop it by hand, then run "
                    "`--apply` or `--rollback`"
                )
            self._discard_own(record)
            start_fence.stop_job_processes(self.root)
        except Exception as exc:  # noqa: BLE001 - the next PostgreSQL start abandons the run
            _log.error("pg_major_job_abandon_failed", error=str(exc))
            if self._recorded_rolled_back():
                self.say(f"The run is recorded as rolled back, but cleaning up after it failed ({exc}). The next "
                         "`--apply` clears what is left.")
            else:
                self.say(f"Could not put the record back ({exc}). The next PostgreSQL start abandons this run.")

    def _recorded_rolled_back(self) -> bool:
        try:
            record = state.read_state(self.root)
        except MigrationStateError:
            return False
        return record is not None and record.phase is Phase.ROLLED_BACK

    def _discard_own(self, record: MigrationState) -> None:
        """Remove what this run made beside the install; a copy or a staged tree it found there stays."""
        if self._made_copy:
            self._discard(record.data_next_path)
        self._put_back_staged()

    def _failed(self, exc: Exception, *, service_up: bool = False) -> JobResult:
        _log.warning("pg_major_job_failed", error=str(exc))
        record = self._read()
        assert record is not None
        if record.phase is Phase.ROLLED_BACK:
            # What became of the copy is read from disk: a swap rolled back keeps it, and a removal can fail.
            copy = record.data_next_path
            if os.path.lexists(copy):
                kept = f"the PostgreSQL 19 copy is kept at {copy} until the next --apply removes it"
            elif self._made_copy:
                kept = "the upgraded copy was discarded"
            else:
                kept = "no PostgreSQL 19 copy was made"
            if record.renames:
                what = f"The swap was rolled back: PostgreSQL 17 is restored and {kept}."
            else:
                what = f"Nothing was changed: PostgreSQL 17 is untouched and {kept}."
        elif record.phase is Phase.ADMITTED:
            what = "PostgreSQL 19 is in place but finishing failed: run `--apply` again."
        elif self._still_running is not None and record.phase in state.PRE_SWAP_PHASES:
            what = (f"The upgrade stopped part way and PostgreSQL is still running on {self._still_running}: stop it "
                    "by hand, then run `--apply` again, or `--rollback`.")
        else:
            what = "The upgrade stopped part way: run `--apply` again."
        message = f"{exc}\n{what} Logs: {self.steps.job_dir}"
        restart_failed = False
        for note in () if service_up else getattr(exc, "__notes__", ()):
            if note.startswith(_RESTART_FAILED):
                restart_failed = True
                self._outcome = "followup_failed"  # the status file must not say the install is back in service
                message += f"\n{note}\nThe storage service stayed down: start it with `nx daemon service start`."
        if not (isinstance(exc, _ValidationFailed) and record.phase is Phase.ROLLED_BACK):
            return self._result(record, False, message)
        if exc.way_on:
            lead = "" if restart_failed else "PostgreSQL 17 stays in use as before. "
            message += f"\n{lead}{exc.way_on}"
        self._remember_failed_check("\n".join(filter(None, (str(exc), exc.way_on))))
        return replace(self._result(record, False, message), check_failed=exc.way_on is not None)

    def _remember_failed_check(self, failure: str) -> None:
        """Keep *failure* on the record, for later offers of the upgrade to show."""
        try:
            state.record_check_failure(self.root, failure)
        except (MigrationStateError, OSError) as exc:
            _log.warning("pg_major_check_failure_not_recorded", error=str(exc))

    # -- after the swap ----------------------------------------------------------

    def _finish_swap(self, record: MigrationState) -> JobResult:
        self.say(f"resuming the upgrade from {record.phase.value}")
        self._publish("swapping")
        with self._spawn_hold():
            self._stop_everything(record)
            try:
                cutover.cutover(self.root)
                failure = None
            except Exception as exc:  # noqa: BLE001 - reported with the phase the cutover left
                failure = exc
        if failure is None:
            return self._admit()
        record = self._read()
        assert record is not None
        if record.phase is Phase.ROLLED_BACK:
            return self._check_reversed(record, failure)
        return self._failed(failure)

    def _check_reversed(self, record: MigrationState, failure: Exception) -> JobResult:
        """A swap that was reversed: start the service on 17 and check search, as ``--rollback`` does. The caller
        has released the spawn lock."""
        self.say("starting the storage service on PostgreSQL 17 and checking search")
        self._publish("starting_service")
        try:
            self._start_and_check()
        except Exception as exc:  # noqa: BLE001 - 17 is restored; both failures are reported
            self._outcome = "followup_failed"
            return self._result(record, False, (
                f"{failure}\nThe swap was rolled back and PostgreSQL 17 is restored, but its check after the "
                f"restart failed too: {exc}\nFix the cause and run `--rollback`, which starts and checks "
                f"PostgreSQL 17 again. Logs: {self.steps.job_dir}"
            ))
        return self._failed(failure, service_up=True)

    def _admit(self) -> JobResult:
        self.say("starting the storage service on PostgreSQL 19 and checking it")
        self._publish("starting_service")
        try:
            record = self._start_and_check()
        except Exception as exc:  # noqa: BLE001 - admitted: the user repairs forward or rolls back
            record = self._read()
            assert record is not None
            return self._result(record, False, (
                f"PostgreSQL 19 is in place but the service did not pass its check: {exc}\n"
                "Fix the cause and run `--apply` again, or go back with `--rollback --discard-writes-since-upgrade`."
            ))
        message = (f"upgraded to PostgreSQL 19. The PostgreSQL 17 copy is kept at {record.data_retained_path}; "
                   "`--finalize` removes it after a backup.")
        if low := self.steps.low_recall_indexes():
            message += (f"\nPostgreSQL 17 already answered these HNSW indexes under {validate.HNSW_RECALL_THRESHOLD}, "
                        f"and the upgrade carried them over: {_named_indexes(low)}. `REINDEX INDEX CONCURRENTLY` "
                        "rebuilds one.")
        if repaired := self.steps.repaired_indexes():
            names = ", ".join(f"{index} in {database}" for database, index in repaired)
            message += (f"\nValidation found damaged indexes and rebuilt them on PostgreSQL 19: {names}. The "
                        "PostgreSQL 17 copy still holds the damage: REINDEX them there after a rollback.")
        return self._result(record, True, message)

    def _start_and_check(self) -> MigrationState:
        return cutover.start_and_verify(self.root, smoke=self.steps.smoke_live())

    def _roll_back(self, record: MigrationState, *, discard_writes: bool) -> JobResult:
        self._abandon_if_dead(record)
        self._publish("rollback")
        with self._spawn_hold():
            record = self._read()
            assert record is not None
            already = record.phase is Phase.ROLLED_BACK
            if not already:
                self.say("stopping the storage service and PostgreSQL")
                self._stop_everything(record)
                self.say("putting PostgreSQL 17 back in place")
                try:
                    record = cutover.rollback(self.root, discard_writes=discard_writes)
                except (MigrationStateError, OSError, RuntimeError) as exc:
                    record = self._read()
                    assert record is not None
                    self._outcome = "rollback_incomplete"
                    return self._result(record, False, f"the rollback stopped: {exc}\nRun `--rollback` again.")
        self.say("starting the storage service on PostgreSQL 17 and checking search")
        self._publish("starting_service")
        try:
            record = self._start_and_check()
        except Exception as exc:  # noqa: BLE001 - 17 is restored; what failed is its check
            self._outcome = "followup_failed"
            return self._result(record, False, f"PostgreSQL 17 is restored, but its check after the restart failed: {exc}")
        kept = record.data_next_path
        note = f" The PostgreSQL 19 copy is kept at {kept} until the next upgrade run." if kept.exists() else ""
        done = "already rolled back: PostgreSQL 17 is in place" if already else "PostgreSQL 17 is restored"
        return self._result(record, True, f"{done} and search works on it.{note}")

    # -- the status file -----------------------------------------------------------

    @contextlib.contextmanager
    def _observed(self, first: str) -> Iterator[None]:
        """Publish one command's phases. A command that leaves a phase in progress was interrupted."""
        observation = Observation(self.root, SOURCE_MAJOR, TARGET_MAJOR)
        observation.start(first, evidence=self.steps.job_dir)
        self._observation, self._outcome = observation, None
        self._made_copy, self._made_tree, self._still_running = False, None, None
        try:
            yield
        except PgUpgradeRefused:
            observation.publish("refused")
            raise
        finally:
            observation.close()
            self._observation = None

    def _publish(self, phase: str) -> None:
        if self._observation is not None:
            self._observation.publish(phase)

    def _ended(self, result: JobResult) -> JobResult:
        """Publish how the command ended."""
        match result.phase:
            case "checked":
                outcome = "checked" if result.ok else "refused"
            case _ if self._outcome is not None:
                outcome = self._outcome
            case Phase.FINALIZED.value:
                outcome = "finalized"
            case Phase.RETAINED.value:
                outcome = "complete"
            case Phase.ADMITTED.value:
                outcome = "followup_failed"
            case Phase.ROLLED_BACK.value:
                outcome = "restored"
            case _:
                outcome = "rollback_incomplete"
        self._publish(outcome)
        return result

    # -- helpers -----------------------------------------------------------------

    def _result(self, record: MigrationState, ok: bool, message: str) -> JobResult:
        return JobResult(record.phase.value, ok, message, record.smoke_omitted_groups)

    def _read(self) -> MigrationState | None:
        try:
            return state.read_state(self.root)
        except MigrationStateError as exc:
            raise PgUpgradeRefused("state", str(exc)) from None

    def _resume(self) -> tuple[MigrationState | None, state.NextAction]:
        try:
            return state.resume(self.root)
        except MigrationStateError as exc:
            raise PgUpgradeRefused("state", str(exc)) from None

    @contextlib.contextmanager
    def _pre_fence(self, code: str) -> Iterator[None]:
        """Before anything is stopped, a failure is a refusal."""
        try:
            yield
        except PgUpgradeRefused:
            raise
        except Exception as exc:  # noqa: BLE001 - nothing was stopped or changed yet
            _log.warning("pg_major_job_refused", error=str(exc))
            raise PgUpgradeRefused(code, str(exc)) from exc

    def _check_engine_version(self) -> None:
        if refusal := self.steps.engine_version_refusal():
            raise PgUpgradeRefused("engine_version", refusal)

    def _ensure_source_running(self) -> bool:
        """Start PostgreSQL 17 if it is stopped; whether this call did."""
        with self._pre_fence("source_start"):
            if self.steps.source_running():
                return False
            self.say("starting PostgreSQL 17")
            self.steps.start_source()
            return True

    def _stop_source(self) -> None:
        try:
            self.steps.stop_server(self.steps.data(), self.steps.tree())
        except Exception as exc:  # noqa: BLE001 - a cleanup; the failure that led here is what is reported
            _log.warning("pg_major_job_source_stop_failed", error=str(exc))

    def _stop_everything(self, record: MigrationState) -> None:
        with self._pre_fence("busy"):
            self.steps.stop_service()
            start_fence.stop_job_processes(self.root)
            for data in (record.data_path, record.data_next_path, record.data_retained_path):
                self.steps.stop_server(data, _tree_for_stop(record))

    def _clear_leftovers(self) -> None:
        """What a killed command left that no record names: its processes, temporary check targets and password
        files. Under the job lock, so no live command owns them."""
        start_fence.stop_job_processes(self.root)
        self.steps.sweep_leftovers()

    def _abandon_if_dead(self, record: MigrationState | None) -> None:
        """A recorded run past ``planned`` and before the swap, with the job lock ours, is a dead one."""
        if record is None or record.phase not in state.PRE_SWAP_PHASES or record.phase is Phase.PLANNED:
            return
        try:
            start_fence.refuse_if_fenced(self.root)
        except StartFencedError as exc:
            raise PgUpgradeRefused("fenced", str(exc)) from None

    def _discard(self, *paths: Path) -> None:
        for path in paths:
            if path.is_junction():
                raise PgUpgradeRefused("unsafe_path", f"refusing to discard a junction: {path}")
            if path.is_symlink() or (path.exists() and not path.is_dir()):
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
            if path.parent.is_dir():
                state.fsync_dir(path.parent)

    @contextlib.contextmanager
    def _spawn_hold(self) -> Iterator[SpawnLockHold]:
        try:
            hold = ServiceRegistry(dir=self.root, tier=state.SPAWN_LOCK_TIER).try_hold_spawn_lock()
        except SpawnLockBusyError as exc:
            raise PgUpgradeRefused("busy", f"{exc}; try again when it is done") from None
        try:
            yield hold
        finally:
            hold.release()

    def _lock_path(self) -> Path:
        return self.root / "service" / _LOCK_NAME

    @contextlib.contextmanager
    def _job_lock(self) -> Iterator[None]:
        path = self._lock_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = open_private(path, os.O_WRONLY | os.O_CREAT)
        try:
            for attempt in range(_LOCK_TRIES):
                try:
                    lock_fd(descriptor, blocking=False)
                    break
                except BlockingIOError:  # a --status looking at the lock holds it for an instant
                    if attempt == _LOCK_TRIES - 1:
                        raise PgUpgradeRefused(
                            "busy", "another pg-upgrade command is running on this install"
                        ) from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                unlock_fd(descriptor)
        finally:
            os.close(descriptor)

    def _job_alive(self) -> bool:
        try:
            descriptor = os.open(self._lock_path(), os.O_WRONLY)
        except FileNotFoundError:
            return False
        try:
            lock_fd(descriptor, blocking=False)
        except BlockingIOError:
            return True
        else:
            unlock_fd(descriptor)
            return False
        finally:
            os.close(descriptor)

    def _sizes(self, data: Path, record: MigrationState | None, current: int | None) -> Sizes:
        used = prechecks.tree_bytes(data) if data.is_dir() else 0
        free = prechecks.free_bytes(data.parent if data.parent.is_dir() else self.root)
        tree = pg_bundle.bundle_extract_root(self.root)
        unpack = 0
        if current == SOURCE_MAJOR and tree.is_dir() and not staged_is_from(self.root, resolve_service_tag()):
            unpack = prechecks.tree_bytes(tree)
        return Sizes(used, free, prechecks.copy_space_needed(used) + unpack, self._reclaimable(record),
                     self._finalize_needs(used, record, current))

    def _finalize_needs(self, used: int, record: MigrationState | None, current: int | None) -> int:
        if record is None or record.phase is Phase.ROLLED_BACK:
            restore_ahead = current == SOURCE_MAJOR
        else:
            restore_ahead = record.phase is not Phase.FINALIZED and record.finalize_started_at is None
        return prechecks.copy_space_needed(used) if restore_ahead else 0

    def _reclaimable(self, record: MigrationState | None) -> int:
        """The size of a 19 copy left beside the data directory by a rollback or by a run that died."""
        if record is None or not (
            record.phase is Phase.ROLLED_BACK or (record.phase in state.PRE_SWAP_PHASES and not self._job_alive())
        ):
            return 0
        copy = record.data_next_path
        return prechecks.tree_bytes(copy) if copy.is_dir() else 0

    def _describe_next(self, record: MigrationState | None, current: int | None) -> str:
        if record is None and current == TARGET_MAJOR:
            return "nothing to do: the cluster is already PostgreSQL 19"
        _, next_step = self._resume()
        match next_step.action:
            case Action.START:
                return "upgrade to PostgreSQL 19 (--apply)"
            case Action.RESTART:
                return "start again: an earlier run stopped before the swap (--apply)"
            case Action.SWAP | Action.ADMIT | Action.FINISH_ADMISSION:
                return "finish the upgrade (--apply)"
            case Action.ROLL_BACK:
                return "finish the rollback (--rollback)"
            case Action.AWAIT_FINALIZE if next_step.reason:
                return f"nothing: {next_step.reason}"
            case Action.AWAIT_FINALIZE | Action.FINISH_FINALIZE:
                return "remove the PostgreSQL 17 copy after a backup (--finalize)"
            case Action.HALT:
                return f"nothing until this is resolved: {next_step.reason}"
            case _:
                return "nothing to do: the upgrade is finalized"

    # -- backups ------------------------------------------------------------------

    def _eligible_backups(self, record: MigrationState) -> list[Path]:
        """Archives ``nx backup`` wrote of this PostgreSQL 19 cluster after admission, newest first, going by
        their manifests only."""
        admitted = record.admitted_at
        found: list[tuple[float, Path]] = []
        directory = self.steps.backup_dir()
        if admitted is None or not directory.is_dir():
            return []
        for manifest in directory.glob(f"*{MANIFEST_SUFFIX}"):
            archive = manifest.with_name(manifest.name.removesuffix(MANIFEST_SUFFIX))
            try:
                if not archive.is_file():
                    continue
                held = read_manifest(archive)
                made = datetime.fromisoformat(held.created_at).timestamp()
            except (OSError, ManifestError, ValueError) as exc:
                _log.debug("pg_major_backup_unreadable", archive=str(archive), error=str(exc))
                continue
            if (held.pg_major == TARGET_MAJOR and held.system_identifier == record.target_system_identifier
                    and made > admitted):
                found.append((made, archive))
        return [archive for _, archive in sorted(found, reverse=True)]

    def _newest_verified(self, record: MigrationState) -> tuple[Path, VerifiedBackup]:
        rejected: list[str] = []
        for archive in self._eligible_backups(record):
            self.say(f"restoring {archive} into a scratch cluster to check it")
            try:
                return archive, self.steps.verify_backup(archive)
            except BackupVerificationError as exc:
                rejected.append(str(exc))
        detail = f" Rejected: {'; '.join(rejected)}" if rejected else ""
        raise PgUpgradeRefused(
            "no_backup",
            f"no backup of the PostgreSQL 19 cluster made after the upgrade is in {self.steps.backup_dir()}: run "
            f"`nx backup`, or name one with --backup.{detail}",
        )

    def _finalize_readiness(self, record: MigrationState) -> tuple[bool, str]:
        if record.phase is Phase.FINALIZED:
            return False, "finalized"
        if record.phase is not Phase.RETAINED:
            return False, f"--finalize follows a successful upgrade; the upgrade is at {record.phase.value}"
        try:
            _, next_step = state.resume(self.root)  # what --finalize itself goes by
        except MigrationStateError as exc:
            return False, str(exc)
        if next_step.action is Action.FINISH_FINALIZE:
            return True, "removing the PostgreSQL 17 copy was interrupted: run --finalize"
        if next_step.reason:  # halted, or the retained copy is not complete
            return False, next_step.reason
        try:  # --finalize removes what a killed restore check left before it measures
            left = sum(prechecks.tree_bytes(path) for path in backup_verify.dead_scratch(self.root))
            if short := self._restore_shortfall(record, left):
                return False, short
        except OSError as exc:
            return False, f"the space --finalize needs cannot be measured: {exc}"
        if found := self._eligible_backups(record):
            return True, f"{found[0]} is checked by a restore when --finalize runs"
        return False, f"no backup of the PostgreSQL 19 cluster made after the upgrade is in {self.steps.backup_dir()}"


def _kept_copy(record: MigrationState, size: int) -> str:
    return (f"A PostgreSQL 19 copy from an earlier run is kept at {record.data_next_path} "
            f"({size / 1024**3:.2f} GiB); the next --apply removes it just before it copies")


def _refusal_text(refusals: tuple[prechecks.Refusal, ...]) -> str:
    return "; ".join(f"{r.check}: {r.reason} ({r.remedy})" for r in refusals)


def _tree_for_stop(record: MigrationState) -> Path:
    """Any extracted tree of the upgrade: ``pg_ctl stop`` only signals the server."""
    for tree in (record.tree_path, record.tree_next_path, record.tree_retained_path):
        if tree.is_dir():
            return tree
    return record.tree_path


# -- the contract ----------------------------------------------------------------


def _job(config_dir: Path, progress: Callable[[str], None] | None = None) -> UpgradeJob:
    say = progress or (lambda _line: None)
    return UpgradeJob(config_dir, LocalSteps(config_dir, say), say=say)


def plan(config_dir: Path) -> UpgradePlan:
    """What an upgrade of *config_dir* would meet and do. Reads only."""
    return _job(config_dir).plan()


def run(config_dir: Path, *, check_only: bool = False, progress: Callable[[str], None] | None = None) -> JobResult:
    """Start or resume the upgrade. With *check_only*: the prechecks and ``pg_upgrade --check``, stopping nothing."""
    return _job(config_dir, progress).run(check_only=check_only)


def rollback(
    config_dir: Path, *, discard_writes: bool = False, progress: Callable[[str], None] | None = None,
) -> JobResult:
    """Restore PostgreSQL 17. After admission only with *discard_writes*."""
    return _job(config_dir, progress).rollback(discard_writes=discard_writes)


def finalize(
    config_dir: Path, *, backup: Path | None = None, progress: Callable[[str], None] | None = None,
) -> JobResult:
    """Remove the retained 17 copy after a restore check of *backup*, or of the newest eligible one."""
    return _job(config_dir, progress).finalize(backup=backup)


def discard_kept(config_dir: Path, *, confirm: Callable[[tuple[tuple[Path, int], ...]], bool]) -> JobResult:
    """After rollback, remove the inactive PG19 files with explicit confirmation."""
    return _job(config_dir).discard_kept(confirm=confirm)


def status(config_dir: Path) -> JobStatus:
    return _job(config_dir).status()
