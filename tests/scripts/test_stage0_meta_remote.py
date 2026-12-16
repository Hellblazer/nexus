# SPDX-License-Identifier: AGPL-3.0-or-later
"""The detached meta-tests job goes through lab-remote off a lab host (nexus-zzbtl.5).

The job used to run ``meta_tests.py run -- -n 4`` on the pushing laptop. Any ``-n`` run on a laptop goes through ``lab-remote`` (AGENTS.md), so
off a lab host the job now runs ``lab-remote -c lab-m --wait <min> -- uv run python scripts/meta_tests.py run --base <base> -- -n auto`` from a
worktree of the tip. The processes here are real: the real job, a scratch repo, and a fake ``lab-remote`` on PATH (a script that records its
argv and cwd and exits as told). Where a lab-remote exit says the run did not happen, the verdict is ``unverified``, never green or red.
"""
from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from test_stage0_meta_background import (  # noqa: F401 -- `scratch` is a fixture
    Scratch,
    _git,
    _start_job,
    _verdict,
    _wait,
    scratch,
)

import stage0_checks as s0
import stage0_handover as ho
import stage0_meta_bg as mb
from tests._child_process import pid_alive

FAKE = textwrap.dedent('''\
    #!{python}
    import json, os, pathlib, signal, sys, time
    rec = pathlib.Path(os.environ["FAKE_REC"])
    calls = json.loads(rec.read_text()) if rec.exists() else []
    calls.append({{"argv": sys.argv[1:], "cwd": os.getcwd(), "pid": os.getpid(), "marker": pathlib.Path("marker.txt").read_text(), "termed": False}})
    def save():
        rec.write_text(json.dumps(calls))
    mode = os.environ.get("FAKE_TERM", "exit")
    def on_term(signum, frame):
        calls[-1]["termed"] = True
        save()
        if mode == "exit":
            print("lab-remote: interrupted (exit 130)", flush=True)
            os._exit(130)
    signal.signal(signal.SIGTERM, on_term)      # before the record: a test that sees the record may send TERM at once
    save()
    if os.environ.get("FAKE_REFUSE"):           # lab-remote's own refusal: the command never reaches a host (nothing is printed in the form of the dispatch line)
        print(os.environ["FAKE_REFUSE"], file=sys.stderr, flush=True)
        sys.exit(int(os.environ.get("FAKE_EXIT", "2")))
    print("lab-remote: chas lab-m in lab-remote/nexus-meta-tests-1234abcd: uv run python scripts/meta_tests.py", file=sys.stderr, flush=True)   # the line lab-remote prints just before it runs the command
    if os.environ.get("FAKE_SELF_KILL"):
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        os.kill(os.getpid(), int(os.environ["FAKE_SELF_KILL"]))
    hold, give_up = os.environ.get("FAKE_HOLD"), time.monotonic() + 120    # a test that fails early must not leave this waiting for ever
    while hold and not os.path.exists(hold) and time.monotonic() < give_up:
        time.sleep(0.05)
    print(os.environ.get("FAKE_OUT", "meta-tests ran in 1.0s (exit 0)"), flush=True)
    sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
    ''')

MINIMAL_PATH = "/usr/bin:/bin"


def _fakebin(s: Scratch, *, lab_remote: bool = True, lab_run: bool = False) -> Path:
    bin_dir = s.tmp.parent / "fakebin"
    bin_dir.mkdir(exist_ok=True)
    for name, wanted, body in (("lab-remote", lab_remote, FAKE.format(python=sys.executable)), ("lab-run", lab_run, "#!/bin/sh\nexit 0\n")):
        path = bin_dir / name
        path.unlink(missing_ok=True)
        if wanted:
            path.write_text(body)
            path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def _env(s: Scratch, *, lab_remote: bool = True, lab_run: bool = False, **extra: str) -> dict[str, str]:
    """A laptop's environment: PATH holds the fake tools and the system's, no real lab-run, NX_LOCAL_HEAVY unset."""
    env = s.env(PATH=f"{_fakebin(s, lab_remote=lab_remote, lab_run=lab_run)}:{MINIMAL_PATH}", FAKE_REC=str(s.tmp.parent / "fake.json"), **extra)
    env.pop("NX_LOCAL_HEAVY", None)
    return env


