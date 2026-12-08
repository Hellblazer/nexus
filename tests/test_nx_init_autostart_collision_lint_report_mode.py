# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-2jomg.1, nexus-d5yu5; tests/e2e,scripts
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the nx-init autostart collision lint's site count is report mode, line 6.

The tree holds 4 unguarded ``nx init -y`` sites in 3 container files (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``,
line 13). The lint's own test runs here with a fixture scan of exact totals: 5 and 6 report and pass, 7 fails naming the check and the
line, a fall reports, a site removed with its entry passes with nothing to report. A host-side site in a file with no entry is a report
item below the line, listed with the collision mechanism and the two ways out.
"""
from __future__ import annotations

import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_nx_init_autostart_collision_lint as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _sites(counts: dict[str, int]) -> list[lint._Site]:
    return [lint._Site(file=f, line=i + 1, text="nx init -y") for f, n in sorted(counts.items()) for i in range(n)]


def _scan_of_total(monkeypatch, total: int) -> None:
    """The scan replaced by the ledger's counts trimmed from the last file back, or padded in the first, to exactly *total* sites."""
    counts = dict(lint.CONTAINER_ALLOWLIST)
    excess = sum(counts.values()) - total
    for f in sorted(counts, reverse=True):
        drop = min(max(excess, 0), counts[f])
        counts[f] -= drop
        excess -= drop
    counts[sorted(counts)[0]] += max(0, -excess)
    assert sum(counts.values()) == total
    monkeypatch.setattr(lint, "_scan_repo", lambda: _sites({f: n for f, n in counts.items() if n}))


def _run(monkeypatch, total: int) -> str:
    _scan_of_total(monkeypatch, total)
    with pytest.warns(UserWarning) as caught:
        lint.test_the_site_count_is_within_its_alarm_line()
    (message,) = [str(w.message) for w in caught]
    return message


def test_the_committed_ledger_is_under_the_line_of_6() -> None:
    ledger = lint.CONTAINER_ALLOWLIST
    assert lint.ALARM_LINE == 6 and sum(ledger.values()) <= 6 and lint._tracked_shell_scripts()
    out = lint._assess(dict(ledger), dict(ledger))
    assert out.verdict == rm.OK and out.notes == () and out.line.endswith("alarm_line=6 verdict: ok")


@pytest.mark.parametrize("above", [1, 2])
def test_a_total_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, above: int) -> None:
    base = sum(lint.CONTAINER_ALLOWLIST.values())
    total = min(base + above, 6)
    message = _run(monkeypatch, total)
    assert rm.parse_report_line(message.splitlines()[0]) == {
        "name": lint.NAME, "value": total, "baseline": base, "alarm_line": 6, "verdict": "report" if total > base else "ok"}
    assert "  file " in message


@pytest.mark.parametrize("fall", [1, 3, 100])
def test_a_fall_below_the_baseline_is_reported_not_failed(monkeypatch, fall: int) -> None:
    message = _run(monkeypatch, max(sum(lint.CONTAINER_ALLOWLIST.values()) - fall, 0))
    assert "verdict: report" in message and "  file " in message


@pytest.mark.parametrize("total", [7, 12])
def test_a_total_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, total: int) -> None:
    _scan_of_total(monkeypatch, total)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_the_site_count_is_within_its_alarm_line()
    text = str(excinfo.value)
    assert lint.NAME in text and f"{total} unguarded nx init -y sites is {total - 6} above the alarm line 6" in text
    assert f"value={total}" in text and text.count("verdict: fail") == 1 and "com.nexus.service" in text


def test_a_site_removed_with_its_allowlist_entry_passes_with_nothing_to_report(monkeypatch) -> None:
    gone = sorted(lint.CONTAINER_ALLOWLIST)[-1]
    monkeypatch.setattr(lint, "CONTAINER_ALLOWLIST", {f: n for f, n in lint.CONTAINER_ALLOWLIST.items() if f != gone})
    monkeypatch.setattr(lint, "_scan_repo", lambda: _sites(dict(lint.CONTAINER_ALLOWLIST)))
    with pytest.warns(UserWarning) as caught:
        lint.test_the_site_count_is_within_its_alarm_line()
    (message,) = [str(w.message) for w in caught]
    assert message.endswith("verdict: ok") and "\n" not in message


def test_a_host_side_site_in_a_file_with_no_entry_still_fails_while_the_total_reports(monkeypatch) -> None:
    """Kept failing by Sam's ruling: the guard fails below the line, naming the file, line and mechanism; the total still reports."""
    monkeypatch.setattr(lint, "_scan_repo", lambda: _sites({**lint.CONTAINER_ALLOWLIST, "scripts/brand_new.sh": 1}))
    with pytest.raises(AssertionError) as excinfo:
        lint.test_every_unguarded_yes_init_site_is_container_executed()
    assert "scripts/brand_new.sh:1" in str(excinfo.value) and "--no-autostart" in str(excinfo.value) and "com.nexus.service" in str(excinfo.value)
    assert sum(lint.CONTAINER_ALLOWLIST.values()) + 1 <= lint.ALARM_LINE
    with pytest.warns(UserWarning) as caught:
        lint.test_the_site_count_is_within_its_alarm_line()
    assert "verdict: report" in str(caught[0].message) and "file scripts/brand_new.sh: 0 -> 1 (no entry: host-side" in str(caught[0].message)


def test_the_detector_still_flags_a_host_side_invocation() -> None:
    assert lint._find_unguarded_yes_sites(["nx init --service --yes"]) == [(1, "nx init --service --yes")]
    lint.test_scanner_is_nonvacuous()


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_the_site_count_is_within_its_alarm_line()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{lint.NAME} value=" in summary.read_text()
