# SPDX-License-Identifier: AGPL-3.0-or-later
"""The 17 to 19 job's status file, its kept 19 copy after a rollback, what it cleans up, and the refusals and
failure reports of its commands (nexus-3rc7t.15, the first review round).

The record, the locks, the start fence, the quiesce, the cutover and the recovery pair are the real ones; the
programs and servers are :class:`tests.db._pg_major_job_fakes.FakeSteps`.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexus.daemon.service_registry import ServiceRegistry, StartFencedError
from nexus.db.pg_upgrade import cutover, job, start_fence, state, status
from nexus.db.pg_upgrade.state import MigrationStateError, Phase
from nexus.db.pg_upgrade.status import Observation, read_status
from tests.db._pg_major_job_fakes import FakeSteps, upgrade
from tests.db.test_pg_major_job import (  # noqa: F401 - root, steps and upgraded are fixtures
    archive,
    crash_in_cutover,
    fail,
    record,
    recorded_at,
    refused,
    root,
    steps,
    upgraded,
    version,
)


def published(root: Path) -> dict:
    return read_status(root)


@pytest.fixture
def phases(monkeypatch) -> list[str]:
    """Every phase the job publishes, in order; the file is still written."""
    seen: list[str] = []
    publish = Observation.publish

    def spy(self, phase, **kwargs):
        seen.append(phase)
        publish(self, phase, **kwargs)

    monkeypatch.setattr(Observation, "publish", spy)
    return seen


# -- the status file -------------------------------------------------------------


def test_a_run_publishes_every_phase_and_ends_complete(root, steps, phases):
    at: dict[str, str] = {}
    for step in ("stage", "take_manifest", "init_target", "copy", "validate", "smoke", "smoke_live_19"):
        steps.hooks[step] = lambda step=step: at.__setitem__(step, published(root)["phase"])

    assert upgrade(root, steps).run().ok

    assert phases == [
        "prechecks", "staging", "prechecks", "stopping", "manifest", "initdb", "check", "copy", "extensions",
        "analyze", "validating", "smoke", "swapping", "starting_service", "complete",
    ]
    assert at == {
        "stage": "staging", "take_manifest": "manifest", "init_target": "initdb", "copy": "copy",
        "validate": "validating", "smoke": "smoke", "smoke_live_19": "starting_service",
    }
    found = published(root)
    assert (found["state"], found["source_major"], found["target_major"]) == ("finished", 17, 19)
    assert "--finalize" in found["next_action"]


def test_the_job_replaces_the_record_a_below_17_upgrade_left(root, steps):
    old = Observation(root, 16, None)
    old.publish("moving", target=17)
    old.publish("complete")
    assert published(root)["phase"] == "complete"
    steps.refusals = (SimpleNamespace(check="engine_idle", reason="busy", remedy="wait"),)

    refused(upgrade(root, steps).run, "precheck")

    found = published(root)
    assert (found["phase"], found["source_major"], found["target_major"]) == ("refused", 17, 19)
    assert "Keep both roots" not in found["next_action"]


def _run_after(root: Path, steps: FakeSteps, hook: str) -> job.JobResult:
    steps.hooks[hook] = fail(f"{hook} broke")
    return upgrade(root, steps).run()


@pytest.mark.parametrize("hook, outcome", [("copy", "restored"), ("smoke_live_19", "followup_failed")])
def test_a_failed_run_publishes_how_it_ended(root, steps, hook, outcome):
    assert not _run_after(root, steps, hook).ok

    assert published(root)["phase"] == outcome


def test_check_only_publishes_checked_and_a_failed_check_refused(root, steps):
    assert upgrade(root, steps).run(check_only=True).ok
    assert published(root)["phase"] == "checked"

    steps.hooks["live_check"] = fail("not compatible")
    assert not upgrade(root, steps).run(check_only=True).ok
    assert published(root)["phase"] == "refused"


def test_rollback_and_finalize_publish_how_they_ended(root, upgraded, phases):
    assert upgrade(root, upgraded).rollback(discard_writes=True).ok
    assert phases[0] == "rollback" and phases[-1] == "restored" and "starting_service" in phases

    upgraded.hooks["smoke_live_17"] = fail("search failed")
    assert not upgrade(root, upgraded).rollback().ok
    assert published(root)["phase"] == "followup_failed"

    del upgraded.hooks["smoke_live_17"]
    assert upgrade(root, upgraded).run().ok
    admitted = record(root).admitted_at
    archive(upgraded, "after.dump", made=admitted + 60)
    assert upgrade(root, upgraded).finalize().ok
    assert published(root)["phase"] == "finalized"


def test_an_interrupted_run_is_published_as_interrupted(root, steps):
    steps.hooks["copy"] = fail("ctrl-c", KeyboardInterrupt)

    with pytest.raises(KeyboardInterrupt):
        upgrade(root, steps).run()

    found = published(root)
    assert (found["phase"], found["last_phase"]) == ("interrupted", "rollback")
    assert "--apply" in found["next_action"]


def test_an_unfinished_job_command_reads_as_unfinished_not_as_the_below_17_advice(tmp_path):
    obs = Observation(tmp_path, 17, 19)
    obs.publish("copy", now=100)

    found = read_status(tmp_path, now=1000)

    assert found["state"] == "stale" and "--rollback" in found["next_action"]
    assert "Keep both roots" not in found["next_action"]


# -- rebuilt indexes ---------------------------------------------------------------


def _repairs() -> SimpleNamespace:
    repair = SimpleNamespace(database="nexus", index="public.chunks_pkey", error="item order invariant violated")
    return SimpleNamespace(ok=True, failures=(), repaired=(repair,), probes=())


def test_a_rebuilt_index_is_reported_in_progress_and_in_the_result(root, steps):
    steps.verdict = _repairs()

    result = upgrade(root, steps).run()

    assert result.ok
    assert "public.chunks_pkey in nexus" in result.message and "REINDEX" in result.message
    assert any("public.chunks_pkey" in line and "item order invariant violated" in line for line in steps.said)


def test_a_run_that_resumes_after_the_swap_still_reports_the_rebuilt_index(root, steps, monkeypatch):
    steps.verdict = _repairs()
    crash_in_cutover(root, steps, monkeypatch, 3)

    result = upgrade(root, steps).run()

    assert result.ok and "public.chunks_pkey in nexus" in result.message


# -- a resumed swap that fails -------------------------------------------------------


def test_a_resumed_swap_that_rolls_back_and_fails_its_check_reports_both(root, steps, monkeypatch):
    crash_in_cutover(root, steps, monkeypatch, 3)
    real = cutover.replace_with_retry
    calls: list[Path] = []

    def rename(src, dst, **kwargs):
        calls.append(src)
        if len(calls) == 1:
            raise OSError("the rename failed")
        real(src, dst, **kwargs)

    monkeypatch.setattr(cutover, "replace_with_retry", rename)
    steps.hooks["smoke_live_17"] = fail("17 search failed")

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back")
    assert "the rename failed" in result.message and "17 search failed" in result.message
    assert version(root / "postgres") == "17"
    assert published(root)["phase"] == "followup_failed"


def test_a_resumed_swap_that_rolls_back_says_the_copy_is_kept(root, steps, monkeypatch):
    crash_in_cutover(root, steps, monkeypatch, 1)
    real = cutover.replace_with_retry
    calls: list[Path] = []

    def rename(src, dst, **kwargs):
        calls.append(src)
        if len(calls) == 1:
            raise OSError("the rename failed")
        real(src, dst, **kwargs)

    monkeypatch.setattr(cutover, "replace_with_retry", rename)

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back")
    assert version(root / "postgres.next") == "19"
    assert f"kept at {root / 'postgres.next'}" in result.message
    assert "discarded" not in result.message
    assert "smoke_live_17" in steps.names()


def test_a_copy_that_could_not_be_removed_is_not_called_discarded(root, steps, monkeypatch):
    def refuse(self, *paths):
        raise OSError("permission denied")

    def copy_fails() -> None:
        monkeypatch.setattr(job.UpgradeJob, "_discard", refuse)  # only from here on
        raise RuntimeError("the copy failed")

    steps.hooks["copy"] = copy_fails

    result = upgrade(root, steps).run()

    assert not result.ok and "discarded" not in result.message
    assert f"kept at {root / 'postgres.next'}" in result.message


def test_a_service_that_stays_down_after_a_failure_is_named(root, steps):
    steps.hooks["copy"] = fail("the copy failed")
    steps.hooks["start_service"] = fail("the port is taken")

    result = upgrade(root, steps).run()

    assert not result.ok
    assert "the port is taken" in result.message
    assert "stayed down" in result.message and "nx daemon service start" in result.message
    found = published(root)
    assert found["phase"] == "followup_failed"
    assert "PostgreSQL 17 is in place" not in found["next_action"]


# -- the copy a rollback leaves -------------------------------------------------------


@pytest.fixture
def kept(root, upgraded) -> Path:
    """A rolled-back upgrade: the 19 copy and the staged 19 tree are beside the 17 ones."""
    assert upgrade(root, upgraded).rollback(discard_writes=True).ok
    (root / "postgres.next/written-on-19").write_text("x" * 4096)
    assert (root / "pg-bundle.next").is_dir()
    upgraded.events.clear()
    return root / "postgres.next/written-on-19"


@pytest.mark.parametrize("check_only", [False, True])
def test_a_refused_run_keeps_the_copy_and_the_staged_tree(root, upgraded, kept, check_only):
    upgraded.refusals = (SimpleNamespace(check="engine_idle", reason="busy", remedy="wait"),)

    refused(lambda: upgrade(root, upgraded).run(check_only=check_only), "precheck")

    assert kept.is_file() and (root / "pg-bundle.next").is_dir()
    assert "discard_staged" not in upgraded.names()


def test_the_copy_is_removed_only_after_the_prechecks_pass(root, upgraded, kept):
    there: list[bool] = []
    upgraded.hooks["prechecks"] = lambda: there.append(kept.is_file())
    upgraded.hooks["source_facts"] = lambda: there.append(kept.is_file())

    assert upgrade(root, upgraded).run().phase == "retained"

    assert there == [True, True]
    assert not (root / "postgres/written-on-19").exists()  # the new copy, not the kept one, was swapped in


def test_the_copy_stays_until_the_service_and_17_have_stopped(root, upgraded, kept):
    there: dict[str, bool] = {}
    for step in ("stop_service", "stop_pg", "init_target"):
        upgraded.hooks[step] = lambda step=step: there.__setitem__(step, kept.parent.exists())
    upgraded.service = True

    assert upgrade(root, upgraded).run().phase == "retained"

    assert there == {"stop_service": True, "stop_pg": True, "init_target": False}


@pytest.mark.parametrize("staged", ["19", "other bytes"])
def test_a_service_that_will_not_stop_keeps_the_copy_and_the_staged_tree(root, upgraded, kept, staged):
    (root / "pg-bundle.next/binary").write_text(staged)
    upgraded.service = True
    upgraded.stop_outcome = SimpleNamespace(pids=(7,), refused=(), stubborn=(7,), unsignalled=())

    refused(upgrade(root, upgraded).run, "busy")

    assert kept.is_file()
    assert (root / "pg-bundle.next/binary").read_text() == staged
    assert not (root / "pg-bundle.next.replaced").exists()
    assert record(root).phase is Phase.ROLLED_BACK


def test_a_fence_that_cannot_be_recorded_keeps_the_copy_and_the_staged_tree(root, upgraded, kept, monkeypatch):
    (root / "pg-bundle.next/binary").write_text("other bytes")
    advance = state.advance

    def broken(config_dir, phase, **kwargs):
        if phase is Phase.FENCED:
            raise OSError("disk full")
        return advance(config_dir, phase, **kwargs)

    monkeypatch.setattr(state, "advance", broken)

    refused(upgrade(root, upgraded).run, "error")

    assert kept.is_file()
    assert (root / "pg-bundle.next/binary").read_text() == "other bytes"
    assert not (root / "pg-bundle.next.replaced").exists()

    monkeypatch.setattr(state, "advance", advance)
    assert upgrade(root, upgraded).run().phase == "retained"  # from the record the refusal left at planned


@pytest.mark.parametrize("staged, left", [("19", True), ("other bytes", False)])
def test_a_copy_that_fails_discards_only_what_this_run_made(root, upgraded, kept, staged, left):
    (root / "pg-bundle.next/binary").write_text(staged)
    upgraded.hooks["copy"] = fail("the copy failed")

    assert not upgrade(root, upgraded).run().ok

    assert not (root / "postgres.next").exists()  # the kept copy went with the run past every refusal
    assert (root / "pg-bundle.next").exists() is left  # a tree this run unpacked goes, one it found stays
    assert not (root / "pg-bundle.next.replaced").exists()


def test_a_dead_run_that_had_not_copied_keeps_the_copy(root, upgraded, kept):
    with ServiceRegistry(dir=root, tier="storage_service").try_hold_spawn_lock():
        state.begin(
            root, system_identifier="123", source_major=17, target_major=19, data_path=root / "postgres",
            tree_path=root / "pg-bundle", data_checksums=True, source_tree_digest="a" * 64,
            source_vector_version="0.8.7",
        )
        state.advance(root, Phase.FENCED)

    start_fence.refuse_if_fenced(root)

    assert record(root).phase is Phase.ROLLED_BACK
    assert kept.is_file()


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root reads any directory")
def test_status_answers_when_the_kept_copy_cannot_be_measured(root, upgraded, kept, monkeypatch):
    locked = kept.parent / "base"
    locked.mkdir()
    if sys.platform == "win32":
        # Windows chmod only controls read-only. Model an ACL refusal at the tree read.
        measure = job.prechecks.tree_bytes

        def read(path):
            if path == kept.parent:
                raise PermissionError(13, "access denied", str(locked))
            return measure(path)

        monkeypatch.setattr(job.prechecks, "tree_bytes", read)
        found = upgrade(root, upgraded).status()
    else:
        locked.chmod(0)
        try:
            found = upgrade(root, upgraded).status()
        finally:
            locked.chmod(0o700)

    assert (found.phase, found.reclaimable_bytes) == ("rolled_back", 0)
    assert "cannot be read" in found.reason


def test_rollback_reports_its_progress(root, upgraded, monkeypatch):
    monkeypatch.setattr(job, "LocalSteps", lambda _root, _say: upgraded)
    said: list[str] = []

    assert job.rollback(root, discard_writes=True, progress=said.append).ok

    assert "putting PostgreSQL 17 back in place" in said


def test_finalize_reports_its_progress(root, upgraded, monkeypatch):
    monkeypatch.setattr(job, "LocalSteps", lambda _root, _say: upgraded)
    backup = archive(upgraded, "after.dump", made=record(root).admitted_at + 60)
    said: list[str] = []

    assert job.finalize(root, backup=backup, progress=said.append).ok

    assert said == [
        f"restoring {backup} into a scratch cluster to check it",
        "the backup restores; removing the PostgreSQL 17 copy",
    ]


def test_a_check_only_refusal_keeps_a_tree_that_was_already_staged(root, steps):
    (root / "pg-bundle.next").mkdir()
    (root / "pg-bundle.next/binary").write_text("19")
    steps.refusals = (SimpleNamespace(check="engine_idle", reason="busy", remedy="wait"),)

    refused(lambda: upgrade(root, steps).run(check_only=True), "precheck")

    assert (root / "pg-bundle.next/binary").is_file()


def test_plan_and_status_report_the_copy_as_reclaimable(root, upgraded, kept):
    plan = upgrade(root, upgraded).plan()
    found = upgrade(root, upgraded).status()

    assert plan.sizes.reclaimable_bytes >= 4096 and found.reclaimable_bytes == plan.sizes.reclaimable_bytes
    where = str(root / "postgres.next")
    assert where in plan.next_action and "--apply" in plan.next_action
    assert where in found.reason


def test_nothing_is_reclaimable_without_a_leftover(root, upgraded):
    assert upgrade(root, upgraded).plan().sizes.reclaimable_bytes == 0
    assert upgrade(root, upgraded).status().reclaimable_bytes == 0


# -- what a failed or killed command leaves --------------------------------------------


@pytest.mark.parametrize("step", ["take_manifest", "tablespaces"])
def test_a_17_this_run_started_is_stopped_when_it_fails_before_the_drain(root, steps, step):
    steps.running.clear()
    steps.service = False
    steps.hooks[step] = fail(f"{step} broke")

    assert not upgrade(root, steps).run().ok

    assert steps.data() not in steps.running


def test_a_17_this_run_started_is_stopped_when_the_fence_cannot_be_recorded(root, steps, monkeypatch):
    steps.running.clear()
    steps.service = False
    advance = state.advance

    def broken(config_dir, phase, **kwargs):
        if phase is Phase.FENCED:
            raise OSError("disk full")
        return advance(config_dir, phase, **kwargs)

    monkeypatch.setattr(state, "advance", broken)

    refused(upgrade(root, steps).run, "error")

    assert steps.data() not in steps.running


def test_a_17_this_run_started_is_stopped_when_the_service_will_not_stop(root, steps):
    steps.running.clear()
    steps.stop_outcome = SimpleNamespace(
        pids=(1,), refused=(SimpleNamespace(pid=1, target_session=None, own_session=None),), stubborn=(),
        unsignalled=(),
    )

    refused(upgrade(root, steps).run, "busy")

    assert steps.data() not in steps.running


@pytest.fixture
def leftover_process(root) -> Iterator[subprocess.Popen]:
    """A program a killed command left running, in the job's process record."""
    cwd = root / "work"
    cwd.mkdir()
    proc = subprocess.Popen(  # noqa: S603 - this interpreter
        [getattr(sys, "_base_executable", sys.executable), "-c", "import time; time.sleep(120)"], cwd=cwd, start_new_session=True,
    )
    try:
        start_fence.record_job_process(root, proc.pid, cwd)
        yield proc
    finally:
        proc.kill()
        proc.wait(30)


