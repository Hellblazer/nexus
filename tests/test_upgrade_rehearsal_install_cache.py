# SPDX-License-Identifier: AGPL-3.0-or-later
"""The baked install cache of the 6e upgrade rehearsal's ``install-prev`` step (nexus-zzbtl), offline.

``install-prev`` installs the previous published conexus as a uv tool in a throwaway HOME; the torch wheel alone is
847 MB, and on chas a slow PyPI download ran the step past its 900 s ceiling twice. The install cache is the uv wheel
cache (``UV_CACHE_DIR``) of a cold install of that version, kept per (version, platform, python) and handed to the
step. These tests pin the module's decisions with a fake step runner (no uv, no network):

* the key: one name per (version, platform, python), and nothing else in it;
* an entry is used only when its manifest says it is for this key and its uv dir is there;
* a hit runs the SAME command as a miss (a real install of the published version, uv resolving and checking as ever),
  only with ``UV_CACHE_DIR`` pointing at the entry; the row says which way it went, by how much the cache grew;
* a miss, an unreadable root and a failed cached attempt all fall back to today's plain install, never block, and a
  cache that failed where PyPI then worked is removed;
* a bake installs cold into a temp dir, refuses an empty cache, and replaces an older entry only when it has a new one;
* entries unused for 30 days are evicted.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

MOD_PY = Path(__file__).resolve().parent.parent / "scripts" / "upgrade_rehearsal_install_cache.py"


def _load():
    spec = importlib.util.spec_from_file_location("_upgrade_rehearsal_install_cache_t", MOD_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["_upgrade_rehearsal_install_cache_t"] = module
    spec.loader.exec_module(module)
    return module


ic = _load()

PLAT = "linux-x86_64"
PY = "3.12"
VER = "7.76.0"
MB = 1 << 20
DAY = 86400.0
NOW = 1_800_000_000.0


def entry_dir(root: Path, version: str = VER, plat: str = PLAT, py: str = PY, *, uv_bytes: int = 2 * MB,
              last_used: float | None = None, **man_over) -> Path:
    """A valid entry as a bake leaves it."""
    name = ic.entry_name(version, plat, py)
    d = root / name
    (d / "uv" / "archive-v0").mkdir(parents=True)
    (d / "uv" / "archive-v0" / "torch.bin").write_bytes(b"x" * uv_bytes)
    man = {
        "schema": ic.SCHEMA, "key": name, "saved_at": ic.iso(NOW - 3 * DAY), "last_used_at": ic.iso(last_used if last_used is not None else NOW - DAY),
        "key_inputs": ic.key_inputs(version, plat, py), "uv_version": "0.12.24", "uv_bytes": uv_bytes,
    }
    man.update(man_over)
    (d / "manifest.json").write_text(json.dumps(man))
    return d


class FakeRun:
    """The driver's step runner: records each call, and lets a test say what the step does to the cache and how it ends."""

    def __init__(self, *outcomes, grow: int = 0) -> None:
        self.calls: list[SimpleNamespace] = []
        self.outcomes = list(outcomes) or [True]
        self.grow = grow

    def __call__(self, name: str, argv: list[str], env_extra: dict[str, str], ceiling_s: float, record: bool):
        self.calls.append(SimpleNamespace(name=name, argv=argv, env=dict(env_extra), ceiling=ceiling_s, record=record))
        ok = self.outcomes.pop(0) if self.outcomes else True
        cache = env_extra.get("UV_CACHE_DIR")
        if cache and ok is not None and self.grow:
            Path(cache).mkdir(parents=True, exist_ok=True)
            (Path(cache) / f"fetched-{len(self.calls)}.whl").write_bytes(b"w" * self.grow)
        if ok is True:
            return SimpleNamespace(ok=True, status="ok", reason="", wall_s=1.5)
        return SimpleNamespace(ok=False, status="ceiling" if ok == "ceiling" else "failed", reason="boom", wall_s=2.5)


def go(run: FakeRun, root: Path | None, *, off: str | None = None, **kw):
    return ic.install_prev(
        run, version=VER, python=PY, root=root, platform=PLAT, off_reason=off, ceiling_s=900.0, log=lambda _m: None,
        clock=lambda: NOW, **kw,
    )


