# SPDX-License-Identifier: AGPL-3.0-or-later
"""The install cache in the shared store of the 6e upgrade rehearsal (nexus-zzbtl), offline against real tar and zstd and the
fake ``ssh`` of ``tests/test_upgrade_rehearsal_seed_store.py``.

An install-cache entry (``<version>-install-<16 hex>``: manifest.json and the uv cache) travels the way a seed entry does:
publish from a host's install root to ``<shared>/<platform>/<name>.tar.zst`` plus a manifest carrying the stream's sha256,
fetch from the store to a run host's install root relayed by the launcher, refused on a stream that differs from the
manifest. What differs, and is pinned here: the entry lives in its own root (never in the seed cache); a store group
``<version>-install`` is pruned apart from the seeds of the same version; the key check on a fetch is the Python (and the
entry schema), not the seeder's inputs; a missing entry is a line, not a gate input; the fetch command line fetches the seed
and the install of each start, or only one of them.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path

import pytest

from tests.test_upgrade_rehearsal_install_cache import PLAT, PY, VER, entry_dir, ic
from tests.test_upgrade_rehearsal_seed_store import (  # noqa: F401  (hosts and ssh are fixtures)
    Hosts,
    baked,
    hosts,
    ssh,
    st,
)

NAME = ic.entry_name(VER, PLAT, PY)


class Places:
    """The install roots of a baking host and a run host, beside the ``Hosts`` of the seed tests."""

    def __init__(self, h: Hosts) -> None:
        self.h = h
        self.baker_installs = h.root / "baker" / "installs"
        self.run_installs = h.root / "runner" / "installs"

    def baker(self, dest: str | None = None):
        return st.Endpoint(dest, cache_root=str(self.h.baker_cache), install_root=str(self.baker_installs))

    def runner(self, dest: str | None = None):
        return st.Endpoint(dest, cache_root=str(self.h.run_cache), install_root=str(self.run_installs))


@pytest.fixture
def places(hosts: Hosts) -> Places:
    return Places(hosts)


def bake_entry(places: Places, version: str = VER, py: str = PY, **kw) -> str:
    kw.setdefault("uv_version", "unknown")  # a uv the host's own uv is not compared with (a test below fakes one)
    return entry_dir(places.baker_installs, version, PLAT, py, **kw).name


def shared_names(hosts: Hosts) -> list[str]:
    d = hosts.shared / PLAT
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def publish(places: Places, hosts: Hosts, name: str, **kw):
    return st.publish(places.baker(), name, hosts.store(), area="install", **kw)


# --- publish ------------------------------------------------------------------------------------------------------------


def test_publish_writes_the_install_entry_beside_the_seeds_with_the_streams_hash(places: Places, hosts: Hosts) -> None:
    name = bake_entry(places)
    res = publish(places, hosts, name)
    assert res.status == "published", res.reason
    assert res.line().startswith(f"INSTALL PUBLISH: published {name}")
    assert shared_names(hosts) == [f"{name}.manifest.json", f"{name}.tar.zst"]
    man = json.loads((hosts.shared / PLAT / f"{name}.manifest.json").read_text())
    tar = hosts.shared / PLAT / f"{name}.tar.zst"
    assert man["tar_sha256"] == hashlib.sha256(tar.read_bytes()).hexdigest() and man["tar_bytes"] == tar.stat().st_size
    assert (man["name"], man["platform"], man["from_version"], man["kind"]) == (name, PLAT, VER, "install")
    assert man["key_inputs"] == ic.key_inputs(VER, PLAT, PY) and man["cache_schema"] == ic.SCHEMA
    ent = json.loads((places.baker_installs / name / "manifest.json").read_text())
    assert man["tree"] == ent["tree"] and man["uv_version"] == ent["uv_version"], "the store's record carries the entry's digest"


def test_an_install_entry_is_read_from_the_install_root_not_the_seed_cache(places: Places, hosts: Hosts) -> None:
    name = bake_entry(places)
    res = st.publish(places.baker(), name, hosts.store())  # the seed area: the seed cache does not hold it
    assert res.status == "failed"
    assert publish(places, hosts, name).status == "published"


def test_a_new_install_key_replaces_the_older_install_of_that_version_and_no_seed_or_other_version(places: Places, hosts: Hosts) -> None:
    seed, _ = baked(hosts, Path(hosts.root), from_version=VER, platform=PLAT)
    assert st.publish(hosts.baker(), seed.name, hosts.store()).status == "published"
    other = bake_entry(places, "7.99.0")
    old = bake_entry(places)
    assert publish(places, hosts, other).status == "published" and publish(places, hosts, old).status == "published"
    new = bake_entry(places, py="3.13")
    assert publish(places, hosts, new).status == "published"
    assert shared_names(hosts) == sorted([
        f"{other}.manifest.json", f"{other}.tar.zst", f"{new}.manifest.json", f"{new}.tar.zst",
        f"{seed.name}.manifest.json", f"{seed.name}.tar.zst",
    ])


def test_publishing_what_the_store_holds_is_a_skip_unless_replace(places: Places, hosts: Hosts) -> None:
    name = bake_entry(places)
    assert publish(places, hosts, name).status == "published"
    assert publish(places, hosts, name).status == "exists"
    assert publish(places, hosts, name, replace=True).status == "published"


def test_cache_entry_of_names_the_install_of_a_version(places: Places) -> None:
    name = bake_entry(places)
    assert st.cache_entry_of(places.baker(), VER, "install") == name
    with pytest.raises(st.StoreError, match="7.99.0-install.*install cache"):
        st.cache_entry_of(places.baker(), "7.99.0", "install")
    with pytest.raises(st.StoreError, match="seed cache"):
        st.cache_entry_of(places.baker(), VER, "real")


# --- fetch --------------------------------------------------------------------------------------------------------------


def fetch(places: Places, hosts: Hosts, **kw):
    kw.setdefault("platform", PLAT)
    kw.setdefault("tree", st.InstallTree(PY))
    return st.fetch(hosts.store(), places.runner(), VER, kind="install", **kw)


def test_a_fetched_install_entry_is_found_by_the_run_and_holds_the_bakes_files(places: Places, hosts: Hosts) -> None:
    name = bake_entry(places, uv_bytes=3 * 1024 * 1024)
    assert publish(places, hosts, name).status == "published"
    res = fetch(places, hosts)
    assert (res.status, res.name) == ("fetched", name) and res.bytes > 0, res.reason
    assert res.line().startswith(f"INSTALL FETCH: fetched {name}") and f"-> {places.run_installs}" in res.line()
    found, why = ic.find(places.run_installs, VER, PLAT, PY)
    assert found is not None, why
    assert (found.uv_dir / "archive-v0" / "abc" / "torch.bin").read_bytes() == (places.baker_installs / name / "uv" / "archive-v0" / "abc" / "torch.bin").read_bytes()
    assert not [p for p in places.run_installs.iterdir() if p.name.startswith(".")], "no temp dir left"
    assert not hosts.run_cache.exists(), "the seed cache is not where it went"


def test_a_fetch_counts_as_a_use_so_the_30_day_eviction_does_not_take_it(places: Places, hosts: Hosts) -> None:
    now = time.time()
    name = bake_entry(places, last_used=now - 40 * 86400.0, saved_at=ic.iso(now - 41 * 86400.0))
    assert publish(places, hosts, name).status == "published"
    assert fetch(places, hosts).status == "fetched"
    man = json.loads((places.run_installs / name / "manifest.json").read_text())
    assert ic.iso(now - 60) <= man["last_used_at"] <= ic.iso(now + 60)
    assert ic.evict(places.run_installs, now) == []


def test_a_present_entry_is_not_fetched_again(places: Places, hosts: Hosts) -> None:
    name = bake_entry(places)
    publish(places, hosts, name)
    assert fetch(places, hosts).status == "fetched"
    (places.run_installs / name / "kept").write_text("x")
    res = fetch(places, hosts)
    assert res.status == "present" and res.bytes == 0 and (places.run_installs / name / "kept").is_file()


def test_a_version_the_store_does_not_hold_is_none_and_not_an_error(places: Places, hosts: Hosts) -> None:
    publish(places, hosts, bake_entry(places))
    res = st.fetch(hosts.store(), places.runner(), "7.99.0", kind="install", platform=PLAT, tree=st.InstallTree(PY))
    assert res.status == "none" and "7.99.0-install" in res.reason
    assert res.line().startswith("INSTALL FETCH: none 7.99.0")
    assert not places.run_installs.exists()


def test_an_entry_for_another_python_is_needs_bake_and_is_not_relayed(places: Places, hosts: Hosts) -> None:
    publish(places, hosts, bake_entry(places))
    res = fetch(places, hosts, tree=st.InstallTree("3.13"))
    assert res.status == "needs-bake" and "Python 3.12" in res.reason and "3.13" in res.reason
    assert res.line().startswith("INSTALL FETCH: needs-bake 7.76.0") and not places.run_installs.exists()


def test_an_entry_of_another_cache_schema_is_needs_bake(places: Places, hosts: Hosts) -> None:
    name = bake_entry(places)
    publish(places, hosts, name)
    mp = hosts.shared / PLAT / f"{name}.manifest.json"
    man = json.loads(mp.read_text())
    man["cache_schema"] = 99
    mp.write_text(json.dumps(man))
    res = fetch(places, hosts)
    assert res.status == "needs-bake" and "schema" in res.reason


def test_without_a_tree_the_newest_entry_is_taken(places: Places, hosts: Hosts) -> None:
    publish(places, hosts, bake_entry(places))
    assert fetch(places, hosts, tree=None).status == "fetched"


def test_a_stream_that_differs_from_the_manifest_is_refused_and_leaves_nothing(places: Places, hosts: Hosts, ssh: Path) -> None:
    name = bake_entry(places)
    publish(places, hosts, name)
    tar = hosts.shared / PLAT / f"{name}.tar.zst"
    data = bytearray(tar.read_bytes())
    data[len(data) // 2] ^= 0xFF
    tar.write_bytes(bytes(data))
    res = st.fetch(hosts.store("nxtest@chas"), places.runner("me@run"), VER, kind="install", platform=PLAT, tree=st.InstallTree(PY))
    assert res.status == "failed"
    assert not places.run_installs.exists() or list(places.run_installs.iterdir()) == []


def test_a_fetch_to_another_host_is_relayed_through_the_launcher(places: Places, hosts: Hosts, ssh: Path) -> None:
    publish(places, hosts, bake_entry(places))
    ssh.write_text("")
    res = st.fetch(hosts.store("nxtest@chas"), places.runner("hhildebrand@hellmini"), VER, kind="install", platform=PLAT,
                   tree=st.InstallTree(PY))
    assert res.status == "fetched", res.reason
    lines = ssh.read_text().splitlines()
    assert sum("nxtest@chas" in ln and ".tar.zst" in ln and "cat " in ln for ln in lines) == 1
    assert sum("hhildebrand@hellmini" in ln and "zstd -d" in ln for ln in lines) == 1
    assert ic.find(places.run_installs, VER, PLAT, PY)[0] is not None


def test_a_dead_host_is_a_reported_failure_not_an_exception(places: Places, hosts: Hosts, ssh: Path) -> None:
    res = st.fetch(hosts.store("dead@chas"), places.runner(), VER, kind="install", platform=PLAT, tree=st.InstallTree(PY))
    assert res.status == "failed" and "255" in res.reason and res.line().startswith("INSTALL FETCH: failed")


def test_the_default_install_root_is_named_by_its_own_variable() -> None:
    ep = st.Endpoint()
    assert "NEXUS_UPGRADE_REHEARSAL_INSTALL_CACHE" in ep.installs() and "upgrade-rehearsal-installs" in ep.installs()
    assert st.Endpoint(install_root="/a b").installs() == "'/a b'"


def test_the_trees_python_is_the_drivers_default() -> None:
    assert st.install_tree().python == st._load_driver().Config.__dataclass_fields__["python"].default


# --- the command line ---------------------------------------------------------------------------------------------------


def _fetch_args(places: Places, hosts: Hosts, *extra: str) -> list[str]:
    return ["fetch", "--from-version", VER, "--to", "local", "--from", "local", "--platform", PLAT, "--shared-root", str(hosts.shared),
            "--cache-root", str(hosts.run_cache), "--install-root", str(places.run_installs), "--any-key", *extra]


def test_fetch_fetches_the_seed_and_the_install_of_each_start(places: Places, hosts: Hosts, capsys: pytest.CaptureFixture) -> None:
    k, _ = baked(hosts, Path(hosts.root), from_version=VER, platform=PLAT)
    assert st.publish(hosts.baker(), k.name, hosts.store()).status == "published"
    name = bake_entry(places)
    publish(places, hosts, name)
    assert st.main(_fetch_args(places, hosts)) == 0
    out = capsys.readouterr().out
    assert f"SEED FETCH: fetched {k.name}" in out and f"INSTALL FETCH: fetched {name}" in out
    assert (hosts.run_cache / k.name).is_dir() and (places.run_installs / name).is_dir()


def test_a_start_with_no_install_in_the_store_still_gets_its_seed_and_exits_0(places: Places, hosts: Hosts, capsys: pytest.CaptureFixture) -> None:
    k, _ = baked(hosts, Path(hosts.root), from_version=VER, platform=PLAT)
    st.publish(hosts.baker(), k.name, hosts.store())
    assert st.main(_fetch_args(places, hosts)) == 0
    out = capsys.readouterr().out
    assert f"SEED FETCH: fetched {k.name}" in out and f"INSTALL FETCH: none {VER}" in out


def test_no_install_skips_the_install_and_kind_install_skips_the_seed(places: Places, hosts: Hosts, capsys: pytest.CaptureFixture) -> None:
    k, _ = baked(hosts, Path(hosts.root), from_version=VER, platform=PLAT)
    st.publish(hosts.baker(), k.name, hosts.store())
    publish(places, hosts, bake_entry(places))
    assert st.main(_fetch_args(places, hosts, "--no-install")) == 0
    out = capsys.readouterr().out
    assert "SEED FETCH: fetched" in out and "INSTALL FETCH" not in out and not places.run_installs.exists()
    shutil.rmtree(hosts.run_cache)
    assert st.main(_fetch_args(places, hosts, "--kind", "install")) == 0
    out = capsys.readouterr().out
    assert "INSTALL FETCH: fetched" in out and "SEED FETCH" not in out and not hosts.run_cache.exists()


def test_publish_with_kind_install_relays_the_install_entry(places: Places, hosts: Hosts, capsys: pytest.CaptureFixture) -> None:
    name = bake_entry(places)
    rc = st.main(["publish", "--from-version", VER, "--kind", "install", "--from", "local", "--to", "local",
                  "--install-root", str(places.baker_installs), "--shared-root", str(hosts.shared)])
    assert rc == 0 and f"INSTALL PUBLISH: published {name}" in capsys.readouterr().out


def test_an_install_entry_is_relayed_under_a_longer_ceiling_than_a_seed(places: Places, hosts: Hosts, ssh: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Measured on chas: 7.76.0's wheel cache is 8.5 GB and 3.8 GB compressed, against the seeds' 2 GB."""
    assert st.INSTALL_RELAY_CEILING_S > st.RELAY_CEILING_S
    seen: list[float] = []
    real = st._relay

    def spy(producer, make, consumer, take, ceiling_s):
        seen.append(ceiling_s)
        return real(producer, make, consumer, take, ceiling_s)

    monkeypatch.setattr(st, "_relay", spy)
    name = bake_entry(places)
    assert st.publish(places.baker("me@baker"), name, hosts.store("me@chas"), area="install").status == "published"
    assert st.fetch(hosts.store("me@chas"), places.runner("me@run"), VER, kind="install", platform=PLAT, tree=st.InstallTree(PY)).status == "fetched"
    k, _ = baked(hosts, Path(hosts.root), from_version="7.99.0", platform=PLAT)
    assert st.publish(hosts.baker("me@baker"), k.name, hosts.store("me@chas")).status == "published"
    assert seen == [st.INSTALL_RELAY_CEILING_S, st.INSTALL_RELAY_CEILING_S, st.RELAY_CEILING_S]


