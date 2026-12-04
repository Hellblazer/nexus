# SPDX-License-Identifier: AGPL-3.0-or-later
"""Report mode for the collection-name parse census (RDR-258 Phase 0 step 5, nexus-2jomg.1).

Owner: client, the keeper of ``tests/test_collection_name_parse_census.py``. Incident answered: the census was an exact
pin, so every new site and every removed one was a red develop run (13 red runs in the 2026-09-23..11-23 window, each one
site up or one stale entry; T2 ``nexus/rdr258-phase0-first-report-2026-12-03`` section 4). Alarm line: 217 classed parse
sites, Sam 2026-12-04 (today's 212 plus its largest rise since the scan was redefined; T2
``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``). The check fails only above it. Every change below it, up or
down against ``PARSE_SITE_PIN`` (kept exact as the reported baseline), is a report item, not a failure: the total, the
class and shape breakdowns, the per-file counts, an unlabelled site, a stale entry and an anchor that no longer resolves.

One line is printed on every run in the shared report format (``tests/_report_mode.py``). The census has no history file,
so the delta and the trend read ``n/a``.

    collection_name_parse_census value=212 baseline=212 vs_baseline=+0 delta=n/a trend(10)=n/a (no earlier run recorded) alarm_line=217 verdict: ok

STANDARD LIBRARY ONLY, apart from ``tests._report_mode``.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from tests import _report_mode as rm

NAME = "collection_name_parse_census"
KEY = "sites"
#: Sam's line (2026-12-04). The census fails only above it.
ALARM_LINE = 217


@dataclass(frozen=True)
class Assessment:
    value: int
    baseline: int
    alarm: int
    verdict: str
    line: str
    notes: tuple[str, ...]

    @property
    def failed(self) -> bool:
        return self.verdict == rm.FAIL

    def report(self) -> str:
        """The report line, then every change the run found, one per line."""
        return "\n  ".join((self.line, *self.notes))

    def failure(self) -> str:
        """What a failing run says: the check, the line, how far over, and what changed."""
        over = self.value - self.alarm
        return (
            f"{NAME}: {self.value} classed collection-name parse sites is {over} above the alarm line {self.alarm} "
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
    alarm: int = ALARM_LINE,
    live_by_class: Mapping[str, int] | None = None,
    class_pin: Mapping[str, int] | None = None,
    live_by_shape: Mapping[str, int] | None = None,
    shape_pin: Mapping[str, int] | None = None,
    live_by_file: Mapping[str, int] | None = None,
    file_pin: Mapping[str, int] | None = None,
    unlabelled: Iterable[str] = (),
    stale: Iterable[str] = (),
    anchor_problems: Iterable[str] = (),
) -> Assessment:
    """The verdict and the report of one run. ``fail`` only when *live_total* is above *alarm*; ``report`` when anything
    differs from the pins; ``ok`` when nothing does. A breakdown left out (None) is not compared."""
    rm.check_alarm(alarm, "alarm", floor=pin, floor_name="the pin")
    notes: list[str] = []
    if live_total != pin:
        notes.append(f"total: {pin} -> {live_total}")
    for label, live, pinned in (
        ("class", live_by_class, class_pin), ("shape", live_by_shape, shape_pin), ("file", live_by_file, file_pin),
    ):
        if live is not None and pinned is not None:
            notes.extend(_moves(label, live, pinned))
    for label, items in (("unlabelled", unlabelled), ("stale", stale), ("anchor", anchor_problems)):
        notes.extend(f"{label}: {item}" for item in items)
    verdict = rm.FAIL if live_total > alarm else rm.REPORT if notes else rm.OK
    line = rm.report_line(NAME, KEY, live_total, pin, alarm, verdict, [{"label": "", KEY: live_total}])
    return Assessment(live_total, pin, alarm, verdict, line, tuple(notes))
