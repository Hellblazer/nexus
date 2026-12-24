# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""nexus-lyfv5: no HTTP client sends a write again when the reply was lost, and every read still is.

A connection that drops after the request left does not say whether the engine applied it. Sending a write
again can apply it twice, or undo what another writer did in between. A refused connection reached no engine
and is still resent.

One real socket server takes each request, records it and drops the connection without a reply.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest

import nexus.db.http_vector_client as hvc
from nexus.catalog.http_catalog_client import HttpCatalogClient
from nexus.db.http_pipeline_client import HttpPipelineDB
from nexus.db.t2.http_aspect_queue import HttpAspectQueue
from nexus.db.t2.http_centroid_store import HttpCentroidStore
from nexus.db.t2.http_chash_index import HttpChashIndex
from nexus.db.t2.http_document_aspects_store import HttpDocumentAspectsStore
from nexus.db.t2.http_document_highlights_store import HttpDocumentHighlightsStore
from nexus.db.t2.http_memory_store import HttpMemoryStore
from nexus.db.t2.http_plan_library import HttpPlanLibrary
from nexus.db.t2.http_taxonomy_store import HttpTaxonomyStore
from nexus.db.t2.http_telemetry_store import HttpTelemetryStore
from nexus.db.t2.http_tuple_store import HttpTupleStore
from nexus.upgrade_ladder.http_store import HttpLadderStore


class _LostReply(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's names
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append(f"{self.command} {self.path.split('?')[0]}")  # type: ignore[attr-defined]
        self.close_connection = True  # no reply at all: the client meets a dropped connection after sending

    do_GET = do_DELETE = do_POST  # noqa: N815

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[ThreadingHTTPServer]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _LostReply)
    httpd.seen = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _url(httpd: ThreadingHTTPServer) -> str:
    return f"http://127.0.0.1:{httpd.server_address[1]}"


@pytest.fixture
def endpoint(server: ThreadingHTTPServer, monkeypatch: pytest.MonkeyPatch) -> Iterator[ThreadingHTTPServer]:
    """The server named by the environment, so a client resolves it (a pinned one refuses to resend at all)."""
    monkeypatch.setenv("NX_SERVICE_URL", _url(server))
    monkeypatch.setenv("NX_SERVICE_TOKEN", "t")
    hvc._invalidate_endpoint()
    try:
        yield server
    finally:
        hvc._invalidate_endpoint()


# (store, one write through its public method, the route that write sends)
_STORE_WRITES: list[tuple[type, Callable[[Any], object], str]] = [
    (HttpMemoryStore, lambda s: s.delete("p", "t"), "DELETE /v1/memory/delete"),
    (HttpPlanLibrary, lambda s: s.increment_run_started(1), "POST /v1/plans/metrics/run_start"),
    (HttpTelemetryStore, lambda s: s.log_relevance("q", "c", "a"), "POST /v1/telemetry/relevance/log"),
    (HttpTaxonomyStore, lambda s: s.rename_topic(1, "x"), "POST /v1/taxonomy/topics/rename"),
    (HttpCentroidStore, lambda s: s.delete_ids("c", [1]), "POST /v1/taxonomy/centroids/delete"),
    (HttpChashIndex, lambda s: s.upsert(chash="a" * 64, collection="c"), "POST /v1/chash/upsert"),
    (HttpDocumentAspectsStore, lambda s: s.delete("c", "p"), "POST /v1/aspects/delete"),
    (HttpDocumentHighlightsStore, lambda s: s.delete("1.1.1"), "POST /v1/aspects/highlights/delete"),
    (HttpTupleStore, lambda s: s.ack("claim", "me"), "POST /v1/tuples/ack"),
    (HttpCatalogClient, lambda s: s.links_same_content(["1.1.1"]), "POST /v1/catalog/links/same_content"),
    (HttpPipelineDB, lambda s: s.delete_pipeline_data_for_collection("c"), "POST /v1/pipeline/delete_collection"),
    (HttpLadderStore, lambda s: s._post("/v1/ladder/record", {}), "POST /v1/ladder/record"),  # noqa: SLF001
    (HttpAspectQueue, lambda s: s._post("/v1/tuples/out", {}), "POST /v1/tuples/out"),  # noqa: SLF001
]


@pytest.mark.parametrize(("cls", "write", "route"), _STORE_WRITES, ids=[c.__name__ for c, _, _ in _STORE_WRITES])
def test_a_t2_store_write_is_sent_once(
    endpoint: ThreadingHTTPServer, cls: type, write: Callable[[Any], object], route: str,
) -> None:
    store = cls()

    with pytest.raises(httpx.RemoteProtocolError):
        write(store)

    assert endpoint.seen == [route]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("cls", "read", "route"),
    [
        (HttpMemoryStore, lambda s: s._get("/v1/memory/get"), "GET /v1/memory/get"),  # noqa: SLF001
        (HttpCatalogClient, lambda s: s._post("/docs/chunk-counts", {}, mutates=False),  # noqa: SLF001
         "POST /v1/catalog/docs/chunk-counts"),
        (HttpTupleStore, lambda s: s._post("/rd", {}, mutates=False), "POST /v1/tuples/rd"),  # noqa: SLF001
    ],
    ids=["get", "read-shaped POST", "tuple read"],
)
def test_a_t2_read_is_still_resent(
    endpoint: ThreadingHTTPServer, cls: type, read: Callable[[Any], object], route: str,
) -> None:
    store = cls()

    with pytest.raises(httpx.RemoteProtocolError):
        read(store)

    assert endpoint.seen == [route, route]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "path",
    [
        "/v1/vectors/update-metadata",
        "/v1/vectors/store-delete",
        "/v1/vectors/reembed/jobs",
        "/v1/vectors/reembed/jobs/j/resume",
        "/v1/vectors/gc/quarantine-orphans",
        "/v1/admin/chunk-keys/sweep",
        "/v1/admin/chunk-keys/sweep/jobs/j/cancel",
        "/v1/admin/chunk-keys/add-constraints",
        "/v1/admin/chunk-keys/validate-constraints",
    ],
)
def test_a_vector_write_is_sent_once(endpoint: ThreadingHTTPServer, path: str) -> None:
    with pytest.raises(Exception) as caught:  # noqa: PT011 — the type depends on the endpoint's posture
        hvc._post(path, {})

    assert endpoint.seen == [f"POST {path}"], caught.value  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "path",
    ["/v1/vectors/search", "/v1/vectors/get", "/v1/vectors/reembed/plan", "/v1/vectors/upsert-chunks"],
    ids=["search", "get", "reembed plan", "upsert-chunks (content-addressed)"],
)
def test_a_vector_read_and_a_content_addressed_upsert_are_still_resent(
    endpoint: ThreadingHTTPServer, path: str,
) -> None:
    with pytest.raises(Exception) as caught:  # noqa: PT011 — the type depends on the endpoint's posture
        hvc._post(path, {})

    assert endpoint.seen == [f"POST {path}"] * 2, caught.value  # type: ignore[attr-defined]


def test_a_vector_get_under_an_admin_route_is_still_resent(endpoint: ThreadingHTTPServer) -> None:
    with pytest.raises(Exception) as caught:  # noqa: PT011 — the type depends on the endpoint's posture
        hvc._get("/v1/admin/chunk-keys/sweep/jobs/j")

    assert endpoint.seen == ["GET /v1/admin/chunk-keys/sweep/jobs/j"] * 2, caught.value  # type: ignore[attr-defined]
