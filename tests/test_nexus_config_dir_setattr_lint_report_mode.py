# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-2jomg.1, nexus-78blw; src/nexus
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the nexus_config_dir lint's two counts are report mode, lines 88 and 5.

The total of by-value imports (84 today) fails only above 88 and the setattr exemptions (3 today) only above 5 (T2
``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 5). Each lint test runs here against a fixture count: the
line itself reports and passes, line+1 fails naming the check and the line, a fall reports. The defects stay failing at any
count: a module-level by-value import and an unexempted setattr site; a stale exemption is a report item.
"""
from __future__ import annotations

import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_nexus_config_dir_setattr_lint as lint

pytestmark = pytest.mark.lint

TOTAL, EXEMPT = (lint.test_total_by_value_import_count_is_within_its_alarm_line, lint.TOTAL_NAME), \
    (lint.test_setattr_exempt_count_is_within_its_alarm_line, lint.EXEMPT_NAME)


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.TOTAL_HISTORY_ENV, lint.EXEMPT_HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _reports(caught) -> list[str]:
    """The report lines among the caught warnings (the scan may also surface a SyntaxWarning of a test file it parses)."""
    return [m for w in caught if rm.parse_report_line((m := str(w.message)).splitlines()[0]) is not None]


def _with_total(monkeypatch, n: int) -> None:
    monkeypatch.setattr(lint, "_all_import_sites", lambda: ({}, {"src/nexus/x.py": list(range(n))}))


def _with_exemptions(monkeypatch, n: int) -> None:
    monkeypatch.setattr(lint, "_stale_exemptions", lambda: [])  # the fixture entries name no real file; only the count moves
    monkeypatch.setattr(lint, "_SETATTR_EXEMPT", frozenset((f"tests/t{i}.py", ("call",)) for i in range(n)))


@pytest.fixture(params=["total", "exempt"])
def counted(request, monkeypatch):
    """(run, name, baseline, line, set_live) for each of the two counts."""
    if request.param == "total":
        return TOTAL[0], TOTAL[1], lint._TOTAL_BY_VALUE_IMPORT_BASELINE, lint.TOTAL_ALARM_LINE, lambda n: _with_total(monkeypatch, n)
    return EXEMPT[0], EXEMPT[1], lint._SETATTR_EXEMPT_CEILING, lint.EXEMPT_ALARM_LINE, lambda n: _with_exemptions(monkeypatch, n)


def test_the_committed_baselines_sit_under_sams_lines() -> None:
    assert (lint.TOTAL_ALARM_LINE, lint.EXEMPT_ALARM_LINE) == (88, 5)
    assert lint._TOTAL_BY_VALUE_IMPORT_BASELINE <= 88 and lint._SETATTR_EXEMPT_CEILING <= 5 and len(lint._SETATTR_EXEMPT) <= 5


def test_a_count_at_its_baseline_is_ok(counted) -> None:
    run, name, baseline, line, set_live = counted
    set_live(baseline)
    with pytest.warns(UserWarning) as caught:
        run()
    (message,) = _reports(caught)
    assert rm.parse_report_line(message) == {"name": name, "value": baseline, "baseline": baseline, "alarm_line": line, "verdict": "ok"}


def test_a_count_above_the_baseline_up_to_its_line_reports_and_passes(counted) -> None:
    run, name, baseline, line, set_live = counted
    for n in range(baseline + 1, line + 1):
        set_live(n)
        with pytest.warns(UserWarning) as caught:
            run()
        message = _reports(caught)[0]
        assert rm.parse_report_line(message.splitlines()[0]) == {
            "name": name, "value": n, "baseline": baseline, "alarm_line": line, "verdict": "report"}
        assert f"count {name}: {baseline} -> {n}" in message


def test_a_fall_below_the_baseline_is_reported_not_failed(counted) -> None:
    run, name, baseline, line, set_live = counted
    set_live(baseline - 1)
    with pytest.warns(UserWarning) as caught:
        run()
    message = _reports(caught)[0]
    assert "verdict: report" in message and f"count {name}: {baseline} -> {baseline - 1}" in message


@pytest.mark.parametrize("over", [1, 5])
def test_a_count_above_its_line_fails_naming_the_check_and_the_line(counted, over: int) -> None:
    run, name, baseline, line, set_live = counted
    set_live(line + over)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        run()
    text = str(excinfo.value)
    assert name in text and f"is {over} above the alarm line {line}" in text
    assert f"value={line + over}" in text and text.count("verdict: fail") == 1


def test_a_stale_exemption_is_reported_below_the_line_and_never_fails(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_resolve_setattr_exempt", lambda: ({}, ["tests/t.py: anchor 'x' is STALE"]))
    with pytest.warns(UserWarning) as caught:
        EXEMPT[0]()
    message = _reports(caught)[0]
    assert "verdict: report" in message and "stale exemption: tests/t.py: anchor 'x' is STALE" in message
    monkeypatch.setattr(lint, "_resolve_setattr_exempt", lambda: ({"tests/t.py": {7: ("call",)}}, []))
    monkeypatch.setattr(lint, "_all_setattr_hits", lambda: {})
    with pytest.warns(UserWarning) as caught:
        EXEMPT[0]()
    assert "stale exemption tests/t.py:7: no longer names a live setattr/patch call" in _reports(caught)[0]


def test_the_two_counts_are_judged_apart(monkeypatch) -> None:
    """The exemptions over their line of 5 fail while the total (far above 5) is under its own line of 88."""
    _with_total(monkeypatch, 80)
    _with_exemptions(monkeypatch, 6)
    with pytest.warns(UserWarning):
        TOTAL[0]()
    with pytest.raises(pytest.fail.Exception, match="6 setattr exemptions is 1 above the alarm line 5"):
        EXEMPT[0]()


def test_a_scan_that_found_no_import_is_a_failure_not_a_pass(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_all_import_sites", lambda: ({}, {}))
    with pytest.raises(AssertionError, match="vacuous"):
        TOTAL[0]()


def test_a_module_level_by_value_import_still_fails(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_all_import_sites", lambda: ({"src/nexus/y.py": [3]}, {}))
    with pytest.raises(AssertionError, match="MODULE LEVEL"):
        lint.test_module_level_by_value_import_ratchet()


def test_an_unexempted_setattr_site_still_fails(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_all_setattr_hits", lambda: {"tests/t_new.py": [(7, "monkeypatch.setattr(x)")]})
    with pytest.raises(AssertionError, match="tests/t_new.py:7"):
        lint.test_no_new_nexus_config_dir_setattr()


def test_a_run_appends_each_line_to_the_job_summary_and_its_own_history(tmp_path, monkeypatch) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.TOTAL_HISTORY_ENV, str(tmp_path / "total.json"))
    monkeypatch.setenv(lint.EXEMPT_HISTORY_ENV, str(tmp_path / "exempt.json"))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        TOTAL[0]()
        EXEMPT[0]()
    assert [r["label"] for r in json.loads((tmp_path / "total.json").read_text())] == ["abc123"]
    assert [r["label"] for r in json.loads((tmp_path / "exempt.json").read_text())] == ["abc123"]
    text = summary.read_text()
    assert f"{lint.TOTAL_NAME} value=" in text and f"{lint.EXEMPT_NAME} value=" in text
