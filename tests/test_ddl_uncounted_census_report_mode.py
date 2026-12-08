# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: nexus-2jomg.1, nexus-sz651; tests/_ddl_cluster_sites.py
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the DDL uncounted-start census is report mode, line 78.

Sam ruled (board ask colophon/alarm-ddl-uncounted-census, option 1, 2026-12-04; T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``)
that the census of start sites the DDL counter does not read fails only above 78 (68 in ``tests/ddl_uncounted_clusters.toml`` today) and
reports every change below it. The lint's census test runs here against fixture scans: a count at the line reports and passes, line+1 fails
naming the check and the line, a new start site, a vanished one and a stale entry are report notes naming the entry to add or remove. The
counted site, the provenance rule, the tmpfs docker-run check and disk_required = 0 stay failing in the lint module.
"""
from __future__ import annotations

import json
from collections import Counter

import pytest

from tests import _count_report as count
from tests import _ddl_cluster_sites as sites
from tests import _report_mode as rm
from tests import test_ddl_uncounted_clusters_lint as lint

pytestmark = pytest.mark.lint

NAME = lint.CENSUS_NAME
LINE = lint.CENSUS_ALARM_LINE
NEW = "tests/test_brand_new_cluster.py::<module>::initdb"


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.CENSUS_HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _baseline() -> int:
    return sum(lint._tables()[1].values())


def _scan(monkeypatch, *, extra: int = 0, drop: str | None = None, tables=None) -> None:
    """The scan replaced by the listed tables plus the counted site, with *extra* uncounted starts in a new file and *drop* removed."""
    counted, uncounted, provisioning = tables or lint._tables()
    found = Counter({**uncounted, **provisioning, **{c: 1 for c in counted}})
    if extra:
        found[NEW] = extra
    if drop:
        del found[drop]
    monkeypatch.setattr(sites, "scan", lambda *a, **k: found)
    if tables:
        monkeypatch.setattr(lint, "_tables", lambda: tables)


def _run(monkeypatch, **kw) -> str:
    _scan(monkeypatch, **kw)
    with pytest.warns(UserWarning) as caught:
        lint.test_the_uncounted_start_site_census_is_within_its_alarm_line()
    return str(caught[0].message)


def test_the_listed_census_is_under_sams_line_of_78() -> None:
    """Only the line is a fixed number; the baseline is the listed sum, whatever a deliberate update makes it."""
    assert LINE == 78 and _baseline() <= LINE
    assert lint.CENSUS_KEY == "start_sites" and lint.census_assess(Counter(lint._tables()[1]), lint._tables()[1], []).line.endswith("alarm_line=78 verdict: ok")


def test_a_census_equal_to_the_table_is_ok(monkeypatch) -> None:
    message = _run(monkeypatch)
    assert rm.parse_report_line(message) == {"name": NAME, "value": _baseline(), "baseline": _baseline(), "alarm_line": LINE, "verdict": "ok"}


def test_a_census_at_the_line_reports_and_passes(monkeypatch) -> None:
    message = _run(monkeypatch, extra=LINE - _baseline())
    assert rm.parse_report_line(message.splitlines()[0]) == {"name": NAME, "value": LINE, "baseline": _baseline(), "alarm_line": LINE, "verdict": "report"}
    assert f"new or changed start site {NEW}: listed 0 -> live {LINE - _baseline()}; add or update the entry" in message


def test_a_census_one_above_the_line_fails_naming_the_check_and_the_line(monkeypatch) -> None:
    _scan(monkeypatch, extra=LINE + 1 - _baseline())
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_the_uncounted_start_site_census_is_within_its_alarm_line()
    text = str(excinfo.value)
    assert NAME in text and f"{LINE + 1} uncounted cluster start sites is 1 above the alarm line {LINE}" in text
    assert f"value={LINE + 1}" in text and text.count("verdict: fail") == 1 and "_ddl_cluster_sites --write" in text


def test_a_new_start_site_below_the_line_reports_with_the_entry_to_add(monkeypatch) -> None:
    message = _run(monkeypatch, extra=1)
    assert "verdict: report" in message and f"value={_baseline() + 1} " in message
    assert f"new or changed start site {NEW}: listed 0 -> live 1" in message


def test_a_vanished_start_site_reports_with_the_entry_to_remove(monkeypatch) -> None:
    gone = next(k for k in lint._tables()[1] if (sites.REPO / k.split("::")[0]).is_file())
    message = _run(monkeypatch, drop=gone)
    assert "verdict: report" in message and f"vanished start site {gone}: listed {lint._tables()[1][gone]} -> live 0; remove the entry" in message


def test_a_stale_entry_whose_file_is_gone_reports_and_never_fails(monkeypatch) -> None:
    counted, uncounted, provisioning = lint._tables()
    stale = "tests/gone_long_ago.py::f::initdb"
    tables = (counted, {**uncounted, stale: 2}, provisioning)
    found = Counter({**uncounted, **provisioning, **{c: 1 for c in counted}})   # the scan lacks the gone file's site
    monkeypatch.setattr(sites, "scan", lambda *a, **k: found)
    monkeypatch.setattr(lint, "_tables", lambda: tables)
    with pytest.warns(UserWarning) as caught:
        lint.test_the_uncounted_start_site_census_is_within_its_alarm_line()
    message = str(caught[0].message)
    assert "verdict: report" in message and f"stale entry {stale}: listed 2 -> live 0; remove the entry" in message


def test_a_provisioning_command_is_not_part_of_the_figure(monkeypatch) -> None:
    counted, uncounted, provisioning = lint._tables()
    key = next(iter(provisioning))
    found = Counter({**uncounted, **{**provisioning, key: provisioning[key] + 50}, **{c: 1 for c in counted}})
    monkeypatch.setattr(sites, "scan", lambda *a, **k: found)
    with pytest.warns(UserWarning) as caught:
        lint.test_the_uncounted_start_site_census_is_within_its_alarm_line()
    message = str(caught[0].message)
    assert f"value={_baseline()} " in message and "verdict: report" in message and key in message   # reported, not counted


def test_the_counted_table_must_agree_with_COUNTED_and_the_run_still_prints_its_line(monkeypatch, capsys) -> None:
    """The toml's [counted] sites must equal ``sites.COUNTED``; a mismatch fails, but only after the run's value line is published."""
    counted, uncounted, provisioning = lint._tables()
    monkeypatch.setattr(lint, "_tables", lambda: (["tests/_engine_substrate.py::_boot::something_else"], uncounted, provisioning))
    monkeypatch.setattr(sites, "scan", lambda *a, **k: Counter({**uncounted, **provisioning, **{c: 1 for c in counted}}))
    published = []
    monkeypatch.setattr(count, "publish", lambda outcome, *a, **k: published.append(outcome.line))
    with pytest.raises(AssertionError) as excinfo:
        lint.test_the_uncounted_start_site_census_is_within_its_alarm_line()
    assert "something_else" in str(excinfo.value) and len(published) == 1 and f"{NAME} value=" in published[0]


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.CENSUS_HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    _scan(monkeypatch)
    with pytest.warns(UserWarning):
        lint.test_the_uncounted_start_site_census_is_within_its_alarm_line()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{NAME} value=" in summary.read_text()
