# SPDX-License-Identifier: AGPL-3.0-or-later
"""Staging the pinned PostgreSQL 19 bundle beside the live 17 tree (nexus-3rc7t.7).

Real tarballs and real files under ``tmp_path``; the release download and the trial start are stubbed (the trial needs a
real PostgreSQL, ``test_pg_bundle_probe``), except the verification tests, which run the real sha256 and signature
gates over a local release."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from nexus.daemon import binary_install as b
from nexus.daemon import pg_bundle_next, pg_bundle_probe
from nexus.daemon.pg_bundle_source import PG17_SOURCE_TAG, bundle_source
from nexus.db import pg_bundle
from tests._fence_home import _windows_link
from tests._module_seam import setattr_in
from tests.daemon._pg_bundle_world import _EXE, _pg_ctl_runs_its_script, _txz, world  # noqa: F401 - fixtures

_TAG = "engine-service-v1.0.3"
_DEFAULT = b.pg_bundle_asset_name()
_REAL_FETCH = b._fetch_verified  # before the world fixture replaces it
_SENTINEL = "left-by-the-test"


@pytest.fixture(autouse=True)
def _no_overrides(monkeypatch):
    for name in ("NEXUS_PG_BIN", "NEXUS_PG_BUNDLE", "NEXUS_SERVICE_TAG"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def trials(monkeypatch) -> list[Path]:
    """The bin directories the trial start was asked to prove."""
    seen: list[Path] = []
    monkeypatch.setattr(pg_bundle_probe, "probe_bundle", lambda bins, work_dir: seen.append(bins.bin_dir))
    return seen


def _bundle19(
    work: Path, name: str = "pg19.txz", *, pg_version: str = "19.0", background: bool = True,
    without: tuple[str, ...] = (), note: str = "",
) -> Path:
    """The world's synthetic bundle plus what a PostgreSQL 19 bundle also carries; *without* leaves parts out."""
    archive = _txz(work, name, background=background, pg_version=pg_version, vector="1.0.0", variant=note)
    bundle = work / f"_stage_{name}" / "bundle"
    (bundle / "bin" / f"pg_controldata{_EXE}").write_text("", encoding="utf-8")
    (bundle / "share" / "postgresql" / "extension" / "amcheck.control").write_text(
        "default_version = '1.5'\n", encoding="utf-8",
    )
    for part in without:
        if part == "amcheck":
            (bundle / "share" / "postgresql" / "extension" / "amcheck.control").unlink()
        else:
            (bundle / "bin" / f"{part}{_EXE}").unlink()
    with tarfile.open(archive, "w:xz") as tf:
        tf.add(bundle, arcname="bundle")
    return archive


def _release(world, **kw) -> Path:
    """Publish a PostgreSQL 19 default asset in the world's release."""
    shutil.rmtree(world.release / f"_stage_{_DEFAULT}", ignore_errors=True)
    world.shipped = _bundle19(world.release, _DEFAULT, **kw)
    return world.shipped


def _install_17(world) -> None:
    """A refreshed 17 install: extracted tree, data directory and recovery pair."""
    world.install_old(cluster="17", background=True, vector="0.8.7")
    service = world.cfg / "service"
    service.mkdir()
    (service / _DEFAULT).write_bytes(b"the 17 recovery archive")
    (service / "nexus-pg.meta.json").write_text('{"tag": "engine-service-v1.0.2"}', encoding="utf-8")


def _snapshot(config_dir: Path) -> dict[str, str]:
    """Every file and directory under *config_dir* that staging must not touch, with each file's digest."""
    owned = (config_dir / "pg-bundle.next", config_dir / "service" / "pg19-pending")
    return {
        p.relative_to(config_dir).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "dir"
        for p in config_dir.rglob("*")
        if not any(p == o or p.is_relative_to(o) for o in owned)
    }


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _next(world) -> Path:
    return world.cfg / "pg-bundle.next"


