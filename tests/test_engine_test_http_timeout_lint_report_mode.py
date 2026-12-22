# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-2jomg.1, nexus-9meyc; service/src/test/java
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the engine-test HTTP timeout lint's two counts are report mode, lines 44 and 119.

Bare clients (41 today) fail only above 44 and timeout-less requests (115 today) only above 119 (T2
``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 7). Each lint test runs here against a fixture count: the line
itself reports and passes, line+1 fails naming the check and the line, a fall reports and no longer fails as slack. The helper
and the surefire backstop tests stay failing.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_engine_test_http_timeout_lint as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.BARE_HISTORY_ENV, lint.TIMEOUTLESS_HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(params=["bare", "requests"])
def counted(request, monkeypatch):
    """(run, name, baseline, line, set_live) for each of the two counts."""
    if request.param == "bare":
        return (lint.test_bare_http_clients_are_within_their_alarm_line, lint.BARE_NAME, lint.BARE_CLIENTS_BASELINE,
                lint.BARE_CLIENTS_ALARM_LINE, lambda n: monkeypatch.setattr(lint, "_counts", lambda: (n, 0, {"x.java": n})))
    return (lint.test_timeoutless_requests_are_within_their_alarm_line, lint.TIMEOUTLESS_NAME, lint.TIMEOUTLESS_BASELINE,
            lint.TIMEOUTLESS_ALARM_LINE, lambda n: monkeypatch.setattr(lint, "_counts", lambda: (0, n, {})))


def test_the_lines_are_sams_and_the_live_tree_sits_under_them() -> None:
    assert (lint.BARE_CLIENTS_ALARM_LINE, lint.TIMEOUTLESS_ALARM_LINE) == (44, 119)
    assert lint.BARE_CLIENTS_BASELINE <= 44 and lint.TIMEOUTLESS_BASELINE <= 119
    bare, timeoutless, _ = lint._counts()
    assert bare <= lint.BARE_CLIENTS_ALARM_LINE and timeoutless <= lint.TIMEOUTLESS_ALARM_LINE and lint._java_files()  # within the lines; the scan walked files


@pytest.mark.parametrize(
    ("java_source", "timeoutless"),
    [
        pytest.param("var request = HttpRequest.newBuilder(uri).build(); request.timeout();", 1, id="getter"),
        pytest.param("var request = HttpRequest.newBuilder(uri).build(); request.timeout( \n );", 1, id="spaced-getter"),
        pytest.param(
            "var request = HttpRequest.newBuilder(uri).build(); request.timeout(/* existing deadline */);",
            1,
            id="block-comment-getter",
        ),
        pytest.param(
            "var request = HttpRequest.newBuilder(uri).build(); request.timeout(// existing deadline\n);",
            1,
            id="line-comment-getter",
        ),
        pytest.param("HttpRequest.newBuilder(uri).timeout(Duration.ofSeconds(1)).build();", 0, id="setter"),
        pytest.param("HttpRequest.newBuilder(uri).timeout (\n duration).build();", 0, id="spaced-setter"),
        pytest.param(
            "HttpRequest.newBuilder(uri).timeout(/* Duration (ms) */ // request deadline\n duration).build();",
            0,
            id="commented-setter",
        ),
    ],
)
def test_only_timeout_setters_count_as_configured_deadlines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, java_source: str, timeoutless: int,
) -> None:
    """nexus-qvgjh: reading a deadline cannot cover a timeout-less builder."""
    (tmp_path / "Example.java").write_text(java_source, encoding="utf-8")
    monkeypatch.setattr(lint, "_TEST_TREE", tmp_path)
    assert lint._counts() == (0, timeoutless, {})


def test_a_count_at_its_baseline_is_ok(counted) -> None:
    run, name, baseline, line, set_live = counted
    set_live(baseline)
    with pytest.warns(UserWarning) as caught:
        run()
    assert rm.parse_report_line(str(caught[0].message)) == {
        "name": name, "value": baseline, "baseline": baseline, "alarm_line": line, "verdict": "ok"}


def test_a_count_above_the_baseline_up_to_its_line_reports_and_passes(counted) -> None:
    run, name, baseline, line, set_live = counted
    for n in range(baseline + 1, line + 1):
        set_live(n)
        with pytest.warns(UserWarning) as caught:
            run()
        message = str(caught[0].message)
        assert rm.parse_report_line(message.splitlines()[0]) == {
            "name": name, "value": n, "baseline": baseline, "alarm_line": line, "verdict": "report"}
        assert f"count {name}: {baseline} -> {n}" in message


@pytest.mark.parametrize("fall", [1, 6, 20])
def test_a_fall_is_reported_and_is_no_longer_a_slack_failure(counted, fall: int) -> None:
    """The old test_the_ceilings_are_not_slack failed a fall of more than 5 (bare) or 10 (requests); a fall is a report item."""
    run, name, baseline, line, set_live = counted
    set_live(baseline - fall)
    with pytest.warns(UserWarning) as caught:
        run()
    message = str(caught[0].message)
    assert "verdict: report" in message and f"count {name}: {baseline} -> {baseline - fall}" in message


@pytest.mark.parametrize("over", [1, 4])
def test_a_count_above_its_line_fails_naming_the_check_and_the_line(counted, over: int) -> None:
    run, name, baseline, line, set_live = counted
    set_live(line + over)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        run()
    text = str(excinfo.value)
    assert name in text and f"is {over} above the alarm line {line}" in text
    assert f"value={line + over}" in text and text.count("verdict: fail") == 1 and "TestHttp" in text


def test_the_two_counts_are_judged_apart(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_counts", lambda: (45, 100, {"x.java": 45}))
    with pytest.raises(pytest.fail.Exception, match="45 bare HttpClient.newHttpClient\\(\\) sites is 1 above the alarm line 44"):
        lint.test_bare_http_clients_are_within_their_alarm_line()
    with pytest.warns(UserWarning):
        lint.test_timeoutless_requests_are_within_their_alarm_line()


def test_a_scan_of_no_engine_test_file_is_a_failure_not_a_pass(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_counts", lambda: (0, 0, {}))
    monkeypatch.setattr(lint, "_java_files", lambda: [])
    with pytest.raises(AssertionError, match="vacuous"):
        lint.test_bare_http_clients_are_within_their_alarm_line()


def test_the_helper_and_the_backstop_tests_still_run_and_pass() -> None:
    lint.test_the_helper_exists_and_sets_both_timeouts()
    lint.test_the_surefire_backstop_is_wired()


def test_a_run_appends_each_line_to_the_job_summary_and_its_own_history(tmp_path, monkeypatch) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.BARE_HISTORY_ENV, str(tmp_path / "bare.json"))
    monkeypatch.setenv(lint.TIMEOUTLESS_HISTORY_ENV, str(tmp_path / "requests.json"))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_bare_http_clients_are_within_their_alarm_line()
        lint.test_timeoutless_requests_are_within_their_alarm_line()
    assert [r["label"] for r in json.loads((tmp_path / "bare.json").read_text())] == ["abc123"]
    assert [r["label"] for r in json.loads((tmp_path / "requests.json").read_text())] == ["abc123"]
    assert f"{lint.BARE_NAME} value=" in summary.read_text() and f"{lint.TIMEOUTLESS_NAME} value=" in summary.read_text()
