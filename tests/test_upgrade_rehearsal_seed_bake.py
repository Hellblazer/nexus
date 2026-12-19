# SPDX-License-Identifier: AGPL-3.0-or-later
"""``bake`` and the full-seed publish of the 6e shared seed store (nexus-zzbtl), offline against the fake world of
``tests/test_upgrade_rehearsal_rehearse.py`` (a fake uv, a prepare stand-in, a fake psql) and real tar and zstd.

A bake is a start's preparation and nothing else: install the previous client, seed in full, save to the host's cache,
read the entry back with a restore (the checks a run makes), publish. What is pinned: each stage's failure stops the bake
with its own reason and publishes nothing; a rebake seeds again and replaces; a host with no store says how to relay; a
wrong platform is refused before any command; the driver's full-seed save publishes from the host's own cache only, and a
publish failure never fails a start.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.test_upgrade_rehearsal_rehearse import UV, World, _script, ur
from tests.test_upgrade_rehearsal_seed_cache_wiring import FROM, PIN_LINES, cfg, entries, label
from tests.test_upgrade_rehearsal_seed_store import st

VERSION = "8.0.0"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert shutil.which("zstd"), "the store needs zstd on PATH"
    w = World(tmp_path, monkeypatch)
    _script(w.fakebin / "uv", UV + PIN_LINES, w.state)
    monkeypatch.setattr(ur.seed_cache, "stopped_clean", lambda _config: None)
    monkeypatch.setattr(ur.seed_cache, "free_port", lambda: 55123)
    monkeypatch.setattr(ur.seed_cache, "rows_with_pg_up", lambda _config, work: work())
    (tmp_path / "seeder.py").write_text("# the seeder\n")
    return w


def run_bake(w: World, **kw):
    kw.setdefault("cache_root", w.root / "cache")
    kw.setdefault("install_root", w.root / "installs")
    kw.setdefault("shared", st.Endpoint(None, shared_root=str(w.root / "shared")))
    return st.bake(VERSION, driver=ur, prepare_cmd=w.prepare_cmd, **kw)


def seeded(w: World) -> int:
    return sum(c.startswith("prepare ") for c in w.calls())


def shared_files(w: World) -> list[str]:
    d = w.root / "shared"
    return sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()) if d.is_dir() else []


def test_a_bake_seeds_saves_reads_back_and_publishes(world: World) -> None:
    lines: list[str] = []
    res = run_bake(world, log=lines.append)
    assert res.ok and res.published is not None and res.published.status == "published", (res.reason, res.published)
    assert seeded(world) == 1 and res.rows == 60000
    cache_dir = world.root / "cache"
    assert [p.name for p in cache_dir.iterdir() if p.is_dir()] == [res.name], "the entry is in the host's own cache too"
    plat = ur.seed_cache.platform_tag()
    assert shared_files(world) == [f"{plat}/{res.name}.manifest.json", f"{plat}/{res.name}.tar.zst"]
    assert any("seeding 8.0.0" in m for m in lines)
    assert "conexus==8.0.0" in " ".join(world.calls())


def test_the_published_entry_is_the_one_a_run_restores(world: World, tmp_path: Path) -> None:
    """The store's entry and a 6e run's key are the same: a start on another host restores what this bake made."""
    res = run_bake(world)
    assert res.ok, res.reason
    run_cache = tmp_path / "runner-cache"
    shared = st.Endpoint(None, shared_root=str(world.root / "shared"))
    got = st.fetch(shared, st.Endpoint(None, cache_root=str(run_cache)), VERSION)
    assert got.status == "fetched", got.reason
    before = seeded(world)
    v = ur.rehearse(FROM, cfg(world, "run", seed_cache_dir=run_cache))
    assert seeded(world) == before, "the run restored the fetched entry and did not seed"
    assert label(v).startswith(f"store restored from cache {res.name}") and v["state"] == "PASSED"


def test_a_rebake_seeds_again_and_replaces_the_entry(world: World) -> None:
    first = run_bake(world)
    second = run_bake(world)
    assert first.ok and second.ok and seeded(world) == 2
    assert first.name == second.name and second.published.status == "published"
    assert len(shared_files(world)) == 2


def test_a_host_with_no_store_saves_and_says_so(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(st.SHARED_ENV, str(world.root / "none"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(world.root / "xdg"))
    res = run_bake(world, shared=None)
    # the env var names a path, so this host does have a store location; unset it for the no-store case
    assert res.ok
    monkeypatch.delenv(st.SHARED_ENV)
    # the default path is the store only on the store host; name another one so the case holds on chas too
    monkeypatch.setenv(st.STORE_HOST_ENV, "no-such-store-host")
    shutil.rmtree(world.root / "cache")
    res = run_bake(world, shared=None)
    assert res.ok and res.published is None and res.reason == "no shared store on this host"
    assert [p.name for p in (world.root / "cache").iterdir() if p.is_dir()] == [res.name]


def test_a_wrong_platform_is_refused_before_any_command(world: World) -> None:
    res = run_bake(world, platform="plan9-mips")
    assert not res.ok and "this host is " in res.reason and "not plan9-mips" in res.reason
    assert not (world.state / "calls.log").exists()


@pytest.mark.parametrize("start, kind", [("8.0.0+engine-first", "real"), ("8.0.0", "gold"), ("8.0.0; rm", "real")])
def test_only_a_plain_version_of_a_known_family_is_baked(world: World, start: str, kind: str) -> None:
    res = st.bake(start, kind=kind, driver=ur, cache_root=world.root / "cache")
    assert not res.ok and "is not a start the cache keeps" in res.reason
    assert not (world.state / "calls.log").exists()


def test_a_failing_seeder_stops_the_bake_and_publishes_nothing(world: World) -> None:
    world.flag("prepare_fail")
    res = run_bake(world)
    assert not res.ok and res.reason.startswith("prepare ")
    assert shared_files(world) == [] and not (world.root / "cache").exists()


def test_a_failing_install_stops_the_bake_before_the_seeder(world: World) -> None:
    world.flag("uv_fail_prev")
    res = run_bake(world)
    assert not res.ok and res.reason.startswith("install-prev ") and seeded(world) == 0


def test_a_store_under_the_floor_is_not_saved_or_published(world: World) -> None:
    (world.state / "rows").write_text("10\n")
    res = run_bake(world)
    assert not res.ok and "below the floor" in res.reason
    assert shared_files(world) == []


def test_an_entry_that_does_not_restore_is_not_published(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ur.seed_cache.SeedCache, "restore", lambda self, *a, **k: ur.seed_cache.Restore(False, "payload does not match its manifest"))
    res = run_bake(world)
    assert not res.ok and res.reason == "the saved entry does not restore: payload does not match its manifest"
    assert shared_files(world) == []


def test_a_dead_store_leaves_a_saved_entry_and_a_failed_publish(world: World) -> None:
    res = run_bake(world, shared=st.Endpoint("dead@chas", shared_root=str(world.root / "shared")))
    assert res.ok and res.published is not None and res.published.status == "failed"


def test_the_work_dir_a_bake_makes_is_removed_unless_kept(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    tmpd = world.root / "tmpd"
    tmpd.mkdir()
    monkeypatch.setattr(st.tempfile, "tempdir", str(tmpd))
    assert run_bake(world).ok
    assert [p.name for p in tmpd.iterdir() if p.name.startswith("seed-bake-")] == []
    assert run_bake(world, keep_work=True).ok
    assert len([p for p in tmpd.iterdir() if p.name.startswith("seed-bake-")]) == 1


# --- the driver's full seed publishes ----------------------------------------------------------------------------------


def test_a_full_seed_on_a_host_with_a_store_publishes_and_the_row_says_so(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ur.seed_cache.CACHE_ENV, str(world.root / "seed-cache"))
    monkeypatch.setenv(st.SHARED_ENV, str(world.root / "shared"))
    v = ur.rehearse(FROM, cfg(world, "w1"))
    assert "saved " in label(v) and "published to the shared store" in label(v), label(v)
    assert len(shared_files(world)) == 2 and v["state"] == "PASSED"


def test_a_cache_that_is_not_the_hosts_own_does_not_publish_and_the_row_is_unchanged(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(st.SHARED_ENV, str(world.root / "shared"))
    v = ur.rehearse(FROM, cfg(world, "w1"))
    assert shared_files(world) == [] and "shared store" not in label(v) and len(entries(world)) == 1


def test_a_publish_that_fails_does_not_fail_the_start(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ur.seed_cache.CACHE_ENV, str(world.root / "seed-cache"))
    monkeypatch.setenv(st.SHARED_ENV, str(world.root / "shared"))
    monkeypatch.setattr(ur.seed_store, "publish", lambda *a, **k: st.Published("failed", "x", "disk full"))
    v = ur.rehearse(FROM, cfg(world, "w1"))
    assert v["state"] == "PASSED" and "not published: disk full" in label(v)


def test_a_publish_that_raises_does_not_fail_the_start(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ur.seed_cache.CACHE_ENV, str(world.root / "seed-cache"))
    monkeypatch.setenv(st.SHARED_ENV, str(world.root / "shared"))

    def boom(*_a, **_k):
        raise RuntimeError("unforeseen")

    monkeypatch.setattr(ur.seed_store, "publish_after_save", boom)
    v = ur.rehearse(FROM, cfg(world, "w1"))
    assert v["state"] == "PASSED" and "not published: RuntimeError: unforeseen" in label(v)


# --- the command line ------------------------------------------------------------------------------------------------------


def _main_with(monkeypatch: pytest.MonkeyPatch, res: object, capsys: pytest.CaptureFixture, *extra: str) -> tuple[int, str]:
    seen: dict = {}

    def fake(version: str, **kw) -> object:
        seen.update(version=version, **kw)
        return res

    monkeypatch.setattr(st, "bake", fake)
    rc = st.main(["bake", "--from-version", "7.76.0", "--platform", "linux-x86_64", *extra])
    assert seen["version"] == "7.76.0" and seen["platform"] == "linux-x86_64"
    return rc, capsys.readouterr().out


def test_bake_exits_0_when_published(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    res = st.Baked(True, name="7.76.0-real-" + "a" * 16, rows=140000, published=st.Published("published", "n", bytes=1_000_000))
    rc, out = _main_with(monkeypatch, res, capsys, "--to", "local")
    assert rc == 0 and "SEED BAKE: PUBLISHED 7.76.0-real-" in out and "140000 rows" in out


def test_bake_exits_3_and_names_the_relay_when_saved_but_not_published(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    res = st.Baked(True, name="7.76.0-real-" + "a" * 16, rows=140000, reason="no shared store on this host")
    rc, out = _main_with(monkeypatch, res, capsys)
    assert rc == 3 and "NOT PUBLISHED: no shared store on this host" in out
    assert "publish --from-version 7.76.0 --from <this host's user@host> --to nxtest@chas" in out


def test_bake_exits_1_when_it_fails(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    rc, out = _main_with(monkeypatch, st.Baked(False, reason="prepare failed: exit 3"), capsys)
    assert rc == 1 and "SEED BAKE: FAILED 7.76.0: prepare failed: exit 3" in out
