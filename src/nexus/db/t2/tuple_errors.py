# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The RDR-205-family typed tuple-space client errors, one class per engine ``TupleException`` subtype.

Split out of ``http_tuple_store`` (nexus-mm7xj.6) to keep that file under its size cap.
``nexus.db.t2.http_tuple_store`` re-exports every name here, so ``from nexus.db.t2.http_tuple_store import
TupleError`` (and the rest) keeps working; ``TooLargeError`` stays in ``http_tuple_store`` because it also
subclasses ``RequestTooLargeError``, and is added to :data:`_ERROR_CLASSES_BY_CODE` there.
"""
from __future__ import annotations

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
