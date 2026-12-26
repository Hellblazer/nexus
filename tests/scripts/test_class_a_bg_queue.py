# SPDX-License-Identifier: AGPL-3.0-or-later
"""The class-A job and lab-run's grant queue (nexus-2jomg.2): time spent waiting for a grant does not count against the job's run bound, and a run still
queued at the queue cap ends ``deferred``.

The real job process and real git repositories; only ``nx`` (test_class_a_bg's stand-in) and ``lab-remote`` are stubs. The ``lab-remote`` stub prints
lab-run's own wait lines, as lab-run writes them to stderr, and then whatever the case needs.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import class_a_bg as cb
import stage0_meta_bg as meta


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

#: lab-run's lines, as they appear in a real job log (2026-12-24) and in labrun's host/lab-run.
GATE = ("lab-run: CI is queued in GitHub (Hellblazer/nexus/lab-6c18g has 4 job(s) queued) and CI goes first: waiting before asking for a lab-s grant "
        "on qwent (0s so far; qwent holds grants of every size for queued CI with no fixed bound, so this lasts until the queue clears, for at most 4h)")
FULL = "lab-run: waiting for a lab-s grant on chas (5s); the host is full: needs 2 cores"
POLICY = ("lab-run: waiting is expected; do not cancel (a request that is asked again goes to the back). CI goes first: hand runs queue behind it, and "
          "CI runners are dispatched ahead of every hand request. labd holds CI for this request once it has waited 10 minutes (hand_hold_after_s), "
          "until it is placed")

_STUB = '''\
#!{python}
import subprocess, sys, time

def err(line):
    print(line, file=sys.stderr, flush=True)

def out(line):
    print(line, flush=True)

argv = sys.argv[1:]
err("lab-remote: auto: qwent (chas 4/60 threads 6G free)")
err("lab-remote: qwent lab-s in lab-remote/nexus-class-a-stub: " + " ".join(argv[argv.index("--") + 1:]))
{body}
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


def _env(monkeypatch: pytest.MonkeyPatch, **seconds: int) -> None:
    for name, value in seconds.items():
        monkeypatch.setenv(f"NX_CLASS_A_{name}_S", str(value))


def _job(tmp_path: Path, nx_path: str) -> tuple[int, dict, str, str]:
    """One job over a fresh repository: ``(exit code, verdict, log, tip)``."""
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    return (*_run(_bg._private(tmp_path), repo, base, tip, tree, nx_path), tip)


def _run(directory: Path, repo: Path, base: str, tip: str, tree: str, nx_path: str, to: str = "i7") -> tuple[int, dict, str]:
    """``class_a_bg.py job`` as its own process with its output in the log, as the launcher starts it: ``(exit code, verdict, log)``."""
    log, verdict, lock = (directory / f"{tree[:12]}-{to}.{kind}" for kind in ("log", "verdict.json", "lock"))
    command = [sys.executable, str(_bg.REPO_ROOT / "scripts" / "class_a_bg.py"), "job", "--repo", str(repo), "--base", base, "--tip", tip, "--tree", tree,
               "--verdict", str(verdict), "--log", str(log), "--lock", str(lock), "--nx", nx_path, "--to", to]
    with log.open("ab") as fh:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, env=cb.gate._env(), start_new_session=True, timeout=200, check=False)
    text = log.read_text()
    assert verdict.exists(), f"no verdict (exit {done.returncode}); the log ends:\n{text[-3000:]}"
    return done.returncode, json.loads(verdict.read_text()), text


def test_time_queued_for_the_grant_does_not_count_against_the_run_bound_or_the_watchdog(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    """27 s in lab-run's queue, past the 20 s run bound and past flight wait + bound + margin (23 s), which is all the watchdog allowed before; then a
    short run. The bounds leave room for a loaded host to check out and select."""
    nx_path, log = nx
    _lab_remote(tmp_path, monkeypatch, f'''\
        err({GATE!r})
        err({FULL!r})
        err({POLICY!r})
        time.sleep(27)
        err("lab-run: granted after 27s")
        out("1 passed")
        ''')
    _env(monkeypatch, TIMEOUT=20, QUEUE_WAIT=90, QUEUE=1, MARGIN=2)
    code, verdict, text, _tip = _job(tmp_path, nx_path)
    assert verdict["result"] == "clean" and code == 0, f"{verdict}\n{text[-3000:]}"
    assert verdict["seconds"] >= 27 and not _bg._mail(log), verdict


def test_a_run_still_queued_at_the_queue_cap_is_deferred_mailed_and_its_process_group_killed(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    pidfile = tmp_path / "ssh.pid"
    _lab_remote(tmp_path, monkeypatch, f'''\
        err({GATE!r})
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        open({str(pidfile)!r}, "w").write(str(child.pid))
        time.sleep(600)
        ''')
    _env(monkeypatch, TIMEOUT=60, QUEUE_WAIT=5)
    started = time.monotonic()
    code, verdict, text, tip = _job(tmp_path, nx_path)
    assert verdict["result"] == "deferred" and code == 1, f"{verdict}\n{text[-3000:]}"
    assert time.monotonic() - started < 55, "the queue cap did not end the run; the 60 s run bound did"
    assert "lab-s grant was still queued" in verdict["detail"] and "nothing was judged" in verdict["detail"], verdict
    assert "on qwent" in verdict["detail"], "the detail quotes lab-run's last wait line, which names the queue"
    (mail,) = _bg._mail(log)
    assert f"class-a report for {tip[:12]} did not finish (deferred)" in _bg._body(mail) and verdict["mail"] == "mailed"
    _bg._wait_gone(int(pidfile.read_text()), "the stub's child, which goes with the process group")


@pytest.mark.parametrize("granted", [
    pytest.param('err("lab-run: granted after 2s")', id="granted-line"),
    # lab-run prints no "granted after" when only its gate waited: the command's first output is the sign.
    pytest.param('out("   Building conexus @ file:///host/copy")\n' f'err({FULL!r})', id="command-output-then-a-lookalike-line"),
])
def test_a_granted_run_past_the_run_bound_is_a_timeout(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch, granted: str) -> None:
    nx_path, log = nx
    _lab_remote(tmp_path, monkeypatch, f"err({GATE!r})\ntime.sleep(2)\n{granted}\ntime.sleep(600)\n")
    _env(monkeypatch, TIMEOUT=20, QUEUE_WAIT=60)
    code, verdict, text, _tip = _job(tmp_path, nx_path)
    assert verdict["result"] == "timeout" and code == 1, f"{verdict}\n{text[-3000:]}"
    assert "20s bound" in verdict["detail"] and verdict["mail"] == "mailed", verdict


#: A lab-remote that stays queued while *flag* exists, and otherwise notes the command and runs the reporter here.
_QUEUED_OR_RUN = '''\
import json, os
if os.path.exists({flag!r}):
    err({gate!r})
    time.sleep(600)
cmd, run, j = argv[argv.index("--") + 1:], [], 0
while j < len(cmd):
    if cmd[j:j + 3] == ["uv", "run", "python"]:
        run.append(sys.executable)
        j += 3
    else:
        run.append(cmd[j])
        j += 1
open({calls!r}, "a").write(json.dumps(cmd) + "\\n")
os.execvp(run[0], run)
'''


def _commit(repo: Path, files: dict[str, str], message: str) -> tuple[str, str]:
    _bg._write(repo, files)
    return _bg._commit_all(repo, message)


def test_a_deferred_range_is_owed_the_next_job_scans_it_and_mails_the_deferred_push_its_items(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    flag, calls = tmp_path / "queued", tmp_path / "calls.log"
    flag.touch()
    _lab_remote(tmp_path, monkeypatch, _QUEUED_OR_RUN.format(flag=str(flag), gate=GATE, calls=str(calls)))
    _env(monkeypatch, TIMEOUT=60, QUEUE_WAIT=3)
    repo, base, deferred, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_FAILS})
    directory = _bg._private(tmp_path)
    code, verdict, text = _run(directory, repo, base, deferred, tree, nx_path, "i7")
    assert verdict["result"] == "deferred" and code == 1, f"{verdict}\n{text[-3000:]}"

    flag.unlink()
    tip, tree2 = _commit(repo, {"tests/test_probe_b.py": _bg.PROBE_CLEAN}, "next push")      # its own range reaches test_probe_b only
    code, verdict, text = _run(directory, repo, deferred, tip, tree2, nx_path, "i9")
    assert code == 0, f"{verdict}\n{text[-3000:]}"
    (ran,) = [json.loads(line) for line in calls.read_text().splitlines()]
    assert {"tests/test_probe_a.py", "tests/test_probe_b.py"} <= set(ran), f"the deferred range's file was not scanned: {ran}"
    owed = [_bg._body(m) for m in _bg._mail(log) if "mailbox/i7" in m and "for your push" in _bg._body(m)]
    assert len(owed) == 1 and deferred[:12] in owed[0] and "deferred" in owed[0] and "superseded" not in owed[0], owed
    assert "tests/test_probe_a.py:2" in owed[0], owed[0]
    assert cb.read_owed(directory, repo) == [], "a completed scan clears what was owed"


def test_a_job_that_gave_up_waiting_for_the_flight_lock_is_owed_and_the_next_job_scans_its_range(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    calls = tmp_path / "calls.log"
    _lab_remote(tmp_path, monkeypatch, _QUEUED_OR_RUN.format(flag=str(tmp_path / "never"), gate=GATE, calls=str(calls)))
    repo, base, waited, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_FAILS})
    directory = _bg._private(tmp_path)
    holder = meta._open_lock(cb.flight_path(directory, repo))       # another class-A job of this checkout is running
    try:
        assert meta._try_lock(holder)
        _env(monkeypatch, QUEUE=2)
        code, verdict, text = _run(directory, repo, base, waited, tree, nx_path, "i7")
    finally:
        os.close(holder)
    assert verdict["result"] == "unverified" and code == 1 and not calls.exists(), f"{verdict}\n{text[-3000:]}"

    monkeypatch.delenv("NX_CLASS_A_QUEUE_S")
    tip, tree2 = _commit(repo, {"tests/test_probe_b.py": _bg.PROBE_CLEAN}, "next push")
    code, verdict, text = _run(directory, repo, waited, tip, tree2, nx_path, "i9")
    assert code == 0, f"{verdict}\n{text[-3000:]}"
    (ran,) = [json.loads(line) for line in calls.read_text().splitlines()]
    assert {"tests/test_probe_a.py", "tests/test_probe_b.py"} <= set(ran), f"the unjudged range's file was not scanned: {ran}"
    owed = [_bg._body(m) for m in _bg._mail(log) if "mailbox/i7" in m and "for your push" in _bg._body(m)]
    assert len(owed) == 1 and waited[:12] in owed[0] and "gave up waiting" in owed[0] and "superseded" not in owed[0], owed
    assert "tests/test_probe_a.py:2" in owed[0], owed[0]
    assert cb.read_owed(directory, repo) == [], "a completed scan clears what was owed"


def test_the_scan_starts_from_the_oldest_owed_base_whatever_order_the_pushes_were_recorded_in(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    """A deferred job records its range when it gives up, which can be after a newer push was superseded and recorded."""
    nx_path, _log = nx
    calls = tmp_path / "calls.log"
    _lab_remote(tmp_path, monkeypatch, _QUEUED_OR_RUN.format(flag=str(tmp_path / "never"), gate=GATE, calls=str(calls)))
    repo, base, older, _tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    newer, _ = _commit(repo, {"tests/test_probe_b.py": _bg.PROBE_CLEAN}, "newer push, superseded")
    tip, tree = _commit(repo, {"tests/test_probe_c.py": _bg.PROBE_CLEAN}, "the push that runs")
    directory = _bg._private(tmp_path)
    cb.add_owed(directory, repo, {"tip": newer, "base": older, "to": "i8", "at": time.time() - 100})
    cb.add_owed(directory, repo, {"tip": older, "base": base, "to": "i7", "at": time.time() - 50})
    code, verdict, text = _run(directory, repo, newer, tip, tree, nx_path, "i9")
    assert verdict["result"] == "clean" and code == 0, f"{verdict}\n{text[-3000:]}"
    (ran,) = [json.loads(line) for line in calls.read_text().splitlines()]
    assert {f"tests/test_probe_{x}.py" for x in "abc"} <= set(ran), f"an owed range was not scanned: {ran}"


def test_the_queued_state_follows_what_lab_run_has_streamed(tmp_path: Path) -> None:
    log = tmp_path / "job.log"
    log.write_text(f"{FULL} (before the mark)\n")
    queue = cb.LabQueue(log, log.stat().st_size)

    def streamed(text: str) -> bool:
        with log.open("a") as fh:
            fh.write(text)
        return queue()

    assert not streamed("$ lab-remote -c lab-s -- uv run python\nlab-remote: qwent lab-s in x: y\npreflight: ok\n")
    assert streamed(GATE + "\n")
    assert streamed(POLICY + "\nlab-run: placing lab-s requests on qwent is paused\nlab-remote: note\n\n")
    assert streamed("lab-r"), "a line still being written may be another of lab-run's"
    assert streamed("un: waited 600s for queued CI on qwent; asking for the lab-s grant now\n")
    assert not streamed("...."), "pytest's dots carry no newline: the command is running"
    assert not streamed("\n" + FULL + "\n"), "once the command has spoken it cannot be queued again"


def test_the_flight_wait_and_the_reaper_allow_for_a_job_that_is_queued_for_its_grant(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("NX_CLASS_A_TIMEOUT_S", "NX_CLASS_A_QUEUE_S", "NX_CLASS_A_QUEUE_WAIT_S", "NX_CLASS_A_MARGIN_S"):
        monkeypatch.delenv(name, raising=False)
    assert cb.queue_wait_s() == 1800
    assert cb.queue_s() >= cb.bound_s() + cb.queue_wait_s(), "a job behind a lab-queued holder of the flight lock must not give up first"
    repo, *_ = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    monkeypatch.setattr(cb, "tmp_root", lambda: tmp_path)
    _env(monkeypatch, TIMEOUT=10, QUEUE=10, MARGIN=10, QUEUE_WAIT=1000)
    young = tmp_path / "class-a-job.queued"
    young.mkdir()
    then = time.time() - 600          # far past twice (flight wait + bound + margin), well inside a life that includes the grant queue
    os.utime(young, (then, then))
    cb.reap_stale(repo)
    assert young.exists(), "a job that may still be queued for its grant lost its directory"
