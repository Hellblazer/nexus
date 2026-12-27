# SPDX-License-Identifier: AGPL-3.0-or-later
"""The durable record of a major-version upgrade, and what to do after an interruption (nexus-3rc7t.8).

``<config_dir>/service/pg-major-migration.json`` says how far the job got and which way it was going. It is
not the observation file of :mod:`nexus.db.pg_upgrade.status`, and nothing may read it to select a cluster or a
bundle. It is read to resume the job and to keep PostgreSQL stopped from the drain until admission is whole
(:mod:`nexus.db.pg_upgrade.start_fence`).

The swap is four renames, in this order::

    <data>       -> <data>.pg17       <data>.next  -> <data>
    <tree>       -> <tree>.pg17       <tree>.next  -> <tree>

``swapping`` is on disk before the first of them and ``rolling_back`` before the first reverse one, so the
recorded direction plus the directories that exist say what is left to do. The rename log is for a reader of the
file: the directories decide.

Every write is a temp file, fsync, replace, fsync of the directory, and returns only once all four are done.
The one writer is the job, which holds the service spawn lock. Nothing here takes it; ``fenced``, the first phase
that refuses a start, is refused without it.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path

import structlog

from nexus.daemon.replace_guard import replace_with_retry
from nexus.daemon.service_registry import spawn_lock_filename, spawn_lock_held_here

SCHEMA_VERSION: int = 1
STATE_FILENAME: str = "pg-major-migration.json"
_STATE_SUBDIR: str = "service"
#: The tier whose spawn lock the job holds, and every PostgreSQL starter takes.
SPAWN_LOCK_TIER: str = "storage_service"
#: An extension version as ``pg_extension.extversion`` reports it.
_EXTENSION_VERSION_RE: re.Pattern[str] = re.compile(r"[0-9][0-9A-Za-z._-]{0,31}")
#: The two forms a digest is taken in: bare, and as the bundle's extraction marker writes it.
_DIGEST_RE: re.Pattern[str] = re.compile(r"sha256=([0-9a-f]{64})\n?|([0-9a-f]{64})")
_COMMAND: str = "nx daemon service pg-upgrade"
_log = structlog.get_logger(__name__)


class Phase(StrEnum):
    """Stored by name, so a phase can be inserted without a schema change."""

    PLANNED = "planned"
    FENCED = "fenced"
    STAGED = "staged"
    COPIED = "copied"
    VALIDATED = "validated"
    SWAPPING = "swapping"
    SWAPPED = "swapped"
    ADMITTED = "admitted"
    RETAINED = "retained"
    FINALIZED = "finalized"
    ROLLING_BACK = "rolling_back"
    ROLLED_BACK = "rolled_back"


#: The forward chain. A phase added before ``SWAPPING`` is restartable: a start that finds its job dead
#: abandons the run and serves the source cluster again.
PHASE_ORDER: tuple[Phase, ...] = (
    Phase.PLANNED, Phase.FENCED, Phase.STAGED, Phase.COPIED, Phase.VALIDATED,
    Phase.SWAPPING, Phase.SWAPPED, Phase.ADMITTED, Phase.RETAINED, Phase.FINALIZED,
)
PRE_SWAP_PHASES: tuple[Phase, ...] = PHASE_ORDER[:PHASE_ORDER.index(Phase.SWAPPING)]
#: While one of these is recorded, no PostgreSQL may be started. ``planned`` has fenced nothing yet.
_REFUSING: frozenset[Phase] = frozenset({
    *PRE_SWAP_PHASES[PRE_SWAP_PHASES.index(Phase.FENCED):], Phase.SWAPPING, Phase.SWAPPED, Phase.ROLLING_BACK,
})


def _transitions() -> dict[Phase, frozenset[Phase]]:
    table: dict[Phase, set[Phase]] = {here: {there} for here, there in zip(PHASE_ORDER, PHASE_ORDER[1:])}
    for phase in PRE_SWAP_PHASES:
        table[phase].add(Phase.ROLLED_BACK)
        if phase is not Phase.PLANNED:
            table[phase].add(Phase.FENCED)  # restart: pg_upgrade cannot resume a part copy
    for phase in (Phase.SWAPPING, Phase.SWAPPED, Phase.ADMITTED, Phase.RETAINED):
        table[phase].add(Phase.ROLLING_BACK)
    table[Phase.ROLLING_BACK] = {Phase.ROLLED_BACK}
    return {phase: frozenset(targets) for phase, targets in table.items()}


_TRANSITIONS: dict[Phase, frozenset[Phase]] = _transitions()


class MigrationStateError(RuntimeError):
    """The record, or a directory it names, cannot be read."""


class IllegalTransition(MigrationStateError):
    """A write that the recorded phase, or the directories, do not allow. Nothing was written."""


class Action(StrEnum):
    START = "start"  # no record, or rolled back: discard `discard`, then begin()
    RESTART = "restart"  # before the swap: discard `discard`, then start again from fenced
    SWAP = "swap"  # run `renames`, then advance to swapped unless it is already recorded
    ADMIT = "admit"  # advance to admitted, then finish admission (or roll back)
    FINISH_ADMISSION = "finish_admission"  # recovery pair, start, verify, advance to retained
    AWAIT_FINALIZE = "await_finalize"
    FINISH_FINALIZE = "finish_finalize"  # remove what is left of the retained copy, advance to finalized
    ROLL_BACK = "roll_back"  # run `renames`, restore the source recovery pair, advance to rolled_back
    DONE = "done"
    HALT = "halt"  # the directories contradict the record: change nothing, show `reason`


class Rollback(StrEnum):
    """Whether the job may now turn round, and at what cost."""

    AUTOMATIC = "automatic"  # no user write reached the target
    DISCARDS_WRITES = "discards_writes"  # only on the user's explicit flag
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class RenameStep:
    name: str
    source: Path
    target: Path


@dataclass(frozen=True)
class Slot:
    """What is at one of the swap's paths. ``major`` is read from ``PG_VERSION``, for data directories only."""

    present: bool
    major: int | None = None


