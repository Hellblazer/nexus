#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-3ceda.11; tests
# class: A
"""Sleep-count ratchet in report mode: the test tree's ``time.sleep`` calls are reported against a baseline and fail only
above an alarm line (nexus-3ceda.11; RDR-258 Phase 3, nexus-2jomg.4).

    sleep_ratchet.py check                                 # value line; exit 10 only above the alarm line
    sleep_ratchet.py check --history H.json --label SHA --summary S.md
    sleep_ratchet.py update                                # rewrite the baseline for today's count; refuses a raise
    sleep_ratchet.py update --allow-raise                  # the rare legitimate raise

A test that sleeps is guessing how long the work takes, and under load it guesses wrong. Wait on the
work instead: ``settle()`` on what is still pending, or a virtual clock (``tests/_settle.py``
``FakeClock``) for code that takes ``clock=``.

Counted: every call of ``time.sleep`` in a tracked ``tests/**/*.py`` file, through ``import time``
(any alias) or ``from time import sleep`` (any alias), read from the syntax tree. Not counted: a
sleep inside a string (a child process's script), ``asyncio.sleep``, a clock object's ``sleep``,
``time.sleep`` held as a value and called by another name, ``Event().wait(n)``, and a file that does
not parse. The count is a floor that guards against drift, not a census of every wait.

``scripts/sleep-ceiling.txt`` holds two lines: ``tests <baseline>``, where the count stood at the last review,
and ``alarm_line <line>``, Sam's line (RDR-258 Phase 3, 2026-11-28: 535 over a baseline of 508). Every run prints
``sleep value= baseline= vs_baseline= delta= trend(10)= alarm_line= verdict:`` (``tests/_report_mode.py``). At or
under the baseline the verdict is ``ok``; above it and up to the line it is ``report`` (a ``::warning::``, exit 0),
so a change that adds a few sleeps no longer edits the ceiling file; past the line it is ``fail`` (exit 10). A
baseline above the count is a note: ``update`` lowers it. Moving the alarm line is Sam's, in a reviewed commit.
``--history FILE`` keeps the last 10 runs for the delta and the trend (CI carries the file between runs in an
``actions/cache`` entry), and ``--summary FILE`` appends the line to a markdown summary.
"""

from __future__ import annotations

import argparse
import ast
import os
import subprocess
import sys
import warnings
from dataclasses import dataclass, field
from pathlib import Path

# The report-mode helper lives in tests/ (stdlib only); `python3 scripts/x.py` has scripts/ on sys.path, not the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests import _report_mode as rm  # noqa: E402

TEST_GLOBS: tuple[str, ...] = ("tests/**.py",)
CEILING_FILE: str = "scripts/sleep-ceiling.txt"
#: The history rows carry the count under this key.
HISTORY_KEYS: tuple[str, ...] = ("sleeps",)

EXIT_OK: int = 0
EXIT_OVER: int = 10

HEADER: str = """\
# Sleep-count baseline and alarm line (scripts/sleep_ratchet.py, nexus-3ceda.11; RDR-258 Phase 3): `tests` is where the
# tracked tests/**/*.py files' time.sleep count stood at the last review (`python3 scripts/sleep_ratchet.py update`
# writes it); `alarm_line` is the line the check fails above. Between the two it reports. The alarm line is Sam's: moving
# it is a reviewed commit that says why.
"""

_HINT = "wait on the work instead: settle() or FakeClock in tests/_settle.py"


@dataclass(frozen=True)
class Findings:
    errors: list[str]
    count: int
    ceiling: int | None
    alarm: int | None = None
    verdict: str = rm.OK
    notes: list[str] = field(default_factory=list)


def _git_files(root: Path, globs: tuple[str, ...]) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--", *globs],
        check=True,
        capture_output=True,
    ).stdout
    return sorted(p for p in out.decode().split("\0") if p and (root / p).is_file())


def _sleeps_in(source: str) -> int:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter(
                "ignore", SyntaxWarning
            )  # a test file's own escape-sequence slips
            tree = ast.parse(source)
    except SyntaxError:
        return 0
    modules: set[str] = set()  # names bound to the time module
    funcs: set[str] = set()  # names bound to time.sleep
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(a.asname or a.name for a in node.names if a.name == "time")
        elif isinstance(node, ast.ImportFrom) and node.module == "time":
            funcs.update(a.asname or a.name for a in node.names if a.name == "sleep")
    count = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if (
            isinstance(f, ast.Attribute)
            and f.attr == "sleep"
            and isinstance(f.value, ast.Name)
            and f.value.id in modules
        ):
            count += 1
        elif isinstance(f, ast.Name) and f.id in funcs:
            count += 1
    return count


def count_sleeps(root: Path) -> dict[str, int]:
    """``{path: calls}`` for every tracked test file holding at least one ``time.sleep`` call."""
    counts: dict[str, int] = {}
    for rel in _git_files(root, TEST_GLOBS):
        n = _sleeps_in((root / rel).read_text(encoding="utf-8", errors="replace"))
        if n:
            counts[rel] = n
    return counts


def _read_line(root: Path, key: str) -> int | None:
    path = root / CEILING_FILE
    if not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split("#", 1)[0].split()
        if len(parts) == 2 and parts[0] == key:
            return int(parts[1])
    return None


