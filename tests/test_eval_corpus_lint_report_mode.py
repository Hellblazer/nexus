# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-2jomg.1, nexus-7zup9; conexus/evals
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the eval corpus lint's two population counts are report mode, lines 55 and 197 (raised from 52 and 186 for the three RDR-fact cases o35, o36 and o37, Sam 2026-12-10, RDR facts from T2; before that, from 49 and 181 for the three rdr-track cases p17, n07 and o34, nexus-c3y18.15.2; before that from 45 and 175 for the tutorial cases, nexus-c3y18.10).

The corpus holds 53 prompt files and 195 grader files (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 20; the lines 52 and 186 were T2 ``nexus/sam-ruling-eval-corpus-lines-52-186-2026-12-06``; 55 and 197 follow the same two-above-today rule for o35 to o37, and Sam ratified them on 2026-12-12 with a standing rule: a commit that adds evals he approved may raise both lines to the new counts plus 2 in the same commit, citing T2 ``nexus/sam-ruling-eval-corpus-lines-standing-rule-2026-12-12``). Each
lint test runs here against a fixture population: the line itself reports and passes, line+1 fails naming the check and the line, a
fall reports. The frontmatter, bound and scaffold tests of the lint stay failing.
"""
from __future__ import annotations

import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_eval_corpus_lint as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.PROMPTS_HISTORY_ENV, lint.GRADERS_HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(params=["prompts", "graders"])
def counted(request, monkeypatch):
    """(run, name, baseline, line, set_live) for each of the two counts."""
    if request.param == "prompts":
        return (lint.test_eval_corpus_prompt_count_is_within_its_alarm_line, lint.PROMPTS_NAME, lint.PROMPTS_BASELINE,
                lint.PROMPTS_ALARM_LINE, lambda n: monkeypatch.setattr(lint, "_population", lambda: (n, 100)))
    return (lint.test_eval_corpus_grader_count_is_within_its_alarm_line, lint.GRADERS_NAME, lint.GRADERS_BASELINE,
            lint.GRADERS_ALARM_LINE, lambda n: monkeypatch.setattr(lint, "_population", lambda: (10, n)))


def test_the_live_corpus_is_under_the_lines_of_55_and_197() -> None:
    assert (lint.PROMPTS_BASELINE, lint.GRADERS_BASELINE) == (53, 195)
    assert (lint.PROMPTS_ALARM_LINE, lint.GRADERS_ALARM_LINE) == (55, 197)
    prompts, graders = lint._population()
    assert prompts <= 55 and graders <= 197 and lint._frontmatter_files()  # within the lines; the scan walked files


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


@pytest.mark.parametrize("fall", [1, 10])
def test_a_fall_is_reported_not_failed(counted, fall: int) -> None:
    run, name, baseline, line, set_live = counted
    set_live(baseline - fall)
    with pytest.warns(UserWarning) as caught:
        run()
    assert "verdict: report" in str(caught[0].message) and f"count {name}: {baseline} -> {baseline - fall}" in str(caught[0].message)


@pytest.mark.parametrize("over", [1, 6])
def test_a_count_above_its_line_fails_naming_the_check_and_the_line(counted, over: int) -> None:
    run, name, baseline, line, set_live = counted
    set_live(line + over)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        run()
    text = str(excinfo.value)
    assert name in text and f"is {over} above the alarm line {line}" in text and f"value={line + over}" in text
    assert text.count("verdict: fail") == 1


def test_the_two_counts_are_judged_apart(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_population", lambda: (56, 100))
    with pytest.raises(pytest.fail.Exception, match="56 eval prompt files is 1 above the alarm line 55"):
        lint.test_eval_corpus_prompt_count_is_within_its_alarm_line()
    with pytest.warns(UserWarning):
        lint.test_eval_corpus_grader_count_is_within_its_alarm_line()


def test_a_corpus_that_found_nothing_is_a_failure_not_a_pass(monkeypatch) -> None:
    monkeypatch.setattr(lint, "_population", lambda: (0, 0))
    with pytest.raises(AssertionError, match="vacuous"):
        lint.test_eval_corpus_prompt_count_is_within_its_alarm_line()


def test_a_run_appends_each_line_to_the_job_summary_and_its_own_history(tmp_path, monkeypatch) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.PROMPTS_HISTORY_ENV, str(tmp_path / "prompts.json"))
    monkeypatch.setenv(lint.GRADERS_HISTORY_ENV, str(tmp_path / "graders.json"))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_eval_corpus_prompt_count_is_within_its_alarm_line()
        lint.test_eval_corpus_grader_count_is_within_its_alarm_line()
    assert [r["label"] for r in json.loads((tmp_path / "prompts.json").read_text())] == ["abc123"]
    assert [r["label"] for r in json.loads((tmp_path / "graders.json").read_text())] == ["abc123"]
    assert f"{lint.PROMPTS_NAME} value=" in summary.read_text() and f"{lint.GRADERS_NAME} value=" in summary.read_text()
