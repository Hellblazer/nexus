# SPDX-License-Identifier: AGPL-3.0-or-later
"""Contract tests for HttpMemoryStore.

Test approach: faithful in-process fake HTTP server implementing the
/v1/memory/* contract. The fake server mirrors the REAL Java MemoryHandler
shape faithfully — including:
  - tags: always "" (never null/missing) — Java stores "" when PUT omits tags
  - timestamp: UTC second-precision ISO-8601 with trailing Z ("YYYY-MM-DDTHH:MM:SSZ")
  - last_accessed: "" (not null) when the entry has never been accessed
  - access_count: incremented by GET/resolve endpoints (server-side tracking)

By being faithful, the fake server can EXPOSE shape divergences in HttpMemoryStore
rather than hiding them. If a new Java MemoryHandler change produces a different
shape, the corresponding fake-server update forces a deliberate test review.

This verifies:
  - HttpMemoryStore makes correct HTTP calls (right paths, headers, payloads)
  - Response → Python dict mapping is correct (types, None/empty normalisation)
  - HTTP error codes map to the expected Python exceptions
  - Auth header and X-Nexus-Tenant header are sent on every request

Full cross-language end-to-end (HttpMemoryStore ↔ live Java service ↔ PG)
is in tests/db/test_http_memory_store_integration.py (marked integration).

The fake server:
  - Runs on a random free port (OS port 0 via socket bind)
  - Responds with the same JSON shapes the real Java MemoryHandler sends
  - Asserts that every authenticated request carries the correct
    Authorization and X-Nexus-Tenant headers (fails the test otherwise)
  - Is thread-safe: started in a daemon thread, torn down after tests
"""

from __future__ import annotations

import re
import threading
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest

from nexus.db.t2.http_memory_store import DEFAULT_TENANT, HttpMemoryStore, ReplacesEchoMissingError
from tests.db._fake_t2_server import FakeT2HandlerBase, fake_http_server

TOKEN = "fake-service-token-xyz"

# ── In-process fake server ────────────────────────────────────────────────────

#: nexus-senub. Mirrors dev.nexus.service.db.MemoryRepository.STOPWORDS (and
#: this fake's own pre-existing /put_or_merge stopword set below) so the fake
#: server can simulate the real engine's guardAgainstDegenerateQuery 400 —
#: not a claim that this IS PostgreSQL's actual 'english' stopword list, only
#: that it exercises the class of query this bead is about.
_SEARCH_STOPWORDS = {
    "the", "a", "an", "in", "of", "for", "to", "and", "or", "is", "are", "was",
    "it", "that", "this", "with", "on", "at", "by", "from", "as", "be", "not",
}


def _has_no_searchable_terms(query: str) -> bool:
    """True when every alphanumeric token in *query* is a stopword, or there
    are no alphanumeric tokens at all (punctuation-only / empty)."""
    tokens = re.findall(r"[a-zA-Z0-9]+", query.lower())
    return not any(t not in _SEARCH_STOPWORDS for t in tokens)

# Shared in-memory store: {project: {title: entry_dict}}
_STORE: dict[str, dict[str, dict[str, Any]]] = {}
_STORE_LOCK = threading.Lock()
_ID_SEQ = [1]

def _next_id() -> int:
    _ID_SEQ[0] += 1
    return _ID_SEQ[0]

# RDR-207 state. A quarantined row leaves _STORE (every read hides it) and sits
# here with the full record shape plus both stamps, as GET /quarantined sends
# it. /expire keeps the old engine's canned {"deleted_ids": []} reply unless a
# test sets _EXPIRE_NEW_SHAPE, which makes it quarantine every ttl=1 row and
# reply with both lists, as the RDR-207 engine does.
_QUARANTINED: dict[int, dict[str, Any]] = {}
_SUMMARIES: list[dict[str, Any]] = []
_EXPIRE_NEW_SHAPE = [False]
_QUARANTINED_AT = "2026-06-07T00:00:00Z"

def _make_entry(project: str, title: str, content: str, **kwargs: Any) -> dict[str, Any]:
    """
    Create a faithful replica of Java MemoryHandler's recordToMap output:
    - tags: always "" (never null) — Java stores "" when PUT omits tags field
    - last_accessed: "" (not null) — matches SQLite DEFAULT '' and Java's
      empty-string sentinel for never-accessed rows
    - timestamp: UTC second-precision ISO-8601 ("2026-06-06T20:00:00Z")
    """
    return {
        "id": _next_id(),
        "project": project,
        "title": title,
        "session": kwargs.get("session"),
        "agent": kwargs.get("agent"),
        "content": content,
        # Java guarantees tags is "" not null/omitted (Critical #2 fix)
        "tags": kwargs.get("tags", ""),
        # UTC second-precision format matching Python strftime("%Y-%m-%dT%H:%M:%SZ")
        "timestamp": "2026-06-06T20:00:00Z",
        "ttl": kwargs.get("ttl", 30),
        "access_count": 0,
        # Java sends "" for never-accessed rows (not null) — matches SQLite DEFAULT ''
        "last_accessed": "",
        # RDR-271: every full-row route carries the chosen pair; chosen_at is "" while NULL
        "chosen_count": 0,
        "chosen_at": "",
    }


def _track(entry: dict[str, Any], params: dict[str, str]) -> None:
    """One tracked read: both counters rise when the read carries ``chosen=true`` (Java ``trackAccess``)."""
    entry["access_count"] += 1
    if params.get("chosen") == "true":
        entry["chosen_count"] += 1
        entry["chosen_at"] = "2026-06-07T00:00:00Z"


