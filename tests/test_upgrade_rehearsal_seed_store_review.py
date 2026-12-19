# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the review of the shared seed store found (nexus-zzbtl), pinned as behaviour of the store against real tar, zstd and sh.

* a fetched entry carries a fresh ``last_used_at``, so a sibling start's restore does not sweep a baked entry that is older than
  30 days (the cache ages an entry from its last use, and a fetch is a use);
* a fetch compares the store entry's key inputs (SEED_FORMAT, Python, the prepare template, the collections, the cache schema)
  with this tree's, relays nothing on a difference and says ``NEEDS BAKE``; it picks the entry that matches, not the newest;
* the fetched entry reaches its name atomically and never nests inside one that a concurrent fetch put there first, the store
  host's own fetch is checked against the manifest like a relayed one, the target's decompressor is probed before a byte moves,
  a published tar is read back before it takes its name, and the fetch says which cache it filled;
* a full seed's save creates the store on the store host, says why it did not publish anywhere else, and never replaces a
  different key's entry;
* ``bake --from-version a,b,c`` bakes each and reports the worst outcome; SIGTERM stops a fetch and its ssh children.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests._settle import settle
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
from tests.test_upgrade_rehearsal_seed_store import (  # noqa: F401  (hosts, ssh are fixtures)
    PLAT,
    STORE_PY,
    Hosts,
    _publish_one,
    baked,
    hosts,
    manifests,
    ssh,
    st,
)

DAY = 86400.0


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def tree_of(k, **over):
    """The tree key a run of ``k``'s tree would compare with: ``k``'s own inputs, unless overridden."""
    d = k.as_dict()
    base = dict(kind=d["kind"], seed_format=d["seed_format"], python=d["python"], prepare_template=d["prepare_template"],
                collections=d["collections"], cache_schema=sc.SCHEMA)
    base.update(over)
    return st.TreeKey(**base)


# --- 1. a fetch is a use ------------------------------------------------------------------------------------------------


def test_a_fetched_entry_baked_forty_days_ago_survives_a_sibling_starts_restore(hosts: Hosts, tmp_path: Path) -> None:
    """The cache ages an entry from its last_used_at; the baker's was 40 days old, so the first restore on a host that only
    fetched it evicted it, and the next start of the run seeded in full."""
    long_ago = sc.SeedCache(hosts.baker_cache, read_fn=read_fn, rewrite_fn=rewrite_fn, clean_check=lambda _c: None,
                            pick_port=lambda: 55123, clock=lambda: time.time() - 40 * DAY)
    recent = sc.SeedCache(hosts.baker_cache, read_fn=read_fn, rewrite_fn=rewrite_fn, clean_check=lambda _c: None,
                          pick_port=lambda: 55123, clock=lambda: time.time() - DAY)
    old_key = key(platform=PLAT, from_version="8.0.0")
    sibling = key(platform=PLAT, from_version="7.99.0")
    assert recent.save(sibling, make_run(tmp_path, "seed-sib"), floor=FLOOR).saved
    assert long_ago.save(old_key, make_run(tmp_path, "seed-old"), floor=FLOOR).saved  # after: a save sweeps what is stale by its clock
    for k in (old_key, sibling):
        pub = st.publish(hosts.baker(), k.name, hosts.store())
        assert pub.status == "published", pub.reason
        assert st.fetch(hosts.store(), hosts.runner(), k.from_version, platform=PLAT).status == "fetched"
    used = json.loads((hosts.run_cache / old_key.name / "manifest.json").read_text())
    assert abs(sc._parse_iso(used["last_used_at"]) - time.time()) < 120, "the fetch stamped its own time"
    assert sc._parse_iso(used["saved_at"]) < time.time() - 39 * DAY, "saved_at stays the baker's: the tuple clock shifts from it"
    host = sc.SeedCache(hosts.run_cache, read_fn=read_fn, rewrite_fn=rewrite_fn, clean_check=lambda _c: None,
                        pick_port=lambda: 55124, clock=time.time)
    got = host.restore(sibling, new_run(tmp_path), floor=FLOOR)
    assert got.ok, got.reason
    assert (hosts.run_cache / old_key.name / "manifest.json").is_file(), "the fetched entry was not swept"


