# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""nexus-nnhwh (GH #1716): the HTTP client's gateway resend ladder and a search's rerank budget.

The ladder resends a 503 with the body it built, so a request built with ``rerank=true`` asks for rerank again
after the search's budget ran out. These tests drive the real ``HttpVectorClient`` methods (``search``,
``hybrid_search``, ``search_per_collection``) against a scripted transport and pin: a resend after the budget ran
out carries no rerank; the engine's ONNX admission refusal, after every resend, gets one last attempt without rerank;
every other 503 (a database admission 503, a typed search error) is handled as before and sends nothing extra.
"""
from __future__ import annotations

import io
import json
import re
import threading
import urllib.error
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import nexus.db.http_vector_client as hvc
import nexus.search_engine as se
from nexus import rerank_budget
from nexus.db.engine_reasons import SEARCH_STATEMENT_TIMEOUT_REASON
from nexus.db.http_vector_client import VectorServiceError
from nexus.rerank_budget import ONNX_ADMISSION_BODY_MARKER, REMEDY, RerankBudget
from nexus.search_engine import search_cross_corpus
from tests._module_seam import setattr_in

_REPO = Path(__file__).resolve().parent.parent
_COL = "knowledge__1-1__voyage-context-3__v1"
_RERANK_FIELDS = {"rerank", "rerank_top_k", "rerank_max_candidates", "rerank_skip_ids"}
_ONNX_BODY = {"error": "local ONNX admission queue full, retry"}
_DB_BODY = {"error": "DB admission queue full for tenant: default"}
_KINDS = ["search", "hybrid_search", "search_per_collection"]
_ATTEMPTS = 4  # the ladder's sends: the first and one per resend sleep


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _http_error(path: str, body: dict) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(path, 503, "busy", {}, io.BytesIO(json.dumps(body).encode()))  # type: ignore[arg-type]


def _row() -> dict:
    return {"id": "a", "content": "x", "distance": 0.1, "collection": _COL}


def _ok(kind: str, body: dict) -> Any:
    """What the engine answers 200: the bare row list when no rerank was asked for, the envelope when it was."""
    ranked = bool(body.get("rerank"))
    if kind == "search_per_collection":
        env: dict = {
            "results": [_row()],
            "per_collection": [{"collection": _COL, "raw_count": 1, "dropped": 0, "min_raw_distance": 0.1,
                                "min_dropped_distance": None, "error": None, "error_kind": None}],
            "per_collection_k": body["per_collection_k"], "limit": body["limit"],
        }
        if ranked:
            env.update(rerank_degraded=False, rerank_error=None, rerank_model="m")
        return env
    if ranked:
        return {"results": [_row()], "rerank_degraded": False, "rerank_error": None, "rerank_model": "m"}
    return [_row()]


class _Wire:
    """A scripted transport: ``script(n, body)`` returns the HTTP error to raise on send *n* (1-based), or ``None`` for 200."""

    def __init__(self, kind: str, script: Callable[[int, dict], Any]) -> None:
        self.kind = kind
        self.script = script
        self.sent: list[dict] = []
        self.lock = threading.Lock()

    def __call__(self, method: str, path: str, *, tenant: str, timeout: float, body: dict | None) -> Any:
        with self.lock:
            self.sent.append(dict(body or {}))
            n = len(self.sent)
        failure = self.script(n, dict(body or {}))
        if failure is not None:
            raise _http_error(path, failure)
        return _ok(self.kind, body or {})


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> hvc.HttpVectorClient:
    monkeypatch.setattr(hvc, "_GATEWAY_RETRY_SLEEPS", (0.0, 0.0, 0.0))
    setattr_in(monkeypatch, hvc, "time.sleep", lambda s: None)
    c = hvc.HttpVectorClient(tenant="default")
    c.supports_rerank_sensitive_exclusion = lambda: True  # type: ignore[method-assign]
    c._per_collection_confirmed = True  # the route is known present: no single-flight probe
    return c


def _call(client: hvc.HttpVectorClient, kind: str, meta: dict, *, rerank: bool = True) -> list:
    if kind == "search":
        return client.search("q", [_COL], n_results=5, rerank=rerank, rerank_max_candidates=60 if rerank else None,
                             rerank_meta_out=meta, sensitivity="include")
    if kind == "hybrid_search":
        return client.hybrid_search("q", [_COL], n_results=5, rerank=rerank, rerank_skip_ids=["z"] if rerank else None,
                                    rerank_meta_out=meta, sensitivity="include")
    env = client.search_per_collection("q", [_COL], per_collection_k=5, limit=10, rerank=rerank,
                                       rerank_max_candidates=60 if rerank else None,
                                       rerank_meta_out=meta, sensitivity="include")
    assert env is not None
    return env["results"]


def _ids(rows: list) -> list[str]:
    return [r["id"] if isinstance(r, dict) else r.id for r in rows]


# ── a resend after the budget ran out ───────────────────────────────────────


@pytest.mark.parametrize("kind", _KINDS)
def test_a_resend_after_the_budget_ran_out_asks_for_no_rerank(
    client: hvc.HttpVectorClient, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    """The first send is a 503; the budget runs out while it is refused. The body was built with rerank=true: the
    resend must not carry it, and the rows must be reported as unranked, not read as an engine that predates rerank."""
    clock = _Clock()
    budget = RerankBudget(30.0, clock=clock)
    assert budget.admit()

    def script(n: int, body: dict) -> Any:
        if n == 1:
            clock.t += 31.0  # the refused request took the rest of the budget
            return {"error": "busy"}
        return None

    wire = _Wire(kind, script)
    monkeypatch.setattr(hvc, "_request_once", wire)
    meta: dict = {}
    with rerank_budget.bound(budget):
        rows = _call(client, kind, meta)

    assert len(wire.sent) == 2
    assert wire.sent[0]["rerank"] is True
    assert not _RERANK_FIELDS & set(wire.sent[1]), wire.sent[1]
    assert _ids(rows) == ["a"]
    assert meta["degraded"] is True and meta["rerank_budget_spent"] is True
    assert "stale_engine" not in meta
    assert REMEDY in meta["error"]


@pytest.mark.parametrize("kind", _KINDS)
def test_a_resend_inside_the_budget_keeps_its_rerank(
    client: hvc.HttpVectorClient, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    clock = _Clock()
    budget = RerankBudget(30.0, clock=clock)
    assert budget.admit()
    wire = _Wire(kind, lambda n, body: {"error": "busy"} if n == 1 else None)
    monkeypatch.setattr(hvc, "_request_once", wire)
    meta: dict = {}
    with rerank_budget.bound(budget):
        _call(client, kind, meta)
    assert [b.get("rerank") for b in wire.sent] == [True, True]
    assert meta["degraded"] is False


# ── the engine's ONNX admission refusal ─────────────────────────────────────


@pytest.mark.parametrize("kind", _KINDS)
def test_onnx_admission_refusal_after_every_resend_gets_one_last_attempt_without_rerank(
    client: hvc.HttpVectorClient, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    budget = RerankBudget(60.0, clock=_Clock())
    assert budget.admit()
    wire = _Wire(kind, lambda n, body: _ONNX_BODY if body.get("rerank") else None)
    monkeypatch.setattr(hvc, "_request_once", wire)
    meta: dict = {}
    with rerank_budget.bound(budget):
        rows = _call(client, kind, meta)

    assert [bool(b.get("rerank")) for b in wire.sent] == [True] * _ATTEMPTS + [False], "the ladder as before, then one more"
    assert _ids(rows) == ["a"], "the rows are served"
    assert meta["degraded"] is True and meta["rerank_budget_spent"] is True
    assert budget.tripped, "no further rerank is asked of a queue that stayed full"
    assert "rerank refus" not in meta["error"].lower(), "the body does not say whether the embed or the rerank was refused"
    assert REMEDY in meta["error"]


@pytest.mark.parametrize("kind", _KINDS)
def test_onnx_admission_refusal_with_no_budget_is_handled_as_before(
    client: hvc.HttpVectorClient, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    """Cloud mode, or a caller that bound no budget: the ladder runs and the error goes out, nothing extra is sent."""
    wire = _Wire(kind, lambda n, body: _ONNX_BODY)
    monkeypatch.setattr(hvc, "_request_once", wire)
    with pytest.raises(VectorServiceError):
        _call(client, kind, {})
    assert len(wire.sent) == _ATTEMPTS and all(b["rerank"] is True for b in wire.sent)


@pytest.mark.parametrize("kind", _KINDS)
def test_onnx_admission_refusal_with_a_disabled_budget_is_handled_as_before(
    client: hvc.HttpVectorClient, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    """What a cloud search binds: a budget with no seconds. The ladder runs and the error goes out, nothing extra is sent."""
    budget = RerankBudget(None)
    assert budget.admit()
    wire = _Wire(kind, lambda n, body: _ONNX_BODY)
    monkeypatch.setattr(hvc, "_request_once", wire)
    with rerank_budget.bound(budget), pytest.raises(VectorServiceError):
        _call(client, kind, {})
    assert len(wire.sent) == _ATTEMPTS and all(b["rerank"] is True for b in wire.sent)


@pytest.mark.parametrize("kind", _KINDS)
def test_onnx_admission_refusal_of_a_request_that_asked_for_no_rerank_sends_nothing_extra(
    client: hvc.HttpVectorClient, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    budget = RerankBudget(60.0, clock=_Clock())
    wire = _Wire(kind, lambda n, body: _ONNX_BODY)
    monkeypatch.setattr(hvc, "_request_once", wire)
    with rerank_budget.bound(budget), pytest.raises(VectorServiceError):
        _call(client, kind, {}, rerank=False)
    assert len(wire.sent) == _ATTEMPTS
    assert not budget.tripped


@pytest.mark.parametrize("kind", _KINDS)
def test_a_database_admission_503_is_not_taken_for_a_rerank_refusal(
    client: hvc.HttpVectorClient, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    budget = RerankBudget(60.0, clock=_Clock())
    assert budget.admit()
    wire = _Wire(kind, lambda n, body: _DB_BODY)
    monkeypatch.setattr(hvc, "_request_once", wire)
    with rerank_budget.bound(budget), pytest.raises(VectorServiceError):
        _call(client, kind, {})
    assert len(wire.sent) == _ATTEMPTS and all(b["rerank"] is True for b in wire.sent), "today's ladder, no extra send"
    assert not budget.tripped


@pytest.mark.parametrize("kind", _KINDS)
def test_a_typed_search_error_503_is_not_taken_for_a_rerank_refusal(
    client: hvc.HttpVectorClient, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    budget = RerankBudget(60.0, clock=_Clock())
    assert budget.admit()
    typed = {"error": "search statement timed out", "reason": SEARCH_STATEMENT_TIMEOUT_REASON}
    wire = _Wire(kind, lambda n, body: typed)
    monkeypatch.setattr(hvc, "_request_once", wire)
    with rerank_budget.bound(budget), pytest.raises(VectorServiceError):
        _call(client, kind, {})
    assert len(wire.sent) == 1, "a typed search error is never resent, as before"
    assert not budget.tripped


@pytest.mark.parametrize("kind", _KINDS)
def test_when_the_last_attempt_without_rerank_fails_too_the_error_goes_out(
    client: hvc.HttpVectorClient, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    """The refused call was the query embed, which the unranked request needs too: one extra send, then the error, no second ladder."""
    wire = _Wire(kind, lambda n, body: _ONNX_BODY)
    monkeypatch.setattr(hvc, "_request_once", wire)
    budget = RerankBudget(60.0, clock=_Clock())
    assert budget.admit()
    with rerank_budget.bound(budget), pytest.raises(VectorServiceError):
        _call(client, kind, {})
    assert len(wire.sent) == _ATTEMPTS + 1


def test_the_onnx_admission_body_marker_is_the_text_the_engine_sends() -> None:
    src = (_REPO / "service/src/main/java/dev/nexus/service/http/OnnxAdmissionReply.java").read_text()
    assert re.search(r'BODY = "\{\\"error\\":\\"' + re.escape(ONNX_ADMISSION_BODY_MARKER) + r'[ ,"\\]', src), (
        "OnnxAdmissionReply.BODY no longer carries ONNX_ADMISSION_BODY_MARKER: the client would stop recognising the refusal"
    )


# ── a whole search over a transport that refuses rerank ─────────────────────


class _WireT3:
    """The real client's ``search`` and ``hybrid_search`` over a scripted transport, as ``search_cross_corpus`` uses them."""

    supports_server_rerank = True
    supports_hybrid_search = True

    def __init__(self, client: hvc.HttpVectorClient) -> None:
        self.client = client

    def search(self, query, collection_names, n_results=10, where=None, **kw):
        return self.client.search(query, collection_names, n_results=n_results, where=where, **kw)

    def hybrid_search(self, query, collection_names, n_results=10, where=None, **kw):
        return self.client.hybrid_search(query, collection_names, n_results=n_results, where=where, **kw)


