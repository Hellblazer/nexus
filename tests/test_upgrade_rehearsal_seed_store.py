# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared seed store of the 6e upgrade rehearsal (nexus-zzbtl), offline against real tar, zstd and sh.

A host is an ``Endpoint``: this one, or ``user@host`` over ssh. These tests put a fake ``ssh`` on PATH that runs the
command locally and records its destination, so the relay (which host runs what, how many ssh calls, what a dead host
does) is exercised for real, and every entry that crosses a "host" is then restored by the cache's own restore, whose
checks are the ones a 6e run makes. Cache fixtures are those of ``tests/test_upgrade_rehearsal_seed_cache.py``.

What is pinned:

* publish writes ``<platform>/<key>.tar.zst`` and ``<key>.manifest.json`` (with the stream's sha256 and size), the manifest
  last, no temp left, skips an entry already there and replaces the older keys of the same start only;
* fetch puts the newest entry of a start in a host's cache as an ordinary entry that restores into another run dir, skips a
  present one, says "none" for an absent one, refuses a stream that differs from the manifest or is cut short and leaves
  nothing behind, and never raises (a dead host is a reported failure);
* a fetch to the host that holds the store is one ssh call; to another host the entry is relayed through the launcher;
* ``bake`` seeds a start in full, saves it, restores it as its integrity read, and publishes it, or says how to relay it;
* a full seed's save publishes only from the host's own cache and only where a store is.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import platform
import shutil
import stat
import sys
import threading
from pathlib import Path

import pytest

from tests.test_upgrade_rehearsal_seed_cache import (
    FLOOR,
    Clock,
    key,
    make_run,
    new_run,
    read_fn,
    rewrite_fn,
    sc,
)

STORE_PY = Path(__file__).resolve().parent.parent / "scripts" / "upgrade_rehearsal_seed_store.py"


def _load():
    spec = importlib.util.spec_from_file_location("_upgrade_rehearsal_seed_store_t", STORE_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["_upgrade_rehearsal_seed_store_t"] = module
    spec.loader.exec_module(module)
    return module


st = _load()

PLAT = "linux-x86_64"
FAKE_SSH = """#!/bin/sh
# runs the command on this machine; records the destination; a destination named dead@* refuses
echo "$*" >> "$FAKE_SSH_LOG"
while [ $# -gt 0 ]; do
  case "$1" in -o) shift 2 ;; -*) shift ;; *) break ;; esac
done
dest=$1; shift
case "$dest" in dead@*) echo "ssh: connect to host failed" >&2; exit 255 ;; esac
exec sh -c "$*"
"""


@pytest.fixture(autouse=True)
def _tools() -> None:
    assert shutil.which("zstd") and shutil.which("tar"), "the store needs zstd and tar on PATH"


@pytest.fixture
def ssh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "ssh"
    fake.write_text(FAKE_SSH)
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "ssh.log"
    log.write_text("")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SSH_LOG", str(log))
    return log


class Hosts:
    """Three places under tmp_path: the cache of a baking host, the shared store, and the cache of a run host."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path
        self.baker_cache = tmp_path / "baker" / "cache"
        self.shared = tmp_path / "chas" / "shared"
        self.run_cache = tmp_path / "runner" / "cache"

    def baker(self, dest: str | None = None) -> object:
        return st.Endpoint(dest, cache_root=str(self.baker_cache))

    def store(self, dest: str | None = None) -> object:
        return st.Endpoint(dest, shared_root=str(self.shared))

    def runner(self, dest: str | None = None) -> object:
        return st.Endpoint(dest, cache_root=str(self.run_cache))


@pytest.fixture
def hosts(tmp_path: Path) -> Hosts:
    return Hosts(tmp_path)


def baked(hosts: Hosts, tmp_path: Path, **over) -> tuple[object, object]:
    """A saved entry in the baking host's cache: (key, cache)."""
    k = key(**{"platform": PLAT, **over})
    c = sc.SeedCache(hosts.baker_cache, read_fn=read_fn, rewrite_fn=rewrite_fn, clean_check=lambda _c: None,
                     pick_port=lambda: 55123, clock=Clock())
    assert c.save(k, make_run(tmp_path, f"seed-{k.name}"), floor=FLOOR).saved
    return k, c


def manifests(hosts: Hosts) -> list[str]:
    d = hosts.shared / PLAT
    return sorted(p.name for p in d.glob("*.manifest.json")) if d.is_dir() else []


def restorer(hosts: Hosts, **kw):
    return sc.SeedCache(hosts.run_cache, read_fn=read_fn, rewrite_fn=rewrite_fn, clean_check=lambda _c: None,
                        pick_port=lambda: 55124, clock=Clock(), **kw)


# --- publish --------------------------------------------------------------------------------------------------------


def test_publish_writes_the_tar_and_the_manifest_with_the_streams_hash(hosts: Hosts, tmp_path: Path) -> None:
    k, _ = baked(hosts, tmp_path)
    res = st.publish(hosts.baker(), k.name, hosts.store())
    assert res.status == "published", res.reason
    d = hosts.shared / PLAT
    assert sorted(p.name for p in d.iterdir()) == [f"{k.name}.manifest.json", f"{k.name}.tar.zst"], "no temp left"
    man = json.loads((d / f"{k.name}.manifest.json").read_text())
    tar = d / f"{k.name}.tar.zst"
    assert man["tar_sha256"] == hashlib.sha256(tar.read_bytes()).hexdigest() and man["tar_bytes"] == tar.stat().st_size
    assert (man["name"], man["platform"], man["from_version"], man["kind"]) == (k.name, PLAT, "8.0.0", "real")
    assert man["key_inputs"] == k.as_dict() and man["rows"] == 86000 and man["seeder"] == k.seeder_record()
    assert man["schema"] == st.STORE_SCHEMA and man["baked_at"].endswith("Z")


def test_the_compressor_is_zstd_where_the_host_has_it_and_gzip_where_it_does_not(hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """hellmini has no zstd (and its bsdtar none built in): its entries are gzip, said in the manifest and the file name."""
    k, _ = baked(hosts, tmp_path)
    assert st.choose_codec(hosts.baker()) == "zstd" and st.choose_codec(hosts.baker(), "gzip") == "gzip"
    with pytest.raises(st.StoreError, match="not one of"):
        st.choose_codec(hosts.baker(), "lz4")
    # a PATH that cannot find zstd: the probe says gzip, and an unusable PATH is not mistaken for a dead host
    nozstd = tmp_path / "nozstd"
    nozstd.mkdir()
    for tool in ("sh", "tar", "gzip", "cat", "mkdir", "mv", "rm", "find", "mktemp", "uname", "test"):
        found = shutil.which(tool)
        if found:
            (nozstd / tool).symlink_to(found)
    with monkeypatch.context() as m:
        m.setenv("PATH", str(nozstd))
        assert st.choose_codec(hosts.baker()) == "gzip"
    res = st.publish(hosts.baker(), k.name, hosts.store(), codec="gzip")
    assert res.status == "published", res.reason
    d = hosts.shared / PLAT
    assert sorted(p.name for p in d.iterdir()) == [f"{k.name}.manifest.json", f"{k.name}.tar.gz"]
    man = json.loads((d / f"{k.name}.manifest.json").read_text())
    assert man["compression"] == "gzip" and man["tar_sha256"] == hashlib.sha256((d / f"{k.name}.tar.gz").read_bytes()).hexdigest()


def test_a_gzip_entry_fetches_and_restores_like_a_zstd_one(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    k, _ = baked(hosts, tmp_path)
    assert st.publish(hosts.baker(), k.name, hosts.store(), codec="gzip").status == "published"
    res = st.fetch(hosts.store("nxtest@chas"), hosts.runner("me@run"), "8.0.0", platform=PLAT)
    assert res.status == "fetched", res.reason
    got = restorer(hosts).restore(k, new_run(tmp_path), floor=FLOOR)
    assert got.ok and got.rows == 86000, got.reason


def test_republishing_with_the_other_codec_leaves_one_tar_of_the_name(hosts: Hosts, tmp_path: Path) -> None:
    k, _ = baked(hosts, tmp_path)
    assert st.publish(hosts.baker(), k.name, hosts.store(), codec="gzip").status == "published"
    assert st.publish(hosts.baker(), k.name, hosts.store(), codec="zstd", replace=True).status == "published"
    assert sorted(p.name for p in (hosts.shared / PLAT).iterdir()) == [f"{k.name}.manifest.json", f"{k.name}.tar.zst"]


def test_a_new_bake_prunes_the_older_keys_whatever_their_codec(hosts: Hosts, tmp_path: Path) -> None:
    old, _ = baked(hosts, tmp_path)
    assert st.publish(hosts.baker(), old.name, hosts.store(), codec="gzip").status == "published"
    new, _ = baked(hosts, tmp_path, seed_format=2)
    assert st.publish(hosts.baker(), new.name, hosts.store(), codec="zstd").status == "published"
    assert sorted(p.name for p in (hosts.shared / PLAT).iterdir()) == [f"{new.name}.manifest.json", f"{new.name}.tar.zst"]


def test_a_manifest_naming_a_codec_this_fetch_does_not_know_is_a_failure_and_leaves_nothing(hosts: Hosts, tmp_path: Path) -> None:
    k = _publish_one(hosts, tmp_path)
    mp = hosts.shared / PLAT / f"{k.name}.manifest.json"
    man = json.loads(mp.read_text())
    man["compression"] = "lz4"
    mp.write_text(json.dumps(man))
    res = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT)
    assert res.status == "failed" and "lz4" in res.reason and not hosts.run_cache.exists()


def test_publishing_what_the_store_holds_is_a_skip_unless_replace(hosts: Hosts, tmp_path: Path) -> None:
    k, _ = baked(hosts, tmp_path)
    assert st.publish(hosts.baker(), k.name, hosts.store()).status == "published"
    tar = hosts.shared / PLAT / f"{k.name}.tar.zst"
    before = tar.stat().st_ino
    assert st.publish(hosts.baker(), k.name, hosts.store()).status == "exists"
    assert tar.stat().st_ino == before, "an entry is never edited in place"
    assert st.publish(hosts.baker(), k.name, hosts.store(), replace=True).status == "published"


def test_a_new_bake_of_a_start_replaces_its_older_keys_and_no_other_start_or_platform(hosts: Hosts, tmp_path: Path) -> None:
    old, _ = baked(hosts, tmp_path)
    other, _ = baked(hosts, tmp_path, from_version="7.99.0")
    standin, _ = baked(hosts, tmp_path, kind="standin")
    assert all(st.publish(hosts.baker(), k.name, hosts.store()).status == "published" for k in (old, other, standin))
    foreign = hosts.shared / "darwin-arm64"
    foreign.mkdir()
    (foreign / f"{old.name}.manifest.json").write_text("{}")
    new, _ = baked(hosts, tmp_path, seed_format=2)
    assert st.publish(hosts.baker(), new.name, hosts.store()).status == "published"
    assert manifests(hosts) == sorted(f"{k.name}.manifest.json" for k in (new, other, standin))
    assert not (hosts.shared / PLAT / f"{old.name}.tar.zst").exists()
    assert (foreign / f"{old.name}.manifest.json").exists()


def test_publishing_a_name_the_cache_does_not_hold_fails_and_writes_nothing(hosts: Hosts) -> None:
    res = st.publish(hosts.baker(), "8.0.0-real-0123456789abcdef", hosts.store())
    assert res.status == "failed" and "cat" not in res.reason.split(":")[0]
    assert not hosts.shared.exists() or not list(hosts.shared.rglob("*.tar.zst"))


def test_a_dead_shared_host_is_a_reported_failure_and_the_entry_stays_in_the_cache(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    k, _ = baked(hosts, tmp_path)
    res = st.publish(hosts.baker(), k.name, hosts.store("dead@chas"))
    assert res.status == "failed" and "255" in res.reason
    assert (hosts.baker_cache / k.name / "manifest.json").is_file()


def test_a_name_that_is_not_a_plain_name_is_refused_before_any_command(hosts: Hosts) -> None:
    assert st.publish(hosts.baker(), "x; rm -rf /", hosts.store()).status == "failed"


# --- fetch ----------------------------------------------------------------------------------------------------------


def test_a_fetched_entry_is_an_ordinary_entry_that_restores_into_another_run_dir(hosts: Hosts, tmp_path: Path) -> None:
    k, _ = baked(hosts, tmp_path)
    assert st.publish(hosts.baker(), k.name, hosts.store()).status == "published"
    res = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT)
    assert (res.status, res.name) == ("fetched", k.name) and res.bytes > 0, res.reason
    assert not [p for p in hosts.run_cache.iterdir() if p.name.startswith(".")], "no temp dir left"
    run = new_run(tmp_path)
    got = restorer(hosts).restore(k, run, floor=FLOOR)
    assert got.ok, got.reason
    assert got.rows == 86000 and (run / "prepare.json").is_file()
    creds = (run / "config" / "pg_credentials").read_text()
    assert str(run) in creds and "hunter2" in creds, "relocated to the new run dir"


def test_a_fetched_entry_keeps_the_modes_and_symlinks_of_the_baked_one(hosts: Hosts, tmp_path: Path) -> None:
    k, _ = baked(hosts, tmp_path)
    st.publish(hosts.baker(), k.name, hosts.store())
    st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT)
    a, b = hosts.baker_cache / k.name, hosts.run_cache / k.name
    for rel in ("payload/config/pg_credentials", "payload/config/postgres/base/1/16384"):
        assert stat.S_IMODE((a / rel).stat().st_mode) == stat.S_IMODE((b / rel).stat().st_mode)
    assert os.readlink(b / "payload/config/repo-link") == os.readlink(a / "payload/config/repo-link")
    assert sc.inventory(b / "payload", json.loads((b / "manifest.json").read_text())["paths"]).digest == \
        json.loads((a / "manifest.json").read_text())["inventory_sha256"]


def test_a_present_entry_is_not_fetched_again(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    k, _ = baked(hosts, tmp_path)
    st.publish(hosts.baker(), k.name, hosts.store())
    assert st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT).status == "fetched"
    mark = (hosts.run_cache / k.name).stat().st_ino  # the entry's dir; its manifest is rewritten (the use is recorded)
    (hosts.run_cache / k.name / "kept").write_text("x")
    res = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT)
    assert res.status == "present" and res.bytes == 0
    assert (hosts.run_cache / k.name).stat().st_ino == mark and (hosts.run_cache / k.name / "kept").is_file()


def _rebake(hosts: Hosts, tmp_path: Path, k, cache) -> str:
    """The same key baked again a day later and published over the store's entry; returns its saved_at."""
    assert cache.discard(k)
    later = sc.SeedCache(hosts.baker_cache, read_fn=read_fn, rewrite_fn=rewrite_fn, clean_check=lambda _c: None,
                         pick_port=lambda: 55123, clock=lambda: Clock()() + 86400)
    assert later.save(k, make_run(tmp_path, f"rebake-{k.name}"), floor=FLOOR).saved
    assert st.publish(hosts.baker(), k.name, hosts.store(), replace=True).status == "published"
    return _saved_at(hosts.baker_cache, k)


def _saved_at(cache: Path, k) -> str:
    return json.loads((cache / k.name / "manifest.json").read_text())["saved_at"]


@pytest.mark.parametrize("stamped", [True, False], ids=["fetched-copy", "unstamped-copy"])
def test_a_seed_rebaked_under_the_same_name_replaces_the_hosts_older_copy(hosts: Hosts, tmp_path: Path, ssh: Path, stamped: bool) -> None:
    """nexus-wdst1: qwent kept the 12-17 bake of a key after chas published a 12-22 rebake of it. An unstamped copy is one a fetch
    made before seeds were stamped, or one the host seeded itself."""
    k, cache = baked(hosts, tmp_path)
    st.publish(hosts.baker(), k.name, hosts.store())
    assert st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT).status == "fetched"
    mp = hosts.run_cache / k.name / "manifest.json"
    if not stamped:
        man = json.loads(mp.read_text())
        man.pop("store_tar_sha256", None)
        mp.write_text(json.dumps(man))
    old, new = _saved_at(hosts.run_cache, k), _rebake(hosts, tmp_path, k, cache)
    assert new != old

    res = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT)
    assert res.status == "fetched" and "replaced the older bake" in res.reason, res.line()
    assert _saved_at(hosts.run_cache, k) == new
    assert sorted(p.name for p in hosts.run_cache.iterdir() if p.is_dir()) == [k.name], "no temp and no renamed-aside copy left"
    assert restorer(hosts).restore(k, new_run(tmp_path), floor=FLOOR).ok
    again = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT)
    assert again.status == "present", again.line()


