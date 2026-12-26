# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PostgreSQL 17 to 19 upgrade of a local install: the job ``nx daemon service pg-upgrade`` drives
(nexus-3rc7t.15, RDR-272).

:func:`plan`, :func:`run`, :func:`rollback`, :func:`finalize` and :func:`status` are the whole contract. A refusal
raises :class:`PgUpgradeRefused`; a run that started and failed returns a :class:`JobResult` with ``ok`` false.

The copy path of one run: under the service spawn lock, stage the 19 bundle, run the prechecks and ``begin``
the record; record ``fenced``; stop the service; take the source manifest; stop PostgreSQL 17; ``initdb``
``postgres.next``; ``pg_upgrade --check`` then ``--copy``; on a private server update the extensions and the
statistics and validate against the manifest; boot the pinned engine against the copy; swap; release the lock;
start the service on 19 and check it. A failure before the swap records ``rolled_back``, discards the copy and
restarts what was stopped; the 17 cluster was never written to after the drain. ``run`` on a recorded upgrade
resumes it by :func:`nexus.db.pg_upgrade.state.next_action`.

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
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import structlog

from nexus._locking import lock_fd, unlock_fd
from nexus._winsec import open_private
from nexus.backup.manifest import MANIFEST_SUFFIX, ManifestError, read_manifest
from nexus.backup.verify import BackupVerificationError, VerifiedBackup
from nexus.daemon.binary_install import BinaryVerificationError
from nexus.daemon.replace_quiesce import ReplaceBlockedError
from nexus.daemon.service_registry import ServiceRegistry, SpawnLockBusyError, SpawnLockHold, StartFencedError
from nexus.db import pg_bundle
from nexus.db.pg_upgrade import cutover, prechecks, source_check, start_fence, state
from nexus.db.pg_upgrade.local_steps import LocalSteps
from nexus.db.pg_upgrade.runner import interrupts_held, interrupts_raise
from nexus.db.pg_upgrade.state import Action, MigrationState, MigrationStateError, Phase

__all__ = [
    "JobResult", "JobStatus", "PgUpgradeRefused", "Sizes", "UpgradeJob", "UpgradePlan",
    "finalize", "plan", "rollback", "run", "status",
]

_log = structlog.get_logger(__name__)

SOURCE_MAJOR, TARGET_MAJOR = prechecks.SOURCE_MAJOR, prechecks.TARGET_MAJOR
_LOCK_NAME = "pg19-job.lock"
_LOCK_TRIES = 10
#: Forces the validation of the copy to fail, for the harness that rehearses that path (nexus-3rc7t.27). It can
#: only stop an upgrade before the swap; it can never pass one.
FAIL_VALIDATION_ENV = "NX_TEST_PG_MAJOR_FAIL_VALIDATION"
FAIL_VALIDATION_MARKER = "NX_TEST_PG_MAJOR_VALIDATION_FAILED"
_UNTOUCHED = "Nothing was changed: PostgreSQL 17 is untouched and the upgraded copy was discarded."
_SERVING: tuple[Phase, ...] = (Phase.ADMITTED, Phase.RETAINED)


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


@dataclass(frozen=True)
class Sizes:
    data_bytes: int
    free_bytes: int
    #: What the copy needs on the data directory's filesystem, beyond what is there now.
    copy_peak_bytes: int


@dataclass(frozen=True)
class UpgradePlan:
    current_major: int | None
    target_major: int
    prechecks: tuple[tuple[str, bool, str], ...]
    sizes: Sizes
    state: str | None
    next_action: str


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


class _ValidationFailed(Exception):
    pass


class _Stopped(Exception):
    """A refusal met after the drain: the run rolls back and reports it."""


