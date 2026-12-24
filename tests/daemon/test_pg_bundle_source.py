# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which bundle a PostgreSQL 17 install takes once the pin reaches 1.0.0 or later (nexus-lyfv5).

The held tag intended to publish, engine-service-v1.0.2, carries a PostgreSQL 19 default beside a PostgreSQL 17 variant, and later ordinary tags publish only the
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
import structlog
from click.testing import CliRunner

from nexus import engine_version, upgrade_finish
from nexus.commands.daemon import service_install_binary_cmd
from nexus.commands.init import _select_bundled_pg
from nexus.daemon import binary_install, pg_bundle_probe, pg_bundle_refresh, replace_quiesce
from nexus.daemon.replace_quiesce import RestartAfterReplaceError, default_ops
from nexus.db import pg_bundle, pg_provision
from tests.daemon._pg_bundle_world import (  # noqa: F401 - fixtures
    _converge, _nx_upgrade, _pg_ctl_runs_its_script, _service_starts, _txz, world,
)

_SOURCE = "engine-service-v1.0.2"
_ARCH = pg_bundle.current_platform_tag()
_DEFAULT = f"nexus-pg-{_ARCH}.txz"
_VARIANT = f"nexus-pg-{_ARCH}-pg17.12-vector0.8.7-pgbg2.0.5.txz"
_HELD = (1, 0, 2)  # the pin of the held tag intended to publish
_real_busy = pg_bundle_refresh.engine_busy_reason  # the world fixture stubs the module attribute; this is the real one


def _pin(monkeypatch, version: tuple[int, int, int]) -> str:
    tag = "engine-service-v" + ".".join(str(p) for p in version)
    monkeypatch.setattr(binary_install, "PINNED_SERVICE_TAG", tag)
    monkeypatch.setattr(engine_version, "REQUIRED_ENGINE_VERSION", version)
    monkeypatch.setattr(upgrade_finish, "REQUIRED_ENGINE_VERSION", version)
    return tag


def _release(world, *, variant_has_background: bool = True) -> None:
    """The asset set of the held release: the PostgreSQL 19 default and the PostgreSQL 17 variant."""
    world.ship(background=True, pg_version="19.0", vector="1.0.0", variant="default")
    world.ship_variant(_VARIANT, background=variant_has_background, pg_version="17.12", vector="0.8.7", variant="pg17")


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


@pytest.mark.parametrize("route", ["engine-change", "converged", "install-binary", "install-seam"])
def test_a_pg17_install_pinned_to_the_held_tag_ends_with_pg_background_on_17(world, monkeypatch, route):
    tag = _pin(monkeypatch, _HELD)
    _old_pg17(world)
    _release(world)

    if route == "engine-change":
        _converge(world, engine="older")
    elif route == "converged":
        _leg(tag, world)
    elif route == "install-binary":
        engine = {"asset": "engine", "version": "1.0.2", "sha256": "a" * 64, "source_url": "u"}
        with patch.object(binary_install, "install_binary", return_value=(world.cfg / "engine", engine)):
            result = CliRunner().invoke(service_install_binary_cmd, [tag, "--config-dir", str(world.cfg)])
        assert result.exit_code == 0, result.output
        assert _VARIANT in result.output and _SOURCE in result.output
    else:  # the download-and-extract function `install-binary` calls, with its own stop
        pg_bundle_refresh.install_and_extract_pg_bundle(tag, world.cfg, installed_by="test", quiesce=None)

    assert world.fetched == [(_SOURCE, _VARIANT)]
    _assert_on_17_with_pg_background(world)


@pytest.mark.parametrize("version", [(1, 0, 3), (1, 2, 0), (2, 0, 0)])
def test_the_pg17_source_stays_at_the_held_tag_when_the_pin_moves_past_it(world, monkeypatch, version):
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
    """A client without this selection cached the held tag's PostgreSQL 19 default as refused: same tag, another asset."""
    tag = _pin(monkeypatch, _HELD)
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
    tag = _pin(monkeypatch, _HELD)
    _old_pg17(world)
    _release(world)

    first = pg_bundle_refresh.prepare_refresh(tag, world.cfg)
    second = pg_bundle_refresh.prepare_refresh(tag, world.cfg)

    assert first.done is None and second.done is None, (first.done, second.done)
    assert world.fetched == [(_SOURCE, _VARIANT)]