def _save_again(cache_dir: Path, tmp_path: Path, k, days: int, tag: str) -> str:
    """The key saved afresh in the cache at ``cache_dir``, ``days`` after the clock of :func:`baked`; returns its saved_at."""
    c = sc.SeedCache(cache_dir, read_fn=read_fn, rewrite_fn=rewrite_fn, clean_check=lambda _c: None,
                     pick_port=lambda: 55123, clock=lambda: Clock()() + days * 86400)
    c.discard(k)
    assert c.save(k, make_run(tmp_path, f"{tag}-{k.name}"), floor=FLOOR).saved
    return _saved_at(cache_dir, k)


@pytest.mark.parametrize("case", ["host-reseeded", "store-overwritten-with-an-older-bake", "same-bake-other-bytes"])
def test_a_seed_the_store_is_not_newer_than_is_kept_and_said_once(hosts: Hosts, tmp_path: Path, ssh: Path, case: str) -> None:
    """nexus-wdst1: only a newer store entry replaces a host's seed. A host that seeded itself again after the store's bake (it may
    have rejected the store's copy) must not get that copy back on every fetch."""
    k, _ = baked(hosts, tmp_path)
    if case == "store-overwritten-with-an-older-bake":
        _save_again(hosts.baker_cache, tmp_path, k, 1, "newer")
    st.publish(hosts.baker(), k.name, hosts.store())
    assert st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT).status == "fetched"
    if case == "host-reseeded":
        _save_again(hosts.run_cache, tmp_path, k, 1, "reseed")  # its own save: a new manifest with no store stamp
    elif case == "store-overwritten-with-an-older-bake":
        _save_again(hosts.baker_cache, tmp_path, k, 0, "older")
        assert st.publish(hosts.baker(), k.name, hosts.store(), replace=True).status == "published"
    else:
        assert st.publish(hosts.baker(), k.name, hosts.store(), replace=True, codec="gzip").status == "published"
    held = _saved_at(hosts.run_cache, k)
    (hosts.run_cache / k.name / "kept").write_text("x")

    res = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT)
    assert res.status == "present" and res.bytes == 0, res.line()
    assert "kept the host's copy" in res.line() and "\n" not in res.line(), res.line()
    assert _saved_at(hosts.run_cache, k) == held and (hosts.run_cache / k.name / "kept").is_file()


