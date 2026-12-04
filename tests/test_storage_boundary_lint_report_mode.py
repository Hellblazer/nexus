# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-2jomg.1, nexus-146xx.18, RDR-151; src/nexus
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the storage-boundary lint's direct taxonomy-write count is report mode, line 4.

The tree holds 2 direct taxonomy-write sites in 2 allowlisted files (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``,
line 17). The lint's own test runs here against a fixture scan: 3 and 4 sites report and pass, 5 fails naming the check and the line,
a fall reports, a site in a file with no entry reports below the line. The detector's own tests stay in the lint module and keep failing.
"""
from __future__ import annotations

import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import _taxonomy_write_site_report as report
from tests import test_storage_boundary_lint as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, report.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _scan_of(monkeypatch, live: dict[str, int]) -> None:
    """The lint's walk replaced by a fixture: per file, that many unrouted sites."""
    where = sorted(f"  {rel}:{i + 1}: delete_topic()" for rel, n in live.items() for i in range(n))
    monkeypatch.setattr(lint, "_direct_taxonomy_write_sites", lambda: (dict(live), where))


def _of_total(monkeypatch, total: int) -> dict[str, int]:
    live = dict(lint._TAXONOMY_WRITE_SITE_ALLOWLIST)
    excess = sum(live.values()) - total
    for f in sorted(live, reverse=True):
        drop = min(max(excess, 0), live[f])
        live[f] -= drop
        excess -= drop
    if excess < 0:
        live["src/nexus/new_writer.py"] = -excess
    live = {f: n for f, n in live.items() if n}
    assert sum(live.values()) == total
    _scan_of(monkeypatch, live)
    return live


def _run(monkeypatch, total: int) -> str:
    _of_total(monkeypatch, total)
    with pytest.warns(UserWarning) as caught:
        lint.test_taxonomy_write_sites_are_within_their_alarm_line()
    return str(caught[0].message)


def test_the_live_tree_is_within_the_line_of_4() -> None:
    ledger = dict(lint._TAXONOMY_WRITE_SITE_ALLOWLIST)
    assert report.ALARM_LINE == 4 and sum(ledger.values()) <= 4 and lint.SRC_ROOT.is_dir()
    with pytest.warns(UserWarning) as caught:
        lint.test_taxonomy_write_sites_are_within_their_alarm_line()
    fields = rm.parse_report_line(str(caught[0].message).splitlines()[0])
    assert fields["name"] == report.NAME and fields["alarm_line"] == 4 and fields["verdict"] in ("ok", "report") and fields["value"] <= 4


def test_a_site_in_a_file_with_no_entry_still_fails_while_the_total_reports(monkeypatch) -> None:
    """Kept failing by Sam's ruling: the unlisted-file guard fails below the line; the total reports."""
    _scan_of(monkeypatch, {**lint._TAXONOMY_WRITE_SITE_ALLOWLIST, "src/nexus/new_writer.py": 1})  # one more site, in a new, unlisted file
    with pytest.raises(AssertionError, match=r"Sites in files with no entry:\s+src/nexus/new_writer.py:1: delete_topic"):
        lint.test_no_direct_taxonomy_write_in_a_file_with_no_entry()
    with pytest.warns(UserWarning):
        lint.test_taxonomy_write_sites_are_within_their_alarm_line()
    _scan_of(monkeypatch, {**lint._TAXONOMY_WRITE_SITE_ALLOWLIST, next(iter(lint._TAXONOMY_WRITE_SITE_ALLOWLIST)): 3})
    lint.test_no_direct_taxonomy_write_in_a_file_with_no_entry()  # a site beyond a listed budget is a report item


@pytest.mark.parametrize("above", [1, 2])
def test_a_total_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, above: int) -> None:
    base = sum(lint._TAXONOMY_WRITE_SITE_ALLOWLIST.values())
    total = min(base + above, 4)
    message = _run(monkeypatch, total)
    assert rm.parse_report_line(message.splitlines()[0]) == {
        "name": report.NAME, "value": total, "baseline": base, "alarm_line": 4, "verdict": "report" if total > base else "ok"}
    assert "file src/nexus/new_writer.py: 0 -> " in message and "no entry: route it via t2_index_write or name it" in message


@pytest.mark.parametrize("fall", [1, 3, 100])
def test_a_fall_is_reported_not_failed(monkeypatch, fall: int) -> None:
    message = _run(monkeypatch, max(sum(lint._TAXONOMY_WRITE_SITE_ALLOWLIST.values()) - fall, 0))
    assert "verdict: report" in message and "  file " in message


@pytest.mark.parametrize("total", [5, 9])
def test_a_total_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, total: int) -> None:
    _of_total(monkeypatch, total)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_taxonomy_write_sites_are_within_their_alarm_line()
    text = str(excinfo.value)
    assert report.NAME in text and f"{total} direct taxonomy-write sites is {total - 4} above the alarm line 4" in text
    assert f"value={total}" in text and text.count("verdict: fail") == 1 and "single-writer invariant" in text and "delete_topic()" in text


def test_the_detector_still_flags_an_unrouted_write_and_exempts_a_routed_one(tmp_path) -> None:
    fake = tmp_path / "w.py"
    fake.write_text("def bad(db):\n    db.taxonomy.assign_topic('d', 1)\n")
    assert [m for _, m in lint._taxonomy_write_violations(fake)] == ["assign_topic"]
    routed = tmp_path / "r.py"
    routed.write_text("def ok():\n    t2_index_write(lambda db: db.taxonomy.assign_topic('d', 1))\n")
    assert lint._taxonomy_write_violations(routed) == []
    lint.test_taxonomy_write_lint_detects_synthetic_violation(tmp_path)
    lint.test_taxonomy_write_lint_allows_lambda_routed_call(tmp_path)


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(report.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_taxonomy_write_sites_are_within_their_alarm_line()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{report.NAME} value=" in summary.read_text()
