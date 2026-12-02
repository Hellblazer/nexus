# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/git_target_soak_report.py (nexus-h0krx.2), the soak's live-ness gaps that were hand checks: a late first line (G-A), an
oracle.log missing lines (G-B), the routing-event drop meter (G-C), guard crashes (G-D), skipped oracle lines (G-E), the --primary
filter's blind spot (G-F) and the soak's own canary lines. Rows, an in-memory oracle.log or a tmp_path one, and the drop meter through
its env var; no engine, a fixed clock."""
from __future__ import annotations

import json
from datetime import timedelta

import git_target_soak_report as soak
import pytest
from test_git_target_soak_report import NOW, SINCE, full_soak, live_oracle, log_of, log_rec, mem_log, oracle_reason, report, row

STAMP = "%Y-%m-%dT%H:%M:%SZ"


@pytest.fixture(autouse=True)
def _no_ambient_logs(monkeypatch, tmp_path):
    monkeypatch.setattr(soak, "default_oracle_log", lambda: (None, "no log in tests"))
    monkeypatch.setenv(soak.DROP_ENV, str(tmp_path / "no-such-dropped-writes.jsonl"))
    monkeypatch.delenv("NEXUS_CONFIG_DIR", raising=False)


def drop(days_ago: float = 1.0, rule: str | None = soak.RULE, hook: str | None = "routing_events", outcome: str = "target:target_deny_A") -> dict:
    """One record as ``_record_dropped_routing_event`` writes it."""
    rec: dict = {"ts": (NOW - timedelta(days=days_ago)).strftime(STAMP), "collection": "", "rows": 1, "error": "connection refused", "cause": "connect"}
    if hook is not None:
        rec["hook"] = hook
    if rule:
        rec["rule"], rec["outcome"] = rule, outcome
    return rec


def meter_of(tmp_path, recs=(), raw=()) -> dict:
    path = tmp_path / "dropped_writes.jsonl"
    path.write_text("\n".join([json.dumps(r) for r in recs] + list(raw)) + "\n", encoding="utf-8")
    return soak.read_drop_meter(str(path))


def passing(**kw) -> dict:
    """A soak that MEETS the bar with nothing else in the way: the baseline each withholding case changes one thing of."""
    rep = report(full_soak(), oracle_log=mem_log(), **kw)
    assert "MEETS the bar" in rep["verdict"], rep["verdict"]
    return rep


# ---- G-A: the flip was live from --since -----------------------------------------------------------------------------------------------

def test_the_first_target_line_delay_is_reported_and_a_late_first_line_withholds_the_pass():
    late = [row("target:target_deny_A", days_ago=10.0)] + [r for r in full_soak() if r["outcome"] != "target:target_deny_A"]
    rep = report(late, oracle_log=mem_log())
    assert rep["first_line_delay"] == timedelta(days=4) and rep["late_start"] is True
    text = soak.render(rep)
    assert "first target-mode line came 4.00 days after --since" in text and "WARNING: the first target-mode line is more than 1 day after --since" in text
    assert "MEETS" not in text and "the flip was not live" in rep["verdict"] and "not a pass" in rep["verdict"]
    assert soak.render(passing()).count("WARNING: the first target-mode line") == 0


def test_a_first_line_exactly_one_day_after_since_is_not_late_and_one_second_more_is():
    on_time = report([row("target:target_deny_A", days_ago=13.0), live_oracle()], oracle_log=mem_log())
    assert on_time["late_start"] is False and "MEETS the bar" in on_time["verdict"]
    one_second = {**row("target:target_deny_A"), "ts": (SINCE + timedelta(days=1, seconds=1)).isoformat()}
    assert report([one_second, live_oracle()], oracle_log=mem_log())["late_start"] is True


def test_the_days_in_the_window_with_no_target_line_are_listed():
    rep = report([row("target:target_deny_A", days_ago=13.5), row("target:target_deny_A", days_ago=2.5)])
    zero = rep["days_without_target_lines"]
    assert len(zero) == 13 and "2026-12-02" not in zero and "2026-12-13" not in zero and "2026-12-01" in zero  # 15 calendar days touched, 2 with a line
    assert "days with no target-mode line (13): 2026-12-01, 2026-12-03" in soak.render(rep)


def test_a_complete_window_lists_no_empty_days():
    rows = [row("target:target_deny_A", days_ago=13.75)] + [row("target:target_deny_A", days_ago=d + 0.2) for d in range(14)]  # one line on each of 15 days
    rep = report(rows)
    assert rep["days_without_target_lines"] == [] and "days with no target-mode line" not in soak.render(rep)


# ---- G-B: oracle.log holds a line for every routing oracle row -------------------------------------------------------------------------

def test_a_routing_oracle_line_with_no_oracle_log_match_warns_and_withholds_the_pass(tmp_path):
    log = log_of(tmp_path, [log_rec(session="elsewhere")])  # a log that has other lines but not the routing row's
    rep = report(full_soak(), oracle_log=log)
    assert rep["oracle_counts_all"]["routing_only"] == 1
    text = soak.render(rep)
    assert "WARNING: 1 routing oracle_candidate rows have no oracle.log line: oracle.log on this host is missing lines" in text
    assert "MEETS" not in text and "oracle.log on this host is missing lines" in rep["verdict"]
    assert f"oracle.log: 1 lines read ({log['path']})" in text


def test_a_log_that_was_not_read_leaves_every_routing_oracle_line_unmatched():
    rep = report(full_soak())
    assert "MEETS" not in soak.render(rep) and "oracle.log: not read" in soak.render(rep)


def test_a_matched_routing_line_gives_no_missing_line_warning(tmp_path):
    text = soak.render(report(full_soak(), oracle_log=log_of(tmp_path, [log_rec()])))
    assert "missing lines" not in text and "MEETS the bar" in text


def test_a_routing_only_line_filtered_out_by_primary_still_withholds_the_pass(tmp_path):
    log = log_of(tmp_path, [log_rec(primary="/repo"), log_rec(primary="/other", session="o")])
    rep = report([*full_soak(), row("target:oracle_candidate", session="gone", reason=oracle_reason(primary="/other"))], oracle_log=log, primary="/repo")
    assert "MEETS" not in rep["verdict"] and rep["oracle_counts_all"]["routing_only"] == 1


# ---- G-C: the routing-event drop meter -------------------------------------------------------------------------------------------------

def test_the_drop_meter_path_follows_the_env_then_the_config_dir_then_the_account_home():
    assert soak.drop_meter_path({soak.DROP_ENV: " /x/d.jsonl ", "NEXUS_CONFIG_DIR": "/cfg"}) == ("/x/d.jsonl", "")
    assert soak.drop_meter_path({"NEXUS_CONFIG_DIR": "/cfg"}) == ("/cfg/dropped_writes.jsonl", "")
    path, why = soak.drop_meter_path({})
    assert (path is None and why == "no account home") or (path is not None and path.endswith("/.config/nexus/dropped_writes.jsonl"))


def test_a_drop_of_the_rule_in_the_window_warns_and_withholds_the_pass(tmp_path):
    meter = meter_of(tmp_path, [drop(2.0), drop(3.0, outcome="target:oracle_candidate")])
    rep = report(full_soak(), oracle_log=mem_log(), drop_meter=meter)
    assert rep["drops_rule"] == 2 and dict(rep["drops_rule_outcomes"]) == {"target:target_deny_A": 1, "target:oracle_candidate": 1}
    text = soak.render(rep)
    assert f"WARNING: 2 routing events of {soak.RULE} were dropped before the engine" in text
    assert "MEETS" not in text and "dropped before the engine" in rep["verdict"]


def test_drops_of_other_rules_other_hooks_and_outside_the_window_are_not_the_rules(tmp_path):
    meter = meter_of(tmp_path, [drop(2.0, rule="some_other_rule"), drop(30.0), drop(-1.0), drop(2.0, rule=None, hook="t2_write"),
                                drop(2.0, rule=None), drop(2.5, rule=None, hook=None)])
    rep = report(full_soak(), oracle_log=mem_log(), drop_meter=meter)
    assert rep["drops_rule"] == 0 and rep["drops_no_rule"] == 2
    assert "MEETS the bar" in rep["verdict"]
    assert "drops of subagent_git_write_requires_orchestrator in the window: 0; drops with no rule in the window: 2" in soak.render(rep)


def test_a_missing_drop_meter_prints_not_found_and_is_not_an_error(tmp_path):
    rep = report(full_soak(), oracle_log=mem_log(), drop_meter=soak.read_drop_meter(str(tmp_path / "nope.jsonl")))
    assert rep["drop_meter"]["status"] == "not found"
    text = soak.render(rep)
    assert "drop meter: not found" in text and "MEETS the bar" in text
    assert "drop meter: not found" in soak.render(report(full_soak(), oracle_log=mem_log()))


def test_drop_meter_lines_that_cannot_be_read_withhold_the_pass_and_the_verdict_names_it(tmp_path):
    meter = meter_of(tmp_path, [drop(2.0, rule="other")], raw=["not json", '{"ts": "garbage"}', "[1]"])
    assert meter["bad"] == 3 and meter["lines"] == 4
    rep = report(full_soak(), oracle_log=mem_log(), drop_meter=meter)
    text = soak.render(rep)
    assert "WARNING: 3 drop meter lines could not be read" in text and "MEETS" not in text
    assert "3 drop meter lines could not be read" in rep["verdict"] and "not a pass" in rep["verdict"]
    assert "MEETS the bar" in report(full_soak(), oracle_log=mem_log(), drop_meter=meter_of(tmp_path, [drop(2.0, rule="other")]))["verdict"]


def test_main_reads_the_drop_meter_from_the_env_var(tmp_path, monkeypatch, capsys):
    rows = tmp_path / "rows.json"
    rows.write_text(json.dumps(full_soak()), encoding="utf-8")
    log = log_of(tmp_path, [log_rec()])
    args = ["--since", SINCE.isoformat(), "--rows-json", str(rows), "--oracle-log", log["path"]]
    assert soak.main(args, now=NOW) == 0
    clean = capsys.readouterr().out
    assert "drop meter: not found" in clean and "MEETS the bar" in clean
    meter = tmp_path / "meter.jsonl"
    meter.write_text(json.dumps(drop(2.0)) + "\n", encoding="utf-8")
    monkeypatch.setenv(soak.DROP_ENV, str(meter))
    assert soak.main(args, now=NOW) == 0
    dropped = capsys.readouterr().out
    assert f"drop meter: 1 lines read ({meter})" in dropped and "MEETS" not in dropped and "WARNING: 1 routing events" in dropped
    monkeypatch.delenv(soak.DROP_ENV)
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / soak.DROP_NAME).write_text(json.dumps(drop(2.0)) + "\n", encoding="utf-8")
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(cfg))
    assert soak.main(args, now=NOW) == 0
    assert f"drop meter: 1 lines read ({cfg / soak.DROP_NAME})" in capsys.readouterr().out


# ---- G-D: guard crashes ---------------------------------------------------------------------------------------------------------------

def test_crash_allow_and_crash_deny_are_counted_apart_and_warn_without_withholding_the_pass():
    crashes = [row("target:target_crash_allow", days_ago=2.0, session="a"), row("target:target_crash_allow", days_ago=3.0, session="b"),
               row("target:target_deny_CRASH", days_ago=2.0, session="c"), row("strict:target_crash_allow", days_ago=2.0),
               row("target:target_crash_allow", days_ago=2.0, rule="some_other_rule")]
    clean = passing()
    rep = report(full_soak() + crashes, oracle_log=mem_log())
    assert (rep["crash_allow"], rep["crash_deny"]) == (2, 1)
    assert rep["denials"] == clean["denials"] + 1 and rep["by_row"]["CRASH"] == 1  # crash_deny is a denial, crash_allow is not
    text = soak.render(rep)
    assert "guard crashes: target:target_deny_CRASH 1 (counted above as a denial), target:target_crash_allow 2 (not a denial)" in text
    assert "WARNING: the guard crashed under target" in text and "MEETS the bar" in text
    assert "guard crashes: target:target_deny_CRASH 0" in soak.render(clean) and "WARNING: the guard crashed" not in soak.render(clean)


# ---- G-E: skipped oracle lines per day, and the days to review by hand -----------------------------------------------------------------

def test_oracle_skipped_lines_are_counted_per_day_and_the_days_with_either_problem_are_listed():
    rows = [row("target:oracle_skipped", days_ago=3.2), row("target:oracle_skipped", days_ago=3.1), row("strict:oracle_skipped", days_ago=9.0),
            row(soak.ORACLE_ERROR, days_ago=5.25, reason="SpawnFailed"), row(soak.ORACLE_ERROR, days_ago=3.2, reason="SpawnFailed")]
    rep = report(full_soak() + rows)
    assert dict(rep["oracle_skips_per_day"])["2026-12-12"] == 2 and sum(n for _, n in rep["oracle_skips_per_day"]) == 2
    assert rep["review_days"] == ["2026-12-10", "2026-12-12"]
    text = soak.render(rep)
    assert "oracle_skipped lines (the oracle ran out of time on a call): 2 on 1 days" in text and "per day: 2026-12-12 2" in text
    assert "review by hand (a day with oracle_error or oracle_skipped): 2026-12-10, 2026-12-12" in text


def test_a_window_with_neither_has_no_review_list():
    rep = report(full_soak())
    assert rep["review_days"] == [] and "review by hand" not in soak.render(rep)
    assert "oracle_skipped lines (the oracle ran out of time on a call): 0 on 0 days" in soak.render(rep)


# ---- G-F: --primary shows what it filtered ---------------------------------------------------------------------------------------------

def test_primary_prints_unfiltered_totals_and_the_spellings_seen_in_the_oracle_log(tmp_path):
    log = log_of(tmp_path, [log_rec(primary="/repo", session="a"), log_rec(primary="/repo", session="b"), log_rec(primary="/repo/", session="c"),
                            log_rec(primary=None, session="d")])
    routing = [row("target:oracle_candidate", session="a", reason=oracle_reason(primary="/repo"))]
    rep = report(routing, oracle_log=log, primary="/repo")
    assert (len(rep["oracle"]), rep["oracle_all"], rep["routing_rows"], rep["routing_rows_all"]) == (3, 4, 1, 1)
    assert rep["primary_spellings"] == [("/repo", 2), ("(none)", 1), ("/repo/", 1)]
    text = soak.render(rep)
    assert "oracle lines: 3 kept, 4 unfiltered; routing rows: 1 kept, 1 unfiltered" in text
    assert "primaries seen in oracle.log: /repo x2, (none) x1, /repo/ x1" in text and "matched nothing" not in text


def test_a_primary_that_keeps_nothing_while_lines_exist_warns_with_the_spellings_seen(tmp_path):
    log = log_of(tmp_path, [log_rec(primary="/Users/x/repo", session="a"), log_rec(primary="/Users/x/repo", session="b")])
    rep = report([], oracle_log=log, primary="/Users/x/repo-wrong")
    assert rep["primary_matched_nothing"] is True and rep["oracle"] == [] and rep["oracle_all"] == 2
    assert "WARNING: --primary matched nothing: check its spelling against /Users/x/repo" in soak.render(rep)
    assert report([], oracle_log=log_of(tmp_path, []), primary="/x")["primary_matched_nothing"] is False  # nothing to match: not this warning


def test_without_primary_the_unfiltered_block_is_not_printed(tmp_path):
    text = soak.render(report([], oracle_log=log_of(tmp_path, [log_rec()])))
    assert "unfiltered" not in text and "primaries seen" not in text


# ---- the soak's own canary lines -------------------------------------------------------------------------------------------------------

def test_canary_lines_are_counted_and_left_out_of_the_denial_and_oracle_totals(tmp_path):
    canary = [row("target:target_deny_A", days_ago=2.0, session="canary-1"), row("target:target_deny_CRASH", days_ago=2.0, session="canary-1"),
              row("target:oracle_candidate", days_ago=2.0, session="canary-2", reason=oracle_reason(candidate="git add canary")),
              row("target:oracle_skipped", days_ago=2.0, session="canary-3"), row(soak.ORACLE_ERROR, days_ago=2.0, session="canary-3", reason="x"),
              row("target:target_crash_allow", days_ago=2.0, session="canary-4")]
    log = log_of(tmp_path, [log_rec(), log_rec(session="canary-5", candidate_command="git add canary")])
    clean = report(full_soak(), oracle_log=mem_log())
    rep = report(full_soak() + canary, oracle_log=log)
    assert rep["canary_routing"] == 6 and rep["canary_log"] == 1 and rep["canary_excluded"] == 7
    for key in ("denials", "oracle_skips", "oracle_errors", "crash_allow", "crash_deny"):
        assert rep[key] == clean[key], key
    assert len(rep["oracle"]) == len(clean["oracle"]) == 1 and rep["by_row"] == clean["by_row"]
    assert "excluded from the denial and oracle totals: 7 (routing 6, oracle.log 1)" in soak.render(rep)
    assert "excluded from the denial and oracle totals: 0 (routing 0, oracle.log 0)" in soak.render(clean)


def test_a_session_that_only_contains_canary_is_not_a_canary():
    rep = report([row("target:target_deny_A", session="not-canary-1"), row("target:target_deny_A", session="canary")])
    assert rep["denials"] == 2 and rep["canary_excluded"] == 0


def test_canary_lines_are_not_the_first_target_line_and_make_no_day_a_day_with_a_line():
    rows = [row("target:target_deny_A", days_ago=13.9, session="canary-1"), row("target:target_deny_A", days_ago=2.5, session="real")]
    rep = report(rows)
    assert rep["first_target_line"] == NOW - timedelta(days=2.5) and rep["late_start"] is True
    assert rep["days_with_target_lines"] == ["2026-12-13"] and "2026-12-01" in rep["days_without_target_lines"] and len(rep["days_without_target_lines"]) == 14
    assert rep["target_rows"] == 1 and rep["canary_excluded"] == 1
    only = report([row("target:target_deny_A", days_ago=2.0, session="canary-1")])
    assert only["first_target_line"] is None and only["days_with_target_lines"] == [] and only["target_rows"] == 0 and only["canary_excluded"] == 1
    assert "NO DATA" in only["verdict"] and "WARNING: no target-mode line" in soak.render(only)
    assert "rows read in window: 0, of which target-mode lines of this rule: 0" in soak.render(only)
