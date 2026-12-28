#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl; scripts/class_a_report.py, scripts/select_affected_tests.py, scripts/stage0_meta_bg.py, scripts/git-push-develop.sh
# class: A
# REPORT MODE (AGENTS.md hot rule, RDR-258 rule (h)): owner release. The incident it answers: the stdlib-patch offenders of one push sat as
# CLASS_A_ITEM lines in develop CI's advisory test-class-a-report job (8838afc035) and nobody read them. It refuses nothing and has no value or alarm
# line. The only numbers are time bounds (JOB_TIMEOUT_S, QUEUE_WAIT_S, MARGIN_S), which stop a wedged job from running for ever; they are bounds, not alarm lines.
"""The class-A report as a detached job after PUSH_OK (nexus-zzbtl).

``scripts/git-push-develop.sh`` runs ``class_a_bg.py launch`` after PUSH_OK, after it has released the push lock and written the push record, next to the
stage-0 meta-tests job. A refused push, the print-only first step of ``--allowed-paths-from-range`` and a Ctrl-C start no job; the push never waits for it (the launch is
bounded at 20 s and its failure is one note). :func:`launch` is ``stage0_meta_bg.launch`` with another kind of files (``<tree>.<base12>.class-a.*``) and
another ``job`` command, so the lifetime handling is that job's, not a copy of it:

* its own session (``start_new_session``), stdin from /dev/null, stdout and stderr in the log: it outlives the push script and a restart of the
  pusher's session and never holds the push's stderr; it runs under ``nice``;
* an exclusive ``flock`` on ``<tree>.<base12>.class-a.lock``, taken by the launcher and handed to the job (and its child), released by the kernel
  when the last holder ends, a KILL included; a second launch for the same tree and base says "already running"; a start note (``.start.json``) with
  no verdict and no lock holder is a job that died without one;
* TERM, INT and HUP are blocked for the whole life and read between short waits, so no signal lands inside the checkout, between a ``Popen`` and the
  note of its child or inside the cleanup: it stops the child, mails a note and ends with an ``aborted`` verdict;
* ONE job at a time per REPOSITORY (a ``flock`` on ``<repo>.class-a.flight.lock``; the key is the git common directory, so every worktree shares the
  flight lock, ``latest.json`` and the owed file, because a push usually comes from a one-shot worktree): a job whose tip is no longer the newest
  launched waits in the queue and ends ``superseded`` (nothing run) when a newer tip that contains its own has been launched (``latest.json`` is
  written only once the newer job has started; a note naming an older tip, written late, supersedes nothing). A job waits for the lock as long as a holder can keep it (:func:`queue_s`; ``NX_CLASS_A_QUEUE_S`` replaces that),
  then ends ``unverified``;
* every push that was not judged is told so, and OWED a report: superseded, ``deferred``, gave up on the flight lock, nowhere to run it, a remote run
  that was ``unverified``, ``aborted``, a job that could not run, and a PARTIAL run (the reporter exited non-zero). Never a ``timeout``, whose mail says
  it is not owed. One path (:class:`Unjudged`) records the entry and words the mail, with a ``reproduce:`` line (the reporter command, or the selection
  command when no file list exists or the reporter command is longer than ``REPRODUCE_BYTES``: it selects the range the scan used and applies the
  floors of ci.yml), after the items where there are any, and with the checkout to run it in; a mail over the mailbox's limit keeps that line whole,
  cuts what precedes it at its end and an output tail after it at its beginning (:func:`_cut`);
* the owed file holds its tip, base and identity. The next job whose tip contains it scans from the merge base of the owed bases and its own, mails
  the items in the files that push changed, with a ``reproduce:`` line, to its identity, and removes the entry once that mail is sent, or, when the run judged everything, when
  there is nothing to send. An entry whose commits are gone, one older than three days and one beyond the newest ``OWED_KEEP`` are told that no
  report will be made, and removed once told, never before (the owed file is pruned after ``stage0_handover.KEEP_OWED_SECONDS``, not three days). A
  removal that cannot be written is in the verdict's ``owed_error``, because a later job mails that push again;
* the job's git commands run against the repository's git common directory, resolved when it starts, which is also its working directory: the pushing
  worktree is usually one-shot and may be removed while the job waits;
* a bound of ``JOB_TIMEOUT_S`` (600 s; ``NX_CLASS_A_TIMEOUT_S``) from the moment the job holds the flight lock, over the selection and the reporter.
  On the remote route the time before the reporter's start line (``class_a_report.py`` prints it first: :class:`StartWatch`) is not part of it: past
  the bound the child's whole process group is killed (the selection runs on a thread the job abandons) and the verdict is ``timeout``;
* the time before the start line (the lab queue, the host copy being prepared) has its own cap, ``QUEUE_WAIT_S`` (1800 s;
  ``NX_CLASS_A_QUEUE_WAIT_S``): a command that has not started within it is killed the same way, the verdict is ``deferred`` (nothing was judged) and a
  note with the ``reproduce:`` line is mailed. A tip whose reporter prints no start line has every second counted against the bound;
* a WATCHDOG over every phase (the worktree add, ``outbound_paths``, the interpreter probe, the selection, the reporter, the cleanup, the mail, the
  verdict): at the flight-lock wait + ``QUEUE_WAIT_S`` + ``JOB_TIMEOUT_S`` + ``MARGIN_S`` (60 s; ``NX_CLASS_A_MARGIN_S``) after the start it writes a
  ``timeout`` verdict naming the phase it was in, mails a note and KILLs the reporter child (it has a session of its own) and the job's own process
  group, so a hung ``git`` cannot outlive the bound;
* its own temp worktree of the pushed TIP (``gate.Tree``, a detached ``git worktree add`` of the tip sha, never the pusher's checkout, which moves
  on), removed on every exit path but a KILL; the NEXT LAUNCH then removes a temp directory older than twice the longest a job can live and this
  checkout's worktree entries inside it, with ``git worktree remove --force`` on those paths and no prune of anything else (:func:`reap_stale`);
* each cleanup step (the worktree, the temp directory, the mail, the verdict) is its own ``try``, so the verdict is always written;
* the files live in the private ``<TMPDIR>/nx-stage0-<uid>`` directory the hand-over file uses (the per-tree files, the flight lock, ``latest``, ``owed``
  and the seen files, which stay per checkout); ``stage0_handover`` prunes them at three days (the owed file later).

Where the reporter runs is the meta-tests job's rule (``stage0_meta_bg.meta_route``): locally on a lab host (``lab-run`` on PATH) or with
``NX_LOCAL_HEAVY=1``, else through ``lab-remote -c lab-s`` from the tip's worktree at a fixed per-repository path (the class-a slot), so a laptop does
not run it; with neither, nothing is run and the verdict is ``unverified``. The selection (a few seconds to a minute) runs here, under nice.

What it does, in the tip's tree (``_push_check_class_a``): the test files the pushed range reaches (``select_affected_tests``) that carry the
``class_a`` mark run through ``scripts/class_a_report.py``, serially, with the floors of ``ci.yml``'s ``test-class-a-report`` step. Outcomes:
``clean`` (nothing reached, or no item: nothing is mailed, as the meta-tests job mails nothing on a pass), ``findings``, ``timeout``, ``deferred``, ``error``,
``aborted``, ``unverified`` and ``superseded``. Findings are mailed to ``mailbox/<the pusher's identity>`` with ``nx tuple out`` (kind
``class-a-report``, the first line saying it is the push job's machine-generated report): the items in a file the push changed in full, marked
``[in a file you changed]`` (PATH-BASED: it says nothing about whether this diff caused the item); the items in files it did not change
(``[in a file you did not change]``) in full only when that set differs from the last one mailed to that identity (kept in the private directory) or
that mail is a day old (``SEEN_TTL_S``), else one count line, and no mail at all when there is nothing new; only the items a mail held are kept as
mailed, and those not yet mailed come first in the next; a clean scan clears the set, and while there are such items every stage 0 prints ``N class-A items at base, last mailed <age> ago``. Every push that was not judged is mailed a note (with the output
tail where there is one). The
launcher resolves the identity from ``nx identity show`` in the pusher's own session, before the push lock, because the job runs in none; with none,
the launch prints ``no mailbox: class-A results go to <log>``, and the next stage 0 announces any unmailed verdict (``PUSH_CLASS_A_UNMAILED``). The
meta-tests job mails nothing and writes no push-record entry, so this job writes none either.

Stdlib and the push gate's helpers only.
"""
from __future__ import annotations

