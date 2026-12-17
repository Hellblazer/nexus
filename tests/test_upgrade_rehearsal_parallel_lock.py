# SPDX-License-Identifier: AGPL-3.0-or-later
"""The takeover of a stale lock by the parallel 6e script (tests/e2e/upgrade-rehearsal-parallel.sh, nexus-zzbtl).

A lock of a dead pid is taken over by one driver at a time, under the guard ``<parts root>/.lock.takeover`` (a symlink to
the taker's pid): the taker re-reads the lock and replaces it only when it still names the dead pid it saw. A live lock
is never moved, so two drivers that saw the same dead pid cannot end up both running parts. The fake ``lab-remote`` and
the sandbox repository are those of ``tests/test_upgrade_rehearsal_parallel_script.py``.
"""

from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path

from tests._rehearsal_parts import DEFAULT_STARTS
from tests._settle import settle
from tests.test_upgrade_rehearsal_parallel_script import (  # noqa: F401  (lab is a fixture)
    GATE,
    PLAN_ARGS,
    _all,
    _alive,
    _calls,
    _last,
    _script,
    lab,
)

DRIVERS = 6
ROUNDS = 3


def _dead_pid() -> int:
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def _stale_lock(lab: dict) -> tuple[Path, int]:
    """A lock in the parts root that names a dead pid."""
    lab["parts"].mkdir(exist_ok=True)
    dead = _dead_pid()
    lock = lab["parts"] / ".lock"
    os.symlink(str(dead), lock)
    return lock, dead


def _part_pids(lab: dict) -> list[int]:
    texts = [f.read_text().strip() for f in lab["dir"].glob("*.pid")]
    return [int(t) for t in texts if t]


def _guard(lab: dict) -> Path:
    return lab["parts"] / ".lock.takeover"


def test_a_takeover_leaves_neither_the_guard_nor_the_lock(lab: dict) -> None:
    _stale_lock(lab)
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 0, cp.stdout
    assert not (lab["parts"] / ".lock").is_symlink() and not _guard(lab).is_symlink()


def test_a_guard_held_by_a_live_driver_is_not_run_and_the_stale_lock_is_left_alone(lab: dict) -> None:
    lock, dead = _stale_lock(lab)
    taker = subprocess.Popen(["sleep", "60"])
    try:
        os.symlink(str(taker.pid), _guard(lab))
        _all(lab)
        cp = _script(lab)
        last = _last(cp)
        assert cp.returncode == 2 and last.startswith(f"{GATE} NOT RUN"), cp.stdout
        assert f"pid {taker.pid}" in last and "taking over" in last and "run again" in last
        assert os.readlink(lock) == str(dead), "the stale lock is untouched"
        assert os.readlink(_guard(lab)) == str(taker.pid), "the other taker's guard is untouched"
        assert _calls(lab) == [] and not (lab["parts"] / "part-1").exists()
    finally:
        taker.kill()
        taker.wait()


def test_a_guard_of_a_dead_pid_is_not_run_says_to_remove_it_and_is_not_removed(lab: dict) -> None:
    lock, dead = _stale_lock(lab)
    gone = _dead_pid()
    os.symlink(str(gone), _guard(lab))
    _all(lab)
    cp = _script(lab)
    last = _last(cp)
    assert cp.returncode == 2 and last.startswith(f"{GATE} NOT RUN"), cp.stdout
    assert f"pid {gone}" in last and "dead" in last and f"remove {_guard(lab)}" in last
    assert os.readlink(lock) == str(dead), "the stale lock is untouched"
    assert os.readlink(_guard(lab)) == str(gone), "a driver never removes a guard it does not hold"
    assert _calls(lab) == []


def test_a_guard_that_is_not_a_pid_is_not_run_and_left_alone(lab: dict) -> None:
    lock, dead = _stale_lock(lab)
    os.symlink("junk", _guard(lab))
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 2 and "not a pid" in _last(cp), cp.stdout
    assert os.readlink(lock) == str(dead) and os.readlink(_guard(lab)) == "junk" and _calls(lab) == []


def test_a_lock_that_changed_hands_before_the_guard_was_taken_is_left_as_it_is(lab: dict) -> None:
    """The lock names a dead pid when the driver reads it and a live one when it holds the guard: a shim of ``ln``
    swaps the lock for a live holder's just before the guard is made, as a faster driver would."""
    lock, _dead = _stale_lock(lab)
    holder = subprocess.Popen(["sleep", "60"])
    shim = lab["bin"] / "ln"
    shim.write_text(
        '#!/bin/sh\ncase "$*" in *.lock.takeover*) rm -f "$SHIM_LOCK"; /bin/ln -s "$SHIM_HOLDER" "$SHIM_LOCK" ;; esac\n'
        'exec /bin/ln "$@"\n'
    )
    shim.chmod(0o755)
    lab["env"] = {**lab["env"], "SHIM_LOCK": str(lock), "SHIM_HOLDER": str(holder.pid)}
    try:
        _all(lab)
        cp = _script(lab)
        last = _last(cp)
        assert cp.returncode == 2 and last.startswith(f"{GATE} NOT RUN") and "changed hands" in last, cp.stdout
        assert os.readlink(lock) == str(holder.pid), "the live lock is neither moved nor removed"
        assert not _guard(lab).is_symlink(), "the guard is dropped on the way out"
        assert _calls(lab) == []
    finally:
        holder.kill()
        holder.wait()