def _pending(world) -> Path:
    return world.cfg / "service" / "pg19-pending"


# ── which asset ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("cluster", ["17", "16", None])
def test_target_19_gives_the_default_asset_whatever_the_cluster_major(world, cluster):
    if cluster is not None:
        (world.cfg / "postgres").mkdir()
        (world.cfg / "postgres" / "PG_VERSION").write_text(cluster + "\n", encoding="utf-8")

    source = bundle_source(world.cfg, _TAG, target_major=19)

    assert (source.tag, source.asset, source.pg_major, source.vector) == (_TAG, _DEFAULT, 19, None)


def test_without_a_target_a_17_cluster_still_takes_the_17_variant(world):
    (world.cfg / "postgres").mkdir()
    (world.cfg / "postgres" / "PG_VERSION").write_text("17\n", encoding="utf-8")

    source = bundle_source(world.cfg, _TAG)

    assert (source.tag, source.pg_major) == (PG17_SOURCE_TAG, 17)
    assert source.asset != _DEFAULT


@pytest.mark.parametrize("tag", ["engine-service-v0.1.217", "engine-service-v1.0.3-rc1"])
def test_target_19_refuses_a_tag_without_a_postgresql_19_default(world, tag):
    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="PostgreSQL 19"):
        bundle_source(world.cfg, tag, target_major=19)


@pytest.mark.parametrize("major", [0, 17, 18, 20])
def test_a_target_other_than_19_is_an_error(world, major):
    with pytest.raises(ValueError, match="19"):
        bundle_source(world.cfg, _TAG, target_major=major)


# ── staging ──────────────────────────────────────────────────────────────────


def _alias(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        _windows_link(link, target)
        assert link.is_junction()
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("slot", ["config", "service", "pending", "next", "replaced"])
def test_staging_refuses_an_alias_before_any_download_or_cleanup(world, trials, slot, dead_pid):
    """nexus-3rc7t.32. An alias can lead straight to the 17 marker or recovery pair."""
    _install_17(world)
    _release(world)
    cfg = world.cfg
    service = cfg / "service"
    marker = world.root / pg_bundle._EXTRACT_MARKER
    protected = (marker, service / _DEFAULT, service / "nexus-pg.meta.json")
    before = [file.read_bytes() for file in protected]
    if slot == "config":
        cfg = world.work / "alias"
        link, target = cfg, world.cfg
    elif slot == "service":
        link, target = service, service.rename(world.work / "actual-service")
    elif slot == "pending":
        link, target = _pending(world), service
    else:
        link, target = (_next(world) if slot == "next" else _replaced(world)), world.root
    _alias(link, target)
    stale = _left_download(world, f"nx_stage_pg19_{dead_pid}-leftover")

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="symlink|junction"):
        pg_bundle_next.stage_next(cfg, tag=_TAG)

    assert [file.read_bytes() for file in protected] == before
    assert stale.is_dir() and link.is_dir()
    assert world.fetched == [] and trials == []


@pytest.mark.parametrize("cleanup", [pg_bundle_next.restore_replaced, pg_bundle_next.drop_replaced])
def test_cleanup_cannot_discard_a_live_bundle_via_the_replaced_slot(world, cleanup):
    _install_17(world)
    marker = world.root / pg_bundle._EXTRACT_MARKER
    original = marker.read_bytes()
    _alias(_replaced(world), world.root)
    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="symlink|junction"):
        cleanup(world.cfg)
    assert marker.read_bytes() == original


