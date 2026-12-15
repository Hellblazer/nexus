# SPDX-License-Identifier: AGPL-3.0-or-later
"""``--red-run`` of the storage-touch fan-in (nexus-2jomg.2, RDR-258 Phase 1).

A red pytest-gate run never reached the fan-in, so its value was unreported. The red-run step reads whatever shard
reports the red run left, prints the value and never fails, never records history (a red run's count is not the trunk's
trend). Reports of every shard print ``storage_touch_red value=``; fewer print ``storage_touch_partial value=``. Neither is
``storage_touch value=``, the gate's own line, so no reader of that series takes a red run's count for the run's value
(tests/scripts/test_check_review_red_run_value.py drives check_review over it).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests import _storage_touch_fan_in as fan_in_module
from tests._report_mode import parse_report_line
from tests._storage_touch_guard import CHILD_LOG_ENV, GUARD_PID_ENV, RUN_ID_ENV
from tests.test_storage_touch_guard import _CONFTEST, _TOUCH, REPO_ROOT

CEILING = 5000
ALARM = 5400


def _ceiling_file(tmp_path: Path) -> Path:
    path = tmp_path / "ceiling.toml"
    path.write_text(f"[python_unit]\nprovisioned_tests = {CEILING}\ntolerance_tests = 0\nalarm_line_tests = {ALARM}\n")
    return path


def _reports(root: Path, provisioned: list[int]) -> None:
    for i, n in enumerate(provisioned, 1):
        path = root / f"ddl-report-shard-{i}" / fan_in_module.REPORT_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"counts": {"tests": 2000, "provisioned": n}, "run_id": f"run-{i}", "sweep": True}))


def _run(tmp_path: Path, *extra: str) -> int:
    return fan_in_module.main([
        str(tmp_path / "reports"), "--suite", "python_unit", "--shards", "6",
        "--ceiling-file", str(_ceiling_file(tmp_path)), "--label", "sha-red", *extra,
    ])


def test_a_red_run_with_every_shard_report_prints_its_own_value_line_and_does_not_fail(tmp_path, capsys) -> None:
    _reports(tmp_path / "reports", [850] * 4 + [950, 950])  # 5300: above the baseline, within the alarm line
    assert _run(tmp_path, "--red-run") == 0
    out = capsys.readouterr().out
    assert not [ln for ln in out.splitlines() if ln.startswith("storage_touch value=")], out
    (line,) = [ln for ln in out.splitlines() if ln.startswith("storage_touch_red ")]
    parsed = parse_report_line(line)
    assert parsed is not None and parsed["value"] == 5300 and parsed["verdict"] == "report", line


def test_a_red_run_past_the_alarm_line_still_exits_zero_and_says_fail(tmp_path, capsys) -> None:
    """The red run is already red; the line says what the ratchet would have said, and the exit code adds nothing."""
    _reports(tmp_path / "reports", [950] * 6)  # 5700 > 5400
    assert _run(tmp_path, "--red-run") == 0
    out = capsys.readouterr().out
    assert "storage_touch_red value=5700" in out and "verdict: fail" in out
    assert _run(tmp_path) == 1  # without --red-run the same reports fail the gate


def test_a_red_run_with_a_missing_shard_report_prints_a_partial_line_nobody_reads_as_the_value(tmp_path, capsys) -> None:
    _reports(tmp_path / "reports", [850] * 5)  # the sixth shard was red and uploaded nothing
    assert _run(tmp_path, "--red-run") == 0
    out = capsys.readouterr().out
    assert not [ln for ln in out.splitlines() if ln.startswith("storage_touch value=")], out
    (line,) = [ln for ln in out.splitlines() if ln.startswith("storage_touch_partial value=")]
    assert "value=4250" in line and "reports=5/6" in line and "lower bound" in line
    assert _run(tmp_path) == 1  # the gate still counts a missing shard as a failure


def test_a_partial_lower_bound_already_above_the_alarm_line_says_so(tmp_path, capsys) -> None:
    _reports(tmp_path / "reports", [1100] * 5)  # 5500 from five shards: past 5400 whatever the sixth held
    assert _run(tmp_path, "--red-run") == 0
    (line,) = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("storage_touch_partial ")]
    assert "lower bound already above alarm 5400" in line and "not judged" not in line


def test_a_red_run_with_no_report_says_so_and_does_not_fail(tmp_path, capsys) -> None:
    (tmp_path / "reports").mkdir()
    assert _run(tmp_path, "--red-run") == 0
    assert "no value" in capsys.readouterr().out


def test_a_red_run_never_writes_history_but_does_append_the_summary(tmp_path) -> None:
    _reports(tmp_path / "reports", [850] * 6)  # 5100
    history, summary = tmp_path / "history.json", tmp_path / "summary.md"
    assert _run(tmp_path, "--red-run", "--history", str(history), "--summary", str(summary)) == 0
    assert not history.exists()
    assert "storage_touch_red value=5100" in summary.read_text()


def test_a_more_reports_than_shards_is_still_a_failure_in_a_red_run_report(tmp_path, capsys) -> None:
    """An extra report over-counts; the red-run line must not print a total it cannot stand behind."""
    _reports(tmp_path / "reports", [850] * 7)
    assert _run(tmp_path, "--red-run") == 0
    out = capsys.readouterr().out
    assert "no value" in out and "value=5950" not in out


def test_a_shard_with_a_failing_test_still_writes_the_report_the_red_run_step_reads(pytester, monkeypatch, tmp_path) -> None:
    """The assumption the shard upload on a red job rests on: the guard writes ``nx-storage-touch-report.json`` (in
    ``pytest_terminal_summary``) whatever the tests' outcome, into ``NX_STORAGE_TOUCH_REPORT_DIR``, the way a CI shard
    runs it, and the red-run step then reads that report. A real pytest subprocess, one passing and one failing test."""
    report_dir = tmp_path / "ddl-report"
    report_dir.mkdir()
    monkeypatch.setenv("NX_TEST_T2_SUBSTRATE", "optin")
    monkeypatch.setenv("NX_STORAGE_TOUCH_SWEEP", "1")
    monkeypatch.setenv("NX_STORAGE_TOUCH_GUARD_MODE", "report")
    monkeypatch.setenv("NX_STORAGE_TOUCH_REPORT_DIR", str(report_dir))
    monkeypatch.delenv("NX_STORAGE_TOUCH_SWEEP_FLOOR", raising=False)
    # a session started inside a guarded one (this test, when the outer run has the guard on) counts as nested and ignores
    # NX_STORAGE_TOUCH_REPORT_DIR; the shard this stands for is the outer session itself
    for name in (CHILD_LOG_ENV, GUARD_PID_ENV, RUN_ID_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))  # the subprocess runs in pytester's tmp dir
    pytester.makeconftest(_CONFTEST)
    pytester.makepyfile(helpers=_TOUCH)
    pytester.makepyfile(test_inner="def test_passes():\n    pass\n\ndef test_fails():\n    assert False\n")
    result = pytester.runpytest_subprocess("-p", "tests._storage_touch_guard", "-p", "no:cacheprovider", "-q")
    result.assert_outcomes(passed=1, failed=1)
    report = json.loads((report_dir / fan_in_module.REPORT_NAME).read_text())
    assert report["counts"]["failed"] == 1 and report["counts"]["tests"] == 2 and report["sweep"] is True
    # and the red-run step reads it: one shard of one, a value line under its own name
    ceiling = tmp_path / "ceiling.toml"
    ceiling.write_text("[python_unit]\nprovisioned_tests = 5\ntolerance_tests = 0\nalarm_line_tests = 9\n")
    assert fan_in_module.main([str(report_dir), "--suite", "python_unit", "--shards", "1", "--ceiling-file", str(ceiling),
                               "--red-run"]) == 0