# --- the key ----------------------------------------------------------------------------------------------------------


def test_the_name_is_one_per_version_platform_and_python() -> None:
    a = ic.entry_name(VER, PLAT, PY)
    assert a == ic.entry_name(VER, PLAT, PY)
    assert a.startswith(f"{VER}-install-") and len(a) == len(f"{VER}-install-") + 16
    assert all(c in "0123456789abcdef" for c in a[-16:])
    others = {ic.entry_name("7.99.0", PLAT, PY), ic.entry_name(VER, "darwin-arm64", PY), ic.entry_name(VER, PLAT, "3.13")}
    assert a not in others and len(others) == 3


def test_the_key_inputs_name_the_install_kind_so_the_store_groups_them_apart_from_seeds() -> None:
    ki = ic.key_inputs(VER, PLAT, PY)
    assert (ki["kind"], ki["from_version"], ki["platform"], ki["python"]) == ("install", VER, PLAT, PY)


def test_the_default_root_follows_the_environment_then_xdg_then_home(tmp_path: Path) -> None:
    assert ic.default_root({ic.ROOT_ENV: "/x/y"}, tmp_path) == Path("/x/y")
    assert ic.default_root({"XDG_CACHE_HOME": "/xdg"}, tmp_path) == Path("/xdg/lab-remote/upgrade-rehearsal-installs")
    assert ic.default_root({}, tmp_path) == tmp_path / ".cache" / "lab-remote" / "upgrade-rehearsal-installs"


def test_the_install_command_is_the_one_the_step_always_ran() -> None:
    assert ic.install_argv("3.12", "7.76.0") == ["uv", "tool", "install", "--python", "3.12", "conexus==7.76.0"]


# --- finding an entry -------------------------------------------------------------------------------------------------


def test_no_root_no_entry_and_a_root_that_is_a_file_are_misses_with_a_reason(tmp_path: Path) -> None:
    assert ic.find(tmp_path / "none", VER, PLAT, PY)[0] is None
    f = tmp_path / "file"
    f.write_text("x")
    found, why = ic.find(f, VER, PLAT, PY)
    assert found is None and why


@pytest.mark.parametrize("what", ["no-manifest", "bad-json", "other-key", "other-schema", "no-uv-dir", "other-python"])
def test_an_entry_that_is_not_for_this_key_or_is_damaged_is_not_found(tmp_path: Path, what: str) -> None:
    d = entry_dir(tmp_path)
    man = d / "manifest.json"
    data = json.loads(man.read_text())
    if what == "no-manifest":
        man.unlink()
    elif what == "bad-json":
        man.write_text("{")
    elif what == "other-key":
        data["key"] = "7.99.0-install-" + "a" * 16
        man.write_text(json.dumps(data))
    elif what == "other-schema":
        data["schema"] = 99
        man.write_text(json.dumps(data))
    elif what == "no-uv-dir":
        shutil.rmtree(d / "uv")
    elif what == "other-python":
        data["key_inputs"]["python"] = "3.13"
        man.write_text(json.dumps(data))
    found, why = ic.find(tmp_path, VER, PLAT, PY)
    assert found is None and why, what


def test_a_valid_entry_is_found_with_its_uv_dir(tmp_path: Path) -> None:
    d = entry_dir(tmp_path)
    found, why = ic.find(tmp_path, VER, PLAT, PY)
    assert found is not None and why == ""
    assert found.path == d and found.uv_dir == d / "uv" and found.name == d.name


# --- the step: a hit, a partial hit, a miss -----------------------------------------------------------------------------


def test_a_hit_runs_the_same_command_with_the_entrys_cache_and_says_so(tmp_path: Path) -> None:
    d = entry_dir(tmp_path)
    run = FakeRun(grow=1 * MB)
    out = go(run, tmp_path)
    assert out.ok and out.source == "install-cache" and out.entry == d.name
    (call,) = run.calls
    assert call.argv == ic.install_argv(PY, VER), "a real install of the published version, as today"
    assert call.env == {"UV_CACHE_DIR": str(d / "uv")} and call.name == "install-prev"
    assert call.ceiling == ic.CACHED_INSTALL_CEILING_S and call.record is False, "its failure is followed by the plain install"
    assert d.name in out.label and "1.0 MB from PyPI" in out.label, out.label
    assert out.fetched_bytes == 1 * MB


