"""The nexus-3rc7t.37 pre-admission HTTP probe uses only the private listener."""

from __future__ import annotations

import json
from collections import defaultdict, deque
from collections.abc import Callable, Iterator, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

import pytest

from nexus.db.client_identity import CLIENT_VERSION_HEADER, client_version
from nexus.db.pg_upgrade import engine_requests
from nexus.db.pg_upgrade.engine_requests import SmokeResult

_CATALOG = "/v1/catalog/list?limit=1"
_STATS = "/v1/vectors/stats?lifecycle_state=live"
_SEARCH = "/v1/vectors/search"
_BGE = "bge-base-en-v15-768"
_VOYAGE = "voyage-code-3"
_DOCUMENT = {"documents": [{"tumbler": "1.1.1"}], "count": 1}


def _holds(**collections: str | None) -> Callable[[], dict[str, str | None]]:
    """What the database itself says it holds: model group to a collection of it that has a document."""
    groups = {{"bge": _BGE, "voyage": _VOYAGE}[model]: name for model, name in collections.items()}
    return lambda: groups


_EMPTY = _holds()


class _Engine:
    def __init__(self) -> None:
        self.versions: list[str | None] = []
        self.calls: list[tuple[str, str, str | None, Any]] = []
        self.responses: dict[str, deque[tuple[int, Any]]] = defaultdict(deque)
        self.port = 0

    def reply(self, path: str, body: Any, *, status: int = 200) -> None:
        self.responses[path].append((status, body))

    def ready(
        self, *, version: str = "1.0.3", models: Sequence[str] = (_BGE,),
    ) -> None:
        self.reply("/health", {"status": "ok", "db": "up"})
        self.reply("/version", {"release_version": version, "embedding_models": models})
        self.reply("/v1/status", {"boot_floor": {"held": True, "missing": []}})
        self.reply(_CATALOG, {"documents": [], "count": 0})


