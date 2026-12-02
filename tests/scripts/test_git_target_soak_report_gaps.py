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
    monkeypatch.setattr(soak, "account_home", lambda: str(tmp_path / "home"))


def drop(days_ago: float = 1.0, rule: str | None = soak.RULE, hook: str | None = "routing_events", outcome: str = "target:target_deny_A",
         session: str | None = None) -> dict:
    """One record as ``_record_dropped_routing_event`` writes it."""
    rec: dict = {"ts": (NOW - timedelta(days=days_ago)).strftime(STAMP), "collection": "", "rows": 1, "error": "connection refused", "cause": "connect"}
    if hook is not None:
        rec["hook"] = hook
    if rule:
        rec["rule"], rec["outcome"] = rule, outcome
    if session:
        rec["session_id"] = session
    return rec


def meter_of(tmp_path, recs=(), raw=(), name="dropped_writes.jsonl") -> dict:
    path = tmp_path / name
    path.write_text("\n".join([json.dumps(r) for r in recs] + list(raw)) + "\n", encoding="utf-8")
    return soak.read_drop_meters([str(path)])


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


def test_a_day_with_rows_of_the_rule_in_another_mode_and_no_target_line_withholds_the_pass():
    other = [row("strict:target_deny_A", days_ago=6.3), row("seatbelt:target_deny_A", days_ago=6.2), row("deny", days_ago=6.1), row("allow_escape", days_ago=9.5)]
    rep = report(full_soak() + other + [row("strict:target_deny_A", days_ago=3.4, rule="some_other_rule")], oracle_log=mem_log())
    # the other-mode rows sit on days that have a target line, so they are counted and printed but only a day with none withholds
    assert rep["silent_days"] == [] and "MEETS the bar" in rep["verdict"] and rep["other_mode_rows"] == 4
    gap = [r for r in full_soak() if not (5.5 < _days_ago(r) < 7.5)]  # no target line on the days of the 6.x-days-ago rows
    held = report(gap + other, oracle_log=mem_log())
    assert held["silent_days"], "the 6.x-days-ago rows sit on a day with no target line"
    text = soak.render(held)
    assert "rows of this rule in another mode (strict, seatbelt, the unprefixed outcomes): 4; per day: " in text
    assert "WARNING: " in text and "have rows of the rule in another mode and no target-mode line" in text and "MEETS" not in text
    assert "in another mode and no target-mode line" in held["verdict"] and "not a pass" in held["verdict"]


def _days_ago(r: dict) -> float:
    return (NOW - soak.parse_ts(r["ts"])) / timedelta(days=1)


def test_a_gap_day_with_no_row_of_any_mode_is_listed_but_does_not_by_itself_withhold():
    gap = [r for r in full_soak() if not (5.5 < _days_ago(r) < 7.5)]
    rep = report(gap, oracle_log=mem_log())
    assert rep["days_without_target_lines"] and rep["silent_days"] == [] and "MEETS the bar" in rep["verdict"]


def test_a_last_target_line_more_than_a_day_before_until_withholds_the_pass_and_exactly_a_day_does_not():
    died = [r for r in full_soak() if _days_ago(r) > 4]  # the guard stops 4+ days before --until
    rep = report(died + [live_oracle(days_ago=4.5)], oracle_log=mem_log())
    assert rep["early_end"] is True and rep["last_line_gap"] > timedelta(days=4)
    text = soak.render(rep)
    assert "WARNING: the last target-mode line (" in text and "more than 1 day before --until: the guard went quiet" in text
    assert "MEETS" not in text and "the guard went quiet" in rep["verdict"]
    edge = report([row("target:target_deny_A", days_ago=13.9), row("target:target_deny_A", days_ago=1.0), live_oracle(days_ago=1.0)], oracle_log=mem_log())
    assert edge["early_end"] is False and "MEETS the bar" in edge["verdict"]
    one_second = {**row("target:target_deny_A"), "ts": (NOW - timedelta(days=1, seconds=1)).isoformat()}
    assert report([row("target:target_deny_A", days_ago=13.9), one_second], oracle_log=mem_log())["early_end"] is True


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

