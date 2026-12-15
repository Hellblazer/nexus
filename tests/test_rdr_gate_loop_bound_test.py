# SPDX-License-Identifier: AGPL-3.0-or-later
"""The audit preamble's gate-loop bound test compares like with like.

The doctrine's test (orchestration SKILL § bounds): across RDRs gated before
and since the round cap shipped, findings per round must rise while rounds
per RDR fall. RDRs gated before the cap carry no ``prior:`` chain and mostly
no critique rows, so each read as one round with only its final count, while
the "since" side counted every round: the audit printed a rise that was only
a change in what was recorded. These tests pin the comparison to RDRs whose
per-round history is complete, and the final-round comparison to both sides.

Substrate-free: the function takes the T2 rows the preamble already read.
"""
from __future__ import annotations

from nexus.commands._rdr_gate_loop_health import (
    GATE_CAP_SHIPPED,
    MIN_COMPLETE_PER_SIDE,
    gate_loop_health_lines,
)


def _gate(num: int, date: str, critical: int, prior: str = "") -> dict:
    content = f'outcome: "PASSED"\ndate: "{date}"\ncritical_count: {critical}\n'
    if prior:
        content += f"prior: {prior}\n"
    return {"title": f"{num}-gate-latest", "content": content}


def _critique(num: int, day: str) -> dict:
    return {"title": f"{num}-gate-critique-{day}", "content": f"round on {day}"}


def _bound_lines(lines: list[str]) -> list[str]:
    return [ln for ln in lines if ln.startswith("Bound test")]


def _final_lines(lines: list[str]) -> list[str]:
    return [ln for ln in lines if ln.startswith("Final-round Criticals")]


def test_unrecorded_history_is_not_reported_as_a_rise():
    """Pre-cap RDRs with only a final record, post-cap RDRs with every round.
    The old test printed "rounds 1.0 -> 2.x" and "Criticals per round" rising;
    nothing about the gate changed, only what was recorded."""
    rows = [
        _gate(10, "2026-06-01", 0),
        _gate(11, "2026-06-10", 1),
        _gate(12, "2026-07-01", 0),
        _gate(300, "2026-09-20", 0, prior="[3] (BLOCKED 2C), [2] (BLOCKED 3C)"),
        _gate(301, "2026-09-25", 0, prior="[5] (BLOCKED 2C), [4] (BLOCKED 1C)"),
    ]
    lines = gate_loop_health_lines(rows)
    bound = _bound_lines(lines)
    assert len(bound) == 1, lines
    assert "not yet measurable" in bound[0], bound
    assert "rounds per RDR" not in bound[0], bound
    # Both sides are named, with what was excluded and why.
    assert "complete" in bound[0], bound
    assert "before: 0 of 3" in bound[0] and "since: 2 of 2" in bound[0], bound


def test_complete_histories_on_both_sides_are_compared_and_the_line_says_so():
    rows = [
        _gate(100, "2026-08-01", 0, prior="[1] (BLOCKED 3C), [2] (BLOCKED 2C)"),
        _gate(101, "2026-08-02", 1, prior="[3] (BLOCKED 2C)"),
        _gate(300, "2026-09-08", 0),
        _critique(300, "2026-09-08"),
        # Pre-cap, final record only: excluded, not counted as one round.
        _gate(102, "2026-08-03", 0),
    ]
    lines = gate_loop_health_lines(rows)
    bound = _bound_lines(lines)
    assert len(bound) == 1, lines
    line = bound[0]
    assert "complete" in line, line
    assert "before: 2 of 3" in line and "since: 1 of 1" in line, line
    assert "rounds per RDR 2.5 -> 1.0" in line, line
    assert "Criticals per round 1.58 -> 0.00" in line, line


def test_under_the_minimum_per_side_the_numbers_print_with_no_verdict():
    """Two before, one since: the figures print, flagged as too few to conclude,
    and no verdict sentence follows."""
    rows = [
        _gate(100, "2026-08-01", 0, prior="[1] (BLOCKED 3C), [2] (BLOCKED 2C)"),
        _gate(101, "2026-08-02", 1, prior="[3] (BLOCKED 2C)"),
        _gate(300, "2026-09-08", 0),
        _critique(300, "2026-09-08"),
    ]
    lines = gate_loop_health_lines(rows)
    bound = _bound_lines(lines)[0]
    assert "too few complete histories to conclude" in bound, bound
    assert f"at least {MIN_COMPLETE_PER_SIDE}" in bound, bound
    assert "rounds per RDR 2.5 -> 1.0" in bound, bound
    text = "\n".join(lines)
    for verdict in ("BOTH FELL", "bound is doing its job", "Mixed"):
        assert verdict not in text, text


def _cohort(first_num: int, n: int, day: str, chain: str) -> list[dict]:
    return [_gate(first_num + i, day, 0, prior=chain) for i in range(n)]