def test_staging_puts_a_19_tree_beside_the_17_one_and_changes_nothing_else(world, trials):
    _install_17(world)
    published = _release(world)
    before = _snapshot(world.cfg)

    staged = pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert _snapshot(world.cfg) == before
    assert staged.root == _next(world)
    assert staged.bin_dir == _next(world) / "bundle" / "bin"
    assert (staged.tag, staged.sha256, staged.reused) == (_TAG, _sha(published), False)
    assert (_next(world) / pg_bundle._EXTRACT_MARKER).read_text(encoding="utf-8") == f"sha256={_sha(published)}\n"
    assert staged.archive == _pending(world) / _DEFAULT
    assert _sha(staged.archive) == _sha(published)
    sidecar = (_pending(world) / "nexus-pg.meta.json").read_text(encoding="utf-8")
    assert _TAG in sidecar and _sha(published) in sidecar
    assert world.fetched == [(_TAG, _DEFAULT)]
    assert world.identities == [None]  # the default signing identity, as install_pg_bundle asks for
    assert trials == [staged.bin_dir]
    assert world.stops == []


def test_a_staged_tree_is_recognised_only_for_the_release_it_came_from(world, trials):
    """What the disk precheck asks before it counts a second tree, over the receipt staging really writes."""
    _install_17(world)
    _release(world)
    assert not pg_bundle_next.staged_is_from(world.cfg, _TAG)

    pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert pg_bundle_next.staged_is_from(world.cfg, _TAG)
    assert not pg_bundle_next.staged_is_from(world.cfg, "engine-service-v1.0.4")
    assert not pg_bundle_next.staged_is_from(world.cfg, "engine-service-v0.1.217")
    assert not pg_bundle_next.staged_is_from(world.cfg, None)
    (_pending(world) / "nexus-pg.meta.json").write_text("[]", encoding="utf-8")
    assert not pg_bundle_next.staged_is_from(world.cfg, _TAG)


def test_the_marker_is_written_only_after_the_trial_start(world, monkeypatch):
    _install_17(world)
    _release(world)
    marked_during_trial: list[bool] = []
    monkeypatch.setattr(
        pg_bundle_probe, "probe_bundle",
        lambda bins, work_dir: marked_during_trial.append((_next(world) / pg_bundle._EXTRACT_MARKER).exists()),
    )

    pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert marked_during_trial == [False]


def test_a_second_run_with_the_same_bytes_does_nothing(world, trials):
    _install_17(world)
    _release(world)
    first = pg_bundle_next.stage_next(world.cfg, tag=_TAG)
    (_next(world) / _SENTINEL).write_text("", encoding="utf-8")

    again = pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert again.reused and again.sha256 == first.sha256
    assert (_next(world) / _SENTINEL).exists()
    assert len(world.downloads) == 1
    assert len(trials) == 1


@pytest.mark.parametrize("damage", ["gone", "changed", "no_sidecar"])
def test_a_damaged_download_is_fetched_again_and_the_same_bytes_keep_the_tree(world, trials, damage):
    _install_17(world)
    published = _release(world)
    staged = pg_bundle_next.stage_next(world.cfg, tag=_TAG)
    (_next(world) / _SENTINEL).write_text("", encoding="utf-8")
    if damage == "gone":
        staged.archive.unlink()
    elif damage == "changed":
        staged.archive.write_bytes(b"not the bundle")
    else:
        (_pending(world) / "nexus-pg.meta.json").unlink()

    again = pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert len(world.downloads) == 2
    assert _sha(again.archive) == _sha(published)
    assert again.reused and (_next(world) / _SENTINEL).exists()
    assert len(trials) == 1


def test_another_release_replaces_the_staged_tree(world, trials):
    _install_17(world)
    _release(world)
    pg_bundle_next.stage_next(world.cfg, tag="engine-service-v1.0.2")
    (_next(world) / _SENTINEL).write_text("", encoding="utf-8")
    newer = _release(world, note="a later build")

    staged = pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert not staged.reused and staged.sha256 == _sha(newer)
    assert not (_next(world) / _SENTINEL).exists()
    assert world.fetched[-1] == (_TAG, _DEFAULT)
    assert len(trials) == 2


