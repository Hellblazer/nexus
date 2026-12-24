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
import nexus.db.pooled_http as pooled_http
from nexus.catalog.http_catalog_client import HttpCatalogClient
from nexus.db.http_pipeline_client import HttpPipelineDB
from nexus.db.http_scratch_store import HttpScratchStore
from nexus.db.t2._refreshable_client import _SHARED_CLIENT_LIMITS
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


class _AnswersSearch(_LostReply):
    """Answers search on a connection it keeps open, then drops whatever comes next on it."""

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/v1/vectors/search":
            super().do_POST()
            return
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append(f"POST {self.path}")  # type: ignore[attr-defined]
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


@pytest.fixture
def server(request: pytest.FixtureRequest) -> Iterator[ThreadingHTTPServer]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), getattr(request, "param", _LostReply))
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


def _search_then(path: str) -> None:
    """A search that leaves its connection in the pool, then the call under test, which takes that connection."""
    pooled_http.reset_pool()
    hvc._post("/v1/vectors/search", {})
    assert pooled_http.idle_connection_count() == 1
    with pytest.raises(Exception):  # noqa: B017, PT011 — the type depends on the endpoint's posture
        hvc._post(path, {})


@pytest.mark.parametrize("server", [_AnswersSearch], indirect=True)
@pytest.mark.parametrize(
    "path",
    [
        "/v1/vectors/update-metadata",
        "/v1/vectors/reembed/jobs",
        "/v1/vectors/reembed/jobs/j/resume",
        "/v1/admin/chunk-keys/add-constraints",
    ],
)
def test_a_vector_write_after_a_read_is_not_replayed_by_the_pooled_transport(
    endpoint: ThreadingHTTPServer, path: str,
) -> None:
    _search_then(path)

    assert endpoint.seen == ["POST /v1/vectors/search", f"POST {path}"]  # type: ignore[attr-defined]


@pytest.mark.parametrize("server", [_AnswersSearch], indirect=True)
def test_the_pooled_transport_does_replay_a_read_on_that_connection(endpoint: ThreadingHTTPServer) -> None:
    """The control for the test above: on the pooled connection a read goes three times, the transport's
    replay and then the client's own resend."""
    _search_then("/v1/vectors/get")

    assert endpoint.seen[1:] == ["POST /v1/vectors/get"] * 3  # type: ignore[attr-defined]


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ConnectTimeout])
@pytest.mark.parametrize(
    ("write", "method"),
    [
        (lambda s: s._post("/v1/memory/put", {}), "POST"),  # noqa: SLF001
        (lambda s: s._delete("/v1/memory/delete"), "DELETE"),  # noqa: SLF001
    ],
    ids=["post", "delete"],
)
def test_a_t2_write_is_resent_when_the_connect_never_happened(
    endpoint: ThreadingHTTPServer, monkeypatch: pytest.MonkeyPatch, failure: type[Exception],
    write: Callable[[Any], object], method: str,
) -> None:
    store = HttpMemoryStore()
    calls: list[str] = []

    def _fails_once(sent: str, path: str, **kwargs: Any) -> dict[str, bool]:
        calls.append(sent)
        if len(calls) == 1:
            raise failure("no connection")
        return {"ok": True}

    monkeypatch.setattr(store, "_request_once", _fails_once)

    assert write(store) == {"ok": True}
    assert calls == [method, method]


def test_a_pooled_t2_connection_is_given_up_before_the_engine_closes_it() -> None:
    """A write is no longer resent, so one sent on a connection the engine is closing is lost to the caller.
    The engine (a JDK HttpServer) reaps an idle connection after 30 s."""
    assert _SHARED_CLIENT_LIMITS.keepalive_expiry == pooled_http.MAX_IDLE_SECONDS
    assert _SHARED_CLIENT_LIMITS.keepalive_expiry < 30.0


def _scratch_after_a_401(monkeypatch: pytest.MonkeyPatch, rung: str, failure: Exception) -> HttpScratchStore:
    """A scratch store whose first send is refused with a 401 and whose retry, on the named rung of the 401
    ladder, ends in *failure*."""
    store = HttpScratchStore.__new__(HttpScratchStore)  # no endpoint resolution: every send is faked
    store._base_url = "http://127.0.0.1:1"
    store._session_token = "old"
    sends: list[str] = []

    def _send(path: str, **kwargs: Any) -> httpx.Response:
        sends.append(path)
        if len(sends) == 1:
            return httpx.Response(401, request=httpx.Request("POST", store._base_url + path))
        raise failure

    monkeypatch.setattr(store, "_send", _send)
    monkeypatch.setattr(store, "_authorized_headers", lambda payload, write=True: {"Authorization": "Bearer x"})
    fresh = {"Authorization": "Bearer y"} if rung == "identity-token" else None
    monkeypatch.setattr("nexus.db.http_scratch_store.retry_headers_after_401", lambda headers, path: fresh)
    monkeypatch.setattr(store, "_refresh_session_token_from_lease", lambda sent: rung == "token-refresh")
    monkeypatch.setattr(store, "_remint_data_token_and_rebuild", lambda auth: False)
    monkeypatch.setattr(store, "_recover_borrowed_session", lambda sent: rung == "session-recovery")
    return store


_RUNGS = ["identity-token", "token-refresh", "session-recovery"]


@pytest.mark.parametrize("rung", _RUNGS)
def test_a_scratch_write_lost_on_a_401_retry_says_the_outcome_is_unknown(
    monkeypatch: pytest.MonkeyPatch, rung: str,
) -> None:
    store = _scratch_after_a_401(monkeypatch, rung, httpx.ReadError("the reply was lost"))

    with pytest.raises(RuntimeError, match=f"outcome unknown on {rung} retry /v1/t1/put"):
        store._post("/v1/t1/put", {})


@pytest.mark.parametrize("rung", _RUNGS)
def test_a_scratch_read_lost_on_a_401_retry_is_a_network_error(monkeypatch: pytest.MonkeyPatch, rung: str) -> None:
    store = _scratch_after_a_401(monkeypatch, rung, httpx.ReadError("the reply was lost"))

    with pytest.raises(RuntimeError, match=f"network error on {rung} retry /v1/t1/list"):
        store._post("/v1/t1/list", {}, mutates=False)


@pytest.mark.parametrize("never_sent", [httpx.ConnectError, httpx.PoolTimeout, httpx.ProxyError, httpx.UnsupportedProtocol])
def test_a_scratch_write_that_never_left_is_not_an_unknown_outcome(
    monkeypatch: pytest.MonkeyPatch, never_sent: type[Exception],
) -> None:
    store = HttpScratchStore.__new__(HttpScratchStore)
    store._base_url = "http://127.0.0.1:1"
    store._session_token = ""

    def _send(path: str, **kwargs: Any) -> httpx.Response:
        raise never_sent("never left")

    monkeypatch.setattr(store, "_send", _send)
    monkeypatch.setattr(store, "_authorized_headers", lambda payload, write=True: {"Authorization": "Bearer x"})
    monkeypatch.setattr(store, "_rebind_from_lease", lambda: False)

    with pytest.raises(RuntimeError) as caught:
        store._post("/v1/t1/put", {})

    assert "outcome unknown" not in str(caught.value)
