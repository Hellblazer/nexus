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
from nexus.db.engine_reasons import SEARCH_STATEMENT_TIMEOUT_REASON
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
