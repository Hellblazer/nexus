#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run a pytest command under a stall watchdog, so a hung or killed run fails loud.

    python scripts/watched_pytest.py [options] -- uv run pytest tests/daemon/ ...

Made for hand runs on remote test hosts (qwentescence, qwent-test, hellmini),
where a run that hangs or dies quietly used to cost half an hour before anyone
looked (nexus-hlvg1: a native-Windows run was killed at 23% by a test's
console-wide Ctrl+Break and nothing said so for 30 minutes).

What it adds to the command:

* ``-v`` and ``-o faulthandler_timeout=<s>``, so the log names each test as it
  starts and a test that runs past the timeout dumps every thread's stack.
* A watchdog on the output. No output for ``--stall`` seconds is a hang: the
  whole process tree is killed, the hung test is named (the last ``-v`` line
  with no result), and the exit is 124.
* Death by a console Ctrl event (Windows ``STATUS_CONTROL_C_EXIT``, POSIX
  SIGINT) is named as that, exit 125, with the test that was running. This
  watcher ignores Ctrl+Break and Ctrl+C itself, so it survives to report it.
* A JSON status file, rewritten every ``--heartbeat`` seconds while the run is
  live and once at the end, that a poller reads in one call instead of
  guessing from a log: ``state`` is running, passed, failed, stalled,
  console_break, timeout or error.