def test_a_variant_without_pg_background_is_named_and_not_downloaded_again(world, monkeypatch):
    tag = _pin(monkeypatch, _HELD)
    _old_pg17(world)
    _release(world, variant_has_background=False)
    pg_bundle_refresh.install_and_extract_pg_bundle(tag, world.cfg, installed_by="test", quiesce=None)

    again = pg_bundle_refresh.prepare_refresh(tag, world.cfg)
    (row,) = pg_bundle_refresh.check_pg_bundle(world.cfg)

    assert _SOURCE in again.done.problem and world.fetched == [(_SOURCE, _VARIANT)]
    assert _SOURCE in row.fix_suggestions[0]


@pytest.mark.parametrize("lost", ["tree", "tree-and-archive"])
def test_a_lost_variant_tree_is_restored_from_the_same_asset(world, monkeypatch, lost):
    tag = _pin(monkeypatch, _HELD)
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
    tag = _pin(monkeypatch, _HELD)
    _old_pg17(world)

    (line,) = _leg(tag, world, **mode)
    (row,) = pg_bundle_refresh.check_pg_bundle(world.cfg)

    for text in (line, row.fix_suggestions[0]):
        assert "nx upgrade" in text and f"PostgreSQL 17 bundle of {_SOURCE}" in text, text
    assert not world.fetched


@pytest.mark.parametrize(("kw", "said"), [
    ({"cluster": "16"}, ("PostgreSQL 16", "PostgreSQL 17")),  # a swap moves no data: that is pg-upgrade's job
    ({"vector": "0.7.4"}, ("pgvector 0.8.7", "0.7.4")),       # the variant's pgvector is another line
], ids=["major-mismatch", "vector-line"])
def test_no_remedy_is_promised_that_would_be_refused(world, monkeypatch, kw, said):
    tag = _pin(monkeypatch, _HELD)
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
    world.ship(background=True, pg_version="17.5", vector=vector, variant="old")
    archive, _ = binary_install.install_pg_bundle(_OLD_TAG, world.cfg)
    pg_bundle.extract_bundle(archive, world.root)
    (world.cfg / "postgres").mkdir()
    (world.cfg / "postgres" / "PG_VERSION").write_text("17\n", encoding="utf-8")
    (world.cfg / "pg_credentials").write_text(f"PG_DATA={world.cfg / 'postgres'}\nPG_PORT=5433\n", encoding="utf-8")
    world.fetched.clear()
    world.events.clear()


def _install_binary(world, tag: str):
    engine = {"asset": "engine", "version": "1.0.2", "sha256": "a" * 64, "source_url": "u"}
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
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)

    _run(route, world, monkeypatch, tag)

    assert world.fetched == [(_SOURCE, _VARIANT)]
    _assert_on_17_with_pg_background(world)
    assert "'0.8.7'" in _control(world, "vector") and "'2.0'" in _control(world, "pg_background")
    assert (world.root / "bundle" / "bin" / "pg_ctl.py").read_text(encoding="utf-8").count("17.12") == 1
    assert world.stops.count("stop_pg") == 1


@pytest.mark.parametrize("route", _ROUTES)
def test_an_install_on_the_latest_17_bundle_is_left_alone(world, monkeypatch, route):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    _leg(tag, world)
    before = world.marker(), _pair(world)
    world.fetched.clear()
    world.events.clear()
    tag = _pin(monkeypatch, (1, 0, 3))  # a later release has no newer PostgreSQL 17 bundle

    said = _run(route, world, monkeypatch, tag)

    assert not world.fetched and "stop_pg" not in world.events
    assert (world.marker(), _pair(world)) == before
    assert "behind" not in said and "not refreshed" not in said, said


@pytest.mark.parametrize("route", ["nx-upgrade", "converged"])
def test_a_pg19_install_is_left_alone(world, monkeypatch, route):
    tag = _pin(monkeypatch, _HELD)
    world.install_old(background=True, variant="old", cluster="19", pg_version="19.0", vector="1.0.0")
    _release(world)

    _run(route, world, monkeypatch, tag)

    assert not world.fetched and not world.stops


