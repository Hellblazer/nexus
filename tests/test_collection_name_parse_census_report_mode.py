# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-2jomg.1, RDR-258; tests/test_collection_name_parse_census.py,tests/test_rdr229_p22_census.py
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the collection-name parse census is a report-mode check with one alarm line.

Sam's ruling, 2026-12-04: the census fails only above 217 classed parse sites (212 today, plus its largest rise since the
scan was redefined); every change below it, up or down against ``PARSE_SITE_PIN``, is reported and passes. The first half
of this file drives the verdict (``tests/_collection_name_census_report.py``) with fixture counts; the second half runs
the census's own test with a fixture live scan of exactly 211, 213, 217 and 218 sites, so the wiring is what is proved,
not only the arithmetic: 213 reports and passes, 217 reports and passes, 218 fails naming the check and the line.
"""
from __future__ import annotations

from collections import Counter

import pytest

from tests import _collection_name_census_report as report
from tests import _report_mode as rm
from tests import test_collection_name_parse_census as census

pytestmark = pytest.mark.lint

PIN, ALARM = 212, 217


def _assess(total: int, **extra):
    return report.assess(live_total=total, pin=PIN, alarm=ALARM, **extra)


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
        report.assess(live_total=212, pin=212, alarm=211)
    with pytest.raises(ValueError, match="must be an integer"):
        report.assess(live_total=212, pin=212, alarm=True)  # type: ignore[arg-type]


def test_the_committed_pin_and_line_are_sams() -> None:
    assert report.ALARM_LINE == 217
    assert census.PARSE_SITE_PIN <= report.ALARM_LINE
    assert sum(census.CLASS_PIN.values()) == sum(census.SHAPE_PIN.values()) == census.PARSE_SITE_PIN


# ── the census's own test, with a fixture live scan ────────────────────────


@pytest.fixture(scope="module")
def real_scan():
    return census._live_and_ledger()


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


@pytest.mark.parametrize("total", [211, 213, 217])
def test_the_census_reports_and_passes_up_to_the_line(monkeypatch, real_scan, total: int) -> None:
    (message,) = _run_census_test(monkeypatch, real_scan, total)
    first = message.splitlines()[0]
    assert rm.parse_report_line(first) == {
        "name": "collection_name_parse_census", "value": total, "baseline": census.PARSE_SITE_PIN, "alarm_line": 217,
        "verdict": "report" if total != census.PARSE_SITE_PIN else "ok",
    }
    assert f"total: {census.PARSE_SITE_PIN} -> {total}" in message
    if total > census.PARSE_SITE_PIN:  # the padded fixture sites have no ledger entry
        assert "unlabelled: src/nexus/_census_report_fixture.py:1 shape=split" in message


def test_the_census_fails_above_the_line_naming_the_check_and_the_line(monkeypatch, real_scan) -> None:
    live, resolved, problems = real_scan
    monkeypatch.setattr(census, "_live_and_ledger", lambda: (_live_with_total(live, 218), resolved, problems))
    with pytest.raises(pytest.fail.Exception) as excinfo:
        census.test_the_parse_site_count_is_within_its_alarm_line()
    text = str(excinfo.value)
    assert "collection_name_parse_census" in text and "218 classed collection-name parse sites is 1 above the alarm line 217" in text
    assert "value=218" in text and text.count("verdict: fail") == 1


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
    assert 100 <= fields["value"] <= report.ALARM_LINE  # a scan that found nothing would be a pass over nothing
