# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: nexus-2jomg.1, nexus-sz651; tests/_ddl_cluster_sites.py
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the DDL uncounted-clusters lint's ``not_a_cluster`` count is report mode, line 11.

The table holds 9 entries today (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 4). The lint's own test runs
here against a fixture entry count: 10 and 11 report and pass, 12 fails naming the check and the line, a fall reports. The
disk-required table keeps its ceiling of 0 whatever the alarm line says.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests import _count_report as count
from tests import _ddl_cluster_sites as sites
from tests import _report_mode as rm
from tests import test_ddl_uncounted_clusters_lint as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _with_entries(monkeypatch, n: int) -> None:
    monkeypatch.setattr(lint, "stale_not_a_cluster", lambda *a, **k: [])  # the fixture entries name no real file; only the count moves
    monkeypatch.setattr(sites, "exceptions", lambda *a, **k: ({f"tests/t{i}.py": "a reason of enough words" for i in range(n)}, {}))


def _run(monkeypatch, n: int) -> str:
    _with_entries(monkeypatch, n)
    with pytest.warns(UserWarning) as caught:
        lint.test_the_not_a_cluster_count_is_within_its_alarm_line()
    (message,) = [str(w.message) for w in caught]
    return message


def test_the_committed_baseline_is_under_the_line_of_11() -> None:
    """Only the line (11) and the disk_required ceiling (0) are fixed numbers; the baseline moves with a deliberate update."""
    assert (sites.NOT_A_CLUSTER_ALARM_LINE, sites.DISK_REQUIRED_CEILING) == (11, 0)
    assert sites.NOT_A_CLUSTER_BASELINE <= sites.NOT_A_CLUSTER_ALARM_LINE and sites.EXCEPTIONS.is_file()
    not_cluster, disk = sites.exceptions()
    assert len(not_cluster) <= sites.NOT_A_CLUSTER_ALARM_LINE and disk == {}
    out = lint._assess(sites.NOT_A_CLUSTER_BASELINE)
    assert out.verdict == rm.OK and out.notes == () and out.line.endswith("alarm_line=11 verdict: ok")


@pytest.mark.parametrize("n", [10, 11])
def test_a_count_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, n: int) -> None:
    base = sites.NOT_A_CLUSTER_BASELINE
    message = _run(monkeypatch, n)
    assert rm.parse_report_line(message.splitlines()[0]) == {
        "name": lint.NAME, "value": n, "baseline": base, "alarm_line": 11, "verdict": "report" if n > base else "ok"}
    assert n <= base or f"table not_a_cluster: {base} -> {n}" in message


@pytest.mark.parametrize("fall", [1, 4, 9])
def test_a_fall_below_the_baseline_is_reported_not_failed(monkeypatch, fall: int) -> None:
    base = sites.NOT_A_CLUSTER_BASELINE
    n = max(base - fall, 0)
    message = _run(monkeypatch, n)
    assert rm.parse_report_line(message.splitlines()[0])["verdict"] == "report" and f"table not_a_cluster: {base} -> {n}" in message


@pytest.mark.parametrize("n", [12, 20])
def test_a_count_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, n: int) -> None:
    _with_entries(monkeypatch, n)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_the_not_a_cluster_count_is_within_its_alarm_line()
    text = str(excinfo.value)
    assert lint.NAME in text and f"{n} not_a_cluster entries is {n - 11} above the alarm line 11" in text
    assert f"value={n}" in text and text.count("verdict: fail") == 1 and "NOT_A_CLUSTER_BASELINE" in text


def test_the_provenance_scan_no_longer_fails_on_the_not_a_cluster_count(tmp_path: Path) -> None:
    """Above the line the count test fails, with its own message; the provenance scan reports only what a site does."""
    body = "def test_x(tmp_path):\n    provision(tmp_path)\n"
    why = "a reason of enough words to read"
    entries = "\n".join(f'"tests/test_p{i}.py" = "{why}"' for i in range(13))
    repo = lint._fixture_repo(tmp_path, {f"tests/test_p{i}.py": body for i in range(13)}, f"[not_a_cluster]\n{entries}\n[disk_required]\n")
    assert sites.provenance_problems(repo) == []


def _toml(why: str) -> str:
    return f'[not_a_cluster]\n"tests/test_a.py" = "{why}"\n[disk_required]\n'


def test_a_stale_not_a_cluster_entry_is_a_report_item_and_no_longer_a_problem(tmp_path: Path, monkeypatch) -> None:
    """A listed file that is gone, or has no cluster call left, is reported below the line; the same condition on a disk_required
    entry stays a provenance problem (see test_a_listed_file_is_excused_and_a_stale_or_unreasoned_listing_is_not)."""
    toml = _toml("a reason of enough words to read")
    gone = lint._fixture_repo(tmp_path / "gone", {"tests/test_other.py": "x = 1\n"}, toml)
    assert sites.provenance_problems(gone) == []
    assert lint.stale_not_a_cluster(gone) == ["stale entry not_a_cluster tests/test_a.py: the file no longer exists"]
    nothing = lint._fixture_repo(tmp_path / "nothing", {"tests/test_a.py": "x = 1\n"}, toml)
    assert sites.provenance_problems(nothing) == []
    assert lint.stale_not_a_cluster(nothing) == [
        "stale entry not_a_cluster tests/test_a.py: no cluster start, provision() or _init_cluster() call left to except"]
    live = lint._fixture_repo(tmp_path / "live", {"tests/test_a.py": "def t(tmp_path):\n    provision(tmp_path)\n"}, toml)
    assert lint.stale_not_a_cluster(live) == []
    monkeypatch.setattr(lint, "stale_not_a_cluster", lambda *a, **k: ["stale entry not_a_cluster tests/x.py: the file no longer exists"])
    with pytest.warns(UserWarning) as caught:
        lint.test_the_not_a_cluster_count_is_within_its_alarm_line()
    assert "verdict: report" in str(caught[0].message) and "stale entry not_a_cluster tests/x.py" in str(caught[0].message)


def test_disk_required_keeps_its_ceiling_of_zero_whatever_the_alarm_line(tmp_path: Path) -> None:
    body = "def test_x(tmp_path):\n    provision(tmp_path)\n"
    toml = '[not_a_cluster]\n[disk_required]\n"tests/test_p.py" = "keeps a real cluster on disk, drained by nexus-abcde"\n'
    problems = sites.provenance_problems(lint._fixture_repo(tmp_path, {"tests/test_p.py": body}, toml))
    assert len(problems) == 1 and "disk_required: 1 entries exceed the ceiling 0" in problems[0], problems


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_the_not_a_cluster_count_is_within_its_alarm_line()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{lint.NAME} value=" in summary.read_text()
