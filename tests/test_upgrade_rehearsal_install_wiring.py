# SPDX-License-Identifier: AGPL-3.0-or-later
"""``rehearse()``'s ``install-prev`` step with the install cache (nexus-zzbtl), against the fake world of
``tests/test_upgrade_rehearsal_rehearse.py`` with a fake uv that records the ``UV_CACHE_DIR`` it was run with.

Pinned: with no cache configured the step is the plain install it always was; with a baked entry the same command runs (no
``UV_CACHE_DIR``) against a HOME whose own uv cache was seeded from the entry, so the judged ``package-upgrade`` step (a fake
uv that fails a ``--force`` install on an empty HOME cache, as a cold torch download would) passes, the start is judged as
before and the setup row says which entry and how many MB uv still fetched; a cached attempt that fails with text about the cache is
retried and falls back with the entry kept, unless the entry no longer matches its digest, which removes it (no tombstone); a flake is retried on the
same cache and the entry stays; a start whose install fails both ways fails with its own reason and keeps the entry; the
table row, the verdict and the option (``--no-install-cache``, a non-default setting like ``--no-seed-cache``) carry the way
the install went; ``main`` reads the root from the environment, and the store's shell copy of that default is the driver's.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.test_upgrade_rehearsal_install_cache import MB, entry_dir
from tests.test_upgrade_rehearsal_rehearse import UV, World, _script, ur
from tests.test_upgrade_rehearsal_seed_cache_wiring import _main, main_env  # noqa: F401
from tests.test_upgrade_rehearsal_seed_store import st

FROM = "8.0.0"
PY = "3.12"
GROW = """
case "$*" in
  "cache dir") echo "${UV_CACHE_DIR:-$HOME/.cache/uv}"; exit 0 ;;
  "--version") echo "uv 0.12.24 (fake)"; exit 0 ;;
  "tool uninstall conexus") echo x >> $S/uninstalls.log; exit 0 ;;
esac
C="${UV_CACHE_DIR:-$HOME/.cache/uv}"
N=$(find "$C" -type f 2>/dev/null | wc -l | tr -d ' ')
echo "UV_CACHE_DIR=${UV_CACHE_DIR-unset} files=$N $*" >> $S/uv_env.log
case "$*" in
  *--force*)
    if [ -e $S/uv_force_needs_cache ] && [ "$N" = 0 ]; then echo "cold download of torch: 847 MB" >&2; exit 1; fi ;;
  *)
    if [ -e "$HOME/.local/share/uv/tools/conexus" ]; then echo present >> $S/tooldir.log; else echo absent >> $S/tooldir.log; fi
    mkdir -p "$HOME/.local/share/uv/tools/conexus"
    if [ "$N" != 0 ] && [ -e $S/uv_fail_cached ]; then echo "error: Failed to deserialize cache entry: invalid archive" >&2; exit 1; fi
    if [ "$N" != 0 ] && [ -e $S/uv_scribble ]; then rm $S/uv_scribble; printf WRITTEN >> "$C/archive-v0/abc/torch.bin"; echo "error: Failed to deserialize cache entry: invalid archive" >&2; exit 1; fi
    if [ "$N" != 0 ] && [ -e $S/uv_flake_once ]; then rm $S/uv_flake_once; echo "connection reset by peer" >&2; exit 1; fi
    if [ -e $S/uv_grow ]; then mkdir -p "$C"; head -c "$(cat $S/uv_grow)" /dev/zero > "$C/fetched.whl"; fi ;;