@pytest.mark.parametrize("check_only", [False, True])
def test_a_killed_commands_program_is_stopped_not_just_forgotten(
    root, steps, leftover_process, check_only, monkeypatch,
):
    if sys.platform == "win32":
        # A live PID outside the dead command's job cannot safely be signalled.
        monkeypatch.setattr(start_fence, "_STOP_GRACE_S", 0)
        message = refused(lambda: upgrade(root, steps).run(check_only=check_only), "check" if check_only else "error")
        assert str(leftover_process.pid) in message
        assert leftover_process.poll() is None and start_fence.job_processes_path(root).exists()
        assert steps.sweeps == 0
        leftover_process.kill()
        leftover_process.wait(30)

    assert upgrade(root, steps).run(check_only=check_only).ok

    deadline = time.monotonic() + 30
    while leftover_process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert leftover_process.poll() is not None
    assert not start_fence.job_processes_path(root).exists()
    assert steps.sweeps == 1


def test_the_copys_server_is_stopped_before_its_directory_goes(root, steps):
    target = root / "postgres.next"

    def left_running() -> None:
        steps.running.add(target)
        raise RuntimeError("the copy failed")

    steps.hooks["copy"] = left_running
    stops: list[tuple[bool, bool]] = []
    steps.hooks["stop_server"] = lambda: stops.append((target in steps.running, target.is_dir()))

    assert not upgrade(root, steps).run().ok

    assert target not in steps.running and not target.exists()
    assert (True, True) in stops


