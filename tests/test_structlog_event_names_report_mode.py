# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-2jomg.1, nexus-whh61.3; src/nexus
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the structlog event-name lint's count is report mode, line 37.

The count of prose-message events is 35 today (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 8). The lint's own
test runs here against a fixture scan: 36 and 37 report and pass, 38 fails naming the check and the line, a fall reports (and no
longer fails the old exact-equality test). The detector's unit tests stay in the lint module and stay failing.
"""
from __future__ import annotations

import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_structlog_event_names as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _scan_of(monkeypatch, n: int) -> None:
    offenders = {"src/nexus/a.py": [(i + 1, "Some prose") for i in range(n)]} if n else {}
    monkeypatch.setattr(lint, "_scan_src", lambda: offenders)


def _run(monkeypatch, n: int) -> str:
    _scan_of(monkeypatch, n)
    with pytest.warns(UserWarning) as caught:
        lint.test_prose_event_name_count_is_within_its_alarm_line()
    return str(caught[0].message)


def test_the_live_tree_is_within_the_line_of_37() -> None:
    """Zero prose events is a legitimate clean repo, so the floor is on the scan (the lint test asserts it walks source), not the count."""
    assert lint.ALARM_LINE == 37 and 0 <= lint.SNAKE_CASE_EVENT_BASELINE <= 37
    live = lint._scan_src()
    assert sum(len(v) for v in live.values()) <= lint.ALARM_LINE
    out = lint._assess(live)
    assert out.verdict in (rm.OK, rm.REPORT) and out.line.endswith("alarm_line=37 verdict: " + out.verdict)


@pytest.mark.parametrize("above", [1, 2, 100])
def test_a_count_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, above: int) -> None:
    base = lint.SNAKE_CASE_EVENT_BASELINE
    n = min(base + above, 37)
    message = _run(monkeypatch, n)
    assert rm.parse_report_line(message.splitlines()[0]) == {
        "name": lint.NAME, "value": n, "baseline": base, "alarm_line": 37, "verdict": "report" if n > base else "ok"}
    assert n == base or f"count prose_events: {base} -> {n}" in message


@pytest.mark.parametrize("fall", [1, 15, 100])
def test_a_fall_is_reported_and_no_longer_fails_the_exact_equality(monkeypatch, fall: int) -> None:
    base = lint.SNAKE_CASE_EVENT_BASELINE
    n = max(base - fall, 0)
    message = _run(monkeypatch, n)
    assert "verdict: report" in message and f"count prose_events: {base} -> {n}" in message


@pytest.mark.parametrize("n", [38, 45])
def test_a_count_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, n: int) -> None:
    _scan_of(monkeypatch, n)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_prose_event_name_count_is_within_its_alarm_line()
    text = str(excinfo.value)
    assert lint.NAME in text and f"{n} prose-message events is {n - 37} above the alarm line 37" in text
    assert f"value={n}" in text and text.count("verdict: fail") == 1 and "src/nexus/a.py" in text and "snake_case key" in text


def test_a_scan_that_walks_no_source_is_a_failure_not_a_pass(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(lint, "SRC_ROOT", tmp_path)
    monkeypatch.setattr(lint, "_scan_src", lambda: {})
    with pytest.raises(AssertionError, match="walks nothing"):
        lint.test_prose_event_name_count_is_within_its_alarm_line()


def test_the_detector_still_flags_a_prose_event_in_a_fixture_file(tmp_path) -> None:
    source = tmp_path / "x.py"
    source.write_text('import structlog\n_log = structlog.get_logger()\n_log.info("Some prose message")\n')
    assert lint._event_name_violations(source) == [(3, "Some prose message")]


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_prose_event_name_count_is_within_its_alarm_line()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{lint.NAME} value=" in summary.read_text()