class UpgradeJob:
    """One command against the install under *config_dir*. *steps* does the work outside the record."""

    def __init__(self, config_dir: Path, steps: LocalSteps, *, say: Callable[[str], None] | None = None) -> None:
        self.root = Path(config_dir).absolute()
        self.steps = steps
        self.say = say or (lambda _line: None)

    # -- the commands ----------------------------------------------------------

    def run(self, *, check_only: bool = False) -> JobResult:
        with self._job_lock(), interrupts_raise():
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

    def rollback(self, *, discard_writes: bool = False) -> JobResult:
        with self._job_lock(), interrupts_raise():
            record = self._read()
            if record is None:
                raise PgUpgradeRefused("nothing_to_roll_back", "no upgrade is recorded")
            if record.phase is Phase.ROLLED_BACK:
                return self._result(record, True, "already rolled back: PostgreSQL 17 is in place")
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
            return self._roll_back(record, discard_writes=discard_writes)

    def finalize(self, *, backup: Path | None = None) -> JobResult:
        with self._job_lock(), interrupts_raise():
            record = self._read()
            if record is None:
                raise PgUpgradeRefused("not_retained", "no upgrade is recorded")
            if record.phase is Phase.FINALIZED:
                return self._result(record, True, "already finalized")
            _, next_step = self._resume()
            if next_step.action is Action.HALT:
                raise PgUpgradeRefused("halt", next_step.reason)
            if next_step.action not in (Action.AWAIT_FINALIZE, Action.FINISH_FINALIZE):
                raise PgUpgradeRefused(
                    "not_retained", f"--finalize follows a successful upgrade; the upgrade is at {record.phase.value}"
                )
            try:
                if next_step.action is Action.FINISH_FINALIZE:
                    done = cutover.finalize(self.root)
                else:
                    verify = self.steps.verify_backup
                    if backup is None:
                        backup, proof = self._newest_verified(record)
                        verify = lambda _archive: proof  # noqa: E731 - restored once, a line above
                    else:
                        self.say(f"restoring {backup} into a scratch cluster to check it")
                    done = cutover.finalize(self.root, archive=backup, verify_backup=verify)
            except BackupVerificationError as exc:
                raise PgUpgradeRefused("backup_rejected", str(exc)) from None
            except SpawnLockBusyError as exc:  # taken without waiting, after a restore check of minutes
                raise PgUpgradeRefused(
                    "lock-busy", f"{exc}\nThe PostgreSQL 17 copy was not removed: run `--finalize` again."
                ) from None
            except (MigrationStateError, OSError) as exc:
                raise PgUpgradeRefused("finalize", str(exc)) from None
            return self._result(done, True, "the PostgreSQL 17 copy was removed")

    def status(self) -> JobStatus:
        alive = self._job_alive()
        try:
            record = state.read_state(self.root)
        except MigrationStateError as exc:
            return JobStatus("unknown", None, None, alive, None, False, str(exc))
        if record is None:
            return JobStatus(None, None, None, alive, None, False, "no upgrade is recorded")
        ready, reason = self._finalize_readiness(record)
        times = record.phase_times
        return JobStatus(
            record.phase.value, times.get(Phase.PLANNED.value), max(times.values(), default=None), alive, None,
            ready, reason,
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
            sizes = self._sizes(data)
            checks: tuple[tuple[str, bool, str], ...] = ()
            if current != TARGET_MAJOR and phase in (None, Phase.ROLLED_BACK):
                checks = tuple(self.steps.plan_checks())
        except (OSError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
            raise PgUpgradeRefused("unreadable", f"the install under {self.root} cannot be read: {exc}") from None
        return UpgradePlan(
            current, TARGET_MAJOR, checks, sizes, None if phase is None else phase.value,
            self._describe_next(record, current),
        )

    # -- a new run -------------------------------------------------------------

    def _check_only(self, record: MigrationState | None, next_step: state.NextAction) -> JobResult:
        if next_step.action not in (Action.START, Action.RESTART):
            raise PgUpgradeRefused(
                "in_progress", f"the upgrade is recorded at {record.phase.value if record else '?'}: {next_step.action}"
            )
        self._abandon_if_dead(record)
        with self._spawn_hold():
            self._check_engine_version()
            started = self._ensure_source_running()
            staged_before = self.steps.next_tree().is_dir()
            try:
                with self._pre_fence("check"):
                    self._stage_and_precheck()
                self.say("pg_upgrade --check against a temporary PostgreSQL 19 cluster")
                try:
                    output = self.steps.live_check()
                except Exception as exc:  # noqa: BLE001 - every failure of the check is its answer
                    return JobResult("checked", False, f"pg_upgrade --check failed; nothing was changed.\n{exc}")
                return JobResult("checked", True, f"Every check passed. Nothing was changed.\n{output}")
            finally:
                with interrupts_held():
                    if not staged_before:
                        self.steps.discard_staged()
                    if started:
                        self._stop_source()

    def _fresh(self, record: MigrationState | None) -> JobResult:
        self._abandon_if_dead(record)
        with self._spawn_hold() as hold:
            self._check_engine_version()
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
                    self._discard(*next_step.discard)
                    staged = self._stage_and_precheck()
                    record = self._begin()
            except BaseException:
                with interrupts_held():
                    if started:
                        self._stop_source()
                raise
            try:
                state.advance(self.root, Phase.FENCED)
                start_fence.clear_job_processes(self.root)
                self._copy_and_swap(record, hold, staged.sha256, started=started)
            except PgUpgradeRefused:
                raise
            except Exception as exc:  # noqa: BLE001 - reported with the phase the cleanup left
                return self._failed(exc)
        return self._admit()

    def _stage_and_precheck(self):
        try:
            data_next = self.steps.data().with_name(self.steps.data().name + ".next")
            if self._read() is None and os.path.lexists(data_next):
                raise PgUpgradeRefused(
                    "stray_copy", f"{data_next} exists and no upgrade record accounts for it: move it aside"
                )
            self.say("staging the PostgreSQL 19 bundle")
            staged = self.steps.stage()
        except (BinaryVerificationError, RuntimeError, OSError) as exc:
            raise PgUpgradeRefused("staging", str(exc)) from None
        self.say("running the prechecks")
        if refusals := self.steps.prechecks():
            self.steps.discard_staged()
            raise PgUpgradeRefused("precheck", _refusal_text(refusals))
        return staged

    def _begin(self) -> MigrationState:
        facts = self.steps.source_facts()
        return state.begin(
            self.root, system_identifier=facts.system_identifier, source_major=SOURCE_MAJOR,
            target_major=TARGET_MAJOR, source_tree_digest=facts.tree_digest, data_path=self.steps.data(),
            tree_path=self.steps.tree(), data_checksums=facts.data_checksums,
            source_vector_version=facts.vector_version,
        )

    def _copy_and_swap(self, record: MigrationState, hold: SpawnLockHold, digest: str, *, started: bool) -> None:
        """From ``fenced`` to the four renames. Holds the spawn lock; releases it before anything is restarted."""
        try:
            with self.steps.quiesce() as quiet:
                try:
                    self.say("storage service stopped; reading the source manifest")
                    manifest = self.steps.take_manifest()
                    if refusals := self.steps.tablespace_refusals():
                        raise _Stopped(_refusal_text(refusals))
                    quiet.stop_pg_if_running()
                    if started:
                        quiet.stopped_pg = False  # this run started it, so a failure does not restart it
                    state.advance(self.root, Phase.STAGED, target_archive_digest=digest)
                    self._copy_validate_swap(record, manifest)
                except BaseException:
                    with interrupts_held():
                        self._abandon()
                        hold.release()
                    raise
                hold.release()
        except ReplaceBlockedError as exc:
            with interrupts_held():
                self._abandon()
                hold.release()
            raise PgUpgradeRefused("busy", str(exc)) from None
        except BaseException:
            with interrupts_held():
                self._abandon()
                hold.release()
            raise

    def _copy_validate_swap(self, record: MigrationState, manifest: object) -> None:
        steps, target = self.steps, record.data_next_path
        self.say("creating the PostgreSQL 19 cluster")
        steps.init_target(target)
        self.say("pg_upgrade --check")
        steps.pg_upgrade(target, check=True)
        self.say("pg_upgrade --copy")
        steps.pg_upgrade(target, check=False)
        if dropped := steps.conf_not_carried(target):
            self.say("These postgresql.conf settings are not carried over to PostgreSQL 19:")
            for line in dropped:
                self.say(f"  {line}")
        state.advance(self.root, Phase.COPIED)
        self.say("updating extensions and statistics")
        steps.finish_target(target)
        self.say("validating the copy against the source manifest")
        verdict = steps.validate(target, manifest)
        forced = os.environ.get(FAIL_VALIDATION_ENV) == "1"
        if forced:
            self.say(FAIL_VALIDATION_MARKER)
            _log.warning(FAIL_VALIDATION_MARKER)
        if forced or not verdict.ok:
            found = "; ".join(f"{f.check} {f.database} {f.subject}: {f.detail}" for f in verdict.failures[:5])
            if forced:
                found = f"forced by {FAIL_VALIDATION_ENV}" + (f"; {found}" if found else "")
            raise _ValidationFailed(f"PostgreSQL 19 validation failed: {found}")
        state.advance(self.root, Phase.VALIDATED)
        self.say("starting the engine against the copy")
        omitted = steps.smoke(target, manifest, verdict)
        # Read as the cutover reads it, which refuses to swap a copy with another identifier.
        identifier = source_check.target_identifier(record.tree_next_path, record.data_next_path)
        state.record_smoke(self.root, omitted_groups=omitted, target_system_identifier=identifier)
        self.say("swapping PostgreSQL 19 into place")
        cutover.cutover(self.root, verdict)

    def _abandon(self) -> None:
        """Before the swap: stop what the run left, record ``rolled_back`` and discard the copy. Does nothing
        once the record is past the swap. Never raises: the failure that brought us here is what is reported."""
        try:
            record = state.read_state(self.root)
            if record is not None and record.phase is Phase.ROLLED_BACK and not record.renames:
                self._discard(record.data_next_path, record.tree_next_path)  # the cutover's own pre-swap rollback
            if record is None or record.phase not in state.PRE_SWAP_PHASES:
                return
            self.steps.stop_server(record.data_next_path, _tree_for_stop(record))
            if record.phase not in (Phase.PLANNED, Phase.FENCED):
                self.steps.stop_server(record.data_path, _tree_for_stop(record))  # only pg_upgrade's, by now
            if start_fence.live_server(record.data_path) is None:
                cutover.rollback(self.root)  # checks the 17 cluster before recording
            else:
                state.advance(self.root, Phase.ROLLED_BACK)
            self._discard(record.data_next_path, record.tree_next_path)
            start_fence.clear_job_processes(self.root)
        except Exception as exc:  # noqa: BLE001 - the next PostgreSQL start abandons the run
            _log.error("pg_major_job_abandon_failed", error=str(exc))
            self.say(f"Could not put the record back ({exc}). The next PostgreSQL start abandons this run.")

    def _failed(self, exc: Exception) -> JobResult:
        _log.warning("pg_major_job_failed", error=str(exc))
        record = self._read()
        assert record is not None
        if record.phase is Phase.ROLLED_BACK:
            what = "The swap was rolled back: PostgreSQL 17 is restored." if record.renames else _UNTOUCHED
        elif record.phase is Phase.ADMITTED:
            what = "PostgreSQL 19 is in place but finishing failed: run `--apply` again."
        else:
            what = "The upgrade stopped part way: run `--apply` again."
        return self._result(record, False, f"{exc}\n{what} Logs: {self.steps.job_dir}")

    # -- after the swap ----------------------------------------------------------

    def _finish_swap(self, record: MigrationState) -> JobResult:
        self.say(f"resuming the upgrade from {record.phase.value}")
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
            self._start_and_check()
        return self._failed(failure)

    def _admit(self) -> JobResult:
        self.say("starting the storage service on PostgreSQL 19 and checking it")
        try:
            record = self._start_and_check()
        except Exception as exc:  # noqa: BLE001 - admitted: the user repairs forward or rolls back
            record = self._read()
            assert record is not None
            return self._result(record, False, (
                f"PostgreSQL 19 is in place but the service did not pass its check: {exc}\n"
                "Fix the cause and run `--apply` again, or go back with `--rollback --discard-writes-since-upgrade`."
            ))
        return self._result(record, True, (
            f"upgraded to PostgreSQL 19. The PostgreSQL 17 copy is kept at {record.data_retained_path}; "
            "`--finalize` removes it after a backup."
        ))

    def _start_and_check(self) -> MigrationState:
        return cutover.start_and_verify(self.root, smoke=self.steps.smoke_live())

    def _roll_back(self, record: MigrationState, *, discard_writes: bool) -> JobResult:
        self._abandon_if_dead(record)
        with self._spawn_hold():
            record = self._read()
            assert record is not None
            if record.phase is not Phase.ROLLED_BACK:
                self.say("stopping the storage service and PostgreSQL")
                self._stop_everything(record)
                try:
                    record = cutover.rollback(self.root, discard_writes=discard_writes)
                except (MigrationStateError, OSError, RuntimeError) as exc:
                    record = self._read()
                    assert record is not None
                    return self._result(record, False, f"the rollback stopped: {exc}\nRun `--rollback` again.")
        self.say("starting the storage service on PostgreSQL 17 and checking search")
        try:
            record = self._start_and_check()
        except Exception as exc:  # noqa: BLE001 - 17 is restored; what failed is its check
            return self._result(record, False, f"PostgreSQL 17 is restored, but its check after the restart failed: {exc}")
        kept = record.data_next_path
        note = f" The PostgreSQL 19 copy is kept at {kept} until the next upgrade run." if kept.exists() else ""
        return self._result(record, True, f"PostgreSQL 17 is restored and search works on it.{note}")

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
            for data in (record.data_path, record.data_next_path, record.data_retained_path):
                self.steps.stop_server(data, _tree_for_stop(record))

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

    def _sizes(self, data: Path) -> Sizes:
        used = prechecks.tree_bytes(data) if data.is_dir() else 0
        free = prechecks.free_bytes(data.parent if data.parent.is_dir() else self.root)
        return Sizes(used, free, prechecks.copy_space_needed(used))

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
        if record.finalize_started_at is not None:
            return True, "removing the PostgreSQL 17 copy was interrupted: run --finalize"
        if found := self._eligible_backups(record):
            return True, f"{found[0]} is checked by a restore when --finalize runs"
        return False, f"no backup of the PostgreSQL 19 cluster made after the upgrade is in {self.steps.backup_dir()}"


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


def rollback(config_dir: Path, *, discard_writes: bool = False) -> JobResult:
    """Restore PostgreSQL 17. After admission only with *discard_writes*."""
    return _job(config_dir).rollback(discard_writes=discard_writes)


def finalize(config_dir: Path, *, backup: Path | None = None) -> JobResult:
    """Remove the retained 17 copy after a restore check of *backup*, or of the newest eligible one."""
    return _job(config_dir).finalize(backup=backup)


def status(config_dir: Path) -> JobStatus:
    return _job(config_dir).status()