def test_the_account_home_meter_is_always_read_and_the_env_and_config_dir_meters_are_added_when_set(tmp_path):
    home = str(tmp_path / "home" / ".config" / "nexus" / soak.DROP_NAME)
    assert soak.drop_meter_paths({}) == ([home], "")
    assert soak.drop_meter_paths({soak.DROP_ENV: " /x/d.jsonl ", "NEXUS_CONFIG_DIR": "/cfg"}) == ([home, "/x/d.jsonl", "/cfg/dropped_writes.jsonl"], "")
    assert soak.drop_meter_paths({"NEXUS_CONFIG_DIR": "/cfg"}) == ([home, "/cfg/dropped_writes.jsonl"], "")


def test_one_meter_reached_by_two_paths_is_read_once_and_with_no_home_the_others_still_are(tmp_path, monkeypatch):
    real = tmp_path / "home" / ".config" / "nexus"
    real.mkdir(parents=True)
    (real / soak.DROP_NAME).write_text("", encoding="utf-8")
    (tmp_path / "alias").symlink_to(real, target_is_directory=True)
    paths, _ = soak.drop_meter_paths({"NEXUS_CONFIG_DIR": str(tmp_path / "alias")})
    assert paths == [str(real / soak.DROP_NAME)]
    monkeypatch.setattr(soak, "account_home", lambda: None)
    assert soak.drop_meter_paths({"NEXUS_CONFIG_DIR": "/cfg"}) == (["/cfg/dropped_writes.jsonl"], "no account home")
    assert soak.drop_meter_paths({}) == ([], "no account home")


def test_a_drop_in_the_account_home_meter_is_found_though_the_reporter_names_another_config_dir(tmp_path, monkeypatch, capsys):
    """The poster child runs with NEXUS_CONFIG_DIR pinned to the account's .config/nexus; the reporter's own environment may differ."""
    home_meter = tmp_path / "home" / ".config" / "nexus" / soak.DROP_NAME
    home_meter.parent.mkdir(parents=True)
    home_meter.write_text(json.dumps(drop(2.0)) + "\n", encoding="utf-8")
    other = tmp_path / "other-config"
    other.mkdir()
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(other))
    rows = tmp_path / "rows.json"
    rows.write_text(json.dumps(full_soak()), encoding="utf-8")
    log = log_of(tmp_path, [log_rec()])
    assert soak.main(["--since", SINCE.isoformat(), "--rows-json", str(rows), "--oracle-log", log["path"]], now=NOW) == 0
    out = capsys.readouterr().out
    assert f"drop meter {home_meter}: 1 lines read" in out and f"drop meter {other / soak.DROP_NAME}: not found" in out
    assert "WARNING: 1 routing events" in out and "MEETS" not in out and "dropped before the engine" in out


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
    rep = report(full_soak(), oracle_log=mem_log(), drop_meter=soak.read_drop_meters([str(tmp_path / "nope.jsonl"), str(tmp_path / "nope2.jsonl")]))
    assert rep["drop_meter"]["status"] == "not found"
    text = soak.render(rep)
    assert f"drop meter: not found (tried {tmp_path / 'nope.jsonl'}, {tmp_path / 'nope2.jsonl'})" in text and "MEETS the bar" in text
    assert "drop meter: not found" in soak.render(report(full_soak(), oracle_log=mem_log()))
    assert soak.read_drop_meters([], "no account home")["why"] == "no account home"


