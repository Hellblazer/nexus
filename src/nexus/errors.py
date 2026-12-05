# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Nexus exception hierarchy."""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Iterable


class NexusError(Exception):
    """Base exception for all Nexus errors."""


class T3ConnectionError(NexusError):
    """Failed to connect to or use the T3 ChromaDB cloud backend."""


class IndexingError(NexusError):
    """Error during document indexing pipeline."""


class ExtractionQualityError(NexusError):
    """Post-extraction text-quality gate failed (nexus-wi1uv).

    Raised by :func:`nexus.pdf_extractor._enforce_extraction_quality` when
    extracted PDF text trips the calibrated whitespace/token-length
    signals that flag the space-stripped-garbage failure mode (an extractor
    completing but producing unsearchable output, e.g.
    "istheasetofthe"). The documented recovery is to retry with a
    different extractor, or pass ``--allow-degraded-extraction`` to accept
    the degraded output deliberately.

    A per-record-raisable member of :data:`PER_RECORD_SURVIVABLE_
    EXCEPTIONS` below (round-2 review). ``__init__`` accepts *message* as
    a plain keyword so ``tests/test_commands_dt.py``'s registry-driven
    ``_MEMBER_KWARGS``-style construction (``member_cls(**kwargs)``) works
    without special-casing — the base ``Exception.__init__`` accepts only
    positional args, which that construction pattern cannot supply.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)


class CredentialsMissingError(NexusError):
    """A required API key or credential is absent."""


class UnextractableContentError(NexusError):
    """A source file was opened and read successfully by an extractor but
    produced ZERO usable text (nexus-deyd5) — e.g. an image-only PDF, a
    deliberately blank test fixture, or a PDF whose text layer is damaged
    (the "produced empty output" hard error nexus-aold added so this never
    regresses to silent zero-chunk indexing).

    nexus-hg2dw extends this to ``prose_indexer.index_prose_file``'s
    ``nx index repo`` path for a FILE THAT COULD NOT EVEN BE DECODED as
    UTF-8 text, not only one that decoded and then produced no chunks —
    the two are the same signal for the ``run_file_loop`` consumer below
    (a per-record-survivable, zero-durable-data-lost skip) and, more to
    the point, the same signal for the RUNFENCE fence: a document Pass 1
    registered as needing this run's work must never resolve to a
    silent, unfenced 0. Distinguished from a legitimate staleness skip
    (a plain ``return 0``, no exception) — see that function's docstring.

    Distinct from two neighboring types, deliberately:

    - :class:`ExtractionQualityError` — text IS present but reads as
      garbage (the nexus-wi1uv post-extraction quality gate). That gate's
      failures still fail the whole ``nx index repo`` run by an existing,
      separate, accepted CLI policy (``pdf_quality_gate_failed`` in
      ``commands/index.py``) — reusing that type here would silently
      inherit a non-zero exit this bead explicitly says must NOT happen.
    - :class:`UnchunkableContentError` — the file is zero-byte, binary or
      whitespace-only BEFORE any extractor even runs (a cheaper, earlier guard).

    This is the "extractor ran to completion; the content simply is not
    there" case. Two independent, deliberately separate consumers:

    - A per-record-raisable member of
      :data:`PER_RECORD_SURVIVABLE_EXCEPTIONS` below (the ``dt.py`` /
      ``commands/index.py`` per-record loops).
    - Caught EXPLICITLY BY NAME (not via that tuple) by
      ``nexus.indexer_utils.run_file_loop`` — unlike the quality gate, no
      data was ever durably written for a file that fails at extraction,
      so skipping it costs nothing and the loop continues to the next
      file instead of cancelling the rest of the run. See run_file_loop's
      own docstring for why it names this type directly rather than
      catching the whole tuple.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)


class CollectionNotFoundError(NexusError):
    """The requested vector collection does not exist.

    RDR-155 P4b (P0c, nexus-g37fr plan v3): the substrate-neutral successor
    to ``chromadb.errors.NotFoundError`` as the missing-collection contract
    between :class:`~nexus.db.http_vector_client.HttpVectorClient` (raiser)
    and the indexer/purge/reidentify/backfill catchers.
    """


def collection_not_found_errors() -> tuple[type[BaseException], ...]:
    """The exception types that mean "collection does not exist".

    P3 (2026-07-25): the transition window is CLOSED. This returned
    ``(CollectionNotFoundError, chromadb.errors.NotFoundError)`` while the
    chroma-backed test substrate could still raise the latter natively; the
    chroma member dropped out when the dependency left the tree, and the
    promise held — not one catcher needed an edit at removal time.

    The function survives deliberately rather than collapsing into a bare
    ``except CollectionNotFoundError``: it is the single place a second
    missing-collection type would be added if another substrate ever raises
    its own, and ~10 call sites already spell the catch this way.
    """
    return (CollectionNotFoundError,)


def vector_argument_errors() -> tuple[type[BaseException], ...]:
    """The exception types that mean "the vector store rejected the call".

    Sibling of :func:`collection_not_found_errors`. Chroma raised
    ``InvalidArgumentError``; the substrate-neutral stores raise
    ``ValueError`` (see ``InMemoryCollection._check_dimension``). The chroma
    member dropped out with the dependency at P3.

    Deliberately broad on the nexus side: the only caller
    (``T3Database.search``) classifies on ``"dimension" in str(exc)`` and
    re-raises everything else, so a wider catch cannot swallow an unrelated
    failure -- it can only route a dimension-mismatch skip correctly.
    """
    return (ValueError,)


class EmbeddingModelMismatch(NexusError):
    """Export embedding model is incompatible with the target collection's model.

    Importing an export produced with one embedding model into a collection
    that uses a different model would silently corrupt search quality
    (cross-model cosine similarity ≈ 0.05, i.e. random noise).
    """


class FormatVersionError(NexusError):
    """Export file format version is newer than this version of Nexus supports.

    Upgrade Nexus to import this file.
    """


