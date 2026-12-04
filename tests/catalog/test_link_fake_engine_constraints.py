# SPDX-License-Identifier: AGPL-3.0-or-later
"""The link fake refuses what the engine's ``catalog_links`` schema refuses (nexus-clfse.3).

The fake in ``_link_engine_fake.py`` took a link to a tumbler no document names; the engine's two foreign keys
(``fk_catalog_links_from_document`` / ``_to_document``) refuse it. These tests pin the answers the engine gives, each
read from the Java route (``CatalogHandler.handleLink``, ``CatalogRepository.upsertLink``, ``HttpUtil.sendTypedDbError``)
and the engine-backed tests ``CatalogLinksDanglingEndpointHttpTest`` and ``CatalogLinksTumblerFkTest``:

* an endpoint naming no live document is ``400 {error, code: "dangling_endpoint", missing: [...]}``, and with
  ``allow_dangling`` the foreign key (SQLSTATE 23503) reaches the same body, naming the side;
* a repeated (from, to, link_type) is no error: ``ON CONFLICT DO UPDATE`` answers ``200 {ok, created: false}``, takes the
  new spans and leaves ``created_by`` as it was;
* a NULL in a NOT NULL column is the class-23 ``409 {error: "integrity constraint violation", sqlstate: "23502"}``.

The constraints themselves are ledgered in ``LINK_CONSTRAINTS`` and probed in ``tests/_fake_constraint_probes.py``.
"""
from __future__ import annotations

import httpx
import pytest

from nexus.catalog.http_catalog_client import HttpCatalogClient
from nexus.db.fake_engine.constraints import FOREIGN_KEY, NOT_NULL, UNIQUE, ConstraintViolation
from tests.catalog._link_engine_fake import State, start_server

LINK = {"from_tumbler": "1.1.1", "to_tumbler": "1.1.2", "link_type": "cites", "created_by": "alice"}


@pytest.fixture
def engine():
    State.reset()
    State.add_document("1.1.1")
    State.add_document("1.1.2")
    server, url = start_server()
    with httpx.Client(base_url=f"{url}/v1/catalog") as c:
        yield c
    server.shutdown()


def _link(engine: httpx.Client, **over: object) -> httpx.Response:
    body = {**LINK, **over}
    return engine.post("/link", json={k: v for k, v in body.items() if v is not ...})


class TestDanglingEndpoint:
    def test_a_missing_to_is_the_engines_400(self, engine) -> None:
        resp = _link(engine, to_tumbler="9.9.9")
        assert resp.status_code == 400
        body = resp.json()
        assert body["code"] == "dangling_endpoint"
        assert body["missing"] == ["to_tumbler"]
        assert "does not resolve to a live catalog document" in body["error"]
        assert State.links == []

    def test_a_missing_from_is_the_engines_400(self, engine) -> None:
        resp = _link(engine, from_tumbler="9.9.9")
        assert (resp.status_code, resp.json()["code"], resp.json()["missing"]) == (400, "dangling_endpoint", ["from_tumbler"])
        assert State.links == []

    def test_both_missing_names_both_sides(self, engine) -> None:
        resp = _link(engine, from_tumbler="9.9.8", to_tumbler="9.9.9")
        assert resp.json()["missing"] == ["from_tumbler", "to_tumbler"]

    def test_allow_dangling_does_not_write_an_edge_to_a_tumbler_with_no_document(self, engine) -> None:
        """The foreign key is the database's last line; ``allow_dangling`` only skips the Java liveness check."""
        resp = _link(engine, to_tumbler="9.9.9", allow_dangling=True)
        assert resp.status_code == 400
        assert resp.json()["code"] == "dangling_endpoint"
        assert resp.json()["missing"] == ["to_tumbler"]
        assert "does not resolve to any catalog document" in resp.json()["error"]
        assert State.links == []
        resp = _link(engine, from_tumbler="9.9.9", allow_dangling=True)
        assert resp.json()["missing"] == ["from_tumbler"]

    def test_the_client_raises_the_value_error_the_auto_linker_counts(self) -> None:
        State.reset()
        State.add_document("1.1.1")
        server, url = start_server()
        try:
            with HttpCatalogClient(base_url=url, tenant="tenant_abc", _token="test_tok") as client:
                with pytest.raises(ValueError, match="dangling link endpoint"):
                    client.link("1.1.1", "9.9.9", "cites", "alice")
        finally:
            server.shutdown()
        assert State.links == []

    def test_a_link_between_documents_that_exist_is_written(self, engine) -> None:
        resp = _link(engine)
        assert (resp.status_code, resp.json()) == (200, {"ok": True, "created": True})
        assert len(State.links) == 1


