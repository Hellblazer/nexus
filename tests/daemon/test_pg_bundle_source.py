# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which bundle a PostgreSQL 17 install takes once the pin reaches engine-service-v1.0.0 (nexus-lyfv5).

That release publishes a PostgreSQL 19 default beside a PostgreSQL 17 variant, and later ordinary tags publish only the
default. A bundle swap never changes the major, so a PostgreSQL 17 install must take the variant of that one release.
Every PostgreSQL 17 install moves to it, the ones that already have pg_background included (T2 ``nexus``
``sam-ruling-pg17-latest-bundle-2026-12-23``)."""
import dataclasses
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from nexus import engine_version, upgrade_finish
from nexus.commands.daemon import service_install_binary_cmd
from nexus.commands.init import _select_bundled_pg
from nexus.daemon import binary_install, pg_bundle_refresh, replace_quiesce
from nexus.daemon.replace_quiesce import default_ops
from nexus.db import pg_bundle, pg_provision
from tests.daemon._pg_bundle_world import (  # noqa: F401 - fixtures
    _converge, _nx_upgrade, _pg_ctl_runs_its_script, _txz, world,
)

_SOURCE = "engine-service-v1.0.0"
_ARCH = pg_bundle.current_platform_tag()
_DEFAULT = f"nexus-pg-{_ARCH}.txz"
_VARIANT = f"nexus-pg-{_ARCH}-pg17.12-vector0.8.7-pgbg2.0.5.txz"


def _pin(monkeypatch, version: tuple[int, int, int]) -> str:
    tag = "engine-service-v" + ".".join(str(p) for p in version)
    monkeypatch.setattr(binary_install, "PINNED_SERVICE_TAG", tag)
    monkeypatch.setattr(engine_version, "REQUIRED_ENGINE_VERSION", version)
    monkeypatch.setattr(upgrade_finish, "REQUIRED_ENGINE_VERSION", version)
    return tag


def _release(world, *, variant_has_background: bool = True) -> None:
    """The asset set of 1.0.0: the PostgreSQL 19 default and the PostgreSQL 17 variant."""
    world.ship(background=True, pg_version="19.0", vector="1.0.0", pgbg="2.0.5", variant="default")
    world.ship_variant(_VARIANT, background=variant_has_background, pg_version="17.12", vector="0.8.7",
                       pgbg="2.0.5", variant="pg17")


def _old_pg17(world, *, vector: str = "0.8.2", cluster: str = "17") -> None:
    world.install_old(background=False, variant="old", vector=vector, cluster=cluster)


def _leg(tag: str, world, **kw) -> list[str]:
    opts = {"dry_run": False, "acquire": True} | kw
    return pg_bundle_refresh.refresh_outdated_bundle(tag, world.cfg, **opts)


def _sidecar(world) -> dict:
    return json.loads((world.cfg / "service" / "nexus-pg.meta.json").read_text(encoding="utf-8"))


def _assert_on_17_with_pg_background(world) -> None:
    assert world.has_background()
    assert pg_bundle.bundle_major(pg_bundle.bundle_bin_dir(world.root)) == 17
    assert (world.root / "bundle" / "share" / "VARIANT").read_text(encoding="utf-8").strip() == "pg17"
    meta = _sidecar(world)
    # Stored under the default name, so recovery of a lost tree accepts it; the URL says which asset it was.
    assert (meta["tag"], meta["asset"]) == (_SOURCE, _DEFAULT) and meta["source_url"].endswith(_VARIANT)


@pytest.mark.parametrize("route", ["engine-change", "converged", "install-binary", "init"])
def test_a_pg17_install_pinned_to_1_0_0_ends_with_pg_background_on_17(world, monkeypatch, route):
    tag = _pin(monkeypatch, (1, 0, 0))
    _old_pg17(world)
    _release(world)

    if route == "engine-change":
        _converge(world, engine="older")
    elif route == "converged":
        _leg(tag, world)
    elif route == "install-binary":
        engine = {"asset": "engine", "version": "1.0.0", "sha256": "a" * 64, "source_url": "u"}
        with patch.object(binary_install, "install_binary", return_value=(world.cfg / "engine", engine)):
            result = CliRunner().invoke(service_install_binary_cmd, [tag, "--config-dir", str(world.cfg)])
        assert result.exit_code == 0, result.output
        assert _VARIANT in result.output and _SOURCE in result.output
    else:  # `nx init` and `install-pg-bundle` reach the same seam
        pg_bundle_refresh.install_and_extract_pg_bundle(tag, world.cfg, installed_by="test", quiesce=None)

    assert world.fetched == [(_SOURCE, _VARIANT)]
    _assert_on_17_with_pg_background(world)


@pytest.mark.parametrize("version", [(1, 0, 1), (1, 2, 0), (2, 0, 0)])
def test_the_pg17_source_stays_at_1_0_0_when_the_pin_moves_past_it(world, monkeypatch, version):
    tag = _pin(monkeypatch, version)
    _old_pg17(world)
    _release(world)

    _leg(tag, world)

    assert world.fetched == [(_SOURCE, _VARIANT)]
    _assert_on_17_with_pg_background(world)


@pytest.mark.parametrize(("cluster", "tag"), [
    ("19", _SOURCE),
    (None, _SOURCE),                        # a fresh install
    ("17", "engine-service-v0.1.217"),      # a release from before the default moved to 19
])
def test_every_other_install_takes_the_asked_tags_default(world, cluster, tag):
    if cluster == "19":
        world.install_old(background=False, variant="old", cluster="19", pg_version="19.0", vector="1.0.0")
    elif cluster == "17":
        _old_pg17(world)
    _release(world)
    if cluster == "17":
        world.ship(background=True, pg_version="17.5", vector="0.8.7", variant="older-release")

    binary_install.install_pg_bundle(tag, world.cfg)

    assert world.fetched == [(tag, _DEFAULT)]
    assert _sidecar(world)["tag"] == tag


def test_a_refused_pg19_download_of_the_same_tag_is_not_reused(world, monkeypatch):
    """A client without this selection cached 1.0.0's PostgreSQL 19 default as refused: same tag, another asset."""
    tag = _pin(monkeypatch, (1, 0, 0))
    _old_pg17(world)
    _release(world)
    refused = world.cfg / "service" / "pg-refused"
    refused.mkdir(parents=True)
    shutil.copyfile(world.shipped, refused / _DEFAULT)
    (refused / "nexus-pg.meta.json").write_text(json.dumps({
        "tag": _SOURCE, "asset": _DEFAULT, "sha256": binary_install.compute_sha256(world.shipped),
        "source_url": f"https://example.invalid/{_SOURCE}/{_DEFAULT}",
    }), encoding="utf-8")

    _leg(tag, world)

    assert world.fetched == [(_SOURCE, _VARIANT)]
    _assert_on_17_with_pg_background(world)


