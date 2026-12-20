# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-i66g4, nexus-wbeyi, RDR-109; service/native-smoke.sh,tests/e2e/fresh-install-mvv.sh
# class: A
"""Report mode for the pipefail early-exit-consumer lint's ``|| true`` count (RDR-258 Phase 0 step 5, nexus-2jomg.1).

Owner: test-harness, the keeper of ``tests/test_pipefail_early_exit_consumer_lint.py``. Incident answered: the count of tracked
``|| true`` display-only sites was an exact-equality ceiling, so a new pipe was a red develop run (1 in the 2026-09-23..11-23 window,
09-26; the count fell from 9 to 4 by 10-07 and moved once; T2 ``nexus/rdr258-phase0-first-report-2026-12-03`` section 4, item 9).
Alarm line: 6 sites, Sam 2026-12-04 (today's 4 plus 2; T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 9). The
count fails only above it; a rise or a fall against the lint's ``_PIPEFAIL_OR_TRUE_SITES_BASELINE`` is a report item.

The line counts the ``|| true`` early-exit pipes: the tracked ledger plus any pipe with no entry. A stale entry anchor (it no longer
resolves, or no longer names a live guarded pipe) and an untracked pipe (listed with the entry to add) are report items below the line.
Kept failing, in the lint module, and not counts: an early-exit-consumer pipe in a pipefail script that is not an ``|| true`` pipe (the
SIGPIPE sweep) and an ``|| true`` on an ``if`` condition (it makes the condition always true). Kept exact by Sam's ruling 2026-12-04 (board ask
colophon/alarm-pipefail-exempt-ledger, option 1): the exempt ledger's exact-equality ratchet (``_PIPEFAIL_EARLY_EXIT_EXEMPT``, 37
entries, ceiling 37, no move since 09-23), which line 9 does not cover. One line is printed on every run in the shared report format (``tests/_report_mode.py``):

    pipefail_early_exit_consumer_lint value=4 baseline=4 vs_baseline=+0 delta=n/a trend(10)=n/a (no earlier run recorded) alarm_line=6 verdict: ok

The counting-agnostic half is ``tests/_count_report.py``. This module only names the check and builds its verdict, so the lint
module (over its size cap) takes three lines for it. ``scripts/check_review.py`` reads the line from the ``test-class-a-report`` job log.
"""
from __future__ import annotations

import warnings

import pytest

from tests import _count_report as count

NAME = "pipefail_early_exit_consumer_lint"
KEY = "or_true_sites"
HISTORY_ENV = "NX_PIPEFAIL_OR_TRUE_HISTORY"
#: Sam's line (2026-12-04): the count of tracked ``|| true`` sites fails only above it.
ALARM_LINE = 6


def assess(live: int, baseline: int, alarm_line: int = ALARM_LINE, env: count.Environment | None = None,
           stale: list[str] = ()) -> count.Assessment:
    """The verdict of one run: *live* tracked sites against Sam's line, *baseline* as the pin, the move and each stale entry as report items."""
    return count.assess(
        name=NAME, key=KEY, live_total=live, pin=baseline, alarm_line=alarm_line,
        notes=[*count.moves("count", {KEY: live}, {KEY: baseline}), *stale], previous_runs=env.previous if env else (),
        label=env.label if env else "", unit="tracked `|| true` sites", context="nexus-wbeyi; alarm line RDR-258 Phase 0 step 5",
        directive="Each site needs a per-entry rationale in _PIPEFAIL_OR_TRUE_SITES: why it is display-only and gates nothing. "
        "Then set _PIPEFAIL_OR_TRUE_SITES_BASELINE to the live count.",
    )


def settle(live: int, baseline: int, stale: list[str] = ()) -> None:
    """Judge one run: publish the line, fail above the alarm line, warn (for the plugin to reprint) otherwise."""
    env = count.environment(KEY, HISTORY_ENV)
    outcome = assess(live, baseline, env=env, stale=stale)
    count.publish(outcome, env, KEY, "pipefail early-exit-consumer lint: `|| true` sites", "pipefail-or-true")
    if outcome.failed:
        pytest.fail(outcome.failure())
    warnings.warn(outcome.report(), stacklevel=2)  # tests/_report_mode_plugin.py prints the line again at line start