# --- a rebake reaches the hosts; a defective copy is not relayed again; a digest is checked after the unpack ---------------


def _rebake(places: Places, hosts: Hosts, uv_bytes: int) -> str:
    """The same key baked again with other content, published over the old one."""
    shutil.rmtree(places.baker_installs / NAME)
    name = bake_entry(places, uv_bytes=uv_bytes)
    assert name == NAME and publish(places, hosts, name, replace=True).status == "published"
    return name


def _store_sha(hosts: Hosts) -> str:
    return json.loads((hosts.shared / PLAT / f"{NAME}.manifest.json").read_text())["tar_sha256"]


def test_a_fetch_stamps_the_stores_hash_into_the_hosts_manifest(places: Places, hosts: Hosts) -> None:
    publish(places, hosts, bake_entry(places))
    assert fetch(places, hosts).status == "fetched"
    man = json.loads((places.run_installs / NAME / "manifest.json").read_text())
    assert man["store_tar_sha256"] == _store_sha(hosts) and man["tree"]["sha256"]


def test_a_rebaked_entry_replaces_the_hosts_copy_and_nothing_is_left_beside_it(places: Places, hosts: Hosts) -> None:
    publish(places, hosts, bake_entry(places, uv_bytes=2 * 1024 * 1024))
    assert fetch(places, hosts).status == "fetched"
    first = _store_sha(hosts)
    _rebake(places, hosts, 3 * 1024 * 1024)
    assert _store_sha(hosts) != first
    res = fetch(places, hosts)
    assert res.status == "fetched" and "replaced" in res.reason, (res.status, res.reason)
    d = places.run_installs / NAME
    assert (d / "uv" / "archive-v0" / "abc" / "torch.bin").stat().st_size == 3 * 1024 * 1024
    assert json.loads((d / "manifest.json").read_text())["store_tar_sha256"] == _store_sha(hosts)
    assert [p.name for p in places.run_installs.iterdir()] == [NAME]
    assert fetch(places, hosts).status == "present", "and the next fetch finds it current"