def _run(s: Scratch, env: dict[str, str]) -> subprocess.CompletedProcess:
    s.directory.mkdir(mode=0o700, exist_ok=True)
    with open(s.files.log, "wb") as fh:
        return subprocess.run(s.job_argv(), stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, env=env, timeout=120, check=False)


def _calls(s: Scratch) -> list[dict]:
    path = s.tmp.parent / "fake.json"
    return json.loads(path.read_text()) if path.exists() else []


def _command(base: str, wait: int = 15) -> list[str]:
    return ["-c", "lab-m", "--wait", str(wait), "--", "uv", "run", "python", "scripts/meta_tests.py", "run", "--base", base, "--", "-n", "auto"]


# ── the route ────────────────────────────────────────────────────────────────

def test_off_a_lab_host_the_job_runs_lab_remote_from_the_tips_worktree_and_an_exit_zero_is_green(scratch: Scratch) -> None:
    before = scratch.worktrees()
    assert _run(scratch, _env(scratch)).returncode == 0
    (call,) = _calls(scratch)
    assert call["argv"] == _command(scratch.base), "lab-m, a wait of half the 30 minute bound, no --host, and the meta-tests' own -n auto"
    assert call["marker"] == "tip", "run from a worktree of the tip, not the dirty live checkout"
    assert Path(call["cwd"]).resolve() != scratch.work.resolve()
    assert not scratch.rec.exists(), "meta_tests.py did not run here: the laptop ran no pytest"
    v = _verdict(scratch)
    assert v["result"] == "green" and v["exit_code"] == 0 and v["tip"] == scratch.tip
    assert "$ " in scratch.files.log.read_text() and "lab-remote" in scratch.files.log.read_text()
    assert scratch.worktrees() == before and scratch.leftovers() == [], "the tip's worktree is gone when the job ends"


def test_a_real_failure_in_the_remote_run_is_red_with_the_tail_of_its_output(scratch: Scratch) -> None:
    assert _run(scratch, _env(scratch, FAKE_EXIT="1", FAKE_OUT="FAILED tests/x.py::t\n1 failed")).returncode == 1
    v = _verdict(scratch)
    assert v["result"] == "red" and v["exit_code"] == 1 and "exited 1" in v["detail"] and "1 failed" in v["detail"]


def test_an_exit_zero_with_no_verdict_line_is_red_remotely_as_it_is_locally(scratch: Scratch) -> None:
    _run(scratch, _env(scratch, FAKE_OUT="nothing to say"))
    assert _verdict(scratch)["result"] == "red"


@pytest.mark.parametrize("code, why", [(98, "another run holds"), (97, "copy is missing"), (75, "refused"), (255, "ssh or the sync"),
                                       (130, "interrupted"), (137, "killed")])
def test_a_lab_remote_exit_that_means_the_run_did_not_happen_is_unverified_not_green_or_red(scratch: Scratch, code: int, why: str) -> None:
    _run(scratch, _env(scratch, FAKE_EXIT=str(code), FAKE_OUT="lab-remote: something went wrong"))
    v = _verdict(scratch)
    assert v["result"] == "unverified" and v["exit_code"] == code, v
    assert why in v["detail"] and f"lab-remote exited {code}" in v["detail"]
    assert f"lab-remote -c lab-m -- uv run python scripts/meta_tests.py run --base {scratch.base} -- -n auto" in v["detail"], "the line to run by hand"
    assert "something went wrong" in v["detail"], "and lab-remote's own words"


def test_no_lab_remote_on_path_is_unverified_and_no_worktree_is_made(scratch: Scratch) -> None:
    before = scratch.worktrees()
    _run(scratch, _env(scratch, lab_remote=False))
    v = _verdict(scratch)
    assert v["result"] == "unverified" and v["exit_code"] is None
    assert "lab-remote is not on PATH" in v["detail"] and "NX_LOCAL_HEAVY=1" in v["detail"]
    assert scratch.worktrees() == before and not _calls(scratch) and not scratch.rec.exists()


