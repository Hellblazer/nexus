# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-c6t9v.2.22; src/nexus/mcp/thread_identity.py
"""A thread that comes back between the decision to let it go and the detach keeps its cached subscription set.

``_gone`` finds thread A idle and names it. Before ``_detach_subscription_sets`` takes A's set out of the cache, A returns
and changes its cached set. The old release then detached that live set: a read that overlapped before the change was
persisted loaded an empty set of its own, and the next listing returned ``[]`` while T1 held the board topic.

A pin and a served-only return can protect an edit before detach. A replacement lease must wait for the old
release to settle, so we resume eviction as that wait begins. A pinned caller retains its set and an unpinned
lease-only return can reload persisted state. No engine, network or sleeps."""
from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest

from nexus.mcp import subscriptions, thread_identity
from tests.identity.codex_machine import FakeScratch

SLOTS = 16
STEP_S = 5


class _Lease:
    bound = True

    def __init__(self, thread_id: str) -> None:
        self.identity = f"i-{thread_id}"

    def ensure_live(self) -> None:
        pass

    def due(self) -> bool:
        return False

    def tick(self) -> None:
        pass

    def release_identity(self) -> str:
        return thread_identity.identity_lease.RELEASED

    def shutdown(self, wait_for_claude: bool = True, release: bool = False) -> None:
        pass


class _T1:
    """The part of a T1 store the subscription cache reads and writes."""

    def __init__(self) -> None:
        self.entries: list[dict] = []

    def list_entries(self) -> list[dict]:
        return list(self.entries)

    def put(self, content: str, tags: str) -> None:
        self.entries.append({"id": str(len(self.entries)), "content": content, "tags": tags})

    def delete(self, entry_id: str) -> None:
        self.entries = [e for e in self.entries if e["id"] != entry_id]


def _thread(n: int) -> str:
    return f"019e0000-{n:04x}-7000-8000-{n:012x}"


A = _thread(0)
SID_A = thread_identity.thread_session_id(A)


@pytest.fixture(autouse=True)
def clean_cache() -> Iterator[None]:
    subscriptions.reset_cache()
    yield
    subscriptions.reset_cache()