def test_an_entry_already_in_the_host_cache_is_used_by_the_fetch_that_finds_it(hosts: Hosts, tmp_path: Path) -> None:
    """A host that fetched an entry once and last used it 40 days ago still holds it: the fetch that reports it present is a
    use, or the first restore beside it sweeps it and the run seeds in full."""
    recent = sc.SeedCache(hosts.baker_cache, read_fn=read_fn, rewrite_fn=rewrite_fn, clean_check=lambda _c: None,
                          pick_port=lambda: 55123, clock=lambda: time.time() - DAY)
    old_key = key(platform=PLAT, from_version="8.0.0")
    sibling = key(platform=PLAT, from_version="7.99.0")
    assert recent.save(sibling, make_run(tmp_path, "seed-sib"), floor=FLOOR).saved
    assert recent.save(old_key, make_run(tmp_path, "seed-old"), floor=FLOOR).saved
    for k in (old_key, sibling):
        assert st.publish(hosts.baker(), k.name, hosts.store()).status == "published"
        assert st.fetch(hosts.store(), hosts.runner(), k.from_version, platform=PLAT).status == "fetched"
    mp = hosts.run_cache / old_key.name / "manifest.json"
    man = json.loads(mp.read_text())
    man["last_used_at"] = sc._iso(time.time() - 40 * DAY)
    mp.write_text(json.dumps(man))
    res = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT)
    assert res.status == "present", res.reason
    assert abs(sc._parse_iso(json.loads(mp.read_text())["last_used_at"]) - time.time()) < 120, "the fetch stamped its own time"
    assert not list((hosts.run_cache / old_key.name).glob(".manifest.json.tmp")), "the temp file is gone"
    host = sc.SeedCache(hosts.run_cache, read_fn=read_fn, rewrite_fn=rewrite_fn, clean_check=lambda _c: None,
                        pick_port=lambda: 55124, clock=time.time)
    got = host.restore(sibling, new_run(tmp_path), floor=FLOOR)
    assert got.ok, got.reason
    assert mp.is_file(), "the present entry was not swept"


# --- 3. the fetch compares the key inputs with the tree's ----------------------------------------------------------------


def test_a_store_entry_of_another_seed_format_is_not_relayed_and_says_needs_bake(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    k = _publish_one(hosts, tmp_path)
    ssh.write_text("")
    res = st.fetch(hosts.store("nxtest@chas"), hosts.runner("me@run"), "8.0.0", platform=PLAT, tree=tree_of(k, seed_format=2))
    assert res.status == "needs-bake", res.reason
    assert res.line() == f"NEEDS BAKE: 8.0.0 {PLAT} (store holds SEED_FORMAT 1, tree has 2)"
    assert "cat " not in " ".join(ln for ln in ssh.read_text().splitlines() if ".tar.zst" in ln), "no byte was relayed"
    assert not hosts.run_cache.exists()


@pytest.mark.parametrize(
    ("over", "words"),
    [
        ({"python": "3.13"}, "store holds Python 3.12, tree has 3.13"),
        ({"prepare_template": "x --other"}, "the prepare command differs"),
        ({"collections": 7}, "store holds 5 collections, tree has 7"),
        ({"cache_schema": 99}, f"store holds cache schema {sc.SCHEMA}, tree has 99"),
    ],
)
def test_every_other_key_input_the_launcher_can_know_is_compared_too(hosts: Hosts, tmp_path: Path, over: dict, words: str) -> None:
    k = _publish_one(hosts, tmp_path)
    mp = hosts.shared / PLAT / f"{k.name}.manifest.json"
    man = json.loads(mp.read_text())
    man["cache_schema"] = sc.SCHEMA  # a record from this tree's publisher names it
    mp.write_text(json.dumps(man))
    res = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT, tree=tree_of(k, **over))
    assert res.status == "needs-bake" and words in res.reason, res.reason


def test_an_entry_whose_record_does_not_name_a_cache_schema_is_not_refused_for_it(hosts: Hosts, tmp_path: Path) -> None:
    """The first bakes were published before the record carried it; the restore still checks the entry's own schema."""
    k = _publish_one(hosts, tmp_path)
    man = json.loads((hosts.shared / PLAT / f"{k.name}.manifest.json").read_text())
    assert man["cache_schema"] == sc.SCHEMA or "cache_schema" not in man
    man.pop("cache_schema", None)
    (hosts.shared / PLAT / f"{k.name}.manifest.json").write_text(json.dumps(man))
    assert st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT, tree=tree_of(k, cache_schema=99)).status == "fetched"


def test_the_record_names_the_cache_schema_it_was_baked_under(hosts: Hosts, tmp_path: Path) -> None:
    k = _publish_one(hosts, tmp_path)
    man = json.loads((hosts.shared / PLAT / f"{k.name}.manifest.json").read_text())
    assert man["cache_schema"] == sc.SCHEMA


