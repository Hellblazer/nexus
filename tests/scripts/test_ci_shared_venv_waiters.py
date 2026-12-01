# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/ci_shared_venv.sh: waiters on a build lock whose holder lets go without publishing.

Split out of tests/scripts/test_ci_shared_venv.py (over its size cap), whose fixture project, ``Job``
and lock helpers these tests reuse. Develop red at c7a36fb51f (CI shard 3): one of three waiters
exited 0 with used=false because claim_lock read a lock released between its failed mkdir and its
``[ -d ]`` look as a filesystem fault. The first test waits for each waiter explicitly; the second
makes that release certain.
"""
from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

import pytest
from _proc_drain import Drain
from test_ci_shared_venv import (  # noqa: F401 - job, lab_root and project_template are fixtures
    Beat,
    Job,
    _assert_fell_back_cleanly,
    _build_count,
    _path_shim,
    _plant_lock,
    _prime,
    _spawn,
    entries,
    job,
    lab_root,
    lock_dirs,
    project_template,
    tmp_dirs,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell script; the pool is Linux")


def test_waiters_retake_the_lock_when_the_holder_never_publishes(
    tmp_path: Path, project_template: Path, lab_root: Path  # noqa: F811
) -> None:
    """A holder that fails without publishing frees the lock: three waiters must not all build."""
    key, hidden = _prime(tmp_path, project_template, lab_root)
    lock = _plant_lock(lab_root, key, age_s=0)
    beat = Beat(lock)
    beat.start()
    jobs = [Job(tmp_path, project_template, f"w{i}", lab_root) for i in range(3)]
    for j in jobs:
        j.env["NX_SHARED_VENV_WAIT"] = "300"
    procs = [_spawn(j) for j in jobs]
    drains = [Drain(p) for p in procs]
    # Every waiter has met the live lock and is in its wait loop before the holder lets go: waited on,
    # not slept for (a fixed 3 s sleep let a slow-starting waiter miss the lock and pass vacuously).
    for i, d in enumerate(drains):
        assert d.wait_for("waiting up to 300s", 120), f"waiter w{i} did not wait for the live lock:\n{d.text()}"
    assert all(p.poll() is None for p in procs), "a waiter did not wait for the live lock"
    beat.stop()
    shutil.rmtree(lock)                      # the holder failed and released
    outs = [d.output(300) for d in drains]
    full = "\n".join(f"--- job w{i} ---\n{o}" for i, o in enumerate(outs))
    assert [p.returncode for p in procs] == [0, 0, 0], full
    assert all(j.used for j in jobs), full
    assert _build_count(outs) == 1, full
    [entry] = entries(lab_root)
    assert entry.name == key
    assert lock_dirs(lab_root) == [] and tmp_dirs(lab_root) == []


def test_a_lock_released_between_a_failed_mkdir_and_the_look_is_retaken_not_a_fault(
    tmp_path: Path, project_template: Path, lab_root: Path  # noqa: F811
) -> None:
    """claim_lock's mkdir failed on the held lock, the holder released it, and the `[ -d ]` look after
    the mkdir found nothing. claim_lock read that as a filesystem fault, so the waiter fell back to its
    own sync (exit 0, used=false). Made certain here instead of left to a release landing in a gap of a
    few milliseconds: each job's first failed mkdir of the lock blocks until the lock is gone, and the
    holder lets go only once all three jobs are inside that gap."""
    key, _hidden = _prime(tmp_path, project_template, lab_root)
    lock = _plant_lock(lab_root, key, age_s=0)
    beat = Beat(lock)
    beat.start()
    real_mkdir = shutil.which("mkdir")
    assert real_mkdir
    shim = _path_shim(tmp_path, "mkdir",
                      'for a in "$@"; do last="$a"; done\n'
                      f'{real_mkdir} "$@" && exit 0\n'
                      'rc=$?\n'
                      'case "$last" in */.lock.*)\n'
                      '  if [ ! -e "$NX_TEST_GAP_MARK" ]; then\n'
                      '    : > "$NX_TEST_GAP_MARK"\n'
                      '    n=0; while [ -e "$last" ] && [ "$n" -lt 3000 ]; do sleep 0.05; n=$((n + 1)); done\n'
                      '  fi ;;\n'
                      'esac\n'
                      'exit $rc\n')
    marks = tmp_path / "in-the-gap"
    marks.mkdir()
    jobs = [Job(tmp_path, project_template, f"g{i}", lab_root) for i in range(3)]
    for j in jobs:
        j.env.update(shim, NX_SHARED_VENV_WAIT="300", NX_TEST_GAP_MARK=str(marks / j.dir.name))
    procs = [_spawn(j) for j in jobs]
    try:
        deadline = time.monotonic() + 120
        while len(list(marks.iterdir())) < len(jobs) and time.monotonic() < deadline:
            assert all(p.poll() is None for p in procs), "a job exited before its mkdir met the live lock"
            time.sleep(0.05)
        assert sorted(m.name for m in marks.iterdir()) == ["g0", "g1", "g2"], "not every job reached the gap"
        beat.stop()
        shutil.rmtree(lock)                  # the holder lets go while every job is between mkdir and look
        outs = [p.communicate(timeout=300)[0] for p in procs]
    finally:
        beat.stop()
        for p in procs:
            if p.poll() is None:
                p.kill()
    full = "\n".join(f"--- job g{i} ---\n{o}" for i, o in enumerate(outs))
    assert [p.returncode for p in procs] == [0, 0, 0], full
    assert "cannot create the build lock" not in full, full
    assert all(j.used and j.outputs["key"] == key for j in jobs), full
    assert _build_count(outs) == 1, full
    assert sum("published shared venv" in o for o in outs) == 1, full
    assert [e.name for e in entries(lab_root)] == [key]
    assert lock_dirs(lab_root) == [] and tmp_dirs(lab_root) == []


def test_a_lock_mkdir_that_fails_every_try_still_falls_back_promptly(
    job: Job, lab_root: Path, tmp_path: Path  # noqa: F811
) -> None:
    """The other side of the retry above: a mkdir of the lock that fails on every try while no lock
    exists is a real fault (an unwritable or full venvs dir), not contention. claim_lock gives up after
    its third try and falls back, at once, instead of waiting out NX_SHARED_VENV_WAIT for a lock that
    will never be there. The unwritable-venvs test does not reach claim_lock (a precondition trips first)."""
    real_mkdir = shutil.which("mkdir")
    assert real_mkdir
    tries = tmp_path / "lock-mkdir-tries"
    shim = _path_shim(tmp_path, "mkdir",
                      'for a in "$@"; do last="$a"; done\n'
                      f'case "$last" in */.lock.*) echo "$last" >> {tries}; exit 1 ;; esac\n'
                      f'exec {real_mkdir} "$@"\n')
    # A regression that read the fault as contention would wait this long, and fail the time bound.
    job.env["NX_SHARED_VENV_WAIT"] = "120"
    t0 = time.monotonic()
    res = job.run(env={**job.env, **shim})
    elapsed = time.monotonic() - t0
    _assert_fell_back_cleanly(job, res, lab_root)
    assert "cannot create the build lock" in res.stdout, res.stdout
    assert "waiting up to" not in res.stdout, res.stdout
    assert len(tries.read_text().splitlines()) == 3, tries.read_text()
    assert elapsed < 60, f"took {elapsed:.0f}s: the fault was waited on as if it were a held lock"