def test_an_interrupt_while_the_guard_is_held_drops_the_guard_and_leaves_the_stale_lock(lab: dict, tmp_path: Path) -> None:
    """A TERM that lands while the driver holds the guard (a shim of ``ln`` makes the guard, then waits for the test's
    release file): the trap runs once the shim ends, and the way out drops the guard and leaves the stale lock as it was,
    for the next driver."""
    lock, dead = _stale_lock(lab)
    mark = tmp_path / "guard-made"
    release = tmp_path / "shim-go"
    shim = lab["bin"] / "ln"
    shim.write_text(
        '#!/bin/sh\ncase "$*" in *.lock.takeover*) /bin/ln "$@"; rc=$?; : > "$SHIM_MARK"; n=0\n'
        '  while [ ! -e "$SHIM_RELEASE" ] && [ $n -lt 300 ]; do sleep 0.1; n=$((n + 1)); done; exit $rc ;; esac\n'
        'exec /bin/ln "$@"\n'
    )
    shim.chmod(0o755)
    lab["env"] = {**lab["env"], "SHIM_MARK": str(mark), "SHIM_RELEASE": str(release)}
    _all(lab)
    proc = subprocess.Popen(["bash", str(lab["script"]), *PLAN_ARGS, "--out", lab["out"]], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, env=lab["env"])
    try:
        settle(lambda: not mark.is_file(), 30.0, what="the guard the shim made")
        assert _guard(lab).is_symlink(), "the driver holds the guard"
        proc.send_signal(signal.SIGTERM)  # held by bash until the shim, its foreground command, ends
        release.write_text("")
        text, _ = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.returncode == 2, text
    assert not _guard(lab).is_symlink(), "the guard is dropped on the interrupt path too"
    assert os.readlink(lock) == str(dead), "the stale lock is left for the next driver to take over"
    assert _calls(lab) == []


def test_concurrent_takeovers_of_one_stale_lock_run_exactly_one_driver(lab: dict) -> None:
    """Several drivers start together against a lock of a dead pid; the parts sleep until the test ends them. One driver
    dispatches the parts, the others end NOT RUN, and the lock names the winner while it runs and is gone after."""
    for start in DEFAULT_STARTS:
        (lab["dir"] / f"{start}.sleep").write_text("")
    go = lab["dir"] / "go"
    procs: list[subprocess.Popen[str]] = []
    try:
        for rnd in range(ROUNDS):
            for stale in [*lab["dir"].glob("*.pid"), lab["dir"] / "calls", go]:
                stale.unlink(missing_ok=True)
            lock, _dead = _stale_lock(lab)
            procs = [
                subprocess.Popen(
                    ["bash", "-c", 'until [ -e "$1" ]; do :; done; shift; exec bash "$@"', "wait-for-go", str(go),
                     str(lab["script"]), *PLAN_ARGS, "--out", f"{lab['out']}-{rnd}-{k}"],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=lab["env"],
                )
                for k in range(DRIVERS)
            ]
            go.write_text("")

            def pending() -> object:
                running = [p.pid for p in procs if p.poll() is None]
                dispatched = len(_calls(lab))
                return "" if len(running) == 1 and dispatched == len(DEFAULT_STARTS) else {"running": running, "dispatched": dispatched}

            settle(pending, 90, interval=0.05, what=f"round {rnd}: one driver running its parts and the rest ended")
            winners = [p for p in procs if p.poll() is None]
            assert len(winners) == 1 and len(_calls(lab)) == len(DEFAULT_STARTS), "exactly one driver dispatched the parts"
            assert os.readlink(lock) == str(winners[0].pid), "the lock names the winner while it runs"
            assert not _guard(lab).is_symlink(), "no guard is left behind"
            for p in procs:
                if p is not winners[0]:
                    last = p.communicate(timeout=30)[0].strip().splitlines()[-1]
                    assert p.returncode == 2 and last.startswith(f"{GATE} NOT RUN"), last
            for pid in _part_pids(lab):
                if _alive(pid):
                    os.kill(pid, signal.SIGKILL)
            winners[0].communicate(timeout=90)
            assert not lock.is_symlink() and not _guard(lab).is_symlink(), "the winner releases the lock"
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
                p.wait()
        for pid in _part_pids(lab):
            if _alive(pid):
                os.kill(pid, signal.SIGKILL)
