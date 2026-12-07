# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""A service that is up but not serving, as the MCP tools say it (nexus-5rs3i, nexus-p2m1x.35).

Moved out of ``mcp_infra`` (over its size cap) with the boot-floor additions; ``mcp_infra`` re-exports the names, so
``mcp_infra.ServiceNotReadyError`` and ``mcp_infra.list_collections_or_not_ready`` stay where callers and tests read them.
"""
from __future__ import annotations

from typing import Any


class ServiceNotReadyError(RuntimeError):
    """The configured nexus service is not answering (nexus-5rs3i): connection refused or reset,
    or a 502/503/504 from an engine that is up but not serving. The message is written for the
    person or agent reading a tool result, for any operation (a search, a listing, a write).

    It is raised, never returned as ``[]``: an empty collection list is an answer ("this store
    holds nothing"), and a service that has not answered has given none. It does not claim the
    service is starting: a refused connection is also what a stopped or crashed service gives.
    A plugin server that starts at login, beside the start-at-login service, hits this window
    routinely, so the local text covers that case and points to ``nx doctor`` for the rest.
    """

    LOCAL_MESSAGE = (
        "The nexus service is not answering{detail}. This is not an empty store. If this was "
        "just after login or a restart, retry in a few seconds; if it persists, run `nx doctor`."
    )
    #: A managed endpoint has no login or restart of ours behind it.
    CLOUD_MESSAGE = (
        "The managed nexus endpoint did not answer{detail}. This is not an empty store. "
        "Retry shortly; if it persists, run `nx doctor`."
    )

    def __init__(self, detail: str = "", *, cloud: bool = False) -> None:
        template = self.CLOUD_MESSAGE if cloud else self.LOCAL_MESSAGE
        super().__init__(template.format(detail=f" ({detail})" if detail else ""))


def mcp_error_text(exc: BaseException) -> str:
    """What an MCP tool replies for *exc*: the boot floor's text in the MCP wording when *exc* is the engine's 503
    ``boot_floor`` (nexus-p2m1x.35), else ``str(exc)``. The one place a tool handler that ends in a bare ``str(e)`` asks."""
    from nexus.collection_errors import boot_floor_error_from_exception  # noqa: PLC0415 — deferred: this module stays import-light at load

    floor = boot_floor_error_from_exception(exc, surface="mcp")
    return str(floor) if floor is not None else str(exc)


class ServiceBootFloorError(ServiceNotReadyError):
    """The engine is up and serving migration-only: it answered 503 ``boot_floor`` past the client's wait (nexus-p2m1x.35).

    A :class:`ServiceNotReadyError` for every handler that catches one, with the text ``EngineBootFloorError`` gives the CLI
    (what the engine waits for, to try again in a minute or two, ``nx doctor``): "not answering" would tell the user nothing
    is running, and on an upgrade of a large store the engine is busy, not down."""

    def __init__(self, floor: Exception) -> None:
        RuntimeError.__init__(self, str(floor))
        self.floor = floor


#: The statuses an engine that is up but not serving answers with (the vector routes answer 503
#: until their backend is wired; a gateway in front answers 502/504). The vector client has
#: already retried them on its gateway schedule by the time one reaches here.
_NOT_READY_HTTP_CODES = frozenset({502, 503, 504})


def list_collections_or_not_ready(t3: Any, *, routing: bool) -> list[dict]:
    """``t3.list_collections()`` for the collections cache, with a not-ready service raised.

    ``HttpVectorClient.list_collections`` degrades a non-404 failure to ``[]`` (its documented
    default, which the CLI listings rely on). The cache would then hold that ``[]`` as the
    store's real contents for :data:`_COLLECTIONS_CACHE_TTL`, and every tool that resolves a
    corpus reported "No collections match" (nexus-5rs3i). This asks for the strict form and turns
    the not-ready shapes into :class:`ServiceNotReadyError`; any other failure propagates as it
    always did for a refused connection, and a hard engine error (500) keeps its own text.

    A handle that is not the real client (a test double) has no strict form and is called as before.
    """
    import urllib.error  # noqa: PLC0415 — deferred import — branch-local, matches this module's lazy-import convention

    from nexus.collection_errors import boot_floor_error_from_exception  # noqa: PLC0415 — deferred: this module stays import-light at load
    from nexus.db.http_vector_client import (  # noqa: PLC0415 — circular-dep avoidance (http_vector_client imports this module)
        HttpVectorClient,
        VectorServiceError,
        _is_retryable_endpoint_error,
    )

    if not isinstance(t3, HttpVectorClient):
        return t3.list_collections()

    def refused_or_reset(exc: BaseException | None) -> bool:
        # A refused or reset connection (URLError wraps the socket error): the service is not
        # listening yet. The vector client already re-resolved the endpoint and retried once on
        # these (nexus-pebfx.1). Any other transport failure (a bad host, a timeout from a slow
        # service) is not "not answering".
        return (
            exc is not None
            and not isinstance(exc, urllib.error.HTTPError)
            and _is_retryable_endpoint_error(exc)  # type: ignore[arg-type]
        )

    def transport_detail(exc: BaseException) -> str:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if isinstance(reason, ConnectionRefusedError):
            return "connection refused"
        if isinstance(reason, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return "connection reset"
        return type(reason).__name__

    def not_ready(detail: str) -> ServiceNotReadyError:
        from nexus.config import is_local_mode  # noqa: PLC0415 — deferred to avoid circular import (config)

        try:
            cloud = not is_local_mode()
        except Exception:  # noqa: BLE001 — a mode read must not turn a not-ready answer into another error
            cloud = False
        return ServiceNotReadyError(detail, cloud=cloud)

    try:
        return t3.list_collections(routing=routing, strict=True)
    except VectorServiceError as exc:
        if (floor := boot_floor_error_from_exception(exc, surface="mcp")) is not None:
            raise ServiceBootFloorError(floor) from exc
        if exc.code in _NOT_READY_HTTP_CODES:
            raise not_ready(f"HTTP {exc.code}") from exc
        # An explicit endpoint reframes a connection failure as a code-less VectorServiceError
        # chained to the transport error (nexus-kf679).
        if exc.code is None and refused_or_reset(exc.__cause__):
            raise not_ready(transport_detail(exc.__cause__)) from exc
        raise
    except (urllib.error.URLError, ConnectionError) as exc:
        if not refused_or_reset(exc):
            raise
        raise not_ready(transport_detail(exc)) from exc
