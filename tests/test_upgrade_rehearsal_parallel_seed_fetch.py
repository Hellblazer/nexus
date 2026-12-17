# SPDX-License-Identifier: AGPL-3.0-or-later
"""The seed fetch of the parallel 6e script (nexus-zzbtl): before any part is dispatched, each host's cache gets the shared
store's baked entries for its starts, relayed by the launcher.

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

from tests.test_upgrade_rehearsal_parallel_script import (  # noqa: F401  (lab is a fixture)
    PLAN_ARGS,
    SCRIPT,
    _host,
    _hosts_parts,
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

START = _hosts_parts()["chas"][0].split("+")[0]  # a start the chas part runs


@pytest.fixture
def pool(lab: dict, hosts: Hosts, tmp_path: Path) -> dict:
    """The fake lab with a store holding START, a fake ssh, and the environment the 'hosts' read their roots from."""
    bin_dir = Path(lab["env"]["PATH"].split(os.pathsep)[0])
    fake = bin_dir / "ssh"
    fake.write_text(FAKE_SSH)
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


def test_the_entry_is_in_the_hosts_cache_before_its_part_starts(pool: dict) -> None:
    _host(pool, "chas", rc=2)
    _host(pool, "qwent", rc=2)
    cp = _script(pool)
    assert cp.returncode == 0, cp.stdout + cp.stderr
    k, h = pool["key"], pool["hosts"]
    assert (h.run_cache / k.name / "manifest.json").is_file()
    out = cp.stdout
    assert f"part 1 (chas) SEED FETCH: fetched {k.name}" in out
    assert out.index("SEED FETCH: fetched") < out.index("part 1 on chas")
    names = [ln.split()[-1] for ln in out.splitlines() if "part 1 on chas" in ln][0].split(",")
    part1 = [ln for ln in out.splitlines() if ln.startswith("part 1 (chas) SEED FETCH:")]
    assert len(part1) == len({n.split("+")[0] for n in names}), "a start and its +engine-first variant are one fetch"
    assert f"-> {pool['hosts'].run_cache}" in part1[0], "the line names the cache it filled"
    assert (Path(__file__).resolve().parent.parent / pool["out"] / "part-1.fetch").is_file()


def test_a_host_with_no_known_ssh_destination_is_told_so_and_the_run_goes_on(pool: dict) -> None:
    _host(pool, "chas", rc=2)
    _host(pool, "qwent", rc=2)
    cp = _script(pool, "--seed-dest", "chas=nxtest@chas")
    assert cp.returncode == 0, cp.stdout
    assert "part 2 (qwent): no ssh destination for the seed fetch (--seed-dest qwent=user@host)" in cp.stdout
    assert "part 1 (chas) SEED FETCH" in cp.stdout


def test_qwent_has_a_default_seed_destination_which_is_lab_remotes_own_ssh_for_it(pool: dict) -> None:
    """The default --hosts chas,qwent run fetches for both: qwent's destination is the alias lab-remote itself uses."""
    _host(pool, "chas", rc=2)
    _host(pool, "qwent", rc=2)
    cp = _script(pool)
    assert cp.returncode == 0, cp.stdout
    assert "no ssh destination" not in cp.stdout and "part 2 (qwent) SEED FETCH" in cp.stdout
    assert "nxtest@qwent-test" in pool["ssh_log"].read_text()
    lab_remote = subprocess.run(["sh", "-c", "command -v lab-remote"], capture_output=True, text=True).stdout.strip()
    if lab_remote:  # where lab-remote is installed, its own table must still say the same
        assert 'nxtest@qwent-test' in Path(lab_remote).read_text(), "lab-remote's ssh for qwent changed: update --seed-dest"


def test_a_seed_dest_names_the_host_and_is_the_ssh_destination_used(pool: dict) -> None:
    _host(pool, "chas", rc=2)
    _host(pool, "qwent", rc=2)
    cp = _script(pool, "--seed-dest", "chas=me@chas,qwent=me@qwent")
    assert cp.returncode == 0 and "no ssh destination" not in cp.stdout
    log = pool["ssh_log"].read_text()
    assert "me@chas" in log and "me@qwent" in log and "nxtest@chas" in log, "the store is read from the --seed-store host"


