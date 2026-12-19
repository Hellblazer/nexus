# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-271 client half (nexus-1gdv0.4.3): the ``chosen`` flag on the two reads and the chosen pair on import.

``get`` and ``resolve_title`` send ``chosen=true`` only when asked, so the default request is the one an older
engine already answers. ``import_entry`` and ``build_import_row`` carry ``chosen_count`` / ``chosen_at`` only when
the caller gives a count: an omitted pair makes the engine keep the stored one (the gate TTL write relies on that).
"""
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from nexus.db.t2 import T2Database
from nexus.db.t2.http_memory_store import HttpMemoryStore, _normalize

TS = "2026-12-01T10:00:00Z"
CHOSEN_AT = "2026-12-05T08:30:00Z"


def _row(**over: Any) -> dict[str, Any]:
    row = {
        "id": 7, "project": "p", "title": "t", "content": "c", "tags": "", "session": None, "agent": None,
        "timestamp": TS, "ttl": None, "access_count": 2, "last_accessed": None,
    }
    row.update(over)
    return row


def _capturing(monkeypatch, answer: Any) -> tuple[HttpMemoryStore, list[tuple[str, dict]]]:
    store = HttpMemoryStore.__new__(HttpMemoryStore)
    seen: list[tuple[str, dict]] = []

    def _get(path, params=None, **kw):
        seen.append((path, dict(params or {})))
        return answer

    monkeypatch.setattr(store, "_get", _get)
    return store, seen


# ── the flag on the reads (test a, parameters) ───────────────────────────────────

def test_get_by_id_and_by_title_send_chosen_only_when_asked(monkeypatch):
    store, seen = _capturing(monkeypatch, _row())
    store.get(id=7)
    store.get(id=7, chosen=True)
    store.get(project="p", title="t")
    store.get(project="p", title="t", chosen=True)
    store.get(id=7, chosen=False)
    assert seen == [
        ("/v1/memory/get", {"id": 7}),
        ("/v1/memory/get", {"id": 7, "chosen": "true"}),
        ("/v1/memory/get", {"project": "p", "title": "t"}),
        ("/v1/memory/get", {"project": "p", "title": "t", "chosen": "true"}),
        ("/v1/memory/get", {"id": 7}),
    ]


def test_resolve_title_sends_chosen_only_when_asked(monkeypatch):
    store, seen = _capturing(monkeypatch, {"entry": _row(), "candidates": []})
    store.resolve_title("p", "t")
    store.resolve_title("p", "t", chosen=True)
    assert seen == [
        ("/v1/memory/resolve", {"project": "p", "title": "t"}),
        ("/v1/memory/resolve", {"project": "p", "title": "t", "chosen": "true"}),
    ]


def test_the_facade_forwards_chosen_and_defaults_to_false(monkeypatch):
    calls: list[tuple[str, dict]] = []

    class Memory:
        def get(self, **kw):
            calls.append(("get", kw))

        def resolve_title(self, **kw):
            calls.append(("resolve_title", kw))
            return None, []

    facade = T2Database.__new__(T2Database)
    monkeypatch.setattr(type(facade), "memory", Memory(), raising=False)
    facade.get(project="p", title="t")
    facade.get(id=3, chosen=True)
    facade.resolve_title("p", "t")
    facade.resolve_title("p", "t", chosen=True)
    assert calls == [
        ("get", {"project": "p", "title": "t", "id": None, "chosen": False}),
        ("get", {"project": None, "title": None, "id": 3, "chosen": True}),
        ("resolve_title", {"project": "p", "title": "t", "chosen": False}),
        ("resolve_title", {"project": "p", "title": "t", "chosen": True}),
    ]


# ── an older engine (test d) ─────────────────────────────────────────────────────

def test_an_older_engine_that_ignores_chosen_answers_a_row_without_the_chosen_keys():
    """No older engine runs locally: a canned row with no chosen keys, served for a request that sent chosen=true."""
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/v1/memory/resolve":
            return httpx.Response(200, json={"entry": _row(), "candidates": []})
        return httpx.Response(200, json=_row())

    store = HttpMemoryStore(base_url="http://test", _token="tok")
    store._client = httpx.Client(transport=httpx.MockTransport(handle))

    by_id = store.get(id=7, chosen=True)
    by_title = store.get(project="p", title="t", chosen=True)
    entry, candidates = store.resolve_title("p", "t", chosen=True)

    assert [r.url.params.get("chosen") for r in requests] == ["true", "true", "true"]
    for got in (by_id, by_title, entry):
        assert got is not None and "chosen_count" not in got and "chosen_at" not in got
        assert got["access_count"] == 2 and got["last_accessed"] == ""
    assert candidates == []


# ── the import pair, by payload (test b) ─────────────────────────────────────────

def _import_payloads(monkeypatch) -> tuple[HttpMemoryStore, list[tuple[str, dict]]]:
    store = HttpMemoryStore.__new__(HttpMemoryStore)
    posted: list[tuple[str, dict]] = []

    def _post(path, payload, **kw):
        posted.append((path, payload))
        return {"id": 1, "imported": len(payload.get("rows", []))}

    monkeypatch.setattr(store, "_post", _post)
    return store, posted


def test_import_entry_omits_the_pair_by_default_and_sends_it_when_given(monkeypatch):
    store, posted = _import_payloads(monkeypatch)
    store.import_entry("p", "t", "c", TS)
    store.import_entry("p", "t", "c", TS, chosen_count=7, chosen_at=CHOSEN_AT)
    store.import_entry("p", "t", "c", TS, chosen_count=0)
    default, full, count_only = (p for _, p in posted)
    assert "chosen_count" not in default and "chosen_at" not in default
    assert full["chosen_count"] == 7 and full["chosen_at"] == CHOSEN_AT
    assert count_only["chosen_count"] == 0 and count_only["chosen_at"] is None     # JSON null: a count with no time


def test_build_import_row_omits_the_pair_by_default_and_the_batch_posts_it(monkeypatch):
    plain = HttpMemoryStore.build_import_row("p", "a", "c", TS)
    chosen = HttpMemoryStore.build_import_row("p", "b", "c", TS, chosen_count=4, chosen_at=CHOSEN_AT)
    assert "chosen_count" not in plain and "chosen_at" not in plain
    assert chosen["chosen_count"] == 4 and chosen["chosen_at"] == CHOSEN_AT
    store, posted = _import_payloads(monkeypatch)
    assert store.import_entries_batch([plain, chosen]) == 2
    assert posted[0][0] == "/v1/memory/import_batch" and posted[0][1]["rows"] == [plain, chosen]


@pytest.mark.parametrize("call", ["entry", "row"])
def test_chosen_at_without_chosen_count_is_refused(monkeypatch, call):
    store, posted = _import_payloads(monkeypatch)
    with pytest.raises(ValueError, match="chosen_count"):
        if call == "entry":
            store.import_entry("p", "t", "c", TS, chosen_at=CHOSEN_AT)
        else:
            HttpMemoryStore.build_import_row("p", "t", "c", TS, chosen_at=CHOSEN_AT)
    assert posted == []


# ── _normalize (test c) ──────────────────────────────────────────────────────────

def test_normalize_casts_chosen_count_and_turns_a_null_chosen_at_into_empty():
    null_time = _normalize(_row(chosen_count="3", chosen_at=None))
    assert null_time["chosen_count"] == 3 and isinstance(null_time["chosen_count"], int)
    assert null_time["chosen_at"] == ""
    assert _normalize(_row(chosen_count=0, chosen_at=CHOSEN_AT))["chosen_at"] == CHOSEN_AT


def test_normalize_leaves_a_row_from_an_older_engine_without_the_keys():
    old = _normalize(_row())
    assert "chosen_count" not in old and "chosen_at" not in old
    assert _normalize(None) is None


# ── the engine: counting and keep-on-omit (test a, b), two tenants in all ────────

@pytest.mark.integration
@pytest.mark.t2_tenant
def test_chosen_reads_count_chosen_and_the_default_counts_access_only(db: T2Database) -> None:
    for title in ("by-id", "by-title", "by-resolve", "plain"):
        db.put(project="p", title=title, content=title)

    def heat(title: str) -> tuple[int, int]:
        (row,) = [r for r in db.memory.get_all("p") if r["title"] == title]      # get_all counts nothing
        assert row["chosen_at"] == "" if row["chosen_count"] == 0 else row["chosen_at"] != ""
        return row["access_count"], row["chosen_count"]

    ids = {r["title"]: r["id"] for r in db.memory.get_all("p")}
    assert [heat(t) for t in ("by-id", "by-title", "by-resolve", "plain")] == [(0, 0)] * 4

    db.get(id=ids["by-id"], chosen=True)
    db.get(project="p", title="by-title", chosen=True)
    entry, _ = db.resolve_title("p", "by-resolve", chosen=True)
    assert entry is not None and entry["title"] == "by-resolve"
    db.get(id=ids["plain"])
    db.get(project="p", title="plain")
    db.resolve_title("p", "plain")

    assert heat("by-id") == (1, 1) and heat("by-title") == (1, 1) and heat("by-resolve") == (1, 1)
    assert heat("plain") == (3, 0)


@pytest.mark.integration
@pytest.mark.t2_tenant
def test_import_keeps_the_stored_pair_when_omitted_and_writes_it_verbatim_when_given(db: T2Database) -> None:
    mem = db.memory
    db.put(project="p", title="t", content="c")
    for _ in range(3):
        db.get(project="p", title="t", chosen=True)

    def stored() -> tuple[int, str]:
        (row,) = [r for r in mem.get_all("p") if r["title"] == "t"]
        return row["chosen_count"], row["chosen_at"]

    count, when = stored()
    assert count == 3 and when != ""
    mem.import_entry("p", "t", "c", TS, access_count=9)                   # no chosen_count: the engine keeps the pair
    assert stored() == (3, when)
    mem.import_entry("p", "t", "c", TS, chosen_count=7, chosen_at=CHOSEN_AT)
    assert stored() == (7, CHOSEN_AT)
    mem.import_entries_batch([HttpMemoryStore.build_import_row("p", "t", "c", TS)])
    assert stored() == (7, CHOSEN_AT)                                     # an omitting batch row keeps it too
    mem.import_entries_batch([HttpMemoryStore.build_import_row("p", "t", "c", TS, chosen_count=0)])
    assert stored() == (0, "")                                            # a count with a null time stores NULL
