# SPDX-License-Identifier: AGPL-3.0-or-later
"""nx_answer's continuation-unavailable disclosure (nexus-z1d0l.4.2).

When ``nx_answer(continuation=True)`` stops the plan before its terminal suffix and then cannot produce the
hand-off envelope (assembly raised or declined, or rendering the instruction text raised), the prefix has
already run and any paid step in it has been paid for. The old fallback ran the whole plan again, so that
step was paid twice and the budget account forgot the first run. The caller now gets the failure named and
the plan is not re-run.
"""
from __future__ import annotations

from typing import Any

from nexus.plans.continuation_envelope import (
    DECLINE_EMPTY_PAYLOAD,
    DECLINE_NO_EVIDENCE,
    DECLINE_OVERSIZED,
    DECLINE_SQL_FAST_PATH,
    DECLINE_SUFFIX_SHAPE,
)

#: A raised exception, as opposed to a decline the envelope builder reports itself.
KIND_ASSEMBLY_ERROR = "assembly_error"
KIND_RENDER_ERROR = "render_error"

#: Declines that come from the plan's shape: the plan is not at fault, so plan hygiene is not charged.
_SHAPE_DECLINES = frozenset({DECLINE_SQL_FAST_PATH, DECLINE_OVERSIZED, DECLINE_SUFFIX_SHAPE})


def decline_outcome(kind: str) -> bool | None:
    """The plan outcome to count for a no-envelope run: ``None`` (no verdict) for a decline the plan's shape
    causes, ``False`` for an error or an empty hydrated payload."""
    return None if kind in _SHAPE_DECLINES else False


def stage_for(kind: str) -> str:
    return "rendered" if kind == KIND_RENDER_ERROR else "assembled"


def prefix_spend(step_records: list[Any]) -> tuple[float | None, int, int]:
    """``(known USD of the paid steps, paid step count, paid steps that reported no cost)``.

    Paid steps are the ``llm`` and ``bundle`` records. The USD is ``None`` when there is no paid step or none
    reported a cost: unknown stays unknown, never a fabricated ``0.0``.
    """
    paid = [r for r in step_records if getattr(r, "source", None) in ("llm", "bundle")]
    known = [c for c in (getattr(r, "cost_usd", None) for r in paid) if c is not None]
    return (sum(known) if known else None), len(paid), len(paid) - len(known)


def continuation_unavailable_text(
    *, kind: str, reason: str, step_records: list[Any], step_count: int,
    out_of_step_cost_usd: float | None = None,
) -> str:
    """The sentence(s) a caller reads in place of an answer (``_error_result`` adds the ``[non-answer: ...]`` prefix).

    *kind* is a ``DECLINE_*`` constant or ``KIND_*_ERROR``; *reason* names why.
    """
    paid_usd, paid_count, paid_unknown = prefix_spend(step_records)
    if paid_count == 0 and out_of_step_cost_usd is None:
        spend = "it ran no paid step"
    else:
        total = (paid_usd or 0.0) + (out_of_step_cost_usd or 0.0)
        parts = []
        if paid_count:
            parts.append(f"${paid_usd:.4f} on paid steps" if paid_usd is not None else "an unknown amount on paid steps")
        if out_of_step_cost_usd is not None:
            parts.append(f"${out_of_step_cost_usd:.4f} outside the plan's steps")
        known = paid_usd is not None or out_of_step_cost_usd is not None
        spend = (f"it spent ${total:.4f}" if known else "its cost is unknown") + f" ({', '.join(parts)})"
        if paid_unknown and known:
            spend += f"; {paid_unknown} paid step(s) reported no cost"
    text = (
        f"The continuation envelope could not be {stage_for(kind)}: {reason}. "
        f"The plan's prefix ran once ({step_count} step(s); {spend}) and was not re-run, "
        "so no answer is returned for this call."
    )
    if kind != DECLINE_EMPTY_PAYLOAD:
        text += " Ask again with continuation=False for a headless answer."
    return text


__all__ = [
    "DECLINE_EMPTY_PAYLOAD", "DECLINE_NO_EVIDENCE", "KIND_ASSEMBLY_ERROR", "KIND_RENDER_ERROR",
    "continuation_unavailable_text", "decline_outcome", "prefix_spend", "stage_for",
]
