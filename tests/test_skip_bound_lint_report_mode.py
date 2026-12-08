# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-2jomg.1, nexus-q6zww; tests/test_skip_bound_lint.py
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the skip-bound lint's allowlist total is report mode, line 19.

The allowlist holds 12 sites in 6 files (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 6: the old
ceiling of 19, no edit). The lint's own test runs here against a fixture scan: 13 to 19 report and pass, 20 fails naming the
check and the line, a fall and a stale entry report. A gate-like skip site with no bound and no entry stays a failure.
"""
from __future__ import annotations

import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_skip_bound_lint as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _scan(allowlist: dict[str, int]) -> lint.ScanResult:
    sites = [lint.SkipSite(file=f, line=i + 1, kind="skipif", shutil_which=False, bucket="gate-like")
             for f, n in allowlist.items() for i in range(n)]
    return lint.ScanResult(files_scanned=1000, files_unparseable=0, sites=sites)


def _allowlist_of_total(monkeypatch, total: int) -> dict[str, int]:
    """The committed allowlist trimmed from the last file back, or padded in the first, to exactly *total*, and a scan that matches it."""
    allow = dict(lint.GATE_LIKE_SKIP_ALLOWLIST)
    excess = sum(allow.values()) - total
    for f in sorted(allow, reverse=True):
        drop = min(max(excess, 0), allow[f])
        allow[f] -= drop
        excess -= drop
    allow[sorted(allow)[0]] += max(0, -excess)
    allow = {f: n for f, n in allow.items() if n}
    assert sum(allow.values()) == total
    monkeypatch.setattr(lint, "GATE_LIKE_SKIP_ALLOWLIST", allow)
    monkeypatch.setattr(lint, "_live_scan", lambda: _scan(allow))
    return allow


def _run(monkeypatch, total: int) -> str:
    _allowlist_of_total(monkeypatch, total)
    with pytest.warns(UserWarning) as caught:
        lint.test_allowlist_total_is_within_its_alarm_line()
    (message,) = [str(w.message) for w in caught]
    return message


def test_the_committed_allowlist_is_under_the_line_of_19() -> None:
    allow = lint.GATE_LIKE_SKIP_ALLOWLIST
    assert lint.ALARM_LINE == 19 and lint._ALLOWLIST_TOTAL_BASELINE <= 19 and sum(allow.values()) <= 19
    out = lint._assess(allow, [])  # a ledger that differs from the baseline is a report item, never a failure
    assert out.verdict in (rm.OK, rm.REPORT) and out.line.endswith("alarm_line=19 verdict: " + out.verdict)


@pytest.mark.parametrize("above", [1, 4, 100])
def test_a_total_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, above: int) -> None:
    base = lint._ALLOWLIST_TOTAL_BASELINE
    total = min(base + above, 19)
    message = _run(monkeypatch, total)
    assert rm.parse_report_line(message.splitlines()[0]) == {
        "name": lint.NAME, "value": total, "baseline": base, "alarm_line": 19, "verdict": "report" if total > base else "ok"}
    assert total == base or f"total allowlisted skip sites: {base} -> {total}" in message


@pytest.mark.parametrize("fall", [1, 6, 100])
def test_a_fall_below_the_baseline_is_reported_not_failed(monkeypatch, fall: int) -> None:
    base = lint._ALLOWLIST_TOTAL_BASELINE
    total = max(base - fall, 0)
    message = _run(monkeypatch, total)
    assert "verdict: report" in message and f"total allowlisted skip sites: {base} -> {total}" in message


@pytest.mark.parametrize("total", [20, 25])
def test_a_total_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, total: int) -> None:
    _allowlist_of_total(monkeypatch, total)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_allowlist_total_is_within_its_alarm_line()
    text = str(excinfo.value)
    assert lint.NAME in text and f"{total} allowlisted skip sites is {total - 19} above the alarm line 19" in text
    assert f"value={total}" in text and text.count("verdict: fail") == 1


def test_a_stale_entry_is_reported_below_the_line_and_never_fails(monkeypatch) -> None:
    allow = dict(lint.GATE_LIKE_SKIP_ALLOWLIST)
    short = next(f for f in sorted(allow) if (lint.REPO_ROOT / f).is_file())  # a real file, so the budget probe (not the gone-file one) runs
    monkeypatch.setattr(lint, "_live_scan", lambda: _scan({**allow, short: allow[short] - 1}))
    with pytest.warns(UserWarning) as caught:
        lint.test_allowlist_total_is_within_its_alarm_line()
    message = str(caught[0].message)
    assert "verdict: report" in message and f"stale entry {short}: budget {allow[short]} exceeds the {allow[short] - 1}" in message


def test_an_entry_whose_file_is_gone_is_reported_as_stale(monkeypatch) -> None:
    allow = {**lint.GATE_LIKE_SKIP_ALLOWLIST, "tests/test_deleted_long_ago.py": 1}
    monkeypatch.setattr(lint, "GATE_LIKE_SKIP_ALLOWLIST", allow)
    monkeypatch.setattr(lint, "_live_scan", lambda: _scan(allow))
    with pytest.warns(UserWarning) as caught:
        lint.test_allowlist_total_is_within_its_alarm_line()
    assert "stale entry tests/test_deleted_long_ago.py: file no longer exists" in str(caught[0].message)


def test_a_gate_like_site_with_no_bound_and_no_entry_still_fails(monkeypatch) -> None:
    allow = dict(lint.GATE_LIKE_SKIP_ALLOWLIST)
    result = _scan({**allow, "tests/test_brand_new_gate_lint.py": 1})
    monkeypatch.setattr(lint, "_live_scan", lambda: result)
    with pytest.raises(AssertionError, match=r"tests/test_brand_new_gate_lint.py:1"):
        lint.test_scan_partitions_and_prints_counts()


def test_the_live_tree_is_within_the_line_and_the_run_prints_one_line() -> None:
    with pytest.warns(UserWarning) as caught:
        lint.test_allowlist_total_is_within_its_alarm_line()
    (fields,) = [f for w in caught if (f := rm.parse_report_line(str(w.message).splitlines()[0])) is not None]
    assert fields["verdict"] in {"ok", "report"} and fields["value"] <= lint.ALARM_LINE
    lint.test_non_vacuity_scan_examines_something()  # the non-vacuity floor: the scan saw the tree


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    _allowlist_of_total(monkeypatch, 12)
    with pytest.warns(UserWarning):
        lint.test_allowlist_total_is_within_its_alarm_line()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{lint.NAME} value=" in summary.read_text()