def test_a_partial_tree_without_a_marker_is_discarded_and_restaged(world, trials):
    _install_17(world)
    _release(world)
    (_next(world) / "bundle" / "bin").mkdir(parents=True)
    (_next(world) / _SENTINEL).write_text("", encoding="utf-8")

    staged = pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert not staged.reused
    assert not (_next(world) / _SENTINEL).exists()
    assert pg_bundle.is_bundle_extracted(_next(world))


def test_a_marked_tree_that_lost_a_tool_is_restaged(world, trials):
    _install_17(world)
    _release(world)
    staged = pg_bundle_next.stage_next(world.cfg, tag=_TAG)
    (staged.bin_dir / f"pg_upgrade{_EXE}").unlink()

    again = pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert not again.reused
    assert (again.bin_dir / f"pg_upgrade{_EXE}").is_file()
    assert len(trials) == 2


def _replaced(world) -> Path:
    return world.cfg / "pg-bundle.next.replaced"


def _staged_then_a_later_release(world, **later) -> None:
    """A staged tree of one release, marked with a sentinel, and another release published after it."""
    _install_17(world)
    _release(world)
    pg_bundle_next.stage_next(world.cfg, tag="engine-service-v1.0.2")
    (_next(world) / _SENTINEL).write_text("", encoding="utf-8")
    _release(world, note="a later build", **later)


def test_the_tree_another_release_replaces_can_be_put_back(world, trials):
    _staged_then_a_later_release(world)
    assert not pg_bundle_next.stage_next(world.cfg, tag=_TAG).reused

    assert pg_bundle_next.restore_replaced(world.cfg)

    assert (_next(world) / _SENTINEL).exists() and not _replaced(world).exists()
    assert not pg_bundle_next.restore_replaced(world.cfg)
    assert (_next(world) / _SENTINEL).exists()


def test_dropping_the_replaced_tree_keeps_the_new_one(world, trials):
    _staged_then_a_later_release(world)
    pg_bundle_next.stage_next(world.cfg, tag=_TAG)
    assert (_replaced(world) / _SENTINEL).exists()

    pg_bundle_next.drop_replaced(world.cfg)

    assert not _replaced(world).exists() and pg_bundle.is_bundle_extracted(_next(world))
    assert not pg_bundle_next.restore_replaced(world.cfg)
    assert not (_next(world) / _SENTINEL).exists()


@pytest.mark.parametrize(
    "later", [{"pg_version": "17.12"}, {"without": ("pg_upgrade",)}], ids=["another-major", "a-part-missing"],
)
def test_a_release_that_is_refused_keeps_the_staged_tree(world, trials, later):
    _staged_then_a_later_release(world, **later)

    with pytest.raises(pg_bundle.PgBundleSwapRefused):
        pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert (_next(world) / _SENTINEL).exists() and pg_bundle.is_bundle_extracted(_next(world))
    assert not _replaced(world).exists()


def test_a_tree_a_killed_run_left_aside_is_used_again(world, trials):
    """Killed while the other release was unpacking: the next call for the first bytes finds them aside."""
    _install_17(world)
    first = _release(world).read_bytes()
    pg_bundle_next.stage_next(world.cfg, tag="engine-service-v1.0.2")
    (_next(world) / _SENTINEL).write_text("", encoding="utf-8")
    _release(world, note="a later build")
    pg_bundle_next.stage_next(world.cfg, tag=_TAG)
    shutil.rmtree(_next(world))
    _release(world).write_bytes(first)

    again = pg_bundle_next.stage_next(world.cfg, tag="engine-service-v1.0.2")

    assert again.reused and (_next(world) / _SENTINEL).exists()
    assert not _replaced(world).exists()


