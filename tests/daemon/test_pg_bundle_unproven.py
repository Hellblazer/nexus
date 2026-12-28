# SPDX-License-Identifier: AGPL-3.0-or-later
"""A swapped-in PostgreSQL bundle that PostgreSQL never started on, at its edges (nexus-lyfv5): a flag that cannot
be removed, an install that had no recovery pair before the swap, what each surface says about it, and the two guards
that keep a bad pair or a missing tree from being acted on."""
import contextlib
import dataclasses
import errno
import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from nexus.daemon import binary_install, pg_bundle_refresh, replace_quiesce
from nexus.daemon.replace_quiesce import RestartAfterReplaceError
from nexus.db import pg_bundle
from nexus.db.pg_upgrade import state as upgrade_state
from nexus.upgrade_ladder import preconditions
from tests.daemon._pg_bundle_world import (  # noqa: F401 - fixtures
    _pg_ctl_runs_its_script, _service_starts, _txz, world,
)
from tests.daemon.test_pg_bundle_source import (
    _PINNED, _VARIANT, _assert_on_17_with_pg_background, _installed_pair, _leave_an_unproven_tree, _leg,
    _old_pg17, _old_tree_kept, _pair, _pin, _release, _run, _servers, _sidecar, _swap, _tree_variant,
)


def _flag_cannot_be_removed(monkeypatch) -> None:
    real_unlink = Path.unlink

    def _unlink(self, *args, **kwargs):
        if self.name == pg_bundle._UNPROVEN_FLAG:
            raise PermissionError("held open")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _unlink)


@pytest.mark.parametrize("starts", [True, False], ids=["next-start-works", "next-start-fails"])
def test_a_flag_that_cannot_be_removed_keeps_the_previous_bundle_and_pair(world, monkeypatch, starts):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    before = world.marker(), _pair(world)
    _servers(world, monkeypatch)

    with monkeypatch.context() as held:
        _flag_cannot_be_removed(held)
        _leg(tag, world)

    assert _tree_variant(world) == "pg17" and _old_tree_kept(world).is_dir()
    assert _pair(world) == before[1]  # still unproven as far as the disk says, so not the recovery pair yet
    _servers(world, monkeypatch, refuses=() if starts else ("pg17",))

    _leg(tag, world)

    if starts:
        _assert_on_17_with_pg_background(world)
        assert _pair(world)[0] == world.variants[_VARIANT].read_bytes()
        assert not _old_tree_kept(world).exists()
    else:
        assert (world.marker(), _pair(world)) == before and _tree_variant(world) == "old"


# ── No recovery pair before the swap ─────────────────────────────────────────


def _unpaired_install(world, monkeypatch) -> str:
    """A PostgreSQL 17 install with an extracted tree and nothing under ``service/`` to protect."""
    tag = _pin(monkeypatch, _PINNED)
    _old_pg17(world)
    _release(world)
    assert not binary_install.pg_bundle_dest(world.cfg).exists()
    return tag


def _newer_release(world, variant: str = "newer") -> bytes:
    """A later release of the PostgreSQL 17 asset; returns its bytes."""
    shutil.rmtree(world.release / f"_stage_{_VARIANT}")
    world.ship_variant(_VARIANT, background=True, pg_version="17.12", vector="0.8.7", variant=variant)
    return world.variants[_VARIANT].read_bytes()


def _no_recovery_pair(world) -> bool:
    dest = binary_install.pg_bundle_dest(world.cfg)
    return not dest.exists() and not (dest.parent / "nexus-pg.meta.json").exists()


def test_a_tree_that_cannot_be_put_back_is_not_said_to_have_an_archive_it_never_had(world, monkeypatch):
    tag = _unpaired_install(world, monkeypatch)
    _servers(world, monkeypatch, refuses=("pg17",), stop_fails_after_start=True)

    said = "\n".join(_leg(tag, world))

    assert "NEEDS HUMAN" in said and "its archive is still in service/" not in said, said
    assert "rename pg-bundle.replaced to pg-bundle" in said and "nx init" in said, said


def test_a_failed_swap_with_no_earlier_pair_leaves_none_behind(world, monkeypatch):
    tag = _unpaired_install(world, monkeypatch)
    _servers(world, monkeypatch, refuses=("pg17",))

    said = "\n".join(_leg(tag, world))

    assert "The previous bundle was put back" in said and "recovery files" not in said, said
    assert _tree_variant(world) == "old" and _no_recovery_pair(world)
    dest = binary_install.pg_bundle_dest(world.cfg)
    waiting = dest.parent / "pg-pending" / dest.name
    assert waiting.read_bytes() == world.variants[_VARIANT].read_bytes()