@pytest.fixture
def engine() -> Iterator[_Engine]:
    engine = _Engine()

    class Handler(BaseHTTPRequestHandler):
        def _handle(self) -> None:
            size = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(size)) if size else None
            engine.calls.append((self.command, self.path, self.headers.get("Authorization"), body))
            engine.versions.append(self.headers.get(CLIENT_VERSION_HEADER))
            responses = engine.responses[self.path]
            status, payload = responses.popleft() if responses else (500, {"error": "unexpected request"})
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            if status == 302:
                self.send_header("Location", "/decoy")
            self.end_headers()
            self.wfile.write(data)

        do_GET = _handle
        do_POST = _handle

        def log_message(self, format: str, *args: Any) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        engine.port = server.server_port
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield engine
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_checks_readiness_catalog_and_one_search_per_reported_model_group(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("no_proxy", "")
    engine.reply("/health", {"status": "error", "db": "down"}, status=503)
    engine.reply("/v1/status", {"boot_floor": {"held": False, "missing": ["gate3_latch"]}})
    engine.ready(models=(_BGE, _VOYAGE))
    engine.reply(_STATS, [
        {"name": "first", "count": 2, "embedding_model": _BGE},
        {"name": "second", "count": 1, "embedding_model": _BGE},
        {"name": "voyage", "count": 1, "embedding_model": _VOYAGE},
        {"name": "empty", "count": 0, "embedding_model": "voyage-context-3"},
    ])
    engine.reply(_SEARCH, [{"id": "seed1", "collection": "first", "distance": 0.2}])
    engine.reply(_SEARCH, [{"id": "seed2", "collection": "voyage", "distance": 0.3}])

    assert engine_requests.check_engine(
        engine.port, expected_version="1.0.3", token="private-token", populated=_holds(bge="first", voyage="voyage"),
    ) == SmokeResult(searched=(_BGE, _VOYAGE), omitted=())

    assert [(method, path) for method, path, _, _ in engine.calls] == [
        ("GET", "/health"),
        ("GET", "/health"),
        ("GET", "/version"),
        ("GET", "/v1/status"),
        ("GET", "/v1/status"),
        ("GET", _CATALOG),
        ("GET", _STATS),
        ("POST", _SEARCH),
        ("POST", _SEARCH),
    ]
    assert all(token == "Bearer private-token" for _, _, token, _ in engine.calls[5:])
    requests = [call[3] for call in engine.calls[-2:]]
    assert [request["collections"] for request in requests] == [["first"], ["voyage"]]
    assert all(request["n_results"] == 1 and request["query"] for request in requests)


def test_empty_database_still_checks_catalog(engine: _Engine) -> None:
    engine.ready()
    engine.reply(_STATS, [])

    assert engine_requests.check_engine(
        engine.port, expected_version="1.0.3", populated=_EMPTY,
    ) == SmokeResult(searched=(), omitted=())
    assert [path for _, path, _, _ in engine.calls] == ["/health", "/version", "/v1/status", _CATALOG, _STATS]


@pytest.mark.parametrize(
    ("stats", "missing"),
    [([], f"{_BGE}, {_VOYAGE}"), ([{"name": "first", "count": 1, "embedding_model": _BGE}], _VOYAGE)],
)
def test_a_model_group_the_database_holds_and_the_engine_does_not_list_fails(
    engine: _Engine, stats: list[dict[str, Any]], missing: str,
) -> None:
    engine.ready()
    engine.reply(_STATS, stats)
    engine.reply(_SEARCH, [{"id": "seed1", "collection": "first"}])

    with pytest.raises(RuntimeError, match=rf"lists no populated collection for model group\(s\) {missing},"):
        engine_requests.check_engine(
            engine.port, expected_version="1.0.3", sql_groups=frozenset({_BGE, _VOYAGE}),
            populated=_holds(bge="first", voyage="voyage"),
        )


def test_the_database_is_asked_only_once_the_boot_floor_holds(engine: _Engine) -> None:
    engine.reply("/v1/status", {"boot_floor": {"held": False, "missing": ["gate3_latch"]}})
    engine.ready()
    engine.reply(_STATS, [])
    seen: list[list[str]] = []

    def populated() -> dict[str, str | None]:
        seen.append([path for _, path, _, _ in engine.calls])
        return {}

    engine_requests.check_engine(engine.port, expected_version="1.0.3", populated=populated)

    assert seen == [["/health", "/version", "/v1/status", "/v1/status", _CATALOG]]


def test_exact_version_is_required_before_catalog(engine: _Engine) -> None:
    engine.ready(version="1.0.30")
    with pytest.raises(RuntimeError, match=r"/version.*pinned version"):
        engine_requests.check_engine(engine.port, expected_version="1.0.3", populated=_EMPTY)

    assert [path for _, path, _, _ in engine.calls] == ["/health", "/version"]


def test_http_failure_is_sanitized_and_never_redirects(engine: _Engine) -> None:
    engine.reply("/health", {"status": "ok", "db": "up"})
    engine.reply("/version", {"detail": "private credential"}, status=302)
    with pytest.raises(RuntimeError, match=r"/version.*302") as exc_info:
        engine_requests.check_engine(
            engine.port, expected_version="1.0.3", token="private credential", populated=_EMPTY,
        )

    assert "private credential" not in str(exc_info.value)
    assert [path for _, path, _, _ in engine.calls] == ["/health", "/version"]


@pytest.mark.parametrize("has_sql_evidence", [False, True])
def test_unavailable_model_requires_sql_evidence_and_a_group_catalog_read(
    engine: _Engine, has_sql_evidence: bool,
) -> None:
    engine.ready()
    engine.reply(_STATS, [{"name": "voyage+a", "count": 1, "embedding_model": _VOYAGE}])
    group_catalog = f"{_CATALOG}&collection=voyage%2Ba"
    engine.reply(group_catalog, _DOCUMENT)

    if has_sql_evidence:
        assert engine_requests.check_engine(
            engine.port, expected_version="1.0.3", sql_groups=frozenset({_VOYAGE}),
            populated=_holds(voyage="voyage+a"),
        ) == SmokeResult(searched=(), omitted=(_VOYAGE,))
        assert group_catalog in [path for _, path, _, _ in engine.calls]
    else:
        with pytest.raises(RuntimeError, match=r"voyage-code-3.*SQL evidence"):
            engine_requests.check_engine(
                engine.port, expected_version="1.0.3", populated=_holds(voyage="voyage+a"),
            )

    assert _SEARCH not in [path for _, path, _, _ in engine.calls]


@pytest.mark.parametrize("results", [[], [{"id": "seed", "collection": "other", "distance": 0.2}]])
def test_populated_group_requires_a_search_hit(engine: _Engine, results: list[dict[str, Any]]) -> None:
    engine.ready()
    engine.reply(_STATS, [{"name": "first", "count": 1, "embedding_model": _BGE}])
    engine.reply(_SEARCH, results)

    with pytest.raises(RuntimeError, match=r"/v1/vectors/search.*expected a hit"):
        engine_requests.check_engine(
            engine.port, expected_version="1.0.3", sql_groups=frozenset({_BGE}), populated=_holds(bge="first"),
        )


def test_closed_boot_floor_times_out_before_catalog(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine.reply("/v1/status", {"boot_floor": {"held": False, "missing": ["gate3_latch"]}})
    engine.ready()
    clock = 0.0

    def advance_clock(_: float) -> None:
        nonlocal clock
        clock += 120.0

    monkeypatch.setattr(engine_requests, "monotonic", lambda: clock)
    monkeypatch.setattr(engine_requests, "sleep", advance_clock)

    with pytest.raises(RuntimeError, match=r"/v1/status readiness timed out"):
        engine_requests.check_engine(engine.port, expected_version="1.0.3", populated=_EMPTY)

    assert [path for _, path, _, _ in engine.calls] == ["/health", "/version", "/v1/status"]


def test_sql_evidence_does_not_replace_the_group_catalog_read(engine: _Engine) -> None:
    engine.ready()
    engine.reply(_STATS, [{"name": "voyage", "count": 1, "embedding_model": _VOYAGE}])
    engine.reply(f"{_CATALOG}&collection=voyage", {"error": "read failed"}, status=500)

    with pytest.raises(RuntimeError, match=r"/v1/catalog/list returned HTTP 500"):
        engine_requests.check_engine(
            engine.port, expected_version="1.0.3", sql_groups=frozenset({_VOYAGE}), populated=_holds(voyage="voyage"),
        )


def test_an_omitted_group_with_documents_must_show_one_in_the_catalog(engine: _Engine) -> None:
    """The collection read is one the database says has a document, not whichever the engine listed first."""
    engine.ready()
    engine.reply(_STATS, [{"name": "bare", "count": 1, "embedding_model": _VOYAGE}])
    engine.reply(f"{_CATALOG}&collection=documented", {"documents": [], "count": 0})

    with pytest.raises(RuntimeError, match=r"returned no document.*voyage-code-3"):
        engine_requests.check_engine(
            engine.port, expected_version="1.0.3", sql_groups=frozenset({_VOYAGE}),
            populated=_holds(voyage="documented"),
        )


def test_an_omitted_group_without_documents_needs_only_a_catalog_read(engine: _Engine) -> None:
    engine.ready()
    engine.reply(_STATS, [{"name": "bare", "count": 1, "embedding_model": _VOYAGE}])
    engine.reply(f"{_CATALOG}&collection=bare", {"documents": [], "count": 0})

    assert engine_requests.check_engine(
        engine.port, expected_version="1.0.3", sql_groups=frozenset({_VOYAGE}), populated=_holds(voyage=None),
    ) == SmokeResult(searched=(), omitted=(_VOYAGE,))


def test_every_request_names_the_client_version(engine: _Engine) -> None:
    engine.ready()
    engine.reply(_STATS, [{"name": "first", "count": 1, "embedding_model": _BGE}])
    engine.reply(_SEARCH, [{"id": "seed1", "collection": "first"}])

    engine_requests.check_engine(engine.port, expected_version="1.0.3", populated=_holds(bge="first"))

    assert engine.versions and set(engine.versions) == {client_version()}
