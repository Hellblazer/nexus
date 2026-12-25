# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ordinary engine upgrades cannot migrate a local PostgreSQL cluster (RDR-272)."""
import shutil
import tarfile
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from click.testing import CliRunner

from nexus.commands.daemon import service_install_binary_cmd
from nexus.daemon import binary_install, pg_bundle_refresh, storage_service_daemon
from nexus.daemon.replace_quiesce import default_ops
from nexus.db import pg_bundle, pg_provision
from tests.daemon._pg_bundle_world import (  # noqa: F401 - fixtures
    _BOTH_PINS, _PINNED_TAG, _converge, _pg_ctl_runs_its_script, _pin, _txz, world,
)


def _cluster(cfg: Path) -> Path:
    data = cfg / "postgres"
    data.mkdir(exist_ok=True)
    (data / "PG_VERSION").write_text("17\n", encoding="utf-8")
    (cfg / "pg_credentials").write_text(f"PG_DATA={data}\nPG_PORT=5433\n", encoding="utf-8")
    return data


@pytest.mark.parametrize("version", _BOTH_PINS)
@pytest.mark.parametrize("route", ["install", "refresh", "no-cache", "raw"])
def test_upgrade_preserves_recovery_files(world, monkeypatch, route, version):
    tag = _pin(monkeypatch, version)
    # A pair the pin keeps: before 1.0.0 an older release's, from 1.0.0 the one the install takes now (an older one
    # moves to the PostgreSQL 17 variant, test_pg_bundle_source.py). That one is downloaded over an older tree.
    held_from = "engine-service-v0.1.1" if version < (1, 0, 0) else tag
    world.install_old(background=False, vector="0.8.2")
    _cluster(world.cfg)
    world.ship(background=True, pg_version="17.12", vector="0.8.7")
    archive, _ = binary_install.install_pg_bundle(held_from, world.cfg)
    meta = archive.parent / "nexus-pg.meta.json"
    before = archive.read_bytes(), meta.read_bytes()
    if route == "no-cache":
        shutil.rmtree(world.root)
    else:
        pg_bundle.extract_bundle(archive, world.root)
        marker = world.marker()
    # From here the release answers with PostgreSQL 19, under whichever name this install asks for.
    world.shipped = _txz(world.release, "new.txz", background=True, pg_version="19.0")
    for record in (world.downloads, world.events):  # the setup's own download and swap
        record.clear()
    if route == "refresh":
        prep = pg_bundle_refresh.prepare_refresh(tag, world.cfg)
        assert prep.done and not prep.done.problem and not world.downloads
    elif route == "install":
        engine = {"asset": "engine", "version": "0", "sha256": "a" * 64, "source_url": "u"}
        with patch.object(binary_install, "install_binary", return_value=(world.cfg / "engine", engine)):
            result = CliRunner().invoke(service_install_binary_cmd, [tag, "--config-dir", str(world.cfg)])
        assert result.exit_code == 0, result.output
        assert "17" in result.output and not world.downloads
    else:
        with pytest.raises(pg_bundle.PgBundleMajorChangeError, match="17.*19"):
            binary_install.install_pg_bundle(tag, world.cfg)
    assert (archive.read_bytes(), meta.read_bytes()) == before
    assert not world.stops
    if route == "no-cache":
        assert not world.root.exists()
    else:
        assert world.marker() == marker


def test_init_cannot_extract_the_wrong_server_into_an_empty_cache(world):
    _cluster(world.cfg)
    world.ship(background=True, pg_version="19.0")
    with pytest.raises(pg_bundle.PgBundleMajorChangeError, match="17.*19"):
        pg_bundle.extract_bundle(world.shipped, world.root)
    assert not world.root.exists()


@pytest.mark.parametrize("route", ["provision", "supervisor", "restart"])
def test_wrong_override_refused_before_conf_or_start(world, monkeypatch, route):
    world.install_old(background=True)
    data = _cluster(world.cfg)
    world.ship(background=True, pg_version="19.0")
    override = pg_bundle.extract_bundle(world.shipped, world.release / "external")
    monkeypatch.setenv("NEXUS_PG_BIN", str(override))
    monkeypatch.setattr(storage_service_daemon, "_port_accepting", lambda *a: False)
    monkeypatch.setattr(pg_provision, "_port_accepting", lambda *a: False)
    monkeypatch.setattr(pg_provision, "refuse_root", lambda: None)
    monkeypatch.setattr(pg_provision, "refuse_smart_app_control", lambda: None)
    calls = Mock()
    monkeypatch.setattr(pg_provision, "_start_cluster", calls.start)
    monkeypatch.setattr(pg_provision, "apply_managed_conf_before_start", calls.conf)
    with pytest.raises((RuntimeError, storage_service_daemon.StorageServiceStartError), match="17.*19"):
        if route == "restart":
            default_ops(world.cfg).start_pg()
        elif route == "provision":
            pg_provision._provision_impl(world.cfg)
        else:
            sup = storage_service_daemon.StorageServiceSupervisor(
                config_dir=world.cfg, pg_port=5433, service_port=0,
                creds={"PG_DATA": str(data), "PG_PORT": "5433", "NX_SERVICE_TOKEN": "x" * 64},
                binary_path=world.cfg / "fake", launch_kind="native",
            )
            sup._ensure_pg_running()
    assert not calls.mock_calls


