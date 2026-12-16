#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.1; scripts/stage0_checks.py,scripts/meta_tests.py
# class: A
# REPORT MODE (AGENTS.md hot rule, RDR-258 rule (h)): owner release. The incident it answers: stage 0's meta-tests leg ran the 30
# meta-tests that always run, serially, on every push (390 s of a 409 s stage 0 on 2026-12-15) and held the push for it. The only
# numbers here are time bounds on the job (JOB_TIMEOUT_S), which stop a wedged job from running for ever; they are bounds, not alarm lines.
"""The meta-tests leg of stage 0 as a detached job (nexus-zzbtl.1).

``scripts/stage0_checks.py --meta-background`` (what ``scripts/git-push-develop.sh`` passes) does not wait for ``scripts/meta_tests.py run``.
:func:`launch` starts this module's ``job`` command in a new session, with stdin from /dev/null and stdout and stderr in a log file, so the
job outlives the push script and never holds its stderr. The job judges the TIP's tree, not the live checkout: it makes its own detached
worktree at the tip, runs ``meta_tests.py run --base <base> --repo <tree> -- -n 4`` there, writes a verdict file, and removes the worktree
on every exit path it can catch (a TERM, INT or HUP included; a KILL leaves the worktree entry for ``git worktree prune``).

Files, in the private directory the hand-over file uses (``<TMPDIR>/nx-stage0-<uid>``, 0700), named by the tip's tree id:
``<tree>.meta.log`` (the job's output), ``<tree>.meta.verdict.json`` (written once, atomically, when the job ends) and
``<tree>.meta.start.json`` (the launcher's note of the job it started, so a second stage 0 on the same tree does not start another).

The verdict's ``result`` is ``green`` (meta_tests exited 0 and said it ran or found nothing to run), ``red``, ``aborted`` (a signal) or
``error`` (the job could not run). Nothing reads the verdict automatically: the push never waits for it and report mode never acts on it.

Also here: the docs-only test the leg uses to skip itself. ci.yml's ``changes`` job holds the one definition, a shell ``case``;
:func:`docs_only` is that case in Python, and ``tests/scripts/test_stage0_meta_background.py`` runs both over the same paths.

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

import push_check_gate as gate
import stage0_handover as handover

MAX_DETAIL_LINES = 20
MAX_DETAIL_CHARS = 300
#: The pytest arguments the leg adds after ``--`` (``meta_tests.py run`` passes them on): four xdist workers, measured 179 s against 390 s serial.
META_ARGS = ("--", "-n", "4")
#: How long the job lets meta_tests run (``NX_STAGE0_META_TIMEOUT_S`` replaces it): a bound, not an alarm line. Serial it took 390 s.
JOB_TIMEOUT_S = 1800
#: A start note older than this describes no live job (the job's own bound, doubled, for a host that was suspended).
START_STALE_S = 2 * JOB_TIMEOUT_S
LINE = "PUSH_STAGE0_BACKGROUND meta-tests"
VERSION = 1

_VERDICT_LINES = ("no Python meta-test selected", "no meta-test collected from the picked files")
_RAN = re.compile(r"^meta-tests ran in .*\(exit 0\)", re.M)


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


# ── the docs-only skip ──────────────────────────────────────────────────────

def doc_path(path: str) -> bool:
    """One path of ci.yml's docs-only ``case`` (the ``changes`` job's doc-only predicate): docs/, web/ except web/install.*, the plugin
    changelog, a changelog fragment one level deep, and the root README, CHANGELOG* and LICENSE*. Any other path with a directory is code."""
    if path.startswith("docs/"):
        return True
    if path.startswith("web/install."):
        return False
    if path.startswith("web/") or path == "conexus/CHANGELOG.md":
        return True
    if path.startswith("changelog/unreleased/"):
        rest = path[len("changelog/unreleased/"):]
        return "/" not in rest and rest.endswith(".md")
    if "/" in path:
        return False
    return path == "README.md" or path.startswith(("CHANGELOG", "LICENSE"))


def docs_only(paths: set[str]) -> bool:
    """Every path is a doc path, and there is at least one."""
    return bool(paths) and all(doc_path(p) for p in paths)


def skip_reason(paths: set[str]) -> str | None:
    """Why the meta-tests leg has nothing to judge, or None. An empty range pushes nothing; a docs-only one is what ci.yml skips its pytest matrix for."""
    if not paths:
        return "the outbound range touches no path"
    if docs_only(paths):
        return f"the outbound range touches only docs ({len(paths)} path(s); ci.yml's docs-only predicate)"
    return None


# ── the files ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Files:
    log: Path
    verdict: Path
    start: Path


def default_dir() -> Path:
    """Where the hand-over file lives when stage 0 was not told: ``<TMPDIR>/nx-stage0-<uid>``."""
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return Path(tempfile.gettempdir()) / f"nx-stage0-{uid}"


def files_for(directory: Path, tree_sha: str) -> Files:
    return Files(directory / f"{tree_sha}.meta.log", directory / f"{tree_sha}.meta.verdict.json", directory / f"{tree_sha}.meta.start.json")


def _same_job(note: dict, tip: str, tree: str, base: str) -> bool:
    return note.get("tip") == tip and note.get("tree") == tree and note.get("base") == base


def _alive(pid: object) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True      # EPERM: it exists, and is not ours
    return True


@dataclass(frozen=True)
class Started:
    line: str            # the PUSH_STAGE0_BACKGROUND line
    files: Files
    pid: int | None      # the job this call started; None when a job for this tree and base already ran or is running


def launch(repo: Path, python: str, base_sha: str, tip: str, tree_sha: str, directory: Path) -> Started:
    """Start the job detached, and return at once. A job for the same tip, tree and base that is running, or ended green, is not started
    again (the two-step ``--allowed-paths-from-range`` push runs stage 0 twice); a red, aborted or errored one is. Raises ``OSError`` when the
    private directory, the log or the process cannot be made."""
    if not handover.private_dir(directory):
        raise OSError(f"{directory} is not a private directory this user owns")
    files = files_for(directory, tree_sha)
    line = f"{LINE} log={files.log} verdict={files.verdict}"
    prior = handover.read_json(files.verdict)
    if _same_job(prior, tip, tree_sha, base_sha):
        if prior.get("result") == "green":
            return Started(f"{line} (this tree's job already ended green)", files, None)
    else:
        note = handover.read_json(files.start)
        if (_same_job(note, tip, tree_sha, base_sha) and _alive(note.get("pid"))
                and time.time() - float(note.get("started") or 0) < START_STALE_S):
            return Started(f"{line} (already running, pid {note['pid']})", files, None)
    for stale in (files.verdict, files.log):     # unlink, never open: a link planted at the name is removed, not followed
        try:
            stale.unlink()
        except FileNotFoundError:
            pass
    fd = os.open(files.log, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        proc = subprocess.Popen(
            [python, str(Path(__file__).resolve()), "job", "--repo", str(repo), "--base", base_sha, "--tip", tip, "--tree", tree_sha,
             "--verdict", str(files.verdict), "--log", str(files.log)],
            cwd=repo, env=gate._env(), stdin=subprocess.DEVNULL, stdout=fd, stderr=fd, start_new_session=True, close_fds=True)
    finally:
        os.close(fd)
    handover.write_private_json(files.start, {"version": VERSION, "tip": tip, "tree": tree_sha, "base": base_sha, "pid": proc.pid,
                                              "started": time.time()})
    return Started(line, files, proc.pid)


# ── the job ─────────────────────────────────────────────────────────────────

class Aborted(BaseException):
    """A TERM, INT or HUP reached the job: unwind through the worktree's own cleanup, then write the verdict."""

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