# -- finalize -------------------------------------------------------------------------


def _manifest(steps: FakeSteps) -> Path:
    steps.job_dir.mkdir(parents=True, exist_ok=True)
    path = steps.job_dir / "source-manifest.json"
    path.write_text('{"embeddings": []}')
    return path


def test_finalize_removes_the_source_manifest(root, upgraded):
    manifest = _manifest(upgraded)
    archive(upgraded, "after.dump", made=record(root).admitted_at + 60)

    assert upgrade(root, upgraded).finalize().ok

    assert not manifest.exists()
    manifest.write_text("{}")  # a command killed between the removal of the 17 copy and this one
    assert upgrade(root, upgraded).finalize().ok
    assert not manifest.exists()


def test_a_retained_copy_that_is_not_complete_is_not_ready_to_finalize(root, upgraded):
    archive(upgraded, "after.dump", made=record(root).admitted_at + 60)
    assert upgrade(root, upgraded).status().finalize_ready
    (root / "pg-bundle.pg17/binary").unlink()
    (root / "pg-bundle.pg17").rmdir()

    found = upgrade(root, upgraded).status()

    assert not found.finalize_ready and "not complete" in found.reason
    assert "not complete" in upgrade(root, upgraded).plan().next_action
    refused(lambda: upgrade(root, upgraded).finalize(), "finalize")


