# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-2jomg.1, nexus-wbeyi; tests/test_pipefail_early_exit_consumer_lint.py
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the pipefail lint's ``|| true`` site count is report mode, line 6.

Four sites are tracked today (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 9). The lint's own test runs here
against a fixture ledger of exact sizes: 5 and 6 report and pass, 7 fails naming the check and the line, a fall reports. The
defects stay failing at any count: an untracked early-exit pipe and an ``|| true`` on an ``if`` condition; a stale anchor is a report item.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests import _count_report as count
from tests import _pipefail_or_true_report as report
from tests import _report_mode as rm
from tests import test_pipefail_early_exit_consumer_lint as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, report.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


LINE = report.ALARM_LINE
BASE = lint._PIPEFAIL_OR_TRUE_SITES_BASELINE


def _ledger_of(monkeypatch, n: int) -> None:
    """A ledger of *n* fixture entries; the live tree's stale and untracked probes are off so only the count moves."""
    monkeypatch.setattr(lint, "_PIPEFAIL_OR_TRUE_SITES", frozenset((f"scripts/s{i}.sh", ("a | head -1 || true",)) for i in range(n)))
    monkeypatch.setattr(lint, "_stale_or_true_sites", lambda: [])
    monkeypatch.setattr(lint, "_untracked_or_true_pipes", lambda: [])


def _run(monkeypatch, n: int) -> str:
    _ledger_of(monkeypatch, n)
    with pytest.warns(UserWarning) as caught:
        lint.test_pipefail_or_true_sites_are_within_their_alarm_line()
    (message,) = [str(w.message) for w in caught]
    return message


def test_the_committed_ledger_is_under_the_line_of_6() -> None:
    assert LINE == 6 and BASE <= LINE and len(lint._PIPEFAIL_OR_TRUE_SITES) <= LINE
    out = report.assess(BASE, BASE)
    assert out.verdict == rm.OK and out.notes == () and out.line.endswith("alarm_line=6 verdict: ok")


@pytest.mark.parametrize("above", [1, 2, 10])
def test_a_count_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, above: int) -> None:
    n = min(BASE + above, LINE)
    message = _run(monkeypatch, n)
    assert rm.parse_report_line(message.splitlines()[0]) == {
        "name": report.NAME, "value": n, "baseline": BASE, "alarm_line": LINE, "verdict": "report" if n > BASE else "ok"}
    assert n == BASE or f"count or_true_sites: {BASE} -> {n}" in message


@pytest.mark.parametrize("fall", [1, 3, 100])
def test_a_fall_is_reported_and_no_longer_fails_the_exact_equality(monkeypatch, fall: int) -> None:
    n = max(BASE - fall, 0)
    message = _run(monkeypatch, n)
    assert "verdict: report" in message and f"count or_true_sites: {BASE} -> {n}" in message


@pytest.mark.parametrize("over", [1, 6])
def test_a_count_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, over: int) -> None:
    n = LINE + over
    _ledger_of(monkeypatch, n)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_pipefail_or_true_sites_are_within_their_alarm_line()
    text = str(excinfo.value)
    assert report.NAME in text and f"{n} tracked `|| true` sites is {over} above the alarm line {LINE}" in text
    assert f"value={n}" in text and text.count("verdict: fail") == 1 and "per-entry rationale" in text


def test_an_untracked_or_true_pipe_reports_below_the_line_with_the_entry_to_add_and_fails_above_it(monkeypatch, tmp_path: Path) -> None:
    """The pipe line 9 counts: a new `|| true` early-exit pipe with no ledger entry is a report item, never a failure below the line."""
    script = tmp_path / "scripts" / "n.sh"
    script.parent.mkdir()
    script.write_text("set -euo pipefail\nout=$(cmd | head -1 || true)\n", encoding="utf-8")
    monkeypatch.setattr(lint, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(lint, "_tracked_shell_scripts", lambda: [script])
    monkeypatch.setattr(lint, "_resolve_content_keyed_sites", lambda sites: ({}, []))
    assert [u.split("  ")[0] for u in lint._untracked_or_true_pipes()] == ["scripts/n.sh:2"]
    monkeypatch.setattr(lint, "_stale_or_true_sites", lambda: [])
    monkeypatch.setattr(lint, "_PIPEFAIL_OR_TRUE_SITES", frozenset((f"scripts/s{i}.sh", ("a",)) for i in range(BASE)))
    with pytest.warns(UserWarning) as caught:
        lint.test_pipefail_or_true_sites_are_within_their_alarm_line()
    message = str(caught[0].message)
    assert f"value={BASE + 1} " in message and "verdict: report" in message
    assert "untracked `|| true` pipe scripts/n.sh:2" in message and "add a _PIPEFAIL_OR_TRUE_SITES entry" in message
    monkeypatch.setattr(lint, "_PIPEFAIL_OR_TRUE_SITES", frozenset((f"scripts/s{i}.sh", ("a",)) for i in range(LINE)))
    with pytest.raises(pytest.fail.Exception, match=f"{LINE + 1} tracked `\\|\\| true` sites is 1 above the alarm line {LINE}"):
        lint.test_pipefail_or_true_sites_are_within_their_alarm_line()


def test_an_if_condition_neutralised_by_or_true_still_fails() -> None:
    hits = lint._if_condition_or_true_bug_hits(["if cmd | head -1 || true; then\n", "  :\n", "fi\n"])
    assert hits, "the always-true condition is a defect at any count"


def test_a_stale_or_true_entry_is_reported_below_the_line_and_never_fails(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "x.sh").write_text("echo hi\n", encoding="utf-8")
    monkeypatch.setattr(lint, "_resolve_content_keyed_sites", lambda sites: ({"scripts/x.sh": {3: ("a",)}}, ["scripts/y.sh: anchor 'b' is STALE"]))
    monkeypatch.setattr(lint, "REPO_ROOT", tmp_path)
    stale = lint._stale_or_true_sites()
    assert stale[0] == "stale entry: scripts/y.sh: anchor 'b' is STALE"
    assert stale[1] == "stale entry scripts/x.sh:3: no `|| true`-guarded early-exit-consumer pipe detected there"
    with pytest.warns(UserWarning) as caught:
        report.settle(4, 4, stale)
    assert "verdict: report" in str(caught[0].message) and "stale entry: scripts/y.sh" in str(caught[0].message)


def test_the_live_sweep_and_the_ledger_liveness_tests_still_pass() -> None:
    lint.test_no_pipefail_script_pipes_into_an_early_exit_consumer()
    lint.test_no_if_condition_neutralizes_its_own_pipe_with_or_true()


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(report.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_pipefail_or_true_sites_are_within_their_alarm_line()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{report.NAME} value=" in summary.read_text()
