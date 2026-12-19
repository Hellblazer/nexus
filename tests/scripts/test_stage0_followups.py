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
import sys
import subprocess
import threading
import time
from pathlib import Path

import pytest
from test_stage0_meta_background import (  # noqa: F401 -- `scratch` is a fixture
    Scratch,
    _verdict,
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

def test_the_no_venv_message_names_the_checkouts_own_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bare = tmp_path / "bare"
    bare.mkdir()
    monkeypatch.setattr(mb.sys, "prefix", str(bare))
    repo = tmp_path / "repo"
    repo.mkdir()
    absent = mb._venv_problem(repo)
    assert absent and "no virtual environment" in absent and f"{repo / '.venv'} does not exist" in absent and "uv sync" in absent
    (repo / ".venv").mkdir()
    (repo / ".venv" / "pyvenv.cfg").write_text("home = /x\n")
    present = mb._venv_problem(repo)
    assert present and f"{repo / '.venv'} exists" in present and "bin/python" in present
    good = tmp_path / "good"
    good.mkdir()
    (good / "pyvenv.cfg").write_text("home = /x\n")
    monkeypatch.setattr(mb.sys, "prefix", str(good))
    assert mb._venv_problem(repo) is None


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
