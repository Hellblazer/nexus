"""Readiness and serving probes for the private pre-admission engine."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from time import monotonic, sleep
from typing import Any
from urllib.parse import urlencode

import structlog

from nexus.db.client_identity import client_identity_headers

_log = structlog.get_logger(__name__)

_READY_TIMEOUT_S: float = 120.0
_READY_REQUEST_S: float = 2.0
_POLL_INTERVAL_S: float = 0.25
_REQUEST_TIMEOUT_S: float = 30.0
_MAX_RESPONSE_BYTES: int = 8 * 1024 * 1024
_HEALTH: str = "/health"
_VERSION: str = "/version"
_STATUS: str = "/v1/status"
_CATALOG: str = "/v1/catalog/list"
_STATS: str = "/v1/vectors/stats?lifecycle_state=live"
_SEARCH: str = "/v1/vectors/search"


@dataclass(frozen=True)
class SmokeResult:
    """Embedding-model groups that answered HTTP search or used verified SQL evidence."""

    searched: tuple[str, ...]
    omitted: tuple[str, ...]


class _NotReady(RuntimeError):
    """A request failed in a way that can be retried during readiness."""


def _request(
    port: int, path: str, *, token: str | None = None,
    body: dict[str, Any] | None = None, timeout: float = _REQUEST_TIMEOUT_S,
) -> Any:
    # The address is literal and HTTPConnection neither follows redirects nor reads proxy settings.
    conn = HTTPConnection("127.0.0.1", port, timeout=timeout)
    route = path.partition("?")[0]
    headers = client_identity_headers()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        if body is None:
            conn.request("GET", path, headers=headers)
        else:
            headers["Content-Type"] = "application/json"
            conn.request("POST", path, json.dumps(body), headers)
        with conn.getresponse() as response:
            if response.status == 503:
                raise _NotReady(f"private engine {route} returned HTTP 503")
            if response.status != 200:
                raise RuntimeError(f"private engine {route} returned HTTP {response.status}")
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
    except OSError:
        raise _NotReady(f"private engine {route} could not be reached") from None
    except (HTTPException, ValueError):
        raise RuntimeError(f"private engine {route} HTTP exchange failed") from None
    finally:
        conn.close()
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise RuntimeError(f"private engine {route} response is too large")
    try:
        return json.loads(raw)
    except ValueError:
        raise RuntimeError(f"private engine {route} returned invalid JSON") from None


def _wait_for(
    port: int, path: str, ready: Callable[[Any], bool], *, deadline: float,
) -> None:
    while (remaining := deadline - monotonic()) > 0:
        try:
            if ready(_request(port, path, timeout=min(_READY_REQUEST_S, remaining))):
                return
        except _NotReady:
            pass
        if (remaining := deadline - monotonic()) > 0:
            sleep(min(_POLL_INTERVAL_S, remaining))
    raise RuntimeError(f"private engine {path} readiness timed out")


def _db_ready(payload: Any) -> bool:
    return isinstance(payload, dict) and payload.get("status") == "ok" and payload.get("db") == "up"


def _floor_ready(payload: Any) -> bool:
    if not isinstance(payload, dict) or not isinstance(floor := payload.get("boot_floor"), dict):
        raise RuntimeError(f"private engine {_STATUS} returned no boot floor")
    return floor.get("held") is True


def _catalog_list(port: int, token: str | None, collection: str | None = None) -> list[Any]:
    query: dict[str, str] = {"limit": "1"}
    if collection is not None:
        query["collection"] = collection
    payload = _request(port, f"{_CATALOG}?{urlencode(query)}", token=token)
    if not isinstance(payload, dict) or not isinstance(documents := payload.get("documents"), list):
        raise RuntimeError(f"private engine {_CATALOG} returned an invalid document list")
    return documents


def _collection_groups(port: int, token: str | None) -> dict[str, str]:
    """Pick one live, populated collection in each embedding-model group."""
    stats = _request(port, _STATS, token=token)
    if not isinstance(stats, list):
        raise RuntimeError("private engine /v1/vectors/stats returned an invalid collection list")
    groups: dict[str, str] = {}
    for row in stats:
        if not isinstance(row, dict) or type(count := row.get("count")) is not int or count < 0:
            raise RuntimeError("private engine /v1/vectors/stats returned an invalid vector count")
        if count == 0:
            continue
        name = row.get("name")
        model = row.get("embedding_model")
        if not isinstance(name, str) or not name or not isinstance(model, str) or not re.fullmatch(
            r"[a-zA-Z0-9._-]{1,128}", model,
        ):
            raise RuntimeError("private engine /v1/vectors/stats returned an invalid collection group")
        groups.setdefault(model, name)
    return groups


def _search(port: int, token: str | None, collection: str) -> None:
    hits = _request(port, _SEARCH, token=token, body={
        "query": "PostgreSQL upgrade engine smoke check",
        "collections": [collection],
        "n_results": 1,
    })
    if not (
        isinstance(hits, list)
        and len(hits) == 1
        and isinstance(hit := hits[0], dict)
        and hit.get("collection") == collection
        and isinstance(hit.get("id"), str)
        and hit["id"]
    ):
        raise RuntimeError(f"private engine {_SEARCH} expected a hit from the populated collection")


def check_engine(
    port: int, *, expected_version: str, populated: Callable[[], Mapping[str, str | None]],
    token: str | None = None, sql_groups: frozenset[str] = frozenset(),
) -> SmokeResult:
    """Probe the pinned engine over loopback after the database and boot floor become ready.

    *populated* is asked of the cluster once the boot floor holds: each embedding model the database holds vectors
    for, with one of its collections that has a document. The engine must list every one of them, so an engine that
    lists nothing over a populated database fails.

    For a populated model group the running engine cannot embed, require its
    model token in the already-validated SQL evidence and read its catalog.
    """
    if not 0 < port <= 65535:
        raise RuntimeError("private engine smoke check requires a valid listener port")

    deadline = monotonic() + _READY_TIMEOUT_S
    _wait_for(port, _HEALTH, _db_ready, deadline=deadline)
    version = _request(port, _VERSION)
    if not isinstance(version, dict) or version.get("release_version") != expected_version:
        raise RuntimeError(f"private engine {_VERSION} does not match the pinned version")
    available = version.get("embedding_models")
    if not isinstance(available, list) or not all(isinstance(model, str) for model in available):
        raise RuntimeError(f"private engine {_VERSION} returned an invalid embedding model list")
    _wait_for(port, _STATUS, _floor_ready, deadline=deadline)

    _catalog_list(port, token)
    expected = populated()
    groups = _collection_groups(port, token)
    if unlisted := sorted(set(expected) - set(groups)):
        raise RuntimeError(
            f"private engine {_STATS.partition('?')[0]} lists no populated collection for model group(s) "
            f"{', '.join(unlisted)}, which the database holds vectors for"
        )
    searched: list[str] = []
    omitted: list[str] = []
    for model, collection in sorted(groups.items()):
        if model in available:
            _search(port, token, collection)
            searched.append(model)
        elif model in sql_groups:
            documented = expected.get(model)
            if not _catalog_list(port, token, documented or collection) and documented:
                raise RuntimeError(
                    f"private engine {_CATALOG} returned no document for a collection of model group {model}, "
                    "which has documents"
                )
            omitted.append(model)
        else:
            raise RuntimeError(f"private engine cannot search model group {model} and has no validated SQL evidence")
    if omitted:
        _log.info("pg_upgrade_engine_groups_omitted_from_http_search", embedding_models=omitted)
    return SmokeResult(searched=tuple(searched), omitted=tuple(omitted))
