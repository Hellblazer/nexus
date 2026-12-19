# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-pfuns, RDR-201; tests/conftest.py
# class: A
"""The nexus-pfuns real-config-dir guard, end to end (nexus-ist38).

``tests/test_real_config_dir_guard_wiring.py`` already drives this guard
end to end, but through a ``pytester`` sandbox whose conftest HAND-WIRES
the hooks: it proves the guard's logic fails a run, and cannot prove THIS
repo's own ``tests/conftest.py`` registers those hooks, nor exercise the
benign (rc 0) verdict, nor xdist. Every other test calls the helpers
directly with hand-built snapshots -- below the production layer
entirely.

That gap was not hypothetical. ``_split_appends_from_state`` consumed
``_diff_config_dir_snapshots``'s ``"<VERB> <path>"`` entries as if they
were bare paths, so the benign-append split was DEAD for the guard's
whole life while eleven helper tests (all feeding bare paths) stayed
green, and real runs reddened over a growing ``routing_log.jsonl``
(observed twice on 2026-09-02 during an RDR-201 review).

So these cases drive the REAL thing: a child ``pytest`` process, this
repo's real conftest, its real hooks, and the exit code the shell
actually sees -- the benign verdict included, serially and under ``-n``.
``_REAL_CONFIG_DIR_ENV_OVERRIDE`` points the guard at a throwaway home,
so nothing here can read or write the operator's own ``~/.config/nexus/``.

Marked ``lint``: three child pytest sessions (collection only), out of
the hot loop.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_storage_touch_guard import assert_exit_failed_for

#: Roots this file's subprocesses read, which scripts/meta_tests.py's trace cannot see: a child pytest session in the
#: repo: its conftest chain, the helpers and nexus modules those import, the pytest config and the scripts/
#: pythonpath.
META_SCANS = ("tests", "src", "scripts", "pyproject.toml")

pytestmark = pytest.mark.lint

REPO_ROOT = Path(__file__).resolve().parent.parent

#: The child COLLECTS this file and runs nothing (``--collect-only``): the
#: subject is the session hooks and the exit code they produce, so any inner
#: test's own outcome would only confound the signal. Measured: it did.
#: Running the inner tests for real made these cases fail inside a full
#: ``-m lint -n auto`` bucket (rc 1 with a correct NOTE and no FAIL --
#: the guard was right and an inner test had failed under concurrency with
#: the outer suite) while passing standalone. Collection alone still fires
#: ``pytest_sessionstart``/``pytest_sessionfinish``, so the guard baselines,
#: classifies, and sets the exit status exactly as in a real run -- verified
#: across both verdicts and both xdist modes. Any collectable file works;
#: this one is small and substrate-free.
_INNER_TARGET = "tests/test_pfuns_append_only_logs_do_not_red_a_run.py"

_PROBE_PLUGIN = '''
import os, pathlib

def pytest_collection_finish(session):
    """Mutate the fake real-config dir mid-session, AFTER the guard's
    sessionstart baseline snapshot and BEFORE its sessionfinish check."""
    d = pathlib.Path(os.environ["NX_REAL_CONFIG_DIR_FOR_GUARD_TEST"]) / ".config" / "nexus"
    mode = os.environ["NX_PROBE_MODE"]
    lock = d / ("data_token_mint_lock." + "a" * 64)
    if mode == "append":
        with (d / "routing_log.jsonl").open("a") as fh:
            fh.write('{"evt": 2}\\n')
    elif mode == "mint-touch":
        # what a live host's mint does to a lock it reuses (nexus-ndfc1)
        st = lock.stat()
        os.utime(lock, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    elif mode == "mint-rewrite":
        lock.write_text('{"pid": 2}\\n')
    else:
        (d / "backfill_state.json").write_text('{"a": 2}\\n')
'''


def _run_inner(tmp_path: Path, mode: str, *pytest_args: str) -> tuple[int, str]:
    """Run a child pytest session whose guard watches *tmp_path* as home,
    with a plugin that performs *mode* ("append" or "state") mid-session.
    Returns the child's real (returncode, combined output)."""
    fake_config = tmp_path / "home" / ".config" / "nexus"
    fake_config.mkdir(parents=True)
    (fake_config / "routing_log.jsonl").write_text('{"evt": 1}\n')
    (fake_config / "backfill_state.json").write_text('{"a": 1}\n')
    (fake_config / ("data_token_mint_lock." + "a" * 64)).write_text('{"pid": 1, "pytest_current_test": null}\n')

    plugin_dir = tmp_path / "probeplug"
    plugin_dir.mkdir()
    (plugin_dir / "nxprobe.py").write_text(_PROBE_PLUGIN)

    env = dict(os.environ)
    env["NX_REAL_CONFIG_DIR_FOR_GUARD_TEST"] = str(tmp_path / "home")
    env["NX_PROBE_MODE"] = mode
    # The child is a real session: its session-start build-lease gate reads
    # the box's shared lease unless pointed elsewhere, and a Maven run
    # anywhere on the machine would turn this probe red for an unrelated
    # reason (nexus-fam6l).
    env["NX_BUILD_LEASE_ROOT"] = str(tmp_path / "build-lease")
    env.pop("NX_BUILD_LEASE_WAIT", None)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(plugin_dir), *([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])]
    )
    proc = subprocess.run(
        [
            sys.executable, "-m", "pytest", _INNER_TARGET,
            "-q", "-p", "nxprobe", "--collect-only", *pytest_args,
        ],
        # Well inside the lint job's own budget: a collection-only child is
        # seconds, and a hang here must surface as this test failing rather
        # than as the whole bucket timing out with no attribution.
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120,
    )
    return proc.returncode, proc.stdout + proc.stderr


