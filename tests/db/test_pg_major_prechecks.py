# SPDX-License-Identifier: AGPL-3.0-or-later
"""The refusals of the PostgreSQL 17 to 19 migration, all made before anything is stopped (nexus-3rc7t.10).

The unit half builds a fake config directory (data dir, extracted 17 tree, staged 19 tree) and injects the rest.
The live half runs the SQL and tablespace checks against a real throwaway cluster from the test PG bundle.
"""
from __future__ import annotations

import dataclasses
import getpass
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexus.daemon.binary_install import pg_bundle_asset_name, pg_bundle_dest
from nexus.daemon.service_registry import ServiceRegistry
from nexus.db import pg_provision
from nexus.db.pg_upgrade import prechecks as pc
from nexus.db.pg_upgrade import state
from tests import _engine_substrate as substrate

_EXE = ".exe" if sys.platform == "win32" else ""
GIB = 1024**3
#: pg_upgrade itself and what it checks its new binary directory for besides initdb, pg_ctl and psql
#: (``check_bin_dir`` in PostgreSQL 19's ``exec.c``).
_UPGRADE_TOOLS = (
    "pg_upgrade", "postgres", "pg_controldata", "pg_resetwal", "pg_dump", "pg_dumpall", "pg_restore", "vacuumdb",
)
#: What pg_upgrade and the source check run out of the 17 tree beyond the four every bundle has.
_SOURCE_TOOLS = ("postgres", "pg_controldata", "pg_resetwal")
_ARCHIVE_17 = b"recovery archive 17"
_ARCHIVE_19 = b"recovery archive 19"
#: The engine's own DDL for the re-embed job table and its row-level security, so the query meets the real shape.
_REEMBED_CHANGELOG = (
    Path(__file__).resolve().parents[2] / "service/src/main/resources/db/changelog/vectors-037-reembed-jobs.xml"
)
_UNFINISHED = ("planned", "running", "paused", "cutover", "failed")
_FINISHED = ("done", "done_with_skips", "aborted")


_ROOT_MOUNT = "22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw\n"


def _mount_table(*targets: Path) -> str:
    """``/proc/self/mountinfo`` text: the root, then each of *targets* bind-mounted from the root's own
    filesystem (same ``8:1``), spaces escaped as the kernel writes them."""
    return _ROOT_MOUNT + "".join(
        f"{40 + n} 22 8:1 /srv/x {str(target.resolve()).replace(' ', chr(92) + '040')} rw shared:1 - ext4 /dev/sda1 rw\n"
        for n, target in enumerate(targets)
    )


def _digest(archive: bytes) -> str:
    return hashlib.sha256(archive).hexdigest()


def _pair(directory: Path, archive: bytes, *, tag: str | None = None) -> None:
    """A recovery archive and its receipt in *directory*, as ``install-binary`` and the 19 staging leave them."""
    directory.mkdir(parents=True, exist_ok=True)
    name = pg_bundle_asset_name()
    (directory / name).write_bytes(archive)
    receipt = {"asset": name, "sha256": _digest(archive)} | ({} if tag is None else {"tag": tag})
    (directory / "nexus-pg.meta.json").write_text(json.dumps(receipt))


def _tree(root: Path, extensions: dict[str, str], *, archive: bytes, more_tools: tuple[str, ...] = ()) -> Path:
    """An extracted bundle tree, as ``pg_bundle`` recognises one: marker, binaries and control files."""
    bin_dir = root / "bundle" / "bin"
    bin_dir.mkdir(parents=True)
    bins = pg_provision.PgBinaries.from_dir(bin_dir)
    for path in (bins.initdb, bins.pg_ctl, bins.psql, bins.createdb, *(bin_dir / f"{name}{_EXE}" for name in more_tools)):
        path.write_text("")
    share = root / "bundle" / "share" / "postgresql" / "extension"
    share.mkdir(parents=True)
    for name, version in extensions.items():
        (share / f"{name}.control").write_text(f"default_version = '{version}'\n")
    (root / ".nx_bundle_extracted").write_text(f"sha256={_digest(archive)}\n")
    return root


@pytest.fixture
def world(tmp_path: Path) -> pc.PrecheckInputs:
    """Inputs of an install that passes every check."""
    config_dir = tmp_path / "config"
    pgdata = config_dir / "postgres"
    (pgdata / "pg_tblspc").mkdir(parents=True)
    (pgdata / "PG_VERSION").write_text("17\n")
    _tree(config_dir / "pg-bundle", {"vector": "0.8.7", "pg_background": "2.0"}, archive=_ARCHIVE_17,
          more_tools=_SOURCE_TOOLS)
    next_tree = _tree(
        config_dir / "pg-bundle.next", {"vector": "1.0.0", "amcheck": "1.5"}, archive=_ARCHIVE_19,
        more_tools=_UPGRADE_TOOLS,
    )
    _pair(config_dir / "service", _ARCHIVE_17)
    _pair(config_dir / "service" / "pg19-pending", _ARCHIVE_19, tag="engine-service-v1.0.3")
    (config_dir / "pg_credentials").write_text("PG_PORT=55432\nPG_SUPERUSER_PASS=recorded\n")
    work = tmp_path / "work"
    work.mkdir()
    return pc.PrecheckInputs(
        config_dir=config_dir,
        pgdata=pgdata,
        next_tree=next_tree,
        work_dir=work,
        query=lambda sql: [],
        environ={},
        euid=1000,
        pinned_tag="engine-service-v1.0.3",
        platform=sys.platform,
        busy_reason=lambda: None,
        mountinfo=lambda: _ROOT_MOUNT,
        tree_outdated=lambda config, tag: False,
        bin_major=lambda bin_dir: 19 if "pg-bundle.next" in bin_dir.parts else 17,
        free_bytes=lambda path: 100 * GIB,
        tree_bytes=lambda path: GIB,
    )