def _old_copy_on_the_host(hosts: Hosts, tmp_path: Path) -> tuple[object, str, str]:
    """The run host holds a bake of a key that the store has since rebaked: (key, the host's saved_at, the store's)."""
    k, cache = baked(hosts, tmp_path)
    st.publish(hosts.baker(), k.name, hosts.store())
    assert st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT).status == "fetched"
    old = _saved_at(hosts.run_cache, k)
    return k, old, _rebake(hosts, tmp_path, k, cache)


def _dirs(cache: Path) -> list[str]:
    return sorted(p.name for p in cache.iterdir() if p.is_dir())


def test_a_replace_waits_while_a_restore_holds_the_cache_lock(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    """nexus-wdst1: a restore reads its entry under the cache's shared lock for as long as its PG phase runs. A fetch that renamed
    over the entry meanwhile got the new bake rejected and evicted by the next restore."""
    k, old, new = _old_copy_on_the_host(hosts, tmp_path)
    got: list = []
    fetcher = threading.Thread(target=lambda: got.append(st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT)))
    with sc._locked(hosts.run_cache, exclusive=False, timeout_s=5) as held:  # what a restore holds
        assert held
        fetcher.start()
        fetcher.join(3.0)
        assert fetcher.is_alive() and not got, "the replace did not wait for the restore"
        assert _saved_at(hosts.run_cache, k) == old
    fetcher.join(60)
    assert got and got[0].status == "fetched", got and got[0].line()
    assert _saved_at(hosts.run_cache, k) == new and _dirs(hosts.run_cache) == [k.name]


