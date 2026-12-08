# SPDX-License-Identifier: AGPL-3.0-or-later
"""In-memory twin of the engine's ``/v1/pipeline`` surface (RDR-186 .16; moved to ``src`` by RDR-223).

The streaming PDF pipeline buffers its pages and chunks through the engine's ``nexus.pdf_pipeline``
/ ``pdf_pages`` / ``pdf_chunks`` tables. Two kinds of caller need the same buffer without an engine:
the stage tests, which exercise the REAL ``HttpPipelineDB`` client (buffering, read-your-writes
flushing, tri-state embedding wire mapping) against this twin, and a PDF DRY RUN (``nx index pdf
--dry-run``), which previews extraction and chunking and must send the engine nothing at all. A dry
run that used the engine's buffer would create, flag and delete a row keyed by the same (hash,
collection, path) as a real run of that file. :func:`make_in_memory_pipeline_db` is the dry run's
buffer, and the sibling of :class:`~nexus.db.inmemory_vector_store.InMemoryVectorClient`.

The twin mirrors the Java ``PipelineHandler`` + ``PipelineRepository`` semantics: create
created/resuming/skip with the 5-minute staleness rule, page REPLACE upserts, chunk IGNORE inserts,
uploadable = embedding-present (the ``b""`` service sentinel counts) and not yet uploaded. The
authoritative server contract is pinned by the Java ``PipelineHandlerTest``;
``tests/db/test_pipeline_fake_engine_parity.py`` keeps this twin honest against the same scenarios.

nexus-edjmu (pipeline-002-per-row-identity.xml): a row is one RUN of one
document, identity ``pipeline_id``, unique on (content_hash, collection_id,
pdf_path) (``idx_pdf_pipeline_id_uq``; RDR-229 P4.1 step 4 drops the ``collection``
column and with it the name-keyed UNIQUE and CHECK, vectors-094). The twin models the changelog head, and vectors-094 is held
from release (``scripts/release-holds.txt``): until it ships, a deployed engine still has the name column and reports
``pdf_pipeline_document_uq`` and ``pdf_pipeline_collection_id_check`` on a refusal. Accept and refuse decisions are the same,
because the registry maps names to ids one to one; only the constraint name in the error differs; pages and chunks are keyed on (pipeline_id, idx) and carry no
content_hash. Every route after ``/create`` names a row by ``pipeline_id``
or by ``content_hash`` narrowed by ``collection``/``pdf_path``; a hash-only
caller lands on the hash's ``keyed_by='content_hash'`` row only, never a
document row (see ``PipelineRepository.resolve``). ``/create`` without ``identity`` runs the
pipeline-001 one-row-per-hash algorithm verbatim (what a client older than
this engine sends); ``identity="document"`` keys on the document and resets
a leftover completed row instead of skipping it.

``clock`` is injectable for staleness tests (fixed clocks per house rule).
"""
from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Callable

import httpx

from nexus.db.engine_reasons import UNREGISTERED_COLLECTION_REASON
from nexus.db.fake_engine.constraints import (
    CHECK, FOREIGN_KEY, UNIQUE, ConstraintLedger, ConstraintViolation, key, require_not_null,
)
from nexus.db.http_pipeline_client import STALE_THRESHOLD, HttpPipelineDB


class _AnyCollection:
    """The explicit waiver of the registry: every label is accepted and each gets an id on first sight."""

    def __repr__(self) -> str:
        return "ANY_COLLECTION"


#: Pass as ``registered_collections=`` to waive the registry. The only caller that may is the PDF dry-run buffer
#: (``pipeline_stages.pipeline_index_pdf``), which must send the engine nothing and so has no registry to read. Any
#: other twin takes the registry its real writers registered into, and refuses a label outside it 422.
ANY_COLLECTION = _AnyCollection()

#: The tenant name of the single tenant the twin stands for, as the 422 body carries it.
TENANT = "in-memory"

_PROGRESS_FIELDS = {
    "total_pages", "pages_extracted", "chunks_created", "chunks_embedded", "chunks_uploaded",
}

# The columns the engine's tables declare NOT NULL, read from the changelogs by
# ``tests/_engine_constraint_scan.py`` and held to :data:`CONSTRAINTS` by
# ``tests/db/test_fake_engine_constraint_parity.py``.
_PIPELINE_NOT_NULL = (
    "content_hash", "pdf_path", "pages_extracted", "chunks_uploaded", "status", "error",
    "extraction_meta", "started_at", "updated_at", "keyed_by", "run_epoch",
)
_PAGE_NOT_NULL = ("pipeline_id", "page_index", "page_text", "metadata_json", "created_at")
_CHUNK_NOT_NULL = ("pipeline_id", "chunk_index", "chunk_text", "chunk_id", "metadata_json", "uploaded", "created_at")

