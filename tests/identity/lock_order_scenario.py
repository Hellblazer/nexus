# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scenario of ``test_codex_registry_lock_order``, run in a process of its own: when the lock order is wrong two
threads in it never finish, and they would hold the subscription cache lock for the rest of a test session.

Thread A is a call loading a subscription set: it holds the cache lock while T1 answers, then reads the token header,
which asks the registry for the call's lease. Thread B serves another thread under ``MAX_THREADS=1``, which lets the
idle thread go and takes that thread's set out of the cache. Exit 0 and a ``DONE`` line when both finish."""
from __future__ import annotations

import sys
import threading
import time

from nexus.identity import token_header
from nexus.mcp import subscriptions, thread_identity


class _Lease:
    bound = True
    identity = "i1"

    def ensure_live(self) -> None:
        pass

    def shutdown(self, wait_for_claude: bool = True, release: bool = False) -> None:
        pass

    def process_record(self) -> None:
        return None


class _T1:
    def __init__(self, gate: threading.Event | None = None, started: threading.Event | None = None) -> None:
        self.gate, self.started = gate, started

    def list_entries(self) -> list[dict]:
        if self.started is not None:
            self.started.set()
        if self.gate is not None:
            self.gate.wait(10)
        return []


def main() -> int:
    thread_identity.MAX_THREADS = 1
    identities = thread_identity.ThreadIdentities(lambda t: _Lease(), host="codex", build_scratch=lambda s: None,
                                                  drain=lambda s, st: None)
    thread_identity._IDENTITIES = identities  # noqa: SLF001
    token_header.set_lease_owner(True, process_record=thread_identity.dispatch(None))
    subscriptions.get_or_load(_T1(), thread_identity.thread_session_id("idle"), store_factory=lambda: None)
    identities.pin("idle")
    identities.ensure("idle")
    identities.unpin("idle")

    gate, loading, detaching = threading.Event(), threading.Event(), threading.Event()
    real_detach = subscriptions.detach_cached

    def detach(session_id: str, **kwargs):
        detaching.set()
        return real_detach(session_id, **kwargs)

    subscriptions.detach_cached = detach

    def call() -> None:
        thread_identity._THREAD.set("busy")  # noqa: SLF001
        subscriptions.get_or_load(_T1(gate, loading), "session-busy", store_factory=lambda: None)

    def serve() -> None:
        identities.pin("busy")
        identities.ensure("busy")  # "idle" is the least recently used: it is let go and its set detached
        identities.unpin("busy")

    a = threading.Thread(target=call, daemon=True)
    a.start()
    assert loading.wait(5), "the call never reached T1"
    b = threading.Thread(target=serve, daemon=True)
    b.start()
    assert detaching.wait(5), "the eviction never reached the cache"
    time.sleep(0.3)  # B is now past its decision and waiting on whatever it needs next
    gate.set()
    a.join(8)
    b.join(8)
    if a.is_alive() or b.is_alive():
        sys.stdout.write(f"DEADLOCK call_alive={a.is_alive()} serve_alive={b.is_alive()}\n")
        return 1
    sys.stdout.write("DONE\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