def test_a_use_is_recorded_so_the_30_day_eviction_counts_from_it(tmp_path: Path) -> None:
    d = entry_dir(tmp_path, last_used=NOW - 20 * DAY)
    assert go(FakeRun(), tmp_path).ok
    assert json.loads((d / "manifest.json").read_text())["last_used_at"] == ic.iso(NOW)


def test_a_cache_that_grew_by_a_wheel_is_a_partial_hit_and_the_row_names_the_megabytes(tmp_path: Path) -> None:
    entry_dir(tmp_path)
    out = go(FakeRun(grow=ic.GROWTH_MISS_BYTES + 10 * MB), tmp_path)
    assert out.ok and out.source == "install-cache-partial"
    assert "partly" in out.label and "60 MB from PyPI" in out.label, out.label


def test_no_entry_is_today_plain_install_and_the_row_says_why(tmp_path: Path) -> None:
    run = FakeRun()
    out = go(run, tmp_path)
    assert out.ok and out.source == "pypi" and out.entry is None
    (call,) = run.calls
    assert call.env == {} and call.argv == ic.install_argv(PY, VER) and call.ceiling == 900.0
    assert "PyPI" in out.label and "no baked install cache" in out.label, out.label


def test_a_cache_that_is_off_is_a_plain_install_and_says_why(tmp_path: Path) -> None:
    entry_dir(tmp_path)
    run = FakeRun()
    out = go(run, None, off="--no-install-cache")
    assert out.source == "pypi" and "--no-install-cache" in out.label and run.calls[0].env == {}


def test_a_failed_cached_attempt_falls_back_to_pypi_and_removes_the_entry(tmp_path: Path) -> None:
    d = entry_dir(tmp_path)
    run = FakeRun(False, True)
    out = go(run, tmp_path)
    assert out.ok and out.source == "pypi-after-cache-failure"
    first, second = run.calls
    assert first.name == "install-prev" and first.record is False and first.env == {"UV_CACHE_DIR": str(d / "uv")}
    assert second.name == "install-prev-pypi" and second.env == {} and second.record is True and second.ceiling == 900.0
    assert not d.exists(), "the cache that failed where PyPI worked is removed"
    assert "boom" in out.label and d.name in out.label, out.label


def test_a_cached_attempt_that_hits_its_ceiling_also_falls_back(tmp_path: Path) -> None:
    entry_dir(tmp_path)
    out = go(FakeRun("ceiling", True), tmp_path)
    assert out.ok and out.source == "pypi-after-cache-failure" and "ceiling" in out.label


def test_when_pypi_fails_too_the_entry_stays_and_the_step_fails(tmp_path: Path) -> None:
    d = entry_dir(tmp_path)
    out = go(FakeRun(False, False), tmp_path)
    assert not out.ok and out.source == "pypi-after-cache-failure" and d.is_dir()


def test_the_cached_ceiling_never_exceeds_the_steps_own(tmp_path: Path) -> None:
    entry_dir(tmp_path)
    run = FakeRun()
    ic.install_prev(run, version=VER, python=PY, root=tmp_path, platform=PLAT, off_reason=None, ceiling_s=100.0,
                    log=lambda _m: None, clock=lambda: NOW)
    assert run.calls[0].ceiling == 100.0


def test_an_unreadable_root_is_a_plain_install_not_a_crash(tmp_path: Path) -> None:
    f = tmp_path / "file"
    f.write_text("x")
    out = go(FakeRun(), f)
    assert out.ok and out.source == "pypi"


# --- the 30-day eviction -----------------------------------------------------------------------------------------------


def test_an_entry_unused_for_30_days_is_evicted_and_a_recent_or_hidden_one_is_not(tmp_path: Path) -> None:
    old = entry_dir(tmp_path, "7.99.0", last_used=NOW - 31 * DAY)
    recent = entry_dir(tmp_path, "8.2.0", last_used=NOW - 29 * DAY)
    (tmp_path / ".tmp-fetch-x").mkdir()
    (tmp_path / "stray-file").write_text("x")
    assert ic.evict(tmp_path, NOW) == [old.name]
    assert not old.exists() and recent.is_dir() and (tmp_path / ".tmp-fetch-x").is_dir()


