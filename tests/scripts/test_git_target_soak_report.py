# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/git_target_soak_report.py (nexus-h0krx.2): the RDR-260 Phase 2 soak counts, from fixture routing_events rows. No engine is
read; every case builds the rows the guard writes (conexus/hooks/scripts/routing/_git_target_gate.py and _git_target_oracle.py)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import git_target_soak_report as soak
import pytest

REPO = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
SINCE = NOW - timedelta(days=14)


def row(outcome: str, *, days_ago: float = 1.0, rule: str = soak.RULE, session: str = "s1", command: str = "git commit -m x",
        reason: str = "r") -> dict:
    return {"ts": (NOW - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z"), "rule": rule, "outcome": outcome,
            "session_id": session, "tool_name": "Bash", "command_fragment": command, "escape_reason": reason}


def oracle_reason(changed=("head",), candidate="git commit -m y", old_scan="allow") -> str:
    return json.dumps({"event": "candidate", "changed": list(changed), "candidate_command": candidate, "old_scan": old_scan})


def report(rows, **kw):
    return soak.build_report(rows, SINCE, NOW, **kw)


# ---- only mode target counts --------------------------------------------------------------------------------------------------------

def test_a_strict_or_seatbelt_row_is_not_counted_as_a_target_denial():
    rows = [row("target:target_deny_A"), row("strict:target_deny_A"), row("seatbelt:target_deny_A"), row("strict:target_deny_B"),
            row("deny"), row("allow"), row("escape")]
    assert report(rows)["denials"] == 1


def test_a_strict_oracle_line_is_not_counted_and_a_target_one_is():
    rows = [row("strict:oracle_candidate", reason=oracle_reason()), row("seatbelt:oracle_candidate", reason=oracle_reason()),
            row("target:oracle_candidate", reason=oracle_reason())]
    assert len(report(rows)["oracle"]) == 1


def test_another_rule_with_a_target_prefixed_outcome_is_not_counted():
    assert report([row("target:target_deny_A", rule="some_other_rule")])["denials"] == 0


def test_a_mode_that_only_starts_with_target_is_not_target():
    assert report([row("targeted:target_deny_A"), row("target_deny_A")])["denials"] == 0


def test_target_denials_split_by_row():
    rep = report([row("target:target_deny_A"), row("target:target_deny_A"), row("target:target_deny_C")])
    assert rep["by_row"] == {"A": 2, "C": 1}


def test_the_outcome_strings_are_the_ones_the_guard_writes():
    gate = (REPO / "conexus/hooks/scripts/routing/_git_target_gate.py").read_text(encoding="utf-8")
    oracle = (REPO / "conexus/hooks/scripts/routing/_git_target_oracle.py").read_text(encoding="utf-8")
    assert f'log(f"{{mode}}:{soak.DENY_PREFIX.split(":", 1)[1]}{{v.row}}"' in gate
    assert f'"{soak.ORACLE_CANDIDATE}"' in oracle and f'"{soak.ORACLE_SKIPPED}"' in oracle
    assert f'rule="{soak.RULE}"' in gate


# ---- the window and the average -----------------------------------------------------------------------------------------------------

def test_rows_outside_the_window_are_dropped():
    rows = [row("target:target_deny_A", days_ago=1), row("target:target_deny_A", days_ago=20), row("target:target_deny_A", days_ago=-1)]
    assert report(rows)["denials"] == 1


def test_a_row_with_an_unreadable_ts_is_dropped_not_fatal():
    bad = row("target:target_deny_A")
    bad["ts"] = "not a time"
    assert report([bad, row("target:target_deny_A")])["denials"] == 1


def test_per_day_counts_include_empty_days_and_the_average_is_over_the_window():
    rows = [row("target:target_deny_A", days_ago=13.5)] * 28 + [row("target:target_deny_A", days_ago=0.5)] * 14
    rep = report(rows)
    assert rep["window_days"] == 14
    assert len(rep["per_day"]) == 15  # 12:00 to 12:00 touches 15 calendar days
    assert sum(n for _, n in rep["per_day"]) == 42
    assert sum(1 for _, n in rep["per_day"] if n == 0) == 13
    assert rep["average_per_day"] == pytest.approx(42 / 14)
    assert "MEETS" in soak.render(rep)


def test_the_bar_is_strict_less_than_ten_a_day():
    at_bar = [row("target:target_deny_A", days_ago=(i % 14) + 0.1) for i in range(140)]
    rep = report(at_bar)
    assert rep["average_per_day"] == 10.0
    assert "FAILS" in soak.render(rep)
    assert "MEETS" in soak.render(report(at_bar[:139]))


def test_a_strict_flood_does_not_move_the_average():
    rows = [row("strict:target_deny_A", days_ago=(i % 14) + 0.1) for i in range(500)] + [row("target:target_deny_A")]
    rep = report(rows)
    assert rep["denials"] == 1
    assert rep["average_per_day"] == pytest.approx(1 / 14)


def test_a_soak_that_began_inside_the_window_is_flagged():
    rep = report([row("target:target_deny_A", days_ago=3), row("target:target_deny_A", days_ago=1)])
    assert rep["days_on_target"] == 3
    assert "WARNING: only 3 of the 14 days" in soak.render(rep)


def test_no_target_line_at_all_is_flagged():
    rep = report([row("strict:target_deny_A"), row("deny")])
    assert rep["denials"] == 0 and rep["days_on_target"] == 0
    text = soak.render(rep)
    assert "WARNING: no target-mode line" in text and "NO DATA" in text and "MEETS" not in text


def test_day_buckets_follow_the_zone():
    r = {**row("target:target_deny_A"), "ts": "2026-12-10T03:00:00Z"}  # Dec 9 in Los Angeles
    la = soak.build_report([r], SINCE, NOW, zone=ZoneInfo("America/Los_Angeles"))
    assert dict(la["per_day"])["2026-12-09"] == 1
    assert dict(report([r])["per_day"])["2026-12-10"] == 1


# ---- the seeded sample --------------------------------------------------------------------------------------------------------------

def _denials(n: int) -> list[dict]:
    return [row("target:target_deny_A", days_ago=(i % 13) + 0.2, command=f"git commit -m {i}", session=f"s{i % 5}") for i in range(n)]


def test_the_sample_is_fifty_when_there_are_more_and_all_when_fewer():
    assert len(report(_denials(200), seed=7)["sample"]) == 50
    assert len(report(_denials(30), seed=7)["sample"]) == 30
    assert report([], seed=7)["sample"] == []


def test_the_same_seed_gives_the_same_sample_whatever_the_row_order():
    rows = _denials(200)
    a = report(rows, seed=42)["sample"]
    b = report(list(reversed(rows)), seed=42)["sample"]
    assert a == b
    assert a != report(rows, seed=43)["sample"]


def test_the_sample_holds_only_target_denials_without_repeats():
    rows = _denials(120) + [row("strict:target_deny_A", command=f"strict {i}") for i in range(120)] + [row("target:oracle_candidate")]
    sample = report(rows, seed=1)["sample"]
    assert len(sample) == 50 and len({s["command"] for s in sample}) == 50
    assert all(s["command"].startswith("git commit") for s in sample)


def test_no_seed_draws_no_sample_and_says_so_and_the_seed_is_printed_when_given():
    assert report(_denials(10))["sample"] is None
    assert "pass --seed" in soak.render(report(_denials(10)))
    assert "seed 20261201" in soak.render(report(_denials(10), seed=20261201))


def test_a_sample_size_override_is_respected():
    assert len(report(_denials(100), seed=3, sample_size=5)["sample"]) == 5


# ---- the oracle lines ---------------------------------------------------------------------------------------------------------------

def test_oracle_lines_carry_ts_session_command_changed_and_the_old_scan():
    rep = report([row("target:oracle_candidate", session="sx", command="git status", reason=oracle_reason(("head", "index"), "git reset HEAD~1", "deny"))])
    (o,) = rep["oracle"]
    assert (o["session"], o["command"], o["changed"], o["candidate_command"], o["old_scan"], o["truncated"]) == (
        "sx", "git status", ["head", "index"], "git reset HEAD~1", "deny", False)
    text = soak.render(rep)
    assert "git reset HEAD~1" in text and "head, index" in text and "old scan: deny" in text


def test_an_oracle_reason_cut_at_the_writers_300_characters_is_read_by_pattern():
    reason = oracle_reason(("stash",), "git stash push -m " + "x" * 400, None)[:300]
    o = soak.parse_oracle(reason)
    assert o["truncated"] is True and o["changed"] == ["stash"] and o["event"] == "candidate"
    assert o["candidate_command"].startswith("git stash push")


def test_a_format_skew_line_is_listed_with_no_changed_parts():
    (o,) = report([row("target:oracle_candidate", reason=json.dumps({"event": "format-skew"}))])["oracle"]
    assert o["event"] == "format-skew" and o["changed"] == []


def test_skipped_oracle_runs_are_counted_apart_from_the_lines():
    rep = report([row("target:oracle_skipped"), row("target:oracle_skipped"), row("strict:oracle_skipped"), row("target:oracle_candidate")])
    assert rep["oracle_skips"] == 2 and len(rep["oracle"]) == 1


def test_the_stop_time_lines_of_the_local_log_join_and_a_guard_call_candidate_does_not_double_count():
    stop = {"event": "candidate", "mode": "target", "changed": ["head"], "candidate_command": "git commit", "seen_by": "(subagent stop)",
            "session": "s9", "old_scan": None, "ts": (NOW - timedelta(days=2)).timestamp()}
    guard_call = {**stop, "seen_by": "git status"}
    strict = {**stop, "mode": "strict"}
    extra = soak.local_oracle_rows(json.dumps(r) for r in (stop, guard_call, strict))
    assert len(extra) == 1
    (o,) = report(extra)["oracle"]
    assert o["session"] == "s9" and o["source"] == "oracle.log" and o["changed"] == ["head"]


# ---- the command line ---------------------------------------------------------------------------------------------------------------

def test_main_reads_rows_from_a_file_and_prints_the_counts(tmp_path, capsys):
    path = tmp_path / "rows.json"
    path.write_text(json.dumps(_denials(20) + [row("strict:target_deny_A")] + [row("target:oracle_candidate", reason=oracle_reason())]), encoding="utf-8")
    assert soak.main(["--rows-json", str(path), "--seed", "5", "--sample-size", "4"], now=NOW) == 0
    out = capsys.readouterr().out
    assert "guard denials under target: 20" in out and "oracle lines under target: 1" in out and "seed 5" in out
    assert "MEETS the bar" in out


def test_main_exits_one_and_prints_no_zero_when_the_read_fails(tmp_path, capsys):
    assert soak.main(["--rows-json", str(tmp_path / "missing.json")], now=NOW) == 1
    captured = capsys.readouterr()
    assert "UNAVAILABLE" in captured.err and "denials" not in captured.out


def test_main_rejects_a_reversed_or_unreadable_window(capsys):
    assert soak.main(["--since", "2026-12-10", "--until", "2026-12-01"], now=NOW) == 2
    assert soak.main(["--since", "garbage"], now=NOW) == 2
    capsys.readouterr()
