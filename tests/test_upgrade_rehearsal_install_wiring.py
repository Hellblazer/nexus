# SPDX-License-Identifier: AGPL-3.0-or-later
"""``rehearse()``'s ``install-prev`` step with the install cache (nexus-zzbtl), against the fake world of
``tests/test_upgrade_rehearsal_rehearse.py`` with a fake uv that records the ``UV_CACHE_DIR`` it was run with.

Pinned: with no cache configured the step is the plain install it always was (no ``UV_CACHE_DIR``); with a baked entry the same
command runs against the entry's uv dir, the start is judged as before and the setup row says which entry and how many MB uv
still fetched; a cached attempt that fails is followed by the plain install, leaves no finding when that works, and removes
its entry; a start whose install fails both ways fails with its own reason; the table row, the verdict and the option
(``--no-install-cache``, a non-default setting like ``--no-seed-cache``) carry the way the install went.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_upgrade_rehearsal_install_cache import MB, entry_dir
from tests.test_upgrade_rehearsal_rehearse import UV, World, _script, ur

FROM = "8.0.0"
PY = "3.12"
GROW = """
echo "UV_CACHE_DIR=${UV_CACHE_DIR-unset} $*" >> $S/uv_env.log
case "$*" in *--force*) ;; *)
  if [ -n "$UV_CACHE_DIR" ] && [ -e $S/uv_fail_cached ]; then echo "corrupt cache entry" >&2; exit 1; fi
  if [ -n "$UV_CACHE_DIR" ] && [ -e $S/uv_grow ]; then head -c "$(cat $S/uv_grow)" /dev/zero > "$UV_CACHE_DIR/fetched.whl"; fi ;;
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
    assert v["state"] == "PASSED" and installs(world) == [f"UV_CACHE_DIR=unset tool install --python {PY} conexus=={FROM}"]
    assert row(v)["source"] == "pypi" and "PyPI" in row(v)["label"] and row(v)["entry"] is None


def test_a_cache_turned_off_says_the_option(world: World) -> None:
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=None, install_cache_off="--no-install-cache"))
    assert "--no-install-cache" in row(v)["label"]


def test_no_entry_under_a_configured_root_is_the_plain_install(world: World) -> None:
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))
    assert v["state"] == "PASSED" and installs(world)[0].startswith("UV_CACHE_DIR=unset ")
    assert row(v)["source"] == "pypi" and "no baked install cache" in row(v)["label"]


def test_a_baked_entry_is_used_by_the_same_command_and_the_start_is_judged_as_ever(world: World) -> None:
    d = entry(world)
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))
    assert v["state"] == "PASSED" and v["findings"] == []
    assert installs(world) == [f"UV_CACHE_DIR={d / 'uv'} tool install --python {PY} conexus=={FROM}"]
    r = row(v)
    assert r["source"] == "install-cache" and r["entry"] == d.name and d.name in r["label"] and "MB from PyPI" in r["label"]
    plain = ur.rehearse(FROM, cfg(world, "plain"))
    assert [s["name"] for s in v["steps"]] == [s["name"] for s in plain["steps"]], "the same judged steps, with or without the cache"


def test_a_cache_that_had_to_fetch_a_wheel_is_a_partial_hit_in_the_row(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    entry(world)
    monkeypatch.setattr(ur.install_cache, "GROWTH_MISS_BYTES", 1 * MB)
    world.flag("uv_grow", str(3 * MB))
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))
    assert v["state"] == "PASSED" and row(v)["source"] == "install-cache-partial" and row(v)["fetched_mb"] == 3.0


def test_a_cached_attempt_that_fails_is_followed_by_the_plain_install_and_the_entry_goes(world: World) -> None:
    d = entry(world)
    world.flag("uv_fail_cached")
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))
    assert v["state"] == "PASSED" and v["findings"] == [], "the failed cached attempt is not a finding when PyPI then works"
    first, second = installs(world)
    assert first.startswith(f"UV_CACHE_DIR={d / 'uv'} ") and second.startswith("UV_CACHE_DIR=unset ")
    assert row(v)["source"] == "pypi-after-cache-failure" and "removed" in row(v)["label"] and not d.exists()
    logs = world.run_dir(FROM) / "logs"
    assert (logs / "install-prev.log").exists() and (logs / "install-prev-pypi.log").exists(), "both attempts keep their log"


def test_an_install_that_fails_both_ways_fails_the_start_with_its_own_reason(world: World) -> None:
    d = entry(world)
    world.flag("uv_fail_prev")
    v = ur.rehearse(FROM, cfg(world, install_cache_dir=world.root / "installs"))
    assert v["state"] == "FAILED" and d.is_dir()
    assert any("setup step install-prev-pypi failed" in f for f in v["findings"]), v["findings"]
    assert row(v)["source"] == "pypi-after-cache-failure" and "from PyPI" in row(v)["label"]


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
