# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""nexus-5rs3i: a service that is configured but not answering is not an empty store.

A plugin MCP server started while the start-at-login service was still coming up answered
``search`` with ``No collections match corpus 'knowledge'``, which reads as "your notes are gone".
The collection listing swallowed the engine's 503 into ``[]`` (``HttpVectorClient.list_collections``
non-strict contract) and the MCP names cache then held that ``[]`` as a real, empty answer.

The names readers (``get_collection_names`` and the MCP corpus resolution) raise
``ServiceNotReadyError``; ``get_collection_row``, the identity read the write path, corpus
resolution and gc share, keeps its old contract and answers ``None`` on a failed listing. A failed
refresh is remembered for a few seconds so a burst of row lookups pays the gateway retries once.

These tests run the real vector client over a real socket (an in-process server that behaves like
the engine's ``/v1/vectors/stats`` while it is starting: 503, then 200), so the status the client
really sees, and the cache the tools really read, are what is tested. Only the endpoint resolver
and the gateway-retry sleep schedule are replaced, both nexus-owned module attributes.
"""
from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from structlog.testing import capture_logs

import nexus.db.gateway_backoff as gb
import nexus.db.http_vector_client as hvc
import nexus.mcp_infra as mcp_infra
from nexus.mcp import core
from tests._module_seam import module_time
from tests._epipe_server import (
    order_rst_before_the_first_write,
    record_transport_reasons,
    resetting_server,
    skip_on_windows,
)

_NO_COLLECTIONS = "No collections match corpus"

#: The longest a gated stats request waits for its gate; a bound, so a test that never opens it ends.
_GATE_LIMIT_S = 10.0

#: How long a test's end waits for the background fan-out counts refresh (nexus-vpa9q) to finish.
#: The engine is still serving then, so it ends in milliseconds; the bound is for a wedged one.
_REFRESH_DRAIN_S = 30.0


class _Engine(BaseHTTPRequestHandler):
    """The slice of the engine a collection listing reads."""

    stats_status = 200
    stats_rows: list[dict] = []
    #: The body a non-200 stats answer carries, and the Retry-After header it sends (None: no header).
    stats_error_body: dict = {"error": "vector backend not serving yet"}
    stats_retry_after: str | None = None
    stats_hits = 0
    #: When set, a stats request announces itself on ``stats_arrived`` and answers only once
    #: the gate opens (or after ``_GATE_LIMIT_S``): a request that is in flight when a test ends.
    stats_gate: threading.Event | None = None
    stats_arrived = threading.Event()
    #: When set, only the counts listing (a stats request without ``fields=routing``, the one the background
    #: fan-out refresh sends) waits for it, so a test can order that refresh after its own search.
    counts_gate: threading.Event | None = None

    def log_message(self, *args):  # silence
        pass

    def _serve(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        if self.path.startswith("/v1/vectors/stats"):
            type(self).stats_hits += 1
            if (gate := type(self).stats_gate) is not None:
                type(self).stats_arrived.set()
                gate.wait(_GATE_LIMIT_S)
            if (counts_gate := type(self).counts_gate) is not None and "fields=routing" not in self.path:
                counts_gate.wait(_GATE_LIMIT_S)
            status, payload = type(self).stats_status, type(self).stats_rows
            if status != 200:
                payload = type(self).stats_error_body
        else:
            status, payload = 404, {"error": "not found"}
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if status != 200 and type(self).stats_retry_after is not None:
            self.send_header("Retry-After", type(self).stats_retry_after)
        self.end_headers()
        self.wfile.write(body)

    do_GET = _serve
    do_POST = _serve


def _stop_engine(server: ThreadingHTTPServer, thread: threading.Thread) -> bool:
    """End a test's engine without leaving a request of the test's own to outlive it.

    A search on a not-ready engine starts the background fan-out counts refresh
    (``mcp_infra.get_fanout_counts``) and returns without it: the refresh is still asking the
    engine when the test ends. Closing the engine first sent that request to a closed port,
    where the vector client's connection-refused branch waits up to 12 s for a lease
    republication, far past the 2 s ``reset_singletons`` gives it. The thread then ran into the
    next test on the worker (listing that test's engine, so a not-ready reader found a fresh
    cache and did not raise) or past the last one (a late storage touch). So: open any gate,
    let the refresh finish against the live engine, and only then close it. Returns whether the
    refresh finished in time (the fixture asserts it, after its own ``reset_singletons`` so the
    singleton lint, which reads the fixture body, sees the reset).
    """
    for gate in (_Engine.stats_gate, _Engine.counts_gate):
        if gate is not None:
            gate.set()
    drained = mcp_infra.join_fanout_counts_refresh(_REFRESH_DRAIN_S)
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)
    return drained


@pytest.fixture
def engine(monkeypatch):
    _Engine.stats_status = 200
    _Engine.stats_rows = []
    _Engine.stats_error_body = {"error": "vector backend not serving yet"}
    _Engine.stats_retry_after = None
    _Engine.stats_hits = 0
    _Engine.stats_gate = None
    _Engine.counts_gate = None
    _Engine.stats_arrived = threading.Event()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Engine)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(hvc, "_resolve_endpoint", lambda: (f"http://127.0.0.1:{server.server_port}", "tok"))
    monkeypatch.setattr(hvc, "_GATEWAY_RETRY_SLEEPS", (0.0, 0.0))
    # No failure memory by default: the tests that flip the engine from 503 to 200 expect the
    # very next read to see it. The memo tests set a window.
    monkeypatch.setattr(mcp_infra, "_COLLECTIONS_REFRESH_FAILURE_MEMO", 0.0)
    mcp_infra.reset_singletons()
    mcp_infra.inject_t3(hvc.HttpVectorClient(tenant=hvc._process_default_tenant()))
    try:
        yield _Engine
    finally:
        drained = _stop_engine(server, thread)
        mcp_infra.reset_singletons()
        assert drained, f"the fan-out counts refresh was still running {_REFRESH_DRAIN_S} s after the test ended"


def _assert_not_answering_message(text: str) -> None:
    """The local wording: no claim that the service is starting, no empty-store reading, no
    claim that a search ran, and the doctor pointer exactly once."""
    assert _NO_COLLECTIONS not in text
    assert "not answering" in text
    assert "This is not an empty store" in text
    assert "just after login or a restart" in text
    assert "retry in a few seconds" in text
    assert text.count("nx doctor") == 1
    assert "starting" not in text
    assert "nothing was searched" not in text


@pytest.mark.parametrize("status", [502, 503, 504])
def test_search_on_a_service_that_answers_not_ready_says_it_is_not_answering(engine, status):
    engine.stats_status = status
    _assert_not_answering_message(core._search_render("anything", corpus="knowledge", sensitivity="include"))
    # The retry schedule really ran: the empty answer was reached the long way round.
    assert engine.stats_hits > 1


def test_search_on_an_engine_serving_migration_only_says_what_it_waits_for_not_that_it_is_not_answering(engine, monkeypatch):
    """nexus-p2m1x.35: the engine answers 503 ``boot_floor`` while it finishes its migration, and on an upgrade of
    a large store that can outlast the client's minute of retries. The search then says what the CLI says
    (``EngineBootFloorError``): what the engine waits for, that it takes a few minutes, and where to look;
    never "not answering", which tells the user nothing is running."""
    engine.stats_status = 503
    engine.stats_retry_after = "5"
    engine.stats_error_body = {
        "error": "the engine is serving migration-only", "reason": "boot_floor", "missing": ["name_key_drop_move"],
    }
    # The floor's minute of retries is the transport's and is not under test: one retry, no real sleep.
    monkeypatch.setattr(gb, "BOOT_FLOOR_WAIT_S", 5.0)
    module_time(monkeypatch, hvc).sleep = lambda seconds: None
    # The search starts the background counts refresh before its own listing. Held here until the search has spent the
    # floor's window, so the refresh meets a floor already waited out and reads /v1/status, every run: the order that
    # came up once in three on native Windows (nexus-p2m1x.35).
    engine.counts_gate = threading.Event()
    # That status read resolves the endpoint through its own resolver, not the ``hvc._resolve_endpoint`` the fixture
    # replaced, so unreplaced it reached the process's storage config from the refresh thread. This engine's answer:
    # the floor is still up, waiting on the drop move.
    status_reads: list[int] = []
    monkeypatch.setattr(gb, "_fetch_engine_status", lambda: status_reads.append(1) or {
        "boot_floor": {"held": False, "missing": ["name_key_drop_move"]},
    })

    text = " ".join(core._search_render("anything", corpus="knowledge", sensitivity="include").split())
    engine.counts_gate.set()
    assert mcp_infra.join_fanout_counts_refresh(_REFRESH_DRAIN_S), "the counts refresh did not finish"
    assert status_reads == [1], "the refresh met the floor after the search had waited it out and read /v1/status once"

    assert engine.stats_hits > 1, "the floor's retry really ran before the message"
    assert "migration-only" in text
    assert "name-key drop move" in text, text
    assert "calling this tool again works" in text, "an agent has a tool to call, not a command to run"
    assert "hours" not in text, "the drop move alone is short"
    assert "nx doctor" in text
    for generic in ("Run the command", "not answering", "HTTP 503", "HTTPStatusError", _NO_COLLECTIONS):
        assert generic not in text, (generic, text)


def test_search_on_a_service_that_is_not_listening_yet_says_it_is_not_answering(monkeypatch):
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()  # nothing listens here: connection refused
    monkeypatch.setattr(hvc, "_resolve_endpoint", lambda: (f"http://127.0.0.1:{port}", "tok"))
    monkeypatch.setattr(hvc, "_GATEWAY_RETRY_SLEEPS", (0.0, 0.0))
    monkeypatch.setattr(hvc, "_wait_for_lease_republication", lambda: None)
    mcp_infra.reset_singletons()
    mcp_infra.inject_t3(hvc.HttpVectorClient(tenant=hvc._process_default_tenant()))
    try:
        _assert_not_answering_message(core._search_render("anything", corpus="knowledge", sensitivity="include"))
    finally:
        mcp_infra.reset_singletons()


def test_search_on_a_service_that_resets_the_connection_says_it_is_not_answering(monkeypatch):
    """A connection dropped mid-request (the supervisor killed the JVM): the server reads the request,
    then closes with an RST, which the client, already waiting on its read, sees as a
    ConnectionResetError. Resetting on accept instead raced connect() and setsockopt (EINVAL on
    macOS, 3 of 80 runs at 8-wide in the nexus-40fjk confirmation)."""
    with resetting_server(after_request=True) as server:
        reasons = record_transport_reasons(monkeypatch)
        monkeypatch.setattr(hvc, "_resolve_endpoint", lambda: (server.base_url, "tok"))
        monkeypatch.setattr(hvc, "_GATEWAY_RETRY_SLEEPS", (0.0, 0.0))
        monkeypatch.setattr(hvc, "_wait_for_lease_republication", lambda: None)
        monkeypatch.setattr(mcp_infra, "_COLLECTIONS_REFRESH_FAILURE_MEMO", 0.0)
        mcp_infra.reset_singletons()
        mcp_infra.inject_t3(hvc.HttpVectorClient(tenant=hvc._process_default_tenant()))
        try:
            text = core._search_render("anything", corpus="knowledge", sensitivity="include")
            _assert_not_answering_message(text)
            assert "(connection reset)" in text
            # Non-vacuity: the classifier saw the read-side reset this test is about.
            assert reasons and set(reasons) == {ConnectionResetError}, reasons
        finally:
            mcp_infra.reset_singletons()


@skip_on_windows
def test_search_on_a_service_that_breaks_the_pipe_says_it_is_not_answering(monkeypatch):
    """nexus-40fjk: a client that writes its request after the restarting service's RST gets EPIPE
    (BrokenPipeError), not ECONNRESET. Same restart, same text. tests/_epipe_server.py says how the
    EPIPE is ordered on macOS and Linux without sleeps."""
    with resetting_server() as server:
        order_rst_before_the_first_write(monkeypatch, server)
        reasons = record_transport_reasons(monkeypatch)
        monkeypatch.setattr(hvc, "_resolve_endpoint", lambda: (server.base_url, "tok"))
        monkeypatch.setattr(hvc, "_GATEWAY_RETRY_SLEEPS", (0.0, 0.0))
        monkeypatch.setattr(hvc, "_wait_for_lease_republication", lambda: None)
        monkeypatch.setattr(mcp_infra, "_COLLECTIONS_REFRESH_FAILURE_MEMO", 0.0)
        mcp_infra.reset_singletons()
        mcp_infra.inject_t3(hvc.HttpVectorClient(tenant=hvc._process_default_tenant()))
        try:
            text = core._search_render("anything", corpus="knowledge", sensitivity="include")
            _assert_not_answering_message(text)
            assert "(connection reset)" in text
            # Non-vacuity: every failure the client classified was a write-side EPIPE.
            assert reasons and set(reasons) == {BrokenPipeError}, reasons
        finally:
            mcp_infra.reset_singletons()


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda: core._search_render("anything", corpus="knowledge", sensitivity="include"), id="search"),
        pytest.param(lambda: core.query("anything", corpus="knowledge"), id="query"),
        pytest.param(lambda: core.store_list(), id="store_list"),
        pytest.param(lambda: core.store_get("0" * 64), id="store_get"),
        pytest.param(lambda: core.collection_list(), id="collection_list"),
    ],
)
def test_every_collection_reading_tool_says_not_answering_not_empty(engine, call):
    engine.stats_status = 503
    _assert_not_answering_message(call())


def test_a_not_ready_listing_is_not_remembered_as_an_empty_store(engine):
    """The server's warm-up listing runs at start. It must not leave ``[]`` behind for the
    cache window: once the service answers, the next read sees the collections."""
    engine.stats_status = 503
    with pytest.raises(mcp_infra.ServiceNotReadyError):
        mcp_infra.get_collection_names()

    engine.stats_status = 200
    engine.stats_rows = [{"name": "knowledge__notes", "count": 3}]
    assert mcp_infra.get_collection_names() == ["knowledge__notes"]


@pytest.mark.t2_tenant
def test_the_startup_warmup_failing_does_not_poison_the_names_cache(engine):
    engine.stats_status = 503
    mcp_infra.warm_search_path()  # best-effort: swallows its own step failures

    engine.stats_status = 200
    engine.stats_rows = [{"name": "knowledge__notes", "count": 3}]
    assert mcp_infra.get_collection_names() == ["knowledge__notes"]


def test_a_genuinely_empty_store_still_says_no_collections_match(engine):
    engine.stats_status = 200
    engine.stats_rows = []
    text = core._search_render("anything", corpus="knowledge", sensitivity="include")
    assert text == "No collections match corpus 'knowledge'"
    assert core.collection_list() == "No collections found."


def test_a_hard_engine_error_is_not_reported_as_not_answering(engine):
    """A 500 is a fault, not a startup; it keeps its own error text."""
    engine.stats_status = 500
    text = core._search_render("anything", corpus="knowledge", sensitivity="include")
    assert "not answering" not in text
    assert _NO_COLLECTIONS not in text
    assert "500" in text


def test_the_local_not_ready_text_names_the_status_and_the_remedies(engine):
    engine.stats_status = 503
    text = core._search_render("anything", corpus="knowledge", sensitivity="include")
    assert text == (
        "Error: The nexus service is not answering (HTTP 503). This is not an empty store. If "
        "this was just after login or a restart, retry in a few seconds; if it persists, run "
        "`nx doctor`."
    )


def test_a_managed_endpoint_gets_no_login_or_restart_wording(engine, monkeypatch):
    import nexus.config as config

    monkeypatch.setattr(config, "is_local_mode", lambda: False)
    engine.stats_status = 503
    text = core._search_render("anything", corpus="knowledge", sensitivity="include")
    assert text == (
        "Error: The managed nexus endpoint did not answer (HTTP 503). This is not an empty "
        "store. Retry shortly; if it persists, run `nx doctor`."
    )
    assert "login" not in text and "restart" not in text


def test_the_text_is_neutral_about_the_operation(engine):
    """A write tool or a listing reaches the same text; it must not claim a search ran."""
    engine.stats_status = 503
    for text in (core.collection_list(), core.store_list()):
        assert "search" not in text.lower()


def test_mcp_tool_error_renders_a_not_ready_error_as_its_own_text_alone():
    """Pins the ServiceNotReadyError branch of ``_mcp_tool_error``: without it the generic
    "may be unreachable" hint is appended after the text (a ConnectionError subclass would also
    get it), and the doctor pointer would be said twice."""

    class _NotReadyConnection(mcp_infra.ServiceNotReadyError, ConnectionError):
        """A not-ready error that also matches the generic connection-error test."""

    for err in (
        mcp_infra.ServiceNotReadyError("HTTP 503"),
        mcp_infra.ServiceNotReadyError("connection refused", cloud=True),
        _NotReadyConnection("connection refused"),
    ):
        out = core._mcp_tool_error("search", err)
        assert out == f"Error: {err}"
        assert "may be unreachable" not in out
        assert out.count("nx doctor") == 1


def test_a_not_ready_error_logs_one_warning_without_a_traceback():
    err = mcp_infra.ServiceNotReadyError("HTTP 503")
    with capture_logs() as logs:
        core._mcp_tool_error("search", err)
    assert [(e["log_level"], e["event"]) for e in logs] == [("warning", "mcp_search_service_not_ready")]
    assert "exc_info" not in logs[0]


def test_another_error_still_logs_an_error_with_a_traceback():
    with capture_logs() as logs:
        core._mcp_tool_error("search", RuntimeError("boom"))
    assert [(e["log_level"], e["event"]) for e in logs] == [("error", "mcp_search_failed")]
    assert logs[0]["exc_info"] is True


# ── nexus-5rs3i fix round: get_collection_row keeps its old contract ───────────────────────


_ROW_NAME = "code__nexus-1-1__voyage-code-3__v1"


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_a_failed_listing_is_no_row_for_a_write_path_caller(engine, status):
    """``HttpVectorClient._resolve_collection_row`` is what the chunk cap and the upsert byte
    budget read before a write. A listing that failed (500, or not ready) has always meant "no
    row" there, so the write goes on with its name-parsed defaults; it must not raise."""
    engine.stats_status = status
    client = mcp_infra.get_t3()
    assert client._resolve_collection_row(_ROW_NAME) is None
    assert mcp_infra.get_collection_row(_ROW_NAME) is None


def test_a_strict_read_of_a_failed_listing_raises(engine):
    """nexus-s8r5o: a caller that must not read "unreadable" as "no row" (the indexers'
    unchanged-content skip) asks with ``strict=True`` and gets the failure."""
    from nexus.db.http_vector_client import VectorServiceError

    engine.stats_status = 503
    client = mcp_infra.get_t3()
    with pytest.raises((mcp_infra.ServiceNotReadyError, VectorServiceError)):
        client._resolve_collection_row(_ROW_NAME, strict=True)
    with pytest.raises((mcp_infra.ServiceNotReadyError, VectorServiceError)):
        mcp_infra.get_collection_row(_ROW_NAME, strict=True)


def test_a_refused_listing_is_no_row_for_get_collection_row(monkeypatch):
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    monkeypatch.setattr(hvc, "_resolve_endpoint", lambda: (f"http://127.0.0.1:{port}", "tok"))
    monkeypatch.setattr(hvc, "_GATEWAY_RETRY_SLEEPS", (0.0, 0.0))
    monkeypatch.setattr(hvc, "_wait_for_lease_republication", lambda: None)
    monkeypatch.setattr(mcp_infra, "_COLLECTIONS_REFRESH_FAILURE_MEMO", 0.0)
    mcp_infra.reset_singletons()
    mcp_infra.inject_t3(hvc.HttpVectorClient(tenant=hvc._process_default_tenant()))
    try:
        assert mcp_infra.get_collection_row(_ROW_NAME) is None
    finally:
        mcp_infra.reset_singletons()


def test_get_collection_row_still_answers_from_a_healthy_listing(engine):
    engine.stats_rows = [{"name": _ROW_NAME, "count": 3, "content_type": "code", "owner_id": "o"}]
    row = mcp_infra.get_collection_row(_ROW_NAME)
    assert row is not None and row["content_type"] == "code"


_NAMES_READERS = [
    pytest.param(mcp_infra.get_collection_names, id="get_collection_names"),
    pytest.param(mcp_infra.get_live_collection_names, id="get_live_collection_names"),
    pytest.param(mcp_infra.get_collection_counts, id="get_collection_counts"),
]


@pytest.mark.parametrize("reader", _NAMES_READERS)
@pytest.mark.parametrize("status", [502, 503, 504])
def test_names_readers_raise_not_ready(engine, reader, status):
    engine.stats_status = status
    with pytest.raises(mcp_infra.ServiceNotReadyError):
        reader()


@pytest.mark.parametrize("reader", _NAMES_READERS)
def test_names_readers_raise_a_hard_error_rather_than_return_empty(engine, reader):
    engine.stats_status = 500
    with pytest.raises(hvc.VectorServiceError) as raised:
        reader()
    assert raised.value.code == 500


@pytest.mark.parametrize("status", [401, 422])
def test_a_listing_error_is_not_an_empty_store_for_the_names_readers(engine, status):
    engine.stats_status = status
    with pytest.raises(hvc.VectorServiceError):
        mcp_infra.get_collection_names()


# ── the failed-refresh memo ──────────────────────────────────────────────────────────────────


def test_a_not_ready_refresh_is_asked_once_for_calls_inside_the_memo_window(engine, monkeypatch):
    monkeypatch.setattr(mcp_infra, "_COLLECTIONS_REFRESH_FAILURE_MEMO", 60.0)
    engine.stats_status = 503

    assert mcp_infra.get_collection_row(_ROW_NAME) is None
    after_first = engine.stats_hits
    assert after_first > 0  # the listing was really requested (with its gateway retries)

    assert mcp_infra.get_collection_row(_ROW_NAME) is None
    assert engine.stats_hits == after_first  # the second call made no listing request

    # The names readers share the memo and raise the same not-ready error without a request.
    with pytest.raises(mcp_infra.ServiceNotReadyError):
        mcp_infra.get_collection_names()
    assert engine.stats_hits == after_first


def test_a_hard_error_refresh_is_also_asked_once_inside_the_window(engine, monkeypatch):
    monkeypatch.setattr(mcp_infra, "_COLLECTIONS_REFRESH_FAILURE_MEMO", 60.0)
    engine.stats_status = 500
    assert mcp_infra.get_collection_row(_ROW_NAME) is None
    after_first = engine.stats_hits
    assert mcp_infra.get_collection_row(_ROW_NAME) is None
    assert engine.stats_hits == after_first


def test_the_memo_expires_with_its_window(engine, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(mcp_infra, "_now", lambda: clock[0])
    monkeypatch.setattr(mcp_infra, "_COLLECTIONS_REFRESH_FAILURE_MEMO", 5.0)
    engine.stats_status = 503
    assert mcp_infra.get_collection_row(_ROW_NAME) is None
    after_first = engine.stats_hits

    clock[0] += 4.0
    assert mcp_infra.get_collection_row(_ROW_NAME) is None
    assert engine.stats_hits == after_first

    clock[0] += 2.0  # 6 s since the failure: past the window
    engine.stats_status = 200
    engine.stats_rows = [{"name": _ROW_NAME, "count": 3, "content_type": "code", "owner_id": "o"}]
    assert mcp_infra.get_collection_row(_ROW_NAME) is not None
    assert engine.stats_hits > after_first


def test_a_cache_invalidation_forgets_the_remembered_failure(engine, monkeypatch):
    monkeypatch.setattr(mcp_infra, "_COLLECTIONS_REFRESH_FAILURE_MEMO", 60.0)
    engine.stats_status = 503
    assert mcp_infra.get_collection_row(_ROW_NAME) is None
    after_first = engine.stats_hits

    mcp_infra.invalidate_collections_cache()  # a committed write proves the service answered
    engine.stats_status = 200
    engine.stats_rows = [{"name": _ROW_NAME, "count": 3, "content_type": "code", "owner_id": "o"}]
    assert mcp_infra.get_collection_row(_ROW_NAME) is not None
    assert engine.stats_hits > after_first


def test_a_good_cache_install_forgets_the_remembered_failure(engine, monkeypatch):
    # A listing that succeeds elsewhere inside the window (prime_collections_cache, or a
    # concurrent refresh) must not leave a forced listing re-raising the stale failure.
    monkeypatch.setattr(mcp_infra, "_COLLECTIONS_REFRESH_FAILURE_MEMO", 60.0)
    engine.stats_status = 503
    assert mcp_infra.get_collection_row(_ROW_NAME) is None
    after_first = engine.stats_hits

    row = {"name": _ROW_NAME, "count": 3, "content_type": "code", "owner_id": "o"}
    mcp_infra.prime_collections_cache([row])
    engine.stats_status = 200
    engine.stats_rows = [row]
    assert mcp_infra.get_collection_counts(max_age=0) == {_ROW_NAME: 3}
    assert engine.stats_hits > after_first


# ── the background counts refresh does not outlive its test ───────────────────────────────────


def test_a_counts_refresh_in_flight_when_a_test_ends_is_finished_before_the_next_test(pytester):
    """A search on a not-ready engine starts ``get_fanout_counts``'s background refresh and returns
    while the refresh is still asking. Two nested tests, the first ending with a refresh blocked
    in the engine: the second must find no refresh thread alive. Before the engine fixture drained
    the refresh ahead of closing the engine, the thread outlived ``reset_singletons`` (nexus-uca6q)
    and the second test saw it: the source of two CI reds, a late storage touch and a not-ready
    reader that did not raise."""
    pytester.makepyfile(
        """
        import threading
        import nexus.mcp_infra as mcp_infra
        from tests.test_mcp_service_starting import engine  # noqa: F401  (the fixture under test)

        def test_1_ends_with_a_refresh_in_flight(engine):
            engine.stats_gate = threading.Event()
            mcp_infra.get_fanout_counts()  # a cold cache: starts the background refresh
            assert engine.stats_arrived.wait(10), "the refresh never reached the engine"

        def test_2_finds_no_refresh_alive(engine):
            thread = mcp_infra._fanout_counts_refresh
            assert thread is not None, "test_1 started no refresh: the pin is vacuous"
            assert not thread.is_alive()
        """
    )
    result = pytester.runpytest_inprocess("-p", "no:randomly", "-p", "no:cacheprovider", "-q")
    result.assert_outcomes(passed=2)
