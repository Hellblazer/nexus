# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for nexus.db.http_vector_client (RDR-152 bead nexus-gmiaf.20)."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from nexus.db.http_vector_client import (
    HttpVectorClient,
    VectorServiceError,
    get_http_vector_client,
    is_vector_service_mode,
    reset_http_vector_client_for_tests,
)
from tests._epipe_server import skip_on_windows
from tests.db._endpoint_asserts import quoted_endpoint
from tests._module_seam import module_time

# nexus-2jomg.7: every test in this file reads ``http_vector_client``'s log events, so every test starts
# from the logging state ``tests/_hvc_logging.py`` owns, whatever an earlier test left behind.
pytestmark = pytest.mark.usefixtures("owned_hvc_logging")


@pytest.fixture(autouse=True)
def _no_real_catalog_registration(monkeypatch: pytest.MonkeyPatch):
    """RDR-204 Phase 1 (nexus-f5wwx): every ``HttpVectorClient`` write
    (``put``/``upsert_chunks``) now routes through ``nexus.corpus.
    write_with_registration_retry``, which registers the collection
    before the write. This file's tests are pure HTTP-shape tests —
    they construct ``HttpVectorClient()`` bare, mock only ``_post``,
    and use arbitrary test collection names (``"my-col"``, ``"col"``,
    ...) that carry no real ``<content_type>__<owner_id>`` shape and
    were never meant to be validated as one. Stub the module-level
    ``write_with_registration_retry`` to a bare passthrough (call
    ``write_fn()`` directly, no registration attempted at all) so this
    RDR-204 addition is fully transparent to a suite that predates it
    and is not testing it.
    """
    monkeypatch.setattr(
        "nexus.corpus.write_with_registration_retry",
        lambda name, write_fn, **kwargs: write_fn(),
    )
    yield


class TestDataPathConfigYmlFallback:
    """RDR-166 nexus-v3p0x — the T3 data path (_resolve_endpoint) must consume
    config.yml service creds so greenfield store/search works after `nx config
    set service_url/service_token` (no env, no lease)."""

    def test_resolve_endpoint_reads_config_yml_when_env_absent(self, monkeypatch, tmp_path):
        import nexus.db.http_vector_client as hvc

        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
        for k in ("NX_SERVICE_URL", "NX_SERVICE_TOKEN"):
            monkeypatch.delenv(k, raising=False)
        hvc._invalidate_endpoint()  # clear any cached lease
        from nexus.config import set_credential
        set_credential("service_url", "https://api.conexus-nexus.com")
        set_credential("service_token", "data-tok")
        try:
            assert hvc._resolve_endpoint() == (
                "https://api.conexus-nexus.com", "data-tok",
            )
        finally:
            hvc._invalidate_endpoint()


# ── is_vector_service_mode ────────────────────────────────────────────────────

class TestIsVectorServiceMode:
    def test_unset_returns_true(self, monkeypatch):
        # nexus-tawx0: service mode is the post-P4a default (make_t3 returns
        # the service client unconditionally); unset == service.
        monkeypatch.delenv("NX_STORAGE_BACKEND_VECTORS", raising=False)
        assert is_vector_service_mode() is True

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("sqlite", False),
            ("service", True),
            ("SERVICE", True),
            ("Service", True),
            ("  service  ", True),  # whitespace stripped
            ("postgres", False),  # unknown value
        ],
    )
    def test_value_truthiness(self, monkeypatch, value, expected):
        monkeypatch.setenv("NX_STORAGE_BACKEND_VECTORS", value)
        assert is_vector_service_mode() is expected, (value, expected)


# ── singleton ────────────────────────────────────────────────────────────────

class TestSingleton:
    def setup_method(self):
        reset_http_vector_client_for_tests()

    def teardown_method(self):
        reset_http_vector_client_for_tests()

    def test_singleton_lifecycle(self, monkeypatch):
        monkeypatch.setenv("NX_SERVICE_TOKEN", "tok")
        client = get_http_vector_client()
        assert isinstance(client, HttpVectorClient)

        # Repeated calls return the SAME object.
        b = get_http_vector_client()
        assert client is b

        # reset_http_vector_client_for_tests() forces a fresh instance.
        reset_http_vector_client_for_tests()
        c = get_http_vector_client()
        assert client is not c


# ── HttpVectorClient methods (mocked HTTP) ───────────────────────────────────

def _make_mock_post(response_body: dict):
    """Return a mock for _post that yields response_body."""
    def _mock(path, body, *, tenant="default"):
        return response_body
    return _mock


def _make_mock_get(response_body):
    def _mock(path, *, tenant="default"):
        return response_body
    return _mock


class TestUpsertChunks:
    def test_empty_ids_is_noop(self, monkeypatch):
        client = HttpVectorClient()
        posted = []
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda path, body, **kw: posted.append((path, body))
        )
        client.upsert_chunks("col", [], [])
        assert posted == []

    @pytest.mark.t2_tenant
    def test_posts_to_upsert_chunks_endpoint_with_default_metadata(self, monkeypatch):
        client = HttpVectorClient()
        calls = []
        def fake_post(path, body, *, tenant="default", timeout=120):
            calls.append((path, body, timeout))
            return {"upserted": 2}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        client.upsert_chunks("my-col", ["id1", "id2"], ["text1", "text2"])
        assert len(calls) == 1
        path, body, timeout = calls[0]
        assert path == "/v1/vectors/upsert-chunks"
        assert body["collection"] == "my-col"
        assert body["ids"] == ["id1", "id2"]
        assert body["documents"] == ["text1", "text2"]
        # Default metadatas are empty dicts, one per id, when omitted.
        assert body["metadatas"] == [{}, {}]
        # nexus-rvfwj: the upsert path alone gets the long CCE-batch timeout.
        assert timeout == 600

    @pytest.mark.t2_tenant
    def test_embeddings_seam_b_behavior(self, monkeypatch):
        """Seam B: upsert_chunks_with_embeddings discards the caller's
        embeddings (server embeds server-side); upsert_chunks omits the
        key by default but sends supplied vectors verbatim when passed
        (nexus-hxry2 same-model passthrough); skip_existing is a
        deprecated no-op that must not prune the passthrough embeddings
        or invoke the client-side existing_ids probe (RDR-181 bead
        nexus-f0r8p.5)."""
        client = HttpVectorClient()
        calls = []
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda path, body, **kw: calls.append(body) or {"upserted": len(body.get("ids", []))},
        )

        # Pass embeddings via upsert_chunks_with_embeddings — they should
        # NOT appear in the POST body (server re-embeds).
        client.upsert_chunks_with_embeddings("col", ["id1"], ["text1"], [[0.1, 0.2]])
        assert "embeddings" not in calls[-1]

        # Default Seam B path via upsert_chunks: no embeddings field → server embeds.
        client.upsert_chunks("col", ["id1"], ["text1"])
        assert "embeddings" not in calls[-1]

        # Passthrough: supplied vectors ARE sent so the service stores them
        # verbatim and skips the re-embed.
        vecs = [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]
        client.upsert_chunks("col", ["id1", "id2"], ["t1", "t2"], embeddings=vecs)
        assert calls[-1]["embeddings"] == vecs

        # skip_existing no longer prunes the batch or probes existing_ids —
        # the full batch (including supplied embeddings) is always sent.
        probe_calls = []

        def _tracked_existing_ids(col, ids):
            probe_calls.append((col, ids))
            return {"id1"}

        monkeypatch.setattr(client, "existing_ids", _tracked_existing_ids)
        vecs2 = [[0.1], [0.2]]
        client.upsert_chunks(
            "col", ["id1", "id2"], ["t1", "t2"], embeddings=vecs2, skip_existing=True
        )
        assert probe_calls == []
        assert calls[-1]["ids"] == ["id1", "id2"]
        assert calls[-1]["embeddings"] == vecs2


class TestSearch:
    def test_search_result_shapes_and_where_filter(self, monkeypatch):
        client = HttpVectorClient()
        fake_results = [
            {"id": "c1", "content": "hello", "distance": 0.1, "collection": "col",
             "tumbler": "1.2"}
        ]
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda path, body, **kw: fake_results
        )
        # Flat (default) shape.
        results = client.search("hello world", ["col"], n_results=5, sensitivity="include")
        assert results == fake_results

        # structured=True unpacks into a dict of parallel lists.
        result = client.search("hello", ["col"], structured=True, sensitivity="include")
        assert isinstance(result, dict)
        assert result["ids"] == ["c1"]
        assert result["distances"] == [0.1]
        assert result["collections"] == ["col"]
        assert result["tumblers"] == ["1.2"]

        # where= is forwarded in the body; absent when not passed.
        calls = []
        def fake_post(path, body, **kw):
            calls.append(body)
            return []
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        client.search("q", ["c"], where={"topic": "ml"}, sensitivity="include")
        assert calls[0]["where"] == {"topic": "ml"}

        client.search("q", ["c"], sensitivity="include")
        assert "where" not in calls[1]


class TestExistingIdsAndGetByIdStayTruncationSafe:
    """nexus-hdx2u: existing_ids and get_by_id call ``_post`` directly
    (not through ``_ServiceCollectionStub.get``) and were ALREADY safe
    before this bead's fix — existing_ids explicitly sends
    ``limit=len(batch)`` per 300-id page, and get_by_id only ever
    requests a single id. Regression-pin that neither regressed while
    fixing the stub's shared default."""

    def test_existing_ids_paging_and_get_by_id_journey(self, monkeypatch):
        client = HttpVectorClient()
        calls = []
        def fake_post(path, body, **kw):
            calls.append((path, body))
            return {"ids": body["ids"]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        ids = [f"id{i:04d}" for i in range(350)]
        found = client.existing_ids("col", ids)
        assert len(calls) == 2
        assert calls[0][1]["limit"] == 300 == len(calls[0][1]["ids"])
        assert calls[1][1]["limit"] == 50 == len(calls[1][1]["ids"])
        assert found == set(ids)

        # A batch of 157 ids where only 5 actually exist must return
        # exactly those 5 — no truncation warning, no assertion failure.
        def fake_post_partial(path, body, **kw):
            return {"ids": body["ids"][:5]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post_partial)
        ids2 = [f"id{i:04d}" for i in range(157)]
        found2 = client.existing_ids("col", ids2)
        assert found2 == set(ids2[:5])

        # get_by_id only ever requests a single id (never batched).
        calls2 = []
        def fake_post_single(path, body, **kw):
            calls2.append(body)
            return {"ids": ["id1"], "documents": ["text"], "metadatas": [{}]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post_single)
        client.get_by_id("col", "id1", sensitivity="include")
        assert calls2[0]["ids"] == ["id1"]


class TestGetById:
    def test_get_by_id_flat_shape_and_absence_handling(self, monkeypatch):
        client = HttpVectorClient()

        # nexus-ij9hg: get_by_id must return T3Database's FLAT shape
        # (id + content + flat metadata), NOT id/document/nested-metadata.
        # The old nested shape silently emptied store_get content in service
        # mode (the nexus-7zuzz divergence class).
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda p, b, **kw: {
                "ids": ["id1"],
                "documents": ["text"],
                "metadatas": [{"content_type": "knowledge",
                               "embedding_model": "minilm-l6-v2-384",
                               "title": "t"}],
            },
        )
        result = client.get_by_id("col", "id1", sensitivity="include")
        assert result == {
            "id": "id1",
            "content": "text",
            "content_type": "knowledge",
            "embedding_model": "minilm-l6-v2-384",
            "title": "t",
        }
        # Explicitly: no nested keys that callers (store_get / nx store get) miss.
        assert "document" not in result
        assert "metadata" not in result

        # Not found: empty response -> None.
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda p, b, **kw: {"ids": [], "documents": [], "metadatas": []}
        )
        assert client.get_by_id("col", "missing-id", sensitivity="include") is None

        # Service error -> None (never raises).
        def raise_err(p, b, **kw):
            raise VectorServiceError("404 not found")
        monkeypatch.setattr("nexus.db.http_vector_client._post", raise_err)
        assert client.get_by_id("col", "any-id", sensitivity="include") is None


class TestDeleteById:
    def test_delete_by_id_result_journey(self, monkeypatch):
        client = HttpVectorClient()

        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda p, b, **kw: {"deleted": 1}
        )
        assert client.delete_by_id("col", "id1") is True

        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda p, b, **kw: {"deleted": 0}
        )
        assert client.delete_by_id("col", "id1") is False

        def raise_err(p, b, **kw):
            raise VectorServiceError("500 error")
        monkeypatch.setattr("nexus.db.http_vector_client._post", raise_err)
        assert client.delete_by_id("col", "id1") is False


class TestListCollections:
    def test_list_collections_shape_and_error_handling(self, monkeypatch):
        # RDR-156 P3 (nexus-70r3c.12): list_collections is served by
        # GET /v1/vectors/stats and returns the {name, count} T3Database
        # parity shape. Full stats/fallback behavior is covered in
        # tests/test_http_vector_client_stats.py.
        client = HttpVectorClient()
        fake = [{"name": "knowledge__nexus__model__v1", "dim": 384,
                 "count": 7, "last_write": "2026-06-11T00:00:00Z"}]
        monkeypatch.setattr(
            "nexus.db.http_vector_client._get",
            lambda p, **kw: fake
        )
        result = client.list_collections()
        assert result == [{"name": "knowledge__nexus__model__v1", "count": 7, "stored_count": 7}]

        def raise_err(p, **kw):
            raise VectorServiceError("error")
        monkeypatch.setattr("nexus.db.http_vector_client._get", raise_err)
        assert client.list_collections() == []


class TestUpdateChunks:
    """RDR-152 nexus-enehl: update_chunks routes to /v1/vectors/update-metadata."""

    def test_posts_to_update_metadata_endpoint_empty_and_tenant(self, monkeypatch):
        """Neutral model token on purpose (RDR-109 mode lint): a
        realistic collection-NAME fixture for the update-chunks HTTP
        request body; the test asserts the POST target, not any
        cloud-mode embedder behavior."""
        client = HttpVectorClient()
        calls = []
        def fake_post(path, body, **kw):
            calls.append((path, body))
            return {"updated": 2}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        client.update_chunks(
            "code__repo__model-code__v1",
            ["id1", "id2"],
            [{"frecency_score": 0.5}, {"frecency_score": 0.8}],
        )
        assert len(calls) == 1
        path, body = calls[0]
        assert path == "/v1/vectors/update-metadata"
        assert body["collection"] == "code__repo__model-code__v1"
        assert body["ids"] == ["id1", "id2"]
        assert body["metadatas"] == [{"frecency_score": 0.5}, {"frecency_score": 0.8}]

        # Empty ids is a no-op — no request sent.
        posted = []
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda path, body, **kw: posted.append((path, body))
        )
        client.update_chunks("col", [], [])
        assert posted == []

        # Tenant is forwarded to _post.
        tenant_client = HttpVectorClient(tenant="my-tenant")
        tenant_calls = []
        def fake_post_tenant(path, body, *, tenant="default"):
            tenant_calls.append(tenant)
            return {"updated": 1}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post_tenant)
        tenant_client.update_chunks("col", ["id1"], [{"k": "v"}])
        assert tenant_calls == ["my-tenant"]

    def test_delete_keys_forwarded_when_given_omitted_when_not(self, monkeypatch):
        """nexus-w94eo: delete_keys is forwarded verbatim in the wire body
        when given, and OMITTED entirely (not sent as an empty list) when
        absent — an older engine that predates the field must see an
        unchanged request shape."""
        client = HttpVectorClient()
        calls = []
        def fake_post(path, body, **kw):
            calls.append(body)
            return {"updated": 1}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)

        client.update_chunks("col", ["id1"], [{"k": "v"}])
        assert "delete_keys" not in calls[-1], (
            "no delete_keys kwarg passed must mean no delete_keys wire field"
        )

        client.update_chunks("col", ["id1"], [{"k": "v"}], delete_keys=[])
        assert "delete_keys" not in calls[-1], (
            "an empty delete_keys must not add a wire field either"
        )

        client.update_chunks("col", ["id1"], [{"k": "v"}], delete_keys=["quality_gate_overridden"])
        assert calls[-1]["delete_keys"] == ["quality_gate_overridden"]

    def test_batches_at_300(self, monkeypatch):
        """update_chunks MUST batch at 300 to match the service quota validator."""
        client = HttpVectorClient()
        calls = []
        def fake_post(path, body, **kw):
            calls.append(body["ids"])
            return {"updated": len(body["ids"])}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)

        # 350 ids: expect 2 POST calls (300 + 50)
        ids = [f"id{i:04d}" for i in range(350)]
        metas = [{"frecency_score": float(i)} for i in range(350)]
        client.update_chunks("code__repo__model__v1", ids, metas)

        assert len(calls) == 2, (
            f"Expected 2 batched POSTs for 350 ids, got {len(calls)}"
        )
        assert len(calls[0]) == 300
        assert len(calls[1]) == 50
        # All ids appear exactly once across batches
        all_sent = [x for batch in calls for x in batch]
        assert sorted(all_sent) == sorted(ids)


class TestGetCollection:
    """RDR-152 nexus-enehl: get_collection raises the substrate-neutral
    CollectionNotFoundError when absent (RDR-155 P4b P0c raiser)."""

    def test_get_collection_stub_and_not_found_paths(self, monkeypatch):
        from nexus.db.http_vector_client import _ServiceCollectionStub
        from nexus.errors import CollectionNotFoundError

        client = HttpVectorClient()
        monkeypatch.setattr(
            "nexus.db.http_vector_client._get",
            lambda path, **kw: [{"name": "code__repo__model__v1", "id": "uuid-1"}]
        )
        stub = client.get_collection("code__repo__model__v1")
        assert isinstance(stub, _ServiceCollectionStub)

        monkeypatch.setattr(
            "nexus.db.http_vector_client._get",
            lambda path, **kw: [{"name": "other__col__model__v1", "id": "uuid-2"}]
        )
        with pytest.raises(CollectionNotFoundError):
            client.get_collection("code__repo__model__v1")

        monkeypatch.setattr(
            "nexus.db.http_vector_client._get",
            lambda path, **kw: []
        )
        with pytest.raises(CollectionNotFoundError):
            client.get_collection("any__col__model__v1")

        def raise_err(path, **kw):
            raise VectorServiceError("connection refused")
        monkeypatch.setattr("nexus.db.http_vector_client._get", raise_err)
        with pytest.raises(CollectionNotFoundError):
            client.get_collection("col__name__model__v1")


