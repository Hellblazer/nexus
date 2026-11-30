# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 3 (nexus-2jomg.4): the report-mode helper the ceilings share (``tests/_report_mode.py``).

Phase 1 gave the storage-touch ratchet a value line, a 10-run history, a verdict and an alarm line. Phase 3 gives the
sleep, DDL/WAL, file-size and context-budget ceilings the same shape, so the generic half lives in one stdlib-only module
(the CI gate runner has no pytest) and these tests pin it on its own, without any one ratchet in the way.
"""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests import _report_mode as rm
from tests import _storage_touch_fan_in as fan

REPO = Path(__file__).resolve().parents[2]


# ── the verdict ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("value", "expect"),
    [(90, "ok"), (100, "ok"), (101, "report"), (150, "report"), (151, "fail")],
)
def test_the_verdict_is_ok_to_the_baseline_report_to_the_alarm_line_fail_above(value, expect):
    assert rm.verdict(value, report_above=100, fail_above=150) == expect


def test_the_verdict_keeps_the_old_rule_without_an_alarm_line():
    assert rm.verdict(101, report_above=100, fail_above=None) == "fail"
    assert rm.verdict(100, report_above=100, fail_above=None) == "ok"


# ── the value line ───────────────────────────────────────────────────────────────


def test_the_value_line_has_the_fixed_shape_and_is_machine_readable():
    runs = rm.with_run(rm.with_run([], "a", v=100), "b", v=112)
    line = rm.report_line("sleep", "v", 112, 100, 150, "report", runs)
    assert line == "sleep value=112 baseline=100 vs_baseline=+12 delta=+12 trend(10)=+12 over 2 runs alarm_line=150 verdict: report"
    parsed = rm.parse_report_line(line)
    assert parsed == {"name": "sleep", "value": 112, "baseline": 100, "alarm_line": 150, "verdict": "report"}


def test_the_value_line_with_no_history_says_so_and_a_missing_baseline_is_not_applicable():
    line = rm.report_line("x", "v", 5, None, 9, "ok", rm.with_run([], "a", v=5))
    assert line == "x value=5 baseline=None vs_baseline=n/a delta=n/a trend(10)=n/a (no earlier run recorded) alarm_line=9 verdict: ok"
    assert rm.parse_report_line("not a report line") is None


# ── the history ──────────────────────────────────────────────────────────────────


def test_the_history_keeps_ten_runs_and_a_rerun_of_one_label_replaces_its_entry():
    runs: list[dict] = []
    for i in range(13):
        runs = rm.with_run(runs, f"sha{i}", v=i)
    assert [r["label"] for r in runs] == [f"sha{i}" for i in range(3, 13)]
    again = rm.with_run(runs, "sha12", v=99)
    assert [(r["label"], r["v"]) for r in again][-2:] == [("sha11", 11), ("sha12", 99)] and len(again) == 10
    assert len(rm.with_run(runs, "", v=1)) == 10  # an empty label never replaces


def test_the_history_round_trips_through_a_file_and_a_corrupt_file_is_no_history(tmp_path):
    path = tmp_path / "h.json"
    rm.write_history(path, rm.with_run([], "a", v=1, w=2))
    assert rm.load_history(path, ("v", "w")) == [{"label": "a", "v": 1, "w": 2}]
    assert rm.load_history(path, ("v", "missing")) == []  # a row without a key is no history
    for content in ("not json", "[1, 2]", '[{"label": "x"}]', '{"a": 1}', "", '[{"label": "x", "v": true}]'):
        path.write_text(content)
        assert rm.load_history(path, ("v",)) == [], content
    assert rm.load_history(None, ("v",)) == [] and rm.load_history(tmp_path / "absent.json", ("v",)) == []


def test_record_writes_the_history_and_the_summary_and_an_unwritable_path_is_one_line_not_a_failure(tmp_path):
    out: list[str] = []

    class Out:
        def write(self, s: str) -> None:
            out.append(s)

    runs = rm.with_run([], "a", v=1)
    summary = tmp_path / "s.md"
    rm.record(tmp_path / "d" / "h.json", summary, runs, "### block\n", Out(), tag="sleep")
    assert json.loads((tmp_path / "d" / "h.json").read_text()) == runs
    assert summary.read_text() == "### block\n" and out == []
    blocker = tmp_path / "blocker"
    blocker.write_text("a file")
    rm.record(blocker / "h.json", blocker / "s.md", runs, "x", Out(), tag="sleep")
    assert any("sleep history not written" in s for s in out) and any("sleep summary not written" in s for s in out)


# ── the alarm line ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("bad", [True, 4.5, "9", 0, -3])
def test_an_alarm_line_that_is_not_a_positive_integer_is_refused(bad):
    with pytest.raises(ValueError, match="alarm_x must be an integer >= 1"):
        rm.check_alarm(bad, "alarm_x", floor=1, floor_name="the baseline", required=True)


def test_an_alarm_line_below_the_baseline_is_refused_and_a_missing_one_is_none_unless_required():
    with pytest.raises(ValueError, match=r"alarm_x 99 is below the baseline \(100\)"):
        rm.check_alarm(99, "alarm_x", floor=100, floor_name="the baseline")
    assert rm.check_alarm(100, "alarm_x", floor=100, floor_name="the baseline") == 100
    assert rm.check_alarm(None, "alarm_x", floor=100, floor_name="the baseline") is None
    with pytest.raises(ValueError, match="alarm_x is missing"):
        rm.check_alarm(None, "alarm_x", floor=100, floor_name="the baseline", required=True)


# ── the summary and the warning ──────────────────────────────────────────────────


def test_the_summary_block_and_the_warning_line():
    runs = rm.with_run(rm.with_run([], "a", v=1), "b", v=2)
    assert rm.summary_markdown("sleep ratchet", ["l1", "l2"], "v", runs) == (
        "### sleep ratchet\n\n`l1`\n\n`l2`\n\nRecorded runs, oldest first: 1, 2\n"
    )
    assert rm.warning_line("sleep", "over the baseline") == "::warning title=sleep::over the baseline"


# ── standard library only ────────────────────────────────────────────────────────


def test_the_helper_needs_nothing_outside_the_standard_library_and_imports_without_pytest():
    imported: set[str] = set()
    for node in ast.walk(ast.parse((REPO / "tests" / "_report_mode.py").read_text())):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported.add((node.module or "").split(".")[0])
    assert imported and imported <= set(sys.stdlib_module_names) | {"__future__"}, sorted(imported)
    probe = "import sys; sys.modules['pytest'] = None; sys.path.insert(0, sys.argv[1]); import tests._report_mode as m; assert callable(m.verdict)"
    done = subprocess.run([sys.executable, "-I", "-c", probe, str(REPO)], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr


# ── the wiring the lift needs ─────────────────────────────────────────────────────


def test_the_gate_job_checks_the_helper_out_beside_the_fan_in_that_imports_it():
    """pytest-gate checks out a sparse set of files; the fan-in imports the helper, so a checkout without it fails the gate."""
    doc = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    sparse = "\n".join(str(s.get("with", {}).get("sparse-checkout", "")) for s in doc["jobs"]["pytest-gate"]["steps"])
    assert "tests/_report_mode.py" in sparse and "tests/_storage_touch_fan_in.py" in sparse


def test_the_storage_touch_fan_in_takes_its_generic_parts_from_the_helper():
    assert fan.rm is rm and fan.TREND_RUNS == rm.TREND_RUNS
