# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-2jomg.1, nexus-xm0cp; tests/test_release_artifact_log_event_rot.py
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the release-artifact log-event rot check's two table counts are report mode, lines 3 and 3.

The false-candidate allowlist and the dead-exclusion-filter table hold one entry each (T2
``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 14). Each lint test runs here against a fixture table: 2 and 3 entries
report and pass, 4 fails naming the check and the line, a fall reports, a stale entry reports. A dead log-event literal in a
positive-assertion grep still fails whatever a table says, and an entry with no reason fails.
"""
from __future__ import annotations

import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_release_artifact_log_event_rot as lint

pytestmark = pytest.mark.lint

ALLOWLIST = (lint.test_false_candidate_allowlist_is_within_its_alarm_line, lint.NAME, "_FALSE_CANDIDATE_ALLOWLIST", lint._ALLOWLIST_BASELINE,
             lint.ALLOWLIST_ALARM_LINE)
DEAD = (lint.test_dead_exclusion_filters_are_within_their_alarm_line, lint.DEAD_NAME, "_DEAD_EXCLUSION_FILTERS",
        lint._DEAD_EXCLUSION_FILTERS_BASELINE, lint.DEAD_FILTERS_ALARM_LINE)
KEYS = {lint.NAME: "allowlist", lint.DEAD_NAME: "dead_filters"}


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.ALLOWLIST_HISTORY_ENV, lint.DEAD_HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(params=["allowlist", "dead"])
def table(request, monkeypatch):
    """(run, name, baseline, line, set_live) for each of the two tables; the stale-entry probe is off so only the count moves."""
    run, name, attr, baseline, line = ALLOWLIST if request.param == "allowlist" else DEAD
    monkeypatch.setattr(lint, "_stale_entries", lambda *a, **k: [])

    def set_live(n: int) -> None:
        monkeypatch.setattr(lint, attr, {(f"scripts/x{i}.sh", f"tok_{i}"): "a reason" for i in range(n)})
    return run, name, baseline, line, set_live


def test_the_committed_tables_are_under_their_lines_of_3() -> None:
    assert (lint.ALLOWLIST_ALARM_LINE, lint.DEAD_FILTERS_ALARM_LINE) == (3, 3)
    assert lint._ALLOWLIST_BASELINE <= 3 and lint._DEAD_EXCLUSION_FILTERS_BASELINE <= 3
    assert len(lint._FALSE_CANDIDATE_ALLOWLIST) <= 3 and len(lint._DEAD_EXCLUSION_FILTERS) <= 3 and lint._sh_files()
    for name, entries, baseline, line in ((lint.NAME, lint._FALSE_CANDIDATE_ALLOWLIST, lint._ALLOWLIST_BASELINE, 3),
                                          (lint.DEAD_NAME, lint._DEAD_EXCLUSION_FILTERS, lint._DEAD_EXCLUSION_FILTERS_BASELINE, 3)):
        out = lint._assess(name, KEYS[name], len(entries), baseline, line, [])
        assert out.verdict in (rm.OK, rm.REPORT) and out.line.endswith("alarm_line=3 verdict: " + out.verdict)  # a move is a report item


def test_a_count_above_the_baseline_up_to_its_line_reports_and_passes(table) -> None:
    run, name, baseline, line, set_live = table
    for n in range(baseline + 1, line + 1):
        set_live(n)
        with pytest.warns(UserWarning) as caught:
            run()
        message = str(caught[0].message)
        assert rm.parse_report_line(message.splitlines()[0]) == {
            "name": name, "value": n, "baseline": baseline, "alarm_line": line, "verdict": "report"}
        assert f"table {KEYS[name]}: {baseline} -> {n}" in message


@pytest.mark.parametrize("n", [0])
def test_a_fall_is_reported_and_no_longer_fails_the_exact_equality(table, n: int) -> None:
    run, name, baseline, line, set_live = table
    set_live(n)
    with pytest.warns(UserWarning) as caught:
        run()
    assert "verdict: report" in str(caught[0].message) and f"table {KEYS[name]}: {baseline} -> {n}" in str(caught[0].message)


@pytest.mark.parametrize("over", [1, 3])
def test_a_count_above_its_line_fails_naming_the_check_and_the_line(table, over: int) -> None:
    run, name, baseline, line, set_live = table
    set_live(line + over)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        run()
    text = str(excinfo.value)
    assert name in text and f"is {over} above the alarm line {line}" in text and f"value={line + over}" in text
    assert text.count("verdict: fail") == 1


def test_a_stale_entry_is_reported_below_the_line_and_never_fails(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_FALSE_CANDIDATE_ALLOWLIST", {("scripts/gone_long_ago.sh", "some_token"): "a reason"})
    with pytest.warns(UserWarning) as caught:
        lint.test_false_candidate_allowlist_is_within_its_alarm_line()
    message = str(caught[0].message)
    assert "verdict: report" in message and "stale entry allowlist (scripts/gone_long_ago.sh, some_token): the file no longer exists" in message


def test_the_two_tables_are_judged_apart(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_stale_entries", lambda *a, **k: [])
    monkeypatch.setattr(lint, "_DEAD_EXCLUSION_FILTERS", {(f"scripts/x{i}.sh", f"tok_{i}"): "r" for i in range(4)})
    with pytest.raises(pytest.fail.Exception, match="4 dead_filters entries is 1 above the alarm line 3"):
        lint.test_dead_exclusion_filters_are_within_their_alarm_line()
    with pytest.warns(UserWarning):
        lint.test_false_candidate_allowlist_is_within_its_alarm_line()


def test_an_entry_with_no_reason_still_fails(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_FALSE_CANDIDATE_ALLOWLIST", {("scripts/x.sh", "tok_a"): "  "})
    with pytest.raises(AssertionError, match="has no reason"):
        lint.test_false_candidate_allowlist_is_within_its_alarm_line()


def test_a_dead_literal_in_a_positive_assertion_is_a_hit_even_when_a_dead_filter_names_it(tmp_path, monkeypatch) -> None:
    """The dead-filter table excuses only a grep -v noise filter: the same token in ``grep -q`` is not covered by an entry for it."""
    script = tmp_path / "gate.sh"
    script.write_text('nx do | grep -q "totally_dead_event_xyz"\n')
    monkeypatch.setattr(lint, "REPO_ROOT", tmp_path)
    cand = lint._extract_candidates(script)
    assert cand and not any(c.is_exclusion for c in cand)
    monkeypatch.setattr(lint, "_DEAD_EXCLUSION_FILTERS", {(c.file, c.token): "r" for c in cand})
    monkeypatch.setattr(lint, "_all_candidates", lambda: cand)
    monkeypatch.setattr(lint, "_has_producer", lambda token: False)
    with pytest.raises(AssertionError, match="totally_dead_event_xyz"):
        lint.test_no_release_artifact_greps_a_dead_log_event()


def test_the_stale_probe_reports_a_dead_filter_entry_that_became_a_positive_assertion(tmp_path, monkeypatch) -> None:
    script = tmp_path / "gate.sh"
    script.write_text('nx do | grep -q "some_event_name"\n')
    monkeypatch.setattr(lint, "REPO_ROOT", tmp_path)
    stale = lint._stale_entries("dead_filters", {("gate.sh", "some_event_name"): "r"}, exclusion_only=True)
    assert stale and "now in a positive-assertion grep" in stale[0]


def test_a_run_appends_each_line_to_the_job_summary_and_its_own_history(tmp_path, monkeypatch) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.ALLOWLIST_HISTORY_ENV, str(tmp_path / "allowlist.json"))
    monkeypatch.setenv(lint.DEAD_HISTORY_ENV, str(tmp_path / "dead.json"))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_false_candidate_allowlist_is_within_its_alarm_line()
        lint.test_dead_exclusion_filters_are_within_their_alarm_line()
    assert [r["label"] for r in json.loads((tmp_path / "allowlist.json").read_text())] == ["abc123"]
    assert [r["label"] for r in json.loads((tmp_path / "dead.json").read_text())] == ["abc123"]
    assert f"{lint.NAME} value=" in summary.read_text() and f"{lint.DEAD_NAME} value=" in summary.read_text()