@dataclass(frozen=True)
class Layout:
    data: Slot
    data_next: Slot
    data_retained: Slot
    tree: Slot
    tree_next: Slot
    tree_retained: Slot


@dataclass(frozen=True)
class NextAction:
    action: Action
    renames: tuple[RenameStep, ...] = ()
    discard: tuple[Path, ...] = ()
    rollback: Rollback = Rollback.UNAVAILABLE
    reason: str = ""


@dataclass(frozen=True)
class MigrationState:
    phase: Phase
    system_identifier: str
    source_major: int
    target_major: int
    source_tree_digest: str
    data_path: Path
    tree_path: Path
    data_checksums: bool
    target_archive_digest: str | None = None
    phase_times: Mapping[str, float] = field(default_factory=dict)
    renames: tuple[str, ...] = ()
    finalize_started_at: float | None = None
    #: The pre-admission engine check (:func:`record_smoke`). ``smoke_omitted_groups`` are the embedding models it
    #: covered by SQL evidence instead of a search; the live check after admission is handed them.
    smoke_passed: bool = False
    smoke_omitted_groups: tuple[str, ...] = ()
    target_system_identifier: str | None = None
    #: The ``vector`` extension's version in the source cluster at begin; the reversal check holds the restored
    #: cluster to it.
    source_vector_version: str = ""
    #: What the check of the copy that rolled this run back said (:func:`record_check_failure`). It lasts until the
    #: next attempt to upgrade, one a precheck refuses included.
    check_failure: str | None = None

    @property
    def admitted_at(self) -> float | None:
        return self.phase_times.get(Phase.ADMITTED.value)

    @property
    def data_next_path(self) -> Path:
        return self.data_path.with_name(f"{self.data_path.name}.next")

    @property
    def data_retained_path(self) -> Path:
        return self.data_path.with_name(f"{self.data_path.name}.pg{self.source_major}")

    @property
    def tree_next_path(self) -> Path:
        return self.tree_path.with_name(f"{self.tree_path.name}.next")

    @property
    def tree_retained_path(self) -> Path:
        return self.tree_path.with_name(f"{self.tree_path.name}.pg{self.source_major}")


# -- the file ---------------------------------------------------------------


def state_path(config_dir: Path) -> Path:
    return config_dir / _STATE_SUBDIR / STATE_FILENAME


def fsync_dir(path: Path, *, platform: str | None = None) -> None:
    """Make the renames inside *path* durable. Windows cannot open a directory, so there it does nothing."""
    if (platform or sys.platform).startswith("win"):
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def holds_spawn_lock(config_dir: Path) -> bool:
    """Whether the calling thread holds the service spawn lock of *config_dir*: the job does, from the drain until
    admission and through any reversal."""
    return spawn_lock_held_here(Path(config_dir).absolute() / spawn_lock_filename(SPAWN_LOCK_TIER))


