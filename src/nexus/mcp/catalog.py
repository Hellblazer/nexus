# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""MCP catalog tools: search, show, list, register, update, link, resolve, stats.

10 registered tools + 3 demoted (plain functions, no @mcp.tool()).
"""
from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from nexus.mcp._server_version import server_version as _server_version
from nexus.mcp._tool_failure import fail as _fail
from nexus.mcp.codex_profile import nexus_tool as _nexus_tool
from nexus.mcp_not_ready import mcp_error_text as _error_text
from nexus.sensitive_output import DocumentRows, hidden_endpoints, present_entries, withheld_edges
from nexus.mcp_infra import (
    get_catalog_writer as _get_catalog_writer,
    get_recent_search_traces as _get_recent_search_traces,
    get_t1 as _get_t1,
    get_t3 as _get_t3,
    require_catalog as _require_catalog,
    resolve_tumbler_mcp as _resolve_tumbler_mcp,
    t2_ctx as _t2_ctx,
)

mcp = MCPServer("nexus-catalog", version=_server_version())

# nexus-2nxoo: this server's own MCPServer is not the one core wraps, so it gets
# its own per-call `mcp_tool_call` hook, and main() reports ITS status, not
# core's. Import-time SDK patches stay transitive (core applies them).
from nexus.mcp._tool_call_log import install_tool_call_log as _install_tool_call_log  # noqa: E402 — needs the constructed server

_TOOL_CALL_LOG_STATUS: str = _install_tool_call_log(mcp)
from nexus.mcp._slow_call_watchdog import install_slow_call_watchdog as _install_slow_call_watchdog  # noqa: E402

_SLOW_CALL_STATUS: str = _install_slow_call_watchdog(mcp)


def _patch_statuses(core_results: dict[str, str]) -> dict[str, str]:
    """What this server reports: core's import-time patches, with this server's own
    tool-call log and watchdog in place of core's (the watchdog only when it is on)."""
    out = {k: v for k, v in core_results.items() if k != "slow_call_watchdog"}
    out["tool_call_log"] = _TOOL_CALL_LOG_STATUS
    if _SLOW_CALL_STATUS != "off":
        out["slow_call_watchdog"] = _SLOW_CALL_STATUS
    return out

_BULK_DELETE_CONFIRM_THRESHOLD = 10


# ── RDR-243 Phase 3 (nexus-rfvyy.1): document rows under the output posture ──────────────────────────────────


def _present_entries(cat, entries) -> DocumentRows:
    """*entries* as the MCP reader is to see them (``sensitivity.mcp_output``); the rule is
    :func:`nexus.sensitive_output.present_entries`, shared with the CLI."""
    return present_entries(cat, entries)


# ── Registered tools ─────────────────────────────────────────────────────────


def _file_path_matches(entry_path: str, wanted: str) -> bool:
    """True when *wanted* names the same document as the stored *entry_path*.

    nexus-fhim9. The catalog stores a document's path RELATIVE to its owner
    root (``tests/test_aspect_worker.py``) while recording the absolute form
    separately in ``source_uri`` (``file:///Users/.../tests/test_aspect_worker.py``).
    An exact ``==`` against the stored value therefore rejects the absolute
    path -- which is the form a caller actually holds. It is what
    ``os.path.abspath`` produces, what ``source_uri`` records, and what any
    tool that just touched the file has in hand.

    Measured before the fix: the same document, in the same catalog, one call
    apart --

        file_path="tests/test_aspect_worker.py"            -> tumbler 1.1.100
        file_path="/Users/.../tests/test_aspect_worker.py" -> empty

    Returning empty for a path the catalog demonstrably holds under a
    different spelling is a false NEGATIVE, and the tool's name invites the
    caller to trust it -- the nexus-yg70j family, where an identity resolves
    from only one vantage point and reports absence rather than refusing.

    Matching is deliberately narrow: exact, or the stored relative path is a
    trailing path-SEGMENT suffix of the absolute one (and vice versa). Segment
    boundaries matter -- ``a/foo.py`` must not match ``a/barfoo.py`` -- so the
    suffix test is anchored on a separator rather than being a bare
    ``endswith``. No globbing, no basename-only matching: a bare
    ``foo.py`` still will not match, because that would trade a false negative
    for a false positive across every same-named file in the tree.
    """
    if not entry_path or not wanted:
        return False
    if entry_path == wanted:
        return True
    a, b = entry_path.rstrip("/"), wanted.rstrip("/")
    long_, short_ = (a, b) if len(a) >= len(b) else (b, a)
    # The shorter side must itself be multi-segment. Without this a bare
    # basename matches ("tests/x.py".endswith("/x.py") is True), which is the
    # false POSITIVE this widening exists to avoid -- it would collide across
    # every same-named file in the tree. Caught by this function's own
    # negative test on first run.
    if "/" not in short_:
        return False
    return long_.endswith("/" + short_)


def _parse_user_tumbler(raw: str, field: str):
    """Parse a caller-supplied tumbler, or raise a ValueError that says why (nexus-zdzm5).

    The text lives in ``nexus.catalog.lookup.resolve_collections.parse_user_tumbler``,
    shared with ``nx catalog resolve``.
    """
    from nexus.catalog.lookup.resolve_collections import parse_user_tumbler  # noqa: PLC0415 — function-local import avoids catalog import at module load

    return parse_user_tumbler(raw, field)


def _file_path_candidates(cat, wanted: str) -> list:
    """Every catalog document *wanted* can name under :func:`_file_path_matches`.

    The engine's owner-agnostic lookup is exact, while the catalog stores
    paths relative to the owner root and a caller usually holds the absolute
    form. So look up *wanted* plus each trailing multi-segment suffix of it
    in one batched call, then add stored-absolute rows the relative form
    names (the mirror case). The final filter is :func:`_file_path_matches`
    itself, so this can widen the search but never the match.
    """
    from nexus.catalog.tumbler import Tumbler  # noqa: PLC0415 — function-local import avoids catalog import at module load

    w = wanted.rstrip("/")
    parts = [p for p in w.split("/") if p]
    keys = list(dict.fromkeys([w, *("/".join(parts[i:]) for i in range(len(parts) - 1))]))
    found: dict = {}
    for entries in cat.find_all_by_file_paths(keys).values():
        for e in entries:
            found.setdefault(str(e.tumbler), e)
    if not w.startswith("/"):
        for d in cat.docs_with_absolute_paths():
            t = d.get("tumbler", "")
            if t and t not in found and _file_path_matches(d.get("file_path", ""), wanted):
                e = cat.resolve(Tumbler.parse(t), follow_alias=False)
                if e is not None:
                    found[t] = e
    return sorted(
        (e for e in found.values() if _file_path_matches(e.file_path, wanted)),
        key=lambda e: str(e.tumbler),
    )


