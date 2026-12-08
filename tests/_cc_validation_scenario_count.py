# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-spwp2; tests/cc-validation,tests/e2e/lib.sh
# class: A
"""Report mode for the cc-validation plugin-install check's scenario count (RDR-258 Phase 0 step 5, nexus-2jomg.1).

Owner: test-harness, the keeper of ``tests/test_cc_validation_plugin_install.py``. The check pinned the number of scenario files
(``SCENARIO_COUNT``, 34) exactly, so each new scenario was a failing run until the constant moved: the count grew 30, 32, 32, 32, 34
between 10-21 and 11-15 (T2 ``nexus/rdr258-phase0-first-report-2026-12-03`` section 4, item 11; no red run yet). Alarm line: 36
scenarios, Sam 2026-12-04 (today's 34 plus 2, about 20 days of growth; T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``,
line 11). The count fails only above it; a rise or a fall against ``SCENARIO_COUNT`` (the reported baseline) is a report item.

Kept failing, in the lint module, because it guards a real defect and not a count: each scenario's classification. The set of
plugin-dependent scenarios must equal ``CENSUS`` (a new scenario that installs a plugin by hand, or one the census never looked at),
and no scenario hand-writes an install. One line is printed on every run in the shared report format (``tests/_report_mode.py``):

    cc_validation_plugin_install value=34 baseline=34 vs_baseline=+0 delta=n/a trend(10)=n/a (no earlier run recorded) alarm_line=36 verdict: ok

The counting-agnostic half is ``tests/_count_report.py``. This module names the check and builds its verdict, so the lint module (over
its size cap) takes three lines for it. ``scripts/check_review.py`` reads the line from the ``test-lint`` job log.
"""
from __future__ import annotations

import warnings

import pytest

from tests import _count_report as count

NAME = "cc_validation_plugin_install"
KEY = "scenarios"
HISTORY_ENV = "NX_CC_VALIDATION_SCENARIOS_HISTORY"
#: Sam's line (2026-12-04): the count of scenario files fails only above it.
ALARM_LINE = 36


def assess(live: int, baseline: int, alarm_line: int = ALARM_LINE, env: count.Environment | None = None) -> count.Assessment:
    """The verdict of one run: *live* scenario files against Sam's line, *baseline* as the pin, the move as the report item."""
    return count.assess(
        name=NAME, key=KEY, live_total=live, pin=baseline, alarm_line=alarm_line,
        notes=count.moves("count", {KEY: live}, {KEY: baseline}), previous_runs=env.previous if env else (),
        label=env.label if env else "", unit="cc-validation scenarios", context="nexus-spwp2; alarm line RDR-258 Phase 0 step 5",
        directive="Classify the new scenario (plugin-dependent or not) in CENSUS, then set SCENARIO_COUNT to the live count.",
    )


def settle(live: int, baseline: int) -> None:
    """Judge one run: publish the line, fail above the alarm line, warn (for the plugin to reprint) otherwise."""
    assert live > 0, "no cc-validation scenario found: the scan is vacuous"
    env = count.environment(KEY, HISTORY_ENV)
    outcome = assess(live, baseline, env=env)
    count.publish(outcome, env, KEY, "cc-validation plugin-install check: scenarios", "cc-validation-scenarios")
    if outcome.failed:
        pytest.fail(outcome.failure())
    warnings.warn(outcome.report(), stacklevel=2)  # tests/_report_mode_plugin.py prints the line again at line start
