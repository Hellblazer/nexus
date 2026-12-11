# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The aspect worker's side of the ``aspects`` tuple queue (RDR-235, client half).

``AspectExtractionWorker`` keeps the extraction half (``_extract_aspects`` and
its batch form); this module owns the rest:

* a worker id ``W`` unique per live process, and one claimant string
  ``W:<slot>`` per claim in a batch (a repeat ``in``/``inp`` by one claimant
  returns the claim it already holds, so five claims under one string would be
  one task five times);
* the claim itself: slots 1..N-1 are non-blocking ``inp``; slot 0 is one parked
  ``in`` (``park_timeout_s``) when the caller allows a park and nothing else was
  found, else an ``inp`` too. Every slot is visited on every call, so a claim
  left live by a failed ``ack`` comes back to its own slot;
* a bounded renewer that renews every held claim every ``renew_every_s``
  from the start of ``process()`` until its last verdict, only while the
  batch is inside its deadline (the engine refuses renew, ack, nack and the
  write fence once ``lease_until`` has passed, with no resurrection, so a
  window with no renewal is a window in which a stall lapses the claim; the
  one window left is the claim call itself, before ``process()`` starts);
* the verdict map: success -> ``complete_aspect`` with the claim pair (a fenced
  upsert, then ``ack``); a missing catalog document, an unsupported collection
  or a permanent read failure -> ``ack`` as dropped; a retryable failure
  (including ``ExtractFail(infra_unavailable)``) -> ``nack`` with the RDR-163
  ladder; a permanent failure -> ``nack`` dead; a retired collection name
  (409) -> ``release`` once, ``nack`` dead on a repeat; a lapsed claim (404 or
  403) -> drop the result, write nothing, do not ack; a self fault -> release
  every held claim and stand down;
