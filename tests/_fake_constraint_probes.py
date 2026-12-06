# SPDX-License-Identifier: AGPL-3.0-or-later
"""One probe per constraint a fake claims to enforce (nexus-clfse.3).

A probe builds a fresh fake, makes the write the engine's constraint refuses and asserts the fake refuses it the way the
engine does (``nexus.db.fake_engine.constraints.ConstraintViolation``: the SQLSTATE and, for a named constraint, its name).
``PROBES`` maps a ledger's constraint key to its probe. ``tests/db/test_fake_engine_constraints.py`` runs every probe, and
``tests/db/test_fake_engine_constraint_parity.py`` fails when a ledger marks a constraint enforced that has no probe here,
so "enforced" is a claim a test has checked and not a word in a dict.

To cover a new fake: write its ledger beside it (``ConstraintLedger``), add its probes here, and list the ledger in
``tests/db/test_fake_engine_constraint_parity.py``'s ``LEDGERS``.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from nexus.db.fake_engine.constraints import CHECK, FOREIGN_KEY, NOT_NULL, UNIQUE, ConstraintLedger, ConstraintViolation, key
from nexus.db.inmemory_pipeline import (
    ANY_COLLECTION,
    _CHUNK_NOT_NULL,
    _PAGE_NOT_NULL,
    _PIPELINE_NOT_NULL,
    InMemoryPipelineEngine,
)
from tests.catalog._link_engine_fake import LINK_CONSTRAINTS, State as LinkState

NOW = "2026-12-01T00:00:00+00:00"


def _pipeline_row(pid: int = 1, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "pipeline_id": pid, "content_hash": f"h{pid}", "pdf_path": f"/{pid}.pdf", "collection": "docs__c",
        "keyed_by": "document", "run_epoch": 0, "total_pages": None, "pages_extracted": 0, "chunks_created": None,
        "chunks_embedded": None, "chunks_uploaded": 0, "status": "running", "error": "", "extraction_meta": "",
        "started_at": NOW, "updated_at": NOW,
    }
    row.update(over)
    return row


def _page_row(pid: int = 1, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"pipeline_id": pid, "page_index": 0, "page_text": "t", "metadata_json": "{}", "created_at": NOW}
    row.update(over)
    return row


def _chunk_row(pid: int = 1, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "pipeline_id": pid, "chunk_index": 0, "chunk_text": "t", "chunk_id": "c0", "metadata_json": "{}",
        "embedding": None, "uploaded": 0, "created_at": NOW,
    }
    row.update(over)
    return row


def _bare() -> InMemoryPipelineEngine:
    """A twin with no registry (the probes write rows, not routes, so the registry is not what they test)."""
    return InMemoryPipelineEngine(registered_collections=ANY_COLLECTION)


def _engine_with_run() -> InMemoryPipelineEngine:
    engine = _bare()
    engine._insert_pipeline(_pipeline_row(1), 1)
    return engine


def refuses(sqlstate: str, *, constraint: str | None = None, column: str | None = None) -> Any:
    """``pytest.raises`` for the engine's integrity refusal, checked down to the constraint or the column."""
    class _Check:
        def __enter__(self) -> None:
            self._ctx = pytest.raises(ConstraintViolation)
            self._info = self._ctx.__enter__()

        def __exit__(self, *exc: object) -> bool:
            swallowed = self._ctx.__exit__(*exc)
            if swallowed:
                got = self._info.value
                assert (got.sqlstate, got.constraint, got.column) == (sqlstate, constraint, column), (
                    f"refused as {(got.sqlstate, got.constraint, got.column)}, the engine refuses {(sqlstate, constraint, column)}")
            return swallowed
    return _Check()


# ── pdf_pipeline ─────────────────────────────────────────────────────────────

def _not_null_pipeline(column: str) -> Callable[[], None]:
    def probe() -> None:
        with refuses(NOT_NULL, column=column):
            _bare()._insert_pipeline(_pipeline_row(1, **{column: None}), 1)
    return probe


def _pk_pipeline() -> None:
    engine = _engine_with_run()
    with refuses(UNIQUE, constraint="pdf_pipeline_pk"):
        engine._insert_pipeline(_pipeline_row(1, content_hash="other", pdf_path="/other.pdf"), 1)


