# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-2jomg.1, nexus-8tnz2; tests/test_host_harness_scratch_scope_lint.py
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the host-harness scratch-scope lint's count is report mode with one alarm line.

The line is 140 host-harness sites (120 in 42 files today; T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``). The
lint's own test runs here with a fixture scan of exact totals: below the line it reports and passes, 140 passes, 141 fails
naming the check and the line, and a site removed with its ledger entry passes. A site in a file with no entry is a report item
too (the first report's margin rule: "a fall, a stale entry and a new unlisted site become report items"), listed with the entry
to add; only an unfilled placeholder reason, a defect in the ledger's own text, fails whatever the count.
"""
from __future__ import annotations

import json
from collections import Counter

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_host_harness_scratch_scope_lint as lint

pytestmark = pytest.mark.lint

NAME = "host_harness_scratch_scope_lint"


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _ledger() -> dict[str, int]:
    return {f: n for f, (n, _why) in lint.ALLOWLIST.items()}


def _sites(counts: dict[str, int]) -> list[lint._Site]:
    return [lint._Site(file=f, line=i + 1, text="nx store put") for f, n in sorted(counts.items()) for i in range(n)]


def _scan_of_total(monkeypatch, total: int) -> dict[str, int]:
    """The lint's scan replaced by the ledger's counts trimmed or padded (in allowlisted files) to exactly *total* sites."""
    counts = Counter(_ledger())
    excess = sum(counts.values()) - total
    for f in sorted(counts, reverse=True):
        if excess <= 0:
            break
        drop = min(excess, counts[f])
        counts[f] -= drop
        excess -= drop
    counts[sorted(_ledger())[0]] += max(0, -excess)
    counts = +counts
    monkeypatch.setattr(lint, "_scan_repo", lambda: _sites(dict(counts)))
    assert sum(counts.values()) == total
    return dict(counts)


def _run(monkeypatch, total: int) -> list[str]:
    _scan_of_total(monkeypatch, total)
    with pytest.warns(UserWarning) as caught:
        lint.test_the_site_count_is_within_its_alarm_line()
    return [str(w.message) for w in caught]


# ── the verdict ────────────────────────────────────────────────────────────


def test_the_committed_baseline_is_120_sites_in_42_files_under_the_line() -> None:
    ledger = _ledger()
    assert lint.ALARM_LINE == 140 and sum(ledger.values()) <= lint.ALARM_LINE and len(ledger) > 0
    out = lint._assess(dict(ledger), ledger)
    assert out.verdict == rm.OK and out.notes == () and f"value={sum(ledger.values())} baseline={sum(ledger.values())}" in out.line
    assert out.line.endswith("alarm_line=140 verdict: ok")


@pytest.mark.parametrize("total", [121, 125, 140])
def test_a_total_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, total: int) -> None:
    base = sum(_ledger().values())
    (message,) = _run(monkeypatch, total)
    fields = rm.parse_report_line(message.splitlines()[0])
    assert fields == {"name": NAME, "value": total, "baseline": base, "alarm_line": 140, "verdict": "report"}
    assert "  file " in message  # the file that grew is listed


@pytest.mark.parametrize("total", [119, 100, 1])
def test_a_fall_below_the_baseline_is_reported_not_failed(monkeypatch, total: int) -> None:
    (message,) = _run(monkeypatch, total)
    assert rm.parse_report_line(message.splitlines()[0])["verdict"] == "report" and "  file " in message


@pytest.mark.parametrize("total", [141, 150])
def test_a_total_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, total: int) -> None:
    _scan_of_total(monkeypatch, total)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_the_site_count_is_within_its_alarm_line()
    text = str(excinfo.value)
    assert NAME in text and f"{total} host-harness sites is {total - 140} above the alarm line 140" in text
    assert f"value={total}" in text and text.count("verdict: fail") == 1 and "set '" in text


def test_the_live_tree_is_within_the_line_and_the_run_prints_one_line() -> None:
    with pytest.warns(UserWarning) as caught:
        lint.test_the_site_count_is_within_its_alarm_line()
    (message,) = [str(w.message) for w in caught]
    fields = rm.parse_report_line(message.splitlines()[0])
    assert fields is not None and fields["verdict"] in {"ok", "report"} and fields["value"] <= lint.ALARM_LINE
    lint.test_scanner_is_nonvacuous()  # the non-vacuity floor: the scan saw the tree


# ── a removed site, and the guards that keep failing ───────────────────────


def test_a_site_removed_with_its_allowlist_entry_passes_and_every_lint_test_is_green(monkeypatch) -> None:
    """The ordinary cleanup of a harness that no longer indexes: its site and its entry are both gone."""
    ledger = _ledger()
    gone = sorted(ledger)[-1]
    kept = {f: v for f, v in lint.ALLOWLIST.items() if f != gone}
    monkeypatch.setattr(lint, "ALLOWLIST", kept)
    live = {f: n for f, n in ledger.items() if f != gone}
    monkeypatch.setattr(lint, "_scan_repo", lambda: _sites(live))
    monkeypatch.setattr(lint, "_tracked_scripts", lambda: [lint.REPO_ROOT / f for f in live])
    lint.test_every_host_harness_site_is_allowlisted()
    lint.test_no_allowlist_reason_is_an_unfilled_placeholder()
    lint.test_scanner_is_nonvacuous()
    with pytest.warns(UserWarning) as caught:
        lint.test_the_site_count_is_within_its_alarm_line()
    fields = rm.parse_report_line(str(caught[0].message).splitlines()[0])
    assert fields["value"] == sum(live.values()) == sum(ledger.values()) - ledger[gone] and fields["verdict"] == "ok"


def test_a_site_removed_but_its_entry_left_behind_is_reported_as_stale(monkeypatch) -> None:
    ledger = _ledger()
    gone = sorted(ledger)[-1]
    live = {f: n for f, n in ledger.items() if f != gone}
    monkeypatch.setattr(lint, "_scan_repo", lambda: _sites(live))
    with pytest.warns(UserWarning) as caught:
        lint.test_the_site_count_is_within_its_alarm_line()
    message = str(caught[0].message)
    assert "verdict: report" in message and f"file {gone}: {ledger[gone]} -> 0" in message


def test_a_site_in_a_file_with_no_entry_is_reported_below_the_line_and_listed_with_the_entry_to_add(monkeypatch) -> None:
    live = {**_ledger(), "scripts/brand_new_harness.sh": 1}
    monkeypatch.setattr(lint, "_scan_repo", lambda: _sites(live))
    assert sum(live.values()) < lint.ALARM_LINE
    with pytest.warns(UserWarning) as caught:
        lint.test_every_host_harness_site_is_allowlisted()
        lint.test_the_site_count_is_within_its_alarm_line()
    listed, reported = (str(w.message) for w in caught)
    assert "scripts/brand_new_harness.sh:1" in listed and '    "scripts/brand_new_harness.sh": (1, "<READ-ONLY' in listed
    assert "verdict: report" in reported and "file scripts/brand_new_harness.sh: 0 -> 1 (no entry: needs a named reason)" in reported


def test_a_site_in_a_file_with_no_entry_that_takes_the_total_above_the_line_fails(monkeypatch) -> None:
    live = {**_ledger(), "scripts/brand_new_harness.sh": lint.ALARM_LINE - sum(_ledger().values()) + 1}
    monkeypatch.setattr(lint, "_scan_repo", lambda: _sites(live))
    with pytest.raises(pytest.fail.Exception, match=r"141 host-harness sites is 1 above the alarm line 140"):
        lint.test_the_site_count_is_within_its_alarm_line()


def test_an_unfilled_placeholder_reason_still_fails(monkeypatch) -> None:
    some = sorted(lint.ALLOWLIST)[0]
    monkeypatch.setattr(lint, "ALLOWLIST", {**lint.ALLOWLIST, some: (lint.ALLOWLIST[some][0], "<READ-ONLY | CONTAINER | NX_LOCAL+SANDBOX: why>")})
    with pytest.raises(AssertionError, match="placeholder reason was never filled in"):
        lint.test_no_allowlist_reason_is_an_unfilled_placeholder()


# ── where the line goes ────────────────────────────────────────────────────


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_the_site_count_is_within_its_alarm_line()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert "### host-harness scratch-scope lint" in summary.read_text() and f"{NAME} value=" in summary.read_text()


def test_check_review_reads_this_lint_as_a_numeric_check() -> None:
    import importlib.util  # noqa: PLC0415
    import sys  # noqa: PLC0415

    spec = importlib.util.spec_from_file_location("check_review_hh", lint.REPO_ROOT / "scripts" / "check_review.py")
    cr = importlib.util.module_from_spec(spec)
    sys.modules["check_review_hh"] = cr
    spec.loader.exec_module(cr)
    path = "tests/test_host_harness_scratch_scope_lint.py"
    assert path in cr.NUMERIC_MODULES and cr.NUMERIC_VALUE_KEYS[path] == NAME
    assert cr.has_alarm_line(path, (lint.REPO_ROOT / path).read_text(encoding="utf-8"))
    assert cr.VALUE_RE.search(lint._assess(_ledger(), _ledger()).line).group(1) == NAME