import argparse
import datetime
import functools
import hashlib
import io
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

import _push_check_class_a as lib
import push_check_gate as gate
import stage0_handover as handover
import stage0_meta_bg as meta

KIND = "class-a"
LINE = "PUSH_CLASS_A_BACKGROUND class-a"
DEFERRED = "PUSH_CLASS_A_DEFERRED class-a: the detached job starts after PUSH_OK"
#: How long the job lets the selection and the reporter run together once it holds the flight lock (``NX_CLASS_A_TIMEOUT_S`` replaces it): a bound, not an
#: alarm line. A serial wide run took about 200 s and a cold selection up to about 75 s (2026-12-17).
JOB_TIMEOUT_S = 600
#: How long a remote run may take to start the reporter, in all (``NX_CLASS_A_QUEUE_WAIT_S``). That time is not part of ``JOB_TIMEOUT_S``: hand runs
#: queue behind CI, for up to hours.
QUEUE_WAIT_S = 1800
#: How much longer the watchdog lets any phase hang before it kills the job (``NX_CLASS_A_MARGIN_S``).
MARGIN_S = 60
MAIL_BYTES = 3900                  # the mailbox template's body limit is 4096 bytes
REPRODUCE_BYTES = 1100             # a reporter command longer than this (it lists every file) is replaced in a mail by the selection command
MAIL_TIMEOUT_S = 30
IDENTITY_TIMEOUT_S = 5
SEEN_TTL_S = 24 * 3600             # the items in files the pushes did not change are mailed in full again after a day unchanged
OWED_KEEP = 20                      # at most this many owed pushes are remembered, each for three days at most
OWED_TTL_S = 3 * 24 * 3600
MAIL_KIND = "class-a-report"
CUT = "...(cut)"
OWED_NOTE = "This push's range is owed to the next class-A job, which mails what it finds in the files it changed."
NOT_OWED_NOTE = "This push's range could NOT be recorded as owed, so no later job will report it."
TIMEOUT_NOTE = "This push is not owed a later report: a run that passed its bound is not run again."
HEADLINE = "This is the push job's machine-generated class-A report (scripts/class_a_bg.py); nothing was refused."
REMOTE_CLASS = "lab-s"
NICE = 10
VERSION = 2
_ENDED = ("clean", "findings", "superseded")     # a relaunch for the same tip, tree and base after one of these does nothing
_IDENTITY = re.compile(r"^(i\d+)\b")
_REPRODUCE_BLOCK = re.compile(r"\nreproduce: [^\n]*(?:\n\(run it in a checkout of [0-9a-f]+\))?")


def _seconds(name: str, default: int) -> int:
    text = os.environ.get(name, "")
    return int(text) if text.isdigit() and int(text) > 0 else default


def bound_s() -> int:
    return _seconds("NX_CLASS_A_TIMEOUT_S", JOB_TIMEOUT_S)


def margin_s() -> int:
    return _seconds("NX_CLASS_A_MARGIN_S", MARGIN_S)


def queue_wait_s() -> int:
    return _seconds("NX_CLASS_A_QUEUE_WAIT_S", QUEUE_WAIT_S)


def queue_s() -> int:
    """The wait for the flight lock: by default as long as a holder can keep it (its bound, its grant wait, the margin, the time its child gets to stop,
    and its own mail and an owed one)."""
    stop = meta._env_seconds("NX_STAGE0_META_STOP_S", meta.STOP_GRACE_S)
    return _seconds("NX_CLASS_A_QUEUE_S", bound_s() + queue_wait_s() + margin_s() + stop + 2 * MAIL_TIMEOUT_S)


def life_s() -> int:
    """The longest a job can live: the flight-lock wait, the grant wait, the run bound and the margin."""
    return queue_s() + queue_wait_s() + bound_s() + margin_s()


def tmp_root() -> Path:
    return Path(os.environ.get("TMPDIR") or tempfile.gettempdir())


def _key(repo: Path) -> str:
    """Names the checkout (the seen files)."""
    return meta.repo_key(repo)


def common_dir(repo: Path) -> Path:
    """The git common directory of *repo*: every worktree of a repository has the same one, and it outlives them. Raises GateError when git cannot
    say."""
    return (repo / gate._git(repo, "rev-parse", "--git-common-dir").strip()).resolve()


@functools.lru_cache(maxsize=None)
def _repo_key(repo: Path) -> str:
    """Names the repository, the same from every worktree and from the common directory itself. Raises GateError when git cannot say."""
    return meta.repo_key(common_dir(repo))


def flight_path(directory: Path, repo: Path) -> Path:
    return directory / f"{_repo_key(repo)}.class-a.flight.lock"


def latest_path(directory: Path, repo: Path) -> Path:
    return directory / f"{_repo_key(repo)}.class-a.latest.json"


def seen_path(directory: Path, repo: Path, to: str) -> Path:
    return directory / f"{_key(repo)}.class-a.seen-{to}.json"


def owed_path(directory: Path, repo: Path) -> Path:
    return directory / f"{_repo_key(repo)}.class-a.owed.json"


# ── the launcher ────────────────────────────────────────────────────────────────────────────────────────────────────────────

def identity_of(nx: str) -> str:
    """The pusher's identity id (``i<n>``) from ``nx identity show`` in this session, or "" when there is none or it cannot be read in
    ``IDENTITY_TIMEOUT_S``."""
    if not nx:
        return ""
    try:
        done = subprocess.run([nx, "identity", "show"], capture_output=True, text=True, timeout=IDENTITY_TIMEOUT_S, check=False, env=gate._env())
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return ""
    found = _IDENTITY.match((done.stdout or "").strip())
    return found.group(1) if found and done.returncode == 0 else ""


