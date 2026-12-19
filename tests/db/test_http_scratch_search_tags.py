# SPDX-License-Identifier: AGPL-3.0-or-later
"""HttpScratchStore.search(tags=...) and the MCP scratch tool's tags / multi-id get (nexus-k5dzn).

The fake engine records every /v1/t1/search body. ``HONOR_TAGS`` switches it between an engine that
filters by ``tags`` and one that ignores the field (an engine from before the field existed): the
client's own filter must give the same answer on both.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from nexus.db.http_scratch_store import DEFAULT_TENANT, HttpScratchStore
from tests.db._fake_t2_server import FakeT2HandlerBase, fake_http_server

TOKEN = "fake-scratch-token-tags"
SESSION = "tags-session"

_ROWS: list[dict[str, Any]] = []  # newest first, as /v1/t1/list returns them
_SEARCH_BODIES: list[dict[str, Any]] = []
_LOCK = threading.Lock()
HONOR_TAGS = {"on": True}


def _row(id_: str, content: str, tags: str) -> dict[str, Any]:
    return {"id": id_, "content": content, "tags": tags, "session_id": SESSION, "flagged": False,
            "agent": "", "access_count": 0, "last_accessed": "", "ts": ""}


class _Handler(FakeT2HandlerBase):
    TOKEN = TOKEN

    def do_POST(self):  # noqa: N802
        if not self._check_auth():
            return
        path = self.path.split("?")[0]
        body = self._read_body()
        with _LOCK:
            if path == "/v1/t1/search":
                _SEARCH_BODIES.append(body)
                words = body.get("query", "").lower().split()
                hits = [r for r in _ROWS if any(w in r["content"].lower() for w in words)]
                if HONOR_TAGS["on"] and body.get("tags"):
                    wanted = set(body["tags"])
                    hits = [r for r in hits if wanted <= {t.strip() for t in r["tags"].split(",")}]
                self._send(200, {"results": hits[: body.get("limit", 10)]})
            elif path == "/v1/t1/list":
                self._send(200, {"entries": list(_ROWS)})
            elif path == "/v1/t1/get":
                row = next((r for r in _ROWS if r["id"] == body["id"]), None)
                self._send(200, dict(row) if row else {"found": False})
            elif path == "/v1/t1/resolve_prefix":
                self._send(200, {"ids": [r["id"] for r in _ROWS if r["id"].startswith(body["prefix"])]})
            else:
                self._send(404, {"error": path})


@pytest.fixture
def store():
    with fake_http_server(_Handler) as url:
        _ROWS.clear()
        _SEARCH_BODIES.clear()
        HONOR_TAGS["on"] = True
        _ROWS.extend([
            _row("id-c", "gamma beta note", "map, nexus-k5dzn"),
            _row("id-b", "beta only note", "nexus-k5dzn"),
            _row("id-a", "alpha note", "other"),
        ])
        yield HttpScratchStore(base_url=url, tenant=DEFAULT_TENANT, session_id=SESSION, _token=TOKEN)


@pytest.mark.parametrize("honor", [True, False], ids=["engine-filters", "old-engine-ignores-field"])
def test_search_tags_filters_every_tag_whichever_engine(store, honor):
    HONOR_TAGS["on"] = honor
    got = store.search("beta note", tags=["map", "nexus-k5dzn"])
    assert [r["id"] for r in got] == ["id-c"]
    assert _SEARCH_BODIES[-1]["tags"] == ["map", "nexus-k5dzn"]


def test_search_tags_accepts_a_comma_string_and_matches_whole_tokens(store):
    HONOR_TAGS["on"] = False
    assert [r["id"] for r in store.search("note", tags="nexus-k5dzn")] == ["id-c", "id-b"]
    assert store.search("note", tags="nexus") == []


def test_search_without_tags_sends_no_tags_field(store):
    store.search("note")
    assert "tags" not in _SEARCH_BODIES[-1]


def test_search_empty_query_with_tags_lists_tagged_entries(store):
    got = store.search("", tags=["nexus-k5dzn"])
    assert [r["id"] for r in got] == ["id-c", "id-b"]
    assert _SEARCH_BODIES == [], "an empty query never reaches an engine that rejects it"


def test_search_empty_query_without_tags_still_goes_to_the_engine(store):
    store.search("")
    assert _SEARCH_BODIES[-1]["query"] == ""


def test_search_tags_filter_keeps_n_results_cap(store):
    assert len(store.search("", tags=["nexus-k5dzn"], n_results=1)) == 1


def test_old_engine_tagged_entry_ranked_below_the_limit_is_still_found(store):
    """An engine that ignores `tags` cuts its list to the limit it was sent: with n_results=3 and
    ten better-ranked untagged matches, the tagged entry is only in reach if the client asks for more."""
    HONOR_TAGS["on"] = False
    _ROWS[:0] = [_row(f"id-untagged-{i}", "needle note", "other") for i in range(10)]
    _ROWS.append(_row("id-target", "needle note", "wanted"))

    got = store.search("needle", n_results=3, tags=["wanted"])

    assert [r["id"] for r in got] == ["id-target"]
    assert _SEARCH_BODIES[-1]["limit"] == 100, "asks for max(5 * n, 100) so the filter has something to keep"


def test_tagged_search_fetch_is_capped_at_the_engines_max(store):
    store.search("note", n_results=200, tags=["map"])
    assert _SEARCH_BODIES[-1]["limit"] == 300


def test_untagged_search_asks_for_exactly_n_results(store):
    store.search("note", n_results=7)
    assert _SEARCH_BODIES[-1]["limit"] == 7


def test_search_path_applies_the_n_results_cap_after_the_filter(store):
    got = store.search("note", n_results=1, tags=["nexus-k5dzn"])
    assert [r["id"] for r in got] == ["id-c"]
    assert _SEARCH_BODIES, "this went through the engine route, not the list path"