class EmbeddingDimensionMismatch(NexusError):
    """The export's declared embedding model doesn't match the actual
    vector dimensionality found in the file (GH #1370 D2).

    Pre-migration ``.nxexp`` exports can carry a WRONG ``embedding_model``
    header label: legacy two-segment collection names route through
    ``voyage_model_for_collection``'s prefix-based guess, which silently
    mislabels local-mode (bge/minilm) exports as Voyage models. This
    check catches the resulting dimension contradiction before it
    reaches the vector store, instead of failing with an opaque
    downstream error.

    Attributes:
        declared_model: The model name that was checked (the export
            header's value, or the ``--assume-model`` override).
        declared_dims: Expected dimensionality for ``declared_model``.
        actual_dims: Dimensionality actually found in the export's vectors.
        collection: Target collection name.
        assumed: True if ``declared_model`` came from ``--assume-model``.
    """

    def __init__(
        self,
        *,
        declared_model: str,
        declared_dims: int,
        actual_dims: int,
        collection: str,
        assumed: bool = False,
    ) -> None:
        self.declared_model = declared_model
        self.declared_dims = declared_dims
        self.actual_dims = actual_dims
        self.collection = collection
        self.assumed = assumed
        if assumed:
            label = f"assumed model {declared_model!r}"
            hint = "the --assume-model override is wrong -- pick a different model"
        else:
            label = f"header claims {declared_model!r}"
            hint = (
                "the header label is wrong (a known defect of pre-migration "
                "exports, GH #1370); re-run with --assume-model <model>"
            )
        super().__init__(
            f"{label} ({declared_dims}-dim) but vectors are {actual_dims}-dim "
            f"for collection {collection!r} -- {hint}."
        )


#: The engine's own wording for ``EmbeddingModelUnavailableException``
#: (``EmbedderRouter.resolveEmbedderStrict`` / ``resolveEmbedderByModel``,
#: service/src/main/java/dev/nexus/service/vectors/EmbedderRouter.java,
#: HTTP 422) — "this install's profile names a model this mode cannot
#: serve — collection 'X' resolves to model 'Y', which embedding mode Z
#: has no embedder for. ...". Matched verbatim rather than re-derived from
#: an HTTP status code alone: 422 is also returned for
#: ``IllegalStateException`` and ``VoyageTooManyTokensException``, neither
#: of which is an embedding-profile mismatch (see ``VectorHandler``'s
#: exception ladder). Deliberately does NOT match the SIBLING dimension
#: check in ``PgVectorRepository#embedQuery`` ("query embedder produced a
#: N-dim vector but the collection dispatches to embedding_D") — nexus-vply6
#: fix round 2 (Sam's scope ruling) keeps that class's own graceful,
#: fraction-scaled per-collection degrade for a PARTIAL hit and routes it
#: through this SAME error class only when it consumes EVERY targeted
#: collection — see :func:`nexus.search_engine.search_cross_corpus`.
_MODEL_UNAVAILABLE_MARKER = "this install's profile names a model this mode cannot serve"


def is_embedding_profile_mismatch_error_text(text: str) -> bool:
    """True when *text* (an error message, already-stringified) is the
    engine's ``EmbeddingModelUnavailableException`` — this install's
    CURRENT query-side embedding mode has no embedder at all for the
    collection's registered model (nexus-vply6: the systemic "GUI
    subprocess resolved bge-768 against voyage-1024 collections" class).
    See :data:`_MODEL_UNAVAILABLE_MARKER`.
    """
    return _MODEL_UNAVAILABLE_MARKER in text.lower()


def classify_vector_service_error(
    exc: Exception, *, collections: Iterable[str], t3: Any = None,
) -> Exception:
    """Return :class:`SearchEmbeddingProfileMismatchError` when *exc*'s
    text is the engine's model-unavailable marker, else return *exc*
    unchanged — for a caller to ``raise classify_vector_service_error(exc,
    collections=cols, t3=t3) from exc``.

    Shared choke point for every read path that does NOT go through
    :func:`nexus.search_engine.search_cross_corpus` (which builds its own
    multi-collection ``mismatches`` dict across a whole batch): the
    ``_grouped_combined_query`` fan-out (``search_metadata_scoped``,
    ``search_graph_hop``, ``search_aspect_scoped``, ``query()``'s
    catalog-param branch) and ``search_topic_scoped``'s own per-collection
    loop, in :mod:`nexus.mcp.core` — nexus-vply6 fix round 2, point 3:
    "every read path names it identically". *collections* is whatever
    scope the failed call targeted (a model-group or a single collection);
    *t3* is best-effort for the ``serving_mode`` diagnostic only.
    """
    text = str(exc)
    if not is_embedding_profile_mismatch_error_text(text):
        return exc
    serving_mode = None
    embedding_mode_fn = getattr(t3, "embedding_mode", None)
    if callable(embedding_mode_fn):
        try:
            serving_mode = embedding_mode_fn()
        except Exception:  # noqa: BLE001 — best-effort diagnostic only; must not mask the real error
            serving_mode = None
    return SearchEmbeddingProfileMismatchError(
        serving_mode=serving_mode,
        mismatches={", ".join(collections): text},
        collections=collections,
    )


#: The fixed opening of every :class:`SearchEmbeddingProfileMismatchError`
#: message — a stable signature for a CONSUMER that only has the
#: already-stringified text (e.g. the plan runner, which sees an MCP
#: tool's ``"Error: ..."`` return string, not the raised exception object;
#: ``_mcp_tool_error`` renders ``f"Error: {e}"`` with no other transform
#: for this class, since none of its special-cased markers — session-
#: unauthorized, connection-refused — apply). nexus-vply6 fix round 2,
#: point 1 (the plan-runner SHIP-BLOCKER): matching on this lets
#: :mod:`nexus.plans.runner` recognize the failure class from the bare
#: string a retrieval tool returned and refuse the plan loudly instead of
#: synthesizing an empty structured result.
SEARCH_EMBEDDING_PROFILE_MISMATCH_SIGNATURE = (
    "this install's current query-side embedding mode ("
)


def is_search_embedding_profile_mismatch_text(text: str) -> bool:
    """True when *text* is (or carries, e.g. behind an ``"Error: "``
    prefix) a rendered :class:`SearchEmbeddingProfileMismatchError`
    message. See :data:`SEARCH_EMBEDDING_PROFILE_MISMATCH_SIGNATURE`.
    """
    return SEARCH_EMBEDDING_PROFILE_MISMATCH_SIGNATURE in text