# -- refusal codes ---------------------------------------------------------------------


def test_a_17_that_will_not_start_refuses(root, steps):
    steps.running.clear()
    steps.hooks["start_source"] = fail("could not bind the port")

    assert "could not bind" in refused(upgrade(root, steps).run, "source_start")


@pytest.mark.parametrize("command", ["run", "rollback"])
def test_a_dead_run_that_cannot_be_abandoned_refuses_as_fenced(root, steps, monkeypatch, command):
    recorded_at(root, Phase.COPIED)

    def fenced(_config_dir):
        raise StartFencedError("an unfinished upgrade")

    monkeypatch.setattr(start_fence, "refuse_if_fenced", fenced)

    refused(getattr(upgrade(root, steps), command), "fenced")


def test_an_earlier_run_that_is_not_cleared_refuses_as_busy(root, steps, monkeypatch):
    recorded_at(root, Phase.COPIED)
    monkeypatch.setattr(start_fence, "refuse_if_fenced", lambda _config_dir: None)

    assert "not cleared" in refused(upgrade(root, steps).run, "busy")

    assert steps.data() in steps.running


def test_a_plan_that_cannot_read_the_install_refuses(root, steps):
    steps.hooks["plan_checks"] = fail("invalid literal for int()", ValueError)

    refused(upgrade(root, steps).plan, "unreadable")