@pytest.mark.parametrize("starts", [True, False], ids=["it-starts", "it-does-not"])
def test_a_third_archive_over_an_unproven_tree_never_keeps_the_unproven_pair(world, monkeypatch, starts):
    tag = _unpaired_install(world, monkeypatch)
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    _newer_release(world)
    _servers(world, monkeypatch, refuses=() if starts else ("newer",))

    _swap("install-seam", world, monkeypatch, tag)

    assert not (world.cfg / "service" / "pg-previous").exists()
    if starts:
        assert _tree_variant(world) == "newer"
        assert _pair(world)[0] == world.variants[_VARIANT].read_bytes()
    else:
        assert _tree_variant(world) == "old" and _no_recovery_pair(world)


# ── An archive a tree can still need is not moved, and no download is written over ──

_LEGACY_MARKER = "source=/x/nexus-pg.txz\n"  # a marker from before it recorded the archive's digest


def _legacy_tree(world) -> None:
    (world.root / pg_bundle._EXTRACT_MARKER).write_text(_LEGACY_MARKER, encoding="utf-8")


def _extract_the_recovery_archive(world) -> str:
    """``nx init``'s way: extract the archive under ``service/`` over the tree in place; returns the failed start."""
    with pytest.raises(RestartAfterReplaceError) as failed:
        pg_bundle.extract_bundle(binary_install.pg_bundle_dest(world.cfg), world.root)
    return str(failed.value)


def _downloads_under_service(world) -> set[bytes]:
    return {path.read_bytes() for path in (world.cfg / "service").rglob("*.txz")}


def test_putting_back_a_tree_made_from_the_same_bytes_leaves_its_archive_in_service(world, monkeypatch):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world, vector="0.8.7")
    before = world.marker(), _pair(world)
    _release(world)
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    _servers(world, monkeypatch, refuses=("old",))

    said = _extract_the_recovery_archive(world)

    assert (world.marker(), _pair(world)) == before, said
    assert "recovery files were put back" in said, said


def test_putting_back_a_legacy_marker_tree_leaves_the_archive_in_service(world, monkeypatch):
    _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    before = _pair(world)
    _legacy_tree(world)
    _servers(world, monkeypatch, refuses=("old",))

    said = _extract_the_recovery_archive(world)

    assert world.marker() == _LEGACY_MARKER and _pair(world) == before, said


def test_a_third_archive_does_not_delete_the_only_copy_of_a_legacy_trees_archive(world, monkeypatch):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    before = _pair(world)
    _legacy_tree(world)
    _servers(world, monkeypatch)
    with monkeypatch.context() as held:
        _flag_cannot_be_removed(held)
        pg_bundle.extract_bundle(binary_install.pg_bundle_dest(world.cfg), world.root)
    _release(world)
    _servers(world, monkeypatch, refuses=("pg17",))

    _swap("install-seam", world, monkeypatch, tag)

    assert world.marker() == _LEGACY_MARKER and _pair(world) == before


def test_a_later_download_does_not_delete_the_one_waiting(world, monkeypatch):
    tag = _unpaired_install(world, monkeypatch)
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    second = world.variants[_VARIANT].read_bytes()
    digest = hashlib.sha256(second).hexdigest()
    _newer_release(world)
    _servers(world, monkeypatch)

    _swap("install-seam", world, monkeypatch, tag)

    dest = binary_install.pg_bundle_dest(world.cfg)
    moved = dest.parent / "pg-pending" / f"{dest.stem}.{digest[:12]}.txz"
    assert _tree_variant(world) == "newer" and moved.read_bytes() == second
    receipt = moved.parent / f"nexus-pg.meta.{digest[:12]}.json"
    assert json.loads(receipt.read_text(encoding="utf-8"))["sha256"] == digest


def test_a_proven_tree_takes_its_pair_from_the_download_moved_beside_the_waiting_one(world, monkeypatch):
    tag = _unpaired_install(world, monkeypatch)
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    proven = world.variants[_VARIANT].read_bytes()
    newer = _newer_release(world)
    with pytest.raises(replace_quiesce.ReplaceBlockedError):  # PostgreSQL will not stop: only the download happens
        _swap("install-seam", world, monkeypatch, tag)
    assert _tree_variant(world) == "pg17" and pg_bundle.swap_is_unproven(world.root)
    _servers(world, monkeypatch)

    said = "\n".join(_leg(tag, world))

    assert _tree_variant(world) == "pg17" and not pg_bundle.swap_is_unproven(world.root), said
    assert _pair(world)[0] == proven and _sidecar(world)["sha256"] == hashlib.sha256(proven).hexdigest()
    pending = binary_install.pg_bundle_dest(world.cfg).parent / "pg-pending"
    assert [path.read_bytes() for path in pending.glob("*.txz")] == [newer]
    assert [path.name for path in pending.glob("*.json")] == ["nexus-pg.meta.json"]


