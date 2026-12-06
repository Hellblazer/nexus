# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""HttpTupleStore — thin HTTP client over the RDR-205 Java tuple-space service.

RDR-205 Phase 2 Step 1 (bead nexus-em75s.9): the Linda tuple space's client
surface, over ``/v1/tuples`` as ``service/src/main/java/dev/nexus/service/
http/TupleHandler.java`` serves it (Phase 1, bead nexus-em75s.4, later
revised by nexus-em75s.35 — the ``claim_id``-on-a-read leak fix this module
is written against).

Config:
    NX_SERVICE_HOST  — service host (default: 127.0.0.1)
    NX_SERVICE_PORT  — service port (required; raises if missing)
    NX_SERVICE_TOKEN — bearer token (required; raises if missing)

Fourteen operations (RDR-205 §Technical Design "Operations", verbatim
signatures — ``in`` is a Python keyword, spelled ``in_`` here; every
other name matches). RDR-206 added ``renew``; RDR-211 Phase 1 Step 1
(bead nexus-rplay.9) added ``release``, ``wait`` and ``park_stats`` --
the latter two are internal transport with no MCP tool (Sam's decision,
RDR-211 Open Question 6): the session MCP server's own lifespan waiter, a
doctor-row bead and, for a session without the channel, ``nx tuple wait``
(RDR-233) are their callers:

    out(subspace, keys, dims, body, *, nonce=None, ttl_seconds=None) -> tuple_id
    rd (subspace, keys_pattern=None, *, n=1, since=None, timeout_s=0) -> [TupleRow]
    rdp(subspace, keys_pattern=None, *, n=1, since=None) -> [TupleRow]
    in_(subspace, keys_pattern, *, claimant, lease_s, timeout_s=0) -> (TupleRow, claim_id) | None
    inp(subspace, keys_pattern, *, claimant, lease_s) -> (TupleRow, claim_id) | None
    ack(claim_id, claimant) ; nack(claim_id, claimant) ; release(claim_id, claimant)
    renew(claim_id, claimant, lease_s) -> datetime
    wait(specs: [WaitSpec], timeout_s) -> [WaitResult]
    registry(doc=False) -> {digest, sources, templates: [...]}   (doc=True sends ?doc=1)
    subspace_list(prefix=None, *, limit=None, after=None) -> [SubspaceCensus]
        (with limit: -> ([SubspaceCensus], next_cursor | None) instead)
    subspace_stats(subspace) -> SubspaceCensus
    park_stats() -> ParkStats

Two things no other T2 domain store needs, both new code (RDR-205
§Technical Design "Operations" and §Existing Infrastructure Audit):

- **8 KB pre-send guard** (:func:`_check_request_size`): the edge WAF
  rejects request bodies over 8 KB. Nothing pre-checks a request size
  today (``edge_refusal.py`` is POST-rejection — it renders a refusal
  the edge already sent back, it does not stop one from being sent).
  This measures the SERIALISED request — byte-identical to what httpx
  will actually put on the wire, see the module-level note on
  :func:`_check_request_size` — before any network call, and refuses
  before sending.
- **Typed-error mapping** (:func:`_raise_typed`): the engine renders
  each of its fourteen RDR-205-family typed errors (``TupleException`` and its
  subtypes) as ``{"error": "<code>", "detail": "<message>"}`` at the
  error's own HTTP status. Some codes SHARE a status (``UnknownSubspace``
  and ``ClaimNotFound`` are both 404), so classification reads the
  ``error`` field, never the bare status code alone. This override maps
  that body to the matching :class:`TupleError` subclass; anything the
  engine did not name this way comes through unchanged as the mixin's
  ordinary ``httpx.HTTPStatusError``.
- **Per-field size pre-checks** (:func:`_check_field_size`, bead
  nexus-r7xao): the tuple space is a metadata store, not a value store.
  ``subspace``, every ``keys``/``dims``/``keys_pattern`` value, ``nonce``,
  ``claimant``, ``claim_id`` and ``body`` are each measured against the
  same RDR-205 limits the engine enforces (mirrored from the engine's
  ``TupleLimits``; ``tests/db/test_tuple_size_limits_parity.py`` keeps the
  two copies equal, and the wheel's hooks import these rather than keep a
  third) and refused with :class:`TooLargeError` before
  sending. The engine's own ``TooLarge`` typed error maps back to the
  SAME class (unlike the other nine, this one is raised from both
  directions), so a caller need not distinguish a local refusal from an
  engine one.