@pytest.mark.parametrize("step, code", [("stage", "staging"), ("source_facts", "error")])
def test_a_failure_before_anything_is_stopped_is_a_refusal(root, steps, step, code):
    steps.hooks[step] = fail(f"{step} broke", OSError)

    refused(upgrade(root, steps).run, code)


def test_a_check_only_failure_before_the_check_is_a_refusal(root, steps):
    steps.hooks["prechecks"] = fail("cannot look")

    refused(lambda: upgrade(root, steps).run(check_only=True), "check")


def test_check_only_on_a_halt_says_halt(root, steps):
    recorded_at(root, Phase.COPIED)
    (root / "postgres/PG_VERSION").write_text("16")

    refused(lambda: upgrade(root, steps).run(check_only=True), "halt")


def test_finalize_of_a_halted_upgrade_says_halt(root, upgraded):
    (root / "postgres/PG_VERSION").write_text("16")

    refused(lambda: upgrade(root, upgraded).finalize(), "halt")


@pytest.mark.parametrize("error", [MigrationStateError("bad record"), OSError("cannot remove")])
def test_a_finalize_that_cannot_finish_is_a_finalize_refusal(root, upgraded, monkeypatch, error):
    archive(upgraded, "after.dump", made=record(root).admitted_at + 60)

    def broken(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(cutover, "finalize", broken)

    refused(lambda: upgrade(root, upgraded).finalize(), "finalize")


def test_finalize_refuses_while_a_server_runs_on_the_17_copy(root, upgraded):
    archive(upgraded, "after.dump", made=record(root).admitted_at + 60)
    retained = root / "postgres.pg17"
    proc = subprocess.Popen(  # noqa: S603 - this interpreter, standing for a server
        [getattr(sys, "_base_executable", sys.executable), "-c", "import time; time.sleep(120)"], cwd=retained,
    )
    try:
        (retained / "postmaster.pid").write_text(f"{proc.pid}\n")

        message = refused(lambda: upgrade(root, upgraded).finalize(), "finalize")
    finally:
        proc.kill()
        proc.wait(30)

    assert str(proc.pid) in message and retained.is_dir()


def test_a_rollback_that_cannot_finish_says_so(root, upgraded, monkeypatch):
    def broken(*_args, **_kwargs):
        raise OSError("the rename failed")

    monkeypatch.setattr(cutover, "rollback", broken)

    result = upgrade(root, upgraded).rollback(discard_writes=True)

    assert not result.ok and "the rollback stopped" in result.message and "--rollback" in result.message
    assert published(root)["phase"] == "rollback_incomplete"


def test_the_job_names_every_phase_it_publishes_in_the_status_module(root, steps, phases):
    """A phase the reader does not know turns the whole status into ``unknown``."""
    assert upgrade(root, steps).run().ok

    assert set(phases) <= status._PHASES | status._DONE  # noqa: SLF001
