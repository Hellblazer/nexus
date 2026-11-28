# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 3 (nexus-2jomg.4): the migration's DDL and WAL ceilings are report mode with an alarm line.

Sam's ruling, 2026-11-28: ``migration_ddl_per_worker`` fails only above 3450 and ``migration_wal_bytes_per_worker`` only
above 15,500,000; between the baseline and the line the run reports and passes, so a commit that adds a Liquibase
changeset stops editing the ceiling file. The per-test ratio ceilings (``wal_bytes_per_test``, ``ddl_per_test``) keep
gating as before. Every run with an alarm line prints one ``ddl.<metric> value= baseline= ... verdict:`` line per metric,
``--history`` keeps ten runs of both for the delta and the trend, and ``--summary`` appends the lines to a markdown file.
These tests run the real ``scripts/ddl_ratchet.py`` over hermetic shard reports and ceiling files.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

from tests import _report_mode as rm

REPO = Path(__file__).resolve().parents[2]
CEILINGS = REPO / "tests" / "ddl_ceiling.toml"
CI_YML = REPO / ".github" / "workflows" / "ci.yml"
_spec = importlib.util.spec_from_file_location("ddl_ratchet_rm", REPO / "scripts" / "ddl_ratchet.py")
ratchet = importlib.util.module_from_spec(_spec)
sys.modules["ddl_ratchet_rm"] = ratchet
_spec.loader.exec_module(ratchet)

SHARDS = 3
DDL, WAL = "migration_ddl_per_worker", "migration_wal_bytes_per_worker"


def _tally(total: int) -> dict:
    return {"total": total, "toplevel": 0, "nested": total, "by_kind": {}}


def _shards(tmp_path: Path, *, migration_ddl: int = 2000, wal_migration: int = 200_000, tag: str = "") -> list[Path]:
    """Three shards, each 40 tests, 2 booted workers: per worker ``migration_ddl / 2`` DDL and ``wal_migration / 2`` bytes."""
    out = []
    for i in range(SHARDS):
        path = tmp_path / f"shard{tag}{i}.json"
        path.write_text(json.dumps({
            "workers": 2, "workers_booted": 2, "tests_run": 40, "workers_lost": 0, "workers_ready_mark_seen": 2,
            "buckets": {"boot": _tally(6), "migration": _tally(migration_ddl), "tests": _tally(3000)},
            "total": _tally(migration_ddl + 3000),
            "wal": {"migration_bytes": wal_migration, "tests_bytes": 400_000, "total_bytes": wal_migration + 400_000,
                    "dbsize_growth_bytes": 1, "workers_complete": 2},
        }))
        out.append(path)
    return out


def _ceilings(tmp_path: Path, *, alarm_ddl: int | None = 1100, alarm_wal: int | None = 120_000, **over) -> Path:
    """Baselines 1000 DDL and 100,000 bytes per worker; per-test ceilings that today's reports meet exactly."""
    entry = {"bytes_tolerance": 0.05, "ddl_tolerance": 0.0, "wal_bytes_per_test": 10_000, "ddl_per_test": 75,
             WAL: 100_000, DDL: 1000, **over}
    if alarm_ddl is not None:
        entry[f"alarm_line_{DDL}"] = alarm_ddl
    if alarm_wal is not None:
        entry[f"alarm_line_{WAL}"] = alarm_wal
    path = tmp_path / "ddl_ceiling.toml"
    path.write_text("[python_unit]\n" + "".join(f"{k} = {v}\n" for k, v in entry.items()))
    return path


def _fan_in(tmp_path: Path, shards: list[Path], ceilings: Path, *extra: str) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "ddl_ratchet.py"), "fan-in", "--suite", "python_unit", "--shards", str(SHARDS),
         "--ceilings", str(ceilings), *extra, "--report", *map(str, shards)],
        cwd=REPO, capture_output=True, text=True, timeout=120, check=False)
    return proc.returncode, proc.stdout


def _lines(out: str) -> dict[str, dict]:
    parsed = [p for p in (rm.parse_report_line(ln) for ln in out.splitlines()) if p]
    return {p["name"]: p for p in parsed}


# ── the verdicts ─────────────────────────────────────────────────────────────────


