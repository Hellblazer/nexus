# SPDX-License-Identifier: AGPL-3.0-or-later
"""A data directory older than PostgreSQL 17 (critique S6 of engine-service-v1.0.2, nexus-lyfv5).

Releases before 7.0.0 ran a local cluster on a host PostgreSQL (15 or 16 among them), so such an install can reach this
client with a cluster below 17. The engine refuses that cluster, and ``nx daemon service pg-upgrade`` needs the
bundle's PostgreSQL 17 to move it. With nothing extracted the bundle has to extract beside the old directory; with a
17 tree already there, nothing may try to swap it.

Bundle selection and extraction run on every platform; only what calls ``build_plan`` is skipped on Windows, where
pg-upgrade itself refuses."""
import shlex
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from nexus.commands.daemon import service_install_binary_cmd
from nexus.commands.init import _select_bundled_pg
from nexus.daemon import binary_install, pg_bundle_refresh
from nexus.daemon.pg_bundle_source import replacement_outlook
from nexus.db import pg_bundle
from nexus.db.pg_cluster_upgrade import PgUpgradeRefused, build_plan
from tests.daemon._pg_bundle_world import (  # noqa: F401 - fixtures
    _converge, _pg_ctl_runs_its_script, _txz, world,
)
from tests.daemon.test_pg_bundle_source import (
    _DEFAULT, _PINNED, _SOURCE, _VARIANT, _leg, _pin, _release,
)

_BEFORE_PG19 = (0, 1, 217)  # a tag whose default bundle is still PostgreSQL 17

_needs_pg_upgrade = pytest.mark.skipif(sys.platform == "win32", reason="pg-upgrade is for Linux and macOS")


def _cluster(cfg: Path, version: str) -> None:
    """A data directory made by PostgreSQL *version*, and nothing extracted."""
    (cfg / "postgres").mkdir(exist_ok=True)
    (cfg / "postgres" / "PG_VERSION").write_text(version + "\n", encoding="utf-8")


def _old_bin(world, version: str) -> Path:
    """The ``bin/`` of the PostgreSQL that made the cluster: a real ``pg_ctl`` that reports its version."""
    old = world.cfg.parent / f"host-pg{version}"
    old.mkdir()
    (old / "pg_ctl").write_text(f"#!/bin/sh\necho 'pg_ctl (PostgreSQL) {version}.4'\n", encoding="utf-8")
    (old / "pg_ctl").chmod(0o755)
    return old


def _releases(world, version: tuple[int, int, int]) -> None:
    """What the asked tag publishes: from 1.0.0 the source release's two assets, before it one PostgreSQL 17 default."""
    if version >= (1, 0, 0):
        _release(world)
    else:
        world.ship(background=True, pg_version="17.5", vector="0.8.7", variant="pg17")


def _install_binary(world, tag: str):
    """``nx daemon service install-binary``, with the engine half stubbed."""
    engine = {"asset": "engine", "version": tag.rsplit("v", 1)[1], "sha256": "a" * 64, "source_url": "u"}
    with patch.object(binary_install, "install_binary", return_value=(world.cfg / "engine", engine)):
        result = CliRunner().invoke(service_install_binary_cmd, [tag, "--config-dir", str(world.cfg)])
    assert result.exit_code == 0, result.output
    return result


def _install(route: str, world, tag: str) -> None:
    if route == "install-binary":
        _install_binary(world, tag)
    else:  # the archive is downloaded, then `nx init` extracts the one on disk
        binary_install.install_pg_bundle(tag, world.cfg)
        assert _select_bundled_pg(world.cfg) == pg_bundle.bundle_bin_dir(world.root)


_ROUTES = ["install-binary", "download-then-init"]
_PINS_AND_CLUSTERS = [(_PINNED, "16"), (_PINNED, "15"), (_BEFORE_PG19, "16")]


# ── Nothing extracted: the bundle extracts beside the old directory ──────────


@pytest.mark.parametrize("route", _ROUTES)
@pytest.mark.parametrize(("version", "cluster"), _PINS_AND_CLUSTERS)
def test_a_below_17_cluster_with_no_tree_gets_a_pg17_bundle(world, monkeypatch, route, version, cluster):
    monkeypatch.setenv("NEXUS_PG_BIN", "")  # `nx init` sets it; this restores it
    tag = _pin(monkeypatch, version)
    _cluster(world.cfg, cluster)
    _releases(world, version)

    _install(route, world, tag)

    assert world.fetched == [(_SOURCE, _VARIANT) if version >= (1, 0, 0) else (tag, _DEFAULT)]
    assert (world.root / "bundle" / "share" / "VARIANT").read_text(encoding="utf-8").strip() == "pg17"
    assert pg_bundle.bundle_major(pg_bundle.bundle_bin_dir(world.root)) == 17


