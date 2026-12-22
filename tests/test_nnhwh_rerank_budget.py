# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""nexus-nnhwh (GH #1716): one rerank budget for one client search.

The engine bounds the rerank of one REQUEST at 30 s. A ``corpus=all`` search sends one request per batch and
leg (and more when a batch falls back to one request per collection), so the bound a user met was the sum:
73 rerank requests, each cut at its deadline, and a search that did not finish in seven minutes. These tests
drive the production ``search_cross_corpus`` (both routes) against a fake vector client whose rerank is slow
on an injected clock, and pin: reranking stops within one budget, retrieval still returns every collection's
rows, the whole page is reported degraded, and a search that finishes inside the budget sends what it sent
before.
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any

import pytest

import nexus.config as nexus_config
import nexus.db.http_vector_client as hvc
import nexus.mcp_infra as mcp_infra
import nexus.search_engine as se
from nexus import rerank_budget
from nexus.db.http_vector_client import PER_COLLECTION_ROUTE_ENV, VectorServiceError
from nexus.mcp import core
from nexus.rerank_budget import ENGINE_DEADLINE_MARKER, RerankBudget
from nexus.search_engine import search_cross_corpus
from nexus.types import SearchResult

_REPO = Path(__file__).resolve().parent.parent
_BUDGET_S = 30.0
_COST_S = 10.0  # simulated seconds one rerank request takes at the engine
_WORKERS = 8  # the search's pool width


class _Clock:
    """A monotonic clock the fake engine advances by the simulated cost of each rerank request."""

    def __init__(self) -> None:
        self.t = 1000.0
        self._lock = threading.Lock()

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        with self._lock:
            self.t += dt


def _cols(n: int) -> list[str]:
    return [f"knowledge__1-{i}__voyage-context-3__v1" for i in range(n)]


def _ok_meta() -> dict:
    return {"degraded": False, "error": None, "model": "ms-marco-minilm-l6-v2", "retry_after_seconds": None}


class _SlowT3:
    """The batched route's client: ``search`` and ``hybrid_search`` with a rerank that costs time."""

    supports_server_rerank = True
    supports_hybrid_search = True

    def __init__(self, clock: _Clock, *, cost: float = _COST_S, sleep: float = 0.0,
                 fail_multi_collection_rerank: bool = False, first_call_meta: dict | None = None) -> None:
        self.clock = clock
        self.cost = cost
        self.sleep = sleep
        self.fail_multi = fail_multi_collection_rerank
        self.first_call_meta = first_call_meta
        self.lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []
        self.in_flight = 0
        self.max_in_flight = 0

    @property
    def rerank_calls(self) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["rerank"]]

    def _rerank(self, kind: str, cols: list[str], kw: dict) -> None:
        with self.lock:
            self.calls.append({"kind": kind, "cols": list(cols), "rerank": True, "kw": dict(kw)})
            first = len(self.rerank_calls) == 1
        with self.lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.sleep:
                time.sleep(self.sleep)
        finally:
            with self.lock:
                self.in_flight -= 1
        self.clock.advance(self.cost)
        if self.fail_multi and kind == "search" and len(cols) > 1:
            raise VectorServiceError("POST /v1/vectors/search -> HTTP 503: rerank admission", code=503)
        meta = self.first_call_meta if (first and self.first_call_meta) else _ok_meta()
        kw["rerank_meta_out"].update(meta)

    def search(self, query, collection_names, n_results=10, where=None, **kw):
        if kw.get("rerank"):
            self._rerank("search", collection_names, kw)
        else:
            with self.lock:
                self.calls.append({"kind": "search", "cols": list(collection_names), "rerank": False, "kw": dict(kw)})
        return [
            {"id": f"{c}-v{i}", "content": f"text {c} {i}", "distance": 0.1 + 0.01 * i, "collection": c,
             **({"rerank_score": 0.9 - 0.1 * i} if kw.get("rerank") else {})}
            for c in collection_names for i in range(2)
        ]

    def hybrid_search(self, query, collection_names, n_results=10, where=None, **kw):
        if kw.get("rerank"):
            self._rerank("hybrid", collection_names, kw)
        else:
            with self.lock:
                self.calls.append({"kind": "hybrid", "cols": list(collection_names), "rerank": False, "kw": dict(kw)})
        return [
            {"id": f"{c}-lex", "content": f"lex {c}", "distance": 0.5, "collection": c,
             **({"rerank_score": 0.2} if kw.get("rerank") else {})}
            for c in collection_names
        ]


