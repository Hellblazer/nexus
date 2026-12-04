# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-ft04v.20, RDR-204, RDR-229; src/nexus,tests/_collection_name_census_scan.py
# class: A
"""Report mode for the collection-name parse census (RDR-258 Phase 0 step 5, nexus-2jomg.1).

Owner: client, the keeper of ``tests/test_collection_name_parse_census.py``. Incident answered: the census was an exact
pin, so every new site and every removed one was a red develop run (13 red runs in the 2026-09-23..11-23 window, each one
site up or one stale entry; T2 ``nexus/rdr258-phase0-first-report-2026-12-03`` section 4). Alarm line: 217 classed parse
sites, Sam 2026-12-04 (today's 212 plus its largest rise since the scan was redefined; T2
``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``). The check fails only above it. Every change below it, up or
down against ``PARSE_SITE_PIN`` (kept exact as the reported baseline), is a report item, not a failure: the total, the
class and shape breakdowns, the per-file counts, the ledger's own sum against the pin (a commit that removes a site and its
ledger entry leaves the pins as they were), an unlabelled site, a stale entry and an anchor that no longer resolves.

One line is printed on every run in the shared report format (``tests/_report_mode.py``). Where it goes: the pytest warnings
summary of the ``test-lint`` log; a line of its own and a ``::warning::`` annotation from ``tests/_report_mode_plugin.py`` at
the end of the run; the job summary (``$GITHUB_STEP_SUMMARY``) when set; and a history file when ``NX_PARSE_CENSUS_HISTORY``
names one (off by default; the delta and the trend read ``n/a`` without it). ``scripts/check_review.py`` reads the value line
from the ``test-lint`` job log.

NON-VACUITY, not an alarm line: :func:`check_resolved` fails a scan that examined nothing (no ledger entry resolved) or lost
more than half the ledger's entries. A stale anchor or two is a report item; a scan that lost its ledger is broken.

    collection_name_parse_census value=212 baseline=212 vs_baseline=+0 delta=n/a trend(10)=n/a (no earlier run recorded) alarm_line=217 verdict: ok

STANDARD LIBRARY ONLY, apart from ``tests._report_mode``.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from tests import _report_mode as rm

NAME = "collection_name_parse_census"
KEY = "sites"
#: Sam's line (2026-12-04). The census fails only above it.
ALARM_LINE = 217
#: The environment: a history file (off by default), the job summary and the run's label.
HISTORY_ENV = "NX_PARSE_CENSUS_HISTORY"
SUMMARY_ENV = "GITHUB_STEP_SUMMARY"
LABEL_ENV = "GITHUB_SHA"
#: A scan that lost more than this share of the ledger's entries is broken, not drifting.
MAX_UNRESOLVED_SHARE = 0.5


@dataclass(frozen=True)
class Assessment:
    value: int
    baseline: int
    alarm_line: int
    verdict: str
    line: str
    notes: tuple[str, ...]
    runs: tuple[dict, ...] = ()

    @property
    def failed(self) -> bool:
        return self.verdict == rm.FAIL

    def report(self) -> str:
        """The report line, then every change the run found, one per line."""
        return "\n  ".join((self.line, *self.notes))

    def failure(self) -> str:
        """What a failing run says: the check, the line, how far over, and what changed."""
        over = self.value - self.alarm_line
        return (
            f"{NAME}: {self.value} classed collection-name parse sites is {over} above the alarm line {self.alarm_line} "
            f"(baseline {self.baseline}, {rm.signed(self.value - self.baseline)}; RDR-229 P1.1, alarm line RDR-258 Phase 0 step 5).\n  "
            + self.report()
            + "\nRoute the read through the row (resolve_collection / the CollectionName helpers), or add a ledger entry "
            "with one class from tests._collection_name_census_scan.CLASSES and the reason. A genuine mcp__ tool-name or "
            "rdr- document-id parse goes in tests/_collection_name_census_exclusions.py instead."
        )


def _moves(label: str, live: Mapping[str, int], pinned: Mapping[str, int]) -> list[str]:
    return [
        f"{label} {key}: {pinned.get(key, 0)} -> {live.get(key, 0)}"
        for key in sorted(live.keys() | pinned.keys())
        if live.get(key, 0) != pinned.get(key, 0)
    ]


def assess(
    *,
    live_total: int,
    pin: int,
    alarm_line: int = ALARM_LINE,
    live_by_class: Mapping[str, int] | None = None,
    class_pin: Mapping[str, int] | None = None,
    live_by_shape: Mapping[str, int] | None = None,
    shape_pin: Mapping[str, int] | None = None,
    live_by_file: Mapping[str, int] | None = None,
    file_pin: Mapping[str, int] | None = None,
    ledger_total: int | None = None,
    unlabelled: Iterable[str] = (),
    stale: Iterable[str] = (),
    anchor_problems: Iterable[str] = (),
    previous_runs: Sequence[dict] = (),
    label: str = "",
) -> Assessment:
    """The verdict and the report of one run. ``fail`` only when *live_total* is above *alarm_line*; ``report`` when anything
    differs from the pins; ``ok`` when nothing does. A breakdown left out (None) is not compared."""
    rm.check_alarm(alarm_line, "alarm_line", floor=pin, floor_name="the pin")
    notes: list[str] = []
    if live_total != pin:
        notes.append(f"total: {pin} -> {live_total}")
    if ledger_total is not None and ledger_total != pin:
        notes.append(f"ledger: its entries sum to {ledger_total}, the pin says {pin}")
    for kind, live, pinned in (
        ("class", live_by_class, class_pin), ("shape", live_by_shape, shape_pin), ("file", live_by_file, file_pin),
    ):
        if live is not None and pinned is not None:
            notes.extend(_moves(kind, live, pinned))
    for kind, items in (("unlabelled", unlabelled), ("stale", stale), ("anchor", anchor_problems)):
        notes.extend(f"{kind}: {item}" for item in items)
    verdict = rm.FAIL if live_total > alarm_line else rm.REPORT if notes else rm.OK
    runs = rm.with_run(list(previous_runs), label, **{KEY: live_total})
    line = rm.report_line(NAME, KEY, live_total, pin, alarm_line, verdict, runs)
    return Assessment(live_total, pin, alarm_line, verdict, line, tuple(notes), tuple(runs))


@dataclass(frozen=True)
class Environment:
    """Where this run records itself, read from the environment: the history (off unless named), the job summary, the label."""
    history: Path | None
    summary: Path | None
    label: str
    previous: tuple[dict, ...]


def environment(environ: Mapping[str, str] | None = None) -> Environment:
    env = os.environ if environ is None else environ
    history = Path(env[HISTORY_ENV]) if env.get(HISTORY_ENV) else None
    summary = Path(env[SUMMARY_ENV]) if env.get(SUMMARY_ENV) else None
    return Environment(history, summary, env.get(LABEL_ENV, ""), tuple(rm.load_history(history, (KEY,))))


def publish(outcome: Assessment, env: Environment, out: TextIO | None = None) -> None:
    """Append this run to the job summary and write the history. Neither can fail the check (``rm.record``)."""
    markdown = rm.summary_markdown("collection-name parse census", [outcome.line, *outcome.notes], KEY, list(outcome.runs))
    rm.record(env.history, env.summary, list(outcome.runs), markdown, sys.stderr if out is None else out, tag="parse-census")


def check_resolved(resolved: Mapping[object, object], problems: Sequence[str], ledger_size: int) -> None:
    """The non-vacuity guard over a ledger resolved to the live tree: ``AssertionError`` when nothing resolved or more than
    half the entries did not. A removed site leaves one stale anchor, which is not this."""
    if not resolved or len(problems) > MAX_UNRESOLVED_SHARE * ledger_size:
        raise AssertionError(
            f"{NAME}: non-vacuity: {len(resolved)} of {ledger_size} ledger entries resolved, {len(problems)} did not; "
            "the scan examined too little to mean anything:\n  " + "\n  ".join(problems[:10])
        )
