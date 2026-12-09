# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one writer for a note: its pieces and its manifest in ONE request (RDR-223, nexus-z0o2p.12).

A note (MCP ``store_put``; next ``nx store put``, ``nx memory promote`` and the recovery-bundle
import) is one catalog document of a few pieces. It used to be written as one ``/store-put``
(a route since retired, nexus-nt76j) request per piece, then a separate manifest request, then compensation when a later step failed.
Between the chunk requests and the manifest request a chunk existed with no owner row, and a client
that died there left it behind. :func:`write_note` sends the pieces as the ``chunks`` array of a
single ``write_manifest_many`` request for the one document, with ``sweep`` on (the completion stamp
is a request of its own, sent last; see below). The engine writes the chunks and the owner rows in one transaction,
so a chunk of the note never lands without its owner and a failed request leaves the previous
manifest exactly as it was. The superseded-chunk sweep follows in its own transaction after the
commit, under the NOT EXISTS guard, so a chunk another document owns survives it.

The completion stamp comes LAST (RDR-223 decision of 2026-09-30, nexus-z0o2p.34). :func:`put_note`
sends the request WITHOUT a stamp; the producer fires the post-store chains
(:func:`fire_note_chains`) and then calls :func:`stamp_note`, which sends the stamp. A process killed in
a chain leaves the fence ``indexing`` with the note whole and owned, so the next put redoes the write
and fires the chains again; with the stamp riding the request it would have left a note that read
complete and whose chains nothing would fire. The cost is one extra request per note. A stamp the
engine refuses, or one that fails, leaves the fence ``indexing`` as well (the writer's rule; see
:class:`StampRefusedError`) and the note is reported as uncertain.

Two layers:

* :func:`write_note` is the request and the judgement of its outcome.
* :func:`put_note` is the whole caller protocol every note producer needs: register the catalog
  document, begin the index-run fence, write, then act on the outcome (fail the fence, remove the
  row this call minted or put back the identity stamp it put on a row it reconciled onto). The
  producers differ only in how they word the result, so they call this one function and map
  :class:`PutNoteOutcome` to their own message.

Outcomes of :func:`write_note`, so a caller never treats every raise the same way:

1. **Landed**: returns a :class:`NoteWriteResult`. Also when the request raised on the transport (a
   lost acknowledgement, a timeout, a gateway 5xx) but a retried read of the document's manifest
   shows exactly the ``(position, chash)`` rows this call wrote. The content is there but the request
   may never have committed, so it is resent once (it is idempotent: changed tags, ttl or category on
   unchanged content are applied; the request carries no completion stamp, which is sent last by
   :func:`stamp_note`) and the resend's answer is the
   outcome (``recovered=True``); a resend that fails is "unknown" (3), never a landed note the fence
   calls unfinished. Every attempt's error counts: if any was in flight the request is settled from
   the manifest, never called "unsent". The resend is a whole new request, so a concurrent writer of
   the same document that landed between the manifest read and the resend is overwritten: the last
   request wins, as with any two racing puts.
