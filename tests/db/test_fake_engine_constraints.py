# SPDX-License-Identifier: AGPL-3.0-or-later
"""The in-process engine fakes refuse what the engine's schema refuses (nexus-clfse.3).

STEP-6's simulator passed while engine 0.1.203 refused its writes (the live-tuple unique index, the ``collection_id``
CHECK, the id foreign keys) because the simulator took anything. Every constraint a fake's ledger marks enforced has a
probe in ``tests/_fake_constraint_probes.py``; this file runs them, and runs the wire behaviour the probes cannot reach
(the 409 body, the 422 for an unregistered collection, the 400s the engine's handler answers before a row is built, the
bodies a real writer sends that must land). The engine's own side of each is pinned by the Java ``PipelineHandlerTest``
and the changelogs the scan reads.

What no HTTP route reaches, and the probes therefore reach through the twin's row methods: the duplicate-key and
foreign-key 409s. ``/create`` is ``ON CONFLICT DO NOTHING`` and a page or chunk for a run that is not there is a 400 from
``requireRun`` before any foreign key is read. The constraints are the engine's last line, enforced here as it enforces
them, for the day a route reaches them.
"""
from __future__ import annotations

import json

import httpx
import pytest

from nexus.db.fake_engine.constraints import CHECK, NOT_NULL, ConstraintLedger, ConstraintViolation
from nexus.db.inmemory_pipeline import ANY_COLLECTION, InMemoryPipelineEngine, make_in_memory_pipeline_db
from tests._fake_constraint_probes import LEDGERS, PROBES
from tests.pipeline_fake_engine import FakePipelineEngine, make_fake_engine_db, registry_of


@pytest.mark.parametrize("constraint", sorted(k for ledger in LEDGERS for k in ledger.enforced))
def test_the_fake_refuses_what_its_ledger_says_it_enforces(constraint: str) -> None:
    PROBES[constraint]()


def test_a_ledger_cannot_name_a_key_both_enforced_and_waived() -> None:
    with pytest.raises(ValueError, match="enforced and waived"):
        ConstraintLedger("f", ("t",), {"t:notnull:a": "x"}, {"t:notnull:a": "y"})


def test_a_ledger_cannot_name_a_table_it_does_not_list() -> None:
    with pytest.raises(ValueError, match="does not list"):
        ConstraintLedger("f", ("t",), {"u:notnull:a": "x"})


def test_an_enforced_constraint_needs_its_definition_and_only_it_has_one() -> None:
    with pytest.raises(ValueError, match="no definition"):
        ConstraintLedger("f", ("t",), {"t:unique:t_uq": "x"})
    with pytest.raises(ValueError, match="not an enforced"):
        ConstraintLedger("f", ("t",), {"t:notnull:a": "x"}, definitions={"t:notnull:a": "NOT NULL"})
    ConstraintLedger("f", ("t",), {"t:unique:t_uq": "x"}, definitions={"t:unique:t_uq": "UNIQUE (a)"})


def test_a_violation_answers_the_body_the_engine_sends() -> None:
    """``HttpUtil.sendTypedDbError``'s class-23 branch sends ``error``, ``sqlstate`` and the constraint's name when it has
    one. A NOT NULL has no name and the wire carries no column."""
    assert ConstraintViolation(CHECK, constraint="c_chk", table="t").body() == {
        "error": "integrity constraint violation", "sqlstate": "23514", "constraint": "c_chk"}
    not_null = ConstraintViolation(NOT_NULL, table="t", column="a")
    assert not_null.body() == {"error": "integrity constraint violation", "sqlstate": "23502"}
    assert not_null.column == "a", "the exception keeps the column for the probes and the message"


def _post(engine: InMemoryPipelineEngine, path: str, body: dict) -> httpx.Response:
    return engine.handler(httpx.Request("POST", f"http://x{path}", content=json.dumps(body)))


def _twin() -> InMemoryPipelineEngine:
    return FakePipelineEngine(collections=("docs__c",))


def _run(engine: InMemoryPipelineEngine) -> int:
    return _post(engine, "/v1/pipeline/create", _CREATE).json()["pipeline_id"]