_VOYAGE_KEY_REMEDY = (
    "  - Voyage collection(s): the already-running service has not picked up the "
    "credential: the engine reads NX_VOYAGE_API_KEY only at process spawn. Set "
    "NX_VOYAGE_API_KEY in the SERVICE's own environment (or persist it with "
    "`nx config set voyage_api_key --stdin`), then restart it — `nx daemon service "
    "stop`, then `nx daemon service start`. If a managed/cloud service was intended, "
    "this process resolved LOCAL mode: `nx config set service_url <url>` and "
    "`nx config set service_token <token>`, then relaunch the client."
)
_BGE_FILES_REMEDY = (
    "  - bge collection(s): the engine has no bge model files to serve them. Run "
    "`nx init` to provision the local models, then restart the service — "
    "`nx daemon service stop`, then `nx daemon service start`. If this client is pointed at "
    "a managed or Voyage-only engine, bge collections need a local engine."
)


def _mismatch_families(names: "Sequence[str]") -> "set[str] | None":
    """The embedder families (``bge``, ``voyage``) the refused collections need, from
    each name's own model segment; ``None`` when any collection does not classify.

    Reads each collection's catalog row through :func:`nexus.corpus.collection_model`
    (the funnel helper; RDR-204 moved collection identity to the row). Best effort:
    a collection without a row, or a failed read, leaves the message on its generic
    two-cause text rather than masking the real error.
    """
    from nexus.collection_shape import MODEL_DIMS  # noqa: PLC0415 — circular-dep avoidance (collection_shape)
    from nexus.corpus import collection_model  # noqa: PLC0415 — circular-dep avoidance (corpus)

    families: set[str] = set()
    for name in names:
        try:
            model = collection_model(name) if name else None
        except Exception:  # noqa: BLE001 — best-effort classification; the generic text is the fallback
            return None
        if not model:
            return None
        # The model's dimension is the family: 768 is bge, 1024 is Voyage. A model the
        # shape table does not know does not classify.
        dim = MODEL_DIMS.get(model)
        if dim == 768:
            families.add("bge")
        elif dim == 1024:
            families.add("voyage")
        else:
            return None
    return families or None


class SearchEmbeddingProfileMismatchError(NexusError):
    """A search/query request could not be served because this install's
    CURRENT query-side embedding mode cannot produce a vector compatible
    with one or more of the targeted collections (nexus-vply6, Sam's
    decision 2026-09-24 — "every platform", not just Windows).

    Sibling of :class:`nexus.corpus.EmbeddingProfileMismatchError` — that
    class is the WRITE-side registration-seam check, and its own
    docstring explicitly forbids it firing from a read path (search /
    store list / store get / store delete must stay readable against
    whatever model wrote the data, credential or not). This is the read
    path's own named error instead, never raised anywhere near a write.

    Canonical repro (``docs/desktop-deployment.md``): a GUI-launched
    subprocess inherits no shell environment, so it resolves a local
    bge-768 embedder against ``voyage-*``-registered collections. The
    engine already refuses this loudly per collection — 422
    ``EmbeddingModelUnavailableException`` ("this install's profile names
    a model this mode cannot serve") — but that refusal used to be
    swallowed at :func:`nexus.search_engine.search_cross_corpus`'s
    per-collection isolation seam (the nexus-9tsdf/nexus-d9xt2 "isolate
    one bad collection, keep searching the rest" design) whenever at
    least one OTHER targeted collection was servable, so the caller saw a
    quietly partial (often empty-looking) result instead of a diagnosable
    error. Raised unconditionally for this specific failure class,
    regardless of how many other targeted collections would have
    succeeded.

    Fix round 2 (Sam's scope ruling) widened this class to ALSO cover the
    nexus-9tsdf stale-orphan dimension-mismatch class, but ONLY when it
    consumes EVERY targeted collection in a call — a PARTIAL hit from that
    class still keeps its existing graceful, fraction-scaled per-collection
    degrade (a different, previously-reviewed failure shape with its own
    remediation tooling, ``nx doctor`` / ``nx collection prune``); see
    :func:`nexus.search_engine.search_cross_corpus`. Every read path names
    this SAME class identically: the ``_grouped_combined_query`` fan-out
    and ``search_topic_scoped`` in :mod:`nexus.mcp.core` route their engine
    422 through :func:`classify_vector_service_error`.
    """

    def __init__(
        self,
        *,
        serving_mode: str | None,
        mismatches: dict[str, str],
        collections: "Sequence[str] | None" = None,
    ) -> None:
        self.serving_mode = serving_mode
        self.mismatches = dict(mismatches)
        mode = serving_mode or "unknown"
        detail = "; ".join(f"{col!r}: {err}" for col, err in mismatches.items())
        # nexus-vply6 fix round 2, point 5: the remedy differs by scenario
        # and this text is the ONLY thing a Claude Desktop GUI user ever
        # sees (there is no shell to check `nx doctor` output in) — name
        # BOTH remedies explicitly rather than picking one. Which case
        # applies cannot be determined reliably from inside this process
        # (a persisted-but-unread config.yml looks identical from here to
        # a genuinely local-only install), so the message states the
        # DIAGNOSTIC each case is recognized by, not a single prescription.
        families = _mismatch_families(list(collections) if collections is not None else list(mismatches))
        head = (
            f"this install's current query-side embedding mode ({mode}) cannot "
            f"serve {len(mismatches)} of the targeted collection(s): {detail}. "
            "This means the collection(s) were embedded under a different "
            "model/credential than this process currently has. "
        )
        # RDR-210 Technical Design 10: on a dual engine the mode string cannot say
        # which family a refused collection needs, so name the remedy for the family
        # each collection's own model segment shows. Only when every collection
        # classifies (a conformant name or row with a bge or voyage model) does the
        # message narrow; an unclassifiable collection keeps both common causes.
        if families is not None:
            lines = []
            if "voyage" in families:
                lines.append(_VOYAGE_KEY_REMEDY)
            if "bge" in families:
                lines.append(_BGE_FILES_REMEDY)
            super().__init__(head + "Fix:\n" + "\n".join(lines))
            return
        super().__init__(
            head
            + "Two common "
            "causes, with different fixes:\n"
            "  (1) Managed/cloud service intended, but this process resolved "
            "LOCAL mode: a GUI-launched subprocess (Claude Desktop's .mcpb "
            "extension) never inherits your shell's environment, so cloud "
            "credentials set only via shell exports are invisible to it — it "
            "reads ~/.config/nexus/config.yml instead. Fix: `nx config set "
            "service_url <url>` and `nx config set service_token <token>` "
            "(or the interactive `nx config init`), then fully QUIT and "
            "RELAUNCH Claude Desktop so the extension re-spawns and re-reads "
            "config.yml.\n"
            "  (2) Local install with Voyage embeddings intended, but the "
            "already-running service has not picked up the credential: the "
            "engine reads NX_VOYAGE_API_KEY only at process spawn. Fix: set "
            "NX_VOYAGE_API_KEY in the SERVICE's own environment, then "
            "restart it — `nx daemon service stop`, then `nx daemon service "
            "start` (a terminal is needed for this step either way)."
        )