class _FakeMemoryHandler(FakeT2HandlerBase):
    """Faithful in-process stub of MemoryHandler (Java)."""

    TOKEN = TOKEN

    def _op(self) -> str:
        return urlparse(self.path).path.replace("/v1/memory", "")

    def do_POST(self) -> None:
        if not self._check_auth():
            return
        op = self._op()
        body = self._read_body()
        tenant = self.headers.get("X-Nexus-Tenant", "")

        if op == "/put":
            project = body["project"]
            title = body["title"]
            content = body["content"]
            with _STORE_LOCK:
                if project not in _STORE:
                    _STORE[project] = {}
                existing = _STORE[project].get(title)
                if existing:
                    existing["content"] = content
                    existing["tags"] = body.get("tags", "")
                    existing["ttl"] = body.get("ttl")
                    self._send(200, {"id": existing["id"]})
                else:
                    entry = _make_entry(project, title, content,
                                       tags=body.get("tags", ""),
                                       ttl=body.get("ttl"),
                                       agent=body.get("agent"),
                                       session=body.get("session"))
                    _STORE[project][title] = entry
                    self._send(200, {"id": entry["id"]})

        elif op == "/put_or_merge":
            # Server-side Jaccard + conditional merge or insert
            project = body["project"]
            title = body["title"]
            content = body["content"]
            tags = body.get("tags", "")
            min_sim = float(body.get("min_similarity", 0.5))
            stopwords = {"the","a","an","in","of","for","to","and","or","is","are","was",
                         "it","that","this","with","on","at","by","from","as","be","not"}

            def _words(text: str) -> set:
                return {w.lower() for w in text.split() if len(w) > 2 and w.lower() not in stopwords}

            new_words = _words(content)
            with _STORE_LOCK:
                best_id = None
                best_jaccard = 0.0
                best_content = ""
                if new_words and project in _STORE:
                    for t, entry in _STORE[project].items():
                        if t == title:
                            continue
                        ew = _words(entry.get("content", ""))
                        if not ew:
                            continue
                        j = len(new_words & ew) / len(new_words | ew)
                        if j > best_jaccard:
                            best_jaccard = j
                            best_id = entry["id"]
                            best_content = entry.get("content", "")

                if best_id is not None and best_jaccard >= min_sim:
                    # Merge: update the best entry
                    for t, entry in _STORE[project].items():
                        if entry["id"] == best_id:
                            merged = (f"{best_content}\n\n<!-- merged from {title!r} @ 2026-06-06T20:00:00Z "
                                      f"(jaccard={best_jaccard:.2f}) -->\n{content}")
                            entry["content"] = merged
                            entry["timestamp"] = "2026-06-06T20:00:01Z"
                            break
                    self._send(200, {"id": best_id, "action": "merged"})
                else:
                    # Insert/upsert
                    if project not in _STORE:
                        _STORE[project] = {}
                    existing = _STORE[project].get(title)
                    if existing:
                        existing["content"] = content
                        existing["tags"] = tags
                        self._send(200, {"id": existing["id"], "action": "inserted"})
                    else:
                        entry = _make_entry(project, title, content,
                                           tags=tags,
                                           ttl=body.get("ttl"),
                                           agent=body.get("agent"),
                                           session=body.get("session"))
                        _STORE[project][title] = entry
                        self._send(200, {"id": entry["id"], "action": "inserted"})

        elif op == "/search":
            raw_query = body.get("query", "")
            # nexus-senub critic follow-up: mirrors MemoryHandler.requireString
            # running BEFORE the repository is ever called — a missing/blank
            # query is a DIFFERENT, discriminator-less 400 (same {"error":...}
            # shape, no "code" field). Must stay a plain httpx.HTTPStatusError
            # on the client, never mislabeled as a degenerate-query rejection.
            if not raw_query.strip():
                self._send(400, {"error": "missing required field: query"})
                return
            query = raw_query.lower()
            project_filter = body.get("project")
            # nexus-senub: CONTENT is reachable only for a non-degenerate query
            # — mirrors the real engine's content column being indexed ONLY
            # through the stopword-stripping 'english' tsvector leg
            # (MemoryRepository.ftsQuery), while title/tags use 'simple' (no
            # stopword stripping) and stay reachable. A naive plain substring
            # check on content would find "and" inside "clause and clause"
            # trivially and never exercise the 400 this fake exists to
            # simulate — that IS the bug this fix closes (found by the real
            # failure: DID NOT RAISE).
            degenerate = _has_no_searchable_terms(raw_query)
            results = []
            with _STORE_LOCK:
                for proj, entries in _STORE.items():
                    if project_filter and proj != project_filter:
                        continue
                    for entry in entries.values():
                        title_hit = query in entry["title"].lower()
                        content_hit = (not degenerate) and (query in entry["content"].lower())
                        if title_hit or content_hit:
                            results.append(dict(entry))
            # only fires when the search ALSO came back empty, so a real
            # title/tag hit through a stopword-shaped query still 200s.
            if not results and degenerate:
                self._send(400, {
                    "error": (
                        f"no searchable terms in query '{raw_query}' — every "
                        "word is a stopword, punctuation, or otherwise not "
                        "indexable prose text"
                    ),
                    # nexus-senub critic follow-up: the machine-readable
                    # discriminator — MUST be present so HttpMemoryStore
                    # converts this (and ONLY this) 400 class to ValueError.
                    "code": "no_searchable_terms",
                })
                return
            self._send(200, results)

        elif op == "/search_glob":
            raw_query = body.get("query", "")
            if not raw_query.strip():
                self._send(400, {"error": "missing required field: query"})
                return
            query = raw_query.lower()
            glob = body.get("project_glob", "").replace("*", "")
            # nexus-senub: same content-only-reachable-when-non-degenerate
            # asymmetry as /search above.
            degenerate = _has_no_searchable_terms(raw_query)
            results = []
            with _STORE_LOCK:
                for proj, entries in _STORE.items():
                    if glob and glob not in proj:
                        continue
                    for entry in entries.values():
                        if (not degenerate) and (query in entry["content"].lower()):
                            results.append(dict(entry))
            if not results and degenerate:
                self._send(400, {
                    "error": (
                        f"no searchable terms in query '{raw_query}' — every "
                        "word is a stopword, punctuation, or otherwise not "
                        "indexable prose text"
                    ),
                    "code": "no_searchable_terms",
                })
                return
            self._send(200, results)

        elif op == "/search_by_tag":
            raw_query = body.get("query", "")
            if not raw_query.strip():
                self._send(400, {"error": "missing required field: query"})
                return
            query = raw_query.lower()
            tag = body.get("tag", "")
            # nexus-senub: same content-only-reachable-when-non-degenerate
            # asymmetry as /search above.
            degenerate = _has_no_searchable_terms(raw_query)
            results = []
            with _STORE_LOCK:
                for proj, entries in _STORE.items():
                    for entry in entries.values():
                        tags = entry.get("tags", "")
                        tag_list = [t.strip() for t in tags.split(",") if t.strip()]
                        if (not degenerate) and (query in entry["content"].lower()) and tag in tag_list:
                            results.append(dict(entry))
            if not results and degenerate:
                self._send(400, {
                    "error": (
                        f"no searchable terms in query '{raw_query}' — every "
                        "word is a stopword, punctuation, or otherwise not "
                        "indexable prose text"
                    ),
                    "code": "no_searchable_terms",
                })
                return
            self._send(200, results)

        elif op == "/expire":
            # Stub: nothing expires in tests (the old engine's reply shape),
            # unless _EXPIRE_NEW_SHAPE asks for the RDR-207 engine's.
            if not _EXPIRE_NEW_SHAPE[0]:
                self._send(200, {"deleted_ids": []})
                return
            quarantined = []
            with _STORE_LOCK:
                for entries in _STORE.values():
                    for title, entry in list(entries.items()):
                        if entry.get("ttl") == 1:
                            del entries[title]
                            _QUARANTINED[entry["id"]] = {
                                **entry, "quarantined_at": _QUARANTINED_AT, "rolled_up_at": None,
                            }
                            quarantined.append(entry["id"])
            self._send(200, {"deleted_ids": [], "quarantined_ids": quarantined})

        elif op == "/reap":
            with _STORE_LOCK:
                reaped = [i for i, row in _QUARANTINED.items() if row["rolled_up_at"]]
                for i in reaped:
                    del _QUARANTINED[i]
            self._send(200, {"deleted_ids": reaped})

        elif (restore := re.fullmatch(r"/(\d+)/restore", op)) is not None:
            with _STORE_LOCK:
                row = _QUARANTINED.pop(int(restore.group(1)), None)
                if row is not None:
                    row = {k: v for k, v in row.items() if k not in ("quarantined_at", "rolled_up_at")}
                    row["ttl"] = None
                    _STORE.setdefault(row["project"], {})[row["title"]] = row
            self._send(200, {"restored": row is not None})

        elif op == "/summaries":
            source_ids = body.get("source_ids") or []
            # MemoryHandler's requireString / requireLongList: each missing
            # or blank field is a 400 before the repository is called.
            if not source_ids or any(
                not str(body.get(f, "")).strip() for f in ("project", "content", "model")
            ):
                self._send(400, {"error": "project, source_ids, content and model are required"})
                return
            project = body["project"]
            with _STORE_LOCK:
                known = {i for i, row in _QUARANTINED.items() if row["project"] == project}
                known |= {e["id"] for e in _STORE.get(project, {}).values()}
                unknown = [i for i in source_ids if i not in known]
                if unknown:
                    self._send(409, {
                        "error": f"source ids {unknown} are not rows of {project}",
                        "code": "unknown_source_id",
                    })
                    return
                for i in source_ids:
                    if i in _QUARANTINED:
                        _QUARANTINED[i]["rolled_up_at"] = "2026-06-08T00:00:00Z"
                summary_id = _next_id()
                _SUMMARIES.append({
                    "id": summary_id, "project": project, "content": body["content"],
                    "source_ids": list(source_ids), "produced_at": "2026-06-08T00:00:00Z",
                    "model": body["model"], "produced_by": body.get("produced_by"),
                })
            self._send(200, {"id": summary_id})

        elif op == "/merge":
            keep_id = body.get("keep_id")
            delete_ids = body.get("delete_ids", [])
            merged_content = body.get("merged_content", "")
            with _STORE_LOCK:
                found = False
                for proj, entries in _STORE.items():
                    for title, entry in list(entries.items()):
                        if entry["id"] == keep_id:
                            entry["content"] = merged_content
                            found = True
                        elif entry["id"] in delete_ids:
                            del _STORE[proj][title]
                if not found:
                    self._send(409, {"error": f"keepId {keep_id} not found"})
                    return
            self._send(204, None, no_content=True)

        else:
            self._send(404, {"error": "not found"})

    def do_GET(self) -> None:
        if not self._check_auth():
            return
        op = self._op()
        params = self._params()

        if op == "/get":
            if "id" in params:
                search_id = int(params["id"])
                with _STORE_LOCK:
                    for proj, entries in _STORE.items():
                        for entry in entries.values():
                            if entry["id"] == search_id:
                                # Access tracking: increment on GET (mirrors Java MemoryRepository.findById)
                                _track(entry, params)
                                self._send(200, dict(entry))
                                return
                self._send(404, {"error": "not found"})
            else:
                project = params.get("project", "")
                title = params.get("title", "")
                with _STORE_LOCK:
                    entry = _STORE.get(project, {}).get(title)
                    if entry:
                        # Access tracking: increment on GET (mirrors Java MemoryRepository.findByTitle)
                        _track(entry, params)
                        self._send(200, dict(entry))
                    else:
                        self._send(404, {"error": "not found"})

        elif op == "/resolve":
            project = params.get("project", "")
            title = params.get("title", "")
            with _STORE_LOCK:
                proj_entries = _STORE.get(project, {})
                exact = proj_entries.get(title)
                if exact:
                    # Access tracking for exact match (mirrors Java resolveTitle)
                    _track(exact, params)
                    self._send(200, {"entry": dict(exact), "candidates": []})
                    return
                # Prefix match
                candidates = [
                    e for t, e in proj_entries.items() if t.startswith(title)
                ]
                if len(candidates) == 1:
                    # Access tracking for unique prefix match
                    _track(candidates[0], params)
                    self._send(200, {"entry": dict(candidates[0]), "candidates": []})
                else:
                    self._send(200, {"entry": None, "candidates": [dict(c) for c in candidates]})

        elif op == "/list":
            project = params.get("project")
            agent = params.get("agent")
            results = []
            with _STORE_LOCK:
                for proj, entries in _STORE.items():
                    if project and proj != project:
                        continue
                    for entry in entries.values():
                        if agent and entry.get("agent") != agent:
                            continue
                        results.append({
                            "id": entry["id"],
                            "project": entry["project"],
                            "title": entry["title"],
                            "agent": entry["agent"],
                            "timestamp": entry["timestamp"],
                        })
            self._send(200, results)

        elif op == "/projects":
            prefix = params.get("prefix", "")
            with _STORE_LOCK:
                seen = []
                for proj in _STORE:
                    if proj.startswith(prefix):
                        # last_updated from first entry timestamp
                        entries = list(_STORE[proj].values())
                        last = entries[0]["timestamp"] if entries else None
                        seen.append({"project": proj, "last_updated": last or ""})
            self._send(200, seen)

        elif op == "/all":
            project = params.get("project", "")
            with _STORE_LOCK:
                entries = [dict(e) for e in _STORE.get(project, {}).values()]
            self._send(200, entries)

        elif op == "/quarantined":
            project = params.get("project")
            with _STORE_LOCK:
                rows = [dict(r) for r in _QUARANTINED.values() if not project or r["project"] == project]
            self._send(200, rows)

        elif op == "/summaries":
            project = params.get("project")
            with _STORE_LOCK:
                rows = [dict(s) for s in _SUMMARIES if not project or s["project"] == project]
            self._send(200, rows)

        elif op == "/flag_stale":
            project = params.get("project", "")
            with _STORE_LOCK:
                entries = [dict(e) for e in _STORE.get(project, {}).values()]
            # Stub: return all entries (idle_days=0 means everything stale)
            self._send(200, entries)

        else:
            self._send(404, {"error": "not found"})

    def do_DELETE(self) -> None:
        if not self._check_auth():
            return
        op = self._op()
        params = self._params()

        if op == "/delete":
            with _STORE_LOCK:
                if "id" in params:
                    del_id = int(params["id"])
                    deleted = False
                    for proj, entries in _STORE.items():
                        for title, entry in list(entries.items()):
                            if entry["id"] == del_id:
                                del _STORE[proj][title]
                                deleted = True
                                break
                    self._send(200, {"deleted": deleted})
                else:
                    project = params.get("project", "")
                    title = params.get("title", "")
                    entry = _STORE.get(project, {}).pop(title, None)
                    self._send(200, {"deleted": entry is not None})
        else:
            self._send(404, {"error": "not found"})


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def fake_server():
    """Start the fake HTTP server on a free port. Module-scoped for speed."""
    with fake_http_server(_FakeMemoryHandler) as url:
        yield url