class TestServiceCollectionStubGetWithIds:
    """RDR-152 nexus-enehl: _ServiceCollectionStub.get(ids=...) routes to store-get.

    nexus-hdx2u: the stub's own ``limit: int = 10`` signature default was
    forwarded verbatim to ``POST /v1/vectors/store-get`` and silently
    truncated every >10-id batch (aspect extraction fed 10-of-157
    fragments; taxonomy centroid rebuilds saw ~4% of a collection). These
    cases pin the fix: ``limit=None`` resolves to the batch's own size on
    the ids path, oversized id lists page at QUOTAS.MAX_RECORDS_PER_WRITE,
    and the where-branch keeps its historical default untouched.
    """

    def _reset_truncation_flag(self, monkeypatch):
        import nexus.db.http_vector_client as hvc

        monkeypatch.setattr(hvc, "_store_get_truncated_logged", False)

    def test_ids_routes_to_store_get(self, monkeypatch):
        from nexus.db.http_vector_client import _ServiceCollectionStub
        calls = []
        def fake_post(path, body, **kw):
            calls.append((path, body))
            return {"ids": ["id1"], "documents": ["text"], "metadatas": [{"k": "v"}]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        result = stub.get(ids=["id1"], include=["metadatas"], sensitivity="include")
        assert len(calls) == 1
        path, body = calls[0]
        assert path == "/v1/vectors/store-get"
        assert body["ids"] == ["id1"]
        assert body["include"] == ["metadatas"], "nexus-mjmjl: the projection the caller asked for reaches the engine"
        assert result["ids"] == ["id1"]
        assert result["metadatas"] == [{"k": "v"}]

    def test_ids_without_include_sends_none(self, monkeypatch):
        """No include asked, no include sent: the engine keeps its full answer (nexus-mjmjl)."""
        from nexus.db.http_vector_client import _ServiceCollectionStub
        calls = []
        def fake_post(path, body, **kw):
            calls.append((path, body))
            return {"ids": ["id1"], "documents": ["text"], "metadatas": [{"k": "v"}]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        stub.get(ids=["id1"], sensitivity="include")
        stub.get(ids=["id1"], include=[], sensitivity="include")  # empty, as the where branch: not "ids only"
        assert [("include" in body) for _path, body in calls] == [False, False]

    def test_where_routes_to_get(self, monkeypatch):
        from nexus.db.http_vector_client import _ServiceCollectionStub
        calls = []
        def fake_post(path, body, **kw):
            calls.append((path, body))
            return {"ids": [], "documents": [], "metadatas": []}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        stub.get(where={"source_path": "/foo.py"}, limit=10, offset=0, sensitivity="include")
        assert calls[0][0] == "/v1/vectors/get"

    def test_neither_ids_nor_where_routes_to_get(self, monkeypatch):
        from nexus.db.http_vector_client import _ServiceCollectionStub
        calls = []
        def fake_post(path, body, **kw):
            calls.append((path, body))
            return {"ids": [], "documents": [], "metadatas": []}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        stub.get(limit=5, offset=0, sensitivity="include")
        assert calls[0][0] == "/v1/vectors/get"

    def test_default_limit_none_resolves_to_len_ids(self, monkeypatch):
        """The historical bug: no limit passed by the caller must NOT
        silently cap the batch at 10 — the wire body's limit must cover
        every requested id."""
        from nexus.db.http_vector_client import _ServiceCollectionStub
        calls = []
        def fake_post(path, body, **kw):
            calls.append((path, body))
            ids = body["ids"]
            return {
                "ids": ids,
                "documents": [f"doc-{i}" for i in ids],
                "metadatas": [{} for _ in ids],
            }
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        ids = [f"id{i:03d}" for i in range(37)]
        result = stub.get(ids=ids, sensitivity="include")
        assert len(calls) == 1
        assert calls[0][1]["limit"] == 37
        assert result["ids"] == ids

    def test_positive_wire_body_limit_covers_all_requested_ids(self, monkeypatch):
        """Direct regression pin for the bead's headline defect: for ANY
        id batch, the outgoing body's limit must be >= the number of ids
        in that request."""
        from nexus.db.http_vector_client import _ServiceCollectionStub
        calls = []
        def fake_post(path, body, **kw):
            calls.append((path, body))
            return {"ids": [], "documents": [], "metadatas": []}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        ids = [f"id{i:03d}" for i in range(157)]
        stub.get(ids=ids, sensitivity="include")
        assert calls, "expected at least one store-get POST"
        for path, body in calls:
            assert path == "/v1/vectors/store-get"
            assert body["limit"] >= len(body["ids"])

    def test_oversized_ids_batch_pages_at_max_records_per_write(self, monkeypatch):
        """157 ids with the service's 300-record page size: one request,
        limit == len(ids) since it fits in a single page."""
        from nexus.db.http_vector_client import _ServiceCollectionStub
        from nexus.db.limits import QUOTAS
        calls = []
        def fake_post(path, body, **kw):
            calls.append((path, body))
            ids = body["ids"]
            return {"ids": ids, "documents": [f"d-{i}" for i in ids], "metadatas": [{} for _ in ids]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        ids = [f"id{i:04d}" for i in range(157)]
        result = stub.get(ids=ids, sensitivity="include")
        assert len(calls) == 1
        assert calls[0][1]["limit"] == 157
        assert calls[0][1]["ids"] == ids
        assert result["ids"] == ids
        assert 157 < QUOTAS.MAX_RECORDS_PER_WRITE  # sanity: single-page case

    def test_ids_batch_larger_than_page_size_pages_one_request_per_page(self, monkeypatch):
        """A batch exceeding QUOTAS.MAX_RECORDS_PER_WRITE (300) must go out
        as multiple requests, each page's limit sized to its own batch —
        never one unbounded POST, never a silently truncated one."""
        from nexus.db.http_vector_client import _ServiceCollectionStub
        from nexus.db.limits import QUOTAS
        calls = []
        def fake_post(path, body, **kw):
            calls.append((path, body))
            ids = body["ids"]
            return {"ids": ids, "documents": [f"d-{i}" for i in ids], "metadatas": [{} for _ in ids]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        page = QUOTAS.MAX_RECORDS_PER_WRITE
        ids = [f"id{i:05d}" for i in range(page + 50)]
        result = stub.get(ids=ids, sensitivity="include")
        assert len(calls) == 2, f"expected 2 paged POSTs for {len(ids)} ids, got {len(calls)}"
        assert len(calls[0][1]["ids"]) == page
        assert calls[0][1]["limit"] == page
        assert len(calls[1][1]["ids"]) == 50
        assert calls[1][1]["limit"] == 50
        all_sent = calls[0][1]["ids"] + calls[1][1]["ids"]
        assert all_sent == ids
        assert result["ids"] == ids

    def test_explicit_limit_on_ids_branch_is_honored_verbatim(self, monkeypatch):
        """A caller that DOES pass an explicit limit alongside ids keeps
        the old single-request behaviour unchanged."""
        from nexus.db.http_vector_client import _ServiceCollectionStub
        calls = []
        def fake_post(path, body, **kw):
            calls.append((path, body))
            return {"ids": ["a", "b"], "documents": ["x", "y"], "metadatas": [{}, {}]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        stub.get(ids=["a", "b", "c"], limit=2, sensitivity="include")
        assert len(calls) == 1
        assert calls[0][1]["limit"] == 2

    def test_nonzero_offset_on_ids_branch_raises(self, monkeypatch):
        """nexus-hdx2u round-2 (probed empirically in the critique):
        offset has no sane meaning on the ids branch — forwarding it
        verbatim to every internal page is undefined (skip N of each
        page? of the whole list, which is already sliced by paging?).
        Fail loud rather than silently do something ill-defined."""
        from nexus.db.http_vector_client import _ServiceCollectionStub
        def fake_post(path, body, **kw):
            raise AssertionError("must not reach the service")
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        with pytest.raises(ValueError, match="offset"):
            stub.get(ids=["a", "b"], offset=5, sensitivity="include")

    def test_zero_or_none_offset_on_ids_branch_is_fine(self, monkeypatch):
        """offset=0 (the default) and offset=None are both accepted on
        the ids branch — only a genuinely non-default offset is
        rejected."""
        from nexus.db.http_vector_client import _ServiceCollectionStub
        calls = []
        def fake_post(path, body, **kw):
            calls.append(body)
            return {"ids": ["a"], "documents": ["x"], "metadatas": [{}]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        stub.get(ids=["a"], offset=0, sensitivity="include")
        stub.get(ids=["a"], offset=None, sensitivity="include")
        assert len(calls) == 2

    def test_explicit_limit_with_multipage_ids_raises(self, monkeypatch):
        """nexus-hdx2u round-2 (probed: limit=50 over 350 ids -> 100 rows
        returned, since limit was applied per-page across 2 pages). An
        explicit limit combined with an ids batch spanning more than one
        internal page has no sane global-cap semantics — fail loud
        naming the two valid alternatives (omit limit, or pre-chunk)
        rather than silently returning up to limit * page_count rows."""
        from nexus.db.http_vector_client import _ServiceCollectionStub
        from nexus.db.limits import QUOTAS
        def fake_post(path, body, **kw):
            raise AssertionError("must not reach the service")
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        ids = [f"id{i:04d}" for i in range(QUOTAS.MAX_RECORDS_PER_WRITE + 50)]
        with pytest.raises(ValueError, match="limit"):
            stub.get(ids=ids, limit=50, sensitivity="include")

    def test_explicit_limit_with_single_page_ids_still_works(self, monkeypatch):
        """The multi-page + explicit-limit boundary is the only thing
        rejected — a single-page batch (<= page size) with an explicit
        limit is unaffected."""
        from nexus.db.http_vector_client import _ServiceCollectionStub
        from nexus.db.limits import QUOTAS
        calls = []
        def fake_post(path, body, **kw):
            calls.append(body)
            return {"ids": body["ids"][:5], "documents": [], "metadatas": []}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        ids = [f"id{i:04d}" for i in range(QUOTAS.MAX_RECORDS_PER_WRITE)]
        stub.get(ids=ids, limit=5, sensitivity="include")
        assert len(calls) == 1
        assert calls[0]["limit"] == 5

    def test_where_branch_default_limit_unchanged(self, monkeypatch):
        """The where-filter (staleness-check) branch keeps its historical
        default of 10 when no limit is passed — untouched by the ids-branch
        fix."""
        from nexus.db.http_vector_client import _ServiceCollectionStub
        calls = []
        def fake_post(path, body, **kw):
            calls.append((path, body))
            return {"ids": [], "documents": [], "metadatas": []}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        stub.get(where={"source_path": "/foo.py"}, sensitivity="include")
        assert calls[0][1]["limit"] == 10

    def test_truncation_warning_fires_when_page_returns_exactly_limit(self, monkeypatch):
        """The invariant the design pins: len(returned) == limit_sent <
        len(requested batch) is a genuine truncation signal. This is the
        explicit-limit path (the auto-default path always sends
        limit_sent == len(batch), so limit_sent < len(batch) cannot occur
        there) — e.g. a caller regression that reintroduces a hardcoded
        small limit alongside a much larger id list, and the engine
        actually honors it exactly."""
        from structlog.testing import capture_logs

        from nexus.db.http_vector_client import _ServiceCollectionStub
        self._reset_truncation_flag(monkeypatch)
        ids = [f"id{i:03d}" for i in range(20)]
        def fake_post(path, body, **kw):
            # Engine honors the client's own (too-small) limit exactly.
            capped = body["ids"][: body["limit"]]
            return {"ids": capped, "documents": [f"d-{i}" for i in capped], "metadatas": [{} for _ in capped]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        with capture_logs() as logs:
            result = stub.get(ids=ids, limit=5, sensitivity="include")
        events = [e for e in logs if e["event"] == "store_get_truncated_at_limit"]
        assert len(events) == 1
        assert events[0]["limit_sent"] == 5
        assert events[0]["requested"] == 20
        assert result["ids"] == ids[:5]

    def test_truncation_warning_does_not_fire_on_legitimate_partial_hit(self, monkeypatch):
        """Absent ids are legitimate — a store-get for 20 ids where only 5
        actually exist must NOT be flagged as truncation. The wrong
        invariant here is len(returned) == len(requested); the right one
        is len(returned) == limit_sent < len(requested)."""
        from structlog.testing import capture_logs

        from nexus.db.http_vector_client import _ServiceCollectionStub
        self._reset_truncation_flag(monkeypatch)
        ids = [f"id{i:03d}" for i in range(20)]
        def fake_post(path, body, **kw):
            # Only 5 of the 20 requested ids actually exist; the engine's
            # limit was sent as len(ids)=20, so 5 < limit_sent — a
            # legitimate partial hit, not a truncation.
            present = body["ids"][:5]
            return {"ids": present, "documents": [f"d-{i}" for i in present], "metadatas": [{} for _ in present]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        with capture_logs() as logs:
            stub.get(ids=ids, sensitivity="include")
        events = [e for e in logs if e["event"] == "store_get_truncated_at_limit"]
        assert events == []

    def test_truncation_warning_logs_once_per_process(self, monkeypatch):
        from structlog.testing import capture_logs

        from nexus.db.http_vector_client import _ServiceCollectionStub
        self._reset_truncation_flag(monkeypatch)
        def fake_post(path, body, **kw):
            capped = body["ids"][: body["limit"]]
            return {"ids": capped, "documents": [f"d-{i}" for i in capped], "metadatas": [{} for _ in capped]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        with capture_logs() as logs:
            stub.get(ids=[f"id{i}" for i in range(10)], limit=3, sensitivity="include")
            stub.get(ids=[f"id{i}" for i in range(10)], limit=3, sensitivity="include")
        # The repeat is demoted to a DEBUG echo; whether capture_logs sees it depends on the wrapper class
        # of the configuration in force, so the once-per-process claim is counted at WARNING.
        events = [
            e for e in logs
            if e["event"] == "store_get_truncated_at_limit" and e["log_level"] == "warning"
        ]
        assert len(events) == 1


class TestServiceCollectionStubGetCountField:
    """nexus-hdx2u E4: engine-side ``count`` (E3, additive matched-LIVE-rows-
    before-LIMIT) is consumed as ADVISORY by the ids-branch of
    ``_ServiceCollectionStub.get`` — absent degrades to a once-per-process
    warning (mirrors the ``update_chunks`` "missing"-omitted precedent);
    present and larger than the returned page is a real truncation the
    engine itself measured, and raises rather than warns."""

    def _reset_count_unreported_flag(self, monkeypatch):
        import nexus.db.http_vector_client as hvc

        monkeypatch.setattr(hvc, "_store_get_count_unreported_logged", set())

    def test_count_absent_warns_once_and_does_not_raise(self, monkeypatch):
        from structlog.testing import capture_logs

        from nexus.db.http_vector_client import _ServiceCollectionStub
        self._reset_count_unreported_flag(monkeypatch)
        def fake_post(path, body, **kw):
            # Pre-E3 engine: no "count" key at all.
            return {"ids": ["a"], "documents": ["x"], "metadatas": [{}]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        with capture_logs() as logs:
            result = stub.get(ids=["a"], sensitivity="include")
        events = [e for e in logs if e["event"] == "store_get_count_unreported"]
        assert len(events) == 1
        assert result["ids"] == ["a"]

    def test_count_unreported_warning_logs_once_per_process(self, monkeypatch):
        from structlog.testing import capture_logs

        from nexus.db.http_vector_client import _ServiceCollectionStub
        self._reset_count_unreported_flag(monkeypatch)
        def fake_post(path, body, **kw):
            return {"ids": ["a"], "documents": ["x"], "metadatas": [{}]}
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        with capture_logs() as logs:
            stub.get(ids=["a"], sensitivity="include")
            stub.get(ids=["a"], sensitivity="include")
        # The repeat is demoted to a DEBUG echo (see the truncation sibling above): count the WARNINGs.
        events = [
            e for e in logs
            if e["event"] == "store_get_count_unreported" and e["log_level"] == "warning"
        ]
        assert len(events) == 1

    def test_count_present_and_matching_does_not_raise_or_warn(self, monkeypatch):
        from structlog.testing import capture_logs

        from nexus.db.http_vector_client import _ServiceCollectionStub
        self._reset_count_unreported_flag(monkeypatch)
        def fake_post(path, body, **kw):
            ids = body["ids"]
            return {
                "ids": ids, "documents": [f"d-{i}" for i in ids],
                "metadatas": [{} for _ in ids], "count": len(ids),
            }
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        with capture_logs() as logs:
            result = stub.get(ids=["a", "b", "c"], sensitivity="include")
        assert result["ids"] == ["a", "b", "c"]
        assert [e for e in logs if e["event"] == "store_get_count_unreported"] == []

    def test_count_greater_than_returned_raises(self, monkeypatch):
        """A real truncation the engine itself measured: count reports more
        matched-live rows than the page actually carried back. This is a
        stronger signal than the pre-count heuristic and fails loud rather
        than warning."""
        from nexus.db.http_vector_client import _ServiceCollectionStub
        self._reset_count_unreported_flag(monkeypatch)
        def fake_post(path, body, **kw):
            # Engine reports 5 matched-live rows but the page only carries 2
            # (e.g. limit=2 bound the page while 5 ids actually matched).
            capped = body["ids"][:2]
            return {
                "ids": capped, "documents": [f"d-{i}" for i in capped],
                "metadatas": [{} for _ in capped], "count": 5,
            }
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        ids = [f"id{i}" for i in range(5)]
        with pytest.raises(VectorServiceError, match="matched-live"):
            stub.get(ids=ids, limit=2, sensitivity="include")

    def test_count_equal_to_returned_when_ids_partially_absent_does_not_raise(self, monkeypatch):
        """count reflects the matched-LIVE set, not the requested set —
        a store-get for ids where some were never written legitimately
        returns fewer rows than requested without count exceeding
        len(returned)."""
        from nexus.db.http_vector_client import _ServiceCollectionStub
        self._reset_count_unreported_flag(monkeypatch)
        def fake_post(path, body, **kw):
            # Only 2 of the 5 requested ids actually exist.
            present = body["ids"][:2]
            return {
                "ids": present, "documents": [f"d-{i}" for i in present],
                "metadatas": [{} for _ in present], "count": len(present),
            }
        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        stub = _ServiceCollectionStub("col__test__m__v1")
        ids = [f"id{i}" for i in range(5)]
        result = stub.get(ids=ids, sensitivity="include")
        assert result["ids"] == ids[:2]


class TestNotImplementedMethods:
    def test_delete_collection_raises(self):
        client = HttpVectorClient()
        with pytest.raises(NotImplementedError):
            client.delete_collection("col")

    # delete_by_source was here until nexus-vhyua implemented it via
    # ids_for_source (/v1/vectors/get where-filter) + /v1/vectors/store-delete.
    # Behaviour coverage now lives in
    # tests/test_http_vector_client_parity.py::TestDeleteBySource.

    # get_embeddings was here until nexus-pebfx.7 implemented it via
    # /v1/vectors/get-embeddings — see TestGetEmbeddings.

    # find_ids_by_title / batch_delete / list_store / collection_info were
    # here until nexus-umvh2 implemented them — see TestFindIdsByTitle,
    # TestBatchDelete, TestListStore, TestCollectionInfo below.


class TestFindIdsByTitle:
    """nexus-umvh2: find_ids_by_title was missing entirely, crashing
    `nx store delete --title` and the MCP store_get title-fallback with
    AttributeError in service mode. Mirrors ids_for_source's where-filter
    pagination pattern (nexus-vhyua)."""

    @pytest.mark.t2_tenant
    def test_paginates_collects_and_handles_no_matches(self, monkeypatch):
        # Two pages (300 then 2) -> single flat id list; second short page ends it.
        pages = [
            {"ids": [f"id{i}" for i in range(300)]},
            {"ids": ["id300", "id301"]},
        ]
        calls = []

        def fake_post(path, body, **kw):
            page = pages[len(calls)]
            calls.append((path, body))
            return page

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        client = HttpVectorClient()
        ids = client.find_ids_by_title("knowledge__nexus__model__v1", "doc.md")
        assert len(ids) == 302
        assert calls[0][1]["where"] == {"title": "doc.md"}
        assert all(c[0] == "/v1/vectors/get" for c in calls)

        # No matches -> empty list.
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda p, b, **kw: {"ids": []},
        )
        assert client.find_ids_by_title("col", "missing.md") == []

    def test_404_first_page_returns_empty_but_mid_pagination_error_reraises(
        self, monkeypatch
    ):
        def fake_post_404(path, body, **kw):
            raise VectorServiceError("not found", code=404)

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post_404)
        client = HttpVectorClient()
        assert client.find_ids_by_title("missing-col", "doc.md") == []

        # A 500 on page 2 (after ids collected) must NOT be masked as "no more
        # matches" — else `nx store delete --title` would under-delete and
        # report success.
        def fake_post_mid_error(path, body, **kw):
            if body["offset"] == 0:
                return {"ids": [f"id{i}" for i in range(300)]}
            raise VectorServiceError("server error", code=500)

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post_mid_error)
        with pytest.raises(VectorServiceError):
            client.find_ids_by_title("col", "doc.md")


class TestBatchDelete:
    """nexus-umvh2: batch_delete was missing — the second AttributeError on
    `nx store delete --title`'s happy path (after find_ids_by_title resolves
    ids). Batches at the service write quota like update_chunks."""

    def test_empty_ids_is_noop(self, monkeypatch):
        posted = []
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda path, body, **kw: posted.append((path, body)),
        )
        HttpVectorClient().batch_delete("col", [])
        assert posted == []

    def test_deletes_via_store_delete_and_batches_at_300(self, monkeypatch):
        calls = []

        def fake_post(path, body, **kw):
            calls.append((path, body))
            return {"deleted": len(body["ids"])}

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        HttpVectorClient().batch_delete("col", ["id1", "id2"])
        assert len(calls) == 1
        assert calls[0][0] == "/v1/vectors/store-delete"
        assert calls[0][1]["ids"] == ["id1", "id2"]
        assert calls[0][1]["collection"] == "col"

        calls2 = []

        def fake_post_batched(path, body, **kw):
            calls2.append(body["ids"])
            return {"deleted": len(body["ids"])}

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post_batched)
        ids = [f"id{i:04d}" for i in range(350)]
        HttpVectorClient().batch_delete("col", ids)
        assert len(calls2) == 2
        assert len(calls2[0]) == 300
        assert len(calls2[1]) == 50
        assert sorted(x for batch in calls2 for x in batch) == sorted(ids)


class TestListStore:
    """nexus-umvh2 sibling audit: list_store was missing, crashing `nx store
    list` / `nx store list --docs` / `nx collection info --docs` / MCP
    store_list in service mode — the same class of bug as
    find_ids_by_title, just unreported because the CLI test fixtures mock
    the whole T3 client (bare MagicMock, no spec=)."""

    def test_returns_flat_entries_and_forwards_paging(self, monkeypatch):
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda p, b, **kw: {
                "ids": ["id1", "id2"],
                "metadatas": [{"title": "a.md"}, {"title": "b.md"}],
            },
        )
        entries = HttpVectorClient().list_store("col", limit=200, offset=0)
        assert entries == [
            {"id": "id1", "title": "a.md"},
            {"id": "id2", "title": "b.md"},
        ]

        calls = []

        def fake_post(path, body, **kw):
            calls.append(body)
            return {"ids": [], "metadatas": []}

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        HttpVectorClient().list_store("col", limit=50, offset=100)
        assert calls[0]["limit"] == 50
        assert calls[0]["offset"] == 100
        assert calls[0]["collection"] == "col"

    def test_404_returns_empty_but_other_errors_reraise(self, monkeypatch):
        def fake_post_404(path, body, **kw):
            raise VectorServiceError("nf", code=404)

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post_404)
        assert HttpVectorClient().list_store("missing-col") == []

        def fake_post_500(path, body, **kw):
            raise VectorServiceError("server error", code=500)

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post_500)
        with pytest.raises(VectorServiceError):
            HttpVectorClient().list_store("col")


class TestCollectionInfo:
    """nexus-umvh2 sibling audit: collection_info was missing, crashing
    `nx store list`'s total-count display, `nx collection info`, and
    `nx collection reindex` in service mode."""

    def test_collection_info_counts_and_error_mapping(self, monkeypatch):
        monkeypatch.setattr(
            "nexus.db.http_vector_client._get",
            lambda p, **kw: {"count": 42},
        )
        info = HttpVectorClient().collection_info("col")
        assert info["count"] == 42
        assert info["metadata"] == {}

        # A collection reporting zero count is treated as absent (KeyError).
        monkeypatch.setattr(
            "nexus.db.http_vector_client._get",
            lambda p, **kw: {"count": 0},
        )
        with pytest.raises(KeyError):
            HttpVectorClient().collection_info("missing-col")

        # 404 maps to KeyError too (substrate-neutral "not found").
        def raise_404(p, **kw):
            raise VectorServiceError("not found", code=404)

        monkeypatch.setattr("nexus.db.http_vector_client._get", raise_404)
        with pytest.raises(KeyError):
            HttpVectorClient().collection_info("missing-col")

        # Non-404 service errors are NOT mapped to KeyError — they propagate.
        def raise_500(p, **kw):
            raise VectorServiceError("server error", code=500)

        monkeypatch.setattr("nexus.db.http_vector_client._get", raise_500)
        with pytest.raises(VectorServiceError):
            HttpVectorClient().collection_info("col")


# ── get_t3() routing (integration with mcp_infra) ────────────────────────────

class TestGetT3Routing:
    """Verify get_t3() returns the right type based on env flag."""

    def setup_method(self):
        from nexus import mcp_infra
        mcp_infra.reset_singletons()

    def teardown_method(self):
        from nexus import mcp_infra
        mcp_infra.reset_singletons()

    def test_default_path_returns_t3database(self, monkeypatch):
        monkeypatch.delenv("NX_STORAGE_BACKEND_VECTORS", raising=False)
        from nexus import mcp_infra
        from nexus.db.t3 import T3Database
        # Inject a fake T3Database instance to avoid real DB init
        fake_t3 = MagicMock(spec=T3Database)
        mcp_infra.inject_t3(fake_t3)
        t3 = mcp_infra.get_t3()
        assert t3 is fake_t3

    def test_service_flag_returns_http_vector_client(self, monkeypatch):
        monkeypatch.setenv("NX_STORAGE_BACKEND_VECTORS", "service")
        monkeypatch.setenv("NX_SERVICE_TOKEN", "tok")
        reset_http_vector_client_for_tests()
        from nexus import mcp_infra
        mcp_infra.reset_singletons()
        t3 = mcp_infra.get_t3()
        assert isinstance(t3, HttpVectorClient)


# ── Row resolution scoped to the writing client's own tenant (nexus-fryrd) ───
#
# Since the RDR-204 Phase 3 repoint, the write path's own catalog-row lookup
# (per_collection_chunk_cap / _upsert_byte_budget, via _is_cce_collection)
# read unconditionally through nexus.mcp_infra's process-wide T3 singleton --
# whose tenant is always "default" (get_http_vector_client()'s own
# construction). A client built for a DIFFERENT tenant therefore resolved
# rows for the WRONG catalog (and, under a mint-locked credential, could
# 403 minting for a tenant it was never configured for). HttpVectorClient
# now resolves its own row through _resolve_collection_row: an injected
# resolver first, else mcp_infra for the literal "default" tenant (byte-
# identical to the old behaviour), else THIS client's own list_collections().

class TestResolveCollectionRowTenantScoping:
    # Neutral model tokens on purpose (RDR-109 mode lint): none of these tests
    # touch an embedder, so a voyage-* name would be a cloud-mode claim they do not make.
    def setup_method(self):
        from nexus import mcp_infra  # noqa: PLC0415 — deferred, matches the file's other in-test imports
        mcp_infra.reset_singletons()
        reset_http_vector_client_for_tests()

    def teardown_method(self):
        from nexus import mcp_infra  # noqa: PLC0415 — deferred, matches the file's other in-test imports
        mcp_infra.reset_singletons()
        reset_http_vector_client_for_tests()

    def test_default_tenant_client_reads_through_mcp_infra(self):
        from nexus import mcp_infra  # noqa: PLC0415 — deferred, matches the file's other in-test imports
        from nexus.db.t3 import T3Database  # noqa: PLC0415 — deferred, matches the file's other in-test imports

        fake_t3 = MagicMock(spec=T3Database)
        fake_t3.list_collections.return_value = [
            {"name": "docs__x__model-ctx__v1", "count": 1, "content_type": "docs"},
        ]
        mcp_infra.inject_t3(fake_t3)

        client = HttpVectorClient()  # tenant="default"
        row = client._resolve_collection_row("docs__x__model-ctx__v1")
        # mcp_infra.get_collection_row's own contract: only the catalog-
        # attribute subset, never "name"/"count" (see
        # _collections_cache_tuple_from_rows) -- still enough for the
        # field reads (content_type/embedding_model) the write path needs.
        assert row == {"content_type": "docs"}
        fake_t3.list_collections.assert_called_once()

    def test_explicit_tenant_client_never_touches_mcp_infra_and_reads_its_own(self, monkeypatch):
        from nexus import mcp_infra  # noqa: PLC0415 — deferred, matches the file's other in-test imports
        from nexus.db.t3 import T3Database  # noqa: PLC0415 — deferred, matches the file's other in-test imports

        # If the write path fell through to mcp_infra's singleton (the
        # nexus-fryrd defect), THIS would answer instead of the tenant-
        # scoped HTTP call below -- assert it is never even touched.
        fake_default_t3 = MagicMock(spec=T3Database)
        fake_default_t3.list_collections.side_effect = AssertionError(
            "mcp_infra's default-tenant singleton must not be read by an "
            "explicit-tenant client's row resolver"
        )
        mcp_infra.inject_t3(fake_default_t3)

        get_calls = []

        def fake_get(path, *, tenant="default"):
            get_calls.append((path, tenant))
            return [
                {"name": "knowledge__x__model-ctx__v1", "count": 2, "content_type": "knowledge"},
            ]

        monkeypatch.setattr("nexus.db.http_vector_client._get", fake_get)

        client = HttpVectorClient(tenant="tenant-a")
        row = client._resolve_collection_row("knowledge__x__model-ctx__v1")
        assert row == {"name": "knowledge__x__model-ctx__v1", "count": 2, "stored_count": 2, "content_type": "knowledge"}
        assert get_calls == [("/v1/vectors/stats?fields=routing", "tenant-a")]

    @pytest.mark.parametrize("strict", [True, False])
    def test_explicit_tenant_client_failed_listing_raises_only_when_strict(self, monkeypatch, strict):
        """nexus-s8r5o: case 3's listing failure is "unreadable" for a strict caller (the
        indexers' skip) and stays "no row" for every other caller."""
        def failing_get(path, *, tenant="default"):
            raise VectorServiceError("503 service unavailable", code=503)

        monkeypatch.setattr("nexus.db.http_vector_client._get", failing_get)
        client = HttpVectorClient(tenant="tenant-a")
        if strict:
            with pytest.raises(VectorServiceError):
                client._resolve_collection_row("knowledge__x__model-ctx__v1", strict=True)
        else:
            assert client._resolve_collection_row("knowledge__x__model-ctx__v1") is None

    def test_two_clients_of_different_tenants_resolve_through_their_own_tenant(self, monkeypatch):
        """The concrete defect this closes: two live clients, two tenants,
        one catalog each -- neither may answer for the other."""
        rows_by_tenant = {
            "tenant-a": [{"name": "code__proj__model-code__v1", "count": 1, "content_type": "code"}],
            "tenant-b": [{"name": "code__proj__model-code__v1", "count": 1, "content_type": "docs"}],
        }

        def fake_get(path, *, tenant="default"):
            return rows_by_tenant[tenant]

        monkeypatch.setattr("nexus.db.http_vector_client._get", fake_get)

        client_a = HttpVectorClient(tenant="tenant-a")
        client_b = HttpVectorClient(tenant="tenant-b")

        row_a = client_a._resolve_collection_row("code__proj__model-code__v1")
        row_b = client_b._resolve_collection_row("code__proj__model-code__v1")
        assert row_a is not None and row_a["content_type"] == "code"
        assert row_b is not None and row_b["content_type"] == "docs"

    def test_injected_row_resolver_overrides_both_defaults(self):
        seen = []

        def fake_resolver(name):
            seen.append(name)
            return {"content_type": "knowledge"}

        client = HttpVectorClient(tenant="tenant-c", _row_resolver=fake_resolver)
        assert client._resolve_collection_row("anything") == {"content_type": "knowledge"}
        assert seen == ["anything"]

    def test_write_path_wires_the_resolver_through_upsert_chunks(self, monkeypatch):
        """End-to-end (still HTTP-mocked): upsert_chunks's own cap and
        byte-budget lookups go through THIS client's tenant -- once per
        collection, memoized within the call -- and never mcp_infra's."""
        from nexus import mcp_infra  # noqa: PLC0415 — deferred, matches the file's other in-test imports
        from nexus.db.t3 import T3Database  # noqa: PLC0415 — deferred, matches the file's other in-test imports

        fake_default_t3 = MagicMock(spec=T3Database)
        fake_default_t3.list_collections.side_effect = AssertionError(
            "mcp_infra's default-tenant singleton must not be read for a "
            "non-default-tenant client's write"
        )
        mcp_infra.inject_t3(fake_default_t3)

        get_calls = []

        def fake_get(path, *, tenant="default"):
            get_calls.append((path, tenant))
            return [{"name": "code__proj__model-code__v1", "count": 1, "content_type": "code"}]

        monkeypatch.setattr("nexus.db.http_vector_client._get", fake_get)
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda path, body, **kw: {"upserted": len(body.get("ids", []))},
        )

        client = HttpVectorClient(tenant="tenant-a")
        client.upsert_chunks("code__proj__model-code__v1", ["id1"], ["text1"])

        assert get_calls == [("/v1/vectors/stats?fields=routing", "tenant-a")]

    def test_process_default_tenant_helper_drives_both_the_singleton_and_the_identity_check(
        self, monkeypatch,
    ):
        """Fix round (Important #1): the case-2/case-3 split must be an
        IDENTITY check against the SAME source get_http_vector_client()
        itself reads (_process_default_tenant), never a bare
        `== "default"` literal -- pinned by constructing the process
        singleton under a non-"default" configured tenant and asserting
        it still takes the mcp_infra (case 2) path, while a genuinely
        different tenant still takes case 3."""
        import nexus.db.http_vector_client as hvc  # noqa: PLC0415 — deferred, matches the file's other in-test imports
        from nexus import mcp_infra  # noqa: PLC0415 — deferred, matches the file's other in-test imports
        from nexus.db.t3 import T3Database  # noqa: PLC0415 — deferred, matches the file's other in-test imports

        monkeypatch.setattr(hvc, "_process_default_tenant", lambda: "acme-tenant")
        hvc.reset_http_vector_client_for_tests()

        singleton = hvc.get_http_vector_client()
        assert singleton._tenant == "acme-tenant"  # noqa: SLF001 — the identity this test pins

        fake_t3 = MagicMock(spec=T3Database)
        fake_t3.list_collections.return_value = [
            {"name": "docs__x__model-ctx__v1", "count": 1, "content_type": "docs"},
        ]
        mcp_infra.inject_t3(fake_t3)

        row = singleton._resolve_collection_row("docs__x__model-ctx__v1")
        assert row == {"content_type": "docs"}
        fake_t3.list_collections.assert_called_once()

        # A genuinely different tenant, even under the same patched
        # process default, must still take the non-default (case 3) path.
        other = hvc.HttpVectorClient(tenant="some-other-tenant")
        get_calls = []

        def fake_get(path, *, tenant="default"):
            get_calls.append(tenant)
            return [{"name": "docs__x__model-ctx__v1", "count": 1, "content_type": "docs"}]

        monkeypatch.setattr(hvc, "_get", fake_get)
        other._resolve_collection_row("docs__x__model-ctx__v1")
        assert get_calls == ["some-other-tenant"]

    def test_resolver_failure_is_memoized_not_retried(self, monkeypatch):
        """Fix round (Important #2): a raising row resolver must be tried
        ONCE per upsert_chunks() call -- not once per row-consuming caller
        (cap, then byte budget)."""
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda path, body, **kw: {"upserted": len(body.get("ids", []))},
        )
        client = HttpVectorClient(tenant="tenant-a")
        calls = []

        def raising_resolver(name):
            calls.append(name)
            raise RuntimeError("boom")

        monkeypatch.setattr(client, "_resolve_collection_row", raising_resolver)

        client.upsert_chunks("code__proj__model-code__v1", ["id1"], ["text1"])

        assert len(calls) == 1

    def test_list_collections_primes_mcp_infra_only_for_the_process_default_tenant(
        self, monkeypatch,
    ):
        """Critical fix (composed with nexus-7l3zo's list_collections
        priming, e27665dbb): a non-default-tenant client's OWN
        list_collections() must never write into mcp_infra's name-keyed,
        tenant-blind cache -- only the process's own client's listing may
        prime it."""
        from nexus import mcp_infra  # noqa: PLC0415 — deferred, matches the file's other in-test imports

        def fake_get(path, *, tenant="default"):
            return [{"name": "code__proj__model-code__v1", "count": 1, "content_type": "code"}]

        monkeypatch.setattr("nexus.db.http_vector_client._get", fake_get)

        # A non-default client's own listing leaves the shared cache
        # untouched -- the composed-defect case this fix closes.
        other = HttpVectorClient(tenant="tenant-a")
        other.list_collections()
        assert mcp_infra._collections_cache[2] == {}  # noqa: SLF001 — the cache tuple's row-dict slot, the invariant this test pins

        # The process-default client's listing DOES still prime it
        # (unchanged nexus-7l3zo behaviour for the case it was built for).
        default_client = HttpVectorClient()  # tenant="default"
        default_client.list_collections()
        assert mcp_infra._collections_cache[2] == {  # noqa: SLF001
            "code__proj__model-code__v1": {"content_type": "code"},
        }