2. **Not landed**: raises :class:`NoteWriteError`. The engine named the document in
   ``failed_doc_ids``, answered with a definitive 4xx refusal, or the connection was never made,
   and no attempt of the request was in flight. A 500 and an unexpected exception are NOT
   definitive: a 500 can follow the commit. The transaction is per document, so no piece of the
   note was added and the old manifest is intact. The one thing a refusal can leave is a metadata
   refresh: the engine refreshes the metadata of chunks whose text it already holds in a transaction
   of its own before it embeds the new ones, and a 429 from the embedder (the only 429 a
   ``write_manifest_many`` raises) arrives after that commit and before any manifest transaction
   (``CombinedWriteService`` phase 2a commits, phase 2b embeds). The 429 is still definitive: the
   manifest and the set of chunks are untouched, which is all a caller acts on, so it is not
   settled from the manifest (that could only turn a first write's refusal into "unknown").
   ``manifest_empty`` says whether the document has no manifest at all, which is what lets a caller
   remove a row it minted without deleting a concurrent writer's note.
3. **Unknown**: raises :class:`~nexus.catalog.store_hook.ManifestVerifyUncertainError`. The request
   died in flight (a timeout, a dropped connection, a gateway 5xx) and the manifest does not show it
   yet, so it may still commit (the engine cannot cancel an in-flight embed); or the manifest read
   itself failed on every attempt; or the engine refused to stamp a landed note complete
   (:class:`StampRefusedError`: recorded, the fence left ``indexing``, never ``_fence_fail``).

One request means one request: a note is bounded by the 16 KiB document quota, so its pieces are
few, and a bulk-indexer chunk cap (``per_collection_chunk_cap``, which protects the local embedder's
memory) does not apply to it. More than :data:`~nexus.db.limits.QUOTAS.MAX_RECORDS_PER_WRITE`
pieces is refused before any request; the multi-batch writer
(:mod:`nexus.catalog.multi_batch_write`) is the tool for a document that large.

Two writers replacing the same document at once are serialized by the engine: it takes the
document's write locks before it reads the previous manifest (``CatalogRepository.writeManifestMany``),
so the second reads the first's manifest, drops its chunks and sweeps them. Nothing is left in T3
without an owner. That needs the engine build that carries the ordering fix; an older engine leaves the
loser's pieces hidden by live(c) until the RDR-192 reaper removes them.

Only ``write_manifest_many`` and ``complete_index_run`` are used on *cat*, so it may be the
``make_catalog_writer()`` proxy (the closed ``CATALOG_WRITE_OPS`` whitelist).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

import httpx
import structlog

from nexus.catalog.multi_batch_write import (
    DocumentFailedError,
    OneRequestResult,
    complete_document,
    write_one_request,
)
from nexus.catalog.store_hook import (
    ManifestVerifyUncertainError,
    _read_manifest_rows_with_retry,
    note_manifest_metadata,
)
from nexus.catalog.types import manifest_span
from nexus.catalog.write_outcome import (
    IN_FLIGHT,
    REFUSED_BY_CLIENT,
    REFUSED_BY_ENGINE,
    REFUSED_UNREACHABLE,
    client_side_refusals,
    judge,
)
from nexus.collection_errors import ChunkMetadataKeyRefusedError, EngineBootFloorError, find_chunk_key_refusal
from nexus.db.limits import QUOTAS
from nexus.errors import BatchWriteFailedError, CombinedWriteEmbedTimeoutError, IndexRunVerifyRefused
from nexus.ttl import refuse_ttl_over_cap

_log = structlog.get_logger(__name__)


# Who refused a note write that did not land (:attr:`NoteWriteError.refusal`,
# :attr:`PutNoteOutcome.refusal`): REFUSED_BY_CLIENT, REFUSED_UNREACHABLE, REFUSED_BY_ENGINE, defined
# with the classifier in :mod:`nexus.catalog.write_outcome` and re-exported here.


class NoteWriteError(RuntimeError):
    """The note is CONFIRMED not to have landed.

    No piece of it was added to T3 and the document's previous manifest, if any, is intact, because
    the request is one transaction. What a refused request can leave behind is a metadata refresh on
    chunks whose text the engine already held (see the module docstring, outcome 2). ``manifest_empty`` is True only when a read of the document's
    manifest succeeded and found it empty: a row this call minted may be removed then, and only
    then (another writer's version means the row is no longer this call's to delete).

    ``refusal`` says who refused, which decides what a caller may tell the operator: the client
    itself before it sent anything (:data:`REFUSED_BY_CLIENT`: a profile mismatch, a missing Voyage
    key, a retired collection: a retry fails the same way until the operator acts), a connection that
    was never made (:data:`REFUSED_UNREACHABLE`), or the engine after it received the request
    (:data:`REFUSED_BY_ENGINE`, the only one after which a metadata refresh can have committed).

    Attributes: ``catalog_doc_id``, ``collection``, ``reason``, ``manifest_empty``, ``refusal``.
    """

    def __init__(
        self, *, catalog_doc_id: str, collection: str, reason: str, manifest_empty: bool = False,
        refusal: str = "engine",
    ) -> None:
        self.catalog_doc_id = catalog_doc_id
        self.collection = collection
        self.reason = reason
        self.manifest_empty = manifest_empty
        self.refusal = refusal
        super().__init__(f"note write of {catalog_doc_id!r} into {collection!r} did not land: {reason}")


class StampRefusedError(ManifestVerifyUncertainError):
    """The engine accepted the note's write but refused to stamp the document complete.

    The writer's rule (``multi_batch_write``): a refusal is recorded (``_record_complete_refusal``, for
    the record-level summary) and the fence is LEFT ``indexing``, so nothing fails the index run and
    nothing marks it failed. The caller reports it as uncertain and does not call ``_fence_fail``.
    ``detail`` is the engine's refusal text alone, for a caller that words its own message.
    """

    def __init__(self, message: str, *, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail or message


class LandedUnconfirmedError(ManifestVerifyUncertainError):
    """A read of the document's manifest shows the note's rows, so the request committed, but the
    resend that applies its metadata failed. The note exists, whole and owned, and the fence stays as
    ``put_note`` left it (``indexing``): the caller does not fail it (nexus-z0o2p.35, M2; the write
    carries no stamp since nexus-z0o2p.34, so this is no longer about flipping a ``complete`` note,
    only about not rewriting a state that is already right). Same rule as :class:`StampRefusedError`."""


class _AttemptRecorder:
    """Wraps a catalog writer and remembers every error ``write_manifest_many`` raised, so a request
    is judged from ALL its attempts: the retry wrapper re-raises only the last, and a dropped
    connection followed by refused reconnects is still a request that may have reached the engine."""

    def __init__(self, cat: Any) -> None:
        self._cat = cat
        self.errors: list[BaseException] = []

    def write_manifest_many(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return self._cat.write_manifest_many(*args, **kwargs)
        except Exception as exc:
            self.errors.append(exc)
            raise

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cat, name)

    def any_in_flight(self) -> bool:
        return any(_classify(e) == IN_FLIGHT for e in self.errors)


@dataclass
class NoteWriteResult:
    """What one :func:`write_note` did.

    ``chunk_ids`` are the piece chashes in piece order (one per manifest row).
    ``dropped_chashes`` are the chashes the write dropped from the document's previous manifest,
    which the engine swept after the commit when nothing else owns them; ``None`` when unknown (the
    engine could not read the previous manifest, or ``recovered`` is True and the response was lost).
    ``swept`` / ``sweep_skipped`` are the engine's counts for that sweep. ``swept_chashes`` are the
    chashes the sweep actually DELETED (a dropped chash another document owns is kept and not
    listed), capped by the engine (``swept_chashes_truncated`` says it was); ``None`` when the engine
    does not name them (one that predates the field) or the first attempt's answer was lost.
    """

    catalog_doc_id: str
    collection: str
    chunk_ids: list[str] = field(default_factory=list)
    requests: int = 1
    chunks_written: int = 0
    embed_embedded: int = 0
    embed_skipped: int = 0
    chunks_deduped: int = 0
    swept: int = 0
    sweep_skipped: int = 0
    dropped_chashes: list[str] | None = None
    swept_chashes: list[str] | None = None
    swept_chashes_truncated: bool = False
    completed: bool = False
    recovered: bool = False
    #: False when the collection's catalog row could not be read, so the ``embedding_model`` stamped on the
    #: chunks is the name's guess (RDR-229 item 1, Unreadable): a reader must not judge it against a row.
    model_known: bool = True


def note_manifest_rows(manifest_metadatas: Sequence[dict], pieces: Sequence[str] | None = None) -> list[dict]:
    """Manifest rows for a note, from :func:`~nexus.catalog.store_hook.note_manifest_metadata`.

    The fields a note's manifest row carries: ``chash``, ``position`` (the piece's
    ``chunk_index``, else its index), ``chunk_index``, the note-relative character span, and the three
    section label keys, ALWAYS PRESENT (nexus-jz86a): their presence is what tells the engine the row's
    labels are the document's own answer (``labels_written``). Without them the row is legacy and a
    reader falls back to the shared chunk row's label, which is whichever document wrote the chunk last.
    The note's own answer is its own text: when *pieces* are given, ``section_title`` is the Markdown
    section each piece begins in (:func:`nexus.plans.primary_evidence.derive_content_labels`, the rule
    the primary-evidence reader applied to the text while the rows were legacy; develop red at
    32c0a680f, the RDR-232 golden fixture lost its labels), else ``""``. ``section_type`` is ``""``
    (a note has no chunk kind) and ``page_number`` is ``None`` for "no page", as
    :func:`nexus.mcp_infra._manifest_chunk_rows` sends it.
    """
    labels: list[str] = []
    if pieces:
        from nexus.plans.primary_evidence import derive_content_labels  # noqa: PLC0415 — deferred: plans imports the catalog

        labels = [cl.label or "" for cl in derive_content_labels(list(pieces))]
    rows = [
        {
            "chash": m.get("chunk_text_hash", ""),
            "position": int(m.get("chunk_index", i)),
            "chunk_index": m.get("chunk_index"),
            # nexus-qe78r: a note's span starts at 0, and that 0 is real (see manifest_span).
            **manifest_span(
                m.get("line_start"), m.get("line_end"),
                m.get("chunk_start_char"), m.get("chunk_end_char"),
            ),
            "section_title": labels[i] if i < len(labels) else "",
            "section_type": "",
            "page_number": None,
        }
        for i, m in enumerate(manifest_metadatas or [])
    ]
    return [r for r in rows if r["chash"]]


def _chunk_payload(
    collection: str, pieces: Sequence[str], rows: Sequence[dict], *, content_type: str,
) -> tuple[list[dict], bool]:
    """The ``chunks`` array: one ``{chash, text, metadata}`` per DISTINCT piece.

    The metadata is the chunk row's CHUNK keys and nothing else (RDR-236 Phase 4 Step 1,
    nexus-6pfgb.65): ``chunk_text_hash`` and ``embedding_model``. The note's title, tags, category,
    agent and TTL are its catalog entry's (``note_catalog_meta``, written by the same put), and a
    piece's span is its manifest row's (:func:`note_manifest_rows`); neither rides on the shared row.
    Identical pieces collapse to one chunk, as identical text always did.

    Returns ``(chunks, model_known)``: ``model_known`` is False when the collection's catalog row could
    not be read (a failed listing), and the stamped model is then the name's own derivation.
    """
    from nexus.corpus import embedding_model_for_write  # noqa: PLC0415 — deferred: nexus.corpus imports back into catalog
    from nexus.metadata_schema import make_chunk_metadata  # noqa: PLC0415 — deferred: circular-dep avoidance

    # The row's model, as the engine embeds by it (nexus-ldh33); the same cached read
    # note_pieces chose the window from.
    model, model_known = embedding_model_for_write(collection)
    out: list[dict] = []
    seen: set[str] = set()
    for piece, row in zip(pieces, rows, strict=True):
        chash = row["chash"]
        if chash in seen:
            continue
        seen.add(chash)
        meta = make_chunk_metadata(content_type=content_type, chunk_text_hash=chash, embedding_model=model)
        out.append({"chash": chash, "text": piece, "metadata": meta})
    return out, model_known


def write_note(
    *,
    catalog_doc_id: str,
    collection: str,
    pieces: Sequence[str],
    content_hash: str | None = None,
    title: str = "",
    tags: str = "",
    category: str = "",
    source_agent: str = "",
    ttl_days: int | None = None,
    content_type: str | None = None,
    cat: Any = None,
    stamp: bool = True,
) -> NoteWriteResult:
    """Write *pieces* as the chunks of *catalog_doc_id*, and its manifest, in one request.

    *collection* is the full T3 collection name. *pieces* come from
    :func:`~nexus.catalog.store_hook.note_pieces`; the manifest rows are derived from them exactly
    as :func:`~nexus.catalog.store_hook.note_manifest_metadata` does. *content_hash* is the whole
    note's hash (:func:`~nexus.catalog.store_hook.note_content_hash`): given, the document is
    stamped complete in the same request; ``None`` stamps nothing. With ``stamp=False`` the request
    carries no stamp even when *content_hash* is given, and the caller sends it later
    (:func:`stamp_note`, after the post-store chains). *content_type* is the chunk
    metadata's content type, by default the one the collection prefix implies. *cat* is a catalog
    writer; by default one is made for the call and closed after it.

    The chunk metadata is MERGED into a stored chunk's (``metadata_merge``, no delete keys), as the
    ``/store-put`` upsert this replaced did (``current || incoming``; nexus-z0o2p.35, M6): a re-put,
    a promote or a recovery import refreshes the keys the note sets (``tags``, ``ttl_days``,
    ``category``, ``indexed_at``, ...) and leaves a key another writer added to the chunk (``bib_*``
    from ``nx enrich bib``, a taxonomy label) where a replace would clear it. A key the note once set
    and no longer sets stays (the old upsert did the same), so ``write_note`` names no delete keys.

    The request is :func:`~nexus.catalog.multi_batch_write.write_one_request`, the primitive the
    multi-batch writer's single-request path uses too, so the checks on the engine's answer are one
    body of code: 429, 503 with Retry-After and connectivity errors are retried (tripping the shared
    rate brake), a ``CombinedWriteEmbedTimeoutError`` never is (a retry would start a second
    uncancelled embed), and a document the engine names in ``failed_doc_ids``, chunks it dropped as
    unreferenced and a refused stamp are judged there.

    Raises ``ValueError`` before any request for a missing document or collection, no pieces, more
    pieces than one request may carry, or ``ttl_days`` that is not a positive integer. See the
    module docstring for the three outcomes and what each obliges the caller to do.
    """
    if not catalog_doc_id:
        raise ValueError("write_note: 'catalog_doc_id' is required (a note is never written ownerless)")
    if not collection:
        raise ValueError("write_note: 'collection' is required")
    pieces = list(pieces)
    if not pieces or not all(pieces):
        raise ValueError("write_note: a note needs at least one non-empty piece")
    if len(pieces) > QUOTAS.MAX_RECORDS_PER_WRITE:
        raise ValueError(
            f"write_note: {len(pieces)} pieces exceed the {QUOTAS.MAX_RECORDS_PER_WRITE} one request "
            "carries; use the multi-batch writer (nexus.catalog.multi_batch_write)")
    if ttl_days is not None and ttl_days <= 0:
        raise ValueError(
            f"ttl_days={ttl_days} is invalid: omit the argument or pass None for a permanent entry "
            "— ttl_days must be a positive integer number of days (0 does NOT mean permanent; None does)")
    refuse_ttl_over_cap(ttl_days)

    from nexus.metadata_schema import chunk_content_type_for_collection  # noqa: PLC0415 — deferred: circular-dep avoidance

    _first, manifest_metadatas = note_manifest_metadata(pieces)
    rows = note_manifest_rows(manifest_metadatas, pieces)
    chunks, model_known = _chunk_payload(
        collection, pieces, rows, content_type=content_type or chunk_content_type_for_collection(collection),
    )
    result = NoteWriteResult(
        catalog_doc_id=catalog_doc_id, collection=collection, chunk_ids=[r["chash"] for r in rows],
        model_known=model_known)
    expected = [(r["position"], r["chash"]) for r in rows]

    owns_cat = cat is None
    if owns_cat:
        from nexus.catalog.factory import make_catalog_writer  # noqa: PLC0415 — deferred to avoid circular import at module load

        cat = make_catalog_writer()
    recorder = _AttemptRecorder(cat)
    try:
        try:
            out = write_one_request(
                recorder, doc_id=catalog_doc_id, collection=collection, rows=rows, chunks=chunks,
                content_hash=(content_hash or None) if stamp else None, sweep=True, dropped="optional",
                metadata_merge=True)
        except DocumentFailedError as exc:
            if recorder.any_in_flight():
                # An earlier attempt of this request may have committed before this one was refused.
                return _settle_after_error(
                    result, expected, exc, recorder=recorder, cat=cat, rows=rows, chunks=chunks,
                    content_hash=content_hash if stamp else None)
            raise NoteWriteError(
                catalog_doc_id=catalog_doc_id, collection=collection,
                reason=f"{exc.reason} (the engine's own log carries its reason, event manifest_write_many_doc_failed)",
                manifest_empty=_manifest_is_empty(catalog_doc_id), refusal=REFUSED_BY_ENGINE) from exc
        except IndexRunVerifyRefused as exc:
            raise _stamp_refused(catalog_doc_id, collection, exc) from exc
        except BatchWriteFailedError as exc:
            raise ManifestVerifyUncertainError(
                f"note {catalog_doc_id} in {collection}: the engine's answer cannot be trusted "
                f"({exc.reason}); the note may have landed") from exc
        except Exception as exc:  # noqa: BLE001 — judged below from every attempt's error and the manifest
            return _settle_after_error(
                result, expected, exc, recorder=recorder, cat=cat, rows=rows, chunks=chunks,
                content_hash=content_hash if stamp else None)
        _absorb(result, out)
        return result
    finally:
        if owns_cat:
            try:
                cat.close()
            except Exception:  # noqa: BLE001 — best-effort handle cleanup
                pass


def _absorb(result: NoteWriteResult, out: OneRequestResult) -> None:
    result.chunks_written = out.chunks_written
    result.embed_embedded = out.embed_embedded
    result.embed_skipped = out.embed_skipped
    result.chunks_deduped = out.chunks_deduped
    result.swept = out.swept
    result.sweep_skipped = out.sweep_skipped
    result.dropped_chashes = out.dropped
    result.swept_chashes = out.swept_chashes
    result.swept_chashes_truncated = out.swept_chashes_truncated
    result.completed = out.completed


def _manifest_is_empty(doc: str) -> bool:
    """True only when the manifest read succeeded and found no row: unknown reads as not empty."""
    try:
        return not _read_manifest_rows_with_retry(doc, context="note write emptiness check")
    except ManifestVerifyUncertainError:
        return False


def _classify(exc: BaseException) -> str:
    """Which of the three shapes one failed ``write_manifest_many`` attempt is (see
    :func:`nexus.catalog.write_outcome.judge`)."""
    return judge(exc)[0]


def _refusal_of(errors: Sequence[BaseException]) -> str:
    """Who refused a request none of whose attempts was in flight: the engine if any attempt got a 4xx
    (it received something), else the client if any attempt was its own pre-send refusal, else a
    connection that was never made."""
    origins = {judge(e)[1] for e in errors}
    for origin in (REFUSED_BY_ENGINE, REFUSED_BY_CLIENT):
        if origin in origins:
            return origin
    return REFUSED_UNREACHABLE


def is_anticipated_failure(exc: BaseException) -> bool:
    """True when *exc*'s chain holds a failure this code expects from the engine, the network or
    the client's own pre-send checks: an httpx error, an embed timeout, a batch the engine answered
    badly or refused, a refused stamp, or one of
    :func:`~nexus.catalog.write_outcome.client_side_refusals`. The warning for such a failure carries no traceback (the CLI prints it to the terminal and the outcome is worded for the
    operator). A chain of none of these is a bug or an unknown (a ``TypeError`` from signature drift
    settles as "in flight" like any unrecognised exception), so its warning keeps the stack and a
    production fault stays diagnosable."""
    known = (
        httpx.HTTPError, CombinedWriteEmbedTimeoutError, BatchWriteFailedError, IndexRunVerifyRefused,
        StampRefusedError, LandedUnconfirmedError, ChunkMetadataKeyRefusedError, *client_side_refusals(),
    )
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        cur = pending.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        if isinstance(cur, known):
            return True
        pending.extend(n for n in (cur.__cause__, cur.__context__) if n is not None)
    return False


def _stack_unless_anticipated(exc: BaseException) -> dict[str, bool]:
    """``{"exc_info": True}`` for a failure nothing here expects, else no keyword at all."""
    return {} if is_anticipated_failure(exc) else {"exc_info": True}


def _cause_chain(exc: BaseException) -> str:
    """The exception classes of *exc*'s whole cause/context chain, outermost first, for a log line
    that no longer carries a traceback (``ConnectError <- EmbeddingProfileMismatchError``)."""
    names: list[str] = []
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        cur = pending.pop(0)
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        names.append(type(cur).__name__)
        pending.extend(n for n in (cur.__cause__, cur.__context__) if n is not None)
    return " <- ".join(names)


def _stamp_refused(doc: str, collection: str, exc: BaseException) -> StampRefusedError:
    """The writer's rule for a refused stamp: record it, leave the fence as it is, report unknown."""
    try:
        from nexus.mcp_infra import _record_complete_refusal  # noqa: PLC0415 — deferred: mcp_infra imports back into catalog code

        _record_complete_refusal(doc)
    except Exception as rec_exc:  # noqa: BLE001 — recording is advisory; the refusal itself propagates
        _log.warning("note_write_refusal_record_failed", doc_id=doc, error=str(rec_exc))
    return StampRefusedError(
        f"note {doc} in {collection}: the write was accepted but the engine refused to stamp it "
        f"complete: {exc}", detail=str(exc))


def _settle_after_error(
    result: NoteWriteResult, expected: list[tuple[int, str]], exc: Exception, *,
    recorder: _AttemptRecorder, cat: Any, rows: list[dict], chunks: list[dict],
    content_hash: str | None,
) -> NoteWriteResult:
    """The request failed: decide what happened, from EVERY attempt's error and, if any was in
    flight, the manifest.

    1. No attempt was in flight (only 4xx refusals and connections never made): confirmed not landed.
    2. In flight and the manifest does not show the note: unknown (it may still commit).
    3. In flight and the manifest already equals the note's rows: the content is there but the request
       may never have committed, so changed tags, ttl or category on unchanged content are not
       applied yet. Resend the same idempotent request once; its answer is the note's outcome (a
       resend that fails is unknown). A concurrent writer of the document that landed between the
       manifest read and the resend is overwritten: the last request wins.
    """
    doc = result.catalog_doc_id
    kinds = [_classify(e) for e in recorder.errors]
    if IN_FLIGHT not in kinds and _classify(exc) != IN_FLIGHT:
        raise NoteWriteError(
            catalog_doc_id=doc, collection=result.collection, reason=str(exc),
            manifest_empty=_manifest_is_empty(doc),
            refusal=_refusal_of([*recorder.errors, exc])) from exc
    try:
        landed = _read_manifest_rows_with_retry(doc, context="note write exception arbitration")
    except ManifestVerifyUncertainError as verify_exc:
        _log.warning(
            "note_write_exception_unarbitrated", doc_id=doc, collection=result.collection,
            error=str(exc)[:300])
        raise ManifestVerifyUncertainError(
            f"{verify_exc}; the note write itself had raised: {exc}") from verify_exc
    if landed != expected:
        _log.warning(
            "note_write_in_flight_not_visible", doc_id=doc, collection=result.collection,
            error=str(exc)[:300])
        raise ManifestVerifyUncertainError(
            f"note {doc} in {result.collection}: the write request failed in flight ({exc}) and the "
            "manifest does not show it, but it may still commit") from exc
    _log.warning(
        "note_write_in_flight_manifest_matches", doc_id=doc, collection=result.collection,
        error=str(exc)[:300])
    try:
        out = write_one_request(
            cat, doc_id=doc, collection=result.collection, rows=rows, chunks=chunks,
            content_hash=content_hash or None, sweep=True, dropped="optional",
            metadata_merge=True)
    except IndexRunVerifyRefused as refused:
        raise _stamp_refused(doc, result.collection, refused) from refused
    except Exception as resend_exc:  # noqa: BLE001 — the note's content is there; whether its metadata and stamp were applied is not known
        raise LandedUnconfirmedError(
            f"note {doc} in {result.collection} is in the manifest, but resending the request to apply "
            f"its metadata failed: {resend_exc}") from resend_exc
    _absorb(result, out)
    result.recovered = True
    result.dropped_chashes = None      # the first attempt's drop list is lost; a resend reads an empty diff
    result.swept_chashes = None        # so is its sweep: the resend swept nothing, which is not "nothing was removed"
    return result


# ── the caller protocol ──────────────────────────────────────────────────────

STORED = "stored"
NOT_LANDED = "not-landed"
UNCERTAIN = "uncertain"
NO_CATALOG = "no-catalog"


@dataclass
class PutNoteOutcome:
    """What :func:`put_note` did, for a producer to word its own message from.

    ``status`` is one of :data:`STORED`, :data:`NOT_LANDED` (no piece of the note was added and its
    manifest is unchanged; the catalog row this call minted is removed or the identity stamp it
    changed is put back; retry is safe), :data:`UNCERTAIN` (the note may have landed; nothing was
    rolled back) and :data:`NO_CATALOG` (registration produced no document, so nothing was written
    at all). ``reason`` carries the underlying message for the last three. ``stamp_refused`` is set
    on an :data:`UNCERTAIN` outcome whose cause is known: the engine accepted the write and refused
    the completion stamp (``stamp_detail`` is its refusal text); the document stays ``indexing``.
    ``write`` is the :class:`NoteWriteResult` when stored. ``refusal`` is set on a :data:`NOT_LANDED`
    outcome to who refused (:data:`REFUSED_BY_CLIENT`, :data:`REFUSED_UNREACHABLE`,
    :data:`REFUSED_BY_ENGINE`); ``unstamped`` on an :data:`UNCERTAIN` outcome whose write landed and
    whose completion stamp was not applied, without an engine refusal to name.
    """

    status: str
    collection: str
    pieces: list[str] = field(default_factory=list)
    manifest_metadatas: list[dict] = field(default_factory=list)
    chunk_ids: list[str] = field(default_factory=list)
    catalog_doc_id: str = ""
    minted: bool = False
    reason: str = ""
    write: NoteWriteResult | None = None
    stamp_refused: bool = False
    stamp_detail: str = ""
    refusal: str = ""
    #: Set on a :data:`NOT_LANDED` outcome whose cause chain holds the engine's ``chunk_metadata_key_refused`` 422
    #: (nexus-6pfgb.66): a retry is refused the same way, so the wording differs from every other engine refusal.
    key_refused: bool = False
    unstamped: bool = False
    #: Set on a :data:`NO_CATALOG` outcome whose cause is the engine's 503 ``boot_floor`` (nexus-p2m1x.35): the typed error,
    #: which :func:`failure_message` words for the caller's surface. ``None`` for every other cause.
    boot_floor: EngineBootFloorError | None = None
    #: Set on a :data:`STORED` outcome whose completion stamp has not been sent yet: the producer
    #: fires its chains and then calls :func:`stamp_note` (nexus-z0o2p.34). ``content_hash`` is what
    #: the stamp claims.
    stamp_pending: bool = False
    content_hash: str = ""

    @property
    def doc_id(self) -> str:
        """The first chunk's id: the note's natural id, what ``store_put`` reports."""
        return self.chunk_ids[0] if self.chunk_ids else ""


def note_cause(exc: BaseException) -> dict[str, Any]:
    """The ``error_out`` entries one failed catalog registration leaves for :func:`put_note`: ``error`` (the exception, as text) and,
    when the failure is the engine's 503 ``boot_floor``, ``boot_floor`` (the typed ``EngineBootFloorError``, nexus-p2m1x.35)."""
    from nexus.collection_errors import boot_floor_error_from_exception  # noqa: PLC0415 — deferred: this module stays import-light at load

    cause: dict[str, Any] = {"error": f"{type(exc).__name__}: {exc}"}
    if (floor := boot_floor_error_from_exception(exc)) is not None:
        cause["boot_floor"] = floor
    return cause


def _register_collection_first(collection: str) -> BaseException | None:
    """Register *collection* before its note's catalog document (RDR-229 P3.1, nexus-p2m1x.17).

    Registers through the registrar the combined write registers with, so the write that follows finds the
    name cached and does not register it again. Returns the refusal the client raised before it sent
    anything (:func:`~nexus.catalog.write_outcome.client_side_refusals`) for the caller to hold, and ``None``
    otherwise, including when the registration failed any other way: that failure is the catalog hook's to
    report, which meets the same engine.
    """
    from nexus.catalog.factory import make_catalog_writer, writer_collection_registrar  # noqa: PLC0415 — deferred to avoid circular import at module load
    from nexus.registration_retry import register_collection_for_write  # noqa: PLC0415 — deferred: the one seam every registration before a document shares

    writer = None
    try:
        writer = make_catalog_writer()
        register_collection_for_write(collection, writer_collection_registrar(writer))
    except client_side_refusals() as exc:
        return exc
    except Exception as exc:  # noqa: BLE001 — best effort: the catalog hook that follows meets the same failure and reports it
        # Warning, not debug: the engine's later 422 names only the collection, so this is where the real cause is read.
        _log.warning(
            "collection_registered_first_failed", collection=collection,
            error_type=type(exc).__name__, error=str(exc)[:300],
        )
    finally:
        if writer is not None:
            try:
                writer.close()
            except Exception:  # noqa: BLE001 — a handle that will not close changes nothing for the note
                _log.debug("collection_registrar_writer_close_failed", collection=collection)
    return None


def put_note(
    *,
    content: str,
    collection: str,
    title: str = "",
    tags: str = "",
    category: str = "",
    source_agent: str = "",
    ttl_days: int | None = None,
    content_type: str | None = None,
    cat: Any = None,
    entity_key: str = "",
    sensitive: bool = False,
) -> PutNoteOutcome:
    """Register, fence, write and settle one note. The whole caller protocol in one place.

    *sensitive* (RDR-243, nexus-rfvyy.6.9): the document is born flagged when this call mints it; a
    document the call resolves instead (a re-put, a chash or ghost reconcile) is flagged through the
    audited route BEFORE the fence and before any chunk is written. If that fails the call raises
    :class:`~nexus.sensitive_write.SensitiveFlagNotSetError` with nothing written, and the identity
    stamp the reconcile changed is put back. The caller has already passed the engine-capability
    refusal (:func:`nexus.sensitive_write.require_sensitive_engine`).

    1. Split *content* into pieces and refuse an over-quota note before minting anything.
    2. Register the catalog document (reconciling onto an existing (collection, title) row).
       Registration that yields no document is :data:`NO_CATALOG`: nothing has been written and
       nothing can be, since a note is never written ownerless.
    3. ``doc_indexer._fence_begin`` (advisory), then :func:`write_note` WITHOUT the completion stamp
       (the fence stays ``indexing``): the stamp is :func:`stamp_note`'s, sent after the producer has
       fired its post-store chains (nexus-z0o2p.34).
    4. On :class:`NoteWriteError`: remove the row this call minted, but only when its manifest is
       empty (a concurrent writer's version means the row is no longer ours), or, for a row this call
       reconciled onto, put back the identity stamp it changed; a minted row whose removal fails has
       its stamp cleared instead; THEN ``_fence_fail``. The removal runs before the fence write so the
       read-then-delete window in ``rollback_minted_catalog_entry`` is not widened (nexus-z0o2p.35, M1).
       On :class:`StampRefusedError` (the engine accepted the write and refused the completion
       stamp): UNCERTAIN with ``stamp_refused`` set, and NO ``_fence_fail``: the writer's rule
       leaves the fence ``indexing``, and a stamp the engine refused is never flipped to failed; the refusal was recorded by
       :func:`write_note`, and nothing is rolled back.
       On :class:`LandedUnconfirmedError` (the manifest shows the note, the resend failed): UNCERTAIN
       and NO ``_fence_fail``: the note landed whole and the fence is already ``indexing`` (M2).
       On any other :class:`~nexus.catalog.store_hook.ManifestVerifyUncertainError`, or a landed
       note the fence could not be told about: ``_fence_fail`` and nothing else, since the note may
       exist.
       On any other exception: remove a minted row (or restore the stamp), ``_fence_fail``, re-raise.

    *entity_key* (RDR-147 Step 1, nexus-fai28) is the caller's entity key for the document. It is
    stamped into the catalog document's ``meta`` and never into a chunk's metadata (RDR-236). With
    none, a collection whose ``entity.collections`` pattern matches the whole title stamps the title
    (:func:`nexus.entity_keys.resolve_put_key`); a ``code__`` collection never stamps a title, and an
    explicit key on one raises ``ValueError``.

    *collection* is the full T3 collection name. Raises ``PutOversizedError`` for an over-quota
    note, ``ValueError`` for empty *content*, a bad ``ttl_days`` or an *entity_key* the put refuses
    (:func:`nexus.entity_keys.check_explicit_key`), and
    :class:`~nexus.errors.NoteUriEngineTooOldError` when the serving engine is below
    ``NOTE_URI_MIN_ENGINE_VERSION``, all before any side effect.
    """
    from nexus.catalog import store_hook as sh  # noqa: PLC0415 — module attribute lookup at call time: callers and tests patch these names

    if ttl_days is not None and ttl_days <= 0:
        raise ValueError(
            f"ttl_days={ttl_days} is invalid: omit the argument or pass None for a permanent entry "
            "— ttl_days must be a positive integer number of days (0 does NOT mean permanent; None does)")
    refuse_ttl_over_cap(ttl_days)
    if not content:
        raise ValueError("put_note: 'content' is required (an empty note has nothing to store)")
    # The entity key (RDR-147 Step 1, nexus-fai28), resolved with the other argument checks: BEFORE
    # any engine call, register or write, and outside the register's swallow below. An explicit key the
    # put refuses (a code__ collection, a control character, over 256 characters) raises ValueError
    # here with nothing touched, and a config that does not load (a bad entity.collections regex)
    # is the operator's to fix, not a "catalog registration failed".
    from nexus.entity_keys import resolve_put_key  # noqa: PLC0415 — deferred: reads config, only a put needs it

    resolved_key = resolve_put_key(collection=collection, title=title, explicit=entity_key)
    # RDR-231 (nexus-bivz3.13): refuse a note write the serving engine cannot hold, BEFORE any engine
    # call: the piece split and the size check resolve the collection row, and the register and the
    # T3 write follow. Raised to the caller on purpose: the register below sits in an `except
    # Exception` (and store_hook's own hook swallows every error into NO_CATALOG), so a check placed
    # inside either would be turned into "could not catalog". Every note writer reaches this function
    # (MCP store_put, nx store put, nx memory promote, the recovery-bundle import); the exporter's
    # import_collection has its own check, once its header names a note target. Not covered, on purpose: aspect and highlight
    # upserts (no unique key on source_uri; the backfill leaves nx-note:// rows as they are and they join
    # the note once it is backfilled) and reads (find_ids_by_title, aspect_sql), which write nothing.
    from nexus.db.serving_engine_version import require_note_uri_engine  # noqa: PLC0415 — deferred: leaf probe module, rare/branch-local

    require_note_uri_engine()
    pieces = sh.note_pieces(content, collection)
    first_chash, manifest_metadatas = sh.note_manifest_metadata(pieces)
    sh.raise_if_oversized(content, doc_id=first_chash, collection=collection)
    out = PutNoteOutcome(
        status=NO_CATALOG, collection=collection, pieces=pieces, manifest_metadatas=manifest_metadatas,
        chunk_ids=[m.get("chunk_text_hash", "") for m in manifest_metadatas])

    pre_call: dict[str, Any] = {}
    cause: dict[str, Any] = {}
    # RDR-229 P3.1 (nexus-p2m1x.17): the engine refuses a document registered under a collection that has
    # no registry row (422 unregistered_collection). This function registers the document BEFORE the
    # combined write below, which is what used to register the collection, so a note put into a new
    # collection failed at the catalog step ("could not catalog"). Register the collection first, through
    # the registrar the combined write registers with (so the write finds it registered and does not
    # register it a second time). The step is best effort, so every failure surface after it is the one
    # it always was: a failure it cannot name is left to the catalog hook, which fails the same way, and a
    # refusal the client raises before it sends anything (an off-profile model, a retired name, a missing
    # Voyage key) is held, to be raised by the write as before when the document registers, and reported as
    # that refusal when it does not (a new collection, whose registration the refusal stopped).
    registration_refusal = _register_collection_first(collection)
    try:
        out.catalog_doc_id, out.minted = sh.catalog_store_hook_tracked(
            title=title, doc_id=first_chash, collection_name=collection, pre_call_doc_id_out=pre_call,
            error_out=cause, tags=tags, category=category, ttl_days=ttl_days, source_agent=source_agent,
            entity_key=resolved_key, **({"sensitive": True} if sensitive else {}))
    except Exception as exc:  # noqa: BLE001 — boundary catch; failure surfaced via log.warning and the NO_CATALOG outcome
        cause.update(note_cause(exc))
        _log.warning(
            "catalog_store_hook_failed", doc_id=first_chash, collection=collection,
            **_stack_unless_anticipated(exc))
    if not out.catalog_doc_id and registration_refusal is not None:
        out.status, out.reason, out.refusal = NOT_LANDED, str(registration_refusal), REFUSED_BY_CLIENT
        _log.warning(
            "store_put_note_write_failed", doc_id=out.doc_id, catalog_doc_id="", collection=collection,
            manifest_empty=True, refusal=out.refusal, error=out.reason[:300],
            cause_chain=_cause_chain(registration_refusal))
        return out
    if not out.catalog_doc_id:
        # catalog_store_hook_tracked swallows every exception into ("", False) and hands the cause back
        # through error_out: a caller that only said "catalog registration failed" left the operator
        # to find it in a log.
        out.reason = f"catalog registration failed: {cause.get('error') or 'no cause was reported'}"
        out.boot_floor = cause.get("boot_floor")
        return out

    from nexus.doc_indexer import _fence_begin, _fence_fail  # noqa: PLC0415 — deferred import; tests patch these names

    doc = out.catalog_doc_id
    if sensitive and not out.minted:
        # A document this call resolved instead of minting was never registered with the flag.
        # Raised outside the swallow above: a document that is not protected must not be written to.
        from nexus.catalog.factory import make_catalog_writer  # noqa: PLC0415 — deferred: only a flagged put needs it
        from nexus.sensitive_write import raise_flag  # noqa: PLC0415 — deferred: only a flagged put needs it

        flag_writer = make_catalog_writer()
        try:
            raise_flag(flag_writer, doc, what="store put --sensitive")
        except Exception:
            sh.restore_pre_call_stamp(
                doc, pre_call.get("doc_id", ""), out.doc_id, pre_call.get("note_meta"),
                pre_call.get("note_meta_stamped"))
            raise
        finally:
            flag_writer.close()
    if not sensitive and not out.minted:
        # RDR-243 (fix round 2): a re-put onto a note the catalog flags sensitive (``nx catalog sensitive``, or an
        # earlier ``--sensitive`` put) must not embed its text with Voyage unacknowledged. A note this call
        # minted cannot be flagged yet. Raised outside the swallow above, with the identity stamp put back, like
        # the flag-raise refusal; a catalog that cannot answer reads as sensitive.
        from nexus.sensitive_write import ExternalEmbedderRefusedError, catalog_sensitive, is_external_embedder  # noqa: PLC0415 — deferred: only a re-put needs it

        if is_external_embedder(collection) and catalog_sensitive(doc):
            sh.restore_pre_call_stamp(
                doc, pre_call.get("doc_id", ""), out.doc_id, pre_call.get("note_meta"),
                pre_call.get("note_meta_stamped"))
            # Worded for every caller of this function (nx store put, nx memory promote, MCP store_put, nx catalog
            # import): only the first and last take --ack-external-embedder, so the text names them and says the
            # others cannot accept Voyage. The way out every caller has is a local-embedder (bge) collection.
            raise ExternalEmbedderRefusedError(
                f"note write refused: note {doc} is sensitive in the catalog and {collection} embeds with Voyage AI, "
                f"which would send its text off this machine. Nothing was written. Put the note into a "
                f"local-embedder (bge) collection. To accept Voyage, use nx store put --sensitive "
                f"--ack-external-embedder or nx catalog import --ack-external-embedder; nx memory promote and MCP "
                f"store_put have no way to accept it.")
    content_hash = sh.note_content_hash(content, manifest_metadatas)
    _fence_begin(doc, content_hash, collection)
    try:
        write = write_note(
            catalog_doc_id=doc, collection=collection, pieces=pieces, content_hash=content_hash,
            title=title, tags=tags, category=category,
            source_agent=source_agent, ttl_days=ttl_days, content_type=content_type, cat=cat,
            stamp=False)
    except StampRefusedError as exc:
        # The writer's rule: a refused stamp leaves the fence `indexing` (no _fence_fail); it is
        # recorded and reported as unknown.
        out.status, out.reason = UNCERTAIN, str(exc)
        out.stamp_refused, out.stamp_detail = True, exc.detail
        _log.warning(
            "store_put_stamp_refused", doc_id=out.doc_id, catalog_doc_id=doc, collection=collection,
            error=out.reason[:300])
        return out
    except ManifestVerifyUncertainError as exc:
        out.status, out.reason = UNCERTAIN, str(exc)
        if not isinstance(exc, LandedUnconfirmedError):
            # The manifest showing the note means it landed whole and owned; the fence is already
            # 'indexing' (the write carries no stamp), so there is nothing to record (M2).
            _fence_fail(doc, out.reason)
        # No traceback for an anticipated failure, like the NOT_LANDED line below: the CLI prints
        # these warnings to the operator's terminal and the caller words the outcome itself. The
        # cause chain keeps what the traceback carried for a reader of the log. A failure nothing
        # here expects (a TypeError settled as "in flight") keeps its stack.
        _log.warning(
            "store_put_manifest_verify_uncertain", doc_id=out.doc_id, catalog_doc_id=doc,
            collection=collection, error=out.reason[:300], cause_chain=_cause_chain(exc),
            **_stack_unless_anticipated(exc))
        return out
    except NoteWriteError as exc:
        out.status, out.reason, out.refusal = NOT_LANDED, exc.reason, exc.refusal
        out.key_refused = find_chunk_key_refusal(exc) is not None
        # No exc_info: a definitive refusal is a normal outcome the caller words itself (the CLI
        # prints this line to the operator's terminal), and the reason names what was refused. The
        # cause chain keeps what the traceback carried for a reader of the log.
        _log.warning(
            "store_put_note_write_failed", doc_id=out.doc_id, catalog_doc_id=doc,
            collection=collection, manifest_empty=exc.manifest_empty, refusal=exc.refusal,
            error=out.reason[:300], cause_chain=_cause_chain(exc))
        # The minted row goes FIRST (M1): rollback_minted_catalog_entry reads the manifest and then
        # deletes the document unconditionally, and every call between the read and the delete is a
        # window for a concurrent writer of the same (collection, title) to land its note on the row
        # about to be deleted. The fence is failed after (Decision 5 keeps both).
        if out.minted and exc.manifest_empty:
            if not sh.rollback_minted_catalog_entry(doc, original_error=out.reason):
                # The row this call minted could not be removed and survives with meta.doc_id naming
                # the first chash of a chunk that was never written: clear it (a minted row had no
                # prior identity), or live_note_chashes treats it as a manifest-less note.
                sh.restore_pre_call_stamp(
                    doc, "", out.doc_id, pre_call.get("note_meta"), pre_call.get("note_meta_stamped"))
        elif not out.minted:
            sh.restore_pre_call_stamp(
                doc, pre_call.get("doc_id", ""), out.doc_id, pre_call.get("note_meta"),
                pre_call.get("note_meta_stamped"))
        _fence_fail(doc, out.reason)
        return out
    except Exception as exc:
        if out.minted:
            if not sh.rollback_minted_catalog_entry(doc, original_error=str(exc)):
                sh.restore_pre_call_stamp(
                    doc, "", out.doc_id, pre_call.get("note_meta"), pre_call.get("note_meta_stamped"))
        else:
            sh.restore_pre_call_stamp(
                doc, pre_call.get("doc_id", ""), out.doc_id, pre_call.get("note_meta"),
                pre_call.get("note_meta_stamped"))
        _fence_fail(doc, str(exc))
        raise
    out.status, out.write = STORED, write
    out.stamp_pending, out.content_hash = True, content_hash
    _warn_if_sweep_skipped(out, write)
    return out


#: How many removed chashes the one-line report spells out; the count says the rest.
SUPERSEDED_CHASHES_SHOWN = 3


def superseded_line(outcome: PutNoteOutcome) -> str | None:
    """The line ``store_put`` and ``nx store put`` add when a re-put superseded chunks (RDR-192 Step 13).

    Two shapes, never both, and ``None`` when neither applies (a first put, an identical re-put, a
    dropped chunk the engine's sweep kept because another document owns it or because a live
    note's identity names it, the sweep's retained notes guard), so those read exactly as before:

    * the sweep removed chunks: ``Superseded: N chunk(s) removed: [<chash>, ...]`` names what the
      engine's sweep DELETED in the note's own write, at most :data:`SUPERSEDED_CHASHES_SHOWN` of them,
      then ``(and M more)``. An engine that predates ``swept_chashes`` gives the count only. The count
      is the engine's own ``swept``, exact whatever its cap on the list. A chunk either guard kept is
      not in it.
    * the sweep did not finish (``sweep_skipped``: a gate or statement timeout, or a failed delete):
      ``Superseded: the sweep did not finish; ...`` says the replaced chunks were NOT removed. They stay
      in T3, hidden by ``live(c)`` unless another document owns them. The line promises that and no
      more: the engine reaper collects them only once they have been ownerless for its grace and the
      collection passes the reaper's census and floor, and a genuine legacy note in the collection
      refuses the collection (RDR-192 Step 9, Step 11), so it says "later, once the collection
      passes", never "later" alone. ``up to N`` is the manifest's drop list, an upper bound: the sweep
      never ran, so which of those another document owns is not known. When the engine could not read
      the previous manifest (``before_read_failed``) there is no list, and the line says which chunks
      this put replaced is not known: an identical re-put replaced none, so "the replaced chunks were
      not removed" would claim a removal that was never owed. A drop list KNOWN to be empty leaves
      nothing behind and no line.
    """
    write = outcome.write
    if write is None:
        return None
    if write.sweep_skipped > 0 and write.dropped_chashes != []:
        n = len(write.dropped_chashes) if write.dropped_chashes else 0
        what = (f"up to {n} replaced chunk{' was' if n == 1 else 's were'} not removed" if n
                else "which chunks this put replaced is not known, and any that were replaced were not removed")
        return (f"Superseded: the sweep did not finish; {what}. Those no other document owns are "
                "hidden from search; the engine reaper collects them later, once the collection "
                "passes its census and floor.")
    if write.swept <= 0:
        return None
    count = write.swept
    head = f"Superseded: {count} chunk{'' if count == 1 else 's'} removed"
    if not write.swept_chashes:
        return head
    shown = write.swept_chashes[:SUPERSEDED_CHASHES_SHOWN]
    more = count - len(shown)
    return f"{head}: [{', '.join(shown)}]" + (f" (and {more} more)" if more > 0 else "")


def stamp_note(outcome: PutNoteOutcome, *, cat: Any = None) -> PutNoteOutcome:
    """Send the completion stamp of a note :func:`put_note` STORED, AFTER its post-store chains.

    Every producer calls this once, after :func:`fire_note_chains` (RDR-223, nexus-z0o2p.34). An
    outcome with no stamp pending (one that did not store, or one already stamped) is returned as it
    is. Otherwise the stamp is :func:`~nexus.catalog.multi_batch_write.complete_document` (retried
    like every idempotent request) against the note's manifest ROW count, and *outcome* is updated
    in place and returned:

    * stamped: still :data:`STORED`, ``write.completed`` is True;
    * refused by the engine: :data:`UNCERTAIN` with ``stamp_refused`` and ``stamp_detail``, the
      refusal recorded for the record-level summary, exactly as a refusal that rode the write was;
    * failed any other way (a transport error, an engine with no fence route): :data:`UNCERTAIN`
      with ``unstamped``.

    Neither failure fails the fence: the document stays ``indexing`` (the writer's rule), so the next
    put of the note redoes the write and fires the chains again, and nothing is rolled back (the note
    is whole and owned).
    """
    if outcome.status != STORED or not outcome.stamp_pending:
        return outcome
    doc = outcome.catalog_doc_id
    rows = len(outcome.write.chunk_ids) if outcome.write is not None else len(outcome.chunk_ids)
    owns_cat = cat is None
    try:
        if owns_cat:
            from nexus.catalog.factory import make_catalog_writer  # noqa: PLC0415 — deferred to avoid circular import at module load

            cat = make_catalog_writer()
        complete_document(cat, doc_id=doc, content_hash=outcome.content_hash, manifest_rows=rows)
    except IndexRunVerifyRefused as exc:
        refused = _stamp_refused(doc, outcome.collection, exc)
        outcome.status, outcome.reason = UNCERTAIN, str(refused)
        outcome.stamp_refused, outcome.stamp_detail = True, refused.detail
        _log.warning(
            "store_put_stamp_refused", doc_id=outcome.doc_id, catalog_doc_id=doc,
            collection=outcome.collection, error=outcome.reason[:300])
        return outcome
    except Exception as exc:  # noqa: BLE001 — the note is stored; only its stamp failed, and the fence is left as the write left it
        outcome.status, outcome.unstamped = UNCERTAIN, True
        outcome.reason = f"the completion stamp failed: {exc}"
        _log.warning(
            "store_put_stamp_failed", doc_id=outcome.doc_id, catalog_doc_id=doc,
            collection=outcome.collection, error=outcome.reason[:300], cause_chain=_cause_chain(exc),
            **_stack_unless_anticipated(exc))
        return outcome
    finally:
        if owns_cat:
            try:
                cat.close()
            except Exception:  # noqa: BLE001 — best-effort handle cleanup
                pass
    outcome.stamp_pending = False
    if outcome.write is not None:
        outcome.write.completed = True
    return outcome


def _warn_if_sweep_skipped(out: PutNoteOutcome, write: NoteWriteResult) -> None:
    """Say so when the engine's post-commit sweep of what a supersede dropped errored.

    ``sweep_skipped`` is the engine's ``errored`` flag for the note's sweep: the dropped chunks then
    stay in T3, hidden by live(c) until the reaper finds them, and nothing else reports it (the client
    reap this replaced logged its own failure). ``swept`` below the drop count with no error is a chunk
    another document owns, kept by design, so it is not a warning.
    """
    if not write.sweep_skipped:
        return
    _log.warning(
        "note_sweep_skipped", doc_id=out.doc_id, catalog_doc_id=out.catalog_doc_id,
        collection=out.collection, swept=write.swept, sweep_skipped=write.sweep_skipped,
        dropped=len(write.dropped_chashes or []))


# ── the words and the firing every producer shares ───────────────────────────


def _clause(text: str) -> str:
    """*text* without its closing full stop, for a reason a sentence of ours adds its own stop to: a reason
    that already ends in one used to print as ``..``."""
    return text.rstrip().rstrip(".")


def _sentence(text: str) -> str:
    """*text* ended with a full stop, so a reason that does not end in one still reads as a sentence."""
    text = text.rstrip()
    return text if text.endswith((".", "!", "?")) else text + "."


#: What put_note's own bookkeeping can leave even when no chunk or manifest row changed: it began the
#: index-run fence before the refused write and failed it after, so a note that was complete before a
#: re-put reads ``failed`` until a write succeeds (the content itself is untouched and readable).
_FAILED_STATE = " If the note was stored before, its index state may read 'failed' until a write succeeds."


def failure_message(outcome: PutNoteOutcome, *, subject: str, check: str = "", surface: str = "cli") -> str | None:
    """The one wording of a note write that did not store, or ``None`` when it stored.

    Every producer of a note (``nx store put``, ``nx memory promote``, the recovery import and MCP
    ``store_put``) used to word each outcome itself and the four copies drifted. They now add only what
    is theirs: a prefix (``Error: store_put: ``), a suffix (promote's "The T2 entry is unchanged.") and
    *subject*, how they name the note (``notes.md``, ``content``, ``'title'``). *check* is how the
    operator looks for a note that may have landed (``nx store list``, ``store_get``).

    The message table:

    ====================================  ============================================================
    outcome                               says
    ====================================  ============================================================
    NO_CATALOG                            could not catalog, nothing written, and the cause
    NO_CATALOG, engine boot floor         could not catalog; the engine is serving migration-only,
                                          what it waits for, and when to try again (the CLI says run the
                                          command again, MCP says call the tool again: *surface*); nothing
                                          written
    NOT_LANDED, refused by the client     the client's own reason FIRST (it carries the remedy), then
                                          that the note was not written and its chunks and manifest are
                                          unchanged, and to run it again once fixed, and that a note
                                          stored before may read index state 'failed' until a write
                                          succeeds. Never "retry is safe" (a retry fails the same way
                                          until the operator acts), "no chunk was left behind" or
                                          "could not catalog"
    NOT_LANDED, connection never made     could not store; the engine could not be reached, the note was
                                          not written and its chunks and manifest are unchanged (same
                                          index-state sentence); retry once it is running
    NOT_LANDED, refused by the engine     could not store; not stored, no chunk left behind, earlier
                                          version unchanged, metadata-refresh qualifier, retry is safe
    NOT_LANDED, engine refused the        could not store; the keys refused, each with where its value
    chunk keys (``key_refused``)          lives instead; the engine reported the request refused, a retry
                                          is refused the same way, upgrade the nx client or report it. No "retry is
                                          safe" and no claim about what the request left behind (the
                                          engine has not shown that yet)
    UNCERTAIN, in flight                  could not confirm it landed; nothing rolled back; may already
                                          have succeeded; check before retrying
    UNCERTAIN, stamp refused              wrote it and the engine accepted it but refused to stamp it
                                          complete; stays 'indexing'; nothing rolled back
    UNCERTAIN, landed but unstamped       wrote it, the document was not stamped complete; stays
                                          'indexing'; nothing rolled back; a retry is an idempotent
                                          re-write
    any other status                      unrecognised state; nothing confirmed stored
    ====================================  ============================================================

    The metadata-refresh qualifier ("chunks whose text was already stored may have had their metadata
    refreshed") appears only where it can be true: a refresh commits inside a request the engine
    received, so it is the engine-refusal row's alone.
    """
    if outcome.status == STORED:
        return None
    col, doc_id, reason = outcome.collection, outcome.doc_id, outcome.reason
    if outcome.status == NO_CATALOG and outcome.boot_floor is not None:
        # The engine is serving migration-only (nexus-p2m1x.35): its own wording for the caller's *surface* ("cli" or "mcp"), not
        # the HTTP error it arrived as.
        floor = EngineBootFloorError(outcome.boot_floor.missing, surface)
        return (
            f"could not catalog {subject} in {col}: {floor} Nothing was written: a note is written "
            "together with its catalog entry, never without one.")
    if outcome.status == NO_CATALOG:
        return (
            f"could not catalog {subject} in {col}: {_clause(reason)}. Nothing was written: a note is written "
            "together with its catalog entry, never without one.")
    if outcome.status == NOT_LANDED:
        if outcome.refusal == REFUSED_BY_CLIENT:
            return (
                f"{_sentence(reason)} The note was not written and its chunks and manifest are "
                f"unchanged; run the command again once that is fixed.{_FAILED_STATE}")
        if outcome.refusal == REFUSED_UNREACHABLE:
            return (
                f"could not store {subject} in {col}: {_clause(reason)}. The engine could not be reached, so "
                f"the note was not written and its chunks and manifest are unchanged; retry once it is "
                f"running.{_FAILED_STATE}")
        if outcome.key_refused:
            # The engine refused the chunk keys (nexus-6pfgb.66). The reason already says what was refused, that
            # the same write is refused again and what to do; no "retry is safe", and no claim about what the
            # request left behind: the engine has not shown that yet, so this says only that it reported refusal.
            return f"could not store {subject} in {col}: {_clause(reason)}.{_FAILED_STATE}"
        return (
            f"could not store {subject} in {col}: {_clause(reason)}. The note was not stored: its chunks and "
            "its catalog entry go in one request, so no chunk was left behind and any earlier version "
            "of the note is unchanged (chunks whose text was already stored may have had their "
            "metadata refreshed); retry is safe.")
    if outcome.status == UNCERTAIN:
        if outcome.stamp_refused:
            return (
                f"wrote {doc_id} to {col} and the engine accepted the write, but it refused to stamp "
                f"the document complete ({outcome.stamp_detail}). The document stays 'indexing'. "
                "Nothing was rolled back; a retry is an idempotent re-write.")
        if outcome.unstamped:
            return (
                f"wrote {doc_id} to {col}, but the document was not stamped complete. "
                "The document stays 'indexing'. Nothing was rolled back; a retry is an idempotent re-write.")
        look = f"check with {check}" if check else "look for the note in the store"
        return (
            f"could not confirm that {subject} landed in {col}: {_clause(reason)}. Nothing was rolled back: the "
            f"write may already have succeeded; {look} before retrying (a retry is an idempotent "
            "re-write either way).")
    return (
        f"the write of {subject} to {col} ended in an unrecognised state ({outcome.status!r}); nothing "
        "was confirmed stored.")


def fire_note_chains(outcome: PutNoteOutcome, content: str, *, hooks: Any = None) -> None:
    """Fire the three post-store chains for a note :func:`put_note` STORED, the one way.

    The sequence MCP ``store_put`` established (RDR-223 P2.2, nexus-z0o2p.12) and ``nx store put``,
    ``nx memory promote`` and the recovery import each hand-copied: ``fire_single`` per piece, one
    ``fire_batch`` over every piece, and ``fire_document`` once with the whole *content*, carrying the
    CATALOG tumbler (nexus-w8lg1: the aspect queue's composite FK), never a chunk id. The manifest
    rode the write request, so the batch chain skips the manifest hook, the same skip the flush-grain
    combined write makes. Per-hook failures are isolated by the registry. The completion stamp is NOT
    sent here: the producer calls :func:`stamp_note` after this returns, so a kill in a chain leaves
    the fence ``indexing`` (nexus-z0o2p.34).

    *hooks* is the caller's registry (MCP keeps a process-local one); without it a default registry is
    built, as every CLI path did. Only a stored note fires: any other *outcome* raises ``ValueError``
    before a hook runs, so a producer cannot fire for a write that did not land.
    """
    if outcome.status != STORED:
        raise ValueError(
            f"fire_note_chains: only a stored note fires its chains, this one is {outcome.status!r}")
    from nexus.mcp_infra import manifest_write_batch_hook  # noqa: PLC0415 — deferred: mcp_infra imports back into catalog code

    if hooks is None:
        from nexus.hook_registry import HookRegistry, install_default_hooks  # noqa: PLC0415 — deferred to avoid an import cycle and CLI startup cost

        hooks = HookRegistry()
        install_default_hooks(hooks)
    col, pieces, doc_ids = outcome.collection, outcome.pieces, outcome.chunk_ids
    for piece_id, piece in zip(doc_ids, pieces, strict=True):
        hooks.fire_single(piece_id, col, piece)
    hooks.fire_batch(
        doc_ids, col, pieces, None, outcome.manifest_metadatas,
        catalog_doc_id=outcome.catalog_doc_id, skip_hooks={manifest_write_batch_hook},
    )
    hooks.fire_document(doc_ids[0], col, content, doc_id=outcome.catalog_doc_id)
