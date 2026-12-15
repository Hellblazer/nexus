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
  an exit leaves the identity open for it;
* one lease per thread, so a server that several threads share keeps each thread's identity apart: the call's thread is
  carried in a context variable, and the token header and the mailbox listing (:func:`call_identity`) read the identity
  of that thread. Lease notifications are process-wide and move no call's mailbox;
* each thread has its own session scope: :func:`call_session_id` is the thread's session id, which the subscription
  tools scope their set by, and :func:`call_scratch` is a T1 store minted for that session id, which
  ``mcp_infra.get_t1`` hands a thread call in place of the process's store. Codex starts the server with no
  ``NX_SESSION_ID``, so the process itself has no T1 session to fall back to, and one thread must never read another's.

A call with no ``_meta.threadId`` (another client) runs under the launcher's lease, when there is one. Nothing here runs
for any other host. The lapse recovery (a sleep past the token's life) is the lease's own
(:meth:`IdentityLease.ensure_live`), asked at every call.
"""
from __future__ import annotations

import asyncio
import contextvars
import os
import re
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from typing import Any

import structlog

from nexus.mcp import codex_profile

_log = structlog.get_logger(__name__)

#: Fixed, so that a thread id maps to one session id across processes and releases.
_NAMESPACE = uuid.UUID("5d0f3f0a-6c1e-5b53-9a61-0c0de7a1c0de")
_THREAD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{5,127}")
#: Leases kept at once; the least recently used is shut down. Its identity stays open for a later resume by another
#: process; a thread that comes back to this process after it was let go binds a new identity, since this process
#: still holds the old one.
MAX_THREADS = 16
POLL_S = 1.0

_THREAD: contextvars.ContextVar[str | None] = contextvars.ContextVar("nx_mcp_client_thread", default=None)
#: True while a ``tools/call`` that names no client thread is served: its identity is the launcher's or none, never the
#: set's own, which follows whichever thread bound last.
_NO_THREAD_CALL: contextvars.ContextVar[bool] = contextvars.ContextVar("nx_mcp_no_thread_call", default=False)


def thread_session_id(thread_id: str) -> str:
    """The session id of a client thread: the same id in every process, a UUID as the identity index expects."""
    return str(uuid.uuid5(_NAMESPACE, f"codex:{thread_id}"))


def thread_of(params: Any) -> str | None:
    """The valid ``_meta.threadId`` of a ``tools/call`` request's params, else None."""
    meta = params.get("_meta") if isinstance(params, Mapping) else None
    value = meta.get("threadId") if isinstance(meta, Mapping) else None
    return value if isinstance(value, str) and _THREAD_ID.fullmatch(value) else None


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


class ThreadIdentities:
    """One resumable lease per client thread. *build* makes the lease of a thread id (None when this process cannot hold
    one); a test passes its own."""

    def __init__(self, build: Callable[[str], Any], *, host: str,
                 build_scratch: Callable[[str], Any] | None = None) -> None:
        self._build = build
        self._build_scratch = build_scratch or _build_scratch
        self.host = host
        self._leases: OrderedDict[str, Any] = OrderedDict()
        self._scratch: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._scratch_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def lease(self, thread_id: str) -> Any | None:
        with self._lock:
            return self._leases.get(thread_id)

    def ensure(self, thread_id: str) -> Any | None:
        """The lease of *thread_id*, made and bound on first use, and made ready again when its token lapsed.
        Blocks on the engine, so a caller on the event loop runs it in a thread."""
        with self._lock:
            lease = self._leases.get(thread_id)
            if lease is None:
                lease = self._build(thread_id)
                if lease is None:
                    return None
                self._leases[thread_id] = lease
                self._start_thread()
            self._leases.move_to_end(thread_id)
            dropped = [self._leases.popitem(last=False)[1] for _ in range(max(0, len(self._leases) - MAX_THREADS))]
        for old in dropped:
            old.shutdown(wait_for_claude=False)
        with self._lock:
            held = set(self._leases)
        self._drop_scratch(lambda thread_id: thread_id not in held)
        lease.ensure_live()
        return lease

    def scratch(self, thread_id: str) -> Any:
        """The T1 store of *thread_id*'s session, made on first use. A store that cannot be made raises for this call
        and is tried again on the next; nothing is cached."""
        with self._scratch_lock:
            store = self._scratch.get(thread_id)
            if store is None:
                store = self._build_scratch(thread_session_id(thread_id))
                self._scratch[thread_id] = store
            return store

    def _drop_scratch(self, drop: Callable[[str], bool]) -> None:
        """Close the scratch stores of the threads *drop* names (their session stays on the engine for a resume)."""
        from nexus.mcp import subscriptions  # noqa: PLC0415 — deferred: the subscription module is not paid at server load

        with self._scratch_lock:
            gone = [thread_id for thread_id in self._scratch if drop(thread_id)]
            stores = [self._scratch.pop(thread_id) for thread_id in gone]
        for thread_id in gone:
            subscriptions.reset_cache(thread_session_id(thread_id))
        for store in stores:
            close = getattr(store, "close", None)
            if callable(close):
                close()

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
        self._stop.set()
        with self._lock:
            leases, self._leases = list(self._leases.values()), OrderedDict()
        for lease in leases:
            lease.shutdown(wait_for_claude=False)
        self._drop_scratch(lambda _thread_id: True)


_IDENTITIES: ThreadIdentities | None = None


def call_session_id() -> str | None:
    """The session id of the call's own thread; None for a call that names no thread, outside a call, and when thread
    identities are not installed (any host but Codex)."""
    thread_id = _THREAD.get()
    if _NO_THREAD_CALL.get() or thread_id is None or _IDENTITIES is None:
        return None
    return thread_session_id(thread_id)


def call_scratch() -> Any | None:
    """The T1 store of the call's own thread (``mcp_infra.get_t1``'s per-call provider); None when the call has no
    thread, so the process's store stands. Raises when the thread's store cannot be made."""
    identities, thread_id = _IDENTITIES, _THREAD.get()
    if _NO_THREAD_CALL.get() or thread_id is None or identities is None:
        return None
    return identities.scratch(thread_id)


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
            close_client=True)

    return build


