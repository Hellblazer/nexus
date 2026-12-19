# SPDX-License-Identifier: AGPL-3.0-or-later
"""The engine's typed-error ``reason`` vocabulary, as the client reads it.

A 4xx typed body from the engine carries a top-level ``reason``: a stable,
machine-readable discriminator, so a client never has to match the prose in
``error`` (nexus-bgvnx). The vocabulary and its rule live engine-side in
``HttpUtil.sendTypedDbError``'s javadoc; this module is the client's single
copy of the values, so a caller in ``corpus`` and one in ``db`` cannot drift.

A leaf module on purpose: ``db.http_vector_client`` and ``corpus`` each
import the other lazily to avoid a cycle, so a shared constant cannot live
in either.
"""
from __future__ import annotations

from typing import Any

#: A write or read naming a ``(tenant, collection)`` with no catalog row
#: (HTTP 422, ``UnregisteredCollectionException``). Also carries ``tenant``,
#: ``collection`` and ``remedy``.
UNREGISTERED_COLLECTION_REASON: str = "unregistered_collection"

#: ``upsert-chunks`` (or the since-retired ``store-put``) asked to write a chash with no live
#: manifest row in the collection (HTTP 422, RDR-223 Phase 3 Step 2). Also
#: carries ``unowned_count``, ``requested_count`` and ``unowned_chashes`` (a
#: sample of at most eight). The remedy is the combined write, never a retry.
OWNERLESS_CHUNK_WRITE_REASON: str = "ownerless_chunk_write"

#: ``POST /v1/vectors/gc/quarantine-restore`` could not take the collection's sweep
#: gate (or an owning document's index-run lock) inside its 2 s bound, or ran past its
#: statement bound (HTTP 503, nexus-wbfpw.49); the statement that tripped rolled back.
#: Also carries ``retry_after_seconds``, ``nothing_moved`` (False when an earlier
#: quarantine sibling of the call had already committed: each sibling is its own
#: transaction), ``audit_ids`` and ``moved_chashes`` (both empty when nothing
#: moved; nexus-wbfpw.55). Retryable: the same call may be sent
#: again. The route is a non-idempotent sweep route, so the client's gateway ladder
#: does not retry it on its own; the CLI reads this and says so.
QUARANTINE_RESTORE_BUSY_REASON: str = "quarantine_restore_busy"

#: A SQL quarantine mover (``POST /v1/vectors/gc/quarantine-orphans`` in its plain, bounded, floored and keyed forms) refused because a collection
#: that is not a quarantine collection bears the ``quarantine-<origin>`` name (HTTP 409, SQLSTATE 22023, nothing moved; nexus-p2m1x.39, RDR-229 P4.G).
#: Also carries ``error``, ``sqlstate``, ``detail`` (the engine's message, naming the row and the origin) and ``remedy``. Not retryable as it
#: stands: an operator frees the name (``nx collection rename --force-prefix-change``, or ``nx collection delete`` for a row that holds no
#: chunks; delete removes its chunks (if any), catalog documents, aspects, highlights and topics and its own quarantined copies), then the same call goes through. The engine picks the remedy by the store: before the RDR-229 P4.1 name-column drop (held, not yet
#: released) a rename does not free the name of a row that holds chunks, so the pre-drop remedy says what to do when the move then refuses again. The same reason covers the pre-drop movers' second refusal (round 4): chunks of ANOTHER live
#: collection still carry the sibling's name because a one-row rename keeps their name column; there a rename cannot free the name, and the ``remedy`` says to wait for the RDR-229 P4.1
#: name-column drop or delete the collection that holds them. A client does the same for either (nothing moved, apply the remedy, retry), so one reason serves both; ``remedy``
#: and ``detail`` tell them apart. The engine's ``QuarantineSiblingRefusalBody.REASON``.
QUARANTINE_SIBLING_NOT_QUARANTINE_REASON: str = "quarantine_sibling_not_quarantine"

#: A re-home or rename across embedding models: the collection's chunks would
#: move to a collection of another model (HTTP 409, RDR-225). Re-modelling a
#: collection is a cross-model migration, never a rename.
COLLECTION_MODEL_MISMATCH_REASON: str = "collection_model_mismatch"

#: A write (a chunk write: ``upsert-chunks``, or the combined ``manifest/write_many`` /
#: ``append`` / ``append_many``; or, since nexus-i15oc, a taxonomy, aspect, highlight
#: or aspect-queue write) named a collection whose catalog row carries
#: ``superseded_by`` (HTTP 409, nexus-mp8ys). The body repeats the value in
#: ``error`` and also carries ``message``, ``collection`` and ``superseded_by``
#: (the successor). Never retryable, and NOT the ``unregistered_collection`` 422
#: on purpose: a register-and-retry would revive the retired name. Only an
#: explicit registration revives a name.
COLLECTION_SUPERSEDED_REASON: str = "collection_superseded"

#: A request named a retired collection that has no live successor (HTTP 409, RDR-229 R7): its successor was deleted, so the row names no
#: collection to go to. The body keeps ``error`` ``collection_superseded`` and carries ``collection`` and ``collection_id`` but no
#: ``superseded_by`` and no ``successor_collection_id``; nothing the client holds can be redirected, so it is never retried.
RETIRED_NO_SUCCESSOR_REASON: str = "retired_no_successor"