def test_a_placed_variant_is_used_again_without_a_download(world, monkeypatch):
    tag = _pin(monkeypatch, (1, 0, 1))
    _old_pg17(world)
    _release(world)

    first = pg_bundle_refresh.prepare_refresh(tag, world.cfg)
    second = pg_bundle_refresh.prepare_refresh(tag, world.cfg)

    assert first.done is None and second.done is None, (first.done, second.done)
    assert world.fetched == [(_SOURCE, _VARIANT)]


def test_a_variant_without_pg_background_is_named_and_not_downloaded_again(world, monkeypatch):
    tag = _pin(monkeypatch, (1, 0, 1))
    _old_pg17(world)
    _release(world, variant_has_background=False)
    pg_bundle_refresh.install_and_extract_pg_bundle(tag, world.cfg, installed_by="test", quiesce=None)

    again = pg_bundle_refresh.prepare_refresh(tag, world.cfg)
    (row,) = pg_bundle_refresh.check_pg_bundle(world.cfg)

    assert _SOURCE in again.done.problem and world.fetched == [(_SOURCE, _VARIANT)]
    assert _SOURCE in row.fix_suggestions[0]


@pytest.mark.parametrize("lost", ["tree", "tree-and-archive"])
def test_a_lost_variant_tree_is_restored_from_the_same_asset(world, monkeypatch, lost):
    tag = _pin(monkeypatch, (1, 0, 0))
    _old_pg17(world)
    _release(world)
    _leg(tag, world)
    shutil.rmtree(world.root)
    if lost == "tree-and-archive":
        binary_install.pg_bundle_dest(world.cfg).unlink()

    pg_bundle_refresh.install_and_extract_pg_bundle(tag, world.cfg, installed_by="test", quiesce=None)

    _assert_on_17_with_pg_background(world)