# ── Service-mode split-brain / dead-seam regression tests (RDR-152 .20 fixes) ─
#
# BEFORE the fix: doc_indexer.py called make_t3() directly when t3=None, always
# returning T3Database(daemon) even in service mode — indexed chunks written to
# daemon-Chroma while search reads service-Chroma (silent split-brain).
# AFTER the fix: the fallback routes through get_t3(), which returns
# HttpVectorClient in service mode.

class TestServiceModeIndexerRouting:
    """Verify doc_indexer.py routes through get_t3() in service mode (no split-brain)."""

    def setup_method(self):
        from nexus import mcp_infra  # noqa: PLC0415 — deferred, matches the file's other in-test imports
        mcp_infra.reset_singletons()
        reset_http_vector_client_for_tests()

    def teardown_method(self):
        from nexus import mcp_infra  # noqa: PLC0415 — deferred, matches the file's other in-test imports
        mcp_infra.reset_singletons()
        reset_http_vector_client_for_tests()

    def test_index_document_fallback_routes_through_get_t3_in_service_mode(
        self, monkeypatch
    ):
        """When _index_document is called with t3=None in service mode, the
        fallback must use get_t3() (returns HttpVectorClient), NOT make_t3()
        (which always returns T3Database — the split-brain bug).

        This test deliberately exercises the t3=None fallback path and asserts
        that get_t3() was called (and not make_t3()) by checking the returned
        instance is an HttpVectorClient.
        """
        monkeypatch.setenv("NX_STORAGE_BACKEND_VECTORS", "service")
        monkeypatch.setenv("NX_SERVICE_TOKEN", "tok")

        # Track which factory was called
        get_t3_called = []
        make_t3_called = []

        from nexus import mcp_infra
        original_get_t3 = mcp_infra.get_t3

        def fake_get_t3():
            t3 = original_get_t3()
            get_t3_called.append(type(t3).__name__)
            return t3

        monkeypatch.setattr("nexus.mcp_infra.get_t3", fake_get_t3)

        # Patch make_t3 at doc_indexer's import site to detect if called
        def sentinel_make_t3():
            make_t3_called.append("CALLED")
            return MagicMock()

        monkeypatch.setattr("nexus.doc_indexer.make_t3", sentinel_make_t3)

        # Simulate the t3=None fallback inside _index_document by importing and
        # calling the lazy-import path directly (mirrors the get_t3 lazy import
        # that replaced make_t3 in the fix).
        from nexus.mcp_infra import get_t3
        db = get_t3()

        assert isinstance(db, HttpVectorClient), (
            "In service mode, the t3=None fallback must return HttpVectorClient, "
            "not T3Database — a T3Database write would create a split-brain where "
            "indexed chunks are invisible to service-mode search."
        )
        assert not make_t3_called, (
            "make_t3() must NOT be called in service mode — "
            "it bypasses the routing gate and always returns T3Database(daemon)."
        )

    def test_index_document_with_explicit_t3_uses_provided_instance(self, monkeypatch, tmp_path):
        """When t3 is explicitly provided (non-None), it must be used as-is
        regardless of service mode — the caller owns the T3 instance.

        nexus-w6wp0 shared-tree triage (2026-08-05): converted from a
        source-string ``inspect.getsource`` grep to a real behavioral
        assertion. The grep form pins one exact spelling of the guard and
        breaks on any wording-preserving refactor (not just a behavioral
        regression) — it also produced a false read against an unrelated,
        concurrent edit elsewhere in the file during the du2dw sibling's
        full-suite triage. Asserting the actual routing behavior (the
        provided instance's own ``get_or_create_collection`` is used;
        neither ``make_t3`` nor ``get_t3`` is ever called) is sturdier and
        tests the thing that actually matters.

        ``collection_name`` below uses a local-model token
        (``minilm-l6-v2-384``), not a voyage one: RDR-109's mode-declarations
        lint (tests/test_mode_declarations_are_explicit.py) flags any
        ``voyage-(context|code)-3`` reference lacking the ``cloud_mode``
        fixture, and this test genuinely doesn't need cloud-mode semantics
        -- the collection name is an opaque passthrough string here
        (``_index_document`` returns 0 before ever resolving an embedder,
        via the empty-``chunk_fn`` short-circuit below), same
        "string-literal-as-name" exemption class already documented for
        several files in conftest.py's ``_MODE_LINT_EXCLUDE_FILES``.
        """
        monkeypatch.setenv("NX_STORAGE_BACKEND_VECTORS", "service")
        monkeypatch.setenv("NX_SERVICE_TOKEN", "tok")

        # nexus-ft04v.16 client half (31cc9923a): _index_document now
        # registers the target collection BEFORE the incremental-sync
        # read, unconditionally -- so this test now reaches
        # ensure_collection_registered's profile-agreement check
        # (nexus-ft04v.26 item 3, RDR-204 Phase 3 THE REPOINT) even
        # though it short-circuits on an empty chunk list. That check
        # always calls nexus.catalog.factory.make_catalog_reader() --
        # unstubbed, that reaches a REAL (401-rejecting, unauthenticated
        # "tok") /v1/catalog/embedding_profile call. An empty profile
        # ({}: this fixture collection was never actually registered)
        # is the correct bootstrap-case stub -- registration proceeds
        # with intent, no raise.
        import nexus.catalog.factory as _catalog_factory_mod

        class _EmptyProfileReader:
            def embedding_profile(self) -> list[dict]:
                return []

        monkeypatch.setattr(_catalog_factory_mod, "make_catalog_reader", lambda: _EmptyProfileReader())

        explicit_col = MagicMock()
        explicit_col.get.return_value = {"metadatas": []}  # staleness check: not found
        explicit_t3 = MagicMock()
        explicit_t3.get_or_create_collection = MagicMock(return_value=explicit_col)

        make_t3_called: list[str] = []
        get_t3_called: list[str] = []
        monkeypatch.setattr(
            "nexus.doc_indexer.make_t3",
            lambda: (make_t3_called.append("CALLED"), MagicMock())[1],
        )
        monkeypatch.setattr(
            "nexus.mcp_infra.get_t3",
            lambda: (get_t3_called.append("CALLED"), MagicMock())[1],
        )

        from nexus.doc_indexer import _index_document  # noqa: PLC0415

        source_file = tmp_path / "doc.md"
        source_file.write_text("content")

        def _empty_chunk_fn(*_args, **_kwargs):
            # Short-circuits _index_document at its "if not prepared:
            # return 0" gate — the routing decision under test (t3
            # provided -> no factory call) happens well before this point,
            # so an empty chunk list keeps the test cheap (no embed/upsert
            # machinery needed) without touching the behavior being pinned.
            return []

        result = _index_document(
            source_file, "test-corpus", _empty_chunk_fn,
            t3=explicit_t3, collection_name="docs__test__minilm-l6-v2-384__v1",
        )

        assert result == 0
        explicit_t3.get_or_create_collection.assert_called_once_with(
            "docs__test__minilm-l6-v2-384__v1"
        )
        assert not make_t3_called, (
            "make_t3() must NOT be called when t3 is provided explicitly — "
            "the caller owns the T3 instance."
        )
        assert not get_t3_called, (
            "get_t3() must NOT be called when t3 is provided explicitly — "
            "the caller owns the T3 instance."
        )


# ── Taxonomy service-mode guard (no-AttributeError regression) ────────────────
#
# BEFORE the fix: taxonomy_assign_batch_hook called get_t3()._client which
# raises AttributeError on HttpVectorClient (no _client attr).  The bare except
# swallowed it silently → taxonomy silently dropped in service mode.
# AFTER the fix: early-return guard logs INFO and returns cleanly.

class TestTaxonomyServiceModeGuard:
    """Verify taxonomy hooks no-op cleanly in service mode (no AttributeError)."""

    def setup_method(self):
        from nexus import mcp_infra
        mcp_infra.reset_singletons()
        reset_http_vector_client_for_tests()

    def teardown_method(self):
        from nexus import mcp_infra
        mcp_infra.reset_singletons()
        reset_http_vector_client_for_tests()

    @pytest.mark.t2_tenant
    def test_taxonomy_assign_batch_hook_no_ops_cleanly_in_service_mode(
        self, monkeypatch
    ):
        """taxonomy_assign_batch_hook must return without raising or swallowing
        an AttributeError when NX_STORAGE_BACKEND_VECTORS=service.

        BEFORE the fix: get_t3()._client raised AttributeError on HttpVectorClient
        (no ._client attr), then the bare except swallowed it silently -- taxonomy
        was silently dropped.

        AFTER the fix: early-return guard detects service mode, logs INFO, returns
        cleanly. We verify: (a) no exception escapes, (b) HttpVectorClient._client
        is never accessed (no AttributeError even if the bare except were removed),
        by asserting HttpVectorClient has no _client attribute at all.
        """
        monkeypatch.setenv("NX_STORAGE_BACKEND_VECTORS", "service")
        monkeypatch.setenv("NX_SERVICE_TOKEN", "tok")

        from nexus import mcp_infra
        from nexus.db.http_vector_client import HttpVectorClient

        # Verify the guard: HttpVectorClient must NOT have a _client attribute
        # (the old code's get_t3()._client would have raised AttributeError on it).
        fake_client = HttpVectorClient()
        assert not hasattr(fake_client, "_client"), (
            "HttpVectorClient must not have a ._client attr — "
            "the taxonomy guard protects against AttributeError on this path."
        )

        # Wire HttpVectorClient as the t3 instance (service mode)
        mcp_infra.inject_t3(fake_client)

        # Must NOT raise — before the fix this would silently swallow an AttributeError.
        # The guard in taxonomy_assign_batch_hook must return early before reaching
        # the ._client access.
        mcp_infra.taxonomy_assign_batch_hook(
            doc_ids=["chunk-001"],
            collection="knowledge__nexus-test__all-minilm-l6-v2__v1",
            contents=["Test content for taxonomy."],
            embeddings=None,
            metadatas=None,
        )
        # If we reach here, the hook returned cleanly (no AttributeError escaped).



class TestGetEmbeddings:
    """nexus-pebfx.7: get_embeddings via /v1/vectors/get-embeddings — the
    search engine's contradiction-check + Ward-clustering features silently
    degraded on EVERY service-mode search while this raised
    NotImplementedError."""

    def test_get_embeddings_shapes(self, monkeypatch):
        import numpy as np

        client = HttpVectorClient()
        calls = []

        def fake_post(path, body, *, tenant="default", timeout=120):
            calls.append((path, body))
            return {"ids": ["a", "b"], "embeddings": [[0.1, 0.2], [0.3, 0.4]]}

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        result = client.get_embeddings("knowledge__x__minilm-l6-v2-384__v1", ["a", "b"])
        path, body = calls[0]
        assert path == "/v1/vectors/get-embeddings"
        assert body == {
            "collection": "knowledge__x__minilm-l6-v2-384__v1",
            "ids": ["a", "b"],
        }
        assert result.dtype == np.float32
        assert result.shape == (2, 2)
        assert result[1][1] == np.float32(0.4)

        # The service omits ids it cannot find; N < len(ids) is the caller's
        # shape-mismatch signal — same semantics as the Chroma path.
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            _make_mock_post({"ids": ["a"], "embeddings": [[0.1, 0.2]]}),
        )
        result_partial = client.get_embeddings("col", ["a", "missing"])
        assert result_partial.shape == (1, 2)

        # Empty result shape.
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            _make_mock_post({"ids": [], "embeddings": []}),
        )
        result_empty = client.get_embeddings("col", ["x"])
        assert result_empty.shape[0] == 0


class TestGetEmbeddingsBatching:
    """nexus-g7ubw: get_embeddings posted ALL ids in one request; on a 28k-chunk
    collection the response (28k x 1024-dim vectors as JSON) deterministically
    504'd at the gateway, breaking taxonomy discover for large collections in
    service mode. Fetch must page at the service quota and concatenate rows in
    request order (positional-alignment contract, nexus-7ydks S2)."""

    @staticmethod
    def _fake_post_recording(calls):
        def fake_post(path, body, *, tenant="default", timeout=120):
            calls.append((path, body))
            ids = body["ids"]
            # Echo one distinct 2-dim row per id: [index-derived, 0.0]
            return {
                "ids": list(ids),
                "embeddings": [[float(int(i)), 0.0] for i in ids],
            }

        return fake_post

    def test_over_quota_ids_split_into_batches(self, monkeypatch):
        from nexus.db.limits import QUOTAS

        client = HttpVectorClient()
        calls: list = []
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post", self._fake_post_recording(calls)
        )
        n = QUOTAS.MAX_RECORDS_PER_WRITE * 2 + 17
        ids = [str(i) for i in range(n)]
        result = client.get_embeddings("col", ids)

        assert len(calls) == 3
        assert all(path == "/v1/vectors/get-embeddings" for path, _ in calls)
        # Every batch respects the quota
        assert all(len(body["ids"]) <= QUOTAS.MAX_RECORDS_PER_WRITE for _, body in calls)
        # Slices cover the input exactly, in order
        assert [i for _, body in calls for i in body["ids"]] == ids

    def test_rows_concatenated_in_request_order(self, monkeypatch):
        import numpy as np

        from nexus.db.limits import QUOTAS

        client = HttpVectorClient()
        calls: list = []
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post", self._fake_post_recording(calls)
        )
        n = QUOTAS.MAX_RECORDS_PER_WRITE + 5
        ids = [str(i) for i in range(n)]
        result = client.get_embeddings("col", ids)

        assert result.dtype == np.float32
        assert result.shape == (n, 2)
        # Row i must correspond to id i across the batch boundary
        assert result[0][0] == np.float32(0.0)
        assert result[QUOTAS.MAX_RECORDS_PER_WRITE][0] == np.float32(
            QUOTAS.MAX_RECORDS_PER_WRITE
        )
        assert result[n - 1][0] == np.float32(n - 1)

    def test_exactly_quota_ids_single_batch(self, monkeypatch):
        from nexus.db.limits import QUOTAS

        client = HttpVectorClient()
        calls: list = []
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post", self._fake_post_recording(calls)
        )
        ids = [str(i) for i in range(QUOTAS.MAX_RECORDS_PER_WRITE)]
        client.get_embeddings("col", ids)
        assert len(calls) == 1

    def test_missing_ids_dropped_across_batches(self, monkeypatch):
        # Per-batch drops must surface as N < len(ids) overall — the caller's
        # shape-mismatch tripwire (taxonomy_cmd refuses misaligned clustering).
        from nexus.db.limits import QUOTAS

        client = HttpVectorClient()

        def fake_post(path, body, *, tenant="default", timeout=120):
            ids = [i for i in body["ids"] if i != "1"]  # service can't resolve "1"
            return {"ids": ids, "embeddings": [[0.5, 0.5] for _ in ids]}

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        n = QUOTAS.MAX_RECORDS_PER_WRITE + 3
        ids = [str(i) for i in range(n)]
        result = client.get_embeddings("col", ids)
        assert result.shape == (n - 1, 2)

    def test_empty_ids_no_post(self, monkeypatch):
        client = HttpVectorClient()
        calls: list = []
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post", self._fake_post_recording(calls)
        )
        result = client.get_embeddings("col", [])
        assert calls == []
        assert result.shape[0] == 0

    def test_on_progress_fires_per_batch(self, monkeypatch):
        # nexus-g7ubw follow-up: the paged fetch is ~94 round-trips on a 28k
        # collection and looked like a hang without progress.
        from nexus.db.limits import QUOTAS

        client = HttpVectorClient()
        calls: list = []
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post", self._fake_post_recording(calls)
        )
        n = QUOTAS.MAX_RECORDS_PER_WRITE * 2 + 17
        ids = [str(i) for i in range(n)]
        progress: list[tuple[int, int]] = []
        client.get_embeddings("col", ids, on_progress=lambda d, t: progress.append((d, t)))

        assert progress == [
            (QUOTAS.MAX_RECORDS_PER_WRITE, n),
            (QUOTAS.MAX_RECORDS_PER_WRITE * 2, n),
            (n, n),
        ]

    def test_drop_in_middle_batch_keeps_later_rows_aligned(self, monkeypatch):
        # Critic insurance (nexus-g7ubw): a drop in a MIDDLE batch must not
        # shift rows of LATER batches. Guards against a future parallel-fetch
        # refactor breaking the strict sequential-concat ordering.
        import numpy as np

        from nexus.db.limits import QUOTAS

        client = HttpVectorClient()
        quota = QUOTAS.MAX_RECORDS_PER_WRITE
        dropped = str(quota + 7)  # lives in batch 1 of 3

        def fake_post(path, body, *, tenant="default", timeout=120):
            ids = [i for i in body["ids"] if i != dropped]
            return {
                "ids": ids,
                "embeddings": [[float(int(i)), 0.0] for i in ids],
            }

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        n = quota * 2 + 11  # 3 batches
        ids = [str(i) for i in range(n)]
        result = client.get_embeddings("col", ids)

        assert result.shape == (n - 1, 2)
        # Last row (batch 2) still carries its own id's value — alignment
        # after the mid-batch drop is preserved.
        assert result[-1][0] == np.float32(n - 1)
        # The row where the dropped id would have been is its successor.
        assert result[quota + 7][0] == np.float32(quota + 8)


