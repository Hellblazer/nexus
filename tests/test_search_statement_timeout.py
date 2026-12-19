# SPDX-License-Identifier: AGPL-3.0-or-later
"""The engine's search statement timeout (503, ``reason`` ``search_statement_timeout``), as the vector client reads it.

A search over many collections is one SQL statement under the engine's per-statement bound (30 s by default). When it runs
past the bound the engine answers 503 with the reason, ``bound_ms``, ``collection_count``, ``route`` and a ``Retry-After``.
Sending the same request again runs the same statement to the same bound, so the client raises a typed error at once:
the gateway ladder (2/5/10 s) does not resend it and no machine-wide gateway hold is recorded for it.

Asserted against a real local HTTP server on port 0, through ``HttpVectorClient.search``.
"""
from __future__ import annotations

import http.server
import io
import json
import threading
import urllib.error

import pytest

from nexus.db import gateway_hold
from nexus.db import http_vector_client as hvc
from nexus.db.engine_reasons import SEARCH_FANOUT_EXHAUSTED_REASON, SEARCH_STATEMENT_TIMEOUT_REASON
from nexus.db.http_vector_client import VectorServiceError
from tests._module_seam import module_time

_TIMEOUT_BODY = {
    "error": "search ran past the statement timeout",
    "reason": "search_statement_timeout",
    "bound_ms": 30000,
    "collection_count": 41,
    "route": "plain_search",
}


@pytest.fixture
def server():
    """A real HTTP server answering every POST with the engine's statement-timeout 503; ``seen`` records each request path."""
    seen: list[str] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — stdlib callback name
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            seen.append(self.path)
            payload = json.dumps(_TIMEOUT_BODY).encode()
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Retry-After", "7")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_a: object) -> None:
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd, seen
    httpd.shutdown()
    httpd.server_close()


def test_a_statement_timeout_is_one_request_no_hold_and_a_typed_error(server, monkeypatch, tmp_path) -> None:
    httpd, seen = server
    host, port = httpd.server_address[0], httpd.server_address[1]
    monkeypatch.setattr(hvc, "_resolve_endpoint", lambda: (f"http://{host}:{port}", "tok"))
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    sleeps: list[float] = []
    module_time(monkeypatch, hvc).sleep = sleeps.append

    with pytest.raises(hvc.SearchStatementTimeout) as caught:
        hvc.HttpVectorClient().search("q", ["code__c0__voyage-code-3__v1"], sensitivity="include")

    exc = caught.value
    assert isinstance(exc, VectorServiceError), "every handler written for VectorServiceError keeps working"
    assert (exc.code, exc.reason) == (503, SEARCH_STATEMENT_TIMEOUT_REASON)
    assert (exc.bound_ms, exc.collection_count, exc.route) == (30000, 41, "plain_search")
    assert seen == ["/v1/vectors/search"], "the 2/5/10 s gateway ladder must not resend a statement that already hit its bound"
    assert sleeps == [], "no gateway backoff sleep"
    assert not (tmp_path / gateway_hold.HOLD_FILENAME).exists(), "one slow search must not hold every client on the machine"
    assert "dim" not in str(exc).lower(), "the search's dimension-mismatch classifier reads the text for 'dim'"


def test_a_timeout_body_missing_its_detail_fields_is_still_the_typed_error(monkeypatch, tmp_path) -> None:
    """An engine that sends the reason with none of the detail fields still gets the typed error, with the fields None."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    calls: list[int] = []

    def fake_once(*_a, **_k):
        calls.append(1)
        raise urllib.error.HTTPError(
            url="http://svc/v1/vectors/search", code=503, msg="x", hdrs={},
            fp=io.BytesIO(b'{"error":"slow","reason":"search_statement_timeout"}'),
        )

    monkeypatch.setattr(hvc, "_request_once", fake_once)
    module_time(monkeypatch, hvc).sleep = lambda _s: None

    with pytest.raises(hvc.SearchStatementTimeout) as caught:
        hvc._post("/v1/vectors/search", {"query": "q"})

    assert (caught.value.bound_ms, caught.value.collection_count, caught.value.route) == (None, None, None)
    assert len(calls) == 1


def test_an_edge_503_is_still_resent_and_still_holds(monkeypatch, tmp_path) -> None:
    """Control: only the typed reason is exempt; a 503 with no engine reason keeps the gateway ladder and the shared hold."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    calls: list[int] = []

    def fake_once(*_a, **_k):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError(
                url="http://svc/v1/vectors/search", code=503, msg="x", hdrs={},
                fp=io.BytesIO(b"<html>503 Service Temporarily Unavailable</html>"),
            )
        return []

    monkeypatch.setattr(hvc, "_request_once", fake_once)
    module_time(monkeypatch, hvc).sleep = lambda _s: None

    assert hvc._post("/v1/vectors/search", {"query": "q"}) == []
    assert len(calls) == 2
    assert (tmp_path / gateway_hold.HOLD_FILENAME).exists()