Retry (RDR-205 §Technical Design "Operations": "The client reuses the
retry classification in ``nexus.retry`` rather than a new one"): no
operation here opts out of RefreshableHttpStoreMixin's default
``idempotent=True`` gateway retry (502/503/504). The RDR states
``rd``/``rdp`` are freely retryable, a retried ``out`` lands on the same
tuple by its id formula, and a retried ``in``/``inp`` shares the
identical crash-after-claim ambiguity the lease + sweep already cover —
so, unlike ``HttpAspectQueue``'s queue-claim verbs (nexus-tjvgf), nothing
here needs the non-idempotent opt-out.

HTTP timeout ordering (RDR-205 §Technical Design "Operations": "The
client's own HTTP timeout is set above ``timeout_s`` so the server's cap
fires first"): a blocking ``rd``/``in_`` call (``timeout_s > 0``) passes a
per-call HTTP timeout of ``timeout_s + _PARK_TIMEOUT_MARGIN_S`` — strictly
above the caller's park budget, so the engine's own cap (25 s by default,
CA 3) always returns its probe result before this client's transport
timeout could fire on its own.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Iterator, Sequence
from datetime import datetime
from dataclasses import dataclass
from typing import Any, NoReturn

import httpx
import structlog

from nexus import ci_ack
from nexus.db.t2.records import ParkStats, ReplySpec, SubspaceCensus, TupleRow, WaitResult, WaitSpec

# nexus-em75s.9: construction, credential/endpoint refresh-on-401, and the
# HTTP transport itself (_post/_get) are inherited wholesale from
# RefreshableHttpStoreMixin — this store needs no __init__ override (it
# carries no store-specific constructor parameter the way HttpAspectQueue's
# rename_lock does).
from nexus.db.t2._raw_handle_guard import RawHandleGuardMixin
from nexus.db.t2._refreshable_client import RefreshableHttpStoreMixin

_log = structlog.get_logger(__name__)

#: RDR-205 §Technical Environment: "The WAF (the web application firewall)
#: rejects request bodies over 8 KB." Measured on the SERIALISED body, not
#: the tuple body field alone — see :func:`_check_request_size`.
_MAX_REQUEST_BODY_BYTES: int = 8 * 1024

#: RDR-205 tuple-space per-field size limits (bead nexus-r7xao; Sam's
#: decision 2026-09-13) — the tuple space is a metadata store, not a value
#: store. Mirrors ``dev.nexus.service.db.TupleLimits`` verbatim; kept in
#: parity by ``tests/db/test_tuple_size_limits_parity.py``, which reads the
#: Java source's constants and compares them to these. The client only
#: knows the GLOBAL body cap — a template's own (possibly lower)
#: ``max_body_bytes`` is engine-side knowledge the client has no copy of,
#: so a body under this cap can still be refused by the engine for a
#: template with a lower ceiling (board/<topic>'s is 1024).
_MAX_BODY_BYTES: int = 4096
_MAX_FIELD_VALUE_BYTES: int = 256
_MAX_SUBSPACE_BYTES: int = 256
_MAX_NONCE_BYTES: int = 128
_MAX_CLAIMANT_BYTES: int = 128
_MAX_CLAIM_ID_BYTES: int = 128

#: RDR-211 Phase 1 Step 1 (bead nexus-rplay.4): mirrors
#: ``TupleRepository.MAX_WAIT_SUBSPACES`` verbatim -- ``wait``'s own
#: per-call cap on how many subspaces one parked call can multiplex.
#: Enforced client-side, before sending, with the SAME error class
#: (``SchemaViolationError``) the engine would refuse it with server-side.
_MAX_WAIT_SPECS: int = 34

#: Per-call HTTP-timeout margin (seconds) added on top of a caller-supplied
#: ``timeout_s`` for a blocking ``rd``/``in_`` call, so the request-level
#: httpx timeout is always strictly ABOVE the engine's own park budget for
#: that call. Not tied to the engine's default 25 s cap (``NX_TUPLE_
#: TIMEOUT_CAP_SECONDS``, engine-side and not known to this client) — this
#: margin must hold for whatever valid ``timeout_s`` the caller passes.
_PARK_TIMEOUT_MARGIN_S: float = 5.0

_ROUTE_PREFIX: str = "/v1/tuples"

#: nexus-ztwp4 (F3 step 2): the T1 session TOKEN (the minted secret the MCP
#: lifespan exports) rides this header on tuple requests so the engine can stamp
#: ``sender_session`` on ``out``. Never the identifier ``NX_T1_SESSION_ID``.
#: Same names ``HttpScratchStore`` uses.
_SESSION_ENV: str = "NX_T1_SESSION"
_HEADER_T1_SESSION: str = "X-Nexus-T1-Session"

#: The header value must be printable ASCII with no whitespace or control
#: characters. Anything else (a non-ASCII value would raise UnicodeEncodeError
#: inside httpx on every tuple call) is not sent, so the call works as it did
#: before F3 step 2.
_HEADER_TOKEN_RE: re.Pattern[str] = re.compile(r"[\x21-\x7e]+")

#: Per-call "send this request without the session header" flag, in a ContextVar
#: so concurrent callers of one shared store never see each other's flag. Only
#: ``HttpTupleStore._request_once`` sets it, around its single headerless retry;
#: ``_auth_headers`` only reads it.
_drop_session_header: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "nexus_tuple_drop_session_header", default=False,
)


@contextlib.contextmanager
def without_session_header() -> Iterator[None]:
    """Send every tuple request made inside the block without the session header, so the engine stamps no sender session:
    the same flag the single headerless retry sets. For a caller that wants an UNSTAMPED write on purpose (``nx ci
    record-push``'s fallback record, RDR-252)."""
    reset = _drop_session_header.set(True)
    try:
        yield
    finally:
        _drop_session_header.reset(reset)


#: How long a rejected session token stays unsent (nexus-z1xox). After it, the
#: token is offered once more: a 401 again re-arms the memo, a live token is
#: stamped from then on.
_REJECTED_SESSION_TTL_S: float = 300.0

#: The memo's clock; a seam for tests.
_monotonic = time.monotonic


def _token_hash(token: str) -> str:
    """SHA-256 hex of a session token. A rejected token is remembered only as
    this, never as the raw value."""
    return hashlib.sha256(token.encode("ascii")).hexdigest()


# ── Typed errors (mirrors dev.nexus.service.db.TupleException's fourteen subtypes) ──


class TupleError(RuntimeError):
    """Base of the fourteen RDR-205-family typed tuple-space client errors.

    ``code`` matches the engine's ``TupleException#code()`` verbatim
    (e.g. ``"UnknownSubspace"``); the exception's message is the
    engine's own ``detail`` text, never a client-reconstructed one.
    """

    code: str = ""


class UnknownSubspaceError(TupleError):
    """``subspace`` resolves to no registered template."""

    code = "UnknownSubspace"


class SchemaViolationError(TupleError):
    """A write or claim pattern breaches the template's schema."""

    code = "SchemaViolation"


class TakeDisabledError(TupleError):
    """``in_``/``inp`` against a template whose ``take.enabled`` is false."""

    code = "TakeDisabled"


class TimeoutTooLongError(TupleError):
    """``timeout_s`` above the engine's cap (default 25 s, CA 3)."""

    code = "TimeoutTooLong"


class ClaimNotFoundError(TupleError):
    """``ack``/``nack`` against a ``claim_id`` with no live claim."""

    code = "ClaimNotFound"


class ClaimOwnershipError(TupleError):
    """``ack``/``nack`` against a live claim held by a different claimant."""

    code = "ClaimOwnership"


class ClaimTaskMismatchError(TupleError):
    """A claim-fenced aspects upsert named a claim that is live and the
    caller's, but that is not the ``aspects`` task for the written
    ``doc_id`` (or whose body is not an identity body). 403; nothing was
    written. RDR-235 E5: the engine raises it only from
    ``POST /v1/aspects/upsert`` when ``claim_id`` and ``claimant`` are sent."""

    code = "ClaimTaskMismatch"


class ParkCapExceededError(TupleError):
    """A blocking ``rd``/``in_`` could not park — the per-claimant or
    global park cap is already at capacity; back off and retry."""

    code = "ParkCapExceeded"


class BoardReadParkCapError(TupleError):
    """A ``board-read`` bearer's third parked ``rd``/``wait`` call (RDR-264 Step 5): 429, back off and retry."""

    code = "BoardReadParkCap"


class MaxLiveRowsExceededError(TupleError):
    """``out`` refused because the subspace already holds its template's
    ``max_live_rows`` ceiling of live rows (``consumed_at IS NULL AND
    expires_at > now()``; RDR-211 Scale and Limits item 2, the runaway-writer
    guard). 429: the ceiling clears as rows are consumed or expire, so back
    off and retry rather than change the request. An idempotent re-``out``
    of an existing identity never raises this; only a genuinely new row
    counts."""

    code = "MaxLiveRowsExceeded"


class NonceReuseConflictError(TupleError):
    """``out`` on a ``keys+nonce`` template named a tuple id that already
    exists, but the new write's body or dimensions differ from the stored
    row's (bead nexus-fzteh). A nonce names ONE write: a byte-identical
    retry still returns the same id, a changed payload under the same
    nonce is a caller bug or a collision and is refused instead of being
    dropped silently. 409: retrying the same request cannot succeed --
    mint a fresh nonce for a new message, or resend the original body.
    Never raised for a retry of a row already consumed whose dims match
    (a late retry of the write that row came from; the ack clears the
    body, not the dims)."""

    code = "NonceReuseConflict"


class TtlTooLongError(TupleError):
    """``out``'s explicit ``ttl_seconds`` exceeds the template's
    ``retention_seconds`` ceiling."""

    code = "TtlTooLong"


class LeaseTooLongError(TupleError):
    """``in_``/``inp``'s explicit ``lease_s`` exceeds the template's
    ``take.max_lease_seconds``."""

    code = "LeaseTooLong"


class CensusTimeoutError(TupleError):
    """``subspace_list``'s own request-path ``statement_timeout``
    (``NX_TUPLE_SUBSPACE_LIST_TIMEOUT_SECONDS``) fired -- the census query
    genuinely ran too long against the tenant's current row count, not a
    connectivity or server-availability problem (nexus-xapt8, critique
    finding 10). 503: the engine is fully up; retry with a narrower
    ``prefix``/``limit``, or later once load subsides."""

    code = "CensusTimeout"


_ERROR_CLASSES_BY_CODE: dict[str, type[TupleError]] = {
    cls.code: cls
    for cls in (
        UnknownSubspaceError,
        SchemaViolationError,
        TakeDisabledError,
        TimeoutTooLongError,
        ClaimNotFoundError,
        ClaimOwnershipError,
        ClaimTaskMismatchError,
        ParkCapExceededError,
        BoardReadParkCapError,
        MaxLiveRowsExceededError,
        NonceReuseConflictError,
        TtlTooLongError,
        LeaseTooLongError,
        CensusTimeoutError,
    )
}


class ReplyNotWrittenError(RuntimeError):
    """An ``ack`` carrying a reply was answered by an engine that wrote no
    reply, and the request has already been consumed (nexus-u7blf).

    DELIBERATELY NOT a :class:`TupleError`. That hierarchy is the engine's
    own refusal codes, and a caller wrapping tuple work in
    ``except TupleError`` is handling refusals it can retry or report. This
    is not that: the request is GONE and the reply was never written, so a
    retried ack answers ``ClaimNotFound``. Escaping a broad
    ``except TupleError`` is the point — being swallowed by generic
    tuple-error handling is how this becomes silent again one layer up.
    Same placement as :class:`RequestTooLargeError`, the module's other
    client-detected condition.

    The discriminator needs no version probe. The RDR-206 engine ALWAYS
    emits ``reply_id`` on ``/ack`` — null on a plain ack, hex when a reply
    was written (``TupleHandler.handleAck``) — while
    ``engine-service-v0.1.116`` reads the body as a map with
    ``FAIL_ON_UNKNOWN_PROPERTIES`` false, ignores ``reply`` entirely,
    consumes the request and answers ``{"acked":true}``. So a falsy
    ``reply_id`` after a reply was sent means no reply exists, whether the
    key is absent (old engine) or null (a new engine's own defect).

    Reachability is low: the paired release bumps
    ``REQUIRED_ENGINE_VERSION`` to the RDR-206 engine, so a released client
    does not meet an older one. A hand-mixed install does. Silent data loss
    is refused on its shape, not on its odds.
    """


class DescendingReadUnsupportedError(RuntimeError):
    """``rd``/``rdp`` asked for ``order="desc"`` and the engine did not
    honour it (nexus-kp5q3).

    The engine echoes ``"order": "desc"`` in the response to a descending
    read. An engine that predates the field reads the request as a map,
    ignores the unknown key and answers ASCENDING with no echo, which would
    look like a descending read that happens to start with the oldest rows.
    The store therefore refuses to return such a response; a caller that can
    do without (``nx tuple rd --newest``) catches this and reads the old way.

    DELIBERATELY NOT a :class:`TupleError`, for :class:`ReplyNotWrittenError`'s
    reason: that hierarchy is the engine's own refusal codes, and this is a
    client-detected capability gap that a broad ``except TupleError`` must
    not swallow."""


class RequestTooLargeError(ValueError):
    """The serialised request body exceeds the edge WAF's 8 KB cap
    (RDR-205 §Technical Environment) — refused before sending."""


class TooLargeError(TupleError, RequestTooLargeError):
    """A tuple-space field, or the whole serialised request, exceeds its
    RDR-205 size limit (bead nexus-r7xao) — the tuple space is a metadata
    store, not a value store.

    Raised from TWO places, deliberately the SAME class either way:

    - **Pre-send** (:func:`_check_field_size`, :func:`_check_request_size`):
      this client's own per-field and whole-request checks, before any
      network call.
    - **Post-round-trip** (:func:`_raise_typed`): the engine's own
      ``TooLarge`` typed error, mapped back from ``{"error": "TooLarge",
      "detail": "..."}`` at HTTP 413.

    Subclasses BOTH :class:`TupleError` (so it participates in the engine's
    typed-error code lookup, ``code = "TooLarge"``, and a caller catching
    ``except TupleError`` sees it) AND the pre-existing
    :class:`RequestTooLargeError` (so every caller that already wrote
    ``except RequestTooLargeError`` for the whole-request 8 KB guard keeps
    catching this too — the pre-send and engine-side refusals are the SAME
    class, not two that happen to look similar).
    """

    code = "TooLarge"


_ERROR_CLASSES_BY_CODE[TooLargeError.code] = TooLargeError


def _check_field_size(field: str, value: str | None, limit: int) -> None:
    """Refuse *value* before sending when its UTF-8 byte length exceeds
    *limit*. A ``None`` value is 0 bytes and always passes. Never includes
    *value* itself in the message (bead nexus-r7xao)."""
    if value is None:
        return
    n = len(value.encode("utf-8"))
    if n > limit:
        raise TooLargeError(
            f"field '{field}' is {n} bytes, exceeding the limit of {limit} bytes -- "
            "refused before sending"
        )


def _check_whole_seconds(field: str, value: int | None) -> None:
    """Refuse a negative or non-integer seconds value before sending (the
    engine answers 400 for both; a bool is an int in Python and is not seconds)."""
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field} must be a whole number of seconds >= 0, got {value!r}")


