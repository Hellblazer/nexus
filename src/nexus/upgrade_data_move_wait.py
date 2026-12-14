# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``nx upgrade`` waits out the engine's RDR-229 stamp moves before it walks the ladder (nexus-880-upgrade-floor-wait).

A pre-8.7 store moved onto a current engine runs its collection-id stamp moves at the registered pace (4 s a chunk: 7 to 10
minutes on a store of 100k rows) and the engine holds the boot floor until they finish: ``/v1/status`` says ``boot_floor.held``
false with ``missing`` naming ``gate3_latch``, and every collection route answers 503. Since conexus 8.7.1 a process waits one 60 s
floor window and then fails fast (nexus-p2m1x.35, so ``nx doctor`` and ordinary commands do not each sit a minute), which made
``nx upgrade`` defer its ladder rungs and exit ok while the moves still ran: the wait moved to the user's next ``nx search``.

This module gives ``nx upgrade`` alone a wait that is bounded by the moves' own progress, read from the engine's ``/v1/status``
(``boot_floor`` and the ``data-move:*`` ``boot_work`` entries, the fields ``nx doctor``'s data-move rows read):

* floor open (``held`` true) or no floor reported: return at once, silently;
* floor closed for a cause no wait lifts (a restart, a missing library, an engine build that needs upgrading): return at once and say
  so, as the ladder's own deferral then names it;
* otherwise poll, print what the moves are doing at least every :data:`PRINT_S`, and return when the floor opens;
* fail when a move is ``failed`` or needs an operator, when nothing advances for :data:`STALL_S` (the stuck rule of
  ``scripts/upgrade_boot_writes.py``), when the engine stops answering for that long, or at :data:`CEILING_S`.

Progress is any change in the moves' counts, in which moves exist, or in the floor's ``missing`` list; a move that finishes and the
next that starts count, which a flat ``done`` alone would not. Clock, sleep and the status read are injected for tests.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import structlog

_log = structlog.get_logger(__name__)

#: How long nothing may advance before the wait gives up (the rule of ``scripts/upgrade_boot_writes.py`` ``PROGRESS_WINDOW_S``).
STALL_S = 150.0
#: The overall bound: eight moves at the registered pace take under an hour on the stores measured; hours would be a stuck store.
CEILING_S = 4 * 3600.0
POLL_S = 3.0
#: A progress line at least this often (under 10 s, so the wait is never silent for 10 s).
PRINT_S = 9.0

#: The engine's id prefix for a data move's ``boot_work`` entry (``MoveBootWork.ID_PREFIX``).
_MOVE_PREFIX = "data-move:"
#: Floor conditions no wait lifts: a library the bundle lacks, a restart only the operator orders, an engine build that needs upgrading
#: (``collection_errors._BOOT_FLOOR_WAITS``, ``gateway_backoff.BOOT_FLOOR_PERMANENT_MISSING``).
_UNWAITABLE = frozenset({"pg_background", "data_move_libraries", "restart", "p35b_list_missing", "p35c_readers_absent"})


class DataMoveWaitError(RuntimeError):
    """The engine's data moves failed, stalled or outlasted the ceiling; the message names the move and says where the detail is."""


def _state(entry: dict[str, Any]) -> str:
    head, sep, _ = str(entry.get("what") or "").partition(":")
    return head.strip().lower() if sep else ""


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _moves(status: dict[str, Any]) -> list[dict[str, Any]]:
    work = status.get("boot_work")
    if not isinstance(work, list):
        return []
    return [e for e in work if isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"].startswith(_MOVE_PREFIX)]


def _label(entry: dict[str, Any]) -> str:
    return str(entry["id"])[len(_MOVE_PREFIX):]


def _signature(status: dict[str, Any], missing: list[str]) -> tuple:
    """What changes when the engine makes headway: each work entry's id and counts (a step's too), and the floor's conditions."""
    work = status.get("boot_work")
    entries = [e for e in work if isinstance(e, dict)] if isinstance(work, list) else []
    rows = sorted(
        (str(e.get("id")), _int(e.get("done")), _int((e.get("step") or {}).get("done")) if isinstance(e.get("step"), dict) else None)
        for e in entries
    )
    return (tuple(rows), tuple(missing))


def _describe(status: dict[str, Any], missing: list[str]) -> str:
    """One line of what the engine is doing: the working move with its count, and how many wait behind it."""
    moves = [m for m in _moves(status) if _state(m) not in ("failed", "runs complete")]
    working = next((m for m in moves if _state(m) == "working"), moves[0] if moves else None)
    if working is None:
        return "the engine is finishing its collection migration (waiting for: " + (", ".join(missing) or "its migration state") + ")"
    text = _label(working)
    done, total = _int(working.get("done")), _int(working.get("total"))
    if done is not None and total is not None:
        text += f" {done:,}/{total:,} {working.get('unit') or 'chunks'}"
    rest = len(moves) - 1
    return text + (f"; {rest} more queued" if rest > 0 else "")


def _failure(status: dict[str, Any]) -> str | None:
    """The move that failed or needs an operator, as the sentence for the error, or ``None``."""
    for entry in _moves(status):
        if _state(entry) == "failed":
            return f"data move {_label(entry)} failed"
    listed = status.get("data_moves_need_operator_moves")
    if isinstance(listed, list):
        for item in listed:
            if isinstance(item, dict) and isinstance(item.get("label"), str) and item["label"]:
                return f"data move {item['label']} needs an operator (it has failed repeatedly)"
    return None


def wait_for_engine_data_moves(
    *,
    fetch_status: Callable[[], dict | None],
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    echo: Callable[[str], None],
    stall_s: float = STALL_S,
    ceiling_s: float = CEILING_S,
    poll_s: float = POLL_S,
    print_s: float = PRINT_S,
) -> None:
    """Return once the engine's boot floor is open, or at once when there is nothing to wait for; raise
    :class:`DataMoveWaitError` when the moves fail, stall or outlast *ceiling_s*."""
    start = clock()
    last_change = start
    last_print = float("-inf")
    last_sig: tuple | None = None
    last_desc = ""
    waited = False
    while True:
        status = fetch_status()
        now = clock()
        if status is None:
            if not waited:
                return   # no engine to ask: the ladder's own engine handling applies
            if now - last_change >= stall_s:
                raise DataMoveWaitError(
                    f"the engine stopped answering for {now - last_change:.0f} s while its data moves ran ({last_desc}); "
                    "`nx doctor` shows where it stands. Run `nx upgrade` again once it answers."
                )
        else:
            floor = status.get("boot_floor")
            held = floor.get("held") if isinstance(floor, dict) else None
            missing = [m for m in floor.get("missing", []) if isinstance(m, str)] if isinstance(floor, dict) and isinstance(floor.get("missing"), list) else []
            if held is not False or not missing:
                if waited:
                    echo(f"  the engine's data moves are done ({now - start:.0f} s); collection routes are open")
                    _log.info("upgrade_data_move_wait_done", waited_s=round(now - start, 1))
                return
            if _UNWAITABLE.intersection(missing):
                from nexus.collection_errors import boot_floor_waits  # noqa: PLC0415 — deferred: keeps the CLI cold start light

                echo(f"  the engine holds its boot floor for a cause no wait lifts, so `nx upgrade` does not wait: {boot_floor_waits(missing)}.")
                _log.warning("upgrade_data_move_wait_skipped", missing=missing)
                return
            if (problem := _failure(status)) is not None:
                raise DataMoveWaitError(f"{problem}; `nx doctor` shows the detail. Fix it, then run `nx upgrade` again.")
            waited = True
            sig = _signature(status, missing)
            last_desc = _describe(status, missing)
            if sig != last_sig:
                last_sig, last_change = sig, now
            elif now - last_change >= stall_s:
                raise DataMoveWaitError(
                    f"the engine's data moves stopped progressing: nothing advanced in {now - last_change:.0f} s ({last_desc}). "
                    "`nx doctor` shows the detail. Run `nx upgrade` again once it moves."
                )
            if now - last_print >= print_s:
                last_print = now
                echo(f"  waiting for the engine's data moves: {last_desc}")
        if now - start >= ceiling_s:
            raise DataMoveWaitError(
                f"the engine's data moves did not finish within {ceiling_s:.0f} s ({last_desc}). `nx doctor` shows the detail. "
                "Run `nx upgrade` again."
            )
        sleep(poll_s)
