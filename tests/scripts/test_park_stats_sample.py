# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/park_stats_sample.py``: a read-only sampler of the engine's ``GET /v1/tuples/park_stats``.

RDR-267's Prerequisites ask for ``global_in_use`` (W), ``refused_global``, ``max_global`` and a poll counter R sampled
every 10 s for an hour, and a decision rule from them: ``k_avg = R_rate / W_mean``, ``R_t = k_avg * W_t``, go on when
``R_t >= 100``. The stubbed tests below drive ``run`` with a fake fetch and a fake clock (nothing sleeps) and pin the
JSONL lines and every summary number. The engine test runs the sampler against a real local engine while one blocking
read is parked on it.

Select the stubbed tests with ``-k "not engine"``; the engine test needs the engine substrate (chas, via lab-remote).
"""

from __future__ import annotations

import json
import sys
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

import park_stats_sample as ps
from nexus.db.t2.http_tuple_store import HttpTupleStore
from tests._settle import settle

_T0 = datetime(2026, 12, 14, 9, 0, 0, tzinfo=UTC)


class FakeTime:
    """A clock that moves only when the sampler sleeps: no test waits."""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.t

    def now(self) -> datetime:
        return _T0 + timedelta(seconds=self.t)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


def _stats(
    w: int,
    *,
    rg: int = 0,
    rc: int = 0,
    bcap: int = 0,
    max_global: int = 8,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "max_global": max_global,
        "max_per_claimant": 4,
        "global_in_use": w,
        "refused_global": rg,
        "refused_claimant": rc,
        "board_read_park_cap": bcap,
        "per_claimant": {},
        **extra,
    }


def _run(
    responses: list[Any],
    tmp_path: Path,
    *,
    interval: float = 10.0,
    duration: float = 10_000.0,
    **kw: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[float]]:
    """Drive ``run`` over *responses* (a dict is a reply, an exception is raised). Returns the JSONL lines, the
    summary and the fake clock's sleeps."""
    feed = iter(responses)
    fake = FakeTime()

    def fetch() -> dict[str, Any]:
        item = next(feed)
        if isinstance(item, BaseException):
            raise item
        return item

    out = tmp_path / "out.jsonl"
    summary = ps.run(
        fetch,
        out=out,
        interval=interval,
        duration=duration,
        max_samples=len(responses),
        clock=fake.clock,
        now=fake.now,
        sleep=fake.sleep,
        **kw,
    )
    lines = [json.loads(line) for line in out.read_text().splitlines()]
    return lines, summary, fake.sleeps


def _scenario() -> list[Any]:
    """Six samples, 10 s apart. W = 2, 4, (error), 6, 4, 4; R climbs 100 -> 400 over t=0..50 s."""
    return [
        _stats(2, R_polls=100),
        _stats(4, rg=1, R_polls=150),
        httpx.ConnectError("edge went away"),
        _stats(6, rg=3, rc=1, bcap=2, R_polls=250),
        _stats(4, rg=3, rc=1, bcap=2, R_polls=300),
        _stats(4, rg=4, rc=2, bcap=5, R_polls=400),
    ]


def _const(w: int, step: int, n: int = 5) -> list[Any]:
    """*n* samples of W=w with the counter rising *step* each; the window is (n-1)*10 s."""
    return [_stats(w, R_polls=1000 + i * step) for i in range(n)]


