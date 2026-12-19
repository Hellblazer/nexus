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
from nexus.db.engine_errors.vector_errors import search_fanout_exhausted_from_body, search_statement_timeout_from_body
from nexus.mcp.core import _grouped_combined_query
from nexus.retry import _is_retryable_vector_error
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


def test_every_collection_timing_out_raises_one_typed_error_with_the_sentence_once(monkeypatch) -> None:
    cols = [f"knowledge__c{i}__voyage-context-3__v1" for i in range(41)]
    engine = _Engine(monkeypatch, slow=set(cols))

    with pytest.raises(hvc.SearchStatementTimeout) as caught:
        _run(engine, cols)

    exc = caught.value
    assert isinstance(exc, hvc.VectorServiceError), "a caller that catches VectorServiceError still catches it"
    assert (exc.code, exc.reason, exc.bound_ms, exc.route) == (503, "search_statement_timeout", 30000, "plain_search")
    assert exc.collection_count == 41, "the call's count of failed collections, not one statement's figure"
    assert str(exc).startswith("all 41 collections failed: ")
    assert str(exc).count("narrow the search") == 1, "the sentence is stated once, not once per collection"
    assert len(str(exc)) < 600
    assert engine.search_calls == [cols]


def test_a_mix_of_timeout_and_other_failures_stays_a_generic_all_failed_error(monkeypatch) -> None:
    """Control: the typed error is only for a call in which every collection timed out."""
    slow = "knowledge__c0__voyage-context-3__v1"
    bad = "code__c1__voyage-code-3__v1"
    engine = _Engine(monkeypatch, slow={slow})
    real = hvc._request

    def _mixed(method, path, *, tenant, timeout, body):
        if method == "POST" and path == "/v1/vectors/search" and bad in body["collections"]:
            raise _http_error(path, 400, {"error": "boom"})
        return real(method, path, tenant=tenant, timeout=timeout, body=body)

    monkeypatch.setattr(hvc, "_request", _mixed)

    with pytest.raises(hvc.VectorServiceError, match="all 2 collections failed") as caught:
        _run(engine, [slow, bad])

    assert not isinstance(caught.value, hvc.SearchStatementTimeout)


def test_the_message_says_the_collection_count_in_the_singular_and_carries_the_engine_text() -> None:
    one = search_statement_timeout_from_body("/v1/vectors/search", 503, {**_TIMEOUT, "collection_count": 1})
    many = search_statement_timeout_from_body("/v1/vectors/search", 503, _TIMEOUT)
    bare = search_statement_timeout_from_body("/v1/vectors/search", 503, {"reason": "search_statement_timeout"})
    assert "over 1 collection." in str(one) and "1 collections" not in str(one)
    assert "over 3 collections." in str(many)
    assert "Engine: search ran past the statement timeout" in str(many)
    assert "Engine:" not in str(bare) and "over" not in str(bare)


# ── the other routes: one request, a typed error ───────────────────────────────────────────────────


class _Recorder:
    """A transport that answers every request with the statement-timeout 503 and records (path) of each."""

    def __init__(self, monkeypatch):
        self.paths: list[str] = []
        self.client = hvc.HttpVectorClient()

        def _fake_request(method, path, *, tenant, timeout, body):
            self.paths.append(path)
            raise _http_error(path, 503, _TIMEOUT)

        monkeypatch.setattr(hvc, "_request", _fake_request)


def test_the_per_collection_route_group_timeout_is_one_request_and_no_batched_requery(monkeypatch) -> None:
    """``NX_SEARCH_PER_COLLECTION=1``: the group's one ``/search-per-collection`` request times out. The route is not
    written off and the batched ``/search`` path is not tried: every collection of the group is failed, once."""
    monkeypatch.setenv("NX_SEARCH_PER_COLLECTION", "1")
    cols = [f"knowledge__c{i}__voyage-context-3__v1" for i in range(3)]
    rec = _Recorder(monkeypatch)
    diagnostics: list = []

    with pytest.raises(hvc.SearchStatementTimeout) as caught:
        _run(rec, cols, diagnostics)

    assert rec.paths == ["/v1/vectors/search-per-collection"], rec.paths
    assert str(caught.value).startswith("all 3 collections failed: ")
    assert rec.client._per_collection_written_off() is False, "a timeout says nothing about the route's presence"


