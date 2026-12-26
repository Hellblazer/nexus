# SPDX-License-Identifier: AGPL-3.0-or-later
"""The durable state file and resume table of the major-version upgrade (nexus-3rc7t.8).

Everything runs on real directories under ``tmp_path``: a "cluster" is a directory with a ``PG_VERSION`` file and
a "bundle tree" a directory with a ``who`` file, so a resumed swap or rollback is checked by where the bytes end up.
"""
from __future__ import annotations

import itertools
import json
import os
import re
import shlex
import stat
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from nexus.daemon.binary_install import pg_bundle_dest
from nexus.daemon.service_registry import SpawnLockHold
from nexus.db.pg_upgrade import state as st
from nexus.db.pg_upgrade.state import Action, Phase, Rollback
from tests._module_seam import setattr_in
from tests.db._pg_major_fakes import job_lock

#: The forward chain, written out here: it is the specification, not a copy of the module's tuple.
FORWARD = [
    Phase.PLANNED, Phase.FENCED, Phase.STAGED, Phase.COPIED, Phase.VALIDATED,
    Phase.SWAPPING, Phase.SWAPPED, Phase.ADMITTED, Phase.RETAINED, Phase.FINALIZED,
]
PRE_SWAP = FORWARD[:5]

#: Every legal (from, to) pair of :func:`st.advance`.
LEGAL: set[tuple[Phase, Phase]] = {
    *zip(FORWARD, FORWARD[1:]),
    *((p, Phase.FENCED) for p in PRE_SWAP[1:]),  # restart from fenced; planned -> fenced is already forward
    *((p, Phase.ROLLED_BACK) for p in PRE_SWAP),
    (Phase.SWAPPING, Phase.ROLLING_BACK),
    (Phase.SWAPPED, Phase.ROLLING_BACK),
    (Phase.ADMITTED, Phase.ROLLING_BACK),
    (Phase.RETAINED, Phase.ROLLING_BACK),
    (Phase.ROLLING_BACK, Phase.ROLLED_BACK),
}

REFUSING = {*PRE_SWAP[1:], Phase.SWAPPING, Phase.SWAPPED, Phase.ROLLING_BACK}

OMITTED = ("voyage-code-3", "voyage-context-3")
TARGET_ID = "7499999999999999999"


@dataclass
class World:
    """A config dir holding a 17 cluster and tree, and the staged 19 pair beside them."""

    cfg: Path
    #: The job's hold of the service spawn lock; a test that wants no job releases it.
    lock: SpawnLockHold | None = None

    @property
    def data(self) -> Path:
        return self.cfg / "postgres"

    @property
    def tree(self) -> Path:
        return self.cfg / "pg-bundle"

    def cluster(self, path: Path, major: int) -> None:
        path.mkdir(parents=True)
        (path / "PG_VERSION").write_text(f"{major}\n")
        (path / "who").write_text(f"data{major}")

    def bundle(self, path: Path, major: int) -> None:
        path.mkdir(parents=True)
        (path / "who").write_text(f"tree{major}")

    def names(self) -> dict[str, str]:
        """What sits at each swap path now: ``{directory name: contents of its who file}``."""
        return {p.name: (p / "who").read_text() for p in sorted(self.cfg.iterdir()) if (p / "who").is_file()}

    def begin(self, **over: object) -> st.MigrationState:
        args: dict = dict(
            system_identifier="7412345678901234567", source_major=17, target_major=19,
            source_tree_digest="a" * 64, data_path=self.data, tree_path=self.tree, data_checksums=False, now=100.0,
            source_vector_version="0.8.7",
        )
        args.update(over)
        return st.begin(self.cfg, **args)

    def read(self) -> st.MigrationState:
        found = st.read_state(self.cfg)
        assert found is not None
        return found

    def file(self) -> Path:
        return self.cfg / "service" / "pg-major-migration.json"

    def rename(self, step: st.RenameStep) -> None:
        st.record_rename(self.cfg, step)
        assert not step.target.exists(), f"{step.name} would overwrite {step.target}"
        os.rename(step.source, step.target)

    def smoke(self) -> st.MigrationState:
        return st.record_smoke(self.cfg, omitted_groups=OMITTED, target_system_identifier=TARGET_ID)

    def pending(self) -> st.NextAction:
        return st.resume(self.cfg)[1]

    def at(self, phase: Phase, *, renames: int | None = None) -> None:
        """Drive the real API until the file records *phase*. ``renames`` stops the forward swap part way."""
        self.begin()
        if phase is Phase.PLANNED:
            return
        if phase is Phase.ROLLED_BACK:
            st.advance(self.cfg, Phase.ROLLED_BACK)
            return
        if phase is Phase.ROLLING_BACK:
            self.at_from_planned(Phase.SWAPPED)
            st.advance(self.cfg, Phase.ROLLING_BACK)
            return
        self.at_from_planned(phase, renames=renames)

    def at_from_planned(self, phase: Phase, *, renames: int | None = None) -> None:
        for step_to in FORWARD[1:FORWARD.index(phase) + 1]:
            if step_to is Phase.STAGED:
                self.cluster(self.cfg / "postgres.next", 19)
                self.bundle(self.cfg / "pg-bundle.next", 19)
            if step_to is Phase.SWAPPED:
                for step in self.pending().renames:
                    self.rename(step)
            if step_to is Phase.SWAPPING:
                self.smoke()
            if step_to is Phase.FINALIZED:
                st.begin_finalize(self.cfg, now=900.0)
            st.advance(self.cfg, step_to, now=100.0 + FORWARD.index(step_to))
        if phase is Phase.SWAPPING and renames:
            for step in self.pending().renames[:renames]:
                self.rename(step)