#: A collection route was given a ``collection_id`` no row of the tenant has (HTTP 404, RDR-229 P3.5a). Also carries
#: ``collection_id`` (the id sent). The id of a retired row (a rename's or supersede's tombstone) is the 409
#: ``collection_superseded`` instead, on every route (linda's D3 ruling). A label with no row keeps the
#: ``unregistered_collection`` 422; this reason is for id input only.
UNKNOWN_COLLECTION_ID_REASON: str = "unknown_collection_id"

#: A collection route resolved a ``collection_id`` to a registry row of another id (HTTP 500, RDR-229 P3.5a): a registry
#: inconsistency, an engine defect. Also carries ``collection_id`` (the id sent) and ``resolved_collection_id``. Not a caller
#: mistake and not retryable. The same reason answers HTTP 409 when a request sent BOTH an id and a label and, by the time of the
#: write, the row of the id no longer bears that label: the body then carries ``collection_id``, ``requested_label`` and
#: ``current_label``. (A request by id alone is never refused for its label: the id is the identity, and a rename that lands between
#: the route boundary and the write changes nothing about where the write goes.)
COLLECTION_ID_MISMATCH_REASON: str = "collection_id_mismatch"

#: A catalog rename reached the one-row regime (the gate 3 latch row exists and the rename readiness is complete) with no one-row
#: rename to run (HTTP 409, RDR-229 P3.5a): the engine refuses rather than rewrite name columns the one-row regime's keys depend
#: on. Nothing was renamed.
RENAME_PATH_MISMATCH_REASON: str = "rename_path_mismatch"

#: A catalog rename or a collection supersede could not lock its registry row within 10 s because writers still held it (HTTP 503,
#: RDR-229 P3.5a), with ``Retry-After`` and ``retry_after_seconds``. Nothing was changed; retry shortly. Also what the unbounded gc routes answer after 25 s when a rename or supersede holds the collection's registry row (quarantine-orphans, restore-rereferenced, expire-quarantine); ingest writers have no such bound.
RENAME_BUSY_REASON: str = "rename_busy"

#: A per-store ``rename_collection`` route (chash, taxonomy, telemetry, aspects, highlights) in the one-row regime, where it is a
#: no-op because the registry rename has moved the label, found that the registry did not (HTTP 409, RDR-229 P3.5a): the new
#: label is not a live registry row, or the old one still is. Rename the collection in the registry first. Nothing was changed.
RENAME_NOT_IN_REGISTRY_REASON: str = "rename_not_in_registry"

#: ``POST /v1/catalog/collections/delete`` by a label that more than one live row holds (HTTP 409, RDR-229 P3.5a). Also carries
#: ``collection_ids``; the delete by ``collection_id`` removes one of them.
COLLECTION_LABEL_AMBIGUOUS_REASON: str = "collection_label_ambiguous"

#: ``POST /v1/vectors/gc/restore-rereferenced`` (bounded or not) or ``POST /v1/vectors/gc/quarantine-restore``, from the collection-id
#: latch (gate 3), named quarantined chunks tagged with the origin's label whose ``origin_collection_id`` is the JSON null marker: an
#: origin that had no registry row, or no longer has one, when they were quarantined (HTTP 409, RDR-229 P3.7). Also carries ``label``
#: (the origin) and ``rows`` (how many chunks carry the marker). The whole call is refused before anything moves, id-matched chunks
#: of the same call included, and the chunks stay quarantined. Never retryable as sent: restore the other chunks by naming only
#: them, and re-register the origin or let the quarantine expire for the marked ones.
RESTORE_ORIGIN_UNREGISTERED_REASON: str = "restore_origin_unregistered"

#: A register or revive (upsert), a supersede successor, a rename target or a single-form per-collection import named a label that is RESERVED: a
#: collection renamed away from it by the one-row rename still has rows in the name-keyed tables that carry it, until the P4.1
#: cleanup drops the name columns (HTTP 409, RDR-229 P3.7; the engine's ``HttpUtil.LABEL_RESERVED_REASON``). Also carries ``error`` and ``label``.
#: Nothing was written. Never retryable: pick another label, or rename the collection that was renamed away back to it.
LABEL_RESERVED_REASON: str = "label_reserved"

#: A chunk write named a metadata key outside the CHUNK key set, in a collection outside the ``quarantine-``
#: prefix (HTTP 422, RDR-236 Phase 4, nexus-6pfgb.66). Answered on ``upsert-chunks``,
#: ``update-metadata`` and the combined manifest writes ``append``, ``append_many`` and ``write_many``. Also carries
#: ``route``, ``collection``, ``collection_id``, ``refused`` (a list of ``{key, class, home}``: the class is DOCUMENT,
#: POSITION, LEGACY or UNKNOWN, the home says where the value lives instead), ``refused_chunks`` and ``requested_count``.
#: Never retryable: the same body is refused again. The remedy is in the writer, which stops sending the key.
CHUNK_METADATA_KEY_REFUSED_REASON: str = "chunk_metadata_key_refused"

