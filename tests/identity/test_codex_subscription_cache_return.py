# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-c6t9v.2.22; src/nexus/mcp/thread_identity.py
"""A thread that comes back between the decision to let it go and the detach keeps its cached subscription set.

``_gone`` finds thread A idle and names it. Before ``_detach_subscription_sets`` takes A's set out of the cache, A returns,
is pinned and served, and changes its cached set. The old release then detached that live set: a read that overlapped before
the change was persisted loaded an empty set of its own, and the next listing returned ``[]`` while T1 held the board topic.
In memory, with fake leases and a fake T1, both pauses held by events: no engine, no network, no sleeps."""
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

    def shutdown(self, wait_for_claude: bool = True) -> None:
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


def _warm_and_start_evicting(monkeypatch: pytest.MonkeyPatch, t1: _T1):
    """A and 15 others are warm; the 17th thread is served on a thread of its own and stops at the gap, with A named."""
    identities = thread_identity.ThreadIdentities(_Lease, host="codex", build_scratch=FakeScratch, drain=lambda s, st: None)
    for n in range(SLOTS):
        subscriptions.get_or_load(t1, thread_identity.thread_session_id(_thread(n)), store_factory=lambda: None)
        identities.ensure(_thread(n))
    gap = _Gap(monkeypatch)
    evictor = threading.Thread(target=identities.ensure, args=(_thread(SLOTS),), daemon=True)
    evictor.start()
    assert gap.entered.wait(STEP_S), "the 17th thread never let A go"
    return identities, gap, evictor


def test_a_thread_back_in_the_gap_before_the_detach_keeps_the_set_it_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    t1 = _T1()
    identities, gap, evictor = _warm_and_start_evicting(monkeypatch, t1)
    identities.pin(A)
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
    identities.unpin(A)


def test_a_thread_still_idle_at_the_detach_loses_its_set(monkeypatch: pytest.MonkeyPatch) -> None:
    t1 = _T1()
    _identities, gap, evictor = _warm_and_start_evicting(monkeypatch, t1)
    gap.resume()
    evictor.join(STEP_S)
    assert not evictor.is_alive()
    assert SID_A not in subscriptions._CACHE, "an idle thread's set was kept past the cap"  # noqa: SLF001