@pytest.mark.parametrize("route", _ROUTES)
def test_a_17_install_on_a_newer_pgvector_line_is_left_alone(world, monkeypatch, route):
    """RDR-272 takes a 17 install to pgvector 1.0.0 as its own step; the 0.8.7 variant is not newer than that."""
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world, vector="1.0.0")
    _release(world)
    before = world.marker(), _pair(world)

    said = _run(route, world, monkeypatch, tag)

    assert not world.fetched and "stop_pg" not in world.events
    assert (world.marker(), _pair(world)) == before
    assert "behind" not in said and "not refreshed" not in said, said


def test_the_same_bytes_under_an_older_release_name_are_not_swapped(world, monkeypatch):
    tag = _pin(monkeypatch, _HELD)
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
    tag = _pin(monkeypatch, _HELD)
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
    tag = _pin(monkeypatch, _HELD)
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
    tag = _pin(monkeypatch, _HELD)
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
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    before = world.marker(), _pair(world)
    monkeypatch.setenv("NEXUS_PG_BUNDLE", str(binary_install.pg_bundle_dest(world.cfg)))

    _run(route, world, monkeypatch, tag)

    assert not world.fetched and "stop_pg" not in world.events
    assert (world.marker(), _pair(world)) == before


# ── The new server has to start before anything old is dropped ───────────────


def _tree_variant(world) -> str:
    return (world.root / "bundle" / "share" / "VARIANT").read_text(encoding="utf-8").strip()


def _old_tree_kept(world) -> Path:
    return world.root.parent / "pg-bundle.replaced"


def _servers(world, monkeypatch, *, refuses: tuple[str, ...] = (), running: bool = True,
             stop_fails_after_start: bool = False, interrupts: tuple[str, ...] = ()) -> list[tuple[str, tuple[bytes, bytes], bool]]:
    """The stack's PostgreSQL: it refuses to start on a tree whose VARIANT is in *refuses*, its own cluster
    (``start_pg``) or a trial one (``probe_pg``) alike, and a tree whose variant is in *interrupts* gets a Ctrl-C
    during that start. Returns what was on disk at each start: the tree's VARIANT, the
    recovery pair, and whether the displaced tree was still there."""
    seen: list = []
    real_ops = world.stack.ops

    def _ops(cfg):
        ops = real_ops(cfg)

        def _start(event):
            world.events.append(event)
            pair = _pair(world) if binary_install.pg_bundle_dest(world.cfg).is_file() else None
            seen.append((_tree_variant(world), pair, _old_tree_kept(world).is_dir()))
            if _tree_variant(world) in interrupts:
                raise KeyboardInterrupt
            if _tree_variant(world) in refuses:
                raise RuntimeError("the server will not start")

        def start_pg():
            _start("start_pg")

        def probe_pg():
            _start("probe_pg")

        def stop_pg():
            if stop_fails_after_start and "start_pg" in world.events:
                raise RuntimeError("pg_ctl stop failed")
            world.events.append("stop_pg")

        return dataclasses.replace(ops, start_pg=start_pg, stop_pg=stop_pg, probe_pg=probe_pg, pg_running=lambda: running)

    monkeypatch.setattr(replace_quiesce, "default_ops", _ops)
    return seen


def _cluster_untouched(world) -> bool:
    """A cluster that was not running was neither started nor stopped: either would write to its WAL."""
    return not {"start_pg", "stop_pg"} & set(world.stops)


def _swap(route: str, world, monkeypatch, tag: str) -> str:
    """One refresh by *route*, whatever it ends in; returns what it said."""
    if route == "install-binary":
        result = _install_binary(world, tag)
        return f"exit {result.exit_code}\n{result.output}"
    if route == "install-seam":
        try:
            pg_bundle_refresh.install_and_extract_pg_bundle(tag, world.cfg, installed_by="test", quiesce=None)
        except RestartAfterReplaceError as exc:
            return str(exc)
        return ""
    return _run(route, world, monkeypatch, tag)


_SWAP_ROUTES = [*_ROUTES, "install-seam"]


@pytest.mark.parametrize("running", [True, False], ids=["postgres-running", "postgres-stopped"])
@pytest.mark.parametrize("route", _SWAP_ROUTES)
def test_the_old_tree_and_recovery_pair_stay_until_the_new_server_has_started(world, monkeypatch, route, running):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    before = _pair(world)
    seen = _servers(world, monkeypatch, running=running)

    _swap(route, world, monkeypatch, tag)

    assert seen == [("pg17", before, True)], seen
    _assert_on_17_with_pg_background(world)
    assert _pair(world)[0] == world.variants[_VARIANT].read_bytes()
    assert not _old_tree_kept(world).exists()
    if running:  # this run stopped it, so starting it again is the proof
        assert "probe_pg" not in world.stops, world.stops
    else:
        assert _cluster_untouched(world) and "probe_pg" in world.stops, world.stops