def _document_uq() -> None:
    engine = _engine_with_run()
    with refuses(UNIQUE, constraint="pdf_pipeline_document_uq"):
        engine._insert_pipeline(_pipeline_row(2, content_hash="h1", pdf_path="/1.pdf"), 1)


def _legacy_uq() -> None:
    engine = _bare()
    engine._insert_pipeline(_pipeline_row(1, keyed_by="content_hash", content_hash="same", pdf_path="/a.pdf"), 1)
    with refuses(UNIQUE, constraint="pdf_pipeline_legacy_uq"):
        engine._insert_pipeline(_pipeline_row(2, keyed_by="content_hash", content_hash="same", pdf_path="/b.pdf"), 1)
    # the partial index leaves a document-keyed row of the same hash alone
    engine._insert_pipeline(_pipeline_row(3, keyed_by="document", content_hash="same", pdf_path="/c.pdf"), 1)


def _keyed_by_chk() -> None:
    with refuses(CHECK, constraint="pdf_pipeline_keyed_by_chk"):
        _bare()._insert_pipeline(_pipeline_row(1, keyed_by="path"), 1)


def _collection_id_check() -> None:
    engine = _bare()
    with refuses(CHECK, constraint="pdf_pipeline_collection_id_check"):
        engine._insert_pipeline(_pipeline_row(1, collection="docs__c"), None)  # a name with no id
    with refuses(CHECK, constraint="pdf_pipeline_collection_id_check"):
        engine._insert_pipeline(_pipeline_row(2, collection=""), 7)  # an id with no name


def _collection_id_not_null() -> None:
    # vectors-088 (RDR-229 P4.1 A1): CHECK (collection_id IS NOT NULL) NOT VALID. The ('' , NULL) row the
    # collection_id_check above still admits is refused; NOT VALID binds every new row.
    with refuses(CHECK, constraint="pdf_pipeline_collection_id_not_null"):
        _bare()._insert_pipeline(_pipeline_row(1, collection=""), None)


# ── pdf_pages / pdf_chunks ───────────────────────────────────────────────────

def _not_null_page(column: str) -> Callable[[], None]:
    def probe() -> None:
        with refuses(NOT_NULL, column=column):
            _engine_with_run()._put_page(_page_row(1, **{column: None}))
    return probe


def _not_null_chunk(column: str) -> Callable[[], None]:
    def probe() -> None:
        with refuses(NOT_NULL, column=column):
            _engine_with_run()._put_chunk(_chunk_row(1, **{column: None}))
    return probe


def _pages_pk() -> None:
    engine = _engine_with_run()
    engine._put_page(_page_row(1, page_text="first"))
    engine._put_page(_page_row(1, page_text="second"))
    assert [r["page_text"] for r in engine.pages.values()] == ["second"], "one row per (pipeline_id, page_index); the page replaces"


def _chunks_pk() -> None:
    engine = _engine_with_run()
    assert engine._put_chunk(_chunk_row(1, chunk_text="first")) is True
    assert engine._put_chunk(_chunk_row(1, chunk_text="second")) is False
    assert [r["chunk_text"] for r in engine.chunks.values()] == ["first"], "one row per (pipeline_id, chunk_index); the second is ignored"


def _pages_fk() -> None:
    with refuses(FOREIGN_KEY, constraint="pdf_pages_pipeline_fk"):
        _bare()._put_page(_page_row(99))
    engine = _engine_with_run()
    engine._put_page(_page_row(1))
    engine.delete({"pipeline_id": 1})
    assert engine.pages == {}, "ON DELETE CASCADE"


def _chunks_fk() -> None:
    with refuses(FOREIGN_KEY, constraint="pdf_chunks_pipeline_fk"):
        _bare()._put_chunk(_chunk_row(99))
    engine = _engine_with_run()
    engine._put_chunk(_chunk_row(1))
    engine.delete({"pipeline_id": 1})
    assert engine.chunks == {}, "ON DELETE CASCADE"


