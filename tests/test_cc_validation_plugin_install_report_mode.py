# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-2jomg.1, nexus-spwp2; tests/test_cc_validation_plugin_install.py
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the cc-validation scenario count is report mode, line 36.

The tree holds 34 scenarios (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 11). The lint's own test runs here
against a fixture count: 35 and 36 report and pass, 37 fails naming the check and the line, a fall reports. Each scenario's
classification stays pass/fail: a plugin-dependent scenario outside ``CENSUS`` fails at any count.
"""
from __future__ import annotations

import json
import pathlib

import pytest

from tests import _cc_validation_scenario_count as report
from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_cc_validation_plugin_install as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, report.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _run(monkeypatch, n: int) -> str:
    monkeypatch.setattr(lint, "SCENARIOS", [pathlib.Path(f"{i:02d}_s.sh") for i in range(n)])
    with pytest.warns(UserWarning) as caught:
        lint.test_the_scenario_count_is_within_its_alarm_line()
    (message,) = [str(w.message) for w in caught]
    return message


def test_the_live_tree_is_within_the_line_of_36() -> None:
    assert report.ALARM_LINE == 36 and lint.SCENARIO_COUNT <= 36 and len(lint.SCENARIOS) <= 36 and lint.CCV.is_dir()
    out = report.assess(len(lint.SCENARIOS), lint.SCENARIO_COUNT)
    assert out.verdict in (rm.OK, rm.REPORT) and out.line.endswith("alarm_line=36 verdict: " + out.verdict)


@pytest.mark.parametrize("above", [1, 2, 100])
def test_a_count_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, above: int) -> None:
    base = lint.SCENARIO_COUNT
    n = min(base + above, 36)
    message = _run(monkeypatch, n)
    assert rm.parse_report_line(message.splitlines()[0]) == {
        "name": report.NAME, "value": n, "baseline": base, "alarm_line": 36, "verdict": "report" if n > base else "ok"}
    assert n == base or f"count scenarios: {base} -> {n}" in message


@pytest.mark.parametrize("fall", [1, 14, 33])
def test_a_fall_is_reported_and_no_longer_fails_the_exact_equality(monkeypatch, fall: int) -> None:
    base = lint.SCENARIO_COUNT
    n = max(base - fall, 1)
    message = _run(monkeypatch, n)
    assert "verdict: report" in message and f"count scenarios: {base} -> {n}" in message


@pytest.mark.parametrize("n", [37, 45])
def test_a_count_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, n: int) -> None:
    monkeypatch.setattr(lint, "SCENARIOS", [pathlib.Path(f"{i:02d}_s.sh") for i in range(n)])
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_the_scenario_count_is_within_its_alarm_line()
    text = str(excinfo.value)
    assert report.NAME in text and f"{n} cc-validation scenarios is {n - 36} above the alarm line 36" in text
    assert f"value={n}" in text and text.count("verdict: fail") == 1 and "CENSUS" in text


def test_no_scenario_found_is_a_failure_not_a_pass(monkeypatch) -> None:
    monkeypatch.setattr(lint, "SCENARIOS", [])
    with pytest.raises(AssertionError, match="vacuous"):
        lint.test_the_scenario_count_is_within_its_alarm_line()


def test_an_unclassified_plugin_dependent_scenario_still_fails(monkeypatch, tmp_path) -> None:
    """The classification is the guard: a scenario that installs a plugin and is not in CENSUS fails whatever the count says."""
    sneaky = tmp_path / "99_sneaky.sh"
    sneaky.write_text("claude plugin install thing\n")
    monkeypatch.setattr(lint, "SCENARIOS", [*lint.SCENARIOS, sneaky])
    with pytest.raises(AssertionError, match="plugin-dependent scenarios"):
        lint.test_the_plugin_dependent_scenarios_are_the_census()


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(report.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_the_scenario_count_is_within_its_alarm_line()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{report.NAME} value=" in summary.read_text()
