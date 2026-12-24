# SPDX-License-Identifier: AGPL-3.0-or-later
"""A swapped-in PostgreSQL bundle that PostgreSQL never started on, at its edges (nexus-lyfv5): a flag that cannot
be removed, an install that had no recovery pair before the swap, what each surface says about it, and the two guards
that keep a bad pair or a missing tree from being acted on."""
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from nexus.daemon import binary_install, pg_bundle_refresh
from nexus.db import pg_bundle
from nexus.upgrade_ladder import preconditions
from tests.daemon._pg_bundle_world import (  # noqa: F401 - fixtures
    _pg_ctl_runs_its_script, _service_starts, world,
)
from tests.daemon.test_pg_bundle_source import (
    _HELD, _VARIANT, _assert_on_17_with_pg_background, _installed_pair, _leave_an_unproven_tree, _leg,
    _old_pg17, _old_tree_kept, _pair, _pin, _release, _run, _servers, _swap, _tree_variant,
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
    tag = _pin(monkeypatch, _HELD)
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
    tag = _pin(monkeypatch, _HELD)
    _old_pg17(world)
    _release(world)
    assert not binary_install.pg_bundle_dest(world.cfg).exists()
    return tag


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
    shutil.rmtree(world.release / f"_stage_{_VARIANT}")  # a second release of the asset
    world.ship_variant(_VARIANT, background=True, pg_version="17.12", vector="0.8.7", variant="newer")
    _servers(world, monkeypatch, refuses=() if starts else ("newer",))

    _swap("install-seam", world, monkeypatch, tag)

    assert not (world.cfg / "service" / "pg-previous").exists()
    if starts:
        assert _tree_variant(world) == "newer"
        assert _pair(world)[0] == world.variants[_VARIANT].read_bytes()
    else:
        assert _tree_variant(world) == "old" and _no_recovery_pair(world)


# ── What is said about it ────────────────────────────────────────────────────


@pytest.mark.parametrize("major", ["17", "19"])
def test_the_upgrade_ladder_names_an_unproven_swap(world, monkeypatch, major):
    _pin(monkeypatch, _HELD)
    world.install_old(cluster=major, background=True, variant="old", pg_version=f"{major}.0")
    (world.root / pg_bundle._UNPROVEN_FLAG).write_text("", encoding="utf-8")

    report = preconditions._bundle_report(world.cfg)

    assert report.applicable and not report.current
    assert report.detail == pg_bundle_refresh.UNPROVEN_TEXT


@pytest.mark.parametrize("route", ["converged", "engine-change"])
def test_settling_an_interrupted_swap_does_not_claim_a_new_bundle_was_swapped_in(world, monkeypatch, route):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    _servers(world, monkeypatch)

    said = _run(route, world, monkeypatch, tag)

    assert "a different bundle" not in said and "finished the interrupted PostgreSQL bundle swap" in said, said


def test_a_failed_proof_is_not_tried_again_in_the_same_run(world, monkeypatch):
    tag = _pin(monkeypatch, _HELD)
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
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    shutil.rmtree(_old_tree_kept(world))
    _servers(world, monkeypatch, refuses=("pg17",))

    said = "\n".join(_leg(tag, world))

    assert world.root.is_dir() and _tree_variant(world) == "pg17", said
    assert "no previous bundle" in said, said
