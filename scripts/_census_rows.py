# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.2, RDR-229; scripts/rdr229_p31_writer_census.py,scripts/rdr229_p35b_reader_census.py,scripts/rdr229_p35c_java_reader_census.py,scripts/rdr229_p35c_i8_census.py
# class: A
"""Line-free comparison of a committed RDR-229 census file with a fresh run (nexus-zzbtl.2).

An edit above a census site moves the site's line. That is not a change in what the census says, and it used to turn develop red
20 to 86 minutes after the push. ``check_exit`` compares the committed file and the fresh text as multisets of rows with each
script's positional fields blanked (its ``normalize`` function), and blanks only what is positional: the digits of a line number
(``blank_number``, ``blank_after_colon``, ``blank_bracket_line``, ``blank_number_list``), never a whole column that also holds
something else. Rows that differ only there are reported as ``CENSUS_LINES_STALE <n>`` (n = rows of the primary census that moved)
and the exit is 0. Rows of a sidecar (an anchors or excluded file) that moved are reported on their own line,
``CENSUS_SIDECAR_STALE <m>``, and do not count in n. An added, removed or changed non-line row, a row count that differs (two rows
equal but for the line are two rows), or a changed comment or header line, is a difference and exits 1, after printing ``CENSUS_DIFF <file>`` and the first five differing rows. ``--write`` is
unchanged: it writes the lines.

Owner: this helper and its test report for owner release (the mechanism of the report-only check, nexus-zzbtl.2); the census scripts
that call it stay owner engine (RDR-229).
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

#: Alarm line for the moved-row count (report mode, owner release; AGENTS.md rule (h)). Line drift breaks nothing, since no consumer
#: reads a committed line, but a large drift makes the next ``--write`` a noisy diff that can hide a real row change. 100 rows is about
#: a third of the largest census (315 rows). Above it the check prints ``CENSUS_LINES_STALE_ALARM`` and still exits 0.
MOVED_ALARM_LINE = 100
STALE_ALARM = "CENSUS_LINES_STALE_ALARM"

_LINE_IN_BRACKET = re.compile(r"(\[[^\[\]]*):\d+\]")
_TRAILING_LINE = re.compile(r":\d+$")
_NUMBER_LIST = re.compile(r"\d+(?:,\d+)*")
SIDECAR_STALE = "CENSUS_SIDECAR_STALE"


def blank_bracket_line(cell: str) -> str:
    """``name [file:123]`` -> ``name [file:]``: the changelog line a function or data-move row names inside its file column."""
    return _LINE_IN_BRACKET.sub(r"\1:]", cell)


def blank_after_colon(cell: str) -> str:
    """``file:123`` -> ``file:``: only a trailing ``:<digits>`` goes; any other cell is returned as it is."""
    return _TRAILING_LINE.sub(":", cell)


def blank_number(cell: str) -> str:
    """``123`` -> ````: a cell that is a line number and nothing else; any other cell is returned as it is."""
    return "" if cell.isascii() and cell.isdigit() else cell


def blank_number_list(cell: str) -> str:
    """``10,20`` -> ``,``: a comma list of line numbers keeps its separators (so the count of sites stays); any other cell is returned as it is."""
    return re.sub(r"\d+", "", cell) if _NUMBER_LIST.fullmatch(cell) else cell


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


MAX_DIFF_ROWS = 5
_MAX_ROW_CHARS = 200


def _cell_row(row: Row) -> str:
    text = " | ".join(row)
    return text if len(text) <= _MAX_ROW_CHARS else text[:_MAX_ROW_CHARS] + "..."


def differences(committed: str, fresh: str, normalize: Normalize, limit: int = MAX_DIFF_ROWS) -> list[str]:
    """The first *limit* lines saying how a committed census file and a fresh run differ once positional fields are blanked: a changed
    comment or header line, then rows only the committed file has (``- ``) and rows only the fresh run has (``+ ``), each shown normalised (a
    line number is already blanked) and cut to 200 characters. A red that names no row sends the reader to re-run the census to find it."""
    c_pre, c_rows = _split(committed)
    f_pre, f_rows = _split(fresh)
    out: list[str] = []
    if c_pre != f_pre:
        changed = [(c, f) for c, f in zip(c_pre, f_pre) if c != f]
        c_line, f_line = changed[0] if changed else (f"{len(c_pre)} comment and header lines", f"{len(f_pre)}")
        out.append(f"  header/comment differs: committed {c_line[:_MAX_ROW_CHARS]!r}, fresh {f_line[:_MAX_ROW_CHARS]!r}")
    c_count = collections.Counter(normalize(r) for r in c_rows)
    f_count = collections.Counter(normalize(r) for r in f_rows)
    out += [f"  - committed only: {_cell_row(r)}" for r in (c_count - f_count).elements()]
    out += [f"  + fresh only: {_cell_row(r)}" for r in (f_count - c_count).elements()]
    more = len(out) - limit
    return out[:limit] + ([f"  ... {more} more differing row(s)"] if more > 0 else [])


def keys_agree(a_text: str, b_text: str, width: int = 5) -> bool:
    """Whether two committed files carry the same multiset of their first ``width`` columns, lines included (the census and its anchors,
    both written by one ``--write``)."""
    return collections.Counter(r[:width] for r in _split(a_text)[1]) == collections.Counter(r[:width] for r in _split(b_text)[1])


def check_exit(primary: Iterable[tuple[Path, str, Normalize]], sidecars: Iterable[tuple[Path, str, Normalize]] = ()) -> int:
    """0 when every (committed path, fresh text, normalize) triple matches line-free, else 1. Prints ``CENSUS_LINES_STALE <n>`` (rows of the
    primary files that moved) and ``CENSUS_SIDECAR_STALE <m>`` (rows of the sidecars that moved or were edited in a positional field) when
    any did and nothing else differs."""
    counts = []
    for group in (primary, sidecars):
        moved_total = 0
        for path, fresh, normalize in group:
            if not path.exists():
                sys.stdout.write(f"CENSUS_DIFF {path} does not exist\n")
                return 1
            committed = path.read_text()
            ok, moved = compare(committed, fresh, normalize)
            if not ok:
                sys.stdout.write(f"CENSUS_DIFF {path} differs from a fresh run:\n" + "\n".join(differences(committed, fresh, normalize)) + "\n")
                return 1
            moved_total += moved
        counts.append(moved_total)
    for label, n in zip((STALE, SIDECAR_STALE), counts):
        if n:
            sys.stdout.write(f"{label} {n}\n")
    if counts[0] > MOVED_ALARM_LINE:
        sys.stdout.write(
            f"{STALE_ALARM} {counts[0]} alarm_line={MOVED_ALARM_LINE} owner=release: "
            "the committed lines are far behind; rerun this census with --write\n"
        )
    return 0