def test_a_migration_at_or_below_the_baseline_is_ok_and_prints_a_value_line_for_each_alarmed_metric(tmp_path):
    code, out = _fan_in(tmp_path, _shards(tmp_path), _ceilings(tmp_path))
    assert code == 0, out
    lines = _lines(out)
    assert lines[f"ddl.{DDL}"] == {"name": f"ddl.{DDL}", "value": 1000, "baseline": 1000, "alarm_line": 1100, "verdict": "ok"}
    assert lines[f"ddl.{WAL}"] == {"name": f"ddl.{WAL}", "value": 100_000, "baseline": 100_000, "alarm_line": 120_000, "verdict": "ok"}
    assert "::warning" not in out


def test_a_rise_between_the_baseline_and_the_alarm_line_reports_and_passes(tmp_path):
    code, out = _fan_in(tmp_path, _shards(tmp_path, migration_ddl=2100, wal_migration=230_000), _ceilings(tmp_path))
    assert code == 0, out
    lines = _lines(out)
    assert lines[f"ddl.{DDL}"]["verdict"] == "report" and lines[f"ddl.{DDL}"]["value"] == 1050
    assert lines[f"ddl.{WAL}"]["verdict"] == "report" and lines[f"ddl.{WAL}"]["value"] == 115_000
    assert f"::warning title=ddl-ratchet::{DDL} 1050 is 50 above the baseline 1000 and within the alarm line 1100" in out
    assert "ABOVE" not in out


def test_exactly_on_the_alarm_line_passes_and_one_above_fails_naming_the_line(tmp_path):
    on_line, out = _fan_in(tmp_path, _shards(tmp_path, migration_ddl=2200), _ceilings(tmp_path))
    assert on_line == 0 and _lines(out)[f"ddl.{DDL}"]["verdict"] == "report"
    over, out = _fan_in(tmp_path, _shards(tmp_path, migration_ddl=2202), _ceilings(tmp_path))
    assert over == ratchet.EXIT_OVER, out
    assert _lines(out)[f"ddl.{DDL}"]["verdict"] == "fail", "a failing run still prints its value line"
    assert f"{DDL} 1101 is above the alarm line 1100 (baseline 1000, +101)" in out


def test_a_migration_wal_above_its_line_fails_on_its_own(tmp_path):
    code, out = _fan_in(tmp_path, _shards(tmp_path, wal_migration=250_000), _ceilings(tmp_path))
    assert code == ratchet.EXIT_OVER and f"{WAL} 125000 is above the alarm line 120000" in out
    assert _lines(out)[f"ddl.{DDL}"]["verdict"] == "ok"


def test_the_failure_says_a_rise_reports_and_the_line_is_sams_not_a_same_commit_bump(tmp_path):
    _, out = _fan_in(tmp_path, _shards(tmp_path, migration_ddl=2400), _ceilings(tmp_path))
    assert "alarm line is Sam's" in out and "reviewed commit" in out
    assert "same commit" not in out, "the old hint (a changeset bumps the ceiling in the same commit) is gone for an alarmed metric"


def test_the_per_test_ratio_ceilings_keep_gating_as_before(tmp_path):
    shards = _shards(tmp_path)
    code, out = _fan_in(tmp_path, shards, _ceilings(tmp_path, ddl_per_test=74))
    assert code == ratchet.EXIT_OVER and "ddl_per_test 75 is above the ceiling 74" in out
    code, out = _fan_in(tmp_path, shards, _ceilings(tmp_path, wal_bytes_per_test=9000))
    assert code == ratchet.EXIT_OVER and "wal_bytes_per_test" in out


def test_a_metric_with_no_alarm_key_keeps_the_old_rule(tmp_path):
    ceilings = _ceilings(tmp_path, alarm_ddl=None, alarm_wal=None)
    code, out = _fan_in(tmp_path, _shards(tmp_path, migration_ddl=2002), ceilings)
    assert code == ratchet.EXIT_OVER and "Liquibase changeset" in out, "the legacy hint stays where there is no alarm line"
    assert _lines(out) == {}, "and no value line: report mode is the alarm line"