def _on_signal(signum: int, _frame: object) -> None:
    _kill_child()
    raise Aborted(signum)


def _timeout_s() -> int:
    text = os.environ.get("NX_STAGE0_META_TIMEOUT_S", "")
    return int(text) if text.isdigit() and int(text) > 0 else JOB_TIMEOUT_S


def _tree_env(tree: Path) -> dict[str, str]:
    """The tip's tree is imported, the interpreter's environment is used (the tree has none): src first on PYTHONPATH, and ``uv run`` told to
    use this interpreter's environment without syncing it, so it neither makes a venv in the tree nor touches the live one."""
    env = gate._env()
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(tree / "src"), env.get("PYTHONPATH", "")) if p)
    prefix = Path(sys.prefix)
    if (prefix / "pyvenv.cfg").is_file():
        env["UV_PROJECT_ENVIRONMENT"] = str(prefix)
        env["UV_NO_SYNC"] = "1"
    return env


def _say(line: str) -> None:
    """One line into the job's log (its stdout), flushed so a tail of the log shows where it is."""
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def run_job(repo: Path, base_sha: str, tip: str, tree_sha: str, verdict: Path, log: Path) -> int:
    """The job: meta_tests in the tip's own worktree, then the verdict. Returns meta_tests' exit code (1 for an error, 143 for a signal)."""
    started = time.monotonic()
    result: dict = {"result": "error", "exit_code": None, "detail": ""}
    previous = {sig: signal.signal(sig, _on_signal) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    workdir: Path | None = None
    exit_code = 1
    try:
        workdir = Path(tempfile.mkdtemp(prefix="stage0-meta."))
        _say(f"# stage0 meta-tests job pid={os.getpid()} tip={tip} tree={tree_sha} base={base_sha}")
        with gate.Tree(repo, tip, workdir) as tree:
            command = [sys.executable, "scripts/meta_tests.py", "run", "--base", base_sha, "--repo", str(tree), *META_ARGS]
            _say("$ " + " ".join(command))
            child = subprocess.Popen(command, cwd=tree, env=_tree_env(tree), start_new_session=True)
            _CHILD.append(child)
            try:
                code = child.wait(timeout=_timeout_s())
            except subprocess.TimeoutExpired:
                _kill_child()
                child.wait()
                code = None
            finally:
                _CHILD.clear()
        output = _read_text(log)
        if code is None:
            result.update(result="red", detail=f"meta_tests ran past {_timeout_s()}s and was stopped")
        else:
            problem = run_problem(code, output)
            result.update(result="red" if problem else "green", exit_code=code, detail=problem or "")
            exit_code = code
    except Aborted as stop:
        result.update(result="aborted", detail=f"stopped by signal {stop.signum}")
        exit_code = 128 + stop.signum
    except (gate.GateError, OSError) as exc:
        result.update(detail=f"the job could not run: {exc}")
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)   # the verdict and the cleanup are not interrupted again
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)
        seconds = time.monotonic() - started
        body = {"version": VERSION, "tip": tip, "tree": tree_sha, "base": base_sha, "seconds": round(seconds, 1),
                "finished_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "log": str(log), **result}
        written = handover.write_private_json(verdict, body)
        _say(f"# stage0 meta-tests job {result['result']} (exit {result['exit_code']}) in {seconds:.1f}s; verdict "
             f"{'written to ' + str(verdict) if written else 'NOT written: ' + str(verdict) + ' is not in a private directory'}")
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    job = sub.add_parser("job", help="run meta_tests on the tip's tree and write the verdict (what launch() starts)")
    job.add_argument("--repo", type=Path, required=True)
    job.add_argument("--base", required=True, help="the base commit (full id)")
    job.add_argument("--tip", required=True, help="the tip commit (full id)")
    job.add_argument("--tree", required=True, help="the tip's tree id")
    job.add_argument("--verdict", type=Path, required=True)
    job.add_argument("--log", type=Path, required=True, help="where this process's stdout and stderr go (read back to judge the run)")
    args = parser.parse_args(argv)
    return run_job(args.repo.resolve(), args.base, args.tip, args.tree, args.verdict, args.log)


if __name__ == "__main__":
    sys.exit(main())