def test_a_waiting_download_that_cannot_be_read_is_reported_and_the_previous_tree_stays(world, monkeypatch):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    before = _pair(world)
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    _servers(world, monkeypatch)
    real_sha = binary_install.compute_sha256

    def _sha(path):
        if path.parent.name == "pg-pending":
            raise OSError("cannot be read")
        return real_sha(path)

    monkeypatch.setattr(binary_install, "compute_sha256", _sha)

    said = "\n".join(_leg(tag, world))

    assert "recovery files could not be saved (cannot be read)" in said, said
    assert _old_tree_kept(world).is_dir() and _pair(world) == before


# ── What is kept as the previous pair ────────────────────────────────────────


def _previous_archive(world) -> Path:
    dest = binary_install.pg_bundle_dest(world.cfg)
    return dest.parent / "pg-previous" / dest.name


def _unverified_archive(world) -> Path:
    dest = binary_install.pg_bundle_dest(world.cfg)
    return dest.parent / "pg-unverified" / dest.name


def _receipt_digest(archive: Path) -> str:
    return json.loads((archive.parent / "nexus-pg.meta.json").read_text(encoding="utf-8"))["sha256"]


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("marker", ["source-only", "legacy-rewritten"])
def test_the_archive_a_legacy_marker_cannot_name_is_kept_apart_before_it_is_written_over(world, monkeypatch, marker):
    """A healthy install whose marker predates the digest format: ``service/`` holds the archive the tree was made
    from, but the marker cannot show it."""
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    before = _pair(world)[0]
    dest = binary_install.pg_bundle_dest(world.cfg)
    if marker == "source-only":
        text = f"source={dest}\n"
    else:
        text = pg_bundle._legacy_archive_identity(dest)
        os.utime(dest, ns=(1, 1))  # the file was rewritten since the marker was
    (world.root / pg_bundle._EXTRACT_MARKER).write_text(text, encoding="utf-8")
    _servers(world, monkeypatch)

    said = "\n".join(_leg(tag, world))

    assert _pair(world)[0] == world.variants[_VARIANT].read_bytes(), said
    assert _unverified_archive(world).read_bytes() == before
    assert _receipt_digest(_unverified_archive(world)) == _digest(before)
    assert not _previous_archive(world).parent.exists()
    assert "a copy of it is in service/pg-unverified" in said and "To go back to it" not in said, said


def test_a_kept_unverified_archive_survives_swaps_that_cannot_write_pg_previous(world, monkeypatch):
    """A legacy marker puts A in ``pg-unverified``. Two later swaps cannot write ``pg-previous``: B, still in
    ``service/``, must not be written over A."""
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    first = _pair(world)[0]
    dest = binary_install.pg_bundle_dest(world.cfg)
    (world.root / pg_bundle._EXTRACT_MARKER).write_text(f"source={dest}\n", encoding="utf-8")
    _servers(world, monkeypatch)
    _leg(tag, world)
    second = world.variants[_VARIANT].read_bytes()
    assert _pair(world)[0] == second and _unverified_archive(world).read_bytes() == first

    with monkeypatch.context() as full:
        _disk_full_at(full, "pg-previous")
        third = _newer_release(world)
        _swap("install-seam", world, monkeypatch, tag)  # takes a newer archive of the source release
        fourth = _newer_release(world, "newest")
        _swap("install-seam", world, monkeypatch, tag)

    assert _tree_variant(world) == "newest" and _pair(world)[0] == second
    assert _unverified_archive(world).read_bytes() == first
    assert _receipt_digest(_unverified_archive(world)) == _digest(first)

    said = _swap("install-binary", world, monkeypatch, tag)  # the disk recovers: the oldest pair rotates out

    assert _pair(world)[0] == fourth, said
    assert _previous_archive(world).read_bytes() == third
    assert _unverified_archive(world).read_bytes() == second


def test_a_retried_save_then_a_newer_swap_leaves_one_generation_behind(world, monkeypatch):
    """Intended one-generation rotation: A is saved, B is swapped in and cannot be saved, the retry saves B (A goes to
    ``pg-previous``), then C is swapped in and ``pg-previous`` holds B. A is gone."""
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    first = _pair(world)[0]
    second = world.variants[_VARIANT].read_bytes()
    _servers(world, monkeypatch)
    with monkeypatch.context() as full:
        _disk_full_at(full, "pg-previous")
        _swap("install-binary", world, monkeypatch, tag)
    assert _pair(world)[0] == first and _tree_variant(world) == "pg17"
    _swap("install-binary", world, monkeypatch, tag)
    assert _pair(world)[0] == second and _previous_archive(world).read_bytes() == first
    third = _newer_release(world)

    said = _swap("install-seam", world, monkeypatch, tag)

    assert _pair(world)[0] == third, said
    assert _previous_archive(world).read_bytes() == second
    assert first not in _downloads_under_service(world)