def test_a_meter_that_exists_and_cannot_be_read_is_unreadable_not_not_found_and_withholds_the_pass(tmp_path):
    denied = tmp_path / "denied.jsonl"
    denied.write_text(json.dumps(drop(2.0)) + "\n", encoding="utf-8")
    denied.chmod(0)
    try:
        denied.read_bytes()
    except PermissionError:
        pass
    else:  # root reads it anyway: nothing to prove here
        denied.chmod(0o644)
        pytest.skip("the file is readable despite mode 0")
    meter = soak.read_drop_meters([str(denied)])
    assert meter["status"] == "unreadable" and meter["unreadable"] == 1 and "PermissionError" in meter["files"][0]["why"]
    rep = report(full_soak(), oracle_log=mem_log(), drop_meter=meter)
    text = soak.render(rep)
    assert f"drop meter {denied}: unreadable (PermissionError" in text and "WARNING: 1 drop meter files exist and cannot be read" in text
    assert "MEETS" not in text and "1 drop meter files unreadable" in rep["verdict"] and "not a pass" in rep["verdict"]
    denied.chmod(0o644)


def test_a_meter_that_is_not_utf8_or_is_a_directory_is_unreadable_without_a_traceback(tmp_path):
    binary = tmp_path / "binary.jsonl"
    binary.write_bytes(b'{"ts": "2026-12-10T00:00:00Z"}\n\xff\xfe\n')
    folder = tmp_path / "folder.jsonl"
    folder.mkdir()
    meter = soak.read_drop_meters([str(binary), str(folder)])
    assert [f["status"] for f in meter["files"]] == ["unreadable", "unreadable"] and meter["status"] == "unreadable"
    assert "UnicodeDecodeError" in meter["files"][0]["why"] and "IsADirectoryError" in meter["files"][1]["why"]
    assert "MEETS" not in report(full_soak(), oracle_log=mem_log(), drop_meter=meter)["verdict"]


def test_a_missing_file_next_to_a_read_one_is_not_unreadable(tmp_path):
    meter = soak.read_drop_meters([str(tmp_path / "nope.jsonl"), meter_of(tmp_path, [drop(2.0, rule="other")])["files"][0]["path"]])
    assert meter["status"] == "read" and meter["unreadable"] == 0
    assert "MEETS the bar" in report(full_soak(), oracle_log=mem_log(), drop_meter=meter)["verdict"]


def test_drop_meter_lines_that_cannot_be_read_withhold_the_pass_name_their_numbers_and_the_verdict_names_it(tmp_path):
    meter = meter_of(tmp_path, [drop(2.0, rule="other")], raw=["not json", '{"ts": "garbage"}', "[1]"])
    assert meter["bad"] == 3 and meter["lines"] == 4 and meter["files"][0]["bad_lines"] == [2, 3, 4]
    rep = report(full_soak(), oracle_log=mem_log(), drop_meter=meter)
    text = soak.render(rep)
    assert f"WARNING: {meter['path']}: 3 lines could not be read (not JSON, or no ts), line numbers 2, 3, 4" in text and "MEETS" not in text
    assert "3 drop meter lines could not be read" in rep["verdict"] and "not a pass" in rep["verdict"]
    assert "MEETS the bar" in report(full_soak(), oracle_log=mem_log(), drop_meter=meter_of(tmp_path, [drop(2.0, rule="other")]))["verdict"]


def test_main_reads_the_drop_meter_from_the_env_var(tmp_path, monkeypatch, capsys):
    rows = tmp_path / "rows.json"
    rows.write_text(json.dumps(full_soak()), encoding="utf-8")
    log = log_of(tmp_path, [log_rec()])
    args = ["--since", SINCE.isoformat(), "--rows-json", str(rows), "--oracle-log", log["path"]]
    assert soak.main(args, now=NOW) == 0
    clean = capsys.readouterr().out
    assert "drop meter: not found (tried " in clean and "MEETS the bar" in clean
    meter = tmp_path / "meter.jsonl"
    meter.write_text(json.dumps(drop(2.0)) + "\n", encoding="utf-8")
    monkeypatch.setenv(soak.DROP_ENV, str(meter))
    assert soak.main(args, now=NOW) == 0
    dropped = capsys.readouterr().out
    assert f"drop meter {meter}: 1 lines read" in dropped and "MEETS" not in dropped and "WARNING: 1 routing events" in dropped
    monkeypatch.delenv(soak.DROP_ENV)
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / soak.DROP_NAME).write_text(json.dumps(drop(2.0)) + "\n", encoding="utf-8")
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(cfg))
    assert soak.main(args, now=NOW) == 0
    assert f"drop meter {cfg / soak.DROP_NAME}: 1 lines read" in capsys.readouterr().out


