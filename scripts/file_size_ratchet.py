#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: nexus-3ceda.1; src/nexus,tests,scripts,service/src
# class: A
"""File-size and folder-shape ratchet, in report mode (nexus-3ceda.1; RDR-258 Phase 3, nexus-2jomg.4).

    file_size_ratchet.py check                  # value line + report; exit 0 ok or reported, 10 fail
    file_size_ratchet.py check --report-exit    # the same, but exit 1 when it reported (the push gate's reading)
    file_size_ratchet.py check --history H.json --label SHA --summary S.md
    file_size_ratchet.py update-exceptions      # re-baseline the exceptions file at today's sizes;
                                                # refuses a new exception, or a total above the alarm line
    file_size_ratchet.py update-exceptions --allow-raise   # a new over-cap file, on the record

Size rule. Every tracked source file is counted in physical lines:

    source  src/nexus/**/*.py, service/src/main/**/*.java   warn over 800, over 1500 is over cap
    test    tests/**/*.py, service/src/test/**/*.java        over 1000 is over cap

``scripts/file-size-exceptions.txt`` lists every over-cap file as ``<path> <size>``, the size it had at the last review (its
baseline), and carries ``@alarm_excess_lines <N>``: Sam's alarm line (2026-11-28: 318,000) on the TOTAL excess, the sum over
every file of its lines past its cap. Every run prints ``file_size value= baseline= vs_baseline= delta= trend(10)= alarm_line=
verdict:`` (``tests/_report_mode.py``), the value being today's total excess and the baseline what the entries sum to:

    ok      the total is at or under the baseline
    report  above the baseline and up to the line: a ``::warning::`` and the ``FILE_SIZE_REPORT (N)`` block listing every
            listed file that grew (and, as report items, a file that shrank, an entry whose file is gone or back under its
            cap); exit 0 (``--report-exit``, which the push gate passes, makes it exit 1: the gate demotes that exit only when the
            ``FILE_SIZE_REPORT (N)`` header is in the output, so a traceback's exit 1 still refuses)
    fail    above the line (exit 10), or a NEW file over its cap with no entry (exit 10, whatever the total)

So a change that grows a file already over its cap no longer edits the exceptions file; only a total past the line fails, and
moving the line is Sam's, in a reviewed commit. ``update-exceptions`` re-baselines at today's sizes (growth needs no flag) and never moves the
alarm line; a new over-cap file needs ``--allow-raise`` and the reason in the commit message, and that adds only its entry. An entry at or under
the cap is stale: a file that crosses the cap again with one is a new file.

Shape rule, ``src/nexus`` only (``__init__.py`` counts as a module). A directory may hold at most 40
Python modules directly, and a module ``x.py`` may not sit beside a ``x_*.py`` family (make it a
package ``x/``). Exceptions live in ``scripts/folder-shape-exceptions.txt`` as
``dir <path> <ceiling>`` and ``family <path/x>``. A new directory over the cap, or a new family,
fails; a listed directory that grows past its ceiling only warns, because the repo's own recipes
(``.claude/rules/adding-a-cli-command.md``) still add modules to ``commands/``.

Out of scope by decision: ``scripts/`` and ``conexus/`` are not counted.

Before adding to a file over its cap, move the area you touch into its own module first.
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

SOURCE_SOFT_CAP: int = 800
SOURCE_HARD_CAP: int = 1500
TEST_CAP: int = 1000
DIR_MODULE_CAP: int = 40
SOURCE_GLOBS: tuple[str, ...] = ("src/nexus/**.py", "service/src/main/**.java")
TEST_GLOBS: tuple[str, ...] = ("tests/**.py", "service/src/test/**.java")
SHAPE_ROOT: str = "src/nexus"

SIZE_EXCEPTIONS: str = "scripts/file-size-exceptions.txt"
SHAPE_EXCEPTIONS: str = "scripts/folder-shape-exceptions.txt"

EXIT_OK: int = 0
#: A report: the total is above its baseline, or an item is listed, and nothing fails. ``check`` exits 0 for it, so a hand run, CI and the
#: preflight see a pass; ``check --report-exit`` exits 1, which the push gate demotes only when the output carries the
#: ``FILE_SIZE_REPORT (N)`` header (``Spec.report_header``), so a traceback's exit 1 still refuses.
EXIT_REPORT: int = 1
EXIT_OVER: int = 10
#: The directive line of the exceptions file that carries Sam's alarm line.
ALARM_KEY: str = "@alarm_excess_lines"
REPORT_HEADER: str = "FILE_SIZE_REPORT"
HISTORY_KEYS: tuple[str, ...] = ("excess",)

_SIZE_HEADER = """\
# File-size baselines (scripts/file_size_ratchet.py, nexus-3ceda.1; RDR-258 Phase 3). One `<path> <size>` per over-cap file:
# its size at the last review. The check reports a file that grew past its entry and fails only for a NEW over-cap file or a
# total excess above the alarm line (Sam's, 2026-11-28; moving it is a reviewed commit). `update-exceptions` re-baselines at today's
# sizes. Before adding to a file over its cap, move the area you touch into its own module first.
"""

_SHAPE_HEADER = """\
# Folder-shape exceptions (scripts/file_size_ratchet.py, nexus-3ceda.1).
#   dir <path> <ceiling>   a src/nexus directory allowed more than 40 direct modules, up to <ceiling>
#   family <path/x>        a module x.py allowed beside its x_*.py family
# Entries only shrink; adding or raising one needs `update-exceptions --allow-raise`.
"""


@dataclass(frozen=True)
class Findings:
    errors: list[str]
    warnings: list[str]
    notes: list[str]
    reports: list[str] = field(default_factory=list)
    value: int = 0  # total lines over cap, over every over-cap file
    baseline: int = 0  # the same total over the exceptions file's entries
    alarm: int | None = None
    over_cap_files: int = 0
    verdict: str = rm.OK


def _git_files(root: Path, globs: tuple[str, ...]) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--", *globs],
        check=True,
        capture_output=True,
    ).stdout
    return sorted(p for p in out.decode().split("\0") if p and (root / p).is_file())


def _count_lines(path: Path) -> int:
    data = path.read_bytes()
    if not data:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


def measure_sizes(root: Path) -> tuple[dict[str, int], dict[str, int]]:
    """Return (source sizes, test sizes) keyed by repo-relative path."""
    source = {p: _count_lines(root / p) for p in _git_files(root, SOURCE_GLOBS)}
    tests = {p: _count_lines(root / p) for p in _git_files(root, TEST_GLOBS)}
    return source, tests


def measure_shape(root: Path) -> tuple[dict[str, int], list[str]]:
    """Return (direct module count per directory, families as ``dir/x``) under SHAPE_ROOT."""
    per_dir: dict[str, list[str]] = {}
    for p in _git_files(root, (f"{SHAPE_ROOT}/**.py",)):
        parent, _, name = p.rpartition("/")
        per_dir.setdefault(parent, []).append(name[:-3])
    counts = {d: len(mods) for d, mods in per_dir.items()}
    families: list[str] = []
    for d, mods in per_dir.items():
        names = set(mods)
        for m in sorted(names):
            if m.startswith("_") or m == "__init__":
                continue
            if any(o.startswith(m + "_") for o in names):
                families.append(f"{d}/{m}")
    return counts, sorted(families)


def _read_pairs(path: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    if not path.exists():
        return out
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("@"):
            continue
        parts = line.split()
        if len(parts) != 2 or not parts[1].isdigit():
            raise SystemExit(f"{path}:{n}: expected '<path> <ceiling>', got {raw!r}")
        if parts[0] in out:
            raise SystemExit(f"{path}:{n}: {parts[0]} is listed twice")
        out[parts[0]] = int(parts[1])
    return out


def _read_shape(path: Path) -> tuple[dict[str, int], set[str]]:
    dirs: dict[str, int] = {}
    fams: set[str] = set()
    if not path.exists():
        return dirs, fams
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if (
            parts[0] == "dir"
            and len(parts) == 3
            and parts[2].isdigit()
            and parts[1] not in dirs
        ):
            dirs[parts[1]] = int(parts[2])
        elif parts[0] == "family" and len(parts) == 2 and parts[1] not in fams:
            fams.add(parts[1])
        else:
            raise SystemExit(
                f"{path}:{n}: expected one 'dir <path> <ceiling>' or 'family <path/x>' per entry, got {raw!r}"
            )
    return dirs, fams


def _cap_for(is_test: bool) -> int:
    return TEST_CAP if is_test else SOURCE_HARD_CAP


def read_alarm(root: Path) -> int | None:
    """Sam's alarm line on the total excess (``@alarm_excess_lines``), or None when the file has none."""
    path = root / SIZE_EXCEPTIONS
    if not path.exists():
        return None
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        parts = raw.split("#", 1)[0].split()
        if parts and parts[0] == ALARM_KEY:
            if len(parts) != 2 or not parts[1].isdigit():
                raise SystemExit(f"{path}:{n}: expected '{ALARM_KEY} <lines>', got {raw!r}")
            return int(parts[1])
    return None


