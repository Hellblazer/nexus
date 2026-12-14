# SPDX-License-Identifier: AGPL-3.0-or-later
"""Close overrides carry a kind, and only real ones count toward the 20% trigger.

Eleven overrides in one window were all ``partial`` verdicts with no Critical
at the final round: seven were findings fixed without a critic re-run, four a
gap Sam accepted, none a wrong critic. One counter over all of them said the
critic was overridden 52% of the time. The audit now splits them by `kind:`
and flags the critic prompt for tuning only when real overrides (an accepted
gap or a wrong critic) exceed 20% of closes in 30 days (RDR-069).

Substrate-free: the function takes the T2 rows the audit preamble read.
"""
from __future__ import annotations

from pathlib import Path

from nexus.commands._rdr_close_overrides import close_override_lines

TODAY = "2026-12-14"


def _closed(num: int, day: str = "2026-12-01") -> dict:
    return {"title": str(num), "content": f"id: RDR-{num}\nstatus: closed\nclosed_date: {day}\n"}


def _override(num: int, kind: str | None, day: str = "2026-12-05") -> dict:
    body = f"critic_verdict: partial\nrdr_id: {num}\n" + (f"kind: {kind}\n" if kind is not None else "")
    return {"title": f"{num}-close-override-{day}", "content": body}


def _text(rows: list[dict]) -> str:
    return "\n".join(close_override_lines(rows, today=TODAY))


def test_each_kind_is_reported_separately_and_a_missing_kind_is_unclassified():
    rows = [_closed(n) for n in range(1, 11)] + [
        _override(1, "fixed-not-rerun"), _override(2, "fixed-not-rerun"), _override(3, "accepted-gap"),
        _override(4, None), _override(5, "something-else"),
    ]
    text = _text(rows)
    assert "5 overrides against 10 closes" in text, text
    assert "fixed-not-rerun 2" in text and "accepted-gap 1" in text and "critic-wrong 0" in text, text
    assert "unclassified 2" in text, text  # no kind, and a kind the skill does not define


def test_fixed_not_rerun_and_unclassified_do_not_reach_the_trigger():
    rows = [_closed(n) for n in range(1, 6)] + [
        _override(1, "fixed-not-rerun"), _override(2, "fixed-not-rerun"), _override(3, "fixed-not-rerun"),
        _override(4, None),
    ]
    text = _text(rows)
    assert "Real overrides" in text and "0 against 5 closes" in text, text
    assert "under the 20% trigger" in text, text
    assert "tuning" not in text, text


def test_real_overrides_over_twenty_percent_flag_the_critic_prompt():
    rows = [_closed(n) for n in range(1, 6)] + [_override(1, "accepted-gap"), _override(2, "critic-wrong")]
    text = _text(rows)
    assert "2 against 5 closes (40%)" in text, text
    assert "above the 20% trigger" in text and "critic prompt" in text, text
    assert "RDR-" not in text, text  # nexus-only record numbers do not go out to every user


def test_unclassified_overrides_that_could_tip_the_ratio_make_it_undecidable():
    """Eleven unclassified overrides against 23 closes read as 0 real, "under
    the trigger"; four of them were accepted gaps. When real alone is under 20%
    but real plus unclassified is over, the row says it cannot decide."""
    rows = [_closed(n) for n in range(1, 6)] + [_override(1, "fixed-not-rerun"), _override(2, None), _override(3, None)]
    text = _text(rows)
    assert "not decidable: 2 unclassified" in text, text
    assert "under the 20% trigger" not in text, text


def test_unclassified_under_the_line_even_if_all_were_real_stay_under():
    rows = [_closed(n) for n in range(1, 11)] + [_override(1, None), _override(2, "fixed-not-rerun")]
    text = _text(rows)
    assert "under the 20% trigger" in text and "not decidable" not in text, text


def test_real_overrides_at_exactly_twenty_percent_do_not_flag():
    rows = [_closed(n) for n in range(1, 6)] + [_override(1, "accepted-gap")]
    text = _text(rows)
    assert "1 against 5 closes (20%)" in text and "under the 20% trigger" in text, text


def test_overrides_outside_the_window_are_not_counted():
    rows = [_closed(1), _override(1, "accepted-gap", day="2026-10-01")]
    assert "0 overrides against 1 close" in _text(rows)


def test_overrides_with_no_dated_closes_are_called_out():
    text = _text([_override(1, "critic-wrong")])
    assert "no dated closes" in text, text


def test_the_skill_names_the_three_kinds_and_drops_the_advisory_sentence():
    skill = (Path(__file__).resolve().parent.parent / "conexus" / "skills" / "rdr-close" / "SKILL.md").read_text(encoding="utf-8")
    for kind in ("fixed-not-rerun", "accepted-gap", "critic-wrong"):
        assert kind in skill, kind
    assert "kind: {kind}" in skill
    assert "advisory mode" not in skill
    assert "degrades" not in skill
    assert "RDR-0" not in skill.split("Override audit entry")[1].split("Scenario 4")[0]
    assert "Sam" not in skill


def test_the_audit_preamble_still_reaches_the_function_under_its_old_name():
    import nexus.commands.rdr as rdr_mod

    assert rdr_mod._close_override_lines is close_override_lines
