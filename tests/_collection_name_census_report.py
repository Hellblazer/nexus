# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-ft04v.20, RDR-204, RDR-229; src/nexus,tests/_collection_name_census_scan.py
# class: A
"""Report mode for the collection-name parse census (RDR-258 Phase 0 step 5, nexus-2jomg.1).

Owner: client, the keeper of ``tests/test_collection_name_parse_census.py``. Incident answered: the census was an exact
pin, so every new site and every removed one was a red develop run (13 red runs in the 2026-09-23..11-23 window, each one
site up or one stale entry; T2 ``nexus/rdr258-phase0-first-report-2026-12-03`` section 4). Alarm line: 202 classed parse
sites (Sam 2026-12-04 set it at the pin of 198 plus a margin of 5, 203; nexus-p2m1x.39 moved the pin to 197 and the line follows it at +5, per T2 ``nexus/sam-ruling-rdr229-p4g-gap1-scope-2026-12-13``; it was 217, 212 plus its largest rise since the scan was redefined, until P4.3's
non-mint cleanup took 14 fnmatch sites out and Sam ruled the mint class stays at 129, T2 ``nexus/sam-ruling-rdr229-p40-fresh-and-p43-mint-2026-12-04``;
T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04`` has the first ruling). The check fails only above it. Every change below it, up or
down against ``PARSE_SITE_PIN`` (kept exact as the reported baseline), is a report item, not a failure: the total, the
class and shape breakdowns, the per-file counts, the ledger's own sum against the pin (a commit that removes a site and its
ledger entry leaves the pins as they were), an unlabelled site, a stale entry and an anchor that no longer resolves.

One line is printed on every run in the shared report format (``tests/_report_mode.py``). Where it goes: the pytest warnings
summary of the ``test-class-a-report`` log; a line of its own and a ``::warning::`` annotation from ``tests/_report_mode_plugin.py`` at
the end of the run; the job summary (``$GITHUB_STEP_SUMMARY``) when set; and a history file when ``NX_PARSE_CENSUS_HISTORY``
names one (off by default; the delta and the trend read ``n/a`` without it). ``scripts/check_review.py`` reads the value line
from the ``test-class-a-report`` job log.

NON-VACUITY, not an alarm line: :func:`check_resolved` fails a scan that examined nothing (no ledger entry resolved) or lost
more than half the ledger's entries. A stale anchor or two is a report item; a scan that lost its ledger is broken.

    collection_name_parse_census value=197 baseline=197 vs_baseline=+0 delta=n/a trend(10)=n/a (no earlier run recorded) alarm_line=202 verdict: ok

The counting-agnostic half (the verdict, the line, the summary and the history) is ``tests/_count_report.py``, shared with
the host-harness scratch-scope lint. STANDARD LIBRARY ONLY, apart from the two ``tests._`` modules.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Mapping, Sequence

from tests import _count_report as count
from tests import _report_mode as rm
from tests._count_report import SUMMARY_ENV, Assessment, Environment  # noqa: F401 - re-exported: the census test and its tests read them here
from tests._count_report import LABEL_ENV  # noqa: F401

NAME = "collection_name_parse_census"
KEY = "sites"
#: Sam's line: the pin plus 5 (2026-12-04: 198 plus 5 = 203; nexus-p2m1x.39: 197 plus 5 = 202, T2 ``nexus/sam-ruling-rdr229-p4g-gap1-scope-2026-12-13``). The census fails only above it.
ALARM_LINE = 202
#: The history file (off by default); the job summary and the run's label are the shared ones.
HISTORY_ENV = "NX_PARSE_CENSUS_HISTORY"
#: A scan that lost more than this share of the ledger's entries is broken, not drifting.
MAX_UNRESOLVED_SHARE = 0.5
_DIRECTIVE = (
    "Route the read through the row (resolve_collection / the CollectionName helpers), or add a ledger entry "
    "with one class from tests._collection_name_census_scan.CLASSES and the reason. A genuine mcp__ tool-name or "
    "rdr- document-id parse goes in tests/_collection_name_census_exclusions.py instead."
)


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
    notes: list[str] = []
    if live_total != pin:
        notes.append(f"total: {pin} -> {live_total}")
    if ledger_total is not None and ledger_total != pin:
        notes.append(f"ledger: its entries sum to {ledger_total}, the pin says {pin}")
    for kind, live, pinned in (
        ("class", live_by_class, class_pin), ("shape", live_by_shape, shape_pin), ("file", live_by_file, file_pin),
    ):
        if live is not None and pinned is not None:
            notes.extend(count.moves(kind, live, pinned))
    for kind, items in (("unlabelled", unlabelled), ("stale", stale), ("anchor", anchor_problems)):
        notes.extend(f"{kind}: {item}" for item in items)
    return count.assess(
        name=NAME, key=KEY, live_total=live_total, pin=pin, alarm_line=alarm_line, notes=notes, previous_runs=previous_runs,
        label=label, unit="classed collection-name parse sites",
        context="RDR-229 P1.1, alarm line RDR-258 Phase 0 step 5", directive=_DIRECTIVE,
    )


def environment(environ: Mapping[str, str] | None = None) -> Environment:
    return count.environment(KEY, HISTORY_ENV, environ)


def publish(outcome: Assessment, env: Environment, out=None) -> None:
    count.publish(outcome, env, KEY, "collection-name parse census", "parse-census", out)


def check_resolved(resolved: Mapping[object, object], problems: Sequence[str], ledger_size: int) -> None:
    """The non-vacuity guard over a ledger resolved to the live tree: ``AssertionError`` when nothing resolved or more than
    half the entries did not. A removed site leaves one stale anchor, which is not this."""
    if not resolved or len(problems) > MAX_UNRESOLVED_SHARE * ledger_size:
        raise AssertionError(
            f"{NAME}: non-vacuity: {len(resolved)} of {ledger_size} ledger entries resolved, {len(problems)} did not; "
            "the scan examined too little to mean anything:\n  " + "\n  ".join(problems[:10])
        )
