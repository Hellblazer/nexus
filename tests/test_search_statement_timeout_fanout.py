# SPDX-License-Identifier: AGPL-3.0-or-later
"""A combined search that hits the engine's statement bound is not fanned out into one search per collection.

``search_cross_corpus`` falls back to per-collection calls (eight at a time) when a combined call fails, so one unservable
collection cannot sink its siblings. A statement timeout is not one collection's failure: the engine's single statement
over the whole batch ran past its bound, and each per-collection call is another statement against the same tables. The
batch is reported failed, once. Any other ``VectorServiceError`` keeps the fallback.

The client is the real ``HttpVectorClient``; only the transport below it (``_request``) is replaced, as in
``tests/test_search_engine.py``'s request-counting fake, so the typed error is the one the real client raises.
"""
from __future__ import annotations

import io
import json
import urllib.error

import pytest

import nexus.search_engine as se
from nexus.db import http_vector_client as hvc
from nexus.search_engine import search_cross_corpus

pytestmark = pytest.mark.usefixtures("cloud_mode", "named_collection_rows")  # RDR-229 P2.9: prefix-named fixtures get a catalog row, so no tenant

_TIMEOUT = {
    "error": "search ran past the statement timeout", "reason": "search_statement_timeout",
    "bound_ms": 30000, "collection_count": 3, "route": "plain_search",
}


def _http_error(path: str, code: int, body: dict) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(path, code, "err", {}, io.BytesIO(json.dumps(body).encode()))


class _Engine:
    """A transport whose combined search times out for any call that names a *slow* collection, and answers for the rest."""

    def __init__(self, monkeypatch, slow: set[str], slow_error=None):
        self.search_calls: list[list[str]] = []
        self.client = hvc.HttpVectorClient()
        slow_error = slow_error or (lambda: _http_error("/v1/vectors/search", 503, _TIMEOUT))

        def _fake_request(method, path, *, tenant, timeout, body):
            if method == "POST" and path == "/v1/vectors/search-per-collection":
                raise _http_error(path, 404, {"error": "not found"})
            if method == "POST" and path == "/v1/vectors/search":
                cols = list(body["collections"])
                self.search_calls.append(cols)
                if slow & set(cols):
                    raise slow_error()
                return [
                    {"id": f"{c}-0", "content": "x", "distance": 0.1, "collection": c}
                    for c in cols
                ]
            raise AssertionError(f"unexpected request in this test: {method} {path}")

        monkeypatch.setattr(hvc, "_request", _fake_request)


@pytest.fixture(autouse=True)
def _quiet_search(monkeypatch):
    monkeypatch.setattr(se, "load_config", lambda: {"search": {"contradiction_check": False}})
    monkeypatch.setattr(se, "_poisoned_collections", set())


def _run(engine: _Engine, cols: list[str], diagnostics: list | None = None):
    return search_cross_corpus(
        "q", cols, 10, engine.client, threshold_override=float("inf"), cluster_by=None, sensitivity="include",
        diagnostics_out=diagnostics,
    )


def test_a_timed_out_batch_is_one_request_and_every_collection_in_it_is_failed(monkeypatch) -> None:
    slow = [f"knowledge__c{i}__voyage-context-3__v1" for i in range(3)]
    healthy = [f"code__c{i}__voyage-code-3__v1" for i in range(2)]
    engine = _Engine(monkeypatch, slow=set(slow))
    diagnostics: list = []

    results = _run(engine, slow + healthy, diagnostics)

    knowledge_calls = [c for c in engine.search_calls if set(c) & set(slow)]
    assert knowledge_calls == [slow], "one combined request for the timed-out batch, and no per-collection reissue"
    assert len(engine.search_calls) == 2, "the other model group's one request is untouched"
    assert {r.id for r in results} == {f"{c}-0" for c in healthy}
    failed = diagnostics[0].failed_collections
    assert sorted(failed) == sorted(slow), "every collection of the timed-out batch is reported failed, none of the healthy ones"
    assert all("statement bound" in why for why in failed.values())


def test_every_batch_timing_out_is_one_request_per_batch_and_a_loud_failure(monkeypatch) -> None:
    cols = [f"knowledge__c{i}__voyage-context-3__v1" for i in range(3)]
    engine = _Engine(monkeypatch, slow=set(cols))

    with pytest.raises(hvc.VectorServiceError, match="all 3 collections failed"):
        _run(engine, cols)

    assert engine.search_calls == [cols]


def test_a_timeout_does_not_poison_a_collection_for_the_process(monkeypatch) -> None:
    col = "knowledge__c0__voyage-context-3__v1"
    engine = _Engine(monkeypatch, slow={col})
    with pytest.raises(hvc.VectorServiceError):
        _run(engine, [col])
    assert col not in se._poisoned_collections


def test_any_other_service_error_keeps_the_per_collection_fallback(monkeypatch) -> None:
    """Control: a 500 on the combined call still isolates the bad member by searching each collection alone."""
    cols = [f"knowledge__c{i}__voyage-context-3__v1" for i in range(3)]
    engine = _Engine(
        monkeypatch, slow={cols[0]}, slow_error=lambda: _http_error("/v1/vectors/search", 400, {"error": "boom"}),
    )

    results = _run(engine, cols)

    assert len(engine.search_calls) == 1 + len(cols), "one combined call, then one per collection"
    assert {r.id for r in results} == {f"{c}-0" for c in cols[1:]}