def test_a_replaced_tree_half_removed_is_not_put_back(world, trials, monkeypatch):
    _staged_then_a_later_release(world)
    pg_bundle_next.stage_next(world.cfg, tag=_TAG)
    real, calls = shutil.rmtree, []

    def _dies_once(*a, **kw):
        calls.append(a)
        if len(calls) == 1:
            raise OSError("killed while removing")
        real(*a, **kw)

    setattr_in(monkeypatch, pg_bundle_next, "shutil.rmtree", _dies_once)
    with pytest.raises(OSError, match="killed while removing"):
        pg_bundle_next.drop_replaced(world.cfg)

    assert not pg_bundle_next.restore_replaced(world.cfg)

    assert not _replaced(world).exists() and pg_bundle.is_bundle_extracted(_next(world))
    assert not (_next(world) / _SENTINEL).exists()


def test_a_removal_that_dies_part_way_leaves_no_marker_to_trust(world, trials, monkeypatch):
    _install_17(world)
    _release(world)
    staged = pg_bundle_next.stage_next(world.cfg, tag="engine-service-v1.0.2")
    (staged.bin_dir / f"pg_upgrade{_EXE}").unlink()  # not worth keeping: it is removed, not moved aside
    _release(world, note="a later build")

    def _dies(*_a, **_kw):
        raise OSError("killed while removing")

    setattr_in(monkeypatch, pg_bundle_next, "shutil.rmtree", _dies)

    with pytest.raises(OSError, match="killed while removing"):
        pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert not (_next(world) / pg_bundle._EXTRACT_MARKER).exists()


@pytest.mark.parametrize(
    ("part", "background"),
    [("pg_upgrade", True), ("vacuumdb", True), ("pg_controldata", True), ("amcheck", True), ("pg_background", False)],
)
def test_a_tree_missing_a_required_part_is_refused(world, trials, part, background):
    _install_17(world)
    _release(world, background=background, without=() if part == "pg_background" else (part,))
    before = _snapshot(world.cfg)

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match=part):
        pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert not _next(world).exists()
    assert _snapshot(world.cfg) == before
    assert trials == []


def test_a_bundle_that_is_not_postgresql_19_is_refused(world, trials):
    _install_17(world)
    _release(world, pg_version="17.12")

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="PostgreSQL 19"):
        pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert not _next(world).exists()
    assert trials == []


#: What a tree's ``pg_ctl --version`` may answer that is not 19: two other majors, and nothing a version can be read
#: from.
_NOT_19 = ["17.12", "20.0", "unknown"]


def test_a_bundle_that_reports_no_version_is_refused(world, trials):
    _install_17(world)
    _release(world, pg_version="unknown")

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="reports no version"):
        pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert not _next(world).exists()
    assert trials == []


@pytest.mark.parametrize("actual", _NOT_19)
def test_a_marked_tree_that_holds_another_major_is_not_reused(world, trials, actual):
    """The marker names these bytes; the programs in the tree say otherwise."""
    _install_17(world)
    _release(world)
    staged = pg_bundle_next.stage_next(world.cfg, tag=_TAG)
    (staged.bin_dir / "pg_ctl.py").write_text(f'print("pg_ctl (PostgreSQL) {actual}")\n', encoding="utf-8")
    (_next(world) / _SENTINEL).write_text("", encoding="utf-8")

    again = pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert not again.reused
    assert not (_next(world) / _SENTINEL).exists()
    assert pg_bundle.bundle_major(again.bin_dir) == 19
    assert len(trials) == 2


@pytest.mark.parametrize("actual", _NOT_19)
def test_a_cached_19_bundle_that_holds_another_major_is_refused(world, trials, actual):
    """A stale cache: the download, its receipt and the marked tree all agree, and none of it is PostgreSQL 19."""
    _install_17(world)
    _release(world)
    staged = pg_bundle_next.stage_next(world.cfg, tag=_TAG)
    wrong = _release(world, pg_version=actual)
    staged.archive.write_bytes(wrong.read_bytes())
    receipt = _pending(world) / "nexus-pg.meta.json"
    meta = json.loads(receipt.read_text(encoding="utf-8"))
    receipt.write_text(json.dumps({**meta, "sha256": _sha(wrong)}), encoding="utf-8")
    (staged.bin_dir / "pg_ctl.py").write_text(f'print("pg_ctl (PostgreSQL) {actual}")\n', encoding="utf-8")
    (_next(world) / pg_bundle._EXTRACT_MARKER).write_text(f"sha256={_sha(wrong)}\n", encoding="utf-8")

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="PostgreSQL 19"):
        pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert not _next(world).exists()
    assert len(world.downloads) == 1  # it was the cache that was refused
    assert len(trials) == 1


