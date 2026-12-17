# SPDX-License-Identifier: AGPL-3.0-or-later
"""The seed fetch of the parallel 6e script (nexus-zzbtl): before any part is dispatched, every host's cache gets the shared
store's baked entries for every start (a part may move to another host), relayed by the launcher.

The ``lab-remote`` of ``tests/test_upgrade_rehearsal_parallel_script.py`` and a fake ``ssh`` (which runs the command on this
machine and refuses a destination named ``dead@*``) stand in for the pool; the cache and the store are directories named by
the environment the real hosts read. Pinned: the entry arrives in the host's cache before the part starts, a host with no
known ssh destination is told so and seeds, a fetch that fails changes nothing about the gate, the switch turns it off, and
the dry run and ``commands.txt`` carry the command.
"""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import time
from pathlib import Path

import pytest

from tests._settle import settle
from tests.test_upgrade_rehearsal_parallel_script import (  # noqa: F401  (lab is a fixture)
    PLAN_ARGS,
    _all,
    _last,
    _script,
    lab,
)
from tests.test_upgrade_rehearsal_seed_store import (  # noqa: F401  (hosts is a fixture)
    FAKE_SSH,
    Hosts,
    baked,
    hosts,
    sc,
    st,
)



def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


START = "7.99.0"  # a start whose entry the store holds: planned on chas, so relayed to chas and qwent and not to hellmini


@pytest.fixture
def pool(lab: dict, hosts: Hosts, tmp_path: Path) -> dict:
    """The fake lab with a store holding START, a fake ssh, and the environment the 'hosts' read their roots from."""
    bin_dir = Path(lab["env"]["PATH"].split(os.pathsep)[0])
    fake = bin_dir / "ssh"
    # Each destination gets its own seed cache and install root, as each real host has: the per-host fetches run
    # concurrently, and with one shared cache the second host to arrive would find the first one's entry and not report a
    # fetch. chas keeps the fixture's paths, which the tests read.
    inst = "NEXUS_UPGRADE_REHEARSAL_INSTALL_CACHE"
    per_host = (f'case "$dest" in *@chas) ;; *) export {st.CACHE_ENV}="{hosts.run_cache}-${{dest#*@}}"; '
                f'[ -z "${{{inst}:-}}" ] || export {inst}="${{{inst}}}-${{dest#*@}}" ;; esac\n')
    assert FAKE_SSH.count('exec sh -c "$*"\n') == 1
    fake.write_text(FAKE_SSH.replace('exec sh -c "$*"\n', per_host + 'exec sh -c "$*"\n'))
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "ssh.log"
    log.write_text("")
    env = {
        **lab["env"], "NEXUS_UPGRADE_REHEARSAL_SEED_FETCH": "1", "FAKE_SSH_LOG": str(log),
        st.CACHE_ENV: str(hosts.run_cache), st.SHARED_ENV: str(hosts.shared),
    }
    lab["env"] = env
    tk = st.tree_key(START, "real")  # an entry of this tree's key, as a bake from this tree makes
    k, _ = baked(hosts, tmp_path, from_version=START, platform=sc.platform_tag(), seed_format=tk.seed_format, python=tk.python,
                 prepare_template=tk.prepare_template, collections=tk.collections)
    assert st.publish(hosts.baker(), k.name, hosts.store()).status == "published"
    return {**lab, "key": k, "hosts": hosts, "ssh_log": log}


def test_the_entry_is_in_the_hosts_cache_before_any_part_starts(pool: dict) -> None:
    _all(pool)
    cp = _script(pool)
    assert cp.returncode == 0, cp.stdout + cp.stderr
    k, h = pool["key"], pool["hosts"]
    assert (h.run_cache / k.name / "manifest.json").is_file()
    out = cp.stdout
    assert f"host chas SEED FETCH: fetched {k.name}" in out
    assert out.index("SEED FETCH: fetched") < out.index("part 1 on ")
    fetched = [ln for ln in out.splitlines() if ln.startswith("host chas SEED FETCH: fetched")]
    assert len(fetched) == 1, "the store holds one start's entry, and a start and its +engine-first variant are one fetch"
    assert f"-> {pool['hosts'].run_cache}" in fetched[0], "the line names the cache it filled"
    assert "host qwent SEED FETCH: fetched" in out, "a Linux start planned on chas is relayed to qwent: a part can move there"
    assert "host hellmini SEED FETCH: fetched" not in out, "and never to hellmini, which lab-remote does not move a part to"