@pytest.mark.parametrize("running", [True, False], ids=["postgres-running", "postgres-stopped"])
@pytest.mark.parametrize("route", _SWAP_ROUTES)
def test_a_new_server_that_does_not_start_leaves_the_install_on_its_old_package(world, monkeypatch, route, running):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    before = world.marker(), _pair(world)
    seen = _servers(world, monkeypatch, refuses=("pg17",), running=running)

    said = _swap(route, world, monkeypatch, tag)

    assert "did not start" in said and "put back" in said and "refreshed the PostgreSQL bundle" not in said, said
    assert "NEEDS HUMAN" not in said, said
    if route == "install-binary":
        assert said.startswith("exit 2"), said
    assert [s[0] for s in seen] == (["pg17", "old"] if running else ["pg17"]), seen
    assert running or _cluster_untouched(world), world.stops
    assert (world.marker(), _pair(world)) == before and _tree_variant(world) == "old"
    if route in ("nx-upgrade", "engine-change", "converged"):  # a trial's log is not the install's pg.log
        assert ("postgres/pg.log" in said) == running, said
    assert "'0.8.2'" in _control(world, "vector")
    assert not _old_tree_kept(world).exists() and not (world.root.parent / "pg-bundle.failed").exists()
    assert pg_bundle_refresh.bundle_outdated(world.cfg, tag), "still behind, so it stays visible"
    monkeypatch.setattr(replace_quiesce, "default_ops", world.stack.ops)
    _cold_start(world, monkeypatch)
    assert (world.marker(), _pair(world)) == before and _tree_variant(world) == "old"


def test_an_engine_change_whose_new_server_does_not_start_still_restarts_the_service(world, monkeypatch):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    _servers(world, monkeypatch, refuses=("pg17",))

    actions, install, cycle = _converge(world, engine="older")

    install.assert_called_once()
    assert _service_starts(cycle) == 1
    assert any("converged engine" in a for a in actions), actions
    assert any("not refreshed" in a and "did not start" in a for a in actions), actions
    assert not any("engine convergence failed" in a for a in actions), actions


@pytest.mark.parametrize(("kw", "tree"), [
    ({"refuses": ("pg17", "old")}, "old"),                          # put back, and the old one does not start either
    ({"refuses": ("pg17",), "stop_fails_after_start": True}, "pg17"),  # cannot be put back under a running server
], ids=["neither-starts", "cannot-put-back"])
def test_a_refresh_that_leaves_no_server_needs_a_human(world, monkeypatch, kw, tree):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    before = _pair(world)
    _servers(world, monkeypatch, **kw)

    said = "\n".join(_leg(tag, world))

    assert "NEEDS HUMAN" in said and "did not start" in said and "refreshed the PostgreSQL bundle" not in said, said
    assert _tree_variant(world) == tree and _pair(world) == before
    assert _old_tree_kept(world).is_dir() == (tree == "pg17"), "the displaced tree is kept while it is still needed"


@pytest.mark.parametrize("missing", ["nexus-pg.meta.json", "archive"])
def test_half_a_recovery_pair_is_not_overwritten_before_the_new_server_starts(world, monkeypatch, missing):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    service = world.cfg / "service"
    gone = binary_install.pg_bundle_dest(world.cfg) if missing == "archive" else service / missing
    kept = service / "nexus-pg.meta.json" if missing == "archive" else binary_install.pg_bundle_dest(world.cfg)
    gone.unlink()
    before = kept.read_bytes()
    real_ops = world.stack.ops

    def _ops(cfg):
        def start_pg():
            if _tree_variant(world) == "pg17":
                raise RuntimeError("the server will not start")

        return dataclasses.replace(real_ops(cfg), start_pg=start_pg)

    monkeypatch.setattr(replace_quiesce, "default_ops", _ops)

    _leg(tag, world)

    assert _tree_variant(world) == "old" and kept.read_bytes() == before and not gone.exists()