def read_state(config_dir: Path) -> MigrationState | None:
    """The recorded state, or ``None`` when there is no record.

    Raises :class:`MigrationStateError` for anything else: a record that cannot be understood must not read as
    "no upgrade is running". A temp file left by a crash has another name and is never looked at.
    """
    path = state_path(config_dir)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _unreadable(path, str(exc)) from exc
    try:
        row = json.loads(raw)
        if not isinstance(row, dict):
            raise TypeError("not an object")
        schema = _typed(row, "schema", int)
        if schema != SCHEMA_VERSION:
            raise _unknown(path, f"schema {schema}")
        phase = _typed(row, "phase", str)
        if phase not in {known.value for known in Phase}:
            raise _unknown(path, f"phase {phase[:40]!r}")
        return _parse(row, Phase(phase))
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        raise _unreadable(path, f"{type(exc).__name__}: {str(exc)[:80]}") from exc


def _unreadable(path: Path, why: str) -> MigrationStateError:
    return MigrationStateError(
        f"the PostgreSQL upgrade record cannot be read, so a directory swap may be half done. If the data directory "
        f"is still the old PostgreSQL and has no .pg<major> sibling, no swap began: move the record aside and retry. "
        f"Otherwise keep every directory and report this. Record: {path} ({why})"
    )


def _unknown(path: Path, what: str) -> MigrationStateError:
    return MigrationStateError(
        f"the PostgreSQL upgrade record was written by a newer version of nexus ({what}): upgrade conexus and retry. "
        f"Record: {path}"
    )


def _typed[T](row: Mapping[str, object], key: str, kind: type[T]) -> T:
    value = row[key]
    if type(value) is not kind:
        raise TypeError(f"{key} is not a {kind.__name__}")
    return value  # type: ignore[return-value]


def _number(value: object, key: str) -> float:
    if type(value) not in (int, float):
        raise TypeError(f"{key} is not a number")
    return float(value)  # type: ignore[arg-type]


def _absolute(row: Mapping[str, object], key: str) -> Path:
    path = Path(_typed(row, key, str))
    if not path.is_absolute():
        raise ValueError(f"{key} is not absolute")
    return path


def _parse(row: Mapping[str, object], phase: Phase) -> MigrationState:
    target_digest = row["target_archive_digest"]
    finalize = row["finalize_started_at"]
    renames = _typed(row, "renames", list)
    if target_digest is not None and type(target_digest) is not str:
        raise TypeError("target_archive_digest is not a str")
    if any(type(name) is not str for name in renames):
        raise TypeError("renames holds a non-str")
    # Absent reads as "not passed", which refuses the swap.
    passed = row.get("smoke_passed", False)
    omitted = row.get("smoke_omitted_groups", [])
    target_identifier = row.get("target_system_identifier")
    # Absent reads as "not recorded", which the source check refuses.
    vector = row.get("source_vector_version", "")
    if type(vector) is not str:
        raise TypeError("source_vector_version is not a str")
    if type(passed) is not bool:
        raise TypeError("smoke_passed is not a bool")
    if type(omitted) is not list or any(type(group) is not str for group in omitted):
        raise TypeError("smoke_omitted_groups is not a list of str")
    if target_identifier is not None and type(target_identifier) is not str:
        raise TypeError("target_system_identifier is not a str")
    check_failure = row.get("check_failure")
    if check_failure is not None and type(check_failure) is not str:
        raise TypeError("check_failure is not a str")
    times = {key: _number(value, key) for key, value in _typed(row, "phase_times", dict).items()}
    # Every write stamps its phase. An absent admission time would read as "never admitted", and a rollback would
    # leave the target's recovery pair in place.
    needed = {phase.value}
    if {phase.value, *times} & {Phase.ADMITTED.value, Phase.RETAINED.value, Phase.FINALIZED.value}:
        needed.add(Phase.ADMITTED.value)
    if missing := sorted(needed - times.keys()):
        raise ValueError(f"phase_times has no {', '.join(missing)}")
    return MigrationState(
        phase=phase,
        system_identifier=_typed(row, "system_identifier", str),
        source_major=_typed(row, "source_major", int),
        target_major=_typed(row, "target_major", int),
        source_tree_digest=_typed(row, "source_tree_digest", str),
        data_path=_absolute(row, "data_path"),
        tree_path=_absolute(row, "tree_path"),
        data_checksums=_typed(row, "data_checksums", bool),
        target_archive_digest=target_digest,
        phase_times=times,
        renames=tuple(renames),
        finalize_started_at=None if finalize is None else _number(finalize, "finalize_started_at"),
        smoke_passed=passed,
        smoke_omitted_groups=tuple(omitted),
        target_system_identifier=target_identifier,
        source_vector_version=vector,
        check_failure=check_failure,
    )