class TestSampleLines:
    def test_each_sample_is_one_jsonl_line_with_utc_ts_elapsed_and_the_whole_response(
        self, tmp_path: Path
    ) -> None:
        lines, _, _ = _run(_scenario(), tmp_path)
        assert [ln["elapsed_s"] for ln in lines[:-1]] == [
            0.0,
            10.0,
            20.0,
            30.0,
            40.0,
            50.0,
        ]
        assert lines[0] == {
            "ts": "2026-12-14T09:00:00+00:00",
            "elapsed_s": 0.0,
            "raw": _stats(2, R_polls=100),
        }
        assert lines[1]["ts"] == "2026-12-14T09:00:10+00:00"
        assert lines[1]["raw"]["board_read_park_cap"] == 0, (
            "a field the typed ParkStats drops stays in raw"
        )
        assert lines[5]["raw"]["R_polls"] == 400, (
            "a field the sampler has never heard of stays in raw"
        )

    def test_a_failed_get_is_an_error_line_and_the_run_goes_on(
        self, tmp_path: Path
    ) -> None:
        lines, summary, _ = _run(_scenario(), tmp_path)
        assert lines[2] == {
            "ts": "2026-12-14T09:00:20+00:00",
            "elapsed_s": 20.0,
            "error": "ConnectError: edge went away",
        }
        assert "raw" not in lines[2]
        assert lines[3]["raw"]["global_in_use"] == 6, (
            "the sample after the failure was taken"
        )
        assert (
            summary["samples_ok"],
            summary["samples_error"],
            summary["samples_total"],
        ) == (5, 1, 6)

    def test_the_last_line_is_the_summary_and_equals_what_run_returns(
        self, tmp_path: Path
    ) -> None:
        lines, summary, _ = _run(_scenario(), tmp_path)
        assert list(lines[-1]) == ["summary"]
        assert lines[-1]["summary"] == summary

    def test_a_long_error_message_is_cut_and_a_non_object_reply_is_an_error_sample(
        self, tmp_path: Path
    ) -> None:
        lines, summary, _ = _run(
            [RuntimeError("x" * 500), None, ["not", "an", "object"]], tmp_path
        )  # type: ignore[list-item]
        assert (
            lines[0]["error"].startswith("RuntimeError: xxx")
            and len(lines[0]["error"]) <= 200
        )
        assert lines[1]["error"].startswith("TypeError:")
        assert lines[2]["error"].startswith("TypeError:")
        assert summary["samples_error"] == 3 and summary["samples_ok"] == 0

    def test_samples_are_paced_on_the_interval_without_drift(
        self, tmp_path: Path
    ) -> None:
        # Each fetch costs 3 s of fake time; the next sample still lands on the 10 s grid.
        fake = FakeTime()

        def fetch() -> dict[str, Any]:
            fake.t += 3.0
            return _stats(1)

        out = tmp_path / "o.jsonl"
        ps.run(
            fetch,
            out=out,
            interval=10.0,
            duration=35.0,
            clock=fake.clock,
            now=fake.now,
            sleep=fake.sleep,
        )
        lines = [json.loads(line) for line in out.read_text().splitlines()]
        assert [ln["elapsed_s"] for ln in lines[:-1]] == [0.0, 10.0, 20.0, 30.0]
        assert fake.sleeps == [7.0, 7.0, 7.0], (
            "no sleep once the next sample would fall past the window"
        )

    def test_duration_bounds_the_run_and_max_samples_stops_it_early(
        self, tmp_path: Path
    ) -> None:
        fake = FakeTime()
        out = tmp_path / "o.jsonl"
        summary = ps.run(
            lambda: _stats(1),
            out=out,
            interval=10.0,
            duration=60.0,
            clock=fake.clock,
            now=fake.now,
            sleep=fake.sleep,
        )
        assert summary["samples_total"] == 6, (
            "elapsed 0..50; the sample at 60 s is past the window"
        )
        fake2 = FakeTime()
        summary2 = ps.run(
            lambda: _stats(1),
            out=tmp_path / "o2.jsonl",
            interval=10.0,
            duration=60.0,
            max_samples=2,
            clock=fake2.clock,
            now=fake2.now,
            sleep=fake2.sleep,
        )
        assert summary2["samples_total"] == 2

    def test_ctrl_c_ends_the_run_with_a_summary_of_what_was_taken(
        self, tmp_path: Path
    ) -> None:
        fake = FakeTime()
        calls = 0

        def fetch() -> dict[str, Any]:
            nonlocal calls
            calls += 1
            if calls == 3:
                raise KeyboardInterrupt
            return _stats(calls)

        out = tmp_path / "o.jsonl"
        summary = ps.run(
            fetch,
            out=out,
            interval=10.0,
            duration=3600.0,
            clock=fake.clock,
            now=fake.now,
            sleep=fake.sleep,
        )
        lines = [json.loads(line) for line in out.read_text().splitlines()]
        assert len(lines) == 3 and "summary" in lines[-1]
        assert summary["interrupted"] is True and summary["samples_ok"] == 2
        assert (summary["w"]["mean"], summary["w"]["p95"], summary["w"]["max"]) == (
            1.5,
            2,
            2,
        )


