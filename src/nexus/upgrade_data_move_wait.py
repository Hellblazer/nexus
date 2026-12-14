# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``nx upgrade`` waits out the engine's RDR-229 stamp moves before it walks the ladder (nexus-880-upgrade-floor-wait).

A pre-8.7 store moved onto a current engine runs its collection-id stamp moves (a local engine launched by conexus 8.8.0 or later
without the pause between chunks, nexus-880-upgrade-floor-wait; the registered pace is 4 s a chunk and 20 s per 100 rows for the
chunks move, hours) and the engine holds the boot floor until they finish: ``/v1/status`` says ``boot_floor.held``
false with ``missing`` naming ``gate3_latch``, and every collection route answers 503. Since conexus 8.7.1 a process waits one 60 s
floor window and then fails fast (nexus-p2m1x.35, so ``nx doctor`` and ordinary commands do not each sit a minute), which made
``nx upgrade`` defer its ladder rungs and exit ok while the moves still ran: the wait moved to the user's next ``nx search``.

This module gives ``nx upgrade`` alone a wait that is bounded by the engine's own progress, read from ``/v1/status`` (``boot_floor``
and the ``boot_work`` entries, the fields ``nx doctor``'s data-move rows read). The engine's documented ladder for a store with rows
(``BootFloorTest``, ``Rdr229P40BootFloorHalfStampedTest``) is: ``[gate3_latch, name_key_drop_move]`` while the stamp moves run; then
every stamp move is complete, the engine publishes ``rdr229-restart`` in ``boot_work`` and still refuses, because the P3.5b changesets
apply only at boot; one restart; ``[name_key_drop_move]``; then ``held``. So the wait restarts the engine itself, once, when the stamp
moves are done, no move is working, no swap move is open and the engine asks, and goes on waiting until ``held`` is true:

* floor open (``held`` true) or no floor reported: return, silently when nothing was waited for;
* floor closed for a cause no wait lifts (a missing library, an engine build that needs upgrading): return and say so, as the
  ladder's own deferral then names it;
* otherwise poll, print at least every :data:`PRINT_S` (the engine answering or not, a restart of ours running or not), and return
  when the floor opens;