def test_bytes_advisory_demotes_a_wal_breach_of_the_line_to_a_note_and_still_gates_ddl(tmp_path):
    ceilings = _ceilings(tmp_path)
    code, out = _fan_in(tmp_path, _shards(tmp_path, wal_migration=250_000), ceilings, "--bytes-advisory")
    assert code == 0 and "NOT GATED" in out and _lines(out)[f"ddl.{WAL}"]["verdict"] == "report"
    code, out = _fan_in(tmp_path, _shards(tmp_path, migration_ddl=2400), ceilings, "--bytes-advisory")
    assert code == ratchet.EXIT_OVER


@pytest.mark.parametrize(("key", "value"), [(f"alarm_line_{DDL}", 999), (f"alarm_line_{DDL}", 1000.5), (f"alarm_line_{DDL}", "true"),
                                            (f"alarm_line_{WAL}", 99_999), (f"alarm_line_{WAL}", 0)])
def test_an_alarm_line_below_its_baseline_or_not_an_integer_is_not_comparable(tmp_path, key, value):
    ceilings = _ceilings(tmp_path)
    text = ceilings.read_text()
    old = next(ln for ln in text.splitlines() if ln.startswith(key))
    ceilings.write_text(text.replace(old, f"{key} = {value}"))
    code, out = _fan_in(tmp_path, _shards(tmp_path), ceilings)
    assert code == ratchet.EXIT_NOT_COMPARABLE and key in out, out


def test_advisory_still_exits_zero_and_still_prints_the_lines(tmp_path):
    code, out = _fan_in(tmp_path, _shards(tmp_path, migration_ddl=2400), _ceilings(tmp_path), "--advisory")
    assert code == 0 and _lines(out)[f"ddl.{DDL}"]["verdict"] == "fail" and "ADVISORY: this would exit 10" in out


# ── the history and the summary ──────────────────────────────────────────────────


def test_the_history_gives_the_delta_and_the_trend_of_both_metrics_in_one_file(tmp_path):
    history = tmp_path / "h" / "ddl-history.json"
    ceilings = _ceilings(tmp_path)
    seen = []
    for i, (ddl, wal) in enumerate(((2000, 200_000), (2040, 210_000), (2100, 230_000))):
        code, out = _fan_in(tmp_path, _shards(tmp_path, migration_ddl=ddl, wal_migration=wal, tag=str(i)), ceilings,
                            "--history", str(history), "--label", f"sha{i}")
        assert code == 0, out
        seen.append(_lines(out))
    assert "delta=n/a trend(10)=n/a (no earlier run recorded)" in _fan_in(tmp_path, _shards(tmp_path, tag="x"), ceilings, "--history", str(tmp_path / "fresh.json"))[1]
    rows = json.loads(history.read_text())
    assert [(r["label"], r[DDL], r[WAL]) for r in rows] == [("sha0", 1000, 100_000), ("sha1", 1020, 105_000), ("sha2", 1050, 115_000)]
    last = next(ln for ln in out.splitlines() if ln.startswith(f"ddl.{DDL} "))
    assert "delta=+30 trend(10)=+50 over 3 runs" in last
    last_wal = next(ln for ln in out.splitlines() if ln.startswith(f"ddl.{WAL} "))
    assert "delta=+10000 trend(10)=+15000 over 3 runs" in last_wal


def test_a_rerun_of_one_commit_replaces_its_entry_and_a_corrupt_history_is_no_history(tmp_path):
    history = tmp_path / "history.json"
    ceilings = _ceilings(tmp_path)
    _fan_in(tmp_path, _shards(tmp_path), ceilings, "--history", str(history), "--label", "a")
    _fan_in(tmp_path, _shards(tmp_path, migration_ddl=2040), ceilings, "--history", str(history), "--label", "b")
    _fan_in(tmp_path, _shards(tmp_path, migration_ddl=2060), ceilings, "--history", str(history), "--label", "b")
    assert [(r["label"], r[DDL]) for r in json.loads(history.read_text())] == [("a", 1000), ("b", 1030)]
    history.write_text("not json")
    code, out = _fan_in(tmp_path, _shards(tmp_path), ceilings, "--history", str(history), "--label", "c")
    assert code == 0 and "trend(10)=n/a" in out and [r["label"] for r in json.loads(history.read_text())] == ["c"]