* The tree the run saw, for a status file used as PROOF of a green run (``scripts/push_check_gate.py``, nexus-igea9):
  ``host`` (where it ran), ``tree`` (the sha of ``HEAD^{tree}`` in the run's directory), ``tree_dirty`` (true when a tracked file differs from HEAD
  or any untracked, unignored file exists (at the start or at the end of the run), except a run's own ``*.json`` / ``*.log`` at
  the root or under output/ and lab-out/) and ``summary`` (pytest's final counts line, ``131 passed, 1 skipped in 12.6s``). Outside a git repository ``tree``
  and ``tree_dirty`` are null, which no proof accepts.
* ``head``, the commit ``HEAD`` named when the run started (``git rev-parse HEAD`` in the run's directory; null outside a checkout). The
  push gate carries a docs-readers proof across a rebase only when ``tree`` is that commit's tree and the tip's own patches are the
  commit's own patches over a base that moved on, so a proof without ``head`` counts for the tip's exact tree only.
* What a finished, failed run failed: ``failed_tests`` and ``error_tests`` and ``failed_count`` and ``error_count`` (from pytest's
  final counts line). A name is reported only when the run also showed that test's own result: a ``-v`` result line
  (``t.py::test_x FAILED``, or the xdist ``[gw0] [ 50%] FAILED t.py::test_x``, with the progress column of the default,
  ``count`` and ``times`` console styles) before the report sections, or, for a collection error (which has no result line), the
  ``ERROR collecting <id>`` header of the ERRORS section. The names come from pytest's short test summary; when it lists no ``ERROR``
  lines (``-rf``) the errors named are the ones whose result line or collection header the run showed. A name list that disagrees
  with its count is dropped and only the count is reported.
  A nested pytest run's report (a test that prints a child run's stdout, or lets it inherit the console) is skipped: every
  ``test session starts`` header after the run's own opens a nested block, and nothing inside it (result lines, section headers,
  FAILED/ERROR lines, collection headers) is read until the block's own counts line.
  Limits: a nested block that never closes (the child was killed) hides the rest of the report, so the run reports counts only; a
  second real pytest session in one command is read as a nested block; a nested run whose last line is not a counts line
  (``--collect-only``, "no tests ran") never closes its block; with result-line shapes this script does not know, the names are
  dropped and the counts reported (``log_cli``'s id-less result lines are read through the running test); a nested run's output that carries no
  session header is not recognised. Counts and ``summary`` always come from the last counts line of the stream, which is the
  run's own because pytest prints it last.
* A notification of the final status (ntfy, the same channel Beszel alerts
  use, or any JSON webhook) when a URL is configured for the host.

Exit codes: the command's own when it finished, 124 stalled, 125 killed by a
console Ctrl event, 126 hit ``--max-total``, 2 bad arguments. Stdlib only.

A command that names no test selection (no path, node id, ``-k``, ``-m``, ``--lf`` or ``--sw``) gets
a one-line hint: a hand full suite mostly repeats a green run of the same tree, develop CI's or
another agent's (nexus-clmlb). It never blocks.

``-q`` is refused, because quiet output hides which test is running. Under
xdist (``-n``) the hung test cannot be named from the log; the report gives the
last result line instead.
"""

from __future__ import annotations

import argparse
import codecs
import json
import os
import platform
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import IO

#: Windows ``STATUS_CONTROL_C_EXIT`` (0xC000013A), as an unsigned and a signed exit code.
STATUS_CONTROL_C_EXIT: frozenset[int] = frozenset({0xC000013A, 0xC000013A - (1 << 32)})
EXIT_STALLED: int = 124
EXIT_CONSOLE_BREAK: int = 125
EXIT_MAX_TOTAL: int = 126
_RESULT = re.compile(r"\b(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b")
_NODEID = re.compile(r"^(?:\[gw\d+\]\s+)?(\S+\.py::\S+)")
_TAIL_LINES: int = 40
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
#: The headers of pytest's end-of-session sections. Past one, a bare nodeid line is a warnings-summary header or report text,
#: not a test running, so it never becomes the current test (a result line or an xdist progress line, which only a running
#: session prints, lifts the gate).
_END_SECTION = re.compile(
    r"^=+ (warnings summary|FAILURES|ERRORS|PASSES|short test summary info)(?: \(.*\))? =+$")
#: The header may follow text on its line: ``-v`` leaves ``t.py::test_x `` open while the test runs, and a child that inherits the
#: console starts its report on that line; a short-summary message that begins with a child's report starts on the FAILED line.
#: Group 1 is that text. Any other prefix (``E       ===...``, a failure's quoted source) is not a header.
_SESSION_START = re.compile(r"^(?:(?P<before>(?:\S+\.py::|FAILED |ERROR ).*?\s)|)=+ test session starts =+$")
#: An xdist progress line (``[gw0] [ 25%] PASSED t.py::x``).
_PROGRESS = re.compile(r"^\[gw\d+\]\s+\[\s*\d+%\]")
#: A ``FAILED``/``ERROR`` line of the short test summary: the id runs to `` - `` or the end of the line (ids can hold spaces).
_FAILED_LINE = re.compile(r"^(FAILED|ERROR) (.+?)(?: - .*)?$")
#: A collection error's ERRORS section header (``_____ ERROR collecting t.py _____``): the only evidence of a test that has no
#: result line. Setup and teardown errors have result lines, so their headers (which name the function, not the id) are not read.
_COLLECT_HEAD = re.compile(r"^_+ ERROR collecting (.+?) _+$")
#: A ``-v`` result line of a failing test, serial (``t.py::test_x FAILED  [ 50%]``) or xdist (``[gw0] [ 50%] FAILED t.py::test_x``).
#: The progress column is ``[ 50%]`` (default), ``[1/3]`` (``console_output_style=count``) or a time such as ``213.0us`` (``times``).
_COLUMN = r"(?:\[[^\]]*\]|[\d.]+[a-zµ]+)"
_SERIAL_RESULT = re.compile(rf"^(\S+\.py::.+?)\s+(FAILED|ERROR)(?:\s+{_COLUMN})?\s*$")
#: The result of a test that printed while it ran: its id stayed on the open line above, and the word and column come alone.
_BARE_RESULT = re.compile(rf"^(FAILED|ERROR)(?:\s+{_COLUMN})?\s*$")
_XDIST_RESULT = re.compile(rf"^\[gw\d+\]\s+(?:{_COLUMN}\s+)?(FAILED|ERROR)\s+(\S.*?)\s*$")
_COUNT_FAILED = re.compile(r"\b(\d+) failed\b")
_COUNT_ERROR = re.compile(r"\b(\d+) errors?\b")
_NAMED_FAILURES: int = 3
#: pytest's final counts line (``== 131 passed, 1 skipped in 12.6s ==``): a count and a verdict word, then the timing.
_SUMMARY = re.compile(r"\b\d+ (?:passed|failed|errors?|skipped|xfailed|xpassed|deselected)\b")
#: The whole final counts line: separators, the counts, ``in <N>s`` and pytest's optional ``(h:mm:ss)``. Anchored to the separators,
#: but that does not make nested report text unmatchable: on CI (``$CI``/``$BUILD_NUMBER`` set) or at ``-vv`` pytest prints each
#: short-summary message untruncated and unindented, so a message that carries a nested run's stdout puts that run's own
#: ``=== ... ===`` lines at column 0 in the outer short summary. Names are therefore never trusted from the summary alone (see
#: ``_Watch.failures``); a final line that is not the session's last is overwritten by the next one.
_FINAL_LINE = re.compile(r"^=+ (.+ in \d+(?:\.\d+)?s(?: \([^)]*\))?) =+$")


@dataclass
class Status:
    state: str
    command: list[str]
    started_at: float
    elapsed_s: float = 0.0
    exit_code: int | None = None
    pid: int | None = None
    last_output_age_s: float = 0.0
    current_test: str | None = None
    last_result_line: str | None = None
    detail: str | None = None
    log: str | None = None
    tail: list[str] = field(default_factory=list)
    tree: str | None = None
    tree_dirty: bool | None = None
    head: str | None = None
    summary: str | None = None
    host: str | None = None
    #: What a finished run failed (see the module docstring): verified names, and pytest's own counts.
    failed_tests: list[str] = field(default_factory=list)
    error_tests: list[str] = field(default_factory=list)
    failed_count: int | None = None
    error_count: int | None = None


class _Watch:
    """Tees the child's output to the log and tracks what the run is doing."""

    def __init__(self, log: IO[str]) -> None:
        self._log = log
        self._lock = threading.Lock()
        self.last_output = time.monotonic()
        self.current_test: str | None = None
        self.last_result_line: str | None = None
        self.tail: deque[str] = deque(maxlen=_TAIL_LINES)
        self.summary: str | None = None
        self._ended = False
        self._section: str | None = None
        self._short_failed: list[str] = []
        self._short_errors: list[str] = []
        self._collect_errors: list[str] = []
        #: ids whose own ``FAILED``/``ERROR`` result line the run showed (see ``_note_result``).
        self._ran_failed: list[str] = []
        self._ran_errors: list[str] = []
        #: False once a report section header has been seen: from there on, text is pytest's report or a message, never a run.
        self._running = True
        #: The run's own ``test session starts`` header has been seen; every later one opens a nested block (``_nested`` deep).
        self._started = False
        self._nested = 0
        self._counts: tuple[int, int] | None = None
        self._partial = ""

    def feed(self, text: str) -> None:
        """Take a chunk of output. A ``-v`` line stays open (no newline) while its
        test runs, so the open tail counts too: that is where a hung test sits."""
        with self._lock:
            self.last_output = time.monotonic()
            self._log.write(text)
            self._log.flush()
            *done, self._partial = (self._partial + text).split("\n")
            for line in done:
                self._see(line.rstrip("\r"), complete=True)
            if self._partial:
                self._see(self._partial.rstrip("\r"), complete=False)

    def _see(self, raw: str, *, complete: bool) -> None:
        text = _ANSI.sub("", raw)
        if complete:
            self.tail.append(raw)
            if (start := _SESSION_START.match(text)) and start.group("before") and not self._nested:
                # The text before a nested header is its own line: the running test's open line, or a short-summary FAILED line
                # whose message begins with a child's report.
                self._line_of_report(start.group("before").rstrip())
                self._see(start.group("before"), complete=False)
            if self._line_of_report(text):
                return
            if not self._nested:
                self._note_result(text)
        if self._nested:
            return                                          # a nested run's lines are not this run's tests
        if _PROGRESS.match(text):
            self._ended = False
            return
        match = _NODEID.match(text)
        if match is None:
            return
        if _RESULT.search(text):
            if complete:
                self.last_result_line = text
            self._ended = False
            # A -v line that carries its result names a finished test.
            if self.current_test == match.group(1):
                self.current_test = None
        elif self._ended and (complete or not text.endswith(" ")):
            return  # a warnings-summary header or report text; a running -v test is an open line ending in a space
        else:
            self._ended = False
            self.current_test = match.group(1)

    def _note_result(self, text: str) -> None:
        """Record a failing test's own ``-v`` result line. Only before the report sections: after them a line of this shape is
        a message or a nested run's output, not a test that ran in this session."""
        if not self._running:
            return
        if match := _XDIST_RESULT.match(text):
            word, test_id = match.groups()
        elif match := _SERIAL_RESULT.match(text):
            test_id, word = match.groups()
        elif (match := _BARE_RESULT.match(text)) and self.current_test:
            word, test_id = match.group(1), self.current_test
        else:
            return
        (self._ran_failed if word == "FAILED" else self._ran_errors).append(test_id)

    def _line_of_report(self, text: str) -> bool:
        """Track pytest's session boundaries, sections and counts on one complete line. True for a section header.

        A nested pytest run's report (``test session starts`` ... its counts line) is skipped: inside one, no header, name line or
        result line is read. Counts and summary are the exception: the last counts line of the stream wins, and pytest prints the
        run's own last, so a nested block that never closes cannot take them."""
        if (final := _FINAL_LINE.match(text)) and _SUMMARY.search(final.group(1)):
            self.summary = final.group(1).strip()
            self._counts = (int(m.group(1)) if (m := _COUNT_FAILED.search(text)) else 0,
                            int(m.group(1)) if (m := _COUNT_ERROR.search(text)) else 0)
            self._nested = max(0, self._nested - 1)
            return False
        if _SESSION_START.match(text):
            if self._started:
                self._nested += 1
            else:
                self._started = True
                self._ended, self._section, self._counts = False, None, None
            return False
        if self._nested:
            return False
        if header := _END_SECTION.match(text):
            self._ended = True
            self._running = False
            self._section = header.group(1)
            return True
        if self._section == "short test summary info" and (line := _FAILED_LINE.match(text)):
            (self._short_failed if line.group(1) == "FAILED" else self._short_errors).append(line.group(2))
        elif self._section == "ERRORS" and (head := _COLLECT_HEAD.match(text)):
            self._collect_errors.append(head.group(1))
        return False

    def last_summary(self) -> str | None:
        with self._lock:
            return self.summary

    def failures(self) -> tuple[list[str], list[str], int | None, int | None]:
        """``(failed names, error names, failed count, error count)``. A name is kept only when the run showed that test's own
        result (:meth:`_note_result`) or, for an error, its collection header; names the report lists from a message a test
        printed (a nested run's FAILED lines) never ran here and are left out. A list whose length then disagrees with pytest's
        final counts line is dropped too, and only the count is reported."""
        with self._lock:
            ran_failed, ran_errors = set(self._ran_failed), set(self._ran_errors)
            collected = set(self._collect_errors)
            failed = [name for name in self._short_failed if name in ran_failed]
            if self._short_errors:
                errors = [name for name in self._short_errors if name in ran_errors or name in collected]
            else:                    # -rf: no ERROR lines; the result lines and collection headers name them
                errors = [*dict.fromkeys(self._ran_errors), *dict.fromkeys(self._collect_errors)]
            if self._counts is None:
                return failed, errors, (len(failed) or None), (len(errors) or None)
            n_failed, n_error = self._counts
            return (failed if len(failed) == n_failed else [], errors if len(errors) == n_error else [],
                    n_failed, n_error)

    def snapshot(self) -> tuple[float, str | None, str | None, list[str]]:
        with self._lock:
            tail = [*self.tail, self._partial] if self._partial else list(self.tail)
            return (time.monotonic() - self.last_output, self.current_test,
                    self.last_result_line, tail[-_TAIL_LINES:])


#: Untracked files that are not the tree: the logs and JSON status files of runs, at the root or under ``output/`` or ``lab-out/``
#: (what a reused lab-remote copy keeps from earlier runs). Every other untracked, unignored file is part of the tree a run saw.
_RUN_OUTPUT_DIRS = ("output/", "lab-out/")
_RUN_OUTPUT_SUFFIXES = (".json", ".log")


def _is_run_output(path: str) -> bool:
    """Whether an UNTRACKED file at *path* (relative to the repository root) is the output of a run: a ``*.json`` or ``*.log``
    at the root or anywhere under ``output/`` or ``lab-out/``."""
    if not path.endswith(_RUN_OUTPUT_SUFFIXES):
        return False
    return "/" not in path or path.startswith(_RUN_OUTPUT_DIRS)


def tree_state(cwd: str | None, ignore: tuple[Path, ...] = ()) -> tuple[str | None, bool | None]:
    """``(tree sha, dirty)`` of the checkout at *cwd*: ``HEAD^{tree}``, and whether the tree the run saw differs from it. Dirty
    means a TRACKED file differs from HEAD, or ANY untracked, unignored file exists, except a run's own output
    (:func:`_is_run_output`: ``*.json`` and ``*.log`` at the root or under ``output/`` and ``lab-out/``) and the *ignore* paths (this
    run's own log and status file). A docs-readers proof from a tree carrying an extra uncommitted doc must not count.
    ``(None, None)`` when *cwd* is no checkout or the version-control tool cannot say."""
    here = cwd or "."

    def ask(*args: str) -> subprocess.CompletedProcess[str] | None:
        try:
            done = subprocess.run(["git", "-C", here, *args], capture_output=True, text=True, timeout=120, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        return done if done.returncode == 0 else None

    tree, top = ask("rev-parse", "HEAD^{tree}"), ask("rev-parse", "--show-toplevel")
    status = ask("status", "--porcelain=v1", "-z", "--untracked-files=all")
    if tree is None or top is None or status is None:
        return None, None
    root = Path(top.stdout.strip())
    skip = {p.resolve() for p in ignore} | {p.resolve().with_name(p.name + ".tmp") for p in ignore}
    skip_next = False
    for entry in (e for e in status.stdout.split("\0") if e):
        if skip_next:                      # the origin path of a rename or copy: the entry before it already counted
            skip_next = False
            continue
        if entry[:1] in ("R", "C") or entry[1:2] in ("R", "C"):
            skip_next = True
        path = entry[3:]
        if (root / path).resolve() in skip:
            continue
        if entry[:2] == "??" and _is_run_output(path):
            continue
        return tree.stdout.strip(), True
    return tree.stdout.strip(), False


def head_sha(cwd: str | None) -> str | None:
    """``git rev-parse HEAD`` of the checkout at *cwd*, or None when it is no checkout or the version-control tool cannot say."""
    try:
        done = subprocess.run(["git", "-C", cwd or ".", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = done.stdout.strip()
    return sha if done.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha) else None


#: Short options that take a value, attached to them in a cluster (``-kquick`` is ``-k quick``).
_VALUE_SHORT = frozenset("kmpocnWrX")


def _is_quiet(arg: str) -> bool:
    """``--quiet`` (or an abbreviation of it), or a short-option cluster that reaches a ``q`` before any value-taking option:
    ``-q``, ``-qq``, ``-xq``, ``-qk``; not ``-kquick`` or ``-mquick``, whose ``q`` is part of a value. Every level hides which
    test is running, and at ``-qq`` pytest drops the ``=`` separators of the counts line this script reads."""
    if arg.startswith("--"):
        return len(arg) > 3 and "--quiet".startswith(arg)
    if not re.fullmatch(r"-[A-Za-z]+", arg):
        return False
    for letter in arg[1:]:
        if letter == "q":
            return True
        if letter in _VALUE_SHORT:
            return False
    return False


def build_command(command: list[str], faulthandler_s: float) -> list[str]:
    """The command with ``-v`` and the faulthandler timeout appended.

    Appended, not inserted: pytest takes options after its paths, and the
    launcher in front of ``pytest`` (``uv run``, a venv path) is left alone.
    """
    if any(_is_quiet(arg) for arg in command):
        raise ValueError("-q hides which test is running; drop it (this script adds -v)")
    return [*command, "-v", "-o", f"faulthandler_timeout={int(faulthandler_s)}"]


#: pytest options whose value is the NEXT argument, so that argument is not a test selection.
_VALUE_OPTIONS = frozenset({
    "-n", "-m", "-k", "-o", "-p", "-c", "-W", "--tb", "--maxfail", "--durations", "--rootdir",
    "--deselect", "--ignore", "--ignore-glob", "--basetemp", "--junitxml", "--dist", "--timeout",
    "--confcutdir", "--log-level", "--import-mode",
})

#: Arguments that select a subset of the suite on their own.
_SELECTING_FLAGS = ("-k", "--keyword", "-m", "--lf", "--last-failed", "--sw", "--stepwise", "--pyargs")

SELECTION_HINT = (
    "hint: no test selection (path, node id, -k or -m), so this is a full suite. If this tree already "
    "has a green full run (develop CI or a hand run), do not repeat it; otherwise announce its change "
    "class, the tree sha and that no green full run of it exists (AGENTS.md rule 13, nexus-clmlb)."
)


def selection_hint(command: list[str]) -> str | None:
    """`SELECTION_HINT` when the pytest command selects no tests, else None. Advisory only."""
    try:
        start = next(i for i, arg in enumerate(command)
                     if arg == "pytest" or arg.endswith(("/pytest", "\\pytest", "pytest.exe")))
    except StopIteration:
        return None
    args = command[start + 1:]
    for i, arg in enumerate(args):
        if arg.startswith(_SELECTING_FLAGS):
            return None
        if arg.startswith("-"):
            continue
        if i > 0 and args[i - 1] in _VALUE_OPTIONS:
            continue
        return None
    return SELECTION_HINT


def classify(returncode: int, *, stalled: bool, over_total: bool) -> tuple[str, int]:
    """The final ``state`` and exit code for a run."""
    if stalled:
        return "stalled", EXIT_STALLED
    if over_total:
        return "timeout", EXIT_MAX_TOTAL
    if returncode in STATUS_CONTROL_C_EXIT or returncode == -signal.SIGINT:
        return "console_break", EXIT_CONSOLE_BREAK
    if returncode == 0:
        return "passed", 0
    if returncode in (1, 5):  # tests failed / none collected
        return "failed", returncode
    return "error", returncode


def _spawn(command: list[str], cwd: str | None) -> subprocess.Popen[bytes]:
    kwargs: dict[str, object] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(  # noqa: S603 -- the caller's own command, by design
        command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, bufsize=0, **kwargs,  # type: ignore[arg-type]
    )


def kill_tree(proc: subprocess.Popen[bytes]) -> None:
    """Kill the child and everything it started. Never raises."""
    if proc.poll() is not None and sys.platform == "win32":
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],  # noqa: S603,S607
                           capture_output=True, timeout=30, check=False)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _pump(stream: IO[bytes], watch: _Watch) -> None:
    """Read raw chunks, never lines: a hung test's -v line has no newline yet."""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while chunk := os.read(stream.fileno(), 65536):
        watch.feed(decoder.decode(chunk))
    if rest := decoder.decode(b"", final=True):
        watch.feed(rest)


def _ignore_console_ctrl() -> None:
    """A test that sends Ctrl+Break to the whole console must not take the watcher with it.

    Windows only. There the child runs in its own process group, so it does not
    inherit this. On POSIX the child would inherit SIG_IGN for SIGINT and its tests
    would behave differently; the child's own session already keeps a terminal
    signal aimed at the watcher's group away from it, and the reverse is the case
    this matters for only on Windows."""
    if sys.platform != "win32":
        return
    for name in ("SIGBREAK", "SIGINT"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, signal.SIG_IGN)
            except (OSError, ValueError):
                pass


def _write_status(path: Path | None, status: Status) -> None:
    if path is None:
        return
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(asdict(status), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


#: ntfy priorities by final state: a run that hung or was killed is urgent, a pass is not.
_NTFY_PRIORITY: dict[str, str] = {
    "stalled": "5", "console_break": "5", "timeout": "4", "error": "4", "failed": "4", "passed": "2",
}
_NTFY_TAGS: dict[str, str] = {
    "stalled": "hourglass,rotating_light", "console_break": "boom,rotating_light",
    "timeout": "hourglass", "error": "x", "failed": "x", "passed": "white_check_mark",
}


def resolve_notify_url(explicit: str | None, env: dict[str, str] | None = None,
                       config: Path | None = None) -> str | None:
    """``--notify-url``, else ``$WATCHED_PYTEST_NOTIFY_URL``, else the first line of
    ``~/.config/watched-pytest/notify-url``. The URL carries a private ntfy topic, so
    it lives on each host, never in the repo."""
    if explicit:
        return explicit
    env = os.environ if env is None else env
    if url := env.get("WATCHED_PYTEST_NOTIFY_URL", "").strip():
        return url
    config = config or Path.home() / ".config" / "watched-pytest" / "notify-url"
    try:
        return config.read_text(encoding="utf-8").strip().splitlines()[0].strip() or None
    except (OSError, IndexError):
        return None


def notify_request(url: str, status: Status, host: str) -> urllib.request.Request:
    """The HTTP request for *url*. ``ntfy://host/topic?title=..&click=..`` (the
    shoutrrr form Beszel uses) publishes text with ntfy headers over HTTPS; any
    other URL gets the status as JSON."""
    title = f"{host}: pytest {status.state}"
    lines = [_summary(status)]
    if status.detail:
        lines.append(status.detail)
    if status.state != "passed":
        # With a named test the tail is mostly faulthandler frames from the bottom of
        # pytest's stack; the log and the status file carry them. Without one, the
        # tail is the only clue.
        lines.append(f"log: {status.log}" if status.current_test else "\n".join(status.tail[-5:]))
    message = "\n".join(lines)
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme == "ntfy":
        query = dict(urllib.parse.parse_qsl(parsed.query))
        headers = {
            "Title": f"{query['title']}: {title}" if query.get("title") else title,
            "Priority": _NTFY_PRIORITY.get(status.state, "3"),
            "Tags": _NTFY_TAGS.get(status.state, ""),
        }
        if query.get("click"):
            headers["Click"] = query["click"]
        target = urllib.parse.urlunsplit(("https", parsed.netloc, parsed.path, "", ""))
        return urllib.request.Request(target, data=message.encode(), headers=headers, method="POST")
    body = json.dumps({
        "title": title, "message": message,
        **{k: v for k, v in asdict(status).items() if k != "tail"},
    }).encode()
    return urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"},
                                  method="POST")


def _notify(url: str, status: Status) -> str | None:
    try:
        request = notify_request(url, status, platform.node() or "unknown-host")
        with urllib.request.urlopen(request, timeout=15):  # noqa: S310 -- the host's own configured URL
            return None
    except (OSError, ValueError) as exc:
        # Never echo the URL: it holds the private topic.
        return f"notify failed: {type(exc).__name__}"


def _failure_clause(status: Status) -> str:
    """``2 failed, 1 error: a, b, c (+1 more)``: the counts pytest printed, and the names that agree with them."""
    n_failed, n_error = status.failed_count or 0, status.error_count or 0
    counts = [f"{n_failed} failed"] * bool(n_failed) + [f"{n_error} {'error' if n_error == 1 else 'errors'}"] * bool(n_error)
    if not counts:
        return ""
    names = [*status.failed_tests, *status.error_tests]
    shown = ", ".join(names[:_NAMED_FAILURES])
    more = f" (+{len(names) - _NAMED_FAILURES} more)" if len(names) > _NAMED_FAILURES else ""
    return ", ".join(counts) + (f": {shown}{more}" if names else "")


def _summary(status: Status) -> str:
    """The one-line verdict. A stalled, timed-out or console-broken run names the test in flight; a failed or errored run also
    names what pytest reported as failed (an interrupted run, exit 2, names both)."""
    clause = _failure_clause(status) if status.state in ("failed", "error") and status.exit_code else ""
    if status.current_test:
        where = f" in {status.current_test}" + (f"; {clause}" if clause else "")
    else:
        where = f": {clause}" if clause else ""
    return f"{status.state} (exit {status.exit_code}) after {status.elapsed_s:.0f}s{where}"


def run(args: argparse.Namespace, out: IO[str]) -> int:
    try:
        command = build_command(args.command, args.faulthandler_timeout or args.stall)
    except ValueError as exc:
        sys.stderr.write(f"watched_pytest: {exc}\n")
        return 2
    if (hint := selection_hint(args.command)) is not None:
        print(f"watched_pytest: {hint}", file=out)
    log_path = Path(args.log)
    status_path = Path(args.status) if args.status else None
    _ignore_console_ctrl()
    started = time.time()
    t0 = time.monotonic()
    status = Status(state="running", command=command, started_at=started, log=str(log_path))
    own_files = tuple(p for p in (log_path, status_path) if p is not None)
    status.tree, status.tree_dirty = tree_state(args.cwd, own_files)
    status.head = head_sha(args.cwd) if status.tree is not None else None
    status.host = platform.node() or "unknown"
    with log_path.open("w", encoding="utf-8") as log:
        watch = _Watch(log)
        proc = _spawn(command, args.cwd)
        status.pid = proc.pid
        assert proc.stdout is not None
        reader = threading.Thread(target=_pump, args=(proc.stdout, watch), daemon=True)
        reader.start()
        stalled = over_total = False
        next_beat = 0.0
        while proc.poll() is None:
            age, current, last_result, tail = watch.snapshot()
            elapsed = time.monotonic() - t0
            if age >= args.stall:
                stalled = True
            elif args.max_total and elapsed >= args.max_total:
                over_total = True
            if stalled or over_total:
                kill_tree(proc)
                break
            if elapsed >= next_beat:
                status.elapsed_s, status.last_output_age_s = elapsed, age
                status.current_test, status.last_result_line, status.tail = current, last_result, tail
                _write_status(status_path, status)
                next_beat = elapsed + args.heartbeat
            time.sleep(min(1.0, args.stall / 4))
        proc.wait()
        reader.join(timeout=10)
    age, current, last_result, tail = watch.snapshot()
    state, code = classify(proc.returncode, stalled=stalled, over_total=over_total)
    status.state, status.exit_code = state, code
    status.elapsed_s, status.last_output_age_s = time.monotonic() - t0, age
    if state in ("passed", "failed"):
        current = None  # pytest ran to its own end: nothing is in flight, whatever the report text looked like
    status.current_test, status.last_result_line, status.tail = current, last_result, tail
    status.summary = watch.last_summary()
    status.failed_tests, status.error_tests, status.failed_count, status.error_count = watch.failures()
    # What the run saw must still be what is there: a tree that moved or was edited while it ran is not the tree it proves.
    end_tree, end_dirty = tree_state(args.cwd, own_files)
    if status.tree is not None and (end_tree != status.tree or end_dirty):
        status.tree_dirty = True
    if state == "stalled":
        status.detail = f"no output for {args.stall:.0f}s; killed the process tree"
    elif state == "console_break":
        status.detail = (f"the run died to a console Ctrl event (exit {proc.returncode}); "
                         "a test probably sent Ctrl+Break to a pid outside its own process group")
    elif state == "timeout":
        status.detail = f"ran past --max-total {args.max_total:.0f}s; killed the process tree"
    if not args.no_notify and (notify_url := resolve_notify_url(args.notify_url)):
        if (problem := _notify(notify_url, status)) is not None:
            status.detail = f"{status.detail or ''}; {problem}".lstrip("; ")
    _write_status(status_path, status)
    print(f"watched_pytest: {_summary(status)}", file=out)
    if state in ("stalled", "console_break", "timeout"):
        print(f"watched_pytest: {status.detail}", file=out)
        for line in tail[-15:]:
            print(f"  | {line}", file=out)
    return code


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="watched_pytest", description=(__doc__ or "").split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--stall", type=float, default=180.0,
                        help="seconds of silence that count as a hang (default 180)")
    parser.add_argument("--faulthandler-timeout", type=float, default=None,
                        help="pytest faulthandler_timeout; default: the --stall value, so a "
                             "hung test dumps its stacks before the kill")
    parser.add_argument("--max-total", type=float, default=0.0,
                        help="hard cap on the whole run in seconds (default: none)")
    parser.add_argument("--heartbeat", type=float, default=30.0,
                        help="seconds between status-file rewrites while running (default 30)")
    parser.add_argument("--log", default="watched-pytest.log", help="output log path")
    parser.add_argument("--status", default="watched-pytest.status.json",
                        help="JSON status file path ('' to disable)")
    parser.add_argument("--notify-url", default=None,
                        help="where to send the final status: an ntfy://host/topic?title=..&click=.. "
                             "URL (published as ntfy text) or any URL (JSON POST). Default: "
                             "$WATCHED_PYTEST_NOTIFY_URL, else ~/.config/watched-pytest/notify-url, "
                             "else none")
    parser.add_argument("--no-notify", action="store_true",
                        help="send nothing, even when a URL is configured")
    parser.add_argument("--cwd", default=None, help="run the command here")
    parser.add_argument("command", nargs=argparse.REMAINDER,
                        help="the pytest command, after --")
    args = parser.parse_args(argv)
    if args.command and args.command[0] == "--":
        args.command = args.command[1:]
    if not args.command:
        parser.error("no command: pass the pytest invocation after --")
    if args.stall <= 0 or args.heartbeat <= 0:
        parser.error("--stall and --heartbeat must be positive")
    return args


def main(argv: list[str] | None = None) -> int:
    return run(parse_args(sys.argv[1:] if argv is None else argv), sys.stdout)


if __name__ == "__main__":
    sys.exit(main())
