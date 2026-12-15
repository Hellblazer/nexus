# SPDX-License-Identifier: AGPL-3.0-or-later
"""The audit preamble's "Gate loop health" block, moved out of ``rdr.py``.

Per gated RDR: rounds, the Criticals-per-round series read from the ``prior:``
chain plus the record itself, residuals, and a flag when the loop ran past the
round cap. Then the doctrine's own test (conexus/skills/orchestration/SKILL.md
§ bounds): across RDRs gated before and since the cap shipped, findings per
round must rise while rounds per RDR fall; when both fall the bound is
suppressing recall (nexus-zbdm0; critique [24884] Critical 1).

The test compares only RDRs whose per-round history was recorded. An RDR gated
before the cap has no ``prior:`` chain and usually no critique rows; read as
one round with only its final count, it made "rounds per RDR" and "Criticals
per round" rise across the cap on a change in what was recorded alone.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from nexus.commands._rdr_gate_ruling import rounds_since_ruling, ruling_refs

#: The cap commit (aa8267eeb4, nexus-g7zgw.2), as a timestamp. Gate records
#: carry a date, not a time, so the comparison is by day: a record dated on
#: the cap's own day is placed BEFORE it (RDR-204 ran all ten rounds that
#: morning, accepted at 11:32, and the cap landed at 12:58). A record dated
#: later is "since".
GATE_CAP_SHIPPED: str = "2026-09-07T12:58:21-07:00"
_CAP_DAY: str = GATE_CAP_SHIPPED[:10]
#: The bound test says nothing with fewer complete histories than this on a
#: side: it prints the figures and no verdict.
MIN_COMPLETE_PER_SIDE: int = 5
#: A difference smaller than this is flat (2.286 rounds against 2.270 is not a
#: fall): rounds per RDR, and Criticals per round.
_TOL_ROUNDS: float = 0.25
_TOL_CRITICALS: float = 0.05
_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class _Gated:
    rounds: int
    criticals_per_round: float | None  # mean of the known per-round counts
    final_criticals: int | None
    complete: bool  # a Critical count is recorded for every round
    day: str  # ISO date, or "" when the record carries none


def _summarize(rows: list[dict], rdr_id: str, content: str) -> tuple[_Gated, list[str]]:
    from nexus.commands.rdr import (  # noqa: PLC0415 — circular-dep avoidance: rdr.py imports this module at load
        _distinct_critique_rows,
        _preamble_parse_t2_field,
        _t2_field_block,
    )

    prior = _t2_field_block(content, "prior")
    entries = re.findall(r"\[\d+\]\s*(?:\(([^)]*)\))?", prior)
    series: list[str] = []
    for e in reversed(entries):
        c = re.search(r"(\d+)C\b", e or "")
        series.append(c.group(1) if c else "?")
    latest_c = (_preamble_parse_t2_field(content, "critical_count") or "").strip()
    series.append(latest_c if latest_c.isdigit() else "?")
    # The critique records are the count nobody retypes; the chain can
    # undercount (deep critique [24873]), so the larger wins, exactly as
    # in _gate_round_lines.
    critique_count = len(_distinct_critique_rows(rows, rdr_id))
    rounds = max(len(entries) + 1, critique_count)
    known = [int(x) for x in series if x.isdigit()]
    # History is evidence of rounds, not their absence: a record with neither
    # a chain nor a critique row shows only its final round, and a series
    # shorter than the rounds, or with an unreadable entry, has gaps.
    complete = bool(entries or critique_count) and len(series) == rounds and len(known) == rounds
    day_raw = (_preamble_parse_t2_field(content, "date") or "").strip()
    day = day_raw[:10] if _ISO_DAY.fullmatch(day_raw[:10]) else ""
    gated = _Gated(
        rounds=rounds,
        criticals_per_round=(sum(known) / len(known)) if known else None,
        final_criticals=int(latest_c) if latest_c.isdigit() else None,
        complete=complete,
        day=day,
    )
    return gated, series


def gate_loop_health_lines(rows: list[dict]) -> list[str]:
    from nexus.commands.rdr import (  # noqa: PLC0415 — circular-dep avoidance: rdr.py imports this module at load
        GATE_MAX_ANY_CRITICAL_ROUNDS,
        _residual_count,
    )

    out: list[str] = []
    before: list[_Gated] = []
    since: list[_Gated] = []
    undated = 0
    for row in sorted(rows, key=lambda r: str(r.get("title", ""))):
        m = re.match(r"^(\d+)-gate-latest$", str(row.get("title", "")))
        if not m:
            continue
        content = str(row.get("content", ""))
        gated, series = _summarize(rows, m.group(1), content)
        line = (
            f"- RDR-{m.group(1)}: {gated.rounds} round{'s' if gated.rounds != 1 else ''}; "
            f"Criticals per round: {', '.join(series)}; residuals: {_residual_count(content)}"
        )
        # A round that reviewed a design change the user ruled restarts the count:
        # listed here, and only the rounds since the last one can overrun the cap.
        refs = ruling_refs(content)
        since_ruling = rounds_since_ruling(content)
        counted = since_ruling if since_ruling is not None else gated.rounds
        if refs:
            line += (
                f"; {len(refs)} ruling round{'s' if len(refs) != 1 else ''} ({', '.join(refs)}); "
                f"{counted} round{'s' if counted != 1 else ''} since the last, not counted toward the cap"
            )
            if len(refs) > 1:
                line += (
                    "; more than one ruling round: check that each reviewed a ruled design change "
                    "and none only restarted the count"
                )
        if counted > GATE_MAX_ANY_CRITICAL_ROUNDS + 1:
            line += (
                f"; the cap did not end the loop (more than {GATE_MAX_ANY_CRITICAL_ROUNDS + 1} rounds): "
                "check whether findings per round fell while rounds kept coming"
            )
        out.append(line)
        if gated.criticals_per_round is None:
            continue
        if not gated.day:
            undated += 1
        else:
            (since if gated.day > _CAP_DAY else before).append(gated)
    if not out:
        return out
    out.append("")

    def _mean(values: list[float]) -> float:
        return sum(values) / len(values)

    done_b = [g for g in before if g.complete]
    done_s = [g for g in since if g.complete]
    scope = (
        f"complete gate histories only, cap shipped {_CAP_DAY}; "
        f"before: {len(done_b)} of {len(before)}, since: {len(done_s)} of {len(since)}"
    )
    if done_b and done_s:
        r_b, r_s = _mean([g.rounds for g in done_b]), _mean([g.rounds for g in done_s])
        f_b = _mean([g.criticals_per_round for g in done_b])  # type: ignore[misc]
        f_s = _mean([g.criticals_per_round for g in done_s])  # type: ignore[misc]
        excluded = len(before) + len(since) - len(done_b) - len(done_s)
        out.append(
            f"Bound test ({scope}; excluded: {excluded} without a per-round history, {undated} undated): "
            f"rounds per RDR {r_b:.1f} -> {r_s:.1f}; Criticals per round {f_b:.2f} -> {f_s:.2f}."
        )
        if min(len(done_b), len(done_s)) < MIN_COMPLETE_PER_SIDE:
            out[-1] = out[-1][:-1] + (
                f"; too few complete histories to conclude (at least {MIN_COMPLETE_PER_SIDE} on each side)."
            )
        else:
            rounds_fell = r_s - r_b < -_TOL_ROUNDS
            findings_fell = f_s - f_b < -_TOL_CRITICALS
            if rounds_fell and findings_fell:
                out.append(
                    "BOTH FELL: the round cap may be suppressing recall. Revert to full-review "
                    "rounds for the next gate and surface it (orchestration doctrine)."
                )
            elif rounds_fell:
                out.append("Rounds fell and findings per round did not: the bound is doing its job.")
            else:
                out.append(
                    f"Mixed: rounds did not fall by more than {_TOL_ROUNDS}; the cap is not the limiting factor yet."
                )
    else:
        out.append(
            f"Bound test: not yet measurable ({scope}; {undated} undated); it needs both sides, "
            "and an RDR with no per-round record is not counted as one round."
        )
    # The one number every record carries on both sides of the cap.
    fin_b = [g.final_criticals for g in before if g.final_criticals is not None]
    fin_s = [g.final_criticals for g in since if g.final_criticals is not None]
    if fin_b and fin_s:
        out.append(
            f"Final-round Criticals per RDR (before: {len(fin_b)}, since: {len(fin_s)}): "
            f"{_mean(fin_b):.2f} -> {_mean(fin_s):.2f}."
        )
    return out