@pytest.mark.parametrize("replaced", ["absent", "unreadable"])
@pytest.mark.parametrize("route", ["converged", "engine-change", "install-seam", "install-binary"])
def test_an_unsaved_pair_with_no_replaced_tree_to_ask_is_kept_as_previous(world, monkeypatch, route, replaced):
    """What 8.11.0 and 8.12.0 leave after a save that failed: they removed the replaced tree before saving."""
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    before = _pair(world)[0]
    _servers(world, monkeypatch)
    with monkeypatch.context() as full:
        _disk_full_at(full, "pg-previous")
        _swap("install-binary", world, monkeypatch, tag)
    if replaced == "absent":
        shutil.rmtree(_old_tree_kept(world))
    else:
        (_old_tree_kept(world) / pg_bundle._EXTRACT_MARKER).write_bytes(b"\xff\xfe")
    assert _pair(world)[0] == before and _tree_variant(world) == "pg17"
    _servers(world, monkeypatch)

    said = _swap(route, world, monkeypatch, tag)

    assert _pair(world)[0] == world.variants[_VARIANT].read_bytes(), said
    assert _previous_archive(world).read_bytes() == before
    assert _receipt_digest(_previous_archive(world)) == _digest(before)
    assert not _unverified_archive(world).parent.exists()


@pytest.mark.parametrize("route", ["converged", "install-binary"])
def test_a_pair_saved_by_placing_its_own_download_says_what_it_kept_and_drops_the_failure(world, monkeypatch, route):
    """The save before the download fails; the download is the bytes the tree was made from, so placing it saves the
    pair. That placement has no swap to report through."""
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    before = _pair(world)[0]
    (world.root / pg_bundle._EXTRACT_MARKER).write_text("source=/elsewhere\n", encoding="utf-8")
    _servers(world, monkeypatch)
    with monkeypatch.context() as full:
        _disk_full_at(full, "pg-unverified")
        _swap("install-binary", world, monkeypatch, tag)
    assert _pair(world)[0] == before and _old_tree_kept(world).is_dir()
    with monkeypatch.context() as full:
        _disk_full_at(full, "pg-unverified", times=1)

        said = _swap(route, world, monkeypatch, tag)

    assert _pair(world)[0] == world.variants[_VARIANT].read_bytes(), said
    assert _unverified_archive(world).read_bytes() == before
    assert "a copy of it is in service/pg-unverified" in said, said
    assert "could not be saved" not in said, said


@pytest.mark.parametrize("route", ["install-seam", "install-binary"])
@pytest.mark.parametrize("disk", ["full-for-one-copy", "full-to-the-end-of-the-run"])
def test_a_second_swap_over_an_unsaved_pair_keeps_both_archives(world, monkeypatch, disk, route):
    """A is saved; B is swapped in and cannot be saved; C is swapped in while the save before the download fails
    again. B is the previous bundle and A must survive too."""
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    first = _pair(world)[0]
    _servers(world, monkeypatch)
    with monkeypatch.context() as full:
        _disk_full_at(full, "pg-previous")
        _leg(tag, world)
    second = world.variants[_VARIANT].read_bytes()
    third = _newer_release(world)
    assert _pair(world)[0] == first and _tree_variant(world) == "pg17"
    notes: list[str] = []
    with monkeypatch.context() as full:
        _disk_full_at(full, "pg-previous", times=1 if disk == "full-for-one-copy" else None)
        if route == "install-binary":
            said = _swap(route, world, monkeypatch, tag)
        else:
            pg_bundle_refresh.install_and_extract_pg_bundle(
                tag, world.cfg, installed_by="test", quiesce=None, notes=notes,
            )
            said = "\n".join(notes)
    assert _tree_variant(world) == "newer", said
    if disk == "full-to-the-end-of-the-run":
        assert _pair(world)[0] == first and said.count("could not be saved") == 1, said
        said = _swap("install-binary", world, monkeypatch, tag)

    assert _pair(world)[0] == third, said
    assert _previous_archive(world).read_bytes() == second
    assert _receipt_digest(_previous_archive(world)) == _digest(second)
    assert _unverified_archive(world).read_bytes() == first
    assert "To go back to it" in said and "service/pg-unverified" in said, said
    assert "could not be saved" not in said, said