_REPORTING_MODES = [{"dry_run": True}, {"acquire": False}, {"unattended": True}]


@pytest.mark.parametrize("mode", _REPORTING_MODES, ids=["dry-run", "report-only", "unattended"])
def test_the_reported_remedy_names_the_pg17_bundle(world, monkeypatch, mode):
    tag = _pin(monkeypatch, (1, 0, 0))
    _old_pg17(world)

    (line,) = _leg(tag, world, **mode)
    (row,) = pg_bundle_refresh.check_pg_bundle(world.cfg)

    for text in (line, row.fix_suggestions[0]):
        assert "nx upgrade" in text and f"PostgreSQL 17 bundle of {_SOURCE}" in text, text
    assert not world.fetched


@pytest.mark.parametrize(("kw", "said"), [
    ({"cluster": "16"}, ("PostgreSQL 16", "PostgreSQL 19")),  # no bundle of this release can take it
    ({"vector": "0.7.4"}, ("pgvector 0.8.7", "0.7.4")),       # the variant's pgvector is another line
], ids=["major-mismatch", "vector-line"])
def test_no_remedy_is_promised_that_would_be_refused(world, monkeypatch, kw, said):
    tag = _pin(monkeypatch, (1, 0, 0))
    _old_pg17(world, **kw)

    lines = [line for mode in _REPORTING_MODES for line in _leg(tag, world, **mode)]
    held = pg_bundle_refresh._pending(world.cfg, tag, "busy")
    world.busy = "the engine reports background work"
    lines += _leg(tag, world) + held.lines()
    (row,) = pg_bundle_refresh.check_pg_bundle(world.cfg)

    assert len(lines) == len(_REPORTING_MODES) + 2
    for text in (*lines, row.fix_suggestions[0]):
        assert all(s in text for s in said), text
        assert "replaces" not in text and "Run `nx upgrade`" not in text and "install-binary" not in text, text
    assert not world.fetched


# ── An install that already has pg_background ────────────────────────────────

_OLD_TAG = "engine-service-v0.1.190"
_EXT = Path("bundle") / "share" / "postgresql" / "extension"


def _installed_pair(world, *, vector: str = "0.8.2") -> None:
    """A PostgreSQL 17.5 install with pg_background, with the recovery pair its release left beside it."""
    world.ship(background=True, pg_version="17.5", vector=vector, pgbg="1.9", variant="old")
    archive, _ = binary_install.install_pg_bundle(_OLD_TAG, world.cfg)
    pg_bundle.extract_bundle(archive, world.root)
    (world.cfg / "postgres").mkdir()
    (world.cfg / "postgres" / "PG_VERSION").write_text("17\n", encoding="utf-8")
    (world.cfg / "pg_credentials").write_text(f"PG_DATA={world.cfg / 'postgres'}\nPG_PORT=5433\n", encoding="utf-8")
    world.fetched.clear()
    world.events.clear()


def _install_binary(world, tag: str):
    engine = {"asset": "engine", "version": "1.0.0", "sha256": "a" * 64, "source_url": "u"}
    with patch.object(binary_install, "install_binary", return_value=(world.cfg / "engine", engine)):
        return CliRunner().invoke(service_install_binary_cmd, [tag, "--config-dir", str(world.cfg)])


