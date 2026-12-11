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


def prefix_spend(step_records: list[Any]) -> tuple[float | None, int]:
    """Known USD the prefix spent, and how many of its steps reported no cost.

    ``None`` when no step reported a cost: unknown stays unknown, never a fabricated ``0.0``.
    """
    known = [c for c in (getattr(r, "cost_usd", None) for r in step_records) if c is not None]
    unknown = len(step_records) - len(known)
    return (sum(known) if known else None), unknown


def continuation_unavailable_text(
    *, stage: str, reason: str, step_records: list[Any], step_count: int,
) -> str:
    """The sentence(s) a caller reads in place of an answer (``_error_result`` adds the ``[non-answer: ...]`` prefix).

    *stage* is ``"assembled"`` or ``"rendered"``; *reason* names why.
    """
    cost, unknown = prefix_spend(step_records)
    if cost is None:
        spend = "its cost is unknown"
    else:
        spend = f"it spent ${cost:.4f}" + (f" ({unknown} step(s) reported no cost)" if unknown else "")
    return (
        f"The continuation envelope could not be {stage}: {reason}. "
        f"The plan's prefix ran once ({step_count} step(s); {spend}) and was not re-run, "
        "so no answer is returned for this call. Ask again with continuation=False for a headless answer."
    )