def test_a_run_past_the_time_bound_is_unverified_the_remote_run_is_stopped_and_the_job_does_not_wait_on_it(scratch: Scratch) -> None:
    """A slow queue behind CI is not a failing test. The job TERMs lab-remote, which closes its ssh so the host ends the command."""
    done = _run(scratch, _env(scratch, FAKE_HOLD=str(scratch.release), NX_STAGE0_META_TIMEOUT_S="1"))
    assert done.returncode == 1
    v = _verdict(scratch)
    assert v["result"] == "unverified" and "ran past 1s" in v["detail"]
    (call,) = _calls(scratch)
    assert call["termed"] is True, "lab-remote was asked to end (TERM), which is what makes it close the ssh"
    assert call["argv"][:4] == ["-c", "lab-m", "--wait", "1"], "the wait is half the bound, at least one minute"
    _wait(lambda: not pid_alive(call["pid"]), "the stopped lab-remote to be gone")


def test_on_a_lab_host_and_with_the_opt_out_the_run_stays_local_at_four_workers(scratch: Scratch) -> None:
    for kind, make in (("lab-run on PATH", lambda: _env(scratch, lab_run=True)), ("NX_LOCAL_HEAVY=1", lambda: {**_env(scratch), "NX_LOCAL_HEAVY": "1"})):
        scratch.rec.unlink(missing_ok=True)
        assert _run(scratch, make()).returncode == 0, kind
        rec = json.loads(scratch.rec.read_text())
        assert rec["argv"][-3:] == ["--", "-n", "4"] and rec["marker"] == "tip", kind
        assert _verdict(scratch)["result"] == "green"
        assert not _calls(scratch), f"{kind}: lab-remote was not called"


@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGTERM])
def test_a_lab_remote_killed_by_a_signal_is_unverified_not_red(scratch: Scratch, sig: signal.Signals) -> None:
    """Popen reports a signal death as a negative code, which is not a pytest exit."""
    _run(scratch, _env(scratch, FAKE_SELF_KILL=str(int(sig)), FAKE_TERM="default"))
    v = _verdict(scratch)
    assert v["result"] == "unverified" and v["exit_code"] == -int(sig) and f"lab-remote exited -{int(sig)}" in v["detail"] and "killed" in v["detail"]


@pytest.mark.parametrize("code", [1, 2])
def test_a_lab_remote_exit_1_or_2_that_never_dispatched_the_command_is_unverified(scratch: Scratch, code: int) -> None:
    """lab-remote prints ``lab-remote: <host> <class> in <dir>: <command>`` just before it runs the command. Exit 1 or 2 without that line is
    lab-remote's own refusal (a usage error, a bad --fetch, an unknown host, a crash), not the meta-tests' verdict."""
    _run(scratch, _env(scratch, FAKE_EXIT=str(code), FAKE_REFUSE="lab-remote: unknown host nowhere; one of chas, qwent or all"))
    v = _verdict(scratch)
    assert v["result"] == "unverified" and v["exit_code"] == code, v
    assert "never dispatched" in v["detail"] and "unknown host nowhere" in v["detail"]


def test_exit_1_after_the_dispatch_line_is_still_a_real_failure(scratch: Scratch) -> None:
    _run(scratch, _env(scratch, FAKE_EXIT="1", FAKE_OUT="1 failed"))
    assert _verdict(scratch)["result"] == "red", "the command ran: a test run's exit 1 stays red"


# ── the worktree and its host copy ───────────────────────────────────────────

def test_every_run_uses_the_same_worktree_path_so_the_host_keeps_one_copy_and_its_venv(scratch: Scratch) -> None:
    """lab-remote names a host copy by the worktree's path (<basename>-<hash of laptop:path>). A new temp path per run would send the whole tree and
    build a .venv on the pool host for every push; the job uses one path per repository, made and removed around each run."""
    env = _env(scratch)
    _run(scratch, env)
    _run(scratch, env)
    first, second = _calls(scratch)
    assert first["cwd"] == second["cwd"] and Path(first["cwd"]).name == "nexus-meta-tests"
    assert not Path(first["cwd"]).exists(), "removed after each run: a worktree entry is not left to prune"
    assert Path(first["cwd"]).is_relative_to(scratch.directory.resolve()), "inside the private directory"