@pytest.fixture(autouse=True)
def clear_store():
    """Reset the fake store before each test to ensure isolation."""
    with _STORE_LOCK:
        _STORE.clear()
        _QUARANTINED.clear()
        _SUMMARIES.clear()
        _EXPIRE_NEW_SHAPE[0] = False
        _ID_SEQ[0] = 1
    yield


@pytest.fixture()
def store(fake_server: str):
    """Return a configured HttpMemoryStore pointing at the fake server."""
    s = HttpMemoryStore(base_url=fake_server, _token=TOKEN)
    yield s
    s.close()


# ── Tests ──────────────────────────────────────────────────────────────────────

class TestPutGet:
    # test_put_returns_id / test_put_upsert_returns_same_id / test_get_by_id /
    # test_get_missing_returns_none moved to the store-parametrized contract
    # in test_t2_store_crud_contract.py (test-suite-compression P1d) —
    # memory, plan_library, and scratch all share the same synthetic-
    # identifier put/get/upsert/delete shape.

    def test_get_by_project_title(self, store: HttpMemoryStore) -> None:
        store.put("proj-b", "t1", "content b1", ttl=30)
        entry = store.get(project="proj-b", title="t1")
        assert entry is not None
        assert entry["title"] == "t1"
        assert entry["content"] == "content b1"

    def test_get_requires_id_or_project_title(self, store: HttpMemoryStore) -> None:
        with pytest.raises(ValueError):
            store.get()


