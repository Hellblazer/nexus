# SPDX-License-Identifier: AGPL-3.0-or-later
"""The in-process engine fakes refuse what the engine's schema refuses (nexus-clfse.3).

STEP-6's simulator passed while engine 0.1.203 refused its writes (the live-tuple unique index, the ``collection_id``
CHECK, the id foreign keys) because the simulator took anything. Every constraint a fake's ledger marks enforced has a
probe in ``tests/_fake_constraint_probes.py``; this file runs them, and runs the wire behaviour the probes cannot reach
(the 409 body, the 422 for an unregistered collection, the 400s the engine's handler answers before a row is built).
The engine's own side of each is pinned by the Java ``PipelineHandlerTest`` and the changelogs the scan reads.
"""
from __future__ import annotations

import json

import httpx
import pytest

from nexus.db.fake_engine.constraints import CHECK, NOT_NULL, ConstraintLedger, ConstraintViolation
from nexus.db.inmemory_pipeline import InMemoryPipelineEngine, make_in_memory_pipeline_db
from tests._fake_constraint_probes import LEDGERS, PROBES


@pytest.mark.parametrize("constraint", sorted(k for ledger in LEDGERS for k in ledger.enforced))
def test_the_fake_refuses_what_its_ledger_says_it_enforces(constraint: str) -> None:
    PROBES[constraint]()


def test_a_ledger_cannot_name_a_key_both_enforced_and_waived() -> None:
    with pytest.raises(ValueError, match="enforced and waived"):
        ConstraintLedger("f", ("t",), {"t:notnull:a": "x"}, {"t:notnull:a": "y"})


def test_a_ledger_cannot_name_a_table_it_does_not_list() -> None:
    with pytest.raises(ValueError, match="does not list"):
        ConstraintLedger("f", ("t",), {"u:notnull:a": "x"})


def test_a_violation_answers_the_body_the_engine_sends() -> None:
    assert ConstraintViolation(CHECK, constraint="c_chk", table="t").body() == {
        "error": "integrity constraint violation", "sqlstate": "23514", "constraint": "c_chk"}
    assert ConstraintViolation(NOT_NULL, table="t", column="a").body() == {
        "error": "integrity constraint violation", "sqlstate": "23502", "column": "a"}


def _post(engine: InMemoryPipelineEngine, path: str, body: dict) -> httpx.Response:
    return engine.handler(httpx.Request("POST", f"http://x{path}", content=json.dumps(body)))


_CREATE = {"content_hash": "h", "pdf_path": "/a.pdf", "collection": "docs__c"}


@pytest.mark.parametrize("name", ["content_hash", "pdf_path", "collection"])
@pytest.mark.parametrize("bad", ["missing", None, "", "  "])
def test_create_refuses_a_missing_or_blank_name_as_the_engine_does(name: str, bad: object) -> None:
    body = {k: v for k, v in _CREATE.items() if k != name}
    if bad != "missing":
        body[name] = bad
    response = _post(InMemoryPipelineEngine(), "/v1/pipeline/create", body)
    assert response.status_code == 400 and name in response.json()["error"]


def test_create_in_a_collection_the_registry_lacks_is_a_422_and_writes_nothing() -> None:
    engine = InMemoryPipelineEngine(registered_collections={"docs__other": 7})
    response = _post(engine, "/v1/pipeline/create", _CREATE)
    assert response.status_code == 422
    assert response.json()["reason"] == "unregistered_collection"
    assert engine.pipelines == {}


def test_create_in_a_registered_collection_stamps_its_id() -> None:
    engine = InMemoryPipelineEngine(registered_collections={"docs__c": 7})
    pid = _post(engine, "/v1/pipeline/create", _CREATE).json()["pipeline_id"]
    assert engine._row_collection_id[pid] == 7


def test_the_dry_run_buffer_has_no_registry_and_accepts_any_label() -> None:
    db, engine = make_in_memory_pipeline_db()
    assert db.create_pipeline("h", "/a.pdf", "docs__never_registered") == "created"
    assert len(engine.pipelines) == 1


@pytest.mark.parametrize("pages", [None, [], [{"page_index": 0}], [{"page_text": "t"}], [{"page_index": "0", "page_text": "t"}],
                                   [{"page_index": 0, "page_text": None}], ["x"]])
def test_pages_the_engine_handler_would_reject_are_a_400_before_any_row(pages: object) -> None:
    engine = InMemoryPipelineEngine()
    pid = _post(engine, "/v1/pipeline/create", _CREATE).json()["pipeline_id"]
    response = _post(engine, "/v1/pipeline/pages", {"pipeline_id": pid, "pages": pages})
    assert response.status_code == 400 and engine.pages == {}


@pytest.mark.parametrize("chunk", [
    {"chunk_text": "t", "chunk_id": "c"}, {"chunk_index": 0, "chunk_id": "c"}, {"chunk_index": 0, "chunk_text": "t"},
    {"chunk_index": 0, "chunk_text": None, "chunk_id": "c"}, {"chunk_index": 0, "chunk_text": "t", "chunk_id": 5}, "x"])
def test_chunks_the_engine_handler_would_reject_are_a_400_before_any_row(chunk: object) -> None:
    engine = InMemoryPipelineEngine()
    pid = _post(engine, "/v1/pipeline/create", _CREATE).json()["pipeline_id"]
    good = {"chunk_index": 1, "chunk_text": "t", "chunk_id": "c1"}
    response = _post(engine, "/v1/pipeline/chunks", {"pipeline_id": pid, "chunks": [good, chunk]})
    assert response.status_code == 400 and engine.chunks == {}, "one bad chunk refuses the whole request"


def test_a_progress_field_that_is_not_a_number_is_a_400() -> None:
    engine = InMemoryPipelineEngine()
    pid = _post(engine, "/v1/pipeline/create", _CREATE).json()["pipeline_id"]
    assert _post(engine, "/v1/pipeline/progress", {"pipeline_id": pid, "fields": {"total_pages": None}}).status_code == 400
    assert _post(engine, "/v1/pipeline/progress", {"pipeline_id": pid, "fields": {"total_pages": 3}}).status_code == 200


def test_a_constraint_violation_inside_a_route_is_the_409_body() -> None:
    engine = InMemoryPipelineEngine()
    pid = _post(engine, "/v1/pipeline/create", _CREATE).json()["pipeline_id"]
    engine._insert_pipeline = lambda *a, **k: (_ for _ in ()).throw(  # type: ignore[method-assign]
        ConstraintViolation("23505", constraint="pdf_pipeline_document_uq", table="pdf_pipeline"))
    response = _post(engine, "/v1/pipeline/create", {**_CREATE, "content_hash": "other"})
    assert response.status_code == 409
    assert response.json() == {"error": "integrity constraint violation", "sqlstate": "23505", "constraint": "pdf_pipeline_document_uq"}
    assert pid in engine.pipelines