def test_a_job_whose_slot_is_in_use_takes_a_path_of_its_own_and_still_runs(scratch: Scratch) -> None:
    scratch.directory.mkdir(mode=0o700, exist_ok=True)
    lock_path, _tree_path = mb.remote_slot(scratch.directory, scratch.work)
    lock_path.parent.mkdir(mode=0o700, parents=True)
    fd = mb._open_lock(lock_path)
    try:
        assert mb._try_lock(fd)
        assert _run(scratch, _env(scratch)).returncode == 0
    finally:
        os.close(fd)
    (call,) = _calls(scratch)
    assert Path(call["cwd"]).name == "tree" and Path(call["cwd"]).name != "nexus-meta-tests", "a unique worktree, as before"
    assert _verdict(scratch)["result"] == "green"


def test_a_worktree_left_by_a_killed_job_at_the_slot_path_is_replaced(scratch: Scratch) -> None:
    scratch.directory.mkdir(mode=0o700, exist_ok=True)
    _lock, tree_path = mb.remote_slot(scratch.directory, scratch.work)
    subprocess.run(["git", "-C", str(scratch.work), "worktree", "add", "-q", "--detach", str(tree_path), scratch.base], check=True, capture_output=True)
    assert _run(scratch, _env(scratch)).returncode == 0
    (call,) = _calls(scratch)
    assert call["marker"] == "tip" and Path(call["cwd"]).name == "nexus-meta-tests"


# ── signals ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_signal_ends_the_job_with_an_aborted_verdict_and_asks_lab_remote_to_end_the_remote_run(scratch: Scratch, sig: signal.Signals) -> None:
    before = scratch.worktrees()
    job = _start_job(scratch, _env(scratch, FAKE_HOLD=str(scratch.release)), inherit_ignored=True)
    try:
        _wait(lambda: bool(_calls(scratch)), "the fake lab-remote to start under the job")
        job.send_signal(sig)
        assert job.wait(timeout=60) == 128 + sig
    finally:
        if job.poll() is None:
            job.kill()
            job.wait()
    (call,) = _calls(scratch)
    assert call["termed"] is True, "TERM first: lab-remote closes its ssh and the host side ends the command"
    _wait(lambda: not pid_alive(call["pid"]), "lab-remote to be gone")
    v = _verdict(scratch)
    assert v["result"] == "aborted" and "signal" in v["detail"]
    assert scratch.worktrees() == before and scratch.leftovers() == []


def test_a_lab_remote_that_ignores_term_is_killed_after_the_grace_period(scratch: Scratch) -> None:
    job = _start_job(scratch, _env(scratch, FAKE_HOLD=str(scratch.release), FAKE_TERM="ignore", NX_STAGE0_META_STOP_S="1"))
    try:
        _wait(lambda: bool(_calls(scratch)), "the fake lab-remote to start under the job")
        job.send_signal(signal.SIGTERM)
        assert job.wait(timeout=60) == 128 + signal.SIGTERM
    finally:
        if job.poll() is None:
            job.kill()
            job.wait()
    (call,) = _calls(scratch)
    assert call["termed"] is True
    _wait(lambda: not pid_alive(call["pid"]), "the stuck lab-remote to be killed")
    assert _verdict(scratch)["result"] == "aborted"


# ── the advisory ─────────────────────────────────────────────────────────────

def test_the_advisory_shows_an_unverified_job_as_unverified(tmp_path: Path) -> None:
    d = tmp_path / "d"
    files = mb.files_for(d, "a" * 40, "b" * 40)
    assert ho.write_private_json(files.start, {"tip": "t", "tree": "a" * 40, "base": "b" * 40, "pid": 1, "started": 1.0})
    assert ho.write_private_json(files.verdict, {"tip": "t", "tree": "a" * 40, "base": "b" * 40, "result": "unverified"})
    assert "result=unverified " in mb.last_background_line(d)


# ── the hand run's inline leg uses the same route ────────────────────────────

