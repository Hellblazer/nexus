# SPDX-License-Identifier: AGPL-3.0-or-later
"""The audit preamble's close-override row, moved out of ``rdr.py``.

A close override is a ``*-close-override-*`` record the rdr-close skill writes
when the user closes past a critic verdict. Each carries a ``kind:``:

- ``fixed-not-rerun``: every finding was fixed and the critic was not run again
- ``accepted-gap``: the user accepted a known gap
- ``critic-wrong``: the critic's finding was a false positive

A record with no ``kind:`` (every record written before the field existed), or
one the skill does not define, counts as ``unclassified``. Only a real override
(``accepted-gap`` or ``critic-wrong``) says anything about the critic; above 20%
of closes in 30 days the row flags the critic prompt for tuning.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

OVERRIDE_KINDS: tuple[str, ...] = ("fixed-not-rerun", "accepted-gap", "critic-wrong")
REAL_OVERRIDE_KINDS: tuple[str, ...] = ("accepted-gap", "critic-wrong")
REAL_OVERRIDE_TRIGGER_PCT: int = 20


def close_override_lines(rows: list[dict], today: str) -> list[str]:
    """Audit row: closes and `*-close-override-*` records in the last 30 days,
    the overrides by kind, and the real-override ratio against the 20% trigger
    (nexus-5r0ho item 3)."""
    from nexus.commands.rdr import (  # noqa: PLC0415 — circular-dep avoidance: rdr.py imports this module at load
        _audit_rows_one_per_rdr,
        _preamble_parse_t2_field,
        _rdr_number_of_title,
    )

    end = date.fromisoformat(today)
    start = end - timedelta(days=30)

    def _in_window(s: str) -> bool:
        try:
            return start <= date.fromisoformat(s[:10]) <= end
        except ValueError:
            return False

    def _parses(s: str) -> bool:
        try:
            date.fromisoformat(s[:10])
            return True
        except ValueError:
            return False

    closes = 0
    kinds: Counter[str] = Counter()
    undated: list[str] = []
    for row in _audit_rows_one_per_rdr(rows):
        if not isinstance(row, dict):
            continue
        title = str(row.get("title", ""))
        content = str(row.get("content", ""))
        if "-close-override-" in title:
            if _in_window(title.rsplit("-close-override-", 1)[-1]):
                kind = (_preamble_parse_t2_field(content, "kind") or "").strip().lower()
                kinds[kind if kind in OVERRIDE_KINDS else "unclassified"] += 1
            continue
        num = _rdr_number_of_title(title)
        if num is None:
            continue
        if (_preamble_parse_t2_field(content, "status") or "").strip().lower() != "closed":
            continue
        closed_on = (_preamble_parse_t2_field(content, "closed_date") or _preamble_parse_t2_field(content, "closed") or "").strip()
        if not _parses(closed_on):
            undated.append(f"RDR-{num}")
        elif _in_window(closed_on):
            closes += 1
    overrides = sum(kinds.values())
    real = sum(kinds[k] for k in REAL_OVERRIDE_KINDS)
    pct = (100 * overrides / closes) if closes else 0.0
    real_pct = (100 * real / closes) if closes else 0.0
    by_kind = ", ".join(f"{k} {kinds[k]}" for k in (*OVERRIDE_KINDS, "unclassified"))
    lines = [
        f"**Close overrides (last 30 days to {today})**: {overrides} override{'s' if overrides != 1 else ''} "
        f"against {closes} close{'s' if closes != 1 else ''} ({pct:.0f}%): {by_kind}.",
    ]
    if not closes and overrides:
        verdict = "overrides with no dated closes in the window; check `closed_date` fields"
    elif closes and real_pct > REAL_OVERRIDE_TRIGGER_PCT:
        verdict = (
            f"above the {REAL_OVERRIDE_TRIGGER_PCT}% trigger: flag the critic prompt for tuning"
        )
    elif closes and 100 * (real + kinds["unclassified"]) / closes > REAL_OVERRIDE_TRIGGER_PCT:
        # Under the line only because the unclassified ones are left out; any of
        # them may be real, so the row cannot call it.
        verdict = f"not decidable: {kinds['unclassified']} unclassified"
    else:
        verdict = f"under the {REAL_OVERRIDE_TRIGGER_PCT}% trigger"
    lines.append(
        f"**Real overrides** (accepted-gap and critic-wrong; fixed-not-rerun and unclassified excluded): "
        f"{real} against {closes} close{'s' if closes != 1 else ''} ({real_pct:.0f}%), {verdict}."
    )
    if undated:
        lines.append(
            f"{len(undated)} closed record{'s' if len(undated) != 1 else ''} could not be dated "
            f"(no ISO `closed_date`) and sit outside the count: {', '.join(undated[:12])}"
            + (", ..." if len(undated) > 12 else "") + "."
        )
    lines.append("")
    return lines
