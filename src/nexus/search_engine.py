# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Search engine: cross-corpus orchestration."""
from __future__ import annotations

import itertools
import math
import os
import re
import contextvars
import threading
import time
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

import structlog

from nexus import call_deadline
from nexus.collection_route import listing_content_type, row_content_type
from nexus.config import TuningConfig, get_telemetry_config, is_local_mode, load_config
from nexus.sensitive_output import tumbler_order_key
from nexus.sensitivity import ReadSensitivity
from nexus.context_annotations import (  # noqa: F401 — owner_titles is re-exported: callers import it from here
    DISPLAY_SOURCE_PATH_KEY,
    OWNER_AGENTS_KEY,
    OWNER_BIB_KEY,
    OWNER_CHUNK_COUNT_KEY,
    OWNER_FACTS_KEY,
    DOC_ID_INFERRED_KEY,
    OWNER_FRECENCY_KEY,
    OWNER_QUALITY_KEY,
    OWNER_RESOLVE_CAP,
    agreed_facts,
    entry_facts,
    owner_titles,
)
from nexus.catalog.rows.legacy_names import embedding_model_for_collection_name
from nexus.collection_errors import RetiredNoSuccessorError
from nexus.corpus import LOCAL_EMBEDDING_MODELS, candidate_content_type, resolve_row_preferred
from nexus.db.http_vector_client import (
    HttpVectorClient,
    PerCollectionEnvelopeError,
    SearchFanoutExhausted,
    SearchStatementTimeout,
    SensitivityExcludeUnavailable,
    VectorServiceError,
    per_collection_route_enabled,
    route_lexical_enabled,
)
from nexus.errors import SearchEmbeddingProfileMismatchError, is_embedding_profile_mismatch_error_text
from nexus import rerank_budget as _rerank_budget_mod
from nexus.rerank_budget import RerankBudget
from nexus.topic_route import TopicRouteTally, is_prose, unrouted_reason
from nexus.topic_route import validate as validate_topic_route
from nexus.types import SearchResult

_log = structlog.get_logger(__name__)

__all__ = [
    "search_cross_corpus",
    "_overfetch_multiplier",
    "SearchDiagnostics",
    "apply_ranking_boosts",
    "boost_window_size",
    "apply_file_diversity_cap",
    "LexicalLegUnavailableError",
]


class LexicalLegUnavailableError(RuntimeError):
    """``--lexical`` was asked of a backend with no hybrid-search route.

    RDR-217 P3. Raised rather than degraded, by Sam's decision of 2026-09-19:
    the lexical leg is never a silent default and never a silent absence. The
    duck-typed ``t3`` in :func:`search_cross_corpus` spans ``HttpVectorClient``
    (which has the route) and ``T3Database`` (which does not), and the failure
    this prevents is the quiet one — vector-only rows returned for a lexical
    request look entirely plausible. Phase 1 measured the cost: the vector leg
    scores 0.167 precision@10 on rare tokens against the lexical leg's 0.698,
    and missed one query entirely.
    """


@dataclass
class SearchDiagnostics:
    """Per-call threshold-filter telemetry (RDR-087 Phase 1.2).

    ``per_collection`` maps name → ``(raw, dropped, threshold, top_distance)``
    where *top_distance* is the minimum (best-ranked, i.e. closest-to-query)
    distance among dropped candidates for that collection, or ``None`` when
    nothing was dropped. The name ``top_distance`` matches the RDR-087 stderr
    format (the "top of the ranking"); internally it is a ``min`` over dropped
    distances because smaller cosine distance = higher rank.

    ``kept`` maps name → the number of rows that collection contributes to the
    engine's candidate pool (nexus-079ly): the rows it holds after the
    engine's global cut and the lexical union, BEFORE the topic post-filter,
    the enrichment cap and the caller's page slice. Read it through
    :meth:`kept_for`. The cut that decides it is the
    engine pool limit (at least 300 rows, 1000 with rerank), not
    ``--limit``/``-n``: a collection whose rows all rank below ``-n`` still counts
    as kept. *raw* and *dropped* are the engine's per-collection counts, taken
    BEFORE that cut: on the per-collection route a collection can hold
    ``raw > 0`` and ``dropped == 0`` yet contribute nothing because the pool
    limit cut all its rows. A ``--lexical`` row may duplicate a vector row the
    engine dropped by threshold; the engine reports no dropped ids, so that
    overlap is not corrected and lexical rows never touch *raw* or *dropped*.
    On the batched route *kept* is ``raw - dropped``, as it always was. On the
    per-collection route ``kept == 0`` therefore means "contributed no rows to
    the candidate pool" (so ``zero_hit_rate`` in search telemetry counts a
    collection cut entirely by the pool limit as a zero hit), not "the
    threshold dropped everything"; ``worst_offender`` requires both.
    ``zero_hit_rate`` mixes the two meanings across its window until the
    per-collection route is the only one.

    The struct is populated by ``search_cross_corpus`` when the caller passes
    ``diagnostics_out=[]``; the CLI reads ``worst_offender()`` to emit the
    silent-zero stderr note. The engine itself never emits stderr.
    """

    per_collection: dict[str, tuple[int, int, float | None, float | None]] = field(
        default_factory=dict,
    )
    total_dropped: int = 0
    total_raw: int = 0
    # nexus-pebfx.8: collections the backend refused to serve (e.g. service-mode
    # HTTP 400 on an embedding-space mismatch), name → error text. These are
    # excluded from ``per_collection`` so threshold telemetry stays clean.
    failed_collections: dict[str, str] = field(default_factory=dict)
    #: name → rows contributed to the engine's candidate pool (nexus-079ly).
    #: Last field so positional construction stays additive. Empty for a
    #: hand-built struct; :meth:`kept_for` then falls back to ``raw - dropped``.
    kept: dict[str, int] = field(default_factory=dict)
    #: nexus-jypmj: rows the engine returned that were NOT in the active ``chash_allow`` list, dropped client-side. A
    #: non-zero count means the engine ignored the key (a rollback, or a replica older than the cached capability
    #: flag), so the run's document confinement did not hold at the engine.
    chash_allow_dropped: int = 0

    def kept_for(self, name: str) -> int:
        """Rows *name* contributes to the engine's candidate pool.

        The explicit ``kept`` figure when the search recorded one, else
        ``raw - dropped`` for a struct built without it.
        """
        if name in self.kept:
            return self.kept[name]
        raw, dropped = self.per_collection.get(name, (0, 0))[:2]
        return raw - dropped

    def collections_with_drops(self) -> int:
        return sum(
            1 for _, dropped, _, _ in self.per_collection.values() if dropped > 0
        )

    def worst_offender(self) -> tuple[str, float | None, float] | None:
        """Return ``(name, threshold, top_distance)`` for the worst offender.

        Worst offender = collection where every candidate was dropped and
        which contributed no row to the candidate pool, with the highest
        ``top_distance`` among those. ``None`` when no collection had every
        candidate filtered.
        """
        candidates = [
            (name, threshold, top_dist)
            for name, (raw, dropped, threshold, top_dist) in self.per_collection.items()
            if raw > 0 and dropped == raw and self.kept_for(name) == 0
            and top_dist is not None
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda item: item[2])

def _positions_owner(candidates: list[dict], collection: str) -> dict | None:
    """The chash-positions row a hit takes as its owner (nexus-6pfgb.52): the
    smallest doc_id among the rows homed in the hit's own ``collection``, else
    the smallest doc_id overall. A row without a ``collection`` (an engine
    before that field) is homed nowhere, so such rows only ever fall to the
    second rule. ``min`` keeps the first of equal doc_ids, which is the lowest
    position, the engine's ``ORDER BY doc_id, position``."""
    homed = [c for c in candidates if collection and c.get("collection") == collection]
    pool = homed or candidates
    return min(pool, key=lambda c: c["doc_id"]) if pool else None


#: Metadata key: the owner lookup that says which documents (and whether any is sensitive) hold a hit failed, so a
#: hit the engine did not flag cannot be shown to be clean. Read by ``nexus.sensitive_output.hit_facts``.
OWNER_LOOKUP_FAILED_KEY = "_owner_lookup_failed"


def _mark_owner_lookup_failed(results: list[SearchResult]) -> None:
    """RDR-243 Phase 3 fix r1 (nexus-rfvyy.8): stamp every hit whose engine row carried no ``sensitive`` flag (an
    engine that predates the field) with :data:`OWNER_LOOKUP_FAILED_KEY`. The output posture then treats it as
    sensitive: "could not look" is not "clean". A hit with the engine's flag keeps it; the engine is the authority."""
    for r in results:
        if not isinstance(r.metadata.get("sensitive"), bool):
            r.metadata[OWNER_LOOKUP_FAILED_KEY] = True


def _attach_from_chash_positions(
    results: list[SearchResult], chashes: list[str], catalog: Any,
) -> bool:
    """Stamp ``doc_id``, ``chunk_count`` and ``chunk_index`` from the engine's
    chash-positions route (nexus-opxwd). ``True`` when every result that has a
    chash was fully served, so the caller skips the manifest path; ``False``
    (touching nothing) when the route is absent, fails, or any result is left
    unserved, such as a legacy chunk naming a doc the route did not return.

    The route is tenant-wide, but each row carries the ``collection`` it is
    homed in. A chash held by several documents resolves as the manifest
    fallback does (``_fallback_owner``): the smallest doc_id homed in the hit's
    collection, else the smallest doc_id in text order (``_positions_owner``).
    Text order equals the engine's ``ORDER BY doc_id`` only under C collation,
    which the local bundle has (``initdb --no-locale``); the cloud collation is
    not verified in this repo. Otherwise the same stamps as the manifest path:
    that doc's whole-manifest row count, the chash's first position in it, a
    legacy ``doc_id`` already on the result kept, and fields already present
    never overwritten. A row that already names its owner is not touched.
    """
    lookup = getattr(catalog, "chash_positions", None)
    if lookup is None:
        return False
    try:
        rows = lookup([c for c in chashes if c])
    except Exception:  # noqa: BLE001 — best-effort; the manifest path below still runs
        _log.debug("attach_chash_positions_failed", exc_info=True)
        _mark_owner_lookup_failed(results)
        return False
    if not isinstance(rows, list):
        _mark_owner_lookup_failed(results)
        return False
    by_chash: dict[str, list[dict]] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("chash") and row.get("doc_id"):
            by_chash.setdefault(row["chash"], []).append(row)
    plan: list[tuple[SearchResult, str, dict]] = []
    for r, chash in zip(results, chashes):
        if not chash:
            continue
        candidates = by_chash.get(chash, [])
        wanted = r.metadata.get("doc_id")
        if wanted:
            match = next((c for c in candidates if c["doc_id"] == wanted), None)
        else:
            match = _positions_owner(candidates, r.collection)
        if match is None:
            if wanted or candidates:
                return False  # a legacy doc_id the route did not return: manifest path
            continue  # no manifest row anywhere, same as the manifest path
        plan.append((r, chash, match))
    for r, chash, match in plan:
        # nexus-sis0m.5: every document holding the chash, for the title.
        r.metadata["_owner_doc_ids"] = list(dict.fromkeys(c["doc_id"] for c in by_chash[chash]))
        # RDR-243 Phase 3 (nexus-rfvyy.8.2): EVERY live owner the route flags sensitive, not just the chosen one's
        # flag. A chash held by a sensitive and a plain document still names the sensitive one here, and the output
        # posture takes the lowest of them for its stub line. Stamped only when there is one, so a clean page's
        # metadata is what it was. The engine's own per-hit ``sensitive`` field stays the authority on whether the
        # hit is sensitive; this says which documents.
        sensitive_owners = sorted(
            {c["doc_id"] for c in by_chash[chash] if c.get("sensitive") is True}, key=tumbler_order_key,
        )
        if sensitive_owners:
            r.metadata["sensitive_owners"] = sensitive_owners
        if not r.metadata.get("doc_id"):
            r.metadata["doc_id"] = match["doc_id"]
            r.metadata[DOC_ID_INFERRED_KEY] = True
        # Phase 2 review H1: the owner's count rides its own working key, assigned outright;
        # a legacy row's ``chunk_count`` keeps its setdefault (the scorer's size penalty reads it).
        r.metadata[OWNER_CHUNK_COUNT_KEY] = int(match.get("chunk_count") or 0)
        r.metadata.setdefault("chunk_count", int(match.get("chunk_count") or 0))
        r.metadata.setdefault("chunk_index", int(match.get("position") or 0))
    return True


class _TopicReads:
    """Topic assignments, then the topic link pairs they name, read on one
    worker thread (nexus-vpa9q). :meth:`assignments` keeps the old serial
    path's contract (``None`` on failure, logged at debug); :meth:`links`
    re-raises a failed links read so the caller's boost guard handles it
    exactly as before."""

    def __init__(self, taxonomy: Any, ids: list[str]) -> None:
        self._taxonomy = taxonomy
        self._ids = ids
        self._assignments: dict[str, int] | None = None
        self._links: dict[tuple[int, int], int] | None = None
        self._links_error: BaseException | None = None
        self._thread = threading.Thread(
            target=self._run, name="nexus-topic-reads", daemon=True,
        )

    @classmethod
    def start(cls, taxonomy: Any, ids: list[str]) -> _TopicReads:
        reads = cls(taxonomy, ids)
        reads._thread.start()
        return reads

    def _run(self) -> None:
        try:
            self._assignments = self._taxonomy.get_assignments_for_docs(self._ids)
        except Exception:  # noqa: BLE001 — best-effort topic assignment; failure logged at debug, boost/grouping skipped
            _log.debug("topic_assignments_failed", exc_info=True)
            return
        if not self._assignments:
            return
        try:
            self._links = self._taxonomy.get_topic_link_pairs(
                list(set(self._assignments.values())),
            ) or None
        except Exception as exc:  # noqa: BLE001 — handed to the caller's boost guard by links()
            self._links_error = exc

    def assignments(self) -> dict[str, int] | None:
        self._thread.join()
        return self._assignments

    def links(self) -> dict[tuple[int, int], int] | None:
        self._thread.join()
        if self._links_error is not None:
            raise self._links_error
        return self._links


def _fallback_owner(
    docs: list[str], chash: str, collection: str,
    manifests: dict[str, list[Any]] | None,
) -> str:
    """The ``doc_id`` the manifest fallback stamps on a hit whose row named none
    and whose chash several documents hold (nexus-6pfgb.52).

    A document homed in the hit's own collection wins: ``doc_id`` drives the
    hit's path, line numbers and chunk count, and the owner lookup is
    tenant-wide, so an arbitrary pick can name a file in another collection.
    "Homed" is read from the manifests the reverse lookup already fetched
    (a row for this chash whose own stamped ``collection`` is the hit's); no
    further catalog call. Ties, and a lookup that carried no manifests or no
    row collections, fall back to the smallest doc_id in text order, so the
    choice never depends on the lookup's own order. The ``chash_positions``
    route applies the same rule (``_positions_owner``). Text order equals the
    engine's ``ORDER BY doc_id`` only under C collation (the local bundle's
    ``initdb --no-locale``); the cloud collation is not verified in this repo.

    This is still a CHOICE among co-owners, not a fact about the row. The
    caller marks the hit ``DOC_ID_INFERRED_KEY``; every owner stays in
    ``_owner_doc_ids`` and the score readers take the best live owner.
    """
    ordered = sorted(set(docs))
    if manifests:
        for doc_id in ordered:
            for row in manifests.get(doc_id) or ():
                if isinstance(row, dict):
                    row_chash, row_coll = row.get("chash", ""), row.get("collection")
                else:
                    row_chash, row_coll = getattr(row, "chash", ""), getattr(row, "collection", None)
                if row_chash == chash and row_coll == collection:
                    return doc_id
    return ordered[0]


def _attach_doc_ids_from_catalog(
    results: list[SearchResult], catalog: Any | None,
) -> None:
    """nexus-rehf: resolve each result's ``doc_id`` via the catalog
    manifest and inject it into ``r.metadata["doc_id"]``.

    RDR-108 Phase 3 (nexus-bdag) removed ``doc_id`` from chunk
    metadata; the catalog ``document_chunks`` manifest is now the
    authoritative source. Downstream consumers that previously read
    ``r.metadata["doc_id"]`` (link-boost, display-path resolution,
    span quote-back, frecency-only update, misclassified prune,
    chunk_count display, doctor coverage) silently no-op without
    this attach step.

    Centralising the resolution at the top of the search post-
    processing chain lets every downstream consumer remain unchanged
    while still working against Phase-3 chunks.

    Mutates *results* in place. No-op when *catalog* is ``None`` or
    when no result carries a ``chunk_text_hash`` metadata field.
    Best-effort: a manifest-lookup failure never breaks the search.
    """
    if catalog is None or not results:
        return
    chashes = [
        r.metadata.get("chunk_text_hash", "") for r in results
    ]
    nonempty = [c for c in chashes if c]
    if not nonempty:
        return
    # nexus-opxwd: the engine answers (chash, doc_id, position, chunk_count)
    # for just the hits; the manifest path below remains for an engine
    # without the route, and for results it cannot serve.
    if _attach_from_chash_positions(results, chashes, catalog):
        return
    # nexus-w032x: the reverse lookup fetches every referencing document's
    # manifest anyway; take them from it rather than fetching a subset of the
    # same manifests again below (one ~2.5 s cloud round trip).
    prefetched: dict[str, list[Any]] | None = None
    _with_manifests = getattr(catalog, "docs_and_manifests_for_chashes", None)
    try:
        if _with_manifests is not None:
            chash_to_docs, prefetched = _with_manifests(nonempty)
        else:
            chash_to_docs = catalog.docs_for_chashes(nonempty)
    except Exception:  # noqa: BLE001 — best-effort catalog lookup; failure logged at debug, doc_id attach skipped
        _log.debug("attach_doc_ids_lookup_failed", exc_info=True)
        return
    if not chash_to_docs:
        return
    # nexus-lf8f: also stamp chunk_count + chunk_index from the catalog
    # manifest. Post-Phase-3 chunk metadata no longer carries these
    # fields; consumers (scoring.py file-size penalty, aspect_readers
    # / aspect_extractor chunk reassembly) read them with stale defaults
    # (chunk_count=1 means "no penalty", chunk_index=0 means "all
    # chunks at position 0") leading to wrong rankings and wrong
    # multi-chunk reassembly order. Batch-fetch manifests for every
    # distinct doc_id so each search hit pays one catalog query
    # amortised, not one per result.
    resolved_doc_ids: dict[int, str] = {}  # result index -> doc_id
    for i, (r, chash) in enumerate(zip(results, chashes)):
        if not chash:
            continue
        # If a result already carries doc_id (e.g. from a legacy
        # pre-Phase-3 chunk that still has the field), preserve it.
        # The manifest lookup is the FALLBACK for chunks where the
        # field is absent, not an override.
        docs = chash_to_docs.get(chash, [])
        if docs:
            # nexus-sis0m.5: every document holding the chash, for the title.
            r.metadata["_owner_doc_ids"] = list(dict.fromkeys(docs))
        if r.metadata.get("doc_id"):
            resolved_doc_ids[i] = r.metadata["doc_id"]
            continue
        if docs:
            # nexus-6pfgb.52: a chash held by several documents has no single
            # right owner, and the lookup's order is arbitrary. Choose by a rule
            # that does not depend on it (see ``_fallback_owner``); the mark
            # tells the score readers the choice is not the row's own.
            owner = _fallback_owner(docs, chash, r.collection, prefetched)
            r.metadata["doc_id"] = owner
            r.metadata[DOC_ID_INFERRED_KEY] = True
            resolved_doc_ids[i] = owner

    # Batch-fetch manifests for all resolved doc_ids in one call when the
    # catalog backend supports get_manifests() (nexus-7lm3q).  Falls back
    # to the per-doc loop for older/local catalogs that lack that method.
    distinct_doc_ids = list(set(resolved_doc_ids.values()))
    manifest_cache: dict[str, list[Any]] = {}
    _get_manifests_batch = getattr(catalog, "get_manifests", None)
    if prefetched is not None:
        manifest_cache.update({d: prefetched[d] for d in distinct_doc_ids if d in prefetched})
    # Whatever the prefetch did not cover is fetched as before: a legacy
    # chunk carrying its own doc_id may name a doc the reverse lookup never
    # found (review of f80ce4e0a: those rows lost chunk_count/chunk_index).
    distinct_doc_ids = [d for d in distinct_doc_ids if d not in manifest_cache]
    if _get_manifests_batch is not None and distinct_doc_ids:
        try:
            batch_result = _get_manifests_batch(distinct_doc_ids)
            # nexus-7lm3q review (CR Low-1): ``update(... or {})`` makes an
            # empty/None response a clean no-op instead of routing it through a
            # falsy guard, so "all doc_ids genuinely absent" and "skipped" are
            # not conflated at the call site.
            manifest_cache.update(batch_result or {})
        except Exception:  # noqa: BLE001 — best-effort batch manifest lookup; failure logged at debug, chunk_count dropped for set (see comment)
            _log.debug(
                "attach_chunk_count_batch_failed",
                doc_ids=distinct_doc_ids, exc_info=True,
            )
            # Degradation granularity (CR Med-2 / critic obs): a single batch
            # failure leaves manifest_cache empty, so chunk_count/chunk_index
            # are dropped for the WHOLE result set, not per-doc. This is a
            # deliberate trade (one round-trip vs N) — the batch call replaces
            # the per-doc loop wholesale; we do not re-fan-out on failure.
    else:
        # Legacy per-doc loop for catalogs without get_manifests().
        for doc_id in distinct_doc_ids:
            try:
                manifest_cache[doc_id] = catalog.get_manifest(doc_id)
            except Exception:  # noqa: BLE001 — best-effort per-doc manifest lookup; failure logged at debug, this doc degrades to empty manifest
                _log.debug(
                    "attach_chunk_count_lookup_failed",
                    doc_id=doc_id, exc_info=True,
                )
                manifest_cache[doc_id] = []

    for i, (r, chash) in enumerate(zip(results, chashes)):
        if not chash:
            continue
        doc_id = resolved_doc_ids.get(i) or r.metadata.get("doc_id", "")
        if not doc_id:
            continue
        manifest = manifest_cache.get(doc_id)
        if not manifest:
            continue
        # Phase 2 review H1: the owner's count rides its own working key, assigned outright.
        r.metadata[OWNER_CHUNK_COUNT_KEY] = len(manifest)
        # Only inject when absent (legacy chunks may have these).
        if "chunk_count" not in r.metadata:
            r.metadata["chunk_count"] = len(manifest)
        if "chunk_index" not in r.metadata:
            for row in manifest:
                row_chash = (
                    row.get("chash", "") if isinstance(row, dict)
                    else getattr(row, "chash", "")
                )
                if row_chash == chash:
                    pos = (
                        row.get("position", 0) if isinstance(row, dict)
                        else getattr(row, "position", 0)
                    )
                    r.metadata["chunk_index"] = int(pos)
                    break