def _check_pattern_sizes(pattern: dict[str, str] | None) -> None:
    if not pattern:
        return
    for k, v in pattern.items():
        _check_field_size(f"keys_pattern.{k}", v, _MAX_FIELD_VALUE_BYTES)


def _check_request_size(payload: dict[str, Any]) -> None:
    """Refuse *payload* before it is sent when its SERIALISED size is over
    the edge WAF's 8 KB cap.

    Measures with the EXACT same ``json.dumps`` call httpx's own
    ``encode_json`` uses to build the request body it sends
    (``ensure_ascii=False, separators=(",", ":"), allow_nan=False`` —
    confirmed against the pinned httpx version's ``httpx._content.
    encode_json``), so this is byte-identical to what would actually go
    over the wire, not an approximation via ``len(str(payload))`` or a
    default-separator ``json.dumps`` that would overcount whitespace.
    """
    body = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    if len(body) > _MAX_REQUEST_BODY_BYTES:
        raise RequestTooLargeError(
            f"serialised tuple request is {len(body)} bytes, over the "
            f"{_MAX_REQUEST_BODY_BYTES}-byte edge WAF cap (RDR-205 "
            f"§Technical Environment) -- refused before sending"
        )


def _raise_typed(exc: httpx.HTTPStatusError) -> NoReturn:
    """Re-raise *exc* as one of the fourteen typed :class:`TupleError`
    subclasses when the engine's response body names one; otherwise
    re-raise *exc* unchanged.

    Classification reads the JSON ``error`` field, never the bare HTTP
    status alone — ``UnknownSubspace`` and ``ClaimNotFound`` share 404,
    ``SchemaViolation``/``TimeoutTooLong``/``TtlTooLong``/``LeaseTooLong``
    all share 400, so the status code alone cannot disambiguate.
    """
    try:
        body = exc.response.json()
    except Exception:  # noqa: BLE001 — boundary catch: a non-JSON or already-consumed body falls through to the generic error
        raise exc from None
    code = body.get("error") if isinstance(body, dict) else None
    cls = _ERROR_CLASSES_BY_CODE.get(code)
    if cls is None:
        raise exc from None
    detail = body.get("detail") if isinstance(body, dict) else None
    raise cls(detail or code) from exc


# ── Wire-shape helpers ───────────────────────────────────────────────────────


def _body_to_tuple_row(body: dict[str, Any]) -> TupleRow:
    return TupleRow(
        id=body.get("id", ""),
        subspace=body.get("subspace", ""),
        template=body.get("template", ""),
        keys=body.get("keys") or {},
        dims=body.get("dims") or {},
        body=body.get("body"),
        claim_state=body.get("claim_state"),
        claimant=body.get("claimant"),
        lease_until=body.get("lease_until"),
        attempts=int(body.get("attempts", 0)),
        consumed_at=body.get("consumed_at"),
        consumed_by=body.get("consumed_by"),
        expires_at=body.get("expires_at"),
        created_at=body.get("created_at"),
        announced_at=body.get("announced_at"),
        # nexus-vsipz (RDR-213 engine half): NO default here, deliberately --
        # `.get("announce_count")` (not `.get("announce_count", 0)`) so an
        # engine that never renders the key at all (one predating this bead)
        # comes through as `None`, distinguishable from a real engine's
        # genuine 0 (a row nothing has ever announced). See `TupleRow
        # .announce_count`'s own docstring for why that distinction matters.
        announce_count=body.get("announce_count"),
        # nexus-ztwp4 (F3 step 2): a missing key (engine predates the stamp)
        # stays distinct from a present null (written with no live session).
        sender_session=body.get("sender_session"),
        sender_session_known="sender_session" in body,
        # nexus-x907o: the current claim's start. A missing key (an engine
        # predating it) and a null both read as None, which a caller must treat
        # as "unknown, use another source", so no known-flag is carried.
        claimed_at=body.get("claimed_at"),
        # nexus-p909o (RDR-235): when a delayed row becomes claimable. A missing
        # key (an engine predating it) and a null both read as None: no delay known.
        available_at=body.get("available_at"),
    )


def _body_to_census(body: dict[str, Any]) -> SubspaceCensus:
    return SubspaceCensus(
        subspace=body.get("subspace", ""),
        total=int(body.get("total", 0)),
        available=int(body.get("available", 0)),
        claimed=int(body.get("claimed", 0)),
        dead=int(body.get("dead", 0)),
        consumed=int(body.get("consumed", 0)),
        expired_unpurged=int(body.get("expired_unpurged", 0)),
        oldest_created_at=body.get("oldest_created_at"),
        newest_created_at=body.get("newest_created_at"),
        lapsed=int(body.get("lapsed", 0)),
        # nexus-p909o (RDR-235): both absent from an engine that predates them. The
        # known flag keeps "no claimable row" (key present, null) apart from "this
        # engine cannot say" (key missing).
        delayed=int(body.get("delayed", 0)),
        oldest_claimable_created_at=body.get("oldest_claimable_created_at"),
        claimable_known="oldest_claimable_created_at" in body,
        # nexus-mdbds.2.13 (RDR-239): the engine always writes the key (null when no template resolves);
        # a missing key is an engine that predates it.
        template=body.get("template"),
        template_known="template" in body,
    )


#: The page :meth:`HttpTupleStore.rd_from` reads while it walks to its start and end rows.
_FROM_PAGE: int = 100


def _parse_row_time(value: str) -> datetime:
    """A row's ``created_at`` as an aware datetime (the engine writes ``Z``)."""
    return datetime.fromisoformat(value.replace("Z", "+00:00").replace("z", "+00:00"))


def _check_from_cursor(row: tuple[str, str], field: str) -> None:
    """A ``from``/``through`` pair is one row's own ``created_at`` and ``id``."""
    created_at, tuple_id = row
    if not _TUPLE_ID_HEX.fullmatch(tuple_id or ""):
        raise SchemaViolationError(
            f"field '{field}_id': {tuple_id!r} is not a tuple id; it must be the 64-hex-character "
            f"'id' of a row, paired with that row's 'created_at' as {field}_created_at"
        )
    if not _CURSOR_TIMESTAMP.fullmatch(created_at or ""):
        raise SchemaViolationError(
            f"field '{field}_created_at': {created_at!r} is not a timestamp with a UTC offset "
            f"(e.g. 2026-10-21T00:00:00Z); it must be the 'created_at' of the row named by {field}_id"
        )


