# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-146xx.18, RDR-151, RDR-186; src/nexus
# class: A
"""Report mode for the storage-boundary lint's direct taxonomy-write sites (RDR-258 Phase 0 step 5, nexus-2jomg.1).

Owner: client, the keeper of ``tests/test_storage_boundary_lint.py``. The lint held every direct taxonomy WRITE call outside ``db/``
and ``daemon/`` to ``_TAXONOMY_WRITE_SITE_ALLOWLIST`` (an exact per-file budget, 2 sites in 2 files, flat; no red run in the
2026-09-23..11-23 window; T2 ``nexus/rdr258-phase0-first-report-2026-12-03`` section 4, item 17), so a site beyond a file's budget
or in an unlisted file was a failure. Alarm line: 4 sites, Sam 2026-12-04 (today's 2 plus 2; T2
``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 17). The total of direct, unrouted taxonomy writes fails only above it;
every file whose count differs from its budget (a site beyond the budget, a stale entry) is a report item below it. A site in a file with NO entry is
Kept failing by Sam's ruling 2026-12-04 (board ask colophon/alarm-unlisted-hazard-sites, option 1) (``test_no_direct_taxonomy_write_in_a_file_with_no_entry`` in the lint), as before this branch: it bypasses the
single-writer invariant, there was no red in the window, and converting it to a report item is a risk only Sam can accept.

The rest of the lint is not a count and keeps failing: the constructor and ``sqlite3.connect`` arms, the catalog baselines (zero by
rule where they are zero), the detector's own tests. One line is printed on every run in the shared report format
(``tests/_report_mode.py``):

    storage_boundary_lint value=2 baseline=2 vs_baseline=+0 delta=n/a trend(10)=n/a (no earlier run recorded) alarm_line=4 verdict: ok

The counting-agnostic half is ``tests/_count_report.py``. The lint module is 1,533 lines, over its cap, so this module takes the
verdict. ``scripts/check_review.py`` reads the line from the ``test-lint`` job log.
"""
from __future__ import annotations

import warnings

import pytest

from tests import _count_report as count

NAME = "storage_boundary_lint"
KEY = "taxonomy_write_sites"
HISTORY_ENV = "NX_TAXONOMY_WRITE_SITES_HISTORY"
#: Sam's line (2026-12-04): the total of direct taxonomy-write sites outside db/ and daemon/ fails only above it.
ALARM_LINE = 4

DIRECTIVE = (
    "RDR-151 Phase 3: a direct taxonomy WRITE outside db/ or daemon/ bypasses the single-writer invariant. Route via "
    "t2_index_write(lambda db: db.taxonomy.<method>(...)). The per-line escape token is RETIRED (RDR-186 P4): a genuinely "
    "irreducible site needs a named entry in _TAXONOMY_WRITE_SITE_ALLOWLIST, a reviewed edit, never a comment."
)


def assess(live: dict[str, int], ledger: dict[str, int], sites: str = "", alarm_line: int = ALARM_LINE,
           env: count.Environment | None = None) -> count.Assessment:
    """The verdict of one run: the live total of direct writes against Sam's line, the ledger's budgets as the baseline, every file
    whose count differs from its budget as a report item (a file with no entry says so)."""
    notes = [
        f"file {f}: {ledger.get(f, 0)} -> {live.get(f, 0)}" + (" (no entry: route it via t2_index_write or name it)" if f not in ledger else "")
        for f in sorted(live.keys() | ledger.keys()) if live.get(f, 0) != ledger.get(f, 0)
    ]
    return count.assess(
        name=NAME, key=KEY, live_total=sum(live.values()), pin=sum(ledger.values()), alarm_line=alarm_line, notes=notes,
        previous_runs=env.previous if env else (), label=env.label if env else "", unit="direct taxonomy-write sites",
        context="RDR-151 P3, RDR-186 P4; alarm line RDR-258 Phase 0 step 5", directive=DIRECTIVE + (f" Sites:\n{sites}" if sites else ""),
    )


def settle(live: dict[str, int], ledger: dict[str, int], sites: str = "") -> None:
    """Judge one run: publish the line, fail above the alarm line, warn (for the plugin to reprint) otherwise."""
    env = count.environment(KEY, HISTORY_ENV)
    outcome = assess(live, ledger, sites, env=env)
    count.publish(outcome, env, KEY, "storage-boundary lint: direct taxonomy writes", "storage-boundary-taxonomy")
    if outcome.failed:
        pytest.fail(outcome.failure())
    warnings.warn(outcome.report(), stacklevel=2)  # tests/_report_mode_plugin.py prints the line again at line start
