# SPDX-License-Identifier: AGPL-3.0-or-later
"""The vector service's error type, in a leaf module.

It lives here, not in ``nexus.db.http_vector_client``, so that ``nexus.collection_errors`` (which that module imports) can
subclass it: ``RetiredNoSuccessorError`` is a ``VectorServiceError`` with ``code=409``, so every handler written for the
engine's 409 keeps working. ``nexus.db.http_vector_client.VectorServiceError`` is this class, re-exported.
"""
from __future__ import annotations

from nexus.db.engine_reasons import SEARCH_FANOUT_EXHAUSTED_REASON, SEARCH_STATEMENT_TIMEOUT_REASON

_MAX_DETAIL_INT: int = 2**53   # a body detail integer at or past this reads as absent (the largest a float holds exactly)


class VectorServiceError(RuntimeError):
    """Raised when the vector service returns an error.

    ``code`` carries the HTTP status when the failure was an HTTP error
    response (404 from an older service JAR, 422 model-unavailable, ...);
    ``None`` for transport-level failures. Callers use it for
    deployment-skew fallbacks (RDR-156 P3: /stats absent on a pre-catalog-005
    JAR → fall back to /collections + /count).
    """

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        edge_refusal: bool = False,
        reason: str | None = None,
        engine_body: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        #: The engine's decoded error body when it sent a JSON object, else
        #: ``None``. A typed error carries fields beyond ``reason`` that a caller
        #: acts on (``nothing_moved`` / ``audit_ids`` on the restore verb's
        #: ``quarantine_restore_busy`` 503, nexus-wbfpw.55); a caller reads them
        #: with ``.get`` since an older engine sends none of them.
        self.engine_body = engine_body
        #: nexus-bgvnx: the engine's stable machine-readable ``reason`` from a
        #: typed error body (``unregistered_collection`` on the 422 for a
        #: collection with no catalog row); ``None`` when the body carried
        #: none, which includes every engine that predates the field.
        self.reason = reason
        #: nexus-1jtob: True when the EDGE (AWS ALB/WAF) generated this
        #: response and the application never saw the request. Deterministic
        #: in the request body — a caller must not retry it.
        self.edge_refusal = edge_refusal


class SearchStatementTimeout(VectorServiceError):
    """The engine's 503 ``search_statement_timeout``: the search statement ran past its per-statement bound.

    A ``VectorServiceError`` with ``code=503`` and ``reason="search_statement_timeout"``, so every handler written for the
    service error keeps working. ``bound_ms``, ``collection_count`` and ``route`` are the engine's own figures and are
    ``None`` when the body omits them. The client does not resend it (the same statement runs to the same bound), the
    gateway hold ignores it, and the combined search does not split it into per-collection calls; the remedy is a narrower
    search (fewer collections, a filter, a smaller ``n_results``).
    """

    def __init__(
        self,
        message: str,
        *,
        bound_ms: int | None = None,
        collection_count: int | None = None,
        route: str | None = None,
        edge_refusal: bool = False,
        engine_body: dict | None = None,
    ) -> None:
        super().__init__(
            message, code=503, edge_refusal=edge_refusal, reason=SEARCH_STATEMENT_TIMEOUT_REASON, engine_body=engine_body,
        )
        self.bound_ms = bound_ms
        self.collection_count = collection_count
        self.route = route


def search_statement_timeout_from_body(
    path: str, status: int | None, body: object, *, edge_refusal: bool = False,
) -> SearchStatementTimeout | None:
    """The typed error for the engine's 503 ``search_statement_timeout`` body, else ``None``. Never raises.

    Keyed on the status and the body's ``reason`` (an edge's own 503 carries none). A detail field of the wrong type reads as absent.
    """
    if status != 503 or not isinstance(body, dict) or body.get("reason") != SEARCH_STATEMENT_TIMEOUT_REASON:
        return None

    def _int(key: str) -> int | None:
        v = body.get(key)
        return v if isinstance(v, int) and not isinstance(v, bool) and abs(v) < _MAX_DETAIL_INT else None   # a huge integer reads as absent: bound_ms / 1000 would overflow

    route = body.get("route") if isinstance(body.get("route"), str) else None
    bound_ms, count = _int("bound_ms"), _int("collection_count")
    over = f" over {count} collection{'' if count == 1 else 's'}" if count is not None else ""
    bound = f" ({bound_ms / 1000:g} s)" if bound_ms is not None else ""
    engine_said = body.get("error")
    said = f" Engine: {engine_said.strip()}" if isinstance(engine_said, str) and engine_said.strip() else ""
    message = (
        f"POST {path} -> HTTP 503: the search ran past the engine's statement bound{bound}{over}.{said} "
        "Sending it again runs the same statement to the same bound: narrow the search (fewer collections, a filter, a smaller n_results)."
    )
    return SearchStatementTimeout(
        message, bound_ms=bound_ms, collection_count=count, route=route, edge_refusal=edge_refusal, engine_body=body,
    )


