# SPDX-License-Identifier: AGPL-3.0-or-later
"""The 17 to 19 job's phases, refusals, resume, rollback, finalize and status (nexus-3rc7t.15).

The record, the locks, the start fence, the quiesce, the cutover and the recovery pair are the real ones; the
programs and servers are :class:`tests.db._pg_major_job_fakes.FakeSteps`.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexus.daemon.service_registry import ServiceRegistry, StartFencedError
from nexus.db.pg_upgrade import cutover, job, prechecks, source_check, start_fence, state, validate
from nexus.db.pg_upgrade.local_steps import engine_tag_version, settings_not_carried
from nexus.db.pg_upgrade.state import Phase
from nexus.engine_version import REQUIRED_ENGINE_VERSION
from tests.db._pg_major_job_fakes import (
    NEW_ARCHIVE,
    OLD_ARCHIVE,
    OMITTED,
    TARGET_ID,
    FakeSteps,
    make_install,
    patch_controldata,
    recovery_pair,
    upgrade,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the upgrade does not run on Windows")


class Crash(BaseException):
    """Stands for a failure no handler catches."""


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    make_install(tmp_path)
    patch_controldata(monkeypatch.setattr)
    monkeypatch.delenv(job.FAIL_VALIDATION_ENV, raising=False)
    return tmp_path


@pytest.fixture
def steps(root) -> FakeSteps:
    """A running 17 install with its service up."""
    fake = FakeSteps(root)
    fake.running.add(fake.data())
    fake.service = True
    return fake


def fail(message: str = "boom", kind: type[BaseException] = RuntimeError):
    def raise_() -> None:
        raise kind(message)

    return raise_


def version(path: Path) -> str:
    return (path / "PG_VERSION").read_text().strip()


def record(root: Path) -> state.MigrationState:
    found = state.read_state(root)
    assert found is not None
    return found


def assert_back_on_17(root: Path, steps: FakeSteps) -> None:
    assert record(root).phase is Phase.ROLLED_BACK
    assert version(root / "postgres") == "17"
    assert (root / "pg-bundle/binary").read_text() == "17"
    assert not (root / "postgres.next").exists()
    assert not (root / "pg-bundle.next").exists()
    assert not (root / "postgres.pg17").exists()
    assert state.start_refusal(root) is None
    assert steps.data() in steps.running and steps.service
    assert not start_fence.job_processes_path(root).exists()
    ServiceRegistry(dir=root, tier="storage_service").try_hold_spawn_lock().release()


# -- a whole run --------------------------------------------------------------


def test_run_reaches_retained_in_order(root, steps):
    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (True, "retained"), result.message
    assert result.smoke_omitted_groups == OMITTED
    assert version(root / "postgres") == "19"
    assert version(root / "postgres.pg17") == "17"
    assert (root / "pg-bundle/binary").read_text() == "19"
    assert (root / "pg-bundle.pg17/binary").read_text() == "17"
    assert record(root).target_system_identifier == TARGET_ID
    assert record(root).target_archive_digest == hashlib.sha256(NEW_ARCHIVE).hexdigest()
    assert steps.events == [
        ("stage", None), ("prechecks", None), ("source_facts", None),
        ("stop_service", "fenced"), ("take_manifest", "fenced"), ("tablespaces", "fenced"), ("stop_pg", "fenced"),
        ("init_target", "staged"), ("check", "staged"), ("copy", "staged"),
        ("finish_target", "copied"), ("validate", "copied"),
        ("smoke", "validated"),
        ("smoke_live_19", "admitted"), ("start_service", "admitted"),
    ]
    assert steps.service and steps.data() in steps.running
    ServiceRegistry(dir=root, tier="storage_service").try_hold_spawn_lock().release()


def test_the_source_is_started_under_the_lock_and_not_restarted_after_the_swap(root, steps):
    steps.running.clear()
    steps.service = False

    assert upgrade(root, steps).run().phase == "retained"
    assert steps.names()[0] == "start_source"
    assert "restart_pg" not in steps.names()


def test_settings_not_carried_are_reported(root, steps):
    steps.dropped = ["postgresql.conf: work_mem = '64MB'"]

    assert upgrade(root, steps).run().ok
    assert "  postgresql.conf: work_mem = '64MB'" in steps.said


# -- failures before the swap ---------------------------------------------------


@pytest.mark.parametrize("step", [
    "take_manifest", "init_target", "check", "copy", "finish_target", "validate", "smoke",
])
def test_a_failure_before_the_swap_rolls_back_and_restarts(root, steps, step):
    steps.hooks[step] = fail(f"{step} broke")

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back")
    assert f"{step} broke" in result.message and "PostgreSQL 17 is untouched" in result.message
    assert_back_on_17(root, steps)


@pytest.mark.parametrize("step,phase", [("take_manifest", "rolled_back"), ("copy", "staged")])
def test_a_17_that_outlives_the_stop_keeps_the_fence(root, steps, monkeypatch, step, phase):
    """Before ``staged`` a live server is 17 itself, never written to. From ``staged`` on the job has stopped it, so
    a server still there cannot be verified past: the next start stops it, checks 17 and only then abandons."""
    def failing() -> None:
        monkeypatch.setattr(start_fence, "live_server", lambda data: 4242 if data == root / "postgres" else None)
        raise RuntimeError(f"{step} broke")

    steps.hooks[step] = failing
    steps.running.clear()
    steps.service = False  # nothing to restart, so no start abandons the run for the job

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, phase), result.message
    assert record(root).phase.value == phase
    assert ("--apply" in result.message) == (phase == "staged")
    # Once, and with what to do: the server has to be stopped by hand when the job could not.
    said = [line for line in steps.said if "Could not put the record back" in line]
    assert len(said) == (1 if phase == "staged" else 0), steps.said
    if phase == "staged":
        for text in (said[0], result.message):
            assert str(root / "postgres") in text and "stop it by hand" in text and "`--rollback`" in text


def test_a_cleanup_that_fails_after_the_rollback_is_recorded_does_not_promise_an_abandon(root, steps, monkeypatch):
    def failing() -> None:
        def broken(_root: Path) -> None:
            raise state.MigrationStateError("could not stop the workers")

        monkeypatch.setattr(start_fence, "stop_job_processes", broken)
        raise RuntimeError("copy broke")

    steps.hooks["copy"] = failing

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back"), result.message
    said, = [line for line in steps.said if "could not stop the workers" in line]
    assert "recorded as rolled back" in said and "`--apply` clears what is left" in said
    assert "next PostgreSQL start" not in said


def test_a_failure_rolls_back_when_nothing_was_running_to_restart(root, steps):
    """No restart means no PostgreSQL start to abandon the run for it: the job records the rollback itself."""
    steps.running.clear()
    steps.service = False
    steps.hooks["copy"] = fail("copy broke")

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back"), result.message
    assert record(root).phase is Phase.ROLLED_BACK
    assert not (root / "postgres.next").exists() and not (root / "pg-bundle.next").exists()
    assert not steps.running and not steps.service


def test_a_tablespace_made_after_the_prechecks_stops_the_run(root, steps):
    steps.tablespaces = (SimpleNamespace(check="tablespaces", reason="one appeared", remedy="drop it"),)

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back") and "one appeared" in result.message
    assert "init_target" not in steps.names()
    assert_back_on_17(root, steps)


def test_a_failed_validation_rolls_back(root, steps):
    steps.verdict = SimpleNamespace(
        ok=False, failures=(validate.Failure("row_count", "nexus", "nexus.chunks", "3 != 2"),), repaired=(), probes=(),
    )

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back")
    assert "row_count nexus nexus.chunks: 3 != 2" in result.message
    assert "smoke" not in steps.names()
    assert_back_on_17(root, steps)


def test_a_swap_that_fails_before_its_first_rename_is_logged_removes_what_the_run_made(root, steps, monkeypatch):
    """Nothing moved, so this is a failed run like any other: unlike ``--rollback``, it keeps no 19 copy."""
    def unwritable(*_args: object, **_kwargs: object) -> None:
        raise OSError("the record cannot be written")

    monkeypatch.setattr(state, "record_rename", unwritable)

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back"), result.message
    assert "swapping" in record(root).phase_times and not record(root).renames
    assert "Nothing was changed" in result.message and "the upgraded copy was discarded" in result.message
    assert "smoke_live_17" not in steps.names()
    assert_back_on_17(root, steps)


def test_the_harness_seam_fails_a_passing_validation_and_prints_its_marker(root, steps, monkeypatch):
    monkeypatch.setenv(job.FAIL_VALIDATION_ENV, "1")

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back")
    assert job.FAIL_VALIDATION_MARKER in steps.said
    assert_back_on_17(root, steps)


def test_an_interrupt_during_the_copy_rolls_back_and_is_reraised(root, steps):
    steps.hooks["copy"] = fail(kind=KeyboardInterrupt)

    with pytest.raises(KeyboardInterrupt):
        upgrade(root, steps).run()

    assert_back_on_17(root, steps)


def test_a_copy_the_engine_check_passed_on_is_the_one_swapped(root, steps, monkeypatch):
    asked: list[tuple[Path, Path]] = []

    def another(tree: Path, data: Path) -> str:  # the job's read only: the cutover imported the reader by name
        asked.append((tree, data))
        return "999"

    monkeypatch.setattr(source_check, "target_identifier", another)

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back") and "not the one the engine check" in result.message
    assert asked == [(root / "pg-bundle.next", root / "postgres.next")]
    assert_back_on_17(root, steps)


def test_a_failed_rename_is_reversed_by_the_cutover(root, steps, monkeypatch):
    real = cutover.replace_with_retry
    calls = []

    def rename(src, dst, **kwargs):
        calls.append(src)
        if len(calls) == 3:
            raise OSError("the rename failed")
        real(src, dst, **kwargs)

    monkeypatch.setattr(cutover, "replace_with_retry", rename)

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back")
    assert "the swap was rolled back" in result.message.lower()
    assert version(root / "postgres") == "17" and version(root / "postgres.next") == "19"
    assert steps.data() in steps.running and steps.service
    assert "smoke_live_17" in steps.names()  # search is checked after the service starts, as --rollback does


@pytest.mark.parametrize("check", ["passes", "fails"])
def test_a_rename_reversed_in_a_fresh_run_is_checked_on_17(root, steps, monkeypatch, check):
    """With nothing running beforehand there is nothing to restart: the check is what starts the service."""
    real = cutover.replace_with_retry
    calls = []

    def rename(src, dst, **kwargs):
        calls.append(src)
        if len(calls) == 1:
            raise OSError("the rename failed")
        real(src, dst, **kwargs)

    monkeypatch.setattr(cutover, "replace_with_retry", rename)
    steps.running.clear()
    steps.service = False
    if check == "fails":
        steps.hooks["smoke_live_17"] = fail("17 search failed")

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back"), result.message
    assert "smoke_live_17" in steps.names() and "the rename failed" in result.message
    assert ("17 search failed" in result.message) == (check == "fails")
    assert steps.service == (check == "passes")


def test_a_failed_check_after_admission_is_not_rolled_back(root, steps):
    steps.hooks["smoke_live_19"] = fail("search failed")

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "admitted")
    assert "search failed" in result.message and "--discard-writes-since-upgrade" in result.message
    assert version(root / "postgres") == "19"
    del steps.hooks["smoke_live_19"]
    assert upgrade(root, steps).run().phase == "retained"


# -- refusals before the fence ---------------------------------------------------


def refused(command, code: str) -> str:
    with pytest.raises(job.PgUpgradeRefused) as caught:
        command()
    assert caught.value.code == code, caught.value.message
    return caught.value.message


def test_a_precheck_refusal_records_nothing_and_discards_the_staged_tree(root, steps):
    steps.refusals = (SimpleNamespace(check="disk_data", reason="full", remedy="make room"),)

    message = refused(upgrade(root, steps).run, "precheck")

    assert "disk_data: full (make room)" in message
    assert state.read_state(root) is None
    assert not (root / "pg-bundle.next").exists()
    assert steps.running == {steps.data()} and steps.service and "stop_service" not in steps.names()


def test_the_source_this_run_started_is_stopped_when_it_refuses(root, steps):
    steps.running.clear()
    steps.refusals = (SimpleNamespace(check="disk_data", reason="full", remedy="make room"),)

    refused(upgrade(root, steps).run, "precheck")

    assert not steps.running


def test_the_engine_version_is_checked_before_anything_is_started(root, steps):
    steps.running.clear()
    steps.engine_refusal = "the running engine reports 1.0.2"

    refused(upgrade(root, steps).run, "engine_version")

    assert steps.events == []


def test_a_staging_failure_is_a_refusal(root, steps):
    steps.hooks["stage"] = fail("download failed")

    assert "download failed" in refused(upgrade(root, steps).run, "staging")
    assert state.read_state(root) is None


def test_a_held_spawn_lock_refuses(root, steps):
    taken, release = threading.Event(), threading.Event()

    def hold() -> None:
        with ServiceRegistry(dir=root, tier="storage_service").try_hold_spawn_lock():
            taken.set()
            release.wait(30)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert taken.wait(30)
        refused(upgrade(root, steps).run, "busy")
    finally:
        release.set()
        thread.join()
    assert steps.events == []


def test_one_command_at_a_time(root, steps):
    other = upgrade(root, FakeSteps(root))
    seen = []

    def second() -> None:
        with pytest.raises(job.PgUpgradeRefused) as caught:
            other.run()
        seen.append((caught.value.code, other.status().job_alive))

    steps.hooks["copy"] = second

    assert upgrade(root, steps).run().ok
    assert seen == [("busy", True)]
    assert not upgrade(root, steps).status().job_alive


def test_an_unaccounted_next_directory_refuses(root, steps):
    (root / "postgres.next").mkdir()

    refused(upgrade(root, steps).run, "stray_copy")

    assert (root / "postgres.next").is_dir()


def test_a_service_that_will_not_stop_refuses_and_clears_the_fence(root, steps):
    steps.stop_outcome = SimpleNamespace(pids=(7,), refused=(), stubborn=(7,), unsignalled=())

    refused(upgrade(root, steps).run, "busy")

    assert record(root).phase is Phase.ROLLED_BACK
    assert "take_manifest" not in steps.names()


# -- check only ------------------------------------------------------------------


def test_check_only_never_fences_and_leaves_no_staged_tree(root, steps):
    result = upgrade(root, steps).run(check_only=True)

    assert (result.ok, result.phase) == (True, "checked") and "compatible" in result.message
    assert steps.names() == ["stage", "prechecks", "live_check", "discard_staged"]
    assert state.read_state(root) is None
    assert not (root / "pg-bundle.next").exists()
    assert steps.running == {steps.data()} and steps.service


def test_check_only_stops_the_source_it_started_and_keeps_a_tree_that_was_there(root, steps):
    steps.running.clear()
    (root / "pg-bundle.next").mkdir()

    assert upgrade(root, steps).run(check_only=True).ok
    assert not steps.running
    assert (root / "pg-bundle.next").is_dir()


def test_check_only_reports_a_failed_pg_upgrade_check(root, steps):
    steps.hooks["live_check"] = fail("loadable libraries")

    result = upgrade(root, steps).run(check_only=True)

    assert not result.ok and "loadable libraries" in result.message
    assert state.read_state(root) is None


def test_check_only_refuses_once_upgraded(root, steps):
    assert upgrade(root, steps).run().ok
    refused(lambda: upgrade(root, steps).run(check_only=True), "in_progress")


# -- resume ----------------------------------------------------------------------


def recorded_at(root: Path, phase: Phase) -> None:
    """The record and directories a run that died in *phase* (before the swap) leaves."""
    staged = root / "pg-bundle.next"
    staged.mkdir()
    (staged / "binary").write_text("19")
    recovery_pair(root / "service/pg19-pending", NEW_ARCHIVE)
    with ServiceRegistry(dir=root, tier="storage_service").try_hold_spawn_lock():
        state.begin(
            root, system_identifier="123", source_major=17, target_major=19, data_path=root / "postgres",
            tree_path=root / "pg-bundle", data_checksums=True,
            source_tree_digest=hashlib.sha256(OLD_ARCHIVE).hexdigest(), source_vector_version="0.8.7",
        )
        for step in state.PRE_SWAP_PHASES[1:]:
            if state.PRE_SWAP_PHASES.index(step) > state.PRE_SWAP_PHASES.index(phase):
                break
            state.advance(root, step, target_archive_digest=hashlib.sha256(NEW_ARCHIVE).hexdigest())
    if phase in (Phase.COPIED, Phase.VALIDATED, Phase.STAGED):
        (root / "postgres.next").mkdir()
        (root / "postgres.next/PG_VERSION").write_text("19")


@pytest.mark.parametrize("phase", state.PRE_SWAP_PHASES)
def test_a_run_that_died_before_the_swap_starts_again(root, steps, phase):
    recorded_at(root, phase)
    if phase is not Phase.PLANNED:
        steps.running.clear()
        steps.service = False

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (True, "retained"), result.message
    assert "init_target" in steps.names() and version(root / "postgres.pg17") == "17"


def crash_in_cutover(root, steps, monkeypatch, at: int) -> None:
    """Leave the record and directories as a job killed before swap rename *at* (1 to 4), or at 5, after all four."""
    real = cutover.replace_with_retry
    calls = []

    def rename(src, dst, **kwargs):
        calls.append(src)
        if len(calls) == at:
            raise Crash
        real(src, dst, **kwargs)

    def admit(config_dir, phase, **kwargs):
        if phase is Phase.ADMITTED and at == 5:
            raise Crash
        return real_advance(config_dir, phase, **kwargs)

    real_advance = state.advance
    with monkeypatch.context() as patch:
        patch.setattr(cutover, "replace_with_retry", rename)
        patch.setattr(state, "advance", admit)
        with pytest.raises(Crash):
            upgrade(root, steps).run()
    steps.hooks.clear()
    steps.events.clear()


@pytest.mark.parametrize("at", [1, 2, 3, 4, 5])
def test_a_run_that_died_during_the_swap_is_finished(root, steps, monkeypatch, at):
    crash_in_cutover(root, steps, monkeypatch, at)
    assert record(root).phase in (Phase.SWAPPING, Phase.SWAPPED)

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (True, "retained"), result.message
    assert version(root / "postgres") == "19" and (root / "pg-bundle/binary").read_text() == "19"
    assert "init_target" not in steps.names()


def test_a_run_that_died_after_admission_is_finished(root, steps, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(cutover, "move_pair", lambda *a, **kw: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            upgrade(root, steps).run()
    assert record(root).phase is Phase.ADMITTED

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (True, "retained"), result.message


def test_run_finishes_a_rollback_that_was_cut_short(root, steps, monkeypatch):
    assert upgrade(root, steps).run().ok
    real = cutover.replace_with_retry
    calls = []

    def rename(src, dst, **kwargs):
        calls.append(src)
        if len(calls) == 2:
            raise Crash
        real(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(cutover, "replace_with_retry", rename)
        with pytest.raises(Crash):
            upgrade(root, steps).rollback(discard_writes=True)
    assert record(root).phase is Phase.ROLLING_BACK

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back"), result.message
    assert version(root / "postgres") == "17" and "--apply" in result.message
    assert "smoke_live_17" in steps.names()


@pytest.mark.parametrize("phase", [Phase.RETAINED, Phase.FINALIZED])
def test_running_again_after_success_does_nothing(root, steps, phase):
    assert upgrade(root, steps).run().ok
    if phase is Phase.FINALIZED:
        state.begin_finalize(root)
        state.advance(root, Phase.FINALIZED)
    steps.events.clear()

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (True, phase.value)
    assert steps.events == []


def test_directories_that_contradict_the_record_halt(root, steps):
    recorded_at(root, Phase.COPIED)
    (root / "postgres/PG_VERSION").write_text("16")

    refused(upgrade(root, steps).run, "halt")
    refused(lambda: upgrade(root, steps).rollback(), "halt")


def test_an_unreadable_record_refuses(root, steps):
    state.state_path(root).parent.mkdir(exist_ok=True)
    state.state_path(root).write_text("{")

    refused(upgrade(root, steps).run, "state")
    assert upgrade(root, steps).status().phase == "unknown"


# -- rollback ----------------------------------------------------------------------


def test_rollback_needs_a_record(root, steps):
    refused(lambda: upgrade(root, steps).rollback(), "nothing_to_roll_back")


def test_rollback_after_admission_needs_the_flag(root, steps):
    assert upgrade(root, steps).run().ok
    steps.events.clear()

    refused(lambda: upgrade(root, steps).rollback(), "discard_writes_required")

    assert steps.events == [] and version(root / "postgres") == "19"


def test_rollback_after_admission_restores_17_and_checks_search_on_it(root, steps):
    assert upgrade(root, steps).run().ok
    steps.events.clear()

    result = upgrade(root, steps).rollback(discard_writes=True)

    assert (result.ok, result.phase) == (True, "rolled_back"), result.message
    assert version(root / "postgres") == "17" and version(root / "postgres.next") == "19"
    assert (root / "pg-bundle/binary").read_text() == "17"
    assert steps.phase_at("smoke_live_17") == "rolled_back"
    assert "smoke_live_19" not in steps.names()
    assert steps.service

    steps.events.clear()
    again = upgrade(root, steps).rollback()  # starts and checks 17 again, without the flag
    assert again.ok and again.message.startswith("already rolled back"), again.message
    assert steps.names() == ["smoke_live_17", "start_service"]
    assert upgrade(root, steps).run().phase == "retained"  # and it can be upgraded again


@pytest.mark.parametrize("phase", state.PRE_SWAP_PHASES)
def test_rollback_of_a_run_that_died_before_the_swap(root, steps, phase):
    recorded_at(root, phase)

    result = upgrade(root, steps).rollback()

    assert (result.ok, result.phase) == (True, "rolled_back"), result.message
    assert version(root / "postgres") == "17"
    assert "smoke_live_17" in steps.names()


def test_a_rollback_whose_check_fails_says_so(root, steps):
    assert upgrade(root, steps).run().ok
    steps.hooks["smoke_live_17"] = fail("no search results")

    result = upgrade(root, steps).rollback(discard_writes=True)

    assert not result.ok and "no search results" in result.message
    assert version(root / "postgres") == "17"


def test_rollback_after_finalize_refuses(root, steps):
    assert upgrade(root, steps).run().ok
    state.begin_finalize(root)

    refused(lambda: upgrade(root, steps).rollback(discard_writes=True), "finalized")


# -- finalize and status --------------------------------------------------------


def archive(steps: FakeSteps, name: str, *, made: float, major: int = 19, identifier: str = TARGET_ID) -> Path:
    steps.backups.mkdir(exist_ok=True)
    path = steps.backups / name
    path.write_bytes(b"dump")
    manifest = {
        "archive": name, "archive_sha256": "0" * 64, "archive_bytes": 4,
        "created_at": datetime.fromtimestamp(made, UTC).isoformat(), "system_identifier": identifier,
        "pg_major": major, "engine_version": None, "database": "nexus", "roles": [], "superusers": [],
        "tables": {}, "manifest_version": 1,
    }
    Path(f"{path}.manifest.json").write_text(json.dumps(manifest))
    return path


@pytest.fixture
def upgraded(root, steps) -> FakeSteps:
    assert upgrade(root, steps).run().ok
    steps.events.clear()
    return steps


def test_finalize_needs_a_successful_upgrade(root, steps):
    refused(lambda: upgrade(root, steps).finalize(), "not_retained")
    recorded_at(root, Phase.COPIED)
    refused(lambda: upgrade(root, steps).finalize(), "not_retained")


def test_finalize_without_an_eligible_backup_keeps_the_copy(root, upgraded):
    admitted = record(root).admitted_at
    assert admitted is not None
    archive(upgraded, "before.dump", made=admitted - 60)
    archive(upgraded, "other.dump", made=admitted + 60, identifier="777")
    archive(upgraded, "old-major.dump", made=admitted + 60, major=17)

    assert upgrade(root, upgraded).status().finalize_ready is False
    refused(lambda: upgrade(root, upgraded).finalize(), "no_backup")

    assert upgraded.verified == [] and (root / "postgres.pg17").is_dir()


def test_finalize_refuses_before_the_restore_when_the_scratch_cluster_would_not_fit(root, upgraded, monkeypatch):
    archive(upgraded, "good.dump", made=record(root).admitted_at + 1)
    need = prechecks.copy_space_needed(prechecks.tree_bytes(root / "postgres"))  # more than the data itself
    monkeypatch.setattr(prechecks, "free_bytes", lambda path: need - 1 if path == root else 0)

    with pytest.raises(job.PgUpgradeRefused, match="scratch cluster") as refusal:
        upgrade(root, upgraded).finalize()

    assert refusal.value.code == "disk" and "Nothing was removed" in refusal.value.message
    assert not upgraded.verified and version(root / "postgres.pg17") == "17"
    assert record(root).phase is Phase.RETAINED and record(root).finalize_started_at is None
    status = upgrade(root, upgraded).status()
    assert not status.finalize_ready and "scratch cluster" in status.reason
    monkeypatch.setattr(prechecks, "free_bytes", lambda _path: need)  # exactly enough
    assert upgrade(root, upgraded).status().finalize_ready
    assert upgrade(root, upgraded).finalize().phase == "finalized"


def test_finalize_counts_what_a_killed_restore_check_left_as_free_space(root, upgraded, monkeypatch):
    archive(upgraded, "good.dump", made=record(root).admitted_at + 1)
    gone = subprocess.Popen([sys.executable, "-c", ""])  # noqa: S603 - a pid that is no longer running
    gone.wait()
    left = root / f"backup-verify-{gone.pid}-abc"
    left.mkdir()
    (left / "restored").write_bytes(b"x" * 4096)
    need = prechecks.copy_space_needed(prechecks.tree_bytes(root / "postgres"))
    monkeypatch.setattr(prechecks, "free_bytes", lambda _path: need - 1 if left.exists() else need)

    assert upgrade(root, upgraded).status().finalize_ready and left.exists()  # status removes nothing
    assert upgrade(root, upgraded).finalize().phase == "finalized"
    assert not left.exists()


def test_finalize_takes_the_newest_eligible_backup_that_restores(root, upgraded):
    admitted = record(root).admitted_at
    assert admitted is not None
    archive(upgraded, "older.dump", made=admitted + 1)
    good = archive(upgraded, "good.dump", made=admitted + 2)
    bad = archive(upgraded, "newest.dump", made=admitted + 3)
    upgraded.rejected.add(bad.name)
    status = upgrade(root, upgraded).status()
    assert status.finalize_ready and str(bad) in status.reason

    result = upgrade(root, upgraded).finalize()

    assert (result.ok, result.phase) == (True, "finalized"), result.message
    assert upgraded.verified == [bad, good]  # each restored once
    assert not (root / "postgres.pg17").exists() and not (root / "pg-bundle.pg17").exists()
    assert version(root / "postgres") == "19"
    assert upgrade(root, upgraded).finalize().message == "already finalized"


def test_a_service_start_holding_the_lock_after_the_restore_check_is_retryable(root, upgraded, monkeypatch):
    admitted = record(root).admitted_at
    assert admitted is not None
    archive(upgraded, "good.dump", made=admitted + 1)
    holding, release = threading.Event(), threading.Event()

    def start_service() -> None:
        with ServiceRegistry(dir=root, tier=state.SPAWN_LOCK_TIER).try_hold_spawn_lock():
            holding.set()
            release.wait(30)

    starter = threading.Thread(target=start_service)
    restore = upgraded.verify_backup

    def restore_then_a_start(path: Path) -> SimpleNamespace:
        proof = restore(path)
        starter.start()
        assert holding.wait(10)
        return proof

    monkeypatch.setattr(upgraded, "verify_backup", restore_then_a_start)
    try:
        message = refused(upgrade(root, upgraded).finalize, "lock-busy")
    finally:
        release.set()
        starter.join(30)

    assert "run `--finalize` again" in message
    assert (root / "postgres.pg17").is_dir() and record(root).phase is Phase.RETAINED
    monkeypatch.setattr(upgraded, "verify_backup", restore)
    assert upgrade(root, upgraded).finalize().phase == "finalized"


def test_finalize_with_a_named_backup(root, upgraded, tmp_path_factory):
    admitted = record(root).admitted_at
    assert admitted is not None
    named = archive(upgraded, "named.dump", made=admitted + 1)

    assert upgrade(root, upgraded).finalize(backup=named).phase == "finalized"
    assert upgraded.verified == [named]


def test_a_backup_that_does_not_restore_keeps_the_copy(root, upgraded):
    admitted = record(root).admitted_at
    assert admitted is not None
    named = archive(upgraded, "named.dump", made=admitted + 1)
    upgraded.rejected.add(named.name)

    refused(lambda: upgrade(root, upgraded).finalize(backup=named), "backup_rejected")

    assert (root / "postgres.pg17").is_dir()


def test_an_interrupted_finalize_is_finished_without_a_backup(root, upgraded):
    state.begin_finalize(root)
    assert upgrade(root, upgraded).status().finalize_ready

    assert upgrade(root, upgraded).finalize().phase == "finalized"
    assert not (root / "postgres.pg17").exists() and upgraded.verified == []


def test_status_follows_the_record(root, steps):
    idle = upgrade(root, steps).status()
    assert (idle.phase, idle.job_alive, idle.finalize_ready) == (None, False, False)
    seen = []
    steps.hooks["copy"] = lambda: seen.append(upgrade(root, FakeSteps(root)).status())

    assert upgrade(root, steps).run().ok

    assert (seen[0].phase, seen[0].job_alive) == ("staged", True)
    done = upgrade(root, steps).status()
    assert (done.phase, done.job_alive, done.retained_until) == ("retained", False, None)
    assert done.started_at is not None and done.updated_at is not None and done.started_at <= done.updated_at


# -- plan ---------------------------------------------------------------------------


def test_plan_reads_and_writes_nothing(root, steps):
    before = sorted(str(p) for p in root.rglob("*"))

    found = upgrade(root, steps).plan()

    assert (found.current_major, found.target_major, found.state) == (17, 19, None)
    assert found.prechecks == (("platform", True, "ok"),)
    assert found.sizes.data_bytes > 0 and found.sizes.free_bytes > 0
    assert found.sizes.copy_peak_bytes > found.sizes.data_bytes
    assert "--apply" in found.next_action
    assert sorted(str(p) for p in root.rglob("*")) == before
    assert steps.names() == ["plan_checks"]


def test_plan_peak_counts_the_19_tree_still_to_be_unpacked(root, steps, monkeypatch):
    (root / "pg-bundle/binary").write_bytes(b"x" * 10_000_000)

    sizes = upgrade(root, steps).plan().sizes
    tree = prechecks.tree_bytes(root / "pg-bundle")
    assert tree >= 10_000_000
    assert sizes.copy_peak_bytes == prechecks.copy_space_needed(sizes.data_bytes) + tree

    monkeypatch.setattr(job, "staged_is_from", lambda _root, _tag: True)  # already unpacked: nothing to add
    sizes = upgrade(root, steps).plan().sizes
    assert sizes.copy_peak_bytes == prechecks.copy_space_needed(sizes.data_bytes)


def test_plan_on_a_19_cluster_counts_no_unpack(root, steps):
    """There is nothing to stage there, so the dry run's peak is the copy alone."""
    (root / "postgres/PG_VERSION").write_text("19\n", encoding="ascii")
    (root / "pg-bundle/binary").write_bytes(b"x" * 10_000_000)

    sizes = upgrade(root, steps).plan().sizes

    assert sizes.copy_peak_bytes == prechecks.copy_space_needed(sizes.data_bytes)