def read_ceiling(root: Path) -> int | None:
    """The baseline: where the count stood at the last review."""
    return _read_line(root, "tests")


def read_alarm(root: Path) -> int | None:
    """The alarm line: the check fails above it."""
    return _read_line(root, "alarm_line")


def check(root: Path) -> Findings:
    files = _git_files(root, TEST_GLOBS)
    count = sum(count_sleeps(root).values())
    ceiling, alarm = read_ceiling(root), read_alarm(root)
    errors: list[str] = []
    notes: list[str] = []
    verdict = rm.OK
    if not files:
        errors.append(
            "counted no test files: the glob reached nothing, so a pass would mean nothing"
        )
    if ceiling is None:
        errors.append(
            f"no baseline: {CEILING_FILE} needs a `tests <baseline>` line (`sleep_ratchet.py update`)"
        )
    if alarm is None:
        errors.append(f"no alarm line: {CEILING_FILE} needs an `alarm_line <line>` line (Sam's line; a reviewed commit adds it)")
    elif ceiling is not None and alarm < ceiling:
        errors.append(f"the alarm line {alarm} is below the baseline {ceiling} in {CEILING_FILE}")
    if ceiling is not None and alarm is not None and alarm >= ceiling:
        verdict = rm.verdict(count, report_above=ceiling, fail_above=alarm)
        if verdict == rm.FAIL:
            errors.append(
                f"{count} time.sleep calls in tests/, over the alarm line {alarm} (baseline {ceiling}, "
                f"+{count - ceiling}): {_HINT}"
            )
        if count < ceiling:
            notes.append(
                f"the baseline {ceiling} is {ceiling - count} above the {count} time.sleep calls in tests/: "
                f"it could be lowered to {count} (`python3 scripts/sleep_ratchet.py update`)"
            )
    elif errors:
        verdict = rm.FAIL
    return Findings(errors=errors, count=count, ceiling=ceiling, alarm=alarm, verdict=verdict, notes=notes)


def update(root: Path, *, allow_raise: bool) -> int:
    if not _git_files(root, TEST_GLOBS):
        sys.stderr.write(
            "refused: counted no test files, so a baseline written now would mean nothing\n"
        )
        return EXIT_OVER
    count = sum(count_sleeps(root).values())
    old, alarm = read_ceiling(root), read_alarm(root)
    if old is not None and count > old and not allow_raise:
        sys.stderr.write(
            f"refused: {count} time.sleep calls would raise the baseline {old}; {_HINT} "
            "(a legitimate raise: update --allow-raise, with the reason in the commit message)\n"
        )
        return EXIT_OVER
    if alarm is not None and count > alarm:
        sys.stderr.write(
            f"refused: {count} time.sleep calls are above the alarm line {alarm}, so no baseline can be written; "
            "the alarm line is Sam's to move\n"
        )
        return EXIT_OVER
    tail = f"alarm_line {alarm}\n" if alarm is not None else ""
    (root / CEILING_FILE).write_text(f"{HEADER}tests {count}\n{tail}", encoding="utf-8")
    sys.stdout.write(f"{CEILING_FILE}: tests {count}" + (f", alarm_line {alarm}" if alarm is not None else "") + "\n")
    return EXIT_OK


def main(argv: list[str] | None = None, *, root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sleep-count ratchet for tests/ (nexus-3ceda.11), in report mode (RDR-258 Phase 3)."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    chk = sub.add_parser("check")
    chk.add_argument("--history", type=Path, default=None, help=f"a JSON file of the last {rm.TREND_RUNS} runs; read for the trend and rewritten with this run")
    chk.add_argument("--label", default=os.environ.get("GITHUB_SHA", ""), help="this run's name in the history (default: $GITHUB_SHA)")
    chk.add_argument("--summary", type=Path, default=None, help="append the report as markdown to this file ($GITHUB_STEP_SUMMARY)")
    up = sub.add_parser("update")
    up.add_argument("--allow-raise", action="store_true")
    args = parser.parse_args(argv)
    root = root or Path(__file__).resolve().parents[1]
    if args.cmd == "update":
        return update(root, allow_raise=args.allow_raise)
    f = check(root)
    out = sys.stdout
    if f.alarm is not None and f.ceiling is not None:
        runs = rm.with_run(rm.load_history(args.history, HISTORY_KEYS), args.label, sleeps=f.count)
        line = rm.report_line("sleep", "sleeps", f.count, f.ceiling, f.alarm, f.verdict, runs)
        out.write(line + "\n")
        if f.verdict == rm.REPORT:
            out.write(
                rm.warning_line(
                    "sleep",
                    f"{f.count} time.sleep calls are {f.count - f.ceiling} above the baseline {f.ceiling} "
                    f"and within the alarm line {f.alarm}: reported, not failed",
                )
                + "\n"
            )
        rm.record(args.history, args.summary, runs, rm.summary_markdown("sleep ratchet", [line], "sleeps", runs), out, tag="sleep")
    for n in f.notes:
        out.write(f"note: {n}\n")
    for e in f.errors:
        sys.stderr.write(f"{e}\n")
    return EXIT_OVER if f.errors else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
