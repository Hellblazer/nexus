# SPDX-License-Identifier: AGPL-3.0-or-later
"""Explicit, restartable disposal only of the PG19 copy a completed rollback kept."""
from __future__ import annotations

import os
import sys

import pytest

from nexus.db.pg_upgrade import discard_kept, job, source_check, start_fence, state
from tests.db._pg_major_job_fakes import upgrade
from tests.db.test_pg_major_job import Crash, record, root, steps, upgraded  # noqa: F401


def yes(items):
    assert items
    return True


@pytest.fixture
def rolled(root, upgraded, monkeypatch):
    command = upgrade(root, upgraded)
    assert command.rollback(discard_writes=True).ok
    upgraded.running.clear()
    upgraded.service = False
    monkeypatch.setattr(upgraded, "service_running", lambda: upgraded.service, raising=False)
    monkeypatch.setattr(source_check, "verify_stopped_source", lambda r: None)
    return command


def targets(root):
    return root / "postgres.next", root / "pg-bundle.next", root / "service/pg19-pending"


def test_preview_consent_retry_and_next_upgrade(root, rolled):
    before = record(root)
    original = {p: p.read_bytes() for slot in (root / "postgres", root / "pg-bundle", root / "service")
                for p in slot.iterdir() if p.is_file()}
    seen = []
    with pytest.raises(job.PgUpgradeRefused, match="cancelled"):
        rolled.discard_kept(confirm=seen.extend)
    assert tuple(p for p, size in seen if size > 0) == targets(root)
    assert all(p.exists() for p in targets(root))
    assert rolled.discard_kept(confirm=yes).ok
    assert not any(p.exists() for p in targets(root))
    assert record(root) == before
    assert all(p.read_bytes() == data for p, data in original.items())
    assert rolled.discard_kept(confirm=lambda _: pytest.fail("already gone")).ok
    assert rolled.status().reclaimable_bytes == 0
    assert rolled.run().ok


def test_missing_or_retained_record_is_never_eligible(root, steps):
    command = upgrade(root, steps)
    for _ in range(2):
        with pytest.raises(job.PgUpgradeRefused, match="rolled_back"):
            command.discard_kept(confirm=lambda _: pytest.fail("must not offer"))
        if not state.read_state(root):
            assert command.run().ok
    assert (root / "postgres.pg17/PG_VERSION").read_text().strip() == "17"


@pytest.mark.parametrize("problem", ["service", "source", "target", "wrong_id", "wrong_data", "tree",
                                     "archive", "unexpected", "source_changed", "wrong_path", "receipt"])
def test_checks_every_target_before_prompt(root, rolled, monkeypatch, problem):
    data, tree, pending = targets(root)
    match problem:
        case "service":
            rolled.steps.service = True
        case "source":
            rolled.steps.running.add(root / "postgres")
        case "target":
            monkeypatch.setattr(start_fence, "live_server", lambda path: 41 if path == data else None)
        case "wrong_id":
            monkeypatch.setattr(source_check, "target_identifier", lambda *_: "999")
        case "wrong_data":
            (data / "PG_VERSION").write_text("17")
        case "tree":
            (tree / ".nx_bundle_extracted").write_text("other")
        case "archive":
            next(pending.glob("*.txz")).write_bytes(b"other")
        case "unexpected":
            (pending / "user-data").write_bytes(b"keep")
        case "source_changed":
            def changed(r):
                raise state.MigrationStateError("replaced")
            monkeypatch.setattr(source_check, "verify_stopped_source", changed)
        case "wrong_path":
            monkeypatch.setattr(rolled.steps, "data", lambda: root / "another")
        case "receipt":
            (pending / "nexus-pg.meta.json").write_text("{}")
    with pytest.raises(job.PgUpgradeRefused):
        rolled.discard_kept(confirm=lambda _: pytest.fail("must not offer"))
    assert all(p.is_dir() for p in targets(root))


def test_recheck_after_consent(root, rolled):
    def change(items):
        (root / "postgres.next/PG_VERSION").write_text("17")
        return True

    with pytest.raises(job.PgUpgradeRefused):
        rolled.discard_kept(confirm=change)
    assert all(p.is_dir() for p in targets(root))