def test_a_save_that_fails_again_is_said_when_the_run_goes_on_to_a_swap(world, monkeypatch):
    """The newer download already waits beside the proven tree's; the converged leg swaps it in."""
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    first = _pair(world)[0]
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    second = world.variants[_VARIANT].read_bytes()
    third = _newer_release(world)
    with pytest.raises(replace_quiesce.ReplaceBlockedError):
        _swap("install-seam", world, monkeypatch, tag)
    _servers(world, monkeypatch)
    with monkeypatch.context() as full:
        _disk_full_at(full, "pg-previous")
        _leg(tag, world)  # proves the tree; its pair stays unsaved
    assert _pair(world)[0] == first and _old_tree_kept(world).is_dir()
    _disk_full_at(monkeypatch, "pg-previous", times=1)

    said = "\n".join(_leg(tag, world))  # the save before the download fails; the one after the swap does not

    assert _tree_variant(world) == "newer" and _pair(world)[0] == third, said
    assert _previous_archive(world).read_bytes() == second
    assert _unverified_archive(world).read_bytes() == first
    assert "could not be saved" not in said and "service/pg-unverified" in said, said


def _proven_but_unsaved_with_a_newer_download_waiting(world, monkeypatch, tag: str) -> bytes:
    """B is the proven tree and could not be saved; C waits in ``pg-pending``. Returns B's archive."""
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    second = world.variants[_VARIANT].read_bytes()
    _newer_release(world)
    with pytest.raises(replace_quiesce.ReplaceBlockedError):
        _swap("install-seam", world, monkeypatch, tag)
    _servers(world, monkeypatch)
    with monkeypatch.context() as full:
        _disk_full_at(full, "pg-previous")
        _leg(tag, world)
    return second


@pytest.mark.parametrize("receipt", ["missing", "of-other-bytes"])
def test_a_waiting_download_without_its_own_receipt_is_not_offered_as_previous(world, monkeypatch, receipt):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    first = _pair(world)[0]
    second = _proven_but_unsaved_with_a_newer_download_waiting(world, monkeypatch, tag)
    pending = binary_install.pg_bundle_dest(world.cfg).parent / "pg-pending"
    own = pending / f"nexus-pg.meta.{_digest(second)[:12]}.json"
    if receipt == "missing":
        own.unlink()
    else:
        own.write_text(json.dumps({"asset": "nexus-pg.txz", "sha256": _digest(first)}), encoding="utf-8")

    said = "\n".join(_leg(tag, world))

    assert _tree_variant(world) == "newer", said
    assert _pair(world)[0] == world.variants[_VARIANT].read_bytes(), said  # the new pair is still saved
    assert not _previous_archive(world).exists()
    assert _unverified_archive(world).read_bytes() == first
    assert "To go back to it" not in said, said


def test_a_swap_that_fails_still_says_the_pair_was_not_saved(world, monkeypatch):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    _proven_but_unsaved_with_a_newer_download_waiting(world, monkeypatch, tag)
    _servers(world, monkeypatch, stop_fails_after_start=True)  # PostgreSQL will not stop for the newer one
    _disk_full_at(monkeypatch, "pg-previous")

    said = "\n".join(_leg(tag, world))

    assert _tree_variant(world) == "pg17", said
    assert "was not refreshed" in said and "recovery files could not be saved" in said, said


@pytest.mark.parametrize("recovered", [True, False], ids=["put-back", "not-put-back"])
@pytest.mark.parametrize("route", ["converged", "engine-change"])
def test_a_new_bundle_that_does_not_start_still_says_what_the_earlier_save_said(world, monkeypatch, route, recovered):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    _proven_but_unsaved_with_a_newer_download_waiting(world, monkeypatch, tag)
    world.events.clear()  # the stop that fails below is the one after this run's own start
    _servers(world, monkeypatch, refuses=("newer",), stop_fails_after_start=not recovered)
    _disk_full_at(monkeypatch, "pg-previous")  # the save before the download

    said = _swap(route, world, monkeypatch, tag)

    assert ("NEEDS HUMAN" in said) is not recovered, said
    assert ("The previous bundle was put back" in said) is recovered, said
    assert said.count("recovery files could not be saved") == 1, said


@pytest.mark.parametrize("error, lingers", [
    (OSError(errno.ENOSPC, "No space left on device"), True),
    (OSError(errno.EACCES, "Permission denied"), False),
], ids=["disk-full", "other"])
def test_a_save_that_failed_names_what_tries_again(world, monkeypatch, error, lingers):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    _servers(world, monkeypatch)
    _disk_full_at(monkeypatch, "pg-previous", error=error)

    said = "\n".join(_leg(tag, world))

    assert f"`nx daemon service install-binary {tag}` or the next PostgreSQL bundle refresh tries again" in said, said
    assert "next `nx upgrade`" not in said, said
    assert _old_tree_kept(world).is_dir()
    assert ("pg-bundle.replaced/" in said and "Free disk space first" in said) is lingers, said


