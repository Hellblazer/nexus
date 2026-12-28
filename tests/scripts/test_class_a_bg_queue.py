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
import shutil
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import _push_check_class_a as lib
import class_a_bg as cb
import stage0_handover as handover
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
    said = json.loads(verdict.read_text())
    stub = directory.parent / "labbin" / "lab-remote"
    reached = said["result"] != "superseded" and "flight lock" not in said.get("detail", "")      # else it ended before it chose a route
    _bg._stays_on_this_box(text, directory.parent, stub=stub if stub.exists() and "NX_LOCAL_HEAVY" not in os.environ and reached else None)
    return done.returncode, said, text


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


REPRODUCE = "reproduce: NX_TEST_T2_SUBSTRATE=none uv run python scripts/class_a_report.py"
OWED = "owed to the next class-A job"


def _mails_to(log: Path, to: str) -> list[str]:
    return [_bg._body(m) for m in _bg._mail(log) if f"mailbox/{to}" in m]


def _says(body: str, *, owed: bool) -> None:
    """The mail of a push that was not judged: its status says whether a later job owes it a report, and how to run the scan by hand."""
    assert REPRODUCE in body, body
    assert (OWED in body) is owed, body


# ── the bound and the queue cap ─────────────────────────────────────────────────────────────────────────────────────────


