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
moves are done, no move is working, no swap move is open, the leaf index pass is not building and the engine asks (the unattended
run, which restarts nothing, answers at the ask), and goes on waiting until ``held`` is true:

* floor open (``held`` true) or no floor reported: return, silently when nothing was waited for;
* floor closed for a cause no wait lifts (a missing library, an engine build that needs upgrading): return and say so, as the
  ladder's own deferral then names it;
* otherwise poll, print at least every :data:`PRINT_S` (the engine answering or not, a restart of ours running or not), and return
  when the floor opens;
* fail when a move is ``failed``, ``stalled`` (the engine's own 15 minute bound) or needs an operator, when nothing advances for
  :data:`STALL_S` (the stuck rule of ``scripts/upgrade_boot_writes.py``), when the engine has not answered for that long, when the
  restart fails, or at :data:`CEILING_S`. A needs-an-operator move whose last failure was a lock wait (``55P03``) or a statement timeout
  (``57014``) at ``on_complete``, with a ``bound_ms``, is the exception while the engine is visibly retrying it (its retry count or last
  attempt advanced, or a retry runs, or ``next_retry_at`` plus a minute is ahead): the wait goes on and says so; once the retries stop it
  fails, pointing at the lock holders. The other exception is step ``prior_worker_gone``: a chunk worker that ran past the engine's bound
  has gone and the move is listed only until its next chunk commits, so the wait goes on, under the stall rule. Step ``prior_worker``, the
  worker still running, fails it.

Progress is any change in the moves' states, counts and text, in which entries exist, or in the floor's ``missing`` list: a move that
finishes and the next that starts count, and so does a ``validating for N`` text. A move waiting for an index build to end is not
stalled (the engine continues it by itself), so it never trips the stall rule; the ceiling bounds it. A move retrying after a lock wait
is exempt for its own progress only; another open move that stands still still trips the rule, unless an index pass is running (that resets the clock for every move, as it always did). Clock, wall clock, sleep, the status read
and the restart are injected for tests.

Phase split (nexus-zzbtl, 6e A2): when the wait had something to wait for it prints, before its closing line (and on a failure, before
the error), one line per phase, ``data-move phase <name>: <seconds>s``, then ``data-move wait total: <seconds>s``. The release
rehearsal reads them: the total is subtracted from the ladder step's time so the pre-PCI rung reading is the rung scan alone. A phase
is what the wait saw at a poll of ``/v1/status``, held until the next poll (so exact to one poll), in this order: the move that was
working (its label); an index pass of the engine (``leaf-index-pass``, ``id-unique-index-pass``, ``pci-reconcile``, all that are present,
joined with ``+`` in sorted order); a move that is not working, as ``<label>:<state>`` (``blocked`` first, then ``validating``, then
``queued`` or whatever else the engine reports, the first label in sorted order); ``engine-unanswered`` (the status read got no
answer); ``engine-restart`` (the restart the wait ran, timed around it, and the first read after it). A per-leaf family
(``...-leaf-<id>``) is one phase, ``...-leaf-*``. Time the wait cannot attribute (the floor closed and the engine reporting no move and
no pass, or the first read before the wait had seen anything) is ``unsplit``; no move is named for it. The split covers the wait only:
a move that runs after the floor opens is outside it, so the named-move time is a lower bound on the engine's move work.
"""
from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from datetime import datetime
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
#: A move listed in ``data_moves_need_operator_moves`` whose last failure missed a bound at its ``on_complete`` step: a lock wait (``55P03``) or
#: a statement timeout (``57014``), the two SQLSTATEs the engine's ``MoveRetryPolicy.isTimeout`` treats alike. The finisher's first lock bound
#: (700 ms) is under PostgreSQL's ``deadlock_timeout``, so a lock holder on the chunks leaf outlasts it and the engine's third such failure in a
#: row latches the move into this list in memory only. (An attempt after an autovacuum-only failure, with no index build in flight, waits
#: past ``deadlock_timeout`` instead, so PostgreSQL cancels the autovacuum; and a move gate 2 stands on defers, with no failure, while an index
#: build is in flight; nexus-hnpy4.) The engine keeps retrying (30 s doubling to 15 min) and the attempt after the holder is
#: gone succeeds, so this is a wait and not a failure. An autovacuum worker as the only holder does not count toward the three
#: (``AutovacuumBlockers``, swap-autovacuum): that move stays a plain blocked move, retried every 60 s (``MoveRetryPolicy.AUTOVACUUM_RETRY``), and
#: only after 30 minutes of it does the engine list it here with the reason ``blocked_by_autovacuum``; see :data:`_BLOCKED_BY_AUTOVACUUM`. A null
#: ``bound_ms`` is a precondition refusal of the move's own text (``MoveRetryPolicy.boundMs``): no bound was missed and waiting does not clear it,
#: so it stays terminal.
_LOCK_WAIT_SQLSTATES = frozenset({"55P03", "57014"})
_LOCK_WAIT_STEP = "on_complete"
#: The words the engine's public text carries for a ``blocked:`` move whose ``on_complete`` waited only on autovacuum (``MoveReasons.PUBLIC_BLOCKED_BY_AUTOVACUUM``).
#: The move's retry count moves every 60 s, inside :data:`STALL_S`, so the text alone keeps the wait alive; this exempts it from the stall rule as
#: well, as a lock-wait entry is, for an engine whose cadence is not the 60 s one. The exemption lasts only while the text's ``retry N`` goes on
#: advancing: a count that stands still for :data:`_AUTOVACUUM_FROZEN_S` ends it (the engine's cadence is 60 s, so that is ten attempts missed), and the
#: stall rule then applies as it does to any blocked move, :data:`STALL_S` later. What bounds the
#: wait after that is the stall rule and the ceiling of the wait; the engine's own 30 minute page needs a live worker, so a worker that has stopped
#: gives no page.
_BLOCKED_BY_AUTOVACUUM = "blocked by autovacuum"
_AUTOVACUUM_FROZEN_S = 600.0
_RETRY_COUNT = re.compile(r"\bretry (\d+)\b")
#: How long past the engine's own ``next_retry_at`` a retrying move is still believed to be retrying (the worker's cycle and a slow read).
RETRY_SLACK_S = 60.0
#: The engine's unique-id index pass over the chunk leaves. It registers the swap moves only after its builds, and a restart that applies a
#: schema change ends a build in flight so it restarts from zero (``LeafIndexPass.ON_STOP``); it needs no restart to make progress.
_LEAF_PASS_ID = "leaf-index-pass"
#: The engine's index passes whose build in flight a restart with a changeset to apply would end (``_restart_held``).
_RESTART_HOLDING_PASS_IDS: frozenset[str] = frozenset({_LEAF_PASS_ID, "pci-reconcile"})


#: The line ``nx upgrade`` prints when the wait finds the floor closed for a cause a wait lifts. The release rehearsal reads it (``scripts/
#: upgrade_rehearsal.py`` ``DATA_MOVE_WAIT_OPENING``, pinned equal by a test): a wait that opened and printed no total is not a wait of zero.
ENGAGED_OPENING = "the engine is still moving collections to ids (RDR-229)"
UNSPLIT = "unsplit"
PHASE_UNANSWERED = "engine-unanswered"
PHASE_RESTART = "engine-restart"
#: A per-leaf move family (``rdr229-fkvalidate-chunks-leaf-<id>``) is one phase.
_LEAF_FAMILY = re.compile(r"(-leaf-).+$")
#: How a non-working move's state ranks for the phase name: the engine's own words, ``blocked`` first.
_STATE_RANK = {"blocked": 0, "validating": 1, "queued": 2}


class PhaseSplit:
    """Seconds of the wait by phase. :meth:`mark` closes the phase in force at *now* and opens the next, so a phase is what the
    wait last saw; the clock is the wait's own. :meth:`engage` records that the wait had something to wait for (the only place that
    sets it); a wait that never engaged prints nothing."""

    def __init__(self, start: float) -> None:
        self._start = start
        self._at = start
        self._phase = UNSPLIT
        self.seconds: dict[str, float] = {UNSPLIT: 0.0}
        self._engaged = False
        self._emitted = False

    @property
    def start(self) -> float:
        return self._start

    @property
    def engaged(self) -> bool:
        return self._engaged

    def engage(self) -> None:
        self._engaged = True

    def mark(self, now: float, phase: str) -> None:
        self.seconds[self._phase] = self.seconds.get(self._phase, 0.0) + max(0.0, now - self._at)
        self._at, self._phase = max(now, self._at), phase

    def emit(self, now: float, echo: Callable[[str], None]) -> None:
        """Print the split once, and only for a wait that engaged."""
        if self._emitted or not self._engaged:
            return
        self._emitted = True
        self.mark(now, self._phase)
        for name, secs in self.seconds.items():
            echo(f"data-move phase {name}: {secs:.1f}s")
        total = max(0.0, now - self._start)
        echo(f"data-move wait total: {total:.1f}s")
        _log.info("upgrade_data_move_wait_phases", total_s=round(total, 1), phases={k: round(v, 1) for k, v in self.seconds.items()})


def _clean(text: str) -> str:
    """A label as one line: runs of whitespace (a newline included) collapse to one space, so a phase line keeps its shape."""
    return " ".join(text.split())


def _family(label: str) -> str:
    return _LEAF_FAMILY.sub(r"\1*", _clean(label))


def _phase_of(status: dict[str, Any]) -> str:
    """What the engine was doing at this read: the working move; else the index passes present; else the open move that ranks first
    by state, as ``<label>:<state>``; else nothing nameable."""
    moves = _moves(status)
    working = next((m for m in moves if _state(m) == "working"), None)
    if working is not None:
        return _family(_label(working))
    present = {e["id"] for e in _entries(status)}
    if passes := sorted(i for i in _BUILD_PASS_IDS if i in present):
        return "+".join(passes)
    open_moves = sorted(
        ((_STATE_RANK.get(word, 3), _family(_label(m)), word)
         for m in moves if (word := (_state(m).split() or [""])[0]) and _state(m) not in ("runs complete", "failed")),
    )
    if open_moves:
        _, label, word = open_moves[0]
        return f"{label}:{word}"
    return UNSPLIT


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


def _signature(status: dict[str, Any], missing: list[str], skip_ids: frozenset[str] | set[str] = frozenset()) -> tuple:
    """What changes when the engine makes headway: each work entry's id, state, text and counts (a step's too), and the floor's
    conditions. The text is in it because a move that waits on a build or validates a table has no count and says how long instead."""
    rows = sorted(
        (
            (str(e["id"]), _state(e), _int(e.get("done")),
             _int(e["step"].get("done")) if isinstance(e.get("step"), dict) else None, str(e.get("what") or ""))
            for e in _entries(status) if e["id"] not in skip_ids
        ),
        key=lambda r: r[0],
    )
    return (tuple(rows), tuple(missing))


def _parse_utc(value: object) -> float | None:
    """An ISO-8601 time of the engine's status (``2026-11-23T10:00:00Z``) as epoch seconds, or ``None``."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


