# SPDX-License-Identifier: AGPL-3.0-or-later
"""The install-cache fetch of the parallel 6e script (nexus-zzbtl): the same fetch command that relays each host's seeds also
relays the baked install cache of each start into the host's install root, before any part is dispatched.

Same fake lab and fake ``ssh`` as ``tests/test_upgrade_rehearsal_parallel_seed_fetch.py``. Pinned: the entry is in the host's
install root before its part starts and the host's fetch log says so; a start planned on a host that the store holds no install
cache for is listed once, with the ``bake --install-only`` command, and changes nothing about the gate; the fetch can be turned off with the seeds.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from tests._rehearsal_parts import GIT_QUIET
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
        assert START not in out[out.index("INSTALL CACHES MISSING"):_first_dispatch(out)]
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
    assert f"host qwent: INSTALL FETCH: none {START}" in block, "qwent runs 8.2.0+engine-first, which shares 8.2.0's entry"
    assert f"host hellmini: INSTALL FETCH: none {START}" not in block, "a relay to a host the start is not planned on stays quiet"
    assert "bake --install-only --from-version " in block and START in block.split("--from-version ")[1].split()[0]
    seeds = out[out.index("SEEDS NEED A BAKE"):out.index("INSTALL CACHES MISSING")] if "SEEDS NEED A BAKE" in out else ""
    assert f"NEEDS BAKE: {START} " not in seeds, "an install cache is not a seed: START's seed fetched"


def test_no_seed_fetch_turns_the_install_fetch_off_too(pool: dict, tmp_path: Path) -> None:
    _name, run_installs = _with_install(pool, tmp_path)
    _all(pool)
    cp = _script(pool, "--no-seed-fetch")
    assert cp.returncode == 0 and "INSTALL FETCH" not in cp.stdout and "INSTALL CACHES MISSING" not in cp.stdout
    assert not run_installs.exists() and os.path.exists(pool["ssh_log"]) and pool["ssh_log"].read_text() == ""


#: A hook for the sandbox's seed store: its ``fetch`` prints what the test gives it for the ``--to`` destination, so the lines the
#: script reads out of ``fetch-<host>.log`` are the test's own (the statuses the real fetch reports need a store in a particular
#: state to make). The store's other commands, which the plan and the merge import, are untouched.
STUB_MAIN = """
def _stub_fetch_lines():
    import json, os
    dest = sys.argv[sys.argv.index("--to") + 1]
    for line in json.load(open(os.environ["STUB_FETCH_LINES"])).get(dest, []):
        print(line)
    return 0
"""
HOOK_FROM = "    sys.exit(main())\n"
HOOK_TO = '    sys.exit(_stub_fetch_lines() if os.environ.get("STUB_FETCH_LINES") else main())\n'
DEST = {"chas": "nxtest@chas", "qwent": "nxtest@qwent-test", "hellmini": "hhildebrand@hellmini"}


def _stub_fetch(lab: dict, tmp_path: Path, lines: dict[str, list[str]]) -> None:
    """Hook the sandbox's seed store with the stub fetch (committed: the release worktree must have no tracked change) and say what
    each host's fetch prints."""
    store = lab["repo"] / "scripts" / "upgrade_rehearsal_seed_store.py"
    text = store.read_text()
    assert text.rstrip().endswith(HOOK_FROM.rstrip()), "the store's __main__ block changed"
    head, sep, tail = text.rpartition("\n\nif __name__ ==")  # the last one: _VERIFY_TAIL holds another inside a string
    assert sep, "the store has no __main__ block"
    store.write_text(head + STUB_MAIN + sep + tail.replace(HOOK_FROM, HOOK_TO))
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "-C", str(lab["repo"]), "add", str(store)], check=True, env=env)
    subprocess.run([*GIT_QUIET, "-C", str(lab["repo"]), "commit", "-q", "-m", "stub store"], check=True, env=env)
    fixture = tmp_path / "fetch-lines.json"
    fixture.write_text(json.dumps({DEST[h]: v for h, v in lines.items()}))
    lab["env"] = {**lab["env"], "NEXUS_UPGRADE_REHEARSAL_SEED_FETCH": "1", "STUB_FETCH_LINES": str(fixture)}


def _missing_block(out: str) -> str:
    assert out.count("INSTALL CACHES MISSING") == 1, out
    return out[out.index("INSTALL CACHES MISSING"):_first_dispatch(out)]


@pytest.mark.parametrize(
    ("status", "what"),
    [("blamed", "8.7.1-install-0123456789abcdef: the store's copy failed its tree digest"),
     ("needs-bake", "8.7.1-install-0123456789abcdef: baked by uv 0.9, and chas has uv 0.8"),
     ("failed", "8.7.1: this tree's Python cannot be read")],
)
def test_a_blamed_needs_bake_or_failed_install_is_listed_for_a_planned_start_and_quiet_for_a_relay(
    lab: dict, tmp_path: Path, status: str, what: str
) -> None:
    line = f"INSTALL FETCH: {status} {what}"
    _stub_fetch(lab, tmp_path, {"chas": [line], "qwent": [line]})  # with chas=2, 8.7.1 is planned on qwent and only relayed to chas
    _all(lab)
    cp = _script(lab, "--slots", "chas=2")
    assert cp.returncode == 0 and _last(cp).startswith("UPGRADE REHEARSAL GATE: PASSED"), cp.stdout
    block = _missing_block(cp.stdout)
    assert f"host qwent: {line}" in block, block
    assert "host chas: INSTALL FETCH" not in block, block
    assert "bake --install-only --from-version 8.7.1 " in block


def test_a_plus_engine_first_start_is_listed_on_its_own_host_by_its_base_version(lab: dict, tmp_path: Path) -> None:
    """With the default slots, 8.2.0+engine-first is planned on qwent and 8.2.0 on chas: the line for 8.2.0 counts on both,
    and not on hellmini (8.7.1 is planned there, not 8.2.0)."""
    line = "INSTALL FETCH: none 8.2.0: the store holds no install cache for it"
    _stub_fetch(lab, tmp_path, {"qwent": [line], "hellmini": [line]})
    _all(lab)
    block = _missing_block(_script(lab).stdout)
    assert f"host qwent: {line}" in block, block
    assert "host hellmini:" not in block, block
    assert "bake --install-only --from-version 8.2.0 " in block


def test_an_install_line_whose_version_is_not_x_y_z_is_listed_as_reported_and_not_dropped(lab: dict, tmp_path: Path) -> None:
    odd = ["INSTALL FETCH: failed 7.99: this tree's Python cannot be read", "INSTALL FETCH: none nightly-20261217: no entry"]
    known = "INSTALL FETCH: none 8.2.0: the store holds no install cache for it"
    _stub_fetch(lab, tmp_path, {"chas": [*odd, known]})
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 0 and _last(cp).startswith("UPGRADE REHEARSAL GATE: PASSED"), cp.stdout
    block = _missing_block(cp.stdout)
    for line in odd:
        assert f"host chas: {line}" in block, block
    assert f"host chas: {known}" in block and "bake --install-only --from-version 8.2.0 " in block, "the readable line is listed as before"


def test_only_unreadable_install_lines_still_make_the_block_and_name_no_bake_start(lab: dict, tmp_path: Path) -> None:
    line = "INSTALL FETCH: failed dev: this tree's Python cannot be read"
    _stub_fetch(lab, tmp_path, {"chas": [line]})
    _all(lab)
    block = _missing_block(_script(lab).stdout)
    assert f"host chas: {line}" in block and "--from-version " not in block, block