def check_from_read(n: int, start: tuple[str, str], through: tuple[str, str] | None) -> None:
    """Refuse a malformed :meth:`HttpTupleStore.rd_from` read before anything
    is sent: *n* below 1, a pair that is not one row's ``created_at`` and
    ``id``, or a *through* row ordered before *start*."""
    if n < 1:
        raise SchemaViolationError(f"field 'n': {n} must be at least 1")
    _check_from_cursor(start, "from")
    if through is not None:
        _check_from_cursor(through, "through")
        if (_parse_row_time(through[0]), through[1].lower()) < (_parse_row_time(start[0]), start[1].lower()):
            raise SchemaViolationError("the 'through' row is ordered before the 'from' row")


def _not_in(row: tuple[str, str], subspace: str) -> str:
    return (
        f"tuple {row[1]} created {row[0]} is not in {subspace} "
        "(expired, consumed, or not a row of this subspace); read with since_created_at/since_id instead"
    )


def _since_payload(since: tuple[str, str] | None) -> dict[str, str] | None:
    """``since`` on the wire is ``{"created_at": ..., "id": ...}``
    (``TupleHandler.readCursor``); the client-facing shape is the plain
    ``(created_at, id)`` cursor pair RDR-205 §Technical Design
    "Operations" describes the caller as keeping.

    Bead nexus-n36sw: a per-subscriber board wait's watermark
    (``ChannelWaiter._build_specs``) carries no tuple id -- a board
    subscriber's ``since`` is the topic's subscribe TIME, and there is no
    id to pair a bare timestamp with. Such a caller passes an empty-string
    sentinel as ``cursor_id``, and THIS renders as ``created_at`` alone,
    with no ``id`` key at all -- exactly the shape
    ``TupleHandler.readSinceWatermark`` expects (it never reads ``id``)
    and never the shape ``readCursor`` uses for every other caller (``rd``/
    ``rdp``'s own cursor, a row-level announce spec), which always has a
    real, non-empty id and renders both fields unchanged."""
    if since is None:
        return None
    created_at, cursor_id = since
    _check_read_cursor(created_at, cursor_id)
    payload: dict[str, str] = {"created_at": created_at}
    if cursor_id:
        payload["id"] = cursor_id
    return payload


_TUPLE_ID_HEX = re.compile(r"[0-9a-fA-F]{64}")
#: The shape the engine's ``OffsetDateTime.parse`` accepts for a cursor ``created_at``:
#: date, ``T``, time (seconds optional, as Java's own rendering drops a zero seconds),
#: and a REQUIRED offset (``Z`` or ``+hh:mm``). Python's ``fromisoformat`` alone also
#: takes a naive time, a date alone and a space separator, which the engine refuses.
_CURSOR_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(?:[Zz]|[+-]\d{2}:\d{2})"
)


def _check_read_cursor(created_at: str, cursor_id: str) -> None:
    """Refuse a malformed ``(created_at, id)`` read cursor before sending
    (bead nexus-o9gt2). The pair is a position in a subspace, copied from
    a row a prior read returned (``created_at`` and ``id``); a hand-typed
    value used to reach the engine and come back as the JDK's raw
    ``HTTP 400: string length not even: 1``. An empty ``cursor_id`` is the
    per-subscriber watermark sentinel (see :func:`_since_payload`) and is
    not checked."""
    if cursor_id and not _TUPLE_ID_HEX.fullmatch(cursor_id):
        raise SchemaViolationError(
            f"field 'since_id': {cursor_id!r} is not a tuple id; it must be the 64-hex-character "
            "'id' of a row from a prior read, paired with that row's 'created_at' as since_created_at"
        )
    try:
        if not _CURSOR_TIMESTAMP.fullmatch(created_at):
            raise ValueError(created_at)
        datetime.fromisoformat(created_at.replace("Z", "+00:00").replace("z", "+00:00"))
    except (ValueError, TypeError):
        raise SchemaViolationError(
            f"field 'since_created_at': {created_at!r} is not a timestamp with a UTC offset "
            "(e.g. 2026-10-21T00:00:00Z); it must be the 'created_at' of a row from a prior read, "
            "paired with that row's 'id' as since_id"
        ) from None


# ── HttpTupleStore ──────────────────────────────────────────────────────────


def _add_order(payload: dict[str, Any], order: str) -> None:
    """Validate *order* and put it on the wire when it is not the default.

    ``"asc"`` adds nothing, so an ascending request is byte-identical to what
    every released client sent and an engine that predates the field is never
    handed an unknown key it does not need."""
    if order not in ("asc", "desc"):
        raise ValueError(f'order must be "asc" or "desc", got {order!r}')
    if order == "desc":
        payload["order"] = "desc"


def _require_order_echo(response: Any, order: str) -> int | None:
    """A descending read is only trusted when the engine says it was one.

    The engine echoes ``"order": "desc"`` and the ``"limit"`` it ran with
    (TupleHandler, nexus-kp5q3); an engine that predates the field ignores the
    request key and answers ascending with neither. Returns the echoed limit
    for a descending read, None for an ascending one."""
    if order != "desc":
        return None
    body = response or {}
    limit = body.get("limit")
    if body.get("order") != "desc" or not isinstance(limit, int) or isinstance(limit, bool):
        raise DescendingReadUnsupportedError(
            "the engine did not echo order=desc and its limit: it predates descending "
            "tuple reads and answered oldest-first"
        )
    return limit


@dataclass(frozen=True)
class NewestRead:
    """One descending ``rd`` (nexus-kp5q3): the engine's newest-first page and
    the row limit it ran with.

    ``limit`` is *n* clamped to the engine's read cap. A page shorter than
    ``limit`` means the subspace ran out (every matching row is in it); a page
    exactly ``limit`` long while *n* asked for more was trimmed by the cap, so
    older matching rows may exist."""

    rows: list[TupleRow]
    limit: int


