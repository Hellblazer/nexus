# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The aspect worker's drain protocol (RDR-108 Phase 1 S1, nexus-he24).

``drain_worker`` stops the singleton ``AspectExtractionWorker`` from claiming and waits until the
``aspects`` tuple queue is empty, so a PK migration or a CLI drain can run with no task in flight.
It lives apart from ``aspect_worker`` so that module stays under its size cap. ``aspect_worker``
re-exports ``drain_worker`` and ``DrainTimeoutError``, so ``from nexus.aspect_worker import
drain_worker`` keeps working.

This module reads the singleton through ``nexus.aspect_worker.get_worker`` at call time, an import
inside ``drain_worker``: ``aspect_worker`` imports this module at load, so a top-level import back
would be a cycle. ``_DRAIN_JOIN_S`` and ``_log`` are this module's own globals, read where they are
used, so a test patches them here (``nexus.aspect_drain_protocol``), not on ``aspect_worker``.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

if TYPE_CHECKING:
    from nexus.aspect_worker import AspectExtractionWorker

_log = structlog.get_logger(__name__)

# ── Drain protocol exceptions ───────────────────────────────────────────────


class DrainTimeoutError(RuntimeError):
    """Raised by ``drain_worker`` when the queue still has actionable work
    after the configured timeout.

    Actionable work is an ``aspects`` task that is available or claimed (dead
    tasks are terminal). ``stuck_count`` is their number. The operator must
    triage: inspect ``aspects`` for claimed tasks, kill any hung workers, and
    re-run the drain after the queue is clear.
    """

    def __init__(
        self,
        stuck_count: int,
        timeout: float,
        detail: str | None = None,
    ) -> None:
        self.stuck_count = stuck_count
        self.timeout = timeout
        self.detail = detail
        msg = (
            f"Drain timeout after {timeout:.1f}s: "
            f"{stuck_count} actionable task(s) remain in the 'aspects' tuple "
            "queue (available or claimed). "
            "Triage stuck workers before draining again."
        )
        if detail:
            msg = f"{msg} {detail}"
        super().__init__(msg)


#: Seconds ``drain_worker`` joins the worker thread before it looks for a live park to wait out.
_DRAIN_JOIN_S: float = 2.0