def _refused(inputs: pc.PrecheckInputs, check: str) -> pc.Refusal:
    """The one refusal *inputs* draws, which must be *check*'s and must say a reason and a fix."""
    refusals = pc.run_prechecks(inputs)
    assert [r.check for r in refusals] == [check], refusals
    assert refusals[0].reason.strip() and refusals[0].remedy.strip()
    return refusals[0]


def _with(inputs: pc.PrecheckInputs, **changes: object) -> pc.PrecheckInputs:
    return dataclasses.replace(inputs, **changes)


def test_a_ready_install_passes_every_check(world: pc.PrecheckInputs) -> None:
    assert pc.run_prechecks(world) == ()


def test_every_check_is_evaluated_and_reported_together(world: pc.PrecheckInputs) -> None:
    (world.pgdata / "pg_tblspc" / "16400").mkdir()
    refusals = pc.run_prechecks(_with(
        world,
        euid=0,
        environ={"NEXUS_PG_BIN": "/opt/pg/bin"},
        busy_reason=lambda: "1 index build or vacuum is running",
        free_bytes=lambda path: 0,
    ))
    assert [r.check for r in refusals] == ["root", "override", "tablespaces", "engine_idle", "disk_data", "disk_logs"]


def test_windows_checks_both_native_tool_sets(world: pc.PrecheckInputs) -> None:
    windows = _with(world, platform="win32", euid=None)
    if sys.platform == "win32":
        # Leave the native extraction markers and standard tools in place.
        for tree in (world.config_dir / "pg-bundle", world.next_tree):
            (tree / "bundle/bin/postgres.exe").rename(tree / "bundle/bin/postgres")
    assert {r.check for r in pc.run_prechecks(windows)} == {"source_tree", "target_tree"}
    for tree in (world.config_dir / "pg-bundle", world.next_tree):
        for tool in (tree / "bundle/bin").iterdir():
            # Host extraction detection also requires its native executable names.
            if tool.suffix != ".exe":
                tool.with_suffix(".exe").write_bytes(tool.read_bytes())
    assert pc.run_prechecks(windows) == ()


def test_junction_on_same_volume_is_not_a_movable_cluster(world, monkeypatch):
    monkeypatch.setattr(Path, "is_junction", lambda path: path == world.pgdata)
    refusal = _refused(world, "data_dir_movable")
    assert "junction" in refusal.reason


def test_root_is_refused(world: pc.PrecheckInputs) -> None:
    assert "root" in _refused(_with(world, euid=0), "root").reason


@pytest.mark.parametrize("name", ["NEXUS_PG_BIN", "NEXUS_PG_BUNDLE"])
def test_an_override_variable_is_refused_by_name(world: pc.PrecheckInputs, name: str) -> None:
    refusal = _refused(_with(world, environ={name: "/somewhere"}), "override")
    assert name in refusal.reason and name in refusal.remedy


def test_an_empty_override_variable_is_not_an_override(world: pc.PrecheckInputs) -> None:
    assert pc.run_prechecks(_with(world, environ={"NEXUS_PG_BIN": " ", "NEXUS_PG_BUNDLE": ""})) == ()


@pytest.mark.parametrize("tag", ["engine-service-v1.0.1", "engine-service-v0.1.217", None, "latest"])
def test_an_engine_pin_below_1_0_2_is_refused(world: pc.PrecheckInputs, tag: str | None) -> None:
    assert "1.0.2" in _refused(_with(world, pinned_tag=tag), "engine_pin").reason


def test_an_engine_pin_from_the_environment_says_to_unset_it(world: pc.PrecheckInputs) -> None:
    inputs = _with(world, pinned_tag="engine-service-v1.0.1", environ={"NEXUS_SERVICE_TAG": "engine-service-v1.0.1"})
    assert "NEXUS_SERVICE_TAG" in _refused(inputs, "engine_pin").remedy


@pytest.mark.parametrize(("marker", "word"), [("16\n", "pg-upgrade --old-bin"), ("19\n", "nothing to migrate")])
def test_a_cluster_that_is_not_17_is_refused(world: pc.PrecheckInputs, marker: str, word: str) -> None:
    (world.pgdata / "PG_VERSION").write_text(marker)
    assert word in _refused(world, "cluster_version").remedy


def test_a_data_directory_with_no_cluster_is_refused(world: pc.PrecheckInputs) -> None:
    (world.pgdata / "PG_VERSION").unlink()
    assert "no PostgreSQL cluster" in _refused(world, "cluster_version").reason