esac
"""


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    w = World(tmp_path, monkeypatch)
    _script(w.fakebin / "uv", UV.replace('echo "uv $*" >> $S/calls.log\n', 'echo "uv $*" >> $S/calls.log\n' + GROW), w.state)
    return w


def cfg(w: World, tag: str = "work", **kw):
    kw.setdefault("work", w.root / tag)
    return w.cfg(**kw)


def installs(w: World) -> list[str]:
    return [ln for ln in (w.state / "uv_env.log").read_text().splitlines() if f"conexus=={FROM}" in ln]


def row(v: dict) -> dict:
    return v["setup"]["install"]


def entry(w: World) -> Path:
    return entry_dir(w.root / "installs", FROM, ur.seed_cache.platform_tag(), PY)


def test_no_cache_configured_is_the_plain_install_and_the_row_says_why(world: World) -> None:
    v = ur.rehearse(FROM, cfg(world))
    assert v["state"] == "PASSED" and installs(world) == [f"UV_CACHE_DIR=unset files=0 tool install --python {PY} conexus=={FROM}"]
    assert row(v)["source"] == "pypi" and "PyPI" in row(v)["label"] and row(v)["entry"] is None


def test_a_cache_turned_off_says_the_option(world: World) -> None:
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=None, install_cache_off="--no-install-cache"))
    assert "--no-install-cache" in row(v)["label"]


def test_no_entry_under_a_configured_root_is_the_plain_install(world: World) -> None:
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))
    assert v["state"] == "PASSED" and installs(world)[0].startswith("UV_CACHE_DIR=unset files=0 ")
    assert row(v)["source"] == "pypi" and "no baked install cache" in row(v)["label"]


def test_a_baked_entry_seeds_homes_own_cache_so_the_judged_package_upgrade_is_warm_too(world: World) -> None:
    d = entry(world)
    world.flag("uv_force_needs_cache")  # a --force install on an empty HOME cache fails, as a cold torch download would
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))
    assert v["state"] == "PASSED" and v["findings"] == []
    assert installs(world) == [f"UV_CACHE_DIR=unset files=2 tool install --python {PY} conexus=={FROM}"]
    (upgrade,) = [ln for ln in (world.state / "uv_env.log").read_text().splitlines() if "--force" in ln]
    assert upgrade.startswith("UV_CACHE_DIR=unset files=2 "), "package-upgrade ran against HOME's own, still warm, cache"
    r = row(v)
    assert r["source"] == "install-cache" and r["entry"] == d.name and d.name in r["label"] and "MB from PyPI" in r["label"]
    assert "files linked" in r["label"]
    plain = ur.rehearse(FROM, cfg(world, "plain"))
    assert [s["name"] for s in v["steps"]] == [s["name"] for s in plain["steps"]], "the same judged steps, with or without the cache"


def test_the_entry_is_not_written_by_a_run(world: World) -> None:
    d = entry(world)
    world.flag("uv_grow", str(3 * MB))
    before = ur.install_cache.tree_digest(d / "uv")
    assert ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))["state"] == "PASSED"
    assert ur.install_cache.tree_digest(d / "uv") == before


def test_a_cache_that_had_to_fetch_a_wheel_is_a_partial_hit_in_the_row(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    entry(world)
    monkeypatch.setattr(ur.install_cache, "GROWTH_MISS_BYTES", 1 * MB)
    world.flag("uv_grow", str(3 * MB))
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))
    assert v["state"] == "PASSED" and row(v)["source"] == "install-cache-partial" and row(v)["fetched_mb"] == 3.0


def test_uv_text_about_the_cache_on_an_intact_entry_is_retried_then_falls_back_and_the_entry_stays(world: World) -> None:
    d = entry(world)
    world.flag("uv_fail_cached")
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))
    assert v["state"] == "PASSED" and v["findings"] == [], "the failed cached attempts are not a finding when PyPI then works"
    first, second, third = installs(world)
    assert first.startswith("UV_CACHE_DIR=unset files=2 ") and second.startswith("UV_CACHE_DIR=unset files=2 ")
    assert third.startswith("UV_CACHE_DIR=unset files=0 "), "the plain install starts from an empty HOME cache"
    assert row(v)["source"] == "pypi-after-cache-failure" and "kept" in row(v)["label"] and d.is_dir()
    assert not (world.root / "installs" / ".tombstones").exists()
    assert (world.state / "tooldir.log").read_text().split() == ["absent", "absent", "absent"], \
        "each retry and the fallback found the tool dir removed (the fake's `uv tool uninstall` removes nothing)"
    logs = world.run_dir(FROM) / "logs"
    assert (logs / "install-prev.log").exists() and (logs / "install-prev-pypi.log").exists(), "the attempts keep their log"


def test_an_install_that_writes_into_the_entry_through_a_link_removes_it_and_the_store_copy_is_not_blamed(world: World) -> None:
    d = entry(world)
    world.flag("uv_scribble")
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))
    assert v["state"] == "PASSED" and v["findings"] == [] and not d.exists()
    first, second = installs(world)
    assert first.startswith("UV_CACHE_DIR=unset files=2 ") and second.startswith("UV_CACHE_DIR=unset files=0 ")
    assert row(v)["source"] == "pypi-after-cache-failure" and "removed" in row(v)["label"]
    assert not (world.root / "installs" / ".tombstones").exists()


def test_a_flake_is_retried_on_the_same_cache_and_the_entry_stays(world: World) -> None:
    d = entry(world)
    world.flag("uv_flake_once")
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))
    assert v["state"] == "PASSED" and v["findings"] == [] and d.is_dir()
    first, second = installs(world)
    assert first.startswith("UV_CACHE_DIR=unset files=2 ") and second.startswith("UV_CACHE_DIR=unset files=2 ")
    assert row(v)["source"] == "install-cache" and "retried" in row(v)["label"]
    assert (world.state / "tooldir.log").read_text().split() == ["absent", "absent"], "the half-made tool dir was removed before the retry"
    assert not (world.root / "installs" / ".tombstones").exists()


def test_an_install_that_fails_both_ways_fails_the_start_with_its_own_reason_and_keeps_the_entry(world: World) -> None:
    d = entry(world)
    world.flag("uv_fail_prev")
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))
    assert v["state"] == "FAILED" and d.is_dir() and len(installs(world)) == 3
    assert any("setup step install-prev-pypi failed" in f for f in v["findings"]), v["findings"]
    assert row(v)["source"] == "pypi-after-cache-failure" and "from PyPI" in row(v)["label"]


def test_an_entry_whose_files_changed_is_refused_before_uv_runs_on_it(world: World) -> None:
    d = entry(world)
    (d / "uv" / "archive-v0" / "abc" / "torch.bin").write_bytes(b"z" * 2 * MB)
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))
    assert v["state"] == "PASSED" and not d.exists() and not (world.root / "installs" / ".tombstones").exists()
    (only,) = installs(world)
    assert only.startswith("UV_CACHE_DIR=unset files=0 ") and "digest" in row(v)["label"]


def test_the_table_has_an_install_setup_row_and_judges_nothing_by_it(world: World) -> None:
    v = ur.rehearse(FROM, cfg(world))
    table = ur.format_table(v)
    line = next(ln for ln in table.splitlines() if ln.startswith("install (setup)"))
    assert "setup" in line and row(v)["label"] in line
    assert "install-prev" not in [s["name"] for s in v["steps"]]


def test_a_verdict_without_an_install_row_prints_as_before() -> None:
    v = ur.build_verdict(from_version=FROM, target="conexus 9.9.9", steps=[], findings=[], prepare=None, floor=1, setup=None)
    assert "install (setup)" not in ur.format_table(v)


def test_the_option_is_a_non_default_setting_like_no_seed_cache(tmp_path: Path) -> None:
    ap = ur._build_parser()
    args = ap.parse_args(["--work", str(tmp_path), "--target-release", "9.9.9", "--no-install-cache"])
    assert args.no_install_cache is True and ur.non_default_flags(ap, args) == ["--no-install-cache"]
    assert ap.parse_args(["--work", str(tmp_path), "--target-release", "9.9.9"]).no_install_cache is False


# --- through main(): the root and the option -------------------------------------------------------------------------------

def test_main_reads_the_install_root_from_the_environment_and_it_is_not_a_non_default_setting(
    tmp_path: Path, main_env: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ur.install_cache.ROOT_ENV, str(tmp_path / "env-installs"))
    rc, verdict = _main(tmp_path)
    assert rc == 0 and verdict["non_default_flags"] == []
    c = main_env[0]
    assert c.install_cache_dir == tmp_path / "env-installs" and c.install_cache_off is None


def test_main_without_the_variable_uses_the_default_under_the_hosts_lab_remote_cache(
    tmp_path: Path, main_env: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ur.install_cache.ROOT_ENV, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    _main(tmp_path)
    assert main_env[0].install_cache_dir == tmp_path / "xdg" / "lab-remote" / "upgrade-rehearsal-installs"


def test_main_no_install_cache_turns_it_off_and_the_pass_into_not_the_release_gate(tmp_path: Path, main_env: list) -> None:
    rc, verdict = _main(tmp_path, "--no-install-cache")
    assert rc == 2 and verdict["non_default_flags"] == ["--no-install-cache"] and verdict["result"] == "NOT THE RELEASE GATE"
    c = main_env[0]
    assert c.install_cache_dir is None and c.install_cache_off == "--no-install-cache"


@pytest.mark.parametrize("env", [{}, {"XDG_CACHE_HOME": "/xdg"}, {"NEXUS_UPGRADE_REHEARSAL_INSTALL_CACHE": "/set/by/env"}])
def test_the_stores_shell_default_is_the_drivers_default(env: dict, tmp_path: Path) -> None:
    """Fetch writes where the driver reads: the store's shell expression and ``default_root`` agree on every input."""
    expr = st.Endpoint(None).installs()
    clean = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "h"), **env}
    out = subprocess.run(["sh", "-c", f"echo {expr}"], env=clean, capture_output=True, text=True, check=True).stdout.strip()
    assert out == str(ur.install_cache.default_root(clean, tmp_path / "h"))