def test_both_falling_over_the_minimum_gives_the_verdict():
    n = MIN_COMPLETE_PER_SIDE
    rows = _cohort(100, n, "2026-08-01", "[1] (BLOCKED 3C), [2] (BLOCKED 2C), [3] (BLOCKED 2C)")
    rows += _cohort(300, n, "2026-09-20", "[9] (BLOCKED 1C)")
    lines = gate_loop_health_lines(rows)
    assert any("BOTH FELL" in ln for ln in lines), lines
    assert "too few" not in _bound_lines(lines)[0]


def test_a_difference_inside_the_tolerance_is_not_a_finding():
    """Rounds 2.02 against 2.00 and Criticals 0.503 against 0.500 both "fell",
    and the audit said BOTH FELL. A difference that small is flat."""
    rows = _cohort(100, 49, "2026-08-01", "[1] (BLOCKED 1C)")
    rows += [_gate(199, "2026-08-01", 0, prior="[2] (BLOCKED 1C), [1] (BLOCKED 1C)")]
    rows += _cohort(300, 50, "2026-09-20", "[9] (BLOCKED 1C)")
    lines = gate_loop_health_lines(rows)
    text = "\n".join(lines)
    assert "rounds per RDR 2.0 -> 2.0" in text, text
    assert "BOTH FELL" not in text and "bound is doing its job" not in text, text
    assert "Mixed" in text, text


def test_a_one_round_gate_with_a_critique_record_is_complete():
    rows = [
        _gate(100, "2026-08-01", 0),
        _critique(100, "2026-08-01"),
        _gate(300, "2026-09-08", 0),
        _critique(300, "2026-09-08"),
    ]
    bound = _bound_lines(gate_loop_health_lines(rows))
    assert "rounds per RDR 1.0 -> 1.0" in bound[0], bound


def test_rounds_beyond_the_recorded_series_are_incomplete():
    """Three critique records but a chain naming only one earlier round: the
    series has fewer entries than rounds, so the RDR is excluded."""
    rows = [
        _gate(100, "2026-08-01", 0, prior="[1] (BLOCKED 2C)"),
        *[_critique(100, f"2026-08-0{i}") for i in range(1, 4)],
        _gate(300, "2026-09-08", 0, prior="[2] (BLOCKED 1C)"),
    ]
    bound = _bound_lines(gate_loop_health_lines(rows))
    assert "not yet measurable" in bound[0], bound
    assert "before: 0 of 1" in bound[0] and "since: 1 of 1" in bound[0], bound


def test_cap_day_gate_is_placed_before_the_cap():
    """RDR-204: ten rounds, every one before the cap commit at 12:58 on
    2026-09-07, record dated that day. A date compare put it on the since side."""
    assert GATE_CAP_SHIPPED.startswith("2026-09-07T12:58"), GATE_CAP_SHIPPED
    chain = ", ".join(f"[{i}] (BLOCKED {c}C)" for i, c in enumerate((2, 1, 2, 2, 1, 0, 1, 0, 3), 1))
    rows = [
        _gate(204, "2026-09-07", 0, prior=chain),
        _gate(205, "2026-09-09", 0, prior="[50] (BLOCKED 2C)"),
    ]
    lines = gate_loop_health_lines(rows)
    bound = _bound_lines(lines)[0]
    assert "before: 1 of 1" in bound and "since: 1 of 1" in bound, bound
    assert "rounds per RDR 10.0 -> 2.0" in bound, bound


def test_final_round_criticals_compare_every_rdr_on_both_sides():
    rows = [
        _gate(10, "2026-06-01", 1),
        _gate(11, "2026-06-10", 1),
        _gate(12, "2026-07-01", 0),
        _gate(300, "2026-09-20", 0, prior="[3] (BLOCKED 2C)"),
        _gate(301, "2026-09-25", 0),
    ]
    lines = gate_loop_health_lines(rows)
    final = _final_lines(lines)
    assert len(final) == 1, lines
    assert "before: 3" in final[0] and "since: 2" in final[0], final
    assert "0.67 -> 0.00" in final[0], final


def test_an_undated_gate_record_is_excluded_not_placed_on_a_side():
    rows = [
        {"title": "10-gate-latest", "content": 'outcome: "PASSED"\ncritical_count: 2\nprior: [1] (BLOCKED 2C)\n'},
        _gate(300, "2026-09-20", 0, prior="[3] (BLOCKED 2C)"),
    ]
    lines = gate_loop_health_lines(rows)
    bound = _bound_lines(lines)[0]
    assert "1 undated" in bound, bound
    assert "before: 0 of 0" in bound, bound


def test_the_per_rdr_lines_are_unchanged():
    chain = "[9] (BLOCKED 3C), [8] (PASSED 0C 2S), [7] (BLOCKED 1C), [6] (BLOCKED 2C)"
    rows = [_gate(204, "2026-09-07", 0, prior=chain)]
    lines = gate_loop_health_lines(rows)
    assert lines[0].startswith("- RDR-204: 5 rounds; Criticals per round: 2, 1, 0, 3, 0; residuals: 0"), lines
    assert "cap did not end the loop" in lines[0], lines