class TestEmbeddingFetchServiceModeRegression:
    """nexus-pebfx.7 critic: lock the NAMED symptom — a service-mode search's
    embedding fetch must NOT emit embedding_fetch_failed (it did, once per
    collection per search, while get_embeddings raised NotImplementedError)."""

    @staticmethod
    def _results(col: str, n: int):
        from nexus.types import SearchResult

        return [
            SearchResult(
                id=f"{col}-{i}", content=f"text {i}", distance=0.1,
                collection=col, metadata={},
            )
            for i in range(n)
        ]

    def test_fetch_succeeds_without_embedding_fetch_failed(self, monkeypatch):
        from structlog.testing import capture_logs

        from nexus.search_engine import _fetch_embeddings_for_results

        client = HttpVectorClient()
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            _make_mock_post({
                "ids": ["colA-0", "colA-1"],
                "embeddings": [[0.1, 0.2], [0.3, 0.4]],
            }),
        )
        results = self._results("colA", 2)
        with capture_logs() as logs:
            embeddings, failed = _fetch_embeddings_for_results(results, client)
        assert not any(e["event"] == "embedding_fetch_failed" for e in logs)
        assert failed == set()
        assert embeddings.shape == (2, 2)

    def test_shape_mismatch_marks_collection_failed(self, monkeypatch):
        # Service omits a missing id -> N < len(ids) -> the collection's
        # indices land in failed_indices (never positional misattribution).
        from nexus.search_engine import _fetch_embeddings_for_results

        client = HttpVectorClient()
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            _make_mock_post({"ids": ["colA-0"], "embeddings": [[0.1, 0.2]]}),
        )
        results = self._results("colA", 2)
        _, failed = _fetch_embeddings_for_results(results, client)
        assert failed == {0, 1}

    def test_mixed_dim_collections_fail_minority_not_crash(self, monkeypatch):
        """Live-verify catch (2026-06-11): a 384-dim collection in the same
        result set as 1024-dim collections crashed the whole search with a
        broadcast ValueError once the fetch started succeeding. The
        odd-dim collection must be marked failed instead."""
        from nexus.search_engine import _fetch_embeddings_for_results
        from nexus.types import SearchResult

        client = HttpVectorClient()
        payloads = {
            "colBig": {"ids": ["colBig-0"], "embeddings": [[0.1] * 1024]},
            "colSmall": {"ids": ["colSmall-0"], "embeddings": [[0.2] * 384]},
        }

        def fake_post(path, body, *, tenant="default", timeout=120):
            return payloads[body["collection"]]

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        results = [
            SearchResult(id="colBig-0", content="t", distance=0.1,
                         collection="colBig", metadata={}),
            SearchResult(id="colSmall-0", content="t", distance=0.1,
                         collection="colSmall", metadata={}),
        ]
        embeddings, failed = _fetch_embeddings_for_results(results, client)
        assert embeddings is not None
        assert embeddings.shape == (2, 1024)
        assert failed == {1}


@pytest.mark.t2_tenant
class TestUpsertSkipExisting:
    """RDR-181 bead nexus-f0r8p.5: skip_existing is now a deprecation shim.

    Server-side embed-skip (``PgVectorRepository.upsertChunksInternal``'s
    existence-partition, beads .1/.2) is authoritative. The client-side
    probe this flag used to drive (nexus-7zuzz) is gone: skip_existing
    (or ``NX_UPSERT_SKIP_EXISTING=1``) no longer removes anything from the
    outgoing batch — the whole batch is always sent, and the server does
    the equivalent filtering losslessly, including the metadata refresh
    the old client-side probe dropped. See TestSkipExistingDeprecationNotice
    for the one remaining observable effect (a one-time log line)."""

    def _client_with_fake_post(self, monkeypatch, existing: list[str] | None = None):
        client = HttpVectorClient()
        calls = []
        existing = existing or []

        def fake_post(path, body, *, tenant="default", timeout=120):
            calls.append((path, body))
            if path == "/v1/vectors/store-get":
                present = [i for i in body["ids"] if i in existing]
                return {"ids": present}
            return {"upserted": len(body.get("ids", []))}

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        return client, calls

    def test_skip_existing_no_longer_filters_present_ids(self, monkeypatch):
        """The full batch is sent even though 'a' and 'c' are already
        present — the client-side probe round-trip is gone entirely."""
        client, calls = self._client_with_fake_post(monkeypatch, existing=["a", "c"])
        client.upsert_chunks(
            "col", ["a", "b", "c"], ["ta", "tb", "tc"],
            metadatas=[{"k": 1}, {"k": 2}, {"k": 3}],
            skip_existing=True,
        )
        assert [p for p, _ in calls if p == "/v1/vectors/store-get"] == []
        upserts = [(p, b) for p, b in calls if p == "/v1/vectors/upsert-chunks"]
        assert len(upserts) == 1
        body = upserts[0][1]
        assert body["ids"] == ["a", "b", "c"]
        assert body["documents"] == ["ta", "tb", "tc"]
        assert body["metadatas"] == [{"k": 1}, {"k": 2}, {"k": 3}]

    def test_skip_existing_all_present_still_sends_full_batch(self, monkeypatch):
        client, calls = self._client_with_fake_post(monkeypatch, existing=["a", "b"])
        client.upsert_chunks("col", ["a", "b"], ["ta", "tb"], skip_existing=True)
        upserts = [b for p, b in calls if p == "/v1/vectors/upsert-chunks"]
        assert len(upserts) == 1
        assert upserts[0]["ids"] == ["a", "b"]

    def test_default_behavior_unchanged_no_existence_probe(self, monkeypatch):
        client, calls = self._client_with_fake_post(monkeypatch, existing=["a"])
        client.upsert_chunks("col", ["a", "b"], ["ta", "tb"])
        assert [p for p, _ in calls] == ["/v1/vectors/upsert-chunks"]
        assert calls[0][1]["ids"] == ["a", "b"]

    def test_env_flag_no_longer_filters_batch(self, monkeypatch):
        monkeypatch.setenv("NX_UPSERT_SKIP_EXISTING", "1")
        client, calls = self._client_with_fake_post(monkeypatch, existing=["a"])
        client.upsert_chunks("col", ["a", "b"], ["ta", "tb"])
        assert [p for p, _ in calls if p == "/v1/vectors/store-get"] == []
        upserts = [b for p, b in calls if p == "/v1/vectors/upsert-chunks"]
        assert upserts[0]["ids"] == ["a", "b"]


@pytest.mark.t2_tenant
class TestSkipExistingDeprecationNotice:
    """RDR-181 bead nexus-f0r8p.5: skip_existing (kwarg or the
    NX_UPSERT_SKIP_EXISTING=1 env alias) fires a one-time structlog
    deprecation notice pointing at RDR-181 the first time it is observed
    set on this process, and never again — not once per call."""

    def _reset_dedup_flag(self, monkeypatch):
        import nexus.db.http_vector_client as hvc

        monkeypatch.setattr(hvc, "_skip_existing_deprecation_logged", False)

    def _client_with_fake_post(self, monkeypatch):
        client = HttpVectorClient()
        monkeypatch.setattr(
            "nexus.db.http_vector_client._post",
            lambda path, body, **kw: {"upserted": len(body.get("ids", []))},
        )
        return client

    @staticmethod
    def _deprecation_events(logs):
        return [e for e in logs if e["event"] == "http_vector_skip_existing_deprecated"]

    def test_kwarg_true_logs_deprecation_once(self, monkeypatch):
        from structlog.testing import capture_logs

        self._reset_dedup_flag(monkeypatch)
        client = self._client_with_fake_post(monkeypatch)
        with capture_logs() as logs:
            client.upsert_chunks("col", ["a"], ["ta"], skip_existing=True)
        assert len(self._deprecation_events(logs)) == 1

    def test_env_flag_logs_deprecation(self, monkeypatch):
        from structlog.testing import capture_logs

        self._reset_dedup_flag(monkeypatch)
        monkeypatch.setenv("NX_UPSERT_SKIP_EXISTING", "1")
        client = self._client_with_fake_post(monkeypatch)
        with capture_logs() as logs:
            client.upsert_chunks("col", ["a"], ["ta"])
        assert len(self._deprecation_events(logs)) == 1

    def test_logs_only_once_across_multiple_calls(self, monkeypatch):
        from structlog.testing import capture_logs

        self._reset_dedup_flag(monkeypatch)
        client = self._client_with_fake_post(monkeypatch)
        with capture_logs() as logs:
            client.upsert_chunks("col", ["a"], ["ta"], skip_existing=True)
            client.upsert_chunks("col", ["b"], ["tb"], skip_existing=True)
        assert len(self._deprecation_events(logs)) == 1

    def test_default_no_deprecation_log(self, monkeypatch):
        from structlog.testing import capture_logs

        self._reset_dedup_flag(monkeypatch)
        client = self._client_with_fake_post(monkeypatch)
        with capture_logs() as logs:
            client.upsert_chunks("col", ["a"], ["ta"])
        assert self._deprecation_events(logs) == []

    def test_force_re_embed_alone_does_not_log_deprecation(self, monkeypatch):
        """force_re_embed is the live (non-deprecated) escape hatch; using it
        alone must not trip the skip_existing deprecation notice."""
        from structlog.testing import capture_logs

        self._reset_dedup_flag(monkeypatch)
        client = self._client_with_fake_post(monkeypatch)
        with capture_logs() as logs:
            client.upsert_chunks("col", ["a"], ["ta"], force_re_embed=True)
        assert self._deprecation_events(logs) == []

    def test_fires_without_raising_under_stdlib_routing(self, monkeypatch, owned_hvc_logging):
        """nexus-z0idx: ``_warn_skip_existing_deprecated`` used to pass
        ``message=`` — a reserved ``LogRecord`` attribute — which raises
        ``KeyError("Attempt to overwrite 'message' in LogRecord")`` the
        moment structlog is configured to render through stdlib logging
        (``structlog.stdlib.render_to_log_kwargs``), the configuration
        production uses. Every other test in this class uses
        ``structlog.testing.capture_logs()``, which bypasses stdlib
        rendering entirely and never observed the crash — this test
        routes through stdlib logging instead, the way the bead's
        analysis says production actually configures it.

        nexus-2jomg.7: the ``owned_hvc_logging`` fixture gives the test the logging state it reads (an
        unbound module logger, the flag down, an enabled stdlib logger) and returns the records."""
        import structlog

        client = self._client_with_fake_post(monkeypatch)
        structlog.configure(
            processors=[structlog.stdlib.render_to_log_kwargs],
            wrapper_class=structlog.stdlib.BoundLogger,
            logger_factory=structlog.stdlib.LoggerFactory(),
        )
        client.upsert_chunks("col", ["a"], ["ta"], skip_existing=True)
        assert any(
            r.msg == "http_vector_skip_existing_deprecated" and r.levelname == "WARNING"
            for r in owned_hvc_logging
        ), f"expected http_vector_skip_existing_deprecated WARNING, got: {[(r.levelname, r.msg) for r in owned_hvc_logging]}"


@pytest.mark.t2_tenant
class TestForceReEmbed:
    """RDR-181 bead nexus-f0r8p.3: plumbing-only — thread force_re_embed onto
    the wire and map the deprecated NX_UPSERT_SKIP_EXISTING=0 escape to it.
    The client does NOT interpret the flag itself; the server's existence
    partition is what force_re_embed bypasses (PgVectorRepository)."""

    def _client_with_fake_post(self, monkeypatch):
        client = HttpVectorClient()
        calls = []

        def fake_post(path, body, *, tenant="default", timeout=120):
            calls.append((path, body))
            return {"upserted": len(body.get("ids", []))}

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        return client, calls

    def test_force_re_embed_true_sends_field(self, monkeypatch):
        client, calls = self._client_with_fake_post(monkeypatch)
        client.upsert_chunks("col", ["a"], ["ta"], force_re_embed=True)
        assert calls[0][1]["force_re_embed"] is True

    def test_default_omits_field(self, monkeypatch):
        """Default (no kwarg, no env) must NOT send force_re_embed at all —
        the common case stays byte-identical to pre-.3 request bodies."""
        client, calls = self._client_with_fake_post(monkeypatch)
        client.upsert_chunks("col", ["a"], ["ta"])
        assert "force_re_embed" not in calls[0][1]

    def test_explicit_false_omits_field(self, monkeypatch):
        client, calls = self._client_with_fake_post(monkeypatch)
        client.upsert_chunks("col", ["a"], ["ta"], force_re_embed=False)
        assert "force_re_embed" not in calls[0][1]

    def test_env_skip_existing_0_maps_to_force_re_embed(self, monkeypatch):
        """The deprecated escape: NX_UPSERT_SKIP_EXISTING=0 (explicitly set to
        the string '0', not merely unset) maps to force_re_embed=True when the
        caller does not pass the kwarg explicitly."""
        monkeypatch.setenv("NX_UPSERT_SKIP_EXISTING", "0")
        client, calls = self._client_with_fake_post(monkeypatch)
        client.upsert_chunks("col", ["a"], ["ta"])
        assert calls[0][1]["force_re_embed"] is True

    def test_explicit_kwarg_overrides_env(self, monkeypatch):
        """An explicit force_re_embed=False kwarg wins over the env escape."""
        monkeypatch.setenv("NX_UPSERT_SKIP_EXISTING", "0")
        client, calls = self._client_with_fake_post(monkeypatch)
        client.upsert_chunks("col", ["a"], ["ta"], force_re_embed=False)
        assert "force_re_embed" not in calls[0][1]

    def test_env_unset_does_not_activate_force_re_embed(self, monkeypatch):
        monkeypatch.delenv("NX_UPSERT_SKIP_EXISTING", raising=False)
        client, calls = self._client_with_fake_post(monkeypatch)
        client.upsert_chunks("col", ["a"], ["ta"])
        assert "force_re_embed" not in calls[0][1]

    def test_upsert_chunks_with_embeddings_forwards_force_re_embed_true(self, monkeypatch):
        """The plumbing gap this closes: every production indexer call site
        goes through upsert_chunks_with_embeddings (Seam B — the caller's
        embeddings are discarded), NOT upsert_chunks directly. Bead .3/.5
        wired force_re_embed onto upsert_chunks's wire body but
        upsert_chunks_with_embeddings never forwarded it, so no production
        --force reindex could ever reach the server's forceReEmbed escape."""
        client, calls = self._client_with_fake_post(monkeypatch)
        client.upsert_chunks_with_embeddings(
            "col", ["a"], ["ta"], [[0.1]], force_re_embed=True,
        )
        assert calls[0][1]["force_re_embed"] is True

    def test_upsert_chunks_with_embeddings_default_omits_field(self, monkeypatch):
        client, calls = self._client_with_fake_post(monkeypatch)
        client.upsert_chunks_with_embeddings("col", ["a"], ["ta"], [[0.1]])
        assert "force_re_embed" not in calls[0][1]


class TestServiceModeDefault:
    """nexus-tawx0: post-RDR-155 P4a.2, make_t3() returns HttpVectorClient
    unconditionally — service mode IS the default reality. The env var
    survives only as an explicit OPT-OUT for chroma-injected test setups.
    Before this fix the no-Python-embed stubs (doc/prose/code indexers)
    were inert in default environments and every indexing run paid Voyage
    twice (client embed discarded, server re-embed)."""

    def test_default_and_opt_out_truthiness(self, monkeypatch):
        from nexus.db.http_vector_client import is_vector_service_mode

        monkeypatch.delenv("NX_STORAGE_BACKEND_VECTORS", raising=False)
        assert is_vector_service_mode() is True, "unset must default to service mode"

        monkeypatch.setenv("NX_STORAGE_BACKEND_VECTORS", "service")
        assert is_vector_service_mode() is True, "explicit service must stay service mode"

        monkeypatch.setenv("NX_STORAGE_BACKEND_VECTORS", "")
        assert is_vector_service_mode() is True, "empty string must be treated as unset"

        monkeypatch.setenv("NX_STORAGE_BACKEND_VECTORS", "chroma")
        assert is_vector_service_mode() is False, "chroma must be the explicit opt-out"


# ── RDR-195 nexus-kmtlp.11: typed upstream error detail survives to the caller ─


class TestPostTypedErrorDetail:
    """A structured error body (the engine's 422 for TOO_MANY_TOKENS_IN_BATCH,
    RDR-195 Phase 2 fix-up) must reach the caller with its detail intact —
    keeping only the top-level ``error`` string would launder the upstream
    message exactly the way the pre-RDR-195 bare 500 did, one layer up."""

    def _http_error(self, code: int, body: bytes):
        import io
        import urllib.error
        return urllib.error.HTTPError(
            url="http://svc/v1/x", code=code, msg="err", hdrs={},
            fp=io.BytesIO(body),
        )

    @pytest.mark.t2_tenant
    def test_422_body_detail_and_fields_reach_the_message(self, monkeypatch):
        import json as _json
        import nexus.db.http_vector_client as hv
        body = _json.dumps({
            "error": "TOO_MANY_TOKENS_IN_BATCH",
            "detail": "Your batch has 280871 tokens after truncation. Max allowed tokens per batch is 120000.",
            "sub_requests": 64, "batch_size": 1, "model": "voyage-test-model",
        }).encode()
        monkeypatch.setattr(hv, "_request", lambda *a, **k: (_ for _ in ()).throw(self._http_error(422, body)))
        with pytest.raises(VectorServiceError) as exc:
            hv._post("/v1/vectors/upsert-chunks", {})
        text = str(exc.value)
        assert exc.value.code == 422
        assert "TOO_MANY_TOKENS_IN_BATCH" in text
        assert "280871 tokens after truncation" in text
        assert "sub_requests=64" in text
        assert "batch_size=1" in text
        assert "model=voyage-test-model" in text

    def test_plain_error_body_message_unchanged(self, monkeypatch):
        import nexus.db.http_vector_client as hv
        monkeypatch.setattr(hv, "_request", lambda *a, **k: (_ for _ in ()).throw(self._http_error(500, b'{"error":"internal server error"}')))
        with pytest.raises(VectorServiceError) as exc:
            hv._post("/v1/vectors/search", {})
        assert str(exc.value) == "POST /v1/vectors/search → HTTP 500: internal server error"


class TestUnregisteredCollectionMessage:
    """nexus-zdzm5 (7.64.1 shakeout surface C F9, surface E F10): the engine's
    typed "not registered" 422 ends "register it first via POST
    /v1/catalog/collections/upsert". store_list, store_get, search and
    nx t3 gc surfaced that for a collection name that simply does not exist,
    advising a write endpoint from a read tool. The client now says the
    collection does not exist and how to check the name, and keeps the
    "not registered" words the write-retry detector keys on."""

    _BODY = (b'{"error":"collection \'knowledge__nope__model-ctx__v1\' is not '
             b'registered for tenant \'default\' \u2014 register it first via POST '
             b'/v1/catalog/collections/upsert","tenant":"default",'
             b'"collection":"knowledge__nope__model-ctx__v1"}')

    def _raise(self, monkeypatch, code=422, body=None):
        import io
        import urllib.error

        import nexus.db.http_vector_client as hv

        err = urllib.error.HTTPError(url="http://svc/v1/x", code=code, msg="err", hdrs={},
                                     fp=io.BytesIO(self._BODY if body is None else body))
        monkeypatch.setattr(hv, "_request", lambda *a, **k: (_ for _ in ()).throw(err))
        return hv

    @pytest.mark.parametrize("verb", ["post", "get"])
    def test_a_read_says_the_collection_does_not_exist(self, monkeypatch, verb):
        hv = self._raise(monkeypatch)
        with pytest.raises(VectorServiceError) as exc:
            hv._post("/v1/vectors/get", {}) if verb == "post" else hv._get("/v1/vectors/x")
        text = str(exc.value)
        assert exc.value.code == 422
        assert "'knowledge__nope__model-ctx__v1' is not registered" in text
        assert "does not exist here" in text and "nx collection list" in text
        assert "/v1/catalog/collections/upsert" not in text

    @pytest.mark.t2_tenant
    def test_the_write_retry_detector_still_recognises_it(self, monkeypatch):
        from nexus.corpus import _looks_like_stale_registration_error

        hv = self._raise(monkeypatch)
        with pytest.raises(VectorServiceError) as exc:
            hv._post("/v1/vectors/upsert-chunks", {})
        assert _looks_like_stale_registration_error(exc.value)

    # nexus-bgvnx: the engine's typed body carries "reason":"unregistered_collection".
    # The client keys on it, and keeps the wording match only for an engine that
    # predates it.
    _REASON_BODY = (b'{"error":"the engine changed its wording entirely","reason":'
                    b'"unregistered_collection","tenant":"default",'
                    b'"collection":"knowledge__nope__model-ctx__v1"}')

    def test_the_reason_code_alone_identifies_it_whatever_the_wording(self, monkeypatch):
        hv = self._raise(monkeypatch, body=self._REASON_BODY)
        with pytest.raises(VectorServiceError) as exc:
            hv._post("/v1/vectors/get", {})
        text = str(exc.value)
        assert "'knowledge__nope__model-ctx__v1' is not registered" in text
        assert "does not exist here" in text
        assert exc.value.reason == "unregistered_collection"

    def test_the_reason_reaches_the_error_on_a_get_too(self, monkeypatch):
        hv = self._raise(monkeypatch, body=self._REASON_BODY)
        with pytest.raises(VectorServiceError) as exc:
            hv._get("/v1/vectors/x")
        assert exc.value.reason == "unregistered_collection"

    @pytest.mark.t2_tenant
    def test_the_write_retry_detector_keys_on_the_reason(self, monkeypatch):
        from nexus.corpus import _looks_like_stale_registration_error

        hv = self._raise(monkeypatch, body=self._REASON_BODY)
        with pytest.raises(VectorServiceError) as exc:
            hv._post("/v1/vectors/upsert-chunks", {})
        # The rewritten message keeps "not registered", but the detector must not
        # NEED it: strip it and the reason still identifies the error.
        exc.value.args = ("POST /v1/vectors/upsert-chunks -> HTTP 422: gone",)
        assert _looks_like_stale_registration_error(exc.value)

    def test_an_older_engine_with_no_reason_still_matches_by_wording(self, monkeypatch):
        hv = self._raise(monkeypatch)  # _BODY has no reason field
        with pytest.raises(VectorServiceError) as exc:
            hv._post("/v1/vectors/get", {})
        assert exc.value.reason is None
        assert "'knowledge__nope__model-ctx__v1' is not registered" in str(exc.value)

    @pytest.mark.t2_tenant
    def test_a_different_reason_is_not_rewritten_even_if_the_words_appear(self, monkeypatch):
        body = (b'{"error":"collection \'x\' is not registered here","reason":"something_else",'
                b'"collection":"x"}')
        hv = self._raise(monkeypatch, body=body)
        with pytest.raises(VectorServiceError) as exc:
            hv._post("/v1/vectors/upsert-chunks", {})
        assert "does not exist here" not in str(exc.value)
        assert exc.value.reason == "something_else"

    @pytest.mark.t2_tenant
    def test_another_422_is_untouched(self, monkeypatch):
        hv = self._raise(monkeypatch, body=b'{"error":"names a different model"}')
        with pytest.raises(VectorServiceError) as exc:
            hv._post("/v1/vectors/upsert-chunks", {})
        assert str(exc.value) == "POST /v1/vectors/upsert-chunks → HTTP 422: names a different model"