* fail when a move is ``failed``, ``stalled`` (the engine's own 15 minute bound) or needs an operator, when nothing advances for
  :data:`STALL_S` (the stuck rule of ``scripts/upgrade_boot_writes.py``), when the engine has not answered for that long, when the
  restart fails, or at :data:`CEILING_S`. A needs-an-operator move whose last failure was a lock wait (``55P03``) at ``on_complete``
  while no index build runs is the exception: the engine retries it by itself, so the wait goes on and says so.

Progress is any change in the moves' states, counts and text, in which entries exist, or in the floor's ``missing`` list: a move that
finishes and the next that starts count, and so does a ``validating for N`` text. A move waiting for an index build to end is not
stalled (the engine continues it by itself), so it never trips the stall rule; the ceiling bounds it. A move retrying after a lock wait
is the same. Clock, sleep, the status read and
the restart are injected for tests.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import structlog

from nexus.collection_errors import _BOOT_FLOOR_ENGINE_BUILD
from nexus.db.gateway_backoff import BOOT_FLOOR_PERMANENT_MISSING

_log = structlog.get_logger(__name__)

#: How long nothing may advance before the wait gives up (the rule of ``scripts/upgrade_boot_writes.py`` ``PROGRESS_WINDOW_S``).
STALL_S = 150.0
#: The overall bound, a hang guard and not the expected time: the moves run without their pause on a local engine, so they take
#: as long as the database work, well inside this. An engine an operator throttled (``NX_DATA_MOVE_SLEEP_MS``) can take longer
#: and is stopped here with its progress intact. The real bound is the stall rule (:data:`STALL_S`).
CEILING_S = 4 * 3600.0
POLL_S = 2.0
#: A line at least this often. The gap between two lines is under ``PRINT_S`` plus one pass (a read of at most
#: :data:`READ_LIMIT_S` and one :data:`POLL_S`), so under 10 s.
PRINT_S = 4.5
#: One ``/v1/status`` read gives up at this (its own timeout is 3 s; the endpoint lookup before it can block longer).
READ_LIMIT_S = 3.0
#: A first read that finds nobody answering is retried this long (an engine restarted a moment ago) before the wait concludes there is
#: no engine to wait for.
FIRST_READ_GRACE_S = 20.0
#: After the restart this wait ordered, the engine runs its Liquibase changesets before it binds HTTP, so a silent engine is normal for
#: longer than during the moves. The outage allowance is at least this (the larger of it and the stall window).
RESTART_BOOT_S = 300.0

#: The engine's id prefix for a data move's ``boot_work`` entry (``MoveBootWork.ID_PREFIX``).
_MOVE_PREFIX = "data-move:"
_STAMP_PREFIX = _MOVE_PREFIX + "rdr229-stamp-"
#: The chunks and centroids swap moves (``LeafIndexPass.swapLabel``); the engine registers them at run time once gate 1 holds.
_SWAP_PREFIX = _MOVE_PREFIX + "rdr229-swap-"
#: The ``boot_work`` entry that asks for the one restart (``CompletionBootWork.RESTART_ENTRY_ID``).
_RESTART_ENTRY = "rdr229-restart"
#: Floor conditions no wait and no restart lifts: a library the bundle lacks, an engine build that needs upgrading. Derived from the two
#: tables the client already keeps (``gateway_backoff`` and ``collection_errors``), so a new cause is added once. ``restart`` is not
#: here: the wait orders that restart itself.
_UNWAITABLE = frozenset(BOOT_FLOOR_PERMANENT_MISSING | _BOOT_FLOOR_ENGINE_BUILD)
#: ``reason_class`` of a ``blocked:`` move that waits for an index build (``MoveReasons.WAITING_FOR_BUILDS``, ``..._OVERDUE``): it
#: continues by itself and has no count to advance, so the stall rule does not apply to it.
_WAITING_FOR_BUILDS = frozenset({"waiting_for_builds", "waiting_for_builds_overdue"})
#: ``boot_work`` entries of the engine's index passes, which run after the stamp moves and the restart and have no move around them
#: (``LeafIndexPass.BOOT_WORK_ID``, ``IdUniqueIndexPass.BOOT_WORK_ID``, ``PciBootWork.ID``). An index build is one long statement, so a
#: flat count here is not a stall: like a move waiting for builds, it is bounded by the ceiling, and the floor lifts when it finishes.
#: ``id-unique-index-held`` is not here: it is a standing condition, not work.
_BUILD_PASS_IDS = frozenset({"leaf-index-pass", "id-unique-index-pass", "pci-reconcile"})
#: A move listed in ``data_moves_need_operator_moves`` whose last failure was a lock wait (``55P03``) at its ``on_complete`` step: the
#: finisher's lock bound (700 ms) is under PostgreSQL's ``deadlock_timeout``, so an autovacuum worker on the chunks leaf outlasts it, and
#: the engine's third such failure in a row latches the move into this list in memory only (``MoveRetryPolicy``). The engine keeps
#: retrying (30 s doubling to 15 min) and the attempt after the vacuum ends succeeds, so this is a wait and not a failure.
_LOCK_WAIT_SQLSTATE = "55P03"
_LOCK_WAIT_STEP = "on_complete"


class DataMoveWaitError(RuntimeError):
    """The engine's data moves failed, stalled or outlasted the ceiling; the message names the move and says where the detail is."""


def fetch_status_bounded(limit_s: float = READ_LIMIT_S) -> dict | None:
    """``GET /v1/status`` once, or ``None`` when it does not answer within *limit_s*. The read runs on a daemon thread, because the
    endpoint lookup before the request (a lease wait with the engine down) is not bounded by the request's timeout."""
    box: list[dict | None] = []
    done = threading.Event()

    def read() -> None:
        try:
            from nexus.db.http_engine_status import fetch_engine_status  # noqa: PLC0415 — deferred: keeps the CLI cold start light

            box.append(fetch_engine_status(timeout=3.0, mint_deadline_s=3.0))
        except Exception:  # noqa: BLE001 — an unreadable status is "no answer"
            box.append(None)
        finally:
            done.set()

    threading.Thread(target=read, name="upgrade-status-read", daemon=True).start()
    return box[0] if done.wait(limit_s) and box else None


def _state(entry: dict[str, Any]) -> str:
    head, sep, _ = str(entry.get("what") or "").partition(":")
    return head.strip().lower() if sep else ""


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _entries(status: dict[str, Any]) -> list[dict[str, Any]]:
    work = status.get("boot_work")
    return [e for e in work if isinstance(e, dict) and isinstance(e.get("id"), str)] if isinstance(work, list) else []


def _moves(status: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in _entries(status) if e["id"].startswith(_MOVE_PREFIX)]


def _label(entry: dict[str, Any]) -> str:
    return str(entry["id"])[len(_MOVE_PREFIX):]


def _signature(status: dict[str, Any], missing: list[str]) -> tuple:
    """What changes when the engine makes headway: each work entry's id, state, text and counts (a step's too), and the floor's
    conditions. The text is in it because a move that waits on a build or validates a table has no count and says how long instead."""
    rows = sorted(
        (
            (str(e["id"]), _state(e), _int(e.get("done")),
             _int(e["step"].get("done")) if isinstance(e.get("step"), dict) else None, str(e.get("what") or ""))
            for e in _entries(status)
        ),
        key=lambda r: r[0],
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
    text += f"; {rest} more queued" if rest > 0 else ""
    lock_waits = sorted(_lock_wait_labels(status))
    if lock_waits:
        text += f"; {', '.join(lock_waits)} retrying after a lock wait (the engine tries again by itself)"
    return text


def _need_operator_items(status: dict[str, Any]) -> list[dict[str, Any]]:
    """The engine's ``data_moves_need_operator_moves`` entries that carry a label (one object each, ``StatusHandler``)."""
    listed = status.get("data_moves_need_operator_moves")
    if not isinstance(listed, list):
        return []
    return [i for i in listed if isinstance(i, dict) and isinstance(i.get("label"), str) and i["label"]]


def _lock_wait_labels(status: dict[str, Any]) -> set[str]:
    """Labels of the needs-an-operator moves that are only waiting out a lock (see :data:`_LOCK_WAIT_SQLSTATE`): the failing step is
    ``on_complete``, the SQLSTATE is ``55P03`` and no index build is running. Read from the structured ``sqlstate`` and ``step`` fields
    of the entry; a process that has not seen the failure reports no step and is not one. Any other entry stays terminal."""
    if _only_waiting_for_builds(status):
        return set()
    return {
        i["label"] for i in _need_operator_items(status)
        if i.get("sqlstate") == _LOCK_WAIT_SQLSTATE and i.get("step") == _LOCK_WAIT_STEP
    }


def _failure(status: dict[str, Any]) -> str | None:
    """The move that failed, stalled (the engine's own bound) or needs an operator, as the sentence for the error, or ``None``."""
    for entry in _moves(status):
        if _state(entry) == "failed":
            return f"data move {_label(entry)} failed"
    for entry in _moves(status):
        if _state(entry) == "stalled":
            return f"data move {_label(entry)} stalled: the engine reports no chunk completed within its stall bound"
    for item in _need_operator_items(status):
        if item["label"] not in _lock_wait_labels(status):
            return f"data move {item['label']} needs an operator (it has failed repeatedly)"
    return None


def _restart_asked(status: dict[str, Any], missing: list[str]) -> bool:
    """The engine asks for its one restart (``rdr229-restart`` in ``boot_work``, or ``restart`` in the floor's ``missing``) and the restart
    would not land in the middle of a move: no stamp move is open, no move is working, and no chunks or centroids swap is open.

    What the engine's signal means: ``CompletionCheck.Result.restartNeeded`` is gate 1 (every stamp and FK-twin validation move complete)
    and a P3.5b changeset not yet applied, published by ``CompletionBootWork.publishRestartEntry``. It does not wait for the gate 2 moves
    (the swaps, the child validations, the quarantine-origin backfill), the P4.1 not-null validations or the reembed backfill, and the
    pre-restart engine runs all of those: the worker takes every registered move in order and nothing it runs needs the restart. So a move
    that is only *queued* (the worker has not reached it) must not hold the restart: the status lists six of them when the restart is asked
    (rehearsal nmFw8F, the 7.99.0 start), and they run after it. A swap that is open or any move that is working does hold it: a restart
    in the middle of ``rdr229-swap-chunks`` widened the gap in which a new autovacuum took the lock its ``on_complete`` needs (55P03),
    nexus-880-upgrade-floor-wait. The unregistered swap (``LeafIndexPass`` registers it after its index builds) cannot be waited for."""
    asked = "restart" in missing or any(e["id"] == _RESTART_ENTRY for e in _entries(status))
    held = any(
        (e["id"].startswith(_STAMP_PREFIX) and _state(e) != "runs complete")
        or (e["id"].startswith(_SWAP_PREFIX) and _state(e) != "runs complete")
        or _state(e) == "working"
        for e in _moves(status)
    )
    return asked and not held


def _only_waiting_for_builds(status: dict[str, Any]) -> bool:
    """The engine waits on index builds, which it continues by itself and which show no count to advance: an index pass of the engine
    (:data:`_BUILD_PASS_IDS`) is present, or every open move is blocked on one."""
    if any(e["id"] in _BUILD_PASS_IDS for e in _entries(status)):
        return True
    moves = [m for m in _moves(status) if _state(m) != "runs complete"]
    return bool(moves) and all(_state(m) == "blocked" and m.get("reason_class") in _WAITING_FOR_BUILDS for m in moves)


def wait_for_engine_data_moves(
    *,
    fetch_status: Callable[[], dict | None],
    restart: Callable[[], str | None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    echo: Callable[[str], None],
    stall_s: float = STALL_S,
    ceiling_s: float = CEILING_S,
    poll_s: float = POLL_S,
    print_s: float = PRINT_S,
    first_read_grace_s: float = FIRST_READ_GRACE_S,
    restart_boot_s: float = RESTART_BOOT_S,
) -> None:
    """Return once the engine's boot floor is open, or at once when there is nothing to wait for; raise
    :class:`DataMoveWaitError` when the moves fail or stall, the engine stops answering, the restart fails or *ceiling_s* passes.

    *restart* stops and starts the engine and returns the failure text or ``None``; the wait calls it at most once, when the engine
    asks for its one restart, and keeps printing while it runs. With no *restart* (the lockstep hook's unattended run never restarts
    the service, nexus-f3yqd P0) the wait still waits for the moves; when the engine then asks for its restart it says so and returns,
    and the ladder defers as it always did. After a restart the outage allowance is at least *restart_boot_s*, counted from the first
    failed read after the restart's start returned."""
    start = clock()
    last_change = start
    last_print = float("-inf")
    last_sig: tuple | None = None
    last_desc = ""
    engaged = False          # the floor has been seen closed for a cause a wait lifts
    down_since: float | None = None
    restarts = 0
    while True:
        now = clock()
        if (engaged or down_since is not None) and now - last_print >= print_s:
            last_print = now
            if down_since is not None:
                echo(f"  the engine has not answered for {now - down_since:.0f} s" + (f"; its data moves: {last_desc}" if last_desc else ""))
            else:
                echo(f"  waiting for the engine's data moves: {last_desc}")
        status = fetch_status()
        now = clock()
        if status is None:
            if down_since is None:
                down_since = now
            outage = now - down_since
            if not engaged and outage >= first_read_grace_s:
                _log.info("upgrade_data_move_wait_no_engine", outage_s=round(outage, 1))
                echo(f"  no engine answered for {outage:.0f} s, so there is nothing to wait for; the upgrade goes on without it.")
                return   # no engine to ask: the ladder's own engine handling applies
            allowed = max(stall_s, restart_boot_s) if restarts else stall_s
            if engaged and outage >= allowed:
                raise DataMoveWaitError(
                    f"the engine stopped answering for {outage:.0f} s while its data moves ran ({last_desc}); "
                    "`nx doctor` shows where it stands. Run `nx upgrade` again once it answers."
                )
        else:
            down_since = None
            floor = status.get("boot_floor")
            held = floor.get("held") if isinstance(floor, dict) else None
            if held is not False:   # true, or no floor reported: collection routes serve
                if engaged:
                    echo(f"  the engine's data moves are done ({now - start:.0f} s); collection routes are open")
                    _log.info("upgrade_data_move_wait_done", waited_s=round(now - start, 1), restarts=restarts)
                return
            raw = floor.get("missing") if isinstance(floor, dict) else None
            missing = [m for m in raw if isinstance(m, str)] if isinstance(raw, list) else []
            if _UNWAITABLE.intersection(missing):
                from nexus.collection_errors import boot_floor_waits  # noqa: PLC0415 — deferred: keeps the CLI cold start light

                echo(f"  the engine holds its boot floor for a cause no wait lifts, so `nx upgrade` does not wait: {boot_floor_waits(missing)}.")
                _log.warning("upgrade_data_move_wait_skipped", missing=missing)
                return
            if (problem := _failure(status)) is not None:
                raise DataMoveWaitError(f"{problem}; `nx doctor` shows the detail. Fix it, then run `nx upgrade` again.")
            if not engaged:
                engaged = True
                echo("  the engine is still moving collections to ids (RDR-229); waiting for it, then restarting it once. How long depends on the size of your store; the lines below show its progress.")
            last_desc = _describe(status, missing)
            if restarts == 0 and restart is None and _restart_asked(status, missing):
                # The unattended run never restarts the service (P0): say what does, and leave the ladder to defer.
                from nexus.corpus import _SERVICE_RESTART_COMMAND  # noqa: PLC0415 — deferred: keeps the CLI cold start light

                echo("  the engine needs one restart to open collection routes; the next interactive `nx upgrade` or "
                     f"`{_SERVICE_RESTART_COMMAND}` does it.")
                _log.info("upgrade_data_move_wait_restart_left_to_the_user", waited_s=round(now - start, 1))
                return
            if restarts == 0 and restart is not None and _restart_asked(status, missing):
                _run_restart(restart, echo=echo, sleep=sleep, clock=clock, poll_s=poll_s, print_s=print_s)
                restarts += 1
                last_sig, last_change, last_print = None, clock(), float("-inf")
                continue
            sig = _signature(status, missing)
            if sig != last_sig or _only_waiting_for_builds(status) or _lock_wait_labels(status):
                last_sig, last_change = sig, now
            elif now - last_change >= stall_s:
                again = " The engine asked for a second restart." if restarts and _restart_asked(status, missing) else ""
                raise DataMoveWaitError(
                    f"the engine's data moves stopped progressing: nothing advanced in {now - last_change:.0f} s ({last_desc}).{again} "
                    "`nx doctor` shows the detail. Run `nx upgrade` again once it moves."
                )
        if now - start >= ceiling_s:
            raise DataMoveWaitError(
                f"the engine's data moves did not finish within {ceiling_s:.0f} s ({last_desc}). `nx doctor` shows the detail. "
                "Run `nx upgrade` again."
            )
        sleep(poll_s)


def _run_restart(
    restart: Callable[[], str | None], *, echo: Callable[[str], None], sleep: Callable[[float], None],
    clock: Callable[[], float], poll_s: float, print_s: float,
) -> None:
    """Run the engine restart on a thread and print while it runs (a stop and a start take a minute or more and print nothing of their
    own). Raises :class:`DataMoveWaitError` with the restart's failure text."""
    echo("  every collection move is done; the engine needs one restart to apply the rest. Restarting it now.")
    result: list[str | None] = []

    def run() -> None:
        try:
            result.append(restart())
        except Exception as exc:  # noqa: BLE001 — a restart that raises is a failed restart
            result.append(f"{type(exc).__name__}: {exc}")

    thread = threading.Thread(target=run, name="upgrade-engine-restart", daemon=True)
    began = last_print = clock()
    thread.start()
    while True:
        thread.join(0.05)
        if not thread.is_alive():
            break
        now = clock()
        if now - last_print >= print_s:
            last_print = now
            echo(f"  restarting the engine ({now - began:.0f} s)")
        sleep(poll_s)
    failure = result[0] if result else "the restart ended without a result"
    if failure:
        raise DataMoveWaitError(f"{failure.rstrip('.')}. `nx doctor` shows where the engine stands.")
    echo(f"  the engine restarted ({clock() - began:.0f} s); waiting for it to open collection routes")