def test_no_extracted_17_bundle_is_refused(world: pc.PrecheckInputs) -> None:
    (world.config_dir / "pg-bundle" / ".nx_bundle_extracted").unlink()
    assert "install-binary engine-service-v1.0.3" in _refused(world, "source_tree").remedy


def test_an_extracted_bundle_of_another_major_is_refused(world: pc.PrecheckInputs) -> None:
    assert "PostgreSQL 19" in _refused(_with(world, bin_major=lambda bin_dir: 19), "source_tree").reason


@pytest.mark.parametrize(("vector", "word"), [("0.8.2", "nx upgrade"), ("1.0.0", "cannot be migrated")])
def test_a_17_bundle_with_another_pgvector_is_refused(world: pc.PrecheckInputs, vector: str, word: str) -> None:
    control = world.config_dir / "pg-bundle" / "bundle" / "share" / "postgresql" / "extension" / "vector.control"
    control.write_text(f"default_version = '{vector}'\n")
    refusal = _refused(world, "source_tree")
    assert vector in refusal.reason and word in refusal.remedy


def test_an_outdated_17_bundle_is_refused(world: pc.PrecheckInputs) -> None:
    refusal = _refused(_with(world, tree_outdated=lambda config, tag: True), "source_tree")
    assert "nx upgrade" in refusal.remedy


