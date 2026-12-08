#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-3ceda.12; conexus,sn,prose-edit,tool-spill
# class: A
"""Context-size budgets, in report mode, for the markdown a plugin loads into a model's context (nexus-3ceda.12;
RDR-258 Phase 3, nexus-2jomg.4).

    context_budgets.py check                              # value line + report; exit 0 ok or reported, 10 fail
    context_budgets.py check --report-exit                # the same, but exit 1 when it reported (the push gate's reading)
    context_budgets.py check --history H.json --label SHA --summary S.md
    context_budgets.py update-exceptions [--allow-raise]  # re-baseline at today's sizes

Every tracked ``.md`` under a plugin's ``skills/``, ``agents/``, ``commands/`` or ``resources/``
(conexus, sn, prose-edit, tool-spill; resources hold what agents read at dispatch, such as
``agent-shared/CONTEXT_PROTOCOL.md``) is loaded into a model's context when it is used, so its size is tokens
spent per use. The one exception is ``EXCLUDED_PREFIXES``: the tutorial's lesson files (``conexus/skills/tutorial/lessons/``
and ``conexus/skills/tutorial/rdr/``, with its TRACK.md and fixtures) are read one at a time, on demand, and never loaded
together, so they are in neither the total nor the ceilings file (``conexus/skills/tutorial/SKILL.md`` stays counted). ``tests/fixtures/context-budgets.txt`` (under ``tests/`` so a plugin growth commit stays eligible for
the plugin-only fast lane, which refuses ``scripts/``) lists each as ``<path> <bytes>``, the size it had at the last
review (its baseline), and carries ``@alarm_total_bytes <N>``: Sam's alarm line (2026-11-28: 850,000) on the TOTAL. Every
run prints ``context_budget value= baseline= vs_baseline= delta= trend(10)= alarm_line= verdict:``
(``tests/_report_mode.py``), the value being today's total bytes and the baseline what the entries sum to:

    ok      the total is at or under the baseline
    report  above the baseline and up to the line: a ``::warning::`` and the ``CONTEXT_BUDGET_REPORT (N)`` block
            listing every file that grew, shrank, or whose entry is gone; exit 0 (``--report-exit``, which the push gate passes,
            makes it exit 1: the gate demotes that exit only when the ``CONTEXT_BUDGET_REPORT (N)`` header is in the output,
            so a traceback's exit 1 still refuses)
    fail    above the line (exit 10), or a NEW context file with no entry (exit 10, whatever the total: a new skill or
            agent is a deliberate cost, so it is recorded with ``update-exceptions --allow-raise``)

So an edit that grows a skill no longer edits the ceilings file; only a total past the line fails, and moving the line is
Sam's, in a reviewed commit. ``update-exceptions`` re-baselines at today's sizes (growth needs no flag), never moves the line and refuses a
total above it; a new file needs ``--allow-raise`` and a reason in the commit message, and that adds only its entry. The SubagentStart
payload has its own byte budgets in ``tests/hooks/test_subagent_start_byte_budget.py`` (it depends on runtime state, not on a
file's size).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

# The report-mode helper lives in tests/ (stdlib only); `python3 scripts/x.py` has scripts/ on sys.path, not the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests import _report_mode as rm  # noqa: E402

PLUGINS: tuple[str, ...] = ("conexus", "sn", "prose-edit", "tool-spill")
KINDS: tuple[str, ...] = ("skills", "agents", "commands", "resources")
CEILINGS: str = "tests/fixtures/context-budgets.txt"
#: The directive line of the ceilings file that carries Sam's alarm line.
ALARM_KEY: str = "@alarm_total_bytes"
REPORT_HEADER: str = "CONTEXT_BUDGET_REPORT"
HISTORY_KEYS: tuple[str, ...] = ("bytes",)
#: Path prefixes left out of the total and out of the ceilings file (Sam, 2026-12-06). Those files are read singly, on demand, by
#: the tutorial skill when a learner reaches that lesson, and are never loaded together, so their sum is not tokens spent in one
#: context. ``conexus/skills/tutorial/SKILL.md`` is not under either prefix and stays counted. A prefix ends in ``/``.
EXCLUDED_PREFIXES: tuple[str, ...] = (
    "conexus/skills/tutorial/lessons/",  # the nexus tutorial's lessons
    "conexus/skills/tutorial/rdr/",  # the RDR track: its lessons, TRACK.md and its fixtures/
)

EXIT_OK: int = 0
#: A report: the total is above its baseline, or an item is listed, and nothing fails. ``check`` exits 0 for it; ``check --report-exit``
#: exits 1, which the push gate demotes only when the output carries the ``CONTEXT_BUDGET_REPORT (N)`` header
#: (``Spec.report_header``), so a traceback's exit 1 still refuses.
EXIT_REPORT: int = 1
EXIT_OVER: int = 10

_HEADER = """\
# Context-size baselines in bytes (scripts/context_budgets.py, nexus-3ceda.12; RDR-258 Phase 3). One `<path> <bytes>` per line,
# for every tracked .md under a plugin's skills/, agents/, commands/ or resources/: its size at the last review. The check
# reports a file that grew past its entry and fails only for a NEW context file or a total above the alarm line (Sam's,
# 2026-11-28; moving it is a reviewed commit). `update-exceptions` re-baselines at today's sizes; a new file needs
# `--allow-raise` and a reason in the commit message. Not listed, and not counted: the tutorial's on-demand lesson files under
# conexus/skills/tutorial/lessons/ and conexus/skills/tutorial/rdr/ (scripts/context_budgets.py EXCLUDED_PREFIXES; read singly, never together).
"""


@dataclass(frozen=True)
class Findings:
    errors: list[str]
    reports: list[str] = field(default_factory=list)
    value: int = 0  # total bytes of every in-scope file
    baseline: int = 0  # the same total over the ceilings file's entries
    alarm: int | None = None
    files: int = 0
    verdict: str = rm.OK


def measure(root: Path) -> dict[str, int]:
    """Byte size of every tracked in-scope markdown file, keyed by repo-relative path, less ``EXCLUDED_PREFIXES``."""
    globs = [f"{p}/{k}/**.md" for p in PLUGINS for k in KINDS]
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--", *globs], check=True, capture_output=True
    ).stdout.decode()
    # Sized with LF line ends, as git stores them, so a CRLF checkout (core.autocrlf) measures the same.
    return {
        p: len((root / p).read_bytes().replace(b"\r\n", b"\n"))
        for p in sorted(out.split("\0"))
        if p and not p.startswith(EXCLUDED_PREFIXES) and (root / p).is_file()
    }


def read_ceilings(path: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    if not path.exists():
        return out
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("@"):
            continue
        parts = line.split()
        if len(parts) != 2 or not parts[1].isdigit():
            raise SystemExit(f"{path}:{n}: expected '<path> <bytes>', got {raw!r}")
        if parts[0] in out:
            raise SystemExit(f"{path}:{n}: {parts[0]} is listed twice")
        out[parts[0]] = int(parts[1])
    return out


def read_alarm(root: Path) -> int | None:
    """Sam's alarm line on the total bytes (``@alarm_total_bytes``), or None when the file has none."""
    path = root / CEILINGS
    if not path.exists():
        return None
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        parts = raw.split("#", 1)[0].split()
        if parts and parts[0] == ALARM_KEY:
            if len(parts) != 2 or not parts[1].isdigit():
                raise SystemExit(f"{path}:{n}: expected '{ALARM_KEY} <bytes>', got {raw!r}")
            return int(parts[1])
    return None