#: A write naming an embedding model registered nowhere (HTTP 422, RDR-225).
UNREGISTERED_EMBEDDING_MODEL_REASON: str = "unregistered_embedding_model"

#: A registered model whose partition was never created (HTTP 500, RDR-225):
#: an engine invariant, not a caller mistake.
MODEL_PARTITION_MISSING_REASON: str = "model_partition_missing"

#: PostgreSQL found no tenant partition for the row (HTTP 500, RDR-225): an
#: engine invariant, not a caller mistake.
TENANT_PARTITION_MISSING_REASON: str = "tenant_partition_missing"

#: A first token for a tenant waited on partition-creation locks past its
#: bound and issued nothing (HTTP 503 with ``Retry-After``, RDR-225).
#: Retryable: the same call may be sent again.
TENANT_CREATION_BUSY_REASON: str = "tenant_creation_busy"

#: ``POST /v1/catalog/collections/delete`` named a collection a re-embed job in a non-terminal state (planned, running, paused,
#: cutover or failed) holds as its source or its target (HTTP 409, RDR-229 P3.5a row 14). Also carries ``error``, ``collection``
#: and ``job_id``. Nothing was removed. Retry once the job is done, or after ``nx collection re-embed --abort JOB``.
COLLECTION_BUSY_REASON: str = "collection_busy"

#: A collection rename (``POST /v1/catalog/collections/rename`` and the per-store rename routes) while the engine cannot yet
#: run the one-row rename (HTTP 409, RDR-229 P3.5a). Also carries ``error`` and ``missing``. The normal window, on a fresh or
#: half-stamped install, is ``name_key_drop_move``: it starts at the latch of gate 3 (which a fresh install reaches in its first boot,
#: ``vectors-087-2`` having completed its stamp moves over empty tables, and a half-stamped one reaches at its restart; before the
#: latch a rename is the name path and is not refused) and lasts as long as the drop move, about 10 s on an empty store and longer while the
#: move waits behind an index build; a rename run again after it succeeds, and a stalled move gives the same refusal. ``restart`` is
#: not that window: the walk that latches gate 3 normally applies every listed
#: P3.5b changeset, so ``restart`` appears only when one fails or is skipped on its own (``vectors-078-4`` under lock contention)
#: and the engine must restart to apply it. The
#: others are ``p35b_list_missing``, ``readiness_unreadable``, ``p35c_readers_absent``, ``latch_row_missing`` and ``gate3_latch`` (no gate 3 latch row: there is no name-path rename, so a rename waits for the latch). Nothing was renamed.
RENAME_REFUSED_REASON: str = "rename_refused"

#: A collection-scoped route while the engine serves migration-only (HTTP 503 with ``Retry-After``, RDR-229 P4.0). The engine
#: refuses every route that reads or writes a collection-keyed table until gate 3 has latched, the name-key drop move has
#: completed and every P3.5b changeset has applied; the routes that name no collection keep serving. Also carries ``error``,
#: ``missing`` (the conditions it waits for, spelled as the ``missing`` of ``rename_refused`` plus ``gate3_latch``) and
#: ``retry_after_seconds``. A 503 so the gateway retry rides out a window of seconds; it is about the route class, not the edge,
#: so it records no shared hold. ``nx doctor`` shows where the floor stands (``GET /v1/status`` ``boot_floor``).
BOOT_FLOOR_REASON: str = "boot_floor"

#: A search statement ran past the engine's per-statement bound (``NX_SEARCH_STATEMENT_TIMEOUT_MS``, 30 s by default; PostgreSQL
#: 57014) over many collections (HTTP 503 with ``Retry-After``). Also carries ``bound_ms``, ``collection_count`` and ``route``.
#: It is about this request, not the edge, so it records no shared hold, and the client does not resend it: the same statement
#: runs to the same bound again. The typed client error is ``SearchStatementTimeout``; narrowing the search is the remedy.
SEARCH_STATEMENT_TIMEOUT_REASON: str = "search_statement_timeout"

#: The partitioned search (RDR-270) ran out of arm permits or of its fan-out or request budget before every collection finished
#: (HTTP 503 with ``Retry-After``). Also carries ``collections`` (those not yet finished), ``collection_count``, ``route`` and
#: ``cut`` (``fanout_budget`` or ``request_budget``), plus ``bound_ms`` for a fan-out cut. Unlike ``search_statement_timeout`` a resend
#: can succeed (permits free up as other requests finish), so the client resends it once at the engine's ``Retry-After``; it is about
#: this request, so it records no shared hold. The typed client error is ``SearchFanoutExhausted``.
SEARCH_FANOUT_EXHAUSTED_REASON: str = "search_fanout_exhausted"


def error_reason(body: Any) -> str | None:
    """The ``reason`` of a decoded error body, or None when it has none.

    None includes every engine that predates the field and every typed body
    that has no reason (the 409 bodies key on ``status`` instead)."""
    if not isinstance(body, dict):
        return None
    reason = body.get("reason")
    return reason if isinstance(reason, str) and reason else None