def test_a_fetch_that_fails_is_said_and_changes_nothing_about_the_gate(pool: dict) -> None:
    _host(pool, "chas", rc=2)
    _host(pool, "qwent", rc=2)
    cp = _script(pool, "--seed-dest", "chas=dead@chas")
    assert cp.returncode == 0 and _last(cp).startswith("UPGRADE REHEARSAL GATE: PASSED"), cp.stdout
    assert "SEED FETCH: failed" in cp.stdout and "255" in cp.stdout


def test_the_store_host_being_down_is_a_failed_fetch_not_a_failed_gate(pool: dict) -> None:
    _host(pool, "chas", rc=2)
    _host(pool, "qwent", rc=2)
    cp = _script(pool, "--seed-store", "dead@chas")
    assert cp.returncode == 0 and "SEED FETCH: failed" in cp.stdout


@pytest.mark.parametrize("how", ["flag", "env"])
def test_the_fetch_can_be_turned_off(pool: dict, how: str) -> None:
    _host(pool, "chas", rc=2)
    _host(pool, "qwent", rc=2)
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
    _host(pool, "chas", rc=2)
    _host(pool, "qwent", rc=2)
    _script(pool)
    commands = (Path(__file__).resolve().parent.parent / pool["out"] / "commands.txt").read_text()
    assert "seed fetch 1: " in commands and "upgrade_rehearsal_seed_store.py fetch" in commands


def test_a_store_entry_of_another_key_is_listed_in_one_block_before_dispatch_and_not_relayed(pool: dict) -> None:
    """The store holds the start at another SEED_FORMAT: nothing is relayed, and the run is told in one block, with the rebake."""
    k, h = pool["key"], pool["hosts"]
    mp = h.shared / sc.platform_tag() / f"{k.name}.manifest.json"
    man = json.loads(mp.read_text())
    man["key_inputs"]["seed_format"] = 0
    mp.write_text(json.dumps(man))
    _host(pool, "chas", rc=2)
    _host(pool, "qwent", rc=2)
    pool["ssh_log"].write_text("")
    cp = _script(pool)
    assert cp.returncode == 0 and _last(cp).startswith("UPGRADE REHEARSAL GATE: PASSED"), cp.stdout
    out = cp.stdout
    assert out.count("SEEDS NEED A BAKE") == 1 and not h.run_cache.exists(), "nothing was relayed"
    block = out[out.index("SEEDS NEED A BAKE"):out.index("part 1 on chas")]
    assert f"part 1 (chas): NEEDS BAKE: {START} {sc.platform_tag()} (store holds SEED_FORMAT 0, tree has " in block
    assert "bake --from-version " + START in block and "upgrade-rehearsal.sh" in block
    assert "SEED FETCH: fetched" not in out
    assert "cat " not in " ".join(ln for ln in pool["ssh_log"].read_text().splitlines() if ".tar.zst" in ln)


def test_an_interrupt_while_a_fetch_runs_stops_the_fetch_and_its_ssh(pool: dict, tmp_path: Path) -> None:
    bin_dir = Path(pool["env"]["PATH"].split(os.pathsep)[0])
    pidfile = tmp_path / "slow.pid"
    fake = bin_dir / "ssh"
    fake.write_text('#!/bin/sh\ncase "$*" in *.tar.zst*) echo $$ > "$SLOW_PIDFILE"; exec sleep 120 ;; esac\n' + FAKE_SSH.split("\n", 1)[1])
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    env = {**pool["env"], "SLOW_PIDFILE": str(pidfile)}
    proc = subprocess.Popen(["bash", str(SCRIPT), *PLAN_ARGS, "--out", pool["out"]], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, env=env)
    child = 0
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not (pidfile.is_file() and pidfile.read_text().strip()):
            time.sleep(0.2)
        child = int(pidfile.read_text())
        proc.send_signal(signal.SIGTERM)  # the script traps TERM as it does INT, and a backgrounded pytest has SIGINT ignored
        text, _ = proc.communicate(timeout=60)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                os.kill(child, 0)
            except OSError:
                break
            time.sleep(0.2)
        else:
            pytest.fail("the ssh of the interrupted fetch outlived the script")
    finally:
        if proc.poll() is None:
            proc.kill()
        if child:
            try:
                os.kill(child, signal.SIGKILL)
            except OSError:
                pass
    assert proc.returncode == 2 and text.strip().splitlines()[-1].endswith("NOT RUN: interrupted"), text