def test_install_binary_saves_an_unsaved_pair_of_a_tree_it_keeps(world, monkeypatch):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    before = _pair(world)[0]
    _servers(world, monkeypatch)
    with monkeypatch.context() as full:
        _disk_full_at(full, "pg-previous")
        _leg(tag, world)
    proven = world.variants[_VARIANT].read_bytes()
    held = world.release / "held.txz"
    held.write_bytes(proven)
    monkeypatch.setenv("NEXUS_PG_BUNDLE", str(held))  # an override holds the package: install-binary keeps the tree
    world.fetched.clear()

    said = _swap("install-binary", world, monkeypatch, tag)

    assert "Keeping PostgreSQL 17" in said and not world.fetched, said
    assert _pair(world)[0] == proven and _previous_archive(world).read_bytes() == before, said
    assert "unset the variable first" in said and "a later `nx upgrade` replaces it" not in said, said


@pytest.mark.parametrize("where, held", [("managed", False), ("elsewhere", True), ("", False)])
def test_the_restore_note_asks_to_unset_a_bin_override_only_when_it_names_another_tree(
    world, monkeypatch, tmp_path, where, held,
):
    """`nx init` sets ``NEXUS_PG_BIN`` to the tree it extracted: that holds nothing."""
    named = {"managed": pg_bundle.bundle_bin_dir(world.root), "elsewhere": tmp_path / "bin", "": ""}[where]
    monkeypatch.delenv("NEXUS_PG_BUNDLE", raising=False)
    monkeypatch.setenv("NEXUS_PG_BIN", str(named))

    said = pg_bundle_refresh._restore_previous_note(world.cfg)

    assert ("unset the variable first" in said) is held, said
    assert ("a later `nx upgrade` replaces it" in said) is not held, said


def test_a_bundle_that_never_started_is_not_kept_as_the_previous_one(world, monkeypatch):
    tag = _unpaired_install(world, monkeypatch)
    _legacy_tree(world)
    failed = world.variants[_VARIANT].read_bytes()
    _servers(world, monkeypatch, refuses=("pg17",))
    _leg(tag, world)
    assert _tree_variant(world) == "old" and _pair(world)[0] == failed  # a legacy marker cannot say whose it is
    newer = _newer_release(world)
    _servers(world, monkeypatch)

    said = _swap("install-binary", world, monkeypatch, tag)

    assert _tree_variant(world) == "newer" and _pair(world)[0] == newer, said
    assert not _previous_archive(world).parent.exists()
    assert _unverified_archive(world).read_bytes() == failed
    assert "not saved to service/pg-previous" in said and "To go back to it" not in said, said


def test_the_archive_a_legacy_marker_names_is_still_kept_as_the_previous_one(world, monkeypatch):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    before = _pair(world)
    named = pg_bundle._legacy_archive_identity(binary_install.pg_bundle_dest(world.cfg))  # its name, size and mtime
    (world.root / pg_bundle._EXTRACT_MARKER).write_text(named, encoding="utf-8")
    _release(world)
    _servers(world, monkeypatch)

    said = _swap("install-binary", world, monkeypatch, tag)

    assert _previous_archive(world).read_bytes() == before[0], said
    assert "To go back to it" in said, said


def _disk_full_at(monkeypatch, directory: str, *, times: int | None = None, error: OSError | None = None) -> None:
    """A copy into ``service/<directory>/`` fails, every time or only the first *times* times."""
    real_copy, failed = binary_install._atomic_copy, []

    def _copy(src, dst, **kw):
        if dst.parent.name == directory and (times is None or len(failed) < times):
            failed.append(dst)
            raise error or OSError("disk full")
        return real_copy(src, dst, **kw)

    monkeypatch.setattr(binary_install, "_atomic_copy", _copy)


def test_a_previous_pair_that_could_not_be_copied_is_copied_by_the_next_run(world, monkeypatch):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    before = _pair(world)
    _servers(world, monkeypatch)

    with monkeypatch.context() as full:
        _disk_full_at(full, "pg-previous")
        said = _swap("install-binary", world, monkeypatch, tag)
    assert "recovery files could not be saved" in said and _pair(world) == before, said

    said = _swap("install-binary", world, monkeypatch, tag)

    assert _previous_archive(world).read_bytes() == before[0], said
    assert _pair(world)[0] == world.variants[_VARIANT].read_bytes()
    assert not _old_tree_kept(world).exists()