#: ``step`` of a need-operator item for an overdue chunk worker, still running or gone (``PriorWorkerSweep`` in the engine).
_PRIOR_WORKER_STEP = "prior_worker"
_PRIOR_WORKER_GONE_STEP = "prior_worker_gone"


def _need_operator_items(status: dict[str, Any]) -> list[dict[str, Any]]:
    """The engine's ``data_moves_need_operator_moves`` entries that carry a label (one object each, ``StatusHandler``)."""
    listed = status.get("data_moves_need_operator_moves")
    if not isinstance(listed, list):
        return []
    return [i for i in listed if isinstance(i, dict) and isinstance(i.get("label"), str) and i["label"]]


def _lock_wait_items(status: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The needs-an-operator entries that are only waiting out a lock or a bound (see :data:`_LOCK_WAIT_SQLSTATES`), by label: the failing
    step is ``on_complete``, the SQLSTATE is ``55P03`` or ``57014`` and ``bound_ms`` is a number. Read from the structured fields of the
    entry; a process that has not seen the failure reports no step and is not one. Any other entry stays terminal. Index builds do not
    matter here: each failed ``on_complete`` retry ends the builds (``terminates_index_builds``), so a build pass that reappears is the
    engine recovering, not a reason to fail."""
    return {
        i["label"]: i for i in _need_operator_items(status)
        if i.get("sqlstate") in _LOCK_WAIT_SQLSTATES and i.get("step") == _LOCK_WAIT_STEP and _int(i.get("bound_ms")) is not None
    }


def _autovacuum_blocked_ids(status: dict[str, Any]) -> set[str]:
    """The ids of the ``blocked:`` moves whose public text says they wait on autovacuum (:data:`_BLOCKED_BY_AUTOVACUUM`)."""
    return {e["id"] for e in _moves(status) if _state(e) == "blocked" and _BLOCKED_BY_AUTOVACUUM in str(e.get("what") or "")}


def _autovacuum_retry_counts(status: dict[str, Any], ids: set[str]) -> dict[str, int | None]:
    """The ``retry N`` count at the head of each of ``ids``' public text (``None`` when the text has none)."""
    out: dict[str, int | None] = {}
    for e in _moves(status):
        if e["id"] in ids:
            m = _RETRY_COUNT.search(str(e.get("what") or ""))
            out[e["id"]] = int(m.group(1)) if m else None
    return out


def _lock_wait_labels(status: dict[str, Any]) -> set[str]:
    return set(_lock_wait_items(status))


def _retry_text(item: dict[str, Any], wall_now: float) -> str:
    """What the engine says about a retrying move: the count and when it tries next (or that an attempt runs now)."""
    parts = []
    if (retries := _int(item.get("retries"))) is not None:
        parts.append(f"retry {retries}")
    if item.get("retry_in_progress") is True:
        parts.append("an attempt is running now")
    elif (nxt := _parse_utc(item.get("next_retry_at"))) is not None:
        parts.append(f"next attempt in {max(0.0, nxt - wall_now):.0f} s")
    return (" (" + ", ".join(parts) + "; the engine tries again by itself)") if parts else " (the engine tries again by itself)"


def _describe(status: dict[str, Any], missing: list[str], wall_now: float = 0.0) -> str:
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
    for label, item in sorted(_lock_wait_items(status).items()):
        text += f"; {label} retrying after a lock wait" + _retry_text(item, wall_now)
    return text


class _RetryWatch:
    """Whether the engine is still visibly retrying each lock-wait move. A move is retrying when its retry count or ``last_attempt_at``
    advanced since the last read, or a retry runs now (``retry_in_progress``), or *now* is before ``next_retry_at`` plus
    :data:`RETRY_SLACK_S` (the engine caps the backoff at 15 minutes, so a healthy move is quiet that long). Without a readable
    ``next_retry_at`` it is retrying for *stall_s* after its last advance. The engine's times are wall-clock; *wall_now* is ours."""

    def __init__(self, stall_s: float) -> None:
        self._stall_s = stall_s
        self._seen: dict[str, tuple[tuple, float]] = {}

    def stale(self, items: dict[str, dict[str, Any]], now: float, wall_now: float) -> str | None:
        """The label of a move that has stopped retrying, or ``None``."""
        for gone in set(self._seen) - set(items):
            del self._seen[gone]
        for label, item in sorted(items.items()):
            key = (_int(item.get("retries")), item.get("last_attempt_at"))
            prior = self._seen.get(label)
            if prior is None or prior[0] != key:
                self._seen[label] = (key, now)
                continue   # advanced (or first seen)
            if item.get("retry_in_progress") is True:
                continue
            nxt = _parse_utc(item.get("next_retry_at"))
            if nxt is not None:
                if wall_now < nxt + RETRY_SLACK_S:
                    continue
            elif now - prior[1] < self._stall_s:
                continue
            return label
        return None


def _failure(status: dict[str, Any]) -> str | None:
    """The move that failed, stalled (the engine's own bound) or needs an operator, as the sentence for the error, or ``None``."""
    for entry in _moves(status):
        if _state(entry) == "failed":
            return f"data move {_label(entry)} failed"
    for entry in _moves(status):
        if _state(entry) == "stalled":
            return f"data move {_label(entry)} stalled: the engine reports no chunk completed within its stall bound"
    for item in _need_operator_items(status):
        if item.get("step") == _PRIOR_WORKER_STEP:
            return (f"data move {item['label']} needs an operator: a chunk worker of an earlier attempt is still running past "
                    "the engine's bound")
        if item.get("step") == _PRIOR_WORKER_GONE_STEP:
            continue   # the engine goes on by itself and unlists the move at its next chunk; the stall rule still applies
        if item["label"] not in _lock_wait_labels(status):
            return f"data move {item['label']} needs an operator (it has failed repeatedly)"
    return None


def _restart_asked(status: dict[str, Any], missing: list[str]) -> bool:
    """The engine asks for its one restart (``rdr229-restart`` in ``boot_work``, or ``restart`` in the floor's ``missing``) and no stamp
    move is still running, queued or paused (the engine publishes the entry only when every one is complete; this is the guard)."""
    asked = "restart" in missing or any(e["id"] == _RESTART_ENTRY for e in _entries(status))
    stamping = any(e["id"].startswith(_STAMP_PREFIX) and _state(e) != "runs complete" for e in _entries(status))
    return asked and not stamping


def _restart_held(status: dict[str, Any]) -> bool:
    """Whether a restart now would land in the middle of work the engine does by itself and the restart would hurt: a move is working, a
    chunks or centroids swap move is open, or the leaf index pass is building. Only this process's own restart is held (the unattended
    run restarts nothing).

    What the engine's signal means: ``CompletionCheck.Result.restartNeeded`` is gate 1 (every stamp and FK-twin validation move complete)
    and a P3.5b changeset not yet applied, published by ``CompletionBootWork.publishRestartEntry``. It does not wait for the gate 2 moves
    (the swaps, the child validations, the quarantine-origin backfill), the P4.1 not-null validations or the reembed backfill, and the
    pre-restart engine runs all of those: the worker takes every registered move in order and nothing it runs needs the restart. So a move
    that is only *queued* (the worker has not reached it) must not hold the restart: the status lists six of them when the restart is asked
    (rehearsal nmFw8F, the 7.99.0 start), and they run after it. A swap that is open or any move that is working does hold it: a restart
    in the middle of ``rdr229-swap-chunks`` widened the gap in which a new autovacuum took the lock its ``on_complete`` needs (55P03),
    nexus-880-upgrade-floor-wait. The leaf index pass holds it too: the swap is registered only after its builds, it runs once gate 1
    holds and waits on no changeset (``LeafIndexPass.runOnce``), and a restart that applies a schema change ends a build in flight so it
    restarts from zero (``LeafIndexPass.ON_STOP``). So does the PCI reconciler's pass (``pci-reconcile``, nexus-hnpy4): a restart that applies a
    changeset ends every builder backend in the migrator (``SchemaMigrator.terminatePciBuilders``), and the index is built again."""
    return any(
        (e["id"].startswith(_SWAP_PREFIX) and _state(e) != "runs complete") or _state(e) == "working" for e in _moves(status)
    ) or any(e["id"] in _RESTART_HOLDING_PASS_IDS for e in _entries(status))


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
    wall_clock: Callable[[], float] = time.time,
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
    failed read after the restart's start returned.

    When it had something to wait for it prints its phase split (see the module docstring) before its closing line or, on a failure,
    before the error is raised."""
    phases = PhaseSplit(clock())
    try:
        _wait(
            phases, fetch_status=fetch_status, restart=restart, sleep=sleep, clock=clock, wall_clock=wall_clock, echo=echo,
            stall_s=stall_s, ceiling_s=ceiling_s, poll_s=poll_s, print_s=print_s, first_read_grace_s=first_read_grace_s,
            restart_boot_s=restart_boot_s,
        )
    finally:
        phases.emit(clock(), echo)


def _wait(
    phases: PhaseSplit,
    *,
    fetch_status: Callable[[], dict | None],
    restart: Callable[[], str | None] | None,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    wall_clock: Callable[[], float],
    echo: Callable[[str], None],
    stall_s: float,
    ceiling_s: float,
    poll_s: float,
    print_s: float,
    first_read_grace_s: float,
    restart_boot_s: float,
) -> None:
    start = phases.start
    last_change = start
    last_print = float("-inf")
    last_sig: tuple | None = None
    # per autovacuum-blocked move: its last seen retry count and when that count last changed (the exemption below lapses when it stands still)
    av_seen: dict[str, tuple[int | None, float]] = {}
    last_desc = ""
    watch = _RetryWatch(stall_s)
    down_since: float | None = None
    restarts = 0
    while True:
        now = clock()
        if (phases.engaged or down_since is not None) and now - last_print >= print_s:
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
            phases.mark(now, PHASE_UNANSWERED)
            outage = now - down_since
            if not phases.engaged and outage >= first_read_grace_s:
                _log.info("upgrade_data_move_wait_no_engine", outage_s=round(outage, 1))
                echo(f"  no engine answered for {outage:.0f} s, so there is nothing to wait for; the upgrade goes on without it.")
                return   # no engine to ask: the ladder's own engine handling applies
            allowed = max(stall_s, restart_boot_s) if restarts else stall_s
            if phases.engaged and outage >= allowed:
                raise DataMoveWaitError(
                    f"the engine stopped answering for {outage:.0f} s while its data moves ran ({last_desc}); "
                    "`nx doctor` shows where it stands. Run `nx upgrade` again once it answers."
                )
        else:
            down_since = None
            floor = status.get("boot_floor")
            held = floor.get("held") if isinstance(floor, dict) else None
            if held is not False:   # true, or no floor reported: collection routes serve
                if phases.engaged:
                    phases.emit(now, echo)
                    echo(f"  the engine's data moves are done ({now - start:.0f} s); collection routes are open")
                    _log.info("upgrade_data_move_wait_done", waited_s=round(now - start, 1), restarts=restarts)
                return
            raw = floor.get("missing") if isinstance(floor, dict) else None
            missing = [m for m in raw if isinstance(m, str)] if isinstance(raw, list) else []
            if _UNWAITABLE.intersection(missing):
                from nexus.collection_errors import boot_floor_waits  # noqa: PLC0415 — deferred: keeps the CLI cold start light

                phases.emit(now, echo)
                echo(f"  the engine holds its boot floor for a cause no wait lifts, so `nx upgrade` does not wait: {boot_floor_waits(missing)}.")
                _log.warning("upgrade_data_move_wait_skipped", missing=missing)
                return
            if (problem := _failure(status)) is not None:
                raise DataMoveWaitError(f"{problem}; `nx doctor` shows the detail. Fix it, then run `nx upgrade` again.")
            lock_items = _lock_wait_items(status)
            if (label := watch.stale(lock_items, now, wall_clock())) is not None:
                raise DataMoveWaitError(
                    f"data move {label} has stopped retrying: its retry count and last attempt have not moved and its next attempt is "
                    "overdue. `nx doctor` shows the detail; look for sessions holding a lock on the chunks leaf (pg_stat_activity, "
                    "for example an autovacuum worker) and run `nx upgrade` again once they are gone."
                )
            if not phases.engaged:
                phases.engage()
                echo(f"  {ENGAGED_OPENING}; waiting for it, then restarting it once. How long depends on the size of your store; the lines below show its progress.")
            last_desc = _describe(status, missing, wall_clock())
            phases.mark(now, _phase_of(status))
            if restarts == 0 and restart is None and _restart_asked(status, missing):
                # The unattended run never restarts the service (P0): say what does, and leave the ladder to defer.
                from nexus.corpus import _SERVICE_RESTART_COMMAND  # noqa: PLC0415 — deferred: keeps the CLI cold start light

                phases.emit(now, echo)
                echo("  the engine needs one restart to open collection routes; the next interactive `nx upgrade` or "
                     f"`{_SERVICE_RESTART_COMMAND}` does it.")
                _log.info("upgrade_data_move_wait_restart_left_to_the_user", waited_s=round(now - start, 1))
                return
            if restarts == 0 and restart is not None and _restart_asked(status, missing) and not _restart_held(status):
                phases.mark(clock(), PHASE_RESTART)
                try:
                    _run_restart(restart, echo=echo, sleep=sleep, clock=clock, poll_s=poll_s, print_s=print_s)
                finally:
                    phases.mark(clock(), PHASE_RESTART)   # the first read after the restart is still the restart's
                restarts += 1
                last_sig, last_change, last_print = None, clock(), float("-inf")
                continue
            autovacuum_ids = _autovacuum_blocked_ids(status)
            counts = _autovacuum_retry_counts(status, autovacuum_ids)
            for mid in list(av_seen):
                if mid not in autovacuum_ids:
                    del av_seen[mid]
            for mid, n in counts.items():
                if mid not in av_seen or av_seen[mid][0] != n:
                    av_seen[mid] = (n, now)
            # a move whose count has stood still for _AUTOVACUUM_FROZEN_S is not waiting, whatever its text says
            autovacuum_ids = {mid for mid in autovacuum_ids if now - av_seen[mid][1] < _AUTOVACUUM_FROZEN_S}
            lock_ids = {_MOVE_PREFIX + label for label in lock_items} | autovacuum_ids
            sig = _signature(status, missing, lock_ids)
            others_open = any(m["id"] not in lock_ids and _state(m) != "runs complete" for m in _moves(status))
            # A retrying lock-wait move is exempt for its own progress only: another open move that stands still still trips the rule, unless an index pass is running (that resets the clock for every move, as it always did).
            if sig != last_sig or _only_waiting_for_builds(status) or ((lock_items or autovacuum_ids) and not others_open):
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