class _Gap:
    """The pre-detach gap: the first release to reach ``_detach_subscription_sets`` stops there until :meth:`resume`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.entered, self._go = threading.Event(), threading.Event()
        self._armed = threading.Lock()
        real = thread_identity.ThreadIdentities._detach_subscription_sets  # noqa: SLF001

        def paused(thread_ids, *args, **kwargs):
            if self._armed.acquire(blocking=False):
                self.entered.set()
                assert self._go.wait(STEP_S), "the pre-detach gap was never resumed"
            return real(thread_ids, *args, **kwargs)

        monkeypatch.setattr(thread_identity.ThreadIdentities, "_detach_subscription_sets", staticmethod(paused))

    def resume(self) -> None:
        self._go.set()


def _identities(no_lease: frozenset[str] = frozenset()) -> thread_identity.ThreadIdentities:
    """A registry whose leases are fakes, except for the threads in *no_lease*, whose lease cannot be made."""
    return thread_identity.ThreadIdentities(lambda t: None if t in no_lease else _Lease(t), host="codex",
                                            build_scratch=FakeScratch, drain=lambda s, st: None)


def _load(t1: _T1, n: int) -> subscriptions.SubscriptionSet:
    return subscriptions.get_or_load(t1, thread_identity.thread_session_id(_thread(n)), store_factory=lambda: None)


@pytest.fixture
def pool() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(max_workers=2) as executor:
        yield executor


def _start_evicting(pool: ThreadPoolExecutor, monkeypatch: pytest.MonkeyPatch, t1: _T1, *, named_for: str):
    """A thread of its own serves a new thread and stops at the pre-detach gap, with A's set cached and A named.

    *named_for* is what the decision named A for: ``"both"`` (A is the least recently used in both lists), ``"served"``
    (A has no lease to drop, so only the served list forgets it), ``"lease"`` (A was forgotten from the served list
    earlier and kept its lease, so only the lease list drops it)."""
    if named_for == "both":
        identities = _identities()
        for n in range(SLOTS):
            _load(t1, n)
            identities.ensure(_thread(n))
        evicting = SLOTS
    elif named_for == "served":
        identities = _identities(frozenset({A}))
        for n in range(SLOTS):
            _load(t1, n)
            identities.ensure(_thread(n))
        evicting = SLOTS
    else:
        # A holds the only lease below the cap while 15 threads with no lease fill the served list: the next thread
        # served forgets A and A keeps its lease. 14 more leased threads then bring the leases to the cap, and the one
        # after them drops A from the leases while the served list loses another thread.
        identities = _identities(frozenset(_thread(n) for n in range(1, SLOTS)))
        for n in range(SLOTS + 1):
            identities.ensure(_thread(n))
        assert identities.lease(A) is not None, "A was dropped with the leases under the cap"
        for n in range(SLOTS + 1, 2 * SLOTS - 1):
            identities.ensure(_thread(n))
        _load(t1, 0)
        evicting = 2 * SLOTS - 1
    gap = _Gap(monkeypatch)
    evictor = pool.submit(identities.ensure, _thread(evicting))
    assert gap.entered.wait(STEP_S), "the serving thread never let A go"
    return identities, gap, evictor


def _check_edit(t1: _T1, live: subscriptions.SubscriptionSet) -> None:
    overlapping = _load(t1, 0)  # another read before the change is persisted
    subscriptions.persist(t1, live)
    stored = subscriptions.load(t1, SID_A, store_factory=lambda: None).board_topics()
    assert "board/example" in stored
    assert _load(t1, 0).board_topics() == stored, "the listing after a successful persist differs from T1"
    assert overlapping is live, "the old release detached the set A's call was using"


@pytest.mark.parametrize("case", ["pinned-only", "served-only"])
def test_a_thread_back_in_the_gap_before_the_detach_keeps_the_set_it_changed(
    pool: ThreadPoolExecutor, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    t1 = _T1()
    pinned = case == "pinned-only"
    ids, gap, evictor = _start_evicting(pool, monkeypatch, t1, named_for="both" if pinned else "served")
    try:
        if pinned:
            ids.pin(A)
        else:
            ids.ensure(A)
        live = _load(t1, 0)
        live.subscribe("board/example", templates=[])
        gap.resume()
        evictor.result(STEP_S)
        _check_edit(t1, live)
    finally:
        gap.resume()
        if pinned:
            ids.unpin(A)
    assert ids.wait_releases()


@pytest.mark.parametrize("case", ["lease-only", "call-finished", "call-running"])
def test_a_return_waiting_for_release_preserves_subscriptions(
    pool: ThreadPoolExecutor, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    t1 = _T1()
    pinned = case != "lease-only"
    ids, gap, evictor = _start_evicting(pool, monkeypatch, t1, named_for="both" if pinned else "lease")
    waiting = threading.Event()
    original = thread_identity._Release.wait_settled  # noqa: SLF001

    def observe_wait(release, timeout):
        if release.thread_id == A:
            waiting.set()
        settled = original(release, timeout)
        assert settled
        return settled

    monkeypatch.setattr(thread_identity._Release, "wait_settled", observe_wait)  # noqa: SLF001
    old = _load(t1, 0)
    old.subscribe("board/persisted", templates=[])
    subscriptions.persist(t1, old)
    if pinned:
        ids.pin(A)
    try:
        returning = pool.submit(ids.ensure, A)
        try:
            assert waiting.wait(STEP_S), "return did not reach the outstanding lease release"
            assert not returning.done() and not evictor.done()
        finally:
            gap.resume()
        evictor.result(STEP_S)
        assert returning.result(STEP_S) is not None
        if case == "call-finished":
            ids.unpin(A)
            pinned = False
        live = _load(t1, 0)
        assert (live is old) == (case != "lease-only")
        assert live.board_topics() == ["board/persisted"]
        live.subscribe("board/example", templates=[])
        _check_edit(t1, live)
        assert set(live.board_topics()) == {"board/example", "board/persisted"}
    finally:
        if pinned:
            ids.unpin(A)
    assert ids.wait_releases()


def test_a_thread_still_idle_at_the_detach_loses_its_set(pool: ThreadPoolExecutor, monkeypatch: pytest.MonkeyPatch) -> None:
    t1 = _T1()
    ids, gap, evictor = _start_evicting(pool, monkeypatch, t1, named_for="both")
    gap.resume()
    evictor.result(STEP_S)
    assert ids.wait_releases()
    assert SID_A not in subscriptions._CACHE, "an idle thread's set was kept past the cap"  # noqa: SLF001