@pytest.mark.parametrize("after", [0, 1, 2])
def test_interrupted_removal_is_retryable(root, rolled, monkeypatch, after):
    real = discard_kept._remove
    done = []

    def interrupt(path, approved):
        if len(done) == after:
            next(p for p in path.iterdir() if p.is_file()).unlink()
            raise Crash
        real(path, approved)
        done.append(path)

    with monkeypatch.context() as patch:
        patch.setattr(discard_kept, "_remove", interrupt)
        with pytest.raises(Crash):
            rolled.discard_kept(confirm=yes)
    with pytest.raises(job.PgUpgradeRefused, match="discard-kept"):
        rolled.run()
    with pytest.raises(job.PgUpgradeRefused, match="discard-kept"):
        rolled.run(check_only=True)
    assert rolled.discard_kept(confirm=yes).ok
    assert not any(p.exists() for p in targets(root))
    assert (root / "postgres/PG_VERSION").read_text().strip() == "17"


def test_rejects_live_service_that_restarts_during_confirmation(root, rolled):
    def restart(items):
        rolled.steps.service = True
        return True

    with pytest.raises(job.PgUpgradeRefused, match="stop the service"):
        rolled.discard_kept(confirm=restart)
    assert all(p.is_dir() for p in targets(root))


def test_refuses_files_added_after_preview(root, rolled):
    def add(items):
        (root / "postgres.next/another").write_text("keep me")
        return True

    with pytest.raises(job.PgUpgradeRefused, match="changed"):
        rolled.discard_kept(confirm=add)
    assert (root / "postgres.next/another").read_text() == "keep me"


def test_never_treats_truthy_strings_as_explicit_consent(root, rolled):
    with pytest.raises(job.PgUpgradeRefused, match="cancelled"):
        rolled.discard_kept(confirm=lambda _: "no")
    assert all(p.is_dir() for p in targets(root))


@pytest.mark.skipif(sys.platform == "win32", reason="creating a filesystem symlink requires Windows privileges")
@pytest.mark.parametrize("nested", [True, False])
def test_refuse_symlink_to_live_data(root, rolled, nested):
    link = root / "postgres.next"
    if nested:
        link /= "external"
    else:
        link.rename(root / "away")
    link.symlink_to(root / "postgres", target_is_directory=True)
    with pytest.raises(job.PgUpgradeRefused, match="unsafe cleanup path"):
        rolled.discard_kept(confirm=lambda _: pytest.fail("must not offer a link"))
    assert link.is_symlink() and (link / "PG_VERSION").read_text().strip() == "17"


@pytest.mark.parametrize("change", ["new file", "modified file", "bad receipt", "changed record"])
def test_resume_never_removes_unapproved_content(root, rolled, change, monkeypatch):
    def interrupt(path, approved):
        raise OSError("test interruption")

    with monkeypatch.context() as patch:
        patch.setattr(discard_kept, "_remove", interrupt)
        with pytest.raises(job.PgUpgradeRefused, match="Retry --discard-kept"):
            rolled.discard_kept(confirm=yes)
    data, tree, pending = targets(root)
    match change:
        case "new file":
            (data / "new").write_text("unexpected")
        case "modified file":
            (tree / "binary").write_text("changed")
        case "bad receipt":
            (root / "service/pg19-discard.json").write_text("{}")
        case "changed record":
            path = state.state_path(root)
            path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(job.PgUpgradeRefused):
        rolled.discard_kept(confirm=lambda _: pytest.fail("must refuse before confirmation"))
    assert all(p.is_dir() for p in (data, tree, pending))


def test_resume_after_last_directory_is_gone(root, rolled, monkeypatch):
    remove = discard_kept._remove

    def interrupt(path, approved):
        remove(path, approved)
        if path.name == "pg19-pending":
            raise Crash

    with monkeypatch.context() as patch:
        patch.setattr(discard_kept, "_remove", interrupt)
        with pytest.raises(Crash):
            rolled.discard_kept(confirm=yes)
    assert rolled.discard_kept(confirm=lambda _: pytest.fail("no files left")).ok
    assert not discard_kept.interrupted(root)