class TestPutReplacing:
    """RDR-238 P1 S2. The fake server ignores unknown fields and answers {"id"}, which
    is exactly an engine that predates ``replaces``; the engine-backed cases are in
    tests/test_memory_replaces.py."""

    def test_plain_put_still_returns_the_row_id(self, store: HttpMemoryStore) -> None:
        assert isinstance(store.put("rp", "plain", "content", ttl=30), int)

    def test_an_engine_without_replaces_fails_after_writing_the_new_row(
        self, store: HttpMemoryStore,
    ) -> None:
        store.put("rp", "old", "old content", ttl=30)
        with pytest.raises(ReplacesEchoMissingError, match="may still be alive"):
            store.put_replacing("rp", "new", "new content", replaces="old")
        written = store.get(project="rp", title="new")
        assert written is not None, "the old engine wrote the new row; the error must say so"
        assert written["content"] == "new content\nreplaces: old"
        assert store.get(project="rp", title="old") is not None


class TestResolveTitle:
    def test_exact_match(self, store: HttpMemoryStore) -> None:
        store.put("rp", "exact-title", "c", ttl=30)
        entry, candidates = store.resolve_title("rp", "exact-title")
        assert entry is not None
        assert entry["title"] == "exact-title"
        assert candidates == []

    def test_prefix_unique(self, store: HttpMemoryStore) -> None:
        store.put("rp", "unique-prefix-xyz", "c", ttl=30)
        entry, candidates = store.resolve_title("rp", "unique-prefix")
        assert entry is not None
        assert candidates == []

    def test_multiple_candidates(self, store: HttpMemoryStore) -> None:
        store.put("rp", "multi-a", "c", ttl=30)
        store.put("rp", "multi-b", "c", ttl=30)
        entry, candidates = store.resolve_title("rp", "multi")
        assert entry is None
        assert len(candidates) == 2

    def test_no_match(self, store: HttpMemoryStore) -> None:
        entry, candidates = store.resolve_title("rp", "nonexistent")
        assert entry is None
        assert candidates == []