* a task this host cannot place (a file-routed collection whose ``source_path`` has another OS's
  absolute form, a drive letter or UNC on POSIX or a POSIX path on Windows, and whose catalog row
  holds no ``source_uri``) is decided BEFORE extraction and ``release``d, no attempt counted and no
  extractor call, so a worker on the right host takes it. Why the row holds none: the cloud engine
  runs on Linux, and its ``CatalogRepository.deriveSourceUri`` reads the path with ``java.nio``
  ``Paths``, for which ``D:\\x`` is not absolute, so a Windows absolute path derives an empty
  ``source_uri`` and the extractor has no identity to give it on another OS. (The follow-up is on the
  engine: derive the identity from the path's own form, not the engine host's. ``nx catalog
  backfill-source-uri`` repairs only ``chroma://`` residue, not an empty ``source_uri``.) ``release``
  carries no delay and the engine hands out the oldest task first, so ``claim_batch`` walks past
  such tasks (up to ``ELSEWHERE_WALK_LIMIT``, each held by a claimant of its own until
  ``_serve`` releases it, after that claim's own gone and sensitive checks) to reach a local task
  behind them, and a worker whose whole batch was handed back pauses before its next claim
  (``HANDBACK_BACKOFF_BASE_S``, doubling to ``HANDBACK_BACKOFF_CAP_S``).

The ladder index is the claimed tuple's own ``attempts`` (``TupleRow.attempts``
is the number of earlier failed attempts: 0 on a first claim, +1 for each nack
and each lapsed lease).
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
import structlog

from nexus import clock as nxclock
from nexus.collection_errors import LabelReservedError, RetiredNoSuccessorError, SupersededCollectionWriteError
from nexus.db.t2.records import QueueRow

_log = structlog.get_logger(__name__)

#: The tuple-space address of the queue (RDR-235 E3). Mirrors
#: ``http_aspect_queue.ASPECTS_SUBSPACE`` / ``ASPECTS_KEYS`` (pinned equal by
#: tests/test_aspect_worker_tuples.py); not imported so the worker on an engine
#: with no ``aspects`` template never loads the producer's module for them.
SUBSPACE: str = "aspects"
KEYS: dict[str, str] = {"queue": "aspects"}

#: Lease asked of every claim and every renewal (RDR-235 Worker side step 1). The
#: template's ``default_lease_seconds`` is the same 600, and ``max_lease_seconds``
#: is 900 (``LeaseTooLongError`` above it).
LEASE_S: int = 600
#: The pause before the next claim after a batch in which EVERY task was handed back because its
#: source is not on this host (``release`` has no ``retry_after_s``, and the engine orders claims by
#: creation time, so a released task is the next claim). The first all-handback batch pauses the base,
#: each further one doubles it up to the cap; a batch that did any other work resets it. A same-box
#: enqueue still wakes the wait early (the worker's wake file).
HANDBACK_BACKOFF_BASE_S: float = 30.0
HANDBACK_BACKOFF_CAP_S: float = 300.0
#: The most tasks for another host one ``claim_batch`` holds while it walks past them to a local task. Each
#: is a claim under its own claimant, released by ``process()`` (each after its own gone and sensitive checks), so the other host's worker can
#: take it a moment later. Past this many at the head of the queue a local task behind them is not reached
#: until the other host takes them or ``release`` can carry a delay.
ELSEWHERE_WALK_LIMIT: int = 64
_WINDOWS_ABSOLUTE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
#: Slot 0's parked ``in`` (the engine's own cap is 25 s a call).
PARK_TIMEOUT_S: int = 25
#: How often the renewer renews, against the 600 s lease.
RENEW_INTERVAL_S: float = 120.0
#: Added to the extractor's worst case before the renewer stops. The deadline counts from the start of
#: ``process()``, so this margin also covers the per-claim catalog checks and the write, ack and nack loop
#: (and T3 reads, the manifest lookup and the persist, outside the extractor's own timeouts). It is not the
#: only backstop: once the renewer stops, a claim still lives up to ``LEASE_S`` (600 s) past its last renewal.
RENEW_DEADLINE_MARGIN_S: float = 120.0
#: ``tuple`` claims re-probe an engine that lacked the template after this long
#: (an engine upgrade does not restart the aspect-worker daemon).
UNSUPPORTED_REPROBE_S: float = 3600.0
#: Task ids the 409 bound remembers (oldest dropped past this).
SUPERSEDED_MEMORY: int = 1024

_ENGINE_UNSUPPORTED_EVENT = "aspect_worker_tuples_unsupported_by_engine"


@dataclass
class HeldClaim:
    """One claim this process holds: the task, its claim pair and its slot."""

    slot: int
    claimant: str
    claim_id: str
    task_id: str
    attempts: int
    #: The queue row built from the task body; ``None`` when the body is malformed.
    row: QueueRow | None
    #: Set at claim time when this host cannot place the task (:func:`placed_on_another_host`).
    elsewhere: bool = False
    #: The registry id of the collection the task names, read at claim time (RDR-229 P4.0). The write goes by it, so a rename
    #: between the claim and the write lands the row in the renamed collection; ``None`` when the registry could not say.
    collection_id: int | None = None


@dataclass(frozen=True)
class ExtractRaised:
    """An extraction call raised; carried per row so the verdict map can route it."""

    exc: BaseException


def source_unplaceable_here(source_path: str, *, windows: bool | None = None) -> bool:
    """True when *source_path* has the ABSOLUTE form of another OS than this host's: a drive letter
    or UNC path on a POSIX host, a path starting with ``/`` on a Windows host (*windows* defaults to
    ``os.name == "nt"``; tests pass it). Only that shape says the file may be on another host.
    Relative paths, bare names, titles that contain dots and chunk hashes are False, so they keep the
    dead-letter route: nothing about them says another host could place them, and a worker that
    handed them back would cycle on them until the task's retention ended.

    A string test cannot say the task is unplaceable; :func:`placed_on_another_host` adds the two
    fact ``_attributed`` uses besides the file route: the catalog row's ``source_uri``."""
    if not source_path:
        return False
    if windows is None:
        windows = os.name == "nt"
    if windows:
        # ``//host/share`` is a UNC path on Windows, so it is local there. The shape test is the whole
        # answer on this branch: ``ntpath.isabs('/x')`` is True on Python 3.12 and False on 3.13, so
        # nothing that asks ``os.path.isabs`` (``file_routed_uri``) can decide it the same on both.
        return source_path.startswith("/") and not source_path.startswith("//")
    return bool(_WINDOWS_ABSOLUTE.match(source_path))


def placed_on_another_host(collection: str, source_path: str, doc_id: str) -> bool:
    """True when this host cannot place the task and nothing else gives it an identity: the source
    path has another OS's absolute form, the collection is file-routed, and the catalog row of
    *doc_id* holds no ``source_uri``. (``file_routed_uri`` is not asked: for this shape it gives no
    ``file://`` identity on POSIX, and on Windows it answers by ``os.path.isabs``, which differs
    between Python 3.12 and 3.13.) A task that passes here would have ended as
    ``aspect_worker_unattributable_identity``. The cheap string test runs first: an ordinary task
    costs no catalog call."""
    from nexus import aspect_worker as w  # noqa: PLC0415 — deferred: aspect_worker imports this module lazily
    from nexus.aspect_readers import is_file_routed_collection  # noqa: PLC0415 — deferred: heavy module

    if not source_unplaceable_here(source_path):
        return False
    if not is_file_routed_collection(collection):
        return False
    return not w._resolve_source_uri_from_doc_id(collection, doc_id)


def other_host_available_tasks(tuples: Any) -> int:
    """How many never-claimed ``aspects`` tasks name a ``source_path`` in another OS's absolute form
    (:func:`source_unplaceable_here`, the shape test only: no catalog call). A drain does not wait on
    them: no worker on this host will serve them, and they sit available until the other host's worker
    does. Pages the subspace by ``since=(created_at, id)`` (an engine that ignored ``since`` ends the scan
    on the repeated cursor). A read that fails counts none, so a drain waits on every task rather than
    drop one it could not read."""
    count = 0
    since: tuple[str, str] | None = None
    try:
        while True:
            page = tuples.rd(SUBSPACE, dict(KEYS), n=300, since=since)
            if not page:
                break
            for row in page:
                if row.claim_state is not None:
                    continue
                try:
                    body = json.loads(row.body or "")
                except ValueError:
                    continue
                path = body.get("source_path") if isinstance(body, dict) else None
                if isinstance(path, str) and source_unplaceable_here(path):
                    count += 1
            cursor = (page[-1].created_at, page[-1].id)
            if cursor == since:
                break
            since = cursor
    except Exception:  # noqa: BLE001 — an unreadable scan must not end a drain early
        _log.debug("aspect_drain_other_host_scan_failed", exc_info=True)
        return 0
    return count


class OtherHostTasks:
    """The drain's count of available tasks it does not wait on, rescanned at most every *rescan_s*
    seconds (a scan pages the whole subspace) and only while some task is available."""

    def __init__(self, *, rescan_s: float = 5.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.count = 0
        self._rescan_s = rescan_s
        self._clock = clock
        self._scanned_at: float | None = None
        self._logged = 0

    def not_awaited(self, tuples: Any, available: int) -> int:
        """Of the *available* tasks, how many another host's worker owns (0 when none is available)."""
        if available <= 0:
            self.count = 0
            self._scanned_at = None
            return 0
        now = self._clock()
        if self._scanned_at is None or now - self._scanned_at >= self._rescan_s:
            self.count = other_host_available_tasks(tuples)
            self._scanned_at = now
        held = min(self.count, available)
        if held and held != self._logged:
            self._logged = held
            _log.info(
                "aspect_drain_other_host_tasks_not_awaited", count=held,
                action="not waited on: their source_path is another host's form, so only a worker there serves them",
            )
        return held


def worker_id(tenant: str, *, pid: int, nonce: str) -> str:
    """``W``: unique per live process (a tenant tag, the pid and a start nonce).

    The tenant is hashed to 8 hex characters so ``f"{W}:{slot}"`` is far under
    the 128-byte claimant ceiling whatever the tenant string is."""
    import hashlib  # noqa: PLC0415 — stdlib, deferred with its only use

    tag = hashlib.sha256(tenant.encode("utf-8")).hexdigest()[:8]
    return f"aw-{tag}-{pid}-{nonce}"


def _lapse_errors() -> tuple[type[BaseException], ...]:
    from nexus.db.t2.http_tuple_store import (  # noqa: PLC0415 — deferred: keeps this module's import light
        ClaimNotFoundError,
        ClaimOwnershipError,
        ClaimTaskMismatchError,
    )

    return (ClaimNotFoundError, ClaimOwnershipError, ClaimTaskMismatchError)


def _row_from_task(row: Any) -> QueueRow | None:
    """The queue row for a claimed task, or ``None`` when the body is not the
    identity body (RDR-235 E2): JSON with a non-blank ``collection``,
    ``source_path`` and ``doc_id``. ``content`` is never in a task."""
    try:
        body = json.loads(row.body) if isinstance(row.body, str) else None
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    collection, source_path, doc_id = (
        body.get("collection"), body.get("source_path"), body.get("doc_id"),
    )
    if not all(isinstance(v, str) and v for v in (collection, source_path, doc_id)):
        return None
    return QueueRow(
        collection=collection,
        source_path=source_path,
        content_hash=str(body.get("content_hash") or ""),
        content="",
        retry_count=int(getattr(row, "attempts", 0) or 0),
        doc_id=doc_id,
    )


class ClaimRenewer:
    """Renews a set of held claims every ``interval_s``, only while ``deadline_s``
    has not passed since :meth:`start`; then it stops renewing and the leases
    lapse (a wedged extraction releases its tasks instead of holding them
    until retention). ``renew(claim)`` raises a lapse error for a claim that is
    no longer ours; that claim is dropped from the set and logged. *held*, when
    given, says whether a claim is still held; a finished one is dropped without
    a call and without a log line."""

    def __init__(
        self,
        claims: Sequence[HeldClaim],
        renew: Callable[[HeldClaim], Any],
        *,
        interval_s: float,
        deadline_s: float,
        lapse_errors: tuple[type[BaseException], ...],
        clock: Callable[[], float] = time.monotonic,
        held: Callable[[HeldClaim], bool] | None = None,
    ) -> None:
        self._claims = list(claims)
        self._renew = renew
        self._is_held = held
        self._interval_s = interval_s
        self._deadline_s = deadline_s
        self._lapse_errors = lapse_errors
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.rounds = 0
        self.stopped_at_deadline = False

    def start(self) -> None:
        self._t0 = self._clock()
        self._thread = threading.Thread(
            target=self._run, name="aspect-claim-renewer", daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=5.0)

    def _run(self) -> None:
        while not nxclock.wait(self._clock, self._stop, self._interval_s):
            if self._clock() - self._t0 >= self._deadline_s:
                self.stopped_at_deadline = True
                _log.warning(
                    "aspect_worker_renewer_deadline_passed",
                    deadline_seconds=self._deadline_s, claims=len(self._claims),
                    action="renewal stopped; the leases lapse and the tasks are retried",
                )
                return
            self.rounds += 1
            for claim in list(self._claims):
                if self._is_held is not None and not self._is_held(claim):
                    # Acked, nacked, released or forgotten: finished, so there is nothing to renew.
                    self._claims.remove(claim)
                    continue
                try:
                    self._renew(claim)
                except self._lapse_errors:
                    self._claims.remove(claim)
                    if self._is_held is not None and not self._is_held(claim):
                        continue  # finished between the check and the call: not a lost claim
                    _log.warning(
                        "aspect_worker_renew_claim_lost",
                        task_id=claim.task_id, claimant=claim.claimant,
                    )
                except Exception:  # noqa: BLE001 — a transport blip must not kill the renewer; the next round retries
                    _log.warning(
                        "aspect_worker_renew_failed",
                        task_id=claim.task_id, claimant=claim.claimant, exc_info=True,
                    )


_id_read_failure_logged = False


def registry_collection_id(label: str) -> int | None:
    """The registry's ``collection_id`` for *label*, or ``None`` when there is no row, the engine sends no id, or the read fails.

    The write by id is an optimisation of the write by label, never a condition of it: every ``None`` leaves the write as it was."""
    from nexus import aspect_worker as w  # noqa: PLC0415 — deferred: aspect_worker imports this module lazily

    global _id_read_failure_logged
    try:
        get = getattr(w._resolve_catalog_reader(), "get_collection", None)
        row = get(label) if get is not None else None
    except Exception:  # noqa: BLE001 — an unanswerable registry read is "no id": the write goes by label
        # once per outage at WARNING (a registry that cannot answer is worth one line, re-armed by the next answer), then at
        # debug: every claim of a batch asks
        (_log.debug if _id_read_failure_logged else _log.warning)(
            "aspect_worker_collection_id_read_failed", collection=label, exc_info=True,
        )
        _id_read_failure_logged = True
        return None
    _id_read_failure_logged = False  # an answer re-arms the warning: the next outage is news again
    cid = row.get("collection_id") if isinstance(row, dict) else None
    return cid if isinstance(cid, int) and not isinstance(cid, bool) else None


def _is_unknown_collection_id(exc: httpx.HTTPStatusError) -> bool:
    """True for the engine's 404 ``unknown_collection_id``: the id names no row of this tenant (a collection deleted after the claim)."""
    from nexus.db.engine_reasons import UNKNOWN_COLLECTION_ID_REASON, error_reason  # noqa: PLC0415 — deferred: keeps this module's import light

    if exc.response.status_code != 404:
        return False
    try:
        return error_reason(exc.response.json()) == UNKNOWN_COLLECTION_ID_REASON
    except ValueError:
        return False


class TupleQueueSide:
    """Claims, renews and finishes tasks of the ``aspects`` queue for one worker.

    *tuples_call* runs ``fn(tuples_store)`` against the process's service
    handle (``t2_index_write``); *complete* persists one result through
    ``complete_aspect`` with the claim pair; *extract* turns the ready claims'
    rows into one result per row (an ``AspectRecord``, ``None``, an
    ``ExtractFail`` or an :class:`ExtractRaised`); *on_self_fault* is the
    worker's stand-down. Everything else is plain data."""

    def __init__(
        self,
        *,
        worker_id: str,
        batch_size: int,
        tuples_call: Callable[[Callable[[Any], Any]], Any],
        complete: Callable[..., Any],
        extract: Callable[[list[HeldClaim]], list[Any]],
        on_self_fault: Callable[[str, HeldClaim, BaseException], None],
        lease_s: int = LEASE_S,
        park_timeout_s: int = PARK_TIMEOUT_S,
        renew_every_s: float = RENEW_INTERVAL_S,
        deadline_s: Callable[[int], float] | None = None,
        document_gone: Callable[[str], bool] | None = None,
        document_sensitive: Callable[[str], bool] | None = None,
        collection_id_for: Callable[[str], int | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        from nexus.aspect_extractor import worst_case_extract_seconds  # noqa: PLC0415 — deferred: heavy module

        self.worker_id = worker_id
        self._batch_size = batch_size
        self._call = tuples_call
        self._complete = complete
        self._extract = extract
        self._on_self_fault = on_self_fault
        self._lease_s = lease_s
        self._park_timeout_s = park_timeout_s
        self._renew_every_s = renew_every_s
        self._deadline_s = deadline_s or (
            lambda n: worst_case_extract_seconds(n) + RENEW_DEADLINE_MARGIN_S
        )
        self._document_gone = document_gone or (lambda _doc_id: False)
        self._document_sensitive = document_sensitive or (lambda _doc_id: False)
        self._collection_id_for = collection_id_for or (lambda _label: None)
        self._batch_ids: dict[str, int | None] = {}
        self._clock = clock
        #: True once the worker was told to stop claiming. ``claim_batch`` reads it before each slot: a parked
        #: ``in`` cannot be cancelled, so the park must not START after the stop.
        self._should_stop = should_stop or (lambda: False)
        self._held: dict[str, HeldClaim] = {}
        self._held_lock = threading.Lock()
        self._superseded: OrderedDict[str, int] = OrderedDict()
        self._unsupported_until: float | None = None
        self._abandon = threading.Event()
        self._handed_back: set[str] = set()
        #: Hand-backs whose ``release`` failed this batch; ``process`` retries each once.
        self._handback_failed: list[HeldClaim] = []
        self._handback_streak = 0
        self.parked = False
        #: True when the last ``claim_batch`` returned because the stop was seen before its first request.
        #: Such a visit says nothing about the engine, so the worker does not tell its host the engine
        #: answered. Any other visit, however it ended, did reach for the engine.
        self.stopped_before_request = False

    # ── claiming ──────────────────────────────────────────────────────────

    def claimant(self, slot: int) -> str:
        return f"{self.worker_id}:{slot}"

    def supported(self) -> bool:
        """False while the engine is known to lack the ``aspects`` template."""
        until = self._unsupported_until
        if until is None:
            return True
        if self._clock() >= until:
            self._unsupported_until = None
            return True
        return False

    def probe_engine(self) -> bool:
        """Ask the engine one cheap question while claiming is suspended (the ``aspects`` template
        is missing): True when it ANSWERED (a missing template is an answer), False when the
        request failed. The worker feeds this to its host's engine-unreachable clock, which only
        claim round trips fed before, so a suspension of up to an hour left an engine that went
        away mid-suspension unnoticed for the whole of it."""
        from nexus.db.t2.http_aspect_queue import aspects_census  # noqa: PLC0415 — deferred: keeps this module's import light

        try:
            self._call(lambda t: aspects_census(t, timeout=10.0, single_shot=True))
        except Exception:  # noqa: BLE001 — any failure to get an answer is an unreachable engine; logged at debug, the clock decides
            _log.debug("aspect_worker_engine_probe_failed", exc_info=True)
            return False
        return True

    def claim_batch(self, *, park: bool) -> tuple[list[HeldClaim], bool]:
        """Visit every slot; return ``(claims, failed)``.

        Slots 1..N-1 are ``inp``. Slot 0 is the parked ``in`` when *park* is
        true and the other slots found nothing (a worker holding claims must not
        sit in a park), else an ``inp``. A slot that raises ends the visit: the
        claims already taken are returned with ``failed=True``. A stop seen before a slot ends the visit
        there (no further ``inp``, and above all no park: the request in flight cannot be cancelled, so
        a park begun after the stop holds the thread for its whole length). An engine with
        no ``aspects`` template (``UnknownSubspaceError``) is logged once per
        process and not asked again for an hour."""
        from nexus.db.t2.http_tuple_store import (  # noqa: PLC0415 — deferred: keeps this module's import light
            ParkCapExceededError,
            UnknownSubspaceError,
        )

        self.stopped_before_request = False
        sent = False
        claims: list[HeldClaim] = []
        self._batch_ids = {}  # one registry read per collection per batch: a batch is mostly one collection
        order = list(range(1, self._batch_size)) + [0]
        try:
            for slot in order:
                if self._should_stop():
                    self.stopped_before_request = not sent
                    return claims, False
                sent = True
                parked = park and slot == 0 and not claims
                claimant = self.claimant(slot)
                if parked:
                    self.parked = True
                    try:
                        got = self._call(lambda t, c=claimant: t.in_(
                            SUBSPACE, dict(KEYS), claimant=c, lease_s=self._lease_s,
                            timeout_s=self._park_timeout_s,
                        ))
                    finally:
                        self.parked = False
                else:
                    got = self._call(lambda t, c=claimant: t.inp(
                        SUBSPACE, dict(KEYS), claimant=c, lease_s=self._lease_s,
                    ))
                if got is None:
                    continue
                claims.append(self._hold(slot, claimant, got))
            if not self._should_stop():
                self._walk_past_elsewhere(claims)
        except UnknownSubspaceError:
            if self._unsupported_until is None:
                _log.warning(
                    _ENGINE_UNSUPPORTED_EVENT,
                    action="tuple claiming skipped; the engine is re-probed in an hour",
                )
            self._unsupported_until = self._clock() + UNSUPPORTED_REPROBE_S
            return claims, False
        except ParkCapExceededError:
            _log.warning("aspect_worker_park_refused", claimant=self.claimant(0))
            return claims, True
        except Exception:  # noqa: BLE001 — a claim failure must not kill the worker thread; logged, retried on the next tick
            _log.warning("aspect_worker_tuple_claim_failed", exc_info=True)
            return claims, True
        return claims, False

    def _hold(self, slot: int, claimant: str, got: tuple[Any, str]) -> HeldClaim:
        row, claim_id = got
        queue_row = _row_from_task(row)
        elsewhere = False
        if queue_row is not None:
            try:
                elsewhere = placed_on_another_host(queue_row.collection, queue_row.source_path, queue_row.doc_id)
            except Exception:  # noqa: BLE001 — an unanswerable placement check is not "elsewhere": extraction decides
                _log.debug("aspect_worker_placement_check_failed", task_id=row.id, exc_info=True)
        collection_id = None
        if queue_row is not None and not elsewhere:
            try:
                if queue_row.collection not in self._batch_ids:
                    self._batch_ids[queue_row.collection] = self._collection_id_for(queue_row.collection)
                collection_id = self._batch_ids[queue_row.collection]
            except Exception:  # noqa: BLE001 — no id is the write by label
                _log.debug("aspect_worker_collection_id_failed", task_id=row.id, exc_info=True)
        claim = HeldClaim(
            slot=slot, claimant=claimant, claim_id=claim_id, task_id=row.id,
            attempts=int(getattr(row, "attempts", 0) or 0), row=queue_row, elsewhere=elsewhere,
            collection_id=collection_id,
        )
        with self._held_lock:
            self._held[claim_id] = claim
        return claim

    def _walk_past_elsewhere(self, claims: list[HeldClaim]) -> None:
        """Reach the local tasks the head of the queue hides. The engine hands out the oldest task first
        and a ``release`` carries no delay, so tasks for another host sit at the head and take every slot.
        When every claim of the visit is one of those, claim on, each under a claimant of its own (a
        claimant holds one claim at a time), until a batch's worth of local tasks is held, the queue is
        empty or ``ELSEWHERE_WALK_LIMIT`` such tasks are held. ``process()`` releases the others."""
        if len(claims) < self._batch_size or any(not c.elsewhere for c in claims):
            return  # a free slot means the queue ran out; a local claim means there is work to do
        held_elsewhere = len(claims)
        local = 0
        n = 0
        while held_elsewhere < ELSEWHERE_WALK_LIMIT and local < self._batch_size:
            n += 1
            claimant = f"{self.worker_id}:w{n}"
            got = self._call(lambda t, c=claimant: t.inp(SUBSPACE, dict(KEYS), claimant=c, lease_s=self._lease_s))
            if got is None:
                return
            claim = self._hold(-n, claimant, got)
            claims.append(claim)
            if claim.elsewhere:
                held_elsewhere += 1
            else:
                local += 1
        if local == 0 and held_elsewhere >= ELSEWHERE_WALK_LIMIT:
            _log.warning(
                "aspect_worker_walk_limit_reached",
                held_elsewhere=held_elsewhere, limit=ELSEWHERE_WALK_LIMIT,
                action="no task this host can place was reached: a local task behind them waits until the "
                       "other host's worker takes these (is it running?)",
            )

    # ── finishing ─────────────────────────────────────────────────────────

    def process(self, claims: list[HeldClaim]) -> None:
        """Extract the claimed tasks and give each its verdict.

        The renewer runs from the start of this call to the last verdict: the catalog checks, the
        extraction and the write, ack and nack loop are all inside it, so no window between this
        call's start and a claim's own terminal call goes unrenewed. (The time between ``claimed_at``
        and this call, the rest of ``claim_batch``, is not covered.) Its deadline counts from the
        start of this call, not from the extraction; ``RENEW_DEADLINE_MARGIN_S`` covers the checks
        and the verdict loop with the other work outside the extractor's own timeouts."""
        self._abandon.clear()
        if not claims:
            return
        # The deadline is sized by the tasks that will be extracted: a walked batch holds up to
        # ELSEWHERE_WALK_LIMIT claims for other hosts, released before extraction, that add no work.
        renewer = ClaimRenewer(
            claims, self._renew_one,
            interval_s=self._renew_every_s,
            deadline_s=self._deadline_s(max(1, sum(not c.elsewhere for c in claims))),
            lapse_errors=_lapse_errors(),
            clock=self._clock,
            held=self._is_held,
        )
        renewer.start()
        self._handed_back.clear()
        self._handback_failed.clear()
        served = False
        try:
            self._serve(claims)
            served = True
        finally:
            renewer.stop()
            self._settle(claims, crashed=not served)
        # A batch that did nothing but hand tasks back is the signal to pause; any other batch made progress.
        self._handback_streak = self._handback_streak + 1 if len(self._handed_back) == len(claims) else 0

    def _settle(self, claims: list[HeldClaim], *, crashed: bool) -> None:
        """After ``_serve``: retry once the hand-backs whose ``release`` failed (a walk claimant is
        visited only when a walk happens, so nothing else would come back for them, and a lapse would
        count an attempt on a task that must stay at none); when ``_serve`` raised, release the
        other-host claims of the batch still held (never extracted, so they must stay at no attempt),
        instead of leaving up to 64 to lapse. A claim for a task this host serves is NOT released on a
        crash: its lease lapses and the engine counts an attempt, so a task that kills its worker on
        every try reaches ``max_attempts`` and is dead-lettered (a release would reset it each time)."""
        try:
            pending = [c for c in claims if c.elsewhere] if crashed else list(self._handback_failed)
            for claim in pending:
                if self._is_held(claim) and self._release(claim):
                    self._handed_back.add(claim.claim_id)
        except Exception:  # noqa: BLE001 — a settle failure must not mask the error that got us here
            _log.warning("aspect_worker_settle_failed", exc_info=True)

    def handback_pause_s(self) -> float:
        """Seconds the worker waits before its next claim: 0 unless the last batch handed every task back."""
        if self._handback_streak <= 0:
            return 0.0
        return min(HANDBACK_BACKOFF_CAP_S, HANDBACK_BACKOFF_BASE_S * 2 ** (self._handback_streak - 1))

    def _serve(self, claims: list[HeldClaim]) -> None:
        ready: list[HeldClaim] = []
        for claim in claims:
            if claim.row is None:
                _log.warning(
                    "aspect_worker_task_malformed", task_id=claim.task_id,
                    action="nack dead: a body without collection, source_path and doc_id can never be extracted",
                )
                self._nack(claim, dead=True)
                continue
            try:
                gone = self._document_gone(claim.row.doc_id)
            except Exception:  # noqa: BLE001 — an unanswerable lookup is not a missing document; extraction decides
                gone = False
            if gone:
                self._gone_verdict(claim)
                continue
            # RDR-243 census row 2: the flag is one-way and can land after the task was queued, so
            # the claim asks the catalog again. A sensitive document's task is acked as dropped
            # before anything is read or sent; a catalog that cannot answer is NOT a clear
            # answer, so the claim goes back on the retry ladder.
            if self._sensitive_verdict(claim):
                continue
            if claim.elsewhere:
                self._hand_back(claim)
                continue
            ready.append(claim)
        if not ready:
            return

        try:
            results = self._extract(ready)
        except Exception as exc:  # noqa: BLE001 — the extract callable routes its own errors; this is the backstop
            results = [ExtractRaised(exc)] * len(ready)

        if len(results) < len(ready):
            # An extractor that returned fewer results than claims: the unmatched
            # claims have no verdict to give, so hand them back (no attempt).
            _log.warning(
                "aspect_worker_extract_short_result",
                claims=len(ready), results=len(results),
            )
            for claim in ready[len(results):]:
                self._release(claim)
        for claim, result in zip(ready, results):
            if self._abandon.is_set():
                break
            try:
                self._verdict(claim, result)
            except Exception as exc:  # noqa: BLE001 — one task's verdict must not strand its neighbours
                _log.warning(
                    "aspect_worker_verdict_failed", task_id=claim.task_id, exc_info=True,
                )
                try:
                    self._route_failure(claim, exc)
                except Exception:  # noqa: BLE001 — the claim stays held; its lease lapses and the task is retried
                    _log.warning("aspect_worker_route_failed", task_id=claim.task_id, exc_info=True)

    def _verdict(self, claim: HeldClaim, result: Any) -> None:
        from nexus import aspect_worker as w  # noqa: PLC0415 — deferred: aspect_worker imports this module lazily
        from nexus.aspect_extractor import ExtractFail  # noqa: PLC0415 — deferred: heavy module
        from nexus.db.t2.http_document_aspects_store import (  # noqa: PLC0415 — deferred: keeps this module's import light
            AspectUpsertBadRequestError,
            AspectUpsertConflictError,
        )

        row = claim.row
        assert row is not None
        if isinstance(result, ExtractRaised):
            _log.warning(
                "aspect_worker_extract_raised", collection=row.collection,
                source_path=row.source_path, exc_info=result.exc,
            )
            self._route_failure(claim, result.exc)
            return
        if result is None:
            _log.info(
                "aspect_worker_extract_dropped_unsupported",
                collection=row.collection, source_path=row.source_path, task_id=claim.task_id,
            )
            self._ack(claim)
            return
        if isinstance(result, ExtractFail):
            if result.reason in ("infra_unavailable", "transport"):
                # Gate S3: the T3 client could not be obtained, or the read hit a
                # transport failure (T3, the manifest, an HTTP fetch). A fact about
                # this process's reach, not about the document: retry, never drop.
                _log.warning(
                    "aspect_worker_extract_infra_unavailable",
                    uri=result.uri, detail=result.detail, task_id=claim.task_id,
                    attempts=claim.attempts,
                )
                self._retry_or_dead(claim)
                return
            _log.info(
                "aspect_worker_extract_skip",
                uri=result.uri, reason=result.reason, detail=result.detail,
            )
            self._ack(claim)
            return

        attributed = w._attributed(result, row)
        if w._is_unattributable(attributed):
            _log.warning(
                "aspect_worker_unattributable_identity",
                collection=row.collection, source_path=row.source_path,
            )
            self._nack(claim, dead=True)
            return
        lapse = _lapse_errors()
        try:
            by_id = {} if claim.collection_id is None else {"collection_id": claim.collection_id}
            self._complete(dataclasses.asdict(attributed), claim.claim_id, claim.claimant, **by_id)
        except lapse:
            # 404 or 403: the claim is not ours any more. Write nothing, do not ack.
            _log.warning(
                "aspect_worker_result_dropped_claim_lapsed",
                task_id=claim.task_id, collection=row.collection, source_path=row.source_path,
            )
            self._forget(claim)
            return
        except (SupersededCollectionWriteError, RetiredNoSuccessorError, LabelReservedError) as exc:
            # RDR-229 R7: a retired collection with no live successor is refused like a superseded one (it has no
            # successor to rewrite the task to, so its repeat is dead-lettered). A freed label the write named is the same
            # event (RDR-229 P4.0): a rename landed between the claim and the id read, so there was no id to write by, and the
            # label by then belongs to no collection the write may register (409 label_reserved, P3.7 until P4.1 drops the name
            # columns). Never retried as a failure: released once, dead on the second.
            self._superseded_verdict(claim, exc)
            return
        except AspectUpsertBadRequestError as exc:
            _log.warning(
                "aspect_worker_upsert_bad_request", task_id=claim.task_id, error=str(exc)[:300],
                action="nack dead: the engine refused the record as malformed",
            )
            self._nack(claim, dead=True)
            return
        except AspectUpsertConflictError as exc:
            _log.warning(
                "aspect_worker_upsert_conflict", task_id=claim.task_id, error=str(exc)[:300],
            )
            if self._gone_now(row.doc_id):
                self._gone_verdict(claim)
            elif claim.collection_id is None and self._label_has_no_registry_row(row.collection):
                # RDR-229 P4.0, the window: no id was read for the claimed label (a rename landed between the claim and the read,
                # which frees the label) and the registry still has no row for it, so the write by label could only register it
                # again and the engine refused ("both live for the tuple"). That is the retired name's event, not an integrity
                # fault of this record: released once with no attempt counted, dead on the second.
                # Why only on a refusal, not on every claim whose label has no registry row: a never-registered collection and a
                # renamed-away one look the same (the one-row rename leaves no tombstone), and the first registers by label on write,
                # as it always did. Only the engine's refusal of that registration says the label is gone.
                self._superseded_verdict(claim, exc)
            else:
                self._retry_or_dead(claim)
            return
        except httpx.HTTPStatusError as exc:
            # A bare engine 5xx on the persist call: the extraction is good and the
            # engine is unwell. The generic retry predicate accepts only
            # 429/502/503/504, so a 500 was dead-lettered (nexus-5r2sc.3.9). Any
            # other status keeps the old route (raise -> _route_failure -> dead).
            if _is_unknown_collection_id(exc):
                # RDR-229 P4.0 (engine 404 before the claim fence): the collection this claim was written by id for was deleted
                # after the claim. Its documents went with it, so nothing can be written for the task now, and a dead row would
                # sit until an operator requeued it into the same 404: consumed as moot, logged by name.
                _log.warning(
                    "aspect_task_dropped_collection_gone",
                    task_id=claim.task_id, collection=row.collection, collection_id=claim.collection_id,
                    action="acked: the collection was deleted after the claim",
                )
                self._ack(claim)
                return
            if exc.response.status_code < 500:
                raise
            _log.warning(
                "aspect_worker_persist_server_error",
                task_id=claim.task_id, status=exc.response.status_code, attempts=claim.attempts,
            )
            self._retry_or_dead(claim)
            return
        self._superseded.pop(claim.task_id, None)
        self._forget(claim)

    # ── routing ───────────────────────────────────────────────────────────

    def _route_failure(self, claim: HeldClaim, exc: BaseException) -> None:
        """A raised failure: a self fault stands the worker down (release, no
        attempt); a non-retryable one is nacked dead; a retryable one climbs the
        RDR-163 ladder."""
        from nexus import aspect_worker as w  # noqa: PLC0415 — deferred: aspect_worker imports this module lazily

        fault = w._self_fault_reason(exc)
        if fault is not None:
            self.release_held_claims()
            self._abandon.set()
            self._on_self_fault(fault, claim, exc)
            return
        if not w._is_retryable(exc):
            self._nack(claim, dead=True)
            return
        self._retry_or_dead(claim)

    def _retry_or_dead(self, claim: HeldClaim) -> None:
        from nexus import aspect_worker as w  # noqa: PLC0415 — deferred: aspect_worker imports this module lazily

        if claim.attempts >= w._RETRY_MAX_ATTEMPTS:
            _log.warning(
                "aspect_worker_retry_budget_exhausted",
                task_id=claim.task_id, attempts=claim.attempts,
            )
            self._nack(claim, dead=True)
            return
        interval = w._backoff_interval_seconds(claim.attempts)
        if self._nack(claim, retry_after_s=interval):
            _log.info(
                "aspect_worker_retry_scheduled",
                task_id=claim.task_id, attempts=claim.attempts + 1, interval_seconds=interval,
            )

    def _label_has_no_registry_row(self, label: str) -> bool:
        """True when the registry answers that *label* holds no id now; a read that raises is not an answer (False)."""
        try:
            return self._collection_id_for(label) is None
        except Exception:  # noqa: BLE001 — an unanswerable read is not "gone": the conflict stays a counted retry
            _log.debug("aspect_worker_collection_id_failed", collection=label, exc_info=True)
            return False

    def _superseded_verdict(
        self, claim: HeldClaim, exc: BaseException,
    ) -> None:
        """409: the collection name was retired (or freed: ``label_reserved``). The rename rewrote the task body
        to the successor, so the claim is released (no attempt counted) and the
        next claim extracts under the new name. Bounded: a task that answers 409
        a second time in this process (enqueued under a retired name after the
        rewrite) is nacked dead and logged."""
        seen = self._superseded.get(claim.task_id, 0)
        row = claim.row
        assert row is not None
        if seen >= 1:
            _log.error(
                "aspect_worker_superseded_repeat_dead",
                task_id=claim.task_id, collection=row.collection,
                successor=getattr(exc, "successor", None),
                action="second 409 for this task: nack dead",
            )
            self._superseded.pop(claim.task_id, None)
            self._nack(claim, dead=True)
            return
        self._superseded[claim.task_id] = seen + 1
        while len(self._superseded) > SUPERSEDED_MEMORY:
            self._superseded.popitem(last=False)
        _log.warning(
            "aspect_worker_superseded_released",
            task_id=claim.task_id, collection=row.collection,
            successor=getattr(exc, "successor", None),
        )
        self._release(claim)

    def _hand_back(self, claim: HeldClaim) -> None:
        """Release a task this host cannot place (no attempt counted, nothing extracted)."""
        row = claim.row
        assert row is not None
        _log.info(
            "aspect_worker_source_not_on_this_host",
            collection=row.collection, source_path=row.source_path, task_id=claim.task_id,
            action="released, no attempt counted: a worker on the host that holds the file takes it",
        )
        if self._release(claim):
            self._handed_back.add(claim.claim_id)
        else:
            self._handback_failed.append(claim)

    def _gone_verdict(self, claim: HeldClaim) -> None:
        """The catalog answered and has no such document (nexus-1o3ft). The tuple
        queue checks nothing at enqueue, and
        the enqueue hook can fire (and wake a worker, ~11 ms) before the catalog row
        commits. So the FIRST claim (``attempts == 0``) is a short retryable nack on
        the ladder's first interval, never a drop; a document still gone on a later
        claim is acked as dropped. A lookup that could not answer never reaches here
        (it is not a gone verdict)."""
        from nexus import aspect_worker as w  # noqa: PLC0415 — deferred: aspect_worker imports this module lazily

        row = claim.row
        assert row is not None
        if claim.attempts == 0:
            interval = w._backoff_interval_seconds(0)
            _log.info(
                "aspect_task_doc_not_visible_yet",
                doc_id=row.doc_id, collection=row.collection, source_path=row.source_path,
                task_id=claim.task_id, retry_after_s=interval,
            )
            self._nack(claim, retry_after_s=interval)
            return
        _log.info(
            "aspect_task_dropped_missing_doc",
            doc_id=row.doc_id, collection=row.collection,
            source_path=row.source_path, task_id=claim.task_id,
        )
        self._ack(claim)

    def _sensitive_verdict(self, claim: HeldClaim) -> bool:
        """True when the claim was given its verdict here: acked (the document is sensitive) or
        retried (the catalog could not say). False when the document is clear to extract."""
        from nexus.doc_sensitivity import SensitivityUnknown  # noqa: PLC0415 — deferred: keeps this module's import light

        row = claim.row
        assert row is not None
        try:
            sensitive = bool(self._document_sensitive(row.doc_id))
        except SensitivityUnknown as exc:
            _log.warning(
                "aspect_task_sensitivity_unknown",
                tumbler=row.doc_id, surface="aspect_worker_drain", collection=row.collection,
                task_id=claim.task_id, error=exc.detail,
            )
            self._retry_or_dead(claim)
            return True
        if not sensitive:
            return False
        _log.info(
            "aspect_worker_skipped_sensitive",
            tumbler=row.doc_id, surface="aspect_worker_drain", collection=row.collection,
            source_path=row.source_path, task_id=claim.task_id,
        )
        self._ack(claim)
        return True

    def _gone_now(self, doc_id: str) -> bool:
        try:
            return bool(self._document_gone(doc_id))
        except Exception:  # noqa: BLE001 — unanswerable is not gone
            return False

    # ── the four claim operations ────────────────────────────────────────

    def _forget(self, claim: HeldClaim) -> None:
        with self._held_lock:
            self._held.pop(claim.claim_id, None)

    def _finish(self, claim: HeldClaim, op: str, fn: Callable[[Any], Any]) -> bool:
        """Run one claim-ending call. A lapsed claim is logged and forgotten; any
        other failure leaves the claim held, so its slot's next call re-serves it
        and the worker finishes it as its own."""
        try:
            self._call(fn)
        except _lapse_errors():
            _log.info(
                "aspect_worker_claim_lapsed_at_" + op,
                task_id=claim.task_id, claimant=claim.claimant,
            )
            self._forget(claim)
            return False
        except Exception:  # noqa: BLE001 — leave the claim held; the slot's next call re-serves it
            _log.warning(
                "aspect_worker_" + op + "_failed", task_id=claim.task_id,
                claimant=claim.claimant, exc_info=True,
            )
            return False
        self._forget(claim)
        return True

    def _ack(self, claim: HeldClaim) -> bool:
        done = self._finish(claim, "ack", lambda t: t.ack(claim.claim_id, claim.claimant))
        if done:
            self._superseded.pop(claim.task_id, None)  # terminal: no later 409 is a repeat
        return done

    def _nack(
        self, claim: HeldClaim, *, retry_after_s: int | None = None, dead: bool = False,
    ) -> bool:
        done = self._finish(
            claim, "nack",
            lambda t: t.nack(claim.claim_id, claim.claimant, retry_after_s=retry_after_s, dead=dead),
        )
        if done and dead:
            self._superseded.pop(claim.task_id, None)
        return done

    def _release(self, claim: HeldClaim) -> bool:
        return self._finish(claim, "release", lambda t: t.release(claim.claim_id, claim.claimant))

    def _is_held(self, claim: HeldClaim) -> bool:
        with self._held_lock:
            return claim.claim_id in self._held

    def _renew_one(self, claim: HeldClaim) -> Any:
        return self._call(lambda t: t.renew(claim.claim_id, claim.claimant, self._lease_s))

    # ── stand-down and stop ──────────────────────────────────────────────

    def held(self) -> list[HeldClaim]:
        with self._held_lock:
            return list(self._held.values())

    def release_held_claims(self) -> int:
        """Release every claim this process still holds (no attempt counted): a
        self-fault stand-down and the daemon's stop sweep. A claim the engine
        no longer knows (it lapsed, was acked) is not an error. Returns the
        number released."""
        released = 0
        for claim in self.held():
            if self._release(claim):
                released += 1
        if released:
            _log.info("aspect_worker_released_held_claims", count=released)
        return released