def _run(route: str, world, monkeypatch, tag: str) -> str:
    """One of the ordinary refresh paths; returns what it said."""
    if route == "nx-upgrade":
        result, _install, _cycle = _nx_upgrade(world, monkeypatch)
        assert result.exit_code == 0, result.output
        return result.output
    if route == "install-binary":
        result = _install_binary(world, tag)
        assert result.exit_code == 0, result.output
        return result.output
    if route == "engine-change":
        actions, _install, _cycle = _converge(world, engine="older")
        return "\n".join(actions)
    return "\n".join(_leg(tag, world))


_ROUTES = ["nx-upgrade", "engine-change", "converged", "install-binary"]


def _control(world, name: str) -> str:
    return (world.root / _EXT / f"{name}.control").read_text(encoding="utf-8")


def _pair(world) -> tuple[bytes, bytes]:
    archive = binary_install.pg_bundle_dest(world.cfg)
    return archive.read_bytes(), (archive.parent / "nexus-pg.meta.json").read_bytes()


def _cold_start(world, monkeypatch) -> None:
    """Lose the extracted tree, restore it the way ``nx init`` does, and start PostgreSQL from it."""
    shutil.rmtree(world.root)
    monkeypatch.setenv("NEXUS_PG_BIN", "")
    bins = _select_bundled_pg(world.cfg)
    assert bins == pg_bundle.bundle_bin_dir(world.root)
    started: list = []
    monkeypatch.setattr(pg_provision, "_start_cluster", lambda *a: started.append(a))
    default_ops(world.cfg).start_pg()
    assert started and started[0][0] == pg_provision.PgBinaries.from_dir(bins)


@pytest.mark.parametrize("route", _ROUTES)
def test_a_pg17_install_with_pg_background_moves_to_the_latest_17_bundle(world, monkeypatch, route):
    tag = _pin(monkeypatch, (1, 0, 0))
    _installed_pair(world)
    _release(world)

    _run(route, world, monkeypatch, tag)

    assert world.fetched == [(_SOURCE, _VARIANT)]
    _assert_on_17_with_pg_background(world)
    assert "'0.8.7'" in _control(world, "vector") and "'2.0.5'" in _control(world, "pg_background")
    assert (world.root / "bundle" / "bin" / "pg_ctl.py").read_text(encoding="utf-8").count("17.12") == 1
    assert world.stops.count("stop_pg") == 1


@pytest.mark.parametrize("route", _ROUTES)
def test_an_install_on_the_latest_17_bundle_is_left_alone(world, monkeypatch, route):
    tag = _pin(monkeypatch, (1, 0, 0))
    _installed_pair(world)
    _release(world)
    _leg(tag, world)
    before = world.marker(), _pair(world)
    world.fetched.clear()
    world.events.clear()
    tag = _pin(monkeypatch, (1, 0, 1))  # a later release has no newer PostgreSQL 17 bundle

    said = _run(route, world, monkeypatch, tag)

    assert not world.fetched and "stop_pg" not in world.events
    assert (world.marker(), _pair(world)) == before
    assert "behind" not in said and "not refreshed" not in said, said


@pytest.mark.parametrize("route", ["nx-upgrade", "converged"])
def test_a_pg19_install_is_left_alone(world, monkeypatch, route):
    tag = _pin(monkeypatch, (1, 0, 0))
    world.install_old(background=True, variant="old", cluster="19", pg_version="19.0", vector="1.0.0")
    _release(world)

    _run(route, world, monkeypatch, tag)

    assert not world.fetched and not world.stops


@pytest.mark.parametrize("route", _ROUTES)
def test_a_17_install_on_a_newer_pgvector_line_is_left_alone(world, monkeypatch, route):
    """RDR-272 takes a 17 install to pgvector 1.0.0 as its own step; the 0.8.7 variant is not newer than that."""
    tag = _pin(monkeypatch, (1, 0, 0))
    _installed_pair(world, vector="1.0.0")
    _release(world)
    before = world.marker(), _pair(world)

    said = _run(route, world, monkeypatch, tag)

    assert not world.fetched and "stop_pg" not in world.events
    assert (world.marker(), _pair(world)) == before
    assert "behind" not in said and "not refreshed" not in said, said