def _inline(s: Scratch, monkeypatch: pytest.MonkeyPatch, *, clean: bool, head_is_tip: bool = True, lab_remote: bool = True, lab_run: bool = False,
            **env: str) -> s0.LegResult:
    """stage 0's meta-tests leg, inline (no --meta-background), on the scratch repo, with a laptop's PATH and the fake lab-remote."""
    for key, value in _env(s, lab_remote=lab_remote, lab_run=lab_run, **env).items():
        if key in ("PATH", "STUB_REC", "NX_STAGE0_TIMEOUT_S") or key.startswith("FAKE_"):
            monkeypatch.setenv(key, value)
    monkeypatch.delenv("NX_LOCAL_HEAVY", raising=False)
    s.directory.mkdir(mode=0o700, exist_ok=True)
    tip_tree = s.tmp.parent / "tip-tree"
    if not tip_tree.exists():
        _git("worktree", "add", "-q", "--detach", str(tip_tree), s.tip, cwd=s.work)
    ctx = s0.Ctx(repo=s.work, tree=tip_tree, base=s.base, tip=s.tip, base_sha=s.base, tree_sha=s.tree, paths={"marker.txt"}, python=sys.executable,
                 clean=clean, head_is_tip=head_is_tip, artifact_dir=s.directory)
    leg = next(leg for leg in s0.build_legs(ctx)[0] if leg.name == "meta-tests")
    return s0.run_leg(leg, ctx)


