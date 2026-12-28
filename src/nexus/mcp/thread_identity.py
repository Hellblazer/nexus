# SPDX-License-Identifier: AGPL-3.0-or-later
"""Identity bound from the client's thread (RDR-268 Open Questions 2 and 3, nexus-hxa24).

Codex never hands its thread id to a stdio server: ``CODEX_THREAD_ID`` is a shell-tool variable and is not in the
environment of an MCP child. What Codex does send is ``_meta.threadId`` (and ``_meta.sessionId``) on every ``tools/call``
(``mcp_tool_call.rs`` at rust-v0.177.4). Under ``NX_MCP_HOST=codex`` this module reads it and binds a session identity
from it, on the first nexus tool call of each thread. ``mailbox_peek``, which the prompt hook calls before every prompt,
is a look and not such a call (nexus-fban1): it takes up the identity the thread already has, live, and creates none
(:func:`identity_lease.resume_only`), so a thread that only takes prompts has no identity and no mailbox. The binding:

* the session id is derived from the thread id (:func:`thread_session_id`), so the same thread has the same session id
  in every process that serves it;
* the lease for it is *resumable* (:attr:`ProcessSession.resumable`): the first process binds a new ephemeral identity,
  a later process for the same thread takes that identity up again, with its mailbox, once the old process is gone;
  an exit leaves the identity open for it, and a thread let go for the cap while the process runs releases it
  (:class:`_Release`, on a worker of its own), so another process takes it up at once. Retention removes an identity
  nothing has taken up for 30 days, with its mail; the thread then gets a new one (nexus-fban1);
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
  (its identity is released, see :data:`MAX_THREADS`); leases that hold no identity are counted apart and push out none
  that does; never the thread just served, and never one with a call in flight (:meth:`ThreadIdentities.pin`), so a long call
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
from nexus.mcp import codex_profile, identity_lease, mail_peek

_log = structlog.get_logger(__name__)

_NAMESPACE = thread_session.NAMESPACE
_THREAD_ID = thread_session.THREAD_ID
#: Leases that hold an identity kept at once, and as many again that hold none (a thread only looked at, nexus-fban1); the
#: least recently used of each is let go. A let-go lease's ephemeral identity is RELEASED (RDR-268 Step 8, Sam 2026-12-18),
#: so another process that serves the thread takes the same identity up at once, and a thread that comes back to this process
#: takes it up again (one ``started_at`` per session), both for 30 days: retention then removes it, mail included
#: (nexus-fban1). The release runs on a worker of its own, never on the thread that
#: serves a call (:class:`_Release`): the evicted lease keeps renewing until the release is settled, an attempt that cannot
#: reach the engine, meets a 5xx, 408 or 429, or lacks a live token is tried again with back-off (:data:`RELEASE_RETRY_S`), and an answer
#: that no retry can change (an engine before the route, a promoted seat, another holder) leaves the identity open and held by
#: this process, whose pid lives, so another process that serves the thread waits, with the held notice, until it exits. A
#: process exit never releases: it stops the workers and leaves the identity open for the next process.
MAX_THREADS = 16
#: Seconds a failed release attempt waits before the next one: each in turn, the last repeated. Under the lease's renewals
#: (the worker ticks the lease between attempts) at every step.
RELEASE_RETRY_S: tuple[float, ...] = (1.0, 2.0, 5.0, 15.0, 30.0)
#: Bound on the wait of a thread that returns while its lease's release is in progress: it cancels the release and waits for
#: the worker to settle, so its new lease never resumes an identity a late release is about to free. Longer than a send in flight
#: (``identity_lease.RELEASE_SEND_TIMEOUT_S`` a phase, four phases at most) plus the lease's own close.
RELEASE_WAIT_S = 30.0
#: Bound on the wait of :meth:`ThreadIdentities.shutdown` for the release workers it has stopped (the exit path has a budget).
RELEASE_STOP_S = 2.0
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


def _call_lease() -> Any | None:
    """The lease of the call being served: the thread's, or for a call that names no thread the launcher's; None outside a call."""
    from nexus.mcp import identity_lease  # noqa: PLC0415 — deferred, as in :func:`call_identity`

    thread_id, identities = _THREAD.get(), _IDENTITIES
    return (identity_lease.current() if _NO_THREAD_CALL.get()
            else identities.lease(thread_id) if thread_id is not None and identities is not None else None)


def no_identity() -> bool:
    """Whether the call's own thread has no identity to look at: its lease asked, found none to take up, and made none
    because only a look had asked (:func:`identity_lease.resume_only`)."""
    return bool(getattr(_call_lease(), "nothing_to_take_up", False))


def suspect_current(held: str | None = None) -> None:
    """The engine refused the token of the call being served: tell that call's own process-owned lease, the thread's or, for a
    call that names no thread, the launcher's. *held* is the token the refused call carried. A no-op outside a call and for any other lease."""
    lease = _call_lease()
    if lease is not None:
        lease.suspect(held)