class EphemeralPathRefusedError(NexusError):
    """A named file lives only in an agent worktree or a temp dir and has no
    durable catalog identity (nexus-3o4lt, critique [24433]).

    Raised by the doc_indexer family's pre-flight registration for a file
    under ``<primary>/.claude/worktrees/<agent>/`` that the primary checkout
    does not hold. Returning ``""`` there let the file be chunked anyway and
    the post-indexing hook then minted a curator-owner row for the worktree
    path: a permanent orphan reported as plain success. The single-file
    commands fail loud on this exactly as they do on unchunkable content.
    """


class SourceUriNotFoundError(NexusError):
    """``--source-uri`` was given but resolves to no LIVE catalog document.

    nexus-y8qtj: falling back to registering a brand-new Document here is
    the exact defect this type exists to prevent — a path-based re-index
    silently forking a second catalog row for a source whose real identity
    is an out-of-band URI (e.g. DEVONthink's ``x-devonthink-item://<UUID>``),
    leaving the original's chunks live, searchable, and never revisited by
    any orphan sweep (they remain part of the original document's own
    current manifest). No fallback registration; the caller must fix the
    URI or index without ``--source-uri`` for a genuinely new document.
    """


class SourceUriCollectionMismatchError(NexusError):
    """``--source-uri`` resolves to a document living in a DIFFERENT
    physical collection than the one this index run targets.

    Naming both a ``--source-uri`` and a ``--collection``/``--corpus`` that
    disagree with the document's current home is a MOVE, not a re-index;
    refusing rather than silently repointing either field keeps collection
    membership an explicit, deliberate operation (``nx catalog update`` /
    ``nx collection`` tooling), not a side effect of an index invocation.
    """


class DryRunStoreError(NexusError):
    """A PDF dry run was handed a store that is not a throwaway in-memory one (RDR-223).

    A dry run previews extraction and chunking into a store that is discarded with the process and
    touches no catalog, so its chunks have no owner row. That is safe only for such a store: the
    engine's client would take the same ownerless ``upsert-chunks`` request as a real write, and the
    engine refuses those. Every dry-run entry checks before it touches the store, and
    ``_preview_upsert`` checks again before it writes.
    """