def test_the_same_bytes_under_an_older_release_name_are_not_swapped(world, monkeypatch):
    tag = _pin(monkeypatch, (1, 0, 0))
    _installed_pair(world)
    _release(world)
    _leg(tag, world)
    meta = world.cfg / "service" / "nexus-pg.meta.json"
    meta.write_text(json.dumps(_sidecar(world) | {"tag": _OLD_TAG}), encoding="utf-8")
    world.fetched.clear()
    world.events.clear()

    _leg(tag, world)

    assert world.fetched == [(_SOURCE, _VARIANT)] and not world.stops
    assert _sidecar(world)["tag"] == _SOURCE


@pytest.mark.parametrize("failure", ["service-survives", "postgres-will-not-stop"])
def test_a_failed_refresh_leaves_a_bootable_prior_package_and_its_receipt(world, monkeypatch, failure):
    tag = _pin(monkeypatch, (1, 0, 0))
    _installed_pair(world)
    _release(world)
    before = world.marker(), _pair(world)
    real_ops = world.stack.ops

    def _ops(cfg):
        ops = real_ops(cfg)
        if failure == "service-survives":
            return dataclasses.replace(ops, stop_service=lambda: SimpleNamespace(
                pids=(4242,), refused=(), stubborn=(4242,), unsignalled=()))
        def _fail():
            raise RuntimeError("pg_ctl stop failed")
        return dataclasses.replace(ops, stop_pg=_fail)

    monkeypatch.setattr(replace_quiesce, "default_ops", _ops)

    said = _run("converged", world, monkeypatch, tag)

    assert "not refreshed" in said, said
    assert (world.marker(), _pair(world)) == before
    assert (world.root / "bundle" / "share" / "VARIANT").read_text(encoding="utf-8").strip() == "old"
    _cold_start(world, monkeypatch)
    assert (world.marker(), _pair(world)) == before


@pytest.mark.parametrize("route", ["converged", "install-binary"])
def test_after_a_refresh_a_cold_start_restores_the_new_17_archive(world, monkeypatch, route):
    tag = _pin(monkeypatch, (1, 0, 0))
    _installed_pair(world)
    _release(world)
    _run(route, world, monkeypatch, tag)
    world.fetched.clear()

    _cold_start(world, monkeypatch)

    assert not world.fetched
    _assert_on_17_with_pg_background(world)
    assert _pair(world)[0] == world.variants[_VARIANT].read_bytes()


@pytest.mark.parametrize("variable", ["NEXUS_PG_BIN", "NEXUS_PG_BUNDLE"])
@pytest.mark.parametrize("route", ["converged", "install-binary"])
def test_a_conflicting_override_refuses_the_move(world, monkeypatch, route, variable):
    tag = _pin(monkeypatch, (1, 0, 0))
    _installed_pair(world)
    _release(world)
    before = world.marker(), _pair(world)
    other = world.release / "other"
    if variable == "NEXUS_PG_BIN":
        value = pg_bundle.extract_bundle(_txz(world.release, "other.txz", background=True), other)
    else:
        value = _txz(world.release, "other.txz", background=True, variant="other")
    monkeypatch.setenv(variable, str(value))

    if route == "install-binary":
        result = _install_binary(world, tag)
        assert result.exit_code == 2 and variable in result.output, result.output
    else:
        said = "\n".join(_leg(tag, world))
        assert variable in said, said

    assert not world.fetched and "stop_pg" not in world.events
    assert (world.marker(), _pair(world)) == before


@pytest.mark.parametrize("route", ["converged", "install-binary"])
def test_an_override_naming_the_active_archive_holds_the_install(world, monkeypatch, route):
    """Replacing the tree under it would make the override conflict at the next start."""
    tag = _pin(monkeypatch, (1, 0, 0))
    _installed_pair(world)
    _release(world)
    before = world.marker(), _pair(world)
    monkeypatch.setenv("NEXUS_PG_BUNDLE", str(binary_install.pg_bundle_dest(world.cfg)))

    _run(route, world, monkeypatch, tag)

    assert not world.fetched and "stop_pg" not in world.events
    assert (world.marker(), _pair(world)) == before
