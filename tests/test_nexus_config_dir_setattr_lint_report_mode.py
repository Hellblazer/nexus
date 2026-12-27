# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-2jomg.1, nexus-78blw; src/nexus
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the nexus_config_dir lint's setattr-exemption count is report mode, line 5.

The exemptions (3 today) fail only above 5 (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 5). The lint
test runs here against a fixture count: the line itself reports and passes, line+1 fails naming the check and the line, a fall
reports. The defects stay failing at any count: a module-level by-value import and an unexempted setattr site; a stale
exemption is a report item. A function-local by-value import is neither counted nor failed (Sam, 2026-12-27, RDR-258 Phase 1
review 2, nexus-2jomg.2: the total and its line of 88 are gone).
"""
from __future__ import annotations

import inspect
import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_nexus_config_dir_setattr_lint as lint

pytestmark = pytest.mark.lint

EXEMPT, NAME = lint.test_setattr_exempt_count_is_within_its_alarm_line, lint.EXEMPT_NAME


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.EXEMPT_HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _reports(caught) -> list[str]:
    """The report lines among the caught warnings (the scan may also surface a SyntaxWarning of a test file it parses)."""
    return [m for w in caught if rm.parse_report_line((m := str(w.message)).splitlines()[0]) is not None]


def _with_exemptions(monkeypatch, n: int) -> None:
    monkeypatch.setattr(lint, "_stale_exemptions", lambda: [])  # the fixture entries name no real file; only the count moves
    monkeypatch.setattr(lint, "_SETATTR_EXEMPT", frozenset((f"tests/t{i}.py", ("call",)) for i in range(n)))


def test_the_committed_baseline_sits_under_sams_line() -> None:
    assert lint.EXEMPT_ALARM_LINE == 5
    assert lint._SETATTR_EXEMPT_CEILING <= 5 and len(lint._SETATTR_EXEMPT) <= 5


def test_a_count_at_its_baseline_is_ok(monkeypatch) -> None:
    baseline = lint._SETATTR_EXEMPT_CEILING
    _with_exemptions(monkeypatch, baseline)
    with pytest.warns(UserWarning) as caught:
        EXEMPT()
    (message,) = _reports(caught)
    assert rm.parse_report_line(message) == {
        "name": NAME, "value": baseline, "baseline": baseline, "alarm_line": lint.EXEMPT_ALARM_LINE, "verdict": "ok"}


def test_a_count_above_the_baseline_up_to_its_line_reports_and_passes(monkeypatch) -> None:
    baseline, line = lint._SETATTR_EXEMPT_CEILING, lint.EXEMPT_ALARM_LINE
    for n in range(baseline + 1, line + 1):
        _with_exemptions(monkeypatch, n)
        with pytest.warns(UserWarning) as caught:
            EXEMPT()
        message = _reports(caught)[0]
        assert rm.parse_report_line(message.splitlines()[0]) == {
            "name": NAME, "value": n, "baseline": baseline, "alarm_line": line, "verdict": "report"}
        assert f"count {NAME}: {baseline} -> {n}" in message


def test_a_fall_below_the_baseline_is_reported_not_failed(monkeypatch) -> None:
    baseline = lint._SETATTR_EXEMPT_CEILING
    _with_exemptions(monkeypatch, baseline - 1)
    with pytest.warns(UserWarning) as caught:
        EXEMPT()
    message = _reports(caught)[0]
    assert "verdict: report" in message and f"count {NAME}: {baseline} -> {baseline - 1}" in message


@pytest.mark.parametrize("over", [1, 5])
def test_a_count_above_its_line_fails_naming_the_check_and_the_line(monkeypatch, over: int) -> None:
    line = lint.EXEMPT_ALARM_LINE
    _with_exemptions(monkeypatch, line + over)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        EXEMPT()
    text = str(excinfo.value)
    assert NAME in text and f"is {over} above the alarm line {line}" in text
    assert f"value={line + over}" in text and text.count("verdict: fail") == 1


def test_a_stale_exemption_is_reported_below_the_line_and_never_fails(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_resolve_setattr_exempt", lambda: ({}, ["tests/t.py: anchor 'x' is STALE"]))
    with pytest.warns(UserWarning) as caught:
        EXEMPT()
    message = _reports(caught)[0]
    assert "verdict: report" in message and "stale exemption: tests/t.py: anchor 'x' is STALE" in message
    monkeypatch.setattr(lint, "_resolve_setattr_exempt", lambda: ({"tests/t.py": {7: ("call",)}}, []))
    monkeypatch.setattr(lint, "_all_setattr_hits", lambda: {})
    with pytest.warns(UserWarning) as caught:
        EXEMPT()
    assert "stale exemption tests/t.py:7: no longer names a live setattr/patch call" in _reports(caught)[0]


def test_a_function_local_by_value_import_is_neither_counted_nor_failed(monkeypatch) -> None:
    """Every argument-free check of the lint runs against 500 function-local imports: none fails and none reports a count of them."""
    monkeypatch.setattr(lint, "_all_import_sites", lambda: ({}, {"src/nexus/x.py": list(range(1, 501))}))
    checks = [f for n, f in vars(lint).items() if n.startswith("test_") and not inspect.signature(f).parameters]
    assert lint.test_module_level_by_value_import_ratchet in checks
    with pytest.warns(UserWarning) as caught:
        for check in checks:
            check()
    assert [rm.parse_report_line(m.splitlines()[0])["name"] for m in _reports(caught)] == [NAME]


def test_an_import_scan_that_read_no_tree_is_a_failure_not_a_pass(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_iter_py_files", lambda root: [])
    with pytest.raises(AssertionError, match="vacuous"):
        lint.test_module_level_by_value_import_ratchet()


def test_an_import_scan_that_parsed_no_file_is_a_failure_not_a_pass(tmp_path, monkeypatch) -> None:
    """201 listed files of which none parses: the census saw nothing, however many it listed."""
    src = tmp_path / "src" / "nexus"
    src.mkdir(parents=True)
    for i in range(201):
        (src / f"m{i}.py").write_text("def (:\n", encoding="utf-8")
    monkeypatch.setattr(lint, "SRC_ROOT", src)
    monkeypatch.setattr(lint, "REPO_ROOT", tmp_path)
    with pytest.raises(AssertionError, match="vacuous"):
        lint.test_module_level_by_value_import_ratchet()


def test_a_module_level_by_value_import_still_fails(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_all_import_sites", lambda: ({"src/nexus/y.py": [3]}, {}))
    with pytest.raises(AssertionError, match="MODULE LEVEL"):
        lint.test_module_level_by_value_import_ratchet()


def test_an_unexempted_setattr_site_still_fails(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_all_setattr_hits", lambda: {"tests/t_new.py": [(7, "monkeypatch.setattr(x)")]})
    with pytest.raises(AssertionError, match="tests/t_new.py:7"):
        lint.test_no_new_nexus_config_dir_setattr()


def test_a_run_appends_its_line_to_the_job_summary_and_its_history(tmp_path, monkeypatch) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.EXEMPT_HISTORY_ENV, str(tmp_path / "exempt.json"))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        EXEMPT()
    assert [r["label"] for r in json.loads((tmp_path / "exempt.json").read_text())] == ["abc123"]
    assert f"{NAME} value=" in summary.read_text()