class TestSearch:
    def test_search_returns_matching_entries(self, store: HttpMemoryStore) -> None:
        store.put("sp", "s1", "frobnicator unique content", ttl=30)
        store.put("sp", "s2", "other content here", ttl=30)
        results = store.search("frobnicator", project="sp")
        assert len(results) >= 1
        assert any(r["title"] == "s1" for r in results)

    def test_search_no_match_returns_empty(self, store: HttpMemoryStore) -> None:
        results = store.search("zzzznotfound", project="empty-proj")
        assert results == []

    def test_search_page_against_an_engine_that_answers_a_bare_list(self, store: HttpMemoryStore) -> None:
        """An engine older than RDR-209's page ignores limit and answers every match (and has already
        stamped them all, RDR A6). The client cuts the same page and counts the list as the total."""
        for i in range(5):
            store.put("oldeng", f"o{i}", f"marramgrass entry {i}", ttl=30)
        everything = store.search("marramgrass", project="oldeng")

        rows, total = store.search_page("marramgrass", project="oldeng", limit=2, offset=1)

        assert total == len(everything) == 5
        assert [r["title"] for r in rows] == [r["title"] for r in everything[1:3]]
        assert store.search_page("marramgrass", project="oldeng", limit=2, offset=9) == ([], 5)

    def test_search_page_stopword_only_raises_value_error(self, store: HttpMemoryStore) -> None:
        with pytest.raises(ValueError):
            store.search_page("and", project="sp", limit=5, offset=0)

    def test_search_page_fallback_clamps_the_page_where_the_engine_does(self, monkeypatch) -> None:
        """The new engine clamps a limit above 10,000 (as /v1/memory/list does); the old-engine
        fallback cuts the same page, so the page size does not depend on the engine."""
        bare = HttpMemoryStore.__new__(HttpMemoryStore)
        rows = [{"id": i, "project": "p", "title": f"t{i}", "content": "c"} for i in range(10_005)]
        monkeypatch.setattr(bare, "_post", lambda path, payload, **kw: rows)

        page, total = bare.search_page("c", project="p", limit=20_000, offset=0)

        assert total == 10_005
        assert len(page) == 10_000

    @pytest.mark.parametrize(("answer", "expected"), [
        ({"rows": [{"id": 1, "project": "p", "title": "a", "content": "c"}], "matching_total": 7},
         (["a"], 7)),
        ({"rows": [], "matching_total": 7}, ([], 7)),
        ({"rows": "not a list", "matching_total": 7}, ([], 0)),
        ({"rows": [], "matching_total": "abc"}, ([], 0)),
        ({"rows": [], "matching_total": True}, ([], 0)),
        ("a string", ([], 0)),
        (None, ([], 0)),
    ])
    def test_search_page_reads_each_answer_shape(self, monkeypatch, answer, expected) -> None:
        bare = HttpMemoryStore.__new__(HttpMemoryStore)
        monkeypatch.setattr(bare, "_post", lambda path, payload, **kw: answer)

        rows, total = bare.search_page("c", project="p", limit=5, offset=0)

        assert ([r["title"] for r in rows], total) == expected

    def test_search_glob(self, store: HttpMemoryStore) -> None:
        store.put("glob-prod", "g1", "quuxzorp globbing content", ttl=30)
        results = store.search_glob("quuxzorp", "glob-*")
        assert len(results) >= 1

    def test_search_by_tag(self, store: HttpMemoryStore) -> None:
        store.put("tp", "tagged", "blorptastic tagged", tags="rdr,special", ttl=30)
        results = store.search_by_tag("blorptastic", "special")
        assert len(results) >= 1
        assert results[0]["title"] == "tagged"

    # ── nexus-senub: degenerate (stopword-only) query 400 -> ValueError ──────

    def test_search_stopwordOnly_raisesValueError_notSilentEmpty(
        self, store: HttpMemoryStore,
    ) -> None:
        store.put("senub-p", "operators.md", "clause and clause", ttl=30)
        with pytest.raises(ValueError, match="and"):
            store.search("and", project="senub-p")

    def test_search_realQuery_stillReturnsEmptyList_notValueError(
        self, store: HttpMemoryStore,
    ) -> None:
        # NON-VACUITY companion: a real (non-stopword) query that matches
        # nothing must stay a plain empty list, never an exception — the
        # guard only fires for a degenerate query, not for any empty result.
        results = store.search("zzznotpresent", project="senub-p-control")
        assert results == []

    def test_search_glob_stopwordOnly_raisesValueError(
        self, store: HttpMemoryStore,
    ) -> None:
        store.put("senub-glob-p", "g.md", "clause and clause", ttl=30)
        with pytest.raises(ValueError, match="and"):
            store.search_glob("and", "senub-glob-*")

    def test_search_by_tag_stopwordOnly_raisesValueError(
        self, store: HttpMemoryStore,
    ) -> None:
        store.put("senub-tag-p", "t.md", "clause and clause", tags="rdr", ttl=30)
        with pytest.raises(ValueError, match="and"):
            store.search_by_tag("and", "zzz-no-such-tag")

    # ── critic follow-up (nexus-senub review [21909], Significant finding):
    #    the ValueError conversion must key on a structured discriminator,
    #    never the bare 400 status — pin BOTH directions so a future caller
    #    bug (e.g. a missing/blank query) can never be mislabeled as a
    #    degenerate-query rejection and silently absorbed by db/t1.py's
    #    pre-existing `except ValueError: return []`. ──────────────────────

    def test_search_degenerateQueryMarker_becomesValueError(
        self, store: HttpMemoryStore,
    ) -> None:
        # Same case as test_search_stopwordOnly_raisesValueError_notSilentEmpty
        # above, restated to name the discriminator explicitly: the fake's
        # 400 for this case carries "code": "no_searchable_terms", and THAT
        # is what the client keys on, not the status code alone.
        store.put("senub-marker-p", "operators.md", "clause and clause", ttl=30)
        with pytest.raises(ValueError, match="and"):
            store.search("and", project="senub-marker-p")

    def test_search_discriminatorLess400_propagatesAsHTTPStatusError(
        self, store: HttpMemoryStore,
    ) -> None:
        # A missing/blank query is a DIFFERENT 400 class — same {"error":...}
        # shape, no "code" field (mirrors MemoryHandler.requireString, which
        # runs BEFORE the repository and never sees the query at all). Must
        # propagate as its natural httpx.HTTPStatusError, NEVER become a
        # ValueError — a client that converted every 400 indiscriminately
        # would relabel this caller bug as "your query is unsearchable" and
        # a caller using the pre-existing `except ValueError: return []`
        # pattern (nexus/db/t1.py:98) would silently swallow it.
        with pytest.raises(httpx.HTTPStatusError):
            store.search("")