_CREATE = {"content_hash": "h", "pdf_path": "/a.pdf", "collection": "docs__c"}


# ── the registry (RDR-229 P3.1): the waiver is explicit, the refusal is reachable ───────────────────────────────────────

def test_the_registry_is_a_required_argument_so_nobody_waives_it_by_omission() -> None:
    with pytest.raises(TypeError, match="registered_collections"):
        InMemoryPipelineEngine()  # type: ignore[call-arg]
    with pytest.raises(TypeError, match="registered_collections"):
        make_in_memory_pipeline_db()  # type: ignore[call-arg]


def test_a_twin_with_a_registry_refuses_an_unregistered_label_the_way_the_engine_does() -> None:
    engine = InMemoryPipelineEngine(registered_collections={"docs__other": 7})
    response = _post(engine, "/v1/pipeline/create", _CREATE)
    assert response.status_code == 422
    assert response.json() == {
        "error": "collection 'docs__c' is not registered for tenant 'in-memory' — register it first via POST "
                 "/v1/catalog/collections/upsert",
        "reason": "unregistered_collection", "tenant": "in-memory", "collection": "docs__c",
        "remedy": "register the collection first via POST /v1/catalog/collections/upsert"}
    assert engine.pipelines == {}


def test_a_registered_label_stamps_its_id_and_a_label_registered_later_is_seen() -> None:
    registry = {"docs__c": 7}
    engine = InMemoryPipelineEngine(registered_collections=registry)
    pid = _run(engine)
    assert engine._row_collection_id[pid] == 7
    registry["docs__late"] = 9  # the mapping is read, never copied
    late = _post(engine, "/v1/pipeline/create", {**_CREATE, "collection": "docs__late", "content_hash": "h9"})
    assert late.status_code == 200 and engine._row_collection_id[late.json()["pipeline_id"]] == 9


def test_a_stage_test_twin_starts_with_an_empty_registry_and_refuses_every_label() -> None:
    """The behaviour the stage tests stand on: no label is registered until a test names it."""
    db, engine = make_fake_engine_db()
    with pytest.raises(httpx.HTTPStatusError) as refused:
        db.create_pipeline("h", "/a.pdf", "docs__x")
    assert refused.value.response.status_code == 422
    assert refused.value.response.json()["reason"] == "unregistered_collection"
    assert engine.pipelines == {}


def test_a_stage_test_twin_takes_the_labels_a_test_names_and_those_registered_later() -> None:
    db, engine = make_fake_engine_db(collections=("docs__x", "docs__y"))
    assert db.create_pipeline("h", "/a.pdf", "docs__x") == "created"
    assert db.create_pipeline("h2", "/b.pdf", "docs__y") == "created"
    assert [engine._row_collection_id[pid] for pid in engine.pipelines] == [1, 2]
    with pytest.raises(httpx.HTTPStatusError):
        db.create_pipeline("h3", "/c.pdf", "docs__z")
    engine.register("docs__z", "docs__x")  # a label already held keeps its id
    assert db.create_pipeline("h3", "/c.pdf", "docs__z") == "created"
    assert registry_of(["a", "b", "a"]) == {"a": 1, "b": 2}


def test_the_dry_run_buffer_waives_the_registry_by_name_and_accepts_any_label() -> None:
    db, engine = make_in_memory_pipeline_db(registered_collections=ANY_COLLECTION)
    assert db.in_memory is True
    assert db.create_pipeline("h", "/a.pdf", "docs__never_registered") == "created"
    assert len(engine.pipelines) == 1


def test_a_bad_identity_is_a_400_ahead_of_the_registry_as_in_the_handler() -> None:
    engine = InMemoryPipelineEngine(registered_collections={})
    response = _post(engine, "/v1/pipeline/create", {**_CREATE, "identity": "path"})
    assert response.status_code == 400