@pytest.mark.parametrize("incoming", ["18.0", "19.0"])
def test_a_bundle_above_17_is_still_refused_beside_a_below_17_cluster(world, incoming):
    """Only PostgreSQL 17 is let in beside an older cluster: it is what pg-upgrade moves it to."""
    _cluster(world.cfg, "16")
    archive = _txz(world.work, "newer.txz", background=True, pg_version=incoming)

    with pytest.raises(pg_bundle.PgBundleMajorChangeError):
        pg_bundle.extract_bundle(archive, world.root)

    assert not world.root.exists() and not pg_bundle.staging_dir(world.root).exists()


@pytest.mark.parametrize("cluster", ["18", "19"])
def test_a_17_bundle_is_refused_beside_a_newer_cluster(world, cluster):
    """The exception is for an older data directory only: nothing moves a newer one to 17."""
    _cluster(world.cfg, cluster)
    archive = _txz(world.work, "pg17.txz", background=True, pg_version="17.12", vector="0.8.7")

    with pytest.raises(pg_bundle.PgBundleMajorChangeError):
        pg_bundle.extract_bundle(archive, world.root)

    assert not world.root.exists() and not pg_bundle.staging_dir(world.root).exists()


# ── pg-upgrade's plan, and what it refuses ───────────────────────────────────


def _refusal(cfg: Path, old: Path) -> str:
    with pytest.raises(PgUpgradeRefused) as refused:
        build_plan(cfg, old)
    said = str(refused.value)
    assert "downloads + verifies" not in said, said  # `nx init` does not download over a data directory
    return said


@_needs_pg_upgrade
@pytest.mark.parametrize("route", _ROUTES)
@pytest.mark.parametrize(("version", "cluster"), _PINS_AND_CLUSTERS)
def test_pg_upgrade_refuses_with_the_remedy_and_then_plans_with_that_bundle(
    world, monkeypatch, route, version, cluster,
):
    monkeypatch.setenv("NEXUS_PG_BIN", "")
    tag = _pin(monkeypatch, version)
    _cluster(world.cfg, cluster)
    _releases(world, version)
    old = _old_bin(world, cluster)

    said = _refusal(world.cfg, old)  # no bundle yet: the refusal says how to get one
    assert f"nx daemon service install-binary {tag}" in said, said

    _install(route, world, tag)
    monkeypatch.setenv("NEXUS_PG_BIN", "")
    plan = build_plan(world.cfg, old)

    assert plan.cluster_major == int(cluster)
    assert plan.new_bins.bin_dir == pg_bundle.bundle_bin_dir(world.root)


@_needs_pg_upgrade
def test_the_remedy_quotes_a_config_directory_with_a_space(world, monkeypatch, tmp_path):
    monkeypatch.setenv("NEXUS_PG_BIN", "")
    _pin(monkeypatch, _PINNED)
    cfg = tmp_path / "nexus config"
    cfg.mkdir()
    (cfg / "pg_credentials").write_text("NX_DB_URL=postgresql://x/nexus\n", encoding="utf-8")
    _cluster(cfg, "16")

    said = _refusal(cfg, _old_bin(world, "16"))

    command = said.split("`nx daemon service install-binary ", 1)[1].split("`", 1)[0]
    assert shlex.split(command)[1:] == ["--config-dir", str(cfg)], command


@_needs_pg_upgrade
def test_pg_upgrade_refuses_new_binaries_that_are_not_postgresql_17(world, monkeypatch):
    """``NEXUS_PG_BIN`` left on the old PostgreSQL would otherwise be planned as the upgrade's target."""
    _cluster(world.cfg, "16")
    old = _old_bin(world, "16")
    for tool in ("initdb", "psql", "createdb", "pg_upgrade", "vacuumdb"):
        (old / tool).write_text("", encoding="utf-8")
    monkeypatch.setenv("NEXUS_PG_BIN", str(old))

    said = _refusal(world.cfg, old)

    assert "Unset NEXUS_PG_BIN" in said and "PostgreSQL 16" in said and str(old) in said, said


@_needs_pg_upgrade
def test_pg_upgrade_says_to_unset_an_override_that_lacks_binaries(world, monkeypatch, tmp_path):
    _cluster(world.cfg, "16")
    empty = tmp_path / "no-binaries"
    empty.mkdir()
    monkeypatch.setenv("NEXUS_PG_BIN", str(empty))

    said = _refusal(world.cfg, _old_bin(world, "16"))

    assert "Unset NEXUS_PG_BIN" in said and str(empty) in said, said


