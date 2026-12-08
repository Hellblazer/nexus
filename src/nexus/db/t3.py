# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from nexus.errors import collection_not_found_errors, vector_argument_errors

# Substrate-neutral missing-collection catch tuple (RDR-155 P4b P0c):
# includes chromadb.errors.NotFoundError while the dependency is present,
# collapses to CollectionNotFoundError alone when it leaves at P3. Needed
# here because T3Database wraps BOTH substrates during the transition
# (EphemeralClient oracle + InMemoryVectorClient).
_NotFoundErrors = collection_not_found_errors()

# Substrate-neutral bad-argument catch tuple (RDR-155 P4b P3): was
# ``chromadb.errors.InvalidArgumentError``. Only consumer is ``search``,
# which classifies dimension-mismatch and re-raises the rest.
_InvalidArgumentErrors = vector_argument_errors()

# nexus-sghyo: T3Database no longer imports voyageai at all — the
# client-side Voyage embed path (constructor-time `__init__` import,
# guarded by cloud mode) was retired with the client-side credential
# (Hal determination 2026-07-28: "we do no embedding on the client").

from nexus.catalog.rows.legacy_names import embedding_model_for_collection_name
from nexus.corpus import LOCAL_EMBEDDING_MODELS, embedding_model_for_collection, index_model_for_collection
from nexus.db.rows.lifecycle import (
    QUARANTINE_NAME_PREFIX,
    TAXONOMY_BYPASS_PREFIXES,
    bypasses_canonical_schema,
)
from nexus.db.limits import QUOTAS
from nexus.sensitivity import ReadSensitivity, check_read_sensitivity
from nexus.ttl import refuse_ttl_over_cap
from nexus.metadata_schema import (
    ALLOWED_TOP_LEVEL,
    normalize,
    validate,
)

_log = structlog.get_logger(__name__)


def _normalize_for_write(metadata: dict, collection_name: str) -> dict:
    """Normalise *metadata* before any T3 upsert/update: the CHUNK keys only (RDR-236 Phase 4 Step 1).

    The content type this used to infer per write (from the payload, a legacy ``store_type`` or the
    collection's catalog row) was stamped on the row; a row no longer carries it, so nothing is
    inferred and no catalog read is made.
    """
    return normalize(metadata)


def _normalize_partial(metadata: dict, collection_name: str) -> dict:
    """Normalise a PARTIAL update: keep the CHUNK keys the caller sent, exactly as sent (nexus-w94eo).

    A key the caller sent at its empty default is kept (the engine stores what it is sent); a key the
    caller left out is not added, so a merging store never writes a default over a stored value.
    """
    return {k: v for k, v in metadata.items() if k in ALLOWED_TOP_LEVEL}

# nexus-o6aa.9.16: collection prefixes whose writes bypass the canonical
# chunk schema. These are programmatically-populated collections that
# carry their own metadata vocabulary — applying the canonical
# normalize/validate would strip every collection-specific key. The
# production writers (e.g. ``catalog_taxonomy._batched_upsert``) already
# bypass by calling ``coll.upsert()`` directly; this set keeps the
# T3-public write path symmetric so .nxexp round-trips don't silently
# strip the collection's metadata at import time.
_BYPASS_SCHEMA_PREFIXES: tuple[str, ...] = (
    *TAXONOMY_BYPASS_PREFIXES,
    # nexus-xukbj: quarantine siblings (quarantine-<type>__...) are
    # system-internal, deliberately non-conformant and catalog-unregistered
    # — the drift/doctor checks must treat them as expected state.
    # RDR-229 P2.5: only a name with no catalog row is judged by this prefix;
    # a row's lifecycle_state decides when there is one
    # (:mod:`nexus.db.rows.lifecycle`).
    QUARANTINE_NAME_PREFIX,
)


def _bypass_canonical_schema(collection_name: str) -> bool:
    """Return ``True`` if *collection_name* should skip canonical schema
    normalisation/validation (nexus-o6aa.9.16).

    The ``quarantine-`` half reads the collection's cached catalog row (RDR-229 P2.5). This is
    the write path, so it reads whatever the process's collection-row cache holds and never
    fetches the listing: a cold cache is no row, and the name decides as it always did.
    """
    from nexus.mcp_infra import get_collection_row  # noqa: PLC0415 — circular-dep avoidance (nexus.mcp_infra)

    return bypasses_canonical_schema(collection_name, get_collection_row(collection_name, refresh=False))


def _rewrite_collection_metadata(
    t3_db: T3Database,
    collection_name: str,
    *,
    source_path: str | None = None,
    dry_run: bool = False,
) -> tuple[int, int, int]:
    """Rewrite every chunk's metadata to the canonical schema (nexus-2my).

    Paginates ``col.get(limit=300)`` over the collection, normalises each
    record's metadata via :func:`_normalize_for_write`, and writes back via
    :meth:`T3Database.update_chunks` (which validates the canonical
    output a second time as defense-in-depth).

    Returns ``(updated, skipped, total)``:

      * ``updated`` — chunks whose canonicalised metadata differs from
        the stored value (``dry_run`` reports what *would* be written).
      * ``skipped`` — chunks already in canonical shape; no write issued.
      * ``total`` — chunks scanned.

    Required follow-up to nexus-40t (PR #164): the original fix only
    constrains *new* writes. Already-indexed corpora keep their pre-4.3.1
    metadata until this command is run. Unblocks ART by sidestepping the
    pipeline-state staleness short-circuit on ``--force``.
    """
    page = QUOTAS.MAX_RECORDS_PER_WRITE  # 300, dual-purpose: read page + write batch

    # ChromaDB's ``where=`` is the cleanest filter — falls back to a
    # post-loop equality check when no source_path is requested.
    where_clause: dict | None = (
        {"source_path": source_path} if source_path else None
    )

    col = t3_db.get_or_create_collection(collection_name)
    updated = skipped = total = 0
    offset = 0

    while True:
        if where_clause is not None:
            batch = _vector_with_retry(
                col.get, where=where_clause, include=["metadatas"],
                limit=page, offset=offset, sensitivity="include",
            )
        else:
            batch = _vector_with_retry(
                col.get, include=["metadatas"], limit=page, offset=offset, sensitivity="include",
            )
        ids = batch.get("ids") or []
        metas = batch.get("metadatas") or []
        if not ids:
            break

        # nexus-w94eo: the engine MERGES an update into the stored row, so a
        # key the canonical form drops survives unless it is named in
        # delete_keys. delete_keys applies to a whole request, so rows are
        # grouped by the exact set of keys each one must lose.
        groups: dict[tuple[str, ...], tuple[list[str], list[dict]]] = {}
        for chunk_id, meta in zip(ids, metas):
            total += 1
            current = dict(meta or {})
            canonical = _normalize_for_write(current, collection_name)
            # Every key the canonical form drops is removed (since RDR-236 Phase 4 Step 1 the canonical row
            # is the CHUNK keys, so a document or position key a pre-Step-1 row still carries goes), except
            # bib_* (nx enrich bib writes them after indexing, and a concurrent enrichment would be erased)
            # and content_type. Their removal is the Step 3 sweep's, which owns the preconditions for it.
            gone = current.keys() - canonical.keys()
            exempt = {k for k in gone if k == "content_type" or k.startswith("bib_")}
            drop = tuple(sorted(gone - exempt))
            if canonical == {k: v for k, v in current.items() if k not in exempt}:
                skipped += 1
                continue
            updated += 1
            group_ids, group_metas = groups.setdefault(drop, ([], []))
            group_ids.append(chunk_id)
            group_metas.append(canonical)

        if not dry_run:
            for drop, (group_ids, group_metas) in groups.items():
                t3_db.update_chunks(
                    collection_name, group_ids, group_metas,
                    delete_keys=list(drop) or None,
                )

        if len(ids) < page:
            break
        offset += len(ids)

    return updated, skipped, total


from nexus.retry import (
    _vector_with_retry,
    _is_retryable_vector_error,
)

class IncompatibleCollectionError(RuntimeError):
    """Raised by the bidirectional EF dispatch when the active mode
    can't safely embed against the collection's name.

    Two trip wires:

    - local-mode against a collection named for a Voyage embedder: the
      local 384-dim vectors would query a stored 1024-dim space and
      produce silent noise (inverted RDR-059 hazard). Failing loud here
      forces the operator to either re-index the collection in local
      mode or restore cloud credentials before the bad query lands.
    - cloud-mode against a collection named for a Voyage embedder with
      no ``_ef_override``: client-side Voyage embedding is retired
      (nexus-sghyo, Hal determination 2026-07-28) — there is no
      client-side EF left to construct.
    """


