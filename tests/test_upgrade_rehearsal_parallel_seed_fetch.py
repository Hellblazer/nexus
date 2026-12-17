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

import os
import stat
from pathlib import Path

import pytest

from tests.test_upgrade_rehearsal_parallel_script import (  # noqa: F401  (lab is a fixture)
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
    k, _ = baked(hosts, tmp_path, from_version=START, platform=sc.platform_tag())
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
    assert out.count("SEED FETCH:") == len({n.split("+")[0] for n in names}), "a start and its +engine-first variant are one fetch"
    assert (Path(__file__).resolve().parent.parent / pool["out"] / "part-1.fetch").is_file()


def test_a_host_with_no_known_ssh_destination_is_told_so_and_the_run_goes_on(pool: dict) -> None:
    _host(pool, "chas", rc=2)
    _host(pool, "qwent", rc=2)
    cp = _script(pool)
    assert cp.returncode == 0, cp.stdout
    assert "part 2 (qwent): no ssh destination for the seed fetch (--seed-dest qwent=user@host)" in cp.stdout
    assert "part 1 (chas) SEED FETCH" in cp.stdout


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