def _excess(size: int, cap: int) -> int:
    return max(0, size - cap)


_RAISE_HINT = "(a legitimate new exception: update-exceptions --allow-raise, with the reason in the commit message)"


def check(root: Path) -> Findings:
    errors: list[str] = []
    warnings: list[str] = []
    notes: list[str] = []
    source, tests = measure_sizes(root)
    if not source or not tests:
        # Non-vacuity: a pathspec or checkout problem that counts nothing must not read as a pass.
        errors.append(
            f"counted {len(source)} source and {len(tests)} test files; expected both trees"
        )
    ceilings = _read_pairs(root / SIZE_EXCEPTIONS)
    alarm = read_alarm(root)
    sizes = {
        **{p: (n, False) for p, n in source.items()},
        **{p: (n, True) for p, n in tests.items()},
    }
    reports: list[str] = []
    value = over_files = 0
    baseline = sum(_excess(c, _cap_for(sizes.get(p, (0, p.startswith(("tests/", "service/src/test/"))))[1])) for p, c in ceilings.items())
    for p, (n, is_test) in sorted(sizes.items()):
        cap = _cap_for(is_test)
        entry = ceilings.get(p)
        if n > cap:
            value += n - cap
            over_files += 1
            if entry is None or entry <= cap:
                # An entry at or under the cap is stale (the file was split under it and the entry never removed): it is no baseline
                # for an over-cap file, so a file that crosses the cap again is a new one, not growth.
                stale = f" (its stale entry {entry} is at or under the cap)" if entry is not None else ""
                errors.append(
                    f"{p}: {n} lines, over the {'test' if is_test else 'source'} cap of {cap}; a NEW file over its cap{stale} "
                    f"is the one growth that fails: move the area you touched into its own module first {_RAISE_HINT}"
                )
            elif n > entry:
                reports.append(f"{p}: {n} lines, +{n - entry} since the last review (baseline {entry}, cap {cap}, {n - cap} over)")
            elif n < entry:
                reports.append(
                    f"{p}: {n} lines, {entry - n} below its baseline {entry}: lower the baseline "
                    "(python3 scripts/file_size_ratchet.py update-exceptions)"
                )
        elif not is_test and n > SOURCE_SOFT_CAP:
            warnings.append(f"{p}: {n} lines, over the soft cap of {SOURCE_SOFT_CAP}")
    for p, entry in sorted(ceilings.items()):
        if p not in sizes:
            reports.append(
                f"{p}: listed with baseline {entry} but not a tracked source or test file; remove it: "
                "python3 scripts/file_size_ratchet.py update-exceptions"
            )
        elif sizes[p][0] <= _cap_for(sizes[p][1]):
            reports.append(
                f"{p}: now within its cap; remove its entry: python3 scripts/file_size_ratchet.py update-exceptions"
            )
    verdict = rm.OK
    if alarm is None:
        errors.append(f"no alarm line: {SIZE_EXCEPTIONS} needs `{ALARM_KEY} <lines>` (Sam's line; a reviewed commit adds it)")
        verdict = rm.FAIL
    elif alarm < baseline:
        errors.append(f"the alarm line {alarm} is below the baseline {baseline} in {SIZE_EXCEPTIONS}")
        verdict = rm.FAIL
    else:
        verdict = rm.verdict(value, report_above=baseline, fail_above=alarm)
        if verdict == rm.FAIL:
            errors.append(
                f"total excess {value} lines over cap is above the alarm line {alarm} (baseline {baseline}, +{value - baseline}): "
                f"move the area you touched into its own module first; the alarm line is Sam's to move"
            )

    counts, families = measure_shape(root)
    dir_ceilings, fam_allowed = _read_shape(root / SHAPE_EXCEPTIONS)
    for d, n in sorted(counts.items()):
        ceiling = dir_ceilings.get(d)
        if n > DIR_MODULE_CAP:
            if ceiling is None:
                errors.append(
                    f"{d}/: {n} modules, over the cap of {DIR_MODULE_CAP}; put new modules in a "
                    f"subpackage of {d}/ {_RAISE_HINT}"
                )
            elif n > ceiling:
                # A listed directory is already too broad and its recipes (adding-a-cli-command)
                # still add modules to it: growth warns rather than turning develop red.
                warnings.append(
                    f"{d}/: {n} modules, over its ceiling of {ceiling}; prefer a subpackage of {d}/"
                )
            elif n < ceiling:
                notes.append(
                    f"{d}/: {n} modules, below its ceiling of {ceiling}: lower it (update-exceptions)"
                )
    for d in sorted(dir_ceilings):
        if counts.get(d, 0) <= DIR_MODULE_CAP:
            # Like a stale file entry: left in place it would let the directory regrow past the cap.
            errors.append(
                f"{d}/: within the module cap; remove its exception (update-exceptions)"
            )
    for f in families:
        if f not in fam_allowed:
            errors.append(
                f"{f}.py sits beside {f}_*.py; make {f.rsplit('/', 1)[1]} a package {_RAISE_HINT}"
            )
    for f in sorted(fam_allowed - set(families)):
        errors.append(
            f"family {f}: no longer a family; remove its exception (update-exceptions)"
        )
    return Findings(errors, warnings, notes, reports, value, baseline, alarm, over_files, verdict)