def test_a_recovery_pair_that_cannot_be_saved_is_reported_and_saved_by_the_next_run(world, monkeypatch):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    before = _pair(world)
    real_copy = binary_install._atomic_copy
    dest = binary_install.pg_bundle_dest(world.cfg)

    def _disk_full_at_the_pair(src, dst, **kw):
        if dst == dest:
            raise OSError("disk full")
        return real_copy(src, dst, **kw)

    monkeypatch.setattr(binary_install, "_atomic_copy", _disk_full_at_the_pair)
    said = "\n".join(_leg(tag, world))

    assert "recovery" in said and "disk full" in said, said
    assert _tree_variant(world) == "pg17" and _pair(world) == before

    monkeypatch.setattr(binary_install, "_atomic_copy", real_copy)
    world.events.clear()
    _leg(tag, world)

    _assert_on_17_with_pg_background(world)
    assert _pair(world)[0] == world.variants[_VARIANT].read_bytes() and "stop_pg" not in world.events
    pending = world.cfg / "service" / "pg-pending"
    assert not list(pending.iterdir()), list(pending.iterdir())


def test_install_binary_prints_no_path_that_is_gone_when_it_ends(world, monkeypatch):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)

    result = _install_binary(world, tag)

    printed = [line for line in result.output.splitlines() if line.strip().startswith("->")]
    assert result.exit_code == 0 and printed and not [line for line in printed if "pg-pending" in line], result.output


# ── The idle gate, the doctor row and the quieter cases ──────────────────────


@pytest.mark.parametrize("route", ["converged", "engine-change"])
def test_a_running_data_move_holds_the_pg17_move(world, monkeypatch, route):
    """With the REAL busy rule: this install has pg_background, so a working move can be running on it."""
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    before = world.marker(), _pair(world)
    monkeypatch.setattr(pg_bundle_refresh, "engine_busy_reason", _real_busy)
    monkeypatch.setattr(pg_bundle_refresh, "_engine_status", lambda: {
        "boot_work": [{"id": "data-move:w", "what": "working: w: 3 of 9 chunks"}]})
    monkeypatch.setattr(pg_bundle_refresh, "_service_up", lambda _cfg: True)
    monkeypatch.setattr(pg_bundle_refresh, "_progress_rows", lambda _cfg: 0)

    said = _run(route, world, monkeypatch, tag)

    assert "working: w" in said and ("deferred" in said or "held back" in said), said
    assert not world.fetched and "stop_pg" not in world.events
    assert (world.marker(), _pair(world)) == before


def test_doctor_has_a_row_for_a_deferred_move_until_it_happens(world, monkeypatch):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    world.busy = "the engine reports background work"
    said = "\n".join(_leg(tag, world))

    (row,) = pg_bundle_refresh.check_pg_bundle(world.cfg)

    assert "deferred" in said
    assert row.warn and "behind" in row.detail and "pg_background" not in row.detail, row.detail
    assert "nx upgrade" in row.fix_suggestions[0] and "idle" in row.fix_suggestions[0], row.fix_suggestions

    world.busy = None
    _leg(tag, world)

    assert pg_bundle_refresh.check_pg_bundle(world.cfg) == []


def test_a_corrupt_vector_control_is_a_refusal_not_a_crash(world, monkeypatch):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    (world.root / _EXT / "vector.control").write_bytes(b"\xff\xfe\x00 not text")
    before = world.marker(), _pair(world)

    said = "\n".join(_leg(tag, world))
    (row,) = pg_bundle_refresh.check_pg_bundle(world.cfg)
    result = _install_binary(world, tag)

    assert "vector.control" in said and "vector.control" in row.fix_suggestions[0], (said, row.fix_suggestions)
    assert result.exit_code == 2 and "vector.control" in result.output, result.output
    assert not world.fetched and "stop_pg" not in world.events
    assert (world.marker(), _pair(world)) == before


def test_an_installed_pgvector_version_that_cannot_be_read_is_logged(world, monkeypatch):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    (world.root / _EXT / "vector.control").write_text("comment = 'no version'\n", encoding="utf-8")

    with structlog.testing.capture_logs() as logs:
        assert _leg(tag, world) == []

    assert [e for e in logs if e["event"] == "pg_bundle_vector_version_unreadable"], logs
    assert not world.fetched


def test_nx_upgrade_says_when_an_override_keeps_the_pg17_bundle(world, monkeypatch):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    monkeypatch.setenv("NEXUS_PG_BUNDLE", str(binary_install.pg_bundle_dest(world.cfg)))

    said = _run("nx-upgrade", world, monkeypatch, tag)

    notes = [line for line in said.splitlines() if "NEXUS_PG_BUNDLE" in line]
    assert len(notes) == 1 and "left as it is" in notes[0], said