def _attach_display_paths(
    results: list[SearchResult], catalog: Any | None,
    *, prefetched: _DisplayLookup | None = None,
) -> None:
    """nexus-1qed: annotate each result's metadata with a derived
    ``_display_path`` resolved through the catalog.

    Mutates *results* in place. Formatters read ``meta["_display_path"]``
    (and ``_display_source_path``), never the row's ``source_path``, which is
    the last writer's file.

    No-op when *catalog* is ``None`` or no result carries a ``doc_id``.
    A doc_id with no matching catalog entry leaves ``_display_path``
    unset; the formatter helper then shows the hit's title or id, never
    the chunk row's own ``source_path`` (nexus-6pfgb.51). Best-effort by
    design: a display-path lookup must never break a search.

    Pairs with :func:`_attach_doc_ids_from_catalog`: under Phase 3
    chunk metadata no longer carries ``doc_id``, so this function
    must run AFTER ``_attach_doc_ids_from_catalog`` injects it.

    *prefetched* (nexus-w032x) is a :class:`_DisplayLookup` started on the
    same results earlier; its maps are used when they cover every doc_id
    the results now name, and the lookup runs here otherwise.
    """
    if catalog is None or not results:
        return
    doc_ids = _display_doc_ids(results)
    if not doc_ids:
        return
    if prefetched is not None and doc_ids <= prefetched.doc_ids:
        cache, titles, homes, facts, local_paths = prefetched.maps()
    else:
        cache, titles, homes, facts, local_paths = _resolve_display_maps(doc_ids, catalog)
    for r in results:
        did = r.metadata.get("doc_id", "")
        path = cache.get(did) if did else None
        if path:
            r.metadata["_display_path"] = path
        if local := (local_paths.get(did) if did else None):
            r.metadata[DISPLAY_SOURCE_PATH_KEY] = local
        all_owners = r.metadata.get("_owner_doc_ids") or ([did] if did else [])
        owners = all_owners[:_OWNER_TITLE_RESOLVE_CAP]
        # The owner lookups are tenant-wide (chash is a function of text
        # alone), so an owner in another collection is kept out: a hit
        # names only documents in its own collection, or a ghost with none.
        live_owners = [
            o for o in owners
            if o in homes and homes[o] in ("", r.collection)
        ]
        # nexus-fv2u4 (RDR-236 reader remedy R1), shakedown 7.94.0 class B: the label is the
        # catalog title of the document the hit is attributed to (``doc_id``, the same one the
        # path above comes from), never a join of the other documents that share the chunk.
        # An attributed document the catalog did not resolve (or homed in another collection)
        # leaves the label unset, so the formatters fall back to the path or the id.
        if did and did in homes and homes[did] in ("", r.collection) and titles.get(did):
            r.metadata["_display_title"] = titles[did]
        # RDR-236 Phase 1 (nexus-6pfgb.9): the hit is scored by the frecency of the document it
        # is attributed to (``doc_id``), taken from the same page lookup as the title above, never
        # from the shared row (the last writer's file). Absent when that document states none.
        # When the row named no document and the lookup chose one from the engine's order, that
        # choice is arbitrary: the hit takes the best score its live owners state.
        if r.metadata.get(DOC_ID_INFERRED_KEY):
            stated = [
                sc for o in live_owners
                if (sc := facts.get(o, {}).get("frecency_score")) is not None
            ]
            if stated:
                r.metadata[OWNER_FRECENCY_KEY] = max(stated)
        elif (
            did in homes and homes[did] in ("", r.collection)
            and (owner_frecency := facts.get(did, {}).get("frecency_score")) is not None
        ):
            r.metadata[OWNER_FRECENCY_KEY] = owner_frecency
        # RDR-236 Phase 2 (nexus-6pfgb.17): the agents the hit's live owners state in their own
        # catalog meta, from the same page lookup. Each is a positive statement by that owner, so
        # an owner past the cap or one the lookup did not resolve simply adds nothing (unlike the
        # agreed facts below, which are an intersection and need every owner heard).
        # :func:`_row_agents` reads this and decides when the row may stand in for a legacy owner.
        owner_agents = sorted({a for o in live_owners if (a := facts.get(o, {}).get("source_agent"))})
        if owner_agents:
            r.metadata[OWNER_AGENTS_KEY] = owner_agents
        # RDR-236 Phase 2 (nexus-6pfgb.12): the hit's bibliography is its owning document's, from this
        # same lookup, never the chunk row's (the last writer's). The card shows the attributed
        # document's own; the quality boost takes the attributed owner's citations and year, or, when
        # the lookup CHOSE the document, the live owner with the most (as for frecency above). A
        # document that states no bibliography stamps nothing, so an unenriched B sharing a chunk with
        # an enriched A neither shows A's bib nor takes A's boost.
        attributed = (
            facts.get(did, {}) if did in homes and homes[did] in ("", r.collection) else {}
        )
        if bib := {k: attributed[k] for k in _BIB_FACT_KEYS if k in attributed}:
            r.metadata[OWNER_BIB_KEY] = bib
        quality_pool = (
            [facts.get(o, {}) for o in live_owners] if r.metadata.get(DOC_ID_INFERRED_KEY) else [attributed]
        )
        if cited := [f for f in quality_pool if f.get("bib_citation_count")]:
            best = max(cited, key=lambda f: f["bib_citation_count"])
            quality = {"bib_citation_count": best["bib_citation_count"]}
            if best.get("bib_year"):
                quality["bib_year"] = best["bib_year"]
            r.metadata[OWNER_QUALITY_KEY] = quality
        # nexus-6pfgb.11: the hit's age and expiry are the owners' agreed
        # facts. Past the cap only some owners were resolved, and an owner the
        # lookup named but did not resolve (a live co-owner the catalog read
        # dropped) is unheard: either could disagree, so such a hit states
        # nothing rather than the facts of the owners that happened to answer.
        # An owner known to live in another collection is not an owner here.
        if (
            live_owners
            and len(all_owners) <= _OWNER_TITLE_RESOLVE_CAP
            and all(o in homes for o in owners)
        ):
            agreed = agreed_facts([facts.get(o, {}) for o in live_owners])
            if agreed:
                r.metadata[OWNER_FACTS_KEY] = agreed


#: The bibliography an owner's :func:`entry_facts` states that ``query``'s card prints (nexus-6pfgb.12).
_BIB_FACT_KEYS: tuple[str, ...] = ("bib_year", "bib_authors", "bib_venue", "bib_citation_count")


def _display_doc_ids(results: list[SearchResult]) -> set[str]:
    """The doc_ids :func:`_attach_display_paths` resolves for *results*."""
    doc_ids = {
        r.metadata.get("doc_id", "") for r in results
        if r.metadata.get("doc_id")
    }
    # Owners per hit are capped: a chunk many documents share (boilerplate)
    # would otherwise make every search resolve all of them for the owner
    # facts (the label names only the attributed owner, nexus-fv2u4).
    doc_ids |= {
        o for r in results
        for o in r.metadata.get("_owner_doc_ids", ())[:_OWNER_TITLE_RESOLVE_CAP]
    }
    return doc_ids


#: ``(file_path, title, physical_collection, facts, local_path)`` per doc_id; ``facts`` is
#: :func:`nexus.context_annotations.entry_facts` of the live entry and ``local_path`` the absolute
#: path of its ``file://`` source_uri (nexus-6pfgb.49).
_DisplayMaps = tuple[
    dict[str, str], dict[str, str], dict[str, str], dict[str, dict[str, Any]], dict[str, str],
]


def _local_source_path(entry: Any) -> str:
    """The absolute local path of *entry*'s ``file://`` source_uri, or ``""`` (any other scheme or none).

    The path is whatever follows the scheme, taken verbatim (nexus-6pfgb.55): every registration path mints
    the RAW spelling ``"file://" + path`` (``aspect_readers.uri_for``, ``doc_indexer._curator_identity``,
    the engine's ``deriveSourceUri``), so a ``#``, a ``?`` or a literal ``%25`` in a directory name is part
    of the path, not a fragment, a query or an escape. A URL parser truncated or unquoted it.

    On Windows the mint is ``file://C:\\Users\\a\\x.md`` (two slashes, then the drive), and a URL-style
    ``file:///C:/Users/a/x.md`` names the same file; both return the drive path, with the platform's separators
    on Windows so an absolute PATH scope and ``open`` see the native spelling (nexus-rfvyy.9 item 3; the same
    spellings ``operators.sensitive_paths._locator`` accepts). A UNC or other host form is no local path.
    """
    uri = getattr(entry, "source_uri", "") or ""
    if not isinstance(uri, str) or not uri.startswith("file://"):
        return ""
    rest = uri[len("file://"):]
    if os.name == "nt":
        if m := _DRIVE_PATH.match(rest):
            drive = rest[m.start(1):]
            return drive[0].upper() + drive[1:].replace("/", "\\")  # resolve() spells the drive upper case
        if rest.startswith("//"):
            return ""  # a UNC host form, not a local drive path
    return rest if rest.startswith("/") else ""


#: A drive path after ``file://``: ``C:\\...``, ``C:/...`` or ``/C:/...``; group 1 starts at the drive letter.
#: Read on Windows only: off Windows ``/C:/...`` is a POSIX path under a directory named ``C:``, and ``C:...`` is
#: no absolute path, both read as before nexus-rfvyy.9.
_DRIVE_PATH: re.Pattern[str] = re.compile(r"^/?([A-Za-z]:[\\/])")


def _resolve_display_maps(doc_ids: set[str], catalog: Any) -> _DisplayMaps:
    """``(file_path, title, physical_collection, facts, local_path)`` per doc_id, best-effort.

    ``facts`` carries the provenance a hit's age line reads (indexed date, year,
    expiry), taken from the catalog entries this lookup already resolves
    (nexus-6pfgb.11): no extra round trip."""
    # Batch-resolve all doc_ids in one call when the catalog backend
    # supports resolve_many() (nexus-7lm3q).  Falls back to the per-doc
    # by_doc_id() loop for older/local catalogs that lack the method.
    cache: dict[str, str] = {}
    titles: dict[str, str] = {}  # live documents only (resolve skips tombstones)
    homes: dict[str, str] = {}  # doc_id -> physical_collection
    facts: dict[str, dict[str, Any]] = {}  # doc_id -> entry_facts
    local_paths: dict[str, str] = {}  # doc_id -> absolute path of a file:// source_uri
    _resolve_many = getattr(catalog, "resolve_many", None)
    if _resolve_many is not None:
        try:
            batch = _resolve_many(list(doc_ids))
            for did, entry in (batch or {}).items():
                if entry is not None and entry.file_path:
                    cache[did] = entry.file_path
                if entry is not None:
                    titles[did] = getattr(entry, "title", "") or ""
                    homes[did] = getattr(entry, "physical_collection", "") or ""
                    facts[did] = entry_facts(entry)
                    if local := _local_source_path(entry):
                        local_paths[did] = local
        except Exception:  # noqa: BLE001 — best-effort batch resolve; failure logged at debug, display path dropped for set (see comment)
            _log.debug("attach_display_paths_batch_failed", exc_info=True)
            # Degradation granularity (CR Med-1 / critic obs): a single
            # resolve_many failure leaves the cache empty, so _display_path is
            # dropped for the WHOLE result set, not per-doc. Deliberate trade
            # (one round-trip vs N) — the batch replaces the per-doc loop
            # wholesale; we do not re-fan-out on failure.
    else:
        # Legacy per-doc loop for catalogs without resolve_many().
        for did in doc_ids:
            try:
                entry = catalog.by_doc_id(did)
            except Exception:  # noqa: BLE001 — best-effort per-doc resolve; any failure skips this doc's display path
                continue
            if entry is not None and entry.file_path:
                cache[did] = entry.file_path
            if entry is not None:
                titles[did] = getattr(entry, "title", "") or ""
                homes[did] = getattr(entry, "physical_collection", "") or ""
                facts[did] = entry_facts(entry)
                if local := _local_source_path(entry):
                    local_paths[did] = local
    return cache, titles, homes, facts, local_paths


class _DisplayLookup:
    """The display-path catalog lookup for a result set, run on a worker
    thread (nexus-w032x). It needs only the doc_ids, which are known once
    :func:`_attach_doc_ids_from_catalog` has run, so it overlaps the topic
    grouping and boost instead of following them (0.15-0.17 s of
    ``resolve_many`` on a cold cloud search, T2
    ``nexus/w032x-listing-prefetch-cloud-ab-2026-10-10``)."""

    def __init__(self, doc_ids: set[str], catalog: Any) -> None:
        self.doc_ids = doc_ids
        self._catalog = catalog
        self._maps: _DisplayMaps = ({}, {}, {}, {}, {})
        # Run in the caller's context so a ContextVar the catalog client
        # reads (a per-call deadline, for one) reaches the worker too.
        ctx = contextvars.copy_context()
        self._thread = threading.Thread(
            target=ctx.run, args=(self._run,), name="nexus-display-lookup", daemon=True,
        )

    @classmethod
    def start(cls, results: list[SearchResult], catalog: Any) -> _DisplayLookup | None:
        doc_ids = _display_doc_ids(results)
        if not doc_ids:
            return None
        lookup = cls(doc_ids, catalog)
        lookup._thread.start()
        return lookup

    def _run(self) -> None:
        # _resolve_display_maps is best-effort and catches its own failures.
        self._maps = _resolve_display_maps(self.doc_ids, self._catalog)

    def maps(self) -> _DisplayMaps:
        self._thread.join()
        return self._maps


#: The most owners of one hit's chunk resolved for its display title.
_OWNER_TITLE_RESOLVE_CAP: int = OWNER_RESOLVE_CAP


# Maximum ID-set size for ChromaDB $in filter — cap to avoid payload bloat.
_MAX_PREFILTER_IDS = 500

# Content types that have their own threshold config key (the key is the content type), read from
# the collection's catalog row (RDR-229 P2.9); every other collection takes the "default" key.
_THRESHOLD_CONTENT_TYPES: tuple[str, ...] = ("code", "knowledge", "docs", "rdr")


def _threshold_for_collection(
    name: str, cfg: dict, content_type_of: "Callable[[str], str | None] | None" = None,
) -> float | None:
    """Return the distance threshold for *name*, or ``None`` if unconfigured.

    The content type is the catalog row's, from *content_type_of*
    (:func:`_collection_content_type_resolver`) or, when none is passed, the client row cache.
    """
    thresholds = cfg.get("search", {}).get("distance_threshold")
    if not thresholds:
        return None
    content_type = (content_type_of or row_content_type)(name)
    if content_type in _THRESHOLD_CONTENT_TYPES:
        return thresholds.get(content_type)
    return thresholds.get("default")


#: Engine embedder families under which the Voyage-calibrated thresholds can
#: apply to at least one collection: Voyage-only and dual (Voyage + bge).
#: ``onnx-local`` (bge only) filters nothing.
_DUAL_ENGINE_MODE = "dual"
_THRESHOLD_ENGINE_MODES: frozenset[str] = frozenset({"voyage", _DUAL_ENGINE_MODE})


def _engine_is_dual(t3: Any) -> bool:
    """True when the engine behind *t3* reports the ``dual`` embedder family
    (a Voyage family beside a bge one). The same ``embedding_mode()`` signal
    :func:`_voyage_thresholds_active` reads (memoized on the client handle);
    a handle that cannot report one is not dual."""
    mode = getattr(t3, "embedding_mode", None)
    return callable(mode) and mode() == _DUAL_ENGINE_MODE


def _threshold_for_collection_model(
    name: str, cfg: dict, *, dual: bool = False,
    model_of: "Callable[[str], str | None] | None" = None,
    content_type_of: "Callable[[str], str | None] | None" = None,
) -> float | None:
    """:func:`_threshold_for_collection`, withheld from a collection whose
    own embedding model is a local one (bge, MiniLM).

    RDR-210 Technical Design 12 (nexus-hf29s): thresholds are chosen per
    collection by its model, not by the engine's mode. The Voyage value
    admits every bge result (off-topic bge top-10 minimum distance 0.369
    against 0.65, 210-research-17) and the measured bge threshold's F1 (0.47)
    is too low to filter on, so a bge collection gets none on any engine, as
    on a keyless engine today.

    The model comes from *model_of* (:func:`_collection_model_resolver`: the
    catalog row's ``embedding_model``, the name's token only when no row backs
    the name; nexus-noayy), and from the name alone when none is passed.

    A collection whose model is UNKNOWN (no row and a legacy two-segment name
    with no token, or a row without a model) cannot say which family holds its
    vectors. On a non-dual engine it keeps the prefix threshold, as before. On
    a ``dual`` engine (*dual* true) a bge collection may sit under that name,
    so it gets NO threshold: the conservative reading, and what "dual" meant
    before per-family thresholds (nexus-ndr0t S3). Only the absence of a model
    is covered: a model that is neither a local one nor a known Voyage one
    still gets the prefix threshold on every engine, dual included.
    """
    model = (model_of or _model_token)(name)
    if model is not None and _is_local_model(model):
        return None
    if model is None and dual:
        return None
    return _threshold_for_collection(name, cfg, content_type_of)


def _is_local_model(model: str) -> bool:
    """True for a local embedder's model value (bge, MiniLM): a token in
    :data:`LOCAL_EMBEDDING_MODELS`, or a ``bge``-prefixed value (the test the
    write path applies to a row's model, ``_collection_is_bge``)."""
    return model in LOCAL_EMBEDDING_MODELS or model.lower().startswith(("bge", "minilm"))


def _voyage_thresholds_active(t3: Any) -> bool:
    """True when distance thresholds should apply for this T3 handle.

    Thresholds are calibrated for Voyage AI embeddings. The historical gate
    was ``t3._voyage_client is not None`` — a shape only the retired
    T3Database serving handle carried (non-None only in cloud mode with a
    Voyage key). nexus-h8rf6.9: since RDR-155 P4a.2 production serves
    :class:`~nexus.db.http_vector_client.HttpVectorClient`, which never has
    that attribute, so filtering silently disabled on every service-mode
    search — the same bug class as the reranker (nexus-xbw0f).

    RDR-188 P3.2 (nexus-9o6y2.14): for HttpVectorClient the signal is the
    SERVER-reported embedder family (``t3.embedding_mode()`` from
    ``GET /version``) — thresholds on iff the engine embeds with Voyage.
    The former client-key heuristic is retired with the client's Voyage
    consumption. Other handles (test fakes, injected stubs) keep the
    attribute-only gate.
    """
    if getattr(t3, "_voyage_client", None) is not None:
        return True
    if not isinstance(t3, HttpVectorClient):
        return False
    # RDR-188 P3.2 (nexus-9o6y2.14): the gate consults the SERVER's reported
    # embedder family (GET /version, memoized on the client handle) — not the
    # client's credential file. Removing the now-unconsumed client voyage key
    # can no longer silently regress search quality (Gap 3), and the signal is
    # what actually embedded the corpus. Unknown (probe failed) → thresholds
    # off: never guess Voyage; a down service fails the search itself anyway.
    # RDR-210 Technical Design 12 (nexus-hf29s): a "dual" engine serves a
    # Voyage family beside the bge one, so thresholds are on for it too;
    # _threshold_for_collection_model then keeps them off the bge family.
    return t3.embedding_mode() in _THRESHOLD_ENGINE_MODES


def _overfetch_multiplier(
    collection_name: str, content_type_of: "Callable[[str], str | None] | None" = None,
) -> int:
    """Return the over-fetch multiplier for *collection_name*.

    4x for knowledge/docs/rdr (high noise ratio that benefits from a larger
    candidate pool before threshold filtering); 2x for code and everything else.
    """
    return 4 if (content_type_of or row_content_type)(collection_name) in ("knowledge", "docs", "rdr") else 2


def _model_token(name: str) -> str | None:
    """The embedding-model token *name* carries, ``None`` for a name that has
    none. The one name-parse site in this module (the RDR-204 parse census
    counts them): the FALLBACK of :func:`_collection_model_resolver`, for a name
    no catalog row backs."""
    return embedding_model_for_collection_name(name)


def _catalog_rows(t3: Any, collections: "Iterable[str]") -> dict[str, dict | None]:
    """The catalog row of each of *collections* through *t3*'s own batched resolver, fetched once;
    ``{}`` for a handle with no such resolver (a test fake), or when the lookup cannot complete."""
    fetch = getattr(t3, "_resolve_collection_rows", None)
    if not callable(fetch):
        return {}
    try:
        return dict(fetch(list(dict.fromkeys(collections))))
    except Exception:  # noqa: BLE001 — a row lookup that cannot complete degrades to the name derivation, as resolve_row_preferred does per name; search must not fail on it
        _log.warning("collection_model_rows_unavailable", exc_info=True)
        return {}


def _collection_content_type_resolver(
    t3: Any, collections: "Iterable[str]", rows: dict[str, dict | None] | None = None,
) -> "Callable[[str], str | None]":
    """A ``name -> content type`` function reading the collection's catalog row (RDR-229 P2.9).

    The same rows :func:`_collection_model_resolver` reads: the handle's own batched resolver, so
    a client working for another tenant is never answered from this process's cache. A handle with
    no such resolver (a test fake, an injected stub) has no catalog, and never reaches the
    process-wide row cache (as :func:`_collection_model_resolver`). A name no row backs, or a row
    lookup that failed, answers from the candidate name's own segment (item 1's NoRow outcome, as the
    model resolver falls back to the name's token), so a failed lookup never defaults every collection;
    a prefix-free label with no row has none (P3.8).
    """
    if rows is None:
        rows = _catalog_rows(t3, collections)
    return lambda name: listing_content_type(rows.get(name)) or candidate_content_type(name)


def _collection_model_resolver(
    t3: Any, collections: "Iterable[str]", rows: dict[str, dict | None] | None = None,
) -> "Callable[[str], str | None]":
    """A ``name -> embedding model`` function, row-preferred (nexus-noayy).

    The catalog row's ``embedding_model`` when a row backs the name (a legacy
    or otherwise non-conformant name whose row says ``voyage-context-3`` is a
    Voyage collection), else the model token the name carries
    (:func:`nexus.corpus.resolve_row_preferred`). Shared by model grouping and
    the per-family thresholds, so a collection is grouped and filtered by the
    same family.

    The rows are fetched ONCE here, for the distinct *collections*, through the
    handle's own batched resolver (``_resolve_collection_rows``: the listing the
    process already caches for the default tenant, one listing per call for any
    other), never one request per collection per use. A handle with no such
    resolver (a test fake, an injected stub) has no catalog and resolves by name
    exactly as before; it never reaches the process-wide row cache.

    *rows* is the result of :func:`_catalog_rows` when the caller already fetched it, so the
    model and the content type share one fetch.
    """
    if rows is None:
        rows = _catalog_rows(t3, collections)
    unresolved: set[str] = set()

    def model_of(name: str) -> str | None:
        model = resolve_row_preferred(
            name, "embedding_model", _model_token, row_resolver=rows.get,
        )
        if model is None and rows.get(name) is None and name not in unresolved:
            # A name with no token and no row: the family is unknown and the
            # name derivation is the only answer. With a cold row cache that is
            # the pre-nexus-noayy behaviour, so say so once per name per search.
            unresolved.add(name)
            _log.warning("collection_model_unresolved", collection=name)
        return model

    return model_of


