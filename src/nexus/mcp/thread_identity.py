# SPDX-License-Identifier: AGPL-3.0-or-later
"""Identity bound from the client's thread (RDR-268 Open Questions 2 and 3, nexus-hxa24).

Codex never hands its thread id to a stdio server: ``CODEX_THREAD_ID`` is a shell-tool variable and is not in the
environment of an MCP child. What Codex does send is ``_meta.threadId`` (and ``_meta.sessionId``) on every ``tools/call``
(``mcp_tool_call.rs`` at rust-v0.177.4). Under ``NX_MCP_HOST=codex`` this module reads it and binds a session identity
from it, on the first call of each thread:

* the session id is derived from the thread id (:func:`thread_session_id`), so the same thread has the same session id
  in every process that serves it;
* the lease for it is *resumable* (:attr:`ProcessSession.resumable`): the first process binds a new ephemeral identity,
  a later process for the same thread takes that identity up again, with its mailbox, once the old process is gone;
  an exit leaves the identity open for it, and a thread let go for the cap while the process runs releases it
  (:meth:`IdentityLease.shutdown` with ``release``), so another process takes it up at once;
* one lease per thread, so a server that several threads share keeps each thread's identity apart: the call's thread is
  carried in a context variable, and the token header and the mailbox listing (:func:`call_identity`) read the identity
  of that thread. Lease notifications are process-wide and move no call's mailbox;
* each thread has its own subscription set: :func:`call_session_id` is the thread's session id, which the subscription
  tools scope their set by. T1 scratch is the *tree's*: :func:`call_scratch` is a T1 store minted for the session id
  of the call's ``_meta.sessionId`` (the root thread's id, which every ``spawn_agent`` descendant carries; for a root
  thread it equals its ``threadId``), which ``mcp_infra.get_t1`` hands a thread call in place of the process's store. A
  spawned child therefore reads and writes the notes of its parent, as an Agent-tool sub-agent does under Claude
  (``docs/agents/t1-sub-agent-contract.md``), and two unrelated conversations never share one. A call that carries no
  ``sessionId`` (the hook-initiated path sends ``threadId`` only) is scoped by its ``threadId``. Codex starts the server with
  no ``NX_SESSION_ID``, so the process itself has no T1 session to fall back to;
* a thread's lease and subscription set are let go, least recently used first, when more than :data:`MAX_THREADS` are held
  (its identity is released, see :data:`MAX_THREADS`);
  never the thread just served, and never one with a call in flight (:meth:`ThreadIdentities.pin`), so a long call
  keeps one identity from its first token lookup to its last;
* a tree's store is let go when more than :data:`MAX_TREES` trees are held (and no call of the tree is in flight), and
  at shutdown. Its flagged rows are written to T2 first (:func:`_drain_store`), so ``scratch_manage flag`` is kept past
  the engine's idle sweep.

A call with no ``_meta.threadId`` (another client) runs under the launcher's lease, when there is one. Nothing here runs
for any other host. The lapse recovery (a sleep past the token's life) is the lease's own
(:meth:`IdentityLease.ensure_live`), asked at every call.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import os
import sys
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from typing import Any

import structlog

from nexus.identity import thread_session
from nexus.mcp import codex_profile, mail_peek

_log = structlog.get_logger(__name__)

_NAMESPACE = thread_session.NAMESPACE
_THREAD_ID = thread_session.THREAD_ID
#: Leases kept at once; the least recently used is shut down and its ephemeral identity RELEASED (RDR-268 Step 8, Sam
#: 2026-12-18): another process that serves the thread takes the same identity up at once, and a thread that comes back to
#: this process takes it up again (one ``started_at`` per session). An engine that will not release it (one before the route,
#: an expired token, no engine) leaves it open and held by this process, whose pid lives, so another process that serves the
#: thread waits, with the held notice, until this process exits. Process exit never releases: it leaves the identity open
#: for the next process (the exit that ends the host session's last server is not told apart from a restart).
MAX_THREADS = 16
#: Bound on the wait of a thread that returns while the release of its own earlier lease is still on the wire: its new lease
#: would otherwise resume the identity a moment before the old one's release frees it. The release is one engine call.
RELEASE_WAIT_S = 12.0
#: T1 stores kept at once, one per thread tree; the least recently used one that no call is using is drained and closed.
MAX_TREES = 16
POLL_S = 1.0
#: Bound on the wait for the drains of a shutdown, which inside the exit path must fit the identity shutdown's own budget
#: (``identity_lease.SHUTDOWN_BUDGET_S``, 5 s, after which the exit goes on without it); each store's flush is bounded
#: again by ``core._TEARDOWN_FLUSH_TIMEOUT_S``. The drains start before the leases are shut down, so this is their time.
SHUTDOWN_DRAIN_S = 4.0

_THREAD: contextvars.ContextVar[str | None] = contextvars.ContextVar("nx_mcp_client_thread", default=None)
#: The tree of the call being served: the root thread's id (``_meta.sessionId``), else the thread's own.
_TREE: contextvars.ContextVar[str | None] = contextvars.ContextVar("nx_mcp_client_tree", default=None)
#: True while a ``tools/call`` that names no client thread is served: its identity is the launcher's or none, never the
#: set's own, which follows whichever thread bound last.
_NO_THREAD_CALL: contextvars.ContextVar[bool] = contextvars.ContextVar("nx_mcp_no_thread_call", default=False)


thread_session_id = thread_session.thread_session_id


def thread_of(params: Any) -> str | None:
    """The valid ``_meta.threadId`` of a ``tools/call`` request's params, else None."""
    meta = params.get("_meta") if isinstance(params, Mapping) else None
    value = meta.get("threadId") if isinstance(meta, Mapping) else None
    return value if isinstance(value, str) and _THREAD_ID.fullmatch(value) else None