class UnchunkableContentError(NexusError):
    """A file passed directly to the doc_indexer family (``nx index
    md``/``pdf``/``rdr``) is zero-byte or decodes as binary content, so
    it can never produce a chunk.

    nexus-rqsh1 round 2 (Hal directive 2026-08-15 + substantive-critic
    2026-08-17): the indexer must not register a catalog document for a
    file it will not chunk. ``nx index repo``'s bulk discovery walk
    skips such files silently (a debug log, folded into a summary line)
    because that walk is an unbounded population where an unchunkable
    file is expected noise. The doc_indexer family is different: the
    operator named this exact file, so registering nothing while
    reporting plain success would be misleading. Raised BEFORE any
    catalog write (``_register_or_lookup_doc_id``), never after.

    A per-record-raisable member of :data:`PER_RECORD_SURVIVABLE_
    EXCEPTIONS`; like :class:`ExtractionQualityError`, ``__init__``
    accepts *message* as a plain keyword so the registry-driven
    ``member_cls(**kwargs)`` construction in ``tests/test_commands_dt.py``
    works (base ``Exception.__init__`` is positional-only).
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)


class CatalogIdentityMissingError(NexusError):
    """A document reached the chunk write with no catalog document to own its chunks.

    RDR-223 (nexus-z0o2p.13): ``doc_indexer._index_document`` writes a document's
    chunks and their owner rows as one request, and there is no owner row without a
    catalog document. Before, a document whose pre-flight registration returned no
    identity had its chunks written ownerless (hidden from every read by ``live(c)``
    until the reaper removed them) and the run reported success unless a summary
    collector happened to be active. Now the write is refused before anything lands,
    the run fails, and ``_record_manifest_identity_drop`` still feeds the batch
    summaries. A per-record-raisable member of :data:`PER_RECORD_SURVIVABLE_
    EXCEPTIONS`: one record without identity must fail THAT record, never abort the
    rest of a batch. A plain ``NexusError`` subclass taking a positional message,
    like the SourceUri pair above.
    """


class NoteUriEngineTooOldError(NexusError):
    """A note write was refused because the serving engine is older than
    ``engine_version.NOTE_URI_MIN_ENGINE_VERSION`` (RDR-231, nexus-bivz3.13).

    The client mints ``nx-note://`` source URIs; an engine below that floor cannot hold one, so the
    write is refused BEFORE the catalog register and the T3 write (nothing is registered, nothing is
    written). The message names the remedy: ``nx daemon restart-stale`` for a local engine, or that
    the managed engine has not been upgraded yet.

    Attributes: ``serving`` (the version the engine reported) and ``floor``.
    """

    def __init__(self, message: str, *, serving: tuple[int, int, int], floor: tuple[int, int, int]) -> None:
        super().__init__(message)
        self.serving = serving
        self.floor = floor


class PutOversizedError(NexusError):
    """A ``put``-path write was refused because the document exceeds the
    T3 per-document byte quota (``QUOTAS.MAX_DOCUMENT_BYTES``, the
    PG-era write-side write discipline documented in
    ``src/nexus/db/limits.py`` — ChromaDB provenance historical only
    since RDR-155's Chroma retirement).

    The indexer pipeline tolerates oversized inputs via defense-in-depth
    drop-and-warn (a chunker that produced an oversized record is the
    real bug; the pipeline keeps running). The ``put`` path has no
    chunker upstream, so dropping silently would leave the caller
    believing the write succeeded while producing a catalog ghost
    (no row in T3 despite a registered ``doc_id``). See GitHub #244 and
    bead ``nexus-akof``.

    Attributes:
        doc_id: The computed doc_id that did not make it to T3.
        doc_bytes: Actual size of the serialized document in bytes.
        max_bytes: The T3 write-side quota (``QUOTAS.MAX_DOCUMENT_BYTES``).
        collection: Target collection name for clearer diagnostics.
    """

    def __init__(
        self,
        *,
        doc_id: str,
        doc_bytes: int,
        max_bytes: int,
        collection: str,
    ) -> None:
        self.doc_id = doc_id
        self.doc_bytes = doc_bytes
        self.max_bytes = max_bytes
        self.collection = collection
        super().__init__(
            f"document {doc_id!r} is {doc_bytes} bytes, exceeds "
            f"the {max_bytes}-byte T3 document quota for collection "
            f"{collection!r}. put() is single-chunk by construction — "
            f"there is no multi-chunk write tool. Split the content into "
            f"titled parts and store each with its own put() call under "
            f"the same tags (e.g. \"my-note (1/2)\", \"my-note (2/2)\")."
        )


class IndexRunVerifyRefused(NexusError):
    """``HttpCatalogClient.complete_index_run`` was refused by the engine's
    fail-closed verify-then-stamp gate (RUNFENCE, nexus-5xn3k, design memo
    §3.3, mirrors ``CatalogRepository.IndexRunVerifyRefused`` on the engine
    side).

    The engine ran ``manifest_verify(doc_id)`` inside the SAME transaction
    as the completion stamp and found either ``missing > 0`` or
    ``referenced != chunk_count`` (the caller's own claimed count) — the
    document is NOT actually whole in T3, so ``index_state`` stays whatever
    it was (``'indexing'``, most commonly) rather than being stamped
    ``'complete'``. Surfacing this as a typed exception (never a silently
    absorbed 500, never a bare ``ValueError``) is the whole point of the
    fence: a run whose manifest writes ALL failed while its chunks landed
    in T3 would otherwise report success (memo §1's empty-manifest case,
    recreated one layer up).

    Attributes:
        doc_id: The document the completion call targeted.
        referenced: Chunks the manifest names.
        present: Of those, how many exist in T3.
        missing: ``referenced - present`` (the refusal trigger when > 0).
        chunk_count: The caller's own claimed chunk count (the OTHER
            refusal trigger when it disagrees with ``referenced``).

    The message ALWAYS carries the counts summary (``doc_id``/``referenced``/
    ``present``/``missing``/``chunk_count``) — a caller reading the exception
    text (a log line, a CLI error) must never lose the numbers to a
    server-supplied string. *server_detail* (the engine's own ``error``
    field, when present) is APPENDED as supplementary context, never a
    replacement for the counts summary.
    """

    def __init__(
        self,
        *,
        doc_id: str,
        referenced: int,
        present: int,
        missing: int,
        chunk_count: int,
        server_detail: str = "",
    ) -> None:
        self.doc_id = doc_id
        self.referenced = referenced
        self.present = present
        self.missing = missing
        self.chunk_count = chunk_count
        message = (
            f"completeIndexRun refused for doc_id={doc_id!r}: "
            f"referenced={referenced} present={present} missing={missing} "
            f"claimed_chunk_count={chunk_count}"
        )
        if server_detail:
            message = f"{message} (engine: {server_detail})"
        super().__init__(message)


class SplitConservationViolatedError(NexusError):
    """A topic split's ``compute_split`` output does not conservation-match
    its fetched embeddings — an internal contract violation, not an
    expected external condition.

    ``compute_split`` (:mod:`nexus.db.t2.taxonomy_compute`) is documented to
    partition every fetched embedding into exactly one non-empty child
    cluster; if the sum of ``child_specs`` doc_counts diverges from the
    fetched count, that contract has regressed. Raised by
    ``HttpTaxonomyStore.split_topic`` as a defense-in-depth check
    IMMEDIATELY before ``persist_split`` — persisting mismatched
    child_specs against the parent's assignment set is exactly the silent
    data-loss shape nexus-i6eg8 exists to close (2026-07-27 incident: a
    1,330-doc split reported success while covering 60 docs).

    Formerly a bare ``assert`` (code-review-expert crit-fix critique
    2026-08-19): a no-op under ``python -O`` that would have let
    ``split_topic`` proceed to persist corrupted output had this contract
    ever actually regressed, instead of surfacing it. This is distinct
    from the fetch-coverage conservation guard earlier in ``split_topic``
    (an EXPECTED external gap — missing/unfetchable T3 rows — which
    refuses gracefully by returning 0 and leaving the parent untouched):
    this exception fires for an INTERNAL bug in the clustering step
    itself, so it is raised loudly rather than silently swallowed as
    "0 topics split."

    Attributes:
        topic_id: The topic being split.
        total_child_docs: Sum of ``child_specs[*]['doc_count']``.
        fetched_count: Number of embeddings actually fetched and clustered.
    """

    def __init__(self, *, topic_id: int, total_child_docs: int, fetched_count: int) -> None:
        self.topic_id = topic_id
        self.total_child_docs = total_child_docs
        self.fetched_count = fetched_count
        super().__init__(
            f"split conservation violated: {total_child_docs} docs across "
            f"child_specs != {fetched_count} fetched docs for topic "
            f"{topic_id} -- compute_split must partition every fetched "
            f"embedding into exactly one child cluster"
        )


class CombinedWriteEmbedTimeoutError(NexusError):
    """A ``httpx.ReadTimeout`` on the combined write's chunk-carrying POST
    (``HttpCatalogClient.write_manifest_many``'s ``chunks=`` branch,
    nexus-y9t08 CRITICAL fix).

    That POST makes the engine run a SYNCHRONOUS server-side embed inside
    the request; the engine has no cancellation path for it, so a retried
    timeout starts a second (third, ...) uncancelled embed on top of one
    that may still be running. The predecessor path
    (``HttpVectorClient.upsert_chunks``) deliberately excludes ALL timeout
    types from its own retry classifier for exactly this shape
    (``http_vector_client.py:779-784`` — "TimeoutError is intentionally
    NOT in this retry classifier ... it propagates straight to the
    _get/_post handler").

    ``write_manifest_many`` converts the raw ``httpx.ReadTimeout`` into
    THIS type, raised with no ``__cause__``/``__context__`` chain back to
    it (see the raise site), specifically so
    ``nexus.retry._is_connectivity_error`` — the classifier
    ``nexus.retry._manifest_write_with_retry`` uses to decide whether to
    retry the WHOLE ``write_manifest_many`` call from
    ``indexer.py``/``mcp_infra.py`` — sees a non-connectivity error and
    does not retry. A bare re-raised ``httpx.ReadTimeout`` would still be
    classified as connectivity (it IS-A ``httpx.TransportError``) and
    retried at that OUTER layer even after the inner self-heal layer
    (``RefreshableHttpStoreMixin._send``'s ``retry_read_timeout=False``
    opt-out passed for this one call) stopped retrying it — this type
    conversion is what closes that outer amplification path too, with no
    change to ``nexus.retry``'s general classifier (every other catalog
    call keeps its existing connectivity-retry behavior unchanged).

    Every OTHER exception this call can raise (``ConnectionResetError``,
    ``httpx.ConnectError``, etc. — genuine connectivity blips, GH #1371)
    is NOT converted and propagates unchanged, so the ordinary
    connectivity retry stays intact for this call.
    """

    def __init__(self, *, collection: str, chunk_count: int, original: str) -> None:
        self.collection = collection
        self.chunk_count = chunk_count
        super().__init__(
            f"combined write to collection {collection!r} ({chunk_count} "
            f"chunk(s)) timed out waiting for the server-side embed and "
            f"was NOT retried (nexus-y9t08 — the engine has no "
            f"cancellation path for an in-flight embed, so a retry would "
            f"start an uncancelled duplicate on top of a possibly-still-"
            f"running one): {original}"
        )


class ManifestAppendManyUnsupportedError(NexusError):
    """The engine has no ``POST /v1/catalog/manifest/append_many`` route (RDR-223 P1.4).

    An engine older than the route answers 404. There is deliberately NO fallback to a per-document
    ``append_manifest_chunks`` loop: the multi-document append exists so a chunk and its owner row
    land in one transaction per document, and the per-document form of the split write is exactly the
    orphan-producing shape RDR-223 closes. The caller reports that this engine cannot take the write
    and stops.
    """

    def __init__(self, *, collection: str, doc_count: int) -> None:
        self.collection = collection
        self.doc_count = doc_count
        super().__init__(
            f"the engine has no /v1/catalog/manifest/append_many route (collection "
            f"{collection!r}, {doc_count} document(s)): it predates RDR-223. Upgrade the "
            f"engine service; there is no per-document fallback, because that path can leave "
            f"chunks without an owner."
        )


#: What to do about an engine that lacks a route or a field an RDR-223 client needs. One sentence,
#: shared by every refusal of that kind so the wording cannot drift between them.
ENGINE_OLDER_THAN_CLIENT_REMEDY = (
    "The engine is older than this client. Upgrade the local engine (`nx upgrade`, then "
    "`nx daemon service start`), or for a cloud target wait for the cloud engine deploy."
)


class EngineOlderThanClientError(RuntimeError):
    """The engine answered a request without a field this client's protocol needs, which means it
    predates the client (RDR-223, nexus-z0o2p.19). There is no old-engine fallback: the message names
    the missing piece and :data:`ENGINE_OLDER_THAN_CLIENT_REMEDY`.

    A ``RuntimeError`` so the ack-echo checks that raised one before keep their type. Raised AFTER the
    request was sent, so the engine may already have acted on it (``begin-many`` stamps its documents
    before the client sees there is no snapshot); a caller that fenced documents must mark them."""

    def __init__(self, what: str) -> None:
        super().__init__(f"{what}. {ENGINE_OLDER_THAN_CLIENT_REMEDY}")


class BlankFilterError(ValueError):
    """A catalog read was given a blank filter value (RDR-241, nexus-uwggq.1.6 and .1.9).

    The engine's ``GET /list`` and ``GET /resolve`` read a blank filter as absent, and the catalog client drops
    a ``""`` or ``None`` param before it sends, so a blank value turns a scoped read into a read of the whole
    tenant (or of every collection). The client raises this before any request, never ``[]``, so a caller that
    acts on the rows (a flag, a prune, a backfill) cannot read the absence as "nothing matched". The CLI boundary
    (``nexus.cli``) renders it as a usage error. A ``ValueError`` so the callers of ``list_by_collection`` that
    already catch one keep working."""


def require_nonblank_filter(method: str, param: str, value: Any) -> Any:
    """Return *value* when it names something; raise :class:`BlankFilterError` for ``None`` or a blank string."""
    if value is None or not str(value).strip():
        raise BlankFilterError(f"{method}: {param} is blank; a blank value is read as absent and widens the read to the whole catalog")
    return value


def refuse_whitespace_filters(method: str, **filters: Any) -> None:
    """For an OPTIONAL filter, where ``None`` and ``""`` mean "no filter": refuse one that is only whitespace.

    The engine reads a whitespace-only value as absent too, so it would silently drop the scope the caller asked
    for. ``None`` and ``""`` pass (they are the documented "not given")."""
    for param, value in filters.items():
        if value is not None and value != "" and not str(value).strip():
            require_nonblank_filter(method, param, "")


def require_link_types(method: str, link_types: Any) -> str:
    """Join *link_types* for the engine's comma-split ``link_types`` param, refusing a blank entry.

    The engine splits on ``,``, trims and drops empties, so an entry of only commas and spaces (``","``) leaves
    ``[]``, which it reads as "no type filter" and answers with every edge."""
    for t in link_types:
        require_nonblank_filter(method, "link_types entry", t)
        if not str(t).replace(",", "").strip():
            raise BlankFilterError(f"{method}: link_types entry {t!r} names no link type; it would be read as no filter and return every link")
    return ",".join(link_types)


def require_unlink_args(from_t: Any, to_t: Any, link_type: Any) -> None:
    """Refuse an ``unlink`` that does not name its pair and its link type.

    The engine removes one exact link only when from, to and type are all non-null; otherwise it runs the bulk
    delete, which reads a blank value as "no filter". There is no remove-all-types mode: name the type."""
    for param, value in (("from_t", from_t), ("to_t", to_t), ("link_type", link_type)):
        if value is None or not str(value).strip():
            hint = "name the link type to remove (there is no remove-all-types mode)" if param == "link_type" else "name both documents"
            raise BlankFilterError(f"unlink: {param} is blank; {hint}")


def require_tumbler_prefix(method: str, prefix: Any) -> str:
    """Return *prefix* when it is ASCII digits joined by dots (``1``, ``1.2``); raise :class:`BlankFilterError` otherwise.

    The engine's ``/descendants`` builds ``LIKE prefix || '.%'`` without escaping, so a ``%`` or ``_`` in the
    prefix widens the read to the whole tenant. ``Tumbler.parse`` is no help: ``int()`` accepts ``1_0``."""
    s = str(prefix)
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", s):
        raise BlankFilterError(f"{method}: prefix {s!r} is not a tumbler prefix (ASCII digits and dots, e.g. 1.2)")
    return s


class BatchWriteFailedError(NexusError):
    """A request of a multi-batch combined write did not land, or the engine's answer cannot be
    trusted (RDR-223, ``nexus.catalog.multi_batch_write``).

    Defined here, and re-exported by ``multi_batch_write``, so it can join
    :data:`PER_RECORD_SURVIVABLE_EXCEPTIONS`: a writer failure on one document of a batch
    (``nx dt index``) must fail THAT record, not abort the rest.

    Attributes: ``doc_id``, ``batch`` (1-based index of the request or step that failed),
    ``reason``.
    """

    def __init__(self, *, doc_id: str, batch: int, reason: str) -> None:
        self.doc_id = doc_id
        self.batch = batch
        self.reason = reason
        super().__init__(f"multi-batch write of {doc_id!r} failed at batch {batch}: {reason}")


class UploadStalledError(NexusError):
    """The streaming PDF uploader waited past its bound for a chunk the chunker had already
    reported done and the buffer never showed (nexus-gjxkb, ``nexus.pipeline_stages.uploader_loop``).

    Defined here so it can join :data:`PER_RECORD_SURVIVABLE_EXCEPTIONS`: one document whose chunk
    never becomes readable must fail THAT record (``nx dt index``), not hold the run open or abort
    the batch. Nothing was finished or swept: the document's previous version is untouched.

    Attributes: ``content_hash``, ``next_index`` (the first position not visible), ``polls`` (polls
    without progress), ``chunks_created`` (what the chunker made), ``embedded`` (rows in the buffer).
    """

    def __init__(
        self, *, content_hash: str, next_index: int, polls: int, chunks_created: int | None,
        embedded: int, seconds: float,
    ) -> None:
        self.content_hash = content_hash
        self.next_index = next_index
        self.polls = polls
        self.chunks_created = chunks_created
        self.embedded = embedded
        super().__init__(
            f"the chunk uploader for {content_hash!r} waited about {seconds:.0f}s ({polls} polls) for "
            f"chunk #{next_index}, which never became readable: the chunker made {chunks_created} "
            f"chunks and the buffer holds {embedded} embedded rows. The writer was not finished, so "
            "the document's previous version is untouched; re-run the index to retry."
        )


# SystemicExtractionFailureError DELETED (nexus-deyd5 round 3, coordinator
# directive, 2026-08-21). Round 2 added this type for run_file_loop to
# raise on a systemic-skip breach; a code-review HIGH finding traced that
# raising mid-``_run_index`` (after only one of 4 categories) skipped the
# batcher's drain and the remaining categories, discarding already-staged-
# but-unflushed chunks and surfacing as an uncaught traceback. The fix
# moved the verdict to a run-level check made AFTER everything (drain, RDR
# loop, post-processing) completes -- see ``nexus.indexer_utils.skip_
# floor_breached`` (a plain bool-returning function) and ``nexus.indexer.
# _run_index``'s ``systemic_extraction_failure`` stats key, converted to a
# ``click.ClickException`` directly by ``commands/index.py``'s
# ``index_repo_cmd`` -- the SAME shape ``pdf_quality_gate_failed`` and
# ``chunk_flush_failed_files`` already use, with no dedicated exception
# type at all. Recover this class from git history if a future caller
# genuinely needs an exception-based (rather than stats-dict-based)
# signal for this condition.


#: NexusError subclasses that a per-record/per-file BATCH loop (``nx dt
#: index``, ``nx index pdf --dir``) must catch, log, and continue past —
#: never let escape and abort the whole batch (nexus-rlkgu; recurrence-
#: prevention for the nexus-2fyb / nexus-qo84l / nexus-9800y / nexus-hb10j
#: class of bug: a per-record ingest loop's narrow except tuple let a
#: newly-introduced NexusError subclass propagate uncaught, killing the
#: rest of the batch instead of just the offending record).
#:
#: NOT read by ``nexus.indexer_utils.run_file_loop`` (nexus-deyd5 round 2,
#: code-review finding): that bulk per-file loop behind ``nx index
#: repo``'s code/prose/PDF/RDR walks catches ONLY
#: ``UnextractableContentError`` by name, deliberately narrower than this
#: tuple — see run_file_loop's own docstring for why (the loop-coverage
#: audit below scans ``dt.py``/``commands/index.py`` only, so this tuple's
#: membership is NOT independently guarded for a run_file_loop consumer;
#: widening run_file_loop's catch back to the whole tuple would silently
#: re-couple it to that gap). A member added here is authorizing ONLY the
#: two per-record consequences documented below, nothing in the bulk
#: crawl.
#:
#: This is the ONE place a per-record-raisable NexusError subclass is
#: added; every per-record loop catch site references this tuple by name
#: (or uses a broad ``except Exception``, safe by construction) instead of
#: repeating a per-exception except clause. tests/test_rlkgu_per_record_
#: catch_tripwire.py is the mechanical enforcement:
#:
#:  1. every per-record/per-file loop in src/nexus/commands/dt.py and
#:     src/nexus/commands/index.py that calls an index_*-family function
#:     must catch this tuple (by name), a broad Exception, or be in that
#:     test's explicit allowlist with a reason;
#:  2. EVERY NexusError subclass defined in this module must be
#:     classified — either a member of this tuple, or listed in that
#:     test's command-level allowlist with a reason explaining why it is
#:     NOT per-record-raisable. A newly-added, unclassified NexusError
#:     subclass fails that test at introduction time — the tripwire's
#:     whole point is to make that classification decision mandatory
#:     rather than something the next per-record loop author has to
#:     remember to go check four call sites for.
#:
#: doc_indexer's per-record ingest paths (index_pdf / index_markdown) are
#: the origin of the first member: IndexRunVerifyRefused fires from the
#: RUNFENCE completion-verify gate. (ChunkLandingUnverifiedError, the
#: original second member, was raised only by ``_upsert_skip_reembed``,
#: removed at RDR-223; nothing raised it afterwards and it was deleted.)
#: ExtractionQualityError (nexus-wi1uv occurrence 5 of this exact class,
#: caught by this tripwire before it shipped) fires from
#: ``PDFExtractor.extract()``, deep inside ``index_pdf`` -> ``_pdf_chunks``
#: -- reached by dt.py's ``nx dt index`` per-record loop for any
#: ``.pdf``-suffixed record. One PDF tripping the post-extraction quality
#: gate must fail THAT record, never abort the rest of the batch.
#: UnchunkableContentError fires from index_markdown/index_pdf's
#: pre-registration chunkability guard (nexus-rqsh1/nexus-1sd0f) — a
#: zero-byte, whitespace-only or binary-content file in a batch must fail THAT record
#: only; single-file commands translate it to ClickException at the
#: wrapper boundary before any loop sees it.
#: SourceUriNotFoundError / SourceUriCollectionMismatchError join on exactly
#: the UnchunkableContentError precedent above, for the same reason. Both fire
#: from index_pdf/index_markdown's source_uri-keyed identity resolution
#: (nexus-y8qtj), and single-file commands already translate them to a
#: ClickException at the wrapper boundary (commands/index.py) before any loop
#: sees them — so adding them here changes only the BATCH surfaces. They became
#: reachable from a batch when ``nx dt index`` started naming the DEVONthink URI
#: (nexus-z0lu4); before that no batch caller passed source_uri at all, which is
#: why the gap had never fired. Both standing reviewers caught it independently
#: and one reproduced it: a 2-record batch whose first record mismatches never
#: dispatches the second. One record naming a collection that disagrees with its
#: document's home must fail THAT record — aborting the rest is precisely the
#: regression class this tuple exists to prevent (nexus-2fyb/qo84l/9800y/hb10j).
#: CatalogIdentityMissingError (nexus-z0o2p.13, RDR-223) fires from
#: ``_index_document`` when a document's registration returned no identity and so
#: its chunks have no owner to be written with; one such record must fail THAT
#: record only.
PER_RECORD_SURVIVABLE_EXCEPTIONS: tuple[type[NexusError], ...] = (
    IndexRunVerifyRefused,
    ExtractionQualityError,
    UnchunkableContentError,
    UnextractableContentError,
    SourceUriNotFoundError,
    SourceUriCollectionMismatchError,
    CatalogIdentityMissingError,
    # RDR-223 (nexus-z0o2p.10): one document's multi-batch write failing (a request that did
    # not land, or an engine answer the writer cannot trust) fails that record only.
    BatchWriteFailedError,
    # nexus-gjxkb: the streaming uploader gave up waiting for a chunk that never became readable;
    # that one document fails, the batch goes on.
    UploadStalledError,
)


class RecoveryBundleFormatTooNewError(NexusError, ValueError):
    """A recovery bundle's ``format_version`` is newer than this client reads (RDR-229 P3.9 follow-up, linda's ruling
    2026-11-22, nexus-p2m1x.38 notes). Raised by ``read_bundle`` before any record is parsed, so nothing is imported;
    the CLI turns it into one message and exit 1, never a traceback. Also a ``ValueError``, which is what
    ``read_bundle`` raised for this case before, so an existing ``except ValueError`` still catches it."""

    def __init__(self, path: object, bundle_version: int, max_supported: int) -> None:
        self.path = path
        self.bundle_version = bundle_version
        self.max_supported = max_supported
        super().__init__(
            f"{path}: this recovery bundle is format_version {bundle_version}, and this client reads format_version "
            f"{max_supported} and earlier. Upgrade conexus, then import it again."
        )


class RecoveryBundleFormatTooOldError(NexusError, ValueError):
    """A recovery bundle's ``format_version`` is below the first format that carries each collection's registry row
    (RDR-229 P4.4, nexus-p2m1x.38). A bundle of format 2 or older records collections by name only, and a name no
    longer says what a collection is. Raised by ``read_bundle`` and ``read_bundle_header`` before any record is parsed,
    so nothing is imported; the CLI turns it into one message and exit 1. The message tells the user to upgrade the
    install that wrote the bundle to *first_row_release* (an older one would write the same format again), re-export
    there, and import the new file; or, when that install is gone, to import the bundle under the last conexus release
    line that reads the old format (in a separate environment), export it again and import that file here. The release strings are passed in (``recovery_bundle.LAST_LEGACY_BUNDLE_IMPORT_VERSION``
    and ``FIRST_ROW_BUNDLE_RELEASE``) so this module imports nothing from the catalog. A header with no
    ``format_version`` key, or with 0, reads as 0 and is worded as unusable. Also a ``ValueError``, as
    ``RecoveryBundleFormatTooNewError`` is."""

    def __init__(self, path: object, bundle_version: int, min_supported: int, last_legacy_release: str,
                 first_row_release: str) -> None:
        self.path = path
        self.bundle_version = bundle_version
        self.min_supported = min_supported
        self.last_legacy_release = last_legacy_release
        self.first_row_release = first_row_release
        what = (f"format_version {bundle_version}" if bundle_version
                else f"no usable format_version (missing or 0), so it predates format_version {min_supported}")
        super().__init__(
            f"{path}: this recovery bundle has {what}, which records collections by name only; this client reads "
            f"format_version {min_supported} and later. Either upgrade the install that wrote it to conexus "
            f"{first_row_release} or later, re-export it there (nx catalog export), and import the new file here; or, if "
            f"that install is gone, install conexus {last_legacy_release}.x in a separate environment (not over this nx), "
            f"import the bundle there, export it again, and import that file here. See \"Old recovery bundles\": "
            f"https://github.com/Hellblazer/nexus/blob/main/docs/catalog.md#old-recovery-bundles"
        )