def _group_collections_by_embedding_model(
    collections: list[str],
    model_of: "Callable[[str], str | None] | None" = None,
) -> list[list[str]]:
    """Group *collections* by embedding model (nexus-d9xt2 / nexus-3l6gz).

    A combined ``/v1/vectors/search`` call embeds the query string ONCE and
    ranks every listed collection's chunks against that single query
    vector; the engine's plain-search route requires exact dimension
    homogeneity within one call (``PgVectorRepository#searchWithTokens``:
    "mixed dimensions in one search call"), and even same-DIMENSION
    collections from two different models (``voyage-code-3`` vs
    ``voyage-context-3``, both 1024-dim) would be mis-ranked against a
    query embedded by only one of the two models. Grouping by model keeps
    every combined call homogeneous.

    The model is *model_of*'s answer (:func:`_collection_model_resolver`: the
    catalog row's ``embedding_model``, so a legacy-named Voyage sibling groups
    with the Voyage family; nexus-noayy), the name's token when none is passed.
    A collection whose model cannot be determined (no row, and a name that does
    not parse a model token: the RDR-101 conformant 4-segment shape) is kept in
    its OWN singleton group keyed by its raw name -- never guessed into an
    inferred model group and never silently dropped. Mirrors ``nexus.mcp.core._group_collections_by_model``
    (the same pattern for the catalog-routed combined-query tools); kept as
    a separate copy here rather than a cross-module import to avoid pulling
    the (heavy, MCP-server-shaped) ``nexus.mcp.core`` module into every
    search-engine caller, including the CLI.

    Preserves ``collections``' relative ordering both across and within
    groups (insertion order of first-seen model).
    """
    groups: dict[str, list[str]] = {}
    for name in collections:
        key = (model_of or _model_token)(name) or name
        groups.setdefault(key, []).append(name)
    return list(groups.values())


