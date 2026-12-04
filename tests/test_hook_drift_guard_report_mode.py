# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-2jomg.1, RDR-095; src/nexus/hook_registry.py,src/nexus/aspect_worker.py,src/nexus/mcp/core.py
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the hook drift guard's fire-site count is report mode, line 10.

The ingest modules call ``fire_document`` 8 times in 6 files (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 15).
The lint's own test runs here against a fixture count: 9 and 10 report and pass, 11 fails naming the check and the line, a dropped
fire site reports. The other drift guards stay failing.
"""
from __future__ import annotations

import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_hook_drift_guard as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _of_total(monkeypatch, total: int) -> dict[str, int]:
    """The fire-site pins with the last files' counts trimmed, or the first's raised, to exactly *total* calls."""
    live = dict(lint.DOCUMENT_HOOK_FIRE_SITES)
    excess = sum(live.values()) - total
    for f in sorted(live, reverse=True):
        drop = min(max(excess, 0), live[f])
        live[f] -= drop
        excess -= drop
    live[sorted(live)[0]] += max(0, -excess)
    assert sum(live.values()) == total
    by_order = {rel: live[rel] for rel in lint.DOCUMENT_HOOK_FIRE_SITES}
    calls = iter(by_order.values())
    monkeypatch.setattr(lint, "_count_method_calls", lambda tree, name: next(calls))
    return by_order


def _run(monkeypatch, total: int) -> str:
    _of_total(monkeypatch, total)
    with pytest.warns(UserWarning) as caught:
        lint.test_every_cli_ingest_site_fires_document_hook()
    return str(caught[0].message)


def test_the_committed_pins_are_under_the_line_of_10() -> None:
    pins = dict(lint.DOCUMENT_HOOK_FIRE_SITES)
    assert lint.ALARM_LINE == 10 and sum(pins.values()) <= 10 and all((lint.PROJECT_ROOT / rel).is_file() for rel in pins)
    out = lint._assess(dict(pins), pins)
    assert out.verdict == rm.OK and out.notes == () and out.line.endswith("alarm_line=10 verdict: ok")


@pytest.mark.parametrize("above", [1, 2])
def test_a_total_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, above: int) -> None:
    base = sum(lint.DOCUMENT_HOOK_FIRE_SITES.values())
    total = min(base + above, 10)
    message = _run(monkeypatch, total)
    assert rm.parse_report_line(message.splitlines()[0]) == {
        "name": lint.NAME, "value": total, "baseline": base, "alarm_line": 10, "verdict": "report" if total > base else "ok"}
    assert "  file " in message


@pytest.mark.parametrize("fall", [1, 4, 100])
def test_a_dropped_fire_site_is_reported_not_failed(monkeypatch, fall: int) -> None:
    message = _run(monkeypatch, max(sum(lint.DOCUMENT_HOOK_FIRE_SITES.values()) - fall, 1))  # zero is a vacuous scan, which fails
    assert "verdict: report" in message and "  file " in message


@pytest.mark.parametrize("total", [11, 15])
def test_a_total_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, total: int) -> None:
    _of_total(monkeypatch, total)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_every_cli_ingest_site_fires_document_hook()
    text = str(excinfo.value)
    assert lint.NAME in text and f"{total} fire_document calls is {total - 10} above the alarm line 10" in text
    assert f"value={total}" in text and text.count("verdict: fail") == 1 and "DOCUMENT_HOOK_FIRE_SITES" in text


def test_a_scan_that_found_no_fire_document_call_is_a_failure_not_a_pass(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_count_method_calls", lambda tree, name: 0)
    with pytest.raises(AssertionError, match="vacuous"):
        lint.test_every_cli_ingest_site_fires_document_hook()


def test_the_other_drift_guards_still_run_and_pass() -> None:
    lint.test_batch_hooks_not_called_outside_allowed_files()
    lint.test_every_cli_ingest_site_fires_both_chains()
    lint.test_mcp_store_put_calls_document_hook_synchronously()


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_every_cli_ingest_site_fires_document_hook()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{lint.NAME} value=" in summary.read_text()