# ── A 17 tree already there: nothing swaps it ────────────────────────────────


def _era_tree(world, *, background: bool) -> str:
    """A tree an engine-0.1.217 client extracted (PostgreSQL 17.5) beside a PostgreSQL 16 data directory."""
    world.install_old(background=background, variant="era", pg_version="17.5", vector="0.8.2", cluster="16")
    return world.marker()


def test_only_an_absent_tree_lets_a_17_bundle_in_beside_a_below_17_cluster(world):
    before = _era_tree(world, background=True)
    archive = _txz(world.work, "other17.txz", background=True, pg_version="17.12", vector="0.8.7", variant="other")

    with pytest.raises(pg_bundle.PgBundleMajorChangeError):
        pg_bundle.extract_bundle(archive, world.root)

    assert world.marker() == before and not pg_bundle.staging_dir(world.root).exists()


def _command(said: str, verb: str) -> list[str]:
    """The arguments of the ``nx daemon service <verb>`` command *said* quotes, split as a shell splits them."""
    return shlex.split(said.split(f"`nx daemon service {verb} ", 1)[1].split("`", 1)[0])


def _says_how(said: str, cfg: Path) -> None:
    assert "nx daemon service pg-upgrade" in said and "PostgreSQL 16" in said, said
    assert "keeps running" not in said and "not swapped" not in said, said
    assert _command(said, "pg-upgrade")[-2:] == ["--config-dir", str(cfg)], said  # not the default directory


@pytest.mark.parametrize("background", [True, False], ids=["with-pg_background", "without"])
def test_install_binary_keeps_the_tree_and_points_at_pg_upgrade(world, monkeypatch, background):
    tag = _pin(monkeypatch, _PINNED)
    before = _era_tree(world, background=background)
    _release(world)

    result = _install_binary(world, tag)

    assert world.fetched == [] and world.marker() == before
    _says_how(result.output, world.cfg)


@pytest.mark.parametrize("unattended", [False, True], ids=["attended", "unattended"])
@pytest.mark.parametrize("background", [True, False], ids=["with-pg_background", "without"])
def test_an_engine_change_keeps_the_tree_and_points_at_pg_upgrade(world, monkeypatch, background, unattended):
    _pin(monkeypatch, _PINNED)
    before = _era_tree(world, background=background)
    _release(world)

    actions, _install_engine, _cycle = _converge(world, engine="older", unattended=unattended)

    assert world.fetched == [] and world.marker() == before
    _says_how("\n".join(actions), world.cfg)


@pytest.mark.parametrize("background", [True, False], ids=["with-pg_background", "without"])
def test_the_converged_leg_downloads_nothing_for_that_tree(world, monkeypatch, background):
    tag = _pin(monkeypatch, _PINNED)
    before = _era_tree(world, background=background)
    _release(world)

    said = "\n".join(_leg(tag, world))

    assert world.fetched == [] and world.marker() == before
    if background:
        assert said == ""  # the tree is what pg-upgrade needs: nothing is behind
    else:
        _says_how(said, world.cfg)


def test_no_swap_is_promised_below_17_and_the_command_names_this_config_directory(monkeypatch, tmp_path):
    tag = _pin(monkeypatch, _PINNED)
    cfg = tmp_path / "nexus config"
    cfg.mkdir()
    _cluster(cfg, "16")

    swaps, words = replacement_outlook(cfg, tag)

    assert not swaps
    assert _command(words, "pg-upgrade")[-2:] == ["--config-dir", str(cfg)], words


@pytest.mark.parametrize("why", ["unattended", "busy"])
def test_an_unproven_tree_beside_a_below_17_cluster_is_held_like_any_other(world, monkeypatch, why):
    """Settling an unproven tree stops and starts the stack, so it waits for an attended run on an idle engine."""
    _pin(monkeypatch, _PINNED)
    _era_tree(world, background=True)
    (world.root / pg_bundle._UNPROVEN_FLAG).write_text("", encoding="utf-8")
    _release(world)
    world.busy = "an index build is running" if why == "busy" else None

    actions, install_engine, _cycle = _converge(world, engine="older", unattended=why == "unattended")

    assert install_engine.call_count == 1, actions
    assert pg_bundle.swap_is_unproven(world.root) and world.stops == [], world.events
    said = "\n".join(actions)
    assert "held back" in said and "attended `nx upgrade`" in said, said
    # Below 17 no stack runs on the tree, and install-binary keeps it without settling it.
    assert "keeps running" not in said and "install-binary" not in said, said
    assert _command(said, "pg-upgrade")[-2:] == ["--config-dir", str(world.cfg)], said


