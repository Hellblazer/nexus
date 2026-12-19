# SPDX-License-Identifier: AGPL-3.0-or-later
"""``bake`` makes the install cache beside the seed (nexus-zzbtl), offline against the fake world of
``tests/test_upgrade_rehearsal_rehearse.py`` with a fake uv that fills ``$UV_CACHE_DIR`` the way a cold install does.

One bake, both entries: the previous client is installed once, cold, into a uv cache built aside; that cache is moved into the
host's install root and published beside the seed. ``--install-only`` makes only the cache (no seed, no PG), and
``--no-install-cache`` only the seed. A cache that comes out empty, or an install that fails, never costs the seed its entry
(the install failing is the seed's failure too: there is no client to seed with), and each outcome has its own line and exit code.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.test_upgrade_rehearsal_install_cache import MB, ic
from tests.test_upgrade_rehearsal_rehearse import UV, World, _script, ur
from tests.test_upgrade_rehearsal_seed_bake import VERSION, run_bake, seeded, shared_files
from tests.test_upgrade_rehearsal_seed_cache_wiring import PIN_LINES
from tests.test_upgrade_rehearsal_seed_store import st

# what a cold `uv tool install` leaves in the cache it is given, and where it was told to put it
FILL = """
echo "UV_CACHE_DIR=${UV_CACHE_DIR-unset} $*" >> $S/uv_env.log
if [ -n "$UV_CACHE_DIR" ] && [ ! -e $S/uv_nofill ]; then
  mkdir -p "$UV_CACHE_DIR/archive-v0"
  head -c 2097152 /dev/zero > "$UV_CACHE_DIR/archive-v0/torch.bin"