async def _bound_call(identities: ThreadIdentities, ctx: Any, call_next: Callable[[Any], Any]) -> Any:
    """A ``tools/call`` under the identity of its thread."""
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
    try:
        lease = await asyncio.to_thread(identities.ensure, thread_id)
    except Exception as exc:  # noqa: BLE001 — identity is additive: a call goes on without one
        _log.warning("thread_identity_bind_failed", error=f"{type(exc).__name__}: {exc}")
        lease = None
    token = _THREAD.set(thread_id)
    try:
        return await call_next(ctx)
    finally:
        _THREAD.reset(token)


def install(server: Any, *, host: str, build: Callable[[str], Any] | None = None,
            build_scratch: Callable[[str], Any] | None = None) -> ThreadIdentities:
    """Bind the identity and the T1 scope of each client thread for *server*'s tool calls: one middleware entry, the token
    header's record provider and ``mcp_infra``'s T1 provider. Returns the registry (a test keeps it to read the
    leases). *build* makes a thread's lease and *build_scratch* a session's T1 store; a test passes its own."""
    global _IDENTITIES
    from nexus import mcp_infra  # noqa: PLC0415 — deferred: server start cost
    from nexus.identity import token_header  # noqa: PLC0415 — deferred: server start cost

    identities = ThreadIdentities(build or _build_lease(host), host=host, build_scratch=build_scratch)
    _IDENTITIES = identities
    mcp_infra.set_t1_call_provider(call_scratch)

    async def _thread_identity(ctx: Any, call_next: Any) -> Any:
        if ctx.method != "tools/call":
            return await call_next(ctx)
        return await _bound_call(identities, ctx, call_next)

    _thread_identity._nx_thread_identity = True  # type: ignore[attr-defined]
    server.middleware.append(_thread_identity)
    from nexus.mcp import identity_lease  # noqa: PLC0415

    launcher = identity_lease.current()
    token_header.set_lease_owner(True, process_record=dispatch(launcher.process_record if launcher else None))
    from nexus.mcp import subscriptions  # noqa: PLC0415

    subscriptions.set_call_identity(call_identity)
    return identities


def install_if_codex(server: Any) -> ThreadIdentities | None:
    """:func:`install` for the Codex host (``NX_MCP_HOST=codex``) unless identity is switched off; None otherwise."""
    if not codex_profile.is_codex_host():
        return None
    if os.environ.get("NX_IDENTITY_LEASE", "1") == "0" or (os.environ.get("NX_IDENTITY_BIND") or "").strip() == "0":
        return None
    if os.environ.get("NX_IDENTITY_TOKEN", "").strip():
        return None  # a delegated child
    try:
        return install(server, host=codex_profile.CODEX_HOST)
    except Exception as exc:  # noqa: BLE001 — identity is additive; the server starts without it
        _log.warning("thread_identity_install_failed", error=f"{type(exc).__name__}: {exc}")
        return None


def shutdown() -> None:
    """Let every thread lease go (their identities stay open for a resume) and drop the provider. Idempotent."""
    global _IDENTITIES
    identities, _IDENTITIES = _IDENTITIES, None
    if identities is None:
        return
    from nexus import mcp_infra  # noqa: PLC0415

    mcp_infra.set_t1_call_provider(None)
    identities.shutdown()
    from nexus.identity import token_header  # noqa: PLC0415
    from nexus.mcp import subscriptions  # noqa: PLC0415

    subscriptions.set_call_identity(None)

    token_header.set_lease_owner(False)
