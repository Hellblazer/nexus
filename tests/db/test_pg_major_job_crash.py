# SPDX-License-Identifier: AGPL-3.0-or-later
"""Kill the job process (no handler, no cleanup) at each phase, then run it again (nexus-3rc7t.15).

The child runs the real job over :class:`tests.db._pg_major_job_fakes.FakeSteps`; only what is on disk survives
into the next run.
"""
from __future__ import annotations

import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from nexus.db.pg_upgrade import start_fence, state
from nexus.db.pg_upgrade.state import Phase
from tests._child_process import kill_if_identity
from tests.db._pg_major_job_fakes import FakeSteps, make_install, patch_controldata, upgrade

_REPO = Path(__file__).resolve().parents[2]
_CHILD = """
import os, signal, subprocess, sys, time
from pathlib import Path

from nexus.db.pg_upgrade import cutover, runner, start_fence, state
from tests.db._pg_major_job_fakes import FakeSteps, patch_controldata, upgrade

root, where = Path(sys.argv[1]), sys.argv[2]
patch_controldata(setattr)
steps = FakeSteps(root)
steps.running.add(steps.data())
steps.service = True


def die():
    # TerminateProcess on Windows. Use a distinct code so an ordinary failure cannot pass.
    os.kill(os.getpid(), 91 if sys.platform == "win32" else signal.SIGKILL)


def die_leaving_a_program_running():
    work = root / "work"
    work.mkdir()
    code = ("import os, pathlib, time; pathlib.Path('running').write_text(str(os.getpid())); time.sleep(120)")
    program, job = runner.spawn_program(
        [sys.executable, "-I", "-c", code, str(work)], cwd=work, env=dict(os.environ), stdout=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 30
    while not (work / "running").exists() or not (work / "running").read_text():
        assert time.monotonic() < deadline and program.poll() is None
        time.sleep(0.05)
    start_fence.record_job_process(root, program.pid, work)
    (root / "program.pid").write_text(str(program.pid))
    die()


def die_at_rename(number):
    real, calls = cutover.replace_with_retry, []

    def rename(src, dst, **kwargs):
        calls.append(src)
        if len(calls) == number:
            die()
        real(src, dst, **kwargs)

    cutover.replace_with_retry = rename


kind, _, arg = where.partition(":")
if kind == "begun":  # planned is recorded, fenced is not
    real_begin = state.begin

    def begin(*args, **kwargs):
        real_begin(*args, **kwargs)
        die()

    state.begin = begin
elif kind == "step":
    steps.hooks[arg] = die
elif kind == "program":
    steps.hooks[arg] = die_leaving_a_program_running
elif kind == "after":  # as soon as this phase is durably recorded
    real_advance = state.advance

    def advance(config_dir, phase, **kwargs):
        done = real_advance(config_dir, phase, **kwargs)
        if phase.value == arg:
            die()
        return done

    state.advance = advance
elif kind in ("swap", "rollback"):
    if kind == "rollback":
        upgrade(root, steps).run()
    die_at_rename(int(arg))

if kind == "rollback":
    upgrade(root, steps).rollback(discard_writes=True)
else:
    upgrade(root, steps).run()
print("not killed", flush=True)
"""


def killed(root: Path, where: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(_CHILD), str(root), where], cwd=_REPO, capture_output=True,
        text=True, timeout=120,
    )
    assert done.returncode == (91 if sys.platform == "win32" else -9), f"{done.returncode}\n{done.stdout}\n{done.stderr}"


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    make_install(tmp_path)
    patch_controldata(monkeypatch.setattr)
    return tmp_path


def phase(root: Path) -> Phase:
    record = state.read_state(root)
    assert record is not None
    return record.phase


def version(path: Path) -> str:
    return (path / "PG_VERSION").read_text().strip()


def after_the_crash(root: Path) -> FakeSteps:
    """The install as the next command finds it: no server, no service."""
    return FakeSteps(root)


#: Where the child dies, and the phase the record then holds.
CRASHES = [
    ("step:source_facts", None),
    ("begun", Phase.PLANNED),
    ("after:fenced", Phase.FENCED),
    ("step:take_manifest", Phase.FENCED),
    ("after:staged", Phase.STAGED),
    ("step:copy", Phase.STAGED),
    ("after:copied", Phase.COPIED),
    ("step:validate", Phase.COPIED),
    ("after:validated", Phase.VALIDATED),
    ("step:smoke", Phase.VALIDATED),
    ("after:swapping", Phase.SWAPPING),
    ("swap:1", Phase.SWAPPING),
    ("swap:2", Phase.SWAPPING),
    ("swap:3", Phase.SWAPPING),
    ("swap:4", Phase.SWAPPING),
    ("after:swapped", Phase.SWAPPED),
    ("after:admitted", Phase.ADMITTED),
    ("step:smoke_live_19", Phase.ADMITTED),
]


@pytest.mark.parametrize("where, recorded", CRASHES)
def test_running_again_after_a_kill_reaches_retained(root, where, recorded):
    killed(root, where)
    found = state.read_state(root)
    assert (None if found is None else found.phase) == recorded
    steps = after_the_crash(root)

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (True, "retained"), result.message
    assert version(root / "postgres") == "19" and version(root / "postgres.pg17") == "17"
    assert (root / "pg-bundle/binary").read_text() == "19"
    assert not (root / "postgres.next").exists() and not (root / "pg-bundle.next").exists()
    assert not start_fence.job_processes_path(root).exists()
    # Resumed past the swap, nothing is copied again; before it, everything is.
    assert ("copy" in steps.names()) == (recorded in (None, *state.PRE_SWAP_PHASES))


@pytest.mark.parametrize("where", [
    "after:fenced", "after:staged", "step:copy", "after:copied", "after:validated", "step:smoke",
])
def test_an_ordinary_start_after_a_kill_before_the_swap_serves_17(root, where):
    """The resume table's other way out: no upgrade command, just the next PostgreSQL start."""
    killed(root, where)

    with start_fence.pg_start(root):
        pass

    assert phase(root) is Phase.ROLLED_BACK
    assert version(root / "postgres") == "17"
    assert not (root / "postgres.next").exists() and not (root / "pg-bundle.next").exists()


@pytest.mark.parametrize("number", [1, 2, 3, 4])
def test_running_again_after_a_kill_during_the_rollback_finishes_it(root, number):
    killed(root, f"rollback:{number}")
    assert phase(root) is Phase.ROLLING_BACK

    result = upgrade(root, after_the_crash(root)).run()

    assert (result.ok, result.phase) == (False, "rolled_back"), result.message
    assert version(root / "postgres") == "17" and version(root / "postgres.next") == "19"
    assert (root / "pg-bundle/binary").read_text() == "17"


def test_the_program_a_killed_run_left_is_stopped_by_the_next(root):
    killed(root, "program:copy")
    pid = int((root / "program.pid").read_text())
    try:
        if sys.platform == "win32":
            # Kill-on-close must reach both the launcher and its already-running child.
            child = int((root / "work/running").read_text())
            assert child != pid
            assert not start_fence.wait_for_exit([pid, child], timeout_s=30)
        else:
            assert start_fence._works_in(pid, root / "work")

        result = upgrade(root, after_the_crash(root)).run()

        assert result.ok, result.message
        deadline = time.monotonic() + 30
        while start_fence.pid_running(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not start_fence.pid_running(pid)
    finally:
        if sys.platform != "win32":
            kill_if_identity(pid, str(root / "work"))
