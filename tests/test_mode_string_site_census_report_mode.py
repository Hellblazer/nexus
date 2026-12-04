# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-2jomg.1, nexus-yx833; src/nexus
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the mode-string site census is report mode with one alarm line.

The line is 49 sites (45 in 15 files today; T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 3). The census test
runs here against a fixture scan of exact totals: below the line it reports and passes, 49 passes, 50 fails naming the check and
the line, a fall reports, and a site removed with its ``REVIEWED`` entry passes with nothing to report.
"""
from __future__ import annotations

import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_mode_string_site_census as census

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, census.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _reviewed() -> dict[str, int]:
    return {f: n for f, (n, _why) in census.REVIEWED.items()}


def _scan_of_total(monkeypatch, total: int) -> None:
    """The census scan replaced by the reviewed counts trimmed from the last file back, or padded in the first, to exactly *total*."""
    counts = _reviewed()
    excess = sum(counts.values()) - total
    for f in sorted(counts, reverse=True):
        drop = min(max(excess, 0), counts[f])
        counts[f] -= drop
        excess -= drop
    counts[sorted(counts)[0]] += max(0, -excess)
    assert sum(counts.values()) == total
    monkeypatch.setattr(census, "_census", lambda: {f: n for f, n in counts.items() if n})


def _run(monkeypatch, total: int) -> str:
    _scan_of_total(monkeypatch, total)
    with pytest.warns(UserWarning) as caught:
        census.test_every_mode_string_site_is_on_the_reviewed_list()
    (message,) = [str(w.message) for w in caught]
    return message


def test_the_committed_baseline_is_under_the_line_of_49() -> None:
    """The baseline is the reviewed sum, whatever a deliberate update makes it; only the line is Sam's number."""
    reviewed = _reviewed()
    assert census.ALARM_LINE == 49 and sum(reviewed.values()) <= census.ALARM_LINE
    out = census._assess(dict(reviewed), reviewed)
    assert out.verdict == rm.OK and out.notes == () and out.line.endswith("alarm_line=49 verdict: ok")


@pytest.mark.parametrize("above", [1, 2, 4])
def test_a_total_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, above: int) -> None:
    base = sum(_reviewed().values())
    total = min(base + above, census.ALARM_LINE)
    message = _run(monkeypatch, total)
    fields = rm.parse_report_line(message.splitlines()[0])
    assert fields == {"name": census.NAME, "value": total, "baseline": base, "alarm_line": 49, "verdict": "report" if total > base else "ok"}
    assert "  file " in message  # the file that grew is listed


@pytest.mark.parametrize("fall", [1, 15, 44])
def test_a_fall_below_the_baseline_is_reported_not_failed(monkeypatch, fall: int) -> None:
    message = _run(monkeypatch, max(sum(_reviewed().values()) - fall, 1))
    assert rm.parse_report_line(message.splitlines()[0])["verdict"] == "report" and "  file " in message


@pytest.mark.parametrize("total", [50, 60])
def test_a_total_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, total: int) -> None:
    _scan_of_total(monkeypatch, total)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        census.test_every_mode_string_site_is_on_the_reviewed_list()
    text = str(excinfo.value)
    assert census.NAME in text and f"{total} mode-string sites is {total - 49} above the alarm line 49" in text
    assert f"value={total}" in text and text.count("verdict: fail") == 1 and "update REVIEWED" in text


def test_a_site_removed_with_its_reviewed_entry_passes_with_nothing_to_report(monkeypatch) -> None:
    gone = sorted(census.REVIEWED)[-1]
    monkeypatch.setattr(census, "REVIEWED", {f: v for f, v in census.REVIEWED.items() if f != gone})
    monkeypatch.setattr(census, "_census", lambda: {f: n for f, n in _reviewed().items() if f != gone})
    with pytest.warns(UserWarning) as caught:
        census.test_every_mode_string_site_is_on_the_reviewed_list()
    (message,) = [str(w.message) for w in caught]
    assert message.endswith("verdict: ok") and "\n" not in message


def test_a_site_removed_but_its_entry_left_behind_is_reported_as_stale(monkeypatch) -> None:
    gone = sorted(census.REVIEWED)[-1]
    monkeypatch.setattr(census, "_census", lambda: {f: n for f, n in _reviewed().items() if f != gone})
    with pytest.warns(UserWarning) as caught:
        census.test_every_mode_string_site_is_on_the_reviewed_list()
    message = str(caught[0].message)
    assert "verdict: report" in message and f"file {gone}: {_reviewed()[gone]} -> 0" in message


def test_a_site_in_a_file_with_no_entry_is_reported_below_the_line_and_fails_above_it(monkeypatch) -> None:
    monkeypatch.setattr(census, "_census", lambda: {**_reviewed(), "brand_new.py": 1})
    with pytest.warns(UserWarning) as caught:
        census.test_every_mode_string_site_is_on_the_reviewed_list()
    assert "file brand_new.py: 0 -> 1 (no entry: review it for the `dual` value)" in str(caught[0].message)
    over = census.ALARM_LINE - sum(_reviewed().values()) + 1   # exactly one above the line, whatever the baseline
    monkeypatch.setattr(census, "_census", lambda: {**_reviewed(), "brand_new.py": over})
    with pytest.raises(pytest.fail.Exception, match=rf"{census.ALARM_LINE + 1} mode-string sites is 1 above the alarm line {census.ALARM_LINE}"):
        census.test_every_mode_string_site_is_on_the_reviewed_list()


def test_a_scan_that_found_nothing_is_a_failure_not_a_pass(monkeypatch) -> None:
    monkeypatch.setattr(census, "_census", lambda: {})
    with pytest.raises(AssertionError, match="vacuous"):
        census.test_every_mode_string_site_is_on_the_reviewed_list()


def test_a_bare_count_disposition_still_fails(monkeypatch) -> None:
    some = sorted(census.REVIEWED)[0]
    monkeypatch.setattr(census, "REVIEWED", {**census.REVIEWED, some: (census.REVIEWED[some][0], "ok")})
    with pytest.raises(AssertionError, match="needs a disposition"):
        census.test_every_reviewed_file_carries_a_reason()


def test_the_live_tree_is_within_the_line_and_the_run_prints_one_line() -> None:
    with pytest.warns(UserWarning) as caught:
        census.test_every_mode_string_site_is_on_the_reviewed_list()
    (message,) = [str(w.message) for w in caught]
    fields = rm.parse_report_line(message.splitlines()[0])
    assert fields is not None and fields["verdict"] in {"ok", "report"} and fields["value"] <= census.ALARM_LINE


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(census.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        census.test_every_mode_string_site_is_on_the_reviewed_list()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert "### mode-string site census" in summary.read_text() and f"{census.NAME} value=" in summary.read_text()