class _Release:
    """An evicted lease on its way out (RDR-268 Step 8, Sam 2026-12-18), driven by a worker thread of its own so no call
    waits on the engine. The lease keeps renewing until the release is settled, so its token stays live and the identity
    stays held while the release is tried:

    * an attempt (:meth:`IdentityLease.release_identity`) that frees the identity settles it; one the engine refuses for
      good (an engine before the route, a promoted seat, another holder) leaves the identity open and held by this
      process, and settles it;
    * an attempt that may succeed later (an engine that cannot be reached, a 5xx, 408, 429, a token a refresh cures) is tried again
      after :data:`RELEASE_RETRY_S`, the lease ticking in between, until one of those ends it, or :meth:`cancel`;
    * :meth:`cancel` (the thread came back, or the process is leaving) stops further attempts: one on the wire finishes,
      the others never start. The caller :meth:`wait_settled`, so the lease it builds next never meets a late release.

    Every end shuts the lease down without ending its identity (it is resumable): the identity is released, or stays open
    for the next process or the returning thread."""

    def __init__(self, thread_id: str, lease: Any, on_settled: Callable[["_Release"], None]) -> None:
        self.thread_id = thread_id
        self.lease = lease
        self.outcome: str | None = None
        self._on_settled = on_settled
        self._cv = threading.Condition()
        self._cancelled = False
        self._finishing = False
        self._settled = False
        # A lease on its way out never makes an identity, one removed included: neither this worker's ticks nor a registry
        # heartbeat that listed the lease before it was evicted.
        if retire := getattr(lease, "retire", None):
            retire()

    def start(self) -> bool:
        """Start the worker. A worker that cannot start settles the release at once (the lease is shut down, the books
        cleared) and answers False: nothing is left waiting for it."""
        worker = threading.Thread(target=self._run, name="nx-thread-lease-release-attempts", daemon=True)
        try:
            worker.start()
        except Exception as exc:  # noqa: BLE001 — RuntimeError (no thread to be had) or anything a patched start raises
            _log.warning("thread_lease_release_not_started", thread_id=self.thread_id, error=f"{type(exc).__name__}: {exc}")
            self.abandon()
            return False
        return True

    def cancel(self) -> None:
        with self._cv:
            self._cancelled = True
            self._cv.notify_all()

    def abandon(self) -> None:
        """Settle with no attempt: cancel and close the lease on the calling thread (a release whose worker is not there)."""
        self.cancel()
        self._finish()

    def wait_settled(self, timeout: float) -> bool:
        with self._cv:
            return self._cv.wait_for(lambda: self._settled, timeout=timeout)

    def _run(self) -> None:
        attempts = 0
        try:
            while True:
                with self._cv:
                    if self._cancelled:
                        self.outcome = "cancelled"
                        return
                try:
                    outcome = self.lease.release_identity()
                except Exception as exc:  # noqa: BLE001 — never raises by contract; an unforeseen failure is not retried for ever
                    _log.warning("thread_lease_release_failed", thread_id=self.thread_id, error=f"{type(exc).__name__}: {exc}")
                    outcome = identity_lease.REFUSED
                with self._cv:
                    if outcome != identity_lease.RETRY:
                        self.outcome = outcome
                        return
                    if self._cancelled:
                        self.outcome = "cancelled"
                        return
                delay = RELEASE_RETRY_S[min(attempts, len(RELEASE_RETRY_S) - 1)]
                attempts += 1
                self._renew()          # a lapsed token is started again here, so the next attempt has a live one
                self._wait(delay)
        finally:
            self._finish()

    def _renew(self) -> None:
        with self._cv:
            if self._cancelled:
                return
        self.lease.tick()

    def _wait(self, delay: float) -> None:
        """Wait *delay* seconds, ticking the lease whenever its heartbeat is due; ends early on :meth:`cancel`."""
        end = time.monotonic() + delay
        while True:
            with self._cv:
                left = end - time.monotonic()
                if self._cancelled or left <= 0:
                    return
                self._cv.wait(min(left, POLL_S))
            if self.lease.due():
                self._renew()

    def _finish(self) -> None:
        with self._cv:
            if self._finishing:
                return
            self._finishing = True
        try:
            self.lease.shutdown(wait_for_claude=False)
        except Exception as exc:  # noqa: BLE001 — a shutdown never fails the books
            _log.warning("thread_lease_release_close_failed", thread_id=self.thread_id, error=f"{type(exc).__name__}: {exc}")
        finally:
            with self._cv:
                self._settled = True
                self._cv.notify_all()
            self._on_settled(self)


