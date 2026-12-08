# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-2jomg.1, nexus-146xx.18, RDR-186; src/nexus
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the NO-SQLITE ratchet's PG ``ALTER TABLE`` count is report mode, line 8.

The named PG sites hold 6 mentions in 4 files (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 16). The ratchet's
own test runs here against a fixture scan: 7 and 8 report and pass, 9 fails naming the check and the line, a fall reports, a file with
no entry reports below the line. The SQLite side is Sam's hot rule and stays failing at zero: inline SQLite DDL, an epsilon-allow
token and a non-empty ``SQLITE_CONNECT_ALLOWLIST`` fail whatever the PG count says.
"""
from __future__ import annotations

import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_no_new_sqlite as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _scan_of_total(monkeypatch, total: int) -> dict[str, int]:
    """The scan replaced by the ledger's counts trimmed from the last file back, or padded in the first, to exactly *total* mentions."""
    live = dict(lint.PG_ALTER_TABLE_ALLOWLIST)
    excess = sum(live.values()) - total
    for f in sorted(live, reverse=True):
        drop = min(max(excess, 0), live[f])
        live[f] -= drop
        excess -= drop
    live[sorted(live)[0]] += max(0, -excess)
    live = {f: n for f, n in live.items() if n}
    assert sum(live.values()) == total
    monkeypatch.setattr(lint, "_count_matches", lambda pattern: dict(live))
    return live


def _run(monkeypatch, total: int) -> str:
    _scan_of_total(monkeypatch, total)
    with pytest.warns(UserWarning) as caught:
        lint.test_alter_table_count_is_within_its_alarm_line()
    return str(caught[0].message)


def test_the_live_tree_is_within_the_line_of_8() -> None:
    ledger = dict(lint.PG_ALTER_TABLE_ALLOWLIST)
    assert lint.PG_ALTER_TABLE_ALARM_LINE == 8 and sum(ledger.values()) <= 8
    lint.test_scanner_is_nonvacuous()  # the scan walked the tree and its regexes bite; a fall to zero is a count move
    live = lint._count_matches(lint._ALTER_RE)
    assert sum(live.values()) <= lint.PG_ALTER_TABLE_ALARM_LINE
    out = lint._assess(live, ledger)
    assert out.verdict in (rm.OK, rm.REPORT) and out.line.endswith("alarm_line=8 verdict: " + out.verdict)


@pytest.mark.parametrize("above", [1, 2])
def test_a_total_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, above: int) -> None:
    base = sum(lint.PG_ALTER_TABLE_ALLOWLIST.values())
    total = min(base + above, 8)
    message = _run(monkeypatch, total)
    assert rm.parse_report_line(message.splitlines()[0]) == {
        "name": lint.NAME, "value": total, "baseline": base, "alarm_line": 8, "verdict": "report" if total > base else "ok"}
    assert "  file " in message


@pytest.mark.parametrize("fall", [1, 3, 100])
def test_a_fall_is_reported_not_failed(monkeypatch, fall: int) -> None:
    message = _run(monkeypatch, max(sum(lint.PG_ALTER_TABLE_ALLOWLIST.values()) - fall, 0))
    assert "verdict: report" in message and "  file " in message


@pytest.mark.parametrize("total", [9, 14])
def test_a_total_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, total: int) -> None:
    _scan_of_total(monkeypatch, total)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_alter_table_count_is_within_its_alarm_line()
    text = str(excinfo.value)
    assert lint.NAME in text and f"{total} ALTER TABLE mentions is {total - 8} above the alarm line 8" in text
    assert f"value={total}" in text and text.count("verdict: fail") == 1 and "NO SQLite" in text


def test_a_file_with_no_entry_still_fails_while_the_total_reports(monkeypatch) -> None:
    """Kept failing by Sam's ruling: ALTER TABLE in an unlisted file fails below the line; the total still reports."""
    monkeypatch.setattr(lint, "_count_matches", lambda pattern: {**lint.PG_ALTER_TABLE_ALLOWLIST, "src/nexus/new_prose.py": 1})
    with pytest.raises(AssertionError, match=r"no named allowlist entry: \['src/nexus/new_prose.py: 1'\]"):
        lint.test_alter_table_only_in_named_files()
    with pytest.warns(UserWarning) as caught:
        lint.test_alter_table_count_is_within_its_alarm_line()
    message = str(caught[0].message)
    assert "verdict: report" in message and "file src/nexus/new_prose.py: 0 -> 1 (no entry: PG prose needs a named reason; SQLite is forbidden)" in message
    monkeypatch.setattr(lint, "_count_matches", lambda pattern: {**lint.PG_ALTER_TABLE_ALLOWLIST, next(iter(lint.PG_ALTER_TABLE_ALLOWLIST)): 5})
    lint.test_alter_table_only_in_named_files()  # growth inside a listed file is a report item, not this guard's


def test_the_sqlite_side_still_fails_at_zero(monkeypatch) -> None:
    """Sam's hot rule: none of this is report mode. Inline SQLite DDL and an epsilon token fail at any PG count."""
    monkeypatch.setattr(lint, "_count_matches", lambda pattern: {"src/nexus/x.py": 1})
    with pytest.raises(AssertionError, match="HARD FAILURE"):
        lint.test_zero_inline_sqlite_ddl()
    with pytest.raises(AssertionError, match="escape token|epsilon-allow"):
        lint.test_zero_epsilon_allow_tokens()


def test_the_sqlite_connect_allowlist_is_empty_and_the_live_zero_tests_pass() -> None:
    from nexus.storage_boundary_lint import SQLITE_CONNECT_ALLOWLIST  # noqa: PLC0415

    assert SQLITE_CONNECT_ALLOWLIST == {}, "the SQLite allowlist stays empty (hot rule); this is not a count to move"
    lint.test_zero_inline_sqlite_ddl()
    lint.test_zero_epsilon_allow_tokens()
    lint.test_no_unallowlisted_sqlite_connect_anywhere()
    lint.test_scanner_is_nonvacuous()


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_alter_table_count_is_within_its_alarm_line()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{lint.NAME} value=" in summary.read_text()
