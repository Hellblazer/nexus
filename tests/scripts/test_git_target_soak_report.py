# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/git_target_soak_report.py (nexus-h0krx.2): the RDR-260 Phase 2 soak counts, from fixture routing_events rows and a fixture
oracle.log. No engine is read; every case builds the rows the guard writes (conexus/hooks/scripts/routing/_git_target_gate.py and
_git_target_oracle.py)."""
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
LA = ZoneInfo("America/Los_Angeles")
REAL_DEFAULT_ORACLE_LOG = soak.default_oracle_log


@pytest.fixture(autouse=True)
def _no_ambient_oracle_log(monkeypatch, tmp_path):
    """main() reads the account's real oracle.log and drop meter by default; a test never does."""
    monkeypatch.setattr(soak, "default_oracle_log", lambda: (None, "no log in tests"))
    monkeypatch.setenv(soak.DROP_ENV, str(tmp_path / "no-such-dropped-writes.jsonl"))
    monkeypatch.setattr(soak, "account_home", lambda: str(tmp_path / "no-such-home"))
    monkeypatch.delenv("NEXUS_CONFIG_DIR", raising=False)


def row(outcome: str, *, days_ago: float = 1.0, rule: str = soak.RULE, session: str = "s1", command: str = "git commit -m x",
        reason: str = "r") -> dict:
    return {"ts": (NOW - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z"), "rule": rule, "outcome": outcome,
            "session_id": session, "tool_name": "Bash", "command_fragment": command, "escape_reason": reason}


def oracle_reason(changed=("head",), candidate="git commit -m y", old_scan="allow", primary=None) -> str:
    """The routing-log detail in the order the oracle writes it (nexus-h0krx.2 round 2): the short fields first, then the
    primary (tail-capped by the oracle when long), the candidate last."""
    detail: dict[str, object] = {"event": "candidate", "changed": list(changed), "old_scan": old_scan}
    if primary is not None:
        detail["primary"] = primary
    detail["candidate_command"] = candidate
    return json.dumps(detail)


def live_oracle(**kw) -> dict:
    """One target-mode oracle row, so a verdict is not withheld for a blind oracle."""
    return row("target:oracle_candidate", reason=oracle_reason(), **kw)


def log_rec(**kw) -> dict:
    base = {"event": "candidate", "mode": "target", "changed": ["head"], "candidate_command": "git commit -m y", "candidate_session": "c",
            "seen_by": "git status", "session": "s1", "old_scan": "allow", "ts": (NOW - timedelta(days=2)).timestamp(), "primary": "/repo"}
    return {**base, **kw}


def log_of(tmp_path, recs=(), raw=()) -> dict:
    path = tmp_path / "oracle.log"
    path.write_text("\n".join([json.dumps(r) for r in recs] + list(raw)) + "\n", encoding="utf-8")
    return soak.read_oracle_log(str(path))


def report(rows, **kw):
    return soak.build_report(rows, SINCE, NOW, **kw)


def mem_log() -> dict:
    """An oracle.log already read, holding the one line ``live_oracle()`` has in the routing table: with it no oracle line is
    routing-only, which withholds the pass."""
    dt = NOW - timedelta(days=2)
    rec = {"event": "candidate", "changed": ["head"], "candidate_command": "git commit -m y", "old_scan": "allow", "truncated": False, "ts": dt, "_dt": dt,
           "session": "s1", "seen_by": "git status", "primary": "/repo", "source": "oracle.log"}
    return {"path": "oracle.log", "status": "read", "why": "", "lines": 1, "bad": 0, "records": [rec]}


def full_soak(n: int = 28) -> list[dict]:
    """A complete 14-day soak: n denials spread over it and one oracle line."""
    return [row("target:target_deny_A", days_ago=(i % 13) + 0.5) for i in range(n)] + [live_oracle(), row("target:target_deny_A", days_ago=13.9)]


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
    assert f'"{soak.ORACLE_ERROR}"' in oracle or 'f"{mode}:oracle_error"' in oracle
    assert '"SubagentStop"' in oracle and '"(subagent stop)"' in oracle
    assert soak.TARGET_MARK.strip() in gate
    assert f'rule="{soak.RULE}"' in gate


def test_the_oracle_log_location_and_keys_are_the_ones_the_guard_writes():
    oracle = (REPO / "conexus/hooks/scripts/routing/_git_target_oracle.py").read_text(encoding="utf-8")
    assert f'DIRNAME = "{soak.ORACLE_DIR}"' in oracle and '".config", "nexus"' in oracle and '"oracle.log"' in oracle
    for key in ('"mode": mode', '"changed": changed', '"candidate_command"', '"seen_by"', '"session": session', '"old_scan": legacy', '"primary": primary'):
        assert key in oracle
    path, _ = REAL_DEFAULT_ORACLE_LOG()
    assert path is not None and path.endswith("/.config/nexus/git-oracle/oracle.log")


# ---- the window, its edges and the average ------------------------------------------------------------------------------------------

def test_rows_outside_the_window_are_dropped():
    rows = [row("target:target_deny_A", days_ago=1), row("target:target_deny_A", days_ago=20), row("target:target_deny_A", days_ago=-1)]
    assert report(rows)["denials"] == 1


def test_a_row_at_exactly_since_is_in_and_one_at_exactly_until_is_out():
    at_since, at_until = row("target:target_deny_A", days_ago=14), row("target:target_deny_A", days_ago=0)
    before = {**row("target:target_deny_A"), "ts": (SINCE - timedelta(microseconds=1)).isoformat()}
    after = {**row("target:target_deny_A"), "ts": (NOW - timedelta(microseconds=1)).isoformat()}
    assert report([at_since])["denials"] == 1 and report([at_until])["denials"] == 0
    assert report([before])["denials"] == 0 and report([after])["denials"] == 1


def test_an_epoch_number_ts_is_read():
    r = {**row("target:target_deny_A"), "ts": (NOW - timedelta(days=1)).timestamp()}
    assert report([r])["denials"] == 1


def test_per_day_counts_include_empty_days_and_the_average_is_over_the_window():
    rows = [row("target:target_deny_A", days_ago=13.5)] * 28 + [row("target:target_deny_A", days_ago=0.5)] * 14 + [live_oracle()]
    rep = report(rows, oracle_log=mem_log())
    assert rep["window_days"] == 14
    assert len(rep["per_day"]) == 15  # 12:00 to 12:00 touches 15 calendar days
    assert sum(n for _, n in rep["per_day"]) == 42
    assert sum(1 for _, n in rep["per_day"] if n == 0) == 13
    assert rep["average_per_day"] == pytest.approx(42 / 14)
    assert "MEETS the bar" in soak.render(rep)


def test_the_bar_is_strict_less_than_ten_a_day():
    at_bar = [row("target:target_deny_A", days_ago=(i % 14) + 0.1) for i in range(140)] + [live_oracle()]
    rep = report(at_bar, oracle_log=mem_log())
    assert rep["average_per_day"] == 10.0
    assert "FAILS the bar" in soak.render(rep)
    assert "MEETS the bar" in soak.render(report(at_bar[:139] + [live_oracle()], oracle_log=mem_log()))


def test_a_strict_flood_does_not_move_the_average():
    rows = [row("strict:target_deny_A", days_ago=(i % 14) + 0.1) for i in range(500)] + [row("target:target_deny_A")]
    rep = report(rows)
    assert rep["denials"] == 1
    assert rep["average_per_day"] == pytest.approx(1 / 14)


def test_day_buckets_follow_the_zone():
    r = {**row("target:target_deny_A"), "ts": "2026-12-10T03:00:00Z"}  # Dec 9 in Los Angeles
    la = soak.build_report([r], SINCE, NOW, zone=LA)
    assert dict(la["per_day"])["2026-12-09"] == 1
    assert dict(report([r])["per_day"])["2026-12-10"] == 1


def test_a_fall_back_window_of_fourteen_local_days_averages_over_fourteen_not_fifteen():
    since = datetime(2026, 10, 25, 0, 0, tzinfo=LA).astimezone(timezone.utc)
    until = datetime(2026, 11, 8, 0, 0, tzinfo=LA).astimezone(timezone.utc)  # Nov 1 has 25 hours: 337 real hours
    assert (until - since) == timedelta(hours=337)
    rep = soak.build_report([{**row("target:target_deny_A"), "ts": "2026-11-02T20:00:00Z"}] * 14 + [{**live_oracle(), "ts": "2026-11-02T20:00:00Z"}],
                            since, until, zone=LA)
    assert rep["window_days"] == 14 and rep["average_per_day"] == pytest.approx(1.0)
    assert rep["soak_complete"] is True


def test_a_spring_forward_window_of_fourteen_local_days_is_still_fourteen_days_for_the_average_but_not_a_complete_soak():
    since = datetime(2026, 3, 1, 0, 0, tzinfo=LA).astimezone(timezone.utc)
    until = datetime(2026, 3, 15, 0, 0, tzinfo=LA).astimezone(timezone.utc)  # Mar 8 has 23 hours: 335 real hours
    rep = soak.build_report([{**row("target:target_deny_A"), "ts": "2026-03-10T20:00:00Z"}], since, until, zone=LA)
    assert rep["window_days"] == 14
    assert rep["soak_complete"] is False and rep["soak_label"] == "13.9"


# ---- the soak is exactly fourteen days, and only then does a number pass ---------------------------------------------------------------

def test_a_soak_of_thirteen_point_one_days_is_incomplete_and_never_meets_the_bar():
    since = NOW - timedelta(days=13, hours=2, minutes=24)  # 13.1 days; ceil would call it 14
    rep = soak.build_report([row("target:target_deny_A", days_ago=1), live_oracle()], since, NOW)
    assert rep["soak_complete"] is False and rep["soak_label"] == "13.1"
    text = soak.render(rep)
    assert "INCOMPLETE (soak 13.1 of 14 days)" in text and "MEETS" not in text


def test_one_second_short_of_fourteen_days_is_incomplete_and_reads_thirteen_point_nine():
    rep = soak.build_report([row("target:target_deny_A", days_ago=1), live_oracle()], SINCE + timedelta(seconds=1), NOW)
    assert rep["soak_complete"] is False and rep["soak_label"] == "13.9"  # rounding to a tenth would say 14.0
    assert "INCOMPLETE (soak 13.9 of 14 days)" in soak.render(rep)


def test_exactly_fourteen_days_is_complete_and_can_meet_the_bar():
    rep = report([row("target:target_deny_A", days_ago=13.5), live_oracle()], oracle_log=mem_log())
    assert rep["soak_complete"] is True and "MEETS the bar" in soak.render(rep)


def test_an_incomplete_soak_over_the_bar_says_so_and_still_does_not_pass():
    rows = [row("target:target_deny_A", days_ago=0.5)] * 60 + [live_oracle()]
    text = soak.render(soak.build_report(rows, NOW - timedelta(days=3), NOW))
    assert "INCOMPLETE (soak 3.0 of 14 days) and already at or over the bar" in text and "MEETS" not in text


def test_no_target_line_at_all_is_no_data_not_a_pass():
    rep = report([row("strict:target_deny_A"), row("deny")])
    assert rep["denials"] == 0
    text = soak.render(rep)
    assert "WARNING: no target-mode line" in text and "NO DATA" in text and "MEETS" not in text


def test_a_blind_oracle_does_not_pass_a_quiet_denial_count():
    rep = report([row("target:target_deny_A", days_ago=2)])
    text = soak.render(rep)
    assert "BLIND" in text and "not a pass" in text and "MEETS the bar" not in text
    assert "zero oracle lines" in text


def test_the_oracle_line_per_day_counts_show_the_empty_days():
    rep = report(full_soak())
    assert len(rep["oracle_per_day"]) == 15 and sum(n for _, n in rep["oracle_per_day"]) == 1


def test_the_first_target_line_is_information_and_a_target_line_before_since_is_warned_and_not_counted():
    rows = [row("target:target_deny_A", days_ago=20), row("target:target_deny_A", days_ago=2)]
    rep = report(rows)
    assert rep["denials"] == 1 and rep["target_before_since"] == 1
    assert rep["first_target_line"] == NOW - timedelta(days=2)
    text = soak.render(rep)
    assert "1 target-mode lines predate --since" in text and "first target-mode line: 2026-12-13" in text


def test_a_target_line_that_starts_late_in_the_window_does_not_shorten_the_soak():
    rep = report([row("target:target_deny_A", days_ago=3), live_oracle()])  # --since is the start, not the first line
    assert rep["soak_complete"] is True and rep["window_days"] == 14


# ---- unreadable rows and a failed read ------------------------------------------------------------------------------------------

def test_a_row_of_the_guard_with_an_unreadable_ts_is_counted_and_blocks_a_verdict():
    bad = row("target:target_deny_A")
    bad["ts"] = "not a time"
    rep = report([bad, *full_soak()])
    assert rep["unreadable"] == 1
    text = soak.render(rep)
    assert "1 rows with an unreadable ts" in text and "NOT A VERDICT" in text and "MEETS" not in text


def test_an_unreadable_ts_on_another_rule_and_a_non_dict_entry_are_told_apart():
    other = row("target:target_deny_A", rule="some_other_rule")
    other["ts"] = "x"
    assert report([other, *full_soak()])["unreadable"] == 0
    assert report(["a string", None, *full_soak()])["unreadable"] == 2


def test_main_exits_three_when_a_row_is_unreadable(tmp_path, capsys):
    bad = {**row("target:target_deny_A"), "ts": "garbage"}
    path = tmp_path / "rows.json"
    path.write_text(json.dumps([bad, *full_soak()]), encoding="utf-8")
    assert soak.main(["--since", SINCE.isoformat(), "--rows-json", str(path)], now=NOW) == 3
    assert "unreadable" in capsys.readouterr().out


def test_main_exits_one_and_prints_no_zero_when_the_read_fails(tmp_path, capsys):
    assert soak.main(["--since", SINCE.isoformat(), "--rows-json", str(tmp_path / "missing.json")], now=NOW) == 1
    captured = capsys.readouterr()
    assert "UNAVAILABLE" in captured.err and "denials" not in captured.out


def test_a_rows_file_that_is_not_a_list_is_a_failed_read(tmp_path, capsys):
    path = tmp_path / "rows.json"
    path.write_text(json.dumps({"rows": []}), encoding="utf-8")
    assert soak.main(["--since", SINCE.isoformat(), "--rows-json", str(path)], now=NOW) == 1
    assert "UNAVAILABLE" in capsys.readouterr().err


class FakeStore:
    """Answers the list endpoint from *rows* (newest first), honouring ``limit``; records every limit asked for."""

    def __init__(self, rows, response=None, max_calls: int = 12):
        self.rows, self.response, self.limits, self.max_calls, self.closed = rows, response, [], max_calls, False

    def _get(self, path, params=None):
        assert path == soak.LIST_PATH
        self.limits.append(params["limit"])
        assert len(self.limits) <= self.max_calls, "paging did not converge"
        return self.response if self.response is not None else {"rows": self.rows[: params["limit"]]}

    def close(self):
        self.closed = True


@pytest.fixture
def small_pages(monkeypatch):
    monkeypatch.setattr(soak, "FETCH_START", 4)
    monkeypatch.setattr(soak, "FETCH_CAP", 16)


def test_a_full_page_is_asked_again_with_twice_the_limit_until_a_short_one_comes_back(small_pages):
    store = FakeStore(list(range(10)))
    rows, cut = soak.fetch_rows(SINCE, store=store)
    assert rows == list(range(10)) and cut is False and store.limits == [4, 8, 16]


def test_a_short_first_page_is_one_read(small_pages):
    store = FakeStore(list(range(3)))
    assert soak.fetch_rows(SINCE, store=store) == ([0, 1, 2], False) and store.limits == [4]


def test_a_page_exactly_as_full_as_the_limit_is_asked_again(small_pages):
    store = FakeStore(list(range(4)))
    assert soak.fetch_rows(SINCE, store=store) == ([0, 1, 2, 3], False) and store.limits == [4, 8]


def test_paging_that_reaches_the_cap_with_a_full_page_raises(small_pages):
    store = FakeStore(list(range(100)))
    with pytest.raises(RuntimeError, match="read cap is 16"):
        soak.fetch_rows(SINCE, store=store)
    assert store.limits == [4, 8, 16]


def test_a_fixed_limit_is_one_read_and_a_full_page_says_it_was_cut(small_pages):
    store = FakeStore(list(range(10)))
    assert soak.fetch_rows(SINCE, limit=5, store=store) == ([0, 1, 2, 3, 4], True) and store.limits == [5]
    assert soak.fetch_rows(SINCE, limit=50, store=FakeStore(list(range(10)))) == (list(range(10)), False)


@pytest.mark.parametrize("response", [[], 5, "x", {"rows": None}, {"other": []}, {"rows": "no"}])
def test_a_response_that_is_not_a_list_of_rows_is_a_failed_read_not_no_data(small_pages, response):
    with pytest.raises(RuntimeError, match="unexpected response"):
        soak.fetch_rows(SINCE, store=FakeStore([], response=response))


def test_main_warns_on_stderr_and_in_the_output_when_a_page_was_cut(monkeypatch, capsys):
    monkeypatch.setattr(soak, "fetch_rows", lambda since, limit=None, store=None: (full_soak(), True))
    assert soak.main(["--since", SINCE.isoformat(), "--limit", "5"], now=NOW) == 0
    captured = capsys.readouterr()
    assert "page came back full and was cut" in captured.err
    assert "--limit cut the read" in captured.out and "NOT A VERDICT" in captured.out and "MEETS" not in captured.out


def test_main_reads_a_lookback_before_since_so_an_earlier_target_line_can_be_warned(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(soak, "fetch_rows", lambda since, limit=None, store=None: (seen.append(since), ([], False))[1])
    soak.main(["--since", SINCE.isoformat()], now=NOW)
    assert seen == [SINCE - soak.LOOKBACK]
    capsys.readouterr()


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


# ---- the oracle lines: routing rows --------------------------------------------------------------------------------------------------

def test_oracle_lines_carry_ts_session_command_changed_and_the_old_scan():
    rep = report([row("target:oracle_candidate", session="sx", command="git status", reason=oracle_reason(("head", "index"), "git reset HEAD~1", "deny"))])
    (o,) = rep["oracle"]
    assert (o["session"], o["seen_by"], o["changed"], o["candidate_command"], o["old_scan"], o["truncated"], o["source"]) == (
        "sx", "git status", ["head", "index"], "git reset HEAD~1", "deny", False, "routing")
    text = soak.render(rep)
    assert "git reset HEAD~1" in text and "head, index" in text and "old scan: deny" in text


def test_a_logged_null_old_scan_prints_null():
    text = soak.render(report([row("target:oracle_candidate", reason=oracle_reason(old_scan=None))]))
    assert "old scan: null" in text and "old scan: None" not in text


def test_an_oracle_reason_cut_at_the_writers_300_characters_is_read_by_pattern_and_its_old_scan_is_cut_not_none():
    # a line in the order written before 1849696ad1 (old_scan after the candidate): the cut takes old_scan
    reason = json.dumps({"event": "candidate", "changed": ["stash"], "candidate_command": "git stash push -m " + "x" * 400, "old_scan": "allow"})[:300]
    o = soak.parse_oracle(reason)
    assert o["truncated"] is True and o["changed"] == ["stash"] and o["event"] == "candidate"
    assert o["candidate_command"].startswith("git stash push") and o["old_scan"] == "(cut)"
    assert "old scan: (cut)" in soak.render(report([row("target:oracle_candidate", reason=reason)]))
    # the order written since: old_scan comes before the candidate, so the same cut keeps it
    kept = soak.parse_oracle(oracle_reason(("stash",), "git stash push -m " + "x" * 400, "allow", primary="/repo")[:300])
    assert kept["truncated"] is True and kept["old_scan"] == "allow" and kept["primary"] == "/repo"


def test_a_cut_reason_whose_old_scan_survived_keeps_it():
    reason = '{"event": "candidate", "changed": ["head"], "candidate_command": "git commit -m \\"a\\"", "old_scan": null, "ts"'
    o = soak.parse_oracle(reason)
    assert o["truncated"] is True and o["old_scan"] is None and o["candidate_command"] == 'git commit -m "a"'


def test_a_format_skew_line_is_listed_with_no_changed_parts():
    (o,) = report([row("target:oracle_candidate", reason=json.dumps({"event": "format-skew"}))])["oracle"]
    assert o["event"] == "format-skew" and o["changed"] == []


def test_skipped_oracle_runs_are_counted_apart_from_the_lines():
    rep = report([row("target:oracle_skipped"), row("target:oracle_skipped"), row("strict:oracle_skipped"), row("target:oracle_candidate")])
    assert rep["oracle_skips"] == 2 and len(rep["oracle"]) == 1


# ---- the oracle lines: the local oracle.log, merged ------------------------------------------------------------------------------------

def test_every_target_mode_log_line_is_read_not_only_the_stop_time_ones(tmp_path):
    log = log_of(tmp_path, [log_rec(seen_by="(subagent stop)"), log_rec(seen_by="git status", session="s2"), log_rec(mode="strict"),
                            log_rec(mode="seatbelt")])
    rep = report([], oracle_log=log)
    assert sorted(o["session"] for o in rep["oracle"]) == ["s1", "s2"]
    assert rep["oracle_counts"] == {"log_only": 2, "routing_only": 0, "both": 0}


def test_a_line_in_both_the_log_and_the_routing_table_counts_once_and_the_counts_split_three_ways(tmp_path):
    log = log_of(tmp_path, [log_rec(), log_rec(session="s2", candidate_command="git stash"), log_rec(session="s3", seen_by="(subagent stop)")])
    routing = [row("target:oracle_candidate", session="s1", reason=oracle_reason()),
               row("target:oracle_candidate", session="s9", reason=oracle_reason(candidate="git add .")),
               row("target:oracle_candidate", session="s2", reason=oracle_reason(candidate="git stash"))]
    rep = report(routing, oracle_log=log)
    assert len(rep["oracle"]) == 4
    assert rep["oracle_counts"] == {"log_only": 1, "routing_only": 1, "both": 2}
    assert "log-only 1, routing-only 1, both 2" in soak.render(rep)


def test_the_dedupe_key_is_session_changed_and_the_first_150_characters_of_the_candidate(tmp_path):
    head = "g" * 150
    log = log_of(tmp_path, [log_rec(candidate_command=head + "LOG-TAIL" * 20)])
    same = row("target:oracle_candidate", reason=oracle_reason(candidate=head + "ROUTING-TAIL"))
    assert report([same], oracle_log=log)["oracle_counts"] == {"log_only": 0, "routing_only": 0, "both": 1}
    differs_early = row("target:oracle_candidate", reason=oracle_reason(candidate=head[:100] + "h" + head[101:] + "LOG-TAIL"))
    assert report([differs_early], oracle_log=log)["oracle_counts"] == {"log_only": 1, "routing_only": 1, "both": 0}
    other_session = row("target:oracle_candidate", session="other", reason=oracle_reason(candidate=head))
    assert report([other_session], oracle_log=log)["oracle_counts"]["both"] == 0
    other_changed = row("target:oracle_candidate", reason=oracle_reason(changed=("index",), candidate=head))
    assert report([other_changed], oracle_log=log)["oracle_counts"]["both"] == 0


def test_two_identical_log_lines_and_one_routing_row_are_one_both_and_one_log_only(tmp_path):
    log = log_of(tmp_path, [log_rec(), log_rec()])
    rep = report([row("target:oracle_candidate", reason=oracle_reason())], oracle_log=log)
    assert rep["oracle_counts"] == {"log_only": 1, "routing_only": 0, "both": 1}


def test_a_routing_row_pairs_with_the_nearest_log_line_not_an_older_one_whose_row_was_lost(tmp_path):
    # nexus-h0krx.8: the 12-14 soak had stop rows paired with same-key log lines 6 to 9 hours older, so the wrong lines read log-only
    row_at = NOW - timedelta(days=1)
    older = log_rec(seen_by="(subagent stop)", ts=(row_at - timedelta(hours=6)).timestamp())
    own = log_rec(seen_by="(subagent stop)", ts=(row_at - timedelta(milliseconds=1)).timestamp())
    rep = report([row("target:oracle_candidate", reason=oracle_reason())], oracle_log=log_of(tmp_path, [older, own]))
    assert rep["oracle_counts"] == {"log_only": 1, "routing_only": 0, "both": 1}
    left = [o for o in rep["oracle"] if o["source"] == "oracle.log"]
    assert [o["_dt"] for o in left] == [row_at - timedelta(hours=6)]


def test_a_routing_line_cut_at_300_characters_matches_its_full_log_line(tmp_path):
    candidate = "git stash push -m " + "x" * 400
    log = log_of(tmp_path, [log_rec(changed=["stash"], candidate_command=candidate)])
    cut = row("target:oracle_candidate", reason=oracle_reason(("stash",), candidate, "allow")[:300])
    rep = report([cut], oracle_log=log)
    assert rep["oracle_counts"] == {"log_only": 0, "routing_only": 0, "both": 1}
    assert rep["oracle"][0]["candidate_command"] == candidate and rep["oracle"][0]["old_scan"] == "allow"  # the log's full line wins


def test_a_cut_routing_line_whose_candidate_decodes_shorter_than_the_key_still_matches_by_prefix(tmp_path):
    candidate = '"' * 400  # every quote is two characters in the JSON, so the 300-character cut leaves under 100 decoded characters
    log = log_of(tmp_path, [log_rec(candidate_command=candidate)])
    cut = row("target:oracle_candidate", reason=oracle_reason(("head",), candidate, "allow")[:300])
    parsed = soak.parse_oracle(cut["escape_reason"])
    assert parsed["truncated"] and 0 < len(parsed["candidate_command"]) < soak.KEY_CANDIDATE
    assert report([cut], oracle_log=log)["oracle_counts"] == {"log_only": 0, "routing_only": 0, "both": 1}


def test_log_lines_outside_the_window_are_not_counted(tmp_path):
    log = log_of(tmp_path, [log_rec(ts=(SINCE - timedelta(seconds=1)).timestamp()), log_rec(ts=SINCE.timestamp()), log_rec(ts=NOW.timestamp())])
    assert len(report([], oracle_log=log)["oracle"]) == 1


def test_the_primary_filter_keeps_that_primary_and_leaves_out_routing_rows_it_cannot_place(tmp_path):
    log = log_of(tmp_path, [log_rec(primary="/repo", session="a"), log_rec(primary="/repo/", session="b"), log_rec(primary="/other", session="c")])
    routing = [row("target:oracle_candidate", session="d", reason=oracle_reason(candidate="git add ."))]
    rep = report(routing, oracle_log=log, primary="/repo")
    assert sorted(o["session"] for o in rep["oracle"]) == ["a", "b"]
    assert rep["oracle_unattributed"] == 1
    assert "1 lines left out because a routing line that names no primary cannot be placed" in soak.render(rep)
    assert len(report(routing, oracle_log=log)["oracle"]) == 4


def test_a_tail_capped_primary_is_read_and_matches_the_primary_filter(tmp_path):
    full = "C:\\Users\\someone\\a\\very\\long\\path\\" * 6 + "primary"
    capped = "..." + full[-117:]
    reason = oracle_reason(("head",), "git commit -m y", "allow", primary=capped)
    o = soak.parse_oracle(reason)
    assert o["primary"] == capped and o["old_scan"] == "allow"
    cut = soak.parse_oracle(reason[:300])
    assert cut["primary"] == capped and cut["old_scan"] == "allow", "the capped primary leaves the line whole at 300"
    routing = [row("target:oracle_candidate", session="r", reason=reason), row("target:oracle_candidate", session="o", reason=oracle_reason(primary="/other"))]
    rep = report(routing, primary=full)
    assert [i["session"] for i in rep["oracle"]] == ["r"] and rep["oracle_unattributed"] == 0
    assert report(routing, primary=full + "x")["oracle"] == [], "a different path does not end with the tail"


def test_the_oracle_log_status_is_printed_either_way(tmp_path):
    log = log_of(tmp_path, [log_rec(), log_rec(mode="strict")], raw=["", "   "])
    text = soak.render(report([], oracle_log=log))
    assert "oracle.log: 2 lines read (" in text
    assert "oracle.log: not read (no log in tests)" in soak.render(report([], oracle_log=soak.read_oracle_log(None, "no log in tests")))
    missing = soak.read_oracle_log(str(tmp_path / "nope.log"))
    assert missing["status"] == "not read" and "FileNotFoundError" in missing["why"]
    assert soak.read_oracle_log(None, "no account home")["why"] == "no account home"


def test_oracle_log_lines_that_cannot_be_read_are_counted_and_block_a_verdict(tmp_path):
    log = log_of(tmp_path, [log_rec(), log_rec(ts="garbage")], raw=["not json", "[1, 2]"])
    assert log["bad"] == 3 and log["lines"] == 4 and len(log["records"]) == 1
    rep = report(full_soak(), oracle_log=log)
    assert rep["unreadable"] == 3
    text = soak.render(rep)
    assert "3 oracle.log lines could not be read" in text and "NOT A VERDICT" in text


def test_a_mode_other_than_target_in_the_log_is_not_counted_as_bad(tmp_path):
    assert log_of(tmp_path, [log_rec(mode="strict", ts="garbage")])["bad"] == 0


def test_oracle_lines_are_counted_per_day_and_summarised_by_changed_set(tmp_path):
    day = lambda n: (NOW - timedelta(days=n)).timestamp()  # noqa: E731
    log = log_of(tmp_path, [log_rec(ts=day(1), changed=["head"]), log_rec(ts=day(1), changed=["head"], session="s2"),
                            log_rec(ts=day(1), changed=["head", "index"], session="s3"), log_rec(ts=day(5), changed=["stash"], session="s4"),
                            {"event": "format-skew", "mode": "target", "ts": day(6), "primary": "/repo"}])
    rep = report([], oracle_log=log)
    per_day = dict(rep["oracle_per_day"])
    assert per_day["2026-12-14"] == 3 and per_day["2026-12-10"] == 1 and per_day["2026-12-09"] == 1 and sum(per_day.values()) == 5
    assert rep["oracle_by_changed"] == [("head", 2), ("(format-skew)", 1), ("head, index", 1), ("stash", 1)]
    text = soak.render(rep)
    assert "by changed set:\n  head: 2\n" in text and "oracle lines per day:" in text


def test_a_log_only_line_prints_its_primary_and_the_logged_old_scan(tmp_path):
    text = soak.render(report([], oracle_log=log_of(tmp_path, [log_rec(old_scan=None, primary="/work/primary")])))
    assert "source oracle.log" in text and "primary /work/primary" in text and "old scan: null" in text


# ---- the command line ---------------------------------------------------------------------------------------------------------------

def test_since_is_required(capsys):
    with pytest.raises(SystemExit) as exc:
        soak.main([], now=NOW)
    assert exc.value.code == 2
    capsys.readouterr()


def test_main_reads_rows_from_a_file_prints_the_rerun_command_first_and_the_counts(tmp_path, capsys):
    path = tmp_path / "rows.json"
    path.write_text(json.dumps(_denials(20) + [row("strict:target_deny_A")] + [row("target:oracle_candidate", reason=oracle_reason())]), encoding="utf-8")
    assert soak.main(["--since", SINCE.isoformat(), "--rows-json", str(path), "--seed", "5", "--sample-size", "4", "--primary", "/repo"], now=NOW) == 0
    out = capsys.readouterr().out
    first = out.splitlines()[0]
    assert first.startswith("rerun: scripts/git_target_soak_report.py --since 2026-12-01T12:00:00+00:00 --until 2026-12-15T12:00:00+00:00 --seed 5")
    assert "--sample-size 4" in first and f"--rows-json {path}" in first and "--primary /repo" in first
    assert "guard denials under target: 20" in out and "oracle lines under target: 0" in out and "seed 5" in out


def test_main_with_a_full_soak_meets_the_bar(tmp_path, capsys):
    path = tmp_path / "rows.json"
    path.write_text(json.dumps(full_soak()), encoding="utf-8")
    log = log_of(tmp_path, [log_rec()])
    assert soak.main(["--since", SINCE.isoformat(), "--rows-json", str(path), "--oracle-log", log["path"]], now=NOW) == 0
    assert "MEETS the bar" in capsys.readouterr().out


def test_main_reads_the_oracle_log_it_is_given_and_a_given_one_that_is_missing_is_a_failed_read(tmp_path, capsys):
    rows = tmp_path / "rows.json"
    rows.write_text(json.dumps(full_soak()), encoding="utf-8")
    log = log_of(tmp_path, [log_rec()])
    assert soak.main(["--since", SINCE.isoformat(), "--rows-json", str(rows), "--oracle-log", log["path"]], now=NOW) == 0
    assert "oracle.log: 1 lines read" in capsys.readouterr().out
    assert soak.main(["--since", SINCE.isoformat(), "--rows-json", str(rows), "--oracle-log", str(tmp_path / "nope.log")], now=NOW) == 1
    assert "UNAVAILABLE" in capsys.readouterr().err


def test_main_rejects_a_reversed_or_unreadable_window_and_an_unknown_zone(capsys):
    assert soak.main(["--since", "2026-12-10", "--until", "2026-12-01"], now=NOW) == 2
    assert soak.main(["--since", "garbage"], now=NOW) == 2
    assert soak.main(["--since", "2026-12-01", "--tz", "Not/AZone"], now=NOW) == 2
    capsys.readouterr()


# ---- what the hook logs since 1849696ad1: oracle_error, SubagentStop routing rows, the denied target -------------------------------

def test_oracle_errors_are_counted_by_day_and_cause_and_are_never_candidates_or_denials():
    errs = [row(soak.ORACLE_ERROR, days_ago=3.2, reason="no primary checkout"), row(soak.ORACLE_ERROR, days_ago=3.1, reason="no primary checkout"),
            row("strict:oracle_error", days_ago=2.0, reason="not target")]
    base, rep = report(full_soak()), report(full_soak() + errs)
    assert rep["oracle_errors"] == 2 and rep["oracle_error_days"] == 1
    assert rep["denials"] == base["denials"] and len(rep["oracle"]) == len(base["oracle"])
    assert rep["oracle_error_causes"] == [("no primary checkout", 2)]
    assert sum(n for _, n in rep["oracle_errors_per_day"]) == 2
    assert "no primary checkout" in soak.render(rep)


def test_oracle_errors_on_more_than_a_tenth_of_the_days_withhold_the_pass():
    # full_soak has target-mode lines on 14 UTC days: one error day is 1/14 (under a tenth), two are 2/14 (over it)
    # (a single error day is not blind, but it is a day to review by hand: it withholds the pass until --reviewed-days names it)
    one = report(full_soak() + [row(soak.ORACLE_ERROR, days_ago=3.2, reason="SpawnFailed: timeout")], oracle_log=mem_log(), reviewed_days=["2026-12-12"])
    two = report(full_soak() + [row(soak.ORACLE_ERROR, days_ago=3.2, reason="SpawnFailed: timeout"),
                                row(soak.ORACLE_ERROR, days_ago=5.5, reason="SpawnFailed: timeout")], oracle_log=mem_log(),
                 reviewed_days=["2026-12-12", "2026-12-09", "2026-12-10"])
    assert len(one["days_with_target_lines"]) == 14
    assert not one["oracle_error_blind"] and "MEETS" in one["verdict"]
    assert two["oracle_error_blind"] and "BLIND" in two["verdict"] and "MEETS" not in two["verdict"]  # reviewed days do not clear the blind rule


def test_a_subagent_stop_routing_row_and_its_oracle_log_line_count_once(tmp_path):
    # the shape at_stop writes: tool_name SubagentStop, command "(subagent stop)", the detail with primary first and no old scan
    stop = {**row(soak.ORACLE_CANDIDATE, days_ago=2.0, session="s9", command="(subagent stop)",
                  reason=oracle_reason(changed=("head", "index"), candidate="git commit -m z", old_scan=None, primary="/repo")),
            "tool_name": "SubagentStop"}
    log = log_of(tmp_path, [log_rec(session="s9", changed=["head", "index"], candidate_command="git commit -m z", seen_by="(subagent stop)",
                                    old_scan=None, primary="/repo", ts=(NOW - timedelta(days=2)).timestamp())])
    rep = report([stop], oracle_log=log)
    assert len(rep["oracle"]) == 1 and rep["oracle_counts"] == {"log_only": 0, "routing_only": 0, "both": 1}
    alone = report([stop], primary="/repo")
    assert len(alone["oracle"]) == 1 and alone["oracle_unattributed"] == 0, "the routing row names its primary, so --primary can place it"


def test_a_row_a_reason_splits_into_verb_and_target_and_older_or_cut_ones_still_read():
    assert soak.split_reason("commit [target: /repo]") == ("commit", "/repo")
    assert soak.split_reason("commit") == ("commit", None)
    assert soak.split_reason("odd [target: no closing bracket") == ("odd [target: no closing bracket", None)
    cut = ("commit" + soak.TARGET_MARK + "/r" + "x" * 400)[: soak.REASON_CUT]
    verb, target = soak.split_reason(cut)
    assert verb == "commit" and target is not None and target.startswith("/r")


def test_the_sample_prints_the_denied_target_as_its_own_field():
    rows = [row("target:target_deny_A", reason="commit [target: /repo]"), row("target:target_deny_A", days_ago=2, reason="add")]
    rep = report(rows, seed=7)
    assert rep["sample"] is not None
    assert sorted((s["reason"], str(s["target"])) for s in rep["sample"]) == [("add", "None"), ("commit", "/repo")]
    text = soak.render(rep)
    assert "/repo" in text and "(none logged)" in text


# ---- RDR-268 harness repositories are left out of the bar (nexus-h0krx.20) -----------------------------------------------------------

def _denial(target: str, **kw) -> dict:
    return row("target:target_deny_A", reason=f"commit [target: {target}]", **kw)


def test_a_denial_whose_primary_is_an_rdr268_harness_repo_is_left_out_of_the_bar_and_listed():
    rows = [_denial("/private/tmp/rdr268.abc123", days_ago=2), _denial("/private/tmp/rdr268.abc123", days_ago=3),
            _denial("/private/tmp/rdr268.zzz/sub", days_ago=4), _denial("/Users/x/git/nexus", days_ago=1)]
    rep = report(rows, seed=1)
    assert rep["denials"] == 1 and rep["by_row"] == {"A": 1}
    assert sum(n for _, n in rep["per_day"]) == 1 and rep["average_per_day"] == pytest.approx(1 / rep["window_days"])
    assert rep["harness_denials"] == 3
    assert rep["harness_paths"] == [("/private/tmp/rdr268.abc123", 2), ("/private/tmp/rdr268.zzz/sub", 1)]
    assert [s["target"] for s in rep["sample"]] == ["/Users/x/git/nexus"], "the hand sample draws from counted denials only"
    text = soak.render(rep)
    assert "== guard denials under target: 1 " in text
    assert "the sample: 3" in text and "/private/tmp/rdr268.abc123 x2" in text and "/private/tmp/rdr268.zzz/sub x1" in text


def test_a_denial_whose_primary_is_a_real_checkout_counts_and_no_harness_line_claims_otherwise():
    rep = report([_denial("/Users/x/git/nexus"), _denial("/Users/x/git/nexus-wt/baton", days_ago=2)])
    assert rep["denials"] == 2 and rep["harness_denials"] == 0 and rep["harness_paths"] == []
    assert "the sample: 0" in soak.render(rep)


def test_the_tmp_spelling_of_a_harness_primary_is_left_out_as_well():
    rep = report([_denial("/tmp/rdr268.abc123"), _denial("/tmp/rdr268.abc123/x", days_ago=2)])
    assert rep["denials"] == 0 and rep["harness_denials"] == 2


def test_a_path_that_only_contains_rdr268_elsewhere_still_counts():
    elsewhere = ["/Users/x/rdr268.abc", "/Users/x/private/tmp/rdr268.abc", "/private/tmp/other/rdr268.abc", "/private/tmp/rdr268x",
                 "/private/tmp/rdr268", "/var/folders/ab/T/rdr268.abc", "unresolved: cd $X"]
    rep = report([_denial(t, days_ago=1 + i / 10) for i, t in enumerate(elsewhere)])
    assert rep["denials"] == len(elsewhere) and rep["harness_denials"] == 0


def test_a_denial_with_no_logged_target_or_a_tail_cut_one_counts():
    rep = report([row("target:target_deny_A", reason="add"), _denial("..." + "x" * 90 + "/rdr268.abc", days_ago=2)])
    assert rep["denials"] == 2 and rep["harness_denials"] == 0


def test_the_harness_rule_is_one_named_constant_for_the_two_spellings():
    assert soak.HARNESS_PRIMARY_PREFIXES == ("/private/tmp/rdr268.", "/tmp/rdr268.")


def test_only_harness_denials_in_the_window_is_zero_counted_denials_not_no_data():
    rep = report([_denial("/private/tmp/rdr268.a"), live_oracle()])
    assert rep["denials"] == 0 and rep["harness_denials"] == 1 and "NO DATA" not in rep["verdict"]


def test_the_harness_list_is_capped_and_says_how_many_paths_were_cut():
    rows = [_denial(f"/private/tmp/rdr268.{i:03d}", days_ago=1 + i / 1000) for i in range(soak.HARNESS_SHOWN + 5)]
    text = soak.render(report(rows))
    assert f"the sample: {soak.HARNESS_SHOWN + 5}" in text and "5 more paths" in text