def test_inline_on_a_laptop_a_clean_checkout_at_the_tip_runs_lab_remote_from_the_checkout(scratch: Scratch, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _inline(scratch, monkeypatch, clean=True)
    assert result.ok and not result.unverified, result.detail
    (call,) = _calls(scratch)
    assert call["argv"] == _command(scratch.base, wait=7), "lab-m, no --host, -n auto; the wait is half the leg's 900 s bound"
    assert Path(call["cwd"]).resolve() == scratch.work.resolve(), "the checkout the leg judges"
    assert not scratch.rec.exists(), "meta_tests.py did not run on this machine"


@pytest.mark.parametrize("clean, head_is_tip", [(False, True), (True, False)])
def test_inline_a_dirty_checkout_or_one_not_at_the_tip_uses_the_jobs_slot_worktree_of_the_tip(scratch: Scratch, monkeypatch: pytest.MonkeyPatch, clean: bool,
                                                                                            head_is_tip: bool) -> None:
    before = scratch.worktrees()
    result = _inline(scratch, monkeypatch, clean=clean, head_is_tip=head_is_tip)
    assert result.ok and not result.detail.startswith("UNVERIFIED"), result.detail
    (call,) = _calls(scratch)
    assert call["marker"] == "tip" and Path(call["cwd"]).name == "nexus-meta-tests", "the tip's worktree at the job's fixed path, not the dirty checkout"
    assert Path(call["cwd"]).resolve() == mb.remote_slot(scratch.directory, scratch.work)[1].resolve()
    assert len(scratch.worktrees()) == len(before) + 1, "only the test's own tip-tree worktree is left: the slot worktree was removed"


def test_inline_a_real_failure_is_red_and_an_exit_zero_with_no_verdict_line_is_red(scratch: Scratch, monkeypatch: pytest.MonkeyPatch) -> None:
    failed = _inline(scratch, monkeypatch, clean=True, FAKE_EXIT="1", FAKE_OUT="1 failed")
    assert not failed.ok and not failed.unverified and "exited 1" in failed.detail and "1 failed" in failed.detail
    silent = _inline(scratch, monkeypatch, clean=True, FAKE_EXIT="0", FAKE_OUT="nothing to say")
    assert not silent.ok and not silent.unverified and "without a verdict line" in silent.detail


@pytest.mark.parametrize("code", [98, 97, 75, 255, 130, 137])
def test_inline_a_lab_remote_that_did_not_run_it_is_unverified_never_red(scratch: Scratch, monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    result = _inline(scratch, monkeypatch, clean=True, FAKE_EXIT=str(code), FAKE_OUT="lab-remote: something went wrong")
    assert not result.ok and result.unverified, "neither green nor red"
    assert f"lab-remote exited {code}" in result.detail and "something went wrong" in result.detail
    text = s0.render_report(s0.Ctx(repo=scratch.work, tree=scratch.work, base="b", tip="t", base_sha="b", tree_sha="e", paths=set(), python="p"),
                            {"meta-tests": result}, {}, 1.0, "enforce", [])
    assert "PUSH_STAGE0_UNVERIFIED" in text and s0.verdict({"meta-tests": result}, True) == s0.EXIT_OK, "--enforce does not refuse on it"


def test_inline_with_no_lab_remote_on_path_is_unverified_and_runs_nothing(scratch: Scratch, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _inline(scratch, monkeypatch, clean=True, lab_remote=False)
    assert result.unverified and not result.ok and "lab-remote is not on PATH" in result.detail and "NX_LOCAL_HEAVY=1" in result.detail
    assert not _calls(scratch) and not scratch.rec.exists()


def test_inline_past_the_legs_bound_is_unverified_and_the_run_is_stopped(scratch: Scratch, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _inline(scratch, monkeypatch, clean=True, FAKE_HOLD=str(scratch.release), NX_STAGE0_TIMEOUT_S="1")
    assert result.unverified and not result.ok and "ran past 1s" in result.detail
    (call,) = _calls(scratch)
    assert call["argv"][:4] == ["-c", "lab-m", "--wait", "1"]
    _wait(lambda: not pid_alive(call["pid"]), "the stopped lab-remote to be gone")


@pytest.mark.parametrize("how", ["lab-run on PATH", "NX_LOCAL_HEAVY=1"])
def test_inline_on_a_lab_host_or_with_the_opt_out_stays_local_at_four_workers(scratch: Scratch, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    seen: list[list[str]] = []

    def fake_exec(argv, cwd, cost, extra_env=None):  # noqa: ANN001
        seen.append(list(argv))
        return (0, json.dumps({"always": {}, "selected": {"t.py": "x"}, "known": 9, "changed": ["x"]})) if argv[2] == "select" else (0, "meta-tests ran in 1s (exit 0)\n")

    monkeypatch.setattr(s0, "_exec", fake_exec)
    for key, value in _env(scratch, lab_run=how == "lab-run on PATH").items():
        if key in ("PATH", "FAKE_REC"):
            monkeypatch.setenv(key, value)
    if how == "NX_LOCAL_HEAVY=1":
        monkeypatch.setenv("NX_LOCAL_HEAVY", "1")
    else:
        monkeypatch.delenv("NX_LOCAL_HEAVY", raising=False)
    ctx = s0.Ctx(repo=scratch.work, tree=scratch.work, base=scratch.base, tip=scratch.tip, base_sha=scratch.base, tree_sha=scratch.tree, paths={"x"},
                 python=sys.executable)
    result = s0.run_leg(next(leg for leg in s0.build_legs(ctx)[0] if leg.name == "meta-tests"), ctx)
    assert result.ok, result.detail
    (run,) = [a for a in seen if a[2] == "run"]
    # lab-remote's host copy lives under ~/lab-remote/, so the interpreter's path can hold the word: check for the tool, not the substring.
    assert run[-3:] == ["--", "-n", "4"] and not any(Path(a).name == "lab-remote" for a in run) and not _calls(scratch)


@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGTERM])
def test_inline_a_lab_remote_killed_by_a_signal_is_unverified(scratch: Scratch, monkeypatch: pytest.MonkeyPatch, sig: signal.Signals) -> None:
    result = _inline(scratch, monkeypatch, clean=True, FAKE_SELF_KILL=str(int(sig)), FAKE_TERM="default")
    assert result.unverified and not result.ok and f"lab-remote exited -{int(sig)}" in result.detail


def test_inline_exit_2_with_a_lab_remote_refusal_line_is_unverified(scratch: Scratch, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _inline(scratch, monkeypatch, clean=True, FAKE_EXIT="2", FAKE_REFUSE="lab-remote: --fetch x: give a path inside the worktree")
    assert result.unverified and not result.ok and "never dispatched" in result.detail


# ── NX_LOCAL_HEAVY is "1", as tests/conftest.py reads it ─────────────────────

@pytest.mark.parametrize("value, local", [("1", True), (" 1 ", True), ("0", False), ("", False), ("true", False), ("yes", False)])
def test_nx_local_heavy_counts_only_when_it_is_exactly_one(scratch: Scratch, monkeypatch: pytest.MonkeyPatch, value: str, local: bool) -> None:
    monkeypatch.setenv("PATH", f"{_fakebin(scratch)}:{MINIMAL_PATH}")
    monkeypatch.setenv("NX_LOCAL_HEAVY", value)
    assert (mb.meta_route()[0] == "local") is local, "the job and the inline leg"
    ctx = s0.Ctx(repo=scratch.work, tree=scratch.work, base="b", tip="t", base_sha="b", tree_sha="e", paths=set(), python="p")
    assert (s0.java_route(ctx) == "local") is local, "the Java leg"