@pytest.mark.parametrize("name", ["content_hash", "pdf_path", "collection"])
@pytest.mark.parametrize("bad", ["missing", None, "", "  "])
def test_create_refuses_a_missing_or_blank_name_as_the_engine_does(name: str, bad: object) -> None:
    body = {k: v for k, v in _CREATE.items() if k != name}
    if bad != "missing":
        body[name] = bad
    response = _post(_twin(), "/v1/pipeline/create", body)
    assert response.status_code == 400 and name in response.json()["error"]


# ── what a real writer sends must land: the row methods are on the route's path ─────────────────────────────────────────

def test_a_valid_page_and_chunk_land_through_the_routes_and_replace_or_ignore_as_the_engine_does() -> None:
    engine = _twin()
    pid = _run(engine)
    pages = {"pipeline_id": pid, "pages": [{"page_index": 0, "page_text": "first", "metadata_json": '{"a":1}'}]}
    assert _post(engine, "/v1/pipeline/pages", pages).json() == {"written": 1}
    pages["pages"][0]["page_text"] = "second"
    _post(engine, "/v1/pipeline/pages", pages)
    assert [(r["page_text"], r["metadata_json"]) for r in engine.pages.values()] == [("second", '{"a":1}')]
    chunk = {"chunk_index": 0, "chunk_text": "t", "chunk_id": "c0"}
    assert _post(engine, "/v1/pipeline/chunks", {"pipeline_id": pid, "chunks": [chunk]}).json() == {"inserted": 1}
    again = _post(engine, "/v1/pipeline/chunks", {"pipeline_id": pid, "chunks": [{**chunk, "chunk_text": "other"}]})
    assert again.json() == {"inserted": 0}
    assert [r["chunk_text"] for r in engine.chunks.values()] == ["t"]


def test_the_routes_write_through_the_row_methods_that_hold_the_constraints() -> None:
    """The probes drive ``_put_page`` and ``_put_chunk`` directly; this pins that ``/pages`` and ``/chunks`` go through them,
    so a route that built its rows another way would not be covered by a probe that passes."""
    engine = _twin()
    pid = _run(engine)
    seen: list[tuple[str, dict]] = []
    put_page, put_chunk = engine._put_page, engine._put_chunk
    engine._put_page = lambda row: (seen.append(("page", row)), put_page(row))[1]  # type: ignore[method-assign]
    engine._put_chunk = lambda row: (seen.append(("chunk", row)), put_chunk(row))[1]  # type: ignore[method-assign]
    _post(engine, "/v1/pipeline/pages", {"pipeline_id": pid, "pages": [{"page_index": 2, "page_text": "t"}]})
    _post(engine, "/v1/pipeline/chunks", {"pipeline_id": pid, "chunks": [{"chunk_index": 3, "chunk_text": "t", "chunk_id": "c"}]})
    assert [(kind, row.get("page_index", row.get("chunk_index"))) for kind, row in seen] == [("page", 2), ("chunk", 3)]


def test_a_page_or_chunk_for_a_run_that_is_not_there_is_a_400_from_require_run() -> None:
    engine = _twin()
    page = _post(engine, "/v1/pipeline/pages", {"pipeline_id": 99, "pages": [{"page_index": 0, "page_text": "t"}]})
    chunk = _post(engine, "/v1/pipeline/chunks", {"pipeline_id": 99, "chunks": [{"chunk_index": 0, "chunk_text": "t", "chunk_id": "c"}]})
    assert (page.status_code, chunk.status_code) == (400, 400)
    assert engine.pages == {} and engine.chunks == {}


def test_an_explicit_null_metadata_json_is_the_empty_object_not_a_409() -> None:
    """PipelineRepository.writePages / writeChunks: ``meta instanceof String s ? s : "{}"``."""
    engine = _twin()
    pid = _run(engine)
    page = {"page_index": 0, "page_text": "t", "metadata_json": None}
    assert _post(engine, "/v1/pipeline/pages", {"pipeline_id": pid, "pages": [page]}).status_code == 200
    chunk = {"chunk_index": 0, "chunk_text": "t", "chunk_id": "c", "metadata_json": None}
    assert _post(engine, "/v1/pipeline/chunks", {"pipeline_id": pid, "chunks": [chunk]}).status_code == 200
    assert [r["metadata_json"] for r in (*engine.pages.values(), *engine.chunks.values())] == ["{}", "{}"]