def test_a_failed_comparison_is_recorded_so_the_next_trend_shows_it(tmp_path):
    history = tmp_path / "history.json"
    code, _ = _fan_in(tmp_path, _shards(tmp_path, migration_ddl=2400), _ceilings(tmp_path), "--history", str(history), "--label", "a")
    assert code == ratchet.EXIT_OVER and json.loads(history.read_text())[0][DDL] == 1200


def test_the_summary_carries_a_block_for_each_alarmed_metric(tmp_path):
    summary = tmp_path / "summary.md"
    _fan_in(tmp_path, _shards(tmp_path), _ceilings(tmp_path), "--summary", str(summary))
    text = summary.read_text()
    assert f"ddl.{DDL} value=1000" in text and f"ddl.{WAL} value=100000" in text and text.count("Recorded runs, oldest first") == 2


def test_an_unreadable_measurement_prints_no_value_line_and_writes_no_history(tmp_path):
    history = tmp_path / "history.json"
    code, out = _fan_in(tmp_path, _shards(tmp_path)[:2], _ceilings(tmp_path), "--history", str(history))
    assert code == ratchet.EXIT_NOT_COMPARABLE and _lines(out) == {} and not history.exists()


# ── the committed line and the wiring ────────────────────────────────────────────


def test_the_committed_ceiling_file_carries_sams_alarm_lines_and_says_a_rise_reports():
    section = tomllib.loads(CEILINGS.read_text(encoding="utf-8"))["python_unit"]
    assert section[f"alarm_line_{DDL}"] == 3450 and section[f"alarm_line_{WAL}"] == 15_500_000, "Sam's lines (2026-11-28)"
    assert section[DDL] <= 3450 and section[WAL] <= 15_500_000
    assert section[WAL] == 13_999_204, "Sam's baseline (2026-11-28): the value measured on CI 46123695176, so the check stops reporting a standing rise"
    assert not any(k.startswith("alarm_line_") and k not in (f"alarm_line_{DDL}", f"alarm_line_{WAL}") for k in section), \
        "the per-test ratio ceilings keep gating: no alarm line on them"
    head = " ".join(CEILINGS.read_text(encoding="utf-8").split("\n[python_unit]\n")[0].replace("#", " ").split())
    assert "bumps migration_ddl_per_worker" not in head and "alarm line" in head


def test_the_agents_file_says_a_changeset_reports_and_the_line_is_sams():
    text = (REPO / "tests" / "AGENTS.md").read_text(encoding="utf-8")
    assert "bumps `migration_ddl_per_worker`" not in text, "the same-commit bump rule is retired: a rise reports"
    assert "alarm_line_migration_ddl_per_worker" in text and "3450" in text


def _gate_module():
    spec = importlib.util.spec_from_file_location("ci_gate_fan_in_ddl", REPO / "scripts" / "ci_gate_fan_in.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["ci_gate_fan_in_ddl"] = module
    spec.loader.exec_module(module)
    return module


def test_the_gate_script_forwards_the_ddl_history_and_summary_to_the_ddl_check_alone():
    module = _gate_module()
    base = ["--reports-dir", "r", "--suite", "python_unit", "--shards", "6"]
    ddl, touch, collection = module.build_checks(module.parse_args([*base, "--bytes-advisory", "--ddl-history", "h/ddl.json", "--ddl-summary", "s.md"]))
    assert ddl.argv[-5:] == ["--bytes-advisory", "--history", "h/ddl.json", "--summary", "s.md"], ddl.argv
    assert "--history" not in touch.argv and "--history" not in collection.argv
    bare = module.build_checks(module.parse_args(base))[0]
    assert "--history" not in bare.argv and "--summary" not in bare.argv


def test_the_workflow_hands_the_ddl_fan_in_its_history_beside_the_storage_touch_one():
    doc = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))
    steps = doc["jobs"]["pytest-gate"]["steps"]
    run = str(next(s for s in steps if "scripts/ci_gate_fan_in.py" in str(s.get("run", "")))["run"])
    tail = run.rsplit("}}", 1)[1]
    assert "--ddl-history storage-touch-history/ddl-history.json" in tail and '--ddl-summary "$GITHUB_STEP_SUMMARY"' in tail
    # the one restored and saved cache directory carries both files
    restore = next(s for s in steps if s.get("name") == "Restore the storage-touch history")
    assert restore["with"]["path"] == "storage-touch-history"