def rebind_current(held: str | None) -> str | None:
    """Start the call's own process-owned lease again now, after the engine refused *held* (the lease was told with
    :func:`suspect_current`): the work the next call's ``ensure_live`` would do, done for the call that met the refusal. The new
    token when the lease now holds one other than *held* for the SAME identity, else None (it did not change: the retry window,
    a start the engine refused, a lease that is not process-owned; or the start bound a new identity, whose mailbox is empty
    and not the one the caller's cursor belongs to). Blocks on the engine, so a caller bounds it. A no-op outside a call."""
    lease = _call_lease()
    if lease is None:
        return None
    identity = getattr(lease, "identity", None)
    lease.ensure_live()
    token = getattr(lease, "token", None)
    same = identity is not None and getattr(lease, "identity", None) == identity
    return token if token and token != held and same and getattr(lease, "bound", False) else None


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
        #: thread id -> its evicted leases whose release is not settled yet; :meth:`ensure` cancels them and waits for them
        #: before it builds the thread's next lease. Guarded by the registry lock.
        self._releases: dict[str, list[_Release]] = {}
        # Prompt hooks on the server's event loop share one in-flight bind per thread.
        self._peek_binds: dict[str, asyncio.Task[None]] = {}
        self._closed = False
        self._lock = threading.Lock()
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
        """The lease of *thread_id*, made on first use and made ready for the work at hand: bound, or recovered when its
        token lapsed; under :func:`identity_lease.resume_only` it takes up the thread's identity and creates none. A thread
        let go to keep the cap (:meth:`_over_threads_locked`) has its lease shut down and its subscription set dropped;
        never the thread just served and never one with a call in flight (:meth:`pin`). Blocks on the engine, so a caller
        on the event loop runs it in a thread. The lease is made outside the registry lock, which :meth:`pin` and
        :meth:`unpin` take on the event loop: the first caller for a thread reserves the slot and builds, any other caller
        for it waits for that build."""
        with self._lock:
            if self._closed:
                return None
            # a look loads no subscription set, so a thread only ever looked at takes none of the set slots
            if thread_id in self._served or not identity_lease.looking():
                self._served[thread_id] = None
                self._served.move_to_end(thread_id)
            lease = self._leases.get(thread_id) if self._build is not None else None
            making = None
            owner = False
            returning: list[_Release] = []
            if self._build is not None and lease is None:
                making = self._making_lease.get(thread_id)
                if making is None:
                    making = self._making_lease[thread_id] = concurrent.futures.Future()
                    owner = True
                    returning = list(self._releases.get(thread_id, ()))
        if owner:
            self._take_back(thread_id, returning)
            lease = self._make_lease(thread_id, making)
        elif making is not None:
            lease = making.result()
        with self._lock:
            if lease is not None and self._leases.get(thread_id) is lease:
                self._leases.move_to_end(thread_id)
        if lease is not None:
            lease.ensure_live()
        # after the bind: a thread takes an identity slot by holding an identity
        with self._lock:
            forgotten, dropped = self._over_threads_locked(thread_id) if not self._closed else ([], [])
        self._release(forgotten, dropped)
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

    def _take_back(self, thread_id: str, releases: list[_Release]) -> None:
        """The thread came back: cancel the releases of its evicted leases and wait for them to settle, so the lease built
        next resumes an identity no late release will free under it. A release on the wire finishes first (its send is
        bounded well inside :data:`RELEASE_WAIT_S`); if it landed the new lease resumes the unheld identity, and if it
        did not, the identity is still held by this process and the new lease takes it back."""
        for release in releases:
            release.cancel()
        for release in releases:
            if not release.wait_settled(RELEASE_WAIT_S):
                _log.warning("thread_lease_release_wait_timed_out", thread_id=thread_id, wait_s=RELEASE_WAIT_S)

    def wait_releases(self, timeout: float = 10.0) -> bool:
        """Wait, up to *timeout* seconds in all, until no evicted lease has a release left to settle; False when one has."""
        deadline = time.monotonic() + timeout
        with self._lock:
            pending = [r for rs in self._releases.values() for r in rs]
        return all(r.wait_settled(max(0.0, deadline - time.monotonic())) for r in pending)

    def _release_settled(self, release: _Release) -> None:
        with self._lock:
            if (books := self._releases.get(release.thread_id)) is not None and release in books:
                books.remove(release)
                if not books:
                    del self._releases[release.thread_id]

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

    def _over_threads_locked(self, serving: str | None = None) -> tuple[list[str], list[tuple[str, _Release]]]:
        """The subscription sets and leases beyond :data:`MAX_THREADS`, least recently used first. Leases that hold an
        identity and leases that hold none (a thread only looked at, a bind that has not succeeded) are counted apart, so
        the second kind never pushes out the first. Never the most recently used one or *serving*, and never a thread with
        a call in flight: it is let go when its last call ends. Only the registry's own books are touched here: the
        subscription cache is reached by :meth:`_release`, with this lock released, because a set that is loading holds the
        cache lock and reaches :meth:`lease` for the token header."""
        forgotten = self._least_used(list(self._served), (serving, next(reversed(self._served), None)))
        for thread_id in forgotten:
            del self._served[thread_id]
        holding = [t for t, lease in self._leases.items() if getattr(lease, "identity", None) is not None]
        held = set(holding)
        empty = [t for t in self._leases if t not in held]
        keep = (serving, next(reversed(self._leases), None))
        victims = self._least_used(holding, keep) + self._least_used(empty, keep)
        dropped = [(t, _Release(t, self._leases.pop(t), self._release_settled)) for t in victims]
        for t, release in dropped:
            self._releases.setdefault(t, []).append(release)
        return forgotten, dropped

    def _least_used(self, held: list[str], keep: tuple[str | None, ...]) -> list[str]:
        victims: list[str] = []
        for candidate in held:
            if len(held) - len(victims) <= MAX_THREADS:
                break
            if candidate not in keep and not self._busy.get(candidate):
                victims.append(candidate)
        return victims

    def _release(self, forgotten: list[str], dropped: list[tuple[str, _Release]], *, background: bool = False) -> None:
        """Let go of the threads :meth:`_over_threads_locked` named, with no registry lock held. Each cached subscription
        set is taken out of the cache first, so a thread that comes back during the shutdowns loads a set of its own,
        which the teardown at the end never touches. A *background* release (:meth:`unpin`, on the event loop) does all
        of it on a thread of its own: taking the cache lock can wait for a set's T1 round trip."""
        def run() -> None:
            started: set[int] = set()
            try:
                let_go = [t for t, _release in dropped]
                outgoing = self._detach_subscription_sets(self._gone(forgotten, let_go),
                                                          keep=lambda t: self._came_back(t, forgotten, let_go))
                for _thread_id, release in dropped:
                    started.add(id(release))
                    release.start()      # the lease is released on a worker of its own (RDR-268 Step 8)
                if outgoing:
                    from nexus.mcp import subscriptions  # noqa: PLC0415 — deferred, as in :meth:`_drop_subscription_sets`

                    for session_id, subs in outgoing:
                        subscriptions.reset_cache(session_id, only=subs)
            finally:
                for _thread_id, release in dropped:   # a failure before a worker was started: nobody is left waiting for it
                    if id(release) not in started:
                        release.abandon()

        if background and (forgotten or dropped):
            try:
                threading.Thread(target=run, name="nx-thread-lease-release", daemon=True).start()
            except Exception as exc:  # noqa: BLE001 — no thread to be had: do it here, as the foreground path does
                _log.warning("thread_lease_release_not_started", error=f"{type(exc).__name__}: {exc}")
                run()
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
            leaving = [r for rs in self._releases.values() for r in rs]
        for release in leaving:   # a process exit never releases: the identity stays open for the next process
            release.cancel()
        with self._scratch_lock:
            stores, self._scratch = list(self._scratch.items()), OrderedDict()
        self._let_go(stores)
        for _thread_id, lease in held:
            lease.shutdown(wait_for_claude=False)
        for release in leaving:
            release.wait_settled(RELEASE_STOP_S)
        self._drop_subscription_sets(served + [thread_id for thread_id, _lease in held])
        self.wait_drains(SHUTDOWN_DRAIN_S)