_PIPELINE = "pdf_pipeline"
#: the id-keyed document uniqueness: the unique index ``IdUniqueIndexPass`` builds for pdf_pipeline (``ArbiterTwins``)
PIPELINE_DOCUMENT_UQ = "idx_pdf_pipeline_id_uq"
_PAGES = "pdf_pages"
_CHUNKS = "pdf_chunks"


def _ledger() -> ConstraintLedger:
    enforced: dict[str, str] = {}
    waived: dict[str, str] = {}
    defines: dict[str, str] = {}
    for table, columns in ((_PIPELINE, _PIPELINE_NOT_NULL), (_PAGES, _PAGE_NOT_NULL), (_CHUNKS, _CHUNK_NOT_NULL)):
        for column in columns:
            enforced[key(table, "notnull", column)] = "a row with None in the column is refused 23502"
        waived[key(table, "notnull", "tenant_id")] = "the fake is one tenant: rows carry no tenant_id"

    def enforce(table: str, kind: str, name: str, does: str, definition: str) -> None:
        enforced[key(table, kind, name)] = does
        defines[key(table, kind, name)] = definition

    fk = "FOREIGN KEY (tenant_id, pipeline_id) REFERENCES nexus.pdf_pipeline (tenant_id, pipeline_id) ON DELETE CASCADE"
    enforce(_PIPELINE, "pk", "pdf_pipeline_pk", "pipeline_id is the row's key; an insert under a live id is refused 23505",
            "PRIMARY KEY (tenant_id, pipeline_id)")
    enforce(_PIPELINE, "unique_index", PIPELINE_DOCUMENT_UQ,
            "a second row for one (content_hash, collection_id, pdf_path) is refused 23505; the index IdUniqueIndexPass builds "
            "(ArbiterTwins) replaces the name-keyed pdf_pipeline_document_uq that vectors-094 step 4 drops with the column; the changelog "
            "head is modelled, and vectors-094 is held from release (scripts/release-holds.txt), so a deployed engine still reports "
            "pdf_pipeline_document_uq (and pdf_pipeline_collection_id_check) by name: same accept/refuse, another constraint name",
            "(tenant_id, content_hash, collection_id, pdf_path)")
    enforce(_PIPELINE, "unique_index", "pdf_pipeline_legacy_uq", "a second legacy-keyed row for one content_hash is refused 23505",
            "(tenant_id, content_hash) WHERE keyed_by = 'content_hash'")
    enforce(_PIPELINE, "check", "pdf_pipeline_keyed_by_chk", "keyed_by outside ('content_hash', 'document') is refused 23514",
            "CHECK (keyed_by IN ('content_hash', 'document'))")
    enforce(_PIPELINE, "check", "pdf_pipeline_collection_id_not_null",
            "a row with no collection_id is refused 23514, the ('', NULL) row included (RDR-229 P4.1 A1, vectors-088; NOT VALID "
            "binds every new row)",
            "CHECK (collection_id IS NOT NULL) NOT VALID")
    enforce(_PAGES, "pk", "pdf_pages_pk", "one row per (pipeline_id, page_index): a write of the same page replaces it",
            "PRIMARY KEY (tenant_id, pipeline_id, page_index)")
    enforce(_CHUNKS, "pk", "pdf_chunks_pk", "one row per (pipeline_id, chunk_index): a write of the same chunk is ignored",
            "PRIMARY KEY (tenant_id, pipeline_id, chunk_index)")
    enforce(_PAGES, "fk", "pdf_pages_pipeline_fk", "a page naming no pipeline row is refused 23503; deleting the run cascades", fk)
    enforce(_CHUNKS, "fk", "pdf_chunks_pipeline_fk", "a chunk naming no pipeline row is refused 23503; deleting the run cascades", fk)
    return ConstraintLedger("InMemoryPipelineEngine", (_PIPELINE, _PAGES, _CHUNKS), enforced, waived, defines)


def _strip_nul(text: str) -> str:
    """``PgVectorRepository.stripNul``: Postgres ``text`` cannot hold ``0x00`` (SQLSTATE 22021)."""
    return text.replace("\x00", "")


def _metadata(value: object) -> str:
    """``stripNul(meta instanceof String s ? s : "{}")``: anything but a string (a missing key, an explicit null) is ``{}``."""
    return _strip_nul(value) if isinstance(value, str) else "{}"