# ── RDR-001 nexus-kf679: managed-endpoint failure reframing ───────────────────


class TestManagedFailureReframe:
    """First-use failures against an EXPLICIT managed endpoint (NX_SERVICE_URL set)
    are reframed with an actionable remedy; the local/lease topology is unchanged."""

    def _http_error(self, code: int, body: bytes = b'{"error":"x"}'):
        import io
        import urllib.error
        return urllib.error.HTTPError(
            url="http://svc/v1/x", code=code, msg="err", hdrs={},
            fp=io.BytesIO(body),
        )

    def test_post_401_managed_appends_remedy(self, monkeypatch):
        import nexus.db.http_vector_client as hv
        monkeypatch.setenv("NX_SERVICE_URL", "https://api.conexus-nexus.com")
        monkeypatch.setattr(hv, "_request", lambda *a, **k: (_ for _ in ()).throw(self._http_error(401)))
        with pytest.raises(VectorServiceError) as exc:
            hv._post("/v1/vectors/search", {})
        assert exc.value.code == 401
        assert "NX_SERVICE_TOKEN" in str(exc.value)
        endpoint = quoted_endpoint(str(exc.value), "managed nexus service at ")
        assert (endpoint.hostname, endpoint.port) == ("api.conexus-nexus.com", None)

    def test_post_500_managed_no_remedy(self, monkeypatch):
        import nexus.db.http_vector_client as hv
        monkeypatch.setenv("NX_SERVICE_URL", "https://api.conexus-nexus.com")
        monkeypatch.setattr(hv, "_request", lambda *a, **k: (_ for _ in ()).throw(self._http_error(500)))
        with pytest.raises(VectorServiceError) as exc:
            hv._post("/v1/vectors/search", {})
        assert exc.value.code == 500
        assert "NX_SERVICE_TOKEN" not in str(exc.value)  # remedy only for auth failures

    def test_get_connection_error_managed_reframed(self, monkeypatch):
        import urllib.error
        import nexus.db.http_vector_client as hv
        monkeypatch.setenv("NX_SERVICE_URL", "https://api.conexus-nexus.com")
        monkeypatch.setattr(hv, "_request", lambda *a, **k: (_ for _ in ()).throw(urllib.error.URLError("refused")))
        with pytest.raises(VectorServiceError) as exc:
            hv._get("/v1/vectors/collections")
        endpoint = quoted_endpoint(str(exc.value), "managed nexus service at ")
        assert (endpoint.hostname, endpoint.port) == ("api.conexus-nexus.com", None)
        assert "nx service probe" in str(exc.value)

    def test_post_403_managed_appends_remedy(self, monkeypatch):
        import nexus.db.http_vector_client as hv
        monkeypatch.setenv("NX_SERVICE_URL", "https://api.conexus-nexus.com")
        monkeypatch.setattr(hv, "_request", lambda *a, **k: (_ for _ in ()).throw(self._http_error(403)))
        with pytest.raises(VectorServiceError) as exc:
            hv._post("/v1/vectors/search", {})
        assert exc.value.code == 403
        assert "NX_SERVICE_TOKEN" in str(exc.value)

    def test_post_401_local_no_remedy(self, monkeypatch):
        # NX_SERVICE_URL unset: 401 still raises VectorServiceError(code=401) but
        # WITHOUT a managed remedy (a local user isn't told to check a managed URL).
        import nexus.db.http_vector_client as hv
        monkeypatch.delenv("NX_SERVICE_URL", raising=False)
        monkeypatch.setattr(hv, "_request", lambda *a, **k: (_ for _ in ()).throw(self._http_error(401)))
        with pytest.raises(VectorServiceError) as exc:
            hv._post("/v1/vectors/search", {})
        assert exc.value.code == 401
        assert "NX_SERVICE_TOKEN" not in str(exc.value)

    @pytest.mark.t2_tenant
    @pytest.mark.parametrize("err", ["urlerror", "connection", "timeout"])
    def test_connection_error_local_unchanged(self, monkeypatch, err):
        # NX_SERVICE_URL unset → local/lease topology → original error propagates
        # unchanged (NOT reframed as a managed VectorServiceError), for every
        # connection-level family the managed path would otherwise wrap.
        import urllib.error
        import nexus.db.http_vector_client as hv
        exc_obj = {
            "urlerror": urllib.error.URLError("refused"),
            "connection": ConnectionError("refused"),
            "timeout": TimeoutError("timed out"),
        }[err]
        monkeypatch.delenv("NX_SERVICE_URL", raising=False)
        monkeypatch.setattr(hv, "_request", lambda *a, **k: (_ for _ in ()).throw(exc_obj))
        with pytest.raises(type(exc_obj)):
            hv._get("/v1/vectors/collections")


class TestGatewayTransientRetry:
    """502/503/504 retry with backoff in _request (nexus-wcs39).

    Found by the duoak.4 scaling sweep: one transient 504 on
    /v1/vectors/upsert-chunks killed an entire nx index run at 2 workers
    (concurrent CCE batches slow server-side embed past the gateway
    timeout). Upserts are idempotent -> bounded retry is safe.
    """

    def _http_error(self, code: int, body: bytes = b'{"error":"gw"}'):
        import io
        import urllib.error
        return urllib.error.HTTPError(
            url="http://svc/v1/x", code=code, msg="err", hdrs={},
            fp=io.BytesIO(body),
        )

    @pytest.mark.parametrize("code", [502, 503, 504])
    def test_transient_5xx_retries_then_succeeds(self, monkeypatch, code):
        import nexus.db.http_vector_client as hv
        calls: list[int] = []
        sleeps: list[float] = []

        def fake_once(*a, **k):
            calls.append(1)
            if len(calls) < 3:
                raise self._http_error(code)
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)
        module_time(monkeypatch, hv).sleep = lambda s: sleeps.append(s)
        result = hv._request("POST", "/v1/vectors/upsert-chunks",
                             tenant="default", timeout=600, body={})
        assert result == {"ok": True}
        assert len(calls) == 3
        if code == 504:
            # nexus-r46u9: /v1/vectors/upsert-chunks is an embed-write
            # route, so a 504 (unlike 502/503) floors every scheduled
            # sleep at _EMBED_WRITE_504_BACKOFF_FLOOR_S -- see
            # TestEmbedWrite504BackoffFloor for the dedicated coverage.
            assert sleeps == [hv._EMBED_WRITE_504_BACKOFF_FLOOR_S] * 2
        else:
            assert sleeps == list(hv._GATEWAY_RETRY_SLEEPS[:2])

    def test_v1929_another_process_hold_waits_before_the_first_send(self, monkeypatch, tmp_path):
        """nexus-v1929: a 503 another process recorded holds T3 before it sends."""
        import json
        import time

        import nexus.db.http_vector_client as hv
        from nexus.db import gateway_hold

        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
        (tmp_path / gateway_hold.HOLD_FILENAME).write_text(json.dumps(
            {"not_before": time.time() + 8.0, "strikes": 2, "last_503": time.time()}
        ))
        sleeps: list[float] = []
        monkeypatch.setattr(hv, "_request_once", lambda *a, **k: {"ok": True})
        module_time(monkeypatch, hv).sleep = lambda s: sleeps.append(s)

        assert hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=60, body=None) == {"ok": True}
        assert len(sleeps) == 1 and 7.0 <= sleeps[0] <= 8.0 + gateway_hold.MAX_JITTER_S

    def test_v1929_a_503_records_the_shared_hold_and_honours_its_strikes(self, monkeypatch, tmp_path):
        """nexus-v1929: three strikes already on the box make T3's first 503 wait 20s, not 2s."""
        import json
        import time

        import nexus.db.http_vector_client as hv
        from nexus.db import gateway_hold

        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
        hold = tmp_path / gateway_hold.HOLD_FILENAME
        hold.write_text(json.dumps({"not_before": 0.0, "strikes": 3, "last_503": time.time()}))
        calls: list[int] = []
        sleeps: list[float] = []

        def fake_once(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise self._http_error(503)
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)
        module_time(monkeypatch, hv).sleep = lambda s: sleeps.append(s)

        assert hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=5, body=None) == {"ok": True}
        assert len(sleeps) == 1 and 20.0 <= sleeps[0] <= 20.0 + gateway_hold.MAX_JITTER_S
        assert json.loads(hold.read_text())["strikes"] == 4

    def test_v1929_a_retry_honours_a_hold_another_process_lengthened(self, monkeypatch, tmp_path):
        """nexus-v1929: the hold is re-read before every retry, not only the first send."""
        import json
        import time

        import nexus.db.http_vector_client as hv
        from nexus.db import gateway_hold

        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
        hold = tmp_path / gateway_hold.HOLD_FILENAME
        calls: list[int] = []
        sleeps: list[float] = []

        def fake_once(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise self._http_error(503)
            return {"ok": True}

        def fake_sleep(s):
            sleeps.append(s)
            if len(sleeps) == 1:  # another process escalates while this one sleeps
                state = json.loads(hold.read_text())
                hold.write_text(json.dumps({**state, "not_before": time.time() + 12.0}))

        monkeypatch.setattr(hv, "_request_once", fake_once)
        module_time(monkeypatch, hv).sleep = fake_sleep

        assert hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=60, body=None) == {"ok": True}
        assert sleeps[0] == hv._GATEWAY_RETRY_SLEEPS[0]
        assert len(sleeps) == 2 and 9.0 <= sleeps[1] <= 12.0 + gateway_hold.MAX_JITTER_S
        assert hold.exists()  # the success landed inside the hold, so it stays

    def test_v1929_an_engine_deadline_503_holds_no_one_else(self, monkeypatch, tmp_path):
        """nexus-v1929: a 503 carrying the engine deadline header is about one request."""
        import io
        import urllib.error

        import nexus.db.http_vector_client as hv
        from nexus.db import gateway_hold
        from nexus.rate_brake import DEADLINE_OUTCOME_HEADER

        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
        calls: list[int] = []

        def fake_once(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    url="http://svc/v1/x", code=503, msg="err",
                    hdrs={DEADLINE_OUTCOME_HEADER: "refused"}, fp=io.BytesIO(b"{}"),
                )
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)
        module_time(monkeypatch, hv).sleep = lambda s: None

        assert hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=5, body=None) == {"ok": True}
        assert not (tmp_path / gateway_hold.HOLD_FILENAME).exists()

    def test_v1929_a_success_clears_the_strikes_for_the_next_call(self, monkeypatch, tmp_path):
        """nexus-v1929: a lone process whose 503 ends in a success starts its next call at 2s, not 5s."""
        import nexus.db.http_vector_client as hv
        from nexus.db import gateway_hold

        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
        clock = [1_000_000.0]
        sleeps: list[float] = []

        def fake_sleep(s):
            sleeps.append(s)
            clock[0] += s

        proxy = module_time(monkeypatch, [hv, gateway_hold])
        proxy.time = lambda: clock[0]
        proxy.sleep = fake_sleep
        outcomes = iter([503, 200, 503, 200])

        def fake_once(*a, **k):
            if next(outcomes) == 503:
                raise self._http_error(503)
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)
        for _ in range(2):
            hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=60, body=None)
        assert sleeps == [2.0, 2.0]

    def test_v1929_the_hold_wait_is_clamped_to_the_call_timeout(self, monkeypatch, tmp_path):
        import json
        import time

        import nexus.db.http_vector_client as hv
        from nexus.db import gateway_hold

        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
        (tmp_path / gateway_hold.HOLD_FILENAME).write_text(json.dumps(
            {"not_before": time.time() + 10.0, "strikes": 1, "last_503": time.time()}
        ))
        sleeps: list[float] = []
        monkeypatch.setattr(hv, "_request_once", lambda *a, **k: {"ok": True})
        module_time(monkeypatch, hv).sleep = lambda s: sleeps.append(s)

        hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=3, body=None)
        assert len(sleeps) == 1 and 0.0 < sleeps[0] <= 3.0  # a moment inside the call's own 3 s, not the hold's 10 s

    def test_cphvg_a_hold_for_another_endpoint_does_not_hold_t3(self, monkeypatch, tmp_path):
        """nexus-cphvg: a 503 a local engine drew holds clients of that engine, not of the managed URL."""
        import json
        import time

        import nexus.db.http_vector_client as hv
        from nexus.db import gateway_hold

        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
        (tmp_path / gateway_hold.HOLD_FILENAME).write_text(json.dumps({
            "not_before": time.time() + 20.0, "strikes": 2, "last_503": time.time(),
            "url": "http://127.0.0.1:8123",
        }))
        sleeps: list[float] = []
        monkeypatch.setattr(hv, "_resolve_endpoint", lambda: ("https://api.example.com", "tok"))
        monkeypatch.setattr(hv, "_request_once", lambda *a, **k: {"ok": True})
        module_time(monkeypatch, hv).sleep = lambda s: sleeps.append(s)

        assert hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=60, body=None) == {"ok": True}
        assert sleeps == []
        # and the success of the other endpoint did not clear the local engine's hold
        assert (tmp_path / gateway_hold.HOLD_FILENAME).exists()

    def test_cphvg_the_loop_resolves_no_endpoint_of_its_own(self, monkeypatch, tmp_path):
        """The hold needs the endpoint, but _request_once already resolves it: the loop must not
        resolve again (a lease read per attempt in production; a service touch in a transport-faked test)."""
        import nexus.db.http_vector_client as hv

        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))

        resolutions: list[int] = []  # counted, not raised: _gateway_hold_url swallows a failed resolution

        def no_resolution():
            resolutions.append(1)
            raise RuntimeError("no endpoint")

        monkeypatch.setattr(hv, "_resolve_endpoint", no_resolution)
        calls: list[int] = []

        def fake_once(*a, **k):
            calls.append(1)
            if len(calls) < 3:
                raise self._http_error(503)
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)
        module_time(monkeypatch, hv).sleep = lambda s: None
        assert hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=5, body=None) == {"ok": True}
        assert resolutions == []

    def test_cphvg_an_engine_reason_503_holds_no_one_else_but_is_still_retried(self, monkeypatch, tmp_path):
        """nexus-cphvg: tenant_creation_busy is about one tenant; its Retry-After still paces this caller."""
        import io
        import urllib.error

        import nexus.db.http_vector_client as hv
        from nexus.db import gateway_hold

        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
        calls: list[int] = []
        sleeps: list[float] = []

        def fake_once(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    url="http://svc/v1/x", code=503, msg="err", hdrs={"Retry-After": "4"},
                    fp=io.BytesIO(b'{"error":"busy","reason":"tenant_creation_busy"}'),
                )
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)
        module_time(monkeypatch, hv).sleep = lambda s: sleeps.append(s)

        assert hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=5, body=None) == {"ok": True}
        assert sleeps == [4.0]
        assert not (tmp_path / gateway_hold.HOLD_FILENAME).exists()

    def test_cphvg_an_edge_503_with_a_non_engine_body_still_holds(self, monkeypatch, tmp_path):
        import io
        import urllib.error

        import nexus.db.http_vector_client as hv
        from nexus.db import gateway_hold

        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
        calls: list[int] = []

        def fake_once(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    url="http://svc/v1/x", code=503, msg="err", hdrs={},
                    fp=io.BytesIO(b"<html><body>503 Service Temporarily Unavailable</body></html>"),
                )
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)
        module_time(monkeypatch, hv).sleep = lambda s: None
        hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=5, body=None)
        assert (tmp_path / gateway_hold.HOLD_FILENAME).exists()

    def test_a_deadline_abort_503_is_not_resent_by_the_gateway_loop(self, monkeypatch):
        """nexus-qajw7: an engine 503 marked aborted discarded embedded work;
        resending it 2/5/10 s later runs the whole request to its deadline
        again. It goes straight to the caller's retry wrapper (ordinary budget,
        shared brake) instead. A refused or unmarked 503 keeps the gateway
        loop."""
        import io
        import urllib.error
        import nexus.db.http_vector_client as hv
        calls: list[int] = []

        def aborted(*a, **k):
            calls.append(1)
            raise urllib.error.HTTPError(
                url="http://svc/v1/x", code=503, msg="err",
                hdrs={"X-Nexus-Deadline-Outcome": "aborted", "Retry-After": "5"},
                fp=io.BytesIO(b'{"error":"deadline"}'),
            )

        monkeypatch.setattr(hv, "_request_once", aborted)
        module_time(monkeypatch, hv).sleep = lambda s: None
        with pytest.raises(urllib.error.HTTPError):
            hv._request("POST", "/v1/vectors/upsert-chunks",
                        tenant="default", timeout=600, body={})
        assert len(calls) == 1

    def test_a_refused_deadline_503_keeps_the_gateway_loop(self, monkeypatch):
        import io
        import urllib.error
        import nexus.db.http_vector_client as hv
        calls: list[int] = []

        def refused(*a, **k):
            calls.append(1)
            raise urllib.error.HTTPError(
                url="http://svc/v1/x", code=503, msg="err",
                hdrs={"X-Nexus-Deadline-Outcome": "refused", "Retry-After": "5"},
                fp=io.BytesIO(b'{"error":"refused"}'),
            )

        monkeypatch.setattr(hv, "_request_once", refused)
        module_time(monkeypatch, hv).sleep = lambda s: None
        with pytest.raises(urllib.error.HTTPError):
            hv._request("POST", "/v1/vectors/upsert-chunks",
                        tenant="default", timeout=600, body={})
        assert len(calls) == 1 + len(hv._GATEWAY_RETRY_SLEEPS)

    def test_exhausted_retries_raise_original(self, monkeypatch):
        import urllib.error
        import nexus.db.http_vector_client as hv
        calls: list[int] = []
        monkeypatch.setattr(hv, "_request_once",
                            lambda *a, **k: (calls.append(1), (_ for _ in ()).throw(self._http_error(504)))[1])
        module_time(monkeypatch, hv).sleep = lambda s: None
        with pytest.raises(urllib.error.HTTPError):
            hv._request("POST", "/v1/vectors/upsert-chunks",
                        tenant="default", timeout=600, body={})
        assert len(calls) == 1 + len(hv._GATEWAY_RETRY_SLEEPS)

    # 401 is intentionally absent: it is an auto-restart signature and gets
    # ONE re-resolve retry via the pre-existing nexus-pebfx.1 path.
    @pytest.mark.parametrize("code", [400, 409, 500])
    def test_non_gateway_codes_do_not_retry(self, monkeypatch, code):
        import urllib.error
        import nexus.db.http_vector_client as hv
        calls: list[int] = []
        monkeypatch.setattr(hv, "_request_once",
                            lambda *a, **k: (calls.append(1), (_ for _ in ()).throw(self._http_error(code)))[1])
        module_time(monkeypatch, hv).sleep = lambda s: pytest.fail("must not sleep")
        with pytest.raises(urllib.error.HTTPError):
            hv._request("POST", "/v1/vectors/search",
                        tenant="default", timeout=120, body={})
        assert len(calls) == 1


class TestNonIdempotentSweepNeverAutoRetries:
    """nexus-ll31n: gc/quarantine-orphans, gc/restore-rereferenced, and
    gc/expire-quarantine are anti-join MOVE/DELETE sweeps, not
    content-addressed upserts. A blind gateway-transient auto-retry can
    resend one AFTER the first attempt already committed server-side
    (only the RESPONSE was lost at the edge) -- the retry's own anti-join
    then finds a different, usually much smaller row set, so its own
    summary misreports what actually happened. Measured 2026-09-16: a
    completed 41,032-row move read as a failure this way. These three
    routes must raise on the FIRST gateway-transient error, never sleep
    or resend."""

    def _http_error(self, code: int, body: bytes = b'{"error":"gw"}'):
        import io
        import urllib.error
        return urllib.error.HTTPError(
            url="http://svc/v1/x", code=code, msg="err", hdrs={},
            fp=io.BytesIO(body),
        )

    @pytest.mark.parametrize("path", [
        "/v1/vectors/gc/quarantine-orphans",
        "/v1/vectors/gc/restore-rereferenced",
        "/v1/vectors/gc/expire-quarantine",
    ])
    @pytest.mark.parametrize("code", [502, 503, 504])
    def test_gateway_code_raises_immediately_never_sleeps(
        self, monkeypatch, path, code,
    ):
        import urllib.error
        import nexus.db.http_vector_client as hv

        calls: list[int] = []
        monkeypatch.setattr(
            hv, "_request_once",
            lambda *a, **k: (calls.append(1), (_ for _ in ()).throw(self._http_error(code)))[1],
        )
        module_time(monkeypatch, hv).sleep = lambda s: pytest.fail("must not sleep/retry")
        with pytest.raises(urllib.error.HTTPError):
            hv._request("POST", path, tenant="default", timeout=600, body={})
        assert len(calls) == 1, "must attempt exactly once -- no auto-retry"

    def test_a_sibling_write_route_still_retries_normally(self, monkeypatch):
        """Sanity check the exemption is scoped to the three GC routes,
        not a global regression of TestGatewayTransientRetry's coverage."""
        import nexus.db.http_vector_client as hv

        calls: list[int] = []
        sleeps: list[float] = []

        def fake_once(*a, **k):
            calls.append(1)
            if len(calls) < 2:
                raise self._http_error(503)
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)
        module_time(monkeypatch, hv).sleep = lambda s: sleeps.append(s)
        result = hv._request(
            "POST", "/v1/vectors/upsert-chunks", tenant="default", timeout=600, body={},
        )
        assert result == {"ok": True}
        assert len(calls) == 2
        assert sleeps == [hv._GATEWAY_RETRY_SLEEPS[0]]


class TestEmbedWrite504BackoffFloor:
    """nexus-r46u9: a 504 on a server-side-embedding write route floors every
    gateway-retry sleep at :data:`hv._EMBED_WRITE_504_BACKOFF_FLOOR_S`.

    A Voyage slowdown pushes the engine's embed past the edge's ~30s
    request-timeout bound; the edge answers 504 while the engine is still
    finishing the SAME batch. The pre-fix 2s/5s/10s schedule re-sent that
    batch while the first attempt was still embedding server-side, causing
    2-3x duplicate re-embeds of one batch (content-addressed, so not
    corruption, but wasted Voyage cost/time during the exact slowdown that
    caused the 504). 502/503 and non-embed-write routes are unaffected --
    those are covered by the pre-existing TestGatewayTransientRetry pins.
    """

    def _http_error(self, code: int, body: bytes = b'{"error":"gw"}'):
        import io
        import urllib.error
        return urllib.error.HTTPError(
            url="http://svc/v1/x", code=code, msg="err", hdrs={},
            fp=io.BytesIO(body),
        )

    def test_504_on_embed_write_route_floors_every_sleep(self, monkeypatch):
        import nexus.db.http_vector_client as hv
        path = "/v1/vectors/upsert-chunks"
        calls: list[int] = []
        sleeps: list[float] = []

        def fake_once(*a, **k):
            calls.append(1)
            if len(calls) < 3:
                raise self._http_error(504)
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)
        module_time(monkeypatch, hv).sleep = lambda s: sleeps.append(s)
        result = hv._request("POST", path, tenant="default", timeout=600, body={})
        assert result == {"ok": True}
        assert len(calls) == 3
        # Both scheduled sleeps (2.0, 5.0) sit below the 30s floor, so both
        # are raised to it.
        assert sleeps == [hv._EMBED_WRITE_504_BACKOFF_FLOOR_S] * 2

    def test_504_on_search_route_keeps_default_schedule(self, monkeypatch):
        """Non-write routes never carry the floor -- confirms path-scoping."""
        import nexus.db.http_vector_client as hv
        calls: list[int] = []
        sleeps: list[float] = []

        def fake_once(*a, **k):
            calls.append(1)
            if len(calls) < 3:
                raise self._http_error(504)
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)
        module_time(monkeypatch, hv).sleep = lambda s: sleeps.append(s)
        result = hv._request("POST", "/v1/vectors/search",
                             tenant="default", timeout=120, body={})
        assert result == {"ok": True}
        assert sleeps == list(hv._GATEWAY_RETRY_SLEEPS[:2])

    def test_503_on_embed_write_route_keeps_default_schedule(self, monkeypatch):
        """The floor is 504-specific -- confirms status-scoping."""
        import nexus.db.http_vector_client as hv
        calls: list[int] = []
        sleeps: list[float] = []

        def fake_once(*a, **k):
            calls.append(1)
            if len(calls) < 3:
                raise self._http_error(503)
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)
        module_time(monkeypatch, hv).sleep = lambda s: sleeps.append(s)
        result = hv._request("POST", "/v1/vectors/upsert-chunks",
                             tenant="default", timeout=600, body={})
        assert result == {"ok": True}
        assert sleeps == list(hv._GATEWAY_RETRY_SLEEPS[:2])

    def test_floored_wait_logs_dedicated_event(self, monkeypatch):
        from structlog.testing import capture_logs

        import nexus.db.http_vector_client as hv
        calls: list[int] = []

        def fake_once(*a, **k):
            calls.append(1)
            if len(calls) < 2:
                raise self._http_error(504)
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)
        module_time(monkeypatch, hv).sleep = lambda s: None
        with capture_logs() as logs:
            hv._request("POST", "/v1/vectors/upsert-chunks",
                        tenant="default", timeout=600, body={})
        floor_events = [e for e in logs if e["event"] == "vector_gateway_retry_embed_write_504"]
        assert len(floor_events) == 1
        assert floor_events[0]["path"] == "/v1/vectors/upsert-chunks"
        assert floor_events[0]["attempt"] == 1
        assert floor_events[0]["sleep_s"] == hv._EMBED_WRITE_504_BACKOFF_FLOOR_S

    def test_exhausted_retries_raise_original_with_floor(self, monkeypatch):
        """Exhaustion shape (attempt count, final raise) unchanged by the floor."""
        import urllib.error
        import nexus.db.http_vector_client as hv
        calls: list[int] = []
        monkeypatch.setattr(hv, "_request_once",
                            lambda *a, **k: (calls.append(1), (_ for _ in ()).throw(self._http_error(504)))[1])
        module_time(monkeypatch, hv).sleep = lambda s: None
        with pytest.raises(urllib.error.HTTPError):
            hv._request("POST", "/v1/vectors/upsert-chunks",
                        tenant="default", timeout=120, body={})
        assert len(calls) == 1 + len(hv._GATEWAY_RETRY_SLEEPS)


