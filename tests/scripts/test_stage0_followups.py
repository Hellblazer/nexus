# SPDX-License-Identifier: AGPL-3.0-or-later
"""Release deep-cut follow-ups for stage 0's meta-tests job (nexus-zzbtl, T2 nexus/deep-cut-followups-2026-12-17).

N3: a setup-phase git call has a bound, so a hung git ends the job with an error verdict instead of holding it with its signals blocked. N5: a
launch or a job starting in the instant a status probe holds the lock does not take that for a running job. N6: the no-venv verdict says what
to do about the checkout's own ``.venv``. The processes are real: the real job, a scratch repo, and a fake ``git`` on PATH that hangs.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from test_stage0_meta_background import (  # noqa: F401 -- `scratch` is a fixture
    Scratch,
    SCRIPTS,
    _verdict,
    _wait,
    scratch,
)

import push_check_gate as gate
import stage0_meta_bg as mb


def _fake_git(directory: Path, subcommand: str) -> Path:
    """A ``git`` on PATH that execs ``sleep`` (no orphan holding the pipes) for *subcommand* and the real git for everything else."""
    directory.mkdir()
    real = shutil.which("git")
    script = directory / "git"
    script.write_text(f'#!/bin/sh\nfor a in "$@"; do [ "$a" = "{subcommand}" ] && exec sleep 120; done\nexec {real} "$@"\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return directory


# ── N3: a setup git call is bounded ──────────────────────────────────────────

def test_a_git_that_hangs_in_the_jobs_setup_ends_the_job_with_an_error_verdict(scratch: Scratch, tmp_path: Path) -> None:
    """The job blocks INT, TERM and HUP before it makes its worktree, so a `git worktree add` that never returned was stopped by nothing but a KILL."""
    bin_dir = _fake_git(tmp_path / "fakebin", "add")
    scratch.directory.mkdir(mode=0o700)
    env = scratch.env(NX_PUSH_GIT_TIMEOUT_S="1", PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    started = time.monotonic()
    with open(scratch.files.log, "wb") as fh:
        done = subprocess.run(scratch.job_argv(), stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, env=env, timeout=60, check=False)
    assert time.monotonic() - started < 40, "the job came back by its own bound, not by the test's timeout"
    verdict = _verdict(scratch)
    assert verdict["result"] == "error" and "ran past 1s" in verdict["detail"] and "worktree" in verdict["detail"], verdict
    assert done.returncode != 0 and not scratch.rec.exists(), "the meta-tests were not started"
    assert scratch.leftovers() == [] and len(scratch.worktrees()) == 1


def test_git_timeout_is_a_gate_error_naming_the_call_and_the_env_override_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = _fake_git(tmp_path / "bin", "rev-parse")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("NX_PUSH_GIT_TIMEOUT_S", "1")
    assert gate.git_timeout_s() == 1
    with pytest.raises(gate.GateError, match=r"git rev-parse HEAD ran past 1s"):
        gate._git(tmp_path, "rev-parse", "HEAD")
    for bad in ("", "0", "-3", "soon"):
        monkeypatch.setenv("NX_PUSH_GIT_TIMEOUT_S", bad)
        assert gate.git_timeout_s() == gate.GIT_TIMEOUT_S


# ── N5: the status probe's instant of holding the lock ───────────────────────

def test_a_starter_that_meets_a_probes_hold_tries_again_and_a_real_holder_still_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lock = tmp_path / "x.lock"
    probe, starter = mb._open_lock(lock), mb._open_lock(lock)
    pauses: list[float] = []
    try:
        assert mb._try_lock(probe)

        def release_on_first_pause(gap: float) -> None:
            pauses.append(gap)
            os.close(probe)          # the probe's instant is over

        monkeypatch.setattr(mb, "_pause", release_on_first_pause)
        assert mb._try_lock(starter, mb.PROBE_RETRIES), "the probe let go within the retries: this is not a running job"
        assert pauses == [mb.PROBE_GAP_S]
        # a holder that does not let go: every retry is spent, then it is a running job
        pauses.clear()
        holder = mb._open_lock(lock)
        try:
            other = mb._open_lock(lock)
            try:
                monkeypatch.setattr(mb, "_pause", pauses.append)
                os.close(starter)
                assert mb._try_lock(holder) and not mb._try_lock(other, mb.PROBE_RETRIES)
                assert len(pauses) == mb.PROBE_RETRIES
            finally:
                os.close(other)
        finally:
            os.close(holder)
    finally:
        for fd in (probe, starter):
            try:
                os.close(fd)
            except OSError:
                pass


def test_a_probe_that_meets_another_probes_hold_does_not_report_a_running_job_and_a_real_holder_still_does(tmp_path: Path,
                                                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    lock = tmp_path / "z.lock"
    other = mb._open_lock(lock)
    try:
        assert mb._try_lock(other)

        def let_go(_gap: float) -> None:
            os.close(other)

        monkeypatch.setattr(mb, "_pause", let_go)
        assert mb._held(lock) is False, "the other probe's hold lasted an instant"
    finally:
        try:
            os.close(other)
        except OSError:
            pass
    holder = mb._open_lock(lock)
    try:
        assert mb._try_lock(holder)
        monkeypatch.setattr(mb, "_pause", lambda _gap: None)
        assert mb._held(lock) is True
    finally:
        os.close(holder)


def _hold_a_probe_until_the_first_pause(lock: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A status probe's instant of holding *lock*: held now, let go when a starter first pauses between its tries."""
    fd = mb._open_lock(lock)
    assert mb._try_lock(fd)
    monkeypatch.setattr(mb, "_pause", lambda _gap: os.close(fd))