def check(root: Path) -> Findings:
    sizes = measure(root)
    entries = read_ceilings(root / CEILINGS)
    alarm = read_alarm(root)
    errors: list[str] = []
    reports: list[str] = []
    if not sizes:
        errors.append("counted no skill, agent or command markdown; the globs reach nothing")
    for p, n in sizes.items():
        c = entries.get(p)
        if c is None:
            errors.append(
                f"{p}: {n} bytes and no entry; a NEW context file is the one growth that fails (a recorded cost): "
                "python3 scripts/context_budgets.py update-exceptions --allow-raise"
            )
        elif n > c:
            reports.append(f"{p}: {n} bytes, +{n - c} since the last review (baseline {c})")
        elif n < c:
            reports.append(
                f"{p}: {n} bytes, {c - n} below its baseline {c}: lower the baseline "
                "(python3 scripts/context_budgets.py update-exceptions)"
            )
    reports.extend(
        f"{p}: listed with baseline {entries[p]} but not a tracked context file present in this checkout; remove it: "
        "python3 scripts/context_budgets.py update-exceptions"
        for p in sorted(set(entries) - set(sizes))
    )
    value, baseline = sum(sizes.values()), sum(entries.values())
    if alarm is None:
        errors.append(f"no alarm line: {CEILINGS} needs `{ALARM_KEY} <bytes>` (Sam's line; a reviewed commit adds it)")
        verdict = rm.FAIL
    elif alarm < baseline:
        errors.append(f"the alarm line {alarm} is below the baseline {baseline} in {CEILINGS}")
        verdict = rm.FAIL
    else:
        verdict = rm.verdict(value, report_above=baseline, fail_above=alarm)
        if verdict == rm.FAIL:
            errors.append(
                f"total {value} bytes is above the alarm line {alarm} (baseline {baseline}, +{value - baseline}): cut a file or move "
                "detail into one loaded on demand; the alarm line is Sam's to move"
            )
    return Findings(errors, reports, value, baseline, alarm, len(sizes), verdict)


