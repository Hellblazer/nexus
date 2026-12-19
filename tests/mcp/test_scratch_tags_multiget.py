# SPDX-License-Identifier: AGPL-3.0-or-later
"""MCP `scratch` tool: search by tags, get several ids in one call (nexus-k5dzn)."""

from __future__ import annotations

import pytest

import nexus.mcp.core as core


class _FakeT1:
    """Just the store surface the scratch tool touches; records what search was asked."""

    def __init__(self) -> None:
        self.rows = {
            "aaaaaaaa-1": {"id": "aaaaaaaa-1", "content": "first note", "tags": "map"},
            "bbbbbbbb-2": {"id": "bbbbbbbb-2", "content": "second note", "tags": "map,x"},
        }
        self.search_calls: list[tuple] = []

    def search(self, query, n_results=10, **kw):
        self.search_calls.append((query, n_results, kw))
        return list(self.rows.values())[:n_results]

    def get(self, entry_id):
        if len(self.resolve_prefix_candidates(entry_id)) > 1:
            return None
        return next((r for k, r in self.rows.items() if k.startswith(entry_id)), None)

    def resolve_prefix_candidates(self, entry_id):
        if entry_id == "a":
            return ["aaaaaaaa-1", "aaaaaaaa-9"]
        return [k for k in self.rows if k.startswith(entry_id)]


@pytest.fixture
def t1(monkeypatch):
    fake = _FakeT1()
    monkeypatch.setattr(core, "_get_t1", lambda: (fake, False))
    return fake


def test_search_passes_tags_through(t1):
    out = core.scratch(action="search", query="note", tags="map, x")
    assert t1.search_calls == [("note", 10, {"tags": "map, x"})]
    assert "[aaaaaaaa]" in out


def test_search_without_tags_passes_no_tags_kwarg(t1):
    core.scratch(action="search", query="note")
    assert t1.search_calls == [("note", 10, {})]


def test_search_with_tags_alone_needs_no_query(t1):
    out = core.scratch(action="search", tags="map")
    assert not out.startswith("Error:")
    assert t1.search_calls == [("", 10, {"tags": "map"})]


def test_search_without_query_or_tags_is_still_an_error(t1):
    assert core.scratch(action="search").startswith("Error:")


def test_get_one_id_returns_bare_content_as_before(t1):
    assert core.scratch(action="get", entry_id="aaaaaaaa") == "first note"


def test_get_several_ids_returns_them_all_in_one_result(t1):
    out = core.scratch(action="get", entry_id="aaaaaaaa, bbbbbbbb")
    assert "first note" in out and "second note" in out
    assert out.index("aaaaaaaa-1") < out.index("first note") < out.index("bbbbbbbb-2") < out.index("second note")


def test_get_several_ids_reports_the_missing_one_without_failing_the_rest(t1):
    out = core.scratch(action="get", entry_id="aaaaaaaa,zzzzzzzz")
    assert "first note" in out
    assert "Not found: zzzzzzzz" in out


def test_get_trailing_comma_is_the_one_id(t1):
    assert core.scratch(action="get", entry_id="aaaaaaaa,") == "first note"


def test_get_several_ids_names_the_candidates_of_an_ambiguous_prefix(t1):
    out = core.scratch(action="get", entry_id="a,bbbbbbbb")
    assert "Ambiguous prefix 'a'" in out and "aaaaaaaa" in out
    assert "second note" in out