def test_eviction_falls_back_to_saved_at_and_runs_at_the_start_of_a_step(tmp_path: Path) -> None:
    d = entry_dir(tmp_path, "7.99.0", saved_at=ic.iso(NOW - 40 * DAY))
    man = json.loads((d / "manifest.json").read_text())
    del man["last_used_at"]
    (d / "manifest.json").write_text(json.dumps(man))
    entry_dir(tmp_path)  # the one the step uses
    out = go(FakeRun(), tmp_path)
    assert out.ok and not d.exists()


# --- the bake ---------------------------------------------------------------------------------------------------------


def test_a_bake_installs_cold_into_a_temp_dir_and_moves_the_entry_in(tmp_path: Path) -> None:
    run = FakeRun(grow=5 * MB)
    res = ic.bake_install(run, version=VER, python=PY, root=tmp_path, platform=PLAT, uv_version="0.12.24",
                          ceiling_s=900.0, log=lambda _m: None, clock=lambda: NOW)
    assert res.ok, res.reason
    (call,) = run.calls
    assert call.name == "install-prev" and call.argv == ic.install_argv(PY, VER) and call.record is False
    cache = Path(call.env["UV_CACHE_DIR"])
    assert cache.parent.name.startswith(".tmp-bake-") and not cache.parent.exists(), "built aside, then moved"
    name = ic.entry_name(VER, PLAT, PY)
    assert res.name == name and [p.name for p in tmp_path.iterdir()] == [name]
    man = json.loads((tmp_path / name / "manifest.json").read_text())
    assert man["key"] == name and man["key_inputs"] == ic.key_inputs(VER, PLAT, PY) and man["uv_version"] == "0.12.24"
    assert man["uv_bytes"] == 5 * MB == res.uv_bytes and man["schema"] == ic.SCHEMA
    assert man["saved_at"] == ic.iso(NOW) == man["last_used_at"]
    assert ic.find(tmp_path, VER, PLAT, PY)[0] is not None, "what a bake writes is what a run finds"


def test_a_bake_that_leaves_an_empty_cache_keeps_nothing(tmp_path: Path) -> None:
    res = ic.bake_install(FakeRun(), version=VER, python=PY, root=tmp_path, platform=PLAT, uv_version="x",
                          ceiling_s=900.0, log=lambda _m: None, clock=lambda: NOW)
    assert not res.ok and res.installed and "no cache" in res.reason
    assert list(tmp_path.iterdir()) == []


def test_a_failed_bake_install_keeps_nothing_and_leaves_the_older_entry(tmp_path: Path) -> None:
    old = entry_dir(tmp_path)
    res = ic.bake_install(FakeRun(False, grow=5 * MB), version=VER, python=PY, root=tmp_path, platform=PLAT,
                          uv_version="x", ceiling_s=900.0, log=lambda _m: None, clock=lambda: NOW)
    assert not res.ok and not res.installed and "boom" in res.reason
    assert [p.name for p in tmp_path.iterdir()] == [old.name]


def test_a_rebake_replaces_the_entry(tmp_path: Path) -> None:
    old = entry_dir(tmp_path, uv_bytes=2 * MB)
    res = ic.bake_install(FakeRun(grow=4 * MB), version=VER, python=PY, root=tmp_path, platform=PLAT, uv_version="x",
                          ceiling_s=900.0, log=lambda _m: None, clock=lambda: NOW)
    assert res.ok and json.loads((old / "manifest.json").read_text())["uv_bytes"] == 4 * MB
    assert not (old / "uv" / "archive-v0").exists(), "the old tree is gone, not merged"


def test_dir_bytes_counts_files_and_ignores_a_missing_dir(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f").write_bytes(b"123")
    (tmp_path / "g").write_bytes(b"45")
    os.symlink(tmp_path / "g", tmp_path / "ln")
    assert ic.dir_bytes(tmp_path) == 5 + os.lstat(tmp_path / "ln").st_size  # a symlink counts as itself, never its target
    assert ic.dir_bytes(tmp_path / "missing") == 0
