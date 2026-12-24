# SPDX-License-Identifier: AGPL-3.0-or-later
"""A data directory older than PostgreSQL 17 with no extracted bundle (critique S6 of engine-service-v1.0.2, nexus-lyfv5).

Releases before 7.0.0 ran a local cluster on a host PostgreSQL (15 or 16 among them), so such an install can reach this
client with a cluster below 17 and nothing under ``pg-bundle/``. The engine refuses that cluster, and
``nx daemon service pg-upgrade`` needs the bundle's PostgreSQL 17 to move it, so the bundle has to extract beside it."""
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from nexus.commands.daemon import service_install_binary_cmd
from nexus.commands.init import _select_bundled_pg
from nexus.daemon import binary_install, pg_bundle_refresh
from nexus.db import pg_bundle
from nexus.db.pg_cluster_upgrade import PgUpgradeRefused, build_plan
from tests.daemon._pg_bundle_world import _pg_ctl_runs_its_script, _txz, world  # noqa: F401 - fixtures
from tests.daemon.test_pg_bundle_source import (
    _DEFAULT, _HELD, _SOURCE, _VARIANT, _leg, _pin, _release,
)

_BEFORE_PG19 = (0, 1, 217)  # a tag whose default bundle is still PostgreSQL 17

_needs_pg_upgrade = pytest.mark.skipif(sys.platform == "win32", reason="pg-upgrade is for Linux and macOS")


def _cluster(world, version: str) -> None:
    """A data directory made by PostgreSQL *version*, and nothing extracted."""
    (world.cfg / "postgres").mkdir(exist_ok=True)
    (world.cfg / "postgres" / "PG_VERSION").write_text(version + "\n", encoding="utf-8")


def _old_bin(world, version: str) -> Path:
    """The ``bin/`` of the PostgreSQL that made the cluster: a real ``pg_ctl`` that reports its version."""
    old = world.cfg.parent / f"host-pg{version}"
    old.mkdir()
    (old / "pg_ctl").write_text(f"#!/bin/sh\necho 'pg_ctl (PostgreSQL) {version}.4'\n", encoding="utf-8")
    (old / "pg_ctl").chmod(0o755)
    return old


def _releases(world, version: tuple[int, int, int]) -> None:
    """What the asked tag publishes: from 1.0.0 the held release's two assets, before it one PostgreSQL 17 default."""
    if version >= (1, 0, 0):
        _release(world)
    else:
        world.ship(background=True, pg_version="17.5", vector="0.8.7", variant="pg17")


def _install(route: str, world, tag: str) -> None:
    if route == "install-binary":
        engine = {"asset": "engine", "version": tag.rsplit("v", 1)[1], "sha256": "a" * 64, "source_url": "u"}
        with patch.object(binary_install, "install_binary", return_value=(world.cfg / "engine", engine)):
            result = CliRunner().invoke(service_install_binary_cmd, [tag, "--config-dir", str(world.cfg)])
        assert result.exit_code == 0, result.output
    else:  # the archive is downloaded, then `nx init` extracts the one on disk
        binary_install.install_pg_bundle(tag, world.cfg)
        assert _select_bundled_pg(world.cfg) == pg_bundle.bundle_bin_dir(world.root)


@_needs_pg_upgrade
@pytest.mark.parametrize("route", ["install-binary", "download-then-init"])
@pytest.mark.parametrize(("version", "cluster"), [(_HELD, "16"), (_HELD, "15"), (_BEFORE_PG19, "16")])
def test_a_below_17_cluster_with_no_tree_gets_a_pg17_bundle_that_pg_upgrade_can_use(
    world, monkeypatch, route, version, cluster,
):
    monkeypatch.setenv("NEXUS_PG_BIN", "")  # `nx init` sets it; this restores it
    tag = _pin(monkeypatch, version)
    _cluster(world, cluster)
    _releases(world, version)
    old = _old_bin(world, cluster)

    with pytest.raises(PgUpgradeRefused) as refused:  # no bundle yet: the refusal says how to get one
        build_plan(world.cfg, old)
    assert f"nx daemon service install-binary {tag}" in str(refused.value), refused.value

    _install(route, world, tag)
    monkeypatch.setenv("NEXUS_PG_BIN", "")
    plan = build_plan(world.cfg, old)

    assert world.fetched == [(_SOURCE, _VARIANT) if version >= (1, 0, 0) else (tag, _DEFAULT)]
    assert (world.root / "bundle" / "share" / "VARIANT").read_text(encoding="utf-8").strip() == "pg17"
    assert plan.cluster_major == int(cluster)
    assert plan.new_bins.bin_dir == pg_bundle.bundle_bin_dir(world.root)
    assert pg_bundle.bundle_major(plan.new_bins.bin_dir) == 17


@pytest.mark.parametrize("incoming", ["18.0", "19.0"])
def test_a_bundle_above_17_is_still_refused_beside_a_below_17_cluster(world, incoming):
    """Only PostgreSQL 17 is let in beside an older cluster: it is what pg-upgrade moves it to."""
    _cluster(world, "16")
    archive = _txz(world.work, "newer.txz", background=True, pg_version=incoming)

    with pytest.raises(pg_bundle.PgBundleMajorChangeError):
        pg_bundle.extract_bundle(archive, world.root)

    assert not world.root.exists() and not pg_bundle.staging_dir(world.root).exists()


def test_a_below_17_cluster_keeps_the_pg17_tree_it_already_has(world, monkeypatch):
    """A tree extracted before the upgrade is what pg-upgrade runs: nothing asks to replace it."""
    tag = _pin(monkeypatch, _HELD)
    world.install_old(background=True, variant="kept", vector="0.8.2", cluster="16")
    _release(world)

    said = _leg(tag, world)

    assert not pg_bundle_refresh.bundle_outdated(world.cfg, tag)
    assert pg_bundle_refresh.check_pg_bundle(world.cfg) == []
    assert said == [] and not world.fetched
