# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.2, RDR-229; scripts/rdr229_p31_writer_census.py,scripts/rdr229_p35b_reader_census.py,scripts/rdr229_p35c_java_reader_census.py,scripts/rdr229_p35c_i8_census.py
# class: A
"""Line-free comparison of a committed RDR-229 census file with a fresh run (nexus-zzbtl.2).

An edit above a census site moves the site's line. That is not a change in what the census says, and it used to turn develop red
20 to 86 minutes after the push. ``check_exit`` compares the committed file and the fresh text as multisets of rows with each
script's positional fields blanked (its ``normalize`` function): rows that differ only there are reported as
``CENSUS_LINES_STALE <n>`` and the exit is 0 (report only). An added, removed or changed non-line row, a row count that differs
(two rows equal but for the line are two rows), or a changed comment or header line, is a difference and exits 1.
``--write`` is unchanged: it writes the lines.
"""
from __future__ import annotations

import collections
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

Row = tuple[str, ...]
Normalize = Callable[[Row], Row]

STALE = "CENSUS_LINES_STALE"

_LINE_IN_BRACKET = re.compile(r"(\[[^\[\]]*):\d+\]")


def blank_bracket_line(cell: str) -> str:
    """``name [file:123]`` -> ``name [file:]``: the changelog line a function or data-move row names inside its file column."""
    return _LINE_IN_BRACKET.sub(r"\1:]", cell)


def blank_after_colon(cell: str) -> str:
    """``file:123`` -> ``file:``."""
    head, sep, _ = cell.rpartition(":")
    return head + ":" if sep else cell


def _split(text: str) -> tuple[list[str], list[Row]]:
    """(comment and header lines in order, data rows): the first line that is neither blank nor a comment is the column header."""
    preamble: list[str] = []
    rows: list[Row] = []
    header_seen = False
    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith("#") or not header_seen:
            preamble.append(line)
            header_seen = header_seen or not line.startswith("#")
            continue
        rows.append(tuple(line.split("\t")))
    return preamble, rows


def compare(committed: str, fresh: str, normalize: Normalize) -> tuple[bool, int]:
    """(rows match once the positional fields are blanked, how many fresh rows have no identical committed row)."""
    c_pre, c_rows = _split(committed)
    f_pre, f_rows = _split(fresh)
    if c_pre != f_pre:
        return False, 0
    if collections.Counter(normalize(r) for r in c_rows) != collections.Counter(normalize(r) for r in f_rows):
        return False, 0
    unchanged = sum((collections.Counter(c_rows) & collections.Counter(f_rows)).values())
    return True, len(f_rows) - unchanged


def check_exit(pairs: Iterable[tuple[Path, str, Normalize]]) -> int:
    """0 when every (committed path, fresh text, normalize) pair matches line-free, else 1; prints ``CENSUS_LINES_STALE <n>`` (the rows
    that moved, summed over the pairs) when any did and nothing else differs."""
    stale = 0
    for path, fresh, normalize in pairs:
        if not path.exists():
            return 1
        ok, moved = compare(path.read_text(), fresh, normalize)
        if not ok:
            return 1
        stale += moved
    if stale:
        sys.stdout.write(f"{STALE} {stale}\n")
    return 0