def test_only_the_pg17_variant_is_verified_against_its_own_release_identity(world, monkeypatch):
    tag = _pin(monkeypatch, _HELD)
    _old_pg17(world)
    _release(world)
    _leg(tag, world)
    (variant,) = world.identities

    def signed_by(ref: str) -> str:
        return f"https://github.com/Hellblazer/nexus/.github/workflows/engine-service-release.yml@refs/tags/{ref}"

    assert binary_install.identity_matches(signed_by(_SOURCE), pattern=variant)
    for other in ("engine-service-v1.0.0", "engine-service-v1.0.1", "engine-service-v1.0.20", "engine-service-v0.1.217"):
        assert not binary_install.identity_matches(signed_by(other), pattern=variant), other

    world.identities.clear()
    world.ship(background=True, pg_version="17.5", vector="0.8.7", variant="older-release")
    binary_install.install_pg_bundle("engine-service-v0.1.217", world.cfg)

    assert world.identities == [None]


def test_a_pin_at_the_1_0_0_threshold_takes_the_variant_from_the_held_tag(world, monkeypatch):
    """1.0.0 is where the default moved to PostgreSQL 19; it was never published, so the variant is not asked of it."""
    tag = _pin(monkeypatch, (1, 0, 0))
    _old_pg17(world)
    _release(world)

    _leg(tag, world)

    assert world.fetched == [(_SOURCE, _VARIANT)]
    _assert_on_17_with_pg_background(world)


def test_a_refresh_of_a_stopped_cluster_never_starts_it(world, monkeypatch):
    """The upgrade harness's shape: PostgreSQL already stopped, the service restart left to the caller. A start and stop
    of the install's own cluster here wrote a shutdown checkpoint into it (176 bytes of WAL, trial leg 3h B)."""
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    _servers(world, monkeypatch, running=False)
    prep = pg_bundle_refresh.prepare_refresh(tag, world.cfg)

    shared = replace_quiesce.SharedQuiesce(world.cfg, restart_after=False)
    with shared:
        result = pg_bundle_refresh.apply_refresh(prep, world.cfg, shared.guard("pg_bundle"))

    assert result.refreshed and not result.problem, result
    assert world.stops == ["stop_service", "probe_pg"], world.stops
    _assert_on_17_with_pg_background(world)
    assert not _old_tree_kept(world).exists() and _pair(world)[0] == world.variants[_VARIANT].read_bytes()


# ── A swap that ends before the new tree is proven ───────────────────────────


@pytest.mark.parametrize("running", [True, False], ids=["during-the-start", "during-the-trial"])
def test_an_interrupted_proof_puts_the_old_package_back(world, monkeypatch, running):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    before = world.marker(), _pair(world)
    _servers(world, monkeypatch, interrupts=("pg17",), running=running)

    with pytest.raises(KeyboardInterrupt):
        _leg(tag, world)

    assert (world.marker(), _pair(world)) == before and _tree_variant(world) == "old"
    assert not _old_tree_kept(world).exists() and not (world.root.parent / "pg-bundle.failed").exists()
    seen = _servers(world, monkeypatch, running=running)

    _leg(tag, world)

    assert [s[0] for s in seen] == ["pg17"], seen
    _assert_on_17_with_pg_background(world)


def _leave_an_unproven_tree(world, monkeypatch, tag: str, how: str) -> None:
    """The new tree stays in place: the server started on it cannot be stopped, so the old one cannot be put back.
    *how* the proof ended: a Ctrl-C, or a refusal to start."""
    kw = {"interrupts": ("pg17",)} if how == "interrupted" else {"refuses": ("pg17",)}
    _servers(world, monkeypatch, stop_fails_after_start=True, **kw)
    if how == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            _leg(tag, world)
    else:
        said = "\n".join(_leg(tag, world))
        assert "NEEDS HUMAN" in said and "nx init" in said, said
    assert _tree_variant(world) == "pg17" and _old_tree_kept(world).is_dir()


