# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""When an HTTP client may send a request again after it failed (nexus-lyfv5).

A connection that drops after the request left does not say whether the engine applied it. A write sent again
can be applied twice, or undo what another writer did in between, so after a transport failure a write is sent
again only on evidence the engine never ran it: a connect that was refused or timed out, or a 401 (rejected
before the handler). A read is sent again on any of the restart signatures.

This governs transport failures. A gateway 502/503/504 is an HTTP response and is handled by
:mod:`nexus.db.gateway_backoff`, which still resends writes on it (not the sweep routes).

``request_never_ran`` and ``is_retryable_endpoint_error`` serve the httpx clients (the T2 stores, the catalog,
the pipeline, tuples); the rest serves the urllib vector client.
"""
from __future__ import annotations

import re

import httpx

from nexus.db.gateway_backoff import is_non_idempotent_sweep_path


def request_never_ran(exc: BaseException) -> bool:
    """True when an httpx failure shows the server never ran the request."""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 401
    return isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, ConnectionRefusedError))


#: httpx failures raised before the request left: no local connection came free, the proxy refused the
#: tunnel, or the URL names no protocol the client speaks.
_NEVER_SENT = (httpx.PoolTimeout, httpx.ProxyError, httpx.UnsupportedProtocol)


def outcome_is_unknown(exc: BaseException) -> bool:
    """True when the request may have reached the server, so a failed write may have been applied.

    Narrower than ``not request_never_ran``: the :data:`_NEVER_SENT` failures did not reach the server either,
    but they are not restart signatures, so nothing resends them.
    """
    return not (request_never_ran(exc) or isinstance(exc, _NEVER_SENT))


def is_retryable_endpoint_error(exc: Exception) -> bool:
    """httpx-flavored analog of ``http_vector_client._is_retryable_endpoint_error``: the failures a READ is sent
    again on. A write is sent again only when :func:`request_never_ran` as well.

    Mirrors the SHAPE of the T3 vector client's classifier, not its ``urllib``
    taxonomy — the T2 stores transport over ``httpx``:

    - HTTP 401: token rotated + republished (by this store's own retry, a
      sibling process, or an operator).
    - ``httpx.ConnectError``: the supervisor restarted and the old port is
      dead (connection refused), or the host is otherwise unreachable.
    - ``httpx.ConnectTimeout``: the supervisor restart's brief half-open
      socket window can hang the connect attempt rather than refusing it
      outright — same underlying cause as ``ConnectError``, different httpx
      exception (substantive-critic Critical finding, nexus-bikit.3 review:
      ``ConnectTimeout`` subclasses ``TimeoutException``, NOT ``ConnectError``,
      so it was silently unhandled without this explicit entry — verified via
      the actual httpx exception MRO, not assumed).
    - ``httpx.ReadError``: a TCP RST arriving mid-response-read; httpx
      classifies this as a network error distinct from
      ``RemoteProtocolError`` (which is httpx's own malformed-response-shape
      error). Same restart-window cause as the reset case below, different
      httpx exception (same review finding as ``ConnectTimeout`` above —
      ``ReadError`` subclasses ``NetworkError``, not ``RemoteProtocolError``).
    - ``httpx.ReadTimeout`` / ``httpx.WriteTimeout`` / ``httpx.WriteError``
      (nexus-1ytp6, decision-surface audit 2026-07-12): the read/write-phase
      siblings of the pairs above, enumerated from httpx's actual exception
      taxonomy rather than added reactively. A restart-window failure can
      manifest in the SAME phase as either a reset (``ReadError``/
      ``WriteError``) or a hang (``ReadTimeout``/``WriteTimeout``) — e.g. a
      proxy/LB that does not immediately propagate the backend's RST, or
      the JVM's shutdown drain leaving the socket open without writing.
      ``ReadTimeout`` is NOT a subclass of ``ReadError`` (they live under
      ``TimeoutException`` vs ``NetworkError``) — the identical non-subclass
      relationship that justified adding ``ConnectTimeout`` alongside
      ``ConnectError`` in the nexus-bikit.3 round.
    - ``httpx.CloseError`` (nexus-acp20 — found by the critique of the
      nexus-1ytp6 fix itself, the same sibling-enumeration miss recurring
      one member over): the FOURTH direct ``NetworkError`` sibling
      (Connect/Read/Write/Close). A restart-window failure closing the
      connection gets the same single self-heal retry as every other
      member of its family.
    - ``httpx.PoolTimeout`` is deliberately EXCLUDED: it signals LOCAL
      connection-pool exhaustion (too many concurrent in-flight requests on
      this client), not endpoint/credential staleness — re-resolving cannot
      fix it and an immediate retry would pile onto the exhausted pool.
      Pinned by ``test_pool_timeout_is_not_retryable``.
    - ``httpx.ProxyError`` is deliberately EXCLUDED: no nexus store
      topology (local supervisor lease, or direct managed ``service_url``)
      routes through a proxy, and re-resolving the ENDPOINT cannot fix a
      broken PROXY. Pinned by ``test_proxy_error_is_not_retryable``.
      Remaining taxonomy members are out of scope by kind, not omission:
      ``LocalProtocolError`` / ``UnsupportedProtocol`` (our own bug /
      config error), ``DecodingError`` / ``TooManyRedirects`` (response
      handling, not transport staleness).
    - ``httpx.RemoteProtocolError``: the supervisor SIGTERMs the JVM
      process group on restart, so a request IN FLIGHT at restart time can
      see the connection reset rather than refused. The reset says nothing
      about whether it ran, so only a read is sent again (nexus-lyfv5); a
      request passed ``idempotent=False`` (nexus-tjvgf) bypasses this
      classifier altogether.
    - Bare ``ConnectionRefusedError`` / ``ConnectionResetError``: defensive
      fallback in case a lower transport layer raises the raw OS error
      instead of httpx's wrapped exception type.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 401
    if isinstance(
        exc,
        (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.ReadError,
            httpx.ReadTimeout,
            httpx.WriteError,
            httpx.WriteTimeout,
            httpx.CloseError,
            httpx.RemoteProtocolError,
        ),
    ):
        return True
    # ConnectionAbortedError: how Windows reports a connection dropped
    # mid-request (WinError 10053), a sibling of ConnectionResetError (RDR-224).
    return isinstance(exc, (ConnectionRefusedError, ConnectionResetError, ConnectionAbortedError))