@pytest.mark.skipif(sys.platform == "win32", reason="native Windows bundles do not ship POSIX library links")
@pytest.mark.parametrize("outside", [True, False])
def test_only_links_internal_to_the_bundle_are_allowed(root, rolled, outside):
    tree = root / "pg-bundle.next"
    link = tree / "library"
    link.symlink_to("../pg-bundle/binary" if outside else "binary")
    if outside:
        with pytest.raises(job.PgUpgradeRefused, match="link"):
            rolled.discard_kept(confirm=yes)
        assert link.is_symlink()
    else:
        assert rolled.discard_kept(confirm=yes).ok
        assert not tree.exists()
    assert (root / "pg-bundle/binary").read_text() == "17"


@pytest.mark.parametrize("when", ["confirm", "remove", "retry"])
def test_rewrite_with_same_size_and_mtime_is_not_approved(root, rolled, monkeypatch, when):
    victim = root / "postgres.next/committed"
    victim.write_bytes(b"one")
    info = victim.stat()

    def change():
        victim.write_bytes(b"two")
        os.utime(victim, ns=(info.st_atime_ns, info.st_mtime_ns))

    def confirm(items):
        if when == "confirm":
            change()
        return True

    remove = discard_kept._remove

    def intervene(path, *args, **kwargs):
        if when == "retry":
            raise Crash
        if when == "remove":
            change()
        remove(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(discard_kept, "_remove", intervene)
        with pytest.raises(Crash if when == "retry" else job.PgUpgradeRefused):
            rolled.discard_kept(confirm=confirm)
    if when == "retry":
        change()
        with pytest.raises(job.PgUpgradeRefused):
            rolled.discard_kept(confirm=yes)
    assert victim.read_bytes() == b"two"


def test_file_added_during_removal_is_preserved(root, rolled, monkeypatch):
    remove = discard_kept._remove
    added = root / "postgres.next/new"

    def intervene(path, *args, **kwargs):
        if path == added.parent:
            added.write_text("keep")
        remove(path, *args, **kwargs)

    monkeypatch.setattr(discard_kept, "_remove", intervene)
    with pytest.raises(job.PgUpgradeRefused):
        rolled.discard_kept(confirm=yes)
    assert added.read_text() == "keep"
    assert discard_kept.interrupted(root)


@pytest.mark.skipif(sys.platform == "win32", reason="creating a filesystem symlink requires Windows privileges")
@pytest.mark.parametrize("name", ["pg_wal", "pg_tblspc/42", "base"])
def test_refuses_active_pg17_storage_in_kept_cluster(root, rolled, name):
    data = root / "postgres.next/store"
    data.mkdir()
    (data / "important").write_text("active")
    (root / "postgres" / name).symlink_to(data, target_is_directory=True)
    with pytest.raises(job.PgUpgradeRefused):
        rolled.discard_kept(confirm=lambda _: pytest.fail("active storage must not be offered"))
    assert (data / "important").read_text() == "active"


def test_staged_postmaster_appearing_just_before_removal_stops_cleanup(root, rolled, monkeypatch):
    original = discard_kept._remove
    data = root / "postgres.next"

    def start(path, approved):
        (data / "postmaster.pid").write_text("123456\n")
        monkeypatch.setattr(start_fence, "live_server", lambda p: 123456 if p == data else None)
        original(path, approved)

    monkeypatch.setattr(discard_kept, "_remove", start)
    with pytest.raises(job.PgUpgradeRefused):
        rolled.discard_kept(confirm=yes)
    assert (data / "PG_VERSION").read_text().strip() == "19"


def test_discard_cannot_compete_with_an_upgrade(root, rolled):
    with rolled._job_lock(), pytest.raises(job.PgUpgradeRefused, match="busy"):
        rolled.discard_kept(confirm=lambda _: pytest.fail("a job already owns the lock"))
    assert all(p.is_dir() for p in targets(root))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX component traversal through a symlink")
def test_wal_path_traversing_a_cleanup_directory_is_not_removed(root, rolled):
    wal = root / "wal17"
    wal.mkdir()
    (wal / "segment").write_text("active")
    link = root / "postgres/pg_wal"
    link.symlink_to("../postgres.next/../wal17", target_is_directory=True)
    assert link.resolve(strict=True) == wal.resolve()
    with pytest.raises(job.PgUpgradeRefused, match="link"):
        rolled.discard_kept(confirm=yes)
    assert (link / "segment").read_text() == "active"
    assert all(p.is_dir() for p in targets(root))