@pytest.mark.parametrize("route", ["converged", "engine-change", "install-seam", "install-binary"])
def test_a_pair_that_could_not_be_saved_is_saved_before_a_newer_download_is_taken(world, monkeypatch, route):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    before = _pair(world)
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    proven = world.variants[_VARIANT].read_bytes()
    newer = _newer_release(world)
    with pytest.raises(replace_quiesce.ReplaceBlockedError):  # the proven one's download moves beside the newer one
        _swap("install-seam", world, monkeypatch, tag)
    _servers(world, monkeypatch)
    with monkeypatch.context() as full:
        _disk_full_at(full, "pg-previous")
        said = "\n".join(_leg(tag, world))
    assert "recovery files could not be saved" in said and _pair(world) == before and _old_tree_kept(world).is_dir()

    said = _swap(route, world, monkeypatch, tag)

    assert not _old_tree_kept(world).exists(), said
    if route.startswith("install-"):  # asked for outright, the newer one is then taken, with the saved pair behind it
        assert _tree_variant(world) == "newer" and _pair(world)[0] == newer
        assert _previous_archive(world).read_bytes() == proven
        if route == "install-binary":
            assert said.count("To go back to it") == 1, said  # two saves in one run, said once
    else:
        assert _tree_variant(world) == "pg17" and _pair(world)[0] == proven, said
        assert _previous_archive(world).read_bytes() == before[0] and "To go back to it" in said, said
        assert [path.read_bytes() for path in _previous_archive(world).parent.parent.glob("pg-pending/*.txz")] == [newer]


def test_the_archive_of_a_lost_tree_is_kept_when_another_is_placed_over_it(world, monkeypatch):
    _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    before = _pair(world)
    shutil.rmtree(world.root)
    # On PostgreSQL 17 a lost tree takes only the recorded archive, so this is a later major.
    (world.cfg / "postgres" / "PG_VERSION").write_text("19\n", encoding="utf-8")
    dest = binary_install.pg_bundle_dest(world.cfg)
    incoming = _txz(world.release, "incoming.txz", background=True, pg_version="19.0")
    provenance = {"sha256": hashlib.sha256(incoming.read_bytes()).hexdigest(), "asset": dest.name}

    pg_bundle_refresh.place_verified_archive(world.cfg, incoming, dest, provenance)

    assert _previous_archive(world).read_bytes() == before[0] and dest.read_bytes() == incoming.read_bytes()


@pytest.mark.parametrize("route", ["install-seam", "install-binary", "converged"])
def test_an_unsaved_pair_is_left_as_it_is_while_an_upgrade_is_not_finalized(world, monkeypatch, route):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    before = _pair(world)
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    _servers(world, monkeypatch)
    with monkeypatch.context() as full:
        _disk_full_at(full, "pg-previous")
        _leg(tag, world)
    assert _pair(world) == before and _old_tree_kept(world).is_dir()
    # From admission to finalize an upgrade works from the recovery pair as it recorded it (nexus-3rc7t.9).
    monkeypatch.setattr(upgrade_state, "bundle_change_refusal", lambda *_a, **_kw: "the upgrade is not finalized")

    with contextlib.suppress(pg_bundle.PgBundleFrozenError):
        _swap(route, world, monkeypatch, tag)

    assert _pair(world) == before and _old_tree_kept(world).is_dir()
    assert not _previous_archive(world).exists()


# ── The service does not start after the swap ────────────────────────────────


def _service_start_fails(monkeypatch, *, slow: bool) -> None:
    error = RuntimeError("the engine has not answered")
    error.still_starting = slow
    inner = replace_quiesce.default_ops

    def _ops(cfg):
        def start_service():
            raise error

        return dataclasses.replace(inner(cfg), start_service=start_service)

    monkeypatch.setattr(replace_quiesce, "default_ops", _ops)


@pytest.mark.parametrize("slow", [True, False], ids=["still-starting", "failed"])
@pytest.mark.parametrize("proven", [True, False], ids=["proven", "unproven"])
def test_a_service_that_does_not_start_after_the_swap_says_what_the_bundle_is(world, monkeypatch, proven, slow):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    _servers(world, monkeypatch)
    _service_start_fails(monkeypatch, slow=slow)
    if not proven:
        _flag_cannot_be_removed(monkeypatch)

    said = _leg(tag, world)

    word = "refreshed" if proven else "swapped in"
    expected = (
        f"NOTE: the PostgreSQL bundle was {word} and the stack is still starting" if slow
        else f"NEEDS HUMAN: the PostgreSQL bundle was {word} but the stack could not be started again"
    )
    assert any(line.startswith(expected) for line in said), said