def proves_request_not_executed(exc: Exception) -> bool:
    """True when *exc* shows the server never ran the request (nexus-utbip).

    A refused connection never reached the server; a 401 was rejected before the
    handler ran. A reset, abort or broken pipe proves nothing: the server may
    have run a non-idempotent sweep to completion before the drop, so a resend
    can repeat a move that already committed (nexus-ll31n).
    """
    import urllib.error  # noqa: PLC0415 — deferred import — branch-local, avoids module-load cost

    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 401
    if isinstance(exc, urllib.error.URLError):
        return isinstance(getattr(exc, "reason", None), ConnectionRefusedError)
    return isinstance(exc, ConnectionRefusedError)


#: nexus-a2qhz: T3 sends every operation over POST — reads (search, get,
#: get-all-metadata, ...) included, since a query body (embeddings,
#: filters) does not fit a GET query string. So unlike T2/the catalog
#: client, "is this call a POST" is NOT "is this call a write" for the
#: vector client — its write guard and resend rule key on the PATH
#: instead. This is the write-shaped endpoint set as of RDR-156/195: any
#: `/v1/vectors/*` route that mutates (as opposed to merely querying)
#: server-side state.
T3_WRITE_PATH_SUFFIXES: tuple[str, ...] = (
    "/store-delete",
    "/update-metadata",
    "/upsert-chunks",
    "/gc/expire-quarantine",
    "/gc/quarantine-orphans",
    "/gc/restore-rereferenced",
    "/gc/quarantine-restore",
)

#: Write-shaped paths a bare suffix cannot name (RDR-210 Phase 6 Step 3, nexus-cnxjk): the re-embed job's start
#: and its pause/resume/abort, which carry a job id before the verb. ``/reembed/plan`` and ``/reembed/status``
#: only read. Kept apart from the suffix tuple, which other tripwires read as "chunk writes and sweeps".
T3_WRITE_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"/v1/vectors/reembed/jobs(?:/[^/]+/(?:pause|resume|abort))?$"),
)


def is_t3_write_path(path: str) -> bool:
    """Whether *path* mutates server state (the guard's test): a write suffix or a write pattern."""
    return any(path.endswith(suffix) for suffix in T3_WRITE_PATH_SUFFIXES) or any(
        pattern.search(path) for pattern in T3_WRITE_PATH_PATTERNS
    )


#: The maintenance routes under here write too, behind their own guard rather than the suffix list above.
_ADMIN_PREFIX = "/v1/admin/"


def is_non_replayable_path(path: str) -> bool:
    """A vector POST sent again only on evidence the engine never ran it: every write except upsert-chunks.

    A GET is a read whatever its path, so the caller asks only about other methods. upsert-chunks is content-addressed (ON CONFLICT on tenant, collection and chash), and the indexer's own
    retry relies on sending it again.
    """
    if path.endswith("/upsert-chunks"):
        return False
    return (
        is_non_idempotent_sweep_path(path)
        or is_t3_write_path(path)
        or path.startswith(_ADMIN_PREFIX)
    )