class HttpTupleStore(RawHandleGuardMixin, RefreshableHttpStoreMixin):
    """RDR-205 Linda tuple-space client over ``/v1/tuples``.

    On the ``HttpAspectQueue`` shape: constructor-injected like every
    other T2 domain store, delegating construction, credential/endpoint
    self-heal, and the HTTP transport itself wholesale to
    :class:`~nexus.db.t2._refreshable_client.RefreshableHttpStoreMixin`.
    The local ``_post``/``_get`` overrides below stay LOCAL (not a
    straight inherit) for the same reason ``HttpAspectQueue``'s do: every
    method in this class calls ``self._post``/``self._get`` with a SHORT
    path suffix (e.g. ``"/out"``) — the ``/v1/tuples`` prefix is
    store-specific routing, not part of the mixin's shared contract —
    and they additionally apply the 8 KB pre-send guard and the typed-
    error mapping described in the module docstring. Every actual HTTP
    round-trip still goes through the inherited, self-healing
    ``super()._post``/``_get`` (``RefreshableHttpStoreMixin._send``),
    never ``self._client`` directly.
    """

    # ── Session header (nexus-ztwp4, F3 step 2) ──────────────────────────────

    #: The session token the engine last rejected (a headered 401 whose headerless
    #: retry succeeded), as ``(sha256, monotonic time)``, per ``(endpoint, data
    #: token)``. That token is not sent again to that endpoint under that data
    #: token until ``NX_T1_SESSION`` changes or :data:`_REJECTED_SESSION_TTL_S`
    #: passes. PROCESS-wide, on the class (nexus-z1xox): the MCP channel waiter
    #: and every MCP tool open a fresh ``T2Database`` (so a fresh store) per call
    #: (``mcp_infra.t2_ctx``), and a memo held on the instance died with it,
    #: re-sending the rejected token and logging ``tuple_session_header_dropped``
    #: on every waiter tick. Keyed by endpoint and data token because the data
    #: token names the tenant: one tenant's rejection (AuthFilter's
    #: ``cross_tenant_session``) never suppresses another tenant's valid token. The
    #: TTL bounds a rejection with another cause (a replica that has not seen the
    #: token yet) to one re-probe per window. One writer path (``_request_once``,
    #: via ``HttpTupleStore`` explicitly); the lock makes the first-rejection test
    #: atomic. Hashes only, never a token.
    _rejected_sessions: dict[tuple[str, str], tuple[str, float]] = {}
    _rejected_session_lock: threading.Lock = threading.Lock()

    def _auth_headers(self) -> dict[str, str]:
        """The mixin's headers plus ``X-Nexus-T1-Session`` when ``NX_T1_SESSION``
        is set, is printable ASCII without whitespace, and is not the token the
        engine last rejected. Read per request (the T1 handoff swaps the env on
        ``/clear``), and added here per request, never on the shared T2 client's
        defaults, which nine stores ride.

        Pure: it reads the drop flag and the memo and changes nothing. The mixin
        calls it once per HTTP round trip; whether a failed request carried the
        header is answered from ``exc.request.headers``, not from here."""
        headers = super()._auth_headers()
        if _drop_session_header.get():
            return headers
        token = self._session_token()
        if token:
            headers[_HEADER_T1_SESSION] = token
        return headers

    def _session_token(self) -> str:
        """The ``NX_T1_SESSION`` token a request would send now: set, printable ASCII without whitespace, and not the token the
        engine last rejected; "" otherwise."""
        token = os.environ.get(_SESSION_ENV, "").strip()
        if token and _HEADER_TOKEN_RE.fullmatch(token) and _token_hash(token) != self._current_rejected_hash():
            return token
        return ""

    #: How many requests this store resent without the session header after a 401 (see :meth:`_request_once`). A caller that
    #: writes a row it wants stamped compares it before and after the write to learn whether the stamp was lost on the way.
    headerless_retries: int = 0

    @property
    def identity_dropped_resends(self) -> int:
        """How many sends this process resent without their RDR-253 identity token after a 401 (``token_header``'s resend,
        process-wide, not per store). Read before and after a write, like :attr:`headerless_retries`."""
        from nexus.identity import token_header  # noqa: PLC0415 -- deferred: leaf import cost

        return token_header.dropped_resends()

    def session_stamps(self) -> bool:
        """Whether a write made now would carry a usable ``NX_T1_SESSION`` token as the session header."""
        return bool(self._session_token())

    def would_stamp(self) -> bool:
        """Whether a write made now carries something the engine stamps a sender session from: a usable ``NX_T1_SESSION``
        token, or the RDR-253 identity token. A hint from what the client would send; the write's response does not say what
        the engine stamped."""
        return self.session_stamps() or self.identity_stamps()

    def identity_stamps(self) -> bool:
        """Whether an RDR-253 identity token rides this process's requests (so a write is stamped with that identity's session
        even when the session header is dropped)."""
        from nexus.identity import token_header  # noqa: PLC0415 -- deferred: leaf import cost

        try:
            return bool(token_header.identity_headers())
        except Exception:  # noqa: BLE001 -- a hint about the stamp never fails a caller
            return False

    def _rejected_memo_key(self) -> tuple[str, str]:
        """The memo's scope: this store's endpoint and a hash of its data token."""
        return (str(getattr(self, "_base_url", "") or ""), _token_hash(self._token or ""))

    def _current_rejected_hash(self) -> str | None:
        """The rejected session-token hash in force for this store, or None once
        none was recorded or its :data:`_REJECTED_SESSION_TTL_S` window passed."""
        entry = HttpTupleStore._rejected_sessions.get(self._rejected_memo_key())
        if entry is None or _monotonic() - entry[1] >= _REJECTED_SESSION_TTL_S:
            return None
        return entry[0]

    def _request_once(self, method: str, path: str, **kwargs: Any) -> Any:
        """One round trip. AuthFilter 401s any request whose session header is
        present but not live, on every route, and its body does not say which
        credential failed. A tuple write must not fail for a stale session, so a
        401 to a request that carried the header (read off ``exc.request``) is
        retried ONCE without it, before the mixin's data-token re-mint path sees
        the 401. If that retry succeeds under the same data token, the session
        token was the culprit: it is remembered by hash and not sent again until ``NX_T1_SESSION`` changes. A
        401 that survives the drop is the data token's and goes down that path
        unchanged, with no memo."""
        try:
            return super()._request_once(method, path, **kwargs)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 401 or _HEADER_T1_SESSION not in exc.request.headers:
                raise
            rejected = _token_hash(exc.request.headers[_HEADER_T1_SESSION])
            reset = _drop_session_header.set(True)
            try:
                result = super()._request_once(method, path, **kwargs)
            finally:
                _drop_session_header.reset(reset)
            self.headerless_retries += 1
            # The retry proves the session token was the culprit only if it went
            # out under the same data token as the failed request: a concurrent
            # re-mint between the two would make a live session token look
            # rejected. A changed bearer sets no memo (conservative; the header
            # is simply sent again next call).
            if exc.request.headers.get("Authorization") != f"Bearer {self._token}":
                return result
            with HttpTupleStore._rejected_session_lock:
                first = self._current_rejected_hash() != rejected
                HttpTupleStore._rejected_sessions[self._rejected_memo_key()] = (rejected, _monotonic())
            # Never the token or its hash; INFO once per token per memo window,
            # DEBUG for a repeat (two in-flight calls that both sent it before
            # either memoised it). pid names which process is logging.
            (_log.info if first else _log.debug)(
                "tuple_session_header_dropped", method=method, path=path,
                pid=os.getpid(),
            )
            return result

    # ── Internal transport (route prefix + 8 KB guard + typed errors) ───────

    def _post(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        idempotent: bool = True,
        mutates: bool = True,
        timeout: float | None = None,
    ) -> Any:
        _check_request_size(payload)
        try:
            if timeout is not None:
                return super()._post(
                    f"{_ROUTE_PREFIX}{path}", payload,
                    idempotent=idempotent, mutates=mutates, timeout=timeout,
                )
            return super()._post(
                f"{_ROUTE_PREFIX}{path}", payload, idempotent=idempotent, mutates=mutates,
            )
        except httpx.HTTPStatusError as exc:
            _raise_typed(exc)

    def _get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        idempotent: bool = True,
        timeout: float | None = None,
    ) -> Any:
        q = {k: str(v) for k, v in (params or {}).items() if v is not None}
        try:
            return super()._get(f"{_ROUTE_PREFIX}{path}", q, idempotent=idempotent, timeout=timeout)
        except httpx.HTTPStatusError as exc:
            _raise_typed(exc)

    # ── out ───────────────────────────────────────────────────────────────

    def out(
        self,
        subspace: str,
        keys: dict[str, str],
        dims: dict[str, str] | None = None,
        body: str | None = None,
        *,
        nonce: str | None = None,
        ttl_seconds: int | None = None,
        delay_s: int | None = None,
        mode: str | None = None,
    ) -> str:
        """Write a tuple. Idempotent by construction (RDR-205 §Technical
        Design "Operations"): the id is derived from the template's
        ``id_from`` fields only, so a retry across the deploy gap lands
        on the SAME tuple. Returns the tuple id, lowercase hex.

        Pre-checks (bead nexus-r7xao): ``subspace``, every ``keys``/``dims``
        value, ``nonce`` and ``body`` against their RDR-205 limits, mirroring
        the engine's own checks (the GLOBAL body cap only — a template's own
        lower ``max_body_bytes`` is engine-side knowledge this client has no
        copy of, so a body under this cap can still be refused engine-side).

        *delay_s* and *mode* (RDR-235 E1/E4, engine-service-v0.1.169, the
        client floor): each is sent only when set, so an unset call is
        byte-identical to what it was. *delay_s* is a whole number of
        seconds before the tuple becomes claimable. *mode* is ``"replace"``
        or None; use :meth:`out_replace` to also get the engine's outcome.
        An engine that predates a field would ignore it and answer 200, so
        this method does not guess: the floor bump is what guarantees the
        engine knows both.
        """
        return self._out_raw(
            subspace, keys, dims, body, nonce, ttl_seconds, delay_s, mode,
        )["id"]

    def out_replace(
        self,
        subspace: str,
        keys: dict[str, str],
        dims: dict[str, str] | None = None,
        body: str | None = None,
        *,
        nonce: str,
        ttl_seconds: int | None = None,
        delay_s: int | None = None,
    ) -> tuple[str, str]:
        """``out`` with ``mode="replace"`` (RDR-235 E4): returns ``(id, outcome)``
        where *outcome* is ``created``, ``replaced`` or ``dirtied``. Only valid
        on an ``id_from: keys+nonce`` template (the engine answers 400
        otherwise), so *nonce* is required.

        An answer with no ``outcome`` means the engine ran a plain out: it
        predates the field and ignored ``mode``. That is refused here, loud,
        instead of returned as a replace that did not happen."""
        if not nonce:
            raise ValueError("nonce must not be empty: mode=replace is for keys+nonce templates")
        r = self._out_raw(
            subspace, keys, dims, body, nonce, ttl_seconds, delay_s, "replace",
        )
        outcome = r.get("outcome")
        if not outcome:
            raise RuntimeError(
                "the engine answered a mode=replace out with no 'outcome': it "
                "predates RDR-235 E4 (engine-service-v0.1.169) and ran a plain out; "
                "converge the engine to the version this client requires"
            )
        return r["id"], outcome

    def _out_raw(
        self,
        subspace: str,
        keys: dict[str, str],
        dims: dict[str, str] | None,
        body: str | None,
        nonce: str | None,
        ttl_seconds: int | None,
        delay_s: int | None,
        mode: str | None,
    ) -> dict[str, Any]:
        if not subspace:
            raise ValueError("subspace must not be empty")
        # RDR-252 (nexus-igea9): an ack of a develop red names its poster by identity id, whatever the caller typed.
        dims = ci_ack.stamp_ack_from(subspace, dims)
        _check_field_size("subspace", subspace, _MAX_SUBSPACE_BYTES)
        for k, v in (keys or {}).items():
            _check_field_size(f"keys.{k}", v, _MAX_FIELD_VALUE_BYTES)
        for k, v in (dims or {}).items():
            _check_field_size(f"dims.{k}", v, _MAX_FIELD_VALUE_BYTES)
        _check_field_size("nonce", nonce, _MAX_NONCE_BYTES)
        _check_field_size("body", body, _MAX_BODY_BYTES)
        if mode is not None and mode != "replace":
            raise ValueError(f"mode must be 'replace' or None, got {mode!r}")
        _check_whole_seconds("delay_s", delay_s)
        payload: dict[str, Any] = {"subspace": subspace, "keys": keys or {}}
        if dims:
            payload["dims"] = dims
        if body is not None:
            payload["body"] = body
        if nonce is not None:
            payload["nonce"] = nonce
        if ttl_seconds is not None:
            payload["ttl_seconds"] = ttl_seconds
        if delay_s is not None:
            payload["delay_s"] = delay_s
        if mode is not None:
            payload["mode"] = mode
        return self._post("/out", payload)

    # ── rd / rdp ──────────────────────────────────────────────────────────

    def rd(
        self,
        subspace: str,
        keys_pattern: dict[str, str] | None = None,
        *,
        n: int = 1,
        since: tuple[str, str] | None = None,
        timeout_s: int = 0,
        order: str = "asc",
    ) -> list[TupleRow]:
        """Non-destructive read. Blocks up to *timeout_s* seconds
        (capped by the engine, CA 3) when nothing matches immediately;
        ``timeout_s=0`` (default) never blocks.

        *order* ``"desc"`` (nexus-kp5q3) returns the NEWEST *n* rows after
        *since*, newest first, so a subspace larger than the engine's read cap
        yields its real tail; ``"asc"`` (default) is the oldest *n*, oldest
        first, and sends no ``order`` field at all. Raises
        :class:`DescendingReadUnsupportedError` when the engine did not echo a
        descending read.
        """
        rows, _ = self._rd_request(subspace, keys_pattern, n, since, timeout_s, order)
        return rows

    def rd_newest(
        self,
        subspace: str,
        keys_pattern: dict[str, str] | None = None,
        *,
        n: int = 1,
        since: tuple[str, str] | None = None,
        timeout_s: int = 0,
    ) -> NewestRead:
        """:meth:`rd` with ``order="desc"``, returning the engine's echoed row
        limit with the page (see :class:`NewestRead`). Raises
        :class:`DescendingReadUnsupportedError` on an engine without
        descending reads."""
        rows, limit = self._rd_request(subspace, keys_pattern, n, since, timeout_s, "desc")
        assert limit is not None  # _require_order_echo raised otherwise
        return NewestRead(rows=rows, limit=limit)

    def rd_from(
        self,
        subspace: str,
        keys_pattern: dict[str, str] | None = None,
        *,
        n: int = 1,
        start: tuple[str, str],
        through: tuple[str, str] | None = None,
    ) -> list[TupleRow]:
        """The row *start* names (its own ``(created_at, id)``) and the rows
        after it, oldest first, at most *n*; with *through*, they stop at that
        row, inclusive, and more than *n* rows up to it is an error, not a short
        read (nexus-1d6pz.11.2). A board notice announces posts that
        need not be consecutive in the subspace (a row that committed late, or
        a claimed or dead row the announce skipped, can sort between them), so
        its read is bounded by its first and last posts, not by a count.

        The engine's cursor is exclusive and it has no read by id, so this
        starts the cursor at ``(start created_at, the smallest id)`` and drops
        any row ordered before *start*. Raises :class:`LookupError` when
        *start* or *through* is not in the subspace (expired, consumed, or not
        a row of it): never a silent start at the next row."""
        check_from_read(n, start, through)
        target = (_parse_row_time(start[0]), start[1].lower())
        end = (_parse_row_time(through[0]), through[1].lower()) if through is not None else None
        cursor: tuple[str, str] = (start[0], "0" * 64)
        out: list[TupleRow] = []
        reached_end = False
        while len(out) < n and not reached_end:
            page = self.rd(subspace, keys_pattern, n=_FROM_PAGE, since=cursor)
            if not page:
                break
            for row in page:
                if not row.created_at:
                    continue  # cannot be ordered against start; the engine always sends it
                key = (_parse_row_time(row.created_at), row.id.lower())
                if key < target:
                    continue
                if not out and key != target:
                    raise LookupError(_not_in(start, subspace))
                if end is not None and key > end:
                    raise LookupError(_not_in(through, subspace))  # type: ignore[arg-type]
                out.append(row)
                if end is not None and key == end:
                    reached_end = True
                    break
                if len(out) == n:
                    break
            cursor = (page[-1].created_at or cursor[0], page[-1].id)
        if not out:
            raise LookupError(_not_in(start, subspace))
        if end is not None and not reached_end:
            if len(out) < n:
                raise LookupError(_not_in(through, subspace))  # type: ignore[arg-type]
            raise SchemaViolationError(
                f"more than n={n} rows lie from the 'from' row to the 'through' row in {subspace}; "
                "raise n, or read on with since_created_at/since_id from the last row returned"
            )
        return out

    def _rd_request(
        self,
        subspace: str,
        keys_pattern: dict[str, str] | None,
        n: int,
        since: tuple[str, str] | None,
        timeout_s: int,
        order: str,
    ) -> tuple[list[TupleRow], int | None]:
        if not subspace:
            raise ValueError("subspace must not be empty")
        _check_field_size("subspace", subspace, _MAX_SUBSPACE_BYTES)
        _check_pattern_sizes(keys_pattern)
        payload: dict[str, Any] = {"subspace": subspace, "n": n}
        if keys_pattern:
            payload["keys_pattern"] = keys_pattern
        since_body = _since_payload(since)
        if since_body is not None:
            payload["since"] = since_body
        if timeout_s:
            payload["timeout_s"] = timeout_s
        _add_order(payload, order)
        req_timeout = timeout_s + _PARK_TIMEOUT_MARGIN_S if timeout_s > 0 else None
        r = self._post("/rd", payload, mutates=False, timeout=req_timeout)
        limit = _require_order_echo(r, order)
        return [_body_to_tuple_row(t) for t in (r or {}).get("tuples", [])], limit

    def rdp(
        self,
        subspace: str,
        keys_pattern: dict[str, str] | None = None,
        *,
        n: int = 1,
        since: tuple[str, str] | None = None,
        order: str = "asc",
    ) -> list[TupleRow]:
        """Non-destructive, non-blocking probe read. *order* is :meth:`rd`'s."""
        if not subspace:
            raise ValueError("subspace must not be empty")
        _check_field_size("subspace", subspace, _MAX_SUBSPACE_BYTES)
        _check_pattern_sizes(keys_pattern)
        payload: dict[str, Any] = {"subspace": subspace, "n": n}
        if keys_pattern:
            payload["keys_pattern"] = keys_pattern
        since_body = _since_payload(since)
        if since_body is not None:
            payload["since"] = since_body
        _add_order(payload, order)
        r = self._post("/rdp", payload, mutates=False)
        _require_order_echo(r, order)
        return [_body_to_tuple_row(t) for t in (r or {}).get("tuples", [])]

    # ── in_ / inp ─────────────────────────────────────────────────────────

    def in_(
        self,
        subspace: str,
        keys_pattern: dict[str, str],
        *,
        claimant: str,
        lease_s: int,
        timeout_s: int = 0,
    ) -> tuple[TupleRow, str] | None:
        """Destructive (claiming) read. Spelled ``in_`` — ``in`` is a
        Python keyword. Blocks up to *timeout_s* seconds when nothing
        matches immediately; ``timeout_s=0`` (default) never blocks.
        Returns ``(row, claim_id)`` on a claim, ``None`` on a probe miss.
        """
        if not subspace:
            raise ValueError("subspace must not be empty")
        if not claimant:
            raise ValueError("claimant must not be empty")
        _check_field_size("subspace", subspace, _MAX_SUBSPACE_BYTES)
        _check_field_size("claimant", claimant, _MAX_CLAIMANT_BYTES)
        _check_pattern_sizes(keys_pattern)
        payload: dict[str, Any] = {
            "subspace": subspace,
            "keys_pattern": keys_pattern or {},
            "claimant": claimant,
            "lease_s": lease_s,
        }
        if timeout_s:
            payload["timeout_s"] = timeout_s
        req_timeout = timeout_s + _PARK_TIMEOUT_MARGIN_S if timeout_s > 0 else None
        r = self._post("/in", payload, timeout=req_timeout)
        return self._claim_from_response(r)

    def inp(
        self,
        subspace: str,
        keys_pattern: dict[str, str],
        *,
        claimant: str,
        lease_s: int,
    ) -> tuple[TupleRow, str] | None:
        """Destructive (claiming) probe — never blocks."""
        if not subspace:
            raise ValueError("subspace must not be empty")
        if not claimant:
            raise ValueError("claimant must not be empty")
        _check_field_size("subspace", subspace, _MAX_SUBSPACE_BYTES)
        _check_field_size("claimant", claimant, _MAX_CLAIMANT_BYTES)
        _check_pattern_sizes(keys_pattern)
        payload: dict[str, Any] = {
            "subspace": subspace,
            "keys_pattern": keys_pattern or {},
            "claimant": claimant,
            "lease_s": lease_s,
        }
        r = self._post("/inp", payload)
        return self._claim_from_response(r)

    @staticmethod
    def _claim_from_response(r: dict[str, Any] | None) -> tuple[TupleRow, str] | None:
        if not r or r.get("tuple") is None:
            return None
        return (_body_to_tuple_row(r["tuple"]), r.get("claim_id"))

    # ── ack / nack ────────────────────────────────────────────────────────

    def ack(
        self, claim_id: str, claimant: str, reply: ReplySpec | None = None,
    ) -> str | None:
        """Consume the claimed row; the row is invisible to ``rd``/``in_``
        after this. Returns the reply's tuple id when *reply* was written,
        else ``None``.

        Additive (RDR-206): before this, ``ack`` posted ``/ack`` and
        discarded the response, so every existing caller keeps seeing
        ``None`` and every existing request keeps its exact wire shape.

        With *reply*, the engine writes it as it consumes the request, in
        one transaction, and sets the reply's nonce to ``hex(request tuple
        id)`` -- see :class:`~nexus.db.t2.records.ReplySpec` for why the
        spec carries no nonce of its own. A reply whose target cannot be
        resolved (``UnknownSubspace``) or resolves to a keys-only template
        (``SchemaViolation``) is refused BEFORE the transaction opens, so
        the request is left still claimed and still ackable by the same
        claimant -- a refused reply is not a half-consumed request.

        The 8 KB pre-send guard measures the SERIALISED request, so a reply
        body can push an ack over a cap a bare ack could never reach; that
        raises :class:`RequestTooLargeError` before anything is sent. A
        reply field over its OWN RDR-205 limit (body over 4096 bytes, a key
        or dim value over 256) raises :class:`TooLargeError` before that,
        for the same reason (bead nexus-r7xao).
        """
        if not claim_id:
            raise ValueError("claim_id must not be empty")
        if not claimant:
            raise ValueError("claimant must not be empty")
        _check_field_size("claim_id", claim_id, _MAX_CLAIM_ID_BYTES)
        _check_field_size("claimant", claimant, _MAX_CLAIMANT_BYTES)
        reply = ci_ack.stamp_ack_reply(reply)  # an ack of a develop red riding on a reply names its poster by identity
        if reply is not None:
            _check_field_size("reply.subspace", reply.subspace, _MAX_SUBSPACE_BYTES)
            for k, v in (reply.keys or {}).items():
                _check_field_size(f"reply.keys.{k}", v, _MAX_FIELD_VALUE_BYTES)
            for k, v in (reply.dims or {}).items():
                _check_field_size(f"reply.dims.{k}", v, _MAX_FIELD_VALUE_BYTES)
            _check_field_size("reply.body", reply.body, _MAX_BODY_BYTES)
        payload: dict[str, Any] = {"claim_id": claim_id, "claimant": claimant}
        if reply is not None:
            payload["reply"] = reply.to_payload()
        r = self._post("/ack", payload) or {}
        reply_id = r.get("reply_id")
        if reply is not None and not reply_id:
            raise ReplyNotWrittenError(
                "the engine acked without writing the reply: the request "
                f"claimed by {claimant!r} HAS BEEN CONSUMED and the reply to "
                f"{reply.subspace!r} was NOT written. Do not retry the ack — "
                "the claim is gone and a retry answers ClaimNotFound. The "
                "engine predates RDR-206 ack-with-reply (it returned no "
                "reply_id); re-send the reply with out() if it still "
                "matters, or converge the engine to the version this client "
                "requires."
            )
        return reply_id

    def renew(self, claim_id: str, claimant: str, lease_s: int) -> datetime:
        """Extend a live claim's lease. Returns the engine's new
        ``lease_until`` as an aware :class:`~datetime.datetime`.

        RETURNS WHAT THE ENGINE SAID; never recomputes it. Two ceilings
        apply and they are different rules: a *lease_s* above the
        template's ``max_lease_seconds`` is REFUSED with
        :class:`LeaseTooLongError`, while a duration inside that cap is
        silently CLIPPED to the tuple's own expiry (the engine applies
        ``least(candidate, expires_at)`` in SQL against the live row). So
        the returned instant can be EARLIER than ``now + lease_s``, and a
        client that computed it locally would look like a harmless
        optimisation while disagreeing with the engine in exactly the
        window RDR-206 Phase 1's whole-phase review was about.

        Never touches ``attempts``, and is refused on a lapsed claim
        (:class:`ClaimNotFoundError`) rather than resurrecting it.

        Against an engine predating ``/renew`` the unknown route answers
        404 with ``{"error": "unknown tuples op: /renew"}`` (the route
        switch's default branch, verified at ``engine-service-v0.1.116``).
        The body DOES carry an ``error`` field; its value is simply not one
        of the fourteen recognised codes, so ``_raise_typed`` finds no class for
        it and re-raises the bare ``httpx.HTTPStatusError`` -- loud by
        design. A silent no-op here would let a caller believe its lease was
        extended while the claim lapses underneath it. (An earlier version
        of this docstring said the body carries no ``error`` field. Wrong
        about the body, right about the outcome, and the distinction matters
        to anyone changing ``_raise_typed``: it is the CODE LOOKUP that
        misses here, not the JSON parse.)
        """
        if not claim_id:
            raise ValueError("claim_id must not be empty")
        if not claimant:
            raise ValueError("claimant must not be empty")
        _check_field_size("claim_id", claim_id, _MAX_CLAIM_ID_BYTES)
        _check_field_size("claimant", claimant, _MAX_CLAIMANT_BYTES)
        r = self._post(
            "/renew",
            {"claim_id": claim_id, "claimant": claimant, "lease_s": lease_s},
        )
        return datetime.fromisoformat(r["lease_until"])

    def nack(
        self,
        claim_id: str,
        claimant: str,
        *,
        retry_after_s: int | None = None,
        dead: bool = False,
    ) -> None:
        """Release the claim; counts an attempt toward the template's
        ``max_attempts`` (dead-lettered at the cap).

        *retry_after_s* (RDR-235 E1) holds the task back for that many whole
        seconds on the database clock; *dead* (RDR-235 E4) dead-letters it at
        once, attempt counted, unless the row was replaced while claimed
        (nexus-7rwaj): the engine then requeues it with the new body and
        attempts reset to 0. Each is sent only when set, so a plain nack is
        byte-identical to what it was. They need engine-service-v0.1.169 or
        later (the client floor): an older engine ignores unknown keys and
        would run a plain nack, which is why the floor bump carries them."""
        if not claim_id:
            raise ValueError("claim_id must not be empty")
        if not claimant:
            raise ValueError("claimant must not be empty")
        _check_field_size("claim_id", claim_id, _MAX_CLAIM_ID_BYTES)
        _check_field_size("claimant", claimant, _MAX_CLAIMANT_BYTES)
        _check_whole_seconds("retry_after_s", retry_after_s)
        payload: dict[str, Any] = {"claim_id": claim_id, "claimant": claimant}
        if retry_after_s is not None:
            payload["retry_after_s"] = retry_after_s
        if dead:
            payload["dead"] = True
        self._post("/nack", payload)

    def release(self, claim_id: str, claimant: str) -> None:
        """End a live claim WITHOUT counting an attempt (RDR-211 Phase 1
        Step 1, bead nexus-rplay.2, Gap 4) -- a hand-back that is NOT a
        failure. Use :meth:`nack` instead when the work genuinely failed
        and should count toward the template's ``max_attempts``.

        Follows the exact pattern RDR-206 set for :meth:`renew`: no new
        typed error was needed, because the two this can raise --
        :class:`ClaimNotFoundError` (a claim that is no longer live) and
        :class:`ClaimOwnershipError` (a live claim held by a different
        claimant) -- already exist with their statuses from ``ack``/
        ``nack``/``renew``.

        Against an engine predating ``/release`` the unknown route answers
        404 with ``{"error": "unknown tuples op: /release"}`` (the route
        switch's default branch) -- the body's ``error`` field is not one
        of the fourteen recognised codes, so ``_raise_typed`` finds no class
        for it and re-raises the bare ``httpx.HTTPStatusError``, loud by
        design, exactly as :meth:`renew` behaves against the same old
        engine: a silent no-op here would let a caller believe a claim was
        returned to available while the engine quietly kept it live.
        """
        if not claim_id:
            raise ValueError("claim_id must not be empty")
        if not claimant:
            raise ValueError("claimant must not be empty")
        _check_field_size("claim_id", claim_id, _MAX_CLAIM_ID_BYTES)
        _check_field_size("claimant", claimant, _MAX_CLAIMANT_BYTES)
        self._post("/release", {"claim_id": claim_id, "claimant": claimant})

    # ── wait ──────────────────────────────────────────────────────────────

    def wait(self, specs: Sequence[WaitSpec], timeout_s: int) -> list[WaitResult]:
        """Multiplex ``rd`` over several subspaces in ONE parked call
        (RDR-211 Phase 1 Step 1, bead nexus-rplay.4): parks with NO
        claimant, so it takes one GLOBAL park slot regardless of how many
        subspaces *specs* names, unlike ``in_``'s per-claimant slot. A
        subspace with no match is simply ABSENT from the returned list,
        never present with an empty ``tuples``.

        Internal transport (RDR-211 Open Question 6, Sam's decision): the
        session's own MCP server lifespan waiter is its caller, and
        ``nx tuple wait`` (RDR-233, :mod:`nexus.tuple_wait`) for a
        session launched without the channel. There is no MCP tool for
        ``wait``.

        Refused BEFORE sending, client-side, with :class:`SchemaViolationError`
        -- the SAME class and reason the engine would refuse it with,
        server-side, past :data:`_MAX_WAIT_SPECS` (mirrors
        ``TupleRepository.MAX_WAIT_SUBSPACES``). Every ``subspace`` and
        ``keys_pattern`` value in *specs* is also checked against the
        RDR-205 per-field size limits first, exactly as :meth:`rd` checks
        its own.
        """
        if len(specs) > _MAX_WAIT_SPECS:
            raise SchemaViolationError(
                f"at most {_MAX_WAIT_SPECS} subspaces per wait, got {len(specs)} -- "
                "refused before sending"
            )
        payload_specs: list[dict[str, Any]] = []
        for spec in specs:
            if not spec.subspace:
                raise ValueError("subspace must not be empty")
            _check_field_size("subspace", spec.subspace, _MAX_SUBSPACE_BYTES)
            _check_pattern_sizes(spec.keys_pattern)
            entry: dict[str, Any] = {"subspace": spec.subspace, "n": spec.n}
            if spec.keys_pattern:
                entry["keys_pattern"] = spec.keys_pattern
            since_body = _since_payload(spec.since)
            if since_body is not None:
                entry["since"] = since_body
            if spec.announce is not None:
                announce: dict[str, Any] = {"interval_s": spec.announce.interval_s, "max": spec.announce.max}
                if spec.announce.subscriber is not None:
                    # bead nexus-q82tk: the per-subscriber stamp (boards). The
                    # engine caps the value at its claimant ceiling; checked
                    # here first, the same way subspace is.
                    _check_field_size("subscriber", spec.announce.subscriber, _MAX_CLAIMANT_BYTES)
                    announce["subscriber"] = spec.announce.subscriber
                if spec.announce.waiter is not None:
                    # bead nexus-rxuiq: the supersession token, same ceiling.
                    _check_field_size("waiter", spec.announce.waiter, _MAX_CLAIMANT_BYTES)
                    announce["waiter"] = spec.announce.waiter
                entry["announce"] = announce
            payload_specs.append(entry)
        payload: dict[str, Any] = {"subspaces": payload_specs}
        if timeout_s:
            payload["timeout_s"] = timeout_s
        req_timeout = timeout_s + _PARK_TIMEOUT_MARGIN_S if timeout_s > 0 else None
        r = self._post("/wait", payload, mutates=False, timeout=req_timeout)
        return [
            WaitResult(
                subspace=entry.get("subspace", ""),
                tuples=[_body_to_tuple_row(t) for t in entry.get("tuples", [])],
                subscriber=entry.get("subscriber"),
                superseded=bool(entry.get("superseded", False)),
            )
            for entry in (r or {}).get("results", [])
        ]

    # ── park_stats ────────────────────────────────────────────────────────

    def park_stats(self) -> ParkStats:
        """Engine-wide (never per-tenant) parked-call gauges (RDR-211
        Phase 1 Step 1, bead nexus-rplay.7) -- mirrors :meth:`registry`'s
        own lack of tenant scoping. Internal transport: a later ``nx
        doctor`` row bead is the one intended consumer.
        """
        r = self._get("/park_stats")
        return ParkStats(
            max_global=int(r.get("max_global", 0)),
            max_per_claimant=int(r.get("max_per_claimant", 0)),
            global_in_use=int(r.get("global_in_use", 0)),
            refused_global=int(r.get("refused_global", 0)),
            refused_claimant=int(r.get("refused_claimant", 0)),
            per_claimant=dict(r.get("per_claimant") or {}),
        )

    # ── registry / census ────────────────────────────────────────────────

    def registry(self, doc: bool = False) -> dict[str, Any]:
        """The boot-loaded template set: ``{digest, sources, templates: [...]}``.

        With *doc* true the request carries ``?doc=1`` and each template that
        declares one carries its ``doc`` block (RDR-239); the engine serves it
        only on that flag, so the hot callers see the response they always did.
        The digest is the same either way. An engine that predates the
        dictionary ignores the flag and serves no ``doc``.
        """
        return self._get("/registry", {"doc": "1"} if doc else None)

    def subspace_list(
        self,
        prefix: str | None = None,
        *,
        limit: int | None = None,
        after: str | None = None,
    ) -> list[SubspaceCensus] | tuple[list[SubspaceCensus], str | None]:
        """Concrete subspaces that exist, optionally filtered by *prefix*.

        With *limit* omitted (the default), this is the pre-paging call:
        every matching subspace, returned as a plain list -- byte-identical
        to the wire request and the Python return type this method has
        always had. Existing callers that never pass *limit* (``nx doctor``'s
        ``tuples.oldest_unclaimed`` row, which needs every claimable
        subspace) see no change at all.

        With *limit* given (a scalability research pass over this design addition 2, bead
        nexus-xapt8, additive), the response is instead a ``(rows,
        next_cursor)`` pair: *next_cursor* is ``None`` when every matching
        subspace fit in the page, else the subspace-name cursor for the next
        call's *after*. *limit* is capped server-side at the engine's own
        ``rd``/``rdp`` read ceiling (300 by default).
        """
        params: dict[str, Any] = {}
        if prefix:
            params["prefix"] = prefix
        if limit is not None:
            params["limit"] = limit
        if after:
            params["after"] = after
        r = self._get("/subspace_list", params)
        rows = [_body_to_census(c) for c in (r or {}).get("subspaces", [])]
        if limit is None:
            return rows
        return rows, (r or {}).get("next_cursor")

    def subspace_stats(
        self, subspace: str, *, timeout: float | None = None, single_shot: bool = False,
    ) -> SubspaceCensus:
        """The exact-name form of :meth:`subspace_list` for one subspace.

        *timeout* (RDR-235, additive): a per-request cap in seconds, for a
        caller that shares a longer-timeout client (the queue-depth hook shares
        the index run's). ``None`` sends the request exactly as before.

        *single_shot* (nexus-g6ic6): send the request ONCE. The default resends a
        ``ReadTimeout`` once and backs a gateway 503 off (and a 503 writes the box-wide
        gateway hold), so a census capped at *timeout* costs about twice the cap plus
        backoff when the table is slow, and an engine ``CensusTimeout`` (its own statement
        timeout; the engine is up) is retried as if it were a gateway fault. It rides the
        mixin's ``idempotent=False`` path, which keeps only the one 401 re-mint. The price:
        a connection error is not re-resolved and retried on this call. For a caller that
        would rather say "unknown" than wait."""
        if not subspace:
            raise ValueError("subspace must not be empty")
        r = self._get(
            "/subspace_stats", {"subspace": subspace}, timeout=timeout, idempotent=not single_shot,
        )
        return _body_to_census(r)