def test_each_host_is_fetched_only_the_starts_it_can_run(pool: dict) -> None:
    _all(pool)
    cp = _script(pool)
    assert cp.returncode == 0, cp.stdout
    log = pool["ssh_log"].read_text()
    out_dir = pool["repo"] / pool["out"]
    assert all((out_dir / f"fetch-{h}.log").is_file() for h in ("chas", "qwent"))
    assert not (out_dir / "fetch-hellmini.log").exists(), "no start is planned on hellmini"
    commands = (out_dir / "commands.txt").read_text().splitlines()
    got = {ln.split()[2].rstrip(":"): ln.split("--from-version ")[1].split()[0] for ln in commands if ln.startswith("seed fetch ")}
    assert got == {"chas": "8.7.1,7.99.0,8.2.0", "qwent": "8.7.1,7.99.0,8.2.0"}, log


def test_a_start_with_no_store_entry_for_its_planned_host_is_a_bake_line_and_a_relay_is_quiet(pool: dict) -> None:
    """The store holds 7.99.0 only: every other start planned on a host is a bake line; a relay to a host that does not run it stays quiet."""
    _all(pool)
    cp = _script(pool)
    plat = sc.platform_tag()
    block = cp.stdout[cp.stdout.index("SEEDS NEED A BAKE"):cp.stdout.index("part 1 on ")]
    for host, start in (("chas", "8.2.0"), ("qwent", "8.7.1")):
        assert f"host {host}: NEEDS BAKE: {start} {plat} (the shared store holds no entry for it)" in block, block
    assert "host qwent: NEEDS BAKE: 8.2.0" not in block and "host qwent SEED FETCH: none 8.2.0" not in cp.stdout, "8.2.0 is not planned on qwent"
    assert "bake --from-version " in block and "8.7.1" in block


def test_a_host_with_no_known_ssh_destination_is_told_so_and_the_run_goes_on(pool: dict) -> None:
    _all(pool)
    cp = _script(pool, "--seed-dest", "chas=nxtest@chas")
    assert cp.returncode == 0, cp.stdout
    assert "host qwent: no ssh destination for the seed fetch (--seed-dest qwent=user@host)" in cp.stdout
    assert "host hellmini" not in cp.stdout, "no start is planned on hellmini, so it needs no destination"
    assert "host chas SEED FETCH" in cp.stdout


def test_qwent_has_a_default_seed_destination_which_is_lab_remotes_own_ssh_for_it(pool: dict) -> None:
    """The default run fetches for every host: qwent's destination is the alias lab-remote itself uses."""
    _all(pool)
    cp = _script(pool)
    assert cp.returncode == 0, cp.stdout
    assert "no ssh destination" not in cp.stdout and "host qwent SEED FETCH" in cp.stdout
    log = pool["ssh_log"].read_text()
    assert "nxtest@qwent-test" in log and "hhildebrand@hellmini" not in log, "hellmini has no start planned on it"
    lab_remote = subprocess.run(["sh", "-c", "command -v lab-remote"], capture_output=True, text=True,
                                env={**os.environ, "PATH": os.environ["PATH"].replace(str(pool["bin"]) + os.pathsep, "")}).stdout.strip()
    if lab_remote:  # where lab-remote is installed, its own table must still say the same
        assert 'nxtest@qwent-test' in Path(lab_remote).read_text(), "lab-remote's ssh for qwent changed: update --seed-dest"


def test_a_seed_dest_names_the_host_and_is_the_ssh_destination_used(pool: dict) -> None:
    _all(pool)
    cp = _script(pool, "--seed-dest", "chas=me@chas,qwent=me@qwent,hellmini=me@hellmini")
    assert cp.returncode == 0 and "no ssh destination" not in cp.stdout
    log = pool["ssh_log"].read_text()
    assert "me@chas" in log and "me@qwent" in log and "nxtest@chas" in log, "the store is read from the --seed-store host"


def test_a_fetch_that_fails_is_said_and_changes_nothing_about_the_gate(pool: dict) -> None:
    _all(pool)
    cp = _script(pool, "--seed-dest", "chas=dead@chas")
    assert cp.returncode == 0 and _last(cp).startswith("UPGRADE REHEARSAL GATE: PASSED"), cp.stdout
    assert "SEED FETCH: failed" in cp.stdout and "255" in cp.stdout


def test_the_store_host_being_down_is_a_failed_fetch_not_a_failed_gate(pool: dict) -> None:
    _all(pool)
    cp = _script(pool, "--seed-store", "dead@chas")
    assert cp.returncode == 0 and "SEED FETCH: failed" in cp.stdout