def test_the_shared_hold_ignores_a_statement_timeout_reason(tmp_path, monkeypatch) -> None:
    """The T2/catalog clients record 503s through the same call; the reason is about one request, not the edge."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    slept = gateway_hold.record_503(2.0, retry_after=None, url="https://api.example.com", reason=SEARCH_STATEMENT_TIMEOUT_REASON)
    assert slept == 2.0
    assert not (tmp_path / gateway_hold.HOLD_FILENAME).exists()


# ── search_fanout_exhausted (RDR-270 D1): retryable, but resent once, and never a shared hold ──────────────────────────

_FANOUT_BODY = {
    "error": "the search ran out of fan-out before every collection finished; no partial page is served, retry",
    "reason": "search_fanout_exhausted",
    "collection_count": 3,
    "route": "partitioned:3",
    "collections": ["code__c1__voyage-code-3__v1", "code__c2__voyage-code-3__v1"],
    "cut": "fanout_budget",
    "bound_ms": 20000,
}


def _fanout_error(body: dict | None = None, retry_after: str | None = "7") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="http://svc/v1/vectors/search", code=503, msg="x", hdrs={"Retry-After": retry_after} if retry_after else {},
        fp=io.BytesIO(json.dumps(_FANOUT_BODY if body is None else body).encode()),
    )


def test_a_fanout_503_is_resent_once_paced_by_retry_after_holds_no_one_and_is_typed(monkeypatch, tmp_path) -> None:
    """Every attempt answers search_fanout_exhausted. One resend, at the engine's Retry-After (7 s beats the 2 s step),
    then the typed error: the 2/5/10 s ladder would spend four fan-out budgets (up to ~80 s) on a deterministically slow search."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    calls: list[int] = []

    def fake_once(*_a, **_k):
        calls.append(1)
        raise _fanout_error()

    monkeypatch.setattr(hvc, "_request_once", fake_once)
    sleeps: list[float] = []
    module_time(monkeypatch, hvc).sleep = sleeps.append

    with pytest.raises(hvc.SearchFanoutExhausted) as caught:
        hvc._post("/v1/vectors/search", {"query": "q"})

    exc = caught.value
    assert isinstance(exc, VectorServiceError), "every handler written for VectorServiceError keeps working"
    assert not isinstance(exc, hvc.SearchStatementTimeout), "a sibling, not a subclass: the two are handled differently"
    assert (exc.code, exc.reason) == (503, SEARCH_FANOUT_EXHAUSTED_REASON)
    assert (exc.cut, exc.bound_ms, exc.collection_count, exc.route) == ("fanout_budget", 20000, 3, "partitioned:3")
    assert exc.collections == ("code__c1__voyage-code-3__v1", "code__c2__voyage-code-3__v1")
    assert len(calls) == 2, "the first send and exactly one resend"
    assert sleeps == [7.0], "the resend waits the engine's Retry-After"
    assert not (tmp_path / gateway_hold.HOLD_FILENAME).exists(), "one slow search must not hold every client on the machine"
    assert "dim" not in str(exc).lower(), "the search's dimension-mismatch classifier reads the text for 'dim'"


def test_a_fanout_503_that_clears_on_the_resend_returns_the_results(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    calls: list[int] = []

    def fake_once(*_a, **_k):
        calls.append(1)
        if len(calls) == 1:
            raise _fanout_error()
        return [{"id": "a"}]

    monkeypatch.setattr(hvc, "_request_once", fake_once)
    module_time(monkeypatch, hvc).sleep = lambda _s: None

    assert hvc._post("/v1/vectors/search", {"query": "q"}) == [{"id": "a"}]
    assert len(calls) == 2
    assert not (tmp_path / gateway_hold.HOLD_FILENAME).exists()


def test_a_fanout_503_with_no_retry_after_waits_the_ladders_first_step(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))

    def fake_once(*_a, **_k):
        raise _fanout_error(retry_after=None)

    monkeypatch.setattr(hvc, "_request_once", fake_once)
    sleeps: list[float] = []
    module_time(monkeypatch, hvc).sleep = sleeps.append

    with pytest.raises(hvc.SearchFanoutExhausted):
        hvc._post("/v1/vectors/search", {"query": "q"})

    assert sleeps == [2.0]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            {"error": "x", "reason": "search_fanout_exhausted", "cut": "request_budget", "collection_count": 2, "route": "partitioned:2"},
            ("request_budget", None, 2, "partitioned:2", None),
        ),
        ({"error": "x", "reason": "search_fanout_exhausted"}, (None, None, None, None, None)),
    ],
    ids=["request-budget-cut", "bare-body"],
)
def test_a_fanout_body_with_missing_detail_fields_is_still_the_typed_error(monkeypatch, tmp_path, body, expected) -> None:
    """A request-budget cut carries no bound_ms, and an engine that sends only the reason still gets the typed error."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))

    def fake_once(*_a, **_k):
        raise _fanout_error(body)

    monkeypatch.setattr(hvc, "_request_once", fake_once)
    module_time(monkeypatch, hvc).sleep = lambda _s: None

    with pytest.raises(hvc.SearchFanoutExhausted) as caught:
        hvc._post("/v1/vectors/search", {"query": "q"})

    exc = caught.value
    assert (exc.cut, exc.bound_ms, exc.collection_count, exc.route, exc.collections) == expected


def test_a_fanout_cut_through_the_real_client_is_two_requests_and_typed(monkeypatch, tmp_path) -> None:
    """Through ``HttpVectorClient.search`` over a real local server: the first send plus one resend, then the typed error."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    seen: list[str] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — stdlib callback name
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            seen.append(self.path)
            payload = json.dumps(_FANOUT_BODY).encode()
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Retry-After", "7")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_a: object) -> None:
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        host, port = httpd.server_address[0], httpd.server_address[1]
        monkeypatch.setattr(hvc, "_resolve_endpoint", lambda: (f"http://{host}:{port}", "tok"))
        sleeps: list[float] = []
        module_time(monkeypatch, hvc).sleep = sleeps.append

        with pytest.raises(hvc.SearchFanoutExhausted):
            hvc.HttpVectorClient().search("q", ["code__c0__voyage-code-3__v1"], sensitivity="include")
    finally:
        httpd.shutdown()
        httpd.server_close()

    assert seen == ["/v1/vectors/search"] * 2
    assert sleeps == [7.0]
    assert not (tmp_path / gateway_hold.HOLD_FILENAME).exists()


