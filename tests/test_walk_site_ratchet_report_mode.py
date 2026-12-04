# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-2jomg.1, nexus-uwggq.1.1; src/nexus/commands,src/nexus/catalog,src/nexus/upgrade_ladder,src/nexus/mcp
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the walk-site ratchet is report mode, line 20.

The scan counts 18 ``all_documents`` calls and the table sums to 18 (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``,
line 10). The live test runs here against a fixture scan and table: 19 and 20 calls report and pass, 21 fails naming the check and
the line, a fall (a listed function with no call) reports, a call in an unlisted function reports. A scan that checked nothing, a
file that did not parse and a class outside the closed set stay failing.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from nexus.tables import walk_sites
from nexus.tables.walk_sites import WalkSite
from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_walk_site_ratchet as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _rows(n: int) -> list[WalkSite]:
    return [WalkSite(key=f"m{i}.py::f", cls="BULK JOB", calls=1, reason="fixture") for i in range(n)]


def _scan(n: int, *, failures: tuple[str, ...] = (), files: int = 100) -> lint.Scan:
    return lint.Scan(files=files, parse_failures=failures, calls={f"m{i}.py::f": (f"m{i}.py:1",) for i in range(n)})


def _run(monkeypatch, calls: int, rows: int = 18) -> str:
    monkeypatch.setattr(lint, "_live_scan", lambda: _scan(calls))
    monkeypatch.setattr(walk_sites, "sites", lambda: _rows(rows))
    with pytest.warns(UserWarning) as caught:
        lint.test_live_source_and_table_agree()
    return str(caught[0].message)


def test_the_live_tree_sits_under_the_line() -> None:
    scan = lint._live_scan()
    rows = walk_sites.sites()
    out = lint.assess(scan, rows)
    assert lint.ALARM_LINE == 20 and scan.files > 0 and out.value <= 20 and out.verdict in (rm.OK, rm.REPORT)
    assert out.line.endswith("alarm_line=20 verdict: " + out.verdict)


@pytest.mark.parametrize("calls", [19, 20])
def test_a_count_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, calls: int) -> None:
    message = _run(monkeypatch, calls)
    assert rm.parse_report_line(message.splitlines()[0]) == {
        "name": lint.NAME, "value": calls, "baseline": 18, "alarm_line": 20, "verdict": "report"}
    assert "which walk-sites.toml does not list" in message


@pytest.mark.parametrize("calls", [17, 10])
def test_a_fall_is_reported_not_failed(monkeypatch, calls: int) -> None:
    message = _run(monkeypatch, calls)
    assert "verdict: report" in message and "listed in walk-sites.toml but no all_documents call found there" in message


@pytest.mark.parametrize("calls", [21, 30])
def test_a_count_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, calls: int) -> None:
    monkeypatch.setattr(lint, "_live_scan", lambda: _scan(calls))
    monkeypatch.setattr(walk_sites, "sites", lambda: _rows(18))
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_live_source_and_table_agree()
    text = str(excinfo.value)
    assert lint.NAME in text and f"{calls} all_documents calls is {calls - 20} above the alarm line 20" in text
    assert f"value={calls}" in text and text.count("verdict: fail") == 1


def test_a_table_and_a_scan_that_agree_at_any_size_below_the_line_are_ok(monkeypatch) -> None:
    message = _run(monkeypatch, 12, rows=12)
    assert message.endswith("verdict: ok") and "\n" not in message


def test_a_calls_value_that_differs_from_the_scan_is_a_report_item(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_live_scan", lambda: _scan(18))
    monkeypatch.setattr(walk_sites, "sites", lambda: [WalkSite(key="m0.py::f", cls="BULK JOB", calls=2, reason="r"), *_rows(18)[1:]])
    with pytest.warns(UserWarning) as caught:
        lint.test_live_source_and_table_agree()
    message = str(caught[0].message)
    assert "verdict: report" in message and "m0.py::f: the table says calls = 2, the scan found 1" in message


def test_a_scan_that_examined_nothing_still_fails(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_live_scan", lambda: lint.Scan(files=0, parse_failures=(), calls={}))
    monkeypatch.setattr(walk_sites, "sites", lambda: _rows(18))
    with pytest.raises(AssertionError, match="examined no files"):
        lint.test_live_source_and_table_agree()


def test_a_file_that_did_not_parse_still_fails(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_live_scan", lambda: _scan(18, failures=("bad.py: SyntaxError: x",)))
    monkeypatch.setattr(walk_sites, "sites", lambda: _rows(18))
    with pytest.raises(AssertionError, match="parse failure"):
        lint.test_live_source_and_table_agree()


def test_a_class_outside_the_closed_set_still_fails(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_live_scan", lambda: _scan(18))
    monkeypatch.setattr(walk_sites, "sites", lambda: [WalkSite(key="m0.py::f", cls="WHATEVER", calls=1, reason="r"), *_rows(18)[1:]])
    with pytest.raises(AssertionError, match="WHATEVER"):
        lint.test_live_source_and_table_agree()


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path: Path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_live_source_and_table_agree()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{lint.NAME} value=" in summary.read_text()