# ── nexus-nf3n7: per-collection upsert paging (CCE 504 avoidance) ──────────────


@pytest.mark.t2_tenant
def test_per_collection_chunk_cap_values(monkeypatch):
    """nexus-w3hzw (pre-v7.4.0) keyed the cap on the SERVING embedder family:
    unknown/voyage keeps the conservative timeout-derived split (64 CCE / 300
    code); onnx-local used to flush every prefix at 300, matching code's
    throughput cap.

    nexus-33hpq (2026-08-09): that onnx-local widening was timeout-calibrated
    reasoning applied to a MEMORY-bound problem. The v7.5.0 combined write
    (nexus-wxjr6/kl2z6) exposed it — a 300-chunk batch reaching
    Bge768Embedder.embedBatch() (no sub-batching, no partitioning) drove the
    local engine to 77.4 GB RSS / ~15 cores pegged and wedged the supervisor.
    ONE onnx-local cap now applies to EVERY prefix (CCE and code alike — both
    reach the same local embedder once the engine reports onnx-local), sized
    by the memory arithmetic in :func:`per_collection_chunk_cap`'s docstring.
    Voyage/unknown-mode is untouched: that path is a network call, not local
    memory, and the 64/300 split there is still timeout-derived and correct."""
    from nexus.db import http_vector_client as hvc

    # Unknown serving mode (no probe answer) -> conservative voyage split.
    # NON-VACUITY: this must stay red if per_collection_chunk_cap is
    # "simplified" to apply the onnx-local memory cap unconditionally —
    # cloud/Voyage callers must keep their timeout-derived throughput.
    monkeypatch.setattr(hvc, "_serving_embedding_mode", lambda: None)
    assert hvc.per_collection_chunk_cap("docs__o__x__v1") == 64
    assert hvc.per_collection_chunk_cap("knowledge__x__x__v1") == 64
    assert hvc.per_collection_chunk_cap("rdr__x__x__v1") == 64
    assert hvc.per_collection_chunk_cap("code__x__x__v1") == 300
    # RDR-204 Phase 3 (nexus-ft04v.26): a genuinely unresolvable name (no
    # row, no "__" at all) now falls to the CONSERVATIVE default -- CCE's
    # smaller cap, never a guessed 300 -- per _is_cce_collection's own
    # documented intent (a deliberate change from the pre-repoint
    # default this test was pinning; the test was not updated to match
    # at the time). "docs"/"knowledge"/"rdr"/"code" above are all
    # RESOLVABLE by content-type prefix and are unaffected by this
    # default -- only the truly-unparseable case changes.
    assert hvc.per_collection_chunk_cap("weird-no-prefix") == 64

    # Voyage serving -> identical conservative split (non-vacuity, as above).
    monkeypatch.setattr(hvc, "_serving_embedding_mode", lambda: "voyage")
    assert hvc.per_collection_chunk_cap("docs__o__x__v1") == 64
    assert hvc.per_collection_chunk_cap("code__x__x__v1") == 300

    # Local bge serving -> EVERY prefix at the memory-bounded onnx-local cap
    # (nexus-33hpq), CCE and code alike — both share the one local embedder.
    monkeypatch.setattr(hvc, "_serving_embedding_mode", lambda: "onnx-local")
    assert hvc.per_collection_chunk_cap("docs__o__x__v1") == hvc._ONNX_LOCAL_UPSERT_CHUNK_CAP
    assert hvc.per_collection_chunk_cap("knowledge__x__x__v1") == hvc._ONNX_LOCAL_UPSERT_CHUNK_CAP
    assert hvc.per_collection_chunk_cap("rdr__x__x__v1") == hvc._ONNX_LOCAL_UPSERT_CHUNK_CAP
    assert hvc.per_collection_chunk_cap("code__x__x__v1") == hvc._ONNX_LOCAL_UPSERT_CHUNK_CAP
    assert hvc.per_collection_chunk_cap("weird-no-prefix") == hvc._ONNX_LOCAL_UPSERT_CHUNK_CAP
    # Pin the actual number too — a memory-bounded cap that silently regrows
    # back toward 300 is exactly the nexus-33hpq regression recurring.
    assert hvc._ONNX_LOCAL_UPSERT_CHUNK_CAP == 16
    assert hvc.per_collection_chunk_cap("code__x__x__v1") != 300


def test_serving_embedding_mode_reads_singleton_best_effort(monkeypatch):
    """The helper consults the process singleton's memoized /version probe;
    no client (or a probe failure) is None — never raises, never constructs."""
    from nexus.db import http_vector_client as hvc

    monkeypatch.setattr(hvc, "_vector_client_instance", None)
    assert hvc._serving_embedding_mode() is None

    class _C:
        def embedding_mode(self):
            return "onnx-local"

    monkeypatch.setattr(hvc, "_vector_client_instance", _C())
    assert hvc._serving_embedding_mode() == "onnx-local"

    class _Boom:
        def embedding_mode(self):
            raise RuntimeError("probe exploded")

    monkeypatch.setattr(hvc, "_vector_client_instance", _Boom())
    assert hvc._serving_embedding_mode() is None


class TestOnnxLocalUpsertChunkCapValidation:
    """nexus-97dp4 CRITICAL 2: ``NX_ONNX_LOCAL_UPSERT_CHUNK_CAP`` overrides
    the nexus-33hpq memory-safety cap (default 16) for
    a since-deleted local-index memory gate. Before this fix the raw
    ``int(os.environ.get(...) or 16)`` had no validation (a non-numeric
    value crashed the process with an uncaught ValueError at IMPORT time,
    killing every ``nx`` invocation), no bounds checking, and no log line
    when active.

    ``_resolve_onnx_local_upsert_chunk_cap(raw)`` is a pure function
    taking the literal ``os.environ.get(...)`` string (or ``None``) so
    every path is directly testable without env/reload gymnastics — the
    module-level assignment still reads ``os.environ`` exactly ONCE at
    import time (unchanged contract: every caller sees the same
    constant)."""

    def test_absent_env_var_defaults_to_16(self) -> None:
        from nexus.db.http_vector_client import _resolve_onnx_local_upsert_chunk_cap

        assert _resolve_onnx_local_upsert_chunk_cap(None) == 16
        assert _resolve_onnx_local_upsert_chunk_cap("") == 16

    def test_non_numeric_value_fails_loud(self) -> None:
        """FAIL LOUD, never a silent fall-through (project standing
        directive: no silent fallbacks for correctness/safety problems).
        This constant defeats the nexus-33hpq 77.4GB-RSS memory-safety
        cap if a bad value were ever silently absorbed instead of
        surfaced."""
        from nexus.db.http_vector_client import _resolve_onnx_local_upsert_chunk_cap

        with pytest.raises(RuntimeError, match="NX_ONNX_LOCAL_UPSERT_CHUNK_CAP"):
            _resolve_onnx_local_upsert_chunk_cap("not-a-number")

    def test_zero_fails_loud(self) -> None:
        from nexus.db.http_vector_client import _resolve_onnx_local_upsert_chunk_cap

        with pytest.raises(RuntimeError, match="positive"):
            _resolve_onnx_local_upsert_chunk_cap("0")

    def test_negative_fails_loud(self) -> None:
        from nexus.db.http_vector_client import _resolve_onnx_local_upsert_chunk_cap

        with pytest.raises(RuntimeError, match="positive"):
            _resolve_onnx_local_upsert_chunk_cap("-5")

    def test_valid_override_is_accepted_with_no_upper_bound(self) -> None:
        """Deliberately NOT bounded above the safe default (16) —
        that gate's whole purpose was RAISING
        this toward the pre-nexus-33hpq 300 (or beyond) to prove the
        gate's corpus actually binds a higher ceiling too. Capping this
        above the default would defeat that harness."""
        from nexus.db.http_vector_client import _resolve_onnx_local_upsert_chunk_cap

        assert _resolve_onnx_local_upsert_chunk_cap("300") == 300
        assert _resolve_onnx_local_upsert_chunk_cap("100000") == 100000

    def test_override_active_emits_structured_warning(self, capsys) -> None:
        """A run using a non-default cap must never be invisible.

        nexus D9: the emission now goes through
        ``nexus.logging_setup.emit_import_time_warning``, a standalone
        logger bound directly to ``sys.stderr`` — deliberately independent
        of the process-wide structlog config, since it must be safe to
        call at IMPORT time, before ``configure_logging`` ever runs (see
        that function's docstring). ``structlog.testing.capture_logs()``
        only intercepts events routed through the GLOBAL config, so it can
        no longer see this emission; assert on stderr instead, matching
        how a real consumer (a human, or ``tests/e2e/local-index-memory-
        gate.sh``) actually observes it.
        """
        from nexus.db.http_vector_client import _resolve_onnx_local_upsert_chunk_cap

        value = _resolve_onnx_local_upsert_chunk_cap("64")

        assert value == 64
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "onnx_local_upsert_chunk_cap_overridden" in captured.err
        assert "value=64" in captured.err
        assert "level='warning'" in captured.err

    def test_absent_env_var_emits_no_warning(self, capsys) -> None:
        """Non-vacuity guard for the log test above: the default path
        must stay silent — only an ACTIVE override logs. Asserted on
        stdout/stderr directly (see the sibling test's docstring for why
        ``capture_logs()`` no longer observes this emission)."""
        from nexus.db.http_vector_client import _resolve_onnx_local_upsert_chunk_cap

        _resolve_onnx_local_upsert_chunk_cap(None)

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "onnx_local_upsert_chunk_cap_overridden" not in captured.err

    def test_module_constant_still_defaults_to_16(self) -> None:
        """Regression guard for the real import-time module constant
        (unset env in this test process): unaffected by the refactor."""
        from nexus.db import http_vector_client as hvc

        assert hvc._ONNX_LOCAL_UPSERT_CHUNK_CAP == 16


class TestUpsertChunksPaging:
    """A single oversize upsert is paged into <=cap sub-POSTs so no request
    exceeds the control-plane requestTimeout (nexus-nf3n7)."""

    @pytest.fixture(autouse=True)
    def _stub_collection_row(self, monkeypatch):
        # RDR-204 Phase 3 (nexus-ft04v.26) fixture-seam fix: per_collection_
        # chunk_cap/_upsert_byte_budget now call _is_cce_collection, which
        # reads nexus.mcp_infra.get_collection_row(). None of this class's
        # fixture collections (e.g. "code__o__onnx-x__v1") are registered,
        # so the real answer is "no row" -- but leaving get_collection_row
        # unmocked makes THAT the first-ever call to mcp_infra.get_t3() in
        # the process, which lazily constructs a REAL HttpVectorClient and
        # performs a real /version probe against this box's local test
        # engine as a side effect, memoizing its answer into this module's
        # OWN _vector_client_instance global -- poisoning the very next
        # _serving_embedding_mode() check inside the SAME function call
        # with this box's actual serving mode ("onnx-local"), diverting
        # cap=300 to cap=16 for reasons having nothing to do with what
        # this class is testing. Stubbing "no row" short-circuits that
        # chain entirely; _is_cce_collection still falls to (correct)
        # name-based content-type derivation.
        monkeypatch.setattr("nexus.mcp_infra.get_collection_row", lambda name, *, refresh=True, strict=False: None)
        # ALSO pin _vector_client_instance to None: this file's OTHER
        # tests legitimately construct real-ish clients earlier in the
        # SAME process and nothing resets this module-level global
        # between tests, so _serving_embedding_mode() can silently
        # answer this box's actual local-engine serving mode
        # ("onnx-local") instead of the "unprobed" None every test in
        # this class assumes (CODE=300/CCE=64, the timeout-derived
        # split, not the memory-derived onnx-local one) unless a test
        # explicitly overrides it, as test_per_collection_chunk_cap_
        # values does.
        monkeypatch.setattr("nexus.db.http_vector_client._vector_client_instance", None)

    def _capture(self, monkeypatch):
        calls: list[dict] = []

        def _fake(path, body, **kw):
            calls.append(body)
            # nexus-znwc2: the client reconciles the `upserted` ack per page —
            # echo ids.length like the real engine (VectorHandler) does.
            return {"upserted": len(body.get("ids", []))}

        monkeypatch.setattr("nexus.db.http_vector_client._post", _fake)
        return calls

    def test_oversize_cce_pages_into_cap_sized_posts(self, monkeypatch):
        from nexus.db.http_vector_client import HttpVectorClient

        calls = self._capture(monkeypatch)
        ids = [f"{i:032x}" for i in range(150)]
        docs = [f"d{i}" for i in range(150)]
        metas = [{"n": i} for i in range(150)]
        HttpVectorClient().upsert_chunks(
            "docs__o__onnx-x__v1", ids, docs, metadatas=metas,
        )
        # 150 CCE chunks, cap 64 → 64 + 64 + 22
        assert [len(c["ids"]) for c in calls] == [64, 64, 22]
        # full coverage, in order, no drops/dupes
        assert [i for c in calls for i in c["ids"]] == ids
        # metadatas sliced in lockstep with ids
        assert calls[0]["metadatas"][0] == {"n": 0}
        assert calls[2]["metadatas"][-1] == {"n": 149}

    def test_passthrough_embeddings_sliced_in_lockstep(self, monkeypatch):
        from nexus.db.http_vector_client import HttpVectorClient

        calls = self._capture(monkeypatch)
        n = 130
        ids = [f"{i:032x}" for i in range(n)]
        docs = [f"d{i}" for i in range(n)]
        embs = [[float(i)] for i in range(n)]
        HttpVectorClient().upsert_chunks(
            "docs__o__onnx-x__v1", ids, docs, embeddings=embs,
        )
        assert [len(c["ids"]) for c in calls] == [64, 64, 2]
        # embeddings track the ids page-for-page
        assert calls[0]["embeddings"][0] == [0.0]
        assert calls[1]["embeddings"][0] == [64.0]
        assert calls[2]["embeddings"] == [[128.0], [129.0]]

    def test_under_cap_is_single_post(self, monkeypatch):
        from nexus.db.http_vector_client import HttpVectorClient

        calls = self._capture(monkeypatch)
        # 200 code chunks, cap 300 → one POST (batcher-shaped batches unchanged)
        ids = [f"{i:032x}" for i in range(200)]
        HttpVectorClient().upsert_chunks(
            "code__o__onnx-x__v1", ids, [f"d{i}" for i in range(200)],
        )
        assert len(calls) == 1
        assert len(calls[0]["ids"]) == 200

    # ── RDR-195 Phase 1: byte-aware paging accumulator (nexus-kmtlp.3/.4) ──

    def test_byte_budget_pages_before_count_cap(self, monkeypatch):
        """Scenario 1: chunks whose cumulative bytes exceed the budget
        before the count cap → pages break on BYTES.

        18,000-byte docs, 180,000-byte budget → exactly 10 fit per page
        (10 * 18_000 == 180_000 exactly; the 11th would exceed it,
        180_000 + 18_000 > 180_000). n=25, cap=300 (code path) never binds
        — pages must come out [10, 10, 5], not [25] or anything count-shaped.
        """
        from nexus.db.http_vector_client import HttpVectorClient

        calls = self._capture(monkeypatch)
        n = 25
        ids = [f"{i:032x}" for i in range(n)]
        docs = ["x" * 18_000 for _ in range(n)]
        HttpVectorClient().upsert_chunks("code__o__onnx-x__v1", ids, docs)
        assert [len(c["ids"]) for c in calls] == [10, 10, 5]
        assert [i for c in calls for i in c["ids"]] == ids

    def test_single_oversize_chunk_ships_alone(self, monkeypatch):
        """Scenario 2: one chunk larger than the budget still ships, in a
        page of its own — never dropped, never blocked from shipping."""
        from nexus.db.http_vector_client import HttpVectorClient

        calls = self._capture(monkeypatch)
        ids = [f"{i:032x}" for i in range(3)]
        # docs[1] alone (300,000 B) exceeds the 180,000 B budget on its own.
        docs = ["x" * 1_000, "x" * 300_000, "x" * 1_000]
        HttpVectorClient().upsert_chunks("code__o__onnx-x__v1", ids, docs)
        assert [len(c["ids"]) for c in calls] == [1, 1, 1]
        assert calls[1]["ids"] == [ids[1]]
        assert calls[1]["documents"] == [docs[1]]

    def test_cce_and_onnx_local_paging_byte_for_byte_unchanged(self, monkeypatch):
        """Scenario 3: a docs__/knowledge__/rdr__ collection, and
        onnx-local mode → paging BYTE-FOR-BYTE UNCHANGED from today, with
        concrete page-boundary assertions against the existing 64/16 caps
        — able to fail: huge (50,000 B) docs would trip the 180,000 B
        budget almost immediately if it were mistakenly applied here."""
        from nexus.db.http_vector_client import HttpVectorClient
        import nexus.db.http_vector_client as hvc

        huge_doc = "x" * 50_000  # far over the 180,000 B budget alone

        # CCE prefix, unknown/voyage serving mode → cap=64, budget N/A.
        calls = self._capture(monkeypatch)
        n = 150
        ids = [f"{i:032x}" for i in range(n)]
        HttpVectorClient().upsert_chunks("docs__o__onnx-x__v1", ids, [huge_doc] * n)
        assert [len(c["ids"]) for c in calls] == [64, 64, 22]

        # onnx-local serving → cap=16 for EVERY prefix, budget N/A.
        monkeypatch.setattr(hvc, "_serving_embedding_mode", lambda: "onnx-local")
        calls2 = self._capture(monkeypatch)
        n2 = 20
        ids2 = [f"{i:032x}" for i in range(n2)]
        HttpVectorClient().upsert_chunks("code__o__onnx-x__v1", ids2, [huge_doc] * n2)
        assert [len(c["ids"]) for c in calls2] == [16, 4]

    def test_passthrough_embeddings_aligned_under_variable_stride(self, monkeypatch):
        """Scenario 4: ``embeddings`` passthrough stays aligned with ids
        under the now-generic accumulator-produced page boundaries
        (300, 300, 50 — a count-cap remainder, not a byte boundary) rather
        than the old ``range(start, min(start+cap, n))`` arithmetic. Docs
        are deliberately large enough to byte-page if the exemption were
        broken — see the sibling non-vacuity test below."""
        from nexus.db.http_vector_client import HttpVectorClient

        calls = self._capture(monkeypatch)
        n = 650
        ids = [f"{i:032x}" for i in range(n)]
        docs = ["x" * 18_000 for _ in range(n)]
        embs = [[float(i)] for i in range(n)]
        HttpVectorClient().upsert_chunks(
            "code__o__onnx-x__v1", ids, docs, embeddings=embs,
        )
        assert [len(c["ids"]) for c in calls] == [300, 300, 50]
        assert calls[0]["embeddings"][0] == [0.0]
        assert calls[1]["embeddings"][0] == [300.0]
        assert calls[2]["embeddings"][-1] == [649.0]
        assert [i for c in calls for i in c["ids"]] == ids

    def test_passthrough_batch_larger_than_byte_budget_pages_by_count_alone(self, monkeypatch):
        """Scenario 5 (non-vacuity for the exemption — RDR-195 gate finding,
        2026-08-19): the SAME docs as ``test_byte_budget_pages_before_count_cap``
        (25 * 18,000 B = 450,000 B, well over the 180,000 B budget) but WITH
        ``embeddings`` supplied. A passthrough page never reaches Voyage, so
        the byte budget must not apply — this must page by COUNT ALONE (one
        page, 25 <= cap=300). If the exemption were removed (budget applied
        unconditionally to passthrough pages too) this would instead split
        into [10, 10, 5], exactly like the byte-paging test above without
        ``embeddings`` — THAT is the observable difference the exemption
        exists to make; without this test the exemption is decorative."""
        from nexus.db.http_vector_client import HttpVectorClient

        calls = self._capture(monkeypatch)
        n = 25
        ids = [f"{i:032x}" for i in range(n)]
        docs = ["x" * 18_000 for _ in range(n)]
        embs = [[float(i)] for i in range(n)]
        HttpVectorClient().upsert_chunks(
            "code__o__onnx-x__v1", ids, docs, embeddings=embs,
        )
        assert len(calls) == 1
        assert len(calls[0]["ids"]) == 25


# ── nexus-wrwb7: mint_token resolution seam (RDR-005 2a self-minting) ───────


class _StubDataTokenManager:
    """Deterministic stand-in for DataTokenManager -- avoids touching the
    real credential/config machinery at this transport-boundary level.

    nexus-umue1: extended with the 401 single-flight+futility guard's
    surface (``invalidate_if_current`` / ``mark_remint_futile`` /
    ``clear_remint_futile`` / ``is_remint_futile`` / ``is_configured``) so
    this stub can stand in for tests exercising that guard's DECISION
    logic without a real manager/cache. ``invalidate_if_current_result``
    controls what ``invalidate_if_current`` returns absent an explicit
    futile mark -- a test forcing the "sibling already re-minted" or
    "nothing cached" branch sets it to ``False``.
    """

    def __init__(self, token: str | None) -> None:
        self._token = token
        self.bearer_for_calls: list[tuple[str, str]] = []
        self.invalidate_calls: list[tuple[str, str]] = []
        self.invalidate_if_current_calls: list[tuple[str, str, str]] = []
        self.mark_remint_futile_calls: list[tuple[str, str]] = []
        self.clear_remint_futile_calls: list[tuple[str, str]] = []
        self.invalidate_if_current_result: bool = True
        self._futile: set[tuple[str, str]] = set()

    def bearer_for(self, base_url: str, tenant: str) -> str | None:
        self.bearer_for_calls.append((base_url, tenant))
        return self._token

    def invalidate(self, base_url: str, tenant: str) -> None:
        self.invalidate_calls.append((base_url, tenant))

    def is_configured(self) -> bool:
        return self._token is not None

    def invalidate_if_current(self, base_url: str, tenant: str, sent_token: str) -> bool:
        self.invalidate_if_current_calls.append((base_url, tenant, sent_token))
        if (base_url, tenant) in self._futile:
            return False
        return self.invalidate_if_current_result

    def mark_remint_futile(self, base_url: str, tenant: str) -> None:
        self.mark_remint_futile_calls.append((base_url, tenant))
        self._futile.add((base_url, tenant))

    def clear_remint_futile(self, base_url: str, tenant: str) -> None:
        self.clear_remint_futile_calls.append((base_url, tenant))
        self._futile.discard((base_url, tenant))

    def is_remint_futile(self, base_url: str, tenant: str) -> bool:
        return (base_url, tenant) in self._futile


