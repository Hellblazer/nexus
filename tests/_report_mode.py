# SPDX-License-Identifier: AGPL-3.0-or-later
"""The generic half of report mode, shared by every ceiling that has an alarm line (RDR-258 Phase 3, nexus-2jomg.4).

A report-mode check prints one fixed-format value line on every run, keeps the last :data:`TREND_RUNS` values for a
delta and a trend, and fails only above its alarm line; between the baseline and the line it reports (a ``::warning::``)
and passes. The storage-touch fan-in was the first (Phase 1); the sleep, DDL/WAL, file-size and context-budget ratchets
follow, each keeping its own counting and its own ceiling file and borrowing only this.

    sleep value=512 baseline=508 vs_baseline=+4 delta=+1 trend(10)=+9 over 10 runs alarm_line=535 verdict: report

STANDARD LIBRARY ONLY, and it must stay so: the CI gate runner has no pytest, and the ``scripts/`` ratchets import this
module by file path (``python3 scripts/x.py`` has ``scripts/`` on ``sys.path``, not the repo root).
``tests/scripts/test_report_mode.py`` imports it with pytest made unavailable.

A history file is a JSON list of ``{"label": <run name>, <key>: <int>, ...}`` rows, oldest first. History is advice: a
missing, unreadable or malformed file is no history, and a path that cannot be written is one line saying so, never a
failure of the check.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TextIO

#: How many runs the trend spans, the current one included (RDR-258 Phase 1: "a 10-run trend").
TREND_RUNS = 10

OK, REPORT, FAIL = "ok", "report", "fail"


def signed(n: int) -> str:
    return f"{n:+d}"


def verdict(value: int, *, report_above: int, fail_above: int | None) -> str:
    """``ok`` up to *report_above* (the baseline), ``report`` above it and up to *fail_above* (the alarm line),
    ``fail`` past the line. With no alarm line (*fail_above* None) the baseline gates, as before report mode."""
    if fail_above is None:
        return FAIL if value > report_above else OK
    if value > fail_above:
        return FAIL
    return REPORT if value > report_above else OK


def check_alarm(alarm: object, key: str, *, floor: int | None, floor_name: str, required: bool = False) -> int | None:
    """Validate an alarm line already read from a ceiling file. None when the file has none (an error when *required*).
    ``ValueError`` on a bool, a float, a count below 1, or a count below *floor* (the baseline plus its tolerance): a
    line below the baseline would fail a run the baseline admits."""
    if alarm is None:
        if required:
            raise ValueError(f"{key} is missing")
        return None
    if isinstance(alarm, bool) or not isinstance(alarm, int) or alarm < 1:
        raise ValueError(f"{key} must be an integer >= 1, got {alarm!r}")
    if floor is not None and alarm < floor:
        raise ValueError(f"{key} {alarm} is below {floor_name} ({floor})")
    return alarm


def load_history(path: Path | None, keys: tuple[str, ...]) -> list[dict]:
    """The recorded runs of *path*, oldest first, each ``{"label", <key>: int ...}`` for every key in *keys*. A missing,
    unreadable or malformed file, or a row lacking a key or holding a bool, is no history."""
    if path is None:
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        out = []
        for r in rows:
            if any(isinstance(r[k], bool) for k in keys):
                continue
            out.append({"label": str(r["label"]), **{k: int(r[k]) for k in keys}})
        return out[-TREND_RUNS:]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def with_run(history: list[dict], label: str, **values: int) -> list[dict]:
    """*history* with this run last, at most :data:`TREND_RUNS` entries. A run already recorded under the same label
    (a re-run of one commit) is replaced, never counted twice; an empty label never replaces."""
    kept = [r for r in history if not (label and r["label"] == label)]
    return [*kept, {"label": label, **values}][-TREND_RUNS:]


def write_history(path: Path, runs: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(runs, indent=1) + "\n", encoding="utf-8")


def report_line(name: str, key: str, value: int, baseline: int | None, alarm: int | None, verdict_: str, runs: list[dict]) -> str:
    """The one line every run prints: value, baseline, the change since the previous run, the trend over the recorded
    runs (*runs* ends with this run), the alarm line and the verdict. *key* names the value in the history rows."""
    previous = runs[-2][key] if len(runs) >= 2 else None
    delta = signed(value - previous) if previous is not None else "n/a"
    trend = f"{signed(value - runs[0][key])} over {len(runs)} runs" if len(runs) >= 2 else "n/a (no earlier run recorded)"
    base = signed(value - baseline) if isinstance(baseline, int) else "n/a"
    return (
        f"{name} value={value} baseline={baseline} vs_baseline={base} delta={delta} trend({TREND_RUNS})={trend} "
        f"alarm_line={alarm} verdict: {verdict_}"
    )


_LINE = re.compile(r"^(?P<name>\S+) value=(?P<value>-?\d+) baseline=(?P<baseline>\S+) .* alarm_line=(?P<alarm>\S+) verdict: (?P<verdict>ok|report|fail)$")


def parse_report_line(line: str) -> dict | None:
    """The fields of a :func:`report_line`, or None for any other line: the machine-readable half of the format."""
    m = _LINE.match(line.strip())
    if m is None:
        return None
    num = lambda s: int(s) if re.fullmatch(r"-?\d+", s) else None  # noqa: E731
    return {"name": m["name"], "value": int(m["value"]), "baseline": num(m["baseline"]), "alarm_line": num(m["alarm"]), "verdict": m["verdict"]}


def warning_line(title: str, text: str) -> str:
    return f"::warning title={title}::{text}"


def summary_markdown(heading: str, lines: list[str], key: str, runs: list[dict]) -> str:
    """The job-summary block of one run: the report line(s) and the recorded values of *key*, oldest first."""
    values = ", ".join(str(r[key]) for r in runs) or "none"
    body = "\n\n".join(f"`{ln}`" for ln in lines)
    return f"### {heading}\n\n{body}\n\nRecorded runs, oldest first: {values}\n"


def record(history: Path | None, summary: Path | None, runs: list[dict], markdown: str, out: TextIO, *, tag: str) -> None:
    """Write the history and append the summary of this run. Neither can fail the check: a path that cannot be written is
    one line on *out* (``  <tag> history not written to <path>: ...``)."""
    for path, what in ((history, "history"), (summary, "summary")):
        if path is None:
            continue
        try:
            if what == "history":
                write_history(path, runs)
            else:
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(markdown)
        except OSError as exc:
            out.write(f"  {tag} {what} not written to {path}: {type(exc).__name__}: {exc}\n")