def _chunked_collections(collections: list[str], n: int) -> list[list[str]]:
    """Split *collections* into *n* contiguous, near-equal-sized chunks.

    Used only when a single embedding-model group would need more than
    ``QUOTAS.MAX_QUERY_RESULTS`` candidates to give every collection in it
    a fair per-collection floor (nexus-d9xt2) -- splits the group into as
    few combined calls as the service cap allows, never all the way back
    to one call per collection. Preserves relative order; the last chunk
    absorbs any remainder. ``n <= 1`` or a single-item input is a no-op.
    """
    if n <= 1 or len(collections) <= 1:
        return [collections]
    size = -(-len(collections) // n)  # ceil division
    return [collections[i:i + size] for i in range(0, len(collections), size)]


#: Divisor applied to ``n_results`` for the LEAN per-collection candidate floor
#: (nexus-abdp2): a collection's guaranteed share of a batch request is half a
#: result page, never below :data:`_MIN_PER_COLLECTION_FLOOR`.
_PER_COLLECTION_FLOOR_DIVISOR = 2
_MIN_PER_COLLECTION_FLOOR = 5


def _per_collection_floor(n_results: int, mult: int = 1, *, deep: bool = False) -> int:
    """The minimum candidate share a single collection should get from a
    batch request (nexus-abdp2).

    LEAN (default): ``max(5, n_results // 2)``. DEEP: ``max(5, n_results *
    mult)``, the pre-abdp2 value (*mult* is the group's over-fetch multiplier;
    it is ignored when lean).

    History. nexus-d9xt2 first sized a batch at ``n_results * mult`` for the
    WHOLE group, which starved most members of a 44-collection group to zero
    rows. Round 1 added a per-collection floor of ``max(5, n_results)``;
    critique round 2 raised it to ``max(5, n_results * mult)`` (``mult`` = 4x
    for knowledge/docs/rdr, 2x for code), the exact budget each collection
    received as its own call before batching, so that parity with the
    one-call-per-collection fan-out held by construction. Priced in requests
    that was a warm default ``knowledge,code,docs,rdr`` search that
    nexus-w032x measured on 2026-09-28 at 28 ``/v1/vectors/search`` calls,
    about 6 s of a 12-13 s search.

    nexus-abdp2 (Sam, 2026-09-29, "B with A as a stopgap"; A is this change)
    adds the lean floor. It only has to keep one dominant collection from
    crowding every sibling to zero before threshold filtering; the group's
    pool is still at least ``n_results * mult``
    (:func:`_desired_candidate_count`), so a lone collection keeps its full
    historical over-fetch.

    The lean floor shrinks the candidate POOL, roughly 2x to 8x depending on
    the group, and the pool is what every later stage reads. What was
    measured (T2 ``nexus/measurements-abdp2-final-order-2026-10-05``, cloud,
    the page a user reads after boosts and rerank, against an old-vs-old
    noise control):

    - No server rerank: the page is within noise at fetch sizes 10 and 30
      (the case the MCP ``search`` tool is in by default).
    - Server rerank on: the page is NOT within noise at any lean floor
      tried. The reranker read every row fetched per batch (before
      ``rerank_max_candidates`` existed; see :func:`_rerank_candidate_cap`
      for what local mode now does) and picked the page from them, so a smaller pool hides rows it would have ranked
      first; mean top-10 overlap with the old page fell to about 0.7 where
      the old page against itself was 1.0, and raising the floor to ``n``
      or ``n * mult // 2`` recovered only part of it. The reranked path
      therefore keeps the DEEP floor.
    - A caller-side filter that runs after retrieval (``nx search --path``,
      ``--max-file-chunks``) sees only the pool, and a path that selects a
      minority collection lost rows (18 survivors became 8 in one pair).
      Those callers ask for the deep floor too (``deep_candidates``).

    The first of those is the cost the stopgap accepts; the real fix is the
    engine-side per-collection top-K (nexus-tu8wp), which removes the pool
    trade altogether."""
    if deep:
        return max(_MIN_PER_COLLECTION_FLOOR, n_results * mult)
    return max(
        _MIN_PER_COLLECTION_FLOOR, n_results // _PER_COLLECTION_FLOOR_DIVISOR,
    )


#: Largest ``limit`` the per-collection route accepts (4 x MAX_QUERY_RESULTS) and
#: the ceiling it applies when rerank is on (the reranker's per-request cap).
#: A request above either is a 400 on the engine, so the client clamps rather
#: than learns it from the refusal (nexus-tu8wp.2, critique-tu8wp1 trap 3).
_PER_COLLECTION_MAX_LIMIT = 1200
_PER_COLLECTION_RERANK_MAX_LIMIT = 1000

#: The LOCAL cross-encoder scores a CAPPED candidate set, not every candidate
#: (Sam, 2026-10-08). Measured in T2
#: ``nexus/search-latency-local-mode-2026-10-08``: a default ``nx search`` in
#: local mode took 4.0 to 5.4 s on an M5 Pro, and 3.5 to 4.9 s of that was the
#: engine's ms-marco-minilm-l6-v2 scoring all 135 candidates at up to 512
#: tokens each. The engine scores the first ``max(_RERANK_CANDIDATE_MULTIPLIER *
#: n_results, _RERANK_CANDIDATE_FLOOR)`` rows in vector order; the rest stay in
#: the result, unscored and in vector order, behind the scored rows. A page
#: needs ``n_results`` rows, so the cap leaves the reranker three times that
#: many to choose from, with a floor of 60.
#:
#: The floor was 30 until a page-quality measurement (T2
#: ``nexus/rerank-cap-page-quality-2026-10-08`` [29696], 40 queries, n=10): 30
#: kept 6.5 of the uncapped top 10 and lost canonical answers in a hand check
#: (uncapped better on 5 of 10, capped on 2), and it dropped prose rows twice as
#: often as code, because prose sits deeper in vector order. 60 keeps 9.0 of 10
#: and still scores 1.45 s instead of 3.4 s on an M5 Pro; 90 matched uncapped.
#: Sam chose 60, 2026-10-08.
#:
#: The DEFAULT applies in local mode only. The latency evidence is the local
#: cross-encoder; the cloud reranks with Voyage, and the only page-quality
#: measurement on file (nexus-abdp2, T2 [28984]) was taken in the cloud and
#: found the reranked page sensitive to the pool it reads, so cloud keeps
#: scoring every candidate unless ``search.rerank_max_candidates`` says
#: otherwise. An explicit integer there applies in BOTH modes (``0`` scores
#: every candidate).
_RERANK_CANDIDATE_MULTIPLIER = 3
_RERANK_CANDIDATE_FLOOR = 60


def _rerank_candidate_cap(
    n_results: int, cfg: dict, *, deep_candidates: bool = False,
) -> int | None:
    """The ``rerank_max_candidates`` to send with a rerank request, or ``None``
    for no cap.

    *deep_candidates* (a caller that filters the pool AFTER retrieval:
    ``nx search --path`` / ``--max-file-chunks``) is never capped: the filter
    keeps a minority of the pool, and with a cap most of the survivors would
    come back unscored behind the scored rows.

    Otherwise ``search.rerank_max_candidates``: a positive integer = that many,
    in either mode; ``0`` = no cap; unset = the default ``max(3 * n_results, 60)``
    in local mode and no cap in cloud mode. A negative, non-integer or bool
    value is a config mistake that must not silently disable the cap or break
    search: logged, and the mode's default applies."""
    if deep_candidates:
        return None
    default = (
        max(_RERANK_CANDIDATE_MULTIPLIER * n_results, _RERANK_CANDIDATE_FLOOR)
        if is_local_mode() else None
    )
    configured = (cfg.get("search") or {}).get("rerank_max_candidates")
    if configured is None:
        return default
    if isinstance(configured, int) and not isinstance(configured, bool) and configured >= 0:
        return configured or None
    _log.warning(
        "search_rerank_max_candidates_invalid",
        value=repr(configured),
        consequence=(
            f"the default cap of {default} applies" if default is not None
            else "no cap applies (cloud mode)"
        ),
    )
    return default


#: Collections one per-collection request may name; a larger model group is
#: sent as several requests and merged client-side.
_PER_COLLECTION_MAX_COLLECTIONS = 256

#: ``lexical_error_kind`` values (nexus-xd2rc) for which a collection's lexical
#: arm is run again on ``/hybrid-search``: the route's statement bound or its
#: fan-out budget stopped it, neither of which bounds that route.
_LEXICAL_ARM_RETRY_KINDS: frozenset[str] = frozenset({"statement_timeout", "fanout_budget_exhausted"})

#: ``error_kind`` values that mean "this collection's vector width does not
#: match the query embedder's": the nexus-9tsdf stale-orphan class, handled
#: by the dimension-mismatch path below.
_DIMENSION_ERROR_KINDS = frozenset({"dimension_mismatch", "unsupported_dimension"})

#: How long a model group that drew the engine's mixed-model 400 is sent as
#: one request per collection straight away, instead of paying the failing
#: grouped request first on every search (nexus-tu8wp.2). Keyed by the exact
#: set of collection names; process-lifetime state like
#: :data:`_poisoned_collections`. Guarded by :data:`_mixed_model_groups_lock`.
_MIXED_MODEL_GROUP_MEMO_S = 600.0
_mixed_model_groups: dict[frozenset[str], float] = {}
_mixed_model_groups_lock = threading.Lock()
_monotonic = time.monotonic


def _group_is_known_mixed(group: list[str]) -> bool:
    with _mixed_model_groups_lock:
        deadline = _mixed_model_groups.get(frozenset(group))
        return deadline is not None and _monotonic() < deadline


def _record_mixed_model_group(group: list[str]) -> None:
    now = _monotonic()
    with _mixed_model_groups_lock:
        for key in [k for k, d in _mixed_model_groups.items() if d <= now]:
            del _mixed_model_groups[key]
        _mixed_model_groups[frozenset(group)] = now + _MIXED_MODEL_GROUP_MEMO_S


def _per_collection_request_sizes(
    n_results: int, mult: int, *, rerank: bool,
) -> tuple[int, int]:
    """``(per_collection_k, limit)`` for one ``search-per-collection`` request
    over a group whose widest over-fetch multiplier is *mult* (nexus-tu8wp.2).

    ``per_collection_k`` is the per-collection count the pre-batching
    one-call-per-collection fan-out used, ``max(5, n_results * mult)`` capped
    at ``MAX_QUERY_RESULTS``: the engine route reproduces that fan-out's
    candidates for each collection, which is what the recall-parity reference
    measures. A group that mixes corpora (local bge-768 puts code and docs on
    one model) takes the largest multiplier, so no member gets less than it
    had.

    ``limit`` is the global cut after the merge. Without rerank it is the
    figure :func:`_cap_enrichment_pool` keeps afterwards, ``max(MAX_QUERY_RESULTS,
    n_results * 4)``, clamped to the route's ceiling of 1200: the cut is
    exact, the same top rows the batched path kept. With rerank on it is the
    most the reranker accepts, 1000, so the pool the reranker orders is as
    deep as the route allows (the page it produces is pool-sensitive,
    nexus-abdp2's final-order measurement); :func:`_cap_enrichment_pool` then
    keeps the top ``max(300, 4n)`` of it by rerank score. The n-derived value
    never exceeds the ceiling either way.
    """
    from nexus.db.limits import QUOTAS  # noqa: PLC0415 — branch-local; same deferral as search_cross_corpus

    per_k = max(1, min(_per_collection_floor(n_results, mult, deep=True),
                       QUOTAS.MAX_QUERY_RESULTS))
    limit = min(max(QUOTAS.MAX_QUERY_RESULTS, n_results * _ENRICHMENT_POOL_HEADROOM),
                _PER_COLLECTION_MAX_LIMIT)
    if rerank:
        limit = _PER_COLLECTION_RERANK_MAX_LIMIT
    return per_k, limit


def _is_mixed_model_error(exc: VectorServiceError) -> bool:
    """True when the engine refused a request because its collections do not
    share one embedding model or width (HTTP 400, "mixed embedding models in
    one combined-query call" / "mixed dimensions"). The client groups by the
    model token in the collection NAME; a registry that disagrees with a name
    is the case this catches, and the remedy is to ask per collection."""
    if exc.code != 400:
        return False
    text = str(exc).lower()
    return "mixed embedding" in text or "mixed dimension" in text


def _is_rerank_refusal(exc: VectorServiceError) -> bool:
    """True when *exc* is the engine refusing a request with a 503 that an unranked request may not get: its local
    ONNX admission queue full (``... admission queue full for interactive rerank after 10000ms``), seen after the
    client's own resends. The typed search-bound and fan-out errors are the engine's other 503s and have their
    own handling; a refused read (sensitivity) is not an overload."""
    return exc.code == 503 and not isinstance(exc, (SearchStatementTimeout, SearchFanoutExhausted, SensitivityExcludeUnavailable))


def _desired_candidate_count(
    cols: list[str], n_results: int, *, deep: bool = False,
    content_type_of: "Callable[[str], str | None] | None" = None,
) -> int:
    """Uncapped per-batch candidate-count target for *cols* (nexus-d9xt2
    review/critique fold-in, T2 code-review-nexus-d9xt2 / critique-nexus-d9xt2).

    ``max(n_results * overfetch_multiplier, len(cols) * per_collection_floor)``
    -- the ORIGINAL formula (``n_results * mult`` alone) sized the batch
    request independent of how many collections were in it, so a 44-
    collection group at n_results=10 requested only 40 total candidates
    (0.9 per collection, before threshold filtering even runs): by
    pigeonhole, most member collections silently returned zero rows,
    indistinguishable from "genuinely no close match." Scaling by
    ``len(cols)`` restores the guarantee the pre-batching per-collection
    fan-out gave for free (every collection got its own ``per_k``-sized
    budget). *mult* here is the GROUP's own multiplier (every collection
    in a group shares one embedding model, and in practice one corpus
    class, so one multiplier applies to the whole group; a name that
    doesn't parse a model token is its own singleton group of one, so
    this never blends multipliers across genuinely different corpora).

    nexus-abdp2: the per-collection floor is lean (``max(5, n_results //
    2)``) unless *deep* (:func:`_per_collection_floor`, which carries the
    history and the measurements). Lean, *mult* enters only the
    ``n_results * mult`` term, so ``len(cols) * floor`` dominates it once a
    group passes ``2 * mult`` collections at ``n_results`` 10 and above. At
    ``n_results`` 300 the lean floor is 150, the term is capped at 300 per
    call, and a group of ``len(cols)`` collections needs about
    ``len(cols) / 2`` calls rather than ``len(cols)``.

    CAVEAT the caller must not lose sight of: the engine's combined
    ``plain_search_<dim>`` SQL function runs ONE flat ``ORDER BY
    (embedding <=> query) LIMIT p_n`` across the WHOLE requested
    collection list -- there is no per-collection partition or floor
    enforced on the engine side (unlike, say, a UNION ALL of per-
    collection top-K subqueries). This function's ``len(cols) * floor``
    term is therefore a CLIENT-SIDE REQUEST-SIZE HEURISTIC, not an
    engine-enforced guarantee: it makes the pool big enough that under a
    roughly uniform relevance distribution no single dominant collection
    can crowd every sibling down to zero before filtering runs, but a
    collection with genuinely fewer than ``floor`` truly-close matches
    still legitimately contributes fewer (or zero) rows -- correct
    behaviour, not crowd-out, and not something any sizing formula can
    or should paper over.

    Not capped here -- callers cap at ``QUOTAS.MAX_QUERY_RESULTS``
    themselves (:func:`_search_batch` for the actual request size; the
    batching loop uses the UNCAPPED value to decide whether/how many ways
    to split a group via :func:`_chunked_collections`).

    ACCEPTED COST of splitting (nexus-atylb, Sam's ruling 2026-09-07;
    nexus-abdp2 is the revisit and shrinks the exposure rather than
    removing it: the lean floor splits far fewer groups, and the real fix
    is the engine-side per-collection top-K, nexus-tu8wp): when a group is
    split into sub-batches, each sub-batch is a separately filtered HNSW
    search, and pgvector's approximate top-K for a filtered query depends on
    which other vectors the filter excludes. Two partitions of the same
    collections can therefore rank near-tied candidates at the tail
    differently from one another and from the old one-call-per-collection
    fan-out, even though the candidate union is the same. Measured live on
    the 9-collection rdr corpus: Jaccard 0.667 against the pre-batching
    design, the four differing ids all at ranks 7-10 inside a 0.005
    distance band, every home collection still contributing other rows.
    That is tail reordering among near-ties, not lost recall, and it is
    accepted rather than avoided by not splitting;
    ``tests/test_search_fanout_recall_parity.py`` holds split corpora to an
    evidence-based floor for that reason.
    """
    mult = max((_overfetch_multiplier(c, content_type_of) for c in cols), default=2)
    return max(
        n_results * mult,
        len(cols) * _per_collection_floor(n_results, mult, deep=deep),
    )


#: Collections a prior call in THIS PROCESS has already proven unservable in
#: a combined batch (nexus-9tsdf-class: a stale, orphaned dimension-
#: mismatched collection). Guarded by :data:`_poisoned_collections_lock`.
#: Deliberately module-level, process-lifetime state -- see
#: :func:`_record_poisoned_collection`.
_poisoned_collections: set[str] = set()
_poisoned_collections_lock = threading.Lock()


def _is_permanent_poisoning_error(exc: VectorServiceError) -> bool:
    """True when *exc* is the nexus-9tsdf / nexus-pebfx.8 permanent class
    (a stale, orphaned, dimension-mismatched collection) this module's
    poisoning memo exists for -- False for a transient failure (a 429/503
    blip, an edge-WAF hiccup, a transport-level timeout) that deserves a
    normal per-call retry, not a process-lifetime memo (critique round 2
    Significant: the memo previously fired on ANY ``VectorServiceError``,
    so one transient failure on a collection's first isolated retry
    permanently downgraded it to singleton-only batching for the rest of
    the process, with no re-validation).

    Reuses the exact same ``"dim"`` substring check the merge loop below
    already applies to classify a failed collection's log severity (the
    engine's dimension-mismatch error text names the offending width,
    e.g. "...produced a 1024-dim vector but the collections dispatch to
    embedding_384...") -- one discriminator, not two independently
    maintained ones. ``VectorServiceError.code`` alone can't carry this
    distinction: the engine returns the same generic HTTP 400 for a
    dimension mismatch as for other bad-request shapes, and ``code`` is
    ``None`` for every transport-level failure regardless of cause.
    """
    # Defence in depth: the batch handler below returns for the two typed 503s before it asks this, so they do not reach it today.
    return not isinstance(exc, (RetiredNoSuccessorError, SearchStatementTimeout, SearchFanoutExhausted)) and "dim" in str(exc).lower()  # its text names a collection, which may contain "dim"


def _failed_part(col: str, exc: VectorServiceError) -> dict:
    """A failed part; a retired collection's own ``error_kind`` keeps the merge from reading "dim" out of its name.

    A statement timeout carries the typed error itself (``timeout``), so a call in which every collection timed out can
    raise it again, once, instead of a generic error that repeats its sentence per collection."""
    kind = {"error_kind": "collection_retired"} if isinstance(exc, RetiredNoSuccessorError) else {}
    if isinstance(exc, SearchStatementTimeout):
        kind = {"error_kind": "search_statement_timeout", "timeout": exc}
    elif isinstance(exc, SearchFanoutExhausted):
        kind = {"error_kind": "search_fanout_exhausted", "timeout": exc}
    return {"col": col, "error": str(exc), **kind}


# nexus-vply6 fix round 2: the marker + text classifier moved to
# nexus.errors (imported above as is_embedding_profile_mismatch_error_text)
# so the same check drives search_cross_corpus AND the mcp.core
# _grouped_combined_query / search_topic_scoped choke points — see
# nexus.errors.classify_vector_service_error's docstring for the shared-
# choke-point rationale. The nexus-9tsdf stale-orphan DIMENSION class
# (PgVectorRepository#embedQuery's "query embedder produced a N-dim vector
# but the collection dispatches to embedding_D") stays classified locally
# below via the "dim" substring check, unaffected by this move.


def _record_poisoned_collection(name: str, exc: Exception) -> None:
    """Remember *name* as unservable in a combined batch, for the rest of
    this process (nexus-d9xt2 review/critique fold-in).

    Without this, a single persistently-orphaned collection (the
    nexus-9tsdf / nexus-pebfx.8 stale-dimension-mismatch scenario) sitting
    inside an otherwise-batchable embedding-model group would permanently
    downgrade EVERY future search touching that whole group back to N
    round trips -- the fallback in :func:`search_cross_corpus`'s
    ``_search_batch`` exists to isolate the ONE bad collection, not to
    keep silently re-discovering (and re-paying for) it on every
    subsequent call. The batching loop consults this set to route a
    known-poisoned collection straight to its own singleton batch, never
    bundling it with healthy siblings again.

    Logged ONCE, at WARNING, on first insertion only -- a persistently
    poisoned collection is retried (as its own singleton, cheaply) on
    every call thereafter by design (nexus-9tsdf isolation), so re-
    logging at WARNING on every one of those retries would reintroduce
    exactly the log-spam problem nexus-9tsdf's own dim-mismatch-fraction
    classifier (below, in the merge loop) already solved once for the
    unmemoized case. That classifier still runs on every call regardless
    of this memo -- this is a separate, one-time event.

    Never cleared within a process (no TTL, no eviction): a collection
    that starts failing stays failing until an operator re-indexes or
    prunes it, and the memo's whole purpose is to stop re-learning that
    fact on every call.
    """
    with _poisoned_collections_lock:
        if name in _poisoned_collections:
            return
        _poisoned_collections.add(name)
    _log.warning(
        "collection_poisoned_excluded_from_batching",
        collection=name,
        error=str(exc),
        consequence=(
            "excluded from combined-call batching for the rest of this "
            "process -- always searched as its own singleton call from "
            "now on, until the process restarts"
        ),
    )


# ── Cross-corpus search ───────────────────────────────────────────────────────

_CLUSTER_DEFAULT = "semantic"


def _row_chashes(r: "SearchResult") -> set[str]:
    """The chunk hashes a result row may stand for, lower-cased: its ``chunk_text_hash`` metadata and its id (a T3
    chunk's natural id is its hash). Both are offered because a row's metadata hash can be stale or legacy-short while
    the engine matched the row by its id; the allow check admits the row when either is allowed."""
    out: set[str] = set()
    h = r.metadata.get("chunk_text_hash") if r.metadata else None
    if isinstance(h, str) and h:
        out.add(h.lower())
    if isinstance(r.id, str) and r.id:
        out.add(r.id.lower())
    return out


def search_cross_corpus(
    query: str,
    collections: list[str],
    n_results: int,
    t3: Any,
    where: dict | None = None,
    cluster_by: str | None = _CLUSTER_DEFAULT,
    catalog: Any | None = None,
    link_boost: bool = False,
    mark_superseded: bool = False,
    taxonomy: Any | None = None,
    topic: str | None = None,
    threshold_override: float | None = None,
    diagnostics_out: list[SearchDiagnostics] | None = None,
    telemetry: Any | None = None,
    rerank: bool = False,
    rerank_meta_out: dict[str, dict] | None = None,
    lexical: bool = False,
    deep_candidates: bool = False,
    content_chars: int | None = None,
    per_collection_k_cap: int | None = None,
    model_of_out: "list[Callable[[str], str | None]] | None" = None,
    *,
    topic_route: dict | None = None,
    sensitivity: ReadSensitivity,
    rerank_budget: RerankBudget | None = None,
) -> list[SearchResult]:
    """Query each collection, returning combined raw results.

    *rerank_budget* (nexus-nnhwh, GH #1716) is the one rerank time budget of this search, spent by every rerank
    request it makes (both routes, both legs, per-collection reruns). ``None`` makes one from
    ``search.rerank_budget_seconds`` (30 s in local mode, none in cloud mode). A caller that searches more than
    once for one answer passes the same budget to each call. Past it no further rerank is requested: the rest
    of the retrieval runs unranked and every collection's ``rerank_meta_out`` entry reports the degrade.

    *sensitivity* (RDR-243 Phase 2, nexus-rfvyy.7.8) is required and has no default. It is handed to every read
    this call makes, in every pool task, as an ARGUMENT: a worker thread started without a context copy does not
    see the posture ContextVar (RDR-243 A7), so no task consults it. The caller reads
    :func:`nexus.sensitivity.read_sensitivity` once, on its own thread (``exclude`` under ``llm_bound``).

    Over-fetch: a batch is sized at ``max(n_results * mult, len(group) *
    floor)`` candidates (:func:`_desired_candidate_count`), where *mult* is
    ``_overfetch_multiplier(collection)`` — 4x for knowledge/docs/rdr, 2x
    for code — and the per-collection *floor* is ``max(5, n_results // 2)``
    (the lean floor) or, when server rerank, the lexical leg or
    *deep_candidates* is on, ``max(5, n_results * mult)`` (the deep floor).
    The larger pool compensates for the distance-threshold filtering that
    follows and gives the reranker rows to choose from.

    nexus-d9xt2: collections are grouped by embedding model
    (:func:`_group_collections_by_embedding_model`) and each group is
    fetched with ONE combined ``/v1/vectors/search`` call sized at
    ``max(n_results * mult, len(group) * per_collection_floor)`` for the
    whole group (see :func:`_desired_candidate_count`, which holds both
    floors and what each costs; capped at
    ``QUOTAS.MAX_QUERY_RESULTS``, and a group that would need more than
    the cap to give every collection its floor is split into as few
    calls as the cap allows — see :func:`_chunked_collections`) rather
    than one call per collection. The ``len(group)`` term is a CLIENT-
    SIDE request-size budget, not an engine guarantee — the engine's
    combined search does one flat ``ORDER BY distance LIMIT p_n`` across
    the whole batch with no per-collection partition; see
    :func:`_desired_candidate_count`'s docstring for the full caveat.
    Threshold filtering, per-collection diagnostics (``diagnostics_out``),
    the nexus-9tsdf dimension-mismatch tolerance (now with a per-process
    memo — see :func:`_record_poisoned_collection` — so one persistently
    orphaned collection cannot keep downgrading its whole model group
    back to N round trips), and rerank-meta attribution are all still
    resolved per collection, via each row's own ``collection`` tag in the
    combined response (or, for a batch of exactly one collection, without
    needing that tag at all — see ``_search_batch``'s docstring). A
    collection whose name does not parse a model token is never grouped
    with others, so nothing about a non-conformant or test-fixture
    collection name changes. See the inline comment ahead of the batching
    loop for the one observable ordering change: cross-GROUP result order
    is no longer strictly interleaved by input order.

    When *cluster_by* is ``"semantic"`` (default), results are grouped by
    topic assignments from T2 taxonomy if >50% of results have assignments.
    Otherwise falls back to Ward hierarchical clustering. Each grouped
    result gets a ``_topic_label`` or ``_cluster_label`` metadata key.

    Pass ``cluster_by=None`` to disable all clustering.

    *taxonomy* is an optional :class:`~nexus.db.t2.http_taxonomy_store.HttpTaxonomyStore`
    instance for topic lookups (it named the SQLite ``CatalogTaxonomy`` until
    nexus-i711w Stage 2 sub-stage C deleted that class). When ``None`` and ``cluster_by="semantic"``, falls back to
    Ward clustering.

    *threshold_override* (RDR-087 Phase 1.1 / nexus-yi4b.1.1) replaces the
    per-collection distance threshold when non-``None``. The override is
    applied uniformly across all collections and bypasses the
    Voyage-client gate — explicit user intent takes precedence over the
    local-mode skip heuristic. Use ``float('inf')`` to disable filtering
    entirely (exposed as ``--no-threshold`` in the CLI).

    *diagnostics_out* (RDR-087 Phase 1.2 / nexus-yi4b.1.2), when provided
    as an empty list, is populated with a single :class:`SearchDiagnostics`
    instance summarising per-collection raw/dropped counts and threshold
    context. Used by the CLI to emit the silent-zero stderr note; the
    engine never emits stderr itself.

    *model_of_out* (nexus-ml9vu), when provided as an empty list, receives the
    row-preferred ``name -> model`` function this call built for grouping and
    the thresholds. The caller hands it to :func:`apply_ranking_boosts`
    (``model_of=``), so the calibration reads the same rows the retrieval did,
    with no second row read per search.

    *deep_candidates* (nexus-abdp2): size every batch with the deep
    per-collection floor, ``max(5, n_results * mult)``. A caller that
    filters the returned pool AFTER retrieval (``nx search --path`` and
    ``--max-file-chunks`` do) passes it, because a post-filter sees only the
    rows fetched and the lean floor can leave it fewer. Server rerank and
    *lexical* imply it without being asked: the reranker reads the rows
    fetched per batch, all of them in cloud mode and the first
    ``max(3 * n_results, 60)`` in local mode (:func:`_rerank_candidate_cap`);
    :func:`_per_collection_floor` has the cloud measurement, taken before the
    cap existed. A *deep_candidates* caller is never capped.

    *rerank* (RDR-188, bead nexus-9o6y2.8): request the SERVER's fused
    rerank stage on each per-collection call. Only honored when *t3*
    carries the ``supports_server_rerank`` capability marker
    (``HttpVectorClient``); legacy backends are never asked. Scored rows
    carry ``rerank_score`` in ``SearchResult.metadata`` (rerank scores are
    query-relevance values, comparable ACROSS collections regardless of
    embedding family — that is what makes the cross-corpus merge sound).
    Per-collection degrade state lands in *rerank_meta_out* keyed by
    collection name; the CALLER must surface degrades (Gap 2).

    *telemetry* (RDR-087 Phase 2.2 / nexus-yi4b.2.2), when provided,
    receives one ``(ts, query_hash, collection, raw_count, kept_count,
    top_distance, threshold)`` row per collection via
    ``log_search_batch``. Opt-out via ``telemetry.search_enabled = false``
    in ``.nexus.yml`` — the engine reads the flag and silently skips the
    write even when *telemetry* is non-``None``. *query_hash* is
    ``sha256(query)[:64]`` so raw query text is never persisted.
    *top_distance* is the minimum (best-ranked) distance across ALL raw
    candidates for that collection (kept or dropped), not just the
    dropped subset — see ``SearchDiagnostics`` for the dropped-only
    variant. *kept_count* is the number of rows the collection contributes
    to the engine's candidate pool (nexus-079ly), counted before the topic
    post-filter, the enrichment cap and the caller's page slice. On the
    batched route that is ``raw_count`` minus the threshold-dropped rows; on
    the per-collection route *raw_count* and the dropped count are the
    engine's per-collection counts before the global cut (a ``--lexical`` row
    may duplicate a dropped vector row: the engine reports no dropped ids, so
    this is not corrected), and *kept_count* is what survived that cut and the
    lexical union. The cut is the engine pool limit (at least 300 rows, 1000
    with rerank), not ``--limit``. ``zero_hit_rate`` there means "contributed
    no rows to the candidate pool", so a collection cut entirely by the pool
    limit counts as a zero hit; it mixes route meanings across its window
    until the per-collection route is the only one.

    *content_chars* (nexus-tao37) asks the per-collection route to cap each
    row's text at that many code points. Pass it only when every reader of
    the returned text shows a snippet (the MCP tools); the batched fallback
    path and an engine that predates the field return the full text.

    *per_collection_k_cap* (nexus-ann50) lowers each per-collection route
    request's ``per_collection_k`` to at most ``max(cap, n_results)``: never
    below *n_results*, so a single-collection search or a deep page still
    fills. Measured 2026-10-09 on the managed service (T2
    ``nexus/ann50-k-sweep-2026-10-09``): at 40 the pool's 30 nearest rows by
    raw distance were identical to k=300 on all 8 queries, and an MCP search
    took 2.41 s median against 2.99 s at the default; the boosted page can
    shift near ties, as it already did between 120 and 300 (nexus-cbg2s).
    The batched fallback path ignores it.

    The document confinement (nexus-jypmj, :mod:`nexus.plans.document_confinement`): a tool call run under
    :func:`~nexus.plans.document_confinement.chash_allow_scope` restricts every engine call this function makes
    (search, hybrid-search, search-per-collection) to those chunk hashes. The value is read ONCE here, on the calling
    thread, because the worker threads below do not inherit the context. Absent, every request is byte-identical.

    *topic_route* (RDR-134 Step 5a-i, nexus-7fku2.1.5), default off: ``{"mode": "top1"}`` or ``{"mode": "band",
    "width": w}`` asks the engine's per-collection route to search each PROSE collection (knowledge, docs, rdr,
    paper) inside the topic(s) nearest the query. Code collections never carry the field, so a ``corpus: all``
    call routes only its prose names. It reaches a request only when the engine reports
    ``vector_topic_route_supported`` and the request carries no ``chash_allow`` and no metadata ``where``; a call
    that sets none of these sees a request and a result byte-identical to today's. A call that passes it logs ONE
    ``search_topic_route`` event (:class:`nexus.topic_route.TopicRouteTally`): per-collection statuses, the counts
    of ``routed``, ``no_topics``, ``fallback`` and ``skipped``, and ``unreported`` for a collection with no status.
    A request left unrouted by ``chash_allow`` or ``where`` counts every prose collection ``skipped``. The batched
    fallback path ignores the argument. A ``subtree`` or catalog-route query never reaches this function. When
    the caller passes none, the plan runner's route for the step in progress is used
    (:func:`nexus.plans.topic_route_scope.active_topic_route`, RDR-134 Step 7); outside a plan run it is ``None``.
    """
    from nexus.plans.document_confinement import active_chash_allow  # noqa: PLC0415 — leaf stdlib module; deferred like this function's other imports
    from nexus.plans.topic_route_scope import active_topic_route  # noqa: PLC0415 — leaf module, deferred likewise

    _allow = active_chash_allow()
    chash_kw: dict[str, Any] = {"chash_allow": list(_allow)} if _allow is not None else {}
    _allow_set: frozenset[str] | None = frozenset(h.lower() for h in _allow) if _allow is not None else None
    chash_allow_dropped = 0
    if topic_route is None:
        topic_route = active_topic_route()
    if topic_route is not None:
        validate_topic_route(topic_route)  # a bad value raises here, before any request
    cfg = load_config()
    # Config can override: search.cluster_by in .nexus.yml
    cfg_cluster = cfg.get("search", {}).get("cluster_by")
    if cfg_cluster is not None:
        cluster_by = cfg_cluster

    # Topic pre-filter (RDR-070, nexus-u2a): restrict to docs in a topic
    topic_doc_ids: set[str] | None = None
    if topic and taxonomy is not None:
        try:
            ids = taxonomy.get_doc_ids_for_topic(topic)
            if not ids:
                _log.info("topic_not_found", topic=topic)
                return []
            if len(ids) <= _MAX_PREFILTER_IDS:
                topic_doc_ids = set(ids)
            else:
                # Too many — post-filter after search
                topic_doc_ids = set(ids)
                _log.debug("topic_prefilter_post_filter", topic=topic, n_ids=len(ids))
        except Exception:  # noqa: BLE001 — best-effort topic prefilter; failure logged at debug, falls through to unfiltered search
            _log.debug("topic_prefilter_failed", exc_info=True)

    # Thresholds are calibrated for Voyage AI embeddings.
    # Skip filtering when Voyage is not in use (local mode, test injection).
    # Explicit threshold_override bypasses this gate — caller intent wins.
    apply_thresholds = (
        threshold_override is not None or _voyage_thresholds_active(t3)
    )

    # The catalog SQLite pre-filter (Compass RF-3, RDR-101 Phase 4) is
    # deleted: it read the local catalog's raw ``_db`` handle, which died
    # with the SQLite catalog (RDR-158 P4, nexus-i711w). The service-mode
    # sentinel already made it return None on every production path, so
    # this is behaviorally identical: metadata predicates post-filter in
    # the vector store as before.
    effective_where = where

    # nexus-pebfx.8: dedupe — failed_collections is keyed by name, so a
    # duplicated input name would break the all-failed equality check below
    # (and duplicate searches buy nothing).
    collections = list(dict.fromkeys(collections))

    all_results: list[SearchResult] = []
    #: Result ids the lexical leg returned, across every batch. Read by
    #: :func:`_cap_enrichment_pool`, which never drops one.
    pool_lexical_ids: set[str] = set()
    # nexus-92q1p: semantic clustering needs each pooled result's stored vector. The
    # per-collection route returns them with the rows (``include_embeddings``), so the 14 to
    # 22 per-collection ``get-embeddings`` round trips of ``_fetch_embeddings_for_results``
    # are only the fallback for the rows the route did not carry. Keyed by (collection, id):
    # the raw little-endian float32 bytes.
    #
    # The contradiction check does not ask for them and does not run in this function (search
    # latency, nexus-92q1p follow-up, Sam 2026-10-08): it runs on the rows a search DISPLAYS,
    # after the caller's boosts, caps and paging, in :func:`flag_displayed_contradictions`.
    # Only the opt-in semantic clustering still wants a vector per pooled row.
    #
    # nexus-w032x: and only its Ward fallback reads them. With a taxonomy, topic grouping is
    # tried first and fires whenever it covers over half the pool, which it did in every
    # profiled default CLI search (2026-10-09); asking the route for the vectors anyway made
    # the code-group response 1.05-1.46 MB and the search ~1.4 s slower. So the route is asked
    # only when there is no taxonomy to group by; otherwise the Ward branch below fetches
    # them by id, and only when grouping did not fire.
    want_embeddings = cluster_by == "semantic" and taxonomy is None
    prefetched_embeddings: dict[tuple[str, str], bytes] = {}
    diag_per_collection: dict[str, tuple[int, int, float | None, float | None]] = {}
    diag_kept: dict[str, int] = {}
    #: Every collection's rerank state, whether or not the caller asked for ``rerank_meta_out``.
    rerank_meta_by_col: dict[str, dict] = {}
    failed_collections: dict[str, str] = {}
    total_dropped = 0
    total_raw = 0
    # Per-collection raw min-distance accumulator for search_telemetry rows.
    # Distinct from ``min_dropped_distance`` which covers only dropped items.
    min_raw_per_collection: dict[str, float | None] = {}
    # nexus-o51et: parallelize the per-collection fan-out. The previous serial
    # loop issued one blocking ``t3.search`` round-trip per collection; for
    # ``corpus=all`` (~thousands of collections) that serialized the dominant
    # p95 network cost. Mirror the ThreadPoolExecutor(max_workers<=8) pattern
    # already used by ``T3Database.list_collections`` for the count fan-out,
    # staying within the ChromaDB ``MAX_CONCURRENT_READS=10`` quota. Each
    # collection's result processing runs inside the worker; the merge below
    # walks the deterministic ``collections`` order so result ordering and the
    # diagnostic/telemetry accumulators are independent of completion order.
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415 — branch-local; only when fan-out search runs

    from nexus.db.limits import QUOTAS  # noqa: PLC0415 — branch-local search helper import

    # RDR-188: only a capability-marked backend is asked to rerank.
    server_rerank = rerank and getattr(t3, "supports_server_rerank", False)
    # nexus-nnhwh: one rerank budget for the whole search. The closures below run in pool workers and share it.
    budget = rerank_budget if rerank_budget is not None else RerankBudget.for_search(cfg, local_mode=is_local_mode())
    # The vector legs' rerank scores at most this many rows (None: all). The
    # lexical leg is not capped by this: a lexical-only hit can sit deep in the
    # distance order. It sends rerank_skip_ids instead, and the local engine
    # scores at most NX_RERANK_MAX_LEXICAL_EXTRAS of the rows left: see
    # ``_lexical_rows``.
    rerank_cap = (
        _rerank_candidate_cap(n_results, cfg, deep_candidates=deep_candidates)
        if server_rerank else None
    )
    rerank_cap_kw = {"rerank_max_candidates": rerank_cap} if rerank_cap is not None else {}
    # nexus-abdp2: the reranked and lexical paths, and any caller that
    # post-filters the pool, need the deep per-collection floor.
    deep_pool = bool(server_rerank) or lexical or deep_candidates

    # RDR-217 P3: the lexical leg, ADDITIVE. Phase 1 measured why it cannot be
    # a mode-swap: the hybrid route returned ZERO rows for every prose query
    # (it gates on text before the vector ranks anything), so selecting it
    # instead of the vector leg hands a natural-language question an empty
    # result. Union keeps every row the vector leg returns today and adds the
    # rare-token wins on top — measured 0.167 -> 0.698 precision@10 on rare
    # tokens, with one query the vector leg could not see at all.
    #
    # REFUSE rather than fall back on a backend without the leg (Sam,
    # 2026-09-19). A silent fall-back returns plausible rows — the
    # 0.167-precision vector window — with nothing telling the caller the leg
    # they asked for never ran. Same capability-marker shape as rerank above,
    # and gated HERE rather than in search_cmd.py so the MCP surface inherits
    # it for free.
    if lexical and not getattr(t3, "supports_hybrid_search", False):
        raise LexicalLegUnavailableError(
            f"--lexical needs the engine's hybrid-search route and this backend "
            f"({type(t3).__name__}) does not have it. Refusing rather than "
            "falling back to vector-only search, which would return plausible "
            "rows without the lexical leg you asked for. Remedy: use the "
            "service-backed store (`nx daemon service start`), or drop "
            "--lexical."
        )

    dual_engine = (
        apply_thresholds and threshold_override is None and _engine_is_dual(t3)
    )
    # nexus-noayy: each collection's embedding model, read from its catalog row
    # (the name's token only when no row backs it), once for this search. Grouping
    # and the per-family thresholds below share it.
    catalog_rows = _catalog_rows(t3, collections)
    model_of = _collection_model_resolver(t3, collections, catalog_rows)
    # RDR-229 P2.9: the content type routes the threshold and the over-fetch; it is the row's, from the same fetch.
    content_type_of = _collection_content_type_resolver(t3, collections, catalog_rows)
    if model_of_out is not None:
        model_of_out.append(model_of)

    def _threshold_for(col: str) -> float | None:
        """The distance threshold applied to *col*: ``None`` when thresholds
        are off for this handle, the override when one was given, else the
        configured per-corpus value (none for a model-less name on a dual
        engine, nexus-ndr0t S3)."""
        if not apply_thresholds:
            return None
        if threshold_override is not None:
            return threshold_override
        return _threshold_for_collection_model(
            col, cfg, dual=dual_engine, model_of=model_of, content_type_of=content_type_of,
        )

    def _to_result(r: dict, col: str) -> SearchResult:
        """One engine row as a :class:`SearchResult` attributed to *col*."""
        return SearchResult(
            id=r["id"],
            # RDR-169 Phase B fix round 1 (T2 review-nexus-zw2em-
            # rdr169-phase-b-2026-09-11, CRITICAL): a reference-only
            # chunk (chunk_text=NULL) is reachable through plain
            # /v1/vectors/search (hybrid_search's FTS/trigram gate is
            # the only path that excludes it). Coerce None -> "" here,
            # at the SINGLE boundary where the raw engine dict becomes
            # a SearchResult, so every downstream consumer (mcp/core's
            # render code, formatters.py, the CLI) sees a plain string
            # and never has to re-guard defensively.
            content=r.get("content") or "",
            distance=r["distance"],
            collection=col,
            metadata={k: v for k, v in r.items()
                      if k not in {"id", "content", "distance"}},
        )

    def _lexical_rows(cols: list[str], per_k: int, rerank_meta: dict,
                      held_ids: Sequence[str]) -> list[dict]:
        """The lexical leg's rows for *cols*: ``hybrid_search`` with its OWN
        failure handling (see the P3 review notes below), a degrade merged
        into *rerank_meta*. Raises :class:`LexicalLegUnavailableError` rather
        than returning vector-only rows.

        *held_ids* are the ids of the vector rows this batch keeps. The merge
        drops a lexical row whose id is among them, so a reranked call names
        them (``rerank_skip_ids``) and the engine does not score them."""
        try:
            # RERANKED WHENEVER THE VECTOR LEG IS (P3 critique CRITICAL
            # 1). Without this the union is defeated by the CLI's own
            # ordering: search_cmd.py puts rows carrying a rerank_score
            # FIRST and truncates at n, and a lexical row that was never
            # scored lands in the unscored tail and is dropped — in the
            # default invocation, which is exactly where Phase 1
            # measured the rare-token win. Both routes share one rerank
            # tail server-side (VectorHandler#sendSearchResult), so the
            # two legs' scores are on the same scale by construction and
            # the rows can be ordered against each other honestly.
            #
            # NOT capped by rerank_max_candidates (the vector legs are): a
            # lexical-only hit can sit deep in the distance order, and
            # capping would leave it unscored, in the tail the CLI drops.
            # What the call sends instead is rerank_skip_ids (GH #1716): the
            # ids of the vector rows this batch holds. The merge below
            # drops a lexical row the vector leg also returned, so the
            # engine need not score it (measured: 55% of the rows the call
            # scored were exactly those). Those rows come back unscored,
            # behind the scored ones, and still count as lexical hits for
            # the threshold exemption. Given the field, the engine's local
            # reranker also scores at most NX_RERANK_MAX_LEXICAL_EXTRAS
            # (default 150) of the remaining, lexical-only rows, the
            # nearest by vector distance; the rest come back unscored, so
            # they fall behind the page here. It counts them in
            # rerank_lexical_extras_unscored; this client does not read
            # that field. An engine that predates the field ignores it and
            # scores every row, as before.
            if server_rerank and budget.admit():
                lex_meta: dict = {}
                try:
                    with _rerank_budget_mod.bound(budget):
                        lex_raw = t3.hybrid_search(
                            query, cols, n_results=per_k, where=effective_where,
                            rerank=True, rerank_skip_ids=list(held_ids),
                            rerank_meta_out=lex_meta, sensitivity=sensitivity, **chash_kw,
                        )
                except VectorServiceError as refused:
                    if not (budget.active and _is_rerank_refusal(refused)):
                        raise
                    # nexus-nnhwh: the engine refused the rerank (its queue is full). The rows are still
                    # there to be read without it, so ask again unranked rather than refuse the lexical leg.
                    lex_meta = budget.note_refusal(str(refused))
                    lex_raw = t3.hybrid_search(query, cols, n_results=per_k, where=effective_where,
                                               sensitivity=sensitivity, **chash_kw)
                budget.note_meta(lex_meta)
                # A degrade on EITHER leg is a degrade for this batch;
                # merged rather than overwritten so the vector leg's
                # state cannot be masked by the lexical leg's success.
                if lex_meta.get("degraded"):
                    rerank_meta.update(lex_meta)
            else:
                if server_rerank:
                    # nexus-nnhwh: the search's rerank budget is spent. The leg still runs, for its rows; they
                    # come back unscored and the batch reports the degrade.
                    rerank_meta.update(budget.skipped_meta())
                lex_raw = t3.hybrid_search(query, cols, n_results=per_k,
                                           where=effective_where, sensitivity=sensitivity, **chash_kw)
        except SensitivityExcludeUnavailable:
            raise  # RDR-243 review r1 F5: a refusal is not a lexical-leg failure, and `retry without --lexical` would be wrong advice
        except VectorServiceError as lex_exc:
            raise LexicalLegUnavailableError(
                f"the lexical leg failed for {cols}: {lex_exc}. Refusing "
                "rather than returning vector-only rows, which would look "
                "like an answer while the leg you asked for never ran. The "
                "vector search itself succeeded, so retrying without "
                "--lexical will return results."
            ) from lex_exc
        return lex_raw

    def _search_batch(cols: list[str]) -> list[dict]:
        """Search one embedding-model-homogeneous batch of collections in a
        single combined ``/v1/vectors/search`` call, returning one result
        dict per collection in *cols* -- the same per-collection shape the
        old one-call-per-collection ``_search_one`` returned, so the merge
        loop below is unchanged.

        nexus-d9xt2: ``n_results`` is fetched ONCE for the whole batch, not
        once per collection -- the fan-out this bead measured: 12 knowledge
        collections at 120 candidates each (1440 raw rows total) cost 6.7s
        through 12 separate HTTP round trips; one combined call fetching
        120 total candidates across all 12 costs 0.8s. Threshold filtering,
        diagnostics, and rerank-meta are still computed per COLLECTION,
        keyed off each row's own ``collection`` tag in the combined
        response.

        A single-collection batch (``len(cols) == 1``) is the exact prior
        per-collection call shape and does not require the response to
        carry a ``collection`` tag per row (fakes/mocks that predate
        nexus-d9xt2 never set one) -- every row is attributed to that one
        collection directly, matching the old ``_search_one`` behaviour
        byte for byte.
        """
        # Search review I-3 (kept; now scaled by len(cols) too -- see
        # _desired_candidate_count's docstring for why n_results*mult
        # alone starved large groups): cap the requested count at
        # MAX_QUERY_RESULTS=300. A large limit/offset feeding fetch_n
        # upstream, multiplied by up to 4x, must not punch through the
        # service quota.
        per_k = min(
            _desired_candidate_count(cols, n_results, deep=deep_pool, content_type_of=content_type_of),
            QUOTAS.MAX_QUERY_RESULTS,
        )
        rerank_meta: dict = {}
        #: Chunk ids the lexical leg returned, whether or not the vector leg
        #: also returned them. Read by the threshold filter below.
        lexical_ids: set[str] = set()
        try:
            if server_rerank and budget.admit():
                try:
                    with _rerank_budget_mod.bound(budget):
                        raw = t3.search(query, cols, n_results=per_k, where=effective_where,
                                        rerank=True, rerank_meta_out=rerank_meta, sensitivity=sensitivity,
                                        **rerank_cap_kw, **chash_kw)
                except VectorServiceError as refused:
                    if not (budget.active and _is_rerank_refusal(refused)):
                        raise
                    # nexus-nnhwh: the engine refused the rerank (its queue is full). Ask for the rows without it
                    # before the batch is given up on or split into one rerank request per collection.
                    rerank_meta.update(budget.note_refusal(str(refused)))
                    raw = t3.search(query, cols, n_results=per_k, where=effective_where,
                                    sensitivity=sensitivity, **chash_kw)
                budget.note_meta(rerank_meta)
            else:
                if server_rerank:
                    # nexus-nnhwh: budget spent. The candidates are fetched as deep as before; they are not scored.
                    rerank_meta.update(budget.skipped_meta())
                raw = t3.search(query, cols, n_results=per_k, where=effective_where,
                                sensitivity=sensitivity, **chash_kw)
            if lexical:
                # ADDITIVE: the lexical rows join the vector rows rather than
                # replacing them, deduplicated by chunk id with the vector row
                # winning a tie so its distance and metadata are the ones
                # reported.
                #
                # ITS OWN try/except, NOT the vector leg's (P3 review CRITICAL
                # 1): sharing one handler meant a transient hybrid-only failure
                # discarded the already-successful vector rows — reported as
                # "all 1 collections failed" on a single collection, and on a
                # multi-collection batch it fed the per-collection fallback,
                # which can memoize a collection as permanently poisoned over a
                # blip in a route the user merely asked to ALSO consult.
                #
                # It still fails LOUD rather than degrading: returning
                # vector-only rows for a --lexical request is the silent
                # outcome the whole design forbids. What changes is that the
                # failure now names the lexical leg as the cause and never
                # poisons the collection.
                # Every id the vector leg returned for this batch, threshold-dropped copies included: the merge
                # below dedupes by id across the whole batch, so a lexical row among them is dropped whichever
                # collection it came from. The per-collection retry names the intersection instead.
                lex_raw = _lexical_rows(cols, per_k, rerank_meta, [r["id"] for r in raw if r.get("id")])
                # Provenance is tracked in a SET, never stamped on the row
                # (review IMPORTANT 3 and 4). Stamping had two defects: a row
                # BOTH legs returned kept the vector copy and so lost the
                # marker, silently forfeiting the exemption for the common case
                # where per_k's over-fetch already pulled it in; and the marker
                # rode r.metadata into `nx search --json` output as a public
                # field nobody documented.
                lexical_ids.update(r.get("id") for r in lex_raw if r.get("id"))
                seen_ids = {r.get("id") for r in raw}
                raw = list(raw) + [r for r in lex_raw
                                   if r.get("id") not in seen_ids]
        except SensitivityExcludeUnavailable:
            # RDR-243 review r1 F5: the engine cannot be shown to filter sensitive chunks. That holds for every
            # collection, so it is not one collection's failure to isolate, and a per-collection fallback
            # would re-probe and could return a partial result that looks complete.
            raise
        except VectorServiceError as exc:
            # nexus-pebfx.8 / nexus-9tsdf (nexus-d9xt2 follow-on): one
            # unservable collection in the batch (embedding-space mismatch,
            # or a stale orphaned dimension-mismatched collection) fails
            # the WHOLE combined call -- isolation the old per-collection
            # fan-out gave for free by construction. Fall back to isolated
            # per-collection calls for THIS batch only; the common
            # (no-failure) case never reaches here.
            if isinstance(exc, (SearchStatementTimeout, SearchFanoutExhausted)):
                # (A fan-out cut is exempt too: the engine is out of arm permits or budget, and eight more searches would ask for more.)
                # The engine's ONE statement over this whole batch ran past its bound. A per-collection call is another
                # statement over the same tables, so the fan-out below would send up to eight more of them (and each may
                # run to the bound too) while the engine is already struggling. The batch is reported failed, once; the
                # error names the collection count and the remedy (a narrower search).
                return [_failed_part(c, exc) for c in cols]
            if len(cols) == 1:
                # critique round 2 Significant: only the permanent
                # (dimension-mismatch/orphan) class is memoized -- a
                # transient failure (429/503, edge-WAF blip, transport
                # timeout) is retried normally on the next call instead
                # of being permanently downgraded to singleton-only
                # batching.
                if _is_permanent_poisoning_error(exc):
                    _record_poisoned_collection(cols[0], exc)
                return [_failed_part(cols[0], exc)]
            # nexus-d9xt2 review/critique fold-in: resubmit the per-
            # collection fallback to a bounded worker pool instead of a
            # plain serial loop. A serial loop here runs INSIDE the one
            # outer-pool worker thread already assigned to this batch, so
            # a >1-collection batch failure was costing MORE than the
            # pre-fix design (N fully-sequential round trips in one
            # thread vs ceil(N/8) parallel waves) -- worse than doing
            # nothing, not merely equal to it.
            #
            # Note: len(cols) > 1 is guaranteed here (the len(cols) == 1
            # case already returned above), so
            # fallback_workers = min(8, len(cols)) is always >= 2 -- no
            # "<= 1" branch is reachable and none is written.
            fallback_workers = min(8, len(cols))
            with ThreadPoolExecutor(max_workers=fallback_workers) as fallback_pool:
                return [
                    p for sub in fallback_pool.map(lambda c: _search_batch([c]), cols)  # noqa: B023 — _search_batch is the enclosing function itself, not a loop variable; safe to close over
                    for p in sub
                ]

        if len(cols) == 1:
            # Single-collection call: attribute every row to that
            # collection without requiring a "collection" tag on the row
            # (matches the pre-nexus-d9xt2 per-collection call contract).
            by_col: dict[str, list[dict]] = {cols[0]: list(raw)}
        else:
            by_col = {c: [] for c in cols}
            for r in raw:
                by_col.setdefault(r.get("collection", ""), []).append(r)

        parts = []
        for col in cols:
            threshold = _threshold_for(col)
            col_raw = by_col.get(col, [])
            results: list[SearchResult] = []
            dropped = 0
            # Minimum distance among dropped items -- best-of-dropped, used
            # by SearchDiagnostics.worst_offender() for the "threshold
            # bump" hint.
            min_dropped_distance: float | None = None
            # Minimum distance across ALL raw candidates -- stored in
            # search_telemetry as ``top_distance`` (best-of-raw).
            min_raw_distance: float | None = None
            for r in col_raw:
                distance = r["distance"]
                if min_raw_distance is None or distance < min_raw_distance:
                    min_raw_distance = distance
                # RDR-055 E2 quality_boost runs after hybrid scoring, via
                # apply_ranking_boosts(), in every caller that applies it:
                # the CLI (search_cmd.py) and the MCP search()/query()
                # non-catalog paths (mcp/core.py). The catalog-routed
                # combined-query paths (search_metadata_scoped,
                # search_graph_hop, search_topic_scoped, query()'s
                # catalog-param branch) never call it -- see
                # apply_ranking_boosts' docstring. Thresholds apply to raw
                # distance here, before any of that.
                # RDR-217 P3, settled by Sam 2026-09-19: a LEXICAL row is
                # EXEMPT from the per-collection distance threshold. The
                # threshold is calibrated on vector distance, and a lexical hit
                # whose vector distance exceeds it IS the target row — Phase 1's
                # word_similarity_threshold query is exactly that case, scoring
                # 0.000 precision AND 0.000 recall on the vector leg. Applying
                # a vector threshold to a lexically-matched row would drop
                # precisely what the leg exists to find.
                if (threshold is not None and distance > threshold
                        and r.get("id") not in lexical_ids):
                    dropped += 1
                    if min_dropped_distance is None or distance < min_dropped_distance:
                        min_dropped_distance = distance
                    continue
                results.append(_to_result(r, col))
            parts.append({
                "col": col,
                "error": None,
                "results": results,
                "raw_count": len(col_raw),
                "kept": len(results),
                "dropped": dropped,
                "threshold": threshold,
                "min_dropped_distance": min_dropped_distance,
                "min_raw_distance": min_raw_distance,
                "rerank_meta": rerank_meta,
                "lexical_ids": {r.id for r in results if r.id in lexical_ids},
            })
        return parts

    # nexus-tu8wp.2: the engine-side per-collection top-K. One request per
    # embedding-model group replaces the batch-and-over-fetch fan-out of
    # _search_batch; see _search_group_per_collection.
    # Opt-in (nexus-tu8wp.3): the route is used only when NX_SEARCH_PER_COLLECTION
    # is 1/true/on/yes; it measured ~2x slower than the batched path on the cloud.
    # A call that asks for topic routing, and CAN be routed (a prose collection, no
    # chash_allow, no metadata where, an engine that reports vector_topic_route_supported),
    # takes it regardless (RDR-134 Step 7): the route is the only one that can route. One
    # that cannot keeps the default path. The capability probe is cached and never raises.
    _probe = getattr(t3, "supports_topic_route", None)
    routable = (
        topic_route is not None
        and any(is_prose(c, content_type_of) for c in collections)
        and unrouted_reason(where=effective_where, chash_allow=_allow) is None
        and callable(_probe)
        and _probe() is True
    )
    per_collection_route = (
        getattr(t3, "supports_per_collection_search", False) is True
        and (per_collection_route_enabled() or routable)
    )

    route_tally = (
        TopicRouteTally(
            topic_route, collections, where=effective_where, chash_allow=_allow,
            per_collection_route=per_collection_route, content_type_of=content_type_of,
        )
        if topic_route is not None else None
    )
    #: The kwarg is passed only when a request can carry the field, so a call that asked for none, or one the
    #: engine leaves unrouted (chash_allow, where), makes the same client call as before.
    topic_kw: dict[str, Any] = {"topic_route": topic_route} if route_tally is not None and route_tally.sent else {}

    def _map_parallel(fn, items: list) -> list:
        """``[fn(i) for i in items]`` through a pool of at most 8 workers, the
        same width the batched path used for its per-collection retries."""
        workers = min(8, len(items))
        if workers <= 1:
            return [fn(i) for i in items]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(fn, items))

    def _search_group_per_collection(
        group: list[str], *, allow_split: bool = True,
    ) -> list[dict] | None:
        """Search one embedding-model group with ONE
        ``/v1/vectors/search-per-collection`` request, returning one part per
        collection in *group* in the shape the merge loop below reads.

        Each collection yields its own top-``per_collection_k`` (the count the
        pre-batching one-call-per-collection fan-out used), so a dominant
        collection cannot crowd a small one out of the pool; the engine applies
        the per-collection thresholds we send, merges and cuts at ``limit``,
        and reranks once over the merged rows when rerank is on. The part for
        a collection is built from its ``per_collection`` stats (raw count,
        dropped count, minimum distances: the numbers the old client counted
        itself) and the rows tagged with its name, so diagnostics, telemetry,
        ``failed_collections`` and the error classes run unchanged.

        Returns ``None`` when the group must be searched by the batched path
        instead: the engine does not serve the route (404, an edge refusal,
        403, 405, 501: remembered by the client for 10 minutes; a 500:
        remembered for 60 s) or answered with an envelope the client refuses.
        Failure mapping, per collection (``error_kind``, the engine's
        stable value; the human ``error`` text is kept):

        - ``dimension_mismatch`` / ``unsupported_dimension``: the nexus-9tsdf
          stale-orphan class, handled by the dimension-mismatch path;
        - ``statement_timeout`` / ``fanout_budget_exhausted``: the collection
          is reported failed (``failed_collections``), the others are served;
        - any other non-null error: failed collection, same handling.

        A request the engine fails as a whole (503 pool or admission
        exhaustion, a spent request budget, 429, 422 for an unregistered or
        model-unavailable group, a 400 for a bad request) marks every
        collection of the group failed with the engine's text, which the
        existing text classifiers read. A 400 that says the collections do not
        share one model (the engine trusts its registry, the client the model
        token in the name) is retried as one request per collection, through
        a pool of 8, instead of failing the group, and the group is remembered
        for 10 minutes so later searches go straight to per-collection.

        ``--lexical`` (nexus-xd2rc): unless ``NX_SEARCH_ROUTE_LEXICAL`` is
        turned off (``0``/``false``/``off``/``no``; on by default since nexus-bbtc2,
        it was off from nexus-n51v1 until then) the request asks the engine for each
        collection's lexical arm too (``lexical: true``), so the leg costs no
        second round trip. Without it the field is not sent and the leg runs
        on ``/hybrid-search`` as described at the end of this paragraph. The engine unions those rows in, threshold-exempt
        and outside its ``limit`` cut, with the vector copy winning a tie, and
        names each collection's lexical ids. A lexical arm that failed raises
        :class:`LexicalLegUnavailableError`, as the batched path does. An
        engine that does not echo ``lexical`` predates it: the leg then runs
        on ``/hybrid-search`` as the batched path runs it (same batches, same
        per-batch size), unioned in here the same way. Either way a lexical row
        counts toward ``kept`` only (nexus-079ly): ``raw`` and ``dropped``
        stay the engine's per-collection vector counts. ``kept`` is the rows
        the collection holds after the engine's pool-limit cut and the lexical
        union (before the topic filter, the enrichment cap and the page cut);
        the pool limit is at least 300 rows, not ``--limit``.
        """
        if len(group) > _PER_COLLECTION_MAX_COLLECTIONS:
            chunks = [
                group[i:i + _PER_COLLECTION_MAX_COLLECTIONS]
                for i in range(0, len(group), _PER_COLLECTION_MAX_COLLECTIONS)
            ]
            chunk_parts = _map_parallel(
                lambda chunk: _search_group_per_collection(chunk, allow_split=allow_split),
                chunks,
            )
            if any(sub is None for sub in chunk_parts):
                return None
            return [p for sub in chunk_parts for p in sub]

        def _split_per_collection() -> list[dict] | None:
            """One request per collection, in parallel; ``None`` when any of
            them must fall back to the batched path."""
            singles = _map_parallel(
                lambda c: _search_group_per_collection([c], allow_split=False), group,
            )
            if any(sub is None for sub in singles):
                return None
            return [p for sub in singles for p in sub]

        if allow_split and len(group) > 1 and _group_is_known_mixed(group):
            return _split_per_collection()

        mult = max((_overfetch_multiplier(c, content_type_of) for c in group), default=2)
        per_collection_k, limit = _per_collection_request_sizes(
            n_results, mult, rerank=bool(server_rerank),
        )
        if per_collection_k_cap is not None:
            per_collection_k = min(per_collection_k, max(per_collection_k_cap, n_results))
        # Finite thresholds only: the client method omits None and non-finite
        # values, and a threshold_override of inf (--no-threshold, the parity
        # gate) is not valid JSON.
        thresholds: dict[str, float | None] = {}
        for c in group:
            t = _threshold_for(c)
            if t is not None and math.isfinite(t):
                thresholds[c] = t
        rerank_meta: dict = {}
        # nexus-nnhwh: this request's rerank counts against the search's budget. The sizes above keep the
        # reranked depth either way, so a refused rerank costs the page its order and not its rows.
        send_rerank = bool(server_rerank) and budget.admit()
        if server_rerank and not send_rerank:
            rerank_meta.update(budget.skipped_meta())
        def _per_collection_request(with_rerank: bool) -> dict | None:
            return t3.search_per_collection(
                query, group, per_collection_k=per_collection_k, limit=limit,
                thresholds=thresholds or None, where=effective_where,
                rerank=with_rerank, rerank_meta_out=rerank_meta,
                sensitivity=sensitivity,
                **(rerank_cap_kw if with_rerank else {}), **chash_kw, **topic_kw,
                # nexus-tao37: only when the caller shows snippets; absent keeps the request byte-identical.
                **({"content_chars": content_chars} if content_chars is not None else {}),
                # nexus-xd2rc: the lexical arms can ride the same request; absent keeps it byte-identical.
                # nexus-bbtc2: sent by default, NX_SEARCH_ROUTE_LEXICAL=0 turns it off. Before the engine's
                # shared text-gate probe (v0.1.192) each collection's lexical arm probed on its own, 0.3 to
                # 0.65 s apiece, and the field made a --lexical search 1.74x slower than the batched
                # /hybrid-search leg the code below runs when the engine served no lexical (nexus-n51v1).
                # With the shared probe and two workers the route won two of three measured queries at
                # v0.1.194 and tied the third.
                **({"lexical": True} if lexical and route_lexical_enabled() else {}),
                # Only when needed: a request without the field is byte-identical to
                # what an engine that predates it expects.
                **(
                    {
                        "include_embeddings": True,
                        # Only the rows _cap_enrichment_pool can keep are worth a vector.
                        "embeddings_limit": max(QUOTAS.MAX_QUERY_RESULTS, n_results * _ENRICHMENT_POOL_HEADROOM),
                    }
                    if want_embeddings else {}
                ),
            )

        try:
            try:
                with _rerank_budget_mod.bound(budget):
                    envelope = _per_collection_request(send_rerank)
            except VectorServiceError as refused:
                if not (send_rerank and budget.active and _is_rerank_refusal(refused)):
                    raise
                # nexus-nnhwh: the engine refused the rerank (its queue is full); the same request without it
                # may serve every collection of the group, which a failed group would not.
                send_rerank = False
                rerank_meta.update(budget.note_refusal(str(refused)))
                envelope = _per_collection_request(False)
        except PerCollectionEnvelopeError as exc:
            _log.warning(
                "search_per_collection_envelope_refused",
                collections=len(group),
                error=str(exc),
                consequence="this group is searched by the batched /search path",
            )
            return None
        except SensitivityExcludeUnavailable:
            raise  # RDR-243 review r1 F5: a refused read is not this group's failure
        except RetiredNoSuccessorError as exc:
            # RDR-229 R7: the engine refuses the whole request when it names a collection retired with no live
            # successor. One request per collection isolates it (it fails alone, named), as the batched path does;
            # a single collection, or a group already split, is that one failed collection. Never memoized as poisoned.
            if allow_split and len(group) > 1:
                return _split_per_collection()
            return [_failed_part(c, exc) for c in group]
        except VectorServiceError as exc:
            if allow_split and len(group) > 1 and _is_mixed_model_error(exc):
                _log.warning(
                    "search_per_collection_mixed_model_group",
                    collections=len(group),
                    error=str(exc),
                    consequence="searched as one request per collection "
                                "for the next 10 minutes",
                )
                _record_mixed_model_group(group)
                return _split_per_collection()
            return [_failed_part(c, exc) for c in group]
        if send_rerank:
            budget.note_meta(rerank_meta)
        if envelope is None:
            return None

        rows_by_col: dict[str, list[dict]] = {c: [] for c in group}
        emb_by_col: dict[str, dict[str, bytes]] = {c: {} for c in group}
        row_embeddings = envelope.get("result_embeddings")
        for i, r in enumerate(envelope["results"]):
            name = r.get("collection") or (group[0] if len(group) == 1 else "")
            if name in rows_by_col:
                rows_by_col[name].append(r)
                if row_embeddings is not None and row_embeddings[i] is not None:
                    emb_by_col[name][r["id"]] = row_embeddings[i]
        stats = {e["collection"]: e for e in envelope["per_collection"]}
        if route_tally is not None:
            route_tally.record(envelope["per_collection"])  # RDR-134 Step 5a-i: the topic_route_* keys the validator kept
        served_lexical = lexical and envelope.get("lexical") is True
        #: Collections whose lexical leg runs on /hybrid-search here: all of them
        #: against an engine that did not serve it, else those whose lexical arm
        #: ran out of time (below).
        hybrid_cols: list[str] = group if lexical and not served_lexical else []
        if served_lexical:
            lex_failed = {
                c: e["lexical_error"] or e["lexical_error_kind"]
                for c, e in stats.items()
                if (e["lexical_error"] is not None or e["lexical_error_kind"] is not None)
                and e["error"] is None and e["error_kind"] is None
            }
            # An arm the statement bound or the fan-out budget stopped (it shares
            # the arm gate and the budget with every vector arm) is run again on
            # /hybrid-search, outside them, as the leg ran before the route
            # served it. Any other lexical failure refuses.
            hybrid_cols = [
                c for c in group
                if stats.get(c, {}).get("lexical_error_kind") in _LEXICAL_ARM_RETRY_KINDS
                and c in lex_failed
            ]
            lex_failed = {c: v for c, v in lex_failed.items() if c not in hybrid_cols}
            if lex_failed:
                raise LexicalLegUnavailableError(
                    f"the lexical leg failed for {sorted(lex_failed)}: "
                    f"{next(iter(lex_failed.values()))}. Refusing rather than returning "
                    "vector-only rows, which would look like an answer while the leg you "
                    "asked for never ran. The vector search itself succeeded, so retrying "
                    "without --lexical will return results."
                )

        parts = []
        for col in group:
            stat = stats.get(col)
            if stat is not None and (stat["error"] is not None
                                     or stat["error_kind"] is not None):
                parts.append({
                    "col": col,
                    "error": str(stat["error"] or stat["error_kind"]),
                    "error_kind": stat["error_kind"],
                })
                continue
            results = [_to_result(r, col) for r in rows_by_col[col]]
            if stat is None:
                # Reported skipped (X-Nexus-Skipped-Collections): no catalog
                # row, so the engine did not search it. As in the batched
                # path, that reads as a collection with no rows.
                raw_count, dropped = 0, 0
                min_raw = min_dropped = None
            else:
                raw_count, dropped = stat["raw_count"], stat["dropped"]
                min_raw, min_dropped = stat["min_raw_distance"], stat["min_dropped_distance"]
            lexical_ids: set[str] = set()
            if served_lexical and stat is not None:
                returned = set(stat["lexical_ids"])
                lexical_ids = {x.id for x in results if x.id in returned}
            parts.append({
                "col": col,
                "error": None,
                "results": results,
                "raw_count": raw_count,
                "kept": len(results),
                "dropped": dropped,
                "threshold": _threshold_for(col),
                "min_dropped_distance": min_dropped,
                "min_raw_distance": min_raw,
                "rerank_meta": rerank_meta,
                "lexical_ids": lexical_ids,
                "embeddings": emb_by_col[col],
            })

        if hybrid_cols:
            desired = _desired_candidate_count(hybrid_cols, n_results, deep=True, content_type_of=content_type_of)
            if desired > QUOTAS.MAX_QUERY_RESULTS and len(hybrid_cols) > 1:
                n_batches = min(len(hybrid_cols), -(-desired // QUOTAS.MAX_QUERY_RESULTS))
                lex_batches = _chunked_collections(hybrid_cols, n_batches)
            else:
                lex_batches = [hybrid_cols]

            def _lex_batch(cols: list[str]) -> tuple[list[str], list[dict]]:
                per_k = min(_desired_candidate_count(cols, n_results, deep=True, content_type_of=content_type_of),
                            QUOTAS.MAX_QUERY_RESULTS)
                # The merge below is per collection: a lexical row is dropped only when ITS collection kept the
                # id. The engine skips by id across the whole call, so name only the ids every collection of
                # this batch kept (their intersection; one collection is its own set): then a row the engine
                # skips is one the merge drops. The batched merge dedupes by id across the batch instead, so
                # that path (``_lexical_rows`` in the batched search) names every vector id.
                kept_sets = [{x.id for x in p["results"]} for p in parts if p["col"] in cols and p["error"] is None]
                held = sorted(set.intersection(*kept_sets)) if kept_sets else []
                return cols, _lexical_rows(cols, per_k, rerank_meta, held)

            lex_workers = min(8, len(lex_batches))
            if lex_workers <= 1:
                lex_out = [_lex_batch(b) for b in lex_batches]
            else:
                with ThreadPoolExecutor(max_workers=lex_workers) as lex_pool:
                    lex_out = list(lex_pool.map(_lex_batch, lex_batches))
            live = {p["col"]: p for p in parts if p["error"] is None}
            lexical_by_col: dict[str, set[str]] = {c: set() for c in live}
            for cols, lex_raw in lex_out:
                for r in lex_raw:
                    rid = r.get("id")
                    col = r.get("collection") or (cols[0] if len(cols) == 1 else "")
                    part = live.get(col)
                    if not rid or part is None:
                        continue
                    lexical_by_col[col].add(rid)
                    if any(x.id == rid for x in part["results"]):
                        continue
                    # A vector copy the engine dropped by threshold comes back
                    # in here: lexical rows are threshold-exempt, so the row
                    # is kept, as the batched path keeps it.
                    part["results"].append(_to_result(r, col))
            for col, part in live.items():
                part["kept"] = len(part["results"])
                part["lexical_ids"] = part["lexical_ids"] | {
                    x.id for x in part["results"] if x.id in lexical_by_col[col]
                }
        return parts

    # nexus-d9xt2: group the collection fan-out by embedding model (the
    # RDR-155 P4 / nexus-3l6gz combined-query pattern) so collections
    # sharing a model are ranked against ONE query embedding in ONE
    # combined call instead of one call each. The engine's plain search
    # route requires exact dimension homogeneity within a call
    # (PgVectorRepository#searchWithTokens: "mixed dimensions in one
    # search call"), so a collection whose model is unknown (no catalog row,
    # and a name with no model token) stays its own singleton group -- never
    # guessed into an inferred group. The model is the row's, not the name's
    # (nexus-noayy).
    #
    # Ordering note: cross-GROUP order in the final merge below is now by
    # each model's first occurrence in *collections* (all of one group's
    # collections, then all of the next), not strictly interleaved by
    # input order as the old per-collection fan-out produced. WITHIN a
    # group, and within a collection, order is unchanged (collections in
    # their original relative order; each collection's own rows
    # distance-ascending, as the service returns them). Every caller
    # re-sorts by hybrid_score or cluster/topic order before display, so
    # this only affects tie-breaking among otherwise-equal downstream
    # scores, never overall relevance.
    #
    # nexus-d9xt2 review/critique fold-in: a collection a PRIOR call in
    # this process proved unservable in a combined batch (recorded by
    # _record_poisoned_collection) is pulled out here, before grouping,
    # into its own permanent singleton batch -- it never rejoins a
    # multi-collection group again, so one persistently-orphaned
    # collection cannot keep downgrading its whole healthy model group
    # back to N round trips on every subsequent search.
    #
    # nexus-tu8wp.2: when the engine serves the per-collection route, every
    # model group is ONE request to it (below) and the batching that follows
    # sees only the groups the route could not serve: all of them against an
    # engine that predates it (404), none against one that has it. The
    # batched path is untouched, so against an old engine it behaves exactly
    # as before.
    pc_partials: list[dict] = []
    fallback_collections = collections
    if per_collection_route:
        route_groups = _group_collections_by_embedding_model(collections, model_of)
        group_workers = min(8, len(route_groups))
        if group_workers <= 1:
            group_parts = [_search_group_per_collection(g) for g in route_groups]
        else:
            with ThreadPoolExecutor(max_workers=group_workers) as group_pool:
                group_parts = list(group_pool.map(_search_group_per_collection, route_groups))
        fallback_collections = [
            c for g, gp in zip(route_groups, group_parts) if gp is None for c in g
        ]
        pc_partials = [p for gp in group_parts if gp is not None for p in gp]

    with _poisoned_collections_lock:
        poisoned_snapshot = set(_poisoned_collections)
    batches: list[list[str]] = [[c] for c in fallback_collections if c in poisoned_snapshot]
    healthy_collections = [c for c in fallback_collections if c not in poisoned_snapshot]

    for group in _group_collections_by_embedding_model(healthy_collections, model_of):
        # Sizing (nexus-d9xt2 review/critique fold-in): see
        # _desired_candidate_count's docstring -- scaled by len(group) as
        # well as n_results*mult, so a large group is no longer starved
        # to a handful of total candidates shared across every member.
        desired = _desired_candidate_count(group, n_results, deep=deep_pool, content_type_of=content_type_of)
        if desired > QUOTAS.MAX_QUERY_RESULTS and len(group) > 1:
            # The group would need more than the service cap to give
            # every collection a fair shot -- split into as few calls as
            # the cap allows (never all the way back to one call per
            # collection; see _chunked_collections).
            n_batches = min(len(group), -(-desired // QUOTAS.MAX_QUERY_RESULTS))
            batches.extend(_chunked_collections(group, n_batches))
        else:
            batches.append(group)

    # ThreadPoolExecutor.map preserves batch order; the per-batch fallback
    # inside _search_batch re-raises any non-``VectorServiceError`` (fail-
    # loud, matching the prior serial behaviour where such errors bubbled
    # out of the loop).
    workers = min(8, len(batches))
    if workers <= 1:
        batch_results = [_search_batch(b) for b in batches]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            batch_results = list(pool.map(_search_batch, batches))
    partials = pc_partials + [part for batch in batch_results for part in batch]
    if route_tally is not None:
        route_tally.emit(t3)  # exactly one search_topic_route event per call that asked for routing
    # nexus-5ezgn: a caller that has abandoned this call (nx_answer's
    # budget cut) stops it here and between the enrichment legs below,
    # rather than letting it run its remaining round trips for nothing.
    call_deadline.check("search_cross_corpus:after_retrieval")

    # nexus-9tsdf (GH #1113): a stale, orphaned dimension-mismatched
    # collection (leftover from a prior embedder generation) can never be
    # searched — the service rejects it with an embedding-space-mismatch
    # HTTP 400 ("... produced a 1024-dim vector but the collections
    # dispatch to embedding_384", see PgVectorRepository). Collect
    # dimension-mismatch failures separately and log them as a class.
    #
    # nexus-vply6 fix round 2, point 2 (Sam's scope ruling, "keep the
    # degrade, but loud"): the old <5%-of-scope DEBUG downgrade is RETIRED
    # — "never silent" now means never dropped to a log level a caller
    # would not see by default, not merely "logged somewhere". Every
    # dimension-mismatch failure logs at WARNING unconditionally, and (see
    # below, after this loop) a call where EVERY targeted collection hit
    # this class raises SearchEmbeddingProfileMismatchError instead of
    # degrading to an empty result — the SAME loud-refusal bar the
    # model-unavailable class already holds, but reached only when this
    # class has consumed the WHOLE scope, since a genuine partial (one
    # orphan among many healthy collections) still has real results to
    # return and nx doctor / nx collection prune remain the fix for the
    # orphan itself. failed_collections (attached to SearchDiagnostics
    # below, unconditionally, not just on a zero-result call) is what lets
    # the CLI/MCP/plan-runner surfaces render this loud even on a partial
    # hit — see search_cmd.py and mcp/core.py's callers.
    dim_mismatch_cols: list[str] = []
    # nexus-vply6 (Sam's decision 2026-09-24): the systemic class -- this
    # install's CURRENT query-side embedding mode has no embedder at all
    # for the collection's registered model -- is collected separately
    # from dim_mismatch_cols (the nexus-9tsdf stale-orphan class) and
    # raised unconditionally below, never silently isolated the way a
    # single orphaned collection is. See
    # nexus.errors.SearchEmbeddingProfileMismatchError's docstring.
    model_unavailable_cols: dict[str, str] = {}
    timed_out: dict[str, SearchStatementTimeout | SearchFanoutExhausted] = {}
    for part in partials:
        col = part["col"]
        if part.get("error") is not None:
            failed_collections[col] = part["error"]
            if isinstance(part.get("timeout"), (SearchStatementTimeout, SearchFanoutExhausted)):
                timed_out[col] = part["timeout"]
            # nexus-tu8wp.2: the per-collection route names its failure with a
            # stable error_kind; the batched path has only text, so a part
            # without a kind keeps the text classifier.
            kind = part.get("error_kind")
            if is_embedding_profile_mismatch_error_text(part["error"]):
                model_unavailable_cols[col] = part["error"]
            elif (kind in _DIMENSION_ERROR_KINDS if kind is not None
                  else "dim" in part["error"].lower()):
                dim_mismatch_cols.append(col)
            else:
                _log.warning(
                    "collection_search_failed",
                    collection=col,
                    error=part["error"],
                )
            continue
        part_results = part["results"]
        if _allow_set is not None:
            # nexus-jypmj: verify the engine honoured the filter. The capability flag is cached for minutes, so a
            # rollback or an older replica can answer 200 and ignore the key; a row outside the allow list is then
            # another document's text in a document-confined run. Fail closed: drop it and count it.
            held = [r for r in part_results if not _row_chashes(r).isdisjoint(_allow_set)]
            chash_allow_dropped += len(part_results) - len(held)
            part_results = held
        all_results.extend(part_results)
        pool_lexical_ids.update(part.get("lexical_ids", ()))
        for rid, raw in part.get("embeddings", {}).items():
            prefetched_embeddings[(col, rid)] = raw
        diag_per_collection[col] = (
            part["raw_count"], part["dropped"], part["threshold"],
            part["min_dropped_distance"],
        )
        diag_kept[col] = part["kept"]
        min_raw_per_collection[col] = part["min_raw_distance"]
        if part.get("rerank_meta"):
            # nexus-nnhwh: a collection scored before the budget ran out sits in a page whose other rows were
            # not scored, so its scores cannot be compared with theirs: it reports the degrade too.
            budget.stamp(part["rerank_meta"])
            rerank_meta_by_col[col] = part["rerank_meta"]
            if rerank_meta_out is not None:
                rerank_meta_out[col] = part["rerank_meta"]
        total_raw += part["raw_count"]
        total_dropped += part["dropped"]
        if part["dropped"]:
            _log.debug(
                "threshold_filtered",
                collection=col,
                dropped=part["dropped"],
                threshold=part["threshold"],
            )

    if chash_allow_dropped:
        _log.warning(
            "chash_allow_ignored_by_engine", dropped=chash_allow_dropped, allow=len(_allow_set or ()),
            collections=sorted(diag_per_collection),
        )

    if dim_mismatch_cols:
        # nexus-vply6 fix round 2: unconditional WARNING now -- the old
        # <5% DEBUG downgrade is retired (see the loop's own comment
        # above). A caller-visible surface still needs failed_collections
        # (below) to render this to a human/model; this log line is the
        # operator-facing half.
        for col in dim_mismatch_cols:
            _log.warning(
                "collection_search_failed",
                collection=col,
                error=failed_collections[col],
            )

    if model_unavailable_cols or (
        dim_mismatch_cols and len(dim_mismatch_cols) == len(collections)
    ):
        # nexus-vply6: model_unavailable_cols is unconditional -- fires
        # even when every OTHER targeted collection searched fine, unlike
        # the all-failed check below. A partial success here is the exact
        # silent-empty-result shape Sam's decision closes: a query whose
        # relevant hits live only in the unservable collection(s) would
        # otherwise come back looking like a genuine "no matches", backed
        # only by whatever unrelated collections happened to be servable.
        #
        # fix round 2, point 2: the dim_mismatch_cols disjunct widens this
        # to the nexus-9tsdf stale-orphan class too, but ONLY when it
        # consumes the WHOLE requested scope (every targeted collection,
        # not a fraction) -- a genuine partial orphan still degrades
        # gracefully (see the loop's comment above) since real results
        # from the healthy majority are still worth returning.
        mismatches = {**model_unavailable_cols,
                      **{c: failed_collections[c] for c in dim_mismatch_cols}}
        _log.warning(
            "search_embedding_profile_mismatch",
            collections=sorted(mismatches),
            errors=mismatches,
        )
        serving_mode = None
        _embedding_mode = getattr(t3, "embedding_mode", None)
        if callable(_embedding_mode):
            try:
                serving_mode = _embedding_mode()
            except Exception:  # noqa: BLE001 — best-effort diagnostic only; must not mask the real error below
                serving_mode = None
        raise SearchEmbeddingProfileMismatchError(
            serving_mode=serving_mode, mismatches=mismatches,
        )

    if failed_collections and len(failed_collections) == len(collections):
        # Nothing was servable — surface the failure instead of silently
        # returning zero results (a misconfigured service must fail loud).
        if len(timed_out) == len(failed_collections):
            # Every part is the engine's statement timeout: raise the typed error once, its sentence stated once per
            # distinct batch (the engine's counts are per statement), not once per collection.
            first = next(iter(timed_out.values()))
            said = list(dict.fromkeys(str(e) for e in timed_out.values()))
            # A mix raises the retryable class: a statement timeout is not resent and a fan-out cut is (nexus-w47y6.17).
            cut = next((e for e in timed_out.values() if isinstance(e, SearchFanoutExhausted)), None)
            if cut is not None:
                raise SearchFanoutExhausted(
                    f"all {len(failed_collections)} collections failed: " + "; ".join(said),
                    cut=cut.cut,
                    bound_ms=cut.bound_ms,
                    collection_count=len(failed_collections),
                    route=cut.route,
                    collections=tuple(failed_collections),
                    edge_refusal=cut.edge_refusal,
                    engine_body=cut.engine_body,
                )
            raise SearchStatementTimeout(
                f"all {len(failed_collections)} collections failed: " + "; ".join(said),
                bound_ms=first.bound_ms,
                collection_count=len(failed_collections),
                route=first.route,
                edge_refusal=first.edge_refusal,
                engine_body=first.engine_body,
            )
        raise VectorServiceError(
            f"all {len(failed_collections)} collections failed: "
            + "; ".join(f"{c}: {e}" for c, e in failed_collections.items()),
        )

    if diagnostics_out is not None:
        diagnostics_out.append(SearchDiagnostics(
            per_collection=diag_per_collection,
            kept=diag_kept,
            total_dropped=total_dropped,
            total_raw=total_raw,
            failed_collections=failed_collections,
            chash_allow_dropped=chash_allow_dropped,
        ))

    # RDR-087 Phase 2.2: persist per-call threshold-filter telemetry.
    # Opt-out gate reads from the typed accessor so malformed
    # ``.nexus.yml`` values surface a structured warning instead of
    # silently coercing to a truthy string.
    if telemetry is not None and get_telemetry_config(cfg=cfg).search_enabled:
        import hashlib  # noqa: PLC0415 — branch-local; only on telemetry-enabled path
        from datetime import UTC, datetime  # noqa: PLC0415 — branch-local; only on telemetry-enabled path

        ts = datetime.now(UTC).isoformat()
        query_hash = hashlib.sha256(query.encode()).hexdigest()[:64]
        rows = [
            (
                ts, query_hash, col,
                raw_count, diag_kept[col], min_raw_per_collection[col], thr,
            )
            for col, (raw_count, _dropped_count, thr, _dropped_min)
            in diag_per_collection.items()
        ]
        try:
            telemetry.log_search_batch(rows)
        except Exception:  # noqa: BLE001 — best-effort telemetry write; must not crash the search; failure logged at debug
            _log.debug("search_telemetry_write_failed", exc_info=True)

    # Topic post-filter: keep only results in the requested topic
    if topic_doc_ids is not None:
        all_results = [r for r in all_results if r.id in topic_doc_ids]

    # nexus-5ezgn / nexus-w032x: every step below makes round trips that
    # scale with the pool (manifests, taxonomy, per-collection embeddings).
    # A loose threshold across a wide corpus pooled 7,805 rows for a 10-row
    # answer (plan 473's threshold=2.0 over knowledge,code,docs,rdr: 80
    # collections, 54 s of enrichment even with the embedding fetch
    # parallel). No caller can show more than MAX_QUERY_RESULTS.
    # GH #1667 follow-up C: the collections whose rerank DEGRADED, read as core's partial_rerank branch
    # reads them (the engine's "degraded" flag, the benign all-sensitive case left out); a collection
    # whose rows merely run past rerank_max_candidates reports none.
    benign_degrades = benign_held_degrades(rerank_meta_by_col, all_results)
    degraded_collections = frozenset(
        c for c, m in rerank_meta_by_col.items() if m.get("degraded") and c not in benign_degrades
    )
    all_results = _cap_enrichment_pool(
        all_results, pool_lexical_ids,
        cap=max(QUOTAS.MAX_QUERY_RESULTS, n_results * _ENRICHMENT_POOL_HEADROOM),
        model_of=model_of,
        degraded_collections=degraded_collections,
    )
    call_deadline.check("search_cross_corpus:before_doc_ids")

    # nexus-vpa9q: the topic reads key on chunk ids (``r.id``), never on the
    # doc_ids the catalog attach below adds, and the link boost keeps the id
    # set, so they run on a worker while the catalog round trip runs here.
    # Measured serial on a first cloud search: 0.4-0.6 s of catalog, then
    # 0.5-0.7 s of taxonomy (2026-10-09, engine v0.1.154).
    topic_reads = (
        _TopicReads.start(taxonomy, [r.id for r in all_results])
        if all_results and taxonomy is not None else None
    )

    # nexus-rehf (RDR-108 Phase 4 review D-H1+H2): resolve doc_id via
    # the catalog manifest and inject into result metadata BEFORE any
    # downstream consumer reads ``r.metadata["doc_id"]``. Phase 3
    # removed doc_id from chunk metadata; without this step,
    # apply_link_boost and _attach_display_paths silently no-op.
    display_lookup: _DisplayLookup | None = None
    if catalog is not None and all_results:
        _attach_doc_ids_from_catalog(all_results, catalog)
        # nexus-w032x: the display-path lookup needs only these doc_ids, so
        # it runs on a worker while the boosts and topic grouping run here.
        display_lookup = _DisplayLookup.start(all_results, catalog)

    # Link-aware boost (RDR-060 E3)
    if link_boost and catalog and all_results:
        from nexus.scoring import apply_link_boost  # noqa: PLC0415 — branch-local; only when link_boost enabled
        # nexus-6pfgb.47: the owners are stamped tenant-wide, so the boost takes the display lookup's
        # doc_id -> collection map (joined after its own link call) and drops other collections' owners.
        all_results = apply_link_boost(
            all_results, catalog,
            homes=(lambda: display_lookup.maps()[2]) if display_lookup is not None else None,
        )

    # nexus-2k66t.6 (2A): a hit every one of whose owners is superseded is marked and demoted, for the caller that
    # prints the mark (the MCP search tool). After the doc_id attach, before hybrid scoring reads topic_boost.
    if mark_superseded and catalog and all_results:
        from nexus.scoring import _link_owners  # noqa: PLC0415 — branch-local, like the link boost
        from nexus.supersession import mark_superseded as _mark  # noqa: PLC0415

        all_results = _mark(all_results, catalog, owners_of=_link_owners)

    # Compute topic assignments once for both boost and grouping (RDR-070)
    _topic_assignments: dict[str, int] | None = None
    call_deadline.check("search_cross_corpus:before_topics")
    if topic_reads is not None:
        _topic_assignments = topic_reads.assignments()

    if cluster_by == "semantic" and all_results:
        topic_grouped = False
        # Try topic-based grouping first (RDR-070, nexus-y8f)
        if taxonomy is not None and _topic_assignments:
            try:
                assignments = _topic_assignments
                coverage = len(assignments) / len(all_results) if all_results else 0
                if coverage > 0.5:
                    all_results = _apply_topic_grouping(
                        all_results, assignments, taxonomy, model_of=model_of,
                    )
                    topic_grouped = True
                else:
                    _log.debug(
                        "topic_grouping_skipped_low_coverage",
                        coverage=f"{coverage:.0%}",
                        assigned=len(assignments),
                        total=len(all_results),
                    )
            except Exception:  # noqa: BLE001 — best-effort topic grouping; failure logged at debug, falls back to Ward clustering
                _log.debug("topic_grouping_failed", exc_info=True)

        # Fall back to Ward clustering if topic grouping didn't fire. It needs a vector per
        # pooled row, assembled only now (nexus-w032x): from the route's rows when it was
        # asked for them, by id otherwise. Per-collection failures are isolated: failed
        # indices are excluded from clustering but do not suppress it for
        # successfully-fetched collections (R3-1).
        fetched_embeddings = None
        failed_indices: set[int] = set()
        if not topic_grouped:
            call_deadline.check("search_cross_corpus:before_embeddings")
            fetched_embeddings, failed_indices = _embeddings_for_results(
                all_results, t3, prefetched_embeddings,
            )
            call_deadline.check("search_cross_corpus:after_embeddings")
        if not topic_grouped and fetched_embeddings is not None:
            if not failed_indices:
                all_results = _apply_clustering(all_results, fetched_embeddings, model_of=model_of)
            else:
                _log.warning(
                    "clustering_skipped_partial_failure",
                    failed_indices=len(failed_indices),
                    total_results=len(all_results),
                    reason="cannot partially cluster — some collection fetches failed",
                )

    # Topic boost (RDR-070, nexus-aym) — applied AFTER grouping so
    # distance-based group ordering is not contaminated by the boost.
    #
    # Three sites above rebuild SearchResult objects rather than mutating
    # them (_flag_contradictions, _apply_clustering, _apply_topic_grouping).
    # All three now copy `topic_boost` forward, so this call's position is a
    # preference rather than a load-bearing dependency.
    #
    # It did not used to be. Until the nexus-la5pr review round, none of the
    # three forwarded the field and the whole arrangement was safe ONLY
    # because they all ran before this call while the field sat at its 0.0
    # default -- a comment saying "do not reorder" was the entire guard.
    # That is the same failure shape this bead just removed from `distance`:
    # a defaulted field fails quieter than a missing one, so moving this
    # call earlier would have silently dropped the credit with no exception
    # and no wrong type, just unboosted ranking. Forwarding the field costs
    # three lines and converts the hazard into an ordinary data flow, which
    # is worth more than a comment nobody reads at the moment they reorder.
    if _topic_assignments and all_results:
        try:
            from nexus.scoring import apply_topic_boost  # noqa: PLC0415 — branch-local; only when topic assignments present

            # Cached topic links for the linked-topic boost, read on the
            # worker right after the assignments. A failed read raises here,
            # skipping the boost as it always has.
            topic_links = topic_reads.links() if topic_reads is not None else None

            all_results = apply_topic_boost(
                all_results, _topic_assignments, topic_links=topic_links,
            )
        except Exception:  # noqa: BLE001 — best-effort topic boost; failure logged at debug, results returned unboosted
            _log.debug("topic_boost_failed", exc_info=True)

    # nexus-1qed: catalog-resolved display path attached as metadata
    # so formatters never need to import the catalog. Best-effort;
    # absent catalog or missing doc_ids leave _display_path unset and
    # formatters fall back to source_path / file_path.
    _attach_display_paths(all_results, catalog, prefetched=display_lookup)
    # nexus-fv2u4: the Ward labels were taken before the display keys existed.
    _relabel_clusters(all_results)

    return all_results


#: Floor of the boost window (nexus-cbg2s): rows normalised and ranked together.
_BOOST_WINDOW_FLOOR = 30


def boost_window_size(page_size: int) -> int:
    """Rows the client boosts are normalised over for a page of *page_size*:
    ``max(30, 3 * page_size)`` (nexus-cbg2s).

    The one definition both surfaces use (``nx search`` passes ``-n``, the
    MCP ``search`` tool passes ``limit``), so a page ranks the same whichever
    asks, and the one the file-diversity cap's ``window`` argument takes.
    """
    return max(_BOOST_WINDOW_FLOOR, 3 * max(1, page_size))


def engine_held_slots(results: list[SearchResult]) -> list[tuple[int, SearchResult]]:
    """``(slot, row)`` of each row the engine HELD back from a text-exporting reranker (RDR-243 Phase 3).

    The engine's RerankStage merges a held row back at the index it had in the input list; it carries
    ``sensitive: true`` and no ``rerank_score``. *results* is the list ``search_cross_corpus`` returned, in the
    engine's order, so a row's index here is its slot. Call it BEFORE ``apply_ranking_boosts`` re-sorts the list."""
    return [
        (i, r) for i, r in enumerate(results)
        if r.metadata.get("sensitive") is True and "rerank_score" not in r.metadata
    ]


def restore_held_slots(ordered: list[SearchResult], held: list[tuple[int, SearchResult]]) -> list[SearchResult]:
    """*ordered* (the scored-first order the consumers build) with each held row put back at its engine slot.

    A held row in *ordered* is taken out first (it sorts with the unscored rows), then each is inserted at its slot
    in ascending order, so "a sensitive top-1 stays top-1". A slot past the end appends. Returns a new list."""
    if not held:
        return list(ordered)
    held_ids = {id(r) for _slot, r in held}
    out = [r for r in ordered if id(r) not in held_ids]
    for slot, r in sorted(held, key=lambda sr: sr[0]):
        out.insert(min(slot, len(out)), r)
    return out


def benign_held_degrades(rerank_meta: dict[str, dict], results: list[SearchResult]) -> set[str]:
    """Collections whose reported rerank degrade is only the engine's "every rerankable row is sensitive" case.

    The engine makes no reranker call when every row with text is held back, and says so as a loud degrade. That
    is not a failure and must not turn the whole page into the calibrated ``partial_rerank`` order (RDR-210
    Technical Design 12) or a warning: a collection counts here when it has rows with text and every one of them is
    a held row (sensitive, no ``rerank_score``). A collection with any other contentful row is a real degrade."""
    benign: set[str] = set()
    for col, meta in rerank_meta.items():
        if not meta.get("degraded") or meta.get("rerank_budget_spent"):
            continue  # a refused rerank (nexus-nnhwh) is a real degrade, whatever the rows hold
        rows = [r for r in results if r.collection == col and (r.content or "").strip()]
        if rows and all(r.metadata.get("sensitive") is True and "rerank_score" not in r.metadata for r in rows):
            benign.add(col)
    return benign


def apply_ranking_boosts(
    results: list[SearchResult],
    *,
    hybrid: bool = False,
    tuning: TuningConfig | None = None,
    catalog: Any | None = None,
    window: int | None = None,
    model_of: "Callable[[str], str | None] | None" = None,
) -> list[SearchResult]:
    """Apply the CLI's post-retrieval ranking boosts — hybrid scoring
    (RDR-frecency) then bibliographic quality boost (RDR-055 E2) — and
    return *results* re-sorted by ``hybrid_score`` descending.

    Single implementation, two callers: ``nx search`` (``search_cmd.py``)
    and the MCP ``search``/``query`` tools (``mcp/core.py``) both call this
    function on the raw list returned by :func:`search_cross_corpus`, so a
    result set scores and ranks identically regardless of which surface
    retrieved it. Before this function existed, ``apply_hybrid_scoring``
    and ``apply_quality_boost`` were called only from ``search_cmd.py`` —
    the MCP paths sorted on raw vector ``distance`` and never saw
    ``frecency_score`` or bibliographic-quality weighting at all.

    Order matters and mirrors the CLI exactly: hybrid scoring runs first
    (it computes and sorts by ``hybrid_score``); quality boost runs second
    and adjusts ``hybrid_score`` additively without re-sorting — a
    borderline result can end up slightly out of strict score order after
    the boost, same as the CLI has always produced.

    *tuning* supplies the per-repo ``.nexus.yml`` ``[tuning]`` weights
    (``vector_weight`` / ``frecency_weight``); pass ``get_tuning_config()``'s
    result, or omit for :class:`~nexus.config.TuningConfig`'s built-in
    defaults. ``tuning.file_size_threshold`` and *catalog* are still
    accepted on this call and forwarded to ``apply_hybrid_scoring``, but
    scoring no longer reads either (nexus-0bmhd, 2026-09-01: RDR-006's
    code__ file-size penalty and its catalog ``documents.chunk_count``
    lookup, nexus-dxly, are removed from scoring entirely — see
    ``apply_hybrid_scoring``'s docstring). Domination control now lives at
    the render layer: see :func:`apply_file_diversity_cap` below.

    *window* (nexus-cbg2s; pass :func:`boost_window_size`) makes the result
    independent of how deep the pool is. The hybrid score min-max normalises
    distance and frecency over the pool, so with ``window=None`` (the
    historical behaviour, kept for callers that consume the whole pool) a
    deeper fetch moved every score and could swap near ties on a page whose
    nearest rows had not changed. With a window, the *window* nearest rows (by
    raw distance on the calibrated scale, ties broken by collection then id:
    :func:`nexus.scoring.order_by_calibrated_distance`) are normalised, scored
    and sorted among themselves, exactly as a pool of that size would be; the
    remaining rows follow in that same distance order, scored on the WINDOW's
    scale (clamped into [0, 1]) so their ``hybrid_score`` is comparable but
    never moves a window row. Any pool that holds each collection's nearest
    *window* rows therefore yields the same first *window* rows and scores,
    and a deeper pool only extends the tail. A pool of *window* rows or fewer
    is the whole window: the same scores as ``window=None``.

    *model_of* (nexus-ml9vu) is the row-preferred ``name -> embedding model``
    function the retrieval already built (:func:`search_cross_corpus`'s
    ``model_of_out``), so each collection's calibration factor follows its
    catalog row's model, as grouping and the thresholds do, rather than the
    model its NAME implies. Omitted, the factors come from the name alone.

    Does NOT apply, by design, to result rows that never carry the
    metadata these boosts read:

    - Catalog-routed combined-query results (the MCP ``search_metadata_scoped``,
      ``search_graph_hop``, ``search_topic_scoped`` tools, and ``query()``'s
      catalog-param path via ``author``/``content_type``/``follow_links``/
      ``subtree``) come from the engine's SQL combined-query functions and
      carry only ``(id, content, distance, collection, chash)`` — no
      ``frecency_score`` or ``bib_citation_count``. Callers on that path do
      not call this function; there is nothing for it to boost.
    - ``structured=True`` outputs report each result's raw vector
      ``distance`` unchanged (downstream plan-runner consumers depend on
      that field being the real cosine distance) — this function only
      changes result ORDER, never the reported distance value.
    """
    if not results:
        return results
    from nexus.scoring import (  # noqa: PLC0415 — deferred to avoid a module-load-time scoring<->search_engine cycle
        apply_hybrid_scoring,
        apply_quality_boost,
        order_by_calibrated_distance,
    )

    _tuning = tuning or TuningConfig()
    scoring_kwargs: dict[str, Any] = {
        "hybrid": hybrid,
        "vector_weight": _tuning.vector_weight,
        "frecency_weight": _tuning.frecency_weight,
        "file_size_threshold": _tuning.file_size_threshold,
        "catalog": catalog,
        "model_of": model_of,
    }
    if window is None:
        return apply_quality_boost(apply_hybrid_scoring(results, **scoring_kwargs))

    # Calibrated raw distance, deliberately (see order_by_calibrated_distance):
    # the one key a deeper fetch cannot change for a row it shares with a
    # shallower one, and the order today's page is cut in when the boosts do
    # not reorder it. The collection/id tiebreak makes the cut, and every score
    # tie below, a function of the rows and not of the order they arrived in.
    by_distance = order_by_calibrated_distance(results, model_of=model_of)
    head, tail = by_distance[:window], by_distance[window:]
    head = apply_quality_boost(apply_hybrid_scoring(head, **scoring_kwargs))
    if tail:
        # Scored in place on the window's scale; the list order stays raw
        # distance (apply_hybrid_scoring's own sort is not wanted here: a
        # deeper pool would let a later row's frecency reorder the tail).
        apply_quality_boost(apply_hybrid_scoring(tail, window=head, **scoring_kwargs))
    return head + tail


# ── File diversity cap (render layer) — nexus-0bmhd, 2026-09-01 ────────────
#
# RDR-006 (2026-02-28) put file-size domination control INSIDE scoring: a
# relevance-blind multiplicative penalty on every code__ result's
# hybrid_score. That was the only lever available at the time — no
# server-side reranker, no cross-model distance calibration, no render/
# assembly layer downstream of scoring that could hold a cap, and nx_answer
# (whose plan runner feeds retrieval results into a machine reduction that
# wants precision, not a human-skimmable top-10) did not exist yet. It was a
# sound decision for its moment, not a mistake — it aged out of those
# assumptions. The penalty multiplied score by chunk-count alone, with zero
# regard for match quality: nexus-vlzz0 measured an exact-match chunk in a
# 145-chunk file scored ×0.207 purely for living in a large file, losing to
# unrelated 8-chunk files, and the same blindness broke the RDR-200 Phase 1
# gate's plan-based retrieval arms.
#
# The fix moves domination control here — display/render assembly — instead
# of scoring, and makes it a REORDERING, never a rescaling: hybrid_score is
# untouched, so a machine consumer that wants the true ranked order
# (``structured=True`` in ``mcp/core.py``, which nx_answer's plan runner
# auto-injects for every retrieval step) sees it uncapped, while a human-
# facing render (``nx search``'s CLI text/JSON output, unconditionally; MCP
# ``search()`` text mode) sees at most *max_per_file* chunks from any one
# file before the rest of that file's chunks are pushed (not dropped) to
# the tail, making room for other files on the same page.

_DEFAULT_MAX_CHUNKS_PER_FILE = 2


def apply_file_diversity_cap(
    results: list[SearchResult],
    *,
    max_per_file: int = _DEFAULT_MAX_CHUNKS_PER_FILE,
    window: int | None = None,
) -> list[SearchResult]:
    """Reorder *results* so at most *max_per_file* chunks from the same
    file appear before chunks from other files — a non-destructive stable
    partition, not a filter: every input result is still present in the
    output, just reordered. Nothing is dropped and no score is touched.

    File identity resolves per result via ``metadata.doc_id`` -> ``r.id``
    (``doc_id`` is the catalog tumbler, stable across a prune/re-index) — a
    result with no doc_id falls back to its own unique ``id``, so results
    with no shared file identity never cap against each other. The row's
    ``source_path`` is the last writer's file, shared with other documents,
    the legacy ``file_path`` key is left by no writer, and ``_display_path``
    is attached only to a hit that already has a doc_id; none is an identity
    (nexus-6pfgb.49, nexus-6pfgb.56).

    Walks *results* in their existing (already-scored) order; the first
    *max_per_file* occurrences of each file key are kept in place, every
    occurrence after that is moved to the tail, preserving each group's
    own relative order. Callers that then slice to a page size (``[:n]``)
    must apply this AFTER any prior sort/rerank step and BEFORE that
    slice — capping before a re-sort would be undone by it, and capping
    after the slice is too late (the domination already consumed the
    slots).

    *window* (nexus-cbg2s) caps ``results[:window]`` and ``results[window:]``
    separately and joins them. Pass the boost window
    (:func:`boost_window_size`) when *results* came from
    :func:`apply_ranking_boosts` with that window: the cap then never pulls
    a row from beyond the window ahead of an overflow row inside it, which
    is what keeps a page independent of pool depth.

    A no-op (returns *results* unchanged, not a copy) for an empty list
    or ``max_per_file <= 0``. Otherwise always returns a NEW list; the
    input list and its elements are never mutated.
    """
    if not results or max_per_file <= 0:
        return results
    if window is not None and 0 < window < len(results):
        return (
            apply_file_diversity_cap(results[:window], max_per_file=max_per_file)
            + apply_file_diversity_cap(results[window:], max_per_file=max_per_file)
        )
    kept: list[SearchResult] = []
    overflow: list[SearchResult] = []
    counts: dict[str, int] = {}
    for r in results:
        key = r.metadata.get("doc_id") or r.id
        seen = counts.get(key, 0)
        (kept if seen < max_per_file else overflow).append(r)
        counts[key] = seen + 1
    return kept + overflow


#: nexus-5ezgn: the enrichment pool keeps this many candidates per
#: requested row (floored at MAX_QUERY_RESULTS), so a caller's page is never
#: larger than the pool it is cut from.
_ENRICHMENT_POOL_HEADROOM: int = 4


def _cap_enrichment_pool(
    results: list[SearchResult],
    lexical_ids: set[str],
    cap: int | None = None,
    *,
    model_of: "Callable[[str], str | None] | None" = None,
    degraded_collections: Collection[str] = frozenset(),
) -> list[SearchResult]:
    """Keep at most *cap* non-lexical rows of *results*, best first.

    ``cap`` defaults to ``QUOTAS.MAX_QUERY_RESULTS``; search_cross_corpus
    passes ``max(MAX_QUERY_RESULTS, n_results * _ENRICHMENT_POOL_HEADROOM)``.
    "Best" is the order a caller ranks by: rows carrying a server
    ``rerank_score`` by that score, ahead of unscored rows, which go by
    vector distance on the calibrated scale (GH #1667 follow-up C): raw
    distance times the per-model factor :func:`nexus.scoring.order_by_calibrated_distance`
    uses, resolved with *model_of*, the row-preferred resolver the search
    built. A raw-distance cut over a pool spanning voyage-code-3 and
    voyage-context-3 kept only code, whose distances run tighter, and dropped
    the prose rows the calibrated ordering after it would have ranked first.
    One exception: when some embedding family has no scored row while another has (a degraded
    rerank over a mixed pool), every row is ranked by calibrated distance and the scores are ignored,
    so the scored family cannot fill the cut and drop the other. So does a pool holding a non-lexical
    row of a collection in *degraded_collections* (the collections whose rerank reported a degrade,
    benign all-sensitive ones left out, as core's ``partial_rerank`` reads them): one collection can
    degrade inside a family that was otherwise scored. Unscored rows past local mode's
    ``rerank_max_candidates`` are not a degrade and keep score-first.
    A lexical row is always kept: it is threshold-exempt because its vector distance is usually the worst in the window, so a
    distance cut would drop exactly what that leg exists to find. Kept rows
    stay in their input order, so every step after this sees the same
    sequence it did before, minus the dropped rows.

    The trade-off, stated: the client-side boosts (link, topic, and the
    caller's hybrid/frecency/quality scoring) run after this cut, so none of
    them can promote a row from beyond it. With the default headroom a row
    would have to climb from past rank ``4 * n`` (at least 300) into the
    top ``n`` on boosts alone. The cap only binds when the pool exceeds it,
    which a thresholded search rarely does (the 7.64.1 case pooled 7,805
    rows at threshold 2.0; the same query at the default threshold pooled
    70).
    """
    from nexus.db.limits import QUOTAS  # noqa: PLC0415 — branch-local search helper import
    from nexus.scoring import _resolve_calibration_factors  # noqa: PLC0415 — as above

    limit = QUOTAS.MAX_QUERY_RESULTS if cap is None else cap
    ranked = [i for i, r in enumerate(results) if r.id not in lexical_ids]
    if len(ranked) <= limit:
        return results
    factors = _resolve_calibration_factors(results, model_of=model_of)

    # A pool whose calibration-factor groups are not all scored, with at least one scored, is a
    # degraded rerank over several models: score-first would fill the cut with the scored family and
    # drop the other before calibration runs. Core's render keeps every row in calibrated order for
    # that case (partial_rerank), so the cut keys every row on calibrated distance, scores ignored.
    # Single-model pools (local mode's partial scoring past rerank_max_candidates) and fully scored
    # ones are one group or all-scored, and keep score-first.
    scored_by_group: dict[float, bool] = {}
    for i in ranked:
        group = factors.get(results[i].collection, 1.0)
        scored_by_group[group] = scored_by_group.get(group, False) or (
            results[i].metadata.get("rerank_score") is not None
        )
    calibrated_only = (any(scored_by_group.values()) and not all(scored_by_group.values())) or any(
        results[i].collection in degraded_collections for i in ranked
    )

    def _key(i: int) -> tuple[int, float]:
        calibrated = results[i].distance * factors.get(results[i].collection, 1.0)
        score = results[i].metadata.get("rerank_score")
        if score is not None and not calibrated_only:
            return (0, -float(score))
        return (1, calibrated)

    keep = set(sorted(ranked, key=_key)[:limit])
    _log.debug(
        "search_enrichment_pool_capped",
        pool=len(results),
        kept=len(keep),
        lexical=len(results) - len(ranked),
    )
    return [r for i, r in enumerate(results) if i in keep or r.id in lexical_ids]


def _embeddings_for_results(
    results: list[SearchResult],
    t3: Any,
    prefetched: "dict[tuple[str, str], bytes]",
) -> "tuple[np.ndarray | None, set[int]]":
    """The embedding matrix for *results*: vectors the search response already carried
    (*prefetched*, ``(collection, id)`` to little-endian float32 bytes, nexus-92q1p),
    and :func:`_fetch_embeddings_for_results` for the rows it did not.

    Same contract as :func:`_fetch_embeddings_for_results`: ``(matrix, failed_indices)``
    with zero rows at the failed indices, ``(None, failed)`` when nothing could be
    assembled, and one matrix dimension (a row of another width is marked failed, as a
    collection of another width is there). With nothing prefetched this IS that
    function, so an engine that does not return vectors behaves exactly as before. With
    every row prefetched it makes no ``get_embeddings`` call at all.
    """
    if not prefetched:
        return _fetch_embeddings_for_results(results, t3)
    import numpy as np  # noqa: PLC0415 — deferred heavy dep; only when embeddings are assembled

    rows: dict[int, "np.ndarray"] = {}
    missing: list[int] = []
    for i, r in enumerate(results):
        raw = prefetched.get((r.collection, r.id))
        if raw is None:
            missing.append(i)
        else:
            rows[i] = np.frombuffer(raw, dtype="<f4")
    failed_indices: set[int] = set()
    if missing:
        sub_matrix, sub_failed = _fetch_embeddings_for_results([results[i] for i in missing], t3)
        for local, i in enumerate(missing):
            if sub_matrix is None or local in sub_failed:
                failed_indices.add(i)
            else:
                rows[i] = sub_matrix[local]
    if not rows:
        return None, failed_indices
    # One matrix, one width: the first row (in result order) fixes it, as the first
    # successful collection does in the fetch path.
    emb_dim = len(rows[min(rows)])
    embeddings = np.zeros((len(results), emb_dim), dtype=np.float32)
    mismatched: set[str] = set()
    for i, vec in rows.items():
        if len(vec) != emb_dim:
            failed_indices.add(i)
            mismatched.add(results[i].collection)
            continue
        embeddings[i] = vec
    for col in sorted(mismatched):
        _log.warning(
            "embedding_dim_mismatch_across_collections",
            collection=col,
            matrix_dim=emb_dim,
        )
    return embeddings, failed_indices


def _fetch_embeddings_for_results(
    results: list[SearchResult],
    t3: Any,
) -> "tuple[np.ndarray | None, set[int]]":
    """Fetch embeddings for all results in one pass, grouped by collection.

    Returns ``(embeddings, failed_indices)`` where:
    - ``embeddings`` is a float32 ndarray of shape ``(len(results), emb_dim)``
      with zero rows for any position in ``failed_indices``
    - ``failed_indices`` is the set of result indices whose collection fetch
      failed or had a shape mismatch

    When ALL collections fail, returns ``(None, all_indices)``.
    Callers must skip ``failed_indices`` when processing — feature logic
    (contradiction check, clustering) continues for successfully-fetched
    collections rather than being suppressed entirely (R3-1 fix).
    """
    import numpy as np  # noqa: PLC0415 — deferred heavy dep; only when embeddings actually fetched

    col_groups: dict[str, list[int]] = {}
    for idx, r in enumerate(results):
        col_groups.setdefault(r.collection, []).append(idx)

    embeddings: "np.ndarray | None" = None
    failed_indices: set[int] = set()

    # First pass: determine emb_dim from a successful fetch so we can
    # allocate the output array. Collect per-collection results as we go.
    #
    # nexus-5ezgn / nexus-w032x: one round trip per collection, and a wide
    # corpus with a loose threshold puts results in ~80 collections. Run
    # serially that was 104 s of a 146 s search (80 x 1.3 s, measured on the
    # cloud) and the whole of nx_answer's 310 s first step. Fetch in parallel
    # under the same <=8-worker bound the search fan-out uses; the merge
    # below walks col_groups in insertion order, so the result does not
    # depend on completion order.
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415 — branch-local; only when embeddings are fetched

    def _fetch(item: tuple[str, list[int]]) -> "np.ndarray | Exception":
        col, indices = item
        try:
            call_deadline.check("search_cross_corpus:embedding_fetch")
            return t3.get_embeddings(col, [results[i].id for i in indices])
        except Exception as exc:  # noqa: BLE001 — per-collection isolation; reported by the merge loop below
            return exc

    import contextvars  # noqa: PLC0415 — branch-local; only when embeddings are fetched

    items = list(col_groups.items())
    workers = min(8, len(items))
    if workers <= 1:
        fetched = [_fetch(it) for it in items]
    else:
        # Each worker runs in a copy of this context so call_deadline
        # reaches it (a pool thread starts with an empty context).
        ctx = contextvars.copy_context()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            fetched = list(pool.map(lambda it: ctx.copy().run(_fetch, it), items))
    for f in fetched:
        if isinstance(f, call_deadline.DeadlineExceeded):
            raise f

    col_fetched: dict[str, "np.ndarray"] = {}
    emb_dim: int | None = None
    for (col, indices), col_emb in zip(items, fetched):
        if isinstance(col_emb, Exception):
            _log.warning(
                "embedding_fetch_failed",
                collection=col,
                requested=len(indices),
                exc_info=col_emb,
            )
            failed_indices.update(indices)
            continue
        if col_emb.shape[0] != len(indices):
            _log.warning(
                "embedding_fetch_shape_mismatch",
                collection=col,
                requested=len(indices),
                got=col_emb.shape[0],
            )
            failed_indices.update(indices)
            continue
        col_fetched[col] = col_emb
        if emb_dim is None:
            emb_dim = col_emb.shape[1]

    # If nothing fetched, nothing to assemble
    if emb_dim is None:
        return None, failed_indices

    # nexus-pebfx.7 live-verify catch: cross-corpus results can mix embedding
    # dims (e.g. 1024-dim voyage collections + a 384-dim minilm collection).
    # One matrix can only hold one dim — and cross-dim cosine/Euclidean is
    # meaningless anyway — so collections whose dim differs from the first
    # successful fetch are marked failed (their results lose the
    # contradiction/clustering features, same semantics as a fetch failure).
    # Latent before this bead: the fetch always failed in service mode, so
    # the mixed-dim assembly was unreachable.
    embeddings = np.zeros((len(results), emb_dim), dtype=np.float32)
    for col, col_emb in col_fetched.items():
        indices = col_groups[col]
        if col_emb.shape[1] != emb_dim:
            _log.warning(
                "embedding_dim_mismatch_across_collections",
                collection=col,
                dim=col_emb.shape[1],
                matrix_dim=emb_dim,
            )
            failed_indices.update(indices)
            continue
        for local_idx, global_idx in enumerate(indices):
            embeddings[global_idx] = col_emb[local_idx]

    return embeddings, failed_indices


#: Search review I-8: cap the O(n²) pairwise contradiction check per collection. At 30
#: rows the pair count is 435; above that the pairwise signal is rarely informative and the
#: cost grows quadratically. The check now runs on one rendered page, so this bounds a
#: collection's share of THAT page: a collection with more than 30 candidate rows on the
#: page is neither fetched for nor checked (a page is at most 300 rows).
_CONTRADICTION_MAX_PER_COLLECTION: int = 30


def _row_agents(r: SearchResult) -> set[str]:
    """The ``source_agent`` values a hit is attributed to, for the contradiction flag.

    A chunk row is content-addressed, so a chunk two notes share is ONE row whose
    ``source_agent`` is the last writer's. The agent of each OWNER is its catalog entry's
    ``meta["source_agent"]`` (RDR-236, nexus-6pfgb.5), which :func:`_attach_display_paths`
    stamps from the page's owner lookup as :data:`OWNER_AGENTS_KEY`; a shared chunk can
    therefore carry several. A legacy owner (no ``source_agent`` in its meta) is not
    attributed the row's value when the chunk has other owners, since the row is another
    writer's then. The row stands in only when the chunk has at most one owner (or none is
    known: no catalog, a chunk the manifest does not name), where the last writer IS the owner.
    """
    if agents := r.metadata.get(OWNER_AGENTS_KEY):
        return set(agents)
    if len(r.metadata.get("_owner_doc_ids") or ()) > 1:
        return set()
    row = r.metadata.get("source_agent")
    return {row} if row else set()


def _contradiction_candidates(page: list[SearchResult]) -> list[int]:
    """Indices (ascending) of the rows of one rendered *page* that could be flagged.

    Search latency (nexus-92q1p follow-up, Sam 2026-10-08, measured at 7.9 s for a
    limit-10 default-corpus search with up to 300 pooled vectors per call): RDR-057
    Phase 3a designed the contradiction check over the RETURNED results ("~2 ms for
    N=10"), and the flag renders only on displayed rows.

    :func:`_flag_contradictions` flags a pair only when both rows share a collection and
    each carries a non-empty agent set (:func:`_row_agents`) with a differing member and the
    two sets are not equal. A row is therefore a candidate only if it has an agent and its
    collection also holds, on the page, a second row whose agent set differs from some
    other row's. The indexer stamps every code/docs/rdr chunk with one agent
    (``nexus-indexer``; ``recovery_bundle`` stamps ``recovery-import``), so those
    collections yield none unless an import put a second agent in the same collection;
    a knowledge collection holding notes from two or more agents does. A collection with
    more candidates than :data:`_CONTRADICTION_MAX_PER_COLLECTION` is skipped by the check
    and so is not fetched for.
    """
    by_col: dict[str, list[int]] = {}
    agents = [_row_agents(r) for r in page]
    for i, r in enumerate(page):
        if agents[i]:
            by_col.setdefault(r.collection, []).append(i)
    out: list[int] = []
    for idxs in by_col.values():
        # Two rows with the SAME agent set (both held by the notes of agents X and Y) have no pair
        # of notes that disagree across them (nexus-6pfgb.48), so a candidate needs a second set.
        if len(idxs) < 2 or len({frozenset(agents[i]) for i in idxs}) < 2:
            continue
        if len(idxs) > _CONTRADICTION_MAX_PER_COLLECTION:
            continue
        out.extend(idxs)
    return sorted(out)


def flag_displayed_contradictions(page: list[SearchResult], t3: Any) -> list[SearchResult]:
    """:func:`_flag_contradictions` over the rows of one rendered *page*, candidates only.

    *page* is the rows a search is about to display, in display order, after the
    caller's ranking boosts, file-diversity cap and offset/limit slice (the MCP
    ``search`` text render is the one reader of the flag). Returns a list of the same
    length and order; a flagged row is a copy, so a cached row is never mutated. Vectors
    come from :func:`_fetch_embeddings_for_results`, one ``get-embeddings`` call per
    collection that holds a candidate (in parallel), and none when there is no candidate.

    A collection whose fetch fails (or comes back the wrong shape) leaves its rows
    unflagged and the other collections' flags intact; any other failure leaves the page
    unflagged. Neither fails the search, so the check stays an annotation, never a gate.
    """
    cands = _contradiction_candidates(page)
    if not cands:
        return list(page)
    sub = [page[i] for i in cands]
    try:
        sub_emb, sub_failed = _fetch_embeddings_for_results(sub, t3)
        if sub_emb is None:
            return list(page)
        flagged = _flag_contradictions(sub, sub_emb, sub_failed)
    except Exception:  # noqa: BLE001 — the flag is an annotation; any failure leaves the page unflagged, logged at debug
        _log.debug("contradiction_check_failed", exc_info=True)
        return list(page)
    out = list(page)
    for k, i in enumerate(cands):
        out[i] = flagged[k]
    return out


def _flag_contradictions(
    results: list[SearchResult],
    embeddings: "np.ndarray",
    failed_indices: set[int] | None = None,
) -> list[SearchResult]:
    """Flag results where same-collection pairs have different source_agent and close distance.

    Two results from the same collection, with different non-empty source_agent
    provenance (any agent of one differing from any agent of the other, per
    :func:`_row_agents`: each owner's own, not the shared row's last writer) and
    cosine distance < 0.3, get ``_contradiction_flag=True`` in
    their metadata. Purely retrieval-time, no LLM calls.

    Takes pre-fetched embeddings (see _fetch_embeddings_for_results) to avoid
    duplicate ChromaDB round-trips when clustering also runs.

    ``failed_indices`` are excluded from the check — their embeddings are
    zero-filled placeholders from the shared fetch helper and must not be
    compared against valid rows.
    """
    import numpy as np  # noqa: PLC0415 — deferred heavy dep; branch-local to feature processing

    failed_indices = failed_indices or set()
    col_groups: dict[str, list[int]] = {}
    for idx, r in enumerate(results):
        if idx in failed_indices:
            continue
        col_groups.setdefault(r.collection, []).append(idx)

    norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
    normed = embeddings / np.maximum(norms, 1e-9)

    flagged: set[int] = set()
    pairs_checked = 0
    # Search review I-8: the per-collection cap (_CONTRADICTION_MAX_PER_COLLECTION)
    # keeps a single noisy collection (near-duplicate chunks, e.g. a knowledge__*
    # corpus with repeated boilerplate) from dominating search-engine latency.
    for col, indices in col_groups.items():
        if len(indices) < 2:
            continue
        if len(indices) > _CONTRADICTION_MAX_PER_COLLECTION:
            _log.debug(
                "contradiction_check_skipped_collection",
                collection=col,
                size=len(indices),
                cap=_CONTRADICTION_MAX_PER_COLLECTION,
            )
            continue
        for a, b in itertools.combinations(indices, 2):
            pairs_checked += 1
            dist = 1.0 - float(np.dot(normed[a], normed[b]))
            if dist >= 0.3:
                continue
            agents_a = _row_agents(results[a])
            agents_b = _row_agents(results[b])
            if agents_a != agents_b and any(x != y for x in agents_a for y in agents_b):
                flagged.add(a)
                flagged.add(b)

    _log.debug(
        "contradiction_check",
        collections=len(col_groups),
        results=len(results),
        pairs_checked=pairs_checked,
        flagged=len(flagged),
    )

    out: list[SearchResult] = []
    for idx, r in enumerate(results):
        if idx in flagged:
            meta = dict(r.metadata)
            meta["_contradiction_flag"] = True
            out.append(SearchResult(
                id=r.id, content=r.content or "", distance=r.distance,
                collection=r.collection, metadata=meta,
                hybrid_score=r.hybrid_score, topic_boost=r.topic_boost,
            ))
        else:
            out.append(r)
    return out


#: Private cluster membership stamped by :func:`_apply_clustering`, consumed (and removed) by
#: :func:`_relabel_clusters`.
_CLUSTER_INDEX_KEY = "_cluster_index"


def _relabel_clusters(results: list[SearchResult]) -> None:
    """Relabel each Ward cluster from its best member's catalog title (nexus-fv2u4).

    Clustering runs before :func:`_attach_display_paths`, the only writer of ``_display_title``
    and ``_display_path``, so the label it assigns is always the chunk id. This runs after the
    attach, taking the label from the lowest-distance member: its catalog title, else its
    catalog path, else its id. It also removes the membership stamp. In place; a no-op for a
    result set that was not clustered.
    """
    from nexus.search_clusterer import _cluster_label  # noqa: PLC0415 — branch-local; only when clustering applied

    from nexus.sensitive_output import hit_facts  # noqa: PLC0415 — branch-local; only when clustering applied

    # RDR-243 Phase 3 (nexus-rfvyy.1): the label is a catalog title, so a sensitive member (which the MCP output
    # withholds) must not name its cluster: the best member that is NOT sensitive does. A cluster whose members are
    # all sensitive keeps the best one's label; its header never prints under the default posture.
    best: dict[int, SearchResult] = {}
    best_clean: dict[int, SearchResult] = {}
    for r in results:
        idx = r.metadata.get(_CLUSTER_INDEX_KEY)
        if idx is None:
            continue
        if idx not in best or r.distance < best[idx].distance:
            best[idx] = r
        if not hit_facts(r.metadata)[0] and (idx not in best_clean or r.distance < best_clean[idx].distance):
            best_clean[idx] = r
    best = {idx: best_clean.get(idx, r) for idx, r in best.items()}
    labels = {
        idx: _cluster_label({"id": r.id, "metadata": r.metadata}) for idx, r in best.items()
    }
    for r in results:
        idx = r.metadata.pop(_CLUSTER_INDEX_KEY, None)
        if idx is not None:
            r.metadata["_cluster_label"] = labels[idx]


def _apply_clustering(
    results: list[SearchResult],
    embeddings: "np.ndarray",
    *,
    model_of: "Callable[[str], str | None] | None" = None,
) -> list[SearchResult]:
    """Cluster results using pre-fetched embeddings, returning flat list with labels.

    Takes pre-fetched embeddings (see _fetch_embeddings_for_results) to avoid
    a second embedding fetch.

    Clusters and the rows inside them are ordered by calibrated distance (GH #1667 follow-up C),
    with the factors :func:`nexus.scoring._resolve_calibration_factors` resolves from *model_of*,
    the row-preferred resolver the search built. Over one model every factor is 1.0.
    """
    from nexus.scoring import _resolve_calibration_factors  # noqa: PLC0415 — branch-local search helper import
    from nexus.search_clusterer import cluster_results  # noqa: PLC0415 — branch-local; only when clustering applied

    # Convert SearchResults to dicts for cluster_results API
    result_dicts = [
        {"id": r.id, "content": r.content, "distance": r.distance,
         "collection": r.collection, "metadata": dict(r.metadata),
         "hybrid_score": r.hybrid_score, "topic_boost": r.topic_boost}
        for r in results
    ]

    clusters = cluster_results(
        result_dicts, embeddings,
        calibration_factors=_resolve_calibration_factors(results, model_of=model_of),
    )

    # Flatten clusters back to SearchResult list, preserving cluster labels
    out: list[SearchResult] = []
    for index, cluster in enumerate(clusters):
        for rd in cluster:
            meta = rd.get("metadata", {})
            if "_cluster_label" in rd:
                meta["_cluster_label"] = rd["_cluster_label"]
            # Membership for :func:`_relabel_clusters`, which runs once the display keys exist.
            meta[_CLUSTER_INDEX_KEY] = index
            out.append(SearchResult(
                id=rd["id"],
                content=rd.get("content") or "",
                distance=rd["distance"],
                collection=rd["collection"],
                metadata=meta,
                hybrid_score=rd.get("hybrid_score", 0.0),
                topic_boost=rd.get("topic_boost", 0.0),
            ))
    return out


def _apply_topic_grouping(
    results: list[SearchResult],
    assignments: dict[str, int],
    taxonomy: Any,
    *,
    model_of: "Callable[[str], str | None] | None" = None,
) -> list[SearchResult]:
    """Group results by T2 topic assignment, sorted by topic then distance.

    Results with assignments get a ``_topic_label`` metadata key.
    Unassigned results are appended at the end.

    "Distance" is the calibrated one (GH #1667 follow-up C): raw distance times the per-model
    factor :func:`nexus.scoring.order_by_calibrated_distance` uses, resolved with *model_of*, the
    row-preferred resolver the search built. A raw sort over code and prose put voyage-code-3's
    tighter scale ahead of the prose rows the ranking after it puts first. Over one model every
    factor is 1.0 and the order is the raw one. The reported distances are not rescaled.
    """
    from nexus.scoring import _resolve_calibration_factors  # noqa: PLC0415 — branch-local search helper import

    factors = _resolve_calibration_factors(results, model_of=model_of)

    def _calibrated(r: SearchResult) -> float:
        return r.distance * factors.get(r.collection, 1.0)

    # Build topic_id → label map (scoped query, not full table scan)
    topic_ids = set(assignments.values())
    id_to_label = taxonomy.get_labels_for_ids(list(topic_ids))

    # Partition: assigned (grouped by topic) vs unassigned
    grouped: dict[int, list[SearchResult]] = {}
    unassigned: list[SearchResult] = []
    for r in results:
        tid = assignments.get(r.id)
        if tid is not None and tid in id_to_label:
            grouped.setdefault(tid, []).append(r)
        else:
            unassigned.append(r)

    # Sort groups by best (lowest) distance, within group by distance
    out: list[SearchResult] = []
    for tid, group in sorted(grouped.items(), key=lambda kv: min(_calibrated(r) for r in kv[1])):
        label = id_to_label[tid]
        for r in sorted(group, key=_calibrated):
            meta = dict(r.metadata)
            meta["_topic_label"] = label
            out.append(SearchResult(
                id=r.id, content=r.content or "", distance=r.distance,
                collection=r.collection, metadata=meta,
                hybrid_score=r.hybrid_score, topic_boost=r.topic_boost,
            ))

    # Unassigned at the end, sorted by calibrated distance
    for r in sorted(unassigned, key=_calibrated):
        out.append(r)

    return out