def test_a_locally_baked_entry_that_is_the_stores_copy_is_present_and_a_different_bake_is_stale(places: Places, hosts: Hosts) -> None:
    """A bake host's own root holds the entry it published (no store hash stamped): the tree digests say whether it is current."""
    name = bake_entry(places)
    publish(places, hosts, name)
    here = st.Endpoint(None, install_root=str(places.baker_installs))
    assert st.fetch(hosts.store(), here, VER, kind="install", platform=PLAT, tree=st.InstallTree(PY)).status == "present"
    _rebake(places, hosts, 5 * 1024 * 1024)
    shutil.rmtree(places.baker_installs / NAME)
    entry_dir(places.baker_installs, VER, PLAT, PY, uv_bytes=2 * 1024 * 1024, uv_version="unknown")  # the older bake, still on this host
    res = st.fetch(hosts.store(), here, VER, kind="install", platform=PLAT, tree=st.InstallTree(PY))
    assert res.status == "fetched" and "replaced" in res.reason


def test_a_store_copy_that_failed_its_digest_here_is_not_relayed_again_until_the_store_has_a_new_one(places: Places, hosts: Hosts, ssh: Path) -> None:
    publish(places, hosts, bake_entry(places))
    sha = _store_sha(hosts)
    ic.add_tombstone(places.run_installs, sha, "found corrupt")
    ssh.write_text("")
    res = st.fetch(hosts.store("nxtest@chas"), places.runner("me@run"), VER, kind="install", platform=PLAT, tree=st.InstallTree(PY))
    assert res.status == "blamed" and "tree digest" in res.reason and "bake --install-only" in res.reason
    assert res.line().startswith(f"INSTALL FETCH: blamed {NAME}")
    assert not [ln for ln in ssh.read_text().splitlines() if ".tar.zst" in ln], "nothing was relayed"
    assert not (places.run_installs / NAME).exists()
    _rebake(places, hosts, 3 * 1024 * 1024)
    assert fetch(places, hosts).status == "fetched", "a rebake has another hash, so the tombstone does not hold it"