def test_a_scoped_route_timeout_is_one_request_and_the_typed_error_reaches_the_tool(monkeypatch) -> None:
    """``search_metadata_scoped`` runs through ``_grouped_combined_query``: the typed error propagates unchanged, one request."""
    rec = _Recorder(monkeypatch)
    cols = [f"knowledge__c{i}__voyage-context-3__v1" for i in range(3)]

    with pytest.raises(hvc.SearchStatementTimeout):
        _grouped_combined_query(
            cols, lambda group: rec.client.search_metadata_scoped("q", group, n_results=5, sensitivity="include"), t3=rec.client,
        )

    assert rec.paths == ["/v1/vectors/search-metadata-scoped"], rec.paths


def test_a_hybrid_search_timeout_is_one_request_and_typed(monkeypatch) -> None:
    rec = _Recorder(monkeypatch)
    cols = [f"knowledge__c{i}__voyage-context-3__v1" for i in range(3)]

    with pytest.raises(hvc.SearchStatementTimeout):
        rec.client.hybrid_search("q", cols, 5, sensitivity="include")

    assert rec.paths == ["/v1/vectors/hybrid-search"], rec.paths


_DIM_TIMEOUT = {**_TIMEOUT, "error": "statement timeout while the embedder compared a 768-dim query vector"}


def test_a_timeout_does_not_poison_a_collection_for_the_process(monkeypatch) -> None:
    """The engine's own text may say "dim" (the dimension-mismatch heuristic reads the message for it), and a collection's
    name can too. A timeout is about this request, so the collection stays servable on the next call."""
    col = "knowledge__dim-notes__voyage-context-3__v1"
    engine = _Engine(monkeypatch, slow={col}, slow_error=lambda: _http_error("/v1/vectors/search", 503, _DIM_TIMEOUT))
    with pytest.raises(hvc.SearchStatementTimeout) as caught:
        _run(engine, [col])
    assert "dim" in str(caught.value).lower(), "the text would read as a dimension mismatch"
    assert col not in se._poisoned_collections


def test_a_timeout_whose_text_says_dim_is_not_a_permanent_poisoning_error() -> None:
    """The classifier itself, with no early return in front of it: a retired collection and a timeout are both
    excluded, whatever their text says."""
    exc = hvc.SearchStatementTimeout("the embedder compared a 768-dim query vector over dim-notes")
    assert "dim" in str(exc).lower()
    assert se._is_permanent_poisoning_error(exc) is False
    assert se._is_permanent_poisoning_error(hvc.VectorServiceError("query embedder produced a 768-dim vector", code=400)) is True


def test_any_other_service_error_keeps_the_per_collection_fallback(monkeypatch) -> None:
    """Control: a 500 on the combined call still isolates the bad member by searching each collection alone."""
    cols = [f"knowledge__c{i}__voyage-context-3__v1" for i in range(3)]
    engine = _Engine(
        monkeypatch, slow={cols[0]}, slow_error=lambda: _http_error("/v1/vectors/search", 400, {"error": "boom"}),
    )

    results = _run(engine, cols)

    assert len(engine.search_calls) == 1 + len(cols), "one combined call, then one per collection"
    assert {r.id for r in results} == {f"{c}-0" for c in cols[1:]}


# ── search_fanout_exhausted: the same sites decide for the sibling class (RDR-270 Step 5) ───────────────────────────

_FANOUT = {
    "error": "the search ran out of fan-out before every collection finished; no partial page is served, retry",
    "reason": "search_fanout_exhausted", "collection_count": 3, "route": "partitioned:3",
    "collections": ["knowledge__c0__voyage-context-3__v1"], "cut": "fanout_budget", "bound_ms": 20000,
}


def _fanout_error():
    return _http_error("/v1/vectors/search", 503, _FANOUT)