def test_the_entry_that_matches_the_tree_is_fetched_not_the_newest(hosts: Hosts, tmp_path: Path) -> None:
    k = _publish_one(hosts, tmp_path)
    newer = "8.0.0-real-" + "f" * 16
    d = hosts.shared / PLAT
    man = json.loads((d / f"{k.name}.manifest.json").read_text())
    man.update(name=newer, baked_at="2999-01-01T00:00:00Z")
    man["key_inputs"] = dict(man["key_inputs"], seed_format=2)
    (d / f"{newer}.manifest.json").write_text(json.dumps(man))
    res = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT, tree=tree_of(k))
    assert (res.status, res.name) == ("fetched", k.name), res.reason
    res = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT, tree=tree_of(k, seed_format=2))
    assert res.status in ("failed", "fetched") and res.name == newer, "the tree that wants format 2 gets that entry"


def test_the_tree_key_is_what_the_drivers_seed_plan_keys_on() -> None:
    ur = st._load_driver()
    tk = st.tree_key("8.0.0", "real")
    assert tk.seed_format == ur.seed_format.SEED_FORMAT and tk.cache_schema == ur.seed_cache.SCHEMA
    assert tk.python == "3.12" and tk.collections == ur.PCI_COLLECTIONS_DEFAULT
    assert tk.prepare_template == ur.prepare_template_for("8.0.0", ur.REAL_PREPARE_CMD, standin=False)
    pre = st.tree_key("7.76.0", "real")
    assert pre.prepare_template == ur.PRE_PCI_PREPARE_CMD != tk.prepare_template
    assert st.tree_key("8.0.0", "standin").prepare_template == ur.prepare_template_for("8.0.0", ur.STANDIN_PREPARE_CMD, standin=True)