def test_launch_rides_out_a_probes_hold_and_starts_the_job(scratch: Scratch, monkeypatch: pytest.MonkeyPatch) -> None:
    scratch.directory.mkdir(mode=0o700)
    monkeypatch.setenv("STUB_REC", str(scratch.rec))
    monkeypatch.setenv("NX_LOCAL_HEAVY", "1")
    monkeypatch.setenv("TMPDIR", str(scratch.tmp))
    _hold_a_probe_until_the_first_pause(scratch.files.lock, monkeypatch)
    started = mb.launch(scratch.work, sys.executable, scratch.base, scratch.tip, scratch.tree, scratch.directory)
    assert started.pid is not None and "already running" not in started.line, started.line
    _wait(scratch.files.verdict.exists, "the job's verdict")
    assert _verdict(scratch)["result"] == "green"


def test_run_job_rides_out_a_probes_hold_when_it_takes_the_lock_itself(scratch: Scratch) -> None:
    """A child process (run_job blocks the signals of the thread it runs in, for good): the probe lets go on the job's first pause."""
    scratch.directory.mkdir(mode=0o700)
    code = ("import os, sys; from pathlib import Path; import stage0_meta_bg as mb; a = sys.argv\n"
            "fd = mb._open_lock(Path(a[6])); assert mb._try_lock(fd)\n"
            "mb._pause = lambda gap: os.close(fd)\n"
            "sys.exit(mb.run_job(Path(a[1]), a[2], a[3], a[4], Path(a[5]), Path(a[7]), Path(a[6])))")
    with open(scratch.files.log, "wb") as fh:
        done = subprocess.run([sys.executable, "-c", code, str(scratch.work), scratch.base, scratch.tip, scratch.tree, str(scratch.files.verdict),
                               str(scratch.files.lock), str(scratch.files.log)], stdin=subprocess.DEVNULL, stdout=fh, stderr=fh,
                              env={**scratch.env(), "PYTHONPATH": str(SCRIPTS)}, timeout=120, check=False)
    assert done.returncode == 0 and _verdict(scratch)["result"] == "green", done.returncode


