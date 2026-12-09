# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-p2m1x.35: a note put that meets the engine's 503 ``boot_floor`` says so, not "catalog registration failed".

``nx store put``, MCP ``store_put``, ``nx memory promote`` and the recovery import all go through ``put_note`` and word a
failure with ``failure_message``. On an upgrade of a large store the engine can serve migration-only for longer than the
clients' minute of retries; the catalog step then raised ``HTTPStatusError: Server error '503 ...'`` and the user was told
"could not catalog ...: catalog registration failed: HTTPStatusError ...", which names no cause and no remedy. The
wording is ``EngineBootFloorError``'s, the one the bare CLI verbs already print; the "Nothing was written" assurance stays.
"""
from __future__ import annotations

import httpx
import pytest

import nexus.catalog.note_write as nw
from nexus.collection_errors import EngineBootFloorError

# A failed registration is recorded as a catalog-hook failure (a T2 write), so the tests run on the provisioned engine.
pytestmark = pytest.mark.usefixtures("t2_service_env")

_COLLECTION = "knowledge__boot-floor-put__bge-base-en-v15-768__v1"


def _floor_503(*missing: str) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://engine.invalid/v1/catalog/documents/register")
    body = {"error": "the engine is serving migration-only", "reason": "boot_floor", "missing": list(missing)}
    return httpx.HTTPStatusError(
        "Server error '503 Service Unavailable' for url 'http://engine.invalid/v1/catalog/documents/register'",
        request=request, response=httpx.Response(503, request=request, json=body, headers={"Retry-After": "5"}))


@pytest.fixture
def floored_catalog(monkeypatch):
    """A catalog whose every call is refused with the floor's 503 (the clients' retry has already given up)."""
    exc = _floor_503("gate3_latch", "name_key_drop_move")

    def refuse(*_a, **_k):
        raise exc

    monkeypatch.setattr("nexus.db.serving_engine_version.require_note_uri_engine", lambda: None)
    monkeypatch.setattr("nexus.mcp_infra.get_collection_row", lambda name, **kw: None)
    monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", refuse)
    monkeypatch.setattr("nexus.catalog.factory.make_catalog_writer", refuse)


def test_a_put_the_floor_refuses_says_what_the_engine_waits_for(floored_catalog) -> None:
    out = nw.put_note(content="boot floor put note", collection=_COLLECTION, title="floor-note")
    assert out.status == nw.NO_CATALOG

    message = " ".join(nw.failure_message(out, subject="'floor-note'", check="'nx store list'").split())

    assert "migration-only" in message
    assert "name-key drop move" in message and "moving collections to ids" in message, "what it waits for, by name"
    assert "hours" in message and "minute or two" not in message, "the wait is hours on a large store, not a minute"
    assert "nx doctor" in message
    assert "Nothing was written" in message, "the put still says nothing was stored"
    for generic in ("HTTPStatusError", "Server error", "503", "catalog registration failed"):
        assert generic not in message, (generic, message)


def test_the_put_carries_the_floors_own_wording(floored_catalog) -> None:
    out = nw.put_note(content="boot floor put note two", collection=_COLLECTION, title="floor-note-2")
    assert isinstance(out.boot_floor, EngineBootFloorError) and out.boot_floor.missing == ("gate3_latch", "name_key_drop_move")
    assert str(out.boot_floor) == str(EngineBootFloorError(("gate3_latch", "name_key_drop_move"))), "one wording, not a second one"


@pytest.mark.parametrize("body", [
    pytest.param({"error": "overloaded"}, id="no-reason"),
    pytest.param({"error": "busy", "reason": "tenant_creation_busy", "missing": ["gate3_latch"]}, id="another-reason"),
])
def test_another_catalog_failure_keeps_its_own_wording(monkeypatch, body) -> None:
    monkeypatch.setattr("nexus.db.serving_engine_version.require_note_uri_engine", lambda: None)
    monkeypatch.setattr("nexus.mcp_infra.get_collection_row", lambda name, **kw: None)

    def refuse(*_a, **_k):
        request = httpx.Request("POST", "http://engine.invalid/x")
        raise httpx.HTTPStatusError("503", request=request, response=httpx.Response(503, request=request, json=body))

    monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", refuse)
    monkeypatch.setattr("nexus.catalog.factory.make_catalog_writer", refuse)
    out = nw.put_note(content="plain 503 note", collection=_COLLECTION, title="plain-503")
    assert out.status == nw.NO_CATALOG and out.boot_floor is None
    message = nw.failure_message(out, subject="'plain-503'")
    assert "catalog registration failed" in message and "migration-only" not in message


def test_a_put_under_the_floor_records_no_hook_failure(floored_catalog, monkeypatch) -> None:
    """The floor is the engine's state, not a defect of the catalog hook: no hook_failures row (a refused route itself) is written for it."""
    recorded: list[str] = []
    monkeypatch.setattr("nexus.hook_registry.record_catalog_hook_failure", lambda **kw: recorded.append(kw["error"]))
    out = nw.put_note(content="floor put without a record", collection=_COLLECTION, title="floor-norecord")
    assert out.status == nw.NO_CATALOG and out.boot_floor is not None
    assert recorded == []


def test_another_failure_still_records_a_hook_failure(monkeypatch) -> None:
    monkeypatch.setattr("nexus.db.serving_engine_version.require_note_uri_engine", lambda: None)
    monkeypatch.setattr("nexus.mcp_infra.get_collection_row", lambda name, **kw: None)

    def refuse(*_a, **_k):
        raise RuntimeError("catalog boom")

    monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", refuse)
    monkeypatch.setattr("nexus.catalog.factory.make_catalog_writer", refuse)
    recorded: list[str] = []
    monkeypatch.setattr("nexus.hook_registry.record_catalog_hook_failure", lambda **kw: recorded.append(kw["error"]))
    nw.put_note(content="plain failure", collection=_COLLECTION, title="plain-fail")
    assert recorded == ["catalog boom"]
