# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-c6t9v.2.22; src/nexus/mcp/thread_identity.py
"""A thread that comes back between the decision to let it go and the detach keeps its cached subscription set.

``_gone`` finds thread A idle and names it. Before ``_detach_subscription_sets`` takes A's set out of the cache, A returns
and changes its cached set. The old release then detached that live set: a read that overlapped before the change was
persisted loaded an empty set of its own, and the next listing returned ``[]`` while T1 held the board topic.

``_came_back`` has three clauses (a call in flight, served again, a lease again), so the repro runs once per way A can
return, each case built so that one clause is the only true one: pin only; served again with no lease to make; a lease
made again for a thread the decision named only for its lease. In memory, with fake leases and a fake T1, both pauses
held by events: no engine, no network, no sleeps."""
from __future__ import annotations

import threading
from collections.abc import Iterator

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


def _start_evicting(monkeypatch: pytest.MonkeyPatch, t1: _T1, *, named_for: str):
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
    evictor = threading.Thread(target=identities.ensure, args=(_thread(evicting),), daemon=True)
    evictor.start()
    assert gap.entered.wait(STEP_S), "the serving thread never let A go"
    return identities, gap, evictor


# case id -> (what the decision named A for, what A does in the gap). The first three each make one clause of
# ``_came_back`` the only true one; the last two are A back with the call finished, and with the call still running.
RETURNS = {
    "pinned-only": ("both", ("pin",)),  # a call in flight and nothing else: no lease made, not served again
    "served-only": ("served", ("ensure",)),  # served again, no call in flight, and no lease was dropped to come back
    "lease-only": ("lease", ("ensure",)),  # a lease made again; the served list was not what named A
    "call-finished": ("both", ("pin", "ensure", "unpin")),  # served and leased again, no call in flight
    "call-running": ("both", ("pin", "ensure")),  # all three clauses true
}


@pytest.mark.parametrize("case", list(RETURNS))
def test_a_thread_back_in_the_gap_before_the_detach_keeps_the_set_it_changed(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    named_for, steps = RETURNS[case]
    t1 = _T1()
    identities, gap, evictor = _start_evicting(monkeypatch, t1, named_for=named_for)
    pinned = 0
    try:
        for step in steps:
            if step == "pin":
                identities.pin(A)
                pinned += 1
            elif step == "unpin":
                identities.unpin(A)
                pinned -= 1
            else:
                identities.ensure(A)
        live = subscriptions.get_or_load(t1, SID_A, store_factory=lambda: None)
        live.subscribe("board/example", templates=[])
        gap.resume()
        evictor.join(STEP_S)
        assert not evictor.is_alive()
        overlapping = subscriptions.get_or_load(t1, SID_A, store_factory=lambda: None)  # a read before the change is persisted
        subscriptions.persist(t1, live)
        listing = subscriptions.get_or_load(t1, SID_A, store_factory=lambda: None).board_topics()
        stored = subscriptions.load(t1, SID_A, store_factory=lambda: None).board_topics()
        assert stored == ["board/example"]
        assert listing == stored, "the listing after a successful persist differs from T1"
        assert overlapping is live, "the old release detached the set A's call was using"
    finally:
        gap.resume()
        for _ in range(pinned):
            identities.unpin(A)


def test_a_thread_still_idle_at_the_detach_loses_its_set(monkeypatch: pytest.MonkeyPatch) -> None:
    t1 = _T1()
    _registry, gap, evictor = _start_evicting(monkeypatch, t1, named_for="both")
    gap.resume()
    evictor.join(STEP_S)
    assert not evictor.is_alive()
    assert SID_A not in subscriptions._CACHE, "an idle thread's set was kept past the cap"  # noqa: SLF001
