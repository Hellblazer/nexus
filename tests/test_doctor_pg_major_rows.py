# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PostgreSQL upgrade rows read local files, even between swap renames."""
from __future__ import annotations

import shlex
import shutil
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexus import health, pg_major_health
from nexus.daemon.service_registry import ServiceRegistry
from nexus.db.pg_upgrade.state import Phase, begin_finalize
from tests.db.test_pg_major_state import World


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    store = World(tmp_path / "local store")
    store.cluster(store.data, 17)
    store.bundle(store.tree, 17)
    (store.cfg / "pg_credentials").write_text(f"PG_DATA={store.data}\n")
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(store.cfg))
    monkeypatch.setattr(pg_major_health, "sys", SimpleNamespace(platform="linux"))
    with ServiceRegistry(dir=store.cfg, tier="storage_service").try_hold_spawn_lock():
        yield store


def _render() -> str:
    [row] = pg_major_health.check_pg_major()
    assert row.warn and not row.ok and not row.fatal
    return health.format_health_for_cli([row], local_mode=True)[0]


def test_doctor_offers_the_plan_for_this_cluster(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def step(name, run):
        return run() if name == "_check_pg_major" else []

    monkeypatch.setattr(health, "_row_stepper", lambda progress: step)
    rows, _ = health.run_health_checks(engine_status=None)
    [row] = rows
    assert row.warn and "PostgreSQL 17" in row.detail and "19" in row.detail
    text = " ".join(row.fix_suggestions)
    assert "nx upgrade" in text and "--old-bin" not in text
    assert f"nx daemon service pg-upgrade --config-dir {shlex.quote(str(world.cfg))}" in text
    assert not world.file().exists()


@pytest.mark.parametrize("version", ["16", "19"])
def test_no_row_for_other_majors(world: World, version: str) -> None:
    (world.data / "PG_VERSION").write_text(version)
    assert pg_major_health.check_pg_major() == []


def test_empty_install_is_untouched(tmp_path: Path) -> None:
    directory = tmp_path / "absent"
    assert pg_major_health.check_pg_major(directory) == []
    assert not directory.exists()


def test_windows_keeps_17(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pg_major_health, "sys", SimpleNamespace(platform="win32"))
    text = _render()
    assert "Windows" in text and "17" in text and "--apply" not in text


@pytest.mark.parametrize("phase, command", [
    (Phase.FENCED, "--apply"), (Phase.COPIED, "--apply"), (Phase.SWAPPING, "--apply"),
    (Phase.SWAPPED, "--apply"), (Phase.ADMITTED, "--apply"), (Phase.ROLLING_BACK, "--rollback"),
])
def test_ongoing_job_takes_precedence_over_cluster_version(world: World, phase: Phase, command: str) -> None:
    world.at(phase, renames=1 if phase is Phase.SWAPPING else None)
    before = world.file().read_bytes(), world.names()
    text = _render()
    assert phase.value in text and "nx daemon service pg-upgrade --status" in text
    assert f"nx daemon service pg-upgrade {command}" in text
    assert "nx upgrade" not in text and "--finalize" not in text
    if phase is Phase.ADMITTED:
        assert "--rollback" not in text
    assert (world.file().read_bytes(), world.names()) == before


def test_a_rolled_back_copy_is_reported_with_its_size_and_how_it_goes(world: World) -> None:
    world.at(Phase.ROLLED_BACK)
    copy = world.read().data_next_path
    copy.mkdir(exist_ok=True)
    (copy / "relation").write_bytes(b"a" * 2 * 1024**2)
    before = world.file().read_bytes()
    text = _render()
    assert "PostgreSQL 19 copy" in text and "2.0 MiB" in text
    assert "next" in text and "--apply" in text and "removes it" in text
    assert "nx upgrade" in text and world.file().read_bytes() == before and copy.is_dir()


def test_a_rolled_back_record_without_a_copy_says_nothing_about_one(world: World) -> None:
    world.at(Phase.ROLLED_BACK)
    copy = world.read().data_next_path
    if copy.is_dir():
        shutil.rmtree(copy)
    text = _render()
    assert "PostgreSQL 17" in text and "copy" not in text.lower()


def test_retained_size_includes_data_bundle_and_recovery_pair(world: World) -> None:
    world.at(Phase.RETAINED)
    pair = world.cfg / "service/pg17-retained"
    pair.mkdir()
    for root in (world.read().data_retained_path, world.read().tree_retained_path, pair):
        (root / "copy").write_bytes(b"a" * 1024**2)
    before = world.file().read_bytes()
    text = _render()
    assert "PostgreSQL 17" in text and "3.0 MiB" in text
    assert "nx backup" in text and "nx daemon service pg-upgrade --finalize" in text
    assert "--backup" in text and "--apply" not in text
    assert world.file().read_bytes() == before


def test_interrupted_finalize_can_finish_without_a_second_backup(world: World) -> None:
    world.at(Phase.RETAINED)
    begin_finalize(world.cfg, now=900)
    world.read().data_retained_path.rename(world.cfg / "gone")
    text = _render()
    assert "--finalize" in text and "--backup" not in text and "--rollback" not in text


def test_conflicting_layout_does_not_offer_to_change_it(world: World) -> None:
    world.at(Phase.RETAINED)
    world.read().data_retained_path.rename(world.cfg / "missing")
    text = _render()
    assert "retained copy is not complete" in text and "no rollback" in text
    assert "--status" in text and "--finalize" not in text and "--rollback" not in text


def test_unreadable_record_never_looks_like_a_new_upgrade(world: World) -> None:
    world.at(Phase.FENCED)
    world.file().write_text("{")
    text = _render()
    assert "--status" in text and "cannot be read" in text and "nx upgrade" not in text