class TestListAndAll:
    def test_list_entries_all_projects(self, store: HttpMemoryStore) -> None:
        store.put("lp1", "la", "ca", ttl=30)
        store.put("lp2", "lb", "cb", ttl=30)
        entries = store.list_entries()
        assert len(entries) >= 2

    def test_list_entries_project_filter(self, store: HttpMemoryStore) -> None:
        store.put("lp-filter", "lf1", "c1", ttl=30)
        store.put("other-proj", "of1", "c2", ttl=30)
        entries = store.list_entries(project="lp-filter")
        assert all(e["project"] == "lp-filter" for e in entries)

    def test_get_all_returns_full_rows(self, store: HttpMemoryStore) -> None:
        store.put("all-p", "a1", "full content", ttl=30)
        entries = store.get_all("all-p")
        assert len(entries) == 1
        assert "content" in entries[0]

    def test_get_projects_with_prefix(self, store: HttpMemoryStore) -> None:
        store.put("my-proj-alpha", "e1", "c", ttl=30)
        rows = store.get_projects_with_prefix("my-proj")
        assert any(r["project"] == "my-proj-alpha" for r in rows)

    def test_get_projects_empty_prefix(self, store: HttpMemoryStore) -> None:
        result = store.get_projects_with_prefix("")
        assert result == []


class TestDelete:
    # test_delete_by_id moved to the store-parametrized contract in
    # test_t2_store_crud_contract.py (test-suite-compression P1d).

    def test_delete_by_project_title(self, store: HttpMemoryStore) -> None:
        store.put("dp", "del1", "c", ttl=30)
        deleted = store.delete(project="dp", title="del1")
        assert deleted is True
        # Second delete returns False
        deleted2 = store.delete(project="dp", title="del1")
        assert deleted2 is False

    def test_delete_requires_id_or_project_title(self, store: HttpMemoryStore) -> None:
        with pytest.raises(ValueError):
            store.delete()


class TestExpire:
    def test_expire_against_old_engine_shape_parses(self, store: HttpMemoryStore) -> None:
        # The stub replies {"deleted_ids": []} with no quarantined_ids, the
        # shape of every engine before RDR-207 Phase 1: the new client reads
        # both lists as empty (docs/wire-contract-pending.md, [additive]).
        result = store.expire()
        assert result.deleted_ids == []
        assert result.quarantined_ids == []
        assert result.swept == 0