def _worktree_paths(repo: Path) -> list[str]:
    return [ln[len("worktree "):] for ln in gate._git(repo, "worktree", "list", "--porcelain", check=False).splitlines() if ln.startswith("worktree ")]


def reap_stale(repo: Path) -> None:
    """What a KILLed job left: a ``class-a-job.*`` temp directory older than twice the longest a job can live (:func:`life_s`) has this
    checkout's worktree entries inside it removed (``git worktree remove --force`` on those paths only, never a prune of the whole repository), then
    the directory itself. Never raises."""
    try:
        cutoff = time.time() - 2 * life_s()
        listed = _worktree_paths(repo)
        for old in tmp_root().glob("class-a-job.*"):
            try:
                if old.stat().st_mtime >= cutoff:
                    continue
                for entry in listed:
                    if Path(entry).is_relative_to(old):
                        gate._git(repo, "worktree", "remove", "--force", entry, check=False)
                shutil.rmtree(old, ignore_errors=True)
            except OSError:
                continue
    except Exception:  # noqa: BLE001 -- housekeeping never stops a launch
        pass


def launch(repo: Path, python: str, base_sha: str, tip: str, tree_sha: str, directory: Path, nx: str = "", to: str = "") -> meta.Started:
    """Start the job detached and return at once (``stage0_meta_bg.launch`` with this job's kind, script and the pusher's identity). It first reaps a
    killed job's leavings, and records *tip* as the newest launched once the job has started, which supersedes an older job still queued."""
    launched = time.time()                 # when THIS launch began: a newer launch is one that began after it, however late this job's process gets going
    reap_stale(repo)
    started = meta.launch(repo, python, base_sha, tip, tree_sha, directory, kind=KIND, script=Path(__file__), line=LINE,
                          extra=("--nx", nx, "--to", to, "--launched", repr(launched)), ended=_ENDED)
    if started.pid is not None:         # only a job that really started supersedes an older queued one
        handover.write_private_json(latest_path(directory, repo), {"tip": tip, "tree": tree_sha, "base": base_sha, "at": time.time()})
    return started


# ── the mail ────────────────────────────────────────────────────────────────────────────────────────────────────────────────