class _FakeHttpResponse:
    def __init__(
        self, body: dict, headers: dict[str, str] | None = None, *, status: int = 200,
    ) -> None:
        import json as _json
        self._raw = _json.dumps(body).encode()
        # nexus-ft04v.26 item 5: real urllib responses carry an
        # http.client.HTTPMessage with a .get(name) accessor;
        # _request_once's unconditional _stash_response_headers(resp.headers)
        # call needs SOMETHING with .get() here even when a test passes no
        # headers at all (the common case) -- a bare dict already satisfies
        # that contract.
        self.headers: dict[str, str] = headers or {}
        # nexus-umue1: real urllib responses carry .status (and the .code
        # alias) -- _request_once's success path now reads it to clear the
        # DataTokenManager futility flag on any non-401 response.
        self.status = status

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _FakeOpener:
    """Records every ``urllib.request.Request`` handed to ``.open()``."""

    def __init__(self, body: dict | None = None, headers: dict[str, str] | None = None) -> None:
        self.requests: list = []
        self._body = body if body is not None else {"ok": True}
        self._headers = headers

    def open(self, req, timeout=None):  # noqa: ANN001, ANN201, ARG002 — mirrors urllib.request.OpenerDirector.open
        self.requests.append(req)
        return _FakeHttpResponse(self._body, self._headers)


class TestDataTokenResolutionSeamRequestOnce:
    """The T3 half of the DataTokenManager resolution seam:
    ``_request_once`` (~http_vector_client.py L457-484)."""

    def test_unconfigured_presents_the_static_token_unchanged(self, monkeypatch) -> None:
        import nexus.db.http_vector_client as hv

        monkeypatch.setattr(hv, "_resolve_endpoint", lambda: ("http://svc", "static-tok"))
        stub = _StubDataTokenManager(None)  # None == "no mint_token configured"
        monkeypatch.setattr("nexus.db.data_token.get_data_token_manager", lambda: stub)
        opener = _FakeOpener()
        monkeypatch.setattr(hv, "_keepalive_opener", lambda: opener)

        hv._request_once("GET", "/v1/x", tenant="acme", timeout=10, body=None)

        assert stub.bearer_for_calls == [("http://svc", "acme")]
        assert opener.requests[-1].get_header("Authorization") == "Bearer static-tok"

    def test_configured_presents_the_data_token_not_the_static_one(self, monkeypatch) -> None:
        import nexus.db.http_vector_client as hv

        monkeypatch.setattr(hv, "_resolve_endpoint", lambda: ("http://svc", "static-tok"))
        stub = _StubDataTokenManager("minted-data-tok")
        monkeypatch.setattr("nexus.db.data_token.get_data_token_manager", lambda: stub)
        opener = _FakeOpener()
        monkeypatch.setattr(hv, "_keepalive_opener", lambda: opener)

        hv._request_once("GET", "/v1/x", tenant="acme", timeout=10, body=None)

        assert opener.requests[-1].get_header("Authorization") == "Bearer minted-data-tok"

    def test_401_retry_invalidates_the_data_token_cache_entry(self, monkeypatch) -> None:
        """_request's existing re-resolve-and-retry-once path (nexus-pebfx.1)
        must ALSO drop the DataTokenManager's cached entry for the endpoint
        the failed request used, so the retry actually re-mints instead of
        replaying the same rejected token.

        nexus-umue1: since this 401 is single-flight+futility guarded now,
        the mechanism is ``invalidate_if_current`` (compare-and-invalidate
        on the exact sent bearer), not the plain unconditional
        ``invalidate`` -- see TestRemintSingleFlightT3 below for the guard's
        own dedicated coverage. This test still pins the ORIGINAL claim
        (a 401 retry re-mints, not replays the stale token) through the
        new mechanism.
        """
        import urllib.error
        import nexus.db.http_vector_client as hv

        monkeypatch.setattr(hv, "_resolve_endpoint", lambda: ("http://svc", "static-tok"))
        stub = _StubDataTokenManager("minted-data-tok")
        monkeypatch.setattr("nexus.db.data_token.get_data_token_manager", lambda: stub)
        monkeypatch.setattr(hv, "_invalidate_endpoint", lambda: None)
        monkeypatch.setattr(hv, "_wait_for_lease_republication", lambda: None)

        calls: list[int] = []

        def fake_once(method, path, *, tenant, timeout, body):
            calls.append(1)
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    url="http://svc/v1/x", code=401, msg="unauthorized", hdrs={}, fp=None,
                )
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)

        result = hv._request("GET", "/v1/x", tenant="acme", timeout=10, body=None)

        assert result == {"ok": True}
        assert len(calls) == 2
        assert stub.invalidate_calls == [], "the guarded 401 path must not call the plain unconditional invalidate"
        assert len(stub.invalidate_if_current_calls) == 1
        assert stub.invalidate_if_current_calls[0][:2] == ("http://svc", "acme")

    def test_connection_refused_keeps_the_unconditional_invalidate(self, monkeypatch) -> None:
        """nexus-umue1: the single-flight+futility guard applies ONLY to
        the 401 case -- a connection-class error keeps the pre-existing
        unconditional ``invalidate()`` untouched, never
        ``invalidate_if_current``."""
        import nexus.db.http_vector_client as hv

        monkeypatch.setattr(hv, "_resolve_endpoint", lambda: ("http://svc", "static-tok"))
        stub = _StubDataTokenManager("minted-data-tok")
        monkeypatch.setattr("nexus.db.data_token.get_data_token_manager", lambda: stub)
        monkeypatch.setattr(hv, "_invalidate_endpoint", lambda: None)
        monkeypatch.setattr(hv, "_wait_for_lease_republication", lambda: None)

        calls: list[int] = []

        def fake_once(method, path, *, tenant, timeout, body):
            calls.append(1)
            if len(calls) == 1:
                raise ConnectionRefusedError("refused")
            return {"ok": True}

        monkeypatch.setattr(hv, "_request_once", fake_once)

        result = hv._request("GET", "/v1/x", tenant="acme", timeout=10, body=None)

        assert result == {"ok": True}
        assert stub.invalidate_calls == [("http://svc", "acme")]
        assert stub.invalidate_if_current_calls == []
        assert stub.mark_remint_futile_calls == []

    def test_unconfigured_never_touches_the_guard_surface(self, monkeypatch) -> None:
        """No mint_token configured (``bearer_for`` returns ``None``) --
        the guard must never engage; a persistent 401 falls back to the
        plain unconditional ``invalidate()`` exactly as before nexus-umue1
        (byte-identical behavior for an unconfigured install)."""
        import urllib.error
        import nexus.db.http_vector_client as hv

        monkeypatch.setattr(hv, "_resolve_endpoint", lambda: ("http://svc", "static-tok"))
        stub = _StubDataTokenManager(None)  # unconfigured
        monkeypatch.setattr("nexus.db.data_token.get_data_token_manager", lambda: stub)
        monkeypatch.setattr(hv, "_invalidate_endpoint", lambda: None)
        monkeypatch.setattr(hv, "_wait_for_lease_republication", lambda: None)

        def fake_once(method, path, *, tenant, timeout, body):
            raise urllib.error.HTTPError(
                url="http://svc/v1/x", code=401, msg="unauthorized", hdrs={}, fp=None,
            )

        monkeypatch.setattr(hv, "_request_once", fake_once)

        with pytest.raises(urllib.error.HTTPError):
            hv._request("GET", "/v1/x", tenant="acme", timeout=10, body=None)

        assert stub.invalidate_calls == [("http://svc", "acme")]
        assert stub.invalidate_if_current_calls == []
        assert stub.mark_remint_futile_calls == []

    def test_still_401_after_remint_marks_futile(self, monkeypatch) -> None:
        """The retry-still-401s case: ``invalidate_if_current`` reported a
        genuine re-mint (``True``) and the retry STILL 401'd -- the key
        must be marked futile.

        Mutation check: removing the
        ``if manager is not None and reminted and retry_exc.code == 401``
        guard in ``_request``'s except block (calling
        ``mark_remint_futile`` unconditionally, or never) makes this
        test fail while test_skipped_sibling_remint_never_marks_futile
        below keeps passing -- the two conditions are independent.
        """
        import urllib.error
        import nexus.db.http_vector_client as hv

        monkeypatch.setattr(hv, "_resolve_endpoint", lambda: ("http://svc", "static-tok"))
        stub = _StubDataTokenManager("minted-data-tok")
        stub.invalidate_if_current_result = True
        monkeypatch.setattr("nexus.db.data_token.get_data_token_manager", lambda: stub)
        monkeypatch.setattr(hv, "_invalidate_endpoint", lambda: None)
        monkeypatch.setattr(hv, "_wait_for_lease_republication", lambda: None)

        def fake_once(method, path, *, tenant, timeout, body):
            raise urllib.error.HTTPError(
                url="http://svc/v1/x", code=401, msg="unauthorized", hdrs={}, fp=None,
            )

        monkeypatch.setattr(hv, "_request_once", fake_once)

        with pytest.raises(urllib.error.HTTPError):
            hv._request("GET", "/v1/x", tenant="acme", timeout=10, body=None)

        assert stub.mark_remint_futile_calls == [("http://svc", "acme")]

    def test_skipped_sibling_remint_never_marks_futile(self, monkeypatch) -> None:
        """When ``invalidate_if_current`` reports ``False`` (a sibling
        already re-minted, or the key is already futile), THIS caller's
        still-401 retry must NOT mark the key futile a second time --
        only the caller that actually performed the invalidate does."""
        import urllib.error
        import nexus.db.http_vector_client as hv

        monkeypatch.setattr(hv, "_resolve_endpoint", lambda: ("http://svc", "static-tok"))
        stub = _StubDataTokenManager("minted-data-tok")
        stub.invalidate_if_current_result = False
        monkeypatch.setattr("nexus.db.data_token.get_data_token_manager", lambda: stub)
        monkeypatch.setattr(hv, "_invalidate_endpoint", lambda: None)
        monkeypatch.setattr(hv, "_wait_for_lease_republication", lambda: None)

        def fake_once(method, path, *, tenant, timeout, body):
            raise urllib.error.HTTPError(
                url="http://svc/v1/x", code=401, msg="unauthorized", hdrs={}, fp=None,
            )

        monkeypatch.setattr(hv, "_request_once", fake_once)

        with pytest.raises(urllib.error.HTTPError):
            hv._request("GET", "/v1/x", tenant="acme", timeout=10, body=None)

        assert stub.mark_remint_futile_calls == []


# ── nexus-umue1: the 401 data-token re-mint is single-flighted + bounded ────
# (prophylactic port of nexus-r0d37 defect 2's T1 guard, T3 half). Unlike the
# stub-based sequencing tests above, these drive a REAL DataTokenManager
# singleton (env-configured mint_token) and a REAL local HTTP fake service
# through the ACTUAL urllib transport, and count real mint round trips --
# mirroring tests/db/test_refreshable_client.py::TestRemintSingleFlight's
# measured (not reasoned about) approach, T3-side.


import json as _umue1_json  # noqa: E402 — grouped with this section's own fake-server helpers, not module imports
import socket as _umue1_socket  # noqa: E402
import threading as _umue1_threading  # noqa: E402
from http.server import BaseHTTPRequestHandler as _Umue1Handler  # noqa: E402
from http.server import HTTPServer as _Umue1HTTPServer  # noqa: E402
from http.server import ThreadingHTTPServer as _Umue1ThreadingHTTPServer  # noqa: E402