@pytest.mark.parametrize("how", ["flag", "env"])
def test_the_fetch_can_be_turned_off(pool: dict, how: str) -> None:
    _all(pool)
    if how == "env":
        pool["env"]["NEXUS_UPGRADE_REHEARSAL_SEED_FETCH"] = "0"
    cp = _script(pool, *(["--no-seed-fetch"] if how == "flag" else []))
    assert cp.returncode == 0 and "SEED FETCH" not in cp.stdout
    assert pool["ssh_log"].read_text() == "" and not pool["hosts"].run_cache.exists()


def test_the_dry_run_and_commands_txt_carry_the_fetch_command(pool: dict) -> None:
    cp = _script(pool, "--dry-run")
    line = next(ln for ln in cp.stdout.splitlines() if "upgrade_rehearsal_seed_store.py fetch" in ln)
    assert line.startswith("DRY RUN: ") and "--from nxtest@chas --to nxtest@chas" in line and "--from-version " in line
    assert cp.stdout.index("seed_store.py fetch") < cp.stdout.index("DRY RUN: lab-remote")
    assert not pool["hosts"].run_cache.exists() and pool["ssh_log"].read_text() == ""
    _all(pool)
    _script(pool)
    commands = (pool["repo"] / pool["out"] / "commands.txt").read_text()
    assert "seed fetch chas: " in commands and "upgrade_rehearsal_seed_store.py fetch" in commands


def test_a_store_entry_of_another_key_is_listed_in_one_block_before_dispatch_and_not_relayed(pool: dict) -> None:
    """The store holds the start at another SEED_FORMAT: nothing is relayed, and the run is told in one block, with the rebake."""
    k, h = pool["key"], pool["hosts"]
    mp = h.shared / sc.platform_tag() / f"{k.name}.manifest.json"
    man = json.loads(mp.read_text())
    man["key_inputs"]["seed_format"] = 0
    mp.write_text(json.dumps(man))
    _all(pool)
    pool["ssh_log"].write_text("")
    cp = _script(pool)
    assert cp.returncode == 0 and _last(cp).startswith("UPGRADE REHEARSAL GATE: PASSED"), cp.stdout
    out = cp.stdout
    assert out.count("SEEDS NEED A BAKE") == 1 and not h.run_cache.exists(), "nothing was relayed"
    block = out[out.index("SEEDS NEED A BAKE"):out.index("part 1 on ")]
    assert f"host chas: NEEDS BAKE: {START} {sc.platform_tag()} (store holds SEED_FORMAT 0, tree has " in block
    rebake = next(ln for ln in block.splitlines() if "bake --from-version " in ln)
    assert START in rebake.split("bake --from-version ")[1].split(",") and "upgrade-rehearsal.sh" in block
    assert "SEED FETCH: fetched" not in out
    assert "cat " not in " ".join(ln for ln in pool["ssh_log"].read_text().splitlines() if ".tar.zst" in ln)


def test_an_interrupt_while_a_fetch_runs_stops_the_fetch_and_its_ssh(pool: dict, tmp_path: Path) -> None:
    bin_dir = Path(pool["env"]["PATH"].split(os.pathsep)[0])
    pidfile = tmp_path / "slow.pid"
    fake = bin_dir / "ssh"
    fake.write_text('#!/bin/sh\ncase "$*" in *.tar.zst*) echo $$ > "$SLOW_PIDFILE"; exec sleep 120 ;; esac\n' + FAKE_SSH.split("\n", 1)[1])
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    env = {**pool["env"], "SLOW_PIDFILE": str(pidfile)}
    proc = subprocess.Popen(["bash", str(pool["script"]), *PLAN_ARGS, "--out", pool["out"]], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, env=env)
    child = 0
    try:
        settle(lambda: not (pidfile.is_file() and pidfile.read_text().strip()), 60.0, what="the fake ssh's pid file")
        child = int(pidfile.read_text())
        proc.send_signal(signal.SIGTERM)  # the script traps TERM as it does INT, and a backgrounded pytest has SIGINT ignored
        text, _ = proc.communicate(timeout=60)
        settle(lambda: _alive(child), 15.0, what="the ssh of the interrupted fetch, which must not outlive the script:")
    finally:
        if proc.poll() is None:
            proc.kill()
        if child:
            try:
                os.kill(child, signal.SIGKILL)
            except OSError:
                pass
    assert proc.returncode == 2 and text.strip().splitlines()[-1].endswith("NOT RUN: interrupted"), text