def test_the_default_currency_check_is_the_bundle_refreshs(
    world: pc.PrecheckInputs, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real ``bundle_outdated``: a 17 tree without pg_background is behind."""
    monkeypatch.setenv("NX_LOCAL", "1")
    (world.config_dir / "pg-bundle" / "bundle" / "share" / "postgresql" / "extension" / "pg_background.control").unlink()
    fields = {f.name: getattr(world, f.name) for f in dataclasses.fields(world) if f.name != "tree_outdated"}
    assert "behind" in _refused(pc.PrecheckInputs(**fields), "source_tree").reason


def test_an_external_tablespace_is_refused(world: pc.PrecheckInputs) -> None:
    (world.pgdata / "pg_tblspc" / "16400").mkdir()
    refusal = _refused(world, "tablespaces")
    assert "16400" in refusal.reason and "DROP TABLESPACE" in refusal.remedy


def test_a_prepared_transaction_is_refused(world: pc.PrecheckInputs) -> None:
    query = lambda sql: ["tx-1 (database nexus)"] if "pg_prepared_xacts" in sql else []  # noqa: E731
    refusal = _refused(_with(world, query=query), "prepared_transactions")
    assert "tx-1" in refusal.reason and "ROLLBACK PREPARED" in refusal.remedy


def test_a_replication_slot_is_refused(world: pc.PrecheckInputs) -> None:
    query = lambda sql: ["standby_1"] if "pg_replication_slots" in sql else []  # noqa: E731
    refusal = _refused(_with(world, query=query), "replication_slots")
    assert "standby_1" in refusal.reason and "pg_drop_replication_slot" in refusal.remedy


def test_an_unfinished_reembed_job_is_refused_by_id_with_both_ways_out(world: pc.PrecheckInputs) -> None:
    job = "6f9c1c1e-0000-4000-8000-000000000001 (running, tenant default)"
    refusal = _refused(_with(world, query=lambda sql: [job] if "reembed_jobs" in sql else []), "reembed_jobs")
    assert job in refusal.reason and "Voyage" in refusal.reason
    assert "finish" in refusal.remedy and "nx collection re-embed --abort" in refusal.remedy


def test_a_busy_engine_is_refused(world: pc.PrecheckInputs) -> None:
    refusal = _refused(_with(world, busy_reason=lambda: "the engine reports background work (x)"), "engine_idle")
    assert "background work (x)" in refusal.reason


def test_a_check_that_cannot_look_refuses_and_the_rest_still_run(world: pc.PrecheckInputs) -> None:
    def query(sql: str) -> list[str]:
        raise RuntimeError("connection refused")

    refusals = pc.run_prechecks(_with(world, query=query, euid=0))
    assert [r.check for r in refusals] == ["root", "prepared_transactions", "replication_slots", "reembed_jobs"]
    assert all("could not check" in r.reason and "connection refused" in r.reason for r in refusals[1:])
    assert all("nx daemon service start" in r.remedy for r in refusals[1:])


@pytest.mark.parametrize(("marker", "word"), [(None, "no staged"), ("name=x\n", "not verified")])
def test_a_19_bundle_that_is_not_staged_and_verified_is_refused(
    world: pc.PrecheckInputs, marker: str | None, word: str,
) -> None:
    path = world.next_tree / ".nx_bundle_extracted"
    path.unlink() if marker is None else path.write_text(marker)
    assert word in _refused(world, "target_tree").reason


def test_a_staged_bundle_of_another_major_is_refused(world: pc.PrecheckInputs) -> None:
    assert "PostgreSQL 17" in _refused(_with(world, bin_major=lambda bin_dir: 17), "target_tree").reason


@pytest.mark.parametrize("missing", [*_UPGRADE_TOOLS, "psql", "amcheck"])
def test_an_incomplete_19_bundle_is_refused_by_name(world: pc.PrecheckInputs, missing: str) -> None:
    bundle = world.next_tree / "bundle"
    path = (bundle / "share" / "postgresql" / "extension" / "amcheck.control" if missing == "amcheck"
            else bundle / "bin" / f"{missing}{_EXE}")
    path.unlink()
    assert missing in _refused(world, "target_tree").reason


def _disk_inputs(world: pc.PrecheckInputs, free: int, measured: list[Path]) -> pc.PrecheckInputs:
    """A 10 GiB cluster, a 300 MiB 17 tree and a 400 MiB staged 19 tree, with *free* on the data filesystem."""
    sizes = {world.pgdata: 10 * GIB, world.config_dir / "pg-bundle": 300 * 1024**2, world.next_tree: 400 * 1024**2}

    def free_bytes(path: Path) -> int:
        measured.append(path)
        return free if path == world.pgdata.parent else 100 * GIB

    return _with(world, tree_bytes=sizes.__getitem__, free_bytes=free_bytes)


def test_free_disk_must_hold_the_copy_and_a_gibibyte_when_the_19_tree_is_staged(world: pc.PrecheckInputs) -> None:
    need = 11 * GIB + GIB  # the staged tree is on disk already, so free space no longer includes it
    measured: list[Path] = []
    assert pc.run_prechecks(_disk_inputs(world, need, measured)) == ()
    refusal = _refused(_disk_inputs(world, need - 1, measured), "disk_data")
    assert str(world.pgdata.parent) in refusal.reason
    assert world.pgdata.parent in measured  # where postgres.next is written


def test_free_disk_must_also_hold_the_19_tree_while_it_is_not_staged(world: pc.PrecheckInputs) -> None:
    (world.next_tree / ".nx_bundle_extracted").unlink()
    need = 11 * GIB + 300 * 1024**2 + GIB  # still to be unpacked, taken to be the size of the 17 tree
    measured: list[Path] = []
    assert [r.check for r in pc.run_prechecks(_disk_inputs(world, need, measured))] == ["target_tree"]
    refusals = pc.run_prechecks(_disk_inputs(world, need - 1, measured))
    assert [r.check for r in refusals] == ["target_tree", "disk_data"]
    assert "not yet unpacked" in refusals[1].reason


@pytest.mark.parametrize("recorded", [True, False])
def test_a_copy_an_earlier_run_left_counts_as_free_space(world: pc.PrecheckInputs, recorded: bool) -> None:
    """The next run removes it once these checks pass. A directory no record accounts for is not counted."""
    leftover = world.pgdata.with_name(f"{world.pgdata.name}.next")
    leftover.mkdir()
    if recorded:
        world.config_dir.mkdir(exist_ok=True)
        with ServiceRegistry(dir=world.config_dir, tier="storage_service").try_hold_spawn_lock():
            state.begin(
                world.config_dir, system_identifier="123", source_major=17, target_major=19, data_path=world.pgdata,
                tree_path=world.config_dir / "pg-bundle", data_checksums=True, source_tree_digest="a" * 64,
                source_vector_version="0.8.7",
            )
            state.advance(world.config_dir, state.Phase.ROLLED_BACK)
    need, reclaimable = 11 * GIB + GIB, 4 * GIB
    inputs = _disk_inputs(world, need - reclaimable, [])
    measured = inputs.tree_bytes
    inputs = _with(inputs, tree_bytes=lambda path: reclaimable if path == leftover else measured(path))

    refused_checks = [r.check for r in pc.run_prechecks(inputs)]

    assert ("disk_data" in refused_checks) is not recorded


def _rolled_back_copy(world: pc.PrecheckInputs) -> Path:
    """A 19 data copy beside the 17 one, and the record of the rolled-back run that left it."""
    leftover = world.pgdata.with_name(f"{world.pgdata.name}.next")
    leftover.mkdir()
    world.config_dir.mkdir(exist_ok=True)
    with ServiceRegistry(dir=world.config_dir, tier="storage_service").try_hold_spawn_lock():
        state.begin(
            world.config_dir, system_identifier="123", source_major=17, target_major=19, data_path=world.pgdata,
            tree_path=world.config_dir / "pg-bundle", data_checksums=True, source_tree_digest="a" * 64,
            source_vector_version="0.8.7",
        )
        state.advance(world.config_dir, state.Phase.ROLLED_BACK)
    return leftover


@pytest.mark.parametrize("short", [0, 1])
def test_the_bundle_still_to_be_unpacked_cannot_use_an_earlier_copys_space(world: pc.PrecheckInputs, short: int) -> None:
    """Staging runs before that copy is removed."""
    (world.next_tree / ".nx_bundle_extracted").unlink()
    leftover, tree = _rolled_back_copy(world), 300 * 1024**2
    inputs = _disk_inputs(world, tree - short, [])
    measured = inputs.tree_bytes
    inputs = _with(inputs, tree_bytes=lambda path: 20 * GIB if path == leftover else measured(path))

    refusals = {r.check: r for r in pc.run_prechecks(inputs)}

    assert ("disk_data" in refusals) is bool(short)
    if short:
        assert "is unpacked before the earlier PostgreSQL 19 copy" in refusals["disk_data"].reason


@pytest.mark.parametrize("phase", list(state.Phase))
def test_only_a_copy_the_next_run_removes_counts_as_free(
    world: pc.PrecheckInputs, monkeypatch: pytest.MonkeyPatch, phase: state.Phase,
) -> None:
    leftover = world.pgdata.with_name(f"{world.pgdata.name}.next")
    leftover.mkdir()
    monkeypatch.setattr(pc, "read_state", lambda _dir: SimpleNamespace(phase=phase, data_next_path=leftover))
    need, reclaimable = 11 * GIB + GIB, 4 * GIB
    inputs = _disk_inputs(world, need - reclaimable, [])
    measured = inputs.tree_bytes
    inputs = _with(inputs, tree_bytes=lambda path: reclaimable if path == leftover else measured(path))

    refused_checks = [r.check for r in pc.run_prechecks(inputs)]

    counted = phase is state.Phase.ROLLED_BACK or phase in state.PRE_SWAP_PHASES
    assert ("disk_data" in refused_checks) is not counted


def _other_release(world: pc.PrecheckInputs, free: int, **sizes: int) -> pc.PrecheckInputs:
    """:func:`_disk_inputs` with the pin moved past the release the staged tree came from: staging unpacks again."""
    inputs = _with(_disk_inputs(world, free, []), pinned_tag="engine-service-v1.0.4")
    measured = inputs.tree_bytes
    named = {world.config_dir / name: size for name, size in sizes.items()}
    return _with(inputs, tree_bytes=lambda path: named[path] if path in named else measured(path))


@pytest.mark.parametrize("short", [0, 1])
def test_a_tree_staged_from_another_release_is_counted_as_still_to_be_unpacked(
    world: pc.PrecheckInputs, short: int,
) -> None:
    """Staging unpacks the pinned one beside it (the 17 tree's size), and the old one goes before the copy."""
    need, unpack, old = 11 * GIB + GIB, 300 * 1024**2, 400 * 1024**2
    refusals = {r.check: r for r in pc.run_prechecks(_other_release(world, need + unpack - old - short))}

    assert ("disk_data" in refusals) is bool(short)
    if short:
        assert "not yet unpacked" in refusals["disk_data"].reason


@pytest.mark.parametrize("short", [0, 1])
def test_unpacking_cannot_use_the_space_of_the_tree_it_replaces(world: pc.PrecheckInputs, short: int) -> None:
    unpack = 300 * 1024**2
    inputs = _other_release(world, unpack - short, **{"pg-bundle.next": 20 * GIB})

    refusals = {r.check: r for r in pc.run_prechecks(inputs)}

    assert ("disk_data" in refusals) is bool(short)
    if short:
        assert "staged there from another release" in refusals["disk_data"].reason


@pytest.mark.parametrize("short", [0, 1])
def test_a_tree_this_run_moved_aside_counts_as_free_for_the_copy(world: pc.PrecheckInputs, short: int) -> None:
    """The job drops it just before it copies."""
    (world.config_dir / "pg-bundle.next.replaced").mkdir()
    need, aside = 11 * GIB + GIB, 4 * GIB
    inputs = _disk_inputs(world, need - aside - short, [])
    measured = inputs.tree_bytes
    inputs = _with(inputs, tree_bytes=lambda path: aside if path.name.endswith(".replaced") else measured(path))

    assert ("disk_data" in [r.check for r in pc.run_prechecks(inputs)]) is bool(short)


def test_the_copy_margin_rounds_up(world: pc.PrecheckInputs) -> None:
    sizes = {world.pgdata: 1, world.next_tree: 0}
    inputs = _with(world, tree_bytes=sizes.__getitem__)
    assert pc.run_prechecks(_with(inputs, free_bytes=lambda path: GIB + 2)) == ()
    refusals = pc.run_prechecks(_with(inputs, free_bytes=lambda path: GIB + 1))
    assert [r.check for r in refusals] == ["disk_data"]


def test_a_work_directory_with_no_room_for_logs_is_refused(world: pc.PrecheckInputs) -> None:
    free = {world.work_dir: pc.LOG_SPACE_BYTES - 1}
    refusal = _refused(_with(world, free_bytes=lambda path: free.get(path, 100 * GIB)), "disk_logs")
    assert str(world.work_dir) in refusal.reason


def test_the_disk_probes_measure_a_real_directory(tmp_path: Path) -> None:
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "b" / "f").write_bytes(b"x" * 100_000)
    assert 100_000 <= pc.tree_bytes(tmp_path) < 1_000_000
    assert pc.free_bytes(tmp_path) > 0
    with pytest.raises(OSError):
        pc.tree_bytes(tmp_path / "absent")


def _symlink(link: Path, target: Path, *, directory: bool = True) -> None:
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("this Windows account lacks the symlink privilege")
        raise


def test_a_data_directory_that_is_a_symlink_is_measured_through_it(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "f").write_bytes(b"x" * 100_000)
    link = tmp_path / "postgres"
    _symlink(link, tmp_path / "real")
    assert pc.tree_bytes(link) >= 100_000


# ── what the swap renames ────────────────────────────────────────────────────

_RENAMED = {"data_dir_movable": "postgres", "bundle_root_movable": "pg-bundle"}


@pytest.mark.parametrize(("check", "name"), _RENAMED.items())
def test_a_symlinked_directory_the_swap_renames_is_refused(
    world: pc.PrecheckInputs, tmp_path: Path, check: str, name: str,
) -> None:
    path, real = world.config_dir / name, tmp_path / "elsewhere" / name
    real.parent.mkdir()
    path.rename(real)
    _symlink(path, real)
    refusal = _refused(world, check)
    assert "symlink" in refusal.reason
    assert str(real.resolve()) in refusal.remedy


@pytest.fixture
def posix_world(world: pc.PrecheckInputs) -> pc.PrecheckInputs:
    """Simulate POSIX mount rules while keeping the host binaries used for extraction detection."""
    if sys.platform == "win32":
        for tree in (world.config_dir / "pg-bundle", world.next_tree):
            for tool in (tree / "bundle/bin").glob("*.exe"):
                tool.with_suffix("").touch()
    return _with(world, platform="linux")


@pytest.mark.parametrize(("check", "name"), _RENAMED.items())
def test_a_mount_point_the_swap_renames_is_refused(posix_world: pc.PrecheckInputs, check: str, name: str) -> None:
    mounted = posix_world.config_dir / name

    def stat_path(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        info = os.stat(path, follow_symlinks=follow_symlinks)
        if path != mounted:
            return info
        fields = list(info)
        fields[2] += 1  # st_dev: another filesystem than its parent's
        return os.stat_result(fields)

    refusal = _refused(_with(posix_world, platform="darwin", stat_path=stat_path), check)
    assert "mount point" in refusal.reason
    assert str(mounted.resolve()) in refusal.remedy


@pytest.mark.parametrize(("check", "name"), _RENAMED.items())
def test_a_linux_mount_target_on_the_same_filesystem_is_refused(
    posix_world: pc.PrecheckInputs, tmp_path: Path, check: str, name: str,
) -> None:
    """A bind mount has its parent's device id, so only the mount table shows it."""
    config = tmp_path / "my nexus config"
    posix_world.config_dir.rename(config)
    inputs = _with(posix_world, config_dir=config, pgdata=config / "postgres", next_tree=config / "pg-bundle.next")
    table = _mount_table(config / name)
    assert "my\\040nexus\\040config" in table
    refusal = _refused(_with(inputs, mountinfo=lambda: table), check)
    assert "mount point" in refusal.reason
    assert str((config / name).resolve()) in refusal.remedy


def test_a_mount_above_below_or_beside_a_renamed_directory_is_not_refused(posix_world: pc.PrecheckInputs) -> None:
    config = posix_world.config_dir
    table = _mount_table(config, config / "postgres" / "pg_tblspc", config / "pg-bundle.next", config / "work")
    assert pc.run_prechecks(_with(posix_world, mountinfo=lambda: table)) == ()


def _no_mount_table() -> str:
    raise PermissionError("/proc/self/mountinfo")


@pytest.mark.parametrize("mountinfo", [_no_mount_table, lambda: "", lambda: "22 1 8:1\n"])
def test_a_mount_table_that_cannot_be_read_is_a_refusal(
    posix_world: pc.PrecheckInputs, mountinfo: Callable[[], str],
) -> None:
    refusals = pc.run_prechecks(_with(posix_world, mountinfo=mountinfo))
    assert [r.check for r in refusals] == list(_RENAMED)
    assert all(r.reason.startswith("could not check") for r in refusals)


def test_off_linux_the_mount_table_is_not_read(posix_world: pc.PrecheckInputs) -> None:
    assert pc.run_prechecks(_with(posix_world, platform="darwin", mountinfo=_no_mount_table)) == ()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc/self/mountinfo is Linux's")
def test_the_real_mount_table_lists_the_root() -> None:
    assert "/" in pc.mount_targets(pc.read_mountinfo())


def test_a_symlinked_config_directory_is_refused_for_the_recovery_pair_alone(
    world: pc.PrecheckInputs, tmp_path: Path,
) -> None:
    """A link above the renamed names moves nothing, but the cutover's recovery pair moves need a regular
    directory, so it is refused here and not after the copy."""
    link = tmp_path / "config-link"
    _symlink(link, world.config_dir)
    inputs = _with(
        world, config_dir=link, pgdata=link / "postgres", next_tree=link / "pg-bundle.next",
    )
    refusal = _refused(inputs, "recovery_pair")
    assert "regular directory" in refusal.reason and str(link) in refusal.reason
    assert str(world.config_dir.resolve()) in refusal.remedy


def test_an_absent_directory_is_left_to_the_checks_that_read_it(world: pc.PrecheckInputs) -> None:
    shutil.rmtree(world.config_dir / "pg-bundle")
    assert [r.check for r in pc.run_prechecks(world)] == ["source_tree"]


# ── what the cutover needs, checked before the fence ─────────────────────────


@pytest.mark.parametrize("missing", _SOURCE_TOOLS)
def test_a_17_bundle_without_a_tool_the_migration_runs_from_it_is_refused(
    world: pc.PrecheckInputs, missing: str,
) -> None:
    (world.config_dir / "pg-bundle" / "bundle" / "bin" / f"{missing}{_EXE}").unlink()
    refusal = _refused(world, "source_tree")
    assert missing in refusal.reason
    assert "install-binary engine-service-v1.0.3" in refusal.remedy


def _recovery_file(config: Path, which: str, kind: str) -> Path:
    active = pg_bundle_dest(config)
    directory = active.parent if which == "17" else active.parent / "pg19-pending"
    return directory / (active.name if kind == "archive" else "nexus-pg.meta.json")


@pytest.mark.parametrize("damage", ["missing", "other bytes"])
@pytest.mark.parametrize("kind", ["archive", "receipt"])
@pytest.mark.parametrize("which", ["17", "19"])
def test_a_recovery_pair_the_cutover_cannot_move_is_refused(
    world: pc.PrecheckInputs, which: str, kind: str, damage: str,
) -> None:
    path = _recovery_file(world.config_dir, which, kind)
    if damage == "missing":
        path.unlink()
    elif kind == "archive":
        path.write_bytes(b"another archive")
    else:
        path.write_text(json.dumps({"asset": pg_bundle_asset_name(), "sha256": "c" * 64}))
    refusal = _refused(world, "recovery_pair")
    assert str(path.parent) in refusal.reason
    assert "install-binary engine-service-v1.0.3" in refusal.remedy


def test_a_17_bundle_whose_marker_records_no_digest_cannot_be_matched_to_its_archive(
    world: pc.PrecheckInputs,
) -> None:
    (world.config_dir / "pg-bundle" / ".nx_bundle_extracted").write_text("name=nexus-pg.txz\nsize=1\n")
    assert "digest" in _refused(world, "recovery_pair").reason


@pytest.mark.parametrize("credentials", [None, "PG_PORT=55432\n", "PG_PORT=55432\nPG_SUPERUSER_PASS=\n"])
def test_no_recorded_superuser_password_is_refused(world: pc.PrecheckInputs, credentials: str | None) -> None:
    path = world.config_dir / "pg_credentials"
    path.unlink() if credentials is None else path.write_text(credentials)
    refusal = _refused(world, "superuser_password")
    assert "PG_SUPERUSER_PASS" in refusal.reason and str(path) in refusal.reason
    assert "nx init" in refusal.remedy


@pytest.mark.parametrize("name", ["postgres.pg17", "pg-bundle.pg17"])
@pytest.mark.parametrize("kind", ["directory", "file", "dangling link"])
def test_an_occupied_retained_copy_name_is_refused_by_path(
    world: pc.PrecheckInputs, tmp_path: Path, name: str, kind: str,
) -> None:
    path = world.config_dir / name
    if kind == "directory":
        path.mkdir()
    elif kind == "file":
        path.write_text("")
    else:
        _symlink(path, tmp_path / "gone", directory=False)
    refusal = _refused(world, "retained_copy")
    assert str(path) in refusal.reason and str(path) in refusal.remedy


# ── against a real cluster ───────────────────────────────────────────────────


@pytest.fixture(scope="module")
def cluster() -> Iterator[tuple[Path, Path]]:
    """``(pgdata, bin_dir)`` of a running cluster that allows prepared transactions and replication slots."""
    if sys.platform == "win32":
        pytest.skip("this cluster connects over a Unix socket in PGDATA")
    with substrate.throwaway_pg_cluster(prefix="nx_prechk_") as pgdata:
        bin_dir = substrate._pg_bin()  # noqa: SLF001 — the bundle the cluster above was made from
        with (pgdata / "postgresql.conf").open("a") as conf:
            conf.write("wal_level = replica\nmax_wal_senders = 2\nmax_replication_slots = 2\n"
                       "max_prepared_transactions = 2\n")
        _bundle_run(
            [str(bin_dir / "pg_ctl"), "-D", str(pgdata), "-l", str(pgdata / "pg.log"), "-m", "fast", "-w", "restart"],
        )
        _sql((pgdata, bin_dir), "CREATE DATABASE nexus")
        ns = "{http://www.liquibase.org/xml/ns/dbchangelog}"
        changes = [change.findtext(f"{ns}sql") for change in ET.parse(_REEMBED_CHANGELOG).getroot().iter(f"{ns}changeSet")]
        _sql((pgdata, bin_dir), "CREATE SCHEMA nexus", *changes, database="nexus")
        yield pgdata, bin_dir


def _bundle_run(argv: list[str]) -> None:
    """Run a bundle binary with its own libraries on the loader path (the bundle carries no RPATH). No pipes:
    a restarted postmaster would inherit them."""
    subprocess.run(  # noqa: S603 — fixed argv from the test's own PG bundle
        argv, env=pg_provision._bundle_lib_env(argv, None),  # noqa: SLF001 — the product's own loader rule
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=60,
    )


def _live(world: pc.PrecheckInputs, cluster: tuple[Path, Path]) -> pc.PrecheckInputs:
    pgdata, bin_dir = cluster
    query = pc.psql_query(bin_dir / "psql", host=str(pgdata), port=5432, user=getpass.getuser(), password=None)
    # The cluster's own directory for the tablespace check; the version marker stays the fake world's 17.
    (world.pgdata / "pg_tblspc").rmdir()
    (world.pgdata / "pg_tblspc").symlink_to(pgdata / "pg_tblspc", target_is_directory=True)
    return _with(world, query=query)


def _sql(cluster: tuple[Path, Path], *statements: str, database: str = "postgres") -> None:
    pgdata, bin_dir = cluster
    commands = [arg for statement in statements for arg in ("-c", statement)]
    _bundle_run(
        [str(bin_dir / "psql"), "-X", "-w", "-v", "ON_ERROR_STOP=1", "-h", str(pgdata), "-d", database, *commands],
    )


def test_live_a_clean_cluster_passes(world: pc.PrecheckInputs, cluster: tuple[Path, Path]) -> None:
    assert pc.run_prechecks(_live(world, cluster)) == ()


def test_live_a_prepared_transaction_is_refused(world: pc.PrecheckInputs, cluster: tuple[Path, Path]) -> None:
    _sql(cluster, "BEGIN", "CREATE TABLE precheck_2pc (i int)", "PREPARE TRANSACTION 'precheck-tx'")
    try:
        assert "precheck-tx" in _refused(_live(world, cluster), "prepared_transactions").reason
    finally:
        _sql(cluster, "ROLLBACK PREPARED 'precheck-tx'")


def test_live_a_replication_slot_is_refused(world: pc.PrecheckInputs, cluster: tuple[Path, Path]) -> None:
    _sql(cluster, "SELECT pg_create_physical_replication_slot('precheck_slot')")
    try:
        assert "precheck_slot" in _refused(_live(world, cluster), "replication_slots").reason
    finally:
        _sql(cluster, "SELECT pg_drop_replication_slot('precheck_slot')")


def test_live_an_external_tablespace_is_refused(world: pc.PrecheckInputs, cluster: tuple[Path, Path]) -> None:
    location = Path(tempfile.mkdtemp(prefix="nx_prechk_ts_", dir=cluster[0].parent))
    try:
        _sql(cluster, f"CREATE TABLESPACE precheck_ts LOCATION '{location}'")
        try:
            _refused(_live(world, cluster), "tablespaces")
        finally:
            _sql(cluster, "DROP TABLESPACE precheck_ts")
    finally:
        shutil.rmtree(location, ignore_errors=True)


def test_live_a_stopped_server_is_refused_not_passed(
    world: pc.PrecheckInputs, cluster: tuple[Path, Path], tmp_path: Path,
) -> None:
    query = pc.psql_query(cluster[1] / "psql", host=str(tmp_path), port=5432, user=getpass.getuser(), password=None)
    refusals = pc.run_prechecks(_with(world, query=query))
    assert [r.check for r in refusals] == ["prepared_transactions", "replication_slots", "reembed_jobs"]
    assert all("could not check" in r.reason for r in refusals)


def _job(cluster: tuple[Path, Path], state: str) -> str:
    job_id = str(uuid.uuid4())
    _sql(
        cluster,
        "INSERT INTO nexus.reembed_jobs (tenant_id, job_id, source_collection, target_collection, state, "
        f"started_at, updated_at) VALUES ('default', '{job_id}', 'source-{job_id}', 'target', '{state}', now(), now())",
        database="nexus",
    )
    return job_id


@pytest.fixture
def no_jobs(cluster: tuple[Path, Path]) -> Iterator[tuple[Path, Path]]:
    yield cluster
    _sql(cluster, "DELETE FROM nexus.reembed_jobs", database="nexus")


@pytest.mark.parametrize("state", _UNFINISHED)
def test_live_an_unfinished_reembed_job_is_refused(
    world: pc.PrecheckInputs, no_jobs: tuple[Path, Path], state: str,
) -> None:
    job_id = _job(no_jobs, state)
    reason = _refused(_live(world, no_jobs), "reembed_jobs").reason
    assert job_id in reason and state in reason


def test_live_finished_reembed_jobs_are_not_refused(world: pc.PrecheckInputs, no_jobs: tuple[Path, Path]) -> None:
    for state in _FINISHED:
        _job(no_jobs, state)
    assert pc.run_prechecks(_live(world, no_jobs)) == ()


def test_live_a_role_that_row_security_would_blind_is_refused_not_passed(
    world: pc.PrecheckInputs, no_jobs: tuple[Path, Path],
) -> None:
    """The table is under forced row-level security: a role without a bypass sees no rows, which would read as no
    jobs."""
    _job(no_jobs, "running")
    pgdata, bin_dir = no_jobs
    _sql(
        no_jobs, "CREATE ROLE precheck_reader LOGIN", "GRANT USAGE ON SCHEMA nexus TO precheck_reader",
        "GRANT SELECT ON nexus.reembed_jobs TO precheck_reader", database="nexus",
    )
    try:
        query = pc.psql_query(bin_dir / "psql", host=str(pgdata), port=5432, user="precheck_reader", password=None)
        refusal = _refused(_with(_live(world, no_jobs), query=query), "reembed_jobs")
        assert "could not check" in refusal.reason and "row-level security" in refusal.reason
    finally:
        _sql(no_jobs, "DROP OWNED BY precheck_reader", "DROP ROLE precheck_reader", database="nexus")