@pytest.mark.parametrize("last", [None, "malformed", "managed", "other"])
def test_override_needs_previous_external_path_after_total_loss(world, monkeypatch, last):
    data = _cluster(world.cfg)
    world.ship(background=True, pg_version="17.12")
    override = pg_bundle.extract_bundle(world.shipped, world.release / "external")
    monkeypatch.setenv("NEXUS_PG_BIN", str(override))
    if last:
        prior = pg_bundle.bundle_bin_dir(world.root) if last == "managed" else world.release / "old"
        opts = "broken" if last == "malformed" else f'{prior / "postgres"} "-D" "{data}"'
        (data / "postmaster.opts").write_text(opts, encoding="utf-8")
    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="postmaster.opts"):
        pg_bundle.binaries_for_start(world.cfg, data)


def test_matching_external_server_can_restart(world, monkeypatch):
    data = _cluster(world.cfg)
    world.ship(background=True, pg_version="17.12")
    override = pg_bundle.extract_bundle(world.shipped, world.release / "external pg")
    (data / "postmaster.opts").write_text(f'{override / "postgres"} "-D" "{data}"', encoding="utf-8")
    monkeypatch.setenv("NEXUS_PG_BIN", str(override))
    start = Mock()
    monkeypatch.setattr(pg_provision, "_start_cluster", start)
    default_ops(world.cfg).start_pg()
    start.assert_called_once_with(pg_provision.PgBinaries.from_dir(override), data, 5433)


def test_cold_restart_uses_retained_bin_even_with_a_different_default_config(world, monkeypatch):
    world.install_old(background=True)
    monkeypatch.delenv("NEXUS_PG_BIN", raising=False)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(world.release))
    data = _cluster(world.cfg)
    world.ship(background=True, pg_version="19.0")
    monkeypatch.setenv("NEXUS_PG_BUNDLE", str(world.shipped))
    before = world.marker()
    expected = pg_bundle.bundle_bin_dir(world.root)
    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="NEXUS_PG_BUNDLE"):
        pg_bundle.ensure_pg_bundle(world.cfg)
    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="NEXUS_PG_BUNDLE"):
        default_ops(world.cfg).start_pg()
    prep = pg_bundle_refresh.prepare_refresh(_PINNED_TAG, world.cfg)
    assert prep.done and "NEXUS_PG_BUNDLE" in prep.done.problem
    monkeypatch.delenv("NEXUS_PG_BUNDLE")
    assert pg_bundle.ensure_pg_bundle(world.cfg) == expected
    start = Mock()
    monkeypatch.setattr(pg_provision, "_start_cluster", start)
    default_ops(world.cfg).start_pg()
    start.assert_called_once_with(pg_provision.PgBinaries.from_dir(expected), data, 5433)
    assert world.marker() == before


def test_a_fresh_install_uses_the_release_server(world):
    world.ship(background=True, pg_version="19.0")
    archive, metadata, bins = pg_bundle_refresh.install_and_extract_pg_bundle(
        _PINNED_TAG, world.cfg, installed_by="test", quiesce=None,
    )
    assert pg_bundle.bundle_major(bins) == 19
    assert metadata["sha256"] == binary_install.compute_sha256(archive)


def test_a_pg17_repair_cannot_replace_the_vector_package(world):
    world.install_old(background=False)
    control = world.root / "bundle/share/postgresql/extension/vector.control"
    control.write_text("default_version = '0.8.7'\n", encoding="utf-8")
    world.ship(background=True, pg_version="17.12")
    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="pgvector"):
        binary_install.install_pg_bundle(_PINNED_TAG, world.cfg)
    assert control.read_text(encoding="utf-8") == "default_version = '0.8.7'\n"
    assert not binary_install.pg_bundle_dest(world.cfg).exists()


