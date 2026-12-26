# SPDX-License-Identifier: AGPL-3.0-or-later
"""The class-A job, the lab queue and the pushes it owes a report (nexus-2jomg.2).

Time before the reporter's start line does not count against the job's run bound and has its own cap (``deferred``). A push that was not judged is
owed: the next class-A job of the repository, from whichever worktree, scans its range and mails it.

The real job process and real git repositories; only ``nx`` (test_class_a_bg's stand-in) and ``lab-remote`` are stubs. A ``lab-remote`` stub does
what the case needs before, or instead of, running the real reporter.
"""
from __future__ import annotations

import importlib.util
import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import _push_check_class_a as lib
import class_a_bg as cb
import stage0_meta_bg as meta
from tests._module_seam import setattr_in
from tests._settle import settle


def _load(name: str, file: str):  # noqa: ANN202 -- a module object
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


_bg = _load("_class_a_bg_helpers", "test_class_a_bg.py")
nx = _bg.nx

_STUB = '''\
#!{python}
import json, os, subprocess, sys, time

def err(line):
    print(line, file=sys.stderr, flush=True)

def out(line):
    print(line, flush=True)

argv = sys.argv[1:]
command = argv[argv.index("--") + 1:]
err("lab-remote: auto: qwent (chas 4/60 threads 6G free)")
{body}
'''

#: lab-remote's line before it runs the command: it echoes the whole command.
DISPATCH = 'err("lab-remote: qwent lab-s in lab-remote/nexus-class-a-stub: " + " ".join(command))'

#: Stays queued while *flag* exists; otherwise notes the command and runs the real reporter here, which prints the start line.
_QUEUED_OR_RUN = '''\
''' + DISPATCH + '''
if os.path.exists({flag!r}):
    err("lab-run: waiting for a lab-s grant on qwent (5s)")
    time.sleep(600)
run, j = [], 0
while j < len(command):
    if command[j:j + 3] == ["uv", "run", "python"]:
        run.append(sys.executable)
        j += 3
    else:
        run.append(command[j])
        j += 1
open({calls!r}, "a").write(json.dumps(command) + "\\n")
os.execvp(run[0], run)
'''


def _lab_remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    """Put a ``lab-remote`` stub that runs *body* on PATH, and take the remote route: no NX_LOCAL_HEAVY, no lab-run."""
    stub = tmp_path / "labbin" / "lab-remote"
    stub.parent.mkdir()
    stub.write_text(_STUB.format(python=sys.executable, body=textwrap.dedent(body)))
    stub.chmod(0o755)
    clean = os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep) if d and not (Path(d) / "lab-run").exists() and not (Path(d) / "lab-remote").exists())
    monkeypatch.setenv("PATH", f"{stub.parent}{os.pathsep}{clean}")
    monkeypatch.delenv("NX_LOCAL_HEAVY")


def _queued_or_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """``(the flag that keeps runs queued, the log of commands that ran)``, with the stub on PATH."""
    flag, calls = tmp_path / "queued", tmp_path / "calls.log"
    _lab_remote(tmp_path, monkeypatch, _QUEUED_OR_RUN.replace("{flag!r}", repr(str(flag))).replace("{calls!r}", repr(str(calls))))
    return flag, calls


def _env(monkeypatch: pytest.MonkeyPatch, **seconds: int) -> None:
    for name, value in seconds.items():
        monkeypatch.setenv(f"NX_CLASS_A_{name}_S", str(value))


def _command(directory: Path, repo: Path, base: str, tip: str, tree: str, nx_path: str, to: str) -> tuple[list[str], Path, Path]:
    log, verdict, lock = (directory / f"{tree[:12]}-{to}.{kind}" for kind in ("log", "verdict.json", "lock"))
    verdict.unlink(missing_ok=True)
    return ([sys.executable, str(_bg.REPO_ROOT / "scripts" / "class_a_bg.py"), "job", "--repo", str(repo), "--base", base, "--tip", tip, "--tree", tree,
             "--verdict", str(verdict), "--log", str(log), "--lock", str(lock), "--nx", nx_path, "--to", to], log, verdict)


