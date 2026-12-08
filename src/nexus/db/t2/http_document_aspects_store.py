# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""HttpDocumentAspectsStore — thin HTTP client over the RDR-152 Java aspects service.

Drop-in replacement for :class:`~nexus.db.t2.document_aspects.DocumentAspects`.
Activated when ``NX_STORAGE_BACKEND_DOCUMENT_ASPECTS=service``.

Config:
    NX_SERVICE_HOST  — service host (default: 127.0.0.1)
    NX_SERVICE_PORT  — service port (required; raises if missing)
    NX_SERVICE_TOKEN — bearer token (required; raises if missing)

Interface parity (bead nexus-gmiaf.15, RDR-152 P2.5):
    upsert, get, get_by_doc_id, list_by_collection, delete,
    delete_orphans, rename_collection, list_by_extractor_version,
    set_salient_sentences, set_salient_sentences_by_key,
    get_salient_sentences, close
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any, NoReturn

import httpx
import structlog

from nexus.db.t2.records import AspectRecord, _safe_json_dict, _safe_json_list

_log = structlog.get_logger(__name__)

DEFAULT_TENANT: str = "default"


# RDR-152 nexus-fjwxh: env-only resolution replaced by the centralized
# resolver (env halves -> ServiceRegistry lease -> fail loud), so the
# T2 service-mode default works wherever the supervisor is running.
# nexus-f2qvx.2: construction, credential/endpoint refresh-on-401, and the
# HTTP transport itself (_post/_get/_delete) are now inherited wholesale
# from RefreshableHttpStoreMixin — HttpDocumentAspectsStore no longer bakes
# a ``self._headers`` dict or a ``httpx.Client(base_url=..., headers=...)``
# at construction time, which is what let a rotated bearer or a
# supervisor-restart port change go silently stale for the life of the
# instance. See ``nx memory get -p nexus -t design-bikit-refreshable-http-store-mixin.md``.
from nexus.db.t2._raw_handle_guard import RawHandleGuardMixin
from nexus.db.t2._refreshable_client import RefreshableHttpStoreMixin
from nexus.db.t2.http_tuple_store import _raise_typed


class AspectUpsertBadRequestError(RuntimeError):
    """A claim-fenced ``POST /v1/aspects/upsert`` was answered 400 (RDR-235 E5).

    The engine refuses a malformed request before it opens a transaction:
    one of ``claim_id`` / ``claimant`` without the other, a blank value, a
    missing required field, a blank ``doc_id``. Nothing was written and the
    claim is untouched. DELIBERATELY NOT a ``TupleError``: those are the
    claim's own refusals (the lapsed-claim family a worker drops on), and a
    400 is a caller bug a worker must not treat as a lapsed claim. Carries
    the engine's ``error`` text."""


class AspectUpsertConflictError(RuntimeError):
    """A claim-fenced ``POST /v1/aspects/upsert`` was answered 409 for an
    integrity conflict (the engine's class-23 typed-DB ladder, RDR-235 E5).

    Nothing was written, the claim is untouched and still live. NOT the
    409 a retired collection name gets: that one stays
    :class:`~nexus.collection_errors.SupersededCollectionWriteError`, raised
    by the HTTP layer before this module sees it, because the worker answers
    it differently (it ``release``s the still-live claim). Not a
    ``TupleError`` either."""


def _raise_fenced_refusal(exc: httpx.HTTPStatusError) -> NoReturn:
    """Re-raise a claim-fenced upsert's HTTP refusal as its own typed error.

    403 and 404 carry the tuple space's own error codes and become the
    ``TupleError`` family the worker already branches on
    (``ClaimNotFoundError``, ``ClaimOwnershipError``,
    ``ClaimTaskMismatchError``); a code this client has no class for
    re-raises the bare ``HTTPStatusError`` unchanged. 400 and the integrity
    409 get the two classes above. Anything else is re-raised as it came.
    """
    from nexus.collection_errors import RetiredNoSuccessorError  # noqa: PLC0415 — deferred: keep this store's import surface light

    if isinstance(exc, RetiredNoSuccessorError):
        raise exc  # RDR-229 R7: a write to a retired collection with no live successor keeps its own message
    status = exc.response.status_code
    if status in (403, 404):
        _raise_typed(exc)
    try:
        body = exc.response.json()
        detail = body.get("error") if isinstance(body, dict) else None
    except Exception:  # noqa: BLE001 — boundary catch: an unreadable body still gets the typed class
        detail = None
    if status == 400:
        raise AspectUpsertBadRequestError(detail or "HTTP 400") from exc
    if status == 409:
        raise AspectUpsertConflictError(detail or "HTTP 409") from exc
    raise exc