@pytest.fixture(autouse=True)
def _local_mode_batched_route(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(se, "is_local_mode", lambda: True)  # the cap that makes a vector call 180 documents
    monkeypatch.delenv(PER_COLLECTION_ROUTE_ENV, raising=False)


def _search(t3: Any, cols: list[str], *, budget: RerankBudget | None, lexical: bool,
            meta_out: dict | None = None) -> list:
    return search_cross_corpus(
        "q", cols, n_results=60, t3=t3, lexical=lexical, rerank=True, rerank_meta_out=meta_out,
        cluster_by=None, sensitivity="include", rerank_budget=budget,
    )


def _all_rows_returned(rows: list, cols: list[str], *, lexical: bool) -> None:
    got = {r.id for r in rows}
    for c in cols:
        assert f"{c}-v0" in got and f"{c}-v1" in got, f"vector rows of {c} lost"
        if lexical:
            assert f"{c}-lex" in got, f"lexical row of {c} lost"


# ── the budget object ────────────────────────────────────────────────────────


def test_the_clock_starts_at_the_first_admission_and_refusal_is_permanent() -> None:
    clock = _Clock()
    b = RerankBudget(30.0, clock=clock)
    clock.advance(500.0)  # time before the first request is not the search's rerank time
    assert b.admit() is True
    clock.advance(29.9)
    assert b.admit() is True
    clock.advance(0.2)
    assert b.admit() is False
    assert b.tripped and b.admitted == 2 and b.skipped == 1
    clock.advance(-1000.0)  # even a clock that went back does not give the budget back
    assert b.admit() is False


@pytest.mark.parametrize("seconds", [None, 0, 0.0, -3])
def test_no_budget_admits_every_request(seconds: float | None) -> None:
    clock = _Clock()
    b = RerankBudget(seconds, clock=clock)
    for _ in range(5):
        clock.advance(1e6)
        assert b.admit() is True
    assert not b.tripped and b.skipped == 0


def test_the_engines_own_deadline_degrade_ends_the_budget_at_once() -> None:
    b = RerankBudget(30.0, clock=_Clock())
    assert b.admit()
    b.note_meta({"degraded": True, "error": f"{ENGINE_DEADLINE_MARKER} (limit=budget, 30001 ms into scoring)"})
    assert b.tripped and b.admit() is False
    other = RerankBudget(30.0, clock=_Clock())
    other.note_meta({"degraded": True, "error": "Voyage AI is rate limiting the reranker"})
    other.note_meta({"degraded": False, "error": None})
    assert not other.tripped, "only the engine's deadline message ends it"


def test_the_engine_deadline_marker_is_the_text_the_engine_sends() -> None:
    src = (_REPO / "service/src/main/java/dev/nexus/service/vectors/RerankDeadlineExceededException.java").read_text()
    assert re.search(r'super\("' + re.escape(ENGINE_DEADLINE_MARKER) + r' \(limit="', src), (
        "RerankDeadlineExceededException no longer starts its message with ENGINE_DEADLINE_MARKER: the client "
        "would stop reading the engine's deadline degrade"
    )


@pytest.mark.parametrize(("cfg", "local", "expected"), [
    ({}, True, 60.0),
    ({}, False, None),
    ({"search": {"rerank_budget_seconds": 12}}, True, 12.0),
    ({"search": {"rerank_budget_seconds": 12}}, False, 12.0),
    ({"search": {"rerank_budget_seconds": "45"}}, True, 45.0),  # what `nx config set` stores
    ({"search": {"rerank_budget_seconds": " 7.5 "}}, False, 7.5),
    ({"search": {"rerank_budget_seconds": "0"}}, True, None),
    ({"search": {"rerank_budget_seconds": 0}}, True, None),
    ({"search": {"rerank_budget_seconds": -1}}, True, 60.0),
    ({"search": {"rerank_budget_seconds": "-1"}}, True, 60.0),
    ({"search": {"rerank_budget_seconds": "soon"}}, True, 60.0),
    ({"search": {"rerank_budget_seconds": "nan"}}, True, 60.0),
    ({"search": {"rerank_budget_seconds": True}}, False, None),
])
def test_the_budget_a_search_gets_from_config(cfg: dict, local: bool, expected: float | None) -> None:
    assert RerankBudget.for_search(cfg, local_mode=local).seconds == expected


def test_a_call_scored_before_the_budget_ran_out_joins_the_degrade_only_when_something_was_refused() -> None:
    clock = _Clock()
    b = RerankBudget(10.0, clock=clock)
    assert b.admit()
    meta = _ok_meta()
    b.stamp(meta)
    assert meta["degraded"] is False, "nothing refused: the page is fully scored and reports what the engine said"
    clock.advance(11.0)
    assert b.admit() is False
    b.stamp(meta)
    assert meta["degraded"] is True and meta["rerank_budget_spent"] is True
    assert "vector order" in meta["error"]


# ── the batched route ────────────────────────────────────────────────────────


@pytest.mark.parametrize("lexical", [False, True], ids=["vector-only", "lexical"])
def test_a_slow_reranker_over_many_collections_stops_within_one_budget(lexical: bool) -> None:
    cols = _cols(80)

    clock = _Clock()
    unbounded = _SlowT3(clock)
    _search(unbounded, cols, budget=RerankBudget(None, clock=clock), lexical=lexical)
    n_unbounded = len(unbounded.rerank_calls)
    assert n_unbounded >= 40, "the premise: an unbudgeted search sends one rerank request per batch and leg"

    clock = _Clock()
    t3 = _SlowT3(clock)
    budget = RerankBudget(_BUDGET_S, clock=clock)
    meta: dict = {}
    rows = _search(t3, cols, budget=budget, lexical=lexical, meta_out=meta)

    # Requests admitted before the budget ran out are in flight together (one per pool worker); each takes
    # _COST_S, so the budget admits its own span of them plus at most the workers' width.
    most = int(_BUDGET_S // _COST_S) + _WORKERS
    assert len(t3.rerank_calls) <= most, f"{len(t3.rerank_calls)} rerank requests for a {_BUDGET_S:g} s budget"
    assert len(t3.rerank_calls) < n_unbounded // 2
    # retrieval is whole: every collection's rows are in the page
    _all_rows_returned(rows, cols, lexical=lexical)
    unranked = [c for c in t3.calls if not c["rerank"]]
    assert unranked, "the remaining batches were still retrieved, without rerank"
    for c in unranked:
        assert "rerank_max_candidates" not in c["kw"] and "rerank_skip_ids" not in c["kw"]
    assert budget.skipped > 0


def test_every_collection_reports_the_degrade_so_the_page_is_not_a_mix_of_scales() -> None:
    cols = _cols(40)
    clock = _Clock()
    t3 = _SlowT3(clock)
    meta: dict[str, dict] = {}
    _search(t3, cols, budget=RerankBudget(_BUDGET_S, clock=clock), lexical=True, meta_out=meta)

    scored = {c for call in t3.rerank_calls for c in call["cols"]}
    assert scored and len(scored) < len(cols), "premise: some collections were scored, some were not"
    assert set(meta) == set(cols)
    for col, m in meta.items():
        assert m["degraded"] is True, f"{col} is not reported degraded"
        assert m["rerank_budget_spent"] is True
        assert "rerank" in m["error"] and "vector order" in m["error"]


def test_a_batch_that_fails_and_falls_back_to_one_request_per_collection_stays_within_the_budget() -> None:
    cols = _cols(60)

    clock = _Clock()
    unbounded = _SlowT3(clock, fail_multi_collection_rerank=True)
    _search(unbounded, cols, budget=RerankBudget(None, clock=clock), lexical=True)
    n_unbounded = len(unbounded.rerank_calls)
    assert n_unbounded >= 3 * 30, "premise: a failed batch reranks again for every collection it holds"

    clock = _Clock()
    t3 = _SlowT3(clock, fail_multi_collection_rerank=True)
    rows = _search(t3, cols, budget=RerankBudget(_BUDGET_S, clock=clock), lexical=True)

    assert len(t3.rerank_calls) <= int(_BUDGET_S // _COST_S) + _WORKERS * 2, (
        "the per-collection rerun has its own pool; its workers add to those in flight"
    )
    _all_rows_returned(rows, cols, lexical=True)


def test_the_engines_own_deadline_degrade_stops_further_requests() -> None:
    cols = _cols(40)
    clock = _Clock()
    t3 = _SlowT3(clock, first_call_meta={"degraded": True, "error": f"{ENGINE_DEADLINE_MARKER} (limit=budget)"})
    budget = RerankBudget(_BUDGET_S, clock=clock)
    rows = _search(t3, cols, budget=budget, lexical=False)

    assert len(t3.rerank_calls) <= _WORKERS, "only requests already in flight when the engine said so"
    _all_rows_returned(rows, cols, lexical=False)


# The requests and the page the search made at origin/develop 76fa9ad66c-era code (before this budget existed),
# for 12 prose collections, lexical, a fast reranker: six batches of two collections, each a rerank /search and a rerank
# /hybrid-search, and the page in collection order. Frozen from a run of that code, not computed by the code under test.
_FROZEN_BATCHES = [(2 * i, 2 * i + 1) for i in range(6)]
_FROZEN_VECTOR_FIELDS = ["rerank", "rerank_max_candidates", "rerank_meta_out", "sensitivity"]
_FROZEN_HYBRID_FIELDS = ["rerank", "rerank_meta_out", "rerank_skip_ids", "sensitivity"]


def test_a_search_that_finishes_inside_the_budget_sends_what_it_sent_before() -> None:
    cols = _cols(12)
    clock = _Clock()
    t3 = _SlowT3(clock, cost=0.5)  # 12 requests, 6 s: well inside the default budget
    meta: dict = {}
    rows = _search(t3, cols, budget=RerankBudget.for_search({}, local_mode=True, clock=clock), lexical=True, meta_out=meta)

    expected = sorted(
        [("search", tuple(cols[i] for i in batch), True, _FROZEN_VECTOR_FIELDS) for batch in _FROZEN_BATCHES]
        + [("hybrid", tuple(cols[i] for i in batch), True, _FROZEN_HYBRID_FIELDS) for batch in _FROZEN_BATCHES]
    )
    assert sorted((c["kind"], tuple(c["cols"]), c["rerank"], sorted(c["kw"])) for c in t3.calls) == expected
    assert [r.id for r in rows] == [f"{c}-{k}" for c in cols for k in ("v0", "v1", "lex")]
    assert set(meta) == set(cols) and all(m["degraded"] is False and "rerank_budget_spent" not in m for m in meta.values())


def test_the_default_is_sixty_seconds_and_a_healthy_wide_search_stays_fully_reranked() -> None:
    """The measured healthy 76-collection search took 34 s. Under the default no request is refused, every collection
    reports a clean rerank, and every row is scored where the engine scored it. Under a 30 s budget the same search
    would have come back unscored: that is the regression the default exists to avoid."""
    assert rerank_budget.DEFAULT_BUDGET_SECONDS == 60.0
    cols = _cols(76)
    for seconds, healthy in ((None, True), (30.0, False)):
        clock = _Clock()
        t3 = _SlowT3(clock, cost=0.6)  # 76 collections: 76 requests, 46 s of rerank in all
        budget = (RerankBudget.for_search({}, local_mode=True, clock=clock) if seconds is None
                  else RerankBudget(seconds, clock=clock))
        meta: dict = {}
        rows = _search(t3, cols, budget=budget, lexical=True, meta_out=meta)
        if healthy:
            assert 35 < clock.t - 1000.0 < 55, "the premise: a healthy search of 35 to 55 s"
        assert (not budget.tripped) is healthy
        assert all(m["degraded"] is (not healthy) for m in meta.values())
        if healthy:
            assert all("rerank_score" in r.metadata for r in rows)


def test_a_slow_engine_stops_after_about_one_engine_deadline_whatever_the_budget_is() -> None:
    """The engine's own deadline degrade is the brake for a slow machine: the 60 s default is only for healthy ones."""
    cols = _cols(76)
    clock = _Clock()
    t3 = _SlowT3(clock, cost=31.0, first_call_meta={"degraded": True, "error": f"{ENGINE_DEADLINE_MARKER} (limit=budget, 3 of 6 sub-batches)"})
    budget = RerankBudget.for_search({}, local_mode=True, clock=clock)
    meta: dict = {}
    rows = _search(t3, cols, budget=budget, lexical=True, meta_out=meta)

    assert budget.tripped and budget.seconds == 60.0
    assert len(t3.rerank_calls) <= _WORKERS, "no request is started after the first engine deadline degrade"
    _all_rows_returned(rows, cols, lexical=True)
    assert len({m["error"] for m in meta.values()}) == 1, "one reason across the search, scored collections included"
    assert all(m["degraded"] and m["rerank_budget_spent"] for m in meta.values())


def test_every_collection_of_a_search_past_its_budget_reports_the_same_words() -> None:
    cols = _cols(80)
    clock = _Clock()
    t3 = _SlowT3(clock)
    meta: dict = {}
    _search(t3, cols, budget=RerankBudget(_BUDGET_S, clock=clock), lexical=True, meta_out=meta)
    scored = [c for c in cols if any(call["cols"] and c in call["cols"] for call in t3.rerank_calls)]
    assert scored and len(scored) < len(cols), "the premise: some collections were scored, some skipped"
    assert len({m["error"] for m in meta.values()}) == 1
    (text,) = {m["error"] for m in meta.values()}
    assert rerank_budget.REMEDY in text and "engine log" not in text


def test_a_budget_spent_degrade_is_a_real_one_not_the_benign_all_sensitive_case() -> None:
    """``benign_held_degrades`` leaves out a collection whose rows are all sensitive and unscored; a collection
    skipped for the budget looks the same on its rows and must still count as degraded."""
    col = _cols(1)[0]
    held = SearchResult(id="s", content="secret", distance=0.1, collection=col, metadata={"sensitive": True})
    engine_degrade = {"degraded": True, "error": "every rerankable row is sensitive", "model": None}
    assert se.benign_held_degrades({col: dict(engine_degrade)}, [held]) == {col}, "the premise: the exemption exists"
    budget = RerankBudget(10.0, clock=_Clock())
    budget._reason = "spent"  # noqa: SLF001 - a tripped budget
    assert se.benign_held_degrades({col: budget.skipped_meta()}, [held]) == set()
    stamped = dict(engine_degrade)
    budget._skipped = 1  # noqa: SLF001
    budget.stamp(stamped)
    assert se.benign_held_degrades({col: stamped}, [held]) == set(), "a stamped call is a real degrade too"


def test_the_default_budget_from_config_applies_in_local_mode_and_not_in_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    cols = _cols(40)
    real_load = se.load_config
    real_for_search = RerankBudget.for_search.__func__  # type: ignore[attr-defined]

    def run(local: bool, search_cfg: dict | None) -> int:
        monkeypatch.setattr(se, "is_local_mode", lambda: local)
        monkeypatch.setattr(se, "load_config", lambda: {**real_load(), "search": {**real_load().get("search", {}), **(search_cfg or {})}})
        clock = _Clock()
        t3 = _SlowT3(clock)
        monkeypatch.setattr(
            RerankBudget, "for_search",
            classmethod(lambda cls, cfg, *, local_mode, clock_=clock: real_for_search(cls, cfg, local_mode=local_mode, clock=clock_)),
        )
        search_cross_corpus("q", cols, n_results=60, t3=t3, lexical=True, rerank=True, cluster_by=None,
                            sensitivity="include")
        return len(t3.rerank_calls)

    local = run(True, None)
    cloud = run(False, None)
    cloud_explicit = run(False, {"rerank_budget_seconds": _BUDGET_S})
    assert local <= int(rerank_budget.DEFAULT_BUDGET_SECONDS // _COST_S) + _WORKERS
    assert cloud >= 40, "cloud keeps scoring every batch unless search.rerank_budget_seconds says otherwise"
    assert cloud_explicit <= int(_BUDGET_S // _COST_S) + _WORKERS


@pytest.mark.parametrize("lexical", [False, True], ids=["vector-only", "lexical"])
def test_a_search_over_a_few_collections_is_reranked_in_every_request_even_with_a_slow_reranker(lexical: bool) -> None:
    """Four collections, 3 s a rerank request: up to 8 requests (one per collection and leg), 24 s in all, inside the 30 s budget. Nothing is dropped."""
    cols = _cols(4)
    clock = _Clock()
    t3 = _SlowT3(clock, cost=3.0)
    meta: dict = {}
    rows = _search(t3, cols, budget=RerankBudget(_BUDGET_S, clock=clock), lexical=lexical, meta_out=meta)

    assert t3.calls and all(c["rerank"] for c in t3.calls), [(c["kind"], len(c["cols"]), c["rerank"]) for c in t3.calls]
    assert all(m["degraded"] is False and "rerank_budget_spent" not in m for m in meta.values())
    _all_rows_returned(rows, cols, lexical=lexical)
    assert any("rerank_score" in r.metadata for r in rows)


def test_wall_time_of_a_slow_search_is_one_budget_not_the_sum_of_every_request() -> None:
    """Real sleeps, a scaled-down budget: the unbudgeted search takes calls x cost / workers, the budgeted one about one budget."""
    cols = _cols(80)
    cost, budget_s = 0.1, 0.2

    t3 = _SlowT3(_Clock(), cost=0.0, sleep=cost)
    start = time.monotonic()
    _search(t3, cols, budget=RerankBudget(None), lexical=True)
    unbounded_wall = time.monotonic() - start
    n_unbounded = len(t3.rerank_calls)

    t3 = _SlowT3(_Clock(), cost=0.0, sleep=cost)
    start = time.monotonic()
    rows = _search(t3, cols, budget=RerankBudget(budget_s), lexical=True)
    wall = time.monotonic() - start

    # fewer rerank=true requests STARTED, not only fewer finished: each one that starts occupies the engine's queue
    assert len(t3.rerank_calls) < n_unbounded // 2
    waves = int(budget_s // cost) + 1
    assert len(t3.rerank_calls) <= _WORKERS * waves, "a wave of workers for every request-time the budget spans"
    assert t3.max_in_flight <= _WORKERS
    assert wall < unbounded_wall * 0.7, f"{wall:.2f} s against {unbounded_wall:.2f} s unbudgeted"
    assert wall < budget_s + 3 * cost + 0.5, "one budget, plus the requests in flight, plus retrieval"
    _all_rows_returned(rows, cols, lexical=True)


# ── the per-collection route ────────────────────────────────────────────────


class _PerCollectionT3(_SlowT3):
    """The engine route: one request per model group. The engine refuses a group it believes mixes models, so
    the client sends one request per collection, each with its own rerank."""

    supports_per_collection_search = True
    serve_groups = False

    def search_per_collection(self, query, collection_names, *, per_collection_k, limit, rerank=False,
                              rerank_meta_out=None, **kw):
        if len(collection_names) > 1 and not self.serve_groups:
            raise VectorServiceError("HTTP 400: mixed embedding models in one combined-query call", code=400)
        if rerank:
            self._rerank("per_collection", collection_names, {"rerank_meta_out": rerank_meta_out, **kw})
        else:
            with self.lock:
                self.calls.append({"kind": "per_collection", "cols": list(collection_names), "rerank": False, "kw": dict(kw)})
        rows = [{"id": f"{col}-v{i}", "content": f"text {col} {i}", "distance": 0.1 + 0.01 * i, "collection": col,
                 **({"rerank_score": 0.9 - 0.1 * i} if rerank else {})} for col in collection_names for i in range(2)]
        return {
            "results": rows,
            "per_collection": [{"collection": col, "raw_count": 2, "dropped": 0, "min_raw_distance": 0.1,
                                "min_dropped_distance": None, "error": None, "error_kind": None}
                               for col in collection_names],
            "skipped_collections": [],
        }


@pytest.mark.parametrize("lexical", [False, True], ids=["vector-only", "lexical"])
def test_the_per_collection_route_stops_within_the_same_budget(monkeypatch: pytest.MonkeyPatch, lexical: bool) -> None:
    monkeypatch.setenv(PER_COLLECTION_ROUTE_ENV, "1")
    monkeypatch.setattr(se, "_mixed_model_groups", {})
    cols = _cols(60)

    clock = _Clock()
    unbounded = _PerCollectionT3(clock)
    _search(unbounded, cols, budget=RerankBudget(None, clock=clock), lexical=lexical)
    assert len(unbounded.rerank_calls) >= 60, "premise: a group split per collection reranks once per collection"

    monkeypatch.setattr(se, "_mixed_model_groups", {})
    clock = _Clock()
    t3 = _PerCollectionT3(clock)
    meta: dict[str, dict] = {}
    rows = _search(t3, cols, budget=RerankBudget(_BUDGET_S, clock=clock), lexical=lexical, meta_out=meta)

    assert len(t3.rerank_calls) <= int(_BUDGET_S // _COST_S) + _WORKERS
    got = {r.id for r in rows}
    for c in cols:
        assert f"{c}-v0" in got and f"{c}-v1" in got, f"rows of {c} lost"
        if lexical:
            assert f"{c}-lex" in got
    assert set(meta) == set(cols)
    assert all(m["degraded"] and m["rerank_budget_spent"] for m in meta.values())
    for c in t3.calls:
        if not c["rerank"]:
            assert "rerank_max_candidates" not in c["kw"]


# ── the MCP search tool: more rows, one budget ───────────────────────────────


def test_the_mcp_search_spends_one_budget_across_its_refetch_rounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """When identical chunks collapse the page below the rows asked for, the tool searches again for more. The
    rounds are one client search and share one budget."""
    seen: list[Any] = []
    chash = "aa" * 32

    def fake_search(query: str, target: list[str], **kw: Any) -> list:
        seen.append(kw.get("rerank_budget"))
        # every fetched row is the same chunk: the page collapses to one row and the pool is not exhausted
        return [SearchResult(id=f"r{i}", content="same text", distance=0.1 + i * 0.001,
                             collection="rdr__1-53__bge-base-en-v15-768__v1", metadata={"chunk_text_hash": chash})
                for i in range(kw["n_results"])]

    class _T3:
        supports_server_rerank = False

    monkeypatch.setattr(core, "_get_t3", lambda: _T3())
    monkeypatch.setattr(core, "_resolve_corpus_target", lambda corpus, t3, **kw: ["rdr__1-53"])
    monkeypatch.setattr("nexus.search_engine.search_cross_corpus", fake_search)
    monkeypatch.setattr("nexus.search_engine.apply_ranking_boosts", lambda results, **kw: results)
    monkeypatch.setattr(core, "_search_taxonomy", lambda: None)
    monkeypatch.setattr(core, "_get_catalog", lambda: None)
    monkeypatch.setattr(core, "_get_t1", lambda: (_ for _ in ()).throw(RuntimeError("no T1 in this test")))

    core._page_cache_invalidate()
    try:
        core.search(query="same", corpus="rdr", threshold=float("inf"), limit=10)
    finally:
        core._page_cache_invalidate()

    assert len(seen) >= 2, "premise: the collapsed page forced a refetch round"
    assert all(isinstance(b, RerankBudget) for b in seen)
    assert len({id(b) for b in seen}) == 1, "each round made its own budget"


def test_the_mcp_search_page_is_the_unranked_page_with_the_degrade_named_when_the_budget_runs_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the production MCP tool: the page a budget-limited search returns is the page the same search
    returns with no rerank at all (never scored rows ahead of unscored ones), every row is still there, and the
    note says why."""
    cols = _cols(60)

    class _T3(_SlowT3):
        pass

    def run(rerank_capable: bool, budget_s: float | None) -> Any:
        t3 = _T3(_Clock(), cost=0.0, sleep=0.03)
        t3.supports_server_rerank = rerank_capable
        real_load = se.load_config
        cfg = {**real_load(), "search": {**real_load().get("search", {}), "rerank_budget_seconds": budget_s or 0}}
        monkeypatch.setattr(se, "load_config", lambda *a, **k: cfg)
        monkeypatch.setattr(nexus_config, "load_config", lambda *a, **k: cfg)
        t3.list_collections = lambda: [
            {"name": c, "count": 3, "content_type": "knowledge", "owner_id": c.partition("__")[2],
             "embedding_model": "voyage-context-3", "lifecycle_state": "live"} for c in cols
        ]
        mcp_infra.inject_t3(t3)
        monkeypatch.setattr(core, "_resolve_corpus_target", lambda corpus, t3_, **kw: cols)
        monkeypatch.setattr(core, "_search_taxonomy", lambda: None)
        monkeypatch.setattr(core, "_get_catalog", lambda: None)
        monkeypatch.setattr(core, "_search_telemetry_sink", lambda: None)
        monkeypatch.setattr(core, "_get_t1", lambda: (_ for _ in ()).throw(RuntimeError("no T1 in this test")))
        core._page_cache_invalidate()
        try:
            structured = core.search(query="q", corpus="knowledge", lexical=True, structured=True, limit=100,
                                     threshold=float("inf"), cluster_by="")
            # the second read is served from the page cache, which carries the note of the entry it returns
            text = core.search(query="q", corpus="knowledge", lexical=True, limit=100,
                               threshold=float("inf"), cluster_by="")
        finally:
            core._page_cache_invalidate()
            mcp_infra.inject_t3(None)
        return t3, structured, text

    t3_off, plain, _ = run(False, None)
    t3, limited, text = run(True, 0.1)

    assert len(t3.rerank_calls) < 40, "premise: the budget cut the reranking short (60 collections, about 60 requests unbudgeted)"
    assert t3.rerank_calls, "premise: some rows were scored before it did"
    assert limited["ids"] == plain["ids"], "scored and unscored rows were not interleaved by score"
    assert len(limited["ids"]) == len(plain["ids"]) > 0
    assert "rerank stopped for this search" in text
    assert "calibrated distance order" in text