def update_exceptions(root: Path, allow_raise: bool) -> list[str]:
    """Re-baseline both exceptions files at today's state; return refusals (nothing written if any). Growth of a listed file
    needs no flag; a new over-cap file needs ``allow_raise``, which then adds only that file's entry and leaves every other
    baseline as it was; a total above the alarm line is never written (the line is Sam's)."""
    source, tests = measure_sizes(root)
    old = _read_pairs(root / SIZE_EXCEPTIONS)
    alarm = read_alarm(root)
    over = {
        **{p: n for p, n in source.items() if n > SOURCE_HARD_CAP},
        **{p: n for p, n in tests.items() if n > TEST_CAP},
    }
    counts, families = measure_shape(root)
    old_dirs, old_fams = _read_shape(root / SHAPE_EXCEPTIONS)
    new_dirs = {d: n for d, n in counts.items() if n > DIR_MODULE_CAP}
    if not allow_raise:
        # check only warns when a listed directory grows, so an update that lowers file baselines
        # keeps that directory's entry as it was rather than refusing the whole rewrite.
        new_dirs = {
            d: min(n, old_dirs[d]) if d in old_dirs else n for d, n in new_dirs.items()
        }
    new_fams = set(families)

    def is_new(p: str) -> bool:
        # no entry, or a stale one at or under the cap (the check calls such a file new too)
        return p not in old or old[p] <= (SOURCE_HARD_CAP if p in source else TEST_CAP)

    refusals: list[str] = []
    if not allow_raise:
        for p, n in sorted(over.items()):
            if is_new(p):
                refusals.append(f"{p}: new exception at {n} lines")
        for d, n in sorted(new_dirs.items()):
            if d not in old_dirs:
                refusals.append(f"{d}/: new directory exception at {n} modules")
        for f in sorted(new_fams - old_fams):
            refusals.append(f"family {f}: new family exception")
    total = sum(n - (SOURCE_HARD_CAP if p in source else TEST_CAP) for p, n in over.items())
    if alarm is not None and total > alarm:
        refusals.append(f"the total excess {total} is above the alarm line {alarm}: no baseline can be written; the line is Sam's to move")
    if refusals:
        return refusals

    head = f"{ALARM_KEY} {alarm}\n" if alarm is not None else ""
    # A plain update is the review: every entry is re-baselined at today's size. --allow-raise records new over-cap files and nothing
    # else: it adds only their entries, so one new exception does not wipe the growth signal of every file that grew since the review.
    written = {**old, **{p: n for p, n in over.items() if is_new(p)}} if allow_raise else over
    body = "".join(f"{p} {n}\n" for p, n in sorted(written.items()))
    (root / SIZE_EXCEPTIONS).write_text(_SIZE_HEADER + head + body)
    shape = "".join(f"dir {d} {n}\n" for d, n in sorted(new_dirs.items()))
    shape += "".join(f"family {f}\n" for f in sorted(new_fams))
    (root / SHAPE_EXCEPTIONS).write_text(_SHAPE_HEADER + shape)
    return []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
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
    root: Path = args.root

    if args.cmd == "update-exceptions":
        refusals = update_exceptions(root, args.allow_raise)
        for r in refusals:
            sys.stderr.write(f"refused: {r}\n")
        if refusals:
            sys.stderr.write(
                "a new over-cap file needs --allow-raise (it adds only that file's entry); the alarm line is Sam's\n"
            )
            return EXIT_OVER
        sys.stdout.write(f"wrote {SIZE_EXCEPTIONS} and {SHAPE_EXCEPTIONS}\n")
        return EXIT_OK

    f = check(root)
    out = sys.stdout
    # The soft-cap warnings come first: the push gate shows the tail of this output, and the value line and the report block
    # (the part that matters) must be in it.
    for w in f.warnings:
        out.write(f"warning: {w}\n")
    for n in f.notes:
        out.write(f"note: {n}\n")
    if f.alarm is not None:
        runs = rm.with_run(rm.load_history(args.history, HISTORY_KEYS), args.label, excess=f.value)
        line = rm.report_line("file_size", "excess", f.value, f.baseline, f.alarm, f.verdict, runs)
        out.write(line + f"\nover_cap_files={f.over_cap_files}\n")
        if f.verdict == rm.REPORT:
            out.write(rm.warning_line(
                "file-size",
                f"total excess {f.value} lines over cap is {f.value - f.baseline} above the baseline {f.baseline} and within the alarm line {f.alarm}: reported, not failed",
            ) + "\n")
        rm.record(args.history, args.summary, runs, rm.summary_markdown("file-size ratchet", [line], "excess", runs), out, tag="file-size")
    if f.reports:
        out.write(f"{REPORT_HEADER} ({len(f.reports)}): every listed file that moved since the last review\n")
        for r in f.reports:
            out.write(f"  {r}\n")
    for e in f.errors:
        sys.stderr.write(f"error: {e}\n")
    out.write(f"file_size_ratchet: {len(f.errors)} errors, {len(f.warnings)} warnings, {len(f.notes)} notes, {len(f.reports)} reported\n")
    if f.errors:
        return EXIT_OVER
    return EXIT_REPORT if f.reports and args.report_exit else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
