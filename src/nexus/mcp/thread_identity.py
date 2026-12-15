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
  of that thread. Lease notifications are process-wide and move no call's mailbox.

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

    def __init__(self, build: Callable[[str], Any], *, host: str) -> None:
        self._build = build
        self.host = host
        self._leases: OrderedDict[str, Any] = OrderedDict()
        self._lock = threading.Lock()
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
        lease.ensure_live()
        return lease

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


_IDENTITIES: ThreadIdentities | None = None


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


def install(server: Any, *, host: str, build: Callable[[str], Any] | None = None) -> ThreadIdentities:
    """Bind the identity of each client thread for *server*'s tool calls: one middleware entry, and the token header's
    record provider. Returns the registry (a test keeps it to read the leases)."""
    global _IDENTITIES
    from nexus.identity import token_header  # noqa: PLC0415 — deferred: server start cost

    identities = ThreadIdentities(build or _build_lease(host), host=host)
    _IDENTITIES = identities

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
    identities.shutdown()
    from nexus.identity import token_header  # noqa: PLC0415
    from nexus.mcp import subscriptions  # noqa: PLC0415

    subscriptions.set_call_identity(None)

    token_header.set_lease_owner(False)