@pytest.mark.parametrize("starts", [True, False], ids=["it-starts", "it-does-not"])
@pytest.mark.parametrize("how", ["interrupted", "refused"])
@pytest.mark.parametrize("route", ["converged", "engine-change", "install-binary"])
def test_a_tree_left_unproven_is_proven_or_undone_by_the_next_run(world, monkeypatch, route, how, starts):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    before = world.marker(), _pair(world)
    _leave_an_unproven_tree(world, monkeypatch, tag, how)
    assert _pair(world) == before[1]
    assert pg_bundle_refresh.bundle_outdated(world.cfg, tag)
    [row] = pg_bundle_refresh.check_pg_bundle(world.cfg)
    assert "interrupted" in row.detail, row
    world.events.clear()
    monkeypatch.setattr(pg_bundle_refresh, "_REFRESH_FAILURES", {})  # the next run is a new process
    seen = _servers(world, monkeypatch, refuses=() if starts else ("pg17",))

    _swap(route, world, monkeypatch, tag)

    assert seen and seen[0][:2] == ("pg17", before[1]), seen  # proven again, not taken as in place
    if starts:
        _assert_on_17_with_pg_background(world)
        assert _pair(world)[0] == world.variants[_VARIANT].read_bytes()
        assert not pg_bundle_refresh.bundle_outdated(world.cfg, tag)
    else:
        assert (world.marker(), _pair(world)) == before and _tree_variant(world) == "old"


def test_another_archive_over_an_unproven_tree_falls_back_to_the_last_proven_one(world, monkeypatch):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    before = world.marker()
    _leave_an_unproven_tree(world, monkeypatch, tag, "interrupted")
    newer = _txz(world.release, "newer.txz", background=True, variant="newer", pg_version="17.12", vector="0.8.7")
    _servers(world, monkeypatch, refuses=("newer",))

    with pytest.raises(RestartAfterReplaceError):
        pg_bundle.extract_bundle(newer, world.root)

    assert world.marker() == before and _tree_variant(world) == "old"


# ── The displaced recovery archive stays until the next swap ─────────────────


@pytest.mark.parametrize("running", [True, False], ids=["postgres-running", "postgres-stopped"])
@pytest.mark.parametrize("route", ["converged", "engine-change", "install-binary"])
def test_the_displaced_archive_is_kept_and_restores_the_old_package(world, monkeypatch, route, running):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    before = world.marker(), _pair(world)
    _servers(world, monkeypatch, running=running)

    said = _swap(route, world, monkeypatch, tag)

    assert "service/pg-previous" in said and "nx init" in said, said
    _assert_on_17_with_pg_background(world)
    service = world.cfg / "service"
    for kept in (service / "pg-previous").iterdir():  # by hand, as the message says
        shutil.copy(kept, service / kept.name)
    monkeypatch.setattr(replace_quiesce, "default_ops", world.stack.ops)
    _cold_start(world, monkeypatch)
    assert (world.marker(), _pair(world)) == before and _tree_variant(world) == "old"


def test_a_half_saved_pair_does_not_overwrite_the_kept_archive(world, monkeypatch):
    tag = _pin(monkeypatch, _HELD)
    _installed_pair(world)
    _release(world)
    before = _pair(world)
    real_write = binary_install._atomic_write_json
    receipt = world.cfg / "service" / "nexus-pg.meta.json"

    def _disk_full_at_the_receipt(path, payload, **kw):
        if path == receipt:
            raise OSError("disk full")
        return real_write(path, payload, **kw)

    monkeypatch.setattr(binary_install, "_atomic_write_json", _disk_full_at_the_receipt)
    _leg(tag, world)
    monkeypatch.setattr(binary_install, "_atomic_write_json", real_write)

    _leg(tag, world)

    previous = world.cfg / "service" / "pg-previous"
    assert (previous / binary_install.pg_bundle_dest(world.cfg).name).read_bytes() == before[0]
    assert (previous / "nexus-pg.meta.json").read_bytes() == before[1]


def test_the_trial_start_uses_the_swapped_trees_binaries_whatever_the_override(world, monkeypatch, tmp_path):
    _installed_pair(world)
    other = pg_bundle.extract_bundle(_txz(world.release, "other.txz", background=True), tmp_path / "other")
    monkeypatch.setenv("NEXUS_PG_BIN", str(other))
    probed: list = []
    monkeypatch.setattr(pg_bundle_probe, "probe_bundle", lambda bins, work_dir: probed.append(bins.bin_dir))

    default_ops(world.cfg).probe_pg()

    assert probed == [pg_bundle.bundle_bin_dir(world.root)]