class TestQuarantine:
    """RDR-207 Phase 2 (nexus-l3yuc.12): the two-list expire response and the
    five quarantine routes, against the fake's copy of the RDR-207 engine
    (MemoryHandler's /expire, /reap, /{id}/restore, /quarantined, /summaries).
    """

    def _quarantine_one(self, store: HttpMemoryStore) -> int:
        _EXPIRE_NEW_SHAPE[0] = True
        row_id = store.put("p", "old.md", "stale", ttl=1)
        store.put("p", "keep.md", "live", ttl=None)
        result = store.expire()
        assert result.deleted_ids == [], "the RDR-207 engine's deleted_ids is always empty"
        assert result.quarantined_ids == [row_id] and result.swept == 1
        return row_id

    def test_expire_new_engine_shape_reports_quarantined_ids(self, store: HttpMemoryStore) -> None:
        row_id = self._quarantine_one(store)
        assert store.get(id=row_id) is None, "a quarantined row is hidden from get"

    def test_list_quarantined_carries_the_full_record_and_both_stamps(
        self, store: HttpMemoryStore,
    ) -> None:
        row_id = self._quarantine_one(store)
        [row] = store.list_quarantined()
        assert (row["id"], row["project"], row["title"], row["content"]) == (row_id, "p", "old.md", "stale")
        assert (row["quarantined_at"], row["rolled_up_at"]) == (_QUARANTINED_AT, None)
        assert isinstance(row["id"], int) and row["tags"] == "" and row["last_accessed"] == ""
        assert store.list_quarantined(project="p") == [row]
        assert store.list_quarantined(project="other") == []

    def test_find_quarantined_by_id_and_by_title(self, store: HttpMemoryStore) -> None:
        row_id = self._quarantine_one(store)
        assert store.find_quarantined(id=row_id)["title"] == "old.md"
        assert store.find_quarantined(project="p", title="old.md")["id"] == row_id
        assert store.find_quarantined(id=row_id + 99) is None
        assert store.find_quarantined(project="p", title="keep.md") is None, "a live row is not quarantined"
        with pytest.raises(ValueError):
            store.find_quarantined(project="p")

    def test_find_quarantined_against_an_engine_older_than_rdr_207_is_none(
        self, store: HttpMemoryStore, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        request = httpx.Request("GET", "http://engine.test/v1/memory/quarantined")

        def _route_missing(project=None):
            raise httpx.HTTPStatusError(
                "404", request=request, response=httpx.Response(404, request=request),
            )

        monkeypatch.setattr(store, "list_quarantined", _route_missing)
        assert store.find_quarantined(id=1) is None

    def test_restore_returns_the_row_as_permanent(self, store: HttpMemoryStore) -> None:
        row_id = self._quarantine_one(store)
        assert store.restore(row_id) is True
        back = store.get(id=row_id)
        assert back is not None and back["ttl"] is None
        assert store.list_quarantined() == []
        assert store.restore(row_id) is False, "no quarantined row with that id any more"

    def test_summary_marks_its_sources_and_reap_deletes_only_marked(
        self, store: HttpMemoryStore,
    ) -> None:
        row_id = self._quarantine_one(store)
        assert store.reap() == [], "an unmarked quarantined row is never reaped"

        summary_id = store.insert_summary("p", "covers old.md", [row_id], "stub", produced_by="test")
        [marked] = store.list_quarantined()
        assert marked["rolled_up_at"] is not None
        assert store.list_summaries() == [{
            "id": summary_id, "project": "p", "content": "covers old.md",
            "source_ids": [row_id], "produced_at": "2026-06-08T00:00:00Z",
            "model": "stub", "produced_by": "test",
        }]
        assert store.list_summaries(project="other") == []

        assert store.reap() == [row_id]
        assert store.list_quarantined() == []
        assert store.list_summaries()[0]["source_ids"] == [row_id], "the summary outlives its sources"

    def test_summaries_post_without_a_project_is_a_400(self, store: HttpMemoryStore) -> None:
        """The fake mirrors MemoryHandler.requireString: a missing field is a
        400 before anything is written (code review, nexus-l3yuc.14)."""
        with pytest.raises(httpx.HTTPStatusError) as exc:
            store._post(
                "/v1/memory/summaries",
                {"content": "covers nothing", "source_ids": [1], "model": "stub"},
            )
        assert exc.value.response.status_code == 400
        assert store.list_summaries() == []

    def test_insert_summary_with_an_unknown_source_is_a_409(self, store: HttpMemoryStore) -> None:
        with pytest.raises(httpx.HTTPStatusError) as exc:
            store.insert_summary("p", "covers nothing", [424242], "stub")
        assert exc.value.response.status_code == 409
        assert exc.value.response.json()["code"] == "unknown_source_id"
        assert store.list_summaries() == []


class TestMerge:
    def test_merge_memories_updates_keep_deletes_others(self, store: HttpMemoryStore) -> None:
        id1 = store.put("mp", "keep-me", "keep content", ttl=30)
        id2 = store.put("mp", "delete-me", "delete content", ttl=30)
        store.merge_memories(id1, [id2], "merged content")
        # keep entry has new content
        entry = store.get(id=id1)
        assert entry is not None
        assert entry["content"] == "merged content"
        # delete entry is gone
        assert store.get(id=id2) is None

    def test_merge_raises_value_error_when_keep_in_delete_ids(self, store: HttpMemoryStore) -> None:
        with pytest.raises(ValueError, match="must not be in delete_ids"):
            store.merge_memories(1, [1], "content")

    def test_merge_raises_key_error_when_keep_not_found(self, store: HttpMemoryStore) -> None:
        with pytest.raises(KeyError):
            store.merge_memories(999999, [888888], "content")


class TestFlagStale:
    def test_flag_stale_returns_list(self, store: HttpMemoryStore) -> None:
        store.put("stale-proj", "stale-entry", "old", ttl=30)
        result = store.flag_stale_memories("stale-proj", idle_days=0)
        assert isinstance(result, list)


class TestFindOverlapping:
    def test_find_overlapping_memories_no_overlap(self, store: HttpMemoryStore) -> None:
        store.put("ol", "e1", "apple orange banana mango fruit", ttl=30)
        store.put("ol", "e2", "car truck vehicle engine motor", ttl=30)
        pairs = store.find_overlapping_memories("ol", min_similarity=0.5)
        assert pairs == []

    def test_find_overlapping_memories_with_overlap(self, store: HttpMemoryStore) -> None:
        common = "architecture design patterns system components module interface"
        store.put("ov", "e1", common + " frontend web", ttl=30)
        store.put("ov", "e2", common + " backend api", ttl=30)
        pairs = store.find_overlapping_memories("ov", min_similarity=0.3)
        assert len(pairs) >= 1

    def test_find_overlapping_large_project_degrades_on_bare_oserror(
        self, store: HttpMemoryStore, monkeypatch,
    ) -> None:
        """nexus-fzgd6: the large-project FTS-prefilter branch is best-effort —
        a bare ConnectionResetError (OSError subclass, NOT httpx.HTTPError)
        leaking through _send's post-retry attempt must degrade (skip the
        candidate fetch), never crash the whole overlap scan."""
        from nexus.db.t2 import http_memory_store as hms

        common = "architecture design patterns system components module interface"
        store.put("ose", "e1", common + " frontend web", ttl=30)
        store.put("ose", "e2", common + " backend api", ttl=30)
        store.put("ose", "e3", common + " data pipeline", ttl=30)
        # Force the large-project branch, then make every candidate search
        # raise the bare-OSError shape.
        monkeypatch.setattr(hms, "_ALL_PAIRS_MAX_ENTRIES", 1)

        def _reset(*a, **k):
            raise ConnectionResetError("peer reset")

        monkeypatch.setattr(store, "search", _reset)
        pairs = store.find_overlapping_memories("ose", min_similarity=0.3)
        assert pairs == []  # degraded, not crashed


class TestPutOrMerge:
    def test_put_or_merge_inserts_new(self, store: HttpMemoryStore) -> None:
        row_id, action = store.put_or_merge("pm", "new-entry", "unique new content", ttl=30)
        assert action == "inserted"
        assert row_id > 0

    def test_put_or_merge_merges_similar(self, store: HttpMemoryStore) -> None:
        common = "distributed system architecture design patterns microservices"
        store.put("pm2", "existing", common + " first entry data", ttl=30)
        _, action = store.put_or_merge(
            "pm2", "new-similar", common + " second entry data",
            ttl=30, min_similarity=0.3
        )
        # Should merge because content is very similar
        assert action == "merged"


class TestNormalization:
    """Shape/normalization invariants of a single PUT+GET round-trip,
    consolidated into one journey (test-suite-compression P1d, P1c's
    scenario-collapse methodology — every original assertion survives,
    now packed into fewer test-function bodies) — was 5 single-assertion
    tests each doing its own isolated put+get for one invariant."""

    def test_put_get_shape_invariants(self, store: HttpMemoryStore) -> None:
        import re

        # Before first GET, last_accessed is "" (Java server sends "" for
        # NULL rows) — checked via get_all, which doesn't track access.
        row_id = store.put("norm", "n1", "content", ttl=30)
        pre_access = store.get_all("norm")
        assert len(pre_access) == 1
        assert pre_access[0]["last_accessed"] == ""

        # id must be int.
        entry = store.get(id=row_id)
        assert entry is not None
        assert isinstance(entry["id"], int)

        # Critical #2: tags must always be present as '' when not specified.
        assert "tags" in entry, "tags key must always be present in entry dict"
        assert entry["tags"] == ""

        # Significant #4: timestamp is UTC second-precision ISO with trailing Z.
        ts = entry["timestamp"]
        assert re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", ts), (
            f"timestamp must match yyyy-MM-dd'T'HH:mm:ss'Z', got: {ts!r}"
        )

        # Significant #5: access_count must increment on each GET call.
        e1 = store.get(project="norm", title="n1")
        e2 = store.get(project="norm", title="n1")
        assert e1 is not None and e2 is not None
        assert e2["access_count"] > e1["access_count"], (
            "access_count must increment on each GET"
        )

    def test_only_a_chosen_read_raises_the_chosen_pair(self, store):
        """RDR-271: a plain read leaves the pair at 0 and ""; ``chosen=True`` on get and resolve raises it."""
        store.put("norm", "c1", "content", ttl=30)
        plain = store.get(project="norm", title="c1")
        assert (plain["chosen_count"], plain["chosen_at"]) == (0, "")
        picked = store.get(project="norm", title="c1", chosen=True)
        assert picked["chosen_count"] == 1 and picked["chosen_at"]
        resolved, _ = store.resolve_title("norm", "c", chosen=True)
        assert resolved["chosen_count"] == 2
        assert store.get_all("norm")[0]["chosen_count"] == 2