def drain_worker(
    queue_path: Path | str,
    *,
    timeout: float = 120.0,
    poll_interval: float = 0.1,
    _locks_dir: Path | None = None,
) -> None:
    """Stop the singleton worker and wait until the queue is fully drained.

    The queue is drained when the ``aspects`` tuple queue has
    ``available + claimed == 0``. A backoff-delayed task counts as available,
    so the test is conservative. Dead tasks are terminal and do not block a PK
    migration. On an engine with no ``aspects`` template the queue reads as
    empty.

    Protocol (RDR-108 Phase 1 S1, nexus-he24; PG's claim safety owns
    cross-process correctness, so no lock-file pre-check):

      1. Set the stop signal on the singleton worker (if one exists) so
         it claims no new tasks.  In-flight processing continues.
      2. Poll the census at ``poll_interval`` (default 100 ms) until no task is
         live, or ``timeout`` elapses.
      3. On success: join the worker thread as ``stop()`` does (it has already
         exited or will exit after the claim visit in flight).  If the thread
         does not exit within 2 seconds and is not parked in a claim request, log a
         warning (S-5) and continue — the thread is a daemon and will die with the
         process.  A parked thread cannot be cancelled without losing a claim
         (RDR-235), so the join waits the park out: up to ``park_timeout_s`` + 5 s
         (30 s by default) more, on an idle worker.  That wait is not counted
         against ``timeout``.  A thread still alive after the park wait gets the
         same warning and stays on the worker's record.
      4. On timeout: raise ``DrainTimeoutError`` so the operator is alerted
         to inspect claimed tasks.

    Args:
        queue_path: Legacy path parameter, retained for signature stability.
            The queue is engine-side and the census poll goes over HTTP; no
            local connection is opened from this path.
        timeout: Seconds to wait for the queue to drain.  Default 120s.
            RDR-089 P1.3 measured ~26.5s median extraction time with a
            tail to 90s for the scholarly-paper-v1 extractor.  120s
            (approximately 4x median) provides adequate margin while
            still surfacing genuinely stuck workers within two minutes.
            Callers that know their workload is lighter may pass a smaller
            value.  It bounds the census poll only: the worker-thread join
            that follows (2 s, plus the park wait of up to ``park_timeout_s`` + 5 s
            for a parked thread) is outside it, and a thread that outlives the join
            is warned about, not raised.
        poll_interval: Seconds between census checks (default 0.1).
        _locks_dir: Retained-and-ignored for signature stability.

    Raises:
        DrainTimeoutError: ``aspects`` still has available/claimed tasks after
            ``timeout`` seconds.

    Note:
        If no worker has been started in this process (``get_worker()``
        returns None), the function simply checks the census once and
        returns — there is no thread to stop and no in-flight work to wait
        for.
    """
    # Validation only: drain builds its store directly (bypassing
    # T2Database's validation seam), so a stranded
    # NX_STORAGE_BACKEND[_ASPECT_QUEUE]=sqlite export hard-errors here
    # rather than being silently ignored on the drain path.
    from nexus.db.storage_mode import storage_backend_for  # noqa: PLC0415 — deferred to avoid circular import (db.storage_mode)

    storage_backend_for("aspect_queue")
    from nexus.aspect_worker import get_worker  # noqa: PLC0415 — deferred: aspect_worker imports this module at load
    worker = get_worker()
    if worker is not None:
        worker.stop_claiming()

    queue_path = Path(queue_path)
    deadline = time.monotonic() + timeout

    from nexus.db.t2.http_aspect_queue import aspects_census  # noqa: PLC0415 — deferred (optional service dep)
    from nexus.db.t2.http_tuple_store import HttpTupleStore  # noqa: PLC0415 — deferred (optional service dep)
    from nexus.aspect_worker_tuples import OtherHostTasks  # noqa: PLC0415 — deferred: this module imports aspect_worker_tuples lazily
    tuples: HttpTupleStore | None = None
    other_host = OtherHostTasks()

    def _tuple_live() -> int:
        """Tasks that still need a worker: available + claimed on ``aspects``
        (0 on an engine with no such template). Dead tasks do not count. A read
        that fails raises: an unreadable side is never read as drained."""
        census = aspects_census(tuples)
        if census is None:
            return 0
        # Tasks whose file is on another host stay available until that host's worker takes them.
        return census.available + census.claimed - other_host.not_awaited(tuples, census.available)

    def _drained() -> bool:
        return _tuple_live() == 0

    def _join_worker_thread(w: AspectExtractionWorker) -> None:
        """Join the worker thread the way ``stop()`` does; log a warning if it still does not exit.

        S-5 (nexus-1091): the original join was silent on timeout.  A stuck
        thread after stop_claiming() is unexpected and warrants an operator-
        visible warning so the hang is not silently ignored. A thread parked in
        its claim request is not stuck: the join waits the park out (``park_timeout_s``
        plus 5 s at most), so an idle worker drains without the warning and a
        ``start()`` right after is not refused. A thread that outlives the join stays
        on the worker's record, so a later ``start()`` refuses beside it (nexus-22out).
        """
        for thread in w._stop_and_join(_DRAIN_JOIN_S):
            _log.warning(
                "drain_worker_thread_join_timeout",
                thread_id=thread.ident,
                timeout=_DRAIN_JOIN_S,
            )

    try:
        tuples = HttpTupleStore()
        # Short-circuit: if already drained, return immediately.
        if _drained():
            if worker is not None and worker.is_running():
                _join_worker_thread(worker)
            return

        while time.monotonic() < deadline:
            time.sleep(poll_interval)
            if _drained():
                # Join the worker thread: it has stopped claiming and will
                # exit after its current iteration completes.
                if worker is not None:
                    _join_worker_thread(worker)
                return

        # Timeout: count the live tasks for the error message.
        census = aspects_census(tuples)
        tasks_live = (
            0 if census is None
            else census.available + census.claimed - other_host.not_awaited(tuples, census.available)
        )
        detail = None
        if tasks_live:
            # A lapsed claim is still counted as claimed; the next claim
            # releases it.
            detail = (
                f"Tuple queue 'aspects': {census.available} available, "
                f"{census.claimed} claimed ({census.lapsed} of them lapsed). "
                "A running aspect worker claims the available tasks and "
                "releases the lapsed ones; ensure one is up ('nx daemon "
                "aspect-worker start', or it spawns on the next aspect "
                "enqueue), then retry the drain."
            )
            if other_host.count:
                detail += (
                    f" Of the available tasks, {min(other_host.count, census.available)} name a file on "
                    "another host and are not counted: only a worker there serves them."
                )
        raise DrainTimeoutError(stuck_count=tasks_live, timeout=timeout, detail=detail)
    finally:
        if tuples is not None:
            tuples.close()