def update_exceptions(root: Path, allow_raise: bool) -> list[str]:
    """Re-baseline the ceilings file at today's sizes; return refusals (nothing written if any). Growth of a listed file needs no
    flag; a new file needs ``allow_raise``, which then adds only that file's entry and leaves every other baseline as it was; a
    total above the alarm line is never written (the line is Sam's)."""
    sizes = measure(root)
    old = read_ceilings(root / CEILINGS)
    alarm = read_alarm(root)
    refusals: list[str] = []
    if not allow_raise:
        refusals.extend(f"{p}: new entry at {n} bytes" for p, n in sizes.items() if p not in old)
    total = sum(sizes.values())
    if alarm is not None and total > alarm:
        refusals.append(f"the total {total} bytes is above the alarm line {alarm}: no baseline can be written; the line is Sam's to move")
    if refusals:
        return refusals
    head = f"{ALARM_KEY} {alarm}\n" if alarm is not None else ""
    # A plain update is the review: every entry is re-baselined at today's size. --allow-raise records new files and nothing else: it
    # adds only their entries, so one new context file does not wipe the growth signal of every file that grew since the review.
    written = {**old, **{p: n for p, n in sizes.items() if p not in old}} if allow_raise else sizes
    (root / CEILINGS).write_text(
        _HEADER + head + "".join(f"{p} {n}\n" for p, n in sorted(written.items())), encoding="utf-8", newline="\n"
    )
    return []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    sub = ap.add_subparsers(dest="cmd", required=True)
    chk = sub.add_parser("check")
    chk.add_argument("--history", type=Path, default=None, help=f"a JSON file of the last {rm.TREND_RUNS} runs; read for the trend and rewritten with this run")
    chk.add_argument("--label", default=os.environ.get("GITHUB_SHA", ""), help="this run's name in the history (default: $GITHUB_SHA)")
    chk.add_argument("--summary", type=Path, default=None, help="append the report as markdown to this file ($GITHUB_STEP_SUMMARY)")
    chk.add_argument("--report-exit", action="store_true", help="exit 1 (not 0) when the run reported and failed nothing: the push gate reads that with the report header")
    up = sub.add_parser("update-exceptions")
    up.add_argument("--allow-raise", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "update-exceptions":
        refusals = update_exceptions(args.root, args.allow_raise)
        for r in refusals:
            sys.stderr.write(f"refused: {r}\n")
        if refusals:
            sys.stderr.write("a new file needs --allow-raise; the alarm line is Sam's\n")
            return EXIT_OVER
        sys.stdout.write(f"wrote {CEILINGS}\n")
        return EXIT_OK
    f = check(args.root)
    out = sys.stdout
    if f.alarm is not None:
        runs = rm.with_run(rm.load_history(args.history, HISTORY_KEYS), args.label, bytes=f.value)
        line = rm.report_line("context_budget", "bytes", f.value, f.baseline, f.alarm, f.verdict, runs)
        out.write(line + "\n")
        if f.verdict == rm.REPORT:
            out.write(rm.warning_line(
                "context-budgets",
                f"total {f.value} bytes is {f.value - f.baseline} above the baseline {f.baseline} and within the alarm line {f.alarm}: reported, not failed",
            ) + "\n")
        rm.record(args.history, args.summary, runs, rm.summary_markdown("context-budget ratchet", [line], "bytes", runs), out, tag="context-budgets")
    if f.reports:
        out.write(f"{REPORT_HEADER} ({len(f.reports)}): every context file that moved since the last review\n")
        for r in f.reports:
            out.write(f"  {r}\n")
    for e in f.errors:
        sys.stderr.write(f"error: {e}\n")
    out.write(f"context_budgets: {f.files} files, {f.value} bytes, {len(f.errors)} errors, {len(f.reports)} reported\n")
    if f.errors:
        return EXIT_OVER
    return EXIT_REPORT if f.reports and args.report_exit else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