def test_a_store_entry_baked_by_another_uv_minor_is_needs_bake_and_not_relayed(places: Places, hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    publish(places, hosts, bake_entry(places, uv_version="uv 0.12.24 (x86_64-unknown-linux-gnu)"))
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    (bindir / "uv").write_text('#!/bin/sh\necho "uv 0.13.6 (329bf9448 2026-10-26 aarch64-apple-darwin)"\n')
    (bindir / "uv").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    res = fetch(places, hosts)
    assert res.status == "needs-bake" and "uv 0.12" in res.reason and "uv 0.13" in res.reason
    assert not places.run_installs.exists()
    (bindir / "uv").write_text('#!/bin/sh\necho "uv 0.12.99 (x)"\n')
    assert fetch(places, hosts).status == "fetched", "a patch release of the same minor is fine"


def test_publish_refuses_an_entry_whose_files_changed_since_the_bake_and_stores_nothing(places: Places, hosts: Hosts) -> None:
    name = bake_entry(places)
    (places.baker_installs / name / "uv" / "archive-v0" / "abc" / "torch.bin").write_bytes(b"z" * 2 * 1024 * 1024)  # same size
    res = publish(places, hosts, name)
    assert res.status == "failed" and "digest" in res.reason and "not published" in res.reason
    assert shared_names(hosts) == []


def test_a_store_copy_that_fails_its_digest_after_the_unpack_leaves_nothing_and_a_tombstone_so_it_is_not_relayed_again(
    places: Places, hosts: Hosts, ssh: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = bake_entry(places)
    (places.baker_installs / name / "uv" / "archive-v0" / "abc" / "torch.bin").write_bytes(b"z" * 2 * 1024 * 1024)
    with monkeypatch.context() as m:  # a bad copy as an older publish, or a corrupted bake, could have left in the store
        m.setattr(st, "_verify_remote_tree", lambda *_a: (True, ""))
        assert publish(places, hosts, name).status == "published"
    res = fetch(places, hosts)
    assert res.status == "failed" and "digest" in res.reason and "not the tree that was baked" in res.reason
    assert [p.name for p in places.run_installs.iterdir()] == [".tombstones"]
    assert ic.is_tombstoned(places.run_installs, _store_sha(hosts))
    ssh.write_text("")
    again = st.fetch(hosts.store("nxtest@chas"), places.runner("me@run"), VER, kind="install", platform=PLAT, tree=st.InstallTree(PY))
    assert again.status == "blamed" and not [ln for ln in ssh.read_text().splitlines() if ".tar.zst" in ln], "nothing was relayed"


def test_an_interrupt_in_the_middle_of_a_fetch_leaves_no_temp_dir(places: Places, hosts: Hosts, monkeypatch: pytest.MonkeyPatch) -> None:
    publish(places, hosts, bake_entry(places))

    def boom(*_a, **_k):
        raise KeyboardInterrupt

    monkeypatch.setattr(st, "_stamp_use", boom)
    with pytest.raises(KeyboardInterrupt):
        fetch(places, hosts)
    assert list(places.run_installs.iterdir()) == []


def test_a_host_without_python3_skips_the_digest_check_and_says_so(places: Places, hosts: Hosts, monkeypatch: pytest.MonkeyPatch) -> None:
    publish(places, hosts, bake_entry(places))
    monkeypatch.setattr(st, "_verify_remote_tree", lambda *_a: (False, ""))
    res = fetch(places, hosts)
    assert res.status == "fetched" and "not digest-checked" in res.reason