def test_plan_after_the_upgrade_runs_no_prechecks(root, upgraded):
    found = upgrade(root, upgraded).plan()

    assert (found.current_major, found.state, found.prechecks) == (19, "retained", ())
    assert "--finalize" in found.next_action


# -- what LocalSteps computes itself ------------------------------------------------


def test_settings_outside_the_managed_block_that_the_copy_lacks(tmp_path):
    source, target = tmp_path / "old", tmp_path / "new"
    source.mkdir(), target.mkdir()
    (source / "postgresql.conf").write_text(
        "#shared_buffers = 1GB\nmax_connections = 100\t\t# (change requires restart)\nwork_mem = '64MB'\n"
        "# nexus-managed: BEGIN\nport = 5999\n# nexus-managed: END\n"
    )
    (source / "postgresql.auto.conf").write_text("# Do not edit\njit = 'off'\n")
    (target / "postgresql.conf").write_text("max_connections = 100\nwork_mem = '4MB'\n")

    assert settings_not_carried(source, target) == [
        "postgresql.conf: work_mem = '64MB'", "postgresql.auto.conf: jit = 'off'",
    ]


@pytest.mark.parametrize("tag, expected", [
    ("engine-service-v1.2.3", "1.2.3"), ("some-build", None), (None, None),
])
def test_the_engine_version_a_tag_names(tag, expected):
    assert engine_tag_version(tag) == (expected or ".".join(map(str, REQUIRED_ENGINE_VERSION)))


def test_no_other_start_gets_in_between_fenced_and_admission(root, steps):
    seen = []

    def start_while_copying() -> None:
        def other() -> None:
            try:
                with start_fence.pg_start(root, wait=False):
                    seen.append("started")
            except StartFencedError:
                seen.append("fenced")

        thread = threading.Thread(target=other)
        thread.start()
        thread.join(30)

    steps.hooks["copy"] = start_while_copying

    assert upgrade(root, steps).run().ok
    assert seen == ["fenced"]
