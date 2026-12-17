# SPDX-License-Identifier: AGPL-3.0-or-later
"""The install-cache fetch of the parallel 6e script (nexus-zzbtl): the same fetch command that relays each host's seeds also
relays the baked install cache of each start into the host's install root, before any part is dispatched.

Same fake lab and fake ``ssh`` as ``tests/test_upgrade_rehearsal_parallel_seed_fetch.py``. Pinned: the entry is in the host's
install root before its part starts and the part's fetch file says so; a start the store holds no install cache for is listed
once, with the ``bake --install-only`` command, and changes nothing about the gate; the fetch can be turned off with the seeds.
"""

from __future__ import annotations

import os
from pathlib import Path

from tests.test_upgrade_rehearsal_install_cache import entry_dir
from tests.test_upgrade_rehearsal_parallel_script import _host, _last, _script, lab  # noqa: F401  (lab is a fixture)
from tests.test_upgrade_rehearsal_parallel_seed_fetch import START, pool  # noqa: F401  (pool is a fixture)
from tests.test_upgrade_rehearsal_seed_store import hosts, sc, st  # noqa: F401  (hosts is a fixture)


def _with_install(pool: dict, tmp_path: Path) -> tuple[str, Path]:
    """The pool's store gets START's install entry; the 'run hosts' read their install root from the environment."""
    h = pool["hosts"]
    run_installs = tmp_path / "runner" / "installs"
    pool["env"]["NEXUS_UPGRADE_REHEARSAL_INSTALL_CACHE"] = str(run_installs)
    baker = tmp_path / "baker" / "installs"
    name = entry_dir(baker, START, sc.platform_tag(), st.install_tree().python, uv_version="unknown").name
    res = st.publish(st.Endpoint(None, install_root=str(baker)), name, h.store(), area="install")
    assert res.status == "published", res.reason
    return name, run_installs


def test_the_install_cache_is_in_the_hosts_install_root_before_its_part_starts(pool: dict, tmp_path: Path) -> None:
    name, run_installs = _with_install(pool, tmp_path)
    _host(pool, "chas", rc=2)
    _host(pool, "qwent", rc=2)
    cp = _script(pool)
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert (run_installs / name / "manifest.json").is_file() and (run_installs / name / "uv").is_dir()
    out = cp.stdout
    assert f"part 1 (chas) INSTALL FETCH: fetched {name}" in out
    assert out.index("INSTALL FETCH: fetched") < out.index("part 1 on chas")
    assert "INSTALL CACHES MISSING" not in out or START not in out.split("INSTALL CACHES MISSING")[1].split("part 1 on chas")[0]
    fetch_file = (Path(__file__).resolve().parent.parent / pool["out"] / "part-1.fetch").read_text()
    assert "INSTALL FETCH: fetched" in fetch_file and "SEED FETCH: fetched" in fetch_file


def test_a_start_with_no_install_cache_in_the_store_is_listed_once_with_its_bake_and_the_gate_is_unchanged(pool: dict) -> None:
    _host(pool, "chas", rc=2)
    _host(pool, "qwent", rc=2)
    cp = _script(pool)
    assert cp.returncode == 0 and _last(cp).startswith("UPGRADE REHEARSAL GATE: PASSED"), cp.stdout
    out = cp.stdout
    assert out.count("INSTALL CACHES MISSING") == 1
    block = out[out.index("INSTALL CACHES MISSING"):out.index("part 1 on chas")]
    assert f"part 1 (chas): INSTALL FETCH: none {START}" in block
    assert "bake --install-only --from-version " in block and START in block.split("--from-version ")[1].split()[0]
    assert "SEEDS NEED A BAKE" not in out, "an install cache is not a seed: the seed fetched"


def test_no_seed_fetch_turns_the_install_fetch_off_too(pool: dict, tmp_path: Path) -> None:
    _name, run_installs = _with_install(pool, tmp_path)
    _host(pool, "chas", rc=2)
    _host(pool, "qwent", rc=2)
    cp = _script(pool, "--no-seed-fetch")
    assert cp.returncode == 0 and "INSTALL FETCH" not in cp.stdout and "INSTALL CACHES MISSING" not in cp.stdout
    assert not run_installs.exists() and os.path.exists(pool["ssh_log"]) and pool["ssh_log"].read_text() == ""