def test_the_fanout_factory_reads_the_body_and_none_for_anything_else() -> None:
    exc = search_fanout_exhausted_from_body("/v1/vectors/search", 503, _FANOUT)
    assert isinstance(exc, hvc.SearchFanoutExhausted) and isinstance(exc, hvc.VectorServiceError)
    assert (exc.code, exc.reason, exc.cut, exc.bound_ms, exc.collection_count, exc.route) == (
        503, "search_fanout_exhausted", "fanout_budget", 20000, 3, "partitioned:3",
    )
    assert exc.collections == ("knowledge__c0__voyage-context-3__v1",)
    assert exc.engine_body == _FANOUT
    assert "Engine: the search ran out of fan-out" in str(exc)
    assert "dim" not in str(exc).lower()
    assert search_fanout_exhausted_from_body("/v1/vectors/search", 500, _FANOUT) is None
    assert search_fanout_exhausted_from_body("/v1/vectors/search", 503, {"reason": "search_statement_timeout"}) is None
    assert search_fanout_exhausted_from_body("/v1/vectors/search", 503, {"error": "edge"}) is None
    assert search_fanout_exhausted_from_body("/v1/vectors/search", 503, ["search_fanout_exhausted"]) is None
    assert search_statement_timeout_from_body("/v1/vectors/search", 503, _FANOUT) is None, "each factory reads only its own reason"


def test_a_fanout_body_with_detail_fields_of_the_wrong_type_reads_them_as_absent() -> None:
    body = {
        "reason": "search_fanout_exhausted", "cut": 7, "bound_ms": "20000", "collection_count": True,
        "route": ["x"], "collections": "knowledge__c0",
    }
    exc = search_fanout_exhausted_from_body("/v1/vectors/search", 503, body)
    assert exc is not None
    assert (exc.cut, exc.bound_ms, exc.collection_count, exc.route, exc.collections) == (None, None, None, None, None)
    mixed = search_fanout_exhausted_from_body("/v1/vectors/search", 503, {"reason": "search_fanout_exhausted", "collections": ["a", 3, "b"]})
    assert mixed is not None and mixed.collections == ("a", "b")


def test_a_fanout_cut_batch_is_one_request_and_every_collection_in_it_is_failed(monkeypatch) -> None:
    """The refan exemption (nexus-w47y6.5): a per-collection call is another statement over the same tables, and the
    engine is already out of fan-out. One combined request, no eight-at-a-time reissue."""
    slow = [f"knowledge__c{i}__voyage-context-3__v1" for i in range(3)]
    healthy = [f"code__c{i}__voyage-code-3__v1" for i in range(2)]
    engine = _Engine(monkeypatch, slow=set(slow), slow_error=_fanout_error)
    diagnostics: list = []

    results = _run(engine, slow + healthy, diagnostics)

    assert [c for c in engine.search_calls if set(c) & set(slow)] == [slow], "no per-collection reissue"
    assert len(engine.search_calls) == 2
    assert {r.id for r in results} == {f"{c}-0" for c in healthy}
    assert sorted(diagnostics[0].failed_collections) == sorted(slow)


def test_every_collection_fanout_cut_raises_one_typed_error_with_the_sentence_once(monkeypatch) -> None:
    cols = [f"knowledge__c{i}__voyage-context-3__v1" for i in range(41)]
    engine = _Engine(monkeypatch, slow=set(cols), slow_error=_fanout_error)

    with pytest.raises(hvc.SearchFanoutExhausted) as caught:
        _run(engine, cols)

    exc = caught.value
    assert isinstance(exc, hvc.VectorServiceError)
    assert not isinstance(exc, hvc.SearchStatementTimeout)
    assert (exc.code, exc.reason, exc.cut, exc.bound_ms, exc.route) == (503, "search_fanout_exhausted", "fanout_budget", 20000, "partitioned:3")
    assert exc.collection_count == 41, "the call's count of failed collections, not one statement's figure"
    assert str(exc).startswith("all 41 collections failed: ")
    assert str(exc).count("Try again shortly") == 1, "the sentence is stated once, not once per collection"
    assert str(exc).count(_FANOUT["error"]) == 1, "the engine's text too"
    assert len(str(exc)) < 600
    assert engine.search_calls == [cols]


