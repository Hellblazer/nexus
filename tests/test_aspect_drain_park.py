# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``drain_worker`` waits out a worker's parked claim (drain-join-park).

An idle worker sits in slot 0's parked ``in`` (``park_timeout_s``, 25 s by default), a request
that cannot be cancelled without losing a claim (RDR-235). Draining one used to join the thread
for 2 s, log ``drain_worker_thread_join_timeout`` and leave the thread on record, so ``start()``
refused until the park ended. The drain's join is now ``stop()``'s: it waits the park out.

Nothing here reaches an engine: the claim calls go to :class:`_ParkingStore`, and the order of
events is set by its events and the thread's own exit, not by a clock. Bounds are hang guards.
"""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

import nexus.aspect_worker as worker_mod
import nexus.aspect_drain_protocol as drain_mod
import nexus.aspect_worker_tuples as wt
from nexus.aspect_worker import AspectExtractionWorker, drain_worker
from tests.test_aspect_drain_protocol import _wire_sides

#: Outer bound on every wait below. A hang guard, not a latency claim.
_HANG_GUARD_S: float = 60.0


class _ParkingStore:
    """The slice of ``HttpTupleStore`` a claim visit calls. The first ``in_`` is a park that
    ends when the test sets ``release``; once ``restarted`` an ``in_`` parks until ``done``."""

    def __init__(self) -> None:
        self.parked = threading.Event()
        self.release = threading.Event()
        self.restarted = False
        self.parked_again = threading.Event()
        self.done = threading.Event()

    def inp(self, subspace: str, keys_pattern: dict[str, str], *, claimant: str, lease_s: int):  # noqa: ANN201
        return None

    def in_(  # noqa: ANN201
        self, subspace: str, keys_pattern: dict[str, str], *, claimant: str, lease_s: int, timeout_s: int = 0,
    ):
        if self.restarted:
            self.parked_again.set()
            self.done.wait(_HANG_GUARD_S)
        else:
            self.parked.set()
            self.release.wait(_HANG_GUARD_S)
        return None

    def release_claim(self) -> None:  # pragma: no cover - the visits above never hold a claim
        raise AssertionError("no claim was taken")


class _Log:
    """Stands in for the module's structlog logger and keeps every event name."""

    def __init__(self) -> None:
        self.events: list[str] = []

    def warning(self, event: str, **_kw) -> None:  # noqa: ANN003
        self.events.append(event)

    def __getattr__(self, _name: str):  # noqa: ANN204
        return lambda *_a, **_kw: None


def test_an_idle_worker_drains_without_a_join_timeout_and_restarts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """A worker parked in its claim request when the drain begins: the drain waits the park out,
    logs no ``drain_worker_thread_join_timeout``, leaves nothing on record, and a ``start()`` right
    after it gives a running worker that claims (it parks again on the engine)."""
    _wire_sides(monkeypatch)  # an empty ``aspects`` census: the drain goes straight to the join
    store = _ParkingStore()
    monkeypatch.setattr(AspectExtractionWorker, "_tuples_call", staticmethod(lambda fn: fn(store)))
    monkeypatch.setattr(wt, "placed_on_another_host", lambda *_a: False)
    log = _Log()
    monkeypatch.setattr(drain_mod, "_log", log)
    monkeypatch.setattr(drain_mod, "_DRAIN_JOIN_S", 0.05)  # the first, bounded join lapses at once
    worker = AspectExtractionWorker(poll_interval=0.05, batch_size=2, tuple_options={"park_timeout_s": 1})
    worker._tuple_side._collection_id_for = lambda _label: None  # no registry read
    monkeypatch.setattr(worker_mod, "_worker", worker)

    try:
        worker.start()
        assert store.parked.wait(_HANG_GUARD_S), "the idle worker must reach its park"
        thread = worker._thread
        assert thread is not None
        real_join = thread.join
        joins: list[tuple[float | None, bool]] = []  # (timeout, side parked at the call)

        def join(timeout: float | None = None) -> None:
            joins.append((timeout, worker._tuple_side.parked))
            # Only the park-length join, which production starts after it has read ``parked``
            # on a thread still alive, ends the park: the drain is provably waiting on it.
            if len(joins) == 2:
                store.release.set()
            real_join(timeout)

        thread.join = join  # type: ignore[method-assign]

        drain_worker(tmp_path / "unused.db", timeout=5.0, poll_interval=0.02)

        assert joins == [(0.05, True), (1 + 5.0, True)], f"a bounded join, then the park-length join: {joins}"
        assert not thread.is_alive(), "the drain returns once the worker thread has exited"
        assert "drain_worker_thread_join_timeout" not in log.events, log.events
        assert worker._stopping == [], "nothing is left on record, so start() is not refused"

        store.restarted = True
        worker.start()
        assert worker.is_running(), "start() right after the drain gives a running worker"
        assert not worker.is_claiming_stopped()
        assert store.parked_again.wait(_HANG_GUARD_S), "the restarted worker claims (parks on the engine)"
    finally:
        store.release.set()
        store.done.set()
        worker.stop(timeout=_HANG_GUARD_S)