def _run(directory: Path, repo: Path, base: str, tip: str, tree: str, nx_path: str, to: str = "i7") -> tuple[int, dict, str]:
    """``class_a_bg.py job`` as its own process with its output in the log, as the launcher starts it: ``(exit code, verdict, log)``."""
    command, log, verdict = _command(directory, repo, base, tip, tree, nx_path, to)
    with log.open("ab") as fh:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, env=cb.gate._env(), start_new_session=True, timeout=200, check=False)
    text = log.read_text()
    assert verdict.exists(), f"no verdict (exit {done.returncode}); the log ends:\n{text[-3000:]}"
    return done.returncode, json.loads(verdict.read_text()), text


def _job(tmp_path: Path, nx_path: str, **kw) -> tuple[int, dict, str, str]:
    """One job over a fresh repository: ``(exit code, verdict, log, tip)``."""
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN}, **kw)
    return (*_run(_bg._private(tmp_path), repo, base, tip, tree, nx_path), tip)


def _commit(repo: Path, files: dict[str, str], message: str) -> tuple[str, str]:
    _bg._write(repo, files)
    return _bg._commit_all(repo, message)


def _owed_mails(log: Path, to: str) -> list[str]:
    return [_bg._body(m) for m in _bg._mail(log) if f"mailbox/{to}" in m and "for your push" in _bg._body(m)]


def _ran(calls: Path) -> set[str]:
    """What the one command that ran was given."""
    (line,) = calls.read_text().splitlines()
    return set(json.loads(line))


# ── the bound and the queue cap ─────────────────────────────────────────────────────────────────────────────────────────


