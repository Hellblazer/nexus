# SPDX-License-Identifier: AGPL-3.0-or-later
"""The install-cache fetch of the parallel 6e script (nexus-zzbtl): the same fetch command that relays each host's seeds also
relays the baked install cache of each start into the host's install root, before any part is dispatched.

Same fake lab and fake ``ssh`` as ``tests/test_upgrade_rehearsal_parallel_seed_fetch.py``. Pinned: the entry is in the host's
install root before its part starts and the host's fetch log says so; a start planned on a host that the store holds no install
cache for is listed once, with the ``bake --install-only`` command, and changes nothing about the gate; the fetch can be turned off with the seeds.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from tests.test_upgrade_rehearsal_install_cache import entry_dir
from tests.test_upgrade_rehearsal_parallel_script import _all, _last, _script, lab  # noqa: F401  (lab is a fixture)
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


def _first_dispatch(out: str) -> int:
    m = re.search(r"^part \d+ on ", out, re.M)
    assert m, out
    return m.start()


def _out_dir(pool: dict) -> Path:
    out = Path(pool["out"])
    return out if out.is_absolute() else Path(pool.get("repo", Path(__file__).resolve().parent.parent)) / out


def test_the_install_cache_is_in_the_hosts_install_root_before_its_part_starts(pool: dict, tmp_path: Path) -> None:
    name, run_installs = _with_install(pool, tmp_path)
    _all(pool)
    cp = _script(pool)
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert (run_installs / name / "manifest.json").is_file() and (run_installs / name / "uv").is_dir()
    out = cp.stdout
    assert f"host chas INSTALL FETCH: fetched {name}" in out
    assert out.index("INSTALL FETCH: fetched") < _first_dispatch(out)
    if "INSTALL CACHES MISSING" in out:  # the other starts have no install entry in this store; START must not be listed
        assert f"INSTALL FETCH: none {START}" not in out[out.index("INSTALL CACHES MISSING"):_first_dispatch(out)]
    fetch_file = (_out_dir(pool) / "fetch-chas.log").read_text()
    assert "INSTALL FETCH: fetched" in fetch_file and "SEED FETCH: fetched" in fetch_file


def test_a_start_with_no_install_cache_in_the_store_is_listed_once_with_its_bake_and_the_gate_is_unchanged(pool: dict) -> None:
    _all(pool)
    cp = _script(pool)
    assert cp.returncode == 0 and _last(cp).startswith("UPGRADE REHEARSAL GATE: PASSED"), cp.stdout
    out = cp.stdout
    assert out.count("INSTALL CACHES MISSING") == 1
    block = out[out.index("INSTALL CACHES MISSING"):_first_dispatch(out)]
    assert f"host chas: INSTALL FETCH: none {START}" in block
    assert f"host qwent: INSTALL FETCH: none {START}" not in block, "a relay to a host the start is not planned on stays quiet"
    assert "bake --install-only --from-version " in block and START in block.split("--from-version ")[1].split()[0]
    seeds = out[out.index("SEEDS NEED A BAKE"):out.index("INSTALL CACHES MISSING")] if "SEEDS NEED A BAKE" in out else ""
    assert f"NEEDS BAKE: {START} " not in seeds, "an install cache is not a seed: START's seed fetched"


def test_no_seed_fetch_turns_the_install_fetch_off_too(pool: dict, tmp_path: Path) -> None:
    _name, run_installs = _with_install(pool, tmp_path)
    _all(pool)
    cp = _script(pool, "--no-seed-fetch")
    assert cp.returncode == 0 and "INSTALL FETCH" not in cp.stdout and "INSTALL CACHES MISSING" not in cp.stdout
    assert not run_installs.exists() and os.path.exists(pool["ssh_log"]) and pool["ssh_log"].read_text() == ""