class TestAuthAndConfig:
    # test_missing_port_raises / test_missing_token_raises moved to the
    # shared parametrized suite in test_t2_store_config_contract.py
    # (test-suite-compression P1b) — HttpMemoryStore and HttpTelemetryStore
    # both adopt RefreshableHttpStoreMixin and raise the identical
    # RuntimeError shape on unresolvable NX_SERVICE_PORT / NX_SERVICE_TOKEN.

    def test_close_is_idempotent(self, fake_server: str) -> None:
        s = HttpMemoryStore(base_url=fake_server, _token=TOKEN)
        s.close()
        s.close()  # should not raise


class TestCrossTenantIsolation:
    def test_cross_tenant_negative(self, fake_server: str) -> None:
        """The fake server checks the X-Nexus-Tenant header but doesn't enforce RLS.

        This test verifies the client sends the correct tenant header.  The real
        RLS isolation (cross-tenant data not visible) is proven end-to-end in the
        Java MemoryHandlerTest (Test 16). Cross-language E2E deferred to .9 MVV.
        """
        # Store with tenant DEFAULT_TENANT (default)
        s_default = HttpMemoryStore(base_url=fake_server, tenant=DEFAULT_TENANT, _token=TOKEN)
        s_default.put("isolated-proj", "secret-entry", "tenant secret", ttl=30)

        # Store with a different tenant header
        s_other = HttpMemoryStore(base_url=fake_server, tenant="other-tenant", _token=TOKEN)
        # The fake server doesn't enforce RLS, but in the real service this would 404.
        # What we verify here is that the correct X-Nexus-Tenant header is sent
        # (the fake server would 400 with missing tenant or serve wrong data with no header).
        entry = s_default.get(project="isolated-proj", title="secret-entry")
        assert entry is not None, "own-tenant lookup must work"

        s_default.close()
        s_other.close()