@pytest.mark.parametrize("marker", [b"", b"unreadable", b"\xff", b"17.bad"])
def test_unreadable_marker_is_never_a_fresh_install(world, marker):
    data = _cluster(world.cfg)
    (data / "PG_VERSION").write_bytes(marker)
    world.ship(background=True, pg_version="19.0")
    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="PG_VERSION"):
        binary_install.install_pg_bundle(_PINNED_TAG, world.cfg)
    assert not binary_install.pg_bundle_dest(world.cfg).exists()
    assert not world.root.exists()


def test_lost_cache_cannot_replace_the_recovery_vector_package(world, monkeypatch):
    world.ship(background=True, pg_version="17.12")
    archive, _ = binary_install.install_pg_bundle(_PINNED_TAG, world.cfg)
    original = archive.read_bytes()
    _cluster(world.cfg)
    new = _txz(world.release, "new.txz", background=True, pg_version="17.12")
    source = world.release / "_stage_new.txz/bundle"
    (source / "share/postgresql/extension/vector.control").write_text("default_version = '1.0.0'\n", encoding="utf-8")
    with tarfile.open(new, "w:xz") as tf:
        tf.add(source, arcname="bundle")
    world.shipped = new
    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="pgvector"):
        binary_install.install_pg_bundle(_PINNED_TAG, world.cfg)
    assert archive.read_bytes() == original and not world.root.exists()
    monkeypatch.setenv("NEXUS_PG_BUNDLE", str(archive))
    assert pg_bundle.ensure_pg_bundle(world.cfg) == pg_bundle.bundle_bin_dir(world.root)
    assert pg_bundle.ensure_pg_bundle(world.cfg) == pg_bundle.bundle_bin_dir(world.root)


@pytest.mark.parametrize("route", ["install", "converge", "provision", "restart", "running", "supervisor", "engine"])
def test_other_pg17_vector_package_cannot_override_a_managed_install(world, monkeypatch, route):
    world.install_old(background=True)
    data = _cluster(world.cfg)
    vector = Path("bundle/share/postgresql/extension/vector.control")
    (world.root / vector).write_text("default_version = '0.8.7'\n", encoding="utf-8")
    world.ship(background=True, pg_version="17.12")
    external = world.release / "external"
    override = pg_bundle.extract_bundle(world.shipped, external)
    (external / vector).write_text("default_version = '1.0.0'\n", encoding="utf-8")
    monkeypatch.setenv("NEXUS_PG_BIN", str(override))
    monkeypatch.setattr(pg_provision, "_port_accepting", lambda *a: route == "running")
    monkeypatch.setattr(storage_service_daemon, "_port_accepting", lambda *a: True)
    monkeypatch.setattr(pg_provision, "refuse_root", lambda: None)
    monkeypatch.setattr(pg_provision, "refuse_smart_app_control", lambda: None)
    calls = Mock()
    monkeypatch.setattr(pg_provision, "_start_cluster", calls.start)
    monkeypatch.setattr(pg_provision, "apply_managed_conf_before_start", calls.conf)
    if route == "engine":
        monkeypatch.setattr(binary_install, "_download", calls.download)
        with pytest.raises(binary_install.BinaryVerificationError, match="NEXUS_PG_BIN"):
            binary_install.install_binary(_PINNED_TAG, world.cfg)
        assert not calls.mock_calls
        return
    monkeypatch.setattr(binary_install, "install_binary", calls.install)
    monkeypatch.setattr(pg_provision, "_persist_service_token", calls.persist)
    if route == "install":
        result = CliRunner().invoke(service_install_binary_cmd, [_PINNED_TAG, "--config-dir", str(world.cfg)])
        assert result.exit_code == 2 and "NEXUS_PG_BIN" in result.output
    else:
        with pytest.raises((pg_bundle.PgBundleSwapRefused, storage_service_daemon.StorageServiceStartError),
                           match="NEXUS_PG_BIN"):
            if route == "converge":
                pg_bundle_refresh.refresh_bundle_alongside_engine(_PINNED_TAG, world.cfg, calls.install, unattended=True)
            elif route == "supervisor":
                sup = storage_service_daemon.StorageServiceSupervisor(
                    config_dir=world.cfg, pg_port=5433, service_port=0,
                    creds={"PG_DATA": str(data), "PG_PORT": "5433", "NX_SERVICE_TOKEN": "x" * 64},
                    binary_path=world.cfg / "fake", launch_kind="native",
                )
                monkeypatch.setattr(sup, "_backfill_provision_grants", calls.backfill)
                sup._ensure_pg_running()
            elif route in ("provision", "running"):
                pg_provision._provision_impl(world.cfg)
            else:
                default_ops(world.cfg).start_pg()
    assert not calls.mock_calls
    assert (data / "PG_VERSION").read_text(encoding="utf-8") == "17\n"
    assert not world.stops