class TestSummary:
    def test_the_window_numbers_of_the_scenario(self, tmp_path: Path) -> None:
        _, s, _ = _run(_scenario(), tmp_path)
        assert s["interrupted"] is False
        assert s["elapsed_s"] == 50.0
        # W over the five ok samples: 2, 4, 6, 4, 4. p95 is the nearest rank: ceil(.95 * 5) = 5th of the sorted five.
        assert (s["w"]["mean"], s["w"]["p95"], s["w"]["max"], s["w"]["n"]) == (
            4.0,
            6,
            6,
            5,
        )
        assert s["max_global"] == {"first": 8, "last": 8}
        assert s["warnings"] == [] and s["delta_resets"] == {
            "refused_global": 0,
            "refused_claimant": 0,
            "board_read_park_cap": 0,
        }
        assert s["deltas"] == {
            "refused_global": 4,
            "refused_claimant": 2,
            "board_read_park_cap": 5,
        }
        assert s["unknown_fields"] == ["R_polls"]

    def test_r_k_avg_and_the_rule_pass_with_a_target_cap(self, tmp_path: Path) -> None:
        # R rose 300 over t=0..50 s: 6/s. k_avg = 6 / 4.0 = 1.5. R_t = 1.5 * 100 = 150 >= 100.
        _, s, _ = _run(_scenario(), tmp_path, r_field="R_polls", target_cap=100)
        assert s["r_field"] == "R_polls" and s["r_field_present"] is True
        assert s["r_rate_per_s"] == 6.0
        assert s["k_avg"] == 1.5
        assert s["target_cap"] == 100
        assert s["r_t"] == 150.0
        assert s["rule_threshold_per_s"] == 100
        assert s["rule_passes"] is True

    @pytest.mark.parametrize(
        ("target", "r_t", "passes"),
        [(50, 100.0, True), (49, 98.0, False), (51, 102.0, True)],
    )
    def test_the_rule_is_r_t_at_least_100_on_both_sides_and_at_the_edge(
        self, tmp_path: Path, target: int, r_t: float, passes: bool
    ) -> None:
        # W = 5 throughout; R rises 100 per 10 s: 10/s. k_avg = 10 / 5 = 2.0.
        _, s, _ = _run(_const(5, 100), tmp_path, r_field="R_polls", target_cap=target)
        assert s["k_avg"] == 2.0
        assert s["r_t"] == r_t and s["rule_passes"] is passes

    def test_without_a_target_cap_k_avg_is_reported_and_the_rule_is_left_out(
        self, tmp_path: Path
    ) -> None:
        _, s, _ = _run(_const(5, 100), tmp_path, r_field="R_polls")
        assert s["k_avg"] == 2.0
        assert "r_t" not in s and "rule_passes" not in s

    def test_a_missing_r_field_is_said_and_the_rule_is_not_computed(
        self, tmp_path: Path
    ) -> None:
        _, s, _ = _run(_const(5, 100), tmp_path, r_field="poll_total", target_cap=100)
        assert s["r_field"] == "poll_total" and s["r_field_present"] is False
        for key in ("r_rate_per_s", "k_avg", "r_t", "rule_passes"):
            assert key not in s
        assert s["unknown_fields"] == ["R_polls"], (
            "the unknown field is still listed, so the right name can be seen"
        )

    def test_no_r_field_flag_means_no_r_keys_at_all(self, tmp_path: Path) -> None:
        _, s, _ = _run(_const(5, 100), tmp_path)
        assert not [k for k in s if k.startswith(("r_", "k_", "rule", "target"))]

    def test_a_window_with_no_waiting_gives_a_null_k_avg_and_no_verdict(
        self, tmp_path: Path
    ) -> None:
        _, s, _ = _run(_const(0, 100), tmp_path, r_field="R_polls", target_cap=100)
        assert s["w"]["mean"] == 0.0
        assert s["r_rate_per_s"] == 10.0
        assert s["k_avg"] is None and s["r_t"] is None and s["rule_passes"] is None

    def test_a_counter_reset_is_counted_as_a_restart_not_a_negative_rate(
        self, tmp_path: Path
    ) -> None:
        # 100 -> 200 (+100), engine restarts, 5 (+5 from zero), 105 (+100): 205 over 30 s.
        responses = [_stats(5, R_polls=v) for v in (100, 200, 5, 105)]
        _, s, _ = _run(responses, tmp_path, r_field="R_polls")
        assert s["r_resets"] == 1
        assert s["r_rate_per_s"] == pytest.approx(205 / 30, abs=1e-6)

    def test_the_rate_spans_only_the_samples_that_carry_the_field_and_one_such_sample_has_no_rate(
        self, tmp_path: Path
    ) -> None:
        _, s, _ = _run(
            [_stats(3), _stats(3, R_polls=10), _stats(3)], tmp_path, r_field="R_polls"
        )
        assert (
            s["r_field_present"] is True
            and s["r_rate_per_s"] is None
            and s["k_avg"] is None
        )

    def test_a_boolean_or_text_value_is_not_a_counter(self, tmp_path: Path) -> None:
        _, s, _ = _run(
            [_stats(3, R_polls=True), _stats(3, R_polls="7")],
            tmp_path,
            r_field="R_polls",
        )
        assert s["r_field_present"] is False

    def test_a_run_with_no_good_sample_still_ends_with_a_summary(
        self, tmp_path: Path
    ) -> None:
        lines, s, _ = _run(
            [httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow")],
            tmp_path,
            r_field="R_polls",
            target_cap=10,
        )
        assert (s["samples_ok"], s["samples_error"]) == (0, 2)
        assert s["w"] is None and s["max_global"] is None and s["deltas"] is None
        assert s["r_field_present"] is False
        assert lines[-1] == {"summary": s}

    def test_the_known_fields_are_not_listed_as_unknown(self, tmp_path: Path) -> None:
        _, s, _ = _run([_stats(1, extra_one=1, per_claimant={"c": 1})], tmp_path)
        assert s["unknown_fields"] == ["extra_one"]


class TestOneProcessAssumption:
    """park_stats is per engine process (TupleRepository). A restart or several replicas behind the edge break the
    counters; the summary must say so and withhold the verdict rather than project a wrong rate."""

    def test_two_alternating_replicas_get_a_warning_and_no_verdict(
        self, tmp_path: Path
    ) -> None:
        # True k is 10: each replica holds W=5 and polls 50 a second. Replica B's counter started far higher.
        a = [_stats(5, R_polls=1000 + 500 * i) for i in range(0, 6, 2)]
        b = [_stats(5, R_polls=900_000 + 500 * i) for i in range(1, 6, 2)]
        responses = [x for pair in zip(a, b) for x in pair]
        _, s, _ = _run(responses, tmp_path, r_field="R_polls", target_cap=100)
        assert s["r_resets"] > 0
        assert any("R_polls" in w and "fell" in w for w in s["warnings"]), s["warnings"]
        assert s["k_avg"] is None and s["r_t"] is None and s["rule_passes"] is None
        assert s["verdict_withheld"], "the reason is stated"

    def test_a_restart_gives_a_non_negative_reset_aware_refusal_delta_and_a_count(
        self, tmp_path: Path
    ) -> None:
        # refused_global 5 -> 9 (+4), restart, 2 (+2 from zero), 4 (+2): 8, one reset.
        # refused_claimant rises without a reset: 1 -> 3.
        responses = [
            _stats(1, rg=5, rc=1),
            _stats(1, rg=9, rc=2),
            _stats(1, rg=2, rc=3),
            _stats(1, rg=4, rc=3),
        ]
        _, s, _ = _run(responses, tmp_path)
        assert s["deltas"]["refused_global"] == 8
        assert s["delta_resets"] == {
            "refused_global": 1,
            "refused_claimant": 0,
            "board_read_park_cap": 0,
        }
        assert s["deltas"]["refused_claimant"] == 2
        assert any("refused_global" in w and "fell" in w for w in s["warnings"])

    def test_warnings_are_computed_without_an_r_field_and_a_restart_withholds_a_stated_verdict(
        self, tmp_path: Path
    ) -> None:
        _, s, _ = _run([_stats(2, bcap=7), _stats(2, bcap=1)], tmp_path)
        assert any("board_read_park_cap" in w for w in s["warnings"])
        assert "verdict_withheld" not in s, "no r_field, no verdict to withhold"
        second = tmp_path / "second"
        second.mkdir()
        _, s2, _ = _run(
            [_stats(2, R_polls=10, bcap=7), _stats(2, R_polls=20, bcap=1)],
            second,
            r_field="R_polls",
            target_cap=100,
        )
        assert s2["rule_passes"] is None and s2["k_avg"] is None and s2["r_t"] is None
        assert "board_read_park_cap" in s2["verdict_withheld"]

    def test_a_changing_max_global_or_max_per_claimant_is_a_warning_and_withholds(
        self, tmp_path: Path
    ) -> None:
        responses = [
            _stats(5, R_polls=1000),
            _stats(5, R_polls=1500, max_global=16),
            _stats(5, R_polls=2000),
        ]
        _, s, _ = _run(responses, tmp_path, r_field="R_polls", target_cap=100)
        assert any("max_global" in w and "more than one" in w for w in s["warnings"])
        assert s["max_global"] == {"first": 8, "last": 8}
        assert s["rule_passes"] is None and s["verdict_withheld"]

    def test_max_per_claimant_changing_is_a_warning(self, tmp_path: Path) -> None:
        a, b = _stats(1), _stats(1)
        b["max_per_claimant"] = 2
        _, s, _ = _run([a, b], tmp_path)
        assert any("max_per_claimant" in w for w in s["warnings"])

    def test_one_engine_process_has_no_warning_and_a_verdict(
        self, tmp_path: Path
    ) -> None:
        _, s, _ = _run(_const(5, 100), tmp_path, r_field="R_polls", target_cap=50)
        assert s["warnings"] == [] and "verdict_withheld" not in s
        assert s["rule_passes"] is True

    def test_target_cap_without_r_field_is_a_warning(self, tmp_path: Path) -> None:
        _, s, _ = _run(_const(5, 100), tmp_path, target_cap=50)
        assert any("--target-cap" in w and "--r-field" in w for w in s["warnings"])


class TestSummaryExtras:
    def test_p95_is_the_nearest_rank_and_below_max(self, tmp_path: Path) -> None:
        _, s, _ = _run([_stats(w) for w in range(1, 21)], tmp_path)
        assert s["w"]["p95"] == 19 and s["w"]["max"] == 20 and s["w"]["n"] == 20

    def test_k_avg_uses_the_w_of_the_samples_that_carry_the_counter(
        self, tmp_path: Path
    ) -> None:
        # t=0..20: W=2, no counter. t=30..50: W=10, counter 0, 100, 200 (10/s over 20 s). k = 10 / 10 = 1.0.
        # Over the whole window the mean W is 6, which would have given 1.666667.
        responses = [_stats(2), _stats(2), _stats(2)] + [
            _stats(10, R_polls=v) for v in (0, 100, 200)
        ]
        _, s, _ = _run(responses, tmp_path, r_field="R_polls")
        assert s["k_avg"] == 1.0 and s["r_rate_per_s"] == 10.0
        assert (s["r_n"], s["r_span_s"], s["r_w_mean"]) == (3, 20.0, 10.0)
        assert (s["w"]["n"], s["w"]["span_s"], s["w"]["mean"]) == (6, 50.0, 6.0)

    def test_w_halves_at_max_fraction_and_max_gap(self, tmp_path: Path) -> None:
        responses = [
            _stats(0),
            _stats(2),
            _stats(8),
            _stats(8),
            httpx.ReadTimeout("x"),
            _stats(4),
        ]
        _, s, _ = _run(responses, tmp_path)
        # ok samples at t=0, 10, 20, 30, 50: W = 0, 2, 8, 8, 4; halves split at n // 2 = 2.
        assert s["w"]["mean_first_half"] == 1.0
        assert s["w"]["mean_second_half"] == pytest.approx(20 / 3)
        assert s["at_max_global_fraction"] == pytest.approx(2 / 5)
        assert s["max_gap_s"] == 20.0

    def test_a_single_ok_sample_has_no_second_half_and_no_gap(
        self, tmp_path: Path
    ) -> None:
        _, s, _ = _run([_stats(3)], tmp_path)
        assert s["w"]["mean_first_half"] is None and s["w"]["mean_second_half"] == 3.0
        assert s["max_gap_s"] is None

    def test_what_was_not_measured_and_the_route_mix_are_stated_in_every_summary(
        self, tmp_path: Path
    ) -> None:
        _, s, _ = _run([_stats(1)], tmp_path)
        assert s["not_measured"] == ["edge long-poll refusals"]
        assert (
            "blocking rd" in s["note"]
            and "8ce93db1e2" in s["note"]
            and "rollout" in s["note"]
        )
        empty = tmp_path / "empty"
        empty.mkdir()
        _, s2, _ = _run([httpx.ReadTimeout("x")], empty)
        assert (
            s2["not_measured"] == ["edge long-poll refusals"]
            and s2["note"] == s["note"]
        )


class TestSlowGet:
    def test_a_slow_get_skips_the_missed_slots_instead_of_catching_up_back_to_back(
        self, tmp_path: Path
    ) -> None:
        fake = FakeTime()
        calls = 0

        def fetch() -> dict[str, Any]:
            nonlocal calls
            calls += 1
            if calls == 2:
                fake.t += 25.0  # the sample due at 10 s takes 25 s; slots 20 and 30 are missed
            return _stats(1)

        out = tmp_path / "o.jsonl"
        ps.run(
            fetch,
            out=out,
            interval=10.0,
            duration=70.0,
            clock=fake.clock,
            now=fake.now,
            sleep=fake.sleep,
        )
        lines = [json.loads(line) for line in out.read_text().splitlines()]
        assert [ln["elapsed_s"] for ln in lines[:-1]] == [0.0, 10.0, 40.0, 50.0, 60.0]


class _FakeStore:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def _get(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((args, kwargs))
        return _stats(1)


class TestReadOnly:
    def test_the_default_fetch_is_one_get_of_park_stats_and_nothing_else(self) -> None:
        store = _FakeStore()
        fetch = ps.store_fetch(store)  # type: ignore[arg-type]
        assert fetch() == _stats(1)
        assert store.calls == [(("/park_stats",), {})]


class TestMain:
    def test_main_samples_writes_the_file_and_echoes_the_summary_line(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        out = tmp_path / "m.jsonl"
        fake = FakeTime()
        feed = iter(_const(5, 100))
        rc = ps.main(
            [
                "--out",
                str(out),
                "--interval",
                "10",
                "--duration",
                "40",
                "--r-field",
                "R_polls",
                "--target-cap",
                "50",
            ],
            fetch=lambda: next(feed),
            clock=fake.clock,
            now=fake.now,
            sleep=fake.sleep,
        )
        assert rc == 0
        written = [json.loads(line) for line in out.read_text().splitlines()]
        echoed = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert echoed == written[-1]
        assert (
            echoed["summary"]["rule_passes"] is True
            and echoed["summary"]["samples_ok"] == 4
        )

    def test_out_is_required_and_the_defaults_are_10_s_for_an_hour(self) -> None:
        with pytest.raises(SystemExit):
            ps.main([], fetch=lambda: _stats(1))
        args = ps.parse_args(["--out", "x.jsonl"])
        assert (args.interval, args.duration, args.target_cap, args.r_field) == (
            10.0,
            3600.0,
            None,
            None,
        )

    def test_an_existing_out_file_is_refused_with_exit_2_and_nothing_is_written(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        out = tmp_path / "old.jsonl"
        out.write_text("keep me\n")

        def never() -> dict[str, Any]:
            raise AssertionError("no GET before the file is accepted")

        assert ps.main(["--out", str(out)], fetch=never) == 2
        assert out.read_text() == "keep me\n"
        captured = capsys.readouterr()
        assert captured.out == "" and "already exists" in captured.err

    def test_help_states_the_one_process_assumption(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as exc:
            ps.parse_args(["--help"])
        assert exc.value.code == 0
        assert "one engine process" in capsys.readouterr().out

    def test_a_non_positive_interval_is_refused(self) -> None:
        with pytest.raises(SystemExit):
            ps.parse_args(["--out", "x.jsonl", "--interval", "0"])


# ── the engine ──────────────────────────────────────────────────────────────

#: A hang bound, not a performance assertion.
_HANG_S = 60.0
#: How long the parked read may park if nothing writes; the test writes a row long before.
_PARK_S = 20  # the engine refuses a park above 25 s


def test_engine_a_sample_taken_while_a_read_is_parked_shows_it_in_the_raw_response(
    t2_service_env: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Three samples against a real engine: before a blocking read parks, while it is parked, after a row releases it.

    The engine's own ``global_in_use`` gauge says when the read holds a park slot, so the test waits on that, never
    on a sleep. Sample 2 is the one that matters: ``global_in_use`` is above sample 1's and ``board_read_park_cap`` is in
    the raw response, which the typed ``ParkStats`` drops.
    """
    observer, reader, writer = HttpTupleStore(), HttpTupleStore(), HttpTupleStore()
    session = f"ps-{uuid.uuid4().hex[:12]}"
    box: dict[str, Any] = {}

    def park() -> None:
        try:
            box["rows"] = reader.rd(
                "session/state", {"session": session}, n=1, timeout_s=_PARK_S
            )
        except BaseException as exc:  # noqa: BLE001 -- handed to the test thread
            box["error"] = exc

    thread = threading.Thread(target=park, daemon=True)
    base_fetch = ps.store_fetch(observer)
    n = 0

    def fetch() -> dict[str, Any]:
        nonlocal n
        n += 1
        if n == 1:
            return base_fetch()
        if n == 2:
            baseline = box["baseline"] = int(observer.park_stats().global_in_use)
            thread.start()

            def not_parked() -> object:
                if not thread.is_alive():
                    thread.join()
                    pytest.fail(
                        "the blocking read returned without parking: "
                        f"error={box.get('error')!r} rows={box.get('rows')!r}"
                    )
                in_use = observer.park_stats().global_in_use
                return in_use <= baseline and {"baseline": baseline, "in_use": in_use}

            settle(
                not_parked,
                _HANG_S,
                interval=0.02,
                what="the blocking read's park",
            )
            return base_fetch()
        writer.out(
            "session/state",
            {"session": session},
            body="arrived",
            nonce=f"n-{uuid.uuid4().hex[:12]}",
        )
        thread.join(_HANG_S)
        assert not thread.is_alive(), "the parked read never returned"
        return base_fetch()

    out = tmp_path / "engine.jsonl"
    try:
        summary = ps.run(
            fetch,
            out=out,
            interval=0.2,
            duration=_HANG_S,
            max_samples=3,
            r_field="poll_total",
        )
    finally:
        observer.close()
        reader.close()
        writer.close()

    assert "error" not in box, box.get("error")
    assert [r.body for r in box["rows"]] == ["arrived"]
    lines = [json.loads(line) for line in out.read_text().splitlines()]
    samples, last = lines[:-1], lines[-1]
    assert len(samples) == 3 and all("raw" in s for s in samples), samples
    before, during, after = (s["raw"] for s in samples)
    assert during["global_in_use"] >= 1 and during["global_in_use"] > box["baseline"]
    assert "board_read_park_cap" in during, (
        "the raw response keeps the field ParkStats drops"
    )
    assert after["global_in_use"] < during["global_in_use"], (
        "the park is released by the third sample"
    )
    assert last == {"summary": summary}
    assert summary["samples_ok"] == 3 and summary["w"]["max"] >= 1
    assert summary["r_field_present"] is False, (
        "no poll counter exists until RDR-267 Step 1; the summary says so"
    )
    with capsys.disabled():
        sys.stdout.write("\n-- park_stats_sample engine output --\n" + out.read_text())