def _cut(text: str, limit: int = MAIL_BYTES) -> str:
    """*text* within *limit* bytes. The ``reproduce:`` line, with the checkout line under it, is kept whole. What precedes it is cut at its end; what
    follows it (a note's output tail) is cut at its beginning, because a crash says what broke in its last lines."""
    def size(part: str) -> int:
        return len(part.encode("utf-8"))

    if size(text) <= limit:
        return text
    found = _REPRODUCE_BLOCK.search(text)
    head, keep, tail = (text[:found.start()], found.group(0), text[found.end():]) if found else (text, "", "")
    room = limit - size(keep) - 2 * size(f"\n{CUT}\n")
    tail_room = max(room - size(head), min(size(tail), room // 2))
    if size(head) > room - tail_room:
        head = head.encode("utf-8")[:room - tail_room].decode("utf-8", "ignore") + f"\n{CUT}"
    if size(tail) > tail_room:
        tail = f"\n{CUT}\n" + tail.encode("utf-8")[-tail_room:].decode("utf-8", "ignore")
    return head + keep + tail


def _composed(body: str) -> str:
    """The text ``nx tuple out`` is given for *body*: the one place it is built, so what a mail held can be read back (:func:`told_ids`)."""
    return _cut(f"{HEADLINE}\n{body}")


def send_mail(nx: str, to: str, tip: str, body: str) -> str:
    """Mail *body* to ``mailbox/<to>`` with ``nx tuple out``; "" on success, else why nothing was mailed. Never raises."""
    if not to or not nx:
        return "not mailed: " + ("no identity for the pusher (nx identity show gave none)" if nx else "no installed nx")
    # One job can mail one identity twice in a second (its own report and an owed one), and the engine refuses a reused nonce: the digest is per message.
    nonce = f"class-a-{tip[:12]}-{int(time.time())}-{hashlib.sha1(f'{to}{chr(10)}{body}'.encode()).hexdigest()[:12]}"
    try:
        command = [nx, "tuple", "out", f"mailbox/{to}", "--key", f"to={to}", "--nonce", nonce, "--dim", f"from={to}", "--dim", f"kind={MAIL_KIND}",
                   "--dim", "address_kind=identity", "--body", _composed(body)]
        done = subprocess.run(command, capture_output=True, text=True, timeout=MAIL_TIMEOUT_S, check=False, env=gate._env())
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return f"not mailed: {type(exc).__name__}: {exc}"
    return "" if done.returncode == 0 else f"not mailed: nx tuple out exited {done.returncode}: {(done.stderr or done.stdout).strip()[-200:]}"


def findings_mail(tip: str, files: list[str], items: list[str], paths: set[str], note: str, command: str, seen: set[str],
                  texts: dict[str, str] | None = None, status: str = "") -> tuple[str, list[str]]:
    """``(the mail body or "", the ids of the items in files the push did not change)``. The items in a changed file are in full. The others are in
    full only when their set differs from *seen* (the last set mailed to this identity), else one count line; with nothing in a changed file and
    nothing new among the others there is no mail (""). *status* (a partial run's) goes right after the first line, where a long mail is not cut;
    *command* (:func:`reproduce_text`) goes last, after the items."""
    mine = [i for i in items if lib.changed_file_item(i, paths, texts)]
    others = sorted((i for i in items if i not in mine), key=lambda i: lib.item_id(i) in seen)     # stable: what was never mailed comes first
    other_ids = sorted({lib.item_id(i) for i in others})
    new = bool(others) and set(other_ids) != seen
    if not mine and not new:
        return "", other_ids
    line, changed = lib.count_line(items, len(files), paths, note, texts)
    head = (f"class-a report for {tip[:12]}: {len(items)} class-A item(s), {changed} in a file you changed, in the {len(files)} class-A test file(s) the "
            f"push reaches ({lib.named(files)}). The mark is path-based: it says whether the file the item names, or a file its failure text names, is one you changed, not whether your diff caused the item.")
    body = [head, *([status] if status else []), *lib.marked_items(mine, paths, texts)]
    if others and new:
        body += [f"{len(others)} item(s) in files you did not change (new since the last report to you):", *lib.marked_items(others, paths, texts)]
    elif others:
        body.append(f"{len(others)} more item(s) in files you did not change, the same as in the last report to you (not repeated).")
    body += [line, f"reproduce: {command}"]
    return "\n".join(body), other_ids


def told_ids(body: str, items: list[str], paths: set[str], texts: dict[str, str] | None, other_ids: list[str], seen: set[str]) -> list[str]:
    """Those of *other_ids* the identity has now been told: the ones in *seen*, and the ones whose every line is whole in the mail made of *body*.
    An item the mail cut away stays untold, so the next report lists it first."""
    held = set(_composed(body).split("\n"))
    missing = {lib.item_id(item) for item, line in zip(items, lib.marked_items(items, paths, texts)) if line not in held}
    return [i for i in other_ids if i in seen or i not in missing]


def note_mail(tip: str, result: str, detail: str) -> str:
    return f"class-a report for {tip[:12]} did not finish ({result}): {detail}"


def selection_command(base: str, tip: str) -> str:
    """The reproduce line when there is no file list: the job's selection and scan of *base*..*tip*, run by hand in a checkout at *tip*. The floors
    are read there from ci.yml (``--require-from-ci``): listed here they would be longer than a mail."""
    scan = lib.reproduce(gate.PYTEST_BASE, [], [], from_ci=True)
    # The note goes on its own line: an interactive zsh would hand a trailing `#` comment to pytest as arguments.
    return f"{scan} $(uv run python scripts/select_affected_tests.py --full-closure --base {base})\n(run it in a checkout of {tip[:12]})"


def reproduce_text(command: str, base: str, tip: str) -> str:
    """What follows ``reproduce:`` in a mail about *base*..*tip*: the reporter *command* and the checkout to run it in; the selection command of
    that range when there is no *command* yet, or it is longer than ``REPRODUCE_BYTES`` (it lists every file, and a mail would cut it)."""
    if command and len(command.encode("utf-8")) <= REPRODUCE_BYTES:
        return f"{command}\n(run it in a checkout of {tip[:12]})"
    return selection_command(base, tip)


# ── the watchdog ────────────────────────────────────────────────────────────────────────────────────────────────────────────

class Watchdog:
    """Kills the job's own process group when it is still alive ``delay_s`` after the start, whatever phase it hangs in (a ``git`` that does not return,
    the interpreter probe, the cleanup). Before it does, ``on_expiry(phase)`` writes a ``timeout`` verdict naming the phase, unless one is written, and
    mails a note."""

    def __init__(self, delay_s: float, on_expiry) -> None:  # noqa: ANN001 -- a callable(phase)
        self.phase = "starting"
        self._done = threading.Event()
        self._delay = delay_s
        self._on_expiry = on_expiry
        self._thread = threading.Thread(target=self._run, name="class-a-watchdog", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def finish(self) -> None:
        self._done.set()

    def _run(self) -> None:
        if self._done.wait(self._delay):
            return
        try:
            self._on_expiry(self.phase)
        except Exception:  # noqa: BLE001 -- the kill below is what matters
            pass
        meta._kill_child()                 # the reporter child has a session of its own: the group kill below does not reach it
        if os.getpgid(0) == os.getpid():
            os.killpg(os.getpid(), signal.SIGKILL)
        os.kill(os.getpid(), signal.SIGKILL)


# ── the job ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────

class Superseded(Exception):
    """A newer tip was launched while this job waited for the flight lock."""


class QueueTimeout(Exception):
    """The flight lock stayed with another job for :func:`queue_s`."""


def _superseded(directory: Path, repo: Path, tip: str, since: float) -> bool:
    """A newer tip was launched after this job was: the newest launch's note names another tip that contains this one, and is no older than *since*,
    the moment this job's own launch began (an older launch's note, written before that, never supersedes it). The launch time, not the job process's
    start, is the mark: a job that gets going late on a loaded host must still see a launch that came after its own. The containment is needed too:
    an older push's launcher can write its note after a newer push's did."""
    latest = handover.read_json(latest_path(directory, repo))
    if not (isinstance(latest, dict) and isinstance(latest.get("tip"), str) and latest["tip"] != tip
            and isinstance(latest.get("at"), (int, float)) and latest["at"] >= since):
        return False
    return gate._git(repo, "merge-base", tip, latest["tip"], check=False).strip() == tip


class _OwedLock:
    """A short exclusive lock on the owed file (``<repo>.class-a.owed.lock``) for a read-modify-write: tried for 10 s, then the caller goes on without."""

    def __init__(self, directory: Path, repo: Path) -> None:
        self._path = directory / f"{_repo_key(repo)}.class-a.owed.lock"
        self._fd: int | None = None

    def __enter__(self) -> bool:
        self._fd = meta._open_lock(self._path)
        until = time.monotonic() + 10
        while not meta._try_lock(self._fd):
            if time.monotonic() >= until:
                os.close(self._fd)
                self._fd = None
                return False
            threading.Event().wait(0.1)
        return True

    def __exit__(self, *exc: object) -> None:
        if self._fd is not None:
            os.close(self._fd)


def _owed_rows(directory: Path, repo: Path) -> list[dict]:
    """Every entry of the owed file, in the order recorded, the ones no job will scan any more included."""
    body = handover.read_json(owed_path(directory, repo))
    rows = body.get("owed") if isinstance(body, dict) else None
    return [r for r in rows or [] if isinstance(r, dict) and isinstance(r.get("tip"), str) and isinstance(r.get("base"), str)
            and isinstance(r.get("at"), (int, float))]


def _scannable(rows: list[dict]) -> list[dict]:
    """The entries a job still scans: three days old at most, the newest ``OWED_KEEP``."""
    cutoff = time.time() - OWED_TTL_S
    return [r for r in rows if r["at"] > cutoff][-OWED_KEEP:]


def _write_owed(directory: Path, repo: Path, rows: list[dict]) -> bool:
    return handover.write_private_json(owed_path(directory, repo), {"owed": rows})


def read_owed(directory: Path, repo: Path) -> list[dict]:
    """The pushes that were not judged and are still to be scanned: each ``{"tip", "base", "to", "at", "why"}``."""
    return _scannable(_owed_rows(directory, repo))


def add_owed(directory: Path, repo: Path, entry: dict) -> bool:
    """Record *entry* (it replaces one of the same tip); False when the file could not be written."""
    with _OwedLock(directory, repo):
        return _write_owed(directory, repo, [*(r for r in _owed_rows(directory, repo) if r["tip"] != entry["tip"]), entry])


def drop_owed(directory: Path, repo: Path, tips: set[str]) -> bool:
    """Remove the entries of *tips*; False when the file could not be written."""
    with _OwedLock(directory, repo):
        return _write_owed(directory, repo, [r for r in _owed_rows(directory, repo) if r["tip"] not in tips])


def lost_owed(directory: Path, repo: Path) -> list[dict]:
    """The entries no job will scan (:func:`_scannable`): each is told, then removed (:func:`drop_lost`), so a job killed between the two leaves it
    to be told again."""
    with _OwedLock(directory, repo):
        rows = _owed_rows(directory, repo)
        kept = _scannable(rows)
        return [r for r in rows if r not in kept]


def drop_lost(directory: Path, repo: Path, entries: list[dict]) -> bool:
    """Remove exactly *entries*: a newer entry of the same tip stays. False when the file could not be written."""
    with _OwedLock(directory, repo):
        return _write_owed(directory, repo, [r for r in _owed_rows(directory, repo) if r not in entries])


def lost_mail(entry: dict) -> str:
    why = "it is more than 3 days old" if entry["at"] <= time.time() - OWED_TTL_S else f"more than {OWED_KEEP} newer pushes are owed"
    return (f"class-a report for your push {entry['tip'][:12]}: it was not judged and is no longer owed ({why}), so no report will be made.\n"
            f"reproduce: {selection_command(entry['base'], entry['tip'])}")


def split_owed(repo: Path, base: str, tip: str, owed: list[dict]) -> tuple[list[dict], list[dict]]:
    """``(the entries whose push is in *tip*, the entries that can never be scanned)``: a commit that no longer resolves, or a base with no history in
    common with *base*. An entry whose push is not in *tip* is in neither: it stays owed for a job that holds it."""
    def commit(sha: str) -> str:
        return gate._git(repo, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}", check=False).strip()

    def fork(one: str, other: str) -> str:
        return gate._git(repo, "merge-base", one, other, check=False).strip()

    held: list[dict] = []
    gone: list[dict] = []
    for entry in owed:
        if not (commit(entry["tip"]) and commit(entry["base"]) and fork(base, entry["base"])):
            gone.append(entry)
        elif fork(entry["tip"], tip) == commit(entry["tip"]):
            held.append(entry)
    return held, gone


def gone_mail(entry: dict) -> str:
    return (f"class-a report for your push {entry['tip'][:12]}: it was not judged, and its commits are no longer in this repository, so no report "
            "will be made.")


def load_seen(directory: Path, repo: Path, to: str) -> set[str]:
    """The ids of the items in files the pushes did not change that were last mailed to *to*; empty when none, or when that mail is a day old (they
    are mailed in full again)."""
    body = handover.read_json(seen_path(directory, repo, to))
    at = body.get("at") if isinstance(body, dict) else None
    if not isinstance(at, (int, float)) or time.time() - at > SEEN_TTL_S:
        return set()
    return {i for i in body.get("others", []) if isinstance(i, str)}


def _queue(directory: Path, repo: Path, tip: str, since: float) -> int:
    """Take the repository's flight lock (one class-A job at a time) and return its open file, or raise Superseded, QueueTimeout or Aborted."""
    fd = meta._open_lock(flight_path(directory, repo))
    until = time.monotonic() + queue_s()
    pause = threading.Event()
    while True:
        if _superseded(directory, repo, tip, since):
            raise Superseded()
        if meta._try_lock(fd):
            break
        if (arrived := meta._pending()) is not None:
            raise meta.Aborted(arrived)
        if time.monotonic() >= until:
            raise QueueTimeout()
        pause.wait(1.0)
    if _superseded(directory, repo, tip, since):
        raise Superseded()
    os.utime(fd)                      # a held lock file must look fresh to the prune
    return fd


def _select(repo: Path, base: str, tree: Path, paths: set[str], deadline: float) -> list[str] | None:
    """The reached class_a files, found on a thread so the job's signals and bound are read meanwhile; None past the bound (the thread is
    abandoned: it is a daemon and ends with the process). Raises what the selection raised, and Aborted for a signal."""
    box: dict = {}

    def work() -> None:
        try:
            box["files"] = lib.reached(repo, base, tree, paths)
        except BaseException as exc:  # noqa: BLE001 -- handed to the job's thread to re-raise
            box["error"] = exc

    worker = threading.Thread(target=work, name="class-a-select", daemon=True)
    worker.start()
    while worker.is_alive():
        if (arrived := meta._pending()) is not None:
            raise meta.Aborted(arrived)
        if time.monotonic() >= deadline:
            return None
        worker.join(meta.POLL_S)
    if "error" in box:
        raise box["error"]
    return box["files"]


class StartWatch:
    """Whether the remote run has yet to start the reporter, read from what it has streamed into the job's *log* since *mark* (call it to ask): True
    until a line that is exactly the reporter's start line. The whole line, because lab-remote echoes the command it runs."""

    def __init__(self, log: Path, mark: int) -> None:
        self._log, self._pos, self._partial, self._started = log, mark, b"", False

    def __call__(self) -> bool:
        if not self._started:
            try:
                with self._log.open("rb") as fh:
                    fh.seek(self._pos)
                    data = fh.read()
            except OSError:
                data = b""
            self._pos += len(data)
            *lines, self._partial = (self._partial + data).split(b"\n")
            self._started = any(line.rstrip(b"\r") == lib.START_LINE.encode() for line in lines)
        return not self._started


def remote_command(lab_remote: str, files: list[str], kept: list[tuple[str, int]]) -> list[str]:
    """The lab-remote line: a wait for the host's copy of bound/120 minutes (at least one), no ``--host``, the same reporter command the local route
    runs (``uv run python``) with the substrate pinned on the host."""
    wait = max(1, bound_s() // 120)
    return [lab_remote, "-c", REMOTE_CLASS, "--wait", str(wait), "--", "env", "NX_TEST_T2_SUBSTRATE=none", "PYTHONUNBUFFERED=1",
            *lib.command(["uv", "run", "python"], gate.PYTEST_BASE, files, kept)]


def remote_problem(code: int | None, out: str) -> str | None:
    """Why a lab-remote run did not judge the class-A tests (its own exit codes, a killed run), else None; the meta-tests job's rule."""
    why = meta.LAB_REMOTE_NOT_RUN.get(code) if code is not None else None
    if why is None and code is not None and (code < 0 or code > 128):
        why = "the run was killed (a signal; the grant's memory cap is one cause)"
    if why is None and code in (1, 2) and not meta._DISPATCHED.search(out):
        why = "lab-remote never dispatched the command (its own refusal or crash)"
    return None if why is None else f"lab-remote exited {code}: {why}. Nothing was judged.\n{meta.clip(out)}"


def _read_since(log: Path, mark: int) -> str:
    try:
        with log.open("rb") as fh:
            fh.seek(mark)
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _log_size(log: Path) -> int:
    try:
        return log.stat().st_size
    except OSError:
        return 0


def owed_mail(tip: str, entry: dict, items: list[str], entry_paths: set[str], texts: dict[str, str] | None, reproduce: str,
              partial: bool = False) -> str:
    """The mail for an owed push (:func:`read_owed`): the items in the files THAT push changed, from a later tip's run, or "". *reproduce* is the
    reproduce text of that push's range (:func:`reproduce_text`), which goes last: the entry is dropped once this is sent, so it is how the items a
    cut mail could not hold are found. *partial* says the run did not judge everything."""
    mine = [i for i in items if lib.changed_file_item(i, entry_paths, texts)]
    if not mine:
        return ""
    match entry.get("why"):
        case "deferred":
            why = f"its run was deferred (the command never started within the queue cap) and the job for {tip[:12]} ran next"
        case "lock":
            why = f"its job gave up waiting behind another class-A job (nothing was run) and the job for {tip[:12]} ran next"
        case "unverified":
            why = f"its run judged nothing and the job for {tip[:12]} ran next"
        case "error":
            why = f"its job could not run the report and the job for {tip[:12]} ran next"
        case "partial":
            why = f"its report was partial and the job for {tip[:12]} ran next"
        case "aborted":
            why = f"its job was stopped by a signal before it judged anything and the job for {tip[:12]} ran next"
        case _:
            why = f"it was superseded by the newer push {tip[:12]} before its report ran"
    head = (f"class-a report for your push {entry['tip'][:12]}: {why}, so this is the report of the newer tree. "
            f"{len(mine)} class-A item(s) in files your push changed (the mark is path-based):")
    note = ["That run was PARTIAL, so this list may be incomplete."] if partial else []
    return "\n".join([head, *note, *lib.marked_items(mine, entry_paths, texts), f"reproduce: {reproduce}"])


class Unjudged:
    """The one path of a push that was not judged: record it as owed and word its mail, with a reproduce line."""

    def __init__(self, directory: Path, repo: Path, tip: str, base: str, to: str, result: dict) -> None:
        self.directory, self.repo, self.tip, self.base, self.to, self.result = directory, repo, tip, base, to, result
        self.command = ""                                      # the reporter command, once the files are known
        self.scan_base = base                                  # what the selection started from: older than base when earlier pushes are owed
        self.recorded = False

    @property
    def reproduce(self) -> str:
        return reproduce_text(self.command, self.scan_base, self.tip)

    def owe(self, why: str) -> bool:
        """The next job owes this push its report; False when that could not be recorded."""
        problem = ""
        try:
            self.recorded = add_owed(self.directory, self.repo, {"tip": self.tip, "base": self.base, "to": self.to, "at": time.time(), "why": why})
        except Exception as exc:  # noqa: BLE001 -- recorded in the verdict
            self.recorded, problem = False, f": {type(exc).__name__}: {exc}"
        if not self.recorded:
            self.result["owed_error"] = f"range NOT recorded as owed{problem}"
        return self.recorded

    def status(self, why: str | None) -> str:
        """Owe the push (*why*; None for a timeout, which is not run again) and say which happened."""
        return TIMEOUT_NOTE if why is None else OWED_NOTE if self.owe(why) else NOT_OWED_NOTE

    def mail(self, result: str, detail: str, why: str | None, tail: str = "") -> str:
        """Set the verdict's *result* and *detail* and return the note to mail."""
        self.result.update(result=result, detail=f"{detail}{tail}")
        return note_mail(self.tip, result, f"{detail}\n{self.status(why)}\nreproduce: {self.reproduce}{tail}")


def _kept_floors(tree: Path, files: list[str]) -> tuple[list[tuple[str, int]], str]:
    """``(the floors of the tip's ci.yml that are in this run, a note when they cannot be read)``."""
    try:
        return lib.floors_for(lib.floors(tree), files), ""
    except ValueError as exc:
        return [], f"the --require floors cannot be read ({exc}); the reporter ran with --min-tests 1 alone"


def _scan(repo: Path, tip: str, path: Path, files: list[str], kept: list[tuple[str, int]], floor_note: str, paths: set[str], log: Path,
          keep: tuple[int, ...], deadline: float, result: dict, route: str, lab_remote: str, seen: set[str], seen_out: dict,
          owed: list[tuple[dict, set[str]]], extra: list[tuple[str, str, str]], push: Unjudged) -> tuple[int, str]:
    """Run the reporter over *files* in the tip's tree (*path*): ``(the job's exit code, the mail to send or "")``; fills *result*; the ids of the
    items in files the push did not change go to *seen_out* (those the identity has been told, and how many there are) when a findings mail is to be sent; *extra* gets ``(the owed tip, identity, mail)`` for
    each push in *owed* (its entry and the paths it changed) that has an item in a file it changed. A run that did not judge everything goes
    through *push*."""
    if not (path / lib.REPORTER).exists():
        return 1, push.mail("error", f"the tip's tree has no {lib.REPORTER}", "error")
    left = max(1, int(deadline - time.monotonic()))
    mark = _log_size(log)                  # the job's own log: what the reporter printed starts here
    if route == "remote":
        # A tip whose reporter prints no start line cannot be told apart from a queued one: every second then counts against the bound.
        starts = lib.START_LINE in (path / lib.REPORTER).read_text(encoding="utf-8", errors="replace")
        try:
            code = meta.run_bounded(remote_command(lab_remote, files, kept), gate._env(), path, keep, True, left,
                                    queued=StartWatch(log, mark) if starts else None, queue_cap_s=queue_wait_s())
        except meta.StillQueued as held:
            detail = (f"the command never started within the {queue_wait_s()}s queue cap ({held.waited:.0f}s waited: the lab-run queue for its "
                      f"{REMOTE_CLASS} grant, or the host copy still being prepared); nothing was judged.")
            return 1, push.mail("deferred", detail, "deferred", f"\nIts last output:\n{meta.clip(_read_since(log, mark))}")
    else:
        interpreter = gate.pytest_python(repo, sys.executable, path, io.StringIO())
        env = gate._env()
        env["PYTHONPATH"] = os.pathsep.join(p for p in (str(path / "src"), env.get("PYTHONPATH", "")) if p)
        env["NX_TEST_T2_SUBSTRATE"] = "none"
        env["PYTHONUNBUFFERED"] = "1"
        code = meta.run_bounded(lib.command(interpreter, gate.PYTEST_BASE, files, kept), env, path, keep, False, left)
    out = _read_since(log, mark)
    items = [ln for ln in out.splitlines() if ln.startswith(lib.ITEM_PREFIX)]
    result["items"] = len(items)
    texts = lib.fail_texts(out)
    if code is None:
        detail = f"the reporter ran past the job's {bound_s()}s bound and its process group was killed."
        return 1, push.mail("timeout", detail, None, f"\nIts last output:\n{gate.output_tail(out)}")
    if route == "remote" and (unjudged := remote_problem(code, out)):
        result["exit_code"] = code
        detail, _newline, output = unjudged.partition("\n")
        return 1, push.mail("unverified", detail, "unverified", f"\n{output}" if output else "")
    note = "no-floors" if floor_note else ""
    problem = ""
    if code == 1:
        errors = [ln.split("::", 2)[-1] for ln in out.splitlines() if ln.startswith("::error")]
        note, problem = "examined-too-little", f"the reporter examined too little (exit 1: {(errors[-1] if errors else 'no ::error line')[:300]})"
    elif code != 0:
        note, problem = f"crash-exit-{code}", f"the reporter or pytest crashed (exit {code}). Its last output:\n{gate.output_tail(out)}"
    for entry, entry_paths in owed:
        again = reproduce_text(push.command, entry["base"], tip)          # the owed push's range, not this one's
        if entry.get("to") and (text := owed_mail(tip, entry, items, entry_paths, texts, again, bool(problem))):
            extra.append((entry["tip"], entry["to"], text))
    result["exit_code"] = code
    if items:
        result.update(result="findings", detail=problem or floor_note)
        partial = f"This report is PARTIAL: {problem.splitlines()[0]}\n{push.status('partial')}" if problem else ""
        body, other_ids = findings_mail(tip, files, items, paths, note, push.reproduce, seen, texts, status=partial)
        seen_out.update(others=told_ids(body, items, paths, texts, other_ids, seen), total=len(other_ids))
        if not body and partial:
            body = note_mail(tip, "partial", f"{partial}\nreproduce: {push.reproduce}")
        elif not body:
            result["quiet"] = f"{len(other_ids)} item(s) in files you did not change, the same as the last report"
        return 0, body
    if problem:
        head, _newline, output = problem.partition("\n")
        return 1, push.mail("error", head, "error", f"\n{output}" if output else "")
    result.update(result="clean", detail=floor_note)
    return 0, ""


def run_job(repo: Path, base_sha: str, tip: str, tree_sha: str, verdict: Path, log: Path, lock: Path, lock_fd: int | None, nx: str, to: str,
            launched: float = 0.0) -> int:
    """The job: queue behind any other class-A job of this repository, select, run and judge in the tip's own worktree, mail the outcome and write the
    verdict. Returns 0 for clean, findings and superseded, 1 for an error, a timeout, a deferred or an unverified run, 128+signal for a signal, 3 when another job
    holds this tree's lock and nothing was done."""
    try:
        os.nice(NICE)                 # the selection and the reporter child run under nice
    except OSError:
        pass
    for sig in meta._SIGNALS:       # a signal the parent left ignored is dropped on arrival, never pending: a no-op handler makes it pend while blocked
        signal.signal(sig, meta._ignore_arrival)
    signal.pthread_sigmask(signal.SIG_BLOCK, meta._SIGNALS)
    if lock_fd is None:
        lock_fd = meta._open_lock(lock)
        if not meta._try_lock(lock_fd, meta.PROBE_RETRIES):
            meta._say(f"# class-a job: {lock} is held, so a job for this tree and base is running; nothing was done")
            return meta.EXIT_LOCKED
    directory = lock.parent
    started = time.monotonic()
    since = launched or time.time()
    result: dict = {"result": "error", "exit_code": None, "detail": "", "items": 0, "files": 0}
    state: dict = {"mail": "", "written": False, "mailed": "", "owed": [], "gone": []}
    seen_out: dict = {}
    extra: list[tuple[str, str, str]] = []
    push = Unjudged(directory, repo, tip, base_sha, to, result)

    def body_of(extra: dict) -> dict:
        return {"version": VERSION, "tip": tip, "tree": tree_sha, "base": base_sha, "seconds": round(time.monotonic() - started, 1),
                "finished_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "log": str(log), **extra}

    def expired(phase: str) -> None:       # the watchdog: the job outlived life_s() in *phase*
        if state["written"]:
            return
        detail = f"phase {phase!r} was still running {life_s()}s after the start: the job killed its own process group"
        note = OWED_NOTE if push.recorded else TIMEOUT_NOTE
        mailed = send_mail(nx, to, tip, note_mail(tip, "timeout", f"{detail}\n{note}\nreproduce: {push.reproduce}"))
        handover.write_private_json(verdict, body_of({**result, "result": "timeout", "detail": detail, "mail": mailed or "mailed"}))

    watch = Watchdog(life_s(), expired)
    watch.start()
    workdir: Path | None = None
    tree: gate.Tree | None = None
    slot_fd: int | None = None
    exit_code = 1
    try:
        # The pushing worktree is usually one-shot and can go while this job waits: from here on git runs against the common directory, which is also
        # the working directory (of the mail client too), and the selector is loaded now because it lives in that worktree's scripts/.
        gitdir = common_dir(repo)
        os.chdir(gitdir)
        push.repo = gitdir
        import select_affected_tests  # noqa: F401, PLC0415
        meta._say(f"# class-a job pid={os.getpid()} tip={tip} tree={tree_sha} base={base_sha} bound={bound_s()}s margin={margin_s()}s to={to or '-'}")
        watch.phase = "queued"
        flight_fd = _queue(directory, gitdir, tip, since)     # held to the end of the process: the kernel releases it
        deadline = time.monotonic() + bound_s()
        route, lab_remote = meta.meta_route()
        meta._say(f"# route: {route}" + (f" ({lab_remote})" if lab_remote else "") + f"; flight lock fd {flight_fd}")
        if route == "missing":
            state["mail"] = push.mail("unverified", ("lab-remote is not on PATH and this host has no lab-run, so the class-A report was not run (a laptop "
                                                     "does not run it). Set NX_LOCAL_HEAVY=1 to run it here, or run the reproduce line from a "
                                                     "lab-remote machine."), "unverified")
        else:
            watch.phase = "checkout"
            workdir = Path(tempfile.mkdtemp(prefix="class-a-job.", dir=tmp_root()))
            tree, slot_fd = meta._make_tree(gitdir, tip, workdir, directory, route, KIND)
            path = tree.__enter__()
            if (arrived := meta._pending()) is not None:       # a signal during the checkout waited for it to finish
                raise meta.Aborted(arrived)
            watch.phase = "outbound paths"
            paths = gate.outbound_paths(gitdir, base_sha, tip)
            # What earlier jobs did not judge is this job's too, where its tip holds it.
            owed, gone = split_owed(gitdir, base_sha, tip, read_owed(directory, gitdir))
            state["gone"] = [e["tip"] for e in gone]
            for entry in gone:
                meta._say(f"# class-a job: owed push {entry['tip']} (base {entry['base']}) is skipped: its commits cannot be scanned")
                if entry.get("to"):
                    extra.append((entry["tip"], entry["to"], gone_mail(entry)))
            if gone:
                result["owed_gone"] = state["gone"]
            # A relaunch of an owed push finds itself owed: its own report covers it, so it gets no second mail.
            ranges = [(e, gate.outbound_paths(gitdir, e["base"], e["tip"])) for e in owed if (e["tip"], e["base"]) != (tip, base_sha)]
            state["owed"] = [e["tip"] for e in owed]
            # The merge base, not one entry's base: entries are recorded when their jobs give up, in no order of history.
            oldest = gate._git(gitdir, "merge-base", "--octopus", base_sha, *(e["base"] for e in owed)).strip() if owed else base_sha
            push.scan_base = oldest
            union = gate.outbound_paths(gitdir, oldest, tip) if owed else paths
            watch.phase = "selection"
            files = _select(gitdir, oldest, path, union, deadline)
            if files is None:
                state["mail"] = push.mail("timeout", f"the selection ran past {bound_s()}s and was stopped", None)
            elif not files:
                result.update(result="clean", detail=lib.NOTHING_LINE)
                exit_code = 0
            else:
                result["files"] = len(files)
                watch.phase = "reporter"
                seen = load_seen(directory, repo, to) if to else set()
                keep = tuple(fd for fd in (lock_fd, slot_fd) if fd is not None)
                kept, floor_note = _kept_floors(path, files)
                push.command = lib.reproduce(gate.PYTEST_BASE, files, kept)
                interpreter_repo = repo if repo.is_dir() else gitdir            # a removed worktree has no environment: the primary's serves
                exit_code, state["mail"] = _scan(interpreter_repo, tip, path, files, kept, floor_note, paths, log, keep, deadline, result, route,
                                                 lab_remote, seen, seen_out, ranges, extra, push)
    except Superseded:
        state["mail"] = push.mail("superseded", "a newer tip was launched while this job waited: nothing was run", "superseded")
        exit_code = 0
    except QueueTimeout:
        state["mail"] = push.mail("unverified", f"another class-A job held this repository's flight lock for {queue_s()}s: nothing was run", "lock")
    except meta.Aborted as stop:
        state["mail"] = push.mail("aborted", f"stopped by signal {stop.signum}", "aborted")
        exit_code = 128 + stop.signum
    except (gate.GateError, OSError) as exc:
        state["mail"] = push.mail("error", f"the job could not run: {exc}", "error")
    except Exception as exc:  # noqa: BLE001 -- whatever raised, the verdict and the mail say so and the worktree still goes
        state["mail"] = push.mail("error", f"the job crashed: {type(exc).__name__}: {exc}", "error")
    finally:
        # The signals stay blocked: nothing below can be interrupted, and one that arrived waits until the process is gone. Each step is its own try:
        # a fault in one never keeps the verdict from being written.
        watch.phase = "cleanup"
        for step in (lambda: tree.__exit__(None, None, None) if tree is not None else None,
                     lambda: shutil.rmtree(workdir, ignore_errors=True) if workdir is not None else None,
                     lambda: os.close(slot_fd) if slot_fd is not None else None):
            try:
                step()
            except Exception:  # noqa: BLE001
                pass
        watch.phase = "mail"
        try:
            state["mailed"] = send_mail(nx, to, tip, state["mail"]) if state["mail"] else ""
        except Exception as exc:  # noqa: BLE001
            state["mailed"] = f"not mailed: {type(exc).__name__}: {exc}"
        if state["mail"] and not state["mailed"] and result["result"] == "findings" and to:
            try:
                handover.write_private_json(seen_path(directory, repo, to), {**seen_out, "tip": tip, "at": time.time()})
            except Exception:  # noqa: BLE001
                pass
        # A partial run (the reporter exited non-zero) judged nothing it did not list: only what is mailed leaves the owed file.
        judged = result["result"] == "clean" or (result["result"] == "findings" and result["exit_code"] == 0)
        if result["result"] == "clean" and result["files"] > 0 and to:        # a clean scan: there is nothing at base to remember
            try:
                seen_path(directory, repo, to).unlink(missing_ok=True)
            except OSError:
                pass
        owed_mails, sent, unsent = [], set(), set()
        for owed_tip, owed_to, owed_text in extra:
            try:
                problem = send_mail(nx, owed_to, tip, owed_text)
            except Exception as exc:  # noqa: BLE001
                problem = f"not mailed: {type(exc).__name__}: {exc}"
            (unsent if problem else sent).add(owed_tip)
            owed_mails.append(f"{owed_to}: {problem or 'mailed'}")
        # An owed entry goes once its mail is sent, or when there is nothing to send: a judged range with no item of its own, or commits that are
        # gone and no identity to tell. One whose mail failed stays for the next job, this push's own report included (a relaunch of an owed push).
        if state["mail"] and state["mailed"]:
            unsent.add(tip)
        nothing = set(state["gone"]) | (set(state["owed"]) if judged else set())
        def still_owed(count: int) -> None:          # a removal that did not happen repeats a mail: never silently
            note = f"{count} owed push(es) NOT removed from the owed file: a later job may mail them again"
            result["owed_error"] = "; ".join(filter(None, (result.get("owed_error"), note)))
            meta._say(f"# class-a job: {note}")

        if done := sent | (nothing - unsent):
            try:
                removed = drop_owed(directory, push.repo, done)
            except Exception:  # noqa: BLE001
                removed = False
            if not removed:
                still_owed(len(done))
        try:                                 # entries no job will scan any more (too old, or pushed off the end of the list) are told so
            told = []
            for entry in lost_owed(directory, push.repo):
                if entry.get("to") and not (entry["tip"] == tip and judged):
                    problem = send_mail(nx, entry["to"], tip, lost_mail(entry))
                    owed_mails.append(f"{entry['to']}: {problem or 'mailed'}")
                    if problem:
                        continue
                told.append(entry)
            if told and not drop_lost(directory, push.repo, told):
                still_owed(len(told))
        except Exception as exc:  # noqa: BLE001
            meta._say(f"# class-a job: the pushes no longer owed could not be told: {type(exc).__name__}: {exc}")
        if owed_mails:
            result["owed_mail"] = owed_mails
        if state["mail"]:
            mail_field = state["mailed"] or "mailed"
        elif result.get("quiet"):
            mail_field = f"nothing to mail ({result['quiet']})"
        else:
            mail_field = "nothing to mail"
        watch.phase = "verdict"
        try:
            written = handover.write_private_json(verdict, body_of({**result, "mail": mail_field}))
        except Exception:  # noqa: BLE001
            written = False
        state["written"] = True
        watch.finish()
        meta._say(f"# class-a job {result['result']} in {time.monotonic() - started:.1f}s ({mail_field}); verdict "
                  f"{'written to ' + str(verdict) if written else 'NOT written: ' + str(verdict) + ' is not in a private directory'}")
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    ident = sub.add_parser("identity", help="print the pusher's identity id (nothing when there is none)")
    ident.add_argument("--nx", default="")
    for name, text in (("job", "queue, run the scan on the tip's tree, mail the outcome and write the verdict (what launch starts)"),
                       ("launch", "start the job detached, unless one for this tree and base is running or ended; print its line")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--repo", type=Path, required=True)
        p.add_argument("--base", required=True, help="the base commit (full id)")
        p.add_argument("--tip", required=True, help="the tip commit (full id)")
        p.add_argument("--tree", required=True, help="the tip's tree id")
        p.add_argument("--nx", default="", help="the installed nx, which mails the outcome")
        p.add_argument("--to", default="", help="the pusher's identity id (the launcher's `identity` answer)")
        if name == "job":
            p.add_argument("--launched", type=float, default=0.0, help="when the launch that started this job began (epoch seconds)")
            p.add_argument("--verdict", type=Path, required=True)
            p.add_argument("--log", type=Path, required=True)
            p.add_argument("--lock", type=Path, required=True)
            p.add_argument("--lock-fd", type=int, default=None)
        else:
            p.add_argument("--dir", type=Path, default=None, help="the private directory (default: the hand-over file's)")
            p.add_argument("--python", default=sys.executable)
    args = parser.parse_args(argv)
    if args.cmd == "identity":
        sys.stdout.write(identity_of(args.nx) + "\n")
        return 0
    if args.cmd == "launch":
        try:
            started = launch(args.repo.resolve(), args.python, args.base, args.tip, args.tree, args.dir or meta.default_dir(), args.nx, args.to)
        except (gate.GateError, OSError) as exc:
            sys.stdout.write(f"PUSH_CLASS_A_BACKGROUND_FAILED class-a: {exc}\n")
            return 1
        if started.pid is not None:
            sys.stdout.write(DEFERRED + "\n")
        sys.stdout.write(started.line + "\n")
        if started.pid is not None and not args.to:
            sys.stdout.write(f"PUSH_CLASS_A_NOTE no mailbox: class-A results go to {started.files.log}\n")
        return 0
    # Absolute before the job changes its working directory; not resolved, so the private-directory check still sees a link for what it is.
    return run_job(args.repo.resolve(), args.base, args.tip, args.tree, args.verdict.absolute(), args.log.absolute(), args.lock.absolute(),
                   args.lock_fd, args.nx, args.to, args.launched)


if __name__ == "__main__":
    sys.exit(main())