def session_of(params: Any) -> str | None:
    """The valid ``_meta.sessionId`` of a ``tools/call`` request's params (the root thread's id), else None."""
    meta = params.get("_meta") if isinstance(params, Mapping) else None
    value = meta.get("sessionId") if isinstance(meta, Mapping) else None
    return value if isinstance(value, str) and _THREAD_ID.fullmatch(value) else None


def tree_of(params: Any) -> str | None:
    """The thread tree a ``tools/call`` belongs to: its ``_meta.sessionId``, else (the hook-initiated path sends no
    ``sessionId``) its ``threadId``; None for a call that names no thread."""
    thread_id = thread_of(params)
    return (session_of(params) or thread_id) if thread_id is not None else None


def current_thread() -> str | None:
    """The thread of the call being served, else None."""
    return _THREAD.get()


def call_identity() -> Any:
    """The identity of the call's own thread for the mailbox listing: its lease's identity, None while that thread has
    none, the launcher's (or none) for a call that names no thread, and :data:`subscriptions.NO_CALL` outside any call
    (the set's own identity then stands)."""
    from nexus.mcp import identity_lease, subscriptions  # noqa: PLC0415 — deferred: the subscription module is not paid at server load

    if _NO_THREAD_CALL.get():
        launcher = identity_lease.current()
        return launcher.identity if launcher is not None and launcher.bound else None
    thread_id, identities = _THREAD.get(), _IDENTITIES
    if thread_id is None or identities is None:
        return subscriptions.NO_CALL
    lease = identities.lease(thread_id)
    return lease.identity if lease is not None and lease.bound else None


def held_by() -> str:
    """Who holds the identity the call's own thread is waiting for (``pid 4101``), else ``""``: the thread's lease found its
    identity held by a running process, binds none in its place, and takes the identity up when that process is gone."""
    thread_id, identities = _THREAD.get(), _IDENTITIES
    lease = identities.lease(thread_id) if thread_id is not None and identities is not None else None
    return lease.held_by_text if lease is not None and not lease.bound else ""


def suspect_current(held: str | None = None) -> None:
    """The engine refused the token of the call being served: tell that call's own process-owned lease, the thread's or, for a
    call that names no thread, the launcher's. *held* is the token the refused call carried. A no-op outside a call and for any other lease."""
    from nexus.mcp import identity_lease  # noqa: PLC0415 — deferred, as in :func:`call_identity`

    thread_id, identities = _THREAD.get(), _IDENTITIES
    lease = (identity_lease.current() if _NO_THREAD_CALL.get()
             else identities.lease(thread_id) if thread_id is not None and identities is not None else None)
    if lease is not None:
        lease.suspect(held)