@pytest.mark.parametrize("failure", [RuntimeError("psql failed: no vector"), KeyboardInterrupt()])
def test_a_trial_start_that_does_not_finish_leaves_no_staged_tree(world, monkeypatch, failure):
    _install_17(world)
    _release(world)
    before = _snapshot(world.cfg)

    def _fails(bins, work_dir):
        raise failure

    monkeypatch.setattr(pg_bundle_probe, "probe_bundle", _fails)

    with pytest.raises(type(failure)):
        pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert not _next(world).exists()
    assert _snapshot(world.cfg) == before

    monkeypatch.setattr(pg_bundle_probe, "probe_bundle", lambda bins, work_dir: None)
    assert not pg_bundle_next.stage_next(world.cfg, tag=_TAG).reused
    assert len(world.downloads) == 1  # the verified download was kept


@pytest.mark.parametrize("name", ["NEXUS_PG_BIN", "NEXUS_PG_BUNDLE"])
def test_an_override_is_refused_before_any_download(world, trials, monkeypatch, name):
    _install_17(world)
    _release(world)
    # Naming the install's own tree or archive is refused too: the job runs the managed pair only.
    monkeypatch.setenv(name, str(world.root / "bundle" / "bin") if name == "NEXUS_PG_BIN" else str(world.shipped))
    before = _snapshot(world.cfg)

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match=name):
        pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert world.downloads == []
    assert not _next(world).exists()
    assert not _pending(world).exists()
    assert _snapshot(world.cfg) == before


def test_the_pinned_tag_is_asked_when_none_is_given(world, trials, monkeypatch):
    _install_17(world)
    _release(world)
    monkeypatch.setattr(b, "PINNED_SERVICE_TAG", _TAG)

    assert pg_bundle_next.stage_next(world.cfg).tag == _TAG
    assert world.fetched == [(_TAG, _DEFAULT)]


def test_no_configured_tag_is_refused(world, monkeypatch):
    monkeypatch.setattr(b, "PINNED_SERVICE_TAG", None)

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="NEXUS_SERVICE_TAG"):
        pg_bundle_next.stage_next(world.cfg)

    assert world.downloads == []


# ── downloads a killed run left ──────────────────────────────────────────────


def _left_download(world, name: str) -> Path:
    """A download directory as a run that was killed, or is still going, has it."""
    left = _pending(world) / name
    left.mkdir(parents=True)
    (left / _DEFAULT).write_bytes(b"part of a download")
    return left


@pytest.fixture
def dead_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    return child.pid


@pytest.fixture
def live_pid():
    """Another process that is running for as long as the test is."""
    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    yield child.pid
    child.communicate()


def test_a_download_directory_whose_process_is_gone_is_removed(world, trials, dead_pid):
    _install_17(world)
    _release(world)
    dead = _left_download(world, f"nx_stage_pg19_{dead_pid}-abcd1234")
    nameless = _left_download(world, "nx_stage_pg19_abcd1234")  # no owner to wait for

    pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert not dead.exists() and not nameless.exists()


def test_a_download_directory_of_a_live_process_is_left_alone(world, trials, live_pid):
    _install_17(world)
    _release(world)
    live = _left_download(world, f"nx_stage_pg19_{live_pid}-abcd1234")

    pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert (live / _DEFAULT).read_bytes() == b"part of a download"