def _write(config_dir: Path, state: MigrationState) -> MigrationState:
    path = state_path(config_dir)
    if not path.parent.is_dir():
        path.parent.mkdir(parents=True, exist_ok=True)
        fsync_dir(path.parent.parent)
    row = dict(
        schema=SCHEMA_VERSION, phase=state.phase.value, system_identifier=state.system_identifier,
        source_major=state.source_major, target_major=state.target_major,
        source_tree_digest=state.source_tree_digest, target_archive_digest=state.target_archive_digest,
        data_path=str(state.data_path), tree_path=str(state.tree_path), data_checksums=state.data_checksums,
        phase_times=dict(state.phase_times), renames=list(state.renames),
        finalize_started_at=state.finalize_started_at, smoke_passed=state.smoke_passed,
        smoke_omitted_groups=list(state.smoke_omitted_groups),
        target_system_identifier=state.target_system_identifier,
        source_vector_version=state.source_vector_version,
        check_failure=state.check_failure,
    )
    _parse(row, state.phase)  # never write what read_state would refuse: that record blocks every start
    descriptor, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{STATE_FILENAME}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(json.dumps(row, indent=2).encode() + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        replace_with_retry(temp, path, raise_original=True)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise
    fsync_dir(path.parent)
    return state


# -- writes -----------------------------------------------------------------


def _bare_digest(value: object, key: str) -> str:
    """*value* as the bare lowercase hex the record holds, which is what every reader of it compares."""
    if type(value) is not str:
        raise TypeError(f"{key} is not a str")
    if (match := _DIGEST_RE.fullmatch(value)) is None:
        raise ValueError(f"{key} is not a sha256 digest in lowercase hex")
    return match[1] or match[2]


def begin(
    config_dir: Path,
    *,
    system_identifier: str,
    source_major: int,
    target_major: int,
    source_tree_digest: str,
    data_path: Path,
    tree_path: Path,
    data_checksums: bool,
    source_vector_version: str,
    now: float | None = None,
) -> MigrationState:
    """Record a new upgrade as ``planned``, replacing a record that has nothing left to resume."""
    current = read_state(config_dir)
    if current is not None and current.phase not in (*PRE_SWAP_PHASES, Phase.ROLLED_BACK, Phase.FINALIZED):
        raise IllegalTransition(f"an upgrade is recorded as {current.phase}: resume it, do not start another")
    if not (data_path.is_absolute() and tree_path.is_absolute()):
        raise ValueError("data_path and tree_path must be absolute: a resume may run from another directory")
    if target_major <= source_major:
        raise ValueError(f"target major {target_major} is not newer than source major {source_major}")
    for directory in (data_path, tree_path):
        retained = directory.with_name(f"{directory.name}.pg{source_major}")
        if _slot(retained, cluster=False).present:
            raise IllegalTransition(
                f"{retained} already exists, and the swap renames {directory.name} to that name: move it aside and retry"
            )
    source_tree_digest = _bare_digest(source_tree_digest, "source_tree_digest")
    if not _EXTENSION_VERSION_RE.fullmatch(source_vector_version):
        raise ValueError("source_vector_version is not a version of the vector extension")
    stamp = time.time() if now is None else now
    state = MigrationState(
        phase=Phase.PLANNED, system_identifier=system_identifier, source_major=source_major,
        target_major=target_major, source_tree_digest=source_tree_digest, data_path=data_path,
        tree_path=tree_path, data_checksums=data_checksums, phase_times={Phase.PLANNED.value: stamp},
        source_vector_version=source_vector_version,
    )
    _log.info("pg_major_phase", phase=Phase.PLANNED.value)
    return _write(config_dir, state)


def advance(
    config_dir: Path,
    phase: Phase,
    *,
    now: float | None = None,
    discard_writes: bool = False,
    target_archive_digest: str | None = None,
) -> MigrationState:
    """Durably record *phase*. Raises :class:`IllegalTransition`, writing nothing, when it is not allowed.

    ``swapping`` is refused until :func:`record_smoke` has recorded the engine check. The directories are checked for the writes that would be wrong to make on trust: ``admitted`` and
    ``rolled_back`` (from ``rolling_back``) let PostgreSQL start again, and ``rolling_back`` stops it, so it is
    refused where there is nothing to go back to.
    """
    current = read_state(config_dir)
    if current is None or phase not in _TRANSITIONS.get(current.phase, frozenset()):
        was = "nothing" if current is None else current.phase.value
        raise IllegalTransition(f"cannot record {phase.value} after {was}")
    if phase is Phase.FENCED and not holds_spawn_lock(config_dir):
        raise IllegalTransition(
            "cannot record fenced: the job does not hold the service spawn lock, so the next start would take the "
            "record for a dead run's"
        )
    if phase is Phase.SWAPPING and not current.smoke_passed:
        raise IllegalTransition(
            "cannot record swapping: no engine smoke check of the PostgreSQL "
            f"{current.target_major} target is recorded as passed"
        )
    if phase is Phase.ROLLING_BACK:
        if current.phase in (Phase.ADMITTED, Phase.RETAINED):
            if current.finalize_started_at is not None:
                raise IllegalTransition("finalize has started removing the old copy: there is nothing to go back to")
            if not discard_writes:
                raise IllegalTransition(
                    f"rolling back now loses every write made on PostgreSQL {current.target_major}: "
                    "it needs discard_writes"
                )
        layout = observe_layout(current)
        if _renames_done(current, layout) is None and not _source_in_place(current, layout):
            raise IllegalTransition(f"cannot roll back: the directories hold no complete copy to return to ({layout})")
    if phase is Phase.ADMITTED:
        layout = observe_layout(current)
        if _renames_done(current, layout) != 4:
            raise IllegalTransition(f"cannot record admitted: the directories do not show a finished swap ({layout})")
    if phase is Phase.ROLLED_BACK and current.phase is Phase.ROLLING_BACK:
        layout = observe_layout(current)
        if not _source_in_place(current, layout):
            raise IllegalTransition(f"cannot record rolled_back: the directories are not yet reversed ({layout})")
    if phase is Phase.FINALIZED and current.finalize_started_at is None:
        raise IllegalTransition("call begin_finalize before removing anything, then record finalized")

    if target_archive_digest is not None:
        target_archive_digest = _bare_digest(target_archive_digest, "target_archive_digest")

    times = dict(current.phase_times)
    changes: dict = {}
    if phase is Phase.FENCED and current.phase is not Phase.PLANNED:
        kept = {earlier.value for earlier in PHASE_ORDER[:PHASE_ORDER.index(Phase.FENCED)]}
        times = {key: value for key, value in times.items() if key in kept}
        changes = dict(
            target_archive_digest=None, renames=(),
            smoke_passed=False, smoke_omitted_groups=(), target_system_identifier=None,
        )
    times[phase.value] = time.time() if now is None else now
    if target_archive_digest is not None:
        changes["target_archive_digest"] = target_archive_digest
    _log.info("pg_major_phase", phase=phase.value, previous=current.phase.value)
    return _write(config_dir, replace(current, phase=phase, phase_times=times, **changes))


def record_smoke(
    config_dir: Path, *, omitted_groups: Sequence[str], target_system_identifier: str,
) -> MigrationState:
    """Record, in ``validated``, that the pinned engine passed its check against the staged target cluster: the
    embedding models it did not search, and that cluster's system identifier. The phase does not change, and
    :func:`advance` refuses ``swapping`` without this."""
    current = read_state(config_dir)
    if current is None or current.phase is not Phase.VALIDATED:
        was = "nothing" if current is None else current.phase.value
        raise IllegalTransition(f"the engine smoke check is recorded in validated, not {was}")
    if isinstance(omitted_groups, str) or not all(type(group) is str and group for group in omitted_groups):
        raise ValueError("omitted_groups must be a sequence of embedding model names")
    if type(target_system_identifier) is not str or not target_system_identifier:
        raise ValueError("target_system_identifier must name the staged cluster")
    if target_system_identifier == current.system_identifier:
        raise IllegalTransition(
            "the engine smoke check names the source cluster's system identifier, not the staged target's"
        )
    _log.info("pg_major_smoke_recorded", omitted=list(omitted_groups))
    return _write(config_dir, replace(
        current, smoke_passed=True, smoke_omitted_groups=tuple(omitted_groups),
        target_system_identifier=target_system_identifier,
    ))


def record_rename(config_dir: Path, step: RenameStep) -> MigrationState:
    """Log *step* before it runs. Refused when it does not go the recorded way."""
    current = read_state(config_dir)
    allowed: tuple[RenameStep, ...] = ()
    if current is not None and current.phase in (Phase.SWAPPING, Phase.SWAPPED):
        allowed = forward_renames(current)
    elif current is not None and current.phase is Phase.ROLLING_BACK:
        allowed = _reverse_renames(current, len(forward_renames(current)))
    if current is None or step not in allowed:
        was = "nothing" if current is None else current.phase.value
        raise IllegalTransition(f"cannot run rename {step.name} while the record says {was}")
    return _write(config_dir, replace(current, renames=(*current.renames, step.name)))


def record_check_failure(config_dir: Path, failure: str | None) -> MigrationState:
    """Record, in ``rolled_back``, what the check of the copy that ended the run said, or drop it (``None``). The
    phase does not change."""
    current = read_state(config_dir)
    if current is None or current.phase is not Phase.ROLLED_BACK:
        was = "nothing" if current is None else current.phase.value
        raise IllegalTransition(f"a failed check is recorded in rolled_back, not {was}")
    return _write(config_dir, replace(current, check_failure=failure))


def begin_finalize(config_dir: Path, *, now: float | None = None) -> MigrationState:
    """Record, before the first deletion, that the retained copy is going: no rollback after this."""
    current = read_state(config_dir)
    if current is None or current.phase is not Phase.RETAINED:
        was = "nothing" if current is None else current.phase.value
        raise IllegalTransition(f"finalize starts from retained, not {was}")
    stamp = time.time() if now is None else now
    return _write(config_dir, replace(current, finalize_started_at=stamp))


# -- resume -----------------------------------------------------------------


def forward_renames(state: MigrationState) -> tuple[RenameStep, ...]:
    """The swap, in the order it must run."""
    return (
        RenameStep("retire_data", state.data_path, state.data_retained_path),
        RenameStep("promote_data", state.data_next_path, state.data_path),
        RenameStep("retire_tree", state.tree_path, state.tree_retained_path),
        RenameStep("promote_tree", state.tree_next_path, state.tree_path),
    )


def _reverse_renames(state: MigrationState, done: int) -> tuple[RenameStep, ...]:
    return tuple(
        RenameStep(f"undo_{step.name}", step.target, step.source) for step in reversed(forward_renames(state)[:done])
    )


def _cluster_major(path: Path) -> int | None:
    try:
        text = (path / "PG_VERSION").read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    match = re.fullmatch(r"([1-9][0-9]{0,2})(?:\.[0-9]+)?", text)
    return int(match[1]) if match else None


def _slot(path: Path, *, cluster: bool) -> Slot:
    try:
        os.lstat(path)
    except FileNotFoundError:
        return Slot(False)
    except OSError as exc:  # "could not look" is not "absent"
        raise MigrationStateError(f"cannot examine {path}: {exc}") from exc
    return Slot(True, _cluster_major(path) if cluster else None)


def observe_layout(state: MigrationState) -> Layout:
    """What is at the six paths of the swap now. Reads only."""
    return Layout(
        data=_slot(state.data_path, cluster=True),
        data_next=_slot(state.data_next_path, cluster=True),
        data_retained=_slot(state.data_retained_path, cluster=True),
        tree=_slot(state.tree_path, cluster=False),
        tree_next=_slot(state.tree_next_path, cluster=False),
        tree_retained=_slot(state.tree_retained_path, cluster=False),
    )


def _position(live: Slot, staged: Slot, kept: Slot) -> int | None:
    """How many of one side's two renames have run, or ``None`` for a pattern no swap produces."""
    match (live.present, staged.present, kept.present):
        case (True, True, False):
            return 0
        case (False, True, True):
            return 1
        case (True, False, True):
            return 2
        case _:
            return None


def _renames_done(state: MigrationState, layout: Layout) -> int | None:
    """How many of the four renames the directories show, or ``None`` when they are not on the swap's path."""
    data = _position(layout.data, layout.data_next, layout.data_retained)
    tree = _position(layout.tree, layout.tree_next, layout.tree_retained)
    if data is None or tree is None or (data < 2 and tree != 0):  # the data side moves first
        return None
    old, new = state.source_major, state.target_major
    clusters = (
        ((layout.data, old), (layout.data_next, new)),
        ((layout.data_next, new), (layout.data_retained, old)),
        ((layout.data, new), (layout.data_retained, old)),
    )[data]
    if any(slot.major != major for slot, major in clusters):
        return None
    return data if data < 2 else 2 + tree


def _source_in_place(state: MigrationState, layout: Layout) -> bool:
    """The source cluster and tree are at their own names and nothing is retired (``.next`` may or may not exist)."""
    return (
        layout.data.present and layout.data.major == state.source_major and not layout.data_retained.present
        and layout.tree.present and not layout.tree_retained.present
    )


def _halt(state: MigrationState, layout: Layout, why: str) -> NextAction:
    return NextAction(Action.HALT, reason=(
        f"{why} while the record says {state.phase.value}; nothing was changed. "
        f"Data: {state.data_path}. Tree: {state.tree_path}. Found: {layout}"
    ))


def next_action(state: MigrationState | None, layout: Layout | None) -> NextAction:
    """The resume table. Pure: *layout* is what :func:`observe_layout` saw (not needed for no record or finalized)."""
    if state is None:
        return NextAction(Action.START)
    phase = state.phase
    if phase is Phase.FINALIZED:
        return NextAction(Action.DONE)
    if layout is None:
        raise ValueError(f"resuming from {phase.value} needs the observed directories")
    done = _renames_done(state, layout)

    if phase in PRE_SWAP_PHASES or phase is Phase.ROLLED_BACK:
        untouched = (
            layout.data.present and layout.data.major == state.source_major
            and not layout.data_retained.present and not layout.tree_retained.present
        )
        if not untouched:
            return _halt(state, layout, "the source cluster is not where it was left")
        beside = [(state.tree_next_path, layout.tree_next)]
        # A run writes its data copy only from ``staged`` on. One beside an earlier phase is an earlier run's, which
        # a rollback left: the job removes it itself, once nothing is left to refuse the new run.
        if phase not in (Phase.PLANNED, Phase.FENCED):
            beside.insert(0, (state.data_next_path, layout.data_next))
        leftovers = tuple(path for path, slot in beside if slot.present)
        if phase is Phase.ROLLED_BACK:
            return NextAction(Action.START, discard=leftovers)
        return NextAction(Action.RESTART, discard=leftovers, rollback=Rollback.AUTOMATIC)

    if phase is Phase.ROLLING_BACK:  # never forward again
        if _source_in_place(state, layout):
            return NextAction(Action.ROLL_BACK)
        if done is None:
            return _halt(state, layout, "the directories are not part way through the swap")
        return NextAction(Action.ROLL_BACK, renames=_reverse_renames(state, done))

    if phase in (Phase.SWAPPING, Phase.SWAPPED):
        if done is None:
            return _halt(state, layout, "the directories are not part way through the swap")
        if phase is Phase.SWAPPED and done == 4:
            return NextAction(Action.ADMIT, rollback=Rollback.AUTOMATIC)
        return NextAction(Action.SWAP, renames=forward_renames(state)[done:], rollback=Rollback.AUTOMATIC)

    if phase is Phase.ADMITTED:
        if done != 4:
            return _halt(state, layout, "the swap is not complete")
        return NextAction(Action.FINISH_ADMISSION, rollback=Rollback.DISCARDS_WRITES)

    if phase is Phase.RETAINED:
        if not (layout.data.present and layout.data.major == state.target_major and layout.tree.present):
            return _halt(state, layout, "the upgraded cluster or its tree is missing")
        if state.finalize_started_at is not None:
            return NextAction(Action.FINISH_FINALIZE)
        if done != 4:
            return NextAction(Action.AWAIT_FINALIZE, reason="the retained copy is not complete: no rollback")
        return NextAction(Action.AWAIT_FINALIZE, rollback=Rollback.DISCARDS_WRITES)

    return _halt(state, layout, "this version has no resume rule")


def resume(config_dir: Path) -> tuple[MigrationState | None, NextAction]:
    """Read the record, look at the directories, and say what to do next. Writes nothing."""
    state = read_state(config_dir)
    needs_layout = state is not None and state.phase is not Phase.FINALIZED
    return state, next_action(state, observe_layout(state) if needs_layout else None)


# -- the start fence --------------------------------------------------------


def _pair_still_moving(config_dir: Path) -> bool:
    """Whether admission recorded ``admitted`` but has not finished moving the staged recovery pair into place
    (``recovery_pair.move_pair``): until both staged files are gone, the archive beside the engine is not 19's."""
    from nexus.daemon.binary_install import _PG_SIDECAR_NAME, pg_bundle_dest  # noqa: PLC0415 - deferred: heavy, and admission only

    pending = config_dir / _STATE_SUBDIR / "pg19-pending"
    return any(os.path.lexists(pending / name) for name in (pg_bundle_dest(config_dir).name, _PG_SIDECAR_NAME))


def incomplete_copy_notice(state: MigrationState) -> str:
    """What to say about a ``retained`` upgrade whose kept copy is not complete: no command gets past it."""
    return (
        f"The kept PostgreSQL {state.source_major} copy is incomplete: `--rollback` cannot use it and `--finalize` "
        f"refuses it, so the PostgreSQL bundle stays as it is. If you moved {state.data_retained_path} or "
        f"{state.tree_retained_path}, put it back."
    )


def bundle_change_refusal(config_dir: Path, archive: Path | None = None) -> str | None:
    """Why the extracted bundle tree and the recovery pair of an admitted upgrade may not be changed now, or ``None``.

    From ``admitted`` until ``finalized`` they are what finalize and ``--rollback`` work from. PostgreSQL starts in
    these phases (:func:`start_refusal`); only a change is refused. *archive* is the bundle that would go in: the one
    the job admitted, by its own bytes, changes nothing, and restores a lost tree. Says nothing about the phases
    :func:`start_refusal` covers.
    """
    try:
        state = read_state(config_dir)
    except MigrationStateError as exc:
        return str(exc)
    if state is None or state.phase not in (Phase.ADMITTED, Phase.RETAINED):
        return None
    if archive is not None and state.target_archive_digest is not None:
        from nexus.daemon.binary_install import compute_sha256  # noqa: PLC0415 - deferred: heavy, these phases only

        with contextlib.suppress(OSError):
            if compute_sha256(archive) == state.target_archive_digest:
                return None
    named = f"--config-dir {shlex.quote(str(config_dir))}"
    remedy = f"Finalize it with `{_COMMAND} --finalize {named}` first."
    if state.phase is Phase.ADMITTED:
        remedy = f"Finish it with `{_COMMAND} --apply {named}`, then `{_COMMAND} --finalize {named}`."
    else:
        with contextlib.suppress(OSError, MigrationStateError):
            action = next_action(state, observe_layout(state))
            if action.action is Action.AWAIT_FINALIZE and action.reason:
                remedy = incomplete_copy_notice(state)
    return (
        f"the PostgreSQL {state.source_major} to {state.target_major} upgrade is not finalized, so the PostgreSQL "
        f"bundle was not changed. {remedy} Recorded phase: {state.phase.value}; record: {state_path(config_dir)}"
    )


def start_refusal(config_dir: Path, *, name_record: bool = True) -> str | None:
    """Why no PostgreSQL may be started for *config_dir* now, or ``None``.

    Refuses from ``fenced`` until ``admitted`` is recorded and the recovery pair has moved, throughout
    ``rolling_back``, and for a record that cannot be read. The command comes first: the supervisor's last-error
    line is cut at 600 characters. ``name_record=False`` leaves the record's path out, for a caller that appends a
    reason of its own.
    """
    try:
        state = read_state(config_dir)
    except MigrationStateError as exc:
        return str(exc)
    if state is None:
        return None
    partial = state.phase is Phase.ADMITTED and _pair_still_moving(config_dir)
    if state.phase not in _REFUSING and not partial:
        return None
    named = f"--config-dir {shlex.quote(str(config_dir))}"
    back = f"`{_COMMAND} --rollback {named}`"
    if state.phase is Phase.ROLLING_BACK:
        remedy = f"Finish the rollback with {back}."
    elif partial:
        forced = f"`{_COMMAND} --rollback --discard-writes-since-upgrade {named}`"
        remedy = f"Finish it with `{_COMMAND} --apply {named}`, or go back to {state.source_major} with {forced}."
    else:
        remedy = f"Finish it with `{_COMMAND} --apply {named}`, or go back to {state.source_major} with {back}."
    return (
        f"a PostgreSQL {state.source_major} to {state.target_major} upgrade is unfinished, so PostgreSQL was not "
        f"started. {remedy} Recorded phase: {state.phase.value}"
        + (f"; record: {state_path(config_dir)}" if name_record else ".")
    )