def _query_desc() -> str:
    return (
        "Free-text query, full-text matched against document titles and "
        "metadata only, never document content. A topical phrase that appears "
        "only in document text matches nothing here; for content search use "
        f"the nexus server's {_nexus_tool('search')} or "
        f"{_nexus_tool('query')}."
    )


def _zero_match_note() -> str:
    """The 0-match note, naming the content-search tools as the running host calls them (Claude Code and Codex differ)."""
    return (
        "0 matches. This tool matches titles and metadata, not document "
        "content; content search is the nexus server's "
        f"{_nexus_tool('search')} and "
        f"{_nexus_tool('query')} tools."
    )


_QUERY_DESC = _query_desc()
_ZERO_MATCH_NOTE = _zero_match_note()


def _author_alone_rows(cat, author: str, *, limit: int, offset: int, keep) -> list[dict]:
    """The rows of ``catalog_search`` with *author* as its only filter (RDR-241, nexus-uwggq.2.12).

    Asks for ``limit + 1`` rows at *offset* so ``has_more`` is read from the raw rows the engine returned, then
    applies *keep* to the page as the final filter: a row *keep* drops never hides a following page. An engine
    that does not answer is an error row naming the route, never an empty answer and never a walk."""
    from nexus.catalog.engine_reads.route_unavailable import EngineRouteUnavailable  # noqa: PLC0415 — function-local import avoids catalog import at module load
    from nexus.mcp._catalog_author import read_author_rows  # noqa: PLC0415 — function-local import avoids catalog import at module load

    try:
        raw, count = read_author_rows(cat, author, want=limit + 1, offset=offset)
    except EngineRouteUnavailable as exc:
        return _fail([{"error": str(exc)}])
    has_more = len(raw) > limit
    page = [e for e in raw[:limit] if keep(e)]
    result: list[dict] = []
    if page:
        presented = _present_entries(cat, page)
        result = presented.rows + presented.trailer()
    elif not has_more:
        # An empty list renders as nothing, which reads as a broken tool (nexus-r88er F12). The route's count is an
        # upper bound (its answer is a superset of keep, nexus-uwggq.2.6), so past offset 0 the note gives it as "at
        # most"; at offset 0 an empty page means no match.
        if offset == 0:
            return [{"note": _zero_match_note()}]
        return [{"note": (
            f"No rows at offset {offset}: this search has at most {count} match{'' if count == 1 else 'es'}, "
            "all before that offset."
        )}]
    if has_more:
        result.append({"_pagination": {"next_offset": offset + limit, "limit": limit}})
    return result


