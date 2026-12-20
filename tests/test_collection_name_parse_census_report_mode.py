# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-2jomg.1, RDR-258; tests/test_collection_name_parse_census.py,tests/test_rdr229_p22_census.py
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the collection-name parse census is a report-mode check with one alarm line.

Sam's ruling, 2026-12-04: the census fails only above the pin plus 5 classed parse sites (203 at the pin of 198; 202 at the pin of 197 since nexus-p2m1x.39, T2 ``nexus/sam-ruling-rdr229-p4g-gap1-scope-2026-12-13``; it was 217, 212 plus its
largest rise since the scan was redefined, before P4.3's non-mint cleanup); every change below it, up or down against ``PARSE_SITE_PIN``, is reported and passes. The first half
of this file drives the verdict (``tests/_collection_name_census_report.py``) with fixture counts; the second half runs
the census's own test with a fixture live scan of exactly 196, 198, 202 and 203 sites, so the wiring is what is proved,
not only the arithmetic: 198 reports and passes, 202 reports and passes, 203 fails naming the check and the line. The verdict
tests of the first half use their own fixture pin and line (212 and 217), which are not the committed ones.
"""
from __future__ import annotations

import dataclasses
import json
from collections import Counter

import pytest
import structlog.testing

from tests import _collection_name_census_cross as cross
from tests import _collection_name_census_ledger as ledger_mod
from tests import _collection_name_census_report as report
from tests import _collection_name_census_scan as scan
from tests import _report_mode as rm
from tests import _report_mode_plugin as plugin
from tests import test_collection_name_census_cross_roots as cross_roots
from tests import test_collection_name_parse_census as census
from tests import test_parse_conformant_collection_name_caller_census as caller_census

pytestmark = pytest.mark.lint

PIN, ALARM = 212, 217  # fixture numbers for the verdict arithmetic, not the committed pin and line


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    """A run of the census's own test under CI must not append these fixture counts to the real job summary or history."""
    for name in (report.SUMMARY_ENV, report.HISTORY_ENV, report.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _assess(total: int, **extra):
    return report.assess(live_total=total, pin=PIN, alarm_line=ALARM, **extra)


# ── the verdict ────────────────────────────────────────────────────────────


def test_the_count_at_the_pin_is_ok_and_prints_the_report_line() -> None:
    out = _assess(212)
    assert out.verdict == rm.OK and not out.failed and out.notes == ()
    assert out.line == (
        "collection_name_parse_census value=212 baseline=212 vs_baseline=+0 delta=n/a "
        "trend(10)=n/a (no earlier run recorded) alarm_line=217 verdict: ok"
    )
    assert rm.parse_report_line(out.line) == {
        "name": "collection_name_parse_census", "value": 212, "baseline": 212, "alarm_line": 217, "verdict": "ok",
    }


@pytest.mark.parametrize("total", [213, 214, 217])
def test_a_count_above_the_pin_up_to_the_line_reports_and_passes(total: int) -> None:
    out = _assess(total)
    assert out.verdict == rm.REPORT and not out.failed
    assert f"value={total} baseline=212 vs_baseline=+{total - 212}" in out.line and out.line.endswith("alarm_line=217 verdict: report")
    assert out.notes == (f"total: 212 -> {total}",)


@pytest.mark.parametrize("total", [211, 200, 1])
def test_a_fall_below_the_pin_is_reported_not_failed(total: int) -> None:
    out = _assess(total)
    assert out.verdict == rm.REPORT and not out.failed
    assert f"value={total} baseline=212 vs_baseline={total - 212}" in out.line
    assert out.notes == (f"total: 212 -> {total}",)


@pytest.mark.parametrize("total", [218, 219, 300])
def test_a_count_above_the_line_fails_naming_the_check_and_the_line(total: int) -> None:
    out = _assess(total)
    assert out.verdict == rm.FAIL and out.failed
    text = out.failure()
    assert "collection_name_parse_census" in text
    assert f"{total} classed collection-name parse sites is {total - ALARM} above the alarm line 217" in text
    assert f"baseline 212, +{total - 212}" in text and out.line in text and out.line.endswith("verdict: fail")


def test_a_move_between_classes_with_the_total_unchanged_is_reported() -> None:
    out = _assess(
        212, live_by_class={"mint": 128, "diagnostic": 44}, class_pin={"mint": 129, "diagnostic": 43},
        live_by_shape={"split": 2}, shape_pin={"split": 2}, live_by_file={"a.py": 1, "b.py": 1}, file_pin={"a.py": 2},
    )
    assert out.verdict == rm.REPORT
    assert out.notes == (
        "class diagnostic: 43 -> 44", "class mint: 129 -> 128", "file a.py: 2 -> 1", "file b.py: 0 -> 1",
    )


def test_unlabelled_stale_and_unresolved_sites_are_listed_and_pass_below_the_line() -> None:
    out = _assess(213, unlabelled=["src/x.py:9 shape=split: UNLABELLED"], stale=["src/y.py:3 shape=in: ledger counts 1, live 0"],
                  anchor_problems=["src/z.py [in] ('a',) -> STALE"])
    assert out.verdict == rm.REPORT and not out.failed
    assert out.notes[1:] == (
        "unlabelled: src/x.py:9 shape=split: UNLABELLED", "stale: src/y.py:3 shape=in: ledger counts 1, live 0",
        "anchor: src/z.py [in] ('a',) -> STALE",
    )
    over = _assess(218, unlabelled=["src/x.py:9 shape=split: UNLABELLED"])
    assert over.failed and "unlabelled: src/x.py:9 shape=split: UNLABELLED" in over.failure()


def test_an_alarm_line_below_the_pin_is_refused() -> None:
    with pytest.raises(ValueError, match="below the pin"):
        report.assess(live_total=212, pin=212, alarm_line=211)
    with pytest.raises(ValueError, match="must be an integer"):
        report.assess(live_total=212, pin=212, alarm_line=True)  # type: ignore[arg-type]


def test_the_committed_pin_and_line_are_sams() -> None:
    # Sam's rule: the line is the pin plus 5. 203 at the pin of 198; 202 at 197 (nexus-p2m1x.39, T2 nexus/sam-ruling-rdr229-p4g-gap1-scope-2026-12-13).
    assert report.ALARM_LINE == 202
    assert report.ALARM_LINE == census.PARSE_SITE_PIN + 5
    assert census.PARSE_SITE_PIN <= report.ALARM_LINE
    assert sum(census.CLASS_PIN.values()) == sum(census.SHAPE_PIN.values()) == census.PARSE_SITE_PIN


# ── the census's own test, with a fixture live scan ────────────────────────


@pytest.fixture(scope="module")
def real_scan():
    return census._live_and_ledger()


@pytest.fixture(scope="module", autouse=True)
def _scan_caches_hold_the_real_ledger() -> None:
    """The scan modules cache what they derive from the ledger, once per process. A test here that patches a fixture ledger
    and is the first census test of its worker would fill those caches from the fixture; every later test would read it."""
    census._live_and_ledger()
    cross.root_hit_exclusions()


def _live_with_total(real: Counter, total: int) -> Counter:
    """The real live scan trimmed or padded with fixture sites to exactly *total* classed sites."""
    live = Counter(real)
    excess = sum(live.values()) - total
    for key in sorted(live, reverse=True):
        if excess <= 0:
            break
        drop = min(excess, live[key])
        live[key] -= drop
        excess -= drop
    for i in range(-excess):
        live[("src/nexus/_census_report_fixture.py", i + 1, "split")] += 1
    assert sum(live.values()) == total
    return +live


def _run_census_test(monkeypatch, real_scan, total: int) -> list[str]:
    live, resolved, problems = real_scan
    monkeypatch.setattr(census, "_live_and_ledger", lambda: (_live_with_total(live, total), resolved, problems))
    with pytest.warns(UserWarning) as caught:
        census.test_the_parse_site_count_is_within_its_alarm_line()
    return [str(w.message) for w in caught]


@pytest.mark.parametrize("total", [196, 198, 202])
def test_the_census_reports_and_passes_up_to_the_line(monkeypatch, real_scan, total: int) -> None:
    (message,) = _run_census_test(monkeypatch, real_scan, total)
    first = message.splitlines()[0]
    assert rm.parse_report_line(first) == {
        "name": "collection_name_parse_census", "value": total, "baseline": census.PARSE_SITE_PIN, "alarm_line": 202,
        "verdict": "report" if total != census.PARSE_SITE_PIN else "ok",
    }
    assert f"total: {census.PARSE_SITE_PIN} -> {total}" in message
    if total > census.PARSE_SITE_PIN:  # the padded fixture sites have no ledger entry
        assert "unlabelled: src/nexus/_census_report_fixture.py:1 shape=split" in message


def test_the_census_fails_above_the_line_naming_the_check_and_the_line(monkeypatch, real_scan) -> None:
    live, resolved, problems = real_scan
    monkeypatch.setattr(census, "_live_and_ledger", lambda: (_live_with_total(live, 203), resolved, problems))
    with pytest.raises(pytest.fail.Exception) as excinfo:
        census.test_the_parse_site_count_is_within_its_alarm_line()
    text = str(excinfo.value)
    assert "collection_name_parse_census" in text and "203 classed collection-name parse sites is 1 above the alarm line 202" in text
    assert "value=203" in text and text.count("verdict: fail") == 1


def test_the_line_is_read_at_run_time_not_copied(monkeypatch, real_scan) -> None:
    pin = census.PARSE_SITE_PIN
    live, resolved, problems = real_scan
    monkeypatch.setattr(report, "ALARM_LINE", pin)
    monkeypatch.setattr(census, "_live_and_ledger", lambda: (_live_with_total(live, pin + 1), resolved, problems))
    with pytest.raises(pytest.fail.Exception, match=f"1 above the alarm line {pin}"):
        census.test_the_parse_site_count_is_within_its_alarm_line()


def test_the_live_tree_is_within_the_line_and_the_run_prints_one_line() -> None:
    with pytest.warns(UserWarning) as caught:
        census.test_the_parse_site_count_is_within_its_alarm_line()
    (message,) = [str(w.message) for w in caught]
    fields = rm.parse_report_line(message.splitlines()[0])
    assert fields is not None and fields["verdict"] in {"ok", "report"}
    assert fields["value"] <= report.ALARM_LINE
    live, resolved, problems = census._live_and_ledger()
    report.check_resolved(resolved, problems, len(census.LEDGER))  # non-vacuity: the scan read the ledger, not nothing
    assert sum(live.values()) == fields["value"] > 0


# ── where the line goes ────────────────────────────────────────────────────


def test_a_run_appends_the_line_to_the_job_summary_and_records_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "hist" / "history.json"
    monkeypatch.setenv(report.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(report.HISTORY_ENV, str(history))
    for sha, total in (("aaa", 212), ("bbb", 214)):
        monkeypatch.setenv(report.LABEL_ENV, sha)
        env = report.environment()
        out = report.assess(live_total=total, pin=PIN, alarm_line=ALARM, previous_runs=env.previous, label=env.label)
        report.publish(out, env)
    assert [(r["label"], r["sites"]) for r in json.loads(history.read_text())] == [("aaa", 212), ("bbb", 214)]
    text = summary.read_text()
    assert text.count("### collection-name parse census") == 2 and "value=214 baseline=212 vs_baseline=+2 delta=+2 trend(10)=+2 over 2 runs" in text
    assert "212, 214" in text and "total: 212 -> 214" in text


def test_an_unwritable_summary_does_not_fail_the_check(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv(report.SUMMARY_ENV, str(tmp_path))  # a directory
    env = report.environment()
    report.publish(report.assess(live_total=212, pin=PIN, alarm_line=ALARM), env)
    assert "parse-census summary not written" in capsys.readouterr().err


def test_without_the_environment_nothing_is_written_and_the_trend_is_unknown() -> None:
    env = report.environment({})
    assert env.history is None and env.summary is None and env.previous == ()
    assert "trend(10)=n/a" in report.assess(live_total=212, pin=PIN, alarm_line=ALARM).line


def test_the_plugin_prints_the_value_line_at_line_start_with_an_annotation_unless_ok() -> None:
    ok = _assess(212).line
    moved = _assess(213)
    formatted = "/repo/tests/test_x.py:730: UserWarning: " + moved.report() + "\n  warnings.warn(outcome.report())\n"
    lines = plugin.report_lines(["something else entirely", formatted, f"/r.py:1: UserWarning: {ok}\n", ""])
    assert lines == [
        moved.line, f"::warning title=collection-name-parse-census::{moved.line}", ok,
    ]
    assert all(rm.parse_report_line(ln) or ln.startswith("::warning") for ln in lines)


def test_the_plugin_is_registered_and_reads_the_controllers_warnings() -> None:
    from tests import conftest  # noqa: PLC0415 - the registry lives in the root conftest

    assert "tests._report_mode_plugin" in conftest.pytest_plugins

    class Rep:
        def __init__(self, message: str) -> None:
            self.message = message

    class Reporter:
        stats = {"warnings": [Rep("/r.py:7: UserWarning: " + _assess(213).report() + "\n  src\n"), Rep("deprecated thing")]}
        written: list[str] = []

        def write_line(self, line: str) -> None:
            self.written.append(line)

    class Config:
        pass

    reporter = Reporter()
    plugin.pytest_terminal_summary(reporter, 0, Config())
    assert reporter.written[0].startswith("collection_name_parse_census value=213") and len(reporter.written) == 2
    worker = Config()
    worker.workerinput = {}
    reporter.written.clear()
    plugin.pytest_terminal_summary(reporter, 0, worker)
    assert reporter.written == []


def test_a_failure_inside_the_plugin_is_logged_and_never_reaches_pytest() -> None:
    class Reporter:
        @property
        def stats(self):
            raise RuntimeError("a plugin bug")

        def write_line(self, line: str) -> None:
            raise AssertionError("nothing to write")

    class Config:
        pass

    with structlog.testing.capture_logs() as logs:
        assert plugin.pytest_terminal_summary(Reporter(), 0, Config()) is None
    assert [(e["event"], e["log_level"]) for e in logs] == [("report_mode_plugin_failed", "error")]


# ── non-vacuity, not an alarm line ─────────────────────────────────────────


def _with_one_stale_anchor(monkeypatch) -> None:
    """A removed site leaves its ledger entry behind: the entry's anchor no longer resolves."""
    entries = list(ledger_mod.LEDGER)
    i = next(n for n, e in enumerate(entries) if e.shape == "fstring_prefix" and e.cls == "mint")
    entries[i] = dataclasses.replace(entries[i], anchor=("no such line, the site was removed",))
    for module in (ledger_mod, census):
        monkeypatch.setattr(module, "LEDGER", entries)


def test_one_removed_site_with_its_ledger_entry_left_behind_reports_and_does_not_fail_any_census_test(monkeypatch) -> None:
    """The case the 13 reds of the window were: a site is removed, so its anchor is stale. All three tests that read the
    resolved ledger pass; the census reports the anchor."""
    _with_one_stale_anchor(monkeypatch)
    resolved, problems = scan.resolve_sites(scan.REPO_ROOT, list(ledger_mod.LEDGER))
    assert len(problems) == 1 and resolved, problems
    cross_roots.test_the_live_exclusions_hold_exactly_the_non_parse_sites_of_the_ledger()
    caller_census.test_every_direct_caller_is_also_a_labelled_site_of_the_widened_census()
    with pytest.warns(UserWarning) as caught:
        census.test_the_parse_site_count_is_within_its_alarm_line()
    message = str(caught[0].message)
    assert "verdict: report" in message and "anchor: " in message and "no such line, the site was removed" in message


def test_a_scan_that_resolves_no_ledger_entry_fails_all_three(monkeypatch) -> None:
    broken = [dataclasses.replace(e, anchor=("gone",)) for e in ledger_mod.LEDGER]
    for module in (ledger_mod, census):
        monkeypatch.setattr(module, "LEDGER", broken)
    for test in (
        cross_roots.test_the_live_exclusions_hold_exactly_the_non_parse_sites_of_the_ledger,
        caller_census.test_every_direct_caller_is_also_a_labelled_site_of_the_widened_census,
        census.test_the_parse_site_count_is_within_its_alarm_line,
    ):
        with pytest.raises(AssertionError, match="non-vacuity: 0 of "):
            test()


def test_more_than_half_the_ledger_unresolved_fails_and_exactly_half_does_not() -> None:
    sites = {i: object() for i in range(5)}
    problems = ["p"] * 5
    report.check_resolved(sites, problems, 10)  # exactly half: a report item
    with pytest.raises(AssertionError, match="non-vacuity: 5 of 10 ledger entries resolved, 6 did not"):
        report.check_resolved(sites, ["p"] * 6, 10)
    with pytest.raises(AssertionError, match="non-vacuity: 0 of 10"):
        report.check_resolved({}, [], 10)


def test_a_commit_that_removes_a_site_and_its_ledger_entry_leaves_the_pins_and_every_census_test_passes(monkeypatch) -> None:
    """The ordinary cleanup: the site is gone from the tree and its entry from the ledger, and the pins are not touched. The
    live count and the ledger's sum are one below the pin: the census reports both, and no census test fails."""
    real_live, _resolved, _problems = census._live_and_ledger()
    entries = list(ledger_mod.LEDGER)
    gone = next(e for e in entries if e.shape == "fstring_prefix" and e.cls == "mint" and e.n == 1)
    kept = [e for e in entries if e is not gone]
    for module in (ledger_mod, census):
        monkeypatch.setattr(module, "LEDGER", kept)
    derived: Counter = Counter()
    for e in kept:
        derived[e.rel] += e.n
    monkeypatch.setattr(census, "COLLECTION_NAME_PARSE_CENSUS", dict(derived))
    live_now, resolved_now, problems_now = census._live_and_ledger()
    key = next(k for k, v in scan.resolve_sites(scan.REPO_ROOT, entries)[0].items() if v is gone)
    live_now[key] -= 1  # the site is gone from the tree too
    monkeypatch.setattr(census, "_live_and_ledger", lambda: (+live_now, resolved_now, problems_now))
    assert sum(real_live.values()) - sum(live_now.values()) == 1 and sum(derived.values()) == census.PARSE_SITE_PIN - 1
    before = (census.PARSE_SITE_PIN, dict(census.CLASS_PIN), dict(census.SHAPE_PIN))
    census.test_ledger_entries_are_well_formed()
    census.test_the_pins_agree_with_each_other_and_sit_under_the_alarm_line()
    cross_roots.test_the_live_exclusions_hold_exactly_the_non_parse_sites_of_the_ledger()
    caller_census.test_every_direct_caller_is_also_a_labelled_site_of_the_widened_census()
    with pytest.warns(UserWarning) as caught:
        census.test_the_parse_site_count_is_within_its_alarm_line()
        test_the_live_tree_is_within_the_line_and_the_run_prints_one_line()
    message = str(caught[0].message)
    pin = census.PARSE_SITE_PIN
    assert f"value={pin - 1} baseline={pin} vs_baseline=-1" in message and "verdict: report" in message
    assert f"total: {pin} -> {pin - 1}" in message and f"ledger: its entries sum to {pin - 1}, the pin says {pin}" in message
    assert before == (census.PARSE_SITE_PIN, dict(census.CLASS_PIN), dict(census.SHAPE_PIN)), "the pins were not touched"