def test_time_before_the_start_line_does_not_count_against_the_run_bound_or_the_watchdog(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    """36 s before the start line, past the 30 s run bound and past flight wait + bound + margin (33 s), which is all the watchdog allowed before; then a
    short run. The checkout and the selection count against the bound: 30 s leaves room for a loaded host (20 s did not once, test_class_a_bg)."""
    nx_path, log = nx
    _lab_remote(tmp_path, monkeypatch, f"""\
        {DISPATCH}
        time.sleep(36)
        out({lib.START_LINE!r})
        out("1 passed")
        """)
    _env(monkeypatch, TIMEOUT=30, QUEUE_WAIT=90, QUEUE=1, MARGIN=2)
    code, verdict, text, _tip = _job(tmp_path, nx_path)
    assert verdict["result"] == "clean" and code == 0, f"{verdict}\n{text[-3000:]}"
    assert verdict["seconds"] >= 36 and not _bg._mail(log), verdict


def test_a_run_past_the_bound_after_its_start_line_is_a_timeout_and_owes_nothing(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, _log = nx
    _lab_remote(tmp_path, monkeypatch, f"{DISPATCH}\ntime.sleep(2)\nout({lib.START_LINE!r})\ntime.sleep(600)\n")
    _env(monkeypatch, TIMEOUT=30, QUEUE_WAIT=60)
    code, verdict, text, _tip = _job(tmp_path, nx_path)
    assert verdict["result"] == "timeout" and code == 1, f"{verdict}\n{text[-3000:]}"
    assert "30s bound" in verdict["detail"] and verdict["mail"] == "mailed", verdict
    (body,) = _mails_to(_log, "i7")
    _says(body, owed=False)
    assert "is not owed" in body, body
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
    _env(monkeypatch, TIMEOUT=RUN_BOUND_S, QUEUE_WAIT=5)
    started = time.monotonic()
    code, verdict, text, tip = _job(tmp_path, nx_path)
    assert verdict["result"] == "deferred" and code == 1, f"{verdict}\n{text[-3000:]}"
    assert time.monotonic() - started < RUN_BOUND_S - 10, f"the queue cap did not end the run; the {RUN_BOUND_S} s run bound did"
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
    _env(monkeypatch, TIMEOUT=30, QUEUE_WAIT=5)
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


#: The queue cap for the runs after a forced deferral. They start the real reporter at once, but a loaded CI host can take past the 3 s cap that forced
#: the deferral before the start line appears, and a second deferral there mails a note in place of the push's report (CI run 52120390230: 2 mails, not 3).
UNQUEUED_WAIT_S = 60
#: The run bound for a job whose verdict needs the real reporter to finish: the checkout, the selection and the reporter. A loaded CI shard ran them
#: about 20 times slower than a laptop (4 s) and passed a 60 s bound (CI run 52139345780: timeout at 73.5 s). With the queue cap above it stays
#: under the 200 s that ``_run`` gives the job.
RUN_BOUND_S = 120


def _unqueue(flag: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Let later runs start: drop *flag* and give them a queue cap they cannot hit and a run bound a loaded host fits in."""
    flag.unlink()
    _env(monkeypatch, QUEUE_WAIT=UNQUEUED_WAIT_S, TIMEOUT=RUN_BOUND_S)


def _deferred_then(tmp_path: Path, nx_path: str, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, str, str, str]:
    """A job for a push with offenders that ends deferred; ``(repo, directory, base, deferred tip, its tree)``. Later runs are not queued."""
    flag, _calls = _queued_or_run(tmp_path, monkeypatch)
    flag.touch()
    _env(monkeypatch, TIMEOUT=RUN_BOUND_S, QUEUE_WAIT=3)
    repo, base, deferred, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_FAILS})
    directory = _bg._private(tmp_path)
    code, verdict, text = _run(directory, repo, base, deferred, tree, nx_path, "i7")
    assert verdict["result"] == "deferred" and code == 1, f"{verdict}\n{text[-3000:]}"
    _unqueue(flag, monkeypatch)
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
    _env(monkeypatch, TIMEOUT=RUN_BOUND_S, QUEUE_WAIT=3)
    repo, base, deferred, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_FAILS})
    first, second = tmp_path / "wt-one", tmp_path / "wt-two"
    for path in (first, second):
        _bg._git("worktree", "add", "-q", "--detach", str(path), deferred, cwd=repo)
    directory = _bg._private(tmp_path)
    code, verdict, text = _run(directory, first, base, deferred, tree, nx_path, "i7")
    assert verdict["result"] == "deferred", f"{verdict}\n{text[-3000:]}"
    _unqueue(flag, monkeypatch)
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
    code, verdict, text = _run(directory, repo, deferred, tip, tree2, nx_path, "i7")
    assert verdict["result"] == "findings" and code == 0, f"{verdict}\n{text[-3000:]}"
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
    assert f"class-a report for {waited[:12]} did not finish (unverified)" in note, note
    _says(note, owed=True)
    assert "select_affected_tests.py --full-closure --base " + base in note, "no file list exists: the selection command"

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
    nx_path, log = nx
    _lab_remote(tmp_path, monkeypatch, body)
    code, verdict, text, tip = _job(tmp_path, nx_path)
    assert verdict["result"] == "unverified" and code == 1, f"{verdict}\n{text[-3000:]}"
    (note,) = _mails_to(log, "i7")
    assert f"class-a report for {tip[:12]} did not finish (unverified)" in note and verdict["mail"] == "mailed", (note, verdict)
    _says(note, owed=True)
    assert "tests/test_probe_a.py" in note, "the file list is known, so the reproduce line names it"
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
    _bg._stays_on_this_box(job_log.read_text(), tmp_path, stub=tmp_path / "labbin" / "lab-remote")
    assert [(e["tip"], e["why"]) for e in cb.read_owed(directory, repo)] == [(tip, "aborted")]
    (mail,) = _bg._mail(log)
    _says(_bg._body(mail), owed=True)
    assert "tests/test_probe_a.py" in _bg._body(mail), "stopped in the reporter: the reproduce line names the files"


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


# ── a partial run judges nothing ────────────────────────────────────────────────────────────────────────────────────────

IMPORT_ERROR = "import no_such_module_nexus_2jomg\n" + _bg.PROBE_CLEAN
ALL_SKIPPED = _bg._probe('pytest.skip("not here")')


def test_a_partial_run_keeps_an_owed_push_it_found_nothing_for_and_owes_its_own(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    """A collection error at the tip interrupts pytest: the owed push's offenders never ran, so it must stay owed."""
    nx_path, log = nx
    repo, directory, _base, deferred, _tree = _deferred_then(tmp_path, nx_path, monkeypatch)
    tip, tree2 = _commit(repo, {"tests/test_probe_b.py": IMPORT_ERROR}, "a push with a collection error")
    code, verdict, text = _run(directory, repo, deferred, tip, tree2, nx_path, "i9")
    assert verdict["result"] == "findings" and verdict["exit_code"] == 1 and code == 0, f"{verdict}\n{text[-3000:]}"
    assert [e["tip"] for e in cb.read_owed(directory, repo)] == [deferred, tip], f"{verdict}\n{text[-3000:]}"
    assert _owed_mails(log, "i7") == []
    (body,) = _mails_to(log, "i9")
    assert "PARTIAL" in body, body
    _says(body, owed=True)


def test_a_partial_run_that_found_an_owed_push_s_items_mails_and_drops_it_and_says_it_was_partial(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    _flag, _calls = _queued_or_run(tmp_path, monkeypatch)
    offender = _bg._probe(_bg.ONE_ITEM.replace("mod_a.py:1", "tests/test_probe_b.py:1"))
    repo, base, earlier, _tree = _bg._job_repo(tmp_path, {"tests/test_probe_b.py": offender})
    tip, tree2 = _commit(repo, {"tests/test_probe_a.py": ALL_SKIPPED}, "the floor's tests are all skipped")
    directory = _bg._private(tmp_path)
    cb.add_owed(directory, repo, {"tip": earlier, "base": base, "to": "i7", "at": time.time(), "why": "deferred"})
    code, verdict, text = _run(directory, repo, earlier, tip, tree2, nx_path, "i9")
    assert verdict["result"] == "findings" and verdict["exit_code"] == 1, f"{verdict}\n{text[-3000:]}"
    (owed,) = _owed_mails(log, "i7")
    assert "tests/test_probe_b.py:1" in owed and "PARTIAL" in owed and REPRODUCE in owed, owed
    assert owed.endswith(f"\n(run it in a checkout of {tip[:12]})"), "the reproduce line does not say which checkout"
    assert [e["tip"] for e in cb.read_owed(directory, repo)] == [tip], "the mailed entry goes; this partial push is owed"


def test_a_run_that_examined_too_little_and_listed_nothing_is_owed(tmp_path: Path, nx) -> None:
    nx_path, log = nx
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": ALL_SKIPPED})
    directory = _bg._private(tmp_path)
    code, verdict, text = _run(directory, repo, base, tip, tree, nx_path, "i7")
    assert verdict["result"] == "error" and code == 1, f"{verdict}\n{text[-3000:]}"
    (body,) = _mails_to(log, "i7")
    _says(body, owed=True)
    assert [(e["tip"], e["why"]) for e in cb.read_owed(directory, repo)] == [(tip, "error")]


# ── a mail is cut at the mailbox's limit, never its reproduce line ──────────────────────────────────────────────────────

#: Files whose reporter command alone is longer than a mail: the widest selection of the real tree is that long too.
WIDE = {f"tests/test_probe_wide_{n:02d}_{'x' * 120}.py": _bg.PROBE_CLEAN for n in range(30)}


def _offender(name: str) -> str:
    return _bg._probe(_bg.ONE_ITEM.replace("mod_a.py:1", f"{name}:1"))


def test_a_partial_report_over_the_widest_selection_keeps_its_items_and_a_whole_reproduce_line(tmp_path: Path, nx) -> None:
    nx_path, log = nx
    assert len(lib.reproduce(cb.gate.PYTEST_BASE, sorted(WIDE), [])) > cb.MAIL_BYTES, "the selection is not wide"
    repo, base, earlier, _tree = _bg._job_repo(tmp_path, {**WIDE, "tests/test_probe_b.py": _offender("tests/test_probe_b.py")})
    tip, tree2 = _commit(repo, {"tests/test_probe_a.py": ALL_SKIPPED, "tests/test_probe_c.py": _offender("tests/test_probe_c.py")}, "partial")
    directory = _bg._private(tmp_path)
    cb.add_owed(directory, repo, {"tip": earlier, "base": base, "to": "i7", "at": time.time(), "why": "deferred"})
    code, verdict, text = _run(directory, repo, earlier, tip, tree2, nx_path, "i9")
    assert verdict["result"] == "findings" and verdict["exit_code"] == 1, f"{verdict}\n{text[-3000:]}"
    # the owed mail reproduces the owed push's range, this push's mail the range its scan used (from the owed base); here both start at base
    for to, since, item in (("i7", base, "tests/test_probe_b.py:1"), ("i9", base, "tests/test_probe_c.py:1")):
        (body,) = _mails_to(log, to)
        line = "reproduce: " + cb.selection_command(since, tip)
        assert item in body and "PARTIAL" in body, body
        assert body.endswith(line), body
        assert body.index("PARTIAL") < body.index(item) < body.index(line), body


def test_a_note_over_the_widest_selection_carries_a_whole_reproduce_line(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    _lab_remote(tmp_path, monkeypatch, f"{DISPATCH}\nsys.exit(98)")
    repo, base, tip, tree = _bg._job_repo(tmp_path, WIDE)
    code, verdict, text = _run(_bg._private(tmp_path), repo, base, tip, tree, nx_path)
    assert verdict["result"] == "unverified" and code == 1, f"{verdict}\n{text[-3000:]}"
    (note,) = _mails_to(log, "i7")
    assert "reproduce: " + cb.selection_command(base, tip) in note, note


def test_a_report_too_long_for_a_mail_is_cut_above_its_reproduce_line(nx) -> None:
    nx_path, log = nx
    tip, again = "a" * 40, cb.selection_command("b" * 40, "a" * 40)
    items = [f"CLASS_A_ITEM test_x mod_{n}.py:1\tpatches os" for n in range(200)]
    body, _others = cb.findings_mail(tip, ["tests/test_x.py"], items, {"mod_0.py"}, "", again, set())
    assert cb.send_mail(nx_path, "i7", tip, body) == ""
    (sent,) = _mails_to(log, "i7")
    assert len(sent.encode()) <= cb.MAIL_BYTES and "mod_0.py:1" in sent and "...(cut)" in sent, sent
    assert sent.endswith("\nreproduce: " + again), sent[-600:]


#: An nx that KILLs the job which called it at the first "no report will be made" send while *flag* exists, delivering nothing.
_KILLS_THE_SENDER = '''\
#!{python}
import os, signal, sys
if os.path.exists({flag!r}) and sys.argv[1:3] == ["tuple", "out"] and "no report will be made" in sys.argv[sys.argv.index("--body") + 1]:
    os.remove({flag!r})
    os.kill(os.getppid(), signal.SIGKILL)
    sys.exit(1)
os.execv({nx!r}, [{nx!r}, *sys.argv[1:]])
'''


def test_a_job_killed_while_it_tells_a_push_it_is_no_longer_owed_leaves_it_to_be_told_again(tmp_path: Path, nx) -> None:
    nx_path, log = nx
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    later, _ = _commit(repo, {"tests/test_probe_b.py": _bg.PROBE_CLEAN}, "a push this job's tip predates")
    directory = _bg._private(tmp_path)
    cb.add_owed(directory, repo, {"tip": later, "base": tip, "to": "i8", "at": time.time() - 4 * 24 * 3600, "why": "deferred"})
    flag, killer = tmp_path / "kill-once", tmp_path / "killer-nx"
    flag.touch()
    killer.write_text(_KILLS_THE_SENDER.format(python=sys.executable, flag=str(flag), nx=nx_path))
    killer.chmod(0o755)
    command, job_log, _verdict = _command(directory, repo, base, tip, tree, str(killer), "i7")
    with job_log.open("ab") as fh:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, env=cb.gate._env(), start_new_session=True, timeout=200,
                              check=False)
    assert done.returncode == -signal.SIGKILL and not flag.exists(), f"the job was not killed at its send\n{job_log.read_text()[-3000:]}"
    assert _mails_to(log, "i8") == []
    code, verdict, text = _run(directory, repo, base, tip, tree, str(killer))
    assert verdict["result"] == "clean" and code == 0, f"{verdict}\n{text[-3000:]}"
    (gone,) = _mails_to(log, "i8")
    assert later[:12] in gone and "no report will be made" in gone, gone
    assert later not in cb.owed_path(directory, repo).read_text()


# ── one repository, several worktrees ───────────────────────────────────────────────────────────────────────────────────


def _two_worktrees(tmp_path: Path, repo: Path, at: str) -> tuple[Path, Path]:
    first, second = tmp_path / "wt-one", tmp_path / "wt-two"
    for path in (first, second):
        _bg._git("worktree", "add", "-q", "--detach", str(path), at, cwd=repo)
    return first, second


def _start(command: list[str], log: Path, cwd: Path) -> subprocess.Popen:
    """The job as a live process, with the worktree it was pushed from as its working directory, as the launcher starts it."""
    with log.open("ab") as fh:
        return subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, env=cb.gate._env(), start_new_session=True)


def _wait_started(log: Path) -> None:
    settle(lambda: "" if "# class-a job pid=" in log.read_text() else "the job has not started", 120, interval=0.1, what="the job's first line")


def test_a_job_from_one_worktree_waits_on_the_flight_lock_another_worktree_s_job_holds(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, _log = nx
    _flag, calls = _queued_or_run(tmp_path, monkeypatch)
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    first, second = _two_worktrees(tmp_path, repo, tip)
    directory = _bg._private(tmp_path)
    holder = meta._open_lock(cb.flight_path(directory, first))
    try:
        assert meta._try_lock(holder)
        _env(monkeypatch, QUEUE=2)
        code, verdict, text = _run(directory, second, base, tip, tree, nx_path)
    finally:
        os.close(holder)
    assert verdict["result"] == "unverified" and "held this repository's flight lock" in verdict["detail"], f"{verdict}\n{text[-3000:]}"
    assert code == 1 and not calls.exists()


def test_a_queued_job_is_superseded_by_a_newer_launch_from_another_worktree(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    repo, base, tip_a, tree_a = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    first, second = _two_worktrees(tmp_path, repo, tip_a)
    tip_b, tree_b = _commit(second, {"tests/test_probe_b.py": _bg.PROBE_CLEAN}, "the newer push, from the other worktree")
    directory = _bg._private(tmp_path)
    _env(monkeypatch, QUEUE=90)
    command, job_log, verdict = _command(directory, first, base, tip_a, tree_a, nx_path, "i7")
    holder = meta._open_lock(cb.flight_path(directory, first))
    job = None
    try:
        assert meta._try_lock(holder)
        job = _start(command, job_log, first)
        _wait_started(job_log)
        newer = cb.launch(second, sys.executable, tip_a, tip_b, tree_b, directory, nx_path, "i8")
        assert job.wait(timeout=200) == 0, job_log.read_text()[-3000:]
    finally:
        if job is not None:
            job.kill()
        os.close(holder)
    assert json.loads(verdict.read_text())["result"] == "superseded", job_log.read_text()[-3000:]
    (note,) = _mails_to(log, "i7")
    assert f"class-a report for {tip_a[:12]} did not finish (superseded)" in note, note
    _says(note, owed=True)
    assert _bg._wait(newer.files)["result"] == "clean"


def test_an_older_push_s_later_latest_note_does_not_supersede_a_newer_push(tmp_path: Path, nx) -> None:
    """The older launch finished writing latest.json after the newer one did: the newer tip is no ancestor of the older, so it runs."""
    nx_path, _log = nx
    repo, _base, older, _tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    newer, tree = _commit(repo, {"tests/test_probe_b.py": _bg.PROBE_CLEAN}, "the newer push")
    directory = _bg._private(tmp_path)
    handover.write_private_json(cb.latest_path(directory, repo), {"tip": older, "at": time.time() + 60})
    code, verdict, text = _run(directory, repo, older, newer, tree, nx_path)
    assert verdict["result"] == "clean" and code == 0, f"{verdict}\n{text[-3000:]}"


def test_a_push_whose_worktree_was_removed_while_its_job_waited_is_still_judged(tmp_path: Path, nx) -> None:
    """A one-shot worktree is removed after its push. The job runs the scripts of that worktree and has it as its working directory."""
    nx_path, log = nx
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_FAILS})
    pusher = tmp_path / "wt-gone"
    _bg._git("worktree", "add", "-q", "--detach", str(pusher), tip, cwd=repo)
    for script in (_bg.REPO_ROOT / "scripts").glob("*.py"):
        shutil.copy(script, pusher / "scripts" / script.name)
    directory = _bg._private(tmp_path)
    command, job_log, verdict = _command(directory, pusher, base, tip, tree, nx_path, "i7")
    command[1] = str(pusher / "scripts" / "class_a_bg.py")
    holder = meta._open_lock(cb.flight_path(directory, repo))
    job = None
    try:
        assert meta._try_lock(holder)
        job = _start(command, job_log, pusher)
        _wait_started(job_log)
        _bg._git("worktree", "remove", "--force", str(pusher), cwd=repo)
        os.close(holder)
        holder = -1
        code = job.wait(timeout=200)
    finally:
        if job is not None:
            job.kill()
        if holder >= 0:
            os.close(holder)
    said = json.loads(verdict.read_text())
    assert said["result"] == "findings" and said["items"] == 2 and code == 0, f"{said}\n{job_log.read_text()[-3000:]}"
    (body,) = _mails_to(log, "i7")
    assert "CLASS_A_ITEM test_probe_a tests/test_probe_a.py:2" in body and said["mail"] == "mailed", (body, said)


# ── an owed push is never dropped without a word ────────────────────────────────────────────────────────────────────────


def _block_owed(directory: Path, repo: Path) -> None:
    cb.owed_path(directory, repo).mkdir()          # the atomic rename onto a directory fails, so no entry can be written


def test_a_range_that_cannot_be_recorded_is_not_claimed_owed(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    flag, _calls = _queued_or_run(tmp_path, monkeypatch)
    flag.touch()
    _env(monkeypatch, TIMEOUT=RUN_BOUND_S, QUEUE_WAIT=3)
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    directory = _bg._private(tmp_path)
    _block_owed(directory, repo)
    code, verdict, text = _run(directory, repo, base, tip, tree, nx_path, "i7")
    assert verdict["result"] == "deferred" and "NOT recorded" in verdict.get("owed_error", ""), f"{verdict}\n{text[-3000:]}"
    (body,) = _mails_to(log, "i7")
    _says(body, owed=False)
    assert "could NOT be recorded" in body, body


def test_a_job_that_gave_up_on_the_lock_is_mailed_even_when_its_range_cannot_be_recorded(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    _queued_or_run(tmp_path, monkeypatch)
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    directory = _bg._private(tmp_path)
    _block_owed(directory, repo)
    holder = meta._open_lock(cb.flight_path(directory, repo))
    try:
        assert meta._try_lock(holder)
        _env(monkeypatch, QUEUE=2)
        code, verdict, text = _run(directory, repo, base, tip, tree, nx_path, "i7")
    finally:
        os.close(holder)
    assert verdict["result"] == "unverified" and verdict["mail"] == "mailed", f"{verdict}\n{text[-3000:]}"
    (body,) = _mails_to(log, "i7")
    _says(body, owed=False)


def test_an_owed_push_too_old_to_scan_is_told_no_report_will_be_made_and_kept_until_that_mail_is_sent(tmp_path: Path, nx,
                                                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    _queued_or_run(tmp_path, monkeypatch)
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    later, _ = _commit(repo, {"tests/test_probe_b.py": _bg.PROBE_CLEAN}, "a push this job's tip predates")
    directory = _bg._private(tmp_path)
    cb.add_owed(directory, repo, {"tip": later, "base": tip, "to": "i8", "at": time.time() - 4 * 24 * 3600, "why": "deferred"})
    monkeypatch.setenv("STUB_NX_TUPLE_EXIT", "1")
    _run(directory, repo, base, tip, tree, nx_path)
    assert later in cb.owed_path(directory, repo).read_text(), "the mail failed, so a later job tries again"
    log.write_text("")
    monkeypatch.delenv("STUB_NX_TUPLE_EXIT")
    code, verdict, text = _run(directory, repo, base, tip, tree, nx_path)
    assert verdict["result"] == "clean" and code == 0, f"{verdict}\n{text[-3000:]}"
    (gone,) = _mails_to(log, "i8")
    assert later[:12] in gone and "no report will be made" in gone and "3 days" in gone, gone
    assert f"--base {tip}" in gone and f"checkout of {later[:12]}" in gone, gone
    assert later not in cb.owed_path(directory, repo).read_text()


def test_the_owed_push_that_no_longer_fits_the_list_is_told_no_report_will_be_made(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    _queued_or_run(tmp_path, monkeypatch)
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    later = []
    for n in range(cb.OWED_KEEP + 1):
        _bg._git("commit", "-q", "--allow-empty", "-m", f"later {n}", cwd=repo)
        later.append(_bg._git("rev-parse", "HEAD", cwd=repo))
    directory = _bg._private(tmp_path)
    for n, sha in enumerate(later):
        cb.add_owed(directory, repo, {"tip": sha, "base": tip, "to": "i8", "at": time.time() - 100 + n, "why": "deferred"})
    code, verdict, text = _run(directory, repo, base, tip, tree, nx_path)
    assert verdict["result"] == "clean" and code == 0, f"{verdict}\n{text[-3000:]}"
    (gone,) = _mails_to(log, "i8")
    assert later[0][:12] in gone and "no report will be made" in gone, gone
    assert [e["tip"] for e in cb.read_owed(directory, repo)] == later[1:]


def test_a_relaunch_of_an_owed_push_whose_report_mail_fails_leaves_it_owed(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, _log = nx
    repo, directory, base, deferred, tree = _deferred_then(tmp_path, nx_path, monkeypatch)
    monkeypatch.setenv("STUB_NX_TUPLE_EXIT", "1")
    code, verdict, text = _run(directory, repo, base, deferred, tree, nx_path, "i7")
    assert verdict["result"] == "findings" and verdict["mail"].startswith("not mailed"), f"{verdict}\n{text[-3000:]}"
    assert [e["tip"] for e in cb.read_owed(directory, repo)] == [deferred]