class SearchFanoutExhausted(VectorServiceError):
    """The engine's 503 ``search_fanout_exhausted``: the partitioned search ran out of arm permits or budget before every collection finished.

    A ``VectorServiceError`` with ``code=503`` and ``reason="search_fanout_exhausted"``, a sibling of
    :class:`SearchStatementTimeout`, not a subclass: that one is final and this one is retryable. ``cut`` (``fanout_budget`` or
    ``request_budget``), ``bound_ms`` (the fan-out budget in force, a fan-out cut only), ``collection_count``, ``route`` and
    ``collections`` are the engine's own figures when one response raises it (``collections`` is then the ones not yet finished), and
    are ``None`` when the body omits them. An error raised from an all-failed aggregate carries the call's failed collections as
    ``collections`` and their number as ``collection_count``. No partial page is served. The client resends it once, paced by the
    longer of the ladder's next step (2 s on a first refusal) and the engine's ``Retry-After``; the gateway hold ignores it, and the combined search does not split it into
    per-collection calls (the engine is already out of fan-out).
    """

    def __init__(
        self,
        message: str,
        *,
        cut: str | None = None,
        bound_ms: int | None = None,
        collection_count: int | None = None,
        route: str | None = None,
        collections: tuple[str, ...] | None = None,
        edge_refusal: bool = False,
        engine_body: dict | None = None,
    ) -> None:
        super().__init__(
            message, code=503, edge_refusal=edge_refusal, reason=SEARCH_FANOUT_EXHAUSTED_REASON, engine_body=engine_body,
        )
        self.cut = cut
        self.bound_ms = bound_ms
        self.collection_count = collection_count
        self.route = route
        self.collections = collections


def search_fanout_exhausted_from_body(
    path: str, status: int | None, body: object, *, edge_refusal: bool = False,
) -> SearchFanoutExhausted | None:
    """The typed error for the engine's 503 ``search_fanout_exhausted`` body, else ``None``. Never raises.

    Keyed on the status and the body's ``reason`` (an edge's own 503 carries none). A detail field of the wrong type reads as absent;
    a ``collections`` entry that is not a string is dropped.
    """
    if status != 503 or not isinstance(body, dict) or body.get("reason") != SEARCH_FANOUT_EXHAUSTED_REASON:
        return None

    def _int(key: str) -> int | None:
        v = body.get(key)
        return v if isinstance(v, int) and not isinstance(v, bool) and abs(v) < _MAX_DETAIL_INT else None   # a huge integer reads as absent: bound_ms / 1000 would overflow

    def _str(key: str) -> str | None:
        v = body.get(key)
        return v if isinstance(v, str) else None

    raw = body.get("collections")
    collections = tuple(c for c in raw if isinstance(c, str)) if isinstance(raw, list) else None
    cut, route, bound_ms, count = _str("cut"), _str("route"), _int("bound_ms"), _int("collection_count")
    over = f" over {count} collection{'' if count == 1 else 's'}" if count is not None else ""
    which = {
        "fanout_budget": " (the fan-out budget" + (f", {bound_ms / 1000:g} s" if bound_ms is not None else "") + ")",
        "request_budget": " (the request budget)",
    }.get(cut or "", "")
    engine_said = body.get("error")
    said = f" Engine: {engine_said.strip()}" if isinstance(engine_said, str) and engine_said.strip() else ""
    message = (
        f"POST {path} -> HTTP 503: the search ran out of fan-out{which}{over}.{said} "
        "Try again shortly, or narrow the search."
    )
    return SearchFanoutExhausted(
        message, cut=cut, bound_ms=bound_ms, collection_count=count, route=route, collections=collections,
        edge_refusal=edge_refusal, engine_body=body,
    )
