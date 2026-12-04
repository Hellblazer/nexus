# SPDX-License-Identifier: AGPL-3.0-or-later
"""The link fake refuses what the engine's ``catalog_links`` schema refuses (nexus-clfse.3).

The fake in ``_link_engine_fake.py`` took a link to a tumbler no document names; the engine's two foreign keys
(``fk_catalog_links_from_document`` / ``_to_document``) refuse it. These tests pin the answers the engine gives, each
read from the Java route (``CatalogHandler.handleLink``, ``CatalogRepository.upsertLink``, ``HttpUtil.sendTypedDbError``)
and the engine-backed tests ``CatalogLinksDanglingEndpointHttpTest`` and ``CatalogLinksTumblerFkTest``:

* an endpoint naming no live document is ``400 {error, code: "dangling_endpoint", missing: [...]}``, and with
  ``allow_dangling`` the foreign key (SQLSTATE 23503) reaches the same body, naming the side;
* a repeated (from, to, link_type) is no error: ``ON CONFLICT DO UPDATE`` answers ``200 {ok, created: false}``, takes the
  new spans, leaves ``created_by`` as it was and folds a second creator into ``metadata.co_discovered_by``
  (``LNK_META_FOLD``);
* ``/import/link`` refuses a batch with any dangling row whole (400 ``dangling_endpoint``), inserts ``DO NOTHING`` and
  answers ``{imported: n}``; ``/links/upsert_many`` refuses a malformed edge 400 naming its index;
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


class TestMetadataFold:
    """``CatalogRepository.LNK_META_FOLD``: the DO UPDATE branch of ``/link``."""

    def test_the_body_metadata_is_stored_on_insert(self, engine) -> None:
        _link(engine, metadata={"k": 1})
        assert State.links[0]["metadata"] == {"k": 1}

    def test_a_second_differing_creator_is_folded_once_into_co_discovered_by(self, engine) -> None:
        _link(engine)
        _link(engine, created_by="bob")
        assert State.links[0]["metadata"]["co_discovered_by"] == ["bob"]
        _link(engine, created_by="bob")
        _link(engine, created_by="alice")  # the original creator is not "co"
        _link(engine, created_by="")
        assert State.links[0]["metadata"]["co_discovered_by"] == ["bob"]
        _link(engine, created_by="carol")
        assert State.links[0]["metadata"]["co_discovered_by"] == ["bob", "carol"]
        assert State.links[0]["created_by"] == "alice"

    def test_the_new_metadata_wins_key_by_key_and_the_old_keys_stay(self, engine) -> None:
        _link(engine, metadata={"a": 1, "b": 1})
        _link(engine, metadata={"b": 2, "c": 3})
        assert State.links[0]["metadata"] == {"a": 1, "b": 2, "c": 3, "co_discovered_by": []}

    def test_a_non_array_co_discovered_by_is_replaced(self, engine) -> None:
        _link(engine, metadata={"co_discovered_by": "x"})
        _link(engine, created_by="bob")
        assert State.links[0]["metadata"]["co_discovered_by"] == ["bob"]


class TestImportLink:
    ROW = {"from_tumbler": "1.1.1", "to_tumbler": "1.1.2", "link_type": "cites", "created_by": "etl"}

    def test_rows_are_imported_and_counted(self, engine) -> None:
        resp = engine.post("/import/link", json={"rows": [self.ROW, {**self.ROW, "link_type": "relates", "metadata": {"m": 1}}]})
        assert (resp.status_code, resp.json()) == (200, {"imported": 2})
        assert [lnk["link_type"] for lnk in State.links] == ["cites", "relates"]
        assert State.links[1]["metadata"] == {"m": 1}

    def test_a_single_row_body_is_one_row(self, engine) -> None:
        assert engine.post("/import/link", json=self.ROW).json() == {"imported": 1}

    def test_a_repeat_is_left_as_it_is_and_still_counted(self, engine) -> None:
        engine.post("/import/link", json={**self.ROW, "from_span": "1-2"})
        resp = engine.post("/import/link", json={**self.ROW, "created_by": "other", "from_span": "9-9"})
        assert resp.json() == {"imported": 1}
        assert [(lnk["created_by"], lnk["from_span"]) for lnk in State.links] == [("etl", "1-2")]

    def test_one_dangling_row_refuses_the_whole_batch(self, engine) -> None:
        resp = engine.post("/import/link", json={"rows": [self.ROW, {**self.ROW, "to_tumbler": "9.9.9", "link_type": "x"}]})
        assert resp.status_code == 400
        body = resp.json()
        assert (body["code"], body["missing"]) == ("dangling_endpoint", ["to_tumbler"])
        assert body["error"] == (
            "dangling link endpoint in import batch: to_tumbler does not resolve to any catalog document "
            "(from_tumbler=1.1.1 to_tumbler=9.9.9 link_type=x).")
        assert State.links == []

    def test_a_null_endpoint_is_dangling_and_printed_as_java_prints_it(self, engine) -> None:
        body = engine.post("/import/link", json={"rows": [{"to_tumbler": "1.1.2", "link_type": "cites"}]}).json()
        assert body["missing"] == ["from_tumbler"]
        assert "from_tumbler=null" in body["error"]

    def test_a_null_link_type_is_the_409_and_leaves_nothing(self, engine) -> None:
        resp = engine.post("/import/link", json={"rows": [self.ROW, {"from_tumbler": "1.1.2", "to_tumbler": "1.1.1"}]})
        assert (resp.status_code, resp.json()) == (409, {"error": "integrity constraint violation", "sqlstate": NOT_NULL})
        assert State.links == []

    def test_an_empty_body_is_refused(self, engine) -> None:
        resp = engine.post("/import/link", json={})
        assert resp.status_code == 400
        assert "request body required" in resp.json()["error"]


class TestRoutesAndBadInput:
    def test_an_unknown_post_is_the_engines_404_not_an_ok(self, engine) -> None:
        resp = engine.post("/no/such/route", json={})
        assert (resp.status_code, resp.json()) == (404, {"error": "not found: /no/such/route"})

    def test_the_dangling_message_prints_null_for_an_absent_endpoint(self, engine) -> None:
        resp = _link(engine, from_tumbler=...)
        assert "(from_tumbler=null to_tumbler=1.1.2)" in resp.json()["error"]

    def test_upsert_many_refuses_an_edge_without_a_link_type_naming_its_index(self, engine) -> None:
        good = {"from": {"tumbler": "1.1.1"}, "to": {"tumbler": "1.1.2"}, "link_type": "relates", "created_by": "t"}
        for bad, why in (
            ({**good, "link_type": None}, "'link_type' must be a non-blank string"),
            ({**good, "link_type": " "}, "'link_type' must be a non-blank string"),
            ({k: v for k, v in good.items() if k != "link_type"}, "'link_type' must be a non-blank string"),
            ({**good, "from": {"tumbler": ""}}, "'from' must be {tumbler} or {owner, file_path}"),
            ({**good, "to": "1.1.2"}, "'to' must be an object"),
            ({**good, "created_by": 3}, "'created_by' must be a string"),
        ):
            resp = engine.post("/links/upsert_many", json={"edges": [good, bad]})
            assert (resp.status_code, resp.json()) == (400, {"error": f"edge 1: {why}"})
        assert State.links == [], "the whole call is refused before any edge is written"

    def test_same_content_refuses_a_non_string_tumbler_and_a_non_boolean_prune(self, engine) -> None:
        assert engine.post("/links/same_content", json={"tumblers": ["1.1.1", None]}).status_code == 400
        resp = engine.post("/links/same_content", json={"tumblers": ["1.1.1"], "prune": "yes"})
        assert (resp.status_code, resp.json()) == (400, {"error": "'prune' must be a boolean"})


class TestSeedLink:
    def test_a_seeded_link_keeps_its_metadata(self) -> None:
        State.reset()
        State.add_document("1.1.1")
        State.add_document("1.1.2")
        State.seed_link({**LINK, "metadata": {"co_discovered_by": ["user"]}})
        assert State.links[0]["metadata"] == {"co_discovered_by": ["user"]}
        assert State.links[0]["from_span"] == ""

    def test_a_link_the_engine_would_refuse_is_refused_at_the_seed(self) -> None:
        State.reset()
        State.add_document("1.1.1")
        with pytest.raises(ConstraintViolation) as caught:
            State.seed_link(LINK)  # 1.1.2 has no document
        assert caught.value.constraint == "fk_catalog_links_to_document"