def test_time_before_the_start_line_does_not_count_against_the_run_bound_or_the_watchdog(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    """27 s before the start line, past the 20 s run bound and past flight wait + bound + margin (23 s), which is all the watchdog allowed before; then a
    short run. The bounds leave room for a loaded host to check out and select."""
    nx_path, log = nx
    _lab_remote(tmp_path, monkeypatch, f"""\
        {DISPATCH}
        time.sleep(27)
        out({lib.START_LINE!r})
        out("1 passed")
        """)
    _env(monkeypatch, TIMEOUT=20, QUEUE_WAIT=90, QUEUE=1, MARGIN=2)
    code, verdict, text, _tip = _job(tmp_path, nx_path)
    assert verdict["result"] == "clean" and code == 0, f"{verdict}\n{text[-3000:]}"
    assert verdict["seconds"] >= 27 and not _bg._mail(log), verdict


def test_a_run_past_the_bound_after_its_start_line_is_a_timeout_and_owes_nothing(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, _log = nx
    _lab_remote(tmp_path, monkeypatch, f"{DISPATCH}\ntime.sleep(2)\nout({lib.START_LINE!r})\ntime.sleep(600)\n")
    _env(monkeypatch, TIMEOUT=20, QUEUE_WAIT=60)
    code, verdict, text, _tip = _job(tmp_path, nx_path)
    assert verdict["result"] == "timeout" and code == 1, f"{verdict}\n{text[-3000:]}"
    assert "20s bound" in verdict["detail"] and verdict["mail"] == "mailed", verdict
    assert cb.read_owed(_bg._private(tmp_path), tmp_path / "repo") == []


def test_a_command_that_never_starts_is_deferred_with_a_note_to_reproduce_it_and_its_process_group_killed(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    """The start line's text inside lab-remote's echo of the command, or inside any longer line, does not start the clock."""
    nx_path, log = nx
    pidfile = tmp_path / "ssh.pid"
    _lab_remote(tmp_path, monkeypatch, f"""\
        err("lab-remote: qwent lab-s in x: env MARK=" + {lib.START_LINE!r} + " " + " ".join(command))
        out("lab-remote: " + {lib.START_LINE!r})
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        open({str(pidfile)!r}, "w").write(str(child.pid))
        time.sleep(600)
        """)
    _env(monkeypatch, TIMEOUT=60, QUEUE_WAIT=5)
    started = time.monotonic()
    code, verdict, text, tip = _job(tmp_path, nx_path)
    assert verdict["result"] == "deferred" and code == 1, f"{verdict}\n{text[-3000:]}"
    assert time.monotonic() - started < 55, "the queue cap did not end the run; the 60 s run bound did"
    assert "never started within the 5s queue cap" in verdict["detail"] and "nothing was judged" in verdict["detail"], verdict
    (mail,) = _bg._mail(log)
    body = _bg._body(mail)
    assert f"class-a report for {tip[:12]} did not finish (deferred)" in body and verdict["mail"] == "mailed"
    assert "reproduce: NX_TEST_T2_SUBSTRATE=none uv run python scripts/class_a_report.py" in body and "tests/test_probe_a.py" in body, body
    assert "owed to the next class-A job" in body, body
    _bg._wait_gone(int(pidfile.read_text()), "the stub's child, which goes with the process group")


def test_a_tip_whose_reporter_prints_no_start_line_has_the_whole_run_counted(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, _log = nx
    _lab_remote(tmp_path, monkeypatch, f"{DISPATCH}\ntime.sleep(600)\n")
    _env(monkeypatch, TIMEOUT=20, QUEUE_WAIT=5)
    old_reporter = (_bg.REPO_ROOT / "scripts" / "class_a_report.py").read_text().replace(lib.START_LINE, "NO_SUCH_LINE")
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN, "scripts/class_a_report.py": old_reporter})
    code, verdict, text = _run(_bg._private(tmp_path), repo, base, tip, tree, nx_path)
    assert verdict["result"] == "timeout" and code == 1, f"{verdict}\n{text[-3000:]}"


def test_the_reporter_prints_its_start_line_before_anything_else(tmp_path: Path) -> None:
    done = subprocess.run([sys.executable, str(_bg.REPO_ROOT / "scripts" / "class_a_report.py"), "--name", "x", "--min-tests", "1", "--",
                           str(tmp_path / "no-such-command")], capture_output=True, text=True, timeout=60, check=False, cwd=tmp_path)
    assert done.stdout.splitlines()[0] == lib.START_LINE, done.stdout


def test_the_start_watch_reads_only_whole_lines_after_its_mark(tmp_path: Path) -> None:
    log = tmp_path / "job.log"
    log.write_text(f"{lib.START_LINE}\n")             # before the mark: an earlier run's
    watch = cb.StartWatch(log, log.stat().st_size)

    def waiting_after(text: str) -> bool:
        with log.open("a") as fh:
            fh.write(text)
        return watch()

    assert waiting_after(f"$ lab-remote -- {lib.START_LINE}\nlab-run: waiting\n")
    assert waiting_after(lib.START_LINE[:7]), "a line still being written"
    assert not waiting_after(lib.START_LINE[7:] + "\r\n")
    assert not waiting_after("lab-run: waiting for a lab-s grant\n"), "once started, started"


def test_the_flight_wait_follows_the_run_bound_and_the_reaper_allows_for_the_queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("NX_CLASS_A_TIMEOUT_S", "NX_CLASS_A_QUEUE_S", "NX_CLASS_A_QUEUE_WAIT_S", "NX_CLASS_A_MARGIN_S"):
        monkeypatch.delenv(name, raising=False)
    for bound in (cb.JOB_TIMEOUT_S, 9000):
        _env(monkeypatch, TIMEOUT=bound)
        assert cb.queue_s() > bound + cb.queue_wait_s() + cb.margin_s(), "a waiter must not give up just before the holder ends"
    repo, *_ = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    monkeypatch.setattr(cb, "tmp_root", lambda: tmp_path)
    _env(monkeypatch, TIMEOUT=10, QUEUE=10, MARGIN=10, QUEUE_WAIT=1000)
    young = tmp_path / "class-a-job.queued"
    young.mkdir()
    then = time.time() - 600          # far past twice (flight wait + bound + margin), well inside a life that includes the grant queue
    os.utime(young, (then, then))
    cb.reap_stale(repo)
    assert young.exists(), "a job that may still be queued for its grant lost its directory"


# ── what is owed ────────────────────────────────────────────────────────────────────────────────────────────────────────


def _deferred_then(tmp_path: Path, nx_path: str, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, str, str, str]:
    """A job for a push with offenders that ends deferred; ``(repo, directory, base, deferred tip, its tree)``. Later runs are not queued."""
    flag, _calls = _queued_or_run(tmp_path, monkeypatch)
    flag.touch()
    _env(monkeypatch, TIMEOUT=60, QUEUE_WAIT=3)
    repo, base, deferred, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_FAILS})
    directory = _bg._private(tmp_path)
    code, verdict, text = _run(directory, repo, base, deferred, tree, nx_path, "i7")
    assert verdict["result"] == "deferred" and code == 1, f"{verdict}\n{text[-3000:]}"
    flag.unlink()
    return repo, directory, base, deferred, tree


