# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-2jomg.1, nexus-0fw11; tests/test_nx_required_option_callers_lint.py
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the required-option callers lint's unresolved count is report mode, line 5.

No invocation is unresolved today; the line is the ceiling the lint already had, 5 (T2
``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 18, no edit). The lint's own test runs here against fixture hits: 1 to 5
unresolved invocations report (each listed with its file and line) and pass, 6 fail naming the check and the line. A violation (a
caller that omits a required option) still fails whatever the unresolved count is.
"""
from __future__ import annotations

import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_nx_required_option_callers_lint as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _hits(unresolved: int, violations: int = 0) -> tuple[lint.Hit, ...]:
    return (
        *(lint.Hit(f"scripts/u{i}.sh", i + 1, "nx store put", "unresolved", "an opaque $EXTRA_ARGS") for i in range(unresolved)),
        *(lint.Hit(f"scripts/v{i}.sh", i + 1, "nx store put", "violation", "missing --collection") for i in range(violations)),
        lint.Hit("scripts/ok.sh", 1, "nx store put", "ok", ""),
    )


def _with_hits(monkeypatch, unresolved: int, violations: int = 0) -> None:
    monkeypatch.setattr(lint, "_all_hits", lambda: _hits(unresolved, violations))


def test_the_ceiling_is_the_alarm_line_and_the_live_tree_is_within_it() -> None:
    """Zero unresolved is legitimate (and today's value), so only the line is asserted."""
    assert lint.MAX_UNRESOLVED == 5 and 0 <= lint._UNRESOLVED_BASELINE <= 5
    live = [h for h in lint._all_hits() if h.status == "unresolved"]
    out = lint._assess(live)
    assert len(live) <= lint.MAX_UNRESOLVED and out.verdict in (rm.OK, rm.REPORT) and out.line.endswith("alarm_line=5 verdict: " + out.verdict)


@pytest.mark.parametrize("n", [1, 3, 5])
def test_unresolved_invocations_up_to_the_line_report_and_pass(monkeypatch, n: int) -> None:
    _with_hits(monkeypatch, n)
    with pytest.warns(UserWarning) as caught:
        lint.test_unresolved_invocations_are_within_their_alarm_line()
    message = str(caught[0].message)
    assert rm.parse_report_line(message.splitlines()[0]) == {
        "name": lint.NAME, "value": n, "baseline": 0, "alarm_line": 5, "verdict": "report"}
    assert message.count("unresolved scripts/u") == n and "an opaque $EXTRA_ARGS" in message


@pytest.mark.parametrize("n", [6, 9])
def test_unresolved_invocations_above_the_line_fail_naming_the_check_and_the_line(monkeypatch, n: int) -> None:
    _with_hits(monkeypatch, n)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_unresolved_invocations_are_within_their_alarm_line()
    text = str(excinfo.value)
    assert lint.NAME in text and f"{n} unresolved invocations is {n - 5} above the alarm line 5" in text
    assert f"value={n}" in text and text.count("verdict: fail") == 1 and "MAX_UNRESOLVED" in text


def test_a_violation_still_fails_at_any_unresolved_count(monkeypatch) -> None:
    _with_hits(monkeypatch, 0, violations=1)
    with pytest.warns(UserWarning):
        lint.test_unresolved_invocations_are_within_their_alarm_line()
    with pytest.raises(AssertionError, match="omitting an option Click marks required"):
        lint.test_every_caller_passes_every_required_click_option()


def test_the_non_vacuity_floors_still_run_and_pass() -> None:
    lint.test_the_scan_examines_something()
    lint.test_required_options_are_derivable_and_non_empty()


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    _with_hits(monkeypatch, 0)
    with pytest.warns(UserWarning):
        lint.test_unresolved_invocations_are_within_their_alarm_line()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{lint.NAME} value=" in summary.read_text()