def test_setting_a_pair_aside_does_not_delete_the_download_waiting(world, monkeypatch):
    tag = _unpaired_install(world, monkeypatch)
    waiting = binary_install.pg_bundle_dest(world.cfg).parent / "pg-pending" / binary_install.pg_bundle_dest(world.cfg).name
    waiting.parent.mkdir(parents=True)
    waiting.write_bytes(b"an earlier download")
    _servers(world, monkeypatch, refuses=("pg17",))

    _leg(tag, world)

    assert waiting.read_bytes() == world.variants[_VARIANT].read_bytes()
    assert b"an earlier download" in _downloads_under_service(world)


@pytest.mark.parametrize("route", ["converged", "engine-change"])
@pytest.mark.parametrize("how", ["swap", "settle"])
def test_a_tree_that_stays_unproven_is_not_reported_as_done(world, monkeypatch, route, how):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    if how == "settle":
        _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    _servers(world, monkeypatch)

    with monkeypatch.context() as held:
        _flag_cannot_be_removed(held)
        said = _run(route, world, monkeypatch, tag)

    assert pg_bundle.swap_is_unproven(world.root)
    assert "refreshed" not in said and "finished" not in said, said
    assert "could not be marked as proven" in said, said


def test_a_failed_put_back_of_a_legacy_tree_does_not_deny_the_archive_in_service(world, monkeypatch):
    _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    before = _pair(world)
    _legacy_tree(world)
    _servers(world, monkeypatch, refuses=("old",), stop_fails_after_start=True)

    said = _extract_the_recovery_archive(world)

    assert _pair(world) == before and "could not be put back" in said, said
    assert "has no archive" not in said, said
    assert "rename pg-bundle.replaced to pg-bundle" in said, said


# ── What is said about it ────────────────────────────────────────────────────


@pytest.mark.parametrize("major", ["17", "19"])
def test_the_upgrade_ladder_names_an_unproven_swap(world, monkeypatch, major):
    _pin(monkeypatch, _PINNED)
    world.install_old(cluster=major, background=True, variant="old", pg_version=f"{major}.0")
    (world.root / pg_bundle._UNPROVEN_FLAG).write_text("", encoding="utf-8")

    report = preconditions._bundle_report(world.cfg)

    assert report.applicable and not report.current
    assert report.detail == pg_bundle_refresh.UNPROVEN_TEXT


@pytest.mark.parametrize("route", ["converged", "engine-change"])
def test_settling_an_interrupted_swap_does_not_claim_a_new_bundle_was_swapped_in(world, monkeypatch, route):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    _servers(world, monkeypatch)

    said = _run(route, world, monkeypatch, tag)

    assert "a different bundle" not in said and "finished the interrupted PostgreSQL bundle swap" in said, said


def test_a_failed_proof_is_not_tried_again_in_the_same_run(world, monkeypatch):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    _leave_an_unproven_tree(world, monkeypatch, tag, "refused")
    world.events.clear()
    seen = _servers(world, monkeypatch, refuses=("pg17",))

    said = "\n".join(_leg(tag, world))

    assert not seen and world.stops == [], world.stops
    assert "NEEDS HUMAN" in said and "already tried in this run" in said, said
    assert "unchanged" not in said, said


# ── Guards ───────────────────────────────────────────────────────────────────


def test_a_pair_whose_archive_does_not_match_its_receipt_is_not_kept_as_previous(world):
    dest = binary_install.pg_bundle_dest(world.cfg)
    dest.parent.mkdir()
    dest.write_bytes(b"not what the receipt names")
    (dest.parent / "nexus-pg.meta.json").write_text(json.dumps({"sha256": "0" * 64, "asset": dest.name}), encoding="utf-8")
    incoming = world.release / "incoming.txz"
    incoming.write_bytes(b"incoming")
    provenance = {"sha256": hashlib.sha256(b"incoming").hexdigest(), "asset": dest.name}

    pg_bundle_refresh.place_verified_archive(world.cfg, incoming, dest, provenance)

    assert not (dest.parent / "pg-previous").exists()
    assert dest.read_bytes() == b"incoming"


def test_with_no_previous_tree_the_one_in_place_is_not_moved(world, monkeypatch):
    tag = _pin(monkeypatch, _PINNED)
    _installed_pair(world)
    _release(world)
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    shutil.rmtree(_old_tree_kept(world))
    _servers(world, monkeypatch, refuses=("pg17",))

    said = "\n".join(_leg(tag, world))

    assert world.root.is_dir() and _tree_variant(world) == "pg17", said
    assert "no previous bundle" in said, said