def test_a_worktree_remove_that_hangs_does_not_hold_the_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The job reaches Tree._remove with its signals blocked: a git that never returns from `worktree remove` must not keep it there."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q"], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], cwd=repo, check=True)
    tip = subprocess.run([*git, "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    work = tmp_path / "work"
    work.mkdir()
    tree = gate.Tree(repo, tip, work)
    path = tree.__enter__()
    assert path.is_dir()
    monkeypatch.setenv("PATH", f"{_fake_git(tmp_path / 'fakebin', 'remove')}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("NX_PUSH_GIT_TIMEOUT_S", "1")
    started = time.monotonic()
    tree.__exit__(None, None, None)
    assert time.monotonic() - started < 40, "bounded by its own timeout, not the fake git's 120 s"
    assert not path.exists() and not tree.path.parent.exists(), "the directory goes even when git could not remove the worktree"


def test_a_class_a_job_that_starts_in_a_probes_instant_of_holding_its_lock_takes_it(scratch: Scratch, tmp_path: Path) -> None:
    """class_a_bg's own lock take (no fd handed over) rides out a probe too. The repo is not a git repository, so the job ends fast with an error
    verdict once it holds the lock; a job that left with EXIT_LOCKED would write none."""
    notrepo = tmp_path / "notrepo"
    notrepo.mkdir()
    files = mb.files_for(scratch.directory, scratch.tree, scratch.base, "class-a")
    scratch.directory.mkdir(mode=0o700)
    code = ("import os, sys; from pathlib import Path; import class_a_bg as cb; import stage0_meta_bg as meta; a = sys.argv\n"
            "fd = meta._open_lock(Path(a[5])); assert meta._try_lock(fd)\n"
            "meta._pause = lambda gap: os.close(fd)\n"
            "sys.exit(cb.run_job(Path(a[1]), a[2], a[2], a[3], Path(a[4]), Path(a[6]), Path(a[5]), None, '', ''))")
    with open(files.log, "wb") as fh:
        done = subprocess.run([sys.executable, "-c", code, str(notrepo), scratch.base, scratch.tree, str(files.verdict), str(files.lock), str(files.log)],
                              stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, env={**scratch.env(), "PYTHONPATH": str(SCRIPTS)}, timeout=120, check=False)
    assert done.returncode != mb.EXIT_LOCKED and files.verdict.exists(), (done.returncode, files.log.read_text()[-600:])
    assert "is held" not in files.log.read_text()


def test_starts_never_mistake_a_concurrent_status_probe_for_a_running_job(tmp_path: Path) -> None:
    """The real probe on another thread, hard: every start that rides it out gets the lock (a started lock is released again to go on)."""
    lock = tmp_path / "y.lock"
    mb._open_lock(lock)   # the file exists, as it does once a job has launched
    stop = threading.Event()
    probes = [0]

    def probe() -> None:
        while not stop.is_set():
            mb._held(lock)
            probes[0] += 1

    thread = threading.Thread(target=probe)
    thread.start()
    try:
        failures = 0
        for _ in range(150):
            fd = mb._open_lock(lock)
            try:
                if not mb._try_lock(fd, mb.PROBE_RETRIES):
                    failures += 1
            finally:
                os.close(fd)
    finally:
        stop.set()
        thread.join(timeout=20)
    assert probes[0] > 0 and failures == 0, f"{failures} of 150 starts took a probe for a running job over {probes[0]} probes"


# ── N6: the no-venv verdict says what to do ──────────────────────────────────

def test_the_no_venv_message_names_the_checkouts_own_venv(tmp_path: Path) -> None:
    bare = tmp_path / "bare"
    bare.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    absent = mb._venv_problem(repo, bare)
    assert absent and "no virtual environment" in absent and f"{repo / '.venv'} does not exist" in absent and "uv sync" in absent
    (repo / ".venv").mkdir()
    (repo / ".venv" / "pyvenv.cfg").write_text("home = /x\n")
    present = mb._venv_problem(repo, bare)
    assert present and f"{repo / '.venv'} exists" in present and "bin/python" in present
    good = tmp_path / "good"
    good.mkdir()
    (good / "pyvenv.cfg").write_text("home = /x\n")
    assert mb._venv_problem(repo, good) is None


# ── N6: the interpreter a linked worktree's push starts the job with ─────────

def _find_python(cwd: Path, path_dir: Path) -> subprocess.CompletedProcess:
    """Run git-push-develop.sh's own ``_check_python_ok`` and ``_check_python_find`` (cut out of the script) in *cwd*, with only git on PATH."""
    script = (Path(__file__).resolve().parents[2] / "scripts" / "git-push-develop.sh").read_text(encoding="utf-8")
    start, end = script.index("_check_python_ok() {"), script.index("# ── --plan")
    return subprocess.run(["/bin/bash", "-c", script[start:end] + "\n_check_python_find"], cwd=cwd, capture_output=True, text=True, check=False,
                          env={"PATH": str(path_dir), "HOME": str(cwd), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})


def _venv_python(root: Path) -> Path:
    py = root / ".venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    py.chmod(py.stat().st_mode | stat.S_IXUSR)
    return py


def test_a_linked_worktree_with_no_venv_starts_the_job_from_the_primary_checkouts_venv(tmp_path: Path) -> None:
    primary, wt = tmp_path / "primary", tmp_path / "wt"
    primary.mkdir()
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q"], cwd=primary, check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], cwd=primary, check=True)
    subprocess.run([*git, "worktree", "add", "-q", "--detach", str(wt)], cwd=primary, check=True)
    only_git = tmp_path / "bin"
    only_git.mkdir()
    (only_git / "git").symlink_to(shutil.which("git"))
    assert _find_python(wt, only_git).stdout == "", "no venv anywhere and no python3.x on PATH: nothing to start the job from"
    theirs = _venv_python(primary)
    found = _find_python(wt, only_git)
    assert found.returncode == 0 and found.stdout == str(theirs), found
    own = _venv_python(wt)
    assert _find_python(wt, only_git).stdout == str(own), "the worktree's own .venv still comes first"
    assert _find_python(primary, only_git).stdout == str(theirs)