def _is_int(value: object) -> bool:
    """``instanceof Number`` on the Java side: a JSON number, never a bool or a string."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class _StaleRun(Exception):
    """Fake-engine twin of ``PipelineStaleRunException`` (nexus-8vu8p)."""

    REMEDY = (
        "this run was taken over by a newer resume of the same document; stop "
        "without marking the row failed or clearing its WAL (the new owner "
        "holds both) and re-run the document if the new owner does not finish"
    )

    def __init__(self, pipeline_id: int, content_hash: str, run_epoch: int, current_epoch: int) -> None:
        self.pipeline_id = pipeline_id
        self.content_hash = content_hash
        self.run_epoch = run_epoch
        self.current_epoch = current_epoch
        super().__init__(
            f"pipeline_id={pipeline_id} (content_hash={content_hash}) is at run_epoch "
            f"{current_epoch}, this write carried {run_epoch} — {self.REMEDY}"
        )


class _DataException(Exception):
    """A class-22 data exception (22021, a NUL in a text column): the engine answers it 422 with the SQLSTATE only."""

    def __init__(self, sqlstate: str) -> None:
        self.sqlstate = sqlstate
        super().__init__(f"unrepresentable data rejected by the database ({sqlstate})")


class _Unregistered(Exception):
    """Fake-engine twin of ``UnregisteredCollectionException``: the 422 a write to a collection with no registry row gets."""

    def __init__(self, collection: str) -> None:
        self.collection = collection
        super().__init__(f"collection '{collection}' is not registered for tenant '{TENANT}' "
                         "\u2014 register it first via POST /v1/catalog/collections/upsert")


class _ConflictRunning(Exception):
    """Fake-engine twin of ``PipelineConflictException`` (nexus-lcmbp).

    Carries the exact fields the Java ``HttpUtil.sendTypedDbError`` 409
    body puts on the wire, so :meth:`FakePipelineEngine.handler` can mirror
    the real engine's response shape.
    """

    def __init__(self, content_hash: str, started_at: str, heartbeat_age_seconds: int, stale_threshold_seconds: int) -> None:
        self.content_hash = content_hash
        self.started_at = started_at
        self.heartbeat_age_seconds = heartbeat_age_seconds
        self.stale_threshold_seconds = stale_threshold_seconds
        # nexus-lcmbp fix-list #5: this tail must stay textually identical to
        # the "remedy" field FakePipelineEngine.handler puts on the wire below
        # (mirrors PipelineConflictException.java / HttpUtil.java staying in
        # sync on the real engine side).
        super().__init__(
            f"pipeline for content_hash={content_hash} is already running "
            f"(last heartbeat {heartbeat_age_seconds}s ago; resumable once "
            f"the heartbeat exceeds {stale_threshold_seconds}s) — "
            "wait for the resume window (retry after the heartbeat exceeds "
            "the stale threshold) or inspect the pipeline row via "
            "GET /v1/pipeline/state (engine route; requires service auth)"
        )


class InMemoryPipelineEngine:
    """Dict-backed twin of the three ``nexus.pdf_*`` tables.

    ``pipelines`` is keyed by ``pipeline_id``; ``pages``/``chunks`` by
    ``(pipeline_id, idx)``.
    """

    #: What this twin owes the engine's tables (nexus-clfse.3); ``tests/db/test_fake_engine_constraint_parity.py``.
    CONSTRAINTS: ConstraintLedger = _ledger()

    def __init__(
        self, clock: Callable[[], datetime] | None = None, *, registered_collections: Mapping[str, int] | _AnyCollection,
    ) -> None:
        """*registered_collections* is required, so nobody takes the waiver by leaving it out: the engine's registry as
        ``{label: collection_id}`` (a ``/create`` for a label not in it is refused 422 ``unregistered_collection``, as
        ``PipelineRepository.create`` does, RDR-229 P3.1), or :data:`ANY_COLLECTION` for the PDF dry-run buffer, which sends
        the engine nothing and so has no registry to read. The mapping is read, never copied: a test that registers a label
        after the twin was built is seen."""
        self.clock = clock or (lambda: datetime.now(UTC))
        self._registry = registered_collections
        self._collection_ids: dict[str, int] = {}
        #: pipeline_id -> the row's collection_id column (kept off the row dict: it is not on the wire)
        self._row_collection_id: dict[int, int | None] = {}
        self.pipelines: dict[int, dict[str, Any]] = {}
        self.pages: dict[tuple[int, int], dict[str, Any]] = {}
        self.chunks: dict[tuple[int, int], dict[str, Any]] = {}
        self._next_id = 1
        # One request at a time, as each engine request is one transaction: the PDF pipeline's
        # extractor thread writes pages while its chunker thread reads them, and an unguarded read
        # raised "dictionary changed size during iteration" (develop 2ea176075).
        self._lock = threading.RLock()

    # ── test conveniences ───────────────────────────────────────────────────

    def hashes(self) -> set[str]:
        """Every content_hash with at least one row."""
        return {r["content_hash"] for r in self.pipelines.values()}

    def rows_for(self, content_hash: str) -> list[dict[str, Any]]:
        """Every row for *content_hash*, oldest first."""
        return [r for _, r in sorted(self.pipelines.items()) if r["content_hash"] == content_hash]

    def row_for(self, content_hash: str) -> dict[str, Any]:
        """The one row for *content_hash*; asserts exactly one exists."""
        rows = self.rows_for(content_hash)
        assert len(rows) == 1, f"expected one row for {content_hash}, found {len(rows)}"
        return rows[0]

    def wal_hashes(self) -> set[str]:
        """content_hashes owning at least one page or chunk row."""
        owners = {pid for pid, _ in self.pages} | {pid for pid, _ in self.chunks}
        return {self.pipelines[pid]["content_hash"] for pid in owners if pid in self.pipelines}

    # ── resolution (PipelineRepository.resolve's twin) ──────────────────────

    def resolve(self, ref: dict) -> int | None:
        """The one row *ref* names, or ``None``: ``pipeline_id`` when given,
        else ``content_hash`` narrowed by any ``collection``/``pdf_path``
        (newest), else the bare hash's legacy (``keyed_by='content_hash'``)
        row only, never a document row."""
        pid = ref.get("pipeline_id")
        if pid not in (None, ""):
            pid = int(pid)
            return pid if pid in self.pipelines else None
        h = ref.get("content_hash")
        if not h:
            raise ValueError("'pipeline_id' or 'content_hash' is required")
        collection = ref.get("collection") or ""
        pdf_path = ref.get("pdf_path") or ""
        narrowed = bool(collection or pdf_path)
        candidates = [
            r for r in self.pipelines.values()
            if r["content_hash"] == h
            and (not collection or r["collection"] == collection)
            and (not pdf_path or r["pdf_path"] == pdf_path)
            # A bare hash names legacy rows only (an old client's own).
            and (narrowed or r["keyed_by"] == "content_hash")
        ]
        if not candidates:
            return None
        best = max(candidates, key=lambda r: (r["started_at"], r["pipeline_id"]))
        return best["pipeline_id"]

    def _lock_run(self, ref: dict) -> int | None:
        """PipelineRepository.lockRun's twin: the row, with the caller's
        ``run_epoch`` (when given) compared against the row's; a mismatch is
        a 409 stale_run and nothing is written."""
        pid = self.resolve(ref)
        if pid is None:
            return None
        epoch = ref.get("run_epoch")
        if epoch not in (None, ""):
            row = self.pipelines[pid]
            if int(epoch) != row["run_epoch"]:
                raise _StaleRun(pid, row["content_hash"], int(epoch), row["run_epoch"])
        return pid

    def _require_run(self, ref: dict) -> int:
        pid = self._lock_run(ref)
        if pid is None:
            raise ValueError(f"no pipeline row for {ref}")
        return pid

    # ── endpoint semantics ──────────────────────────────────────────────────

    # ── the engine's schema, as rows (nexus-clfse.3) ────────────────────────

    @staticmethod
    def _require_non_blank(body: dict, *names: str) -> None:
        """``PipelineRepository.requireNonBlank``: a missing, non-string or blank name is a 400."""
        for name in names:
            if not isinstance(body.get(name), str) or not body[name].strip():
                raise ValueError(f"'{name}' is required")

    def _collection_id(self, collection: str) -> int:
        """The registry id the engine stamps on a row (``CollectionRegistry.requireForWrite``): refused 422 for a label the
        registry does not hold; with no registry, each label gets an id on first sight."""
        if isinstance(self._registry, _AnyCollection):
            return self._collection_ids.setdefault(collection, len(self._collection_ids) + 1)
        if collection not in self._registry:
            raise _Unregistered(collection)
        return self._registry[collection]

    def _insert_pipeline(self, row: dict[str, Any], collection_id: int | None) -> None:
        """INSERT one ``pdf_pipeline`` row: every NOT NULL, CHECK, PRIMARY KEY and unique key of the table, in the order
        PostgreSQL evaluates them (NOT NULLs, then CHECKs, then the unique keys)."""
        require_not_null(_PIPELINE, row, _PIPELINE_NOT_NULL)
        if row["keyed_by"] not in ("content_hash", "document"):
            raise ConstraintViolation(CHECK, constraint="pdf_pipeline_keyed_by_chk", table=_PIPELINE)
        if collection_id is None:  # vectors-088: CHECK (collection_id IS NOT NULL) NOT VALID, after _check by name order
            raise ConstraintViolation(CHECK, constraint="pdf_pipeline_collection_id_not_null", table=_PIPELINE)
        pid = row["pipeline_id"]
        if pid in self.pipelines:
            raise ConstraintViolation(UNIQUE, constraint="pdf_pipeline_pk", table=_PIPELINE)
        for other_id, other in self.pipelines.items():
            if (other["content_hash"], self._row_collection_id.get(other_id), other["pdf_path"]) == (
                    row["content_hash"], collection_id, row["pdf_path"]):
                raise ConstraintViolation(UNIQUE, constraint=PIPELINE_DOCUMENT_UQ, table=_PIPELINE)
            if row["keyed_by"] == "content_hash" == other["keyed_by"] and other["content_hash"] == row["content_hash"]:
                raise ConstraintViolation(UNIQUE, constraint="pdf_pipeline_legacy_uq", table=_PIPELINE)
        self.pipelines[pid] = row
        self._row_collection_id[pid] = collection_id

    def _put_page(self, row: dict[str, Any]) -> None:
        """UPSERT one ``pdf_pages`` row (``ON CONFLICT ... DO UPDATE``: the page's key replaces)."""
        require_not_null(_PAGES, row, _PAGE_NOT_NULL)
        if row["pipeline_id"] not in self.pipelines:
            raise ConstraintViolation(FOREIGN_KEY, constraint="pdf_pages_pipeline_fk", table=_PAGES)
        self.pages[(row["pipeline_id"], row["page_index"])] = row

    def _put_chunk(self, row: dict[str, Any]) -> bool:
        """INSERT one ``pdf_chunks`` row (``ON CONFLICT DO NOTHING``): False when the key was already there."""
        require_not_null(_CHUNKS, row, _CHUNK_NOT_NULL)
        if row["pipeline_id"] not in self.pipelines:
            raise ConstraintViolation(FOREIGN_KEY, constraint="pdf_chunks_pipeline_fk", table=_CHUNKS)
        key_ = (row["pipeline_id"], row["chunk_index"])
        if key_ in self.chunks:
            return False
        self.chunks[key_] = row
        return True

    def create(self, body: dict) -> dict:
        self._require_non_blank(body, "content_hash", "pdf_path", "collection")
        h = body["content_hash"]
        identity = body.get("identity")
        if identity in (None, "content_hash"):
            document = False
        elif identity == "document":
            document = True
        else:
            raise ValueError("'identity' must be \"document\" or \"content_hash\" when present")
        # the handler's 400s come first; the registry is the repository's first read
        collection_id = self._collection_id(body["collection"])
        now_dt = self.clock()
        now = now_dt.isoformat()
        ref = (
            {"content_hash": h, "collection": body["collection"], "pdf_path": body["pdf_path"]}
            if document else {"content_hash": h}
        )
        pid = self.resolve(ref)
        if pid is None and not document:
            # No legacy row: the SAME document's document row, if any.
            pid = self.resolve({"content_hash": h, "collection": body["collection"], "pdf_path": body["pdf_path"]})
        if pid is None:
            pid = self._next_id
            self._next_id += 1
            self._insert_pipeline({
                "pipeline_id": pid,
                "content_hash": h, "pdf_path": body["pdf_path"],
                "collection": body["collection"],
                "keyed_by": "document" if document else "content_hash",
                "run_epoch": 0,
                "total_pages": None,
                "pages_extracted": 0, "chunks_created": None,
                "chunks_embedded": None, "chunks_uploaded": 0,
                "status": "running", "error": "", "extraction_meta": "",
                "started_at": now, "updated_at": now,
            }, collection_id)
            return {"status": "created", "pipeline_id": pid, "run_epoch": 0}
        row = self.pipelines[pid]
        if row["status"] == "completed":
            if not document:
                return {"status": "skip", "pipeline_id": pid, "run_epoch": row["run_epoch"]}
            # A leftover of a client that died between mark_completed and
            # delete: wipe its WAL, reset it, answer "created".
            self._delete_wal(pid)
            # A takeover: the epoch is BUMPED, never reset (a delayed write
            # from the completed run still holds the old one).
            row.update(
                status="running", keyed_by="document", total_pages=None,
                pages_extracted=0, chunks_created=None, chunks_embedded=None,
                chunks_uploaded=0, error="", extraction_meta="",
                run_epoch=row["run_epoch"] + 1,
                started_at=now, updated_at=now,
            )
            return {"status": "created", "pipeline_id": pid, "run_epoch": row["run_epoch"]}
        keyed_by = "document" if document else "content_hash"
        if row["status"] == "failed":
            row.update(status="resuming", keyed_by=keyed_by, run_epoch=row["run_epoch"] + 1, updated_at=now)
            return {"status": "resuming", "pipeline_id": pid, "run_epoch": row["run_epoch"]}
        age = now_dt - datetime.fromisoformat(row["updated_at"])
        stale = age > STALE_THRESHOLD
        if stale:
            row.update(status="resuming", keyed_by=keyed_by, run_epoch=row["run_epoch"] + 1, updated_at=now)
            return {"status": "resuming", "pipeline_id": pid, "run_epoch": row["run_epoch"]}
        # running with a fresh heartbeat — nexus-lcmbp: LOUD conflict, never
        # a silent "skip" (mirrors PipelineRepository.create's Java twin).
        raise _ConflictRunning(
            h, row["started_at"],
            int(age.total_seconds()), int(STALE_THRESHOLD.total_seconds()),
        )

    def state(self, params: dict) -> dict:
        pid = self.resolve(params)
        row = self.pipelines.get(pid) if pid is not None else None
        return {"pipeline": dict(row) if row else None}

    def write_pages(self, body: dict) -> dict:
        pages = body.get("pages")
        if not isinstance(pages, list) or not pages:
            raise ValueError("'pages' must be a non-empty array")
        for p in pages:  # PipelineHandler.handlePages: the body is checked before any row is touched
            if not isinstance(p, dict) or not _is_int(p.get("page_index")) or not isinstance(p.get("page_text"), str):
                raise ValueError("each page must be an object with integer 'page_index' and string 'page_text'")
        pid = self._require_run(body)
        now = self.clock().isoformat()
        for p in pages:
            self._put_page({
                "pipeline_id": pid, "page_index": int(p["page_index"]),
                "page_text": _strip_nul(p["page_text"]),  # PipelineRepository.writePages strips NUL (nexus-yvzhz)
                "metadata_json": _metadata(p.get("metadata_json")),
                "created_at": now,
            })
        return {"written": len(pages)}

    def read_pages(self, params: dict) -> dict:
        pid = self.resolve(params)
        if pid is None:
            return {"pages": []}
        start = int(params.get("start", 0))
        rows = sorted(
            (dict(r) for (rp, idx), r in self.pages.items() if rp == pid and idx >= start),
            key=lambda r: r["page_index"],
        )
        return {"pages": rows}

    def write_chunks(self, body: dict) -> dict:
        chunks = body.get("chunks")
        if not isinstance(chunks, list) or not chunks:
            raise ValueError("'chunks' must be a non-empty array")
        for c in chunks:  # PipelineHandler.handleChunks: the body is checked before any row is touched
            if (not isinstance(c, dict) or not _is_int(c.get("chunk_index"))
                    or not isinstance(c.get("chunk_text"), str) or not isinstance(c.get("chunk_id"), str)):
                raise ValueError("each chunk must carry integer 'chunk_index', string 'chunk_text' and 'chunk_id'")
        pid = self._require_run(body)
        # chunk_text and chunk_id are identity, so unlike a page they are NOT sanitised: a NUL in either is Postgres 22021, and
        # the one transaction rolls back every chunk of the request
        if any("\x00" in c["chunk_text"] or "\x00" in c["chunk_id"] for c in chunks):
            raise _DataException("22021")
        now = self.clock().isoformat()
        inserted = 0
        for c in chunks:
            if self._put_chunk({  # INSERT OR IGNORE / ON CONFLICT DO NOTHING
                "pipeline_id": pid, "chunk_index": int(c["chunk_index"]),
                "chunk_text": c["chunk_text"], "chunk_id": c["chunk_id"],
                "metadata_json": _metadata(c.get("metadata_json")),
                "embedding": c.get("embedding"),  # wire form: None | "" | base64
                "uploaded": 0, "created_at": now,
            }):
                inserted += 1
        return {"inserted": inserted}

    def read_chunks(self, params: dict) -> dict:
        pid = self.resolve(params)
        if pid is None:
            return {"chunks": []}
        uploadable = params.get("uploadable") in ("1", 1, True)
        limit = int(params.get("limit", 0))
        rows = sorted(
            (dict(r) for (rp, _), r in self.chunks.items() if rp == pid and r["uploaded"] == 0),
            key=lambda r: r["chunk_index"],
        )
        if uploadable:
            rows = [r for r in rows if r["embedding"] is not None]
        if limit > 0:
            rows = rows[:limit]
        return {"chunks": rows}

    def progress(self, body: dict) -> dict:
        fields = body["fields"]
        bad = set(fields) - _PROGRESS_FIELDS
        if bad:
            raise ValueError(f"Unknown progress fields: {bad}")
        for name, value in fields.items():  # PipelineHandler.handleProgress: every value is a number
            if not _is_int(value):
                raise ValueError(f"progress field '{name}' must be an integer")
        pid = self._lock_run(body)
        row = self.pipelines.get(pid) if pid is not None else None
        if row is not None:
            row.update(fields)
            row["updated_at"] = self.clock().isoformat()
        return {"updated": True}

    def extraction_meta(self, body: dict) -> dict:
        pid = self._lock_run(body)
        row = self.pipelines.get(pid) if pid is not None else None
        if row is not None:
            row["extraction_meta"] = body["metadata_json"]
            row["updated_at"] = self.clock().isoformat()
        return {"updated": True}

    def complete(self, body: dict) -> dict:
        # nexus-euczk, as PipelineRepository.markCompleted: only a live run completes.
        return self._set_status(body, "completed", only=("running", "resuming"))

    def fail(self, body: dict) -> dict:
        return self._set_status(body, "failed", error=body.get("error", ""))

    def _set_status(
        self, ref: dict, status: str, *, error: str | None = None, only: tuple[str, ...] | None = None,
    ) -> dict:
        pid = self._lock_run(ref)  # one lock per logical write, as the engine
        row = self.pipelines.get(pid) if pid is not None else None
        if row is not None and (only is None or row["status"] in only):
            row["status"] = status
            if error is not None:
                row["error"] = error
            row["updated_at"] = self.clock().isoformat()
        return {"updated": True}

    def mark_uploaded(self, body: dict) -> dict:
        pid = self._lock_run(body)
        if pid is None:
            return {"updated": 0}
        n = 0
        for idx in body["chunk_indices"]:
            row = self.chunks.get((pid, int(idx)))
            if row is not None:
                row["uploaded"] = 1
                n += 1
        return {"updated": n}

    def reset_uploaded(self, body: dict) -> dict:
        """PipelineRepository.resetUploaded's twin: every flag of the run back to "not uploaded",
        the counter zeroed with them, pages and chunks kept; epoch-checked like every write."""
        pid = self._lock_run(body)
        if pid is None:
            return {"reset": 0}
        n = 0
        for (rp, _), row in self.chunks.items():
            if rp == pid and row["uploaded"]:
                row["uploaded"] = 0
                n += 1
        row = self.pipelines[pid]
        row["chunks_uploaded"] = 0
        row["updated_at"] = self.clock().isoformat()
        return {"reset": n}

    def counts(self, params: dict) -> dict:
        # Mirrors PipelineHandler.handleCounts exactly: a call naming no row
        # at all yields embedded_chunks=0 (NOT a global sum) — the count is
        # per-pipeline-only by contract (.16 critic Significant #3).
        if not params.get("pipeline_id") and not params.get("content_hash"):
            embedded = uploaded = 0
        else:
            pid = self.resolve(params)
            embedded = 0 if pid is None else sum(
                1 for (rp, _), r in self.chunks.items()
                if rp == pid and r["embedding"] is not None
            )
            uploaded = 0 if pid is None else sum(
                1 for (rp, _), r in self.chunks.items()
                if rp == pid and r["embedding"] is not None and r["uploaded"]
            )
        return {"embedded_chunks": embedded, "uploaded_chunks": uploaded,
                "pipelines": len(self.pipelines)}

    def clear_wal(self, body: dict) -> dict:
        pid = self._lock_run(body)  # lock and compare BEFORE the WAL wipe
        if pid is None:
            return {"cleared": True}
        self._delete_wal(pid)
        # nexus-33q80: zero chunks_uploaded/pages_extracted on the pipeline
        # row in the SAME call as the wipe, mirroring
        # PipelineRepository.clearOrphanWal's single transaction.
        row = self.pipelines[pid]
        row["chunks_uploaded"] = 0
        row["pages_extracted"] = 0
        row["updated_at"] = self.clock().isoformat()
        return {"cleared": True}

    def _delete_wal(self, pid: int) -> None:
        self.pages = {k: v for k, v in self.pages.items() if k[0] != pid}
        self.chunks = {k: v for k, v in self.chunks.items() if k[0] != pid}

    def delete(self, body: dict) -> dict:
        pid = self._lock_run(body)
        if pid is None:
            return {"deleted": False}
        self._delete_wal(pid)  # the FK cascade
        self.pipelines.pop(pid, None)
        self._row_collection_id.pop(pid, None)
        return {"deleted": True}

    def delete_collection(self, body: dict) -> dict:
        collection = body["collection"]
        pids = [pid for pid, r in self.pipelines.items() if r["collection"] == collection]
        for pid in pids:
            self.delete({"pipeline_id": pid})
        return {"deleted": len(pids)}

    def list_pipelines(self, params: dict) -> dict:
        return {"pipelines": [dict(r) for _, r in sorted(self.pipelines.items())]}

    # ── httpx transport ─────────────────────────────────────────────────────

    _ROUTES = {
        ("POST", "/v1/pipeline/create"): "create",
        ("GET", "/v1/pipeline/state"): "state",
        ("POST", "/v1/pipeline/pages"): "write_pages",
        ("GET", "/v1/pipeline/pages"): "read_pages",
        ("POST", "/v1/pipeline/chunks"): "write_chunks",
        ("GET", "/v1/pipeline/chunks"): "read_chunks",
        ("POST", "/v1/pipeline/progress"): "progress",
        ("POST", "/v1/pipeline/extraction_meta"): "extraction_meta",
        ("POST", "/v1/pipeline/complete"): "complete",
        ("POST", "/v1/pipeline/fail"): "fail",
        ("POST", "/v1/pipeline/mark_uploaded"): "mark_uploaded",
        ("POST", "/v1/pipeline/reset_uploaded"): "reset_uploaded",
        ("GET", "/v1/pipeline/counts"): "counts",
        ("POST", "/v1/pipeline/clear_wal"): "clear_wal",
        ("POST", "/v1/pipeline/delete"): "delete",
        ("POST", "/v1/pipeline/delete_collection"): "delete_collection",
        ("GET", "/v1/pipeline/list"): "list_pipelines",
    }

    def handler(self, request: httpx.Request) -> httpx.Response:
        method_name = self._ROUTES.get((request.method, request.url.path))
        if method_name is None:
            return httpx.Response(404, json={"error": f"no route {request.url.path}"})
        payload = (
            json.loads(request.content) if request.method == "POST"
            else dict(request.url.params)
        )
        try:
            with self._lock:
                result = getattr(self, method_name)(payload)
            return httpx.Response(200, json=result)
        except ValueError as exc:
            return httpx.Response(400, json={"error": str(exc)})
        except ConstraintViolation as exc:  # HttpUtil: a class-23 integrity violation is a typed 409 naming the constraint
            return httpx.Response(409, json=exc.body())
        except _Unregistered as exc:  # UnregisteredCollectionException's body, field for field
            return httpx.Response(422, json={
                "error": str(exc), "reason": UNREGISTERED_COLLECTION_REASON, "tenant": TENANT,
                "collection": exc.collection,
                "remedy": "register the collection first via POST /v1/catalog/collections/upsert"})
        except _DataException as exc:
            return httpx.Response(422, json={
                "error": "unrepresentable data rejected by the database", "sqlstate": exc.sqlstate})
        except _StaleRun as exc:
            return httpx.Response(409, json={
                "error": str(exc),
                "status": "stale_run",
                "pipeline_id": exc.pipeline_id,
                "content_hash": exc.content_hash,
                "run_epoch": exc.run_epoch,
                "current_epoch": exc.current_epoch,
                "remedy": _StaleRun.REMEDY,
            })
        except _ConflictRunning as exc:
            return httpx.Response(409, json={
                "error": str(exc),
                "status": "conflict_running",
                "content_hash": exc.content_hash,
                "started_at": exc.started_at,
                "heartbeat_age_seconds": exc.heartbeat_age_seconds,
                "stale_threshold_seconds": exc.stale_threshold_seconds,
                "remedy": "wait for the resume window (retry after the "
                          "heartbeat exceeds the stale threshold) or inspect "
                          "the pipeline row via GET /v1/pipeline/state "
                          "(engine route; requires service auth)",
            })


def pipeline_db_over(engine: InMemoryPipelineEngine) -> HttpPipelineDB:
    """A real ``HttpPipelineDB`` wired to *engine* (a subclass is fine: the stage tests' twin adds ``register``).

    The client's ``in_memory`` flag is set: a PDF dry run accepts no other pipeline buffer
    (``doc_indexer._require_throwaway_pipeline``), because a buffer on the engine is shared with a
    real run of the same file."""
    db = HttpPipelineDB(
        base_url="http://in-memory-pipeline", _token="in-memory",
        client=httpx.Client(transport=httpx.MockTransport(engine.handler)))
    db._clock = engine.clock  # one clock on both sides (deterministic staleness)
    db.in_memory = True
    return db


def make_in_memory_pipeline_db(
    clock: Callable[[], datetime] | None = None, *, registered_collections: Mapping[str, int] | _AnyCollection,
) -> tuple[HttpPipelineDB, InMemoryPipelineEngine]:
    """A real ``HttpPipelineDB`` wired to a fresh :class:`InMemoryPipelineEngine` (see :func:`pipeline_db_over`).

    *registered_collections* is as the twin's: the PDF dry run passes :data:`ANY_COLLECTION`, a stage test its registry."""
    engine = InMemoryPipelineEngine(clock=clock, registered_collections=registered_collections)
    return pipeline_db_over(engine), engine