class _FakeMonotonicClock:
    """Injectable stand-in for ``DataTokenManager``'s ``clock`` kwarg
    (nexus-umue1 review round 2, Sam's decision on futility expiry) --
    lets a test advance the futility window deterministically instead of
    a real ``time.sleep(60)``. File-local per this repo's test-helper
    convention (mirrors the identically-shaped ``_FakeClock`` in
    tests/db/test_data_token.py and tests/db/test_refreshable_client.py).
    """

    def __init__(self, start: float = 1_000_000.0) -> None:
        self._now = start

    def __call__(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds


_T3_MINT_CREDENTIAL = "t3-test-mint-credential"
_T3_MINT_CALLS = 0
#: When True, GET /v1/x (any bearer) succeeds instead of 401ing -- lets
#: test_futility_clears_once_a_call_stops_returning_401 toggle the server's
#: behavior mid-test without patching the handler class itself.
_T3_ECHO_HEALED = False
#: nexus-umue1 (Sam's decision, review round 2): when set to a SPECIFIC
#: token, GET /v1/x 401s a request carrying exactly that token even when
#: _T3_ECHO_HEALED is True -- models "this particular token was revoked"
#: independent of "the server is generally healthy again", which
#: _T3_ECHO_HEALED alone cannot express (it heals EVERY token, including
#: the one that should stay revoked). None (reset-per-test default) is a
#: no-op for every other test.
_T3_REJECT_TOKEN: str | None = None

#: nexus-hddw2: set (only) by test_concurrent_401s_remint_bounded before it
#: starts its threads. When armed, _T3AlwaysUnauthorizedHandler.do_GET
#: holds a request carrying EXACTLY this bearer at
#: ``_T3_ARRIVAL_GATE.wait()`` before 401ing it -- see _T3ArrivalGate
#: below. None (the reset-per-test default) is a no-op for every other
#: test in this section.
_T3_ARRIVAL_GATE: "_T3ArrivalGate | None" = None
_T3_ARRIVAL_GATE_BEARER: str | None = None


def _t3_reset_fake_state() -> None:
    global _T3_MINT_CALLS, _T3_ECHO_HEALED, _T3_REJECT_TOKEN
    global _T3_ARRIVAL_GATE, _T3_ARRIVAL_GATE_BEARER
    _T3_MINT_CALLS = 0
    _T3_ECHO_HEALED = False
    _T3_REJECT_TOKEN = None
    _T3_ARRIVAL_GATE = None
    _T3_ARRIVAL_GATE_BEARER = None


class _T3ArrivalGate:
    """nexus-hddw2: server-side rendezvous so N concurrent callers are
    concurrent BY CONSTRUCTION -- see the byte-for-byte identical
    ``_ArrivalGate`` in tests/db/test_refreshable_client.py (T2 half of
    this same bead) for the full rationale, including why this is a
    "release the first N, pass the rest" gate rather than a strict
    ``threading.Barrier(n)`` (a legitimate (N+1)th arrival carrying the
    same bearer -- a retry whose own ``bearer_for()`` call lands before
    the winner's re-mint publishes a fresh token -- must not hang a
    fixed-size barrier). File-local per this section's own convention
    of duplicating small T3 test helpers rather than cross-importing
    (see ``_FakeMonotonicClock``'s docstring above).
    """

    def __init__(self, n: int, timeout: float = 15.0) -> None:
        self.n = n
        self.timeout = timeout
        self._lock = _umue1_threading.Lock()
        self._count = 0
        self._released = _umue1_threading.Event()
        self.timed_out = False
        self.arrived_at_timeout = 0

    def wait(self) -> None:
        with self._lock:
            self._count += 1
            if self._count >= self.n:
                self._released.set()
        if self._released.wait(timeout=self.timeout):
            return
        with self._lock:
            if not self._released.is_set():
                self.timed_out = True
                self.arrived_at_timeout = self._count


class _T3AlwaysUnauthorizedHandler(_Umue1Handler):
    """Minimal fake nexus-service for T3: ``/v1/data-tokens/mint`` mints
    normally; every OTHER path 401s UNCONDITIONALLY, regardless of the
    bearer presented -- models the live nexus-r0d37 incident shape (a
    stale-session-style 401 no re-mint can fix), ported to T3's transport.
    """

    def log_message(self, fmt, *args):  # noqa: A002 — matches BaseHTTPRequestHandler signature
        pass  # suppress test noise

    def _send(self, status: int, body: dict) -> None:
        payload = _umue1_json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _handle_mint(self) -> None:
        global _T3_MINT_CALLS
        _T3_MINT_CALLS += 1
        length = int(self.headers.get("Content-Length", "0"))
        _ = _umue1_json.loads(self.rfile.read(length)) if length else {}
        auth = self.headers.get("Authorization", "")
        if auth != f"Bearer {_T3_MINT_CREDENTIAL}":
            self._send(401, {"error": "invalid mint credential"})
            return
        self._send(200, {"data_token": f"t3-minted-{_T3_MINT_CALLS}", "expires_in_seconds": 300})

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/v1/data-tokens/mint":
            self._handle_mint()
            return
        self._send(401, {"error": "unauthorized"})

    def do_GET(self):  # noqa: N802
        auth = self.headers.get("Authorization", "")
        if _T3_REJECT_TOKEN is not None and auth == f"Bearer {_T3_REJECT_TOKEN}":
            self._send(401, {"error": "revoked"})
            return
        if _T3_ECHO_HEALED:
            self._send(200, {"ok": True})
            return
        # nexus-hddw2: hold a request carrying the arrival gate's known
        # stale bearer until N have arrived -- see _T3ArrivalGate. A
        # no-op unless test_concurrent_401s_remint_bounded armed it.
        if _T3_ARRIVAL_GATE is not None and auth == _T3_ARRIVAL_GATE_BEARER:
            _T3_ARRIVAL_GATE.wait()
        self._send(401, {"error": "unauthorized"})


def _t3_free_port() -> int:
    with _umue1_socket.socket(_umue1_socket.AF_INET, _umue1_socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _T3DeepBacklogThreadingHTTPServer(_Umue1ThreadingHTTPServer):
    """nexus-vj72t: see ``DeepBacklogThreadingHTTPServer`` in
    tests/db/_fake_t2_server.py (file-local per this section's convention
    of duplicating small helpers). The default listen queue of 5 overflows
    when 7 threads connect at once, macOS answers with a connection reset,
    and the reset caller retries on a different bearer."""

    request_queue_size = 128


def _t3_start_server(threaded: bool = False) -> tuple[_Umue1HTTPServer, int]:
    port = _t3_free_port()
    cls = _T3DeepBacklogThreadingHTTPServer if threaded else _Umue1HTTPServer
    server = cls(("127.0.0.1", port), _T3AlwaysUnauthorizedHandler)
    thread = _umue1_threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _t3_stop_server(server: _Umue1HTTPServer) -> None:
    server.shutdown()
    server.server_close()


class TestRemintSingleFlightT3:
    """nexus-umue1, T3 half. See TestRemintSingleFlight in
    tests/db/test_refreshable_client.py for the T2 half and
    tests/db/test_data_token.py for the shared primitive's own tests.
    """

    def _reset_manager(self) -> None:
        from nexus.db.data_token import reset_data_token_manager

        reset_data_token_manager()

    def test_staggered_401s_remint_exactly_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """4 SEQUENTIAL calls against a server that 401s every request
        regardless of bearer: the first call mints twice (the initial
        cold-start mint, then the guarded re-mint on its own retry, which
        also still 401s and marks the key futile); every later call must
        decline the re-mint entirely -- 2 mints total, not 5.

        Mutation check: removing the ``self._futile.get(key)``
        short-circuit at the top of
        ``DataTokenManager.invalidate_if_current`` makes this test fail
        (5 mints: 2 for the first call + 1 per later call) while
        test_concurrent_401s_remint_bounded below keeps passing.
        """
        import urllib.error
        import nexus.db.http_vector_client as hv

        _t3_reset_fake_state()
        self._reset_manager()
        server, port = _t3_start_server()
        try:
            monkeypatch.setattr(hv, "_resolve_endpoint", lambda: (f"http://127.0.0.1:{port}", "static-tok"))
            monkeypatch.setattr(hv, "_wait_for_lease_republication", lambda: None)
            monkeypatch.setenv("NX_MINT_TOKEN", _T3_MINT_CREDENTIAL)

            for i in range(4):
                with pytest.raises(urllib.error.HTTPError):
                    hv._request("GET", "/v1/x", tenant="acme", timeout=5, body=None)

            assert _T3_MINT_CALLS == 2, (
                f"4 staggered 401s must re-mint exactly TWICE (first call's "
                f"cold-start + guarded retry; nothing after) -- saw "
                f"{_T3_MINT_CALLS}"
            )
        finally:
            self._reset_manager()
            _t3_stop_server(server)

    def test_concurrent_401s_remint_bounded(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """N genuinely concurrent callers against a THREADED fake server,
        all 401ing regardless of bearer: the pre-existing
        ``_mint_guarded`` flock already coalesces the FIRST cold-start
        mint wave to one; the nexus-umue1 single-flight coalesces the
        401-triggered invalidate to one as well, so exactly ONE caller's
        retry re-mints -- 2 mints total, not one per thread.

        Mutation check (MEASURED, not assumed): dropping the
        ``or cached.token != sent_token`` half of ``invalidate_if_current``'s
        compare DOES fail this test too (measured 8 mints for 7 threads,
        not the guarded 2) -- under real thread interleaving the winner's
        retry-wave mint can land WHILE a loser is still mid-invalidate, so
        a loser's unconditional pop can invalidate the winner's fresh
        token before its own retry reads it, cascading into extra mints.
        test_staggered_401s_remint_exactly_once discriminates the SAME
        mutation more cleanly (sequential calls give it a completely
        deterministic 5-vs-2 signature); this test additionally exercises
        it under genuine concurrency.

        Arrival is made deterministic by a _T3ArrivalGate (nexus-hddw2):
        the fake server holds every GET /v1/x request carrying the
        cold-start-minted bearer until all threads_n of them have
        arrived, then releases them together, so the N callers' 401-
        triggered invalidate races are concurrent BY CONSTRUCTION --
        the client-side threading.Barrier below only needs to get all N
        threads INTO their call() bodies, not have them race the
        (already-threaded) server unaided. The cold-start mint's own
        result is deterministic without capturing it dynamically: this
        is the FIRST mint of the test (``_t3_reset_fake_state()`` just
        zeroed ``_T3_MINT_CALLS``) and ``_mint_guarded``'s flock
        coalesces the whole 7-way cold-start race to exactly one actual
        mint call, so the published token is always ``t3-minted-1``.
        """
        import urllib.error
        import nexus.db.http_vector_client as hv

        threads_n = 7
        _t3_reset_fake_state()
        self._reset_manager()
        server, port = _t3_start_server(threaded=True)
        try:
            monkeypatch.setattr(hv, "_resolve_endpoint", lambda: (f"http://127.0.0.1:{port}", "static-tok"))
            monkeypatch.setattr(hv, "_wait_for_lease_republication", lambda: None)
            monkeypatch.setenv("NX_MINT_TOKEN", _T3_MINT_CREDENTIAL)

            global _T3_ARRIVAL_GATE, _T3_ARRIVAL_GATE_BEARER
            _T3_ARRIVAL_GATE_BEARER = "Bearer t3-minted-1"
            gate = _T3ArrivalGate(threads_n)
            _T3_ARRIVAL_GATE = gate

            failures: list[BaseException] = []
            barrier = _umue1_threading.Barrier(threads_n)

            def call() -> None:
                barrier.wait(timeout=10)
                try:
                    # 30s, not 5: the arrival gate may hold this call up to
                    # its own 15s timeout, and a client that gives up first
                    # never reaches the 401 path under test (hddw2 CRE pass).
                    hv._request("GET", "/v1/x", tenant="acme", timeout=30, body=None)
                except urllib.error.HTTPError:
                    pass  # every call 401s by construction; the COUNT is the assertion
                except BaseException as exc:  # noqa: BLE001 — surfaced below, never swallowed
                    failures.append(exc)

            threads = [_umue1_threading.Thread(target=call) for _ in range(threads_n)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)

            # Non-vacuity (hddw2 critic pass): timed_out is only set inside the
            # gate's wait, so a gate that never engaged (a path or bearer match
            # gone stale) would leave it False and this test would pass on
            # scheduling luck again. Every held request must have arrived.
            assert gate._count >= gate.n, (
                f"the arrival gate saw {gate._count} of {gate.n} stale-bearer "
                f"requests: they never reached it, so this run proved nothing "
                f"about concurrent 401s"
            )
            assert not gate.timed_out, (
                f"arrival gate timed out after {gate.timeout}s: only "
                f"{gate.arrived_at_timeout}/{threads_n} concurrent requests "
                f"carrying the cold-start-minted bearer arrived -- box too "
                f"loaded to produce genuine concurrency, or the cold-start "
                f"mint did not publish the predicted 't3-minted-1' token"
            )
            assert not failures, f"unexpected non-401 failures: {failures}"
            assert all(not t.is_alive() for t in threads), "a worker thread hung"
            assert _T3_MINT_CALLS == 2, (
                f"{threads_n} concurrent 401s must re-mint exactly TWICE "
                f"(one cold-start wave + one guarded-retry wave) -- saw "
                f"{_T3_MINT_CALLS}"
            )
        finally:
            _T3_ARRIVAL_GATE = None
            _T3_ARRIVAL_GATE_BEARER = None
            self._reset_manager()
            _t3_stop_server(server)

    def test_futility_clears_once_a_call_stops_returning_401(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The skip lasts exactly as long as the condition: once the
        server starts accepting the current bearer, the NEXT genuine 401
        (server flips back to always-401, e.g. a real out-of-band
        session staleness) must re-mint again, never staying stuck
        futile forever."""
        import urllib.error
        import nexus.db.http_vector_client as hv

        global _T3_ECHO_HEALED
        _t3_reset_fake_state()
        self._reset_manager()
        server, port = _t3_start_server()
        try:
            monkeypatch.setattr(hv, "_resolve_endpoint", lambda: (f"http://127.0.0.1:{port}", "static-tok"))
            monkeypatch.setattr(hv, "_wait_for_lease_republication", lambda: None)
            monkeypatch.setenv("NX_MINT_TOKEN", _T3_MINT_CREDENTIAL)

            with pytest.raises(urllib.error.HTTPError):
                hv._request("GET", "/v1/x", tenant="acme", timeout=5, body=None)
            after_first = _T3_MINT_CALLS
            assert after_first == 2, "the first 401 must attempt the cold-start mint + one guarded re-mint"

            with pytest.raises(urllib.error.HTTPError):
                hv._request("GET", "/v1/x", tenant="acme", timeout=5, body=None)
            assert _T3_MINT_CALLS == after_first, "a known-futile re-mint must decline, not fire again"

            # Server heals: accept ANY bearer from here on (models a real
            # session becoming valid again).
            _T3_ECHO_HEALED = True
            result = hv._request("GET", "/v1/x", tenant="acme", timeout=5, body=None)
            assert result == {"ok": True}

            # Server goes back to always-401 -- a GENUINE post-heal 401
            # (out-of-band staleness) must re-mint normally again.
            _T3_ECHO_HEALED = False
            with pytest.raises(urllib.error.HTTPError):
                hv._request("GET", "/v1/x", tenant="acme", timeout=5, body=None)
            assert _T3_MINT_CALLS == after_first + 1, "a genuine post-heal 401 must re-mint"
        finally:
            self._reset_manager()
            _t3_stop_server(server)

    def test_unconfigured_install_never_touches_the_guard(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """No mint_token configured -- persistent 401s propagate on every
        call exactly as before nexus-umue1, and no mint is ever attempted
        (there is nothing to guard)."""
        import urllib.error
        import nexus.db.http_vector_client as hv

        _t3_reset_fake_state()
        self._reset_manager()
        server, port = _t3_start_server()
        try:
            monkeypatch.setattr(hv, "_resolve_endpoint", lambda: (f"http://127.0.0.1:{port}", "static-tok"))
            monkeypatch.setattr(hv, "_wait_for_lease_republication", lambda: None)
            monkeypatch.delenv("NX_MINT_TOKEN", raising=False)

            for _ in range(3):
                with pytest.raises(urllib.error.HTTPError):
                    hv._request("GET", "/v1/x", tenant="acme", timeout=5, body=None)
            assert _T3_MINT_CALLS == 0
        finally:
            self._reset_manager()
            _t3_stop_server(server)

    def test_critical1_transient_futility_heals_within_the_window(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path,
    ) -> None:
        """Critic Critical 1 (nexus-umue1 review round 2, Sam's decision):
        a fresh re-mint that ALSO 401s (e.g. a transient rejection during
        a key rotation) must not leave every T3 call 401ing until the
        cached token's own natural TTL-refresh point -- it must heal
        within one futility window.

        WOULD FAIL against the pre-fix (unbounded-futile) code: without
        expiry, phase 2 would 401 forever regardless of how far the clock
        advances (mutation check (a) reproduces exactly this).
        """
        import urllib.error
        import nexus.db.http_vector_client as hv
        from nexus.db.data_token import DataTokenManager
        import nexus.db.data_token as dt_mod

        global _T3_REJECT_TOKEN, _T3_ECHO_HEALED
        _t3_reset_fake_state()
        self._reset_manager()
        server, port = _t3_start_server()
        clock = _FakeMonotonicClock()
        manager = DataTokenManager(
            clock=clock, mint_credential=lambda: _T3_MINT_CREDENTIAL, config_dir=tmp_path,
        )
        try:
            monkeypatch.setattr(hv, "_resolve_endpoint", lambda: (f"http://127.0.0.1:{port}", "static-tok"))
            monkeypatch.setattr(hv, "_wait_for_lease_republication", lambda: None)
            monkeypatch.setattr(dt_mod, "get_data_token_manager", lambda: manager)

            # Phase 1: a 401 whose guarded re-mint ALSO 401s -- marks the
            # key futile. (Cold-start mint #1 + guarded retry mint #2.)
            with pytest.raises(urllib.error.HTTPError):
                hv._request("GET", "/v1/x", tenant="acme", timeout=5, body=None)
            assert _T3_MINT_CALLS == 2

            # The token minted during phase 1's retry is now "revoked",
            # but the server is otherwise healthy again -- a DIFFERENT
            # fresh mint would be accepted, modeling the
            # transient-rejection shape exactly (distinct from a
            # persistently-401ing server).
            _T3_ECHO_HEALED = True
            _T3_REJECT_TOKEN = f"t3-minted-{_T3_MINT_CALLS}"

            # Phase 2: within the window, futile -- 401s WITHOUT reminting.
            with pytest.raises(urllib.error.HTTPError):
                hv._request("GET", "/v1/x", tenant="acme", timeout=5, body=None)
            assert _T3_MINT_CALLS == 2, "must not remint while the futility window is active"

            # Phase 3: past the window, one remint is allowed and heals.
            clock.advance(60.0)
            result = hv._request("GET", "/v1/x", tenant="acme", timeout=5, body=None)
            assert result == {"ok": True}
            assert _T3_MINT_CALLS == 3, "exactly one re-mint after the window elapses, and it heals"
        finally:
            _T3_REJECT_TOKEN = None
            _T3_ECHO_HEALED = False
            self._reset_manager()
            _t3_stop_server(server)


# ── nexus-ft04v.26 item 5: X-Nexus-Skipped-Collections client-side logging ──
#
# Engine half (bead nexus-ft04v.16 fix round 2, 0c97fc06e): a multi-
# collection fan-out read drops an unregistered collection instead of
# 422ing the whole request, and reports every dropped name back via the
# X-Nexus-Skipped-Collections response header (comma-separated, set only
# when non-empty). These tests pin the client-side half: the header is
# read (never a body field — the engine deliberately never wraps the
# bare-array response) and logged as a structlog warning, one per
# fan-out read route, and a route with no header set logs nothing.


def _wire_fake_opener(monkeypatch: pytest.MonkeyPatch, body, headers: dict[str, str] | None = None):
    """Route a real client call all the way through _request_once's real
    header-capture path (unlike this file's usual ``monkeypatch.setattr(
    "nexus.db.http_vector_client._post", ...)`` shortcut, which bypasses
    _request_once entirely and therefore never populates the thread-local
    _response_header_capture that _warn_skipped_collections reads)."""
    import nexus.db.http_vector_client as hv

    monkeypatch.setattr(hv, "_resolve_endpoint", lambda: ("http://svc", "static-tok"))
    stub = _StubDataTokenManager(None)
    monkeypatch.setattr("nexus.db.data_token.get_data_token_manager", lambda: stub)
    opener = _FakeOpener(body, headers)
    monkeypatch.setattr(hv, "_keepalive_opener", lambda: opener)
    return opener


class TestSkippedCollectionsHeaderLogging:
    def test_search_logs_a_warning_when_the_header_is_present(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Neutral model tokens on purpose (RDR-109 mode lint): opaque
        data for the thread-local header-capture logging path (a fake
        HTTP response header); no embedder runs, no credential is read."""
        from structlog.testing import capture_logs

        _wire_fake_opener(
            monkeypatch, [],
            headers={"X-Nexus-Skipped-Collections": "docs__ghost__model-ctx__v1,code__gone__model-code__v1"},
        )
        client = HttpVectorClient()
        with capture_logs() as logs:
            client.search("q", ["docs__ghost__model-ctx__v1", "code__gone__model-code__v1", "docs__live__model-ctx__v1"], sensitivity="include")
        events = [e for e in logs if e["event"] == "vector_read_skipped_unregistered_collections"]
        assert len(events) == 1
        assert events[0]["route"] == "search"
        assert events[0]["skipped"] == ["docs__ghost__model-ctx__v1", "code__gone__model-code__v1"]
        assert events[0]["requested"] == [
            "docs__ghost__model-ctx__v1", "code__gone__model-code__v1", "docs__live__model-ctx__v1",
        ]

    def test_search_logs_nothing_when_the_header_is_absent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Neutral model token on purpose (RDR-109 mode lint): same
        reason as the sibling test above."""
        from structlog.testing import capture_logs

        _wire_fake_opener(monkeypatch, [])
        client = HttpVectorClient()
        with capture_logs() as logs:
            client.search("q", ["docs__live__model-ctx__v1"], sensitivity="include")
        events = [e for e in logs if e["event"] == "vector_read_skipped_unregistered_collections"]
        assert events == []

    def test_search_metadata_scoped_logs_a_warning_when_the_header_is_present(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Neutral model token on purpose (RDR-109 mode lint): same
        reason as the sibling test above."""
        from structlog.testing import capture_logs

        _wire_fake_opener(
            monkeypatch, [],
            headers={"X-Nexus-Skipped-Collections": "docs__ghost__model-ctx__v1"},
        )
        client = HttpVectorClient()
        with capture_logs() as logs:
            client.search_metadata_scoped("q", ["docs__ghost__model-ctx__v1", "docs__live__model-ctx__v1"], sensitivity="include")
        events = [e for e in logs if e["event"] == "vector_read_skipped_unregistered_collections"]
        assert len(events) == 1
        assert events[0]["route"] == "search_metadata_scoped"
        assert events[0]["skipped"] == ["docs__ghost__model-ctx__v1"]

    def test_search_graph_hop_logs_a_warning_when_the_header_is_present(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Neutral model token on purpose (RDR-109 mode lint): same
        reason as the sibling test above."""
        from structlog.testing import capture_logs

        _wire_fake_opener(
            monkeypatch, [],
            headers={"X-Nexus-Skipped-Collections": "docs__ghost__model-ctx__v1"},
        )
        client = HttpVectorClient()
        with capture_logs() as logs:
            client.search_graph_hop("q", ["1.1"], ["docs__ghost__model-ctx__v1", "docs__live__model-ctx__v1"], sensitivity="include")
        events = [e for e in logs if e["event"] == "vector_read_skipped_unregistered_collections"]
        assert len(events) == 1
        assert events[0]["route"] == "search_graph_hop"
        assert events[0]["skipped"] == ["docs__ghost__model-ctx__v1"]

    def test_search_aspect_scoped_logs_a_warning_when_the_header_is_present(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Neutral model token on purpose (RDR-109 mode lint): same
        reason as the sibling test above."""
        from structlog.testing import capture_logs

        _wire_fake_opener(
            monkeypatch, [],
            headers={"X-Nexus-Skipped-Collections": "docs__ghost__model-ctx__v1"},
        )
        client = HttpVectorClient()
        with capture_logs() as logs:
            client.search_aspect_scoped("q", ["docs__ghost__model-ctx__v1", "docs__live__model-ctx__v1"], sensitivity="include")
        events = [e for e in logs if e["event"] == "vector_read_skipped_unregistered_collections"]
        assert len(events) == 1
        assert events[0]["route"] == "search_aspect_scoped"
        assert events[0]["skipped"] == ["docs__ghost__model-ctx__v1"]

    def test_hybrid_search_logs_a_warning_under_its_own_route_label(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """RDR-217 P2.2 (bead nexus-lqo4p.7): the label names the route the
        caller actually asked for, not "search".

        THIS ASSERTION HAS TO LIVE HERE rather than beside hybrid_search's
        body tests in ``tests/db/test_http_vector_client_hybrid.py``. That
        file fakes the module-global ``_post``, which — per
        ``_wire_fake_opener``'s own docstring above — bypasses
        ``_request_once`` and therefore never populates the thread-local
        ``_response_header_capture`` that ``_warn_skipped_collections``
        reads. A ``capture_logs`` assertion there would pass while the
        behaviour was absent, which is this RDR's own failure shape
        reproduced inside the test written to prevent it. Measured during the
        P2.1 review: mutating the method to pass "search" left all six tests
        in that file green.

        Neutral model tokens on purpose (RDR-109 mode lint): same reason as
        the sibling tests above.
        """
        from structlog.testing import capture_logs

        _wire_fake_opener(
            monkeypatch, [],
            headers={"X-Nexus-Skipped-Collections": "docs__ghost__model-ctx__v1"},
        )
        client = HttpVectorClient()
        with capture_logs() as logs:
            client.hybrid_search("q", ["docs__ghost__model-ctx__v1", "docs__live__model-ctx__v1"], sensitivity="include")
        events = [e for e in logs if e["event"] == "vector_read_skipped_unregistered_collections"]
        assert len(events) == 1
        assert events[0]["route"] == "hybrid_search"
        assert events[0]["skipped"] == ["docs__ghost__model-ctx__v1"]

    def test_a_later_unrelated_call_does_not_see_a_stale_header(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Pop-not-peek: the thread-local clears itself after each read, so
        a second call issued with no header present must not replay the
        FIRST call's skip.

        Neutral model tokens on purpose (RDR-109 mode lint): same reason
        as the sibling tests above.
        """
        from structlog.testing import capture_logs
        import nexus.db.http_vector_client as hv

        monkeypatch.setattr(hv, "_resolve_endpoint", lambda: ("http://svc", "static-tok"))
        stub = _StubDataTokenManager(None)
        monkeypatch.setattr("nexus.db.data_token.get_data_token_manager", lambda: stub)
        opener = _FakeOpener([], {"X-Nexus-Skipped-Collections": "docs__ghost__model-ctx__v1"})
        monkeypatch.setattr(hv, "_keepalive_opener", lambda: opener)
        client = HttpVectorClient()
        client.search("q", ["docs__ghost__model-ctx__v1"], sensitivity="include")  # primes the thread-local

        opener._headers = None  # second call's real response carries no header
        with capture_logs() as logs:
            client.search("q", ["docs__live__model-ctx__v1"], sensitivity="include")
        events = [e for e in logs if e["event"] == "vector_read_skipped_unregistered_collections"]
        assert events == []


class TestSingleCollectionUnregistered422IsActionable:
    """RDR-204 Phase 3 item 5's other half (wire-contract entry 0c97fc06e,
    docs/wire-contract-pending.md): a read addressed at a SINGLE
    unregistered collection (no fan-out to drop from) answers 422
    (UnregisteredCollectionException) — already rendered as an actionable
    VectorServiceError by _post's existing HTTPError handling (the
    detail-field passthrough this module has carried since RDR-195,
    nexus-kmtlp.11), unchanged by this bead. This test makes that claim
    non-vacuous rather than asserted in prose only — no code change
    accompanies it."""

    def test_single_collection_422_renders_the_engine_detail(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Neutral model token on purpose (RDR-109 mode lint): the
        engine's error body is a canned string this test constructs
        itself; no embedder or credential path is exercised."""
        import urllib.error
        import io
        import json as _json
        import nexus.db.http_vector_client as hv

        body = _json.dumps({
            "error": "collection 'docs__ghost__model-ctx__v1' is not registered",
            "detail": "register it first via POST /v1/catalog/collections/upsert",
        }).encode()

        def _raise(*a, **k):
            raise urllib.error.HTTPError(
                url="http://svc/v1/vectors/search", code=422, msg="Unprocessable",
                hdrs={}, fp=io.BytesIO(body),
            )
        monkeypatch.setattr(hv, "_request", _raise)

        client = HttpVectorClient()
        with pytest.raises(VectorServiceError) as excinfo:
            client.search("q", ["docs__ghost__model-ctx__v1"], sensitivity="include")
        msg = str(excinfo.value)
        assert "docs__ghost__model-ctx__v1" in msg
        assert "is not registered" in msg
        assert "register it first" in msg
        assert excinfo.value.code == 422


class TestUpdateChunksMissing:
    """``HttpVectorClient.update_chunks``'s reading of the engine's ``missing`` field
    (nexus-5xn3k.5, memo §3.6). These were pinned through ``doc_indexer._upsert_skip_reembed``,
    which RDR-223 (nexus-z0o2p.15) removed; the behavior is still live for the four remaining
    callers (the two streaming post-passes, ``indexer.py``, ``T3Database``), so the pins moved
    here, onto the method itself.

    Contract: the union of ``missing`` across pages when EVERY page reported the field; ``None``
    (cannot tell, never "zero misses") when ANY page omitted it; a non-empty union logs
    ``update_chunks_missing_reported`` whatever the caller does with the return; an omission logs
    ``update_chunks_missing_unreported`` once per process."""

    def _pages(self, monkeypatch, schedule: list[dict], *, page_size: int = 2) -> list[dict]:
        """Answer the Nth ``update-metadata`` call with ``schedule[N]``; return the bodies sent."""
        from nexus.db.limits import ServiceLimits

        sent: list[dict] = []

        def fake_post(path, body, **_kw):
            assert path == "/v1/vectors/update-metadata"
            sent.append(body)
            return schedule[len(sent) - 1]

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        monkeypatch.setattr("nexus.db.limits.QUOTAS", ServiceLimits(MAX_RECORDS_PER_WRITE=page_size))
        return sent

    def test_a_mixed_page_omission_makes_the_whole_call_unknown(self, monkeypatch):
        """4 ids, 2 per page. Page 1 reports (and names both ids missing), page 2 omits the field.
        OR-accumulating "did any page report it" would return page 1's ids as if page 2 were clean;
        the answer is ``None`` for the whole call, so the caller cannot mistake it for a report."""
        sent = self._pages(monkeypatch, [{"updated": 0, "missing": ["a", "b"]}, {"updated": 2}])
        got = HttpVectorClient().update_chunks(
            "col", ["a", "b", "c", "d"], [{"n": i} for i in range(4)])
        assert len(sent) == 2, "non-vacuity: the call really was two pages"
        assert got is None

    def test_every_page_reporting_returns_the_union(self, monkeypatch):
        """The inverse control: both pages report (one of them an empty list), so the union is
        trusted and returned, and no cannot-tell warning fires."""
        from structlog.testing import capture_logs

        self._pages(monkeypatch, [{"updated": 0, "missing": ["a", "b"]}, {"updated": 2, "missing": []}])
        with capture_logs() as logs:
            got = HttpVectorClient().update_chunks(
                "col", ["a", "b", "c", "d"], [{"n": i} for i in range(4)])
        assert got == ["a", "b"]
        assert not [e for e in logs if e["event"] == "update_chunks_missing_unreported"]

    def test_an_empty_report_is_zero_misses_and_logs_nothing(self, monkeypatch):
        from structlog.testing import capture_logs

        self._pages(monkeypatch, [{"updated": 1, "missing": []}])
        with capture_logs() as logs:
            got = HttpVectorClient().update_chunks("col", ["a"], [{"n": 1}])
        assert got == []
        assert not [e for e in logs if e["event"].startswith("update_chunks_missing")]

    def test_a_reported_miss_is_logged_even_when_the_caller_ignores_the_return(self, monkeypatch):
        """The signal comes from inside ``update_chunks``, so it reaches callers that do nothing
        with the return value."""
        from structlog.testing import capture_logs

        self._pages(monkeypatch, [{"updated": 1, "missing": ["stale-id"]}])
        with capture_logs() as logs:
            HttpVectorClient().update_chunks("col", ["stale-id", "fresh-id"], [{"a": 1}, {"b": 2}])
        reported = [e for e in logs if e["event"] == "update_chunks_missing_reported"]
        assert len(reported) == 1, f"expected exactly one, got: {logs}"
        assert reported[0]["log_level"] == "warning"
        assert reported[0]["count"] == 1 and reported[0]["total"] == 2

    def test_the_unreported_warning_is_once_per_process(self, monkeypatch):
        """Two calls against an engine that omits ``missing`` emit one WARNING; the second echoes at
        DEBUG. Without the throttle a full-repo reindex against a pre-fence engine would drown the
        rarer ``update_chunks_missing_reported`` signal."""
        from structlog.testing import capture_logs

        self._pages(monkeypatch, [{"updated": 0}, {"updated": 0}], page_size=300)
        client = HttpVectorClient()
        with capture_logs() as logs:
            client.update_chunks("col", ["a"], [{"x": 1}])
            client.update_chunks("col", ["b"], [{"y": 2}])
        unreported = [e for e in logs if e["event"] == "update_chunks_missing_unreported"]
        assert [e["log_level"] for e in unreported] == ["warning", "debug"], unreported


# ── nexus-40fjk: EPIPE is a restart signature ────────────────────────────────

class TestBrokenPipeIsARestartSignature:
    """A request written after the restarting service's RST fails with EPIPE, not ECONNRESET
    (tests/_epipe_server.py says how the EPIPE is ordered on macOS and Linux). It takes the same
    single idempotent retry as a reset."""

    def test_broken_pipe_is_classified_retryable(self) -> None:
        import urllib.error

        from nexus.db.http_vector_client import _is_retryable_endpoint_error

        assert _is_retryable_endpoint_error(BrokenPipeError(32, "Broken pipe"))
        assert _is_retryable_endpoint_error(urllib.error.URLError(BrokenPipeError(32, "Broken pipe")))

    def test_the_harness_leaves_a_connection_to_any_other_port_alone(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # A foreign connection in the same process (another test's thread, an unrelated client) must
        # neither take the armed slot nor wait on this server's RST.
        import http.client
        import socket

        from tests._epipe_server import order_rst_before_the_first_write, resetting_server

        with resetting_server() as server, socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen(1)
            order_rst_before_the_first_write(monkeypatch, server)
            conn = http.client.HTTPConnection("127.0.0.1", other.getsockname()[1], timeout=2)
            try:
                conn.connect()  # would raise on the harness's 5 s select if it touched this one
                assert conn.sock is not None
                assert server.accepted == 0
            finally:
                conn.close()

    @skip_on_windows
    def test_a_write_after_the_rst_is_retried_once_and_the_second_attempt_succeeds(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import nexus.db.http_vector_client as hvc
        from tests._epipe_server import (
            order_rst_before_the_first_write,
            record_transport_reasons,
            resetting_server,
        )

        rows = [{"name": "knowledge__x__minilm__v1", "count": 3}]
        with resetting_server(reset_first=1, payload=rows) as server:
            order_rst_before_the_first_write(monkeypatch, server)
            reasons = record_transport_reasons(monkeypatch)
            monkeypatch.setattr(hvc, "_resolve_endpoint", lambda: (server.base_url, "tok"))
            monkeypatch.setattr(hvc, "_wait_for_lease_republication", lambda: None)
            hvc.reset_http_vector_client_for_tests()
            try:
                assert hvc._get("/v1/vectors/stats") == rows
            finally:
                hvc.reset_http_vector_client_for_tests()
            # Non-vacuity: the first attempt failed with EPIPE (not ECONNRESET), and was the only
            # one retried; the retry reached the server and was answered.
            assert reasons == [BrokenPipeError]
            assert (server.accepted, server.answered) == (2, 1)