ORIGINAL = {"postgres": "data17", "pg-bundle": "tree17", "postgres.next": "data19", "pg-bundle.next": "tree19"}
SWAPPED = {"postgres": "data19", "pg-bundle": "tree19", "postgres.pg17": "data17", "pg-bundle.pg17": "tree17"}


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path / "config")
    made.cluster(made.data, 17)
    made.bundle(made.tree, 17)
    with job_lock(made.cfg) as held:
        made.lock = held
        yield made


# -- the file ---------------------------------------------------------------


def test_round_trip_keeps_every_record(world: World) -> None:
    made = world.begin(data_checksums=True)
    st.advance(world.cfg, Phase.FENCED, now=101.0)
    world.cluster(world.cfg / "postgres.next", 19)
    st.advance(world.cfg, Phase.STAGED, now=102.0, target_archive_digest="b" * 64)

    found = world.read()
    assert found == replace(
        made, phase=Phase.STAGED, target_archive_digest="b" * 64,
        phase_times={"planned": 100.0, "fenced": 101.0, "staged": 102.0},
    )
    assert (found.system_identifier, found.source_major, found.target_major) == ("7412345678901234567", 17, 19)
    assert (found.source_tree_digest, found.data_checksums) == ("a" * 64, True)
    assert found.source_vector_version == "0.8.7"
    assert (found.data_path, found.tree_path) == (world.data, world.tree)
    assert found.data_next_path == world.cfg / "postgres.next"
    assert found.data_retained_path == world.cfg / "postgres.pg17"
    assert found.tree_next_path == world.cfg / "pg-bundle.next"
    assert found.tree_retained_path == world.cfg / "pg-bundle.pg17"
    assert found.admitted_at is None


def test_file_is_private_versioned_and_not_the_status_file(world: World) -> None:
    world.begin()
    assert st.state_path(world.cfg) == world.file()
    assert json.loads(world.file().read_text())["schema"] == st.SCHEMA_VERSION == 1
    assert world.file().name != "pg-upgrade-status.json"
    if sys.platform != "win32":
        assert stat.S_IMODE(world.file().stat().st_mode) == 0o600


def test_admission_time_is_recorded_and_survives_a_rollback(world: World) -> None:
    world.at(Phase.ADMITTED)
    assert world.read().admitted_at == 100.0 + FORWARD.index(Phase.ADMITTED)
    st.advance(world.cfg, Phase.ROLLING_BACK, discard_writes=True)
    assert world.read().admitted_at == 100.0 + FORWARD.index(Phase.ADMITTED)


def test_restart_from_fenced_drops_the_later_times_and_the_rename_log(world: World) -> None:
    world.at(Phase.VALIDATED)
    st.advance(world.cfg, Phase.FENCED, now=500.0)
    found = world.read()
    assert found.phase_times == {"planned": 100.0, "fenced": 500.0}
    assert found.renames == ()


def test_no_file_means_nothing_to_resume(world: World) -> None:
    assert st.read_state(world.cfg) is None
    assert st.start_refusal(world.cfg) is None
    assert st.resume(world.cfg) == (None, st.NextAction(Action.START))