def test_main_with_an_unreadable_meter_prints_the_cause_and_no_traceback(tmp_path, monkeypatch, capsys):
    meter = tmp_path / "binary.jsonl"
    meter.write_bytes(b"\xff\xfe\xfd\n")
    monkeypatch.setenv(soak.DROP_ENV, str(meter))
    rows = tmp_path / "rows.json"
    rows.write_text(json.dumps(full_soak()), encoding="utf-8")
    log = log_of(tmp_path, [log_rec()])
    assert soak.main(["--since", SINCE.isoformat(), "--rows-json", str(rows), "--oracle-log", log["path"]], now=NOW) == 0
    out = capsys.readouterr().out
    assert f"drop meter {meter}: unreadable (UnicodeDecodeError" in out and "MEETS" not in out and "Traceback" not in out
    assert "controls: withheld: 1 drop meter files unreadable" in out


# ---- G-D: guard crashes ---------------------------------------------------------------------------------------------------------------

def crash_rows() -> list[dict]:
    return [row("target:target_crash_allow", days_ago=2.0, session="", command="git commit -m ok", reason="KeyError: 'x'"),
            row("target:target_crash_allow", days_ago=3.0, session="", command="git add .", reason="OSError"),
            row("target:target_deny_CRASH", days_ago=2.0, session="", command="git push", reason="ValueError: y"),
            row("strict:target_crash_allow", days_ago=2.0), row("target:target_crash_allow", days_ago=2.0, rule="some_other_rule")]


def test_crash_lines_are_listed_counted_apart_and_withhold_the_pass_until_explained():
    clean = passing()
    rep = report(full_soak() + crash_rows(), oracle_log=mem_log())
    assert (rep["crash_allow"], rep["crash_deny"]) == (2, 1) and len(rep["crash_lines"]) == 3
    assert rep["denials"] == clean["denials"] + 1 and rep["by_row"]["CRASH"] == 1  # crash_deny is a denial, crash_allow is not
    text = soak.render(rep)
    assert "guard crashes: target:target_deny_CRASH 1 (counted above as a denial), target:target_crash_allow 2 (not a denial)" in text
    assert "  crash 2026-12-13 12:00:00 UTC  target:target_crash_allow  command: git commit -m ok  reason: KeyError: 'x'" in text
    assert "  crash 2026-12-13 12:00:00 UTC  target:target_deny_CRASH  command: git push  reason: ValueError: y" in text
    assert "  crash 2026-12-12 12:00:00 UTC  target:target_crash_allow  command: git add .  reason: OSError" in text
    assert "the pass is withheld until --crashes-explained is passed" in text and "MEETS" not in text
    assert "3 guard crash lines not explained" in rep["verdict"] and "not a pass" in rep["verdict"]
    assert "guard crashes: target:target_deny_CRASH 0" in soak.render(clean) and "WARNING: the guard crashed" not in soak.render(clean)


def test_crashes_explained_passes_the_crash_control_and_the_verdict_names_what_was_acknowledged():
    rep = report(full_soak() + crash_rows(), oracle_log=mem_log(), crashes_explained=True)
    assert "MEETS the bar" in rep["verdict"] and "--crashes-explained covers 3 crash lines" in rep["verdict"]
    text = soak.render(rep)
    assert "--crashes-explained says they have one." in text and "crash 2026-12-13" in text  # still listed
    assert text.splitlines()[-1] == "controls: all controls clear; quiet days to read by hand: 2026-12-02"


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
    lines = text.splitlines()
    verdict_at = lines.index(rep["verdict"])
    assert lines[verdict_at + 1].startswith("review by hand")  # the list sits directly under the verdict