def test_a_nul_is_stripped_from_page_text_and_metadata_but_refused_in_chunk_identity() -> None:
    engine = _twin()
    pid = _run(engine)
    page = {"page_index": 0, "page_text": "a\x00b", "metadata_json": '{"k":"v\x00"}'}
    _post(engine, "/v1/pipeline/pages", {"pipeline_id": pid, "pages": [page]})
    assert [(r["page_text"], r["metadata_json"]) for r in engine.pages.values()] == [("ab", '{"k":"v"}')]
    ok = {"chunk_index": 0, "chunk_text": "fine", "chunk_id": "c0", "metadata_json": "{\x00}"}
    bad = {"chunk_index": 1, "chunk_text": "a\x00b", "chunk_id": "c1"}
    refused = _post(engine, "/v1/pipeline/chunks", {"pipeline_id": pid, "chunks": [ok, bad]})
    assert refused.status_code == 422
    assert refused.json() == {"error": "unrepresentable data rejected by the database", "sqlstate": "22021"}
    assert engine.chunks == {}, "one transaction: the good chunk of the request is not written either"
    _post(engine, "/v1/pipeline/chunks", {"pipeline_id": pid, "chunks": [ok]})
    assert [r["metadata_json"] for r in engine.chunks.values()] == ["{}"]


@pytest.mark.parametrize("pages", [None, [], [{"page_index": 0}], [{"page_text": "t"}], [{"page_index": "0", "page_text": "t"}],
                                   [{"page_index": True, "page_text": "t"}], [{"page_index": 0, "page_text": None}], ["x"]])
def test_pages_the_engine_handler_would_reject_are_a_400_before_any_row(pages: object) -> None:
    engine = _twin()
    pid = _run(engine)
    response = _post(engine, "/v1/pipeline/pages", {"pipeline_id": pid, "pages": pages})
    assert response.status_code == 400 and engine.pages == {}


@pytest.mark.parametrize("chunk", [
    {"chunk_text": "t", "chunk_id": "c"}, {"chunk_index": 0, "chunk_id": "c"}, {"chunk_index": 0, "chunk_text": "t"},
    {"chunk_index": True, "chunk_text": "t", "chunk_id": "c"},
    {"chunk_index": 0, "chunk_text": None, "chunk_id": "c"}, {"chunk_index": 0, "chunk_text": "t", "chunk_id": 5}, "x"])
def test_chunks_the_engine_handler_would_reject_are_a_400_before_any_row(chunk: object) -> None:
    engine = _twin()
    pid = _run(engine)
    good = {"chunk_index": 1, "chunk_text": "t", "chunk_id": "c1"}
    response = _post(engine, "/v1/pipeline/chunks", {"pipeline_id": pid, "chunks": [good, chunk]})
    assert response.status_code == 400 and engine.chunks == {}, "one bad chunk refuses the whole request"


@pytest.mark.parametrize("value", [None, True, "3"])
def test_a_progress_field_that_is_not_a_number_is_a_400(value: object) -> None:
    engine = _twin()
    pid = _run(engine)
    assert _post(engine, "/v1/pipeline/progress", {"pipeline_id": pid, "fields": {"total_pages": value}}).status_code == 400
    assert _post(engine, "/v1/pipeline/progress", {"pipeline_id": pid, "fields": {"total_pages": 3}}).status_code == 200


def test_a_constraint_violation_inside_a_route_is_the_409_body() -> None:
    engine = _twin()
    pid = _run(engine)
    engine._insert_pipeline = lambda *a, **k: (_ for _ in ()).throw(  # type: ignore[method-assign]
        ConstraintViolation("23505", constraint="pdf_pipeline_document_uq", table="pdf_pipeline"))
    response = _post(engine, "/v1/pipeline/create", {**_CREATE, "content_hash": "other"})
    assert response.status_code == 409
    assert response.json() == {"error": "integrity constraint violation", "sqlstate": "23505", "constraint": "pdf_pipeline_document_uq"}
    assert pid in engine.pipelines