# Note: core server also registers a "search" tool. No collision — Claude Code
# disambiguates by server prefix (mcp__plugin_conexus_nexus-catalog__search vs
# mcp__plugin_conexus_nexus__search).
@mcp.tool(
    name="search",
    title="Catalog Metadata Search",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def catalog_search(
    query: Annotated[str, Field(description=_QUERY_DESC)] = "",
    content_type: Annotated[str, Field(description="Exact content_type filter (e.g. \"code\", \"paper\", \"rdr\").")] = "",
    author: Annotated[str, Field(description="Author substring filter, case-insensitive.")] = "",
    corpus: Annotated[str, Field(description="Exact corpus filter.")] = "",
    owner: Annotated[str, Field(description="Owner tumbler or registered owner name.")] = "",
    file_path: Annotated[str, Field(description="File path filter (absolute or repo-relative; both forms match), or a source URI such as \"x-devonthink-item://<uuid>\".")] = "",
    limit: Annotated[int, Field(description="Page size.")] = 20,
    offset: Annotated[int, Field(description="Entries to skip, for pagination.")] = 0,
) -> list[dict]:
    """Find catalog documents by metadata: title, author, corpus, owner, or file path.

    Use this (the catalog server's `search`) to discover WHICH
    documents and collections exist before reading content; use the
    nexus server's `search`/`query` tools for semantic content search
    within those collections.

    Returns catalog entries with tumbler, physical_collection, and
    metadata — never document content. A sensitive document's row keeps
    its tumbler and carries `withheld` in place of its title and path;
    a `_withheld` entry counts them. A truncated page appends a
    `_pagination` entry with `next_offset`.

    Constraints:
    - At least one of `query`/`content_type`/`author`/`corpus`/`owner`/
      `file_path` is required.
    """
    cat, err = _require_catalog()
    if err:
        return _fail([{"error": err}])
    try:
        from nexus.catalog import entry_for_source_uri  # noqa: PLC0415 — function-local import avoids catalog import at module load
        from nexus.catalog.tumbler import Tumbler  # noqa: PLC0415 — function-local import avoids catalog import at module load

        owner_prefix = f"{_parse_user_tumbler(owner, 'owner')}." if owner else ""
        # A URI in file_path names its document by source_uri (a DEVONthink
        # record's file_path is the package path, never the URI).
        by_path_uri = entry_for_source_uri(cat, file_path) if file_path else None
        path_uri_tumbler = str(by_path_uri.tumbler) if by_path_uri is not None else ""

        def _keep(e) -> bool:
            # Every filter, applied to every candidate regardless of which
            # source produced it, so no branch can silently drop one.
            if owner_prefix and not str(e.tumbler).startswith(owner_prefix):
                return False
            if corpus and e.corpus != corpus:
                return False
            if content_type and e.content_type != content_type:
                return False
            if file_path and not (
                _file_path_matches(e.file_path, file_path) or str(e.tumbler) == path_uri_tumbler
            ):
                return False
            if author and author.lower() not in (e.author or "").lower():
                return False
            return True

        if limit < 1 or offset < 0:
            # A negative offset or a limit below 1 slices oddly (matches[2:2]
            # is empty with matches present), which would make the empty-page
            # note below claim something false.
            return _fail([{"error": f"limit must be >= 1 and offset >= 0 (got limit={limit}, offset={offset})"}])
        by_query_uri = entry_for_source_uri(cat, query) if query.strip() else None
        if by_query_uri is not None:
            # Exact identity: a source URI names one document, and full-text
            # search tokenizes the URI into nothing useful.
            matches = [by_query_uri] if _keep(by_query_uri) else []
        elif query.strip():
            if owner or corpus or file_path or author:
                # Post-filtering a capped page reports absence for matches
                # past the cap, so take every full-text match first.
                matches = [e for e in cat.find_all(query, content_type=content_type or None) if _keep(e)]
            else:
                matches = cat.find(
                    query, content_type=content_type or None, limit=offset + limit + 1,
                )
        elif author and not (owner or corpus or file_path or content_type):
            # Author alone is one bounded request to the engine's author route per page, never a walk of the
            # catalog (RDR-241, nexus-uwggq.2.12). Every other filter keeps its own complete source below.
            return _author_alone_rows(cat, author, limit=limit, offset=offset, keep=_keep)
        elif owner or corpus or file_path or content_type:
            # Each source below is COMPLETE for its own filter (nexus-3bafq:
            # the old fallback read one limit+offset+1 page of all_documents
            # and filtered it, so file_path or author alone saw the first
            # ~21 of 23,334 rows and reported absence for the rest).
            if owner:
                candidates = cat.by_owner(_parse_user_tumbler(owner, "owner"))
            elif corpus:
                candidates = cat.by_corpus(corpus)
            elif content_type:
                candidates = cat.by_content_type(content_type)
            else:
                candidates = _file_path_candidates(cat, file_path)
                if by_path_uri is not None and all(str(c.tumbler) != path_uri_tumbler for c in candidates):
                    candidates = [by_path_uri, *candidates]
            matches = [e for e in candidates if _keep(e)]
        else:
            return _fail([{"error": "query or at least one filter required"}])
        entries = matches[offset:offset + limit + 1]
        if not entries:
            # An empty list renders as nothing, which reads as a broken tool
            # (nexus-r88er F12). At offset 0 nothing matched: say what this
            # tool matches and where content search lives. Past offset 0 the
            # search may well have matches, all before the page asked for:
            # "0 matches" would be false there. len(matches) is exact here,
            # since entries is empty only when len(matches) <= offset.
            if offset == 0:
                return [{"note": _zero_match_note()}]
            return [{"note": (
                f"No rows at offset {offset}: this search has "
                f"{len(matches)} match{'' if len(matches) == 1 else 'es'}, "
                "all before that offset."
            )}]
        has_more = len(entries) > limit
        presented = _present_entries(cat, entries[:limit])
        result = presented.rows + presented.trailer()
        if has_more:
            result.append({"_pagination": {"next_offset": offset + limit, "limit": limit}})
        return result
    except Exception as e:  # noqa: BLE001 — MCP tool handler: catch-and-return-error-dict so the tool call never crashes the client
        return _fail([{"error": _error_text(e)}])


@mcp.tool(
    name="show",
    title="Show Catalog Entry",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def catalog_show(
    tumbler: Annotated[str, Field(description="Document or owner tumbler (e.g. \"1.2.5\" or \"1.2\"), or a document's source URI.")] = "",
    title: Annotated[str, Field(description="Exact or best-matching document title, or the document's source URI (e.g. \"x-devonthink-item://<uuid>\"). Ignored when tumbler is set.")] = "",
) -> dict:
    """Show one catalog entry's full metadata and its links to/from other entries.

    Use `links` instead when you only need the link graph, not the
    entry's own metadata. Returns all metadata plus `links_from` and
    `links_to` arrays in one call, or `{"kind": "owner", ...}` when
    `tumbler` names an owner prefix rather than a document. A sensitive
    document returns its tumbler and `withheld` in place of its title
    and path; its links keep tumblers and types only.
    """
    cat, err = _require_catalog()
    if err:
        return _fail({"error": err})
    try:
        from nexus.catalog.tumbler import Tumbler  # noqa: PLC0415 — deliberate function-local import

        from nexus.catalog import entry_for_source_uri, looks_like_source_uri  # noqa: PLC0415 — function-local import avoids catalog import at module load

        entry = None
        if tumbler and looks_like_source_uri(tumbler):
            # A source URI in the first parameter is the common call shape.
            title, tumbler = tumbler, ""
        if tumbler:
            t = _parse_user_tumbler(tumbler, "tumbler")
            # nexus-v3w9n: catalog-034 grammar makes tumbler depth
            # unambiguous — an owner prefix is EXACTLY 2 segments, a
            # document tumbler is >= 3. cat.resolve() never consults
            # owners, so a depth-2 argument would otherwise render an
            # undifferentiated "Not found" for a perfectly valid owner
            # prefix.
            if t.depth == 2:
                owner = cat.get_owner_by_prefix(str(t))
                if owner is None:
                    return _fail({"error": f"Not found: {tumbler}"})
                # nexus-v3w9n fix round 1 (substantive-critic Significant
                # finding): explicit discriminator rather than relying on
                # callers to infer "owner vs document" from key-shape.
                # Document JSON is unchanged.
                d = {"kind": "owner", **owner}
                d["document_count"] = len(cat.by_owner(t))
                return d
            entry = cat.resolve(t)
        elif title:
            entry = entry_for_source_uri(cat, title)
            if entry is None and not looks_like_source_uri(title):
                results = cat.find(title)
                entry = results[0] if results else None

        if entry is None:
            return _fail({"error": f"Not found: {tumbler or title}"})

        # RDR-243 Phase 3 (nexus-rfvyy.1): a sensitive entry is its stub (kept columns, `withheld`); its links keep
        # their tumblers, types and spans and lose `meta`, which may say what the document is about.
        presented = _present_entries(cat, [entry])
        d = presented.rows[0]
        # links_from/links_to return list[CatalogLink] (SQLite) or list[dict] (service mode).
        links_from = [l if isinstance(l, dict) else l.to_dict() for l in cat.links_from(entry.tumbler)]
        links_to = [l if isinstance(l, dict) else l.to_dict() for l in cat.links_to(entry.tumbler)]
        # One rule for every edge this server returns: an edge touching a withheld document, the shown one or a
        # neighbour, loses its `meta` (nexus-rfvyy.8 fix r1).
        ends = {str(l.get("to")) for l in links_from} | {str(l.get("from")) for l in links_to}
        hidden = hidden_endpoints(cat, presented.hidden, ends)
        d["links_from"] = withheld_edges(links_from, hidden)
        d["links_to"] = withheld_edges(links_to, hidden)
        d.update(presented.keys())
        return d
    except Exception as e:  # noqa: BLE001 — MCP tool handler: catch-and-return-error-dict so the tool call never crashes the client
        return _fail({"error": _error_text(e)})


@mcp.tool(
    name="list",
    title="List Catalog Entries",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def catalog_list(
    owner: Annotated[str, Field(description="Owner tumbler filter; \"\" lists across every owner.")] = "",
    content_type: Annotated[str, Field(description="Exact content_type filter; \"\" for every type.")] = "",
    limit: Annotated[int, Field(description="Page size.")] = 50,
    offset: Annotated[int, Field(description="Entries to skip, for pagination.")] = 0,
) -> list[dict]:
    """List catalog entries, optionally filtered by owner or content_type.

    Use `search` (this server) instead when you need a free-text or
    author/corpus/file_path filter. Returns a paged list of catalog
    entries (a sensitive document's row carries `withheld` in place of
    its title and path, counted in a `_withheld` entry); a truncated
    page appends a `_pagination` entry with `next_offset`.
    """
    cat, err = _require_catalog()
    if err:
        return _fail([{"error": err}])
    try:
        from nexus.catalog.tumbler import Tumbler  # noqa: PLC0415 — deliberate function-local import

        if owner:
            entries = cat.by_owner(_parse_user_tumbler(owner, "owner"))
            if content_type:
                entries = [e for e in entries if e.content_type == content_type]
            entries = entries[offset:offset + limit + 1]
        else:
            # Route through catalog API — no direct ._db access (service-mode compatible).
            # nexus-blk2 Part 1: content_type filter must be server-side so pagination is correct.
            if content_type:
                candidates = cat.by_content_type(content_type)
                entries = candidates[offset:offset + limit + 1]
            else:
                # HttpCatalogClient.all_documents() supports offset; SQLite Catalog does not.
                # Detect by signature to stay backward-compatible.
                import inspect as _inspect  # noqa: PLC0415 — branch-local import, only needed when no owner filter is set
                sig = _inspect.signature(cat.all_documents)
                if "offset" in sig.parameters:
                    entries = cat.all_documents(limit=limit + 1, offset=offset)
                else:
                    # SQLite: fetch limit+offset+1, slice in Python
                    all_docs = cat.all_documents(limit + offset + 1)
                    entries = all_docs[offset:offset + limit + 1]
        has_more = len(entries) > limit
        presented = _present_entries(cat, entries[:limit])
        result = presented.rows + presented.trailer()
        if has_more:
            result.append({"_pagination": {"next_offset": offset + limit, "limit": limit}})
        return result
    except Exception as e:  # noqa: BLE001 — MCP tool handler: catch-and-return-error-dict so the tool call never crashes the client
        return _fail([{"error": _error_text(e)}])


# HISTORY (RDR-096 P3.1): source_uri is the persistent URI identity. Omit
# to auto-derive file://<abspath> from file_path; pass an explicit URI
# (a custom scheme, https://, nx-scratch://) to store verbatim. Malformed
# URIs raise at register-time.
#
# HISTORY (nexus-0ne1m critique, 9727a80cc Critical): record_https_etag
# below adds one bounded, best-effort outbound HEAD for an https:// source_uri
# -- see its own docstring (nexus.aspect_readers) for the full contract. The
# tool's own docstring states the side effect in caller-facing terms; this
# comment carries the incident/bead history instead, per the description
# shape rule (nexus-cnzei.5) that keeps bead ids/dates out of wire text.
@mcp.tool(
    name="register",
    title="Register Document in Catalog",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},  # an https:// source_uri gets one HEAD request
    structured_output=False,
)
def catalog_register(
    title: Annotated[str, Field(description="Document title.")],
    owner: Annotated[str, Field(description="Owner tumbler this document is registered under.")],
    content_type: Annotated[str, Field(description="Content type (e.g. \"paper\", \"code\", \"rdr\", \"knowledge\").")] = "paper",
    author: Annotated[str, Field(description="Author name.")] = "",
    year: Annotated[int, Field(description="Publication year; 0 = unknown.")] = 0,
    file_path: Annotated[str, Field(
        description="On-disk path (absolute or repo-relative). A known repo root relativizes an absolute path automatically.",
    )] = "",
    source_uri: Annotated[str, Field(
        description="Explicit persistent URI identity. Omit to auto-derive file://<abspath> from file_path.",
    )] = "",
    corpus: Annotated[str, Field(description="Corpus label for grouping and routing.")] = "",
    physical_collection: Annotated[str, Field(
        description="Backing T3 collection name; may be empty for a ghost (catalog-only) entry.",
    )] = "",
    meta: Annotated[str, Field(description="Optional extra metadata as a JSON object string.")] = "",
) -> dict:
    """Register a new document in the catalog, assigning it a tumbler.

    Use `update` instead once a document is already registered and only
    its metadata needs to change. Returns `{"tumbler": ..., "title": ...}`,
    or fails with an error naming why registration was refused (e.g. an
    ephemeral worktree/tempdir path with no owning repo_root).

    For an `https://` source_uri, this also makes ONE real outbound HEAD
    request afterward to capture the resource's ETag for later staleness
    checks: a few seconds at most, one attempt, best-effort (a slow,
    failed, or ETag-less response never fails this call and records
    nothing). Every other scheme makes no network call at all. Set
    NX_REFERENCE_ETAG_CAPTURE=0 in the server's environment to disable
    this HEAD entirely.
    """
    cat, err = _require_catalog()
    if err:
        return _fail({"error": err})
    writer = _get_catalog_writer()
    try:
        # RDR-231: a caller's note URI is refused below the note-URI engine floor, before any catalog read or the register.
        from nexus.db.serving_engine_version import require_note_uri_engine_for  # noqa: PLC0415 — deferred import; rare/branch-local path

        require_note_uri_engine_for(source_uri)
        import json as _json  # noqa: PLC0415 — deliberate function-local import
        from pathlib import Path as _Path  # noqa: PLC0415 — deliberate function-local import

        from nexus.catalog.types import make_relative  # noqa: PLC0415 — function-local import avoids catalog import at module load
        from nexus.catalog.tumbler import Tumbler  # noqa: PLC0415 — function-local import avoids catalog import at module load

        # Relativize absolute file_path if it falls under a known repo
        # (RDR-060). RDR-137 Phase 3.2 (nexus-tts0d.7): use the catalog-
        # backed list_repos_dual reader. Catalog owners contribute
        # canonical repo_root; registry fills in pre-catalog installs.
        fp = file_path
        if fp and _Path(fp).is_absolute():
            from nexus.catalog.types import _default_registry_path  # noqa: PLC0415 — branch-local import, only needed for absolute file_path relativization
            from nexus.repos import list_repos_dual  # noqa: PLC0415 — branch-local import, only needed for absolute file_path relativization

            reg_path = _default_registry_path()
            # RDR-137 followup IMP-19 (nexus-43qgm.19): prefer the
            # LONGEST matching prefix so a nested-repo scenario
            # (parent + child both registered) anchors the path under
            # the child, not the parent. Pre-fix iteration picked the
            # first sorted match (typically parent), producing a
            # longer-than-needed relative path.
            candidates = [
                rp for rp in list_repos_dual(cat=cat, registry_path=reg_path)
                if make_relative(fp, _Path(rp)) != fp
            ]
            if candidates:
                best = max(candidates, key=len)
                fp = make_relative(fp, _Path(best))

        # nexus-u8n4r: this is a single-doc, user-explicit registration
        # (unlike the bulk index hooks), so a clear refusal beats a
        # silent skip — the caller named this path deliberately. Same
        # owner-root exception as the bulk hooks: a throwaway owner
        # explicitly rooted in a worktree/tempdir stays registrable.
        # Review fix C1 (code-review-expert): test the ABSOLUTE
        # registered identity, never the post-relativization ``fp`` —
        # see ``reconstruct_absolute_registered_path``'s docstring for
        # why the naive ``fp or file_path`` was silently inert for a
        # worktree nested inside an already-registered repo.
        from nexus.repo_identity import (  # noqa: PLC0415 — deliberate function-local import
            owner_repo_root_best_effort,
            reconstruct_absolute_registered_path,
            should_skip_ephemeral_registration,
        )

        _owner_repo_root = owner_repo_root_best_effort(cat, owner)
        _registered_path = reconstruct_absolute_registered_path(
            file_path, fp, _owner_repo_root,
        )
        if should_skip_ephemeral_registration(_registered_path, _owner_repo_root):
            return _fail({
                "error": (
                    f"refusing to register {_registered_path!r}: it sits under "
                    f"an agent worktree or system temp dir and "
                    f"owner {owner!r}'s repo_root is not itself rooted there — "
                    f"the ephemeral checkout will vanish and leave a permanent "
                    f"orphan. If this is a deliberate throwaway owner rooted "
                    f"in a worktree/tempdir, register the owner with that "
                    f"repo_root first so the exception applies."
                )
            })

        # RDR-229 P3.1 (nexus-p2m1x.17): ``physical_collection`` is a name the caller typed. The engine refuses a document
        # under a collection with no registry row (typed 422 ``unregistered_collection``) and this tool does not register
        # the collection first: a mistyped name must be refused, not minted as a new collection. The error below carries
        # the engine's message, which names the collection.
        tumbler = writer.register(
            _parse_user_tumbler(owner, "owner"), title,
            content_type=content_type, file_path=fp,
            corpus=corpus, author=author, year=year,
            physical_collection=physical_collection,
            meta=_json.loads(meta) if meta else None,
            source_uri=source_uri,
        )
        # nexus-0ne1m: best-effort ETag capture for an https:// reference —
        # no-op for every other scheme, never raises, never fails this call.
        from nexus.aspect_readers import record_https_etag  # noqa: PLC0415 — deferred local import — avoids import-time cost / circular deps

        record_https_etag(writer, tumbler, source_uri)
        return {"tumbler": str(tumbler), "title": title}
    except Exception as e:  # noqa: BLE001 — MCP tool handler: catch-and-return-error-dict so the tool call never crashes the client
        return _fail({"error": _error_text(e)})
    finally:
        writer.close()


@mcp.tool(
    name="update",
    title="Update Catalog Entry",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def catalog_update(
    tumbler: Annotated[str, Field(description="Document tumbler to update.")],
    title: Annotated[str, Field(description="New title; omit (\"\") to leave unchanged.")] = "",
    author: Annotated[str, Field(description="New author; omit (\"\") to leave unchanged.")] = "",
    year: Annotated[int, Field(description="New publication year; 0 leaves it unchanged.")] = 0,
    corpus: Annotated[str, Field(description="New corpus label; omit (\"\") to leave unchanged.")] = "",
    physical_collection: Annotated[str, Field(description="New backing T3 collection name; omit (\"\") to leave unchanged.")] = "",
    meta: Annotated[str, Field(description="New extra metadata as a JSON object string; omit (\"\") to leave unchanged.")] = "",
    alias_of: Annotated[str, Field(description="Canonical tumbler this entry is a duplicate of; the catalog follows the alias chain on resolve. Omit (\"\") to leave unchanged.")] = "",
) -> dict:
    """Update one or more fields on an already-registered catalog entry.

    Use `register` instead for a document that has no tumbler yet. Only
    fields passed as non-empty/non-zero are changed. Returns
    `{"tumbler": ..., "updated": [<field names>]}`, or an error if no
    field was given to update.

    ``alias_of`` points a duplicate entry at its canonical one, which the
    catalog follows on resolve. Use it when the same document is registered
    twice (a re-fetched source, a moved file) and you want neither a
    duplicate in search results nor a delete that drops the links.
    """
    cat, err = _require_catalog()
    if err:
        return _fail({"error": err})
    writer = _get_catalog_writer()
    try:
        import json as _json  # noqa: PLC0415 — deliberate function-local import

        from nexus.catalog.tumbler import Tumbler  # noqa: PLC0415 — function-local import avoids catalog import at module load

        fields: dict = {}
        if title:
            fields["title"] = title
        if author:
            fields["author"] = author
        if year:
            fields["year"] = year
        if corpus:
            fields["corpus"] = corpus
        if physical_collection:
            fields["physical_collection"] = physical_collection
        if meta:
            fields["meta"] = _json.loads(meta)
        if alias_of:
            fields["alias_of"] = str(_parse_user_tumbler(alias_of, "alias_of"))
        if not fields:
            return _fail({"error": "No fields to update"})
        writer.update(_parse_user_tumbler(tumbler, "tumbler"), **fields)
        return {"tumbler": tumbler, "updated": list(fields.keys())}
    except Exception as e:  # noqa: BLE001 — MCP tool handler: catch-and-return-error-dict so the tool call never crashes the client
        return _fail({"error": _error_text(e)})
    finally:
        writer.close()


@mcp.tool(
    name="link",
    title="Create Catalog Link",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def catalog_link(
    from_tumbler: Annotated[str, Field(description="Source document's tumbler or exact title.")],
    to_tumbler: Annotated[str, Field(description="Target document's tumbler or exact title.")],
    link_type: Annotated[str, Field(
        description=(
            "Link type: a built-in (cites, implements, supersedes, relates, quotes, comments) or a custom string. "
            "implements-heuristic is older: nothing writes it now (the code-RDR pass has been off since engine 0.1.57), "
            "edges from before that carry it, and the default graph walk leaves it out."
        ),
    )],
    created_by: Annotated[str, Field(description="Who or what created this link.")] = "user",
    from_span: Annotated[str, Field(description="Optional span identifier anchoring the link to a location within the source: 'line-line', 'chunk:char-char', 'chash:<hex>', 'chash:<hex>:<start>-<end>', or 'dchash:<hash>:<start>-<end>'.")] = "",
    to_span: Annotated[str, Field(description="Optional span identifier anchoring the link to a location within the target: 'line-line', 'chunk:char-char', 'chash:<hex>', 'chash:<hex>:<start>-<end>', or 'dchash:<hash>:<start>-<end>'.")] = "",
) -> dict:
    """Create a relationship between two catalog documents.

    Use `links` afterward to read the graph back. Returns
    `{"from", "to", "type", "created": bool}` — `created=False` means the
    link already existed and was merged (co-discovery tracking), not an
    error.

    Constraints:
    - Both endpoints must already exist in the catalog, or the call errors.
    """
    cat, err = _require_catalog()
    if err:
        return _fail({"error": err})
    writer = _get_catalog_writer()
    try:
        ft, err = _resolve_tumbler_mcp(cat, from_tumbler)
        if err:
            return _fail({"error": err})
        tt, err = _resolve_tumbler_mcp(cat, to_tumbler)
        if err:
            return _fail({"error": err})
        created = writer.link(ft, tt, link_type, created_by, from_span=from_span, to_span=to_span)
        # RDR-061 E2: log relevance correlation for the most recent search.
        # Filter chunks by collection match to the link target — a coarse
        # but cheap signal that the search likely led to this link.
        try:
            t1, _ = _get_t1()
            session_id = t1.session_id if hasattr(t1, "session_id") else ""
            traces = _get_recent_search_traces(session_id) if session_id else []
            if traces:
                target_entry = cat.resolve(tt)
                target_col = target_entry.physical_collection if target_entry else ""
                if target_col:
                    latest = traces[-1]
                    rows = [
                        (latest["query"], chunk_id, chunk_col, "linked", session_id)
                        for chunk_id, chunk_col in latest["chunks"]
                        if chunk_col == target_col
                    ]
                    if rows:
                        with _t2_ctx() as db:
                            db.log_relevance_batch(rows)
        except Exception:  # noqa: BLE001 — best-effort relevance telemetry must not crash the link op; surfaced via log.debug
            import structlog  # noqa: PLC0415 — branch-local import, only needed on the telemetry-failure path
            structlog.get_logger().debug("relevance_log_link_failed", exc_info=True)
        return {"from": str(ft), "to": str(tt), "type": link_type, "created": created}
    except Exception as e:  # noqa: BLE001 — MCP tool handler: catch-and-return-error-dict so the tool call never crashes the client
        return _fail({"error": _error_text(e)})
    finally:
        writer.close()


@mcp.tool(
    name="links",
    title="Get Document Links",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def catalog_links(
    tumbler: Annotated[str, Field(description="Document tumbler or exact title to start from.")],
    direction: Annotated[str, Field(description="Traversal direction: \"out\", \"in\", or \"both\".")] = "both",
    link_type: Annotated[str, Field(description=(
        "Restrict to this link type. \"\" follows the engine's default set (cites, implements, relates, contains, "
        "supersedes, describes, quotes, comments, formalizes, same-as), not implements-heuristic or a custom type: "
        "name one of those here, one type per call."
    ))] = "",
    depth: Annotated[int, Field(description="BFS depth; 1 (default) returns direct neighbors only.")] = 1,
) -> dict:
    """Walk the catalog link graph from one entry, live documents only.

    Use `link_query` instead for an admin/audit view that also includes
    links to deleted (orphaned) documents. Returns
    `{"nodes": [entry dicts], "edges": [link dicts]}`. A sensitive node
    carries `withheld` in place of its title and path; its edges stay.
    """
    cat, err = _require_catalog()
    if err:
        return _fail({"error": err})
    try:
        t, err = _resolve_tumbler_mcp(cat, tumbler)
        if err:
            return _fail({"error": err})
        # nexus-qtj24: normalize to the plural ``link_types`` both backends
        # accept. HttpCatalogClient.graph is keyword-only and has NO singular
        # ``link_type`` param, so the old ``link_type=`` kwarg raised TypeError
        # in service mode (swallowed into {"error": ...}).
        link_types = [link_type] if link_type else None
        result = cat.graph(t, depth=depth, direction=direction, link_types=link_types)
        # nexus-u26b4: nodes/edges are CatalogEntry/CatalogLink objects on both
        # the SQLite path and the service /traverse path (HttpCatalogClient.graph
        # now converts wire dicts to typed objects — the isinstance(n, dict)
        # guard nexus-qtj24 added here is no longer reachable and has been
        # dropped; mirrors catalog_link_query's unconditional .to_dict()).
        # RDR-243 Phase 3 (nexus-rfvyy.1): a sensitive node is its stub; the edges keep both tumblers, the type
        # and the spans, and an edge that touches a withheld node loses its `meta`.
        presented = _present_entries(cat, list(result["nodes"]))
        edge_dicts = [e.to_dict() for e in result["edges"]]
        ends = {str(e.get("from")) for e in edge_dicts} | {str(e.get("to")) for e in edge_dicts}
        return {
            "nodes": presented.rows,
            "edges": withheld_edges(edge_dicts, hidden_endpoints(cat, presented.hidden, ends)),
            **presented.keys(),
        }
    except Exception as e:  # noqa: BLE001 — MCP tool handler: catch-and-return-error-dict so the tool call never crashes the client
        return _fail({"error": _error_text(e)})


@mcp.tool(
    name="link_query",
    title="Query Link Table",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def catalog_link_query(
    from_tumbler: Annotated[str, Field(description="Filter to links from this tumbler; \"\" for any source.")] = "",
    to_tumbler: Annotated[str, Field(description="Filter to links to this tumbler; \"\" for any target.")] = "",
    link_type: Annotated[str, Field(description="Filter to this link type; \"\" for any type.")] = "",
    created_by: Annotated[str, Field(description="Filter to links created by this identity; \"\" for any creator.")] = "",
    direction: Annotated[str, Field(description="Traversal direction when tumbler is set: \"out\", \"in\", or \"both\".")] = "both",
    tumbler: Annotated[str, Field(description="Filter to links touching this tumbler, in either direction (per `direction`).")] = "",
    created_at_before: Annotated[str, Field(description="ISO timestamp; only links created before this time.")] = "",
    limit: Annotated[int, Field(description="Page size.")] = 50,
    offset: Annotated[int, Field(description="Entries to skip, for pagination.")] = 0,
) -> list[dict]:
    """Query the raw link table by any combination of filters, for admin or audit use.

    Use `links` instead for graph traversal — this tool returns ALL
    matching links, including orphans pointing at deleted documents,
    which `links` deliberately excludes. Returns a paged list of link
    records; a truncated page appends a `_pagination` entry with
    `next_offset`.
    """
    cat, err = _require_catalog()
    if err:
        return _fail([{"error": err}])
    try:
        links = cat.link_query(
            from_t=from_tumbler, to_t=to_tumbler, link_type=link_type,
            created_by=created_by, direction=direction, tumbler=tumbler,
            created_at_before=created_at_before,
            limit=limit + 1, offset=offset,
        )
        has_more = len(links) > limit
        links = links[:limit]
        # link_query returns list[CatalogLink] (SQLite) or list[dict] (service mode).
        result = [l if isinstance(l, dict) else l.to_dict() for l in links]
        # An edge touching a withheld document loses its `meta`, as in `show` and `links` (nexus-rfvyy.8 fix r1).
        ends = {str(l.get("from")) for l in result} | {str(l.get("to")) for l in result}
        result = withheld_edges(result, hidden_endpoints(cat, (), ends))
        if has_more:
            result.append({"_pagination": {"next_offset": offset + limit, "limit": limit}})
        return result
    except Exception as e:  # noqa: BLE001 — MCP tool handler: catch-and-return-error-dict so the tool call never crashes the client
        return _fail([{"error": _error_text(e)}])


@mcp.tool(
    name="resolve",
    title="Resolve Identifier to Entry",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def catalog_resolve(
    tumbler: Annotated[str, Field(description="Document tumbler, dotted form (e.g. \"1.2.3\"), or a document's source URI.")] = "",
    owner: Annotated[str, Field(description="Owner tumbler or registered owner name, dotted form (e.g. \"1.2\").")] = "",
    corpus: Annotated[str, Field(description=(
        "A collection content type (code, docs, rdr, knowledge): its live collections. "
        "Or a free-form document corpus label, matched exactly. Both are returned together. "
        "A value that is neither is an error."
    ))] = "",
) -> list[str]:
    """Resolve a tumbler, owner, or corpus to its physical T3 collection name(s).

    `corpus` is a collection content type (`code`, `docs`, `rdr`, `knowledge`),
    which returns the live collections of that type, and/or a free-form
    document corpus label, matched exactly against each document's `corpus`
    metadata. A value that is neither a content type nor a label any document
    carries is an error that lists the valid content types; a content type with
    no live collections returns `[]`.

    Use `search`/`query` (nexus server) with the returned collection names
    to search their content. Returns a sorted list of distinct physical
    collection names; entries with no physical_collection are skipped.
    """
    cat, err = _require_catalog()
    if err:
        return _fail([f"Error: {err}"])
    try:
        # nexus-blk2 Part 2: dotted-tumbler form is required (e.g. "1.2.3"
        # for a document, "1.2" for an owner); the shared function turns a
        # dashed physical-collection prefix into an actionable diagnostic.
        from nexus.catalog.lookup.resolve_collections import resolve_collections  # noqa: PLC0415 — function-local import avoids catalog import at module load

        return resolve_collections(cat, tumbler=tumbler, owner=owner, corpus=corpus)
    except Exception as e:  # noqa: BLE001 — MCP tool handler: catch-and-return-error so the tool call never crashes the client
        return _fail([f"Error: {_error_text(e)}"])


@mcp.tool(
    name="stats",
    title="Catalog Statistics",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def catalog_stats() -> dict:
    """Get catalog-wide health counts: owners, documents, links, collections, chunks.

    Returns `{owners, documents, links, collections, chunks, by_link_type}`.
    """
    cat, err = _require_catalog()
    if err:
        return _fail({"error": err})
    try:
        # Both Catalog (SQLite) and HttpCatalogClient implement .stats() —
        # nexus-qnp5s migrated the SQLite backend to expose stats() on the
        # public API so both backends are uniform. The old _db fallback branch
        # has been removed (it was unreachable once Catalog.stats() was added).
        s = cat.stats()
        # Normalise field names: Java returns doc_count/link_count/owner_count/collection_count.
        # SQLite Catalog returns the same keys (added for parity in nexus-qnp5s).
        return {
            "owners":       s.get("owner_count",      s.get("owners",    0)),
            "documents":    s.get("doc_count",        s.get("documents", 0)),
            "links":        s.get("link_count",       s.get("links",     0)),
            "collections":  s.get("collection_count", s.get("collections", 0)),
            "chunks":       s.get("chunk_count",      s.get("chunks",    0)),  # nexus-aeceu
            "by_link_type": s.get("links_by_type",    s.get("by_link_type", {})),
        }
    except Exception as e:  # noqa: BLE001 — MCP tool handler: catch-and-return-error-dict so the tool call never crashes the client
        return _fail({"error": _error_text(e)})


# ── Demoted tools (plain functions, no @mcp.tool()) ──────────────────────────


def catalog_unlink(
    from_tumbler: str,
    to_tumbler: str,
    link_type: str = "",
) -> dict:
    """Remove a specific link between two documents. Accepts tumblers or titles.

    link_type is required: an empty one is refused with an error (there is no remove-all-types mode).
    Returns {removed: count}.
    """
    cat, err = _require_catalog()
    if err:
        return _fail({"error": err})
    writer = _get_catalog_writer()
    try:
        ft, err = _resolve_tumbler_mcp(cat, from_tumbler)
        if err:
            return _fail({"error": err})
        tt, err = _resolve_tumbler_mcp(cat, to_tumbler)
        if err:
            return _fail({"error": err})
        removed = writer.unlink(ft, tt, link_type)
        return {"removed": removed, "from": str(ft), "to": str(tt)}
    except Exception as e:  # noqa: BLE001 — demoted tool handler: catch-and-return-error-dict so the call never crashes the caller
        return _fail({"error": _error_text(e)})
    finally:
        writer.close()


def catalog_link_audit() -> dict:
    """Audit the link graph for health issues.

    Returns: total, by_type, by_creator, orphaned (+ count), duplicates (+ count),
    stale_dchash (+ stale_dchash_count): one row per ``dchash:`` span that no longer
    resolves, each with from_tumbler, to_tumbler, link_type, side ("from" or "to"),
    span and status. The status is one of ``malformed``, ``missing`` (the document is
    gone), ``unreadable`` (no source file, or it cannot be read or is not UTF-8),
    ``changed`` (the source text differs from the one the span was minted on) or
    ``out_of_range`` (the span reaches past the end of the text). Both keys are present
    in every successful result. Positional and ``chash:`` spans are not checked.

    The stale_dchash report reads each document's source file, so it describes the
    machine the tool runs on; an engine error fails the call: the result is an ``error`` object, with no stale_dchash keys.
    """
    cat, err = _require_catalog()
    if err:
        return _fail({"error": err})
    try:
        t3 = _get_t3()
        # nexus-at2ff: pass the HANDLE, not ``._client``. HttpVectorClient has
        # no such attribute, so this tool returned
        # "'HttpVectorClient' object has no attribute '_client'" in production
        # (swallowed into the error dict by the except below). link_audit's
        # contract now documents the handle explicitly.
        return cat.link_audit(t3=t3)
    except Exception as e:  # noqa: BLE001 — demoted tool handler: catch-and-return-error-dict so the call never crashes the caller
        return _fail({"error": _error_text(e)})


def catalog_link_bulk(
    from_tumbler: str = "",
    to_tumbler: str = "",
    link_type: str = "",
    created_by: str = "",
    created_at_before: str = "",
    dry_run: bool = False,
    confirm_destructive: bool = False,
) -> dict:
    """Bulk delete links by filter. DESTRUCTIVE — use dry_run=True first.

    dry_run=True returns count without deleting.
    If deletion would remove more than 10 links, confirm_destructive=True is required.
    created_at_before: ISO timestamp string, e.g. "2026-01-01T00:00:00"
    """
    cat, err = _require_catalog()
    if err:
        return _fail({"error": err})
    writer = _get_catalog_writer()
    try:
        # Always preview first
        preview = writer.bulk_unlink(
            from_t=from_tumbler, to_t=to_tumbler, link_type=link_type,
            created_by=created_by, created_at_before=created_at_before,
            dry_run=True,
        )
        if dry_run:
            return {"would_remove": preview, "dry_run": True}
        if preview > _BULK_DELETE_CONFIRM_THRESHOLD and not confirm_destructive:
            return _fail({
                "error": f"Would remove {preview} links — set confirm_destructive=True to proceed",
                "would_remove": preview,
            })
        count = writer.bulk_unlink(
            from_t=from_tumbler, to_t=to_tumbler, link_type=link_type,
            created_by=created_by, created_at_before=created_at_before,
        )
        return {"removed": count}
    except Exception as e:  # noqa: BLE001 — demoted tool handler: catch-and-return-error-dict so the call never crashes the caller
        return _fail({"error": _error_text(e)})
    finally:
        writer.close()


from nexus.mcp.codex_profile import apply_if_codex as _apply_codex_profile  # noqa: E402 — after every tool is registered

_apply_codex_profile(mcp)  # NX_MCP_HOST=codex: spec sizes Codex's agent-plugin budget allows


# ── Entry point ───────────────────────────────────────────────────────────────


def main():
    # nexus-jg99b: on Windows, take the stdio protocol off fd 0 before anything
    # can load a DLL that inspects stdin (OpenBLAS hangs under the loader lock
    # while the transport's read is pending). A no-op elsewhere; never raises.
    from nexus.mcp._win_stdin import isolate_stdin  # noqa: PLC0415 — entry-point only

    _stdin_isolation = isolate_stdin()

    # nexus-4xgfy (critique 38b7db3d C1): the dominant post-upgrade path is
    # a Claude session spawning THIS process with no bare `nx` invocation in
    # between — the finish trigger must fire here too. It is not report-only:
    # the finish pass stops stale worker processes it can respawn (the aspect
    # worker, MinerU), names the rest for a person, and can repair PG grants.
    # It never installs or restarts the engine or the storage service from here
    # (engine_report_only, P0 nexus-f3yqd): a Claude session starting must not
    # bounce the engine under the person's feet. It consumes the version stamp,
    # so a stale engine then waits for `nx upgrade`; `nx doctor` names it.
    try:
        from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred import
        from nexus.upgrade_finish import check_version_transition  # noqa: PLC0415 — deferred import

        _summary = check_version_transition(nexus_config_dir(), engine_report_only=True)
        if _summary:
            import structlog as _sl  # noqa: PLC0415 — deferred import

            _sl.get_logger(__name__).info("upgrade_finish", summary=_summary)
    except Exception:  # noqa: BLE001 — the trigger must never break server startup
        pass

    """Run the catalog MCP server on stdio transport.

    Lifecycle logging: emits ``mcp_server_starting``,
    ``mcp_server_stopping``, and ``mcp_server_crashed`` events to
    ``<config>/logs/mcp.log`` (shared file with the core server; the
    ``server`` field discriminates).
    """
    import os  # noqa: PLC0415 — deferred to entry-point invocation, keeps module import cheap

    import structlog  # noqa: PLC0415 — deferred to entry-point invocation, keeps module import cheap

    from nexus.logging_setup import configure_logging  # noqa: PLC0415 — deferred to entry-point invocation, keeps module import cheap
    from nexus.mcp_infra import check_version_compatibility  # noqa: PLC0415 — deferred to entry-point invocation, keeps module import cheap

    configure_logging("mcp")
    log = structlog.get_logger("nexus.mcp.catalog")
    if _stdin_isolation.step != "not-windows":
        (log.info if _stdin_isolation.isolated else log.warning)(
            "mcp_stdin_isolation",
            server="nx-mcp-catalog",
            isolated=_stdin_isolation.isolated,
            step=_stdin_isolation.step,
            error=_stdin_isolation.error,
        )

    # This server is patched only TRANSITIVELY: nexus/mcp/__init__.py imports
    # nexus.mcp.core, and importing core is what applies the SDK patches.
    # Report the result here too, so the catalog server's own log states
    # whether it got them instead of leaving it to be inferred from that
    # import chain (nexus-dgvsz).
    from nexus.mcp.core import _SDK_PATCH_RESULTS  # noqa: PLC0415 — deferred; importing core is what applies the patches

    from nexus.mcp._sdk_patches import report_sdk_patches  # noqa: PLC0415 — deferred, entry-point only

    report_sdk_patches(
        log,
        _patch_statuses(_SDK_PATCH_RESULTS),
        server="nx-mcp-catalog",
        pid=os.getpid(),
    )

    log.info(
        "mcp_server_starting",
        server="nx-mcp-catalog",
        transport="stdio",
        pid=os.getpid(),
        ppid=os.getppid(),
    )
    # NO first-run daemon install here — retired with the T2 daemon
    # (nexus-i711w Stage 2 sub-stage B); see nexus/mcp/core.py.
    # nexus-gynt2: stranded-install detector — deliberately wired on BOTH
    # MCP servers, in contrast to the embedder advisory's single-channel-
    # on-core decision (RDR-144 P5b below): that one is cosmetic and
    # doubling it is noise; this one is the data-loss-shaped correctness
    # class (unmigrated pre-PG data on a post-deletion release), where a
    # hand-configured catalog-only client must still hear it. Same
    # nexus-4xgfy reasoning as the check_version_transition duplication at
    # the top of this function. Disarmed no-op until the N+1 cut.
    from nexus.mcp._first_run import apply_stranded_notice  # noqa: PLC0415 — deferred to entry-point invocation, keeps module import cheap

    apply_stranded_notice(mcp)
    # nexus-g6vb4 (GH #1414): staleness self-detection — Claude Code users
    # connect to BOTH servers, and this process has its own deferred imports
    # subject to the identical mixed-module-graph failure after an in-place
    # `uv tool upgrade`. Same decorate+warn hook as core.main(); best-effort,
    # never blocks boot.
    # nexus-utpuw.12 / design point 6: one readlink at spawn. A shim-launched
    # process is silent by construction (the shim execs the generation the
    # pointer names); this fires only when something BYPASSED the shim and
    # bound to a generation that is no longer current. Informational —
    # the tree it is running is intact and converges at the next spawn.
    from nexus.upgrade_finish import spawn_tripwire  # noqa: PLC0415 — deferred to entry-point invocation, keeps module import cheap

    spawn_tripwire()
    from nexus.mcp._stale_host import install_stale_host_hook  # noqa: PLC0415 — deferred to entry-point invocation, keeps module import cheap

    install_stale_host_hook(mcp)
    # RDR-144 P5b: the embedder advisory notice is deliberately NOT applied
    # here. It rides core.main()'s server instructions. The .mcpb bundle
    # routes Desktop/Cowork users to nexus.mcp.core only (mcpb/manifest.json),
    # so the target population always gets it via core. Wiring it here too
    # would double the notice for Claude Code users (who connect to BOTH the
    # core and catalog servers). Single channel, on core.
    try:
        check_version_compatibility()
        mcp.run(transport="stdio")
    except (KeyboardInterrupt, SystemExit):
        log.info(
            "mcp_server_stopping", server="nx-mcp-catalog", reason="signal",
        )
        raise
    except BaseException as exc:
        log.exception(
            "mcp_server_crashed",
            server="nx-mcp-catalog",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
    else:
        log.info("mcp_server_stopping", server="nx-mcp-catalog", reason="exit")


if __name__ == "__main__":
    main()