def test_the_converged_leg_does_not_offer_install_binary_for_that_tree_on_a_busy_engine(world, monkeypatch):
    tag = _pin(monkeypatch, _PINNED)
    _era_tree(world, background=True)
    (world.root / pg_bundle._UNPROVEN_FLAG).write_text("", encoding="utf-8")
    _release(world)
    world.busy = "an index build is running"

    said = "\n".join(_leg(tag, world))

    assert pg_bundle.swap_is_unproven(world.root) and world.stops == [], world.events
    assert "install-binary" not in said and "attended `nx upgrade`" in said, said
    assert _command(said, "pg-upgrade")[-2:] == ["--config-dir", str(world.cfg)], said


def test_a_corrupt_pg_version_beside_an_unproven_tree_does_not_stop_the_engine_change(world, monkeypatch):
    _pin(monkeypatch, _PINNED)
    _era_tree(world, background=True)
    (world.root / pg_bundle._UNPROVEN_FLAG).write_text("", encoding="utf-8")
    (world.cfg / "postgres" / "PG_VERSION").write_text("not a version\n", encoding="utf-8")
    _release(world)

    actions, install_engine, _cycle = _converge(world, engine="older", unattended=True)

    assert install_engine.call_count == 1 and "held back" in "\n".join(actions), actions


# ── A tree of another major beside the old data directory ────────────────────


def _newer_tree(world, version: str) -> str:
    """A tree of PostgreSQL *version* extracted beside a PostgreSQL 16 data directory."""
    world.install_old(background=True, variant="newer", pg_version=version, vector="1.0.0", cluster="16")
    return world.marker()


@pytest.mark.parametrize("version", ["18.0", "19.0"])
def test_a_tree_of_another_major_is_not_kept_for_pg_upgrade(world, monkeypatch, version):
    tag = _pin(monkeypatch, _PINNED)
    before = _newer_tree(world, version)
    _release(world)
    engine = {"asset": "engine", "version": "1.0.2", "sha256": "a" * 64, "source_url": "u"}

    with patch.object(binary_install, "install_binary", return_value=(world.cfg / "engine", engine)):
        result = CliRunner().invoke(service_install_binary_cmd, [tag, "--config-dir", str(world.cfg)])

    assert result.exit_code == 2, result.output
    assert "Keeping PostgreSQL 17" not in result.output, result.output
    assert world.marker() == before


@_needs_pg_upgrade
@pytest.mark.parametrize("version", ["18.0", "19.0"])
def test_pg_upgrade_refuses_a_newer_tree_and_the_remedy_it_names_works(world, monkeypatch, version):
    """A bundle swap is refused between those majors, so the tree has to be moved aside first."""
    monkeypatch.setenv("NEXUS_PG_BIN", "")
    tag = _pin(monkeypatch, _PINNED)
    _newer_tree(world, version)
    _release(world)
    old = _old_bin(world, "16")

    said = _refusal(world.cfg, old)

    assert f"PostgreSQL {version.split('.')[0]}" in said, said
    assert f"Move {shlex.quote(str(world.root))} aside" in said, said
    assert _command(said, "install-binary") == [tag, "--config-dir", str(world.cfg)], said

    world.root.rename(world.root.with_name("pg-bundle.aside"))
    _install_binary(world, tag)

    assert build_plan(world.cfg, old).new_bins.bin_dir == pg_bundle.bundle_bin_dir(world.root)


# ── A data directory whose version cannot be read ────────────────────────────


def test_a_corrupt_pg_version_does_not_make_the_bundle_behind_before_1_0_0(world, monkeypatch):
    """Below 1.0.0 the asset does not depend on the data directory, so its marker is not read to decide."""
    tag = _pin(monkeypatch, _BEFORE_PG19)
    world.install_old(background=True, variant="era", pg_version="17.5", vector="0.8.2", cluster="17")
    (world.cfg / "postgres" / "PG_VERSION").write_text("not a version\n", encoding="utf-8")

    assert not pg_bundle_refresh.bundle_outdated(world.cfg, tag)
    assert pg_bundle_refresh.check_pg_bundle(world.cfg) == []


def test_a_corrupt_pg_version_does_not_stop_the_engine_change(world, monkeypatch):
    """The bundle leg reports what it cannot read; the engine is installed all the same."""
    _pin(monkeypatch, _PINNED)
    before = _era_tree(world, background=True)
    (world.cfg / "postgres" / "PG_VERSION").write_text("not a version\n", encoding="utf-8")
    _release(world)

    actions, install_engine, _cycle = _converge(world, engine="older")

    assert install_engine.call_count == 1, actions
    assert world.fetched == [] and world.marker() == before
    assert "Invalid PostgreSQL version" in "\n".join(actions), actions
