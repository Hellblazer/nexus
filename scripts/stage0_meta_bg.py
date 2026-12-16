#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.1; scripts/stage0_checks.py,scripts/meta_tests.py,scripts/git-push-develop.sh
# class: A
# REPORT MODE (AGENTS.md hot rule, RDR-258 rule (h)): owner release. The incident it answers: stage 0's meta-tests leg ran the 30
# meta-tests that always run, serially, on every push (390 s of a 409 s stage 0 on 2026-12-15) and held the push for it. The only
# numbers here are time bounds on the job (JOB_TIMEOUT_S), which stop a wedged job from running for ever; they are bounds, not alarm lines.
"""The meta-tests leg of stage 0 as a detached job (nexus-zzbtl.1).

``scripts/stage0_checks.py --meta-background`` (what ``scripts/git-push-develop.sh`` passes) does not run ``scripts/meta_tests.py run``. It runs
``meta_tests.py select`` on the TIP's tree (so a stale manifest is still UNVERIFIED), reports the leg as deferred and writes the tip, tree and
base to a note file. The push script runs ``stage0_meta_bg.py launch`` only after PUSH_OK, so a refused push, the print-only first step of
``--allowed-paths-from-range`` and a Ctrl-C start no job. :func:`launch` starts this module's ``job`` command in a new session, with stdin from
/dev/null and stdout and stderr in a log file, so the job outlives the push script and never holds its stderr.

The job judges the TIP's tree, not the live checkout. It makes its own detached worktree at the tip, probes that ``import nexus`` resolves under
that tree, runs ``meta_tests.py run --base <base> --repo <tree> -- -n 4`` there, and writes a verdict file. It blocks TERM, INT and HUP for its
whole life and reads them from the pending set between short waits, so no signal can land inside the checkout, between a ``Popen`` and the note
of its child, or inside the cleanup: the worktree and the temp directory are removed on every exit path but a KILL (which can leave a worktree
entry; ``git worktree prune`` clears it). It never lets ``uv run`` sync: ``UV_NO_SYNC=1``, ``UV_PROJECT_ENVIRONMENT`` set to its own
interpreter's environment, and a job started from a Python with no ``pyvenv.cfg`` ends with an ``error`` verdict instead.

Files, in the private directory the hand-over file uses (``<TMPDIR>/nx-stage0-<uid>``, 0700), named by the tree id and the first 12 hex of the
base, so two jobs on one tree with different bases never touch each other's files: ``<tree>.<base12>.meta.log`` (the job's output),
``.meta.verdict.json`` (written once, atomically, when the job ends), ``.meta.start.json`` (the launcher's note: pid, start time) and
``.meta.lock``. The LOCK says whether a job is running: the launcher takes an exclusive ``flock`` on it before it starts the job and hands the
open file to the job (and the job to the meta-tests process), so it is held as long as any of them lives and is released by the kernel when the
last one ends, a KILL included. A launch that cannot take it prints "already running". A verdict file is the answer for a job that ended; a
start note with no verdict and no lock holder is a job that died without one.

The verdict's ``result`` is ``green`` (meta_tests exited 0 and said it ran or found nothing to run), ``red``, ``aborted`` (a signal) or ``error``
(the job could not run, or something in it raised). The push never waits for a verdict and no mode refuses on one; the one place a red is
announced is :func:`last_background_line`, the ``PUSH_STAGE0_LAST_BACKGROUND`` advisory every later stage 0 prints, and CI.

Stdlib and the push gate's helpers only.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

try:
    import fcntl
except ImportError:    # Windows: no detached job there; a hand run runs the meta-tests inline
    fcntl = None       # type: ignore[assignment]

import push_check_gate as gate
import stage0_handover as handover

MAX_DETAIL_LINES = 20
MAX_DETAIL_CHARS = 300
#: The pytest arguments the leg adds after ``--`` (``meta_tests.py run`` passes them on): four xdist workers, measured 179 s against 390 s serial.
META_ARGS = ("--", "-n", "4")
#: How long the job lets meta_tests run (``NX_STAGE0_META_TIMEOUT_S`` replaces it): a bound, not an alarm line. Serial it took 390 s.
JOB_TIMEOUT_S = 1800
#: How often the job looks at its child and at pending signals.
POLL_S = 0.2
LINE = "PUSH_STAGE0_BACKGROUND meta-tests"
LAST_TOKEN = "PUSH_STAGE0_LAST_BACKGROUND"
VERSION = 2
EXIT_LOCKED = 3
_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP) if hasattr(signal, "SIGHUP") else (signal.SIGINT, signal.SIGTERM)

_VERDICT_LINES = ("no Python meta-test selected", "no meta-test collected from the picked files")
_RAN = re.compile(r"^meta-tests ran in .*\(exit 0\)", re.M)
_RESULTS = ("green", "red", "aborted", "error")


def clip(text: str) -> str:
    lines = [ln.rstrip()[:MAX_DETAIL_CHARS] for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines[-MAX_DETAIL_LINES:])


def run_problem(code: int, out: str) -> str | None:
    """Why a finished ``meta_tests.py run`` is not green (a non-zero exit, or an exit 0 with no verdict line: it ran the meta-tests, or
    said none was selected or collected), else None."""
    if code != 0:
        return f"scripts/meta_tests.py run exited {code}.\n{clip(out)}"
    if not (_RAN.search(out) or any(line in out for line in _VERDICT_LINES)):
        return ("scripts/meta_tests.py run exited 0 without a verdict line (it ran the meta-tests, or said none was selected or collected).\n"
                f"{clip(out)}")
    return None


def skip_reason(paths: set[str]) -> str | None:
    """Why the meta-tests leg has nothing to judge, or None. Only an empty range: a docs-only range runs the job like any other, because
    lint and census meta-tests read docs/, web/ and the plugin changelog and CI's docs-only lane runs neither them nor the lint bucket."""
    return None if paths else "the outbound range touches no path"