_IDENTITIES: ThreadIdentities | None = None


def call_session_id() -> str | None:
    """The session id of the call's own thread, which its subscription set is scoped by; None for a call that names no
    thread, outside a call, and when thread identities are not installed (any host but Codex)."""
    thread_id = _THREAD.get()
    return None if thread_id is None or _IDENTITIES is None else thread_session_id(thread_id)


def identity_promote(name: str) -> str:
    """Give this Codex thread's temporary identity a permanent seat name, keeping its mailbox. Use only at the user's
    explicit request. Choose a unique name of up to 64 letters, digits, dots, underscores or hyphens starting with
    a letter or digit. Identity IDs are reserved.
    """
    from contextlib import closing  # noqa: PLC0415

    from mcp.server.mcpserver.exceptions import ToolError  # noqa: PLC0415

    from nexus.identity import token_contract  # noqa: PLC0415
    from nexus.identity.bind_client import IdentityApiError, IdentityClient  # noqa: PLC0415

    # The pinned lease is the only source of authority. No launcher, token file, tree root or caller-supplied target.
    sid = call_session_id()
    record = _IDENTITIES.record() if sid and _IDENTITIES is not None else None
    if not sid or record is None or record.session_id != sid or not token_contract.usable(record.token, record.expires_at):
        raise ToolError("This Codex thread has no live Nexus binding. Check tuple_subscriptions.")
    try:
        with closing(IdentityClient.from_config()) as client:
            # Check the index even on a local engine whose tenant credential alone would authorize promotion.
            indexed = client.session(sid)
            if (indexed.get("identity") != record.identity or indexed.get("state") != "live"
                    or indexed.get("generation") != record.generation or indexed.get("current_generation") != record.generation):
                raise ToolError("This thread's binding changed. Check tuple_subscriptions before trying again.")
            if indexed.get("kind") != "ephemeral":
                raise ToolError("Only a temporary identity can be promoted.")
            # The index retains older sessions even when the same process changed session without a generation bump.
            current = client.show(record.identity)
            holder = current.get("holder") or {}
            if (current.get("state") != "live" or current.get("generation") != record.generation
                    or any(holder.get(key) != getattr(record, key) for key in ("host", "pid", "started_at", "session_id"))
                    or not token_contract.usable(record.token, record.expires_at)):
                raise ToolError("This thread no longer holds the binding. Check tuple_subscriptions.")
            view = client.promote_thread(record, name)
    except ToolError:
        raise
    except IdentityApiError as exc:
        if exc.status == 404:
            raise ToolError("Nexus could not find the guarded promotion route or identity. Check the engine version.") from None
        reason = {"name_taken": "That seat name is taken.", "reserved_name": "Identity IDs are reserved.",
                  "bad_name": "Invalid seat name.", "not_ephemeral": "Only a temporary identity can be promoted."}
        raise ToolError(reason.get(exc.code, "Nexus refused promotion. Check this thread's binding.")) from None
    except Exception:  # noqa: BLE001 — never serialize a credential provider's exception to the caller
        raise ToolError("Nexus could not confirm promotion. Check the identity before retrying.") from None
    if view.get("id") != record.identity or view.get("kind") != "seat" or view.get("name") != name:
        raise ToolError("The engine did not confirm the requested seat.")
    note = " The board title was already taken and stayed unchanged." if view.get("board_retitle") == "title_taken" else ""
    return f"{record.identity} is now the seat {name}. Mailbox: mailbox/{record.identity}.{note}"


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
    if isinstance(ctx.params, Mapping) and ctx.params.get("name") == "identity_promote":
        # The SDK otherwise silently drops unknown keys. Reject an attempted target override before any binding.
        args = ctx.params.get("arguments")
        if not isinstance(args, Mapping) or set(args) != {"name"}:
            from mcp.types import CallToolResult, TextContent  # noqa: PLC0415

            error = TextContent(type="text", text="identity_promote accepts only the seat name.")
            return CallToolResult(content=[error], is_error=True)
    thread_id = thread_of(ctx.params)
    if thread_id is None:
        launcher = identity_lease.current()
        if launcher is not None:
            await asyncio.to_thread(launcher.ensure_live)
        flag = _NO_THREAD_CALL.set(True)
        try:
            return await call_next(ctx)
        finally:
            _NO_THREAD_CALL.reset(flag)
    tree_id = tree_of(ctx.params) or thread_id
    look = ctx.params.get("name") == "mailbox_peek"
    budget = mail_peek.read_budget() if look else nullcontext()
    # The whole look, the bind and a rebind from the read included: none of it may create an identity (nexus-fban1).
    asking = identity_lease.resume_only() if look else nullcontext()
    identities.pin(thread_id)  # before the lease is made: nothing can let the thread go between its bind and its call
    try:
        with asking, budget as deadline:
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
    token_header.set_lease_owner(True, process_record=dispatch(launcher.process_record if launcher else None),
                                 on_refused=suspect_current)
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