@pytest.mark.parametrize(
    "xdist_args",
    [pytest.param(("-p", "no:xdist"), id="serial"), pytest.param(("-n", "2"), id="xdist")],
)
def test_a_growing_append_only_log_does_not_redden_a_real_run(
    tmp_path: Path, xdist_args: tuple[str, ...],
) -> None:
    """The regression nexus-ist38 filed: an append to ``routing_log.jsonl``
    is reported as a NOTE and the session still exits 0. Before the fix this
    exited 1 with a FAIL, over a log file growing by one line. Parametrized
    over both because the bead was filed on the ``-n auto`` case and the
    serial case alone would leave that shape unproven."""
    rc, out = _run_inner(tmp_path, "append", *xdist_args)
    assert "NOTE: nexus-pfuns" in out, out[-3000:]
    assert "FAIL: nexus-pfuns" not in out, out[-3000:]
    assert rc == 0, f"a growing append-only log must not fail the run (rc={rc})\n{out[-3000:]}"


def test_an_in_place_state_rewrite_reddens_a_real_run_under_xdist(tmp_path: Path) -> None:
    """The other half, and the half nexus-ist38 doubted: an in-place rewrite
    of production STATE fails the session, and the verdict survives ``-n``
    to the process exit code. (It does: the guard is controller-only, and a
    controller's ``session.exitstatus`` mutation in ``pytest_sessionfinish``
    is what ``wrap_session`` returns.) A green here with a FAIL line in the
    output would be the vacuous-gate shape this test exists to refuse."""
    rc, out = _run_inner(tmp_path, "state", "-n", "2")
    assert "FAIL: nexus-pfuns" in out, out[-3000:]
    assert "backfill_state.json" in out, out[-3000:]
    # a bare `rc != 0` would also pass for any other reason the child session ended non-zero
    assert_exit_failed_for(rc, out, "FAIL: nexus-pfuns", "backfill_state.json")


def test_a_mint_lock_touched_with_unchanged_bytes_does_not_redden_a_real_run(tmp_path: Path) -> None:
    """nexus-2edpf: a live host's mint refreshes a reused lock's mtime and
    nothing else; the session reports it and exits 0. Pins the sessionstart
    baseline and the sessionfinish wiring, which the helper tests cannot."""
    rc, out = _run_inner(tmp_path, "mint-touch", "-p", "no:xdist")
    assert "NOTE: nexus-pfuns" in out and "data_token_mint_lock." in out, out[-3000:]
    assert "FAIL: nexus-pfuns" not in out, out[-3000:]
    assert rc == 0, f"a touched mint lock must not fail the run (rc={rc})\n{out[-3000:]}"


def test_a_mint_lock_whose_bytes_changed_reddens_a_real_run(tmp_path: Path) -> None:
    rc, out = _run_inner(tmp_path, "mint-rewrite", "-p", "no:xdist")
    assert "FAIL: nexus-pfuns" in out, out[-3000:]
    assert_exit_failed_for(rc, out, "FAIL: nexus-pfuns", "data_token_mint_lock.")
