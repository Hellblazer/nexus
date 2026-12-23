# SPDX-License-Identifier: AGPL-3.0-or-later
"""A search hit on a DEVONthink PDF names the way to its pages (nexus-1gmnm).

The hit's text is all an agent has, so the route has to be in it: one line per document, on ``search``
and on both ``query`` paths. Only PDFs kept in DEVONthink get it, only on macOS, and never a hit whose
document is sensitive (``nx dt path`` would refuse it). The catalog entries go through the real
display-path attachment, so the line is tested from the entry to the render.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from nexus import search_engine
from nexus.mcp_server import _inject_t3, _reset_singletons, _search_render, query
from nexus.types import SearchResult
from tests._module_seam import setattr_in

COLLECTION = "knowledge__papers__test-model__v1"
DB_PDF = "/Users/x/Library/Application Support/DEVONthink/Inbox.dtBase2/Files.noindex/pdf/34/A paper.pdf"
DT_URI = "x-devonthink-item://8EDC855D-213F-40AD-A9CF-9543CC76476B"


def _line(tumbler: str) -> str:
    return f"pages: nx dt path {tumbler}, then Read that path with pages="


def _entry(tumbler: str, *, file_path: str = DB_PDF, source_uri: str = DT_URI, meta: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        tumbler=tumbler, title=f"Doc {tumbler}", file_path=file_path, source_uri=source_uri, meta=meta or {},
        physical_collection=COLLECTION, alias_of="", indexed_at="", year=0, bib_year=0, bib_authors="",
        author="", bib_venue="", bib_citation_count=0,
    )


ENTRIES = {
    "uri": _entry("1.2.1"),
    "meta": _entry("1.2.2", file_path="/Users/x/papers/b.PDF", source_uri="file:///Users/x/papers/b.PDF",
                   meta={"devonthink_uri": DT_URI}),
    "database": _entry("1.2.3", source_uri=f"file://{DB_PDF}"),
    "plain_pdf": _entry("1.3.1", file_path="/Users/x/papers/c.pdf", source_uri="file:///Users/x/papers/c.pdf"),
    "dt_markdown": _entry("1.3.2", file_path="/Users/x/nexus/dt/note.md"),
}


class _Catalog:
    def __init__(self, entries) -> None:
        self.entries = {e.tumbler: e for e in entries}

    def resolve_many(self, doc_ids):
        return {d: self.entries[d] for d in doc_ids if d in self.entries}

    def get_manifests(self, doc_ids):
        return {}


def _hit(entry: SimpleNamespace, chunk: str, *, sensitive: bool = False) -> SearchResult:
    meta: dict = {"doc_id": entry.tumbler, "chunk_text_hash": chunk * 64, "sensitive": sensitive}
    if sensitive:
        meta["sensitive_owners"] = [entry.tumbler]
    return SearchResult(id=chunk * 64, content=f"body {chunk}", distance=0.1, collection=COLLECTION, metadata=meta)


@pytest.fixture(autouse=True)
def _world(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "nexus-config"
    cfg_dir.mkdir()
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(cfg_dir))
    monkeypatch.delenv("NX_SENSITIVITY_POSTURE", raising=False)
    setattr_in(monkeypatch, "nexus.dt_pages", "sys.platform", "darwin")
    _reset_singletons()
    t3 = MagicMock()
    t3.list_collections.return_value = [
        {"name": COLLECTION, "count": 3, "content_type": "knowledge", "owner_id": "papers",
         "embedding_model": "test-model", "lifecycle_state": "live"},
    ]
    _inject_t3(t3)
    yield cfg_dir
    _reset_singletons()


def _patched_search(hits, catalog):
    def fake(*_a, **_kw):
        results = [SearchResult(id=h.id, content=h.content, distance=h.distance, collection=h.collection,
                                metadata=dict(h.metadata)) for h in hits]
        search_engine._attach_display_paths(results, catalog)
        return results
    return patch("nexus.search_engine.search_cross_corpus", fake)


def _search(*entries_and_chunks, sensitive: bool = False) -> str:
    hits = [_hit(e, c, sensitive=sensitive) for e, c in entries_and_chunks]
    with _patched_search(hits, _Catalog([e for e, _ in entries_and_chunks])), \
         patch("nexus.config.load_config", return_value={"search": {"query_sanitizer": False}}), \
         patch("nexus.mcp.core._get_t1", side_effect=RuntimeError("no T1 in this test")), \
         patch("nexus.mcp.core._page_cache_get", return_value=None), \
         patch("nexus.mcp.core._page_cache_put"):
        return _search_render(query="pin", corpus=COLLECTION, cluster_by="", structured=False, limit=10,
                              sensitivity="include")


def _query_corpus(*entries_and_chunks, sensitive: bool = False) -> str:
    hits = [_hit(e, c, sensitive=sensitive) for e, c in entries_and_chunks]
    with _patched_search(hits, _Catalog([e for e, _ in entries_and_chunks])), \
         patch("nexus.config.load_config", return_value={"search": {"query_sanitizer": False}}):
        return query(question="pin", corpus=COLLECTION)


def _query_catalog(entry: SimpleNamespace, *, sensitive: bool = False) -> str:
    row = {"id": entry.tumbler, "content": "body", "distance": 0.1, "collection": COLLECTION, "chash": "a" * 64,
           "sensitive": sensitive}
    with patch("nexus.mcp.core._get_catalog", return_value=_Catalog([entry])), \
         patch("nexus.db.http_vector_client.is_service_backed", return_value=True), \
         patch("nexus.mcp.core._resolve_corpus_target", return_value=[COLLECTION]), \
         patch("nexus.mcp.core._grouped_combined_query", lambda target, call, t3=None: [dict(row)]), \
         patch("nexus.config.load_config", return_value={"search": {"query_sanitizer": False}}), \
         patch("nexus.doc_sensitivity.flagged_owners_of_chashes", return_value={"a" * 64: [entry.tumbler]}):
        return query(question="pin", corpus=COLLECTION, content_type="paper")


RENDERS = {"search": lambda e: _search((e, "a")), "query": lambda e: _query_corpus((e, "a")),
           "query_catalog": _query_catalog}


@pytest.mark.parametrize("render", RENDERS)
@pytest.mark.parametrize("kind", ["uri", "meta", "database"])
def test_a_devonthink_pdf_hit_names_the_route(render, kind):
    out = RENDERS[render](ENTRIES[kind])

    assert [line.strip() for line in out.splitlines()].count(_line(ENTRIES[kind].tumbler)) == 1, out


@pytest.mark.parametrize("render", RENDERS)
@pytest.mark.parametrize("kind", ["plain_pdf", "dt_markdown"])
def test_other_documents_get_no_line(render, kind):
    assert "nx dt path" not in RENDERS[render](ENTRIES[kind])


@pytest.mark.parametrize("render", [_search, _query_corpus])
def test_one_line_per_document_however_many_hits(render):
    out = render((ENTRIES["uri"], "a"), (ENTRIES["uri"], "b"), (ENTRIES["database"], "c"))

    assert out.count(_line("1.2.1")) == 1 and out.count(_line("1.2.3")) == 1, out


@pytest.mark.parametrize("render", RENDERS)
def test_no_line_off_macos(render, monkeypatch):
    setattr_in(monkeypatch, "nexus.dt_pages", "sys.platform", "linux")

    assert "nx dt path" not in RENDERS[render](ENTRIES["uri"])


@pytest.mark.parametrize("posture", [None, "flag"])
@pytest.mark.parametrize("render", ["search", "query", "query_catalog"])
def test_a_sensitive_hit_gets_no_line(_world, render, posture):
    if posture:
        (_world / "config.yml").write_text(f"sensitivity:\n  mcp_output: {posture}\n")
    entry = ENTRIES["uri"]
    if render == "search":
        out = _search((entry, "a"), sensitive=True)
    elif render == "query":
        out = _query_corpus((entry, "a"), sensitive=True)
    else:
        out = _query_catalog(entry, sensitive=True)

    assert "[sensitive]" in out, out
    assert "nx dt path" not in out