@pytest.mark.parametrize("evidence", ["receipt", "marker", "none", "conflict"])
def test_recovery_requires_exact_digest_when_archive_and_cache_are_lost(world, evidence):
    world.ship(background=True, pg_version="17.12")
    original = world.shipped
    archive, provenance = binary_install.install_pg_bundle(_PINNED_TAG, world.cfg)
    meta = archive.parent / "nexus-pg.meta.json"
    before = meta.read_bytes()
    archive.unlink()
    if evidence in ("marker", "none"):
        meta.unlink()
    if evidence in ("marker", "conflict"):
        world.root.mkdir()
        digest = provenance["sha256"] if evidence == "marker" else "a" * 64
        pg_bundle._write_marker(world.root, f"sha256={digest}\n")
    _cluster(world.cfg)
    world.shipped = _txz(world.release, "new.txz", background=True, pg_version="17.12", variant="different")
    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="pgvector"):
        binary_install.install_pg_bundle(_PINNED_TAG, world.cfg)
    assert not archive.exists() and not pg_bundle.is_bundle_extracted(world.root)
    if evidence in ("receipt", "conflict"):
        assert meta.read_bytes() == before
    world.shipped = original
    if evidence in ("none", "conflict"):
        with pytest.raises(pg_bundle.PgBundleSwapRefused, match="pgvector"):
            binary_install.install_pg_bundle(_PINNED_TAG, world.cfg)
        assert not archive.exists()
    else:
        restored, _, bins = pg_bundle_refresh.install_and_extract_pg_bundle(
            _PINNED_TAG, world.cfg, installed_by="test", quiesce=None,
        )
        assert restored.read_bytes() == original.read_bytes()
        assert pg_bundle.bundle_major(bins) == 17


_VECTOR_CONTROL = Path("bundle/share/postgresql/extension/vector.control")


@pytest.mark.parametrize("route", ["converge", "install"])
@pytest.mark.parametrize(("installed", "incoming"), [
    ("0.8.2", "0.8.7"),   # the 0.1.156 bundle (no pg_background) to the 0.1.217 one
    ("0.8.7", "0.8.10"),  # patch numbers compare as numbers, not as text
])
def test_an_old_pg17_bundle_is_refreshed_to_a_newer_vector_patch(world, route, installed, incoming):
    world.install_old(background=False, variant="old", vector=installed)
    world.ship(background=True, variant="new", vector=incoming)

    if route == "converge":
        actions, _install, _cycle = _converge(world, engine="older")
        assert not any("pgvector" in a for a in actions), actions
    else:
        pg_bundle_refresh.install_and_extract_pg_bundle(_PINNED_TAG, world.cfg, installed_by="test", quiesce=None)

    assert world.has_background()
    assert f"'{incoming}'" in (world.root / _VECTOR_CONTROL).read_text(encoding="utf-8")
    assert world.marker() == pg_bundle._archive_identity(world.shipped)
    assert binary_install.pg_bundle_dest(world.cfg).read_bytes() == world.shipped.read_bytes()


@pytest.mark.parametrize(("installed", "incoming"), [
    ("0.8.7", "0.8.2"),  # older patch
    ("0.8.7", "1.0.0"),  # RDR-272: the 1.0 switch is a separate, fenced step
    ("0.8.2", "1.0.0"),
    ("0.7.4", "0.8.7"),  # another release line
    ("0.8.2", None),     # unreadable incoming version
    (None, "0.8.7"),     # unreadable installed version
    (None, None),        # two unreadable versions are not "the same version"
])
def test_a_pg17_refresh_refuses_any_other_vector_change(world, installed, incoming):
    world.install_old(background=False, variant="old", vector=installed)
    before = world.marker(), (world.root / _VECTOR_CONTROL).read_text(encoding="utf-8")
    world.ship(background=True, variant="new", vector=incoming)

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="pgvector"):
        binary_install.install_pg_bundle(_PINNED_TAG, world.cfg)

    assert (world.marker(), (world.root / _VECTOR_CONTROL).read_text(encoding="utf-8")) == before
    assert not binary_install.pg_bundle_dest(world.cfg).exists()
    assert not world.stops