def _record_to_body(record: AspectRecord) -> dict[str, Any]:
    """Serialize AspectRecord to JSON body for HTTP POST."""
    return {
        "collection": record.collection,
        "source_path": record.source_path,
        "problem_formulation": record.problem_formulation,
        "proposed_method": record.proposed_method,
        "experimental_datasets": list(record.experimental_datasets),
        "experimental_baselines": list(record.experimental_baselines),
        "experimental_results": record.experimental_results,
        "extras": dict(record.extras),
        "confidence": record.confidence,
        "extracted_at": record.extracted_at,
        "model_version": record.model_version,
        "extractor_name": record.extractor_name,
        "source_uri": record.source_uri,
        "doc_id": record.doc_id,
        "salient_sentences": list(record.salient_sentences),
    }


def _body_to_record(body: dict[str, Any]) -> AspectRecord:
    """Deserialize HTTP response dict into an AspectRecord."""
    def _json_list(v: Any) -> list:
        if isinstance(v, list):
            return v
        if isinstance(v, str):
            return _safe_json_list(v)
        return []

    def _json_dict(v: Any) -> dict:
        if isinstance(v, dict):
            return v
        if isinstance(v, str):
            return _safe_json_dict(v)
        return {}

    return AspectRecord(
        collection=body.get("collection", ""),
        source_path=body.get("source_path", ""),
        problem_formulation=body.get("problem_formulation"),
        proposed_method=body.get("proposed_method"),
        experimental_datasets=_json_list(body.get("experimental_datasets", [])),
        experimental_baselines=_json_list(body.get("experimental_baselines", [])),
        experimental_results=body.get("experimental_results"),
        extras=_json_dict(body.get("extras", {})),
        confidence=body.get("confidence"),
        extracted_at=body.get("extracted_at", ""),
        model_version=body.get("model_version", ""),
        extractor_name=body.get("extractor_name", ""),
        source_uri=body.get("source_uri"),
        doc_id=body.get("doc_id", ""),
        salient_sentences=_json_list(body.get("salient_sentences", [])),
    )