def test_the_command_line_fetch_compares_the_tree_unless_told_not_to(
    hosts: Hosts, tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    k = _publish_one(hosts, tmp_path)
    args = ["fetch", "--from-version", "8.0.0", "--to", "local", "--from", "local", "--platform", PLAT,
            "--shared-root", str(hosts.shared), "--cache-root", str(hosts.run_cache)]
    assert st.main(args) == 0
    out = capsys.readouterr().out
    assert f"NEEDS BAKE: 8.0.0 {PLAT} (" in out, "the test key is not this tree's"
    assert not hosts.run_cache.exists()
    monkeypatch.setattr(st, "tree_key", lambda v, kind="real", driver=None: tree_of(k))
    assert st.main(args) == 0 and f"SEED FETCH: fetched {k.name}" in capsys.readouterr().out
    assert st.main([*args[:-2], "--cache-root", str(tmp_path / "other"), "--any-key"]) == 0
    assert (tmp_path / "other" / k.name / "manifest.json").is_file()


def test_a_launcher_that_cannot_read_the_trees_key_fetches_nothing_and_says_so(
    hosts: Hosts, tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _publish_one(hosts, tmp_path)

    def boom(*_a, **_k):
        raise RuntimeError("no driver")

    monkeypatch.setattr(st, "tree_key", boom)
    rc = st.main(["fetch", "--from-version", "8.0.0", "--to", "local", "--from", "local", "--platform", PLAT,
                  "--shared-root", str(hosts.shared), "--cache-root", str(hosts.run_cache)])
    assert rc == 0 and "SEED FETCH: failed 8.0.0: this tree's key cannot be read: RuntimeError: no driver" in capsys.readouterr().out
    assert not hosts.run_cache.exists()


# --- 7. cheap minors of the code review ----------------------------------------------------------------------------------


def _finalize_env(tmp_path: Path) -> tuple[Path, Path]:
    cache = tmp_path / "fcache"
    tmp = cache / ".tmp-fetch-e.abc"
    tmp.mkdir(parents=True)
    (tmp / "manifest.json").write_text('{"who": "new"}')
    return cache, tmp


def test_the_rename_into_place_never_clobbers_or_nests(tmp_path: Path) -> None:
    cache, tmp = _finalize_env(tmp_path)
    (cache / "e").mkdir()
    (cache / "e" / "manifest.json").write_text('{"who": "first"}')
    ep = st.Endpoint(None, cache_root=str(cache))
    ep.run(st._finalize_script(ep.cache(), tmp.name, "e"))
    assert json.loads((cache / "e" / "manifest.json").read_text()) == {"who": "first"}
    assert sorted(p.name for p in cache.iterdir()) == ["e"], "no temp, nothing nested in the entry"
    assert sorted(p.name for p in (cache / "e").iterdir()) == ["manifest.json"]


def test_a_fetch_that_loses_the_race_to_the_rename_does_not_leave_its_dir_inside_the_winners(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """mv of a directory onto an existing one moves it inside: another fetch put the entry there between the check and the mv."""
    cache, tmp = _finalize_env(tmp_path)
    bin_dir = tmp_path / "racebin"
    bin_dir.mkdir()
    real_mv = subprocess.run(["sh", "-c", "command -v mv"], capture_output=True, text=True, check=True).stdout.strip()
    shim = bin_dir / "mv"
    shim.write_text(f'#!/bin/sh\nmkdir -p "$2"; echo \'{{"who": "winner"}}\' > "$2/manifest.json"; exec {real_mv} "$@"\n')
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    ep = st.Endpoint(None, cache_root=str(cache))
    ep.run(st._finalize_script(ep.cache(), tmp.name, "e"))
    assert json.loads((cache / "e" / "manifest.json").read_text()) == {"who": "winner"}
    assert sorted(p.name for p in (cache / "e").iterdir()) == ["manifest.json"], "the loser's dir is not nested in the winner's"


def test_the_store_hosts_own_fetch_is_checked_against_the_manifest_like_a_relayed_one(hosts: Hosts, tmp_path: Path, ssh: Path) -> None:
    k = _publish_one(hosts, tmp_path)
    mp = hosts.shared / PLAT / f"{k.name}.manifest.json"
    man = json.loads(mp.read_text())
    man["tar_sha256"] = "0" * 64
    mp.write_text(json.dumps(man))
    res = st.fetch(hosts.store("nxtest@chas"), hosts.runner("nxtest@chas"), "8.0.0", platform=PLAT)
    assert res.status == "failed" and "the store's manifest says" in res.reason, res.reason
    assert not hosts.run_cache.exists() or list(hosts.run_cache.iterdir()) == []


def test_a_target_without_the_decompressor_is_refused_before_anything_is_relayed(
    hosts: Hosts, tmp_path: Path, ssh: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    k = _publish_one(hosts, tmp_path)
    nozstd = tmp_path / "nozstd"
    nozstd.mkdir()
    for tool in ("sh", "tar", "gzip", "cat", "mkdir", "mv", "rm", "find", "mktemp", "uname", "test", "wc", "cut", "sha256sum", "shasum", "head", "ls"):
        found = shutil.which(tool)
        if found:
            (nozstd / tool).symlink_to(found)
    ssh.write_text("")
    with monkeypatch.context() as m:
        m.setenv("PATH", f"{ssh.parent / 'bin'}{os.pathsep}{nozstd}")
        res = st.fetch(hosts.store("nxtest@chas"), hosts.runner("me@run"), "8.0.0", platform=PLAT)
    assert res.status == "failed" and "zstd" in res.reason and "republish" in res.reason, res.reason
    assert not any(".tar.zst" in ln and "cat " in ln for ln in ssh.read_text().splitlines()), "nothing was read from the store"
    assert not hosts.run_cache.exists()
    assert k.name


def test_a_tar_that_does_not_read_back_is_not_given_its_name(hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The relay hashes what the source sent; a store host that wrote less (a full disk, a dropped write) is found by reading it."""
    k, _ = baked(hosts, tmp_path)
    bin_dir = tmp_path / "shortcat"
    bin_dir.mkdir()
    real_cat = subprocess.run(["sh", "-c", "command -v cat"], capture_output=True, text=True, check=True).stdout.strip()
    shim = bin_dir / "cat"
    shim.write_text(f'#!/bin/sh\nif [ $# -eq 0 ]; then dd bs=200 count=1 2>/dev/null; exec {real_cat} > /dev/null; fi\nexec {real_cat} "$@"\n')
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    with monkeypatch.context() as m:
        m.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        res = st.publish(hosts.baker(), k.name, hosts.store())
    assert res.status == "failed" and "does not read back" in res.reason, res.reason
    assert not list((hosts.shared / PLAT).glob("*")) if (hosts.shared / PLAT).exists() else True, "no tar, no manifest, no temp"


def test_the_fetch_says_which_cache_it_filled(hosts: Hosts, tmp_path: Path) -> None:
    k = _publish_one(hosts, tmp_path)
    res = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT)
    assert res.cache_root == str(hosts.run_cache) and f"-> {hosts.run_cache}" in res.line()
    again = st.fetch(hosts.store(), hosts.runner(), "8.0.0", platform=PLAT)
    assert again.status == "present" and again.cache_root == str(hosts.run_cache) and f"-> {hosts.run_cache}" in again.line()
    assert k.name in res.line()


def test_a_consumer_that_failed_is_named_not_the_producer_it_broke(tmp_path: Path) -> None:
    """A full disk on the unpack side closes its stdin; the read side then dies of SIGPIPE, and used to be the one reported."""
    ep = st.Endpoint(None)
    with pytest.raises(st.StoreError) as e:
        st._relay(ep, "head -c 50000000 /dev/zero", ep, "echo no space left >&2; exit 3", 60.0)
    assert "no space left" in str(e.value) and "write side exited 3" in str(e.value), str(e.value)


def test_a_producer_that_failed_on_its_own_is_still_named(tmp_path: Path) -> None:
    ep = st.Endpoint(None)
    with pytest.raises(st.StoreError) as e:
        st._relay(ep, "echo cannot read the tar >&2; exit 4", ep, "cat > /dev/null", 60.0)
    assert "read side exited 4" in str(e.value) and "cannot read the tar" in str(e.value), str(e.value)


def test_a_sigterm_while_the_children_are_waited_for_still_kills_them(tmp_path: Path) -> None:
    """The producer closes its stdout and lingers, so the launcher is in the final waits, not the copy loop."""
    pidfile = tmp_path / "linger.pid"
    driver = tmp_path / "driver.py"
    driver.write_text(
        "import importlib.util, signal, sys\n"
        f"sys.path.insert(0, {str(STORE_PY.parent)!r})\n"
        f"spec = importlib.util.spec_from_file_location('seed_store', {str(STORE_PY)!r})\n"
        "m = importlib.util.module_from_spec(spec); sys.modules['seed_store'] = m; spec.loader.exec_module(m)\n"
        "signal.signal(signal.SIGTERM, lambda _s, _f: sys.exit(143))\n"
        "ep = m.Endpoint(None)\n"
        f"m._relay(ep, 'exec 1>&-; sleep 0.5; echo $$ > {pidfile}; exec sleep 60', ep, 'cat > /dev/null', 120.0)\n"
    )
    proc = subprocess.Popen([sys.executable, str(driver)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    child = 0
    try:
        settle(lambda: not (pidfile.is_file() and pidfile.read_text().strip()), 30.0, what="the lingering producer's pid file")
        child = int(pidfile.read_text())
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=30)
        settle(lambda: _alive(child), 10.0, what="the producer the relay started, which must not outlive it:")
    finally:
        if proc.poll() is None:
            proc.kill()
        if child:
            try:
                os.kill(child, signal.SIGKILL)
            except OSError:
                pass


def test_a_sigterm_while_the_relay_starts_its_children_still_kills_them(tmp_path: Path) -> None:
    """The TERM lands after the producer started and before the consumer did (the consumer's argv, which _relay builds
    between the two Popens, sends it once the producer has written its pid): the producer is still killed (CI run
    50032292656 caught the ssh outliving the fetch)."""
    pidfile = tmp_path / "early.pid"
    driver = tmp_path / "driver.py"
    driver.write_text(
        "import importlib.util, os, pathlib, signal, sys, threading, time\n"
        f"sys.path.insert(0, {str(STORE_PY.parent)!r})\n"
        f"spec = importlib.util.spec_from_file_location('seed_store', {str(STORE_PY)!r})\n"
        "m = importlib.util.module_from_spec(spec); sys.modules['seed_store'] = m; spec.loader.exec_module(m)\n"
        "signal.signal(signal.SIGTERM, m._on_term)\n"
        f"pid = pathlib.Path({str(pidfile)!r})\n"
        "class Late(m.Endpoint):\n"
        "    def argv(self, script):\n"
        "        end = time.monotonic() + 20\n"
        "        while not (pid.is_file() and pid.read_text().strip()) and time.monotonic() < end:\n"
        "            threading.Event().wait(0.01)\n"
        "        os.kill(os.getpid(), signal.SIGTERM)\n"
        "        return super().argv(script)\n"
        f"m._relay(m.Endpoint(None), 'echo $$ > {pidfile}; exec sleep 60', Late(None), 'cat > /dev/null', 120.0)\n"
    )
    proc = subprocess.Popen([sys.executable, str(driver)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    child = 0
    try:
        text, _ = proc.communicate(timeout=30)
        assert proc.returncode == 143, text
        child = int(pidfile.read_text())
        settle(lambda: _alive(child), 10.0, what="the producer the relay started, which must not outlive it:")
    finally:
        if proc.poll() is None:
            proc.kill()
        if child:
            try:
                os.kill(child, signal.SIGKILL)
            except OSError:
                pass


def test_a_sigterm_inside_the_producers_popen_is_held_so_the_producer_is_still_killed(tmp_path: Path) -> None:
    """The TERM lands inside Popen(), after the fork and before Popen returns, so no name holds the child yet: only the
    hold keeps the SystemExit from leaving Popen with the producer unreachable. This fails if the hold is removed."""
    pidfile = tmp_path / "inside.pid"
    driver = tmp_path / "driver.py"
    driver.write_text(
        "import importlib.util, os, pathlib, signal, subprocess, sys, threading, types\n"
        f"sys.path.insert(0, {str(STORE_PY.parent)!r})\n"
        f"spec = importlib.util.spec_from_file_location('seed_store', {str(STORE_PY)!r})\n"
        "m = importlib.util.module_from_spec(spec); sys.modules['seed_store'] = m; spec.loader.exec_module(m)\n"
        "signal.signal(signal.SIGTERM, m._on_term)\n"
        f"pid = pathlib.Path({str(pidfile)!r})\n"
        "fired = []\n"
        "class SignallingPopen(subprocess.Popen):\n"
        "    def __init__(self, *a, **k):\n"
        "        super().__init__(*a, **k)\n"
        "        if not fired:\n"
        "            fired.append(1)\n"
        "            done = threading.Event()\n"
        "            for _ in range(2000):\n"
        "                if pid.is_file() and pid.read_text().strip():\n"
        "                    break\n"
        "                done.wait(0.01)\n"
        "            os.kill(os.getpid(), signal.SIGTERM)\n"
        "            done.wait(0.05)  # the handler runs here, still inside Popen()\n"
        "ns = types.ModuleType('subprocess'); ns.__dict__.update(vars(subprocess)); ns.Popen = SignallingPopen\n"
        "m.subprocess = ns\n"
        "ep = m.Endpoint(None)\n"
        f"m._relay(ep, 'echo $$ > {pidfile}; exec sleep 60', ep, 'cat > /dev/null', 120.0)\n"
    )
    proc = subprocess.Popen([sys.executable, str(driver)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    child = 0
    try:
        text, _ = proc.communicate(timeout=30)
        assert proc.returncode == 143, text
        child = int(pidfile.read_text())
        settle(lambda: _alive(child), 10.0, what="the producer whose Popen the TERM interrupted, which must not outlive it:")
    finally:
        if proc.poll() is None:
            proc.kill()
        if child:
            try:
                os.kill(child, signal.SIGKILL)
            except OSError:
                pass


def test_a_term_is_held_only_while_the_children_start() -> None:
    assert not st._TermHold.depth and not st._TermHold.pending
    st._term_hold()
    st._term_hold()
    st._on_term(signal.SIGTERM, None)  # held: no SystemExit here
    st._term_release()  # the inner hold ends; the outer one still holds it
    with pytest.raises(SystemExit) as e:
        st._term_release()
    assert e.value.code == 143 and not st._TermHold.pending and not st._TermHold.depth
    with pytest.raises(SystemExit):
        st._on_term(signal.SIGTERM, None)  # outside a hold it exits at once, as before


def test_a_sigterm_after_the_children_started_but_before_the_copy_still_kills_them(tmp_path: Path) -> None:
    """The TERM lands in the timer's start, after both Popens and before the copy loop: both children are still killed."""
    pidfile = tmp_path / "late.pid"
    driver = tmp_path / "driver.py"
    driver.write_text(
        "import importlib.util, os, pathlib, signal, sys, threading, types\n"
        f"sys.path.insert(0, {str(STORE_PY.parent)!r})\n"
        f"spec = importlib.util.spec_from_file_location('seed_store', {str(STORE_PY)!r})\n"
        "m = importlib.util.module_from_spec(spec); sys.modules['seed_store'] = m; spec.loader.exec_module(m)\n"
        "signal.signal(signal.SIGTERM, m._on_term)\n"
        f"pid = pathlib.Path({str(pidfile)!r})\n"
        "class SignallingTimer(threading.Timer):\n"
        "    def start(self):\n"
        "        done = threading.Event()\n"
        "        for _ in range(2000):\n"
        "            if pid.is_file() and pid.read_text().strip():\n"
        "                break\n"
        "            done.wait(0.01)\n"
        "        os.kill(os.getpid(), signal.SIGTERM)\n"
        "        super().start()\n"
        "m.threading = types.SimpleNamespace(Event=threading.Event, Timer=SignallingTimer)\n"
        "ep = m.Endpoint(None)\n"
        f"m._relay(ep, 'echo $$ > {pidfile}; exec sleep 60', ep, 'cat > /dev/null', 120.0)\n"
    )
    proc = subprocess.Popen([sys.executable, str(driver)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    child = 0
    try:
        text, _ = proc.communicate(timeout=30)
        assert proc.returncode == 143, text
        child = int(pidfile.read_text())
        settle(lambda: _alive(child), 10.0, what="the producer the relay started, which must not outlive it:")
    finally:
        if proc.poll() is None:
            proc.kill()
        if child:
            try:
                os.kill(child, signal.SIGKILL)
            except OSError:
                pass


def test_the_listing_drains_what_tar_leaves_after_its_end_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tar followed by padding the decompressor still has to write: tar stops at its end marker, the decompressor dies of a
    broken pipe, and the read-back called a good tar bad. The drain is what keeps it good."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "f").write_text("x")
    tar = tmp_path / "padded.tar"
    subprocess.run(["tar", "-C", str(src), "-cf", str(tar), "."], check=True)
    with tar.open("ab") as fh:
        fh.write(b"\0" * (60 * 1024 * 1024))  # well past the pipe buffer and tar's read-ahead
    gz = tmp_path / "padded.tar.gz"
    subprocess.run(f"gzip -1 -c {tar} > {gz}", shell=True, check=True)
    ep = st.Endpoint(None)
    script = st._tar_listing(st.CODECS["gzip"][2], str(gz)) + "; exit 0"
    ep.run(script)  # the real thing reads back
    monkeypatch.setattr(st, "_TAR_DRAINED", "tar %s")  # the same listing without the drain
    with pytest.raises(st.StoreError):
        ep.run(st._tar_listing(st.CODECS["gzip"][2], str(gz)) + "; exit 0")


def test_the_default_cache_root_is_resolved_on_the_host(hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _publish_one(hosts, tmp_path)
    monkeypatch.setenv(st.CACHE_ENV, str(tmp_path / "from-env"))
    res = st.fetch(hosts.store(), st.Endpoint(None), "8.0.0", platform=PLAT)
    assert res.status == "fetched" and res.cache_root == str(tmp_path / "from-env")


def test_the_ssh_options_keep_a_dead_relay_from_hanging() -> None:
    assert "ServerAliveInterval=30" in st.SSH_OPTIONS and "ServerAliveCountMax=4" in st.SSH_OPTIONS
    assert "ServerAliveInterval=30" in st.Endpoint("me@run").argv("x")


def test_a_sigterm_stops_a_fetch_and_the_ssh_it_started(hosts: Hosts, tmp_path: Path) -> None:
    """The parallel script's INT trap TERMs the fetch by its pid; the fetch must take its ssh children with it."""
    k = _publish_one(hosts, tmp_path)
    bin_dir = tmp_path / "slowbin"
    bin_dir.mkdir()
    pidfile = tmp_path / "ssh.pid"
    ssh_shim = bin_dir / "ssh"
    ssh_shim.write_text(
        '#!/bin/sh\ncase "$*" in *.tar.zst*) echo $$ > "$SLOW_PIDFILE"; exec sleep 120 ;; esac\n'
        'while [ $# -gt 0 ]; do case "$1" in -o) shift 2 ;; -*) shift ;; *) break ;; esac; done\nshift\nexec sh -c "$*"\n'
    )
    ssh_shim.chmod(ssh_shim.stat().st_mode | stat.S_IXUSR)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "SLOW_PIDFILE": str(pidfile)}
    proc = subprocess.Popen(
        [sys.executable, str(STORE_PY), "fetch", "--from-version", "8.0.0", "--from", "x@chas", "--to", "y@run",
         "--platform", PLAT, "--any-key", "--shared-root", str(hosts.shared), "--cache-root", str(hosts.run_cache)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
    )
    child = 0
    try:
        settle(lambda: not (pidfile.is_file() and pidfile.read_text().strip()), 30.0, what="the fake ssh's pid file")
        child = int(pidfile.read_text())
        os.kill(proc.pid, signal.SIGTERM)
        proc.communicate(timeout=30)
        settle(lambda: _alive(child), 10.0, what="the ssh the fetch started, which must not outlive it:")
    finally:
        if proc.poll() is None:
            proc.kill()
        if child:
            try:
                os.kill(child, signal.SIGKILL)
            except OSError:
                pass
    assert proc.returncode != 0 and k.name


# --- 5. an empty store and a first use -----------------------------------------------------------------------------------


def _store_host_env(monkeypatch: pytest.MonkeyPatch, hosts: Hosts, tmp_path: Path, *, store_host: bool) -> Path:
    xdg = tmp_path / "xdg"
    monkeypatch.setenv(st.CACHE_ENV, str(hosts.baker_cache))
    monkeypatch.delenv(st.SHARED_ENV, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(xdg))
    monkeypatch.setenv(st.STORE_HOST_ENV, socket.gethostname().split(".")[0] if store_host else "no-such-host")
    return xdg / "lab-remote" / "upgrade-rehearsal-seeds-shared"


def test_on_the_store_host_a_full_seed_creates_the_store_and_publishes(hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    k, _ = baked(hosts, tmp_path)
    root = _store_host_env(monkeypatch, hosts, tmp_path, store_host=True)
    assert not root.exists()
    res = st.publish_after_save(hosts.baker_cache, k.name, lambda _m: None)
    assert res is not None and res.status == "published", res and res.reason
    assert (root / PLAT / f"{k.name}.manifest.json").is_file()


def test_off_the_store_host_a_full_seed_says_why_it_did_not_publish(hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    k, _ = baked(hosts, tmp_path)
    root = _store_host_env(monkeypatch, hosts, tmp_path, store_host=False)
    res = st.publish_after_save(hosts.baker_cache, k.name, lambda _m: None)
    assert res is not None and res.status == "skipped"
    assert "no shared store on this host" in res.reason and "seed_store.py publish" in res.reason
    assert not root.exists()


def test_a_full_seed_never_replaces_another_keys_entry_in_the_store(hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run's seed (a bumped SEED_FORMAT on one host, or an old tree) must not evict what a deliberate bake put there."""
    held = _publish_one(hosts, tmp_path)
    other, _ = baked(hosts, tmp_path, seed_format=2)
    monkeypatch.setenv(st.CACHE_ENV, str(hosts.baker_cache))
    monkeypatch.setenv(st.SHARED_ENV, str(hosts.shared))
    res = st.publish_after_save(hosts.baker_cache, other.name, lambda _m: None)
    assert res is not None and res.status == "skipped" and held.name in res.reason and "bake" in res.reason, res and res.reason
    assert manifests(hosts) == [f"{held.name}.manifest.json"]
    assert (hosts.shared / PLAT / f"{held.name}.tar.zst").is_file()
    again_cache = sc.SeedCache(hosts.baker_cache, read_fn=read_fn, rewrite_fn=rewrite_fn, clean_check=lambda _c: None,
                               pick_port=lambda: 55123, clock=Clock())
    assert again_cache.save(key(platform=PLAT), make_run(tmp_path, "seed-again"), floor=FLOOR).saved  # the held key again
    again = st.publish_after_save(hosts.baker_cache, held.name, lambda _m: None)
    assert again is not None and again.status == "exists"


def test_a_full_seed_publishes_into_a_store_that_holds_no_entry_of_the_start(hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _publish_one(hosts, tmp_path)
    sibling, _ = baked(hosts, tmp_path, from_version="7.99.0")
    monkeypatch.setenv(st.CACHE_ENV, str(hosts.baker_cache))
    monkeypatch.setenv(st.SHARED_ENV, str(hosts.shared))
    res = st.publish_after_save(hosts.baker_cache, sibling.name, lambda _m: None)
    assert res is not None and res.status == "published", res and res.reason
    assert len(manifests(hosts)) == 2


# --- 3. bake several starts in one command --------------------------------------------------------------------------------


def _fake_bake(monkeypatch: pytest.MonkeyPatch, outcomes: dict) -> list[tuple]:
    calls: list[tuple] = []

    def fake(from_version, **kw):
        calls.append((from_version, kw.get("work")))
        return outcomes[from_version]

    monkeypatch.setattr(st, "bake", fake)
    return calls


def _baked(ok: bool, status: str | None, name: str = "n") -> object:
    pub = st.Published(status, name) if status else None
    return st.Baked(ok, "boom" if not ok else "", name, 86000 if ok else None, pub)


def test_bake_takes_several_starts_and_bakes_each_in_its_own_work_dir(monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path) -> None:
    calls = _fake_bake(monkeypatch, {v: _baked(True, "published", f"{v}-real-x") for v in ("7.76.0", "7.99.0", "8.9.0")})
    rc = st.main(["bake", "--from-version", "7.76.0,7.99.0,7.76.0+engine-first,8.9.0", "--work", str(tmp_path / "w")])
    out = capsys.readouterr().out
    assert rc == 0 and [c[0] for c in calls] == ["7.76.0", "7.99.0", "8.9.0"], "a start named twice is baked once"
    assert [c[1] for c in calls] == [tmp_path / "w" / v for v in ("7.76.0", "7.99.0", "8.9.0")]
    assert out.count("SEED BAKE: PUBLISHED") == 3


@pytest.mark.parametrize(
    ("outcomes", "rc"),
    [
        ({"a": _baked(True, "published"), "b": _baked(True, None)}, 3),
        ({"a": _baked(False, None), "b": _baked(True, "published")}, 1),
        ({"a": _baked(True, None), "b": _baked(False, None)}, 1),
    ],
)
def test_bake_of_several_starts_exits_with_the_worst_and_goes_on_past_a_failure(
    monkeypatch: pytest.MonkeyPatch, capsys, outcomes: dict, rc: int
) -> None:
    calls = _fake_bake(monkeypatch, outcomes)
    assert st.main(["bake", "--from-version", "a,b"]) == rc
    assert [c[0] for c in calls] == ["a", "b"], "the second start is baked whatever the first did"