fi
"""


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert shutil.which("zstd"), "the store needs zstd on PATH"
    w = World(tmp_path, monkeypatch)
    _script(w.fakebin / "uv", UV.replace('echo "uv $*" >> $S/calls.log\n', 'echo "uv $*" >> $S/calls.log\n' + FILL) + PIN_LINES, w.state)
    monkeypatch.setattr(ur.seed_cache, "stopped_clean", lambda _config: None)
    monkeypatch.setattr(ur.seed_cache, "free_port", lambda: 55123)
    monkeypatch.setattr(ur.seed_cache, "rows_with_pg_up", lambda _config, work: work())
    (tmp_path / "seeder.py").write_text("# the seeder\n")
    return w


def uv_env(w: World) -> list[str]:
    return [ln for ln in (w.state / "uv_env.log").read_text().splitlines() if "conexus==" in ln]


def iname() -> str:
    return ic.entry_name(VERSION, ur.seed_cache.platform_tag(), ur.Config.__dataclass_fields__["python"].default)


def test_one_bake_makes_the_seed_and_the_install_cache_and_publishes_both(world: World) -> None:
    lines: list[str] = []
    res = run_bake(world, log=lines.append)
    assert res.ok and res.published.status == "published", res.reason
    assert res.install is not None and res.install.ok and res.install.published.status == "published", res.install
    plat = ur.seed_cache.platform_tag()
    assert shared_files(world) == sorted([
        f"{plat}/{res.name}.manifest.json", f"{plat}/{res.name}.tar.zst",
        f"{plat}/{iname()}.manifest.json", f"{plat}/{iname()}.tar.zst",
    ])
    assert ic.find(world.root / "installs", VERSION, plat, ur.Config.__dataclass_fields__["python"].default)[0] is not None
    assert seeded(world) == 1


def test_the_previous_client_is_installed_once_cold_into_a_cache_built_aside(world: World) -> None:
    assert run_bake(world).ok
    (line,) = uv_env(world)
    assert "/.tmp-bake-" in line.split()[0] and line.endswith(f"tool install --python 3.12 conexus=={VERSION}"), line
    assert not [p for p in (world.root / "installs").iterdir() if p.name.startswith(".")], "no temp dir left"


def test_install_only_makes_the_cache_and_no_seed(world: World) -> None:
    res = run_bake(world, install_only=True)
    assert res.ok and res.install.ok and res.install.published.status == "published"
    assert seeded(world) == 0 and not (world.root / "cache").exists()
    plat = ur.seed_cache.platform_tag()
    assert shared_files(world) == [f"{plat}/{iname()}.manifest.json", f"{plat}/{iname()}.tar.zst"]


def test_no_install_cache_is_the_seed_alone_and_the_install_has_no_cache_dir(world: World) -> None:
    res = run_bake(world, install_cache_on=False)
    assert res.ok and res.install is None
    assert not (world.root / "installs").exists() and all(f.endswith((f"{res.name}.manifest.json", f"{res.name}.tar.zst")) for f in shared_files(world))
    assert uv_env(world)[0].startswith("UV_CACHE_DIR=unset ")


def test_a_cache_that_comes_out_empty_costs_the_seed_nothing_and_is_reported(world: World) -> None:
    world.flag("uv_nofill")
    res = run_bake(world)
    assert res.ok and res.published.status == "published"
    assert res.install is not None and not res.install.ok and "no cache" in res.install.reason
    assert not (world.root / "installs").exists() or list((world.root / "installs").iterdir()) == []
    assert all(iname() not in f for f in shared_files(world))


def test_a_failed_install_stops_the_whole_bake_and_publishes_nothing(world: World) -> None:
    world.flag("uv_fail_prev")
    res = run_bake(world)
    assert not res.ok and res.reason.startswith("install-prev ") and seeded(world) == 0 and shared_files(world) == []
    assert res.install is not None and not res.install.ok


def test_install_only_with_a_failing_install_fails(world: World) -> None:
    world.flag("uv_fail_prev")
    res = run_bake(world, install_only=True)
    assert not res.ok and res.reason.startswith("install-prev ") and shared_files(world) == []


def test_a_host_with_no_store_keeps_the_install_cache_and_says_so(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(st.SHARED_ENV, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(world.root / "xdg"))
    monkeypatch.setenv(st.STORE_HOST_ENV, "no-such-host")
    res = run_bake(world, install_only=True, shared=None)
    assert res.ok and res.install.ok and res.install.published is None and res.install.reason == "no shared store on this host"
    assert ic.find(world.root / "installs", VERSION, ur.seed_cache.platform_tag(), "3.12")[0] is not None


def test_a_dead_store_leaves_the_install_saved_and_the_publish_failed(world: World) -> None:
    res = run_bake(world, install_only=True, shared=st.Endpoint("dead@chas", shared_root=str(world.root / "shared")))
    assert res.install.ok and res.install.published.status == "failed"
    assert ic.find(world.root / "installs", VERSION, ur.seed_cache.platform_tag(), "3.12")[0] is not None


def test_a_baked_install_is_the_entry_a_run_fetches_and_uses(world: World, tmp_path: Path) -> None:
    assert run_bake(world, install_only=True).ok
    run_installs = tmp_path / "runner-installs"
    shared = st.Endpoint(None, shared_root=str(world.root / "shared"))
    got = st.fetch(shared, st.Endpoint(None, install_root=str(run_installs)), VERSION, kind="install", tree=st.install_tree(ur))
    assert got.status == "fetched", got.reason
    entry, why = ic.find(run_installs, VERSION, ur.seed_cache.platform_tag(), "3.12")
    assert entry is not None, why
    assert (entry.uv_dir / "archive-v0" / "torch.bin").stat().st_size == 2 * MB


# --- the command line ---------------------------------------------------------------------------------------------------


def _main_with(monkeypatch: pytest.MonkeyPatch, res: object, capsys: pytest.CaptureFixture, *extra: str) -> tuple[int, str, dict]:
    seen: dict = {}

    def fake(version: str, **kw) -> object:
        seen.update(version=version, **kw)
        return res

    monkeypatch.setattr(st, "bake", fake)
    rc = st.main(["bake", "--from-version", "7.76.0", *extra])
    return rc, capsys.readouterr().out, seen


SEED = dict(ok=True, name="7.76.0-real-" + "a" * 16, rows=140000, published=st.Published("published", "n", bytes=1_000_000))
INAME = "7.76.0-install-" + "b" * 16


def test_the_flags_reach_the_bake(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    _, _, seen = _main_with(monkeypatch, st.Baked(**SEED), capsys, "--no-install-cache", "--install-only", "--install-root", "/x")
    assert seen["install_cache_on"] is False and seen["install_only"] is True and seen["install_root"] == Path("/x")
    _, _, seen = _main_with(monkeypatch, st.Baked(**SEED), capsys)
    assert seen["install_cache_on"] is True and seen["install_only"] is False and seen["install_root"] is None


def test_a_published_seed_and_install_exit_0_with_a_line_each(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    ib = st.InstallBaked(True, name=INAME, uv_bytes=3_000_000_000, published=st.Published("published", INAME, bytes=2_000_000_000, area="install"))
    rc, out, _ = _main_with(monkeypatch, st.Baked(**SEED, install=ib), capsys)
    assert rc == 0 and "SEED BAKE: PUBLISHED 7.76.0-real-" in out and f"INSTALL BAKE: PUBLISHED {INAME} (3000 MB of wheels)" in out
    assert "INSTALL PUBLISH: published" in out


def test_an_install_saved_but_not_published_exits_3_with_its_own_relay_command(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    ib = st.InstallBaked(True, "no shared store on this host", INAME, 3_000_000_000)
    rc, out, _ = _main_with(monkeypatch, st.Baked(**SEED, install=ib), capsys)
    assert rc == 3 and f"INSTALL BAKE: SAVED {INAME}, NOT PUBLISHED: no shared store on this host" in out
    assert "publish --from-version 7.76.0 --kind install --from <this host's user@host> --to nxtest@chas" in out


def test_a_failed_install_cache_exits_1_whatever_the_seed_did(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    ib = st.InstallBaked(False, "the install left no cache to keep (0 bytes under /x)", INAME)
    rc, out, _ = _main_with(monkeypatch, st.Baked(**SEED, install=ib), capsys)
    assert rc == 1 and "SEED BAKE: PUBLISHED" in out and "INSTALL BAKE: FAILED 7.76.0: the install left no cache" in out


def test_install_only_prints_no_seed_line_and_exits_by_the_install(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    ib = st.InstallBaked(True, name=INAME, uv_bytes=1_000_000, published=st.Published("published", INAME, area="install"))
    rc, out, _ = _main_with(monkeypatch, st.Baked(True, name=INAME, install=ib), capsys, "--install-only")
    assert rc == 0 and "SEED BAKE" not in out and "INSTALL BAKE: PUBLISHED" in out
    rc, out, _ = _main_with(monkeypatch, st.Baked(False, reason="this host is linux-x86_64, not plan9-mips"), capsys, "--install-only")
    assert rc == 1 and "INSTALL BAKE: FAILED 7.76.0: this host is" in out


def test_the_bake_installs_under_its_own_larger_ceiling_not_the_steps(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[float] = []
    real = st.install_cache.bake_install

    def spy(run, **kw):
        seen.append(kw["ceiling_s"])
        return real(run, **kw)

    monkeypatch.setattr(st.install_cache, "bake_install", spy)
    assert run_bake(world, install_only=True).ok
    assert seen == [st.INSTALL_BAKE_CEILING_S] and st.INSTALL_BAKE_CEILING_S > ur.INSTALL_PREV_CEILING_S