class T3Database:
    """T3 Chroma-API knowledge-store facade over an INJECTED client.

    RDR-155 P4a.2 (nexus-1k8s1): the serving-path Chroma constructions are
    retired — this class no longer opens a ``chromadb.CloudClient`` or
    ``chromadb.PersistentClient`` itself. Production T3 serving routes through
    the pgvector-backed nexus-service (``nexus.db.make_t3()`` returns an
    :class:`~nexus.db.http_vector_client.HttpVectorClient`); this facade
    survives for callers that INJECT a chroma client:

    - tests only, since P4b P2 (the migration ETL that wrapped the
      Chroma read legs died with them; chroma_quotas died at P3 and this facade dies
      at P3 with the chromadb dependency).

    The two historical modes still shape embedding-function dispatch:
    ``local_mode=True`` selects local EFs; cloud mode (default) has no
    client-side EF any more — client-side Voyage embedding was retired
    (nexus-sghyo, Hal determination 2026-07-28: "we do no embedding on
    the client"). A cloud-mode collection name that resolves to a
    non-local model raises instead of constructing a Voyage EF.

    Single-database architecture (RDR-037, 2026-03-14): all collection
    prefixes (``code__``, ``docs__``, ``rdr__``, ``knowledge__``) coexist
    in one cloud database identified by the ``chroma_database`` config
    value.

    The ``_client`` and ``_ef_override`` keyword arguments are injection
    points for testing — pass an ``EphemeralClient`` and
    ``DefaultEmbeddingFunction`` to run the full code path without any API
    keys.
    """

    def __init__(
        self,
        tenant: str = "",
        database: str = "",
        api_key: str = "",
        *,
        local_mode: bool = False,
        local_path: str = "",
        read_timeout_seconds: float = 120.0,
        _client=None,
        _ef_override=None,
    ) -> None:
        # RDR-155 P4a.2 (nexus-1k8s1): the serving-path Chroma constructions
        # (PersistentClient for local mode, CloudClient for cloud mode) are
        # retired — an injected ``_client`` is now REQUIRED. Production T3
        # serving routes through the pgvector-backed nexus-service
        # (``nexus.db.make_t3()``); since P4b P2 no production code
        # constructs a Chroma client at all (this facade is test-only). The
        # nexus-9ji credential fallback that served the bare constructor died
        # with the constructions it fed.
        if _client is None:
            raise RuntimeError(
                "T3Database without an injected _client is retired (RDR-155 "
                "Phase 4a): Chroma no longer serves T3. Use nexus.db.make_t3() "
                "(pgvector service) or inject _client (tests, the Phase-5 ETL "
                "wrapper)."
            )

        self._local_mode = local_mode
        self._ef_override = _ef_override
        self._ef_cache: dict[str, object] = {}
        self._ef_lock = threading.Lock()
        self._write_sems: dict[str, threading.BoundedSemaphore] = {}
        self._read_sems: dict[str, threading.BoundedSemaphore] = {}
        self._sems_lock = threading.Lock()

        # ── Local mode: injected client over a local-EF dispatch ──────────
        if local_mode:
            from pathlib import Path  # noqa: PLC0415 — stdlib import kept branch-local
            p = Path(local_path)
            p.mkdir(parents=True, exist_ok=True)
            self._client = _client
            return

        # ── Cloud mode (injected client) ───────────────────────────────────
        # nexus-sghyo: client-side Voyage embedding retired — cloud mode
        # collections without an _ef_override raise at EF-construction
        # time (see _build_embedding_fn) instead of embedding via a
        # client-constructed voyageai.Client.
        self._client = _client

    # ── Context manager (no-op: CloudClient is stateless REST) ───────────────

    def __enter__(self) -> "T3Database":
        return self

    def __exit__(self, *_) -> None:
        pass  # ChromaDB CloudClient is HTTP-based; no persistent connection to close.

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _client_for(self, collection_name: str) -> object:
        """Return the ChromaDB client (single-database; routing removed per RDR-037)."""
        return self._client

    def _embedding_fn(self, collection_name: str):
        """Return the embedding function for *collection_name*.

        RDR-109 Phase 2 bidirectional name-aware dispatch. Four cells in
        the (mode x embedded-model-token) matrix:

        - Cloud + voyage-token name  -> raise
          :class:`IncompatibleCollectionError`. nexus-sghyo (Hal
          determination 2026-07-28): the client no longer embeds via
          Voyage, so ``T3Database`` (a test-only facade — production
          cloud-mode traffic never reaches this class, see
          :func:`nexus.db.make_t3`) has no client-side EF to build for a
          Voyage-token collection any more. Pass ``_ef_override`` for
          cloud-mode collections in tests.
        - Cloud + local-token name   -> Local EF (legacy local-mode
          collection encountered after credentials were added; the
          59vl/GH-#667 path).
        - Local + local-token name   -> Local EF.
        - Local + voyage-token name  -> raise
          :class:`IncompatibleCollectionError`. The 384-dim local
          vectors would query a 1024-dim Voyage space and produce
          silent noise (inverted RDR-059 hazard).

        Legacy collection names (not conformant to RDR-103) fall back
        to the prefix-based ``embedding_model_for_collection``; legacy
        names are always voyage-token by construction.

        Caching is per-collection-name to match the existing test contract.
        """
        if self._ef_override is not None:
            return self._ef_override
        with self._ef_lock:
            if collection_name not in self._ef_cache:
                self._ef_cache[collection_name] = self._build_embedding_fn(
                    collection_name
                )
            return self._ef_cache[collection_name]

    def _build_embedding_fn(self, collection_name: str):
        """Construct (uncached) the EF for *collection_name*. Bidirectional
        name-aware dispatch — see :meth:`_embedding_fn` docstring."""
        from nexus.db.local_ef import (  # noqa: PLC0415 — command-local import (db.local_ef)
            LocalEmbeddingFunction,
            local_model_for_token,
        )

        parsed_token = embedding_model_for_collection_name(collection_name)
        is_local_token = parsed_token in LOCAL_EMBEDDING_MODELS

        # nexus-a4h7b: a local TOKEN pins the exact local model — never the
        # currently-active one. A stale-but-conformant name written after
        # the local tier changed (fastembed extra added/removed,
        # local.embed_model switched) would otherwise silently store
        # wrong-model vectors under a name claiming the old model. A
        # token-less legacy name has nothing to pin; the active-model
        # default is the only possible choice there. A collection the
        # PRE-fix bug already corrupted (wrong-model vectors under a token
        # name) now fails loud on next use (Chroma dim mismatch) — correct
        # under the fail-loud doctrine; remediation:
        # `nx doctor --name-vs-embed-dim` enumerates exactly those
        # collections for re-index.
        if self._local_mode:
            if parsed_token is not None and not is_local_token:
                raise IncompatibleCollectionError(
                    f"collection {collection_name!r} was indexed with "
                    f"{parsed_token!r} but cloud credentials are unavailable; "
                    "re-index the collection in local mode or restore "
                    "credentials before reading it"
                )
            if is_local_token:
                return LocalEmbeddingFunction(
                    model_name=local_model_for_token(parsed_token)
                )
            return LocalEmbeddingFunction()

        if is_local_token:
            return LocalEmbeddingFunction(
                model_name=local_model_for_token(parsed_token)
            )

        model = parsed_token or embedding_model_for_collection(collection_name)
        # nexus-sghyo (Hal determination 2026-07-28): the client no longer
        # embeds via Voyage — cloud-mode collections resolving to a
        # non-local model have no client-side EF to construct any more.
        # Callers exercising this facade in cloud mode must pass
        # _ef_override (tests only; production routes through
        # nexus.db.make_t3()'s server-embedding HttpVectorClient).
        raise IncompatibleCollectionError(
            f"collection {collection_name!r} requires a Voyage embedding "
            f"function ({model!r}), but T3Database no longer constructs "
            "one client-side (nexus-sghyo: the client does no embedding). "
            "Pass _ef_override for cloud-mode collections in tests, or use "
            "local_mode for a client-embedded collection."
        )

    def _write_sem(self, name: str) -> threading.BoundedSemaphore:
        """Return the per-collection write semaphore, lazily initialised.

        nexus-cy9u7 (review S4): ``_write_batch``/``_delete_batch`` hold
        this semaphore for the duration of every ``_vector_with_retry``
        call inside their loop, including any shared
        ``RateLimitBrake`` pause a retry triggers — a worker paused by the
        brake keeps its write-slot reserved rather than releasing it back
        to the pool. This is INTENTIONAL, not a missed release: the
        semaphore bounds how many writes are actually in flight against
        the collection, and a worker mid-retry (even while paused) still
        has a write it intends to complete — releasing the slot would let
        another worker start a NEW write while this one is still pending,
        which is exactly the in-flight-ceiling the semaphore exists to
        enforce. No deadlock risk: the brake always resolves on its own
        (bounded pause, no cross-lock wait), and ``MAX_CONCURRENT_WRITES``
        governs concurrency, not deadlock-prone lock ordering.
        """
        with self._sems_lock:
            if name not in self._write_sems:
                self._write_sems[name] = threading.BoundedSemaphore(QUOTAS.MAX_CONCURRENT_WRITES)
            return self._write_sems[name]

    def _read_sem(self, name: str) -> threading.BoundedSemaphore:
        """Return the per-collection read semaphore, lazily initialised."""
        with self._sems_lock:
            if name not in self._read_sems:
                self._read_sems[name] = threading.BoundedSemaphore(QUOTAS.MAX_CONCURRENT_READS)
            return self._read_sems[name]

    def _maybe_client_embed(
        self, texts: list[str], collection_name: str
    ) -> list[list[float]] | None:
        """Single chokepoint for the local-mode client-side embedding invariant.

        In LOCAL mode the T3 daemon (``chroma run`` / HttpClient) has no
        registration for nexus's ``nexus_local`` embedding function.  Any op
        that passes ``query_texts`` or upserts without explicit embeddings lets
        the server fall through to its ``DefaultEmbeddingFunction`` (384-dim),
        which mismatches local collections (768-dim bge or 384-dim minilm) and
        produces silent dimension-skip on search or an ``InvalidArgumentError``
        on write.

        All current and future query/write paths that need text-based embedding
        MUST funnel through this method so the invariant cannot silently regress
        when a new method is added:

        - Returns a ``list[list[float]]`` of pre-computed, normalised embeddings
          in local mode.
        - Returns ``None`` in cloud mode; callers then pass ``query_texts`` /
          rely on the server-registered Voyage EF as before.

        Normalisation: the EF may return ``np.ndarray`` rows (TIER0 ONNX /
        TIER1 fastembed).  ChromaDB's query path is stricter than upsert --
        normalise all the way down to native Python ``float`` values here so
        both callers get a consistent type.
        """
        if not self._local_mode:
            return None
        vecs = self._embedding_fn(collection_name)(texts)
        return [
            v.tolist() if hasattr(v, "tolist") else [float(x) for x in v]
            for v in vecs
        ]

    def _write_batch(
        self,
        col,
        collection_name: str,
        ids: list[str],
        documents: list[str],
        metadatas: list[dict],
        embeddings: list[list[float]] | None = None,
        *,
        fail_on_oversized: bool = False,
    ) -> None:
        """Split into ≤300-record chunks and upsert each.

        Acquires the per-collection write semaphore for the duration of all chunks.

        *fail_on_oversized* selects between two contracts:

        * ``False`` (default, indexer pipelines): drop-and-warn any
          record over ``QUOTAS.MAX_DOCUMENT_BYTES``. The chunker should
          never produce an oversized record; this is defense-in-depth
          for pipeline bugs and we'd rather keep running.
        * ``True`` (put path): raise :class:`PutOversizedError` for the
          first oversized record encountered. The put path has no
          chunker upstream, so silent-drop leaves the caller thinking
          the write succeeded while producing a catalog ghost
          (no row in ChromaDB despite a registered doc_id). GitHub
          #244 + bead ``nexus-akof``.
        """
        # Defense-in-depth: drop any document that exceeds the hard ChromaDB limit.
        # The chunker-level SAFE_CHUNK_BYTES cap should prevent this from ever firing.
        # Vector-only entries (``taxonomy__centroids``) legitimately have
        # ``document=None`` — treat as zero-byte rather than crashing on
        # ``None.encode()`` (nexus-fxc1).
        max_bytes = QUOTAS.MAX_DOCUMENT_BYTES

        def _doc_bytes(d: str | None) -> int:
            return 0 if d is None else len(d.encode())

        valid = [
            i for i, doc in enumerate(documents)
            if _doc_bytes(doc) <= max_bytes
        ]
        if len(valid) < len(documents):
            for i, doc in enumerate(documents):
                if _doc_bytes(doc) > max_bytes:
                    source = metadatas[i].get("source_path", "<unknown>") if i < len(metadatas) else "<unknown>"
                    if fail_on_oversized:
                        from nexus.errors import PutOversizedError  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost

                        raise PutOversizedError(
                            doc_id=ids[i],
                            doc_bytes=_doc_bytes(doc),
                            max_bytes=max_bytes,
                            collection=collection_name,
                        )
                    _log.warning(
                        "write_batch_oversized_document_dropped",
                        source_path=source,
                        doc_bytes=_doc_bytes(doc),
                        max_bytes=max_bytes,
                        collection=collection_name,
                    )
            if not valid:
                return
            ids = [ids[i] for i in valid]
            documents = [documents[i] for i in valid]
            metadatas = [metadatas[i] for i in valid]
            if embeddings is not None:
                embeddings = [embeddings[i] for i in valid]

        # Funnel every write through the canonical metadata schema
        # (nexus-40t). ``normalize()`` drops cargo keys and packs
        # ``git_*`` into ``git_meta``; ``validate()`` then fails loud if
        # anything still violates the 30-key ceiling or schema rules —
        # never silently drops fields by insertion order.
        #
        # nexus-o6aa.9.16: programmatic vector-only collections
        # (``taxonomy__*``) carry collection-specific metadata
        # (``topic_id``, ``label``, ``doc_count``, ``collection``) that
        # is not part of the canonical chunk schema. Production writes
        # bypass this funnel entirely (``catalog_taxonomy._batched_upsert``
        # calls ``coll.upsert()`` directly); the import path must do the
        # same or .nxexp round-trips for taxonomy collections silently
        # strip every taxonomy-specific key, breaking export-as-backup.
        if not _bypass_canonical_schema(collection_name):
            metadatas = [
                _normalize_for_write(m, collection_name) for m in metadatas
            ]
            for m in metadatas:
                validate(m)

        # RDR-108 D1 (nexus-fyfx): under content-derived natural IDs
        # (``chunk_text_hash[:32]``), identical chunk text in the same
        # batch produces duplicate IDs. ChromaDB's ``col.upsert``
        # rejects batches with duplicate ids
        # (``DuplicateIDError``). Drop duplicates here, keeping the
        # first occurrence; the semantic is "identical content
        # collapses to one row" per D1, and the dropped occurrences
        # carry the same content + embedding + metadata so first-wins
        # is content-equivalent to last-wins. Log when non-zero so
        # operators can correlate with collection collapse rates.
        seen_ids: set[str] = set()
        unique_idx: list[int] = []
        for i, cid in enumerate(ids):
            if cid in seen_ids:
                continue
            seen_ids.add(cid)
            unique_idx.append(i)
        if len(unique_idx) < len(ids):
            collapsed = len(ids) - len(unique_idx)
            _log.info(
                "write_batch_collapsed_duplicate_ids",
                collection=collection_name,
                received=len(ids),
                kept=len(unique_idx),
                collapsed=collapsed,
            )
            ids = [ids[i] for i in unique_idx]
            documents = [documents[i] for i in unique_idx]
            metadatas = [metadatas[i] for i in unique_idx]
            if embeddings is not None:
                embeddings = [embeddings[i] for i in unique_idx]

        size = QUOTAS.MAX_RECORDS_PER_WRITE
        with self._write_sem(collection_name):
            for start in range(0, len(ids), size):
                chunk_ids = ids[start : start + size]
                chunk_docs = documents[start : start + size]
                chunk_metas = metadatas[start : start + size]
                if embeddings is not None:
                    _vector_with_retry(
                        col.upsert,
                        ids=chunk_ids,
                        documents=chunk_docs,
                        embeddings=embeddings[start : start + size],
                        metadatas=chunk_metas,
                    )
                else:
                    # Fix 2: route through the invariant chokepoint.
                    # In local mode _maybe_client_embed returns pre-computed
                    # embeddings so the daemon receives explicit vectors rather
                    # than delegating to its unregistered server-side EF.
                    # In cloud mode it returns None and the server embeds via
                    # its registered Voyage EF.
                    chunk_embs = self._maybe_client_embed(chunk_docs, collection_name)
                    if chunk_embs is not None:
                        _vector_with_retry(
                            col.upsert,
                            ids=chunk_ids,
                            documents=chunk_docs,
                            embeddings=chunk_embs,
                            metadatas=chunk_metas,
                        )
                    else:
                        _vector_with_retry(col.upsert, ids=chunk_ids, documents=chunk_docs, metadatas=chunk_metas)

    def _delete_batch(self, col, collection_name: str, ids: list[str]) -> None:
        """Split *ids* into ≤300-record chunks and delete each.

        Acquires the per-collection write semaphore for the duration of all chunks.
        """
        size = QUOTAS.MAX_RECORDS_PER_WRITE
        with self._write_sem(collection_name):
            for start in range(0, len(ids), size):
                _vector_with_retry(col.delete, ids=ids[start : start + size])

    # ── Collection access ─────────────────────────────────────────────────────

    def get_or_create_collection(
        self, name: str, *, strict: bool | None = None,
    ) -> Any:
        """Get or create a T3 collection with the appropriate embedding function.

        In local mode, the collection is created with ``hnsw:search_ef`` set to
        the configured value (default 256) so HNSW query recall is tuned at
        collection-creation time.  Cloud SPANN collections do not use this key.

        nexus-18wz: programmatic vector-only collections matching
        :data:`_BYPASS_SCHEMA_PREFIXES` (``taxonomy__*``) are created with
        ``embedding_function=None`` and ``metadata={'hnsw:space': 'cosine'}``
        regardless of local_mode — mirroring
        :meth:`CatalogTaxonomy._create_centroid_collection`. This makes
        ``nx store import`` of a ``.nxexp`` for a taxonomy collection
        recreate the right shape; without it the import would silently
        default to L2 and break cosine queries against the imported centroids.

        RDR-101 Phase 6 strict mode (nexus-o6aa.14) + RDR-103 Phase 5
        (nexus-yqnr.7): NEW collection names must satisfy
        :func:`nexus.catalog.rows.legacy_names.is_conformant_collection_name`. Existing
        collections (any name) are always allowed; the validator only
        gates first-time creation. The default (``strict=None``) is
        unconditional strict. The post-Phase-5 flip removed the
        ``[catalog].strict_collection_naming`` config gate so a stale
        ``false`` setting cannot silently downgrade enforcement.
        Backfill / migration verbs that legitimately need to construct
        legacy collections opt out via an explicit ``strict=False``
        keyword argument.
        """
        from nexus.corpus import validate_collection_name  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost
        from nexus.catalog.rows.legacy_names import is_conformant_collection_name  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost
        # The label rule gates the CREATION of a label (RDR-229 item 8: an existing row keeps its label whatever it is), so a
        # refusal is final only for a collection that does not exist. A legacy collection the engine keeps under a label the
        # rule now refuses (``retired_no_successor``, ``c<digits>``) opens as it always did (nexus-qkj8a). The probe runs
        # only on a refusal, so the common path adds no round trip, and its answer is carried to the conformance check below.
        known_to_exist = False
        try:
            validate_collection_name(name)
        except ValueError:
            if not self.collection_exists(name):
                raise
            known_to_exist = True

        if strict is None:
            strict = True

        if (
            strict
            and not _bypass_canonical_schema(name)
            and not known_to_exist
            and not self.collection_exists(name)
            and not is_conformant_collection_name(name)
        ):
            raise ValueError(
                f"Collection name {name!r} is not conformant. Expected "
                f"<content_type>__<owner_id>__<embedding_model>__v<n>. "
                f"Pre-existing legacy collections remain readable; only "
                f"creation of new non-conformant names is blocked. "
                f"Backfill / migration verbs may pass strict=False to "
                f"override."
            )

        if _bypass_canonical_schema(name):
            metadata: dict = {"hnsw:space": "cosine"}
            if self._local_mode:
                from nexus.config import load_config  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost
                cfg = load_config()
                metadata["hnsw:search_ef"] = cfg.get("search", {}).get("hnsw_ef", 256)
            kwargs: dict = {"embedding_function": None, "metadata": metadata}
        else:
            kwargs = {"embedding_function": self._embedding_fn(name)}
            if self._local_mode:
                from nexus.config import load_config  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost
                cfg = load_config()
                hnsw_ef = cfg.get("search", {}).get("hnsw_ef", 256)
                kwargs["metadata"] = {"hnsw:search_ef": hnsw_ef}
        return _vector_with_retry(
            self._client_for(name).get_or_create_collection,
            name, **kwargs,
        )

    def get_collection(self, name: str) -> Any:
        """Read-only collection access. Raises on missing collection
        (CloudClient surface; EphemeralClient + PersistentClient also
        raise). Used by read paths that should NOT auto-create
        collections — most importantly the ``nx-note://`` reader in
        :mod:`nexus.aspect_readers`, where a missing collection is a
        signal to surface ``ReadFail(reason='unreachable')`` rather
        than create an empty side-effect collection.
        """
        return _vector_with_retry(
            self._client_for(name).get_collection, name,
        )

    def get_embeddings(self, collection_name: str, ids: list[str]) -> "np.ndarray":
        """Fetch embeddings for specific document IDs.

        Returns an ``(N, D)`` float32 ndarray with rows in REQUEST order;
        ids the store does not have are dropped (``N < len(ids)`` is the
        caller's per-collection failure signal). Used by semantic clustering's
        fallback and the opt-in contradiction flag, which fetch vectors only
        for the rows they need.

        nexus-pebfx.7 critic finding: Chroma's ``col.get(ids=...)`` returns
        rows in its INTERNAL insertion order (``ORDER BY embeddings_t.id``),
        not request order — the previous positional ``np.array(...)`` could
        misattribute embeddings to the wrong results whenever insertion
        order differed from request order (false contradiction flags, wrong
        cluster geometry). Reorder explicitly, exactly like the service
        path's ``PgVectorRepository.getEmbeddings``.
        """
        import numpy as np  # noqa: PLC0415 — heavy/optional dep deferred

        col = _vector_with_retry(
            self._client_for(collection_name).get_collection, collection_name,
        )
        result = _vector_with_retry(col.get, ids=ids, include=["embeddings"], sensitivity="include")
        by_id = dict(zip(result["ids"], result["embeddings"]))
        return np.array(
            [by_id[i] for i in ids if i in by_id], dtype=np.float32,
        )

    # ── Write ─────────────────────────────────────────────────────────────────

    def put(
        self,
        collection: str,
        content: str,
        title: str = "",
        tags: str = "",
        category: str = "",
        source_agent: str = "",
        store_type: str = "knowledge",
        ttl_days: int | None = None,
        catalog_doc_id: str = "",
    ) -> str:
        """Upsert *content* into *collection*. Returns the document ID.

        *ttl_days* — ``None``/omitted means permanent (RDR-194 D5,
        nexus-tk070.p6b fix-pass / nexus-24rof): an explicit ``ttl_days``
        that is ``0`` or negative is REJECTED loudly with :exc:`ValueError`
        naming the fix, never silently reinterpreted as permanent — this
        write path now matches the SQL ``nexus.memory.ttl_days`` /
        ``nexus.frecency`` (since dropped, nexus-6pfgb.42) /
        ``nexus.plans.ttl_days`` columns'
        CHECK-enforced contract, and closes the gap the initial P6b pass
        left open (that pass changed only the READ-path predicate in this
        class's :meth:`expire`, citing RDR-194 D5's "No other wire field
        changes" line — a misattributed escape clause: that line is about
        wire FIELD NAMING, not validation scope, per the substantive-critic
        finding that reopened this as nexus-24rof). A LEGACY on-disk chunk
        still carrying ``ttl_days=0`` from before this fix (or written by
        a caller outside this method — the code/prose/pdf indexer pipeline
        via :func:`nexus.metadata_schema.make_chunk_metadata` directly has
        no ``--ttl`` concept and is out of scope here) is still read as
        permanent by :func:`nexus.metadata_schema.is_expired`, now with an
        explicit warning logged on that read path — see that function's
        own docstring. Expiry of a row an older client wrote is computed Python-side via
        :func:`nexus.metadata_schema.is_expired` from
        ``indexed_at + ttl_days``; no separate ``expires_at`` field.

        RDR-236 Phase 4 Step 1 (nexus-6pfgb.65): the validated *ttl_days* is NOT written to the chunk row,
        which carries the CHUNK keys only. A note's TTL is its catalog entry's (``ttl_days`` and ``put_at``
        on its ``meta``), written by the caller's note writer; this facade has no catalog, so a TTL passed
        here is checked and then dropped, and :meth:`expire` finds no row to judge by it.

        Note (RDR-108 D1 / nexus-kmb6; width per RDR-180): The document ID
        is the content-derived natural ID — the FULL
        ``sha256(content).hexdigest()``.
        Identical content under any title in this collection collapses
        to one T3 record. Title is metadata only and does not influence
        identity. The second ``put`` of the same content with a
        different title overwrites the first put's ``title`` metadata
        on the shared row, so ``find_ids_by_title`` will return only
        the most recent title; if you need both titles to remain
        searchable, store them under distinct content (or rely on the
        catalog manifest for cross-title bookkeeping).

        MCP-stored docs are single-chunk by definition; this routes through
        :func:`nexus.metadata_schema.make_chunk_metadata` so every
        ALLOWED_TOP_LEVEL field is populated and the chash dual-write hook
        gets the chunk_text_hash it needs (closes the RDR-086 coverage hole
        for MCP-stored docs).

        ``catalog_doc_id`` (RDR-101 Phase 3 PR δ Stage B.4) is the
        catalog ``Document.doc_id`` (Tumbler string) for the
        single-chunk doc. Caller registers the catalog entry FIRST and
        passes the resulting tumbler so the T3 chunk lands with a
        cross-reference back to the catalog at write-time. Empty
        string is the legacy / no-catalog path; ``normalize`` Step 4c
        drops the field on the way to T3.
        """
        from nexus.metadata_schema import make_chunk_metadata  # noqa: PLC0415 — circular-dep avoidance (metadata_schema)

        # nexus-tk070.p6b fix-pass (nexus-24rof, RDR-194 D5): reject an
        # explicit non-positive ttl_days LOUDLY, before any side effect
        # (hashing, embedding-model lookup, or the write itself) — never
        # silently reinterpreted. Mirrors MemoryHandler.requirePositiveOrNullTtl's
        # message shape (Java engine side), translated to a Python ValueError.
        if ttl_days is not None and ttl_days <= 0:
            raise ValueError(
                f"ttl_days={ttl_days} is invalid: omit the argument or pass "
                "None for a permanent entry — ttl_days must be a positive "
                "integer number of days (0 does NOT mean permanent; None does)"
            )
        refuse_ttl_over_cap(ttl_days)

        # MCP-stored docs are single-chunk: chunk_text == content, so the
        # natural ID (the FULL chunk_text_hash, RDR-180 / nexus-jxizy.3)
        # equals content_hash. Identical content under any title in
        # this collection collapses to one T3 record by design.
        content_hash = hashlib.sha256(content.encode()).hexdigest()
        doc_id = content_hash

        # nexus-sghyo: client-side CCE embedding (via a client-constructed
        # voyageai.Client) is retired — the client no longer embeds via
        # Voyage. CCE collections (docs__, knowledge__, rdr__) in cloud
        # mode now route through the plain (non-CCE) write path below,
        # same as every other cloud-mode collection; the server embeds.

        # Derive content_type from the collection prefix so the factory
        # can stamp it through normalize().
        from nexus.metadata_schema import chunk_content_type_for_collection  # noqa: PLC0415 — circular-dep avoidance (metadata_schema)

        # This facade is the retired, test-only substrate and has no catalog: the name answers (RDR-229 P2.9).
        content_type = chunk_content_type_for_collection(collection, catalog=False)

        # The chunk row is the CHUNK keys only (RDR-236 Phase 4 Step 1): *title*, *tags*, *category*,
        # *ttl_days* and *source_agent* are the document's own facts and belong to its catalog entry, not
        # to this shared row. This facade writes only the chunk; the entry is the caller's (the MCP and
        # CLI put paths write it through ``nexus.catalog.note_write``).
        metadata = make_chunk_metadata(
            content_type=content_type,
            chunk_text_hash=content_hash,
            embedding_model=(
                embedding_model_for_collection_name(collection)
                or index_model_for_collection(collection)
            ),
        )

        # ``put`` is the operator / MCP single-document write path. The
        # user-facing ``--collection`` arg gets canonicalised by
        # :func:`nexus.corpus.t3_collection_name` before reaching
        # ``put``; internal test callers pass arbitrary literals. Keep
        # strict-mode-bypass localised to this method so test fixtures
        # do not need to know about RDR-103 conformance, while pipeline
        # writers (``upsert_chunks``, ``upsert_chunks_with_embeddings``,
        # ``update_chunks``) still get the strict default.
        col = self.get_or_create_collection(collection, strict=False)
        self._write_batch(
            col, collection, [doc_id], [content], [metadata],
            fail_on_oversized=True,
        )
        return doc_id

    def upsert_chunks(
        self,
        collection: str,
        ids: list[str],
        documents: list[str],
        metadatas: list[dict],
        *,
        force_re_embed: bool = False,
    ) -> None:
        """Upsert a batch of pre-chunked documents into *collection*.

        Validates each record against ChromaDB Cloud quota limits before any
        network call.  Splits the batch into ≤300-record chunks automatically.
        All metadata fields are passed through verbatim.

        ``strict=False`` on the underlying ``get_or_create_collection`` call
        because the indexer's direct ``get_or_create_collection`` calls (the
        canonical write path) already enforce conformant naming; this bulk
        writer is also called by import / migration verbs that legitimately
        operate on pre-existing legacy collections.

        ``force_re_embed`` (RDR-181 §Approach step 3): accepted for signature
        parity with :class:`~nexus.db.http_vector_client.HttpVectorClient`
        (the two are duck-typed drop-ins at call sites — see
        ``nexus.index_context.IndexContext.db``). It is a no-op HERE: the
        RDR-181 server-side existence-partition embed-skip lives entirely in
        ``PgVectorRepository`` (Postgres/service-mode engine); local Chroma
        mode has no such skip to bypass — ``col.upsert()`` always re-embeds
        via the collection's own embedding function regardless of this flag.

        ``delete_keys`` (nexus-w94eo / nexus-y8xjh) on
        :meth:`upsert_chunks_with_embeddings` and :meth:`update_chunks` is
        accepted for signature parity with
        :class:`~nexus.db.http_vector_client.HttpVectorClient` and IGNORED: the in-process store merges metadata at key level on both
        upsert and update and exposes no key-removal primitive, so a stale key
        survives a rewrite in this backend. Accepted, not honored: this class is
        not the serving path in either mode (``HttpVectorClient`` is), so the
        gap is confined to tests and tooling that construct it directly.
        """
        col = self.get_or_create_collection(collection, strict=False)
        self._write_batch(col, collection, ids, documents, metadatas)

    def upsert_chunks_with_embeddings(
        self,
        collection_name: str,
        ids: list[str],
        documents: list[str],
        embeddings: list[list[float]],
        metadatas: list[dict],
        *,
        force_re_embed: bool = False,
        delete_keys: list[str] | None = None,
    ) -> None:
        """Upsert chunks with pre-computed embeddings (bypasses ChromaDB's EF).

        Use this when the caller has already obtained embeddings via the Voyage AI
        Contextualized Chunk Embedding (CCE) API — for example, ``voyage-context-3``
        for ``docs__`` and ``knowledge__`` collections — and wishes to store them
        without triggering the collection's own embedding function.

        ChromaDB accepts pre-computed embeddings when ``embeddings=`` is supplied
        to ``col.upsert()``, even when the collection was created with an EF attached.

        Note: Per-record quota validation is intentionally skipped — callers are
        responsible for compliance (source data, e.g. from migration, is presumed valid).

        See ``upsert_chunks`` for why ``strict=False`` here, and for why
        ``force_re_embed`` is accepted-but-no-op in local/Chroma mode
        (RDR-181 — the embed-skip it bypasses is service-mode-only), and
        why ``delete_keys`` is accepted but not honored.
        """
        col = self.get_or_create_collection(collection_name, strict=False)
        self._write_batch(col, collection_name, ids, documents, metadatas, embeddings=embeddings)

    def update_chunks(
        self,
        collection: str,
        ids: list[str],
        metadatas: list[dict],
        *,
        delete_keys: list[str] | None = None,
    ) -> None:
        """Update chunk metadata without re-embedding.

        Preserves original document text and embedding vectors.
        Use for frecency-only reindex: update frecency_score without
        triggering expensive re-embedding.

        Every record is funnelled through the canonical metadata schema
        (nexus-40t) so enrichment post-passes can't overrun Chroma's
        32-key cap by merging fields on top of an already-full row.

        nexus-o6aa.9.16: programmatic vector-only collections
        (``taxonomy__*``) bypass the canonical schema — see
        :func:`_bypass_canonical_schema`.

        ``delete_keys``: accepted but not honored, see :meth:`upsert_chunks`.

        nexus-w94eo: an update is PARTIAL. The engine merges it into the
        stored row, and so does the in-process store, so only the keys the
        caller sent may reach it. ``normalize`` fills every missing key with
        its default (``content_type`` becomes ``prose``), and writing those
        defaults overwrote stored values the caller never touched, as the
        PDF post-pass's enrichment-only write showed. See
        :func:`_normalize_partial` for exactly which keys are kept.
        """
        if not _bypass_canonical_schema(collection):
            metadatas = [_normalize_partial(m, collection) for m in metadatas]
            for m in metadatas:
                validate(m)
        # See ``upsert_chunks`` for why ``strict=False`` here. Update
        # paths typically operate on existing collections (where the
        # strict guard is a no-op anyway), but a missing collection on
        # first frecency update should not raise.
        col = self.get_or_create_collection(collection, strict=False)
        size = QUOTAS.MAX_RECORDS_PER_WRITE
        with self._write_sem(collection):
            for start in range(0, len(ids), size):
                _vector_with_retry(
                    col.update,
                    ids=ids[start : start + size],
                    metadatas=metadatas[start : start + size],
                )

    # ── Read ──────────────────────────────────────────────────────────────────

    def search(
        self,
        query: str,
        collection_names: list[str],
        n_results: int = 10,
        where: dict | None = None,
        *,
        sensitivity: ReadSensitivity,
    ) -> list[dict]:
        """Semantic search over the given collections.

        ``sensitivity`` (RDR-243 Phase 2, nexus-rfvyy.7.8) is required, as on ``HttpVectorClient.search``. This
        facade serves injected clients (tests, ``--dry-run``) that carry no catalog flags, so ``exclude`` and
        ``include`` read alike here.

        Each collection is queried with its appropriate embedding model.
        Results are returned sorted by distance (closest first).
        Empty collections are skipped.

        *where* is an optional ChromaDB metadata filter applied to every collection.
        """
        check_read_sensitivity(sensitivity)
        results: list[dict] = []
        # Fix 3: track queried vs dimension-skipped counts for all-skipped ERROR.
        queried_count = 0
        dim_skipped_count = 0
        for name in collection_names:
            # nexus-sghyo: client-side CCE querying (via a client-
            # constructed voyageai.Client) is retired — the client no
            # longer embeds via Voyage. Every collection now queries
            # through its dispatched embedding function (raises for a
            # cloud-mode Voyage-token collection with no _ef_override —
            # see _build_embedding_fn).
            try:
                col = self._client_for(name).get_collection(
                    name, embedding_function=self._embedding_fn(name)
                )
            except _NotFoundErrors:
                continue  # collection doesn't exist, skip it
            count = _vector_with_retry(col.count)
            if count == 0:
                continue
            if self._local_mode:
                actual_n = min(n_results, count)
            else:
                actual_n = min(n_results, count, QUOTAS.MAX_QUERY_RESULTS)
                if n_results > QUOTAS.MAX_QUERY_RESULTS:
                    _log.warning(
                        "search_n_results_clamped",
                        requested=n_results,
                        actual=actual_n,
                        collection=name,
                    )
            # Fix 1: route through the invariant chokepoint.
            # In local mode _maybe_client_embed returns [norm_vec] so the
            # daemon receives an explicit embedding rather than delegating
            # to its unregistered server-side DefaultEmbeddingFunction.
            # In cloud mode it returns None and we pass query_texts so the
            # server embeds via its registered EF.
            embs = self._maybe_client_embed([query], name)
            if embs is not None:
                query_kwargs: dict = {
                    "query_embeddings": embs,
                    "n_results": actual_n,
                    "include": ["documents", "metadatas", "distances"],
                }
            else:
                query_kwargs = {
                    "query_texts": [query],
                    "n_results": actual_n,
                    "include": ["documents", "metadatas", "distances"],
                }
            if where is not None:
                query_kwargs["where"] = where
            # queried_count tracks only collections that reached col.query().
            # Empty collections (count==0) and missing collections
            # (NotFoundError) are skipped by earlier continue statements and
            # intentionally do NOT count -- the all-skipped ERROR is about
            # dimension mismatches on collections that exist and have data,
            # not about empty or absent ones.
            # Note: CCE collections raise fatally on dimension mismatch (no
            # dimension-skip path) and are not part of this count by design.
            queried_count += 1
            try:
                qr = _vector_with_retry(col.query, **query_kwargs)
            except _InvalidArgumentErrors as exc:
                # Dimension mismatch = collection was indexed with a
                # different embedding model than the one currently
                # configured. Crashes the whole multi-collection search
                # if we let it bubble. Skip this collection, warn, and
                # continue — issue #190 follow-up. Other
                # ``InvalidArgumentError`` subtypes (bad where clause,
                # malformed query, etc.) point at a caller bug and
                # must still surface.
                if "dimension" in str(exc).lower():
                    _log.warning(
                        "collection_dimension_mismatch_skipped",
                        collection=name,
                        error=str(exc),
                    )
                    dim_skipped_count += 1
                    continue
                raise
            for doc_id, doc, meta, dist in zip(
                qr["ids"][0],
                qr["documents"][0],
                qr["metadatas"][0],
                qr["distances"][0],
            ):
                # GH #373: ChromaDB can return None metadata entries for
                # corrupted or upsert-without-meta rows. The bare ``**meta``
                # then raises ``TypeError: 'NoneType' object is not a
                # mapping`` and kills the entire query, even though the
                # other rows in the result set are valid. Defensively
                # coerce + log so the row still surfaces with empty
                # metadata fields.
                if meta is None:
                    _log.warning(
                        "t3_query_meta_none",
                        doc_id=doc_id,
                        collection=name,
                    )
                    meta = {}
                elif not isinstance(meta, dict):
                    _log.warning(
                        "t3_query_meta_corrupt",
                        doc_id=doc_id,
                        collection=name,
                        meta_type=type(meta).__name__,
                    )
                    meta = {}
                results.append({"id": doc_id, "content": doc, "distance": dist, **meta})

        # Fix 3: defense-in-depth — if every queried collection was
        # dimension-skipped (all vectors mismatch the active embedder), the
        # silent zero-result path is indistinguishable from "no matching docs".
        # Log a distinct ERROR so operators can correlate with the root cause
        # (wrong embedder, or collections need reindexing) rather than assuming
        # the query had no relevant content.
        #
        # nexus-9tsdf (GH #1113): ``queried_count > 1`` — search_engine.py's
        # cross-corpus fan-out (nexus-o51et) calls this method once PER
        # collection (``collection_names`` is always a 1-item list from that
        # caller). With the old ``queried_count > 0`` guard, ANY single
        # dimension-mismatched orphan touched by a corpus=all search fired
        # this ERROR on every search call — "does not match ANY indexed
        # collection" read as total failure when e.g. 1 of 80 collections
        # mismatched and the other 79 searched fine. A single-collection
        # call cannot tell "this collection mismatches" (already the
        # WARNING above) apart from "the whole corpus mismatches" — that
        # distinction needs the caller's full scope, which only a direct,
        # genuinely multi-collection caller of THIS method has. Requiring
        # queried_count > 1 preserves the ERROR for such direct callers
        # (see test_local_daemon_client_embed.py's 2-collection-both-skip
        # case) while killing the false positive from the 1-collection
        # fan-out shape.
        if queried_count > 1 and queried_count == dim_skipped_count:
            _log.error(
                "search_all_collections_dimension_skipped",
                queried=queried_count,
                skipped=dim_skipped_count,
                hint=(
                    "The active embedder's dimension does not match any indexed "
                    "collection. Either install the matching embedder or reindex "
                    "the affected collections."
                ),
            )

        return sorted(results, key=lambda r: r["distance"])

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def expire(self) -> int:
        """Delete all expired entries from ``knowledge__*`` collections.

        Only queries the knowledge store — TTL-managed entries are written
        via ``nx store put`` which routes to the knowledge store.

        Expiry is computed from ``indexed_at + ttl_days`` Python-side
        (see :func:`nexus.metadata_schema.is_expired`). ``None``/absent
        ``ttl_days`` is the permanent sentinel (RDR-194 D5, nexus-tk070.p6b
        — retired the historical ``ttl_days == 0`` convention this
        docstring used to state; a legacy on-disk chunk carrying an
        explicit ``0`` from before that migration is STILL treated as
        permanent by :func:`is_expired`'s tolerant check, unaffected by
        this docstring update, because this is unstructured client-side
        JSON metadata with no population-wide rewrite possible — unlike
        the SQL ``nexus.frecency`` table, which the migration DID
        rewrite before it was dropped, nexus-6pfgb.42). Never expires regardless of indexed_at.

        Returns the total number of deleted documents.
        """
        from nexus.metadata_schema import is_expired  # noqa: PLC0415 — circular-dep avoidance (metadata_schema)

        # Metadata `where` filters only support numeric $lt/$gt, so
        # pre-filter by ttl_days > 0 (structurally excludes NULL, an
        # absent key, and 0 alike — jsonb_typeof(...)='number' AND >0,
        # see HttpVectorClient.expire's docstring for the full server-side
        # derivation of why this is ALSO correct post-RDR-194-D5, not just
        # pre-) then check indexed_at + ttl_days Python-side via
        # is_expired(). Already correct for the None sentinel unchanged —
        # this predicate needed no edit for the D5 flip, only its comment.
        now_iso = datetime.now(UTC).isoformat()
        ttl_where: dict = {"ttl_days": {"$gt": 0}}
        total = 0
        kc = self._client
        try:
            collections = kc.list_collections()
        except _NotFoundErrors:
            _log.warning("expire_skipped_knowledge_store_not_found")
            return 0
        from nexus.mcp_infra import get_collection_row  # noqa: PLC0415 — circular-dep avoidance (nexus.mcp_infra)

        for col_or_name in collections:
            name = col_or_name if isinstance(col_or_name, str) else col_or_name.name
            # RDR-204 Phase 3 repoint (nexus-ft04v.26), class (c): reads
            # the row directly (never nexus.corpus's name-parsing
            # primitives). A collection with no row (or a non-"knowledge"
            # row) is simply skipped this pass -- a background TTL sweep
            # must not guess, and missing one pass on an unregistered
            # legacy collection is not a correctness bug (it is picked up
            # once registered, or was never TTL-tagged content at all).
            row = get_collection_row(name)
            if row is None or row.get("content_type") != "knowledge":
                continue
            col = kc.get_collection(name)
            # Paginated accumulation: gather all expired IDs before deleting.
            # A single col.get() without limit silently truncates beyond 300
            # (ChromaDB Cloud hard limit).  Pagination stops when the returned
            # page is shorter than the limit (i.e. it was the last page).
            expired_ids: list[str] = []
            offset = 0
            page_limit = QUOTAS.MAX_RECORDS_PER_WRITE
            while True:
                result = _vector_with_retry(
                    col.get,
                    where=ttl_where,
                    include=["metadatas"],
                    limit=page_limit,
                    offset=offset, sensitivity="include",
                )
                page_ids = result["ids"]
                for doc_id, meta in zip(page_ids, result["metadatas"]):
                    if is_expired(meta, now_iso=now_iso):
                        expired_ids.append(doc_id)
                offset += len(page_ids)
                if len(page_ids) < page_limit:
                    break  # last page (short or empty)
            if expired_ids:
                self._delete_batch(col, name, expired_ids)
            total += len(expired_ids)
        return total

    # ── Collection management ─────────────────────────────────────────────────

    def list_store(
        self, collection: str, limit: int = 200, offset: int = 0,
    ) -> list[dict]:
        """Return metadata for entries in a single knowledge__ collection.

        Each entry is a dict with at minimum ``id``, ``title``, ``tags``,
        ``ttl_days``, and ``indexed_at``.  Returns an empty list when the
        collection does not exist.

        Supports offset-based pagination via ChromaDB's native offset param.
        """
        try:
            col = self._client_for(collection).get_collection(collection)
        except _NotFoundErrors:
            return []
        clamped = limit if self._local_mode else min(limit, QUOTAS.MAX_QUERY_RESULTS)
        with self._read_sem(collection):
            result = _vector_with_retry(
                col.get, include=["metadatas"], limit=clamped, offset=offset, sensitivity="include",
            )
        # GH #373 mirror: same None-meta defence as the query path; a
        # single corrupted row should not blank the whole listing.
        return [
            {"id": doc_id, **(meta if isinstance(meta, dict) else {})}
            for doc_id, meta in zip(result["ids"], result["metadatas"])
        ]

    def list_collections(
        self, lifecycle_state: str | None = None, *, strict: bool = False, routing: bool = False,
    ) -> list[dict]:
        """Return all T3 collections with their document counts.

        *routing* is accepted for parity with ``HttpVectorClient.list_collections`` and ignored: these rows
        are already complete, which is what an engine without the routing form answers too.

        *lifecycle_state* and *strict* match ``HttpVectorClient.list_collections``'s
        signature (the parity test compares them). This facade has no
        lifecycle filter and its listing never swallows an error, so both
        change nothing here.

        Queries the single ChromaDB client and parallelizes count queries
        up to 8 concurrent requests.

        RDR-204 Phase 3 (nexus-ft04v.26): each row also carries
        content_type/owner_id/embedding_model/lifecycle_state, mirroring
        what HttpVectorClient.list_collections() joins from the real
        engine's catalog row -- this class has no catalog to join
        against (T3Database is the retired Chroma-era, TEST-ONLY
        substrate; RDR-155 P4a.2 made HttpVectorClient the only
        production path), so these are derived from the name itself,
        exactly what a real Phase-1 backfill would have written for a
        genuinely-conformant test fixture name. Without this,
        nexus.mcp_infra's collection-row cache (built from whichever
        list_collections() the injected client provides) always reports
        "no row" for every T3Database-backed test, silently emptying
        resolve_corpus's bare-content-type fan-out for the entire test
        suite's primary substrate.
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed  # noqa: PLC0415 — stdlib import kept branch-local

        from nexus.catalog.rows.legacy_names import (  # noqa: PLC0415 — circular-dep avoidance (corpus)
            is_conformant_collection_name,
            parse_conformant_collection_name,
            split_candidate_collection_name,
        )

        try:
            raw = self._client.list_collections()
        except _NotFoundErrors:
            return []

        names = [c if isinstance(c, str) else c.name for c in raw]
        if not names:
            return []

        # class (d): synthesizes a row for a substrate with no catalog to
        # join against -- the same shape as orphan_backfill.py's
        # _content_type_for_collection, exactly what a real Phase-1
        # backfill would have written for a genuinely-conformant name.
        def _derived_row_fields(name: str) -> dict:
            if is_conformant_collection_name(name):
                parsed = parse_conformant_collection_name(name)
                return {
                    "content_type": parsed["content_type"],
                    "owner_id": parsed["owner_id"],
                    "embedding_model": parsed["embedding_model"],
                    "lifecycle_state": "live",
                }
            content_type, owner_id = split_candidate_collection_name(name)
            return {
                "content_type": content_type,
                "owner_id": owner_id or name,
                "embedding_model": "",
                "lifecycle_state": "live",
            }

        def _count(name: str) -> dict:
            col = self._client.get_collection(name)
            return {
                "name": name, "count": _vector_with_retry(col.count),
                **_derived_row_fields(name),
            }

        result: list[dict] = []
        with ThreadPoolExecutor(max_workers=min(8, len(names))) as pool:
            futures = {pool.submit(_count, n): n for n in names}
            for future in as_completed(futures):
                try:
                    result.append(future.result())
                except Exception as exc:  # noqa: BLE001 — per-collection count failure in thread pool; logged, other collections counted
                    name = futures[future]
                    _log.warning("list_collections_count_failed", collection=name, error=str(exc))
        return sorted(result, key=lambda r: r["name"])

    def collection_exists(self, name: str) -> bool:
        """Return True if the collection already exists in T3 (no create side-effect)."""
        try:
            self._client_for(name).get_collection(name)
            return True
        except _NotFoundErrors:
            return False

    def collection_probe(self, name: str) -> "CollectionState":
        """Three-state existence probe: PRESENT / TOMBSTONED / ABSENT (nexus-9n485).

        T3Database (Chroma / InMemoryVectorClient) has no collection-level
        soft-delete concept at all — :meth:`collection_exists` is already a
        raw physical check, unlike :class:`~nexus.db.http_vector_client.HttpVectorClient`'s
        tombstone-filtered read. This degrades to the same two-state answer
        :meth:`collection_exists` gives: :data:`CollectionState.TOMBSTONED` is
        never returned here. Provided for interface parity so callers that
        accept either backend can call ``.collection_probe()`` uniformly
        (see :func:`nexus.db.collection_state.probe_collection_state`, which
        dispatches correctly without needing this method to exist).
        """
        from nexus.db.collection_state import CollectionState  # noqa: PLC0415 — deferred to avoid an import cycle (collection_state -> t3)

        return CollectionState.PRESENT if self.collection_exists(name) else CollectionState.ABSENT

    def delete_collection(self, name: str) -> None:
        """Delete a T3 collection entirely."""
        self._client_for(name).delete_collection(name)

    def rename_collection(self, old: str, new: str) -> None:
        """Rename a T3 collection via ``collection.modify(name=new)``.

        ChromaDB exposes ``modify(name=...)`` as an O(1) metadata-only
        rename — no embedding re-upload, no data movement. nexus-1ccq
        exposes this primitive as ``nx collection rename``. Caller
        guarantees ``new`` does not collide (we raise here if it does).
        """
        from nexus.corpus import validate_collection_name  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost
        validate_collection_name(new)
        client = self._client_for(old)
        if self.collection_exists(new):
            raise ValueError(
                f"cannot rename to {new!r}: a collection with that name already exists",
            )
        col = client.get_collection(old)
        col.modify(name=new)
        # Bust the embedding-function cache under the old key so the next
        # caller fetching ``new`` does not reuse an unrelated EF.
        with self._ef_lock:
            self._ef_cache.pop(old, None)

    def list_unique_source_paths(self, collection_name: str) -> list[str]:
        """Return every distinct ``source_path`` value present in *collection_name*.

        Paginates ``col.get()`` to respect the ChromaDB Cloud 300-record
        limit and dedupes locally. Empty / missing source_path values
        are skipped — those are MCP-put chunks that have no on-disk
        source by design (the prune-stale CLI must not flag them).

        nexus-u7r0 (P1.4 / RDR-090): the staleness sweep needs to
        iterate the unique source paths in a collection so it can
        ``Path(...).exists()`` each one and ``delete_by_source`` the
        misses. There was no batched accessor for this before.
        Returns empty list if the collection does not exist.
        """
        try:
            col = self._client_for(collection_name).get_collection(collection_name)
        except _NotFoundErrors:
            return []
        seen: set[str] = set()
        offset = 0
        page_limit = QUOTAS.MAX_RECORDS_PER_WRITE
        while True:
            result = _vector_with_retry(
                col.get,
                include=["metadatas"],
                limit=page_limit,
                offset=offset, sensitivity="include",
            )
            page_metas = result.get("metadatas") or []
            page_ids = result.get("ids") or []
            if not page_ids:
                break
            for meta in page_metas:
                if not isinstance(meta, dict):
                    continue
                src = meta.get("source_path") or ""
                if src:
                    seen.add(src)
            offset += len(page_ids)
            if len(page_ids) < page_limit:
                break
        return sorted(seen)

    def ids_for_source(self, collection_name: str, source_path: str) -> list[str]:
        """Return all chunk IDs for a given source path. Does not fetch content.

        Paginates ``col.get()`` to respect the ChromaDB Cloud 300-record limit.
        Returns empty list if the collection does not exist.
        """
        try:
            col = self._client_for(collection_name).get_collection(collection_name)
        except _NotFoundErrors:
            return []
        ids: list[str] = []
        offset = 0
        page_limit = QUOTAS.MAX_RECORDS_PER_WRITE
        while True:
            result = _vector_with_retry(
                col.get,
                where={"source_path": source_path},
                include=[],
                limit=page_limit,
                offset=offset, sensitivity="include",
            )
            page_ids = result["ids"]
            ids.extend(page_ids)
            offset += len(page_ids)
            if len(page_ids) < page_limit:
                break
        return ids

    def delete_by_source(self, collection_name: str, source_path: str) -> int:
        """Delete all chunks for a given source path. Returns count deleted.

        Uses paginated ``col.get()`` to avoid the ChromaDB Cloud 300-record
        truncation limit.  Same short-page termination pattern as ``expire()``.
        """
        try:
            col = self._client_for(collection_name).get_collection(collection_name)
        except _NotFoundErrors:
            return 0
        ids = self.ids_for_source(collection_name, source_path)
        if ids:
            self._delete_batch(col, collection_name, ids)
        return len(ids)

    def ids_for_doc_id(
        self,
        collection_name: str,
        doc_id: str,
        *,
        catalog: object,
    ) -> list[str]:
        """Return the T3 chunk IDs for a catalog ``doc_id`` (RDR-108
        Phase 4b / nexus-kosc).

        Resolves via the catalog's ``document_chunks`` manifest:
        ``Catalog.get_chunk_chashes(doc_id)`` returns the ordered chashes
        that compose the document; each chunk's natural ID is
        the full chash hex (RDR-180). ``col.get(ids=...)`` filters the
        list to chunks actually present in T3 (so a stale manifest entry
        for a since-deleted chunk does not surface). Returns empty list
        if the collection does not exist or the manifest has no rows.

        ``catalog`` is required (no metadata fallback): post-Phase-3
        chunks no longer carry ``doc_id`` in their metadata, so the
        prior ``where={"doc_id": ...}`` query returned empty for them.
        """
        try:
            col = self._client_for(collection_name).get_collection(collection_name)
        except _NotFoundErrors:
            return []
        chashes = catalog.get_chunk_chashes(doc_id)
        if not chashes:
            return []
        candidate_ids = list(chashes)  # RDR-180: the full chash IS the id
        # ChromaDB ``get(ids=...)`` returns only ids actually present in
        # the collection. Page in MAX_RECORDS_PER_WRITE batches so large
        # documents stay within the per-request quota.
        page_limit = QUOTAS.MAX_RECORDS_PER_WRITE
        present: list[str] = []
        for i in range(0, len(candidate_ids), page_limit):
            batch = candidate_ids[i : i + page_limit]
            result = _vector_with_retry(col.get, ids=batch, include=[], sensitivity="include")
            present.extend(result["ids"])
        return present

    def delete_by_doc_id(
        self,
        collection_name: str,
        doc_id: str,
        *,
        catalog: object,
    ) -> int:
        """Delete all chunks for a catalog ``doc_id``. Returns count.

        Resolves chunk IDs via :meth:`ids_for_doc_id` (which consults
        the catalog manifest, RDR-108 Phase 4b / nexus-kosc) then
        deletes them in MAX_RECORDS_PER_WRITE batches. ``catalog`` is
        required for the same reason it is on ``ids_for_doc_id``: post-
        Phase-3 chunks no longer carry ``doc_id`` in their metadata.
        """
        try:
            col = self._client_for(collection_name).get_collection(collection_name)
        except _NotFoundErrors:
            return 0
        ids = self.ids_for_doc_id(collection_name, doc_id, catalog=catalog)
        if ids:
            self._delete_batch(col, collection_name, ids)
        return len(ids)

    def list_chunks_with_metadata(
        self,
        collection_name: str,
        *,
        fields: tuple[str, ...] = ("doc_id", "indexed_at"),
    ) -> Iterator[tuple[str, dict[str, str]]]:
        """Yield ``(chunk_id, metadata_subset)`` for every chunk in a collection.

        Paginates ``col.get()`` to respect the ChromaDB Cloud 300-record
        limit. ``metadata_subset`` contains only the requested ``fields``,
        with empty strings for missing keys, so callers do not need to
        guard each key access. The default fields support RDR-101 Phase 6
        ``nx t3 gc`` (``doc_id`` for orphan detection, ``indexed_at`` for
        the orphan-window filter). Since RDR-192 Step 8 (nexus-wbfpw.18) that
        verb takes its candidates from the engine instead and no longer calls
        this.
        """
        try:
            col = self._client_for(collection_name).get_collection(collection_name)
        except _NotFoundErrors:
            return
        offset = 0
        page_limit = QUOTAS.MAX_RECORDS_PER_WRITE
        while True:
            result = _vector_with_retry(
                col.get,
                include=["metadatas"],
                limit=page_limit,
                offset=offset, sensitivity="include",
            )
            page_ids = result.get("ids") or []
            page_metas = result.get("metadatas") or []
            if not page_ids:
                break
            for cid, meta in zip(page_ids, page_metas):
                if not isinstance(meta, dict):
                    meta = {}
                yield cid, {f: str(meta.get(f, "")) for f in fields}
            offset += len(page_ids)
            if len(page_ids) < page_limit:
                break

    def update_source_path(
        self, collection_name: str, old_path: str, new_path: str
    ) -> int:
        """Rewrite source_path metadata for all chunks matching old_path.

        Paginates via col.get() to respect Cloud's 300-record batch limit.
        Returns count of chunks updated. Idempotent.
        """
        try:
            col = self._client_for(collection_name).get_collection(collection_name)
        except _NotFoundErrors:
            return 0
        ids: list[str] = []
        metadatas: list[dict] = []
        offset = 0
        page_limit = QUOTAS.MAX_RECORDS_PER_WRITE
        while True:
            result = _vector_with_retry(
                col.get,
                where={"source_path": old_path},
                include=["metadatas"],
                limit=page_limit,
                offset=offset, sensitivity="include",
            )
            page_ids = result["ids"]
            page_metas = result["metadatas"]
            for i, mid in enumerate(page_ids):
                ids.append(mid)
                updated = dict(page_metas[i])
                updated["source_path"] = new_path
                metadatas.append(updated)
            offset += len(page_ids)
            if len(page_ids) < page_limit:
                break
        if not ids:
            return 0
        size = QUOTAS.MAX_RECORDS_PER_WRITE
        with self._write_sem(collection_name):
            for start in range(0, len(ids), size):
                _vector_with_retry(
                    col.update,
                    ids=ids[start:start + size],
                    metadatas=metadatas[start:start + size],
                )
        return len(ids)

    def get_by_id(self, collection: str, doc_id: str, *, sensitivity: ReadSensitivity) -> dict | None:
        """Retrieve a single entry by its exact document ID.

        Returns a dict with ``id``, ``content``, and all metadata fields,
        or ``None`` if the entry does not exist. ``sensitivity`` is required (RDR-243 Phase 2, nexus-rfvyy.7.8);
        see :meth:`search`.
        """
        check_read_sensitivity(sensitivity)
        try:
            col = self._client_for(collection).get_collection(collection)
        except _NotFoundErrors:
            return None
        with self._read_sem(collection):
            result = _vector_with_retry(
                col.get, ids=[doc_id], include=["documents", "metadatas"], sensitivity=sensitivity,
            )
        if not result["ids"]:
            return None
        return {
            "id": result["ids"][0],
            "content": result["documents"][0],
            **result["metadatas"][0],
        }

    def delete_by_id(self, collection: str, doc_id: str) -> bool:
        """Delete a single entry by its exact document ID. Returns True if found and deleted."""
        try:
            col = self._client_for(collection).get_collection(collection)
        except _NotFoundErrors:
            return False
        result = _vector_with_retry(col.get, ids=[doc_id], include=[], sensitivity="include")
        if not result["ids"]:
            return False
        _vector_with_retry(col.delete, ids=[doc_id])
        return True

    def find_ids_by_title(self, collection: str, title: str) -> list[str]:
        """Return all document IDs whose title metadata exactly matches *title*.

        The test-only facade reads the stored row. The production client
        (``HttpVectorClient.find_ids_by_title``) answers from the catalog since RDR-236 Phase 4 Step 1,
        when chunk rows stopped carrying a title.

        Uses paginated ``col.get()`` to avoid the ChromaDB Cloud 300-record
        truncation limit.
        """
        try:
            col = self._client_for(collection).get_collection(collection)
        except _NotFoundErrors:
            return []
        ids: list[str] = []
        offset = 0
        page_limit = QUOTAS.MAX_RECORDS_PER_WRITE
        while True:
            result = _vector_with_retry(
                col.get,
                where={"title": title},
                include=[],
                limit=page_limit,
                offset=offset, sensitivity="include",
            )
            page_ids = result["ids"]
            ids.extend(page_ids)
            offset += len(page_ids)
            if len(page_ids) < page_limit:
                break
        return ids

    def existing_ids(self, collection: str, ids: list[str]) -> set[str]:
        """Return the subset of *ids* that exist in *collection*.

        Batched at ``QUOTAS.MAX_RECORDS_PER_WRITE`` (300) per page to stay
        inside ChromaDB Cloud's free-tier per-call cap. Missing collections
        resolve to an empty set rather than raising — the caller ``nx
        catalog verify`` (GH #249) treats a missing collection the same as
        missing ids.

        Cheap: ``include=[]`` skips documents/embeddings/metadatas entirely,
        so the server-side work is a pure ANN-less presence check.
        """
        if not ids:
            return set()
        try:
            col = self._client_for(collection).get_collection(collection)
        except _NotFoundErrors:
            return set()
        found: set[str] = set()
        page = QUOTAS.MAX_RECORDS_PER_WRITE
        with self._read_sem(collection):
            for i in range(0, len(ids), page):
                batch = ids[i : i + page]
                result = _vector_with_retry(col.get, ids=batch, include=[], sensitivity="include")
                found.update(result["ids"])
        return found

    def batch_delete(self, collection: str, ids: list[str]) -> None:
        """Delete *ids* from *collection* in write-semaphore-bounded batches."""
        if not ids:
            return
        try:
            col = self._client_for(collection).get_collection(collection)
        except _NotFoundErrors:
            return
        self._delete_batch(col, collection, ids)

    def collection_info(self, name: str) -> dict:
        """Return metadata for a collection (count, metadata dict).

        Raises KeyError if the collection does not exist.
        """
        try:
            col = self._client_for(name).get_collection(name)
        except _NotFoundErrors:
            raise KeyError(f"Collection not found: {name!r}") from None
        return {"count": _vector_with_retry(col.count), "metadata": col.metadata or {}}

    def collection_metadata(self, collection_name: str) -> dict:
        """Return metadata dict for a collection.

        Keys returned: ``name``, ``count``, ``embedding_model`` (query-time model),
        ``index_model`` (index-time model, may differ for CCE collections).

        Raises KeyError if the collection does not exist.
        """
        try:
            col = self._client_for(collection_name).get_collection(collection_name)
        except _NotFoundErrors:
            raise KeyError(f"Collection not found: {collection_name!r}") from None
        parsed = embedding_model_for_collection_name(collection_name)
        return {
            "name": collection_name,
            "count": _vector_with_retry(col.count),
            "embedding_model": parsed or embedding_model_for_collection(collection_name),
            "index_model": parsed or index_model_for_collection(collection_name),
        }


@dataclass
class VerifyResult:
    """Result of a collection health verification probe."""

    status: str  # "healthy", "degraded", "broken", "skipped"
    doc_count: int
    probe_doc_id: str | None = None
    distance: float | None = None
    metric: str = "unknown"
    probe_hit_rate: float | None = None


def verify_collection_deep(db: "T3Database", collection_name: str) -> VerifyResult:
    """Verify retrieval health by probing up to 5 known documents.

    Samples up to 5 stored documents with an unfiltered ``get``, queries each,
    and checks if the original document appears in top-10 results.  Reports ``probe_hit_rate``
    as a crude Robustness-delta@K proxy.

    Raises KeyError if the collection does not exist.
    """
    info = db.collection_info(collection_name)
    count = info["count"]

    if count < 2:
        return VerifyResult(status="skipped", doc_count=count)

    # Public surface only: ``HttpVectorClient`` (the production handle) has no ``_client_for`` and its collection
    # handle has no ``peek`` (nexus-9biyo). An unfiltered ``get(limit=5)`` is the same first-five sample.
    col = db.get_collection(collection_name)
    peek = col.get(limit=5, include=["documents"], sensitivity="include")

    if not peek["ids"]:
        return VerifyResult(status="skipped", doc_count=0)

    probe_ids = peek["ids"]
    probe_docs = peek.get("documents") or [""] * len(probe_ids)

    from nexus.db.http_vector_client import is_service_backed  # noqa: PLC0415 — circular-dep avoidance (db.http_vector_client)

    if is_service_backed(db):
        metric = "cosine"  # pgvector HNSW cosine; the service exposes no collection metadata
    elif db._local_mode:
        # Test-only facade over an injected client: the collection's own distance space, l2 when unstated.
        metric = (getattr(col, "metadata", None) or {}).get("hnsw:space", "l2")
    else:
        metric = "cosine"

    found_count = 0
    last_distance: float | None = None
    probed_count = 0

    for pid, pdoc in zip(probe_ids, probe_docs):
        words = (pdoc or "").split()[:50]  # a reference-only chunk (RDR-169) has null text
        query = " ".join(words).strip()
        if not query:
            continue
        probed_count += 1
        results = db.search(query=query, collection_names=[collection_name], n_results=10, sensitivity="include")
        found = [r for r in results if r["id"] == pid]
        if found:
            found_count += 1
            last_distance = found[0]["distance"]

    if probed_count == 0:
        return VerifyResult(status="skipped", doc_count=count, probe_doc_id=probe_ids[0])

    probe_hit_rate = found_count / probed_count
    first_probe_id = probe_ids[0]

    if probe_hit_rate == 1.0:
        status = "healthy"
    elif probe_hit_rate > 0:
        status = "degraded"
    else:
        status = "broken"

    return VerifyResult(
        status=status,
        doc_count=count,
        probe_doc_id=first_probe_id,
        distance=last_distance,
        metric=metric,
        probe_hit_rate=probe_hit_rate,
    )


def apply_hnsw_ef(db: "T3Database") -> int:
    """Apply HNSW search_ef tuning to all local-mode collections.

    Iterates all collections in *db* and calls ``col.modify()`` to set
    ``hnsw:search_ef`` to the value from config (default 256).

    Returns the number of collections updated, or 0 if *db* is in cloud mode
    (SPANN does not use HNSW tuning parameters) or is the service-backed
    handle (the chroma ``hnsw:search_ef`` knob retired with the serving
    path — pgvector tunes HNSW server-side via ``SET LOCAL
    hnsw.iterative_scan``; RDR-155 P4a.2, nexus-1k8s1).
    """
    from nexus.db.http_vector_client import is_service_backed  # noqa: PLC0415 — circular-dep avoidance (db.http_vector_client)

    if is_service_backed(db):
        return 0
    if not db._local_mode:
        return 0

    from nexus.config import load_config  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost
    cfg = load_config()
    hnsw_ef: int = cfg.get("search", {}).get("hnsw_ef", 256)

    collections = _vector_with_retry(db._client.list_collections)
    count = 0
    for col in collections:
        _vector_with_retry(col.modify, metadata={"hnsw:search_ef": hnsw_ef})
        count += 1
    return count
