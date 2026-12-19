# SPDX-License-Identifier: AGPL-3.0-or-later
"""The baked install cache of the 6e upgrade rehearsal's ``install-prev`` step (nexus-zzbtl), offline.

``install-prev`` installs the previous published conexus as a uv tool in a throwaway HOME; the torch wheel alone is
847 MB, and on chas a slow PyPI download ran the step past its 900 s ceiling twice. The install cache is the uv wheel cache
of a cold install of that version, kept per (version, platform, python). A run seeds the throwaway HOME's OWN uv cache from
the entry (so the judged ``package-upgrade`` step is as warm as before the change, and the entry is never written) and runs
the unchanged install command. These tests pin the module's decisions with a fake step runner (no uv, no network):

* the key: one name per (version, platform, python), and nothing else in it;
* an entry is used only when its manifest says it is for this key, has a tree digest, and the tree still matches it;
* HOME's cache is the entry's files hardlinked (``archive-v0``) or copied, never the entry itself, and the row says which;
* a hit runs the SAME command as a miss; the row says which way it went, by how much HOME's cache grew;
* a miss, an unreadable root, a uv of another minor version and a failed attempt fall back to today's plain install and never
  block; an entry is removed only when its files no longer match its digest (checked before the attempt, and after an attempt
  whose uv error names the cache), with no tombstone: a mutation on this host says nothing about the store's copy; uv text
  alone, a timeout, a network failure or a full disk keeps the entry;
* a bake installs cold into a temp dir, records the tree digest, refuses an empty cache, and replaces an older entry by a rename;
* entries unused for 30 days, and the temp dirs of a dead fetch or bake, are swept.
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

from tests._module_seam import setattr_in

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
UV = "uv 0.12.24 (x86_64-unknown-linux-gnu)"


def entry_dir(root: Path, version: str = VER, plat: str = PLAT, py: str = PY, *, uv_bytes: int = 2 * MB,
              last_used: float | None = None, uv_version: str = UV, **man_over) -> Path:
    """A valid entry as a bake leaves it: a uv dir with an archive and an index page, and the manifest with its tree digest."""
    name = ic.entry_name(version, plat, py)
    d = root / name
    (d / "uv" / "archive-v0" / "abc").mkdir(parents=True)
    (d / "uv" / "archive-v0" / "abc" / "torch.bin").write_bytes(b"x" * uv_bytes)
    (d / "uv" / "simple-v1").mkdir()
    (d / "uv" / "simple-v1" / "torch.rkyv").write_bytes(b"index")
    (d / "uv" / ".lock").write_text("")
    tree = ic.tree_digest(d / "uv")
    man = {
        "schema": ic.SCHEMA, "key": name, "saved_at": ic.iso(NOW - 3 * DAY), "last_used_at": ic.iso(last_used if last_used is not None else NOW - DAY),
        "key_inputs": ic.key_inputs(version, plat, py), "uv_version": uv_version, "uv_bytes": tree.bytes,
        "tree": {"files": tree.files, "bytes": tree.bytes, "sha256": tree.sha256},
    }
    man.update(man_over)
    (d / "manifest.json").write_text(json.dumps(man))
    return d


class FakeRun:
    """The driver's step runner. ``outcomes`` is what each call ends as: True, False, "ceiling", or a string (a failure whose
    output says that). ``grow`` bytes are written into ``cache`` (HOME's uv cache) by every call that is not a failure."""

    def __init__(self, *outcomes, grow: int = 0, cache: Path | None = None) -> None:
        self.calls: list[SimpleNamespace] = []
        self.outcomes = list(outcomes) or [True]
        self.grow = grow
        self.cache = cache

    def __call__(self, name: str, argv: list[str], env_extra: dict[str, str], ceiling_s: float, record: bool):
        self.calls.append(SimpleNamespace(name=name, argv=argv, env=dict(env_extra), ceiling=ceiling_s, record=record,
                                          cache_files=sorted(p.name for p in self.cache.rglob("*")) if self.cache and self.cache.exists() else None))
        ok = self.outcomes.pop(0) if self.outcomes else True
        if ok is True and self.cache is not None and self.grow:
            self.cache.mkdir(parents=True, exist_ok=True)
            (self.cache / f"fetched-{len(self.calls)}.whl").write_bytes(b"w" * self.grow)
        if ok is True:
            return SimpleNamespace(ok=True, status="ok", reason="", tail="", wall_s=1.5)
        text = ok if isinstance(ok, str) and ok != "ceiling" else "connection reset by peer"
        return SimpleNamespace(ok=False, status="ceiling" if ok == "ceiling" else "failed", reason="exit code 1", tail=text, wall_s=2.5)


def go(run: FakeRun, root: Path | None, home: Path, *, off: str | None = None, host_uv: str | None = UV, cleaned: list | None = None, **kw):
    return ic.install_prev(
        run, version=VER, python=PY, root=root, platform=PLAT, off_reason=off, ceiling_s=900.0, log=lambda _m: None,
        clock=lambda: NOW, home_cache=lambda: home / "uvcache", host_uv=lambda: host_uv,
        clean=(lambda: cleaned.append(1)) if cleaned is not None else (lambda: None), **kw,
    )


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    return h


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "installs"
    r.mkdir()
    return r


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


# --- the tree digest -----------------------------------------------------------------------------------------------------


def test_the_digest_changes_with_a_flipped_byte_a_truncation_an_added_and_a_removed_file(tmp_path: Path) -> None:
    d = entry_dir(tmp_path) / "uv"
    base = ic.tree_digest(d)
    assert base.files == 2 and base.bytes == 2 * MB + 5, "the lock file is not part of the tree"
    f = d / "archive-v0" / "abc" / "torch.bin"
    data = f.read_bytes()
    f.write_bytes(b"y" + data[1:])
    assert ic.tree_digest(d).sha256 != base.sha256
    f.write_bytes(data[:-1])
    assert ic.tree_digest(d).bytes == base.bytes - 1
    f.write_bytes(data)
    assert ic.tree_digest(d) == base, "put back, it is the same tree"
    (d / "extra").write_text("x")
    assert ic.tree_digest(d).files == 3
    (d / "extra").unlink()
    (d / "simple-v1" / "torch.rkyv").unlink()
    assert ic.tree_digest(d).files == 1
    (d / ".lock").write_text("held")
    assert ic.tree_digest(d).files == 1


def test_a_symlink_is_digested_as_its_target_not_followed(tmp_path: Path) -> None:
    d = tmp_path / "t"
    d.mkdir()
    (d / "a").write_text("1")
    os.symlink("a", d / "ln")
    one = ic.tree_digest(d)
    (d / "ln").unlink()
    os.symlink("elsewhere", d / "ln")
    assert ic.tree_digest(d).sha256 != one.sha256


def test_verify_names_what_differs(tmp_path: Path) -> None:
    d = entry_dir(tmp_path)
    entry = ic.find(tmp_path, VER, PLAT, PY)[0]
    man = json.loads((d / "manifest.json").read_text())
    assert ic.verify(entry, man) == ""
    (d / "uv" / "archive-v0" / "abc" / "torch.bin").write_bytes(b"z" * 2 * MB)
    assert "digest" in ic.verify(entry, man)
    (d / "uv" / "archive-v0" / "abc" / "torch.bin").write_bytes(b"x")
    assert "bytes" in ic.verify(entry, man)


# --- finding an entry -------------------------------------------------------------------------------------------------


def test_no_root_no_entry_and_a_root_that_is_a_file_are_misses_with_a_reason(tmp_path: Path) -> None:
    assert ic.find(tmp_path / "none", VER, PLAT, PY)[0] is None
    f = tmp_path / "file"
    f.write_text("x")
    found, why = ic.find(f, VER, PLAT, PY)
    assert found is None and why


@pytest.mark.parametrize("what", ["no-manifest", "bad-json", "other-key", "other-schema", "no-uv-dir", "other-python", "no-tree"])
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
    elif what == "no-tree":
        del data["tree"]
        man.write_text(json.dumps(data))
    found, why = ic.find(tmp_path, VER, PLAT, PY)
    assert found is None and why, what


def test_a_valid_entry_is_found_with_its_uv_dir(tmp_path: Path) -> None:
    d = entry_dir(tmp_path)
    found, why = ic.find(tmp_path, VER, PLAT, PY)
    assert found is not None and why == ""
    assert found.path == d and found.uv_dir == d / "uv" and found.name == d.name


# --- seeding HOME's own uv cache from the entry -------------------------------------------------------------------------------


def inode(p: Path) -> int:
    return p.stat().st_ino


def test_the_archive_is_hardlinked_the_rest_copied_and_the_lock_left_behind(tmp_path: Path) -> None:
    src = entry_dir(tmp_path) / "uv"
    dest = tmp_path / "home" / ".cache" / "uv"
    st = ic.seed_home_cache(src, dest)
    a = "archive-v0/abc/torch.bin"
    assert inode(dest / a) == inode(src / a), "an archive file is shared, not duplicated"
    assert inode(dest / "simple-v1/torch.rkyv") != inode(src / "simple-v1/torch.rkyv"), "an index page uv may rewrite is a copy"
    assert not (dest / ".lock").exists()
    assert (st.linked, st.copied_bytes) == (1, 0) and st.total_bytes == 2 * MB + 5
    assert ic.tree_digest(dest) == ic.tree_digest(src)


def test_the_entry_is_not_changed_by_what_a_run_does_to_its_homes_cache(tmp_path: Path) -> None:
    src = entry_dir(tmp_path) / "uv"
    before = ic.tree_digest(src)
    dest = tmp_path / "home-cache"
    ic.seed_home_cache(src, dest)
    (dest / "simple-v1" / "torch.rkyv").write_bytes(b"rewritten by a revalidation")
    (dest / "wheels-v7").mkdir()
    (dest / "wheels-v7" / "new.whl").write_bytes(b"w" * 10)
    assert ic.tree_digest(src) == before


def test_when_a_link_is_refused_the_file_is_copied_and_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = entry_dir(tmp_path) / "uv"

    def refuse(*_a, **_k):
        raise OSError(18, "Invalid cross-device link")

    setattr_in(monkeypatch, ic, "os.link", refuse)
    dest = tmp_path / "other-fs"
    st = ic.seed_home_cache(src, dest)
    assert st.linked == 0 and st.copied_bytes == 2 * MB and (dest / "archive-v0/abc/torch.bin").stat().st_size == 2 * MB
    assert inode(dest / "archive-v0/abc/torch.bin") != inode(src / "archive-v0/abc/torch.bin")


def test_a_home_cache_that_already_holds_files_is_not_seeded(tmp_path: Path) -> None:
    src = entry_dir(tmp_path) / "uv"
    dest = tmp_path / "home-cache"
    dest.mkdir()
    (dest / "x").write_text("1")
    with pytest.raises(FileExistsError):
        ic.seed_home_cache(src, dest)
    dest2 = tmp_path / "empty-dir"
    dest2.mkdir()
    assert ic.seed_home_cache(src, dest2).total_bytes > 0, "an empty dir is fine"


# --- the step: a hit, a partial hit, a miss -----------------------------------------------------------------------------


def test_a_hit_runs_the_same_command_with_no_cache_override_and_says_so(root: Path, home: Path) -> None:
    d = entry_dir(root)
    run = FakeRun(grow=1 * MB, cache=home / "uvcache")
    out = go(run, root, home)
    assert out.ok and out.source == "install-cache" and out.entry == d.name
    (call,) = run.calls
    assert call.argv == ic.install_argv(PY, VER), "a real install of the published version, as today"
    assert call.env == {}, "UV_CACHE_DIR is not set: HOME's own cache is what uv uses, for every step"
    assert call.name == "install-prev" and call.ceiling == ic.CACHED_INSTALL_CEILING_S and call.record is False
    assert "torch.bin" in call.cache_files, "HOME's cache held the entry's files when uv ran"
    assert d.name in out.label and "1.0 MB from PyPI" in out.label and "linked" in out.label, out.label
    assert out.fetched_bytes == 1 * MB and out.as_row()["fetched_mb"] == 1.0


def test_a_use_is_recorded_so_the_30_day_eviction_counts_from_it(root: Path, home: Path) -> None:
    d = entry_dir(root, last_used=NOW - 20 * DAY)
    assert go(FakeRun(), root, home).ok
    assert json.loads((d / "manifest.json").read_text())["last_used_at"] == ic.iso(NOW)


def test_a_hit_leaves_the_entry_as_it_was(root: Path, home: Path) -> None:
    d = entry_dir(root)
    before = ic.tree_digest(d / "uv")
    assert go(FakeRun(grow=5 * MB, cache=home / "uvcache"), root, home).ok
    assert ic.tree_digest(d / "uv") == before and [p.name for p in (d / "uv").iterdir() if p.name.startswith("fetched")] == []


def test_a_cache_that_grew_by_a_wheel_is_a_partial_hit_and_the_row_names_the_megabytes(root: Path, home: Path) -> None:
    entry_dir(root)
    out = go(FakeRun(grow=ic.GROWTH_MISS_BYTES + 10 * MB, cache=home / "uvcache"), root, home)
    assert out.ok and out.source == "install-cache-partial"
    assert "partly" in out.label and "60 MB from PyPI" in out.label, out.label


def test_a_copy_where_a_link_was_refused_is_said_in_the_row(root: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entry_dir(root)
    setattr_in(monkeypatch, ic, "os.link", lambda *_a, **_k: (_ for _ in ()).throw(OSError(18, "xdev")))
    out = go(FakeRun(cache=home / "uvcache"), root, home)
    assert out.ok and "copied 2 MB" in out.label and "not linked" in out.label, out.label


def test_no_entry_is_today_plain_install_and_the_row_says_why(root: Path, home: Path) -> None:
    run = FakeRun()
    out = go(run, root, home)
    assert out.ok and out.source == "pypi" and out.entry is None
    (call,) = run.calls
    assert call.env == {} and call.argv == ic.install_argv(PY, VER) and call.ceiling == 900.0 and call.record is True
    assert "PyPI" in out.label and "no baked install cache" in out.label, out.label
    assert not (home / "uvcache").exists()


def test_a_cache_that_is_off_is_a_plain_install_and_says_why(root: Path, home: Path) -> None:
    entry_dir(root)
    run = FakeRun()
    out = go(run, None, home, off="--no-install-cache")
    assert out.source == "pypi" and "--no-install-cache" in out.label and run.calls[0].record is True


def test_an_unreadable_root_is_a_plain_install_not_a_crash(tmp_path: Path, home: Path) -> None:
    f = tmp_path / "file"
    f.write_text("x")
    out = go(FakeRun(), f, home)
    assert out.ok and out.source == "pypi"


def test_a_uv_of_another_minor_version_is_a_miss_that_keeps_the_entry_and_says_why(root: Path, home: Path) -> None:
    d = entry_dir(root, uv_version="uv 0.12.24 (x86_64-unknown-linux-gnu)")
    run = FakeRun()
    out = go(run, root, home, host_uv="uv 0.13.6 (329bf9448 2026-10-26 aarch64-apple-darwin)")
    assert out.ok and out.source == "pypi" and d.is_dir() and run.calls[0].record is True
    assert "uv 0.12" in out.label and "uv 0.13" in out.label, out.label
    assert go(FakeRun(), root, home, host_uv="uv 0.12.99 (x)").source == "install-cache", "a patch release is the same layout"
    shutil.rmtree(home / "uvcache")
    assert go(FakeRun(), root, home, host_uv=None).source == "install-cache", "a uv that says nothing is not a reason to refuse"


def test_the_cached_ceiling_never_exceeds_the_steps_own(root: Path, home: Path) -> None:
    entry_dir(root)
    run = FakeRun()
    ic.install_prev(run, version=VER, python=PY, root=root, platform=PLAT, off_reason=None, ceiling_s=100.0, log=lambda _m: None,
                    clock=lambda: NOW, home_cache=lambda: home / "uvcache", host_uv=lambda: UV, clean=lambda: None)
    assert run.calls[0].ceiling == 100.0


def test_a_home_whose_cache_dir_is_unknown_installs_from_pypi(root: Path, home: Path) -> None:
    entry_dir(root)
    run = FakeRun()
    out = ic.install_prev(run, version=VER, python=PY, root=root, platform=PLAT, off_reason=None, ceiling_s=900.0, log=lambda _m: None,
                          clock=lambda: NOW, home_cache=lambda: None, host_uv=lambda: UV, clean=lambda: None)
    assert out.ok and out.source == "pypi" and "cannot be determined" in out.label and run.calls[0].record is True


def test_a_home_that_already_has_a_cache_is_left_alone_and_installs_from_pypi(root: Path, home: Path) -> None:
    entry_dir(root)
    (home / "uvcache").mkdir()
    (home / "uvcache" / "kept").write_text("x")
    out = go(FakeRun(), root, home)
    assert out.source == "pypi" and "already" in out.label and (home / "uvcache" / "kept").read_text() == "x"


# --- failure: when the entry is blamed, and when it is not ---------------------------------------------------------------------


def test_a_flake_is_retried_once_with_the_same_cache_and_the_entry_stays(root: Path, home: Path) -> None:
    d = entry_dir(root)
    run = FakeRun("connection reset by peer", True, grow=1 * MB, cache=home / "uvcache")
    out = go(run, root, home)
    assert out.ok and out.source == "install-cache" and "retried" in out.label and d.is_dir()
    first, second = run.calls
    assert (first.name, second.name) == ("install-prev", "install-prev-retry") and first.record is False and second.record is False
    assert second.env == {} and "torch.bin" in second.cache_files, "the retry used the same HOME cache"
    assert not (root / ".tombstones").exists()


def test_two_failed_attempts_fall_back_to_a_cold_pypi_install_and_keep_the_entry(root: Path, home: Path) -> None:
    d = entry_dir(root)
    cleaned: list = []
    run = FakeRun(False, False, True, cache=home / "uvcache")
    out = go(run, root, home, cleaned=cleaned)
    assert out.ok and out.source == "pypi-after-cache-failure" and d.is_dir()
    third = run.calls[2]
    assert third.name == "install-prev-pypi" and third.record is True and third.ceiling == 900.0 and third.env == {}
    assert third.cache_files in (None, []), "the plain install starts from an empty HOME cache"
    assert len(cleaned) == 2, "the tool dir is cleaned before the retry and before the fallback"
    assert "kept" in out.label and d.name in out.label, out.label


def test_a_cached_attempt_that_hits_its_ceiling_is_retried_and_never_blames_the_entry(root: Path, home: Path) -> None:
    d = entry_dir(root)
    out = go(FakeRun("ceiling", "ceiling", True), root, home)
    assert out.source == "pypi-after-cache-failure" and d.is_dir() and not (root / ".tombstones").exists()


@pytest.mark.parametrize("text", ["No space left on device (os error 28)", "dns error: failed to lookup address", "HTTP status server error (503)"])
def test_a_full_disk_dns_or_a_503_never_blames_the_entry(root: Path, home: Path, text: str) -> None:
    d = entry_dir(root)
    go(FakeRun(text, text, True), root, home)
    assert d.is_dir() and not (root / ".tombstones").exists()


TLS_FLAKE = "error: error sending request: invalid peer certificate: received corrupt message of type InvalidContentType"
PERMISSION = "error: Failed to read /home/nxtest/.cache/uv/simple-v18/pypi/torch.rkyv: Permission denied (os error 13)"
CACHE_ERROR = "error: Failed to deserialize cache entry: invalid archive"


@pytest.mark.parametrize("text", [TLS_FLAKE, PERMISSION])
def test_text_that_only_looks_like_a_cache_error_is_a_flake_and_costs_the_entry_nothing(root: Path, home: Path, text: str) -> None:
    assert not ic.cache_defect(text)
    d = entry_dir(root)
    run = FakeRun(text, True, grow=1 * MB, cache=home / "uvcache")
    out = go(run, root, home)
    assert out.ok and out.source == "install-cache" and "retried" in out.label and d.is_dir()
    assert [c.name for c in run.calls] == ["install-prev", "install-prev-retry"] and not (root / ".tombstones").exists()


@pytest.mark.parametrize("text", [TLS_FLAKE, PERMISSION, CACHE_ERROR])
def test_whatever_uv_says_an_entry_that_still_matches_its_digest_is_kept_through_a_fallback(root: Path, home: Path, text: str) -> None:
    d = entry_dir(root)
    out = go(FakeRun(text, text, True, cache=home / "uvcache"), root, home)
    assert out.ok and out.source == "pypi-after-cache-failure" and d.is_dir() and "kept" in out.label
    assert not (root / ".tombstones").exists()


class MutatingRun(FakeRun):
    """The first attempt writes into a hardlinked archive file in HOME's cache, which is the entry's own inode, and fails."""

    def __init__(self, entry: Path, *outcomes, **kw) -> None:
        super().__init__(*outcomes, **kw)
        self.entry = entry

    def __call__(self, name, argv, env_extra, ceiling_s, record):
        if not self.calls:
            with open(self.entry / "uv" / "archive-v0" / "abc" / "torch.bin", "r+b") as f:
                f.write(b"WRITTEN IN PLACE")
        return super().__call__(name, argv, env_extra, ceiling_s, record)


def test_a_uv_error_naming_the_cache_with_an_entry_that_no_longer_matches_removes_it_without_a_tombstone(root: Path, home: Path) -> None:
    d = entry_dir(root, store_tar_sha256="ab" * 32)
    cleaned: list = []
    run = MutatingRun(d, CACHE_ERROR, True, cache=home / "uvcache")
    out = go(run, root, home, cleaned=cleaned)
    assert out.ok and out.source == "pypi-after-cache-failure" and "removed" in out.label and not d.exists()
    assert [c.name for c in run.calls] == ["install-prev", "install-prev-pypi"], "no retry on a mutated entry"
    assert run.calls[1].record is True and run.calls[1].cache_files in (None, [])
    assert not (root / ".tombstones").exists() and not ic.is_tombstoned(root, "ab" * 32), "the store's copy is not what is bad"
    assert cleaned


def test_a_digest_failure_before_any_attempt_removes_the_entry_without_a_tombstone(root: Path, home: Path) -> None:
    d = entry_dir(root, store_tar_sha256="cd" * 32)
    (d / "uv" / "archive-v0" / "abc" / "torch.bin").write_bytes(b"z" * 2 * MB)
    run = FakeRun(True)
    out = go(run, root, home)
    assert out.ok and out.source == "pypi-after-cache-failure" and not d.exists()
    (call,) = run.calls
    assert call.name == "install-prev-pypi" and call.record is True, "the only install is the plain one"
    assert "digest" in out.label and "removed" in out.label
    assert not (root / ".tombstones").exists() and not ic.is_tombstoned(root, "cd" * 32)


def test_an_entry_that_cannot_be_read_for_the_check_is_kept(root: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = entry_dir(root)
    monkeypatch.setattr(ic, "verify", lambda *_a, **_k: "cannot be read (OSError: EIO)")
    out = go(FakeRun(True), root, home)
    assert out.ok and out.source == "pypi" and d.is_dir() and "could not be checked" in out.label


def test_when_pypi_fails_too_the_entry_stays_and_the_step_fails(root: Path, home: Path) -> None:
    d = entry_dir(root)
    out = go(FakeRun(False, False, False), root, home)
    assert not out.ok and out.source == "pypi-after-cache-failure" and d.is_dir()


# --- the sweeper -------------------------------------------------------------------------------------------------------------


def test_an_entry_unused_for_30_days_is_evicted_and_a_recent_or_fresh_hidden_one_is_not(tmp_path: Path) -> None:
    old = entry_dir(tmp_path, "7.99.0", last_used=NOW - 31 * DAY)
    recent = entry_dir(tmp_path, "8.2.0", last_used=NOW - 29 * DAY)
    (tmp_path / ".tmp-fetch-x").mkdir()
    os.utime(tmp_path / ".tmp-fetch-x", (NOW, NOW))
    (tmp_path / "stray-file").write_text("x")
    assert ic.evict(tmp_path, NOW) == [old.name]
    assert not old.exists() and recent.is_dir() and (tmp_path / ".tmp-fetch-x").is_dir()


def test_the_temp_dirs_of_a_dead_fetch_or_bake_are_swept_after_a_few_hours(tmp_path: Path) -> None:
    for n in (".tmp-fetch-a", ".tmp-bake-b", ".old-c"):
        d = tmp_path / n
        (d / "uv").mkdir(parents=True)
        (d / "uv" / "f").write_bytes(b"x" * 10)
    young = tmp_path / ".tmp-fetch-young"
    young.mkdir()
    for n in (".tmp-fetch-a", ".tmp-bake-b", ".old-c"):
        os.utime(tmp_path / n, (NOW - 4 * 3600, NOW - 4 * 3600))
    os.utime(young, (NOW - 3600, NOW - 3600))
    (tmp_path / ".tombstones").mkdir()
    swept = ic.evict(tmp_path, NOW)
    assert sorted(swept) == [".old-c", ".tmp-bake-b", ".tmp-fetch-a"]
    assert young.is_dir() and (tmp_path / ".tombstones").is_dir()


def test_eviction_falls_back_to_saved_at_and_runs_at_the_start_of_a_step(root: Path, home: Path) -> None:
    d = entry_dir(root, "7.99.0", saved_at=ic.iso(NOW - 40 * DAY))
    man = json.loads((d / "manifest.json").read_text())
    del man["last_used_at"]
    (d / "manifest.json").write_text(json.dumps(man))
    entry_dir(root)  # the one the step uses
    out = go(FakeRun(), root, home)
    assert out.ok and not d.exists()


# --- the bake ---------------------------------------------------------------------------------------------------------------


def bake(run: FakeRun, root: Path, **kw):
    return ic.bake_install(run, version=VER, python=PY, root=root, platform=PLAT, uv_version=UV, ceiling_s=3600.0,
                           log=lambda _m: None, clock=lambda: NOW, **kw)


class BakeRun(FakeRun):
    """A cold install writing into the UV_CACHE_DIR it is given."""

    def __call__(self, name, argv, env_extra, ceiling_s, record):
        cache = Path(env_extra["UV_CACHE_DIR"])
        (cache / "archive-v0").mkdir(parents=True, exist_ok=True)
        if self.grow:
            (cache / "archive-v0" / "w.bin").write_bytes(b"w" * self.grow)
        return super().__call__(name, argv, env_extra, ceiling_s, record)


def test_a_bake_installs_cold_into_a_temp_dir_and_moves_the_entry_in(tmp_path: Path) -> None:
    run = BakeRun(grow=5 * MB)
    res = bake(run, tmp_path)
    assert res.ok, res.reason
    (call,) = run.calls
    assert call.name == "install-prev" and call.argv == ic.install_argv(PY, VER) and call.record is False
    cache = Path(call.env["UV_CACHE_DIR"])
    assert cache.parent.name.startswith(".tmp-bake-") and not cache.parent.exists(), "built aside, then moved"
    name = ic.entry_name(VER, PLAT, PY)
    assert res.name == name and [p.name for p in tmp_path.iterdir()] == [name]
    man = json.loads((tmp_path / name / "manifest.json").read_text())
    assert man["key"] == name and man["key_inputs"] == ic.key_inputs(VER, PLAT, PY) and man["uv_version"] == UV
    assert man["uv_bytes"] == 5 * MB == res.uv_bytes and man["schema"] == ic.SCHEMA
    assert man["tree"] == {"files": 1, "bytes": 5 * MB, "sha256": ic.tree_digest(tmp_path / name / "uv").sha256}
    assert man["saved_at"] == ic.iso(NOW) == man["last_used_at"]
    entry, why = ic.find(tmp_path, VER, PLAT, PY)
    assert entry is not None and ic.verify(entry, man) == "", "what a bake writes is what a run finds and verifies"


def test_a_bake_that_leaves_an_empty_cache_keeps_nothing(tmp_path: Path) -> None:
    res = bake(FakeRun(), tmp_path)
    assert not res.ok and res.installed and "no cache" in res.reason
    assert list(tmp_path.iterdir()) == []


def test_a_failed_bake_install_keeps_nothing_and_leaves_the_older_entry(tmp_path: Path) -> None:
    old = entry_dir(tmp_path)
    res = bake(BakeRun(False, grow=5 * MB), tmp_path)
    assert not res.ok and not res.installed and "install-prev" in res.reason
    assert [p.name for p in tmp_path.iterdir()] == [old.name]


def test_a_rebake_replaces_the_entry_by_a_rename_so_a_reader_never_sees_it_half_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = entry_dir(tmp_path, uv_bytes=2 * MB)
    seen: list[list[str]] = []
    real = os.rename

    def spy(a, b):
        seen.append(sorted(p.name for p in tmp_path.iterdir()))
        return real(a, b)

    setattr_in(monkeypatch, ic, "os.rename", spy)
    res = bake(BakeRun(grow=4 * MB), tmp_path)
    assert res.ok and json.loads((old / "manifest.json").read_text())["uv_bytes"] == 4 * MB
    assert not (old / "uv" / "archive-v0" / "abc").exists(), "the old tree is gone, not merged"
    assert len(seen) == 2 and old.name in seen[0] and old.name not in seen[1], "the old entry was moved aside before the new one went in"
    assert [p.name for p in tmp_path.iterdir()] == [old.name], "the aside copy is removed"


def test_dir_bytes_counts_files_and_ignores_a_missing_dir(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f").write_bytes(b"123")
    (tmp_path / "g").write_bytes(b"45")
    os.symlink(tmp_path / "g", tmp_path / "ln")
    assert ic.dir_bytes(tmp_path) == 5 + os.lstat(tmp_path / "ln").st_size  # a symlink counts as itself, never its target
    assert ic.dir_bytes(tmp_path / "missing") == 0


def test_uv_minor_reads_the_version_line() -> None:
    assert ic.uv_minor("uv 0.12.24 (x86_64-unknown-linux-gnu)") == (0, 12)
    assert ic.uv_minor("uv 0.13.6 (329bf9448 2026-10-26 aarch64-apple-darwin)") == (0, 13)
    assert ic.uv_minor("") is None and ic.uv_minor("unknown") is None


def test_only_a_text_that_names_the_cache_is_a_defect() -> None:
    assert ic.cache_defect("error: Failed to deserialize cache entry")
    assert ic.cache_defect("failed to read from the cache: invalid archive")
    assert not ic.cache_defect(TLS_FLAKE) and not ic.cache_defect(PERMISSION)
    assert not ic.cache_defect("connection reset by peer")
    assert not ic.cache_defect("No space left on device")
    assert not ic.cache_defect("")
