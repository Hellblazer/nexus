# SPDX-License-Identifier: AGPL-3.0-or-later
"""Crash recovery for the PostgreSQL 17 to 19 recovery pair (nexus-3rc7t.16)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from nexus.daemon.binary_install import pg_bundle_asset_name
from nexus.db.pg_upgrade import recovery_pair, state


@dataclass(frozen=True)
class PairWorld:
    config: Path
    record: state.MigrationState
    source_archive: bytes
    target_archive: bytes
    source_receipt: bytes
    target_receipt: bytes

    @property
    def active(self) -> Path:
        return self.config / "service"

    @property
    def pending(self) -> Path:
        return self.active / "pg19-pending"

    @property
    def retained(self) -> Path:
        return self.active / "pg17-retained"

    def archive(self, directory: Path) -> Path:
        return directory / pg_bundle_asset_name()

    def receipt(self, directory: Path) -> Path:
        return directory / "nexus-pg.meta.json"

    def pairs(self) -> dict[Path, bytes]:
        return {
            file: file.read_bytes()
            for parent in (self.active, self.pending, self.retained)
            for file in (self.archive(parent), self.receipt(parent))
            if file.is_file()
        }

    def expected(self, *, forward: bool) -> dict[Path, bytes]:
        source = self.retained if forward else self.active
        target = self.active if forward else self.pending
        return {
            self.archive(source): self.source_archive,
            self.receipt(source): self.source_receipt,
            self.archive(target): self.target_archive,
            self.receipt(target): self.target_receipt,
        }


@pytest.fixture
def world(tmp_path: Path) -> PairWorld:
    source_archive = b"recovery archive 17"
    target_archive = b"recovery archive 19"
    source_digest = hashlib.sha256(source_archive).hexdigest()
    target_digest = hashlib.sha256(target_archive).hexdigest()

    def receipt(digest: str, *, major: int) -> bytes:
        return json.dumps({"asset": pg_bundle_asset_name(), "sha256": digest, "pg_major": major}).encode()

    record = state.MigrationState(
        phase=state.Phase.SWAPPED,
        system_identifier="7412345678901234567",
        source_major=17,
        target_major=19,
        source_tree_digest=source_digest,
        data_path=tmp_path / "postgres",
        tree_path=tmp_path / "pg-bundle",
        data_checksums=False,
        target_archive_digest=target_digest,
    )
    world = PairWorld(
        tmp_path, record, source_archive, target_archive, receipt(source_digest, major=17),
        receipt(target_digest, major=19),
    )
    world.pending.mkdir(parents=True)
    for file, data in world.expected(forward=False).items():
        file.write_bytes(data)
    return world


def test_pair_moves_and_restores_original_bytes(world: PairWorld) -> None:
    recovery_pair.preflight_pair(world.config, world.record)
    assert not world.retained.exists()
    for forward in (True, True, False, False, True):
        recovery_pair.move_pair(world.config, world.record, forward=forward)
        assert world.pairs() == world.expected(forward=forward)


class Interrupted(RuntimeError):
    pass


@pytest.mark.parametrize("step", range(1, 5))
@pytest.mark.parametrize("timing", ["before", "after"])
@pytest.mark.parametrize(
    ("initial_direction", "resumed_direction"),
    [(True, True), (True, False), (False, False)],
    ids=["resume-promotion", "reverse-promotion", "resume-rollback"],
)
def test_resume_each_interrupted_file_rename(
    world: PairWorld,
    monkeypatch: pytest.MonkeyPatch,
    step: int,
    timing: str,
    initial_direction: bool,
    resumed_direction: bool,
) -> None:
    if not initial_direction:
        recovery_pair.move_pair(world.config, world.record, forward=True)
    calls = 0
    rename = recovery_pair.replace_with_retry

    def interrupt(src: Path, dst: Path) -> None:
        nonlocal calls
        calls += 1
        if calls == step and timing == "before":
            raise Interrupted
        rename(src, dst)
        if calls == step and timing == "after":
            raise Interrupted

    with monkeypatch.context() as m:
        m.setattr(recovery_pair, "replace_with_retry", interrupt)
        with pytest.raises(Interrupted):
            recovery_pair.move_pair(world.config, world.record, forward=initial_direction)
    assert calls == step
    recovery_pair.move_pair(world.config, world.record, forward=resumed_direction)
    assert world.pairs() == world.expected(forward=resumed_direction)


@pytest.mark.parametrize("damage", ["archive", "receipt", "asset", "duplicate", "missing", "impossible-order"])
def test_mismatched_or_unexplained_pairs_refuse_without_mutation(world: PairWorld, damage: str) -> None:
    if damage == "archive":
        world.archive(world.pending).write_bytes(b"corrupt archive")
    elif damage == "receipt":
        world.receipt(world.active).write_bytes(world.target_receipt)
    elif damage == "asset":
        receipt = json.loads(world.target_receipt)
        receipt["asset"] = "../other.txz"
        world.receipt(world.pending).write_text(json.dumps(receipt), encoding="utf-8")
    elif damage == "missing":
        world.receipt(world.pending).unlink()
    else:
        world.retained.mkdir()
        if damage == "duplicate":
            world.archive(world.retained).write_bytes(world.source_archive)
        else:
            world.receipt(world.active).rename(world.receipt(world.retained))

    before = world.pairs()
    for operation in (
        lambda: recovery_pair.preflight_pair(world.config, world.record),
        lambda: recovery_pair.move_pair(world.config, world.record, forward=True),
        lambda: recovery_pair.move_pair(world.config, world.record, forward=False),
    ):
        with pytest.raises(state.MigrationStateError, match="recovery"):
            operation()
        assert world.pairs() == before


@pytest.mark.parametrize("slot", ["directory", "dangling-file", "existing-file"])
def test_symlink_slots_are_refused(world: PairWorld, tmp_path: Path, slot: str) -> None:
    if sys.platform == "win32":
        pytest.skip("Creating symlinks requires a Windows privilege")
    outside = tmp_path / "outside"
    outside.mkdir()
    if slot == "directory":
        world.retained.symlink_to(outside, target_is_directory=True)
        link = world.retained
    else:
        link = world.archive(world.pending)
        target = outside / "archive"
        link.unlink()
        if slot == "existing-file":
            target.write_bytes(world.target_archive)
        link.symlink_to(target)
    with pytest.raises(state.MigrationStateError, match="recovery"):
        recovery_pair.move_pair(world.config, world.record, forward=True)
    assert link.is_symlink()
    assert world.archive(world.active).read_bytes() == world.source_archive


def test_invalid_digests_are_refused(world: PairWorld) -> None:
    for target in (None, "invalid", world.record.source_tree_digest):
        record = replace(world.record, target_archive_digest=target)
        with pytest.raises(state.MigrationStateError, match="recovery"):
            recovery_pair.preflight_pair(world.config, record)
        assert world.pairs() == world.expected(forward=False)


def test_each_rename_is_flushed_in_both_parents(world: PairWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[tuple[str, Path]] = []
    original_sync = recovery_pair.fsync_dir

    def track_rename(src: Path, dst: Path) -> None:
        os.replace(src, dst)
        events.extend((("source", src.parent), ("destination", dst.parent)))

    def track_sync(path: Path) -> None:
        events.append(("sync", path))
        original_sync(path)

    monkeypatch.setattr(recovery_pair, "replace_with_retry", track_rename)
    monkeypatch.setattr(recovery_pair, "fsync_dir", track_sync)
    for forward in (True, False):
        events.clear()
        recovery_pair.move_pair(world.config, world.record, forward=forward)
        renames = [index for index, entry in enumerate(events) if entry[0] == "source"]
        assert len(renames) == 4
        for index in renames:
            assert events[index + 2:index + 4] == [
                ("sync", events[index + 1][1]), ("sync", events[index][1]),
            ]


def test_a_pair_that_has_started_moving_does_not_pass_preflight(world: PairWorld) -> None:
    recovery_pair.move_pair(world.config, world.record, forward=True)

    with pytest.raises(state.MigrationStateError, match="already started moving"):
        recovery_pair.preflight_pair(world.config, world.record)

    assert world.pairs() == world.expected(forward=True)


def test_a_file_that_appears_at_a_destination_is_not_overwritten(
    world: PairWorld, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rename = recovery_pair.replace_with_retry
    late = world.receipt(world.retained)  # the second move's destination

    def another_writer(src: Path, dst: Path) -> None:
        rename(src, dst)
        if not late.exists():
            late.write_bytes(b"not the migration's")

    monkeypatch.setattr(recovery_pair, "replace_with_retry", another_writer)

    with pytest.raises(state.MigrationStateError, match="already occupied"):
        recovery_pair.move_pair(world.config, world.record, forward=True)

    assert late.read_bytes() == b"not the migration's"
    assert world.receipt(world.active).read_bytes() == world.source_receipt


def test_an_archive_that_cannot_be_read_refuses_without_mutation(
    world: PairWorld, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def denied(_path: Path) -> str:
        raise PermissionError(13, "denied")

    before = world.pairs()
    monkeypatch.setattr(recovery_pair, "compute_sha256", denied)

    with pytest.raises(state.MigrationStateError, match="cannot read the PostgreSQL recovery pair"):
        recovery_pair.move_pair(world.config, world.record, forward=True)

    assert world.pairs() == before


@pytest.mark.parametrize("content", [b"", b"{", b"\xff\xfe", b"[" * 100_000],
                         ids=["empty", "torn", "binary", "deeply-nested"])
def test_a_receipt_that_cannot_be_parsed_refuses_without_mutation(world: PairWorld, content: bytes) -> None:
    world.receipt(world.pending).write_bytes(content)
    before = world.pairs()

    with pytest.raises(state.MigrationStateError, match="cannot read the PostgreSQL recovery receipt"):
        recovery_pair.move_pair(world.config, world.record, forward=True)

    assert world.pairs() == before


@pytest.mark.parametrize("content", ['{}', '""', "42", "null", "[]"])
def test_a_receipt_that_names_nothing_refuses_without_mutation(world: PairWorld, content: str) -> None:
    world.receipt(world.pending).write_text(content, encoding="utf-8")
    before = world.pairs()

    with pytest.raises(state.MigrationStateError, match="must name"):
        recovery_pair.move_pair(world.config, world.record, forward=True)

    assert world.pairs() == before


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs a directory this user cannot search"
)
def test_a_retained_directory_that_cannot_be_examined_is_not_read_as_empty(tmp_path: Path) -> None:
    retained = tmp_path / "service" / "pg17-retained"
    retained.mkdir(parents=True)
    (retained / pg_bundle_asset_name()).write_bytes(b"17")
    retained.chmod(0)
    try:
        with pytest.raises(state.MigrationStateError, match="cannot examine"):
            recovery_pair.pair_has_moved(tmp_path)
    finally:
        retained.chmod(0o700)