class TestDuplicate:
    def test_a_repeated_edge_is_an_upsert_not_an_error(self, engine) -> None:
        assert _link(engine, from_span="1-2", to_span="3-4").json() == {"ok": True, "created": True}
        resp = _link(engine, created_by="bob", from_span="5-6", to_span="")
        assert (resp.status_code, resp.json()) == (200, {"ok": True, "created": False})
        assert len(State.links) == 1
        row = State.links[0]
        assert (row["from_span"], row["to_span"]) == ("5-6", ""), "ON CONFLICT DO UPDATE takes the new spans"
        assert row["created_by"] == "alice", "created_by is deliberately not set on the merge path (nexus-s4e1n)"

    def test_the_same_pair_under_another_link_type_is_another_edge(self, engine) -> None:
        _link(engine)
        assert _link(engine, link_type="relates").json()["created"] is True
        assert len(State.links) == 2


class TestNotNull:
    def test_a_link_with_no_link_type_is_the_class_23_409(self, engine) -> None:
        resp = _link(engine, link_type=...)
        assert resp.status_code == 409
        assert resp.json() == {"error": "integrity constraint violation", "sqlstate": NOT_NULL}
        assert State.links == []

    def test_a_blank_link_type_is_not_null(self, engine) -> None:
        assert _link(engine, link_type="").status_code == 200

    def test_a_link_with_no_created_by_takes_the_empty_string(self, engine) -> None:
        """``created_by`` is ``nne(...)`` in the engine's INSERT: absent is "", never NULL."""
        assert _link(engine, created_by=...).status_code == 200
        assert State.links[0]["created_by"] == ""

    def test_no_from_without_allow_dangling_is_dangling_not_a_null(self, engine) -> None:
        resp = _link(engine, from_tumbler=...)
        assert (resp.status_code, resp.json()["code"], resp.json()["missing"]) == (400, "dangling_endpoint", ["from_tumbler"])

    def test_no_from_with_allow_dangling_reaches_the_not_null(self, engine) -> None:
        resp = _link(engine, from_tumbler=..., allow_dangling=True)
        assert resp.status_code == 409
        assert resp.json() == {"error": "integrity constraint violation", "sqlstate": NOT_NULL}


class TestTheTableUnderTheRoutes:
    """``State.insert_link`` is the fake's table: every write the fake takes goes through it."""

    def _row(self, **over: object) -> dict:
        return {**LINK, "from_span": "", "to_span": "", **over}

    def test_each_not_null_column_refuses_none(self) -> None:
        State.reset()
        State.add_document("1.1.1")
        State.add_document("1.1.2")
        for column in ("from_tumbler", "to_tumbler", "link_type", "created_by"):
            with pytest.raises(ConstraintViolation) as caught:
                State.insert_link(self._row(**{column: None}))
            assert (caught.value.sqlstate, caught.value.column, caught.value.table) == (NOT_NULL, column, "catalog_links")

    def test_each_foreign_key_names_its_constraint(self) -> None:
        State.reset()
        State.add_document("1.1.1")
        State.add_document("1.1.2")
        with pytest.raises(ConstraintViolation) as caught:
            State.insert_link(self._row(from_tumbler="9.9.9"))
        assert (caught.value.sqlstate, caught.value.constraint) == (FOREIGN_KEY, "fk_catalog_links_from_document")
        with pytest.raises(ConstraintViolation) as caught:
            State.insert_link(self._row(to_tumbler="9.9.9"))
        assert (caught.value.sqlstate, caught.value.constraint) == (FOREIGN_KEY, "fk_catalog_links_to_document")

    def test_a_plain_insert_of_an_existing_key_is_the_unique_violation(self) -> None:
        State.reset()
        State.add_document("1.1.1")
        State.add_document("1.1.2")
        assert State.insert_link(self._row()) is True
        with pytest.raises(ConstraintViolation) as caught:
            State.insert_link(self._row(), on_conflict=None)
        assert (caught.value.sqlstate, caught.value.constraint) == (UNIQUE, "catalog_links_unique")
        assert State.insert_link(self._row(), on_conflict="nothing") is False
        assert len(State.links) == 1

    def test_removing_a_document_cascades_to_the_links_on_both_sides(self) -> None:
        State.reset()
        for t in ("1.1.1", "1.1.2", "1.1.3"):
            State.add_document(t)
        State.insert_link(self._row())
        State.insert_link(self._row(from_tumbler="1.1.2", to_tumbler="1.1.3"))
        State.insert_link(self._row(from_tumbler="1.1.1", to_tumbler="1.1.3"))
        State.remove_document("1.1.2")
        assert [(lnk["from_tumbler"], lnk["to_tumbler"]) for lnk in State.links] == [("1.1.1", "1.1.3")]
        assert "1.1.2" not in State.documents