def test_a_run_that_reuses_its_download_sweeps_too_and_keeps_the_pair(world, trials, dead_pid):
    _install_17(world)
    _release(world)
    staged = pg_bundle_next.stage_next(world.cfg, tag=_TAG)
    dead = _left_download(world, f"nx_stage_pg19_{dead_pid}-abcd1234")

    assert pg_bundle_next.stage_next(world.cfg, tag=_TAG).reused

    assert not dead.exists()
    assert sorted(p.name for p in _pending(world).iterdir()) == sorted([staged.archive.name, "nexus-pg.meta.json"])


def test_a_download_in_flight_is_named_for_its_process(world, trials, monkeypatch):
    """The sweep reads the owner from the name, so what stage_next creates has to carry it."""
    _install_17(world)
    _release(world)
    fetch, names = b._fetch_verified, []

    def _fetch(tag, name, tmp, checker, **kw):
        names.append(tmp.name)
        return fetch(tag, name, tmp, checker, **kw)

    monkeypatch.setattr(b, "_fetch_verified", _fetch)

    pg_bundle_next.stage_next(world.cfg, tag=_TAG)

    assert len(names) == 1 and names[0].startswith(f"nx_stage_pg19_{os.getpid()}-")


# ── verification ─────────────────────────────────────────────────────────────


class _Checker:
    def __init__(self, *, accept: bool) -> None:
        self.accept = accept
        self.identities: list[str] = []

    def check(self, *, asset_bytes: bytes, bundle_bytes: bytes, identity_regexp: str, issuer: str) -> None:
        self.identities.append(identity_regexp)
        if not self.accept:
            raise RuntimeError("signed by somebody else")


def _serve(world, monkeypatch, *, digest: str | None = None) -> None:
    """The real verified fetch over a local release: only the transfer is replaced."""
    archive = world.shipped
    served = {
        "": archive.read_bytes(),
        ".sha256": f"{digest or _sha(archive)}  {_DEFAULT}\n".encode(),
        ".sigstore.json": b"{}",
    }
    monkeypatch.setattr(b, "_fetch_verified", _REAL_FETCH)
    monkeypatch.setattr(
        b, "_download", lambda url, dest, **_kw: dest.write_bytes(served[url.rsplit("/", 1)[-1][len(_DEFAULT):]]),
    )


def test_the_real_gates_pass_a_good_release(world, trials, monkeypatch):
    _install_17(world)
    _release(world)
    _serve(world, monkeypatch)
    checker = _Checker(accept=True)

    staged = pg_bundle_next.stage_next(world.cfg, tag=_TAG, checker=checker)

    assert checker.identities == [b.CERT_IDENTITY_REGEXP]
    assert pg_bundle.is_bundle_extracted(staged.root)


@pytest.mark.parametrize(("digest", "accept"), [("0" * 64, True), (None, False)])
def test_a_download_that_fails_a_gate_places_nothing(world, trials, monkeypatch, digest, accept):
    _install_17(world)
    _release(world)
    _serve(world, monkeypatch, digest=digest)
    before = _snapshot(world.cfg)

    with pytest.raises(b.BinaryVerificationError):
        pg_bundle_next.stage_next(world.cfg, tag=_TAG, checker=_Checker(accept=accept))

    assert not _next(world).exists()
    assert list(_pending(world).iterdir()) == []
    assert _snapshot(world.cfg) == before


# ── the swap guard stays ─────────────────────────────────────────────────────


@pytest.mark.parametrize("swap", [pg_bundle.extract_bundle, pg_bundle.prestage_bundle])
def test_the_bundle_swap_still_refuses_17_to_19(world, swap):
    _install_17(world)
    archive = _release(world)
    marker = world.marker()

    with pytest.raises(pg_bundle.PgBundleMajorChangeError):
        swap(archive, world.root)

    assert world.marker() == marker
    assert not pg_bundle.staging_dir(world.root).exists()