@pytest.fixture(autouse=True)
def _local_mode_batched_route(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(se, "is_local_mode", lambda: True)
    monkeypatch.delenv(hvc.PER_COLLECTION_ROUTE_ENV, raising=False)


@pytest.mark.parametrize("lexical", [False, True], ids=["vector-only", "lexical"])
def test_a_search_over_a_queue_that_refuses_rerank_serves_every_row_and_stops_asking(
    client: hvc.HttpVectorClient, monkeypatch: pytest.MonkeyPatch, lexical: bool,
) -> None:
    cols = [f"knowledge__1-{i}__voyage-context-3__v1" for i in range(24)]
    sent_lock = threading.Lock()
    sent: list[dict] = []

    def transport(method: str, path: str, *, tenant: str, timeout: float, body: dict | None) -> Any:
        body = body or {}
        names = body.get("collection_names") or body.get("collections") or []
        with sent_lock:
            sent.append({"path": path, "rerank": bool(body.get("rerank")), "n": len(names)})
        if body.get("rerank"):
            raise _http_error(path, _ONNX_BODY)
        if path.endswith("/hybrid-search"):
            return [{"id": f"{c}-lex", "content": "lex", "distance": 0.5, "collection": c} for c in names]
        return [{"id": f"{c}-v{i}", "content": f"t{i}", "distance": 0.1 + 0.01 * i, "collection": c}
                for c in names for i in range(2)]

    monkeypatch.setattr(hvc, "_request_once", transport)
    meta: dict = {}
    rows = search_cross_corpus("q", cols, n_results=60, t3=_WireT3(client), lexical=lexical, rerank=True,
                               rerank_meta_out=meta, cluster_by=None, sensitivity="include",
                               rerank_budget=RerankBudget(60.0, clock=_Clock()))
    got = {r.id for r in rows}
    for c in cols:
        assert f"{c}-v0" in got and f"{c}-v1" in got
        assert not lexical or f"{c}-lex" in got
    started = [s for s in sent if s["rerank"]]
    assert len(started) <= 8 * _ATTEMPTS, "only the first wave of workers runs a full ladder; the rest ask unranked"
    assert all(m["degraded"] and m["rerank_budget_spent"] for m in meta.values()) and set(meta) == set(cols)
    assert len({m["error"] for m in meta.values()}) == 1, "every collection says the same thing"