# ── the files ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Files:
    log: Path
    verdict: Path
    start: Path
    lock: Path


def default_dir() -> Path:
    """Where the hand-over file lives when stage 0 was not told: ``<TMPDIR>/nx-stage0-<uid>``."""
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return Path(tempfile.gettempdir()) / f"nx-stage0-{uid}"


def files_for(directory: Path, tree_sha: str, base_sha: str) -> Files:
    stem = directory / f"{tree_sha}.{base_sha[:12]}.meta"
    return Files(Path(f"{stem}.log"), Path(f"{stem}.verdict.json"), Path(f"{stem}.start.json"), Path(f"{stem}.lock"))


def _same_job(note: dict, tip: str, tree: str, base: str) -> bool:
    return note.get("tip") == tip and note.get("tree") == tree and note.get("base") == base


def _open_lock(path: Path) -> int:
    return os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)


def _try_lock(fd: int) -> bool:
    """Take the exclusive lock without waiting; False when another process holds it."""
    if fcntl is None:
        raise OSError("no flock on this platform: the background job is POSIX only")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError):
        return False
    return True


def _held(path: Path) -> bool:
    """Whether some process holds the lock file *path* now (a job is running)."""
    try:
        fd = _open_lock(path) if path.exists() else -1
    except OSError:
        return False
    if fd < 0:
        return False
    try:
        return not _try_lock(fd)
    except OSError:
        return False
    finally:
        os.close(fd)


def _note_pid(note: dict) -> str:
    pid = note.get("pid")
    return f", pid {pid}" if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 else ""


@dataclass(frozen=True)
class Started:
    line: str            # the PUSH_STAGE0_BACKGROUND line
    files: Files
    pid: int | None      # the job this call started; None when a job for this tree and base is running or already ended green