def test_write_is_flushed_before_the_rename_and_the_directory_after(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.begin()
    events: list[str] = []
    real_fsync, real_replace = os.fsync, st.replace_with_retry

    def fsync(fd: int) -> None:
        events.append("fsync-dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "fsync-file")
        real_fsync(fd)

    def move(src: object, dst: object, **kwargs: object) -> None:
        events.append("replace")
        real_replace(src, dst, **kwargs)  # type: ignore[arg-type]

    setattr_in(monkeypatch, st, "os.fsync", fsync)
    monkeypatch.setattr(st, "replace_with_retry", move)
    st.advance(world.cfg, Phase.FENCED)
    expected = ["fsync-file", "replace"] + ([] if sys.platform == "win32" else ["fsync-dir"])
    assert events == expected


def test_a_failed_replace_leaves_the_previous_state_and_no_temp(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.begin()
    before = world.file().read_bytes()

    def refuse(*args: object, **kwargs: object) -> None:
        raise OSError(28, "no space")

    monkeypatch.setattr(st, "replace_with_retry", refuse)
    with pytest.raises(OSError):
        st.advance(world.cfg, Phase.FENCED)
    assert world.file().read_bytes() == before
    assert list(world.file().parent.iterdir()) == [world.file()]


def test_a_torn_temp_file_left_by_a_crash_is_ignored(world: World) -> None:
    world.at(Phase.SWAPPING)
    (world.file().parent / ".pg-major-migration.json.k3j2h1.tmp").write_bytes(b'{"schema": 1, "phase": "adm')
    assert world.read().phase is Phase.SWAPPING
    st.advance(world.cfg, Phase.ROLLING_BACK)
    assert world.read().phase is Phase.ROLLING_BACK


def test_a_directory_that_cannot_be_synced_fails_the_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(fd: int) -> None:
        raise OSError(5, "io error")

    setattr_in(monkeypatch, st, "os.fsync", fail)
    if sys.platform != "win32":
        with pytest.raises(OSError):
            st.fsync_dir(tmp_path, platform="linux")
    st.fsync_dir(tmp_path, platform="win32")  # Windows cannot open a directory: nothing to sync


def _rewrite(world: World, **changes: object) -> bytes:
    row = json.loads(world.file().read_text())
    for key, value in changes.items():
        if value is ...:
            del row[key]
        else:
            row[key] = value
    world.file().write_text(json.dumps(row))
    return world.file().read_bytes()


def _assert_refuses_and_keeps(world: World, *, says: str) -> None:
    before = world.file().read_bytes()
    with pytest.raises(st.MigrationStateError, match=says):
        st.read_state(world.cfg)
    refusal = st.start_refusal(world.cfg)
    assert refusal is not None and str(world.file()) in refusal
    for write in (
        lambda: world.begin(),
        lambda: st.advance(world.cfg, Phase.FENCED),
        lambda: st.begin_finalize(world.cfg),
        lambda: st.resume(world.cfg),
    ):
        with pytest.raises(st.MigrationStateError):
            write()
    assert world.file().read_bytes() == before


@pytest.mark.parametrize("content", [
    b"", b"{", b'{"schema": 1, "phase": "swapp', b"null", b"[1]", b"\xff\xfe\x00garbage", b"[" * 100_000,
], ids=["empty", "brace", "truncated", "null", "list", "binary", "deeply-nested"])
def test_a_torn_or_foreign_file_refuses_and_is_never_overwritten(world: World, content: bytes) -> None:
    world.begin()
    world.file().write_bytes(content)
    _assert_refuses_and_keeps(world, says="cannot be read")


@pytest.mark.parametrize("changes", [
    dict(system_identifier=...), dict(source_major="17"), dict(target_major=True), dict(data_checksums=0),
    dict(data_path="postgres"), dict(tree_path=7), dict(phase_times=[]), dict(phase_times={"planned": "x"}),
    dict(phase_times={}),
    dict(renames="retire_data"), dict(target_archive_digest=5), dict(finalize_started_at="soon"),
    dict(smoke_passed=1), dict(smoke_omitted_groups="bge-768"), dict(smoke_omitted_groups=[1]),
    dict(target_system_identifier=7), dict(source_vector_version=8),
    dict(schema=...), dict(schema="1"),
], ids=lambda c: ",".join(f"{k}={'absent' if v is ... else v!r}" for k, v in c.items()))
def test_a_wrong_or_missing_field_refuses(world: World, changes: dict) -> None:
    world.begin()
    _rewrite(world, **changes)
    _assert_refuses_and_keeps(world, says="cannot be read")


@pytest.mark.parametrize("phase,lost", [
    (Phase.ADMITTED, "admitted"), (Phase.RETAINED, "admitted"), (Phase.RETAINED, "retained"),
    (Phase.FINALIZED, "admitted"), (Phase.SWAPPED, "swapped"),
], ids=str)
def test_a_record_without_the_time_of_what_it_says_happened_refuses(world: World, phase: Phase, lost: str) -> None:
    """No admission time would read as "never admitted": a rollback would leave the 19 recovery pair in place."""
    world.at(phase)
    times = dict(world.read().phase_times)
    del times[lost]
    _rewrite(world, phase_times=times)
    _assert_refuses_and_keeps(world, says="cannot be read")


def test_a_rollback_record_that_had_retained_without_an_admission_time_refuses(world: World) -> None:
    world.at(Phase.RETAINED)
    st.advance(world.cfg, Phase.ROLLING_BACK, discard_writes=True)
    times = dict(world.read().phase_times)
    del times["admitted"]
    _rewrite(world, phase_times=times)
    _assert_refuses_and_keeps(world, says="phase_times has no admitted")


@pytest.mark.parametrize("changes", [dict(schema=2), dict(schema=0), dict(phase="intermediate_validated")])
def test_an_unknown_schema_or_phase_refuses_with_the_remedy(world: World, changes: dict) -> None:
    world.begin()
    _rewrite(world, **changes)
    _assert_refuses_and_keeps(world, says="newer version of nexus")
    refusal = st.start_refusal(world.cfg)
    assert refusal is not None and "upgrade conexus" in refusal


def test_a_key_this_version_does_not_know_is_not_an_error(world: World) -> None:
    world.begin()
    _rewrite(world, intermediate_tree_digest="c" * 64)
    assert world.read().phase is Phase.PLANNED


@pytest.mark.skipif(sys.platform == "win32" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs file modes")
def test_an_unreadable_file_refuses(world: World) -> None:
    world.at(Phase.SWAPPING)
    world.file().chmod(0)
    try:
        with pytest.raises(st.MigrationStateError, match="cannot be read"):
            st.read_state(world.cfg)
        assert st.start_refusal(world.cfg) is not None
    finally:
        world.file().chmod(0o600)


# -- the start fence --------------------------------------------------------


@pytest.mark.parametrize("phase", list(Phase))
def test_start_is_refused_from_the_fence_until_admission(world: World, phase: Phase) -> None:
    world.at(phase)
    assert world.read().phase is phase
    assert (st.start_refusal(world.cfg) is not None) is (phase in REFUSING)


def test_start_is_refused_again_by_a_rollback_after_admission(world: World) -> None:
    world.at(Phase.ADMITTED)
    assert st.start_refusal(world.cfg) is None
    st.advance(world.cfg, Phase.ROLLING_BACK, discard_writes=True)
    assert st.start_refusal(world.cfg) is not None


@pytest.mark.parametrize("phase,wanted", [
    (Phase.SWAPPING, ["--apply", "--rollback"]),
    (Phase.SWAPPED, ["--apply", "--rollback"]),
    (Phase.ROLLING_BACK, ["--rollback"]),
])
def test_refusal_names_the_command_for_this_config_dir(tmp_path: Path, phase: Phase, wanted: list[str]) -> None:
    spaced = World(tmp_path / "a dir")
    spaced.cluster(spaced.data, 17)
    spaced.bundle(spaced.tree, 17)
    with job_lock(spaced.cfg):
        spaced.at(phase)
    refusal = st.start_refusal(spaced.cfg)
    assert refusal is not None
    named = f"--config-dir {shlex.quote(str(spaced.cfg))}"
    for flag in wanted:
        assert f"`nx daemon service pg-upgrade {flag} {named}`" in refusal
    if phase is Phase.ROLLING_BACK:
        assert "--apply" not in refusal
    assert "PostgreSQL 17 to 19" in refusal


@pytest.mark.parametrize("left", ["nexus-pg.meta.json", "the archive"])
def test_admitted_is_refused_until_the_recovery_pair_has_moved(world: World, left: str) -> None:
    world.at(Phase.ADMITTED)
    pending = world.cfg / "service" / "pg19-pending"
    pending.mkdir()
    (pending / (pg_bundle_dest(world.cfg).name if left == "the archive" else left)).write_bytes(b"19")
    refusal = st.start_refusal(world.cfg)
    assert refusal is not None and "--rollback --discard-writes-since-upgrade" in refusal


# -- the engine smoke record ------------------------------------------------


def test_the_smoke_record_round_trips_without_changing_phase(world: World) -> None:
    world.at(Phase.VALIDATED)
    before = world.read()
    assert (before.smoke_passed, before.smoke_omitted_groups, before.target_system_identifier) == (False, (), None)

    written = world.smoke()

    assert written == world.read() == replace(
        before, smoke_passed=True, smoke_omitted_groups=OMITTED, target_system_identifier=TARGET_ID,
    )


def test_a_smoke_that_omitted_nothing_is_still_a_pass(world: World) -> None:
    world.at(Phase.VALIDATED)
    st.record_smoke(world.cfg, omitted_groups=(), target_system_identifier=TARGET_ID)
    assert (world.read().smoke_passed, world.read().smoke_omitted_groups) == (True, ())


@pytest.mark.parametrize("phase", [p for p in Phase if p is not Phase.VALIDATED])
def test_the_smoke_is_recorded_only_in_validated(world: World, phase: Phase) -> None:
    world.at(phase)
    before = world.file().read_bytes()
    with pytest.raises(st.IllegalTransition, match="validated"):
        world.smoke()
    assert world.file().read_bytes() == before


def test_the_smoke_is_not_recorded_without_a_state_file(world: World) -> None:
    with pytest.raises(st.IllegalTransition, match="validated"):
        world.smoke()
    assert not world.file().exists()


@pytest.mark.parametrize("groups,identifier", [
    ("bge-768", TARGET_ID), ([""], TARGET_ID), ([1], TARGET_ID), ((), ""), ((), None),
])
def test_a_smoke_record_that_says_nothing_true_is_refused(world: World, groups: object, identifier: object) -> None:
    world.at(Phase.VALIDATED)
    before = world.file().read_bytes()
    with pytest.raises(ValueError):
        st.record_smoke(world.cfg, omitted_groups=groups, target_system_identifier=identifier)  # type: ignore[arg-type]
    assert world.file().read_bytes() == before


def test_the_swap_is_refused_until_the_smoke_has_passed(world: World) -> None:
    world.at(Phase.VALIDATED)
    before = world.file().read_bytes()
    with pytest.raises(st.IllegalTransition, match="smoke"):
        st.advance(world.cfg, Phase.SWAPPING)
    assert world.file().read_bytes() == before

    world.smoke()
    assert st.advance(world.cfg, Phase.SWAPPING).phase is Phase.SWAPPING


def test_a_restart_from_fenced_forgets_the_smoke(world: World) -> None:
    """The new target was never checked."""
    world.at(Phase.VALIDATED)
    world.smoke()
    st.advance(world.cfg, Phase.FENCED)
    found = world.read()
    assert (found.smoke_passed, found.smoke_omitted_groups, found.target_system_identifier) == (False, (), None)
    for phase in (Phase.STAGED, Phase.COPIED, Phase.VALIDATED):
        st.advance(world.cfg, phase)
    with pytest.raises(st.IllegalTransition, match="smoke"):
        st.advance(world.cfg, Phase.SWAPPING)


def test_a_run_that_died_after_the_smoke_starts_again_without_it(world: World) -> None:
    world.at(Phase.VALIDATED)
    world.smoke()
    assert world.pending().action is Action.RESTART
    st.advance(world.cfg, Phase.ROLLED_BACK)
    assert world.begin(now=700.0).smoke_passed is False


@pytest.mark.parametrize("done", [0, 1, 2, 3, 4])
def test_the_smoke_record_survives_a_swap_resumed_into_admitted(world: World, done: int) -> None:
    """``smoke_live`` after the release reads the omitted groups, also when a crash came in between."""
    world.at(Phase.SWAPPING, renames=done)
    for step in world.pending().renames:
        world.rename(step)
    for phase in (Phase.SWAPPED, Phase.ADMITTED, Phase.RETAINED):
        st.advance(world.cfg, phase)
        found = world.read()
        assert (found.smoke_passed, found.smoke_omitted_groups, found.target_system_identifier) == (
            True, OMITTED, TARGET_ID,
        )


def test_a_record_without_the_smoke_fields_reads_as_not_passed(world: World) -> None:
    world.at(Phase.VALIDATED)
    row = json.loads(world.file().read_text())
    for key in ("smoke_passed", "smoke_omitted_groups", "target_system_identifier"):
        del row[key]
    world.file().write_text(json.dumps(row))

    found = world.read()

    assert (found.smoke_passed, found.smoke_omitted_groups, found.target_system_identifier) == (False, (), None)


@pytest.mark.parametrize("phase,wanted", [
    (Phase.ADMITTED, ["--apply", "--finalize"]),
    (Phase.RETAINED, ["--finalize"]),
])
def test_the_bundle_refusal_names_what_is_left_to_run(world: World, phase: Phase, wanted: list[str]) -> None:
    world.at(phase)
    refusal = st.bundle_change_refusal(world.cfg)
    assert refusal is not None
    named = f"--config-dir {shlex.quote(str(world.cfg))}"
    assert [flag for flag in ("--apply", "--finalize") if f"pg-upgrade {flag} {named}" in refusal] == wanted


@pytest.mark.parametrize("phase", [p for p in Phase if p not in (Phase.ADMITTED, Phase.RETAINED)])
def test_the_bundle_refusal_is_for_an_unfinalized_admission_only(world: World, phase: Phase) -> None:
    world.at(phase)
    assert st.bundle_change_refusal(world.cfg) is None


# -- transitions ------------------------------------------------------------


@pytest.mark.parametrize("current,target", list(itertools.product(Phase, Phase)), ids=lambda p: p.value)
def test_only_the_listed_transitions_are_written(world: World, current: Phase, target: Phase) -> None:
    world.at(current)
    if (current, target) not in LEGAL:
        before = world.file().read_bytes()
        with pytest.raises(st.IllegalTransition):
            st.advance(world.cfg, target, discard_writes=True)
        assert world.file().read_bytes() == before
        return
    # Make the directories what the recorded phase claims before lifting or keeping the fence.
    if target is Phase.SWAPPING:
        world.smoke()
    if target is Phase.SWAPPED:
        for step in world.pending().renames:
            world.rename(step)
    if target is Phase.FINALIZED:
        st.begin_finalize(world.cfg)
    if target is Phase.ROLLED_BACK and current is Phase.ROLLING_BACK:
        for step in world.pending().renames:
            world.rename(step)
    assert st.advance(world.cfg, target, discard_writes=True).phase is target
    assert world.read().phase is target


@pytest.mark.parametrize("renames", [0, 1, 2, 3])
def test_admission_is_not_recorded_over_an_unfinished_swap(world: World, renames: int) -> None:
    world.at(Phase.SWAPPING, renames=renames)
    st.advance(world.cfg, Phase.SWAPPED)
    with pytest.raises(st.IllegalTransition, match="directories"):
        st.advance(world.cfg, Phase.ADMITTED)
    assert world.read().phase is Phase.SWAPPED
    assert st.start_refusal(world.cfg) is not None


def test_rolled_back_is_not_recorded_before_the_source_is_in_place(world: World) -> None:
    world.at(Phase.ROLLING_BACK)
    for step in world.pending().renames:
        with pytest.raises(st.IllegalTransition, match="directories"):
            st.advance(world.cfg, Phase.ROLLED_BACK)
        world.rename(step)
    st.advance(world.cfg, Phase.ROLLED_BACK)
    assert st.start_refusal(world.cfg) is None


@pytest.mark.parametrize("phase", [Phase.ADMITTED, Phase.RETAINED])
def test_rollback_after_admission_needs_discard_writes(world: World, phase: Phase) -> None:
    world.at(phase)
    with pytest.raises(st.IllegalTransition, match="every write made on PostgreSQL 19"):
        st.advance(world.cfg, Phase.ROLLING_BACK)
    assert world.read().phase is phase


def test_no_rollback_is_recorded_when_there_is_no_copy_to_go_back_to(world: World) -> None:
    """Recording it would refuse every start with no way to finish: the 19 cluster must stay startable."""
    world.at(Phase.RETAINED)
    for child in (world.cfg / "postgres.pg17").iterdir():
        child.unlink()
    (world.cfg / "postgres.pg17").rmdir()
    with pytest.raises(st.IllegalTransition, match="directories"):
        st.advance(world.cfg, Phase.ROLLING_BACK, discard_writes=True)
    assert world.read().phase is Phase.RETAINED
    assert st.start_refusal(world.cfg) is None


def test_no_rollback_once_finalize_has_started_deleting(world: World) -> None:
    world.at(Phase.RETAINED)
    st.begin_finalize(world.cfg, now=900.0)
    assert world.read().finalize_started_at == 900.0
    with pytest.raises(st.IllegalTransition, match="finalize"):
        st.advance(world.cfg, Phase.ROLLING_BACK, discard_writes=True)


def test_finalized_needs_the_recorded_intent(world: World) -> None:
    world.at(Phase.RETAINED)
    with pytest.raises(st.IllegalTransition, match="begin_finalize"):
        st.advance(world.cfg, Phase.FINALIZED)


@pytest.mark.parametrize("phase", list(Phase))
def test_begin_finalize_only_from_retained(world: World, phase: Phase) -> None:
    world.at(phase)
    if phase is Phase.RETAINED:
        assert st.begin_finalize(world.cfg).finalize_started_at is not None
        return
    with pytest.raises(st.IllegalTransition):
        st.begin_finalize(world.cfg)


@pytest.mark.parametrize("phase", list(Phase))
def test_begin_replaces_only_a_record_with_nothing_left_to_resume(world: World, phase: Phase) -> None:
    world.at(phase)
    if phase is Phase.FINALIZED:  # finalize removes the retained copy before it records finalized
        _remove(world.cfg / "postgres.pg17")
        _remove(world.cfg / "pg-bundle.pg17")
    before = world.file().read_bytes()
    if phase in {*PRE_SWAP, Phase.ROLLED_BACK, Phase.FINALIZED}:
        assert world.begin(now=700.0).phase_times == {"planned": 700.0}
        return
    with pytest.raises(st.IllegalTransition):
        world.begin(now=700.0)
    assert world.file().read_bytes() == before


def test_the_smoke_is_not_recorded_against_the_source_cluster(world: World) -> None:
    """An identifier equal to the source's means the check did not look at the target."""
    world.at(Phase.VALIDATED)
    before = world.file().read_bytes()

    with pytest.raises(st.IllegalTransition, match="source cluster"):
        st.record_smoke(world.cfg, omitted_groups=(), target_system_identifier="7412345678901234567")

    assert world.file().read_bytes() == before


@pytest.mark.parametrize("holder", ["nobody", "another-thread"])
@pytest.mark.parametrize("earlier", [Phase.PLANNED, Phase.STAGED], ids=str)
def test_fenced_is_recorded_only_by_the_job_holding_the_spawn_lock(world: World, holder: str, earlier: Phase) -> None:
    """A fence recorded without the lock would be abandoned by the next start as a dead job's."""
    world.at(earlier)
    before = world.file().read_bytes()
    world.lock.release()
    held: list = []
    if holder == "another-thread":
        other = threading.Thread(target=lambda: held.append(job_lock(world.cfg)))
        other.start()
        other.join()
    try:
        with pytest.raises(st.IllegalTransition, match="spawn lock"):
            st.advance(world.cfg, Phase.FENCED)
    finally:
        for hold in held:
            hold.release()

    assert world.file().read_bytes() == before


def test_advance_without_a_state_file_is_refused(world: World) -> None:
    with pytest.raises(st.IllegalTransition):
        st.advance(world.cfg, Phase.FENCED)
    assert not world.file().exists()


@pytest.mark.parametrize("over", [
    dict(data_path=Path("postgres")), dict(tree_path=Path("pg-bundle")), dict(target_major=17),
])
def test_begin_refuses_a_record_that_could_not_be_resumed(world: World, over: dict) -> None:
    with pytest.raises(ValueError):
        world.begin(**over)
    assert not world.file().exists()


@pytest.mark.parametrize("version", ["", " 0.8.7", "0.8.7\n", "vector", "0.8|7", "1" * 33])
def test_begin_refuses_a_vector_version_no_cluster_reports(world: World, version: str) -> None:
    with pytest.raises(ValueError, match="source_vector_version"):
        world.begin(source_vector_version=version)
    assert not world.file().exists()


@pytest.mark.parametrize("name", ["postgres.pg17", "pg-bundle.pg17"])
@pytest.mark.parametrize("kind", ["directory", "file", "dangling-link"])
@pytest.mark.parametrize("earlier", [None, Phase.ROLLED_BACK], ids=["first-run", "after-rollback"])
def test_begin_refuses_an_occupied_retained_name(world: World, name: str, kind: str, earlier: Phase | None) -> None:
    """The swap renames onto these names: one that is taken would strand it half way (code review S4)."""
    if earlier is not None:
        world.at(earlier)
    before = world.file().read_bytes() if world.file().exists() else None
    taken = world.cfg / name
    if kind == "directory":
        taken.mkdir()
    elif kind == "file":
        taken.write_text("x")
    elif sys.platform == "win32":
        pytest.skip("a symlink needs a privilege on Windows")
    else:
        taken.symlink_to(world.cfg / "nowhere")

    with pytest.raises(st.IllegalTransition, match=re.escape(str(taken))):
        world.begin(now=700.0)

    assert (world.file().read_bytes() if world.file().exists() else None) == before


@pytest.mark.parametrize("over", [
    dict(system_identifier=7412345678901234567), dict(data_checksums=0), dict(source_tree_digest=None), dict(now="noon"),
])
def test_nothing_is_written_that_could_not_be_read_back(world: World, over: dict) -> None:
    """An unreadable record refuses every start, so a caller's wrong type must fail before the file exists."""
    with pytest.raises(TypeError):
        world.begin(**over)
    assert not world.file().exists()
    assert st.start_refusal(world.cfg) is None


def test_renames_are_logged_before_they_run_and_checked_against_the_direction(world: World) -> None:
    world.at(Phase.SWAPPING)
    forward = world.pending().renames
    st.record_rename(world.cfg, forward[0])
    assert world.read().renames == ("retire_data",)
    st.advance(world.cfg, Phase.ROLLING_BACK)
    with pytest.raises(st.IllegalTransition):
        st.record_rename(world.cfg, forward[1])
    assert world.read().renames == ("retire_data",)


def test_no_rename_is_logged_before_the_swap(world: World) -> None:
    world.at(Phase.VALIDATED)
    with pytest.raises(st.IllegalTransition):
        st.record_rename(world.cfg, st.forward_renames(world.read())[0])


# -- the resume table -------------------------------------------------------

EXPECTED: dict[Phase, tuple[Action, Rollback]] = {
    **{p: (Action.RESTART, Rollback.AUTOMATIC) for p in PRE_SWAP},
    Phase.SWAPPING: (Action.SWAP, Rollback.AUTOMATIC),
    Phase.SWAPPED: (Action.ADMIT, Rollback.AUTOMATIC),
    Phase.ADMITTED: (Action.FINISH_ADMISSION, Rollback.DISCARDS_WRITES),
    Phase.RETAINED: (Action.AWAIT_FINALIZE, Rollback.DISCARDS_WRITES),
    Phase.FINALIZED: (Action.DONE, Rollback.UNAVAILABLE),
    Phase.ROLLING_BACK: (Action.ROLL_BACK, Rollback.UNAVAILABLE),
    Phase.ROLLED_BACK: (Action.START, Rollback.UNAVAILABLE),
}


@pytest.mark.parametrize("phase", list(Phase))
def test_resume_after_an_interruption_in_each_phase(world: World, phase: Phase) -> None:
    world.at(phase)
    before = world.file().read_bytes()
    found, pending = st.resume(world.cfg)
    assert found is not None and found.phase is phase
    assert (pending.action, pending.rollback) == EXPECTED[phase], pending.reason
    assert world.file().read_bytes() == before, "resume only reads"


@pytest.mark.parametrize("phase", PRE_SWAP)
def test_before_the_swap_only_the_next_directories_are_discarded(world: World, phase: Phase) -> None:
    world.at(phase)
    staged = FORWARD.index(phase) >= FORWARD.index(Phase.STAGED)
    wanted = (world.cfg / "postgres.next", world.cfg / "pg-bundle.next") if staged else ()
    assert world.pending().discard == wanted
    assert world.pending().renames == ()


FORWARD_STEPS = [
    ("retire_data", "postgres", "postgres.pg17"),
    ("promote_data", "postgres.next", "postgres"),
    ("retire_tree", "pg-bundle", "pg-bundle.pg17"),
    ("promote_tree", "pg-bundle.next", "pg-bundle"),
]
REVERSE_STEPS = [(f"undo_{name}", target, source) for name, source, target in reversed(FORWARD_STEPS)]


def _steps(world: World, pending: st.NextAction) -> list[tuple[str, str, str]]:
    return [(s.name, str(s.source.relative_to(world.cfg)), str(s.target.relative_to(world.cfg))) for s in pending.renames]


@pytest.mark.parametrize("logged", [False, True], ids=["before-log", "logged-not-renamed"])
@pytest.mark.parametrize("done", [0, 1, 2, 3, 4])
def test_a_swap_interrupted_at_any_boundary_finishes_forward(world: World, done: int, logged: bool) -> None:
    """``done=4`` is the crash after the last rename and before ``swapped`` is written."""
    world.at(Phase.SWAPPING, renames=done)
    if logged and done < 4:
        st.record_rename(world.cfg, world.pending().renames[0])
    pending = world.pending()
    assert (pending.action, pending.discard) == (Action.SWAP, ())
    assert _steps(world, pending) == FORWARD_STEPS[done:]
    for step in pending.renames:
        world.rename(step)
    st.advance(world.cfg, Phase.SWAPPED)
    assert world.names() == SWAPPED
    assert world.pending().action is Action.ADMIT


@pytest.mark.parametrize("done", [0, 1, 2, 3])
def test_a_rename_lost_after_swapped_was_written_is_redone(world: World, done: int) -> None:
    world.at(Phase.SWAPPING, renames=done)
    st.advance(world.cfg, Phase.SWAPPED)
    pending = world.pending()
    assert (pending.action, _steps(world, pending)) == (Action.SWAP, FORWARD_STEPS[done:])
    for step in pending.renames:
        world.rename(step)
    assert world.names() == SWAPPED


_REVERSALS = [
    *(pytest.param(Phase.SWAPPING, k, j, id=f"swapping-{k}-undone-{j}") for k in range(5) for j in range(k + 1)),
    *(pytest.param(p, 4, j, id=f"{p.value}-undone-{j}")
      for p in (Phase.SWAPPED, Phase.ADMITTED, Phase.RETAINED) for j in range(5)),
]


@pytest.mark.parametrize("phase,done,undone", _REVERSALS)
def test_a_rollback_interrupted_at_any_boundary_only_continues_backwards(
    world: World, phase: Phase, done: int, undone: int,
) -> None:
    world.at(phase, renames=done)
    st.advance(world.cfg, Phase.ROLLING_BACK, discard_writes=True)
    for step in world.pending().renames[:undone]:
        world.rename(step)

    pending = world.pending()
    assert pending.action is Action.ROLL_BACK
    assert _steps(world, pending) == REVERSE_STEPS[4 - done:][undone:]
    for step in pending.renames:
        world.rename(step)
    st.advance(world.cfg, Phase.ROLLED_BACK)
    assert world.names() == ORIGINAL
    assert st.start_refusal(world.cfg) is None
    after = world.pending()
    assert after.action is Action.START
    assert after.discard == (world.cfg / "postgres.next", world.cfg / "pg-bundle.next")


def test_a_rollback_whose_next_directories_are_already_gone_is_complete(world: World) -> None:
    world.at(Phase.SWAPPING)
    st.advance(world.cfg, Phase.ROLLING_BACK)
    for name in ("postgres.next", "pg-bundle.next"):
        for child in (world.cfg / name).iterdir():
            child.unlink()
        (world.cfg / name).rmdir()
    assert (world.pending().action, world.pending().renames) == (Action.ROLL_BACK, ())
    st.advance(world.cfg, Phase.ROLLED_BACK)


def test_an_interrupted_finalize_is_finished_not_rolled_back(world: World) -> None:
    world.at(Phase.RETAINED)
    st.begin_finalize(world.cfg)
    (world.cfg / "postgres.pg17" / "PG_VERSION").unlink()  # part way through removing the 17 copy
    pending = world.pending()
    assert (pending.action, pending.rollback) == (Action.FINISH_FINALIZE, Rollback.UNAVAILABLE)


def test_a_retained_copy_removed_by_hand_leaves_nothing_to_roll_back_to(world: World) -> None:
    world.at(Phase.RETAINED)
    for child in (world.cfg / "postgres.pg17").iterdir():
        child.unlink()
    (world.cfg / "postgres.pg17").rmdir()
    pending = world.pending()
    assert (pending.action, pending.rollback) == (Action.AWAIT_FINALIZE, Rollback.UNAVAILABLE)


def _remove(path: Path) -> None:
    for child in path.iterdir():
        child.unlink()
    path.rmdir()


def _version(world: World, name: str, major: str) -> None:
    (world.cfg / name / "PG_VERSION").write_text(major)


_BROKEN = {
    "restart-over-a-retired-source": (Phase.VALIDATED, 0, lambda w: os.rename(w.data, w.cfg / "postgres.pg17")),
    "restart-over-a-19-postgres": (Phase.COPIED, 0, lambda w: _version(w, "postgres", "19")),
    "restart-beside-a-retired-tree": (Phase.FENCED, 0, lambda w: w.bundle(w.cfg / "pg-bundle.pg17", 17)),
    "swapping-without-a-target": (Phase.SWAPPING, 0, lambda w: _remove(w.cfg / "postgres.next")),
    "swapping-with-a-17-target": (Phase.SWAPPING, 0, lambda w: _version(w, "postgres.next", "17")),
    "swapping-with-an-unversioned-source": (Phase.SWAPPING, 0, lambda w: (w.data / "PG_VERSION").unlink()),
    "swapping-with-a-garbled-source": (Phase.SWAPPING, 1, lambda w: _version(w, "postgres.pg17", "seventeen")),
    "tree-moved-before-data": (Phase.SWAPPING, 0, lambda w: os.rename(w.tree, w.cfg / "pg-bundle.pg17")),
    "promoted-data-is-17": (Phase.SWAPPING, 2, lambda w: _version(w, "postgres", "17")),
    "swapped-with-no-tree-at-all": (Phase.SWAPPED, 0, lambda w: _remove(w.tree)),
    "admitted-with-no-retained-tree": (Phase.ADMITTED, 0, lambda w: _remove(w.cfg / "pg-bundle.pg17")),
    "retained-on-a-17-postgres": (Phase.RETAINED, 0, lambda w: _version(w, "postgres", "17")),
    "rolled-back-but-19-is-live": (Phase.ROLLED_BACK, 0, lambda w: _version(w, "postgres", "19")),
    "rolling-back-without-a-source": (Phase.ROLLING_BACK, 0, lambda w: _remove(w.cfg / "postgres.pg17")),
}


@pytest.mark.parametrize("name", list(_BROKEN))
def test_directories_that_contradict_the_record_halt_with_no_change(world: World, name: str) -> None:
    phase, renames, damage = _BROKEN[name]
    world.at(phase, renames=renames)
    damage(world)
    before, layout = world.file().read_bytes(), world.names()
    pending = world.pending()
    assert pending.action is Action.HALT, pending
    assert (pending.renames, pending.discard, pending.rollback) == ((), (), Rollback.UNAVAILABLE)
    assert str(world.data) in pending.reason
    assert world.file().read_bytes() == before and world.names() == layout


def test_every_presence_pattern_in_swapping_is_either_a_known_boundary_or_a_halt(world: World) -> None:
    """All 64 combinations of the six paths, each with the right major where a cluster is present."""
    recorded = world.begin()
    recorded = replace(recorded, phase=Phase.SWAPPING)
    yes17, yes19, gone = st.Slot(True, 17), st.Slot(True, 19), st.Slot(False)
    tree = st.Slot(True)
    boundaries = [
        (yes17, yes19, gone, tree, tree, gone),
        (gone, yes19, yes17, tree, tree, gone),
        (yes19, gone, yes17, tree, tree, gone),
        (yes19, gone, yes17, gone, tree, tree),
        (yes19, gone, yes17, tree, gone, tree),
    ]
    seen: dict[int, int] = {}
    for present in itertools.product([False, True], repeat=6):
        for live_major, next_major, kept_major in itertools.product([17, 19], repeat=3):
            majors = (live_major, next_major, kept_major, None, None, None)
            slots = tuple(st.Slot(True, m) if p else gone for p, m in zip(present, majors))
            pending = st.next_action(recorded, st.Layout(*slots))
            if slots in boundaries:
                k = boundaries.index(slots)
                seen[k] = len(pending.renames)
                assert pending.action is Action.SWAP
            else:
                assert pending.action is Action.HALT, slots
    assert seen == {0: 4, 1: 3, 2: 2, 3: 1, 4: 0}


def test_the_recorded_direction_decides_when_the_directories_are_the_same(world: World) -> None:
    world.at(Phase.SWAPPING, renames=2)
    forward = world.pending()
    st.advance(world.cfg, Phase.ROLLING_BACK)
    backward = world.pending()
    assert _steps(world, forward) == FORWARD_STEPS[2:]
    assert _steps(world, backward) == REVERSE_STEPS[2:]


def test_a_path_that_cannot_be_examined_is_an_error_not_an_absence(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.at(Phase.SWAPPING)
    real = os.lstat

    def lstat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        if str(path).endswith("postgres.next"):
            raise PermissionError(13, "denied")
        return real(path, *args, **kwargs)  # type: ignore[arg-type]

    setattr_in(monkeypatch, st, "os.lstat", lstat)
    with pytest.raises(st.MigrationStateError, match="postgres.next"):
        st.resume(world.cfg)