def test_a_mix_of_statement_timeout_and_fanout_cut_raises_the_retryable_class(monkeypatch) -> None:
    """Settled by this test (nexus-w47y6.17): a statement timeout is not resent and a fan-out cut is, so a call in which
    every collection failed one way or the other is reported as the retryable class, with the fan-out figures."""
    timed = "knowledge__c0__voyage-context-3__v1"
    cut = "code__c1__voyage-code-3__v1"
    engine = _Engine(monkeypatch, slow={timed})
    real = hvc._request

    def _mixed(method, path, *, tenant, timeout, body):
        if method == "POST" and path == "/v1/vectors/search" and cut in body["collections"]:
            raise _fanout_error()
        return real(method, path, tenant=tenant, timeout=timeout, body=body)

    monkeypatch.setattr(hvc, "_request", _mixed)

    with pytest.raises(hvc.SearchFanoutExhausted) as caught:
        _run(engine, [timed, cut])

    exc = caught.value
    assert str(exc).startswith("all 2 collections failed: ")
    assert exc.collection_count == 2
    assert (exc.cut, exc.bound_ms, exc.route) == ("fanout_budget", 20000, "partitioned:3")
    assert "statement bound" in str(exc) and "ran out of fan-out" in str(exc), "both causes are named"


def test_a_mix_of_fanout_cut_and_other_failures_stays_a_generic_all_failed_error(monkeypatch) -> None:
    cut = "knowledge__c0__voyage-context-3__v1"
    bad = "code__c1__voyage-code-3__v1"
    engine = _Engine(monkeypatch, slow={cut}, slow_error=_fanout_error)
    real = hvc._request

    def _mixed(method, path, *, tenant, timeout, body):
        if method == "POST" and path == "/v1/vectors/search" and bad in body["collections"]:
            raise _http_error(path, 400, {"error": "boom"})
        return real(method, path, tenant=tenant, timeout=timeout, body=body)

    monkeypatch.setattr(hvc, "_request", _mixed)

    with pytest.raises(hvc.VectorServiceError, match="all 2 collections failed") as caught:
        _run(engine, [cut, bad])

    assert not isinstance(caught.value, (hvc.SearchFanoutExhausted, hvc.SearchStatementTimeout))


def test_a_fanout_cut_does_not_poison_a_collection_whatever_its_text_says(monkeypatch) -> None:
    col = "knowledge__dim-notes__voyage-context-3__v1"
    engine = _Engine(
        monkeypatch, slow={col},
        slow_error=lambda: _http_error("/v1/vectors/search", 503, {**_FANOUT, "error": "the 768-dim query vector was cut"}),
    )
    with pytest.raises(hvc.SearchFanoutExhausted) as caught:
        _run(engine, [col])
    assert "dim" in str(caught.value).lower(), "the text would read as a dimension mismatch"
    assert col not in se._poisoned_collections
    exc = hvc.SearchFanoutExhausted("the embedder compared a 768-dim query vector over dim-notes")
    assert se._is_permanent_poisoning_error(exc) is False


def test_a_fanout_cut_on_the_per_collection_route_is_one_request(monkeypatch) -> None:
    monkeypatch.setenv("NX_SEARCH_PER_COLLECTION", "1")
    cols = [f"knowledge__c{i}__voyage-context-3__v1" for i in range(3)]
    paths: list[str] = []
    client = hvc.HttpVectorClient()

    def _fake_request(method, path, *, tenant, timeout, body):
        paths.append(path)
        raise _fanout_error()

    monkeypatch.setattr(hvc, "_request", _fake_request)
    engine = type("E", (), {"client": client})()

    with pytest.raises(hvc.SearchFanoutExhausted):
        _run(engine, cols)

    assert paths == ["/v1/vectors/search-per-collection"], paths
    assert client._per_collection_written_off() is False


def test_the_retry_classifier_is_unchanged_the_timeout_is_final_and_the_fanout_cut_is_retryable() -> None:
    """retry.py does not change in RDR-270 Step 5: only ``search_statement_timeout`` is non-retryable. The resend cap for
    ``search_fanout_exhausted`` lives in the gateway ladder, the one place a search is resent."""
    cut = search_fanout_exhausted_from_body("/v1/vectors/search", 503, _FANOUT)
    timed_out = search_statement_timeout_from_body("/v1/vectors/search", 503, _TIMEOUT)
    assert cut is not None and timed_out is not None
    assert _is_retryable_vector_error(cut) is True
    assert _is_retryable_vector_error(timed_out) is False