def test_a_replace_that_never_gets_the_cache_lock_fails_and_keeps_the_hosts_copy(
    hosts: Hosts, tmp_path: Path, ssh: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    k, old, _new = _old_copy_on_the_host(hosts, tmp_path)
    monkeypatch.setattr(st.seed_cache, "LOCK_TIMEOUT_S", 0.2)
    with sc._locked(hosts.run_cache, exclusive=False, timeout_s=5) as held:
        assert held
        res = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT)
    assert res.status == "failed" and "cache lock" in res.reason, res.line()
    assert _saved_at(hosts.run_cache, k) == old and _dirs(hosts.run_cache) == [k.name], "no temp and nothing renamed aside"


def test_an_ssh_drop_while_reading_the_hosts_copy_is_a_failure_that_keeps_it(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    """nexus-wdst1: the host's manifest could not be read, so the copy was taken for stale and overwritten, a newer one too."""
    k, old, _new = _old_copy_on_the_host(hosts, tmp_path)
    drop = f'cat "$R"/{k.name}/manifest.json'
    fake = ssh.parent / "bin" / "ssh"
    fake.write_text(fake.read_text().replace(
        "dest=$1; shift\n",
        f'dest=$1; shift\n[ "$dest" = me@run ] && printf %s "$*" | grep -qF \'{drop}\' && {{ echo "ssh: Connection reset" >&2; exit 255; }}\n',
    ))
    res = st.fetch(hosts.store(), hosts.runner("me@run"), "8.0.0", platform=PLAT)
    assert res.status == "failed" and "Connection reset" in res.reason, res.line()
    assert _saved_at(hosts.run_cache, k) == old and _dirs(hosts.run_cache) == [k.name]


def test_an_unreadable_manifest_on_the_host_is_replaced(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    k, _old, new = _old_copy_on_the_host(hosts, tmp_path)
    (hosts.run_cache / k.name / "manifest.json").write_text("{not json")
    res = st.fetch(hosts.store(), hosts.runner("me@run"), "8.0.0", platform=PLAT)
    assert res.status == "fetched" and _saved_at(hosts.run_cache, k) == new, res.line()


def test_the_bakers_own_entry_is_the_stores_copy_and_is_not_fetched(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    k, _ = baked(hosts, tmp_path)
    st.publish(hosts.baker(), k.name, hosts.store())
    res = st.fetch(hosts.store(), hosts.baker(), "8.0.0", platform=PLAT)
    assert res.status == "present" and res.bytes == 0, res.line()
    assert "kept the host's copy" not in res.line(), "it is the store's copy: nothing to say"


def test_a_start_the_store_does_not_hold_is_none_and_names_the_platform(hosts: Hosts, tmp_path: Path) -> None:
    k, _ = baked(hosts, tmp_path)
    st.publish(hosts.baker(), k.name, hosts.store())
    res = st.fetch(hosts.store(), hosts.runner(), "7.99.0", platform=PLAT)
    assert res.status == "none" and "7.99.0-real" in res.reason and PLAT in res.reason
    res = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform="darwin-arm64")
    assert res.status == "none" and "darwin-arm64" in res.reason
    assert not hosts.run_cache.exists()


def test_the_newest_bake_of_a_start_is_the_one_fetched(hosts: Hosts, tmp_path: Path) -> None:
    d = hosts.shared / PLAT
    d.mkdir(parents=True)
    for name, when in (("8.0.0-real-" + "a" * 16, "2026-12-10T00:00:00Z"), ("8.0.0-real-" + "b" * 16, "2026-12-15T00:00:00Z")):
        (d / f"{name}.manifest.json").write_text(json.dumps({"name": name, "tar_sha256": "x", "tar_bytes": 1, "baked_at": when}))
    assert [m["name"][-1] for m in st.list_group(hosts.store(), PLAT, "8.0.0-real")] == ["b", "a"]


def test_a_variant_start_is_fetched_as_its_plain_version(hosts: Hosts, tmp_path: Path) -> None:
    k, _ = baked(hosts, tmp_path, from_version="7.76.0")
    st.publish(hosts.baker(), k.name, hosts.store())
    assert st.fetch(hosts.store(), hosts.runner(), "7.76.0+engine-first", platform=PLAT).status == "fetched"


def _publish_one(hosts: Hosts, tmp_path: Path):
    k, _ = baked(hosts, tmp_path)
    assert st.publish(hosts.baker(), k.name, hosts.store()).status == "published"
    return k


def test_a_stream_that_differs_from_the_manifest_is_refused_and_leaves_nothing(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    k = _publish_one(hosts, tmp_path)
    tar = hosts.shared / PLAT / f"{k.name}.tar.zst"
    data = bytearray(tar.read_bytes())
    data[len(data) // 2] ^= 0xFF
    tar.write_bytes(bytes(data))
    res = st.fetch(hosts.store("nxtest@chas"), hosts.runner("me@run"), "8.0.0", platform=PLAT)
    assert res.status == "failed", res.reason
    assert not hosts.run_cache.exists() or list(hosts.run_cache.iterdir()) == [], "no entry, no temp dir"


def test_a_valid_stream_whose_hash_the_manifest_does_not_name_is_refused(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    k = _publish_one(hosts, tmp_path)
    mp = hosts.shared / PLAT / f"{k.name}.manifest.json"
    man = json.loads(mp.read_text())
    man["tar_sha256"] = "0" * 64
    mp.write_text(json.dumps(man))
    res = st.fetch(hosts.store("nxtest@chas"), hosts.runner("me@run"), "8.0.0", platform=PLAT)
    assert res.status == "failed" and "the store's manifest says" in res.reason
    assert not hosts.run_cache.exists() or list(hosts.run_cache.iterdir()) == [], "the unpacked temp dir was removed"


def test_a_truncated_stream_is_refused_and_leaves_nothing(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    k = _publish_one(hosts, tmp_path)
    tar = hosts.shared / PLAT / f"{k.name}.tar.zst"
    tar.write_bytes(tar.read_bytes()[: tar.stat().st_size // 2])
    res = st.fetch(hosts.store("nxtest@chas"), hosts.runner("me@run"), "8.0.0", platform=PLAT)
    assert res.status == "failed" and ("bytes" in res.reason or "exit" in res.reason)
    assert not hosts.run_cache.exists() or list(hosts.run_cache.iterdir()) == []


def test_a_corrupt_tar_on_the_same_host_fetch_fails_without_an_entry(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    k = _publish_one(hosts, tmp_path)
    tar = hosts.shared / PLAT / f"{k.name}.tar.zst"
    tar.write_bytes(b"not zstd at all" * 100)
    res = st.fetch(hosts.store("nxtest@chas"), hosts.runner("nxtest@chas"), "8.0.0", platform=PLAT)
    assert res.status == "failed"
    assert not hosts.run_cache.exists() or list(hosts.run_cache.iterdir()) == []


def test_a_dead_target_is_a_reported_failure_not_an_exception(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    _publish_one(hosts, tmp_path)
    res = st.fetch(hosts.store(), hosts.runner("dead@run"), "8.0.0")  # the platform is asked of the dead host
    assert res.status == "failed" and "255" in res.reason


def test_a_dead_store_host_is_a_reported_failure(hosts: Hosts, ssh: Path) -> None:
    res = st.fetch(hosts.store("dead@chas"), hosts.runner(), "8.0.0", platform=PLAT)
    assert res.status == "failed" and "255" in res.reason


def test_the_platform_is_asked_of_the_run_host(ssh: Path) -> None:
    assert st.detect_platform(st.Endpoint(None)) == st.detect_platform(st.Endpoint("me@run")) == sc.platform_tag()
    assert sc.platform_tag() == f"{sys.platform}-{platform.machine()}"


# --- who runs what ---------------------------------------------------------------------------------------------------


def test_a_fetch_to_the_host_that_holds_the_store_is_one_ssh_call_of_the_transfer(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    _publish_one(hosts, tmp_path)
    ssh.write_text("")
    res = st.fetch(hosts.store("nxtest@chas"), hosts.runner("nxtest@chas"), "8.0.0", platform=PLAT)
    assert res.status == "fetched", res.reason
    transfers = [ln for ln in ssh.read_text().splitlines() if "zstd -d" in ln]
    assert len(transfers) == 1 and "cat " not in transfers[0].split("zstd -d")[0].split("sh -c")[1], transfers


def test_a_fetch_to_another_host_relays_through_the_launcher_with_one_read_and_one_write(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    _publish_one(hosts, tmp_path)
    ssh.write_text("")
    res = st.fetch(hosts.store("nxtest@chas"), hosts.runner("hhildebrand@hellmini"), "8.0.0", platform=PLAT)
    assert res.status == "fetched", res.reason
    lines = ssh.read_text().splitlines()
    assert sum("nxtest@chas" in ln and ".tar.zst" in ln and "cat " in ln for ln in lines) == 1
    assert sum("hhildebrand@hellmini" in ln and "zstd -d" in ln for ln in lines) == 1


def test_a_cache_entry_is_relayed_from_a_host_that_cannot_reach_the_store(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    """hellmini cannot ssh to chas: the launcher reads hellmini's cache and writes chas's store."""
    k, _ = baked(hosts, tmp_path)
    name = st.cache_entry_of(hosts.baker("hhildebrand@hellmini"), "8.0.0", "real")
    assert name == k.name
    res = st.publish(hosts.baker("hhildebrand@hellmini"), name, hosts.store("nxtest@chas"))
    assert res.status == "published", res.reason
    assert (hosts.shared / PLAT / f"{k.name}.tar.zst").is_file()
    dests = " ".join(ssh.read_text().splitlines())
    assert "hhildebrand@hellmini" in dests and "nxtest@chas" in dests


def test_no_cache_entry_of_a_start_is_a_reported_failure(hosts: Hosts) -> None:
    hosts.baker_cache.mkdir(parents=True)
    with pytest.raises(st.StoreError, match="8.0.0-real"):
        st.cache_entry_of(hosts.baker(), "8.0.0", "real")


def test_a_relay_that_outlives_its_ceiling_is_killed_and_reported(hosts: Hosts) -> None:
    with pytest.raises(st.StoreError, match="ceiling"):
        st._relay(st.Endpoint(None), "sleep 30", st.Endpoint(None), "cat > /dev/null", 0.5)


def test_a_failing_read_side_is_named_even_when_the_write_side_ends_cleanly() -> None:
    with pytest.raises(st.StoreError, match="read side exited 3"):
        st._relay(st.Endpoint(None), "echo partial; exit 3", st.Endpoint(None), "cat > /dev/null", 30)


# --- after a full seed -------------------------------------------------------------------------------------------------


def test_a_full_seeds_save_publishes_from_the_hosts_own_cache_when_a_store_is_here(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    k, _ = baked(hosts, tmp_path)
    monkeypatch.setenv(st.CACHE_ENV, str(hosts.baker_cache))
    monkeypatch.setenv(st.SHARED_ENV, str(hosts.shared))
    lines: list[str] = []
    res = st.publish_after_save(hosts.baker_cache, k.name, lines.append)
    assert res is not None and res.status == "published", res and res.reason
    assert manifests(hosts) == [f"{k.name}.manifest.json"]


def test_a_cache_that_is_not_the_hosts_own_never_publishes(hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    k, _ = baked(hosts, tmp_path)
    monkeypatch.setenv(st.CACHE_ENV, str(tmp_path / "the-real-cache"))
    monkeypatch.setenv(st.SHARED_ENV, str(hosts.shared))
    assert st.publish_after_save(hosts.baker_cache, k.name, lambda _m: None) is None
    assert not hosts.shared.exists()


def test_a_host_with_no_store_publishes_nothing_and_says_so(hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    k, _ = baked(hosts, tmp_path)
    monkeypatch.setenv(st.CACHE_ENV, str(hosts.baker_cache))
    monkeypatch.delenv(st.SHARED_ENV, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv(st.STORE_HOST_ENV, "no-such-host")
    assert st.local_shared_root() is None
    res = st.publish_after_save(hosts.baker_cache, k.name, lambda _m: None)
    assert res is not None and res.status == "skipped" and "no shared store on this host" in res.reason


def test_a_failed_publish_after_a_save_is_reported_not_raised(hosts: Hosts, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(st.CACHE_ENV, str(hosts.baker_cache))
    monkeypatch.setenv(st.SHARED_ENV, str(hosts.shared))
    res = st.publish_after_save(hosts.baker_cache, "8.0.0-real-0123456789abcdef", lambda _m: None)
    assert res is not None and res.status == "failed"


# --- the command line ---------------------------------------------------------------------------------------------------


def test_fetch_prints_one_line_per_start_and_exits_0_whatever_happened(hosts: Hosts, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    k = _publish_one(hosts, tmp_path)
    rc = st.main(["fetch", "--from-version", "8.0.0,7.99.0,8.0.0+engine-first", "--to", "local", "--from", "local",
                  "--platform", PLAT, "--shared-root", str(hosts.shared), "--cache-root", str(hosts.run_cache), "--any-key"])
    out = capsys.readouterr().out
    assert rc == 0
    assert f"SEED FETCH: fetched {k.name}" in out and "SEED FETCH: none 7.99.0" in out
    assert out.count("SEED FETCH:") == 2, "a start named twice is fetched once"


def test_publish_finds_the_entry_by_start_and_relays_it(hosts: Hosts, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    k, _ = baked(hosts, tmp_path)
    rc = st.main(["publish", "--from-version", "8.0.0", "--from", "local", "--to", "local",
                  "--cache-root", str(hosts.baker_cache), "--shared-root", str(hosts.shared)])
    assert rc == 0 and f"SEED PUBLISH: published {k.name}" in capsys.readouterr().out
    assert st.main(["publish", "--from-version", "7.99.0", "--cache-root", str(hosts.baker_cache),
                    "--shared-root", str(hosts.shared)]) == 1


def test_the_helper_shell_never_sees_an_unquoted_name() -> None:
    ep = st.Endpoint("me@run", cache_root="/a b/c")
    assert ep.argv("echo hi")[-1] == "sh -c 'echo hi'" and ep.cache() == "'/a b/c'"
    assert st.Endpoint(None).argv("x") == ["sh", "-c", "x"]
    assert "NEXUS_UPGRADE_REHEARSAL_SEED_CACHE" in st.Endpoint().cache() and "seeds-shared" in st.Endpoint().shared()
    assert st.parse_endpoint("local") == st.parse_endpoint("") == st.parse_endpoint(None) == st.Endpoint(None)
    assert "BatchMode=yes" in ep.argv("x")