class ThreadIdentities:
    """One resumable lease per client thread, and one T1 store per thread tree. *build* makes the lease of a thread id
    (None when this process cannot hold one; ``build=None`` holds no leases at all, for a server whose identity binding
    is off); *build_scratch* makes the T1 store of a session id and *drain* writes a store's flagged rows to T2 and
    closes it. A test passes its own."""

    def __init__(self, build: Callable[[str], Any] | None, *, host: str,
                 build_scratch: Callable[[str], Any] | None = None,
                 drain: Callable[[str, Any], None] | None = None) -> None:
        self._build = build
        self._build_scratch = build_scratch or _build_scratch
        self._drain = drain or _drain_store
        self.host = host
        #: True once :func:`install` has wired the identity into the token header and the subscription set.
        self.identity_wired = False
        self._leases: OrderedDict[str, Any] = OrderedDict()
        #: The threads whose subscription set this process holds, least recently used first: a thread has one whether or
        #: not it has a lease (identity binding off, or no lease could be made), so it is dropped on the same terms.
        self._served: OrderedDict[str, None] = OrderedDict()
        #: thread id -> its calls in flight; a thread with one is let go by neither LRU above.
        self._busy: Counter[str] = Counter()
        #: thread id -> the build of its lease in progress, so concurrent first calls of one thread make one lease.
        self._making_lease: dict[str, concurrent.futures.Future] = {}
        #: thread id -> its evicted leases whose release is still on the wire; :meth:`ensure` waits for them before it builds the
        #: thread's next lease. Guarded by the registry lock, which the condition shares.
        self._releasing: Counter[str] = Counter()
        # Prompt hooks on the server's event loop share one in-flight bind per thread.
        self._peek_binds: dict[str, asyncio.Task[None]] = {}
        self._closed = False
        self._lock = threading.Lock()
        self._released = threading.Condition(self._lock)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        #: tree id -> its T1 store, least recently used first; and what each of the lock's users is doing.
        self._scratch: OrderedDict[str, Any] = OrderedDict()
        self._making: dict[str, concurrent.futures.Future] = {}
        self._active: Counter[str] = Counter()
        self._drains: list[threading.Thread] = []
        self._scratch_lock = threading.Lock()

    def lease(self, thread_id: str) -> Any | None:
        with self._lock:
            return self._leases.get(thread_id)

    def ensure(self, thread_id: str) -> Any | None:
        """The lease of *thread_id*, made and bound on first use, and made ready again when its token lapsed. A thread
        let go to keep the cap has its lease shut down and its subscription set dropped; never the thread just served and
        never one with a call in flight (:meth:`pin`). Blocks on the engine, so a caller on the event loop runs it in a
        thread. The lease is made outside the registry lock, which :meth:`pin` and :meth:`unpin` take on the event loop:
        the first caller for a thread reserves the slot and builds, any other caller for it waits for that build."""
        with self._lock:
            if self._closed:
                return None
            self._served[thread_id] = None
            self._served.move_to_end(thread_id)
            lease = self._leases.get(thread_id) if self._build is not None else None
            making = None
            owner = False
            if self._build is not None and lease is None:
                making = self._making_lease.get(thread_id)
                if making is None:
                    making = self._making_lease[thread_id] = concurrent.futures.Future()
                    owner = True
        if owner:
            with self._released:
                self._released.wait_for(lambda: not self._releasing.get(thread_id), timeout=RELEASE_WAIT_S)
            lease = self._make_lease(thread_id, making)
        elif making is not None:
            lease = making.result()
        with self._lock:
            if lease is not None and self._leases.get(thread_id) is lease:
                self._leases.move_to_end(thread_id)
            forgotten, dropped = self._over_threads_locked() if not self._closed else ([], [])
        self._release(forgotten, dropped)
        if lease is None:
            return None
        lease.ensure_live()
        return lease

    async def ensure_for_call(self, thread_id: str, deadline: float | None) -> bool:
        """Wait for the identity, bounded by the read deadline for a mailbox peek. False when the bind was still running
        at the deadline."""
        async def bind() -> None:
            try:
                await asyncio.to_thread(self.ensure, thread_id)
            except Exception as exc:  # noqa: BLE001 — an unavailable identity must not prevent the tool call
                _log.warning("thread_identity_bind_failed", error=f"{type(exc).__name__}: {exc}")

        if deadline is None:
            await bind()
            return True

        task = self._peek_binds.get(thread_id)
        if task is None:
            async def bind_for_peek() -> None:
                try:
                    await bind()
                finally:
                    self._peek_binds.pop(thread_id, None)
                    self.unpin(thread_id)

            # Keep the lease pinned until the bind actually finishes, even if the prompt stops waiting.
            self.pin(thread_id)
            task = self._peek_binds[thread_id] = asyncio.create_task(bind_for_peek())
        done, _ = await asyncio.wait({task}, timeout=max(0.0, deadline - time.monotonic()))
        return task in done

    def _make_lease(self, thread_id: str, making: concurrent.futures.Future) -> Any | None:
        """Build the lease of *thread_id* with no lock held and publish it. A lease finished after :meth:`shutdown` is shut
        down here: nothing holds it any more."""
        assert self._build is not None
        try:
            lease = self._build(thread_id)
        except BaseException as exc:
            with self._lock:
                self._making_lease.pop(thread_id, None)
            making.set_exception(exc)
            raise
        with self._lock:
            self._making_lease.pop(thread_id, None)
            closed = self._closed
            if lease is not None and not closed:
                self._leases[thread_id] = lease
                self._start_thread()
        if closed and lease is not None:
            lease.shutdown(wait_for_claude=False)
            lease = None
        making.set_result(lease)
        return lease

    def pin(self, thread_id: str) -> None:
        """A call of *thread_id* starts: its lease and subscription set are not let go until :meth:`unpin`, so a token
        lookup late in a long call finds the identity the call began with."""
        with self._lock:
            self._busy[thread_id] += 1

    def unpin(self, thread_id: str) -> None:
        """A call of *thread_id* ends; what the cap held back while it ran is let go now. Never blocks: the leases are
        shut down on a thread of their own."""
        with self._lock:
            self._busy[thread_id] -= 1
            if self._busy[thread_id] <= 0:
                del self._busy[thread_id]
            forgotten, dropped = self._over_threads_locked() if not self._closed else ([], [])
        self._release(forgotten, dropped, background=True)

    def _over_threads_locked(self) -> tuple[list[str], list[tuple[str, Any]]]:
        """The subscription sets and leases beyond :data:`MAX_THREADS`, least recently used first. Never the most recently
        used one, and never a thread with a call in flight: it is let go when its last call ends. Only the registry's own
        books are touched here: the subscription cache is reached by :meth:`_release`, with this lock released, because a
        set that is loading holds the cache lock and reaches :meth:`lease` for the token header."""
        forgotten = self._least_used(self._served)
        for thread_id in forgotten:
            del self._served[thread_id]
        dropped = [(t, self._leases.pop(t)) for t in self._least_used(self._leases)]
        for t, _old in dropped:
            self._releasing[t] += 1
        return forgotten, dropped

    def _least_used(self, held: OrderedDict[str, Any]) -> list[str]:
        victims: list[str] = []
        for candidate in list(held)[:-1]:
            if len(held) - len(victims) <= MAX_THREADS:
                break
            if not self._busy.get(candidate):
                victims.append(candidate)
        return victims

    def _release(self, forgotten: list[str], dropped: list[tuple[str, Any]], *, background: bool = False) -> None:
        """Let go of the threads :meth:`_over_threads_locked` named, with no registry lock held. Each cached subscription
        set is taken out of the cache first, so a thread that comes back during the shutdowns loads a set of its own,
        which the teardown at the end never touches. A *background* release (:meth:`unpin`, on the event loop) does all
        of it on a thread of its own: taking the cache lock can wait for a set's T1 round trip."""
        def done(thread_id: str) -> None:
            with self._released:
                self._releasing[thread_id] -= 1
                if self._releasing[thread_id] <= 0:
                    del self._releasing[thread_id]
                self._released.notify_all()

        def run() -> None:
            pending = [t for t, _old in dropped]
            try:
                let_go = list(pending)
                outgoing = self._detach_subscription_sets(self._gone(forgotten, let_go),
                                                          keep=lambda t: self._came_back(t, forgotten, let_go))
                for old_thread, old in dropped:
                    try:
                        # the thread is let go while this process runs: release its identity (RDR-268 Step 8)
                        old.shutdown(wait_for_claude=False, release=True)
                    finally:
                        pending.remove(old_thread)
                        done(old_thread)
                if outgoing:
                    from nexus.mcp import subscriptions  # noqa: PLC0415 — deferred, as in :meth:`_drop_subscription_sets`

                    for session_id, subs in outgoing:
                        subscriptions.reset_cache(session_id, only=subs)
            finally:
                for left in pending:   # a failure before the shutdowns: nobody is left waiting for them
                    done(left)

        if background and (forgotten or dropped):
            threading.Thread(target=run, name="nx-thread-lease-release", daemon=True).start()
        else:
            run()

    # A cheap pre-filter only: it runs before the cache lock is taken, so a thread can still return after it. The deciding
    # check is :meth:`_came_back`, asked under the cache lock.
    def _gone(self, forgotten: list[str], dropped: list[str]) -> list[str]:
        """The threads of both lists that are still let go: one served again since the decision (a record in the served
        list, or a lease, that was not there when it was named) keeps the set its call is using."""
        with self._lock:
            return [t for t in dict.fromkeys(forgotten + dropped)
                    if not (t in forgotten and t in self._served) and not (t in dropped and t in self._leases)]

    def _came_back(self, thread_id: str, forgotten: list[str], dropped: list[str]) -> bool:
        """Whether *thread_id*, named for release, has a call in flight or has been served again since: :meth:`_gone` decided
        earlier, and the thread can return before the detach. The detach asks this with the cache lock held, so it takes
        the registry lock inside the cache lock, the order a loading set already takes them in (never the reverse)."""
        with self._lock:
            return bool(self._busy.get(thread_id)) or (thread_id in forgotten and thread_id in self._served) \
                or (thread_id in dropped and thread_id in self._leases)

    @staticmethod
    def _detach_subscription_sets(thread_ids: list[str], *,
                                  keep: Callable[[str], bool] | None = None) -> list[tuple[str, Any]]:
        """Take each thread's cached subscription set out of the cache and return it with its session id, for
        :meth:`_release` to tear down. Nothing is cached before the subscription module has been used. A thread that
        *keep* says is wanted again, asked under the cache lock, keeps its set."""
        subscriptions = sys.modules.get("nexus.mcp.subscriptions")
        if subscriptions is None:
            return []
        out = []
        for thread_id in dict.fromkeys(thread_ids):
            session_id = thread_session_id(thread_id)
            held = None if keep is None else (lambda t=thread_id: keep(t))
            if (subs := subscriptions.detach_cached(session_id, keep=held)) is not None:
                out.append((session_id, subs))
        return out

    @staticmethod
    def _drop_subscription_sets(thread_ids: list[str]) -> None:
        """Drop each thread's cached subscription set and the identity listener it registered, once per thread."""
        if not thread_ids:
            return
        from nexus.mcp import subscriptions  # noqa: PLC0415 — deferred: the subscription module is not paid at server load

        for thread_id in dict.fromkeys(thread_ids):
            subscriptions.reset_cache(thread_session_id(thread_id))

    # ── T1: one store per thread tree ────────────────────────────────────────────────────────────────────────────────

    def scratch(self, tree_id: str) -> Any:
        """The T1 store of *tree_id*'s session, made on first use: one mint per tree however many calls arrive together,
        and a slow mint stalls no other tree. A store that cannot be made raises for every call waiting on it and is tried
        again on the next; nothing is cached. After :meth:`shutdown` nothing is made, and a store whose mint was still
        running at shutdown is drained, not kept."""
        with self._scratch_lock:
            if self._closed:
                raise RuntimeError("thread scratch is unavailable: the server is shutting down")
            store = self._scratch.get(tree_id)
            if store is not None:
                self._scratch.move_to_end(tree_id)
                return store
            making = self._making.get(tree_id)
            owner = making is None
            if owner:
                making = self._making[tree_id] = concurrent.futures.Future()
        if not owner:
            return making.result()
        try:
            store = self._build_scratch(thread_session_id(tree_id))
        except BaseException as exc:
            with self._scratch_lock:
                self._making.pop(tree_id, None)
            making.set_exception(exc)
            raise
        with self._scratch_lock:
            self._making.pop(tree_id, None)
            closed = self._closed
            if not closed:
                self._scratch[tree_id] = store
                over = self._over_cap_locked()
        if closed:  # the server shut down while this store was being made: nobody will drain it later
            error = RuntimeError("thread scratch is unavailable: the server is shutting down")
            making.set_exception(error)
            self._let_go([(tree_id, store)])
            raise error
        making.set_result(store)
        self._let_go(over)
        return store

    def enter(self, tree_id: str) -> None:
        """A call of *tree_id* starts: its store is not let go while the call runs."""
        with self._scratch_lock:
            self._active[tree_id] += 1

    def leave(self, tree_id: str) -> None:
        """A call of *tree_id* ends; a store that was over the cap and kept for it is let go now."""
        with self._scratch_lock:
            self._active[tree_id] -= 1
            if self._active[tree_id] <= 0:
                del self._active[tree_id]
            over = self._over_cap_locked()
        self._let_go(over)

    def _over_cap_locked(self) -> list[tuple[str, Any]]:
        """The stores beyond :data:`MAX_TREES`, least recently used first. Never the most recently used one, and never one
        a call is using: a tree over the cap while its calls run is let go when the last of them ends."""
        out: list[tuple[str, Any]] = []
        while len(self._scratch) > MAX_TREES:
            victim = next((t for t in list(self._scratch)[:-1] if not self._active.get(t)), None)
            if victim is None:
                break
            out.append((victim, self._scratch.pop(victim)))
        return out

    def _let_go(self, items: list[tuple[str, Any]]) -> None:
        """Drain and close *items* (tree id, store), each on its own thread so none delays a call. :meth:`wait_drains`
        waits for them."""
        for tree_id, store in items:
            worker = threading.Thread(target=self._drain_one, args=(thread_session_id(tree_id), store),
                                      name="nx-thread-scratch-drain", daemon=True)
            with self._scratch_lock:
                self._drains = [d for d in self._drains if d.is_alive()]
                self._drains.append(worker)
            worker.start()

    def _drain_one(self, session_id: str, store: Any) -> None:
        try:
            self._drain(session_id, store)
        except Exception as exc:  # noqa: BLE001 — a drain never fails the call or the shutdown that let the store go
            _log.warning("thread_scratch_drain_failed", session_id=session_id, error=f"{type(exc).__name__}: {exc}")
            close = getattr(store, "close", None)
            if callable(close):
                close()

    def wait_drains(self, timeout: float = 10.0) -> None:
        """Wait for the drains in flight, up to *timeout* seconds in all."""
        deadline = time.monotonic() + timeout
        with self._scratch_lock:
            workers = list(self._drains)
        for worker in workers:
            worker.join(max(0.0, deadline - time.monotonic()))

    def record(self) -> Any | None:
        """The token-file record of the call's thread; None when the call has no thread or that thread has no live
        identity (never another thread's)."""
        thread_id = _THREAD.get()
        lease = self.lease(thread_id) if thread_id else None
        return lease.process_record() if lease is not None else None

    def _start_thread(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="nx-thread-identity-leases", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(POLL_S):
            with self._lock:
                leases = list(self._leases.values())
            for lease in leases:
                if lease.due():
                    lease.tick()

    def shutdown(self) -> None:
        """Let every lease go and drain every store, bounded: the server is exiting. The drains start first and are waited
        for last, so the leases' own shutdowns (each may wait on its tick lock) do not use up the drains' time."""
        self._stop.set()
        with self._lock:
            self._closed = True
            held, self._leases = list(self._leases.items()), OrderedDict()
            served, self._served = list(self._served), OrderedDict()
        with self._scratch_lock:
            stores, self._scratch = list(self._scratch.items()), OrderedDict()
        self._let_go(stores)
        for _thread_id, lease in held:
            lease.shutdown(wait_for_claude=False)
        self._drop_subscription_sets(served + [thread_id for thread_id, _lease in held])
        self.wait_drains(SHUTDOWN_DRAIN_S)


_IDENTITIES: ThreadIdentities | None = None


def call_session_id() -> str | None:
    """The session id of the call's own thread, which its subscription set is scoped by; None for a call that names no
    thread, outside a call, and when thread identities are not installed (any host but Codex)."""
    thread_id = _THREAD.get()
    return None if thread_id is None or _IDENTITIES is None else thread_session_id(thread_id)


def call_tree_session_id() -> str | None:
    """The session id of the call's thread tree (the root thread's, for a spawned child), which T1 scratch and the
    tier-write telemetry are scoped by; None where :func:`call_session_id` is."""
    tree_id = _TREE.get()
    return None if tree_id is None or _IDENTITIES is None else thread_session_id(tree_id)


def call_scratch() -> Any | None:
    """The T1 store of the call's own thread tree (``mcp_infra.get_t1``'s per-call provider); None when the call has no
    thread, so the process's store stands. Raises when the tree's store cannot be made."""
    identities, tree_id = _IDENTITIES, _TREE.get()
    if tree_id is None or identities is None:
        return None
    return identities.scratch(tree_id)


_SCRATCH_MINT_CONTEXT = "Codex thread session token mint"


def _mint_scratch_token(session_id: str) -> str:
    from nexus.db.t1 import mint_t1_session_token  # noqa: PLC0415 — deferred: server start cost

    token = mint_t1_session_token(session_id, context=_SCRATCH_MINT_CONTEXT).get("session_token")
    if not token:
        raise RuntimeError(f"T1 {_SCRATCH_MINT_CONTEXT} returned no session token for session {session_id!r}")
    return str(token)


def _build_scratch(session_id: str) -> Any:
    """A T1 store bound to a thread's session: its own minted token, re-minted when the engine refuses it (a token that
    expired, or one another process serving the same thread minted over). It never writes the process's T1 environment:
    the session is the thread's, not the process's."""
    from nexus.db.http_scratch_store import HttpScratchStore  # noqa: PLC0415 — deferred: server start cost

    store = HttpScratchStore(session_id=session_id, _session_token=_mint_scratch_token(session_id),
                             export_adopted_token=False)
    store.session_recovery = lambda sid, _dead: _mint_scratch_token(sid)
    return store


def _drain_store(session_id: str, store: Any) -> None:
    """Write the flagged rows of *store* (session *session_id*) to T2, then close it: the same bounded drain the server's
    own exit makes for the session it owns (``core._flush_flagged_t1_entries``), over the store the thread tree already
    holds. Never raises."""
    try:
        from nexus.mcp import core  # noqa: PLC0415 — deferred: server start cost

        core._flush_flagged_t1_entries(session_id, op="t1_thread_flush", open_store=lambda: store)  # noqa: SLF001
    except Exception as exc:  # noqa: BLE001 — a drain never fails the shutdown or the call that let the store go
        _log.warning("thread_scratch_drain_failed", session_id=session_id, error=f"{type(exc).__name__}: {exc}")
    finally:
        close = getattr(store, "close", None)
        if callable(close):
            close()


def dispatch(fallback: Callable[[], Any] | None) -> Callable[[], Any] | None:
    """The token header's record provider: the call's thread when thread identities are installed and the call has one,
    else *fallback* (the launcher's lease). With none installed, *fallback* itself."""
    identities = _IDENTITIES
    if identities is None:
        return fallback

    def provider() -> Any | None:
        if _THREAD.get() is not None:
            return identities.record()
        return fallback() if fallback is not None else None

    return provider


def _build_lease(host: str) -> Callable[[str], Any]:
    def build(thread_id: str) -> Any | None:
        from importlib.metadata import PackageNotFoundError, version as _dist_version  # noqa: PLC0415

        from nexus import config as _nx_config  # noqa: PLC0415
        from nexus.identity.bind_client import IdentityClient  # noqa: PLC0415
        from nexus.mcp import identity_lease  # noqa: PLC0415

        session = identity_lease.process_session(host, thread_session_id(thread_id), name=f"{host}-{thread_id[:8]}",
                                                 resumable=True)
        if session is None:
            return None
        return identity_lease.IdentityLease(
            client_factory=IdentityClient.from_config, config_dir=_nx_config.nexus_config_dir(), process_session=session,
            client_version=identity_lease._conexus_version(PackageNotFoundError, _dist_version),  # noqa: SLF001
            close_client=True, notify_scope=thread_session_id(thread_id))

    return build


async def _bound_call(identities: ThreadIdentities, ctx: Any, call_next: Callable[[Any], Any]) -> Any:
    """A ``tools/call`` under the identity of its thread and the T1 scope of its tree."""
    thread_id = thread_of(ctx.params)
    if thread_id is None:
        from nexus.mcp import identity_lease  # noqa: PLC0415

        launcher = identity_lease.current()
        if launcher is not None:
            await asyncio.to_thread(launcher.ensure_live)
        flag = _NO_THREAD_CALL.set(True)
        try:
            return await call_next(ctx)
        finally:
            _NO_THREAD_CALL.reset(flag)
    tree_id = tree_of(ctx.params) or thread_id
    budget = mail_peek.read_budget() if ctx.params.get("name") == "mailbox_peek" else nullcontext()
    identities.pin(thread_id)  # before the lease is made: nothing can let the thread go between its bind and its call
    try:
        with budget as deadline:
            skipping = deadline is not None and mail_peek.breaker_open()
            if skipping:
                deadline = time.monotonic()  # the peek will not ask the engine: start or join the bind, do not wait on it
            if not await identities.ensure_for_call(thread_id, deadline) and not skipping:
                mail_peek.bind_timed_out()
            token, tree_token = _THREAD.set(thread_id), _TREE.set(tree_id)
            identities.enter(tree_id)
            try:
                return await call_next(ctx)
            finally:
                identities.leave(tree_id)
                _TREE.reset(tree_token)
                _THREAD.reset(token)
    finally:
        identities.unpin(thread_id)


def install(server: Any, *, host: str, build: Callable[[str], Any] | None = None,
            build_scratch: Callable[[str], Any] | None = None, drain: Callable[[str, Any], None] | None = None,
            identity: bool = True) -> ThreadIdentities:
    """Bind the identity and the T1 scope of each client thread for *server*'s tool calls: one middleware entry, the token
    header's record provider and ``mcp_infra``'s T1 provider. Returns the registry (a test keeps it to read the
    leases). *build* makes a thread's lease, *build_scratch* a session's T1 store and *drain* lets a store go; a test passes
    its own. With ``identity=False`` (identity binding is switched off) no lease is made and no identity is wired, and
    the T1 scope and the thread's subscription session are installed all the same."""
    global _IDENTITIES
    from nexus import mcp_infra  # noqa: PLC0415 — deferred: server start cost

    identities = ThreadIdentities((build or _build_lease(host)) if identity else None, host=host,
                                  build_scratch=build_scratch, drain=drain)
    _IDENTITIES = identities
    mcp_infra.set_t1_call_provider(call_scratch)

    async def _thread_identity(ctx: Any, call_next: Any) -> Any:
        if ctx.method != "tools/call":
            return await call_next(ctx)
        return await _bound_call(identities, ctx, call_next)

    _thread_identity._nx_thread_identity = True  # type: ignore[attr-defined]
    server.middleware.append(_thread_identity)
    if not identity:
        return identities
    from nexus.identity import token_header  # noqa: PLC0415 — deferred: server start cost
    from nexus.mcp import identity_lease  # noqa: PLC0415

    launcher = identity_lease.current()
    token_header.set_lease_owner(True, process_record=dispatch(launcher.process_record if launcher else None))
    from nexus.mcp import subscriptions  # noqa: PLC0415

    subscriptions.set_call_identity(call_identity)
    identities.identity_wired = True
    return identities


def install_if_codex(server: Any) -> ThreadIdentities | None:
    """:func:`install` for the Codex host (``NX_MCP_HOST=codex``); None otherwise. The identity is bound per thread unless
    it is switched off (``NX_IDENTITY_LEASE=0``, ``NX_IDENTITY_BIND=0``, a delegated child's ``NX_IDENTITY_TOKEN``); the
    T1 scope is installed either way, since Codex gives the server no session of its own."""
    if not codex_profile.is_codex_host():
        return None
    identity = not (os.environ.get("NX_IDENTITY_LEASE", "1") == "0" or (os.environ.get("NX_IDENTITY_BIND") or "").strip() == "0"
                    or os.environ.get("NX_IDENTITY_TOKEN", "").strip())
    try:
        return install(server, host=codex_profile.CODEX_HOST, identity=identity)
    except Exception as exc:  # noqa: BLE001 — identity is additive; the server starts without it
        _log.warning("thread_identity_install_failed", error=f"{type(exc).__name__}: {exc}")
        return None


def shutdown() -> None:
    """Let every thread lease go (their identities stay open for a resume), drain and close every T1 store, and drop the
    providers. Idempotent."""
    global _IDENTITIES
    identities, _IDENTITIES = _IDENTITIES, None
    if identities is None:
        return
    from nexus import mcp_infra  # noqa: PLC0415

    mcp_infra.set_t1_call_provider(None)
    identities.shutdown()
    if identities.identity_wired:
        from nexus.identity import token_header  # noqa: PLC0415
        from nexus.mcp import subscriptions  # noqa: PLC0415

        subscriptions.set_call_identity(None)

        token_header.set_lease_owner(False)