def test_a_day_to_review_withholds_the_pass_until_reviewed_days_names_it():
    errors = [row(soak.ORACLE_ERROR, days_ago=3.2, reason="SpawnFailed"), row("target:oracle_skipped", days_ago=5.25)]
    held = report(full_soak() + errors, oracle_log=mem_log())
    assert held["review_days"] == ["2026-12-10", "2026-12-12"] and held["review_unacked"] == held["review_days"]
    assert "MEETS" not in held["verdict"] and "2 days with oracle_error or oracle_skipped not reviewed (2026-12-10, 2026-12-12" in held["verdict"]
    part = report(full_soak() + errors, oracle_log=mem_log(), reviewed_days=["2026-12-12"])
    assert part["review_unacked"] == ["2026-12-10"] and "MEETS" not in part["verdict"]
    assert "review by hand (a day with oracle_error or oracle_skipped): 2026-12-10, 2026-12-12 (reviewed)" in soak.render(part)
    done = report(full_soak() + errors, oracle_log=mem_log(), reviewed_days=["2026-12-10", " 2026-12-12 "])
    assert "MEETS the bar" in done["verdict"] and "--reviewed-days 2026-12-10,2026-12-12 covers the days 2026-12-10, 2026-12-12" in done["verdict"]
    assert soak.render(done).splitlines()[-1] == "controls: all controls clear; quiet days to read by hand: 2026-12-02"


def test_the_controls_line_lists_every_withheld_reason_and_says_all_clear_otherwise():
    both = report(full_soak() + crash_rows() + [row(soak.ORACLE_ERROR, days_ago=3.2, reason="x")], oracle_log=mem_log())
    last = soak.render(both).splitlines()[-1]
    assert last.startswith("controls: withheld: 3 guard crash lines not explained") and "; 1 days with oracle_error or oracle_skipped not reviewed" in last
    assert soak.render(passing()).splitlines()[-1] == "controls: all controls clear; quiet days to read by hand: 2026-12-02"
    every_day = [row("target:target_deny_A", days_ago=13.75)] + [row("target:target_deny_A", days_ago=d + 0.2) for d in range(14)] + [live_oracle(days_ago=0.3)]
    assert soak.render(report(every_day, oracle_log=mem_log())).splitlines()[-1] == "controls: all controls clear"
    # a verdict that is not a pass for another reason still lists the controls
    assert soak.render(report([row("target:target_deny_A", days_ago=2.0)])).splitlines()[-1].startswith("controls: withheld: ")


def test_the_controls_line_never_says_all_clear_under_an_unfinished_verdict():
    incomplete = soak.build_report([row("target:target_deny_A", days_ago=2.5), live_oracle()], NOW - timedelta(days=3), NOW, oracle_log=mem_log())
    assert "INCOMPLETE" in incomplete["verdict"] and incomplete["withheld"] == []
    last = soak.render(incomplete).splitlines()[-1]
    assert last == "controls: no withheld reason, but the verdict is INCOMPLETE; quiet days to read by hand: 2026-12-12, 2026-12-15"
    nodata = soak.build_report([], NOW - timedelta(days=3), NOW, oracle_log=mem_log())
    assert soak.render(nodata).splitlines()[-1].startswith("controls: no withheld reason, but the verdict is NO DATA")