def _pipeline_probes() -> dict[str, Callable[[], None]]:
    probes: dict[str, Callable[[], None]] = {
        key("pdf_pipeline", "pk", "pdf_pipeline_pk"): _pk_pipeline,
        key("pdf_pipeline", "unique", "pdf_pipeline_document_uq"): _document_uq,
        key("pdf_pipeline", "unique_index", "pdf_pipeline_legacy_uq"): _legacy_uq,
        key("pdf_pipeline", "check", "pdf_pipeline_keyed_by_chk"): _keyed_by_chk,
        key("pdf_pipeline", "check", "pdf_pipeline_collection_id_check"): _collection_id_check,
        key("pdf_pipeline", "check", "pdf_pipeline_collection_id_not_null"): _collection_id_not_null,
        key("pdf_pages", "pk", "pdf_pages_pk"): _pages_pk,
        key("pdf_chunks", "pk", "pdf_chunks_pk"): _chunks_pk,
        key("pdf_pages", "fk", "pdf_pages_pipeline_fk"): _pages_fk,
        key("pdf_chunks", "fk", "pdf_chunks_pipeline_fk"): _chunks_fk,
    }
    for column in _PIPELINE_NOT_NULL:
        probes[key("pdf_pipeline", "notnull", column)] = _not_null_pipeline(column)
    for column in _PAGE_NOT_NULL:
        probes[key("pdf_pages", "notnull", column)] = _not_null_page(column)
    for column in _CHUNK_NOT_NULL:
        probes[key("pdf_chunks", "notnull", column)] = _not_null_chunk(column)
    return probes


# ── catalog_links (tests/catalog/_link_engine_fake.py) ───────────────────────

def _link_row(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "from_tumbler": "1.1.1", "to_tumbler": "1.1.2", "link_type": "cites", "created_by": "t", "from_span": "", "to_span": "",
    }
    row.update(over)
    return row


def _link_fake() -> type[LinkState]:
    """The fake's state with the two documents ``_link_row`` names, so only the constraint under probe can refuse."""
    LinkState.reset()
    LinkState.add_document("1.1.1")
    LinkState.add_document("1.1.2")
    return LinkState


def _not_null_link(column: str) -> Callable[[], None]:
    def probe() -> None:
        with refuses(NOT_NULL, column=column):
            _link_fake().insert_link(_link_row(**{column: None}))
    return probe


def _link_unique() -> None:
    state = _link_fake()
    assert state.insert_link(_link_row()) is True
    with refuses(UNIQUE, constraint="catalog_links_unique"):
        state.insert_link(_link_row(), on_conflict=None)
    assert state.insert_link(_link_row(from_span="1-2"), on_conflict="update") is False
    assert state.insert_link(_link_row(), on_conflict="nothing") is False
    assert [(lnk["created_by"], lnk["from_span"]) for lnk in state.links] == [("t", "1-2")], (
        "one row for the key; DO UPDATE replaces the spans, DO NOTHING changes nothing")


def _link_fk(column: str, constraint: str) -> Callable[[], None]:
    def probe() -> None:
        state = _link_fake()
        with refuses(FOREIGN_KEY, constraint=constraint):
            state.insert_link(_link_row(**{column: "9.9.9"}))
        assert state.links == []
        state.insert_link(_link_row())
        state.remove_document("1.1.2")
        assert state.links == [], "ON DELETE CASCADE"
    return probe


def _link_probes() -> dict[str, Callable[[], None]]:
    probes: dict[str, Callable[[], None]] = {
        key("catalog_links", "unique", "catalog_links_unique"): _link_unique,
        key("catalog_links", "fk", "fk_catalog_links_from_document"): _link_fk("from_tumbler", "fk_catalog_links_from_document"),
        key("catalog_links", "fk", "fk_catalog_links_to_document"): _link_fk("to_tumbler", "fk_catalog_links_to_document"),
    }
    for column in ("from_tumbler", "to_tumbler", "link_type", "created_by"):
        probes[key("catalog_links", "notnull", column)] = _not_null_link(column)
    return probes


#: ledger key -> the probe that proves the fake refuses what the engine refuses. Keys are unique across fakes (a table
#: belongs to one fake), so one flat map serves every ledger.
PROBES: dict[str, Callable[[], None]] = {**_pipeline_probes(), **_link_probes()}

#: the ledgers of every fake that owes the engine's schema something, in one place the parity test and the probes share.
LEDGERS: tuple[ConstraintLedger, ...] = (InMemoryPipelineEngine.CONSTRAINTS, LINK_CONSTRAINTS)
