# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-2jomg.1, nexus-cwtwx; src/nexus/catalog/orphan_backfill.py,src/nexus/commands/catalog.py
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the private-handle census is report mode, line 4.

The census holds 2 reaches in 3 ledger files (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 12). The lint's own
test runs here against a fixture scan: 3 and 4 reaches report and pass, 5 fails naming the check and the line, a fall (a stale entry)
reports, and a file the nexus-at2ff sweep fixed that holds a reach again is reported. The scanner's own tests stay failing.
"""
from __future__ import annotations

import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_private_handle_access_census as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _scan_of(monkeypatch, live: dict[str, int]) -> None:
    monkeypatch.setattr(lint, "_non_self_private_accesses",
                        lambda: {f: [(i + 1, "_client", "t3") for i in range(n)] for f, n in live.items() if n})


def _of_total(monkeypatch, total: int) -> dict[str, int]:
    """The ledger's counts with the extra reaches put in a new file, or the first entries trimmed, to exactly *total*."""
    live = dict(lint.PRIVATE_HANDLE_CENSUS)
    excess = sum(live.values()) - total
    for f in sorted(live):
        drop = min(max(excess, 0), live[f])
        live[f] -= drop
        excess -= drop
    if excess < 0:
        live["src/nexus/new_reach.py"] = -excess
    _scan_of(monkeypatch, live)
    assert sum(live.values()) == total
    return live


def _run(monkeypatch, total: int) -> str:
    _of_total(monkeypatch, total)
    with pytest.warns(UserWarning) as caught:
        lint.test_private_handle_reach_is_within_its_alarm_line()
    return str(caught[0].message)


def test_the_live_tree_is_within_the_line_of_4() -> None:
    """Zero reaches is where this ledger is headed, so the floor is the scanner's own tests, not a count."""
    ledger = dict(lint.PRIVATE_HANDLE_CENSUS)
    assert lint.ALARM_LINE == 4 and sum(ledger.values()) <= 4
    live = {f: len(h) for f, h in lint._non_self_private_accesses().items()}
    assert sum(live.values()) <= lint.ALARM_LINE
    out = lint._assess(live, ledger)
    assert out.verdict in (rm.OK, rm.REPORT) and out.line.endswith("alarm_line=4 verdict: " + out.verdict)


def test_a_reach_in_a_file_with_no_entry_still_fails_while_the_total_reports(monkeypatch) -> None:
    """Kept failing by Sam's ruling: the unlisted-file guard fails below the line; the total reports and growth in a listed file reports."""
    _scan_of(monkeypatch, {**lint.PRIVATE_HANDLE_CENSUS, "src/nexus/new_reach.py": 1})  # one more reach, in a new, unlisted file
    with pytest.raises(AssertionError, match=r"no PRIVATE_HANDLE_CENSUS entry: \['src/nexus/new_reach.py: 1'\]"):
        lint.test_no_private_handle_reach_in_a_file_with_no_entry()
    with pytest.warns(UserWarning):
        lint.test_private_handle_reach_is_within_its_alarm_line()
    _scan_of(monkeypatch, {**lint.PRIVATE_HANDLE_CENSUS, next(iter(lint.PRIVATE_HANDLE_CENSUS)): 3})  # growth in a LISTED file
    lint.test_no_private_handle_reach_in_a_file_with_no_entry()


@pytest.mark.parametrize("above", [1, 2, 10])
def test_a_total_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, above: int) -> None:
    base = sum(lint.PRIVATE_HANDLE_CENSUS.values())
    total = min(base + above, 4)
    message = _run(monkeypatch, total)
    assert rm.parse_report_line(message.splitlines()[0]) == {
        "name": lint.NAME, "value": total, "baseline": base, "alarm_line": 4, "verdict": "report" if total > base else "ok"}
    assert total == base or ("file src/nexus/new_reach.py: 0 -> " in message and "a reach that grew: review it" in message)


@pytest.mark.parametrize("fall", [1, 2, 100])
def test_a_fall_is_reported_as_a_stale_entry_not_failed(monkeypatch, fall: int) -> None:
    message = _run(monkeypatch, max(sum(lint.PRIVATE_HANDLE_CENSUS.values()) - fall, 0))
    assert "verdict: report" in message and "(stale entry)" in message


@pytest.mark.parametrize("total", [5, 9])
def test_a_total_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, total: int) -> None:
    _of_total(monkeypatch, total)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_private_handle_reach_is_within_its_alarm_line()
    text = str(excinfo.value)
    assert lint.NAME in text and f"{total} private-handle reaches is {total - 4} above the alarm line 4" in text
    assert f"value={total}" in text and text.count("verdict: fail") == 1 and "make_t3()" in text


def test_a_fixed_site_that_reacquires_a_reach_is_reported_below_the_line(monkeypatch) -> None:
    fixed = lint._FIXED_SITES[0]
    _scan_of(monkeypatch, {**lint.PRIVATE_HANDLE_CENSUS, fixed: 1})
    with pytest.warns(UserWarning) as caught:
        lint.test_private_handle_reach_is_within_its_alarm_line()
    message = str(caught[0].message)
    assert "verdict: report" in message and f"fixed in the nexus-at2ff sweep, reacquired a reach: {fixed}" in message


def test_the_scanners_own_tests_still_run_and_pass(tmp_path) -> None:
    lint.test_scanner_is_not_vacuous(tmp_path)
    lint.test_scanner_still_sees_the_live_tree()
    lint.test_self_access_is_excluded()


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_private_handle_reach_is_within_its_alarm_line()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{lint.NAME} value=" in summary.read_text()