def test_reviewed_days_and_crashes_explained_are_in_the_rerun_command_and_a_bad_day_is_refused(tmp_path, capsys):
    rows = tmp_path / "rows.json"
    rows.write_text(json.dumps(full_soak() + crash_rows() + [row(soak.ORACLE_ERROR, days_ago=3.2, reason="x")]), encoding="utf-8")
    log = log_of(tmp_path, [log_rec()])
    base = ["--since", SINCE.isoformat(), "--rows-json", str(rows), "--oracle-log", log["path"]]
    assert soak.main(base, now=NOW) == 0
    plain = capsys.readouterr().out
    assert "--crashes-explained" not in plain.splitlines()[0] and "--reviewed-days" not in plain.splitlines()[0] and "MEETS" not in plain
    assert soak.main([*base, "--crashes-explained", "--reviewed-days", "2026-12-12"], now=NOW) == 0
    acked = capsys.readouterr().out
    assert acked.splitlines()[0].endswith("--reviewed-days 2026-12-12 --crashes-explained")
    assert "MEETS the bar [acknowledged on the command line: --crashes-explained covers 3 crash lines; --reviewed-days 2026-12-12 covers the days 2026-12-12]" in acked
    assert soak.main([*base, "--reviewed-days", "12/12/2026"], now=NOW) == 2
    capsys.readouterr()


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
    meter = meter_of(tmp_path, [drop(2.0, session="canary-6"), drop(2.0, rule=None, session="canary-7")])
    rep = report(full_soak() + canary, oracle_log=log, drop_meter=meter)
    assert rep["canary_routing"] == 6 and rep["canary_log"] == 1 and rep["canary_drops"] == 2 and rep["canary_excluded"] == 9
    for key in ("denials", "oracle_skips", "oracle_errors", "crash_allow", "crash_deny", "drops_rule", "drops_no_rule"):
        assert rep[key] == clean[key] == (0 if key.startswith("drops") else clean[key]), key
    assert rep["canary_drops_rule"] == 1  # one of the two canary records names the rule (the other has no rule)
    assert "MEETS" not in rep["verdict"] and "1 canary routing events of the rule were dropped before the engine" in rep["verdict"]
    text = soak.render(rep)
    assert f"WARNING: 1 canary routing events of {soak.RULE} were dropped before the engine" in text and "canary routing events of the rule" in text.splitlines()[-1]
    only_norule = report(full_soak(), oracle_log=mem_log(), drop_meter=meter_of(tmp_path, [drop(2.0, rule=None, session="canary-7")]))
    assert only_norule["canary_drops"] == 1 and "MEETS the bar" in only_norule["verdict"]  # a canary drop with no rule does not name the rule
    assert len(rep["oracle"]) == len(clean["oracle"]) == 1 and rep["by_row"] == clean["by_row"]
    assert "excluded from the denial and oracle totals: 9 (routing 6, oracle.log 1, drop meter 2)" in soak.render(rep)
    assert "excluded from the denial and oracle totals: 0 (routing 0, oracle.log 0, drop meter 0)" in soak.render(clean)
    real = report(full_soak(), oracle_log=mem_log(), drop_meter=meter_of(tmp_path, [drop(2.0, session="s-real")]))
    assert real["drops_rule"] == 1 and "MEETS" not in real["verdict"]  # the same record under a real session is a drop


def test_a_canary_line_before_since_is_not_a_target_line_that_predates_it():
    early = row("target:target_deny_A", days_ago=20.0, session="canary-1")
    rep = report([early, *full_soak()], oracle_log=mem_log())
    assert rep["target_before_since"] == 0 and "predate --since" not in soak.render(rep)
    assert report([{**early, "session_id": "s-real"}, *full_soak()], oracle_log=mem_log())["target_before_since"] == 1


def test_canary_oracle_log_primaries_are_not_among_the_spellings_seen(tmp_path):
    log = log_of(tmp_path, [log_rec(primary="/repo"), log_rec(primary="/canary-checkout", session="canary-9")])
    rep = report([], oracle_log=log, primary="/repo")
    assert rep["primary_spellings"] == [("/repo", 1)] and rep["canary_log"] == 1
    assert "primaries seen in oracle.log: /repo x1" in soak.render(rep) and "canary-checkout" not in soak.render(rep)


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