class HttpDocumentAspectsStore(RawHandleGuardMixin, RefreshableHttpStoreMixin):
    """DocumentAspects drop-in that delegates to the RDR-152 Java HTTP service.

    Uses a keep-alive :class:`httpx.Client` connection pool via
    :class:`~nexus.db.t2._refreshable_client.RefreshableHttpStoreMixin`,
    which resolves ``NX_SERVICE_HOST``, ``NX_SERVICE_PORT``, and
    ``NX_SERVICE_TOKEN`` (or a managed ``service_url``/``service_token``)
    fresh on construction AND self-heals (re-resolve + retry once) on a
    401 or a connection-refused/reset — see the mixin's own docstring for
    the full resolution order. ``__init__`` is inherited unchanged (this
    class's constructor signature matches the mixin's pinned contract
    exactly, so no override is needed).

    Promotion log (nexus-70x7y, 2026-07-25): ``list_promotions`` IS
    forwarded, over ``GET /v1/aspects/promotion/list``. Its former sibling
    ``promote_extras_field`` is retired rather than forwarded — runtime
    schema DDL has no valid implementation under the
    ALL-DDL-through-Liquibase directive, so field promotion is now a
    changeset that adds the column, backfills it, and appends to
    ``aspect_promotion_log`` together (recipe in
    ``src/nexus/aspect_promotion.py``).

    Args:
        base_url: Optional override for the service base URL.
        tenant:   Tenant to stamp on every request (default: ``DEFAULT_TENANT``).
    """

    def _has_doc_id_pk(self) -> bool:
        """The PG schema always has doc_id as its primary key.

        The SQLite counterpart introspects ``PRAGMA table_info`` to detect
        whether the schema has been migrated; on the service backend the PG
        DDL always defines ``doc_id TEXT PRIMARY KEY``, so this is
        unconditionally ``True``.
        """
        return True

    # ── Internal helpers ───────────────────────────────────────────────────────
    #
    # These stay LOCAL overrides (not a straight inherit) because every method
    # in this class calls self._post/self._get with a SHORT path suffix
    # (e.g. "/upsert") — the "/v1/aspects" prefix is store-specific routing,
    # not part of the mixin's shared contract. Every actual HTTP round-trip
    # still goes through the inherited, self-healing super()._post/_get
    # (RefreshableHttpStoreMixin._send), never self._client directly.

    def _post(
        self, path: str, body: dict[str, Any], *, idempotent: bool = True, mutates: bool = True
    ) -> Any:
        # nexus-a2qhz: mutates forwarded to the mixin unchanged (default
        # True covers every write here; the three operator_* reads sent
        # over POST pass mutates=False). Missing this forward previously
        # TypeError'd every call passing the kwarg, the same class of
        # regression caught in HttpTokenStore.list_tokens during review.
        return super()._post(
            f"/v1/aspects{path}", body, idempotent=idempotent, mutates=mutates
        )

    def _get(
        self, path: str, params: dict[str, Any] | None = None, *, idempotent: bool = True,
        timeout: float | None = None, retry_read_timeout: bool = True,
    ) -> Any:
        q = {k: str(v) for k, v in (params or {}).items() if v is not None}
        return super()._get(
            f"/v1/aspects{path}", q, idempotent=idempotent,
            timeout=timeout, retry_read_timeout=retry_read_timeout,
        )

    # ── Public API — mirrors DocumentAspects ──────────────────────────────────

    def upsert(
        self,
        record: AspectRecord,
        *,
        claim_id: str | None = None,
        claimant: str | None = None,
        collection_id: int | None = None,
    ) -> bool:
        """Persist *record* — complete overwrite if the key already exists.

        Returns True when the row was written; False when rejected by the
        confidence gate (confidence < 0.3).

        RDR-235 E5 (bead nexus-5r2sc.3.1): with *claim_id* and *claimant*
        (both or neither; one alone is a ``ValueError`` before any request)
        the engine fences the write on the live tuple claim, in the upsert's
        own transaction. The pair is sent only when given, so a request
        without it is byte-identical to the unfenced one. The engine's
        refusals then surface typed: :class:`ClaimNotFoundError` (404, the
        claim lapsed), :class:`ClaimOwnershipError` and
        :class:`ClaimTaskMismatchError` (403), :class:`AspectUpsertBadRequestError`
        (400) and :class:`AspectUpsertConflictError` (409 integrity). A
        retired collection name is still
        :class:`~nexus.collection_errors.SupersededCollectionWriteError`. None of them is retried here, and none
        leaves a row written. Only the fenced call translates; an unfenced refusal is the bare
        ``httpx.HTTPStatusError`` it always was.

        RDR-229 P4.0: with *collection_id* the body names the collection by its registry id and carries no label, so
        the engine writes under the label the row holds now and this client registers nothing: a rename that landed after the
        id was read is followed, where the old label would be registered again. A deleted collection answers a bare 404
        ``unknown_collection_id`` (before the claim fence); the worker consumes that task as moot.
        """
        if (claim_id is None) != (claimant is None) or (
            claim_id is not None and not (claim_id and claimant)
        ):
            raise ValueError("claim_id and claimant must be given together, both non-empty")
        if not record.extracted_at:
            raise ValueError("extracted_at must not be empty")
        if not record.model_version:
            raise ValueError("model_version must not be empty")
        if not record.extractor_name:
            raise ValueError("extractor_name must not be empty")
        if not record.doc_id:
            # hygiene-001 (nexus-tk070.p6a follow-on) SUPERSEDES nexus-x1de2's
            # original warn-and-proceed: document_aspects.doc_id is NOT NULL
            # now, and POST /v1/aspects/upsert refuses a blank doc_id with a
            # 400 (Sam decision: every aspect row must attribute to a live
            # catalog document going forward). Raise here instead of making
            # the round trip just to hit the engine's own refusal — same
            # message, one call earlier.
            raise ValueError("doc_id required")
        # RDR-204 Phase 1 (nexus-f5wwx): the engine no longer
        # auto-registers a collection on first write (nexus-ft04v.7
        # deleted AspectRepository's stub insert) — ensure it here,
        # once per process per collection (cached), and retry once if
        # the engine's per-tenant boot sweep (bead .3) reaped a
        # registered-but-chunkless row between registration and this
        # write.
        from nexus.corpus import write_with_registration_retry  # noqa: PLC0415 — circular-dep avoidance (corpus)
        body = _record_to_body(record)
        if claim_id is not None:
            body["claim_id"] = claim_id
            body["claimant"] = claimant
        try:
            if collection_id is not None:
                body.pop("collection")
                body["collection_id"] = collection_id
                r = self._post("/upsert", body)
            else:
                r = write_with_registration_retry(
                    record.collection,
                    lambda: self._post("/upsert", body),
                    registrar=self._catalog_registrar,
                )
        except httpx.HTTPStatusError as exc:
            if claim_id is None:
                raise
            _raise_fenced_refusal(exc)
        return bool(r.get("written", False))

    def get(self, collection: str, source_path: str) -> AspectRecord | None:
        """Return the row matching (collection, source_path), or None."""
        try:
            body = self._get("/get", {
                "collection": collection,
                "source_path": source_path,
            })
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise
        if not body:
            return None
        return _body_to_record(body)

    def get_by_doc_id(
        self, doc_id: str, *, timeout: float | None = None, retry_read_timeout: bool = True,
    ) -> AspectRecord | None:
        """Return the row matching doc_id, or None.

        *timeout* and *retry_read_timeout* are the per-call override the memory store's ``get`` takes
        (nexus-xho6c): a caller issuing several reads against one shared budget shrinks each read's
        timeout to what is left and passes ``retry_read_timeout=False`` so a clamped call is not retried
        at the same clamp.
        """
        try:
            body = self._get(
                "/get_by_doc_id", {"doc_id": doc_id}, timeout=timeout, retry_read_timeout=retry_read_timeout,
            )
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise
        if not body:
            return None
        return _body_to_record(body)

    def list_by_collection(
        self,
        collection: str,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[AspectRecord]:
        """Return all rows in *collection*, paginated."""
        params: dict[str, Any] = {"collection": collection, "offset": offset}
        if limit is not None:
            params["limit"] = limit
        rows: list[dict] = self._get("/list_by_collection", params)
        return [_body_to_record(r) for r in rows]

    def delete(self, collection: str, source_path: str) -> int:
        """Drop the row at (collection, source_path). Returns deleted count."""
        r = self._post("/delete", {
            "collection": collection,
            "source_path": source_path,
        })
        return int(r.get("deleted", 0))

    def delete_orphans(
        self,
        catalog_db_path: Path | None,
        *,
        dry_run: bool = True,
    ) -> tuple[int, int]:
        """Orphan deletion is SQLite-specific (ATTACH DATABASE) — REFUSES here.

        Raises :class:`NotImplementedError`. It used to return ``(0, 0)`` with
        only a structlog note, on the reasoning that a noop is safer than a
        delete on a backend that cannot confirm orphan status. The delete half
        of that reasoning still holds; the RETURN half did not.

        ``(0, 0)`` is indistinguishable from "examined every row, found nothing
        wrong". ``nx aspects gc`` consumed it and printed "examined 0 row(s)...
        deleted 0 orphan(s)" — a clean bill of health for a check that never
        ran (nexus-ingey). A caller cannot tell the two apart, so the value is
        withheld rather than made ambiguous: no silent fallbacks for
        data-correctness questions.

        What is true on this backend, and why the refusal is not a coverage
        loss for the main class: rows orphaned by a document delete cannot
        accumulate, because fk-001-catalog-cross-store binds
        ``document_aspects (tenant_id, doc_id)`` to
        ``catalog_documents (tenant_id, tumbler)`` ``ON DELETE CASCADE``.

        What is NOT covered, and must not be claimed clean: the
        ``source_uri``-keyed sweep this method performs on SQLite. That
        changeset deliberately leaves ``source_uri`` unconstrained ("a URI path
        string, not a catalog tumbler reference").
        """
        _log.warning(
            "http_document_aspects_store.delete_orphans_refused",
            catalog_db_path=str(catalog_db_path),
            dry_run=dry_run,
            reason="orphan deletion requires catalog ATTACH which is SQLite-specific",
        )
        raise NotImplementedError(
            "delete_orphans is not supported on the service backend: the sweep "
            "ATTACHes the catalog SQLite cache, which is unavailable over HTTP. "
            "Document-delete orphans cannot accumulate here (document_aspects."
            "doc_id is FK-bound to catalog_documents ON DELETE CASCADE), but the "
            "source_uri-keyed class this method sweeps is deliberately "
            "unconstrained and is NOT certified clean by this refusal. "
            "Track: nexus-ingey."
        )

    def rename_collection(self, *, old: str, new: str) -> int:
        """Re-point every row's collection from *old* to *new*.

        RDR-204 Phase 1 follow-up (nexus-f5wwx): the engine no longer
        auto-registers the rename DESTINATION (bead nexus-ft04v.7's
        stub-insert retirement reaches ``AspectRepository``'s rename
        route too) — ``new`` must be a registered ``catalog_collections``
        row before the fan-out, same as any other first write to it.
        """
        from nexus.corpus import write_with_registration_retry  # noqa: PLC0415 — circular-dep avoidance (corpus)
        r = write_with_registration_retry(
            new,
            lambda: self._post("/rename_collection", {"old": old, "new": new}),
            registrar=self._catalog_registrar,
        )
        return int(r.get("updated", 0))

    def list_by_extractor_version(
        self,
        extractor_name: str,
        max_version: str,
    ) -> list[AspectRecord]:
        """Return rows whose extractor_name matches and model_version < max_version.

        Wire param is ``extractor_name`` (AspectHandler.java:244). The client
        sent ``extractor`` from inception — every real-engine call 400'd —
        and the fake-server wire tests pinned the client's own wrong shape;
        found by the nexus-i711w A3 port running against the real engine.
        """
        rows: list[dict] = self._get("/list_by_extractor_version", {
            "extractor_name": extractor_name,
            "max_version": max_version,
        })
        return [_body_to_record(r) for r in rows]

    def list_promotions(self) -> list[dict]:
        """Return the ``aspect_promotion_log`` history, oldest first.

        Mirrors ``DocumentAspects.list_promotions``. The engine reads
        ``nexus.aspect_promotion_log`` tenant-scoped and already returns the
        SQLite key shape verbatim (``field_name``, ``sql_type``,
        ``column_added``, ``rows_backfilled``, ``rows_pruned``, ``pruned``,
        ``promoted_at``), so no per-key translation is needed here.
        """
        rows = self._get("/promotion/list")
        return list(rows) if isinstance(rows, list) else []

    def set_salient_sentences(self, doc_id: str, sentences: list[str]) -> bool:
        """Write salient_sentences for doc_id. Returns True on update."""
        r = self._post("/salient_sentences/set", {
            "doc_id": doc_id,
            "sentences": sentences,
        })
        return bool(r.get("updated", False))

    def set_salient_sentences_by_key(
        self,
        collection: str,
        source_path: str,
        sentences: list[str],
    ) -> bool:
        """Pre-PK-migration fallback: target rows by (collection, source_path)."""
        r = self._post("/salient_sentences/set_by_key", {
            "collection": collection,
            "source_path": source_path,
            "sentences": sentences,
        })
        return bool(r.get("updated", False))

    def get_salient_sentences(self, doc_id: str) -> list[str]:
        """Return the salient sentences for doc_id, or []."""
        try:
            r = self._get("/salient_sentences/get", {"doc_id": doc_id})
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return []
            raise
        sentences = r.get("sentences", [])
        if not isinstance(sentences, list):
            return []
        return [str(s) for s in sentences if s]

    # ── ETL import ────────────────────────────────────────────────────────────

    def import_aspect(self, body: dict[str, Any]) -> int:
        """Fidelity-preserving import for ETL. Returns 1 on success."""
        r = self._post("/import", body)
        return int(r.get("imported", 0))

    def import_aspects_batch(self, rows: list[dict[str, Any]]) -> int:
        """RDR-176 P3 (bead nexus-t9rmg.18): GUC-once bulk aspect import — POST
        all *rows* to /v1/aspects/import in ONE request. Returns rows written
        (sub-confidence rows count 0). Empty list is a no-op."""
        if not rows:
            return 0
        r = self._post("/import", {"rows": rows})
        return int(r.get("imported", 0))

    def import_promotion_batch(self, rows: list[dict[str, Any]]) -> int:
        """RDR-176 P3: GUC-once bulk aspect-promotion import — POST all *rows* to
        /v1/aspects/promotion/import in ONE request."""
        if not rows:
            return 0
        r = self._post("/promotion/import", {"rows": rows})
        return int(r.get("imported", 0))

    # ── RDR-089 SQL fast-path operator queries (bead nexus-l9hd8) ─────────────

    def operator_filter(
        self,
        source_uris: list[str],
        field: str,
        predicate: str,
    ) -> list[str]:
        """Filter: return source_uris matching field ILIKE predicate.

        Mirrors ``aspect_sql._query_filter`` semantics over the service
        backend. Batching is handled server-side.

        Args:
            source_uris: candidate URIs (already derived from idents via uri_for)
            field:       aspect column name or ``extras.key``
            predicate:   SQL LIKE/ILIKE pattern (e.g. ``"%paxos%"``)

        Returns:
            subset of source_uris whose aspect row matches the predicate
        """
        if not source_uris:
            return []
        r = self._post("/operator-query", {
            "op": "filter",
            "field": field,
            "predicate": predicate,
            "source_uris": source_uris,
        }, mutates=False)
        result: list[str] = r.get("matched_uris", [])
        _log.debug(
            "http_aspects.operator_filter",
            field=field,
            input_count=len(source_uris),
            matched_count=len(result),
        )
        return result

    def operator_groupby(
        self,
        source_uris: list[str],
        field: str,
    ) -> dict[str, str | None]:
        """GroupBy: return {source_uri: key_value} for each URI with an aspect row.

        Mirrors ``aspect_sql._query_groupby`` semantics. URIs without aspect
        rows are absent from the result dict; the Python caller maps absent
        entries to ``"unassigned"``.

        Args:
            source_uris: candidate URIs
            field:       aspect column name or ``extras.key``

        Returns:
            dict mapping source_uri to its field value (str or None)
        """
        if not source_uris:
            return {}
        r = self._post("/operator-query", {
            "op": "groupby",
            "field": field,
            "source_uris": source_uris,
        }, mutates=False)
        groups: list[dict] = r.get("uri_groups", [])
        result: dict[str, str | None] = {}
        for entry in groups:
            uri = entry.get("source_uri")
            val = entry.get("key_value")
            if uri is not None:
                result[uri] = val
        _log.debug(
            "http_aspects.operator_groupby",
            field=field,
            input_count=len(source_uris),
            group_count=len(result),
        )
        return result

    def operator_confidence_aggregate(
        self,
        source_uris: list[str],
        reducer_kind: str,
    ) -> float | None:
        """Confidence aggregate: AVG / MIN / MAX confidence across source_uris.

        Mirrors ``aspect_sql._query_confidence_aggregate`` semantics.

        Args:
            source_uris:  candidate URIs
            reducer_kind: one of ``avg_confidence``, ``min_confidence``,
                          ``max_confidence``

        Returns:
            the aggregate value as a float, or None when no rows matched
        """
        if not source_uris:
            return None
        r = self._post("/operator-query", {
            "op": "confidence_aggregate",
            "reducer_kind": reducer_kind,
            "source_uris": source_uris,
        }, mutates=False)
        value = r.get("value")
        if value is None:
            return None
        _log.debug(
            "http_aspects.operator_confidence_aggregate",
            reducer_kind=reducer_kind,
            input_count=len(source_uris),
            value=value,
        )
        return float(value)