def _reasonless_503() -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url="http://svc/v1/vectors/search", code=503, msg="x", hdrs={}, fp=io.BytesIO(b""))


def test_a_fanout_cut_after_a_reasonless_503_is_still_resent_once(monkeypatch, tmp_path) -> None:
    """The one resend is counted in fan-out cuts, not in ladder attempts: a gateway 503 that came first does not spend it."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    calls: list[int] = []

    def fake_once(*_a, **_k):
        calls.append(1)
        if len(calls) == 1:
            raise _reasonless_503()
        if len(calls) == 2:
            raise _fanout_error()
        return [{"id": "a"}]

    monkeypatch.setattr(hvc, "_request_once", fake_once)
    module_time(monkeypatch, hvc).sleep = lambda _s: None

    assert hvc._post("/v1/vectors/search", {"query": "q"}) == [{"id": "a"}]
    assert len(calls) == 3


def test_two_fanout_cuts_after_a_reasonless_503_raise_after_the_second_cut(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    calls: list[int] = []

    def fake_once(*_a, **_k):
        calls.append(1)
        raise _reasonless_503() if len(calls) == 1 else _fanout_error()

    monkeypatch.setattr(hvc, "_request_once", fake_once)
    module_time(monkeypatch, hvc).sleep = lambda _s: None

    with pytest.raises(hvc.SearchFanoutExhausted):
        hvc._post("/v1/vectors/search", {"query": "q"})

    assert len(calls) == 3, "the gateway 503, the first cut, and the one resend of it"


def test_the_fanout_resend_allowance_is_per_call(monkeypatch, tmp_path) -> None:
    """Two sequential calls each get their own resend: the counter lives in the call, not on the client or the module."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    calls: list[int] = []

    def fake_once(*_a, **_k):
        calls.append(1)
        raise _fanout_error()

    monkeypatch.setattr(hvc, "_request_once", fake_once)
    module_time(monkeypatch, hvc).sleep = lambda _s: None

    for _ in range(2):
        with pytest.raises(hvc.SearchFanoutExhausted):
            hvc._post("/v1/vectors/search", {"query": "q"})

    assert len(calls) == 4


@pytest.mark.parametrize("reason", [SEARCH_STATEMENT_TIMEOUT_REASON, SEARCH_FANOUT_EXHAUSTED_REASON])
def test_an_enormous_integer_in_the_body_reads_as_absent_and_the_factory_never_raises(reason) -> None:
    """``bound_ms / 1000`` overflows a float for a 309-digit integer; a hostile or corrupt body must not turn into an OverflowError."""
    from nexus.db.engine_errors.vector_errors import (  # noqa: PLC0415 — test-local import
        search_fanout_exhausted_from_body,
        search_statement_timeout_from_body,
    )

    factory = {
        SEARCH_STATEMENT_TIMEOUT_REASON: search_statement_timeout_from_body,
        SEARCH_FANOUT_EXHAUSTED_REASON: search_fanout_exhausted_from_body,
    }[reason]
    body = {"reason": reason, "cut": "fanout_budget", "bound_ms": 10**400, "collection_count": 10**400}

    exc = factory("/v1/vectors/search", 503, body)

    assert exc is not None
    assert (exc.bound_ms, exc.collection_count) == (None, None)
