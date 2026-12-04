# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: docs
# guards: nexus-2jomg.1, nexus-cnzei.2; .beads
# class: A
"""RDR-258 Phase 0 step 5 (nexus-2jomg.1): the beads PRIME.md byte budget is report mode, line 1024.

The file is 992 bytes (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 19: the existing 1024, no edit). The lint's
own test runs here against fixture files of exact sizes: a size at the baseline is ok, sizes above it up to 1024 and below it report
and pass, 1025 fails naming the check and the line. The other tests (exists, tracked, no git command, no wrong claim) keep failing.
"""
from __future__ import annotations

import json

import pytest

from tests import _count_report as count
from tests import _report_mode as rm
from tests import test_beads_prime_md_lint as lint

pytestmark = pytest.mark.lint


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch):
    for name in (count.SUMMARY_ENV, lint.HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def _prime_of_size(monkeypatch, tmp_path, size: int) -> None:
    f = tmp_path / "PRIME.md"
    f.write_bytes(b"a" * size)
    monkeypatch.setattr(lint, "PRIME_MD", f)


def _run(monkeypatch, tmp_path, size: int) -> str:
    _prime_of_size(monkeypatch, tmp_path, size)
    with pytest.warns(UserWarning) as caught:
        lint.test_prime_md_stays_within_its_byte_alarm_line()
    return str(caught[0].message)


def test_the_committed_file_is_under_the_line_of_1024() -> None:
    size = lint.PRIME_MD.stat().st_size
    assert lint._MAX_BYTES == 1024 and lint._BASELINE_BYTES <= 1024 and size <= 1024 and lint.PRIME_MD.is_file()
    out = lint._assess(size)
    assert out.verdict in (rm.OK, rm.REPORT) and out.line.endswith("alarm_line=1024 verdict: " + out.verdict)


@pytest.mark.parametrize("above", [1, 8, 1000])
def test_a_size_above_the_baseline_up_to_the_line_reports_and_passes(monkeypatch, tmp_path, above: int) -> None:
    base = lint._BASELINE_BYTES
    size = min(base + above, 1024)
    message = _run(monkeypatch, tmp_path, size)
    assert rm.parse_report_line(message.splitlines()[0]) == {
        "name": lint.NAME, "value": size, "baseline": base, "alarm_line": 1024, "verdict": "report" if size > base else "ok"}
    assert size == base or f"file .beads/PRIME.md: {base} -> {size}" in message


@pytest.mark.parametrize("fall", [1, 500, 10000])
def test_a_smaller_file_is_reported_not_failed(monkeypatch, tmp_path, fall: int) -> None:
    base = lint._BASELINE_BYTES
    size = max(base - fall, 1)
    message = _run(monkeypatch, tmp_path, size)
    assert "verdict: report" in message and f"file .beads/PRIME.md: {base} -> {size}" in message


@pytest.mark.parametrize("size", [1025, 2048])
def test_a_size_above_the_line_fails_naming_the_check_and_the_line(monkeypatch, tmp_path, size: int) -> None:
    _prime_of_size(monkeypatch, tmp_path, size)
    with pytest.raises(pytest.fail.Exception) as excinfo:
        lint.test_prime_md_stays_within_its_byte_alarm_line()
    text = str(excinfo.value)
    assert lint.NAME in text and f"{size} bytes is {size - 1024} above the alarm line 1024" in text
    assert f"value={size}" in text and text.count("verdict: fail") == 1 and "pointer, not a restated workflow" in text


def test_the_content_tests_still_fail_on_a_wrong_file(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(lint, "PRIME_MD", tmp_path / "absent.md")
    with pytest.raises(AssertionError, match="is missing"):
        lint.test_prime_md_exists()


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path, monkeypatch) -> None:
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(lint.HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        lint.test_prime_md_stays_within_its_byte_alarm_line()
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{lint.NAME} value=" in summary.read_text()