def launch(repo: Path, python: str, base_sha: str, tip: str, tree_sha: str, directory: Path) -> Started:
    """Start the job detached, and return at once. It holds the job's lock across the start, so two launches cannot both start one: the second
    finds the lock taken and says "already running". A job for the same tip, tree and base that ended green is not started again; a red,
    aborted or errored one is. Raises ``OSError`` when the private directory, the lock, the log or the process cannot be made."""
    if not handover.private_dir(directory):
        raise OSError(f"{directory} is not a private directory this user owns")
    files = files_for(directory, tree_sha, base_sha)
    line = f"{LINE} log={files.log} verdict={files.verdict}"
    lock_fd = _open_lock(files.lock)
    try:
        if not _try_lock(lock_fd):
            return Started(f"{line} (already running{_note_pid(handover.read_json(files.start))})", files, None)
        os.utime(lock_fd)   # a lock file older than the prune age is pruned; a held one must look fresh, or a later launch makes a second inode
        prior = handover.read_json(files.verdict)
        if _same_job(prior, tip, tree_sha, base_sha) and prior.get("result") == "green":
            return Started(f"{line} (this tree's job already ended green)", files, None)
        for stale in (files.verdict, files.log):     # unlink, never open: a link planted at the name is removed, not followed
            try:
                stale.unlink()
            except FileNotFoundError:
                pass
        log_fd = os.open(files.log, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            proc = subprocess.Popen(
                [python, str(Path(__file__).resolve()), "job", "--repo", str(repo), "--base", base_sha, "--tip", tip, "--tree", tree_sha,
                 "--verdict", str(files.verdict), "--log", str(files.log), "--lock", str(files.lock), "--lock-fd", str(lock_fd)],
                cwd=repo, env=gate._env(), stdin=subprocess.DEVNULL, stdout=log_fd, stderr=log_fd, start_new_session=True, close_fds=True,
                pass_fds=(lock_fd,))
        finally:
            os.close(log_fd)
        handover.write_private_json(files.start, {"version": VERSION, "tip": tip, "tree": tree_sha, "base": base_sha, "pid": proc.pid,
                                                  "started": time.time()})
        return Started(line, files, proc.pid)
    finally:
        os.close(lock_fd)     # the job holds its own copy of the open lock file: this close does not release the lock


def last_background_line(directory: Path) -> str:
    """The one advisory line about the newest background job in *directory*, whatever its tree: ``PUSH_STAGE0_LAST_BACKGROUND
    result=<green|red|aborted|error|running|none> tree=<12> age=<minutes> verdict=<path>``. ``running`` is a held lock; a start note with
    neither a verdict nor a lock holder is ``aborted`` (the job died without writing one). Never raises."""
    nothing = f"{LAST_TOKEN} result=none tree=- age=- verdict=- (none yet)"
    try:
        notes = [(float(n["started"]), n) for p in Path(directory).glob("*.meta.start.json")
                 if isinstance(n := handover.read_json(p), dict) and isinstance(n.get("started"), (int, float)) and isinstance(n.get("tree"), str)
                 and isinstance(n.get("base"), str)]
    except (OSError, ValueError):
        return nothing
    if not notes:
        return nothing
    started, note = max(notes, key=lambda item: item[0])
    files = files_for(Path(directory), note["tree"], note["base"])
    verdict = handover.read_json(files.verdict)
    if _same_job(verdict, str(note.get("tip")), note["tree"], note["base"]):
        result = verdict["result"] if verdict.get("result") in _RESULTS else "error"
        try:
            when = files.verdict.stat().st_mtime
        except OSError:
            when = started
    elif _held(files.lock):
        result, when = "running", started
    else:
        result, when = "aborted", started
    age = max(0, int((time.time() - when) // 60))
    return f"{LAST_TOKEN} result={result} tree={note['tree'][:12]} age={age} verdict={files.verdict}"


# ── the job ─────────────────────────────────────────────────────────────────

class Aborted(Exception):
    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


_CHILD: list[subprocess.Popen] = []


def _kill_child() -> None:
    for child in _CHILD:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except OSError:
            pass


def _ignore_arrival(_signum: int, _frame: object) -> None:
    """Does nothing: its only job is to be a handler, not SIG_IGN (see run_job)."""


def _pending() -> int | None:
    """A blocked signal that has arrived, else None."""
    arrived = sorted(int(s) for s in signal.sigpending() if s in _SIGNALS)
    return arrived[0] if arrived else None


def _timeout_s() -> int:
    text = os.environ.get("NX_STAGE0_META_TIMEOUT_S", "")
    return int(text) if text.isdigit() and int(text) > 0 else JOB_TIMEOUT_S


def _venv_problem() -> str | None:
    """A job run from a Python with no ``pyvenv.cfg`` has no environment to give ``uv run``, which would then build one in the throwaway tree."""
    prefix = Path(sys.prefix)
    if (prefix / "pyvenv.cfg").is_file():
        return None
    return (f"no virtual environment: {prefix} has no pyvenv.cfg, so `uv run` would build one inside the tip's tree. Start the job from a "
            "venv's Python (the push uses <checkout>/.venv/bin/python)")


def _tree_env(tree: Path) -> dict[str, str]:
    """The tip's tree is imported, the interpreter's environment is used (the tree has none): src first on PYTHONPATH, and ``uv run`` told to
    use this interpreter's environment and never to sync, so it neither makes a venv in the tree nor touches the live one."""
    env = gate._env()
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(tree / "src"), env.get("PYTHONPATH", "")) if p)
    env["UV_PROJECT_ENVIRONMENT"] = str(Path(sys.prefix))
    env["UV_NO_SYNC"] = "1"
    return env


_PROBE = "import importlib.util as u; s = u.find_spec('nexus'); print(s.origin if s and s.origin else '')"


def _import_problem(tree: Path) -> str | None:
    """Whether ``nexus`` resolves under the tip's tree with the environment the meta-tests get: not the live checkout's editable install."""
    done = subprocess.run([sys.executable, "-c", _PROBE], cwd=tree, env=_tree_env(tree), capture_output=True, text=True, timeout=120, check=False)
    found = done.stdout.strip()
    try:
        resolved = Path(found).resolve() if found else None
        under = resolved is not None and resolved.is_relative_to(tree.resolve())
    except OSError:
        under = False
    if under:
        return None
    return (f"the tip's src is not what imports: `import nexus` resolves to {found or 'nothing'} (exit {done.returncode}), not under {tree}; "
            f"the meta-tests would judge another tree.\n{clip(done.stderr)}")


def _say(line: str) -> None:
    """One line into the job's log (its stdout), flushed so a tail of the log shows where it is."""
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def _open_fds() -> list[int]:
    found = []
    for fd in range(3, 256):
        try:
            os.fstat(fd)
        except OSError:
            continue
        found.append(fd)
    return found


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _run_meta(tree: Path, base_sha: str, lock_fd: int | None) -> int | None:
    """meta_tests in *tree*, to the log: its exit code, or None past the time bound. Raises Aborted for a signal that arrives meanwhile.
    The child starts with the signals unblocked (the mask is inherited), in its own session so the kill reaches what it started."""
    command = [sys.executable, "scripts/meta_tests.py", "run", "--base", base_sha, "--repo", str(tree), *META_ARGS]
    _say("$ " + " ".join(command))
    keep = (lock_fd,) if lock_fd is not None else ()
    child = subprocess.Popen(command, cwd=tree, env=_tree_env(tree), start_new_session=True, pass_fds=keep,
                             preexec_fn=lambda: signal.pthread_sigmask(signal.SIG_UNBLOCK, _SIGNALS))  # noqa: PLW1509 -- single-threaded job
    _CHILD.append(child)
    deadline = time.monotonic() + _timeout_s()
    try:
        while True:
            if (arrived := _pending()) is not None:
                _kill_child()
                child.wait()
                raise Aborted(arrived)
            try:
                return child.wait(timeout=POLL_S)
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline:
                    _kill_child()
                    child.wait()
                    return None
    finally:
        _CHILD.clear()


def run_job(repo: Path, base_sha: str, tip: str, tree_sha: str, verdict: Path, log: Path, lock: Path, lock_fd: int | None = None) -> int:
    """The job: meta_tests in the tip's own worktree, then the verdict. Returns meta_tests' exit code (1 for an error, 128+signal for a signal,
    3 when another job holds the lock and nothing was done)."""
    for sig in _SIGNALS:       # a signal the parent left ignored (nohup, a backgrounded shell) is dropped on arrival, never pending: a no-op handler
        signal.signal(sig, _ignore_arrival)   # makes it pend while blocked, so it can be read and the job stopped
    signal.pthread_sigmask(signal.SIG_BLOCK, _SIGNALS)    # first: a signal waits in the pending set and is read between waits
    if lock_fd is None:
        lock_fd = _open_lock(lock)
        if not _try_lock(lock_fd):
            _say(f"# stage0 meta-tests job: {lock} is held, so a job for this tree and base is running; nothing was done")
            return EXIT_LOCKED
    started = time.monotonic()
    result: dict = {"result": "error", "exit_code": None, "detail": ""}
    workdir: Path | None = None
    tree: gate.Tree | None = None
    exit_code = 1
    try:
        _say(f"# stage0 meta-tests job pid={os.getpid()} tip={tip} tree={tree_sha} base={base_sha} open_fds={_open_fds()}")
        problem = _venv_problem()
        if problem:
            result["detail"] = problem
        else:
            workdir = Path(tempfile.mkdtemp(prefix="stage0-meta."))
            tree = gate.Tree(repo, tip, workdir)
            path = tree.__enter__()
            if (arrived := _pending()) is not None:       # a signal during the checkout waited for it to finish
                raise Aborted(arrived)
            problem = _import_problem(path)
            if problem:
                result["detail"] = problem
            else:
                code = _run_meta(path, base_sha, lock_fd)
                if code is None:
                    result.update(result="red", detail=f"meta_tests ran past {_timeout_s()}s and was stopped")
                else:
                    problem = run_problem(code, _read_text(log))
                    result.update(result="red" if problem else "green", exit_code=code, detail=problem or "")
                    exit_code = code
    except Aborted as stop:
        result.update(result="aborted", detail=f"stopped by signal {stop.signum}")
        exit_code = 128 + stop.signum
    except (gate.GateError, OSError) as exc:
        result["detail"] = f"the job could not run: {exc}"
    except Exception as exc:  # noqa: BLE001 -- whatever raised, the verdict says so and the worktree still goes
        result["detail"] = f"the job crashed: {type(exc).__name__}: {exc}"
    finally:
        # The signals stay blocked: nothing below can be interrupted, and one that arrived waits until the process is gone.
        if tree is not None:
            tree.__exit__(None, None, None)
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)
        seconds = time.monotonic() - started
        body = {"version": VERSION, "tip": tip, "tree": tree_sha, "base": base_sha, "seconds": round(seconds, 1),
                "finished_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "log": str(log), **result}
        written = handover.write_private_json(verdict, body)
        _say(f"# stage0 meta-tests job {result['result']} (exit {result['exit_code']}) in {seconds:.1f}s; verdict "
             f"{'written to ' + str(verdict) if written else 'NOT written: ' + str(verdict) + ' is not in a private directory'}")
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, text in (("job", "run meta_tests on the tip's tree and write the verdict (what launch starts)"),
                       ("launch", "start the job detached, unless one for this tree and base is running or ended green; print its line")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--repo", type=Path, required=True)
        p.add_argument("--base", required=True, help="the base commit (full id)")
        p.add_argument("--tip", required=True, help="the tip commit (full id)")
        p.add_argument("--tree", required=True, help="the tip's tree id")
        if name == "job":
            p.add_argument("--verdict", type=Path, required=True)
            p.add_argument("--log", type=Path, required=True, help="where this process's stdout and stderr go (read back to judge the run)")
            p.add_argument("--lock", type=Path, required=True)
            p.add_argument("--lock-fd", type=int, default=None, help="the open, locked lock file the launcher handed over (else take --lock)")
        else:
            p.add_argument("--dir", type=Path, default=None, help="the private directory (default: the hand-over file's)")
            p.add_argument("--python", default=sys.executable)
    args = parser.parse_args(argv)
    if args.cmd == "launch":
        try:
            started = launch(args.repo.resolve(), args.python, args.base, args.tip, args.tree, args.dir or default_dir())
        except OSError as exc:
            sys.stdout.write(f"PUSH_STAGE0_BACKGROUND_FAILED meta-tests: {exc}\n")
            return 1
        sys.stdout.write(started.line + "\n")
        return 0
    return run_job(args.repo.resolve(), args.base, args.tip, args.tree, args.verdict, args.log, args.lock, args.lock_fd)


if __name__ == "__main__":
    sys.exit(main())