def test_a_deferred_range_is_owed_the_next_job_scans_it_and_mails_the_deferred_push_its_items(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    repo, directory, _base, deferred, _tree = _deferred_then(tmp_path, nx_path, monkeypatch)
    tip, tree2 = _commit(repo, {"tests/test_probe_b.py": _bg.PROBE_CLEAN}, "next push")      # its own range reaches test_probe_b only
    code, verdict, text = _run(directory, repo, deferred, tip, tree2, nx_path, "i9")
    assert code == 0, f"{verdict}\n{text[-3000:]}"
    ran = _ran(tmp_path / "calls.log")
    assert {"tests/test_probe_a.py", "tests/test_probe_b.py"} <= ran, f"the deferred range's file was not scanned: {ran}"
    owed = _owed_mails(log, "i7")
    assert len(owed) == 1 and deferred[:12] in owed[0] and "deferred" in owed[0] and "superseded" not in owed[0], owed
    assert "tests/test_probe_a.py:2" in owed[0], owed[0]
    assert cb.read_owed(directory, repo) == [], "a completed scan clears what was owed"


def test_a_push_deferred_from_one_worktree_is_judged_by_the_next_job_from_another(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    flag, calls = _queued_or_run(tmp_path, monkeypatch)
    flag.touch()
    _env(monkeypatch, TIMEOUT=60, QUEUE_WAIT=3)
    repo, base, deferred, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_FAILS})
    first, second = tmp_path / "wt-one", tmp_path / "wt-two"
    for path in (first, second):
        _bg._git("worktree", "add", "-q", "--detach", str(path), deferred, cwd=repo)
    directory = _bg._private(tmp_path)
    code, verdict, text = _run(directory, first, base, deferred, tree, nx_path, "i7")
    assert verdict["result"] == "deferred", f"{verdict}\n{text[-3000:]}"
    flag.unlink()
    tip, tree2 = _commit(second, {"tests/test_probe_b.py": _bg.PROBE_CLEAN}, "the next push, from another worktree")
    code, verdict, text = _run(directory, second, deferred, tip, tree2, nx_path, "i9")
    assert code == 0, f"{verdict}\n{text[-3000:]}"
    assert "tests/test_probe_a.py" in _ran(calls), "the other worktree's job did not see what was owed"
    (owed,) = _owed_mails(log, "i7")
    assert "tests/test_probe_a.py:2" in owed, owed


def test_one_identity_gets_its_own_report_and_the_owed_one_under_different_nonces(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    repo, directory, _base, deferred, _tree = _deferred_then(tmp_path, nx_path, monkeypatch)
    tip, tree2 = _commit(repo, {"tests/test_probe_b.py": _bg._probe(_bg.ONE_ITEM.replace("mod_a.py:1", "tests/test_probe_b.py:1"))}, "next push")
    _run(directory, repo, deferred, tip, tree2, nx_path, "i7")
    nonces = [m[m.index("--nonce") + 1] for m in _bg._mail(log)]
    assert len(nonces) == 3 and len(set(nonces)) == 3, nonces          # the deferred note, this push's report, the owed report


def test_two_mails_in_one_second_have_different_nonces(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    setattr_in(monkeypatch, cb, "time.time", lambda: 1_000_000.0)
    assert cb.send_mail(nx_path, "i7", "a" * 40, "this push's report") == ""
    assert cb.send_mail(nx_path, "i7", "a" * 40, "an owed report") == ""
    first, second = [m[m.index("--nonce") + 1] for m in _bg._mail(log)]
    assert first != second


def test_an_owed_push_whose_mail_fails_stays_owed(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, _log = nx
    repo, directory, _base, deferred, _tree = _deferred_then(tmp_path, nx_path, monkeypatch)
    tip, tree2 = _commit(repo, {"tests/test_probe_b.py": _bg.PROBE_CLEAN}, "next push")
    monkeypatch.setenv("STUB_NX_TUPLE_EXIT", "1")
    code, verdict, text = _run(directory, repo, deferred, tip, tree2, nx_path, "i9")
    assert verdict["result"] == "findings" and verdict["owed_mail"][0].startswith("i7: not mailed"), f"{verdict}\n{text[-3000:]}"
    assert [e["tip"] for e in cb.read_owed(directory, repo)] == [deferred]


def test_a_relaunch_of_the_deferred_push_sends_it_no_second_report_and_clears_it(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    repo, directory, base, deferred, tree = _deferred_then(tmp_path, nx_path, monkeypatch)
    code, verdict, text = _run(directory, repo, base, deferred, tree, nx_path, "i7")
    assert verdict["result"] == "findings" and code == 0, f"{verdict}\n{text[-3000:]}"
    assert _owed_mails(log, "i7") == [] and cb.read_owed(directory, repo) == []


def test_a_job_that_gave_up_waiting_for_the_flight_lock_is_owed_and_the_next_job_scans_its_range(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    _flag, calls = _queued_or_run(tmp_path, monkeypatch)
    repo, base, waited, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_FAILS})
    directory = _bg._private(tmp_path)
    holder = meta._open_lock(cb.flight_path(directory, repo))       # another class-A job of this repository is running
    try:
        assert meta._try_lock(holder)
        _env(monkeypatch, QUEUE=2)
        code, verdict, text = _run(directory, repo, base, waited, tree, nx_path, "i7")
    finally:
        os.close(holder)
    assert verdict["result"] == "unverified" and code == 1 and not calls.exists(), f"{verdict}\n{text[-3000:]}"
    (note,) = [_bg._body(m) for m in _bg._mail(log)]
    assert f"class-a report for {waited[:12]} did not finish (unverified)" in note and "owed to the next class-A job" in note, note

    monkeypatch.delenv("NX_CLASS_A_QUEUE_S")
    tip, tree2 = _commit(repo, {"tests/test_probe_b.py": _bg.PROBE_CLEAN}, "next push")
    code, verdict, text = _run(directory, repo, waited, tip, tree2, nx_path, "i9")
    assert code == 0, f"{verdict}\n{text[-3000:]}"
    ran = _ran(calls)
    assert {"tests/test_probe_a.py", "tests/test_probe_b.py"} <= ran, f"the unjudged range's file was not scanned: {ran}"
    (owed,) = _owed_mails(log, "i7")
    assert waited[:12] in owed and "gave up waiting" in owed and "tests/test_probe_a.py:2" in owed, owed
    assert cb.read_owed(directory, repo) == [], "a completed scan clears what was owed"


@pytest.mark.parametrize("body", [
    pytest.param(f"{DISPATCH}\nsys.exit(98)", id="copy-held"),
    pytest.param(f"{DISPATCH}\nsys.exit(255)", id="ssh-failed"),
    pytest.param("sys.exit(1)", id="never-dispatched"),
])
def test_a_remote_run_that_judged_nothing_is_owed(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    nx_path, _log = nx
    _lab_remote(tmp_path, monkeypatch, body)
    code, verdict, text, tip = _job(tmp_path, nx_path)
    assert verdict["result"] == "unverified" and code == 1, f"{verdict}\n{text[-3000:]}"
    assert [(e["tip"], e["why"]) for e in cb.read_owed(_bg._private(tmp_path), tmp_path / "repo")] == [(tip, "unverified")]


def test_an_aborted_run_is_owed(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    _lab_remote(tmp_path, monkeypatch, f"{DISPATCH}\nout({lib.START_LINE!r})\nout('running')\ntime.sleep(600)\n")
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    directory = _bg._private(tmp_path)
    command, job_log, verdict = _command(directory, repo, base, tip, tree, nx_path, "i7")
    with job_log.open("ab") as fh:
        job = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, env=cb.gate._env(), start_new_session=True)
    try:
        settle(lambda: "" if "\nrunning\n" in job_log.read_text() else "the stub is not running yet", 120, interval=0.1, what="the job's run")
        job.send_signal(signal.SIGTERM)
        assert job.wait(timeout=120) == 128 + signal.SIGTERM
    finally:
        job.kill()
    assert json.loads(verdict.read_text())["result"] == "aborted"
    assert [(e["tip"], e["why"]) for e in cb.read_owed(directory, repo)] == [(tip, "aborted")]
    (mail,) = _bg._mail(log)
    assert "owed to the next class-A job" in _bg._body(mail)


def test_the_scan_starts_from_the_oldest_owed_base_whatever_order_the_pushes_were_recorded_in(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    """A deferred job records its range when it gives up, which can be after a newer push was superseded and recorded."""
    nx_path, _log = nx
    _flag, calls = _queued_or_run(tmp_path, monkeypatch)
    repo, base, older, _tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    newer, _ = _commit(repo, {"tests/test_probe_b.py": _bg.PROBE_CLEAN}, "newer push, superseded")
    tip, tree = _commit(repo, {"tests/test_probe_c.py": _bg.PROBE_CLEAN}, "the push that runs")
    directory = _bg._private(tmp_path)
    cb.add_owed(directory, repo, {"tip": newer, "base": older, "to": "i8", "at": time.time() - 100})
    cb.add_owed(directory, repo, {"tip": older, "base": base, "to": "i7", "at": time.time() - 50})
    code, verdict, text = _run(directory, repo, newer, tip, tree, nx_path, "i9")
    assert verdict["result"] == "clean" and code == 0, f"{verdict}\n{text[-3000:]}"
    ran = _ran(calls)
    assert {f"tests/test_probe_{x}.py" for x in "abc"} <= ran, f"an owed range was not scanned: {ran}"


def test_an_owed_push_whose_commits_are_gone_is_reported_and_removed_without_failing_the_job(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    _queued_or_run(tmp_path, monkeypatch)
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    directory = _bg._private(tmp_path)
    cb.add_owed(directory, repo, {"tip": "d" * 40, "base": "e" * 40, "to": "i8", "at": time.time(), "why": "deferred"})
    code, verdict, text = _run(directory, repo, base, tip, tree, nx_path)
    assert verdict["result"] == "clean" and code == 0, f"{verdict}\n{text[-3000:]}"
    assert verdict["owed_gone"] == ["d" * 40] and "d" * 40 in text
    (gone,) = _owed_mails(log, "i8")
    assert "d" * 12 in gone and "no report will be made" in gone, gone
    assert cb.read_owed(directory, repo) == []


def test_an_owed_push_this_tip_does_not_contain_stays_owed(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    _queued_or_run(tmp_path, monkeypatch)
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    later, _ = _commit(repo, {"tests/test_probe_b.py": _bg.PROBE_CLEAN}, "a push this job's tip predates")
    directory = _bg._private(tmp_path)
    cb.add_owed(directory, repo, {"tip": later, "base": tip, "to": "i8", "at": time.time(), "why": "deferred"})
    code, verdict, text = _run(directory, repo, base, tip, tree, nx_path)
    assert verdict["result"] == "clean" and code == 0, f"{verdict}\n{text[-3000:]}"
    assert [e["tip"] for e in cb.read_owed(directory, repo)] == [later] and not _bg._mail(log)
