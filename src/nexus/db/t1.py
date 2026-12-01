# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
from __future__ import annotations

import enum
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar
from uuid import uuid4

import structlog

_log = structlog.get_logger(__name__)

from datetime import UTC, datetime

from nexus import _locking
from nexus._winsec import make_user_dir, open_private
from nexus.daemon.replace_guard import replace_with_retry
from nexus.db.t2 import T2Database


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()
from nexus.session import (
    resolve_active_session_id,
)

_T = TypeVar("_T")

_COLLECTION = "scratch"


# Common English stopwords, shared with MemoryStore._STOPWORDS for
# consistency across the two overlap-detection helpers.
_PROMOTE_STOPWORDS = frozenset(
    {
        "the", "a", "an", "in", "of", "for", "to", "and", "or", "is", "are", "was",
        "it", "that", "this", "with", "on", "at", "by", "from", "as", "be", "not",
    }
)

# Jaccard threshold for promote() overlap confirmation. Matches the
# default used by MemoryStore.find_overlapping_memories (RDR-061 E6) but
# is slightly more permissive (0.5 vs 0.7) because the promote path
# flags advisorily — the row is still written — while consolidation
# uses the higher bar for destructive merges.
_PROMOTE_OVERLAP_JACCARD = 0.5


def _promote_content_words(text: str) -> set[str]:
    """Return the set of non-stopword content tokens (length > 2) in *text*.

    Lowercased for case-insensitive comparison. Shared between the FTS5
    candidate query builder and the Jaccard confirmation step.
    """
    return {
        w.lower() for w in text.split()
        if len(w) > 2 and w.lower() not in _PROMOTE_STOPWORDS
    }


def _find_promote_overlap_candidates(
    content: str,
    project: str,
    t2: T2Database,
) -> list[dict]:
    """Return existing T2 entries under *project* that overlap with *content*.

    Two-phase match mirroring ``MemoryStore.find_overlapping_memories``:

    1. Pull the first 3 content tokens (non-stopword, length > 2) and use
       them as the FTS5 MATCH query for candidate retrieval. Keeping the
       query small is critical: FTS5 defaults to implicit AND, so using
       the full content would require every token to appear in the
       candidate (making detection impossible for similar-but-not-identical
       content).
    2. Compute Jaccard similarity on the full non-stopword word sets and
       keep only candidates at or above ``_PROMOTE_OVERLAP_JACCARD``.

    Returns an empty list when no candidates exceed the threshold, or
    when the content has fewer than 3 usable tokens.
    """
    words = [
        w for w in content.split()
        if len(w) > 2 and w.lower() not in _PROMOTE_STOPWORDS
    ]
    if len(words) < 3:
        # Not enough content to compute a meaningful similarity — trust
        # the caller's intent and report no overlap. Very short scratch
        # entries (< 3 non-stopword tokens) don't benefit from overlap
        # detection anyway.
        return []
    snippet = " ".join(words[:3])
    try:
        candidates = t2.memory.search(snippet, project=project, access="silent")
    except ValueError:
        return []
    if not candidates:
        return []
    w_new = _promote_content_words(content)
    if not w_new:
        return []
    hits: list[tuple[float, dict]] = []
    for cand in candidates:
        w_cand = _promote_content_words(cand.get("content", ""))
        if not w_cand:
            continue
        jaccard = len(w_new & w_cand) / len(w_new | w_cand)
        if jaccard >= _PROMOTE_OVERLAP_JACCARD:
            hits.append((jaccard, cand))
    hits.sort(key=lambda x: -x[0])
    return [cand for _, cand in hits]


class T1IsolatedLegRetiredError(RuntimeError):
    """Raised when ``NX_T1_ISOLATED`` is set in the environment.

    nexus-4lkmz (Hal determination 2026-07-28): "T1 exists in PG only.
    The need for an isolated, ephemeral T1 has been eliminated." The
    ``NX_T1_ISOLATED=1`` leg (RDR-155 P4b P0a's process-scoped
    ``InMemoryVectorClient`` backing, and the ``T1Database`` Path C
    branch that constructed it) is deleted outright — there is no
    replacement opt-out, and no code path honors this variable anymore.
    A shell that still carries it gets this named, actionable error
    instead of the retired escape hatch silently doing nothing (or,
    pre-fix, quietly routing to an ephemeral in-process store).
    """


def _raise_if_t1_isolated_requested() -> None:
    """Hard-fail on ``NX_T1_ISOLATED`` (any truthy value) — nexus-4lkmz.

    Checked at both T1 entry points that used to honor the flag —
    :func:`get_t1_database` (the production factory, checked FIRST,
    ahead of every backend-routing branch — mirrors the pre-retirement
    isolation-always-wins position) and
    :meth:`T1Database._init_new_discovery` (direct construction, e.g.
    from tests or a caller that bypasses the factory) — so setting the
    retired flag surfaces the SAME actionable error regardless of which
    path constructs T1, rather than a generic "not configured" message
    that no longer explains what changed.

    Truthy values mirror the retired ``_t1_isolated_env()`` matching
    ("1"/"true"/"yes", case-insensitive) so any spelling that used to
    activate the leg is caught, not just the exact ``"1"`` some call
    sites checked.
    """
    raw = os.environ.get("NX_T1_ISOLATED", "").strip().lower()
    if raw in ("1", "true", "yes"):
        raise T1IsolatedLegRetiredError(
            "NX_T1_ISOLATED is retired: the isolated/ephemeral in-process "
            "T1 leg (the InMemoryVectorClient backing it selected) was "
            "deleted outright: T1 exists in PG only, and the need for an "
            "isolated, ephemeral T1 has been eliminated. There is no opt-out; unset "
            "NX_T1_ISOLATED and retry.\n\n"
            "If T1 is unavailable for this process: start the storage "
            "service (`nx daemon service start`), then confirm a session "
            "lease resolves (`nx doctor --check-t1`); reconnect the conexus "
            "MCP/extension if a live session's inherited token went stale."
        )


class T1ServerNotFoundError(RuntimeError):
    """Raised when ``T1Database()`` cannot resolve a live T1 server.

    GH #567: pre-fix the constructor silently fell back to a per-process
    ``EphemeralClient`` whenever discovery failed. CLI ``nx scratch put``
    writes landed in that store and vanished at process exit; the next
    ``nx scratch list`` invocation spawned a fresh ``EphemeralClient``
    and saw nothing.

    Opt-in path (no exception raised):
      - ``T1Database(client=...)`` for explicit client injection in
        tests and the MCP server lifespan.

    ``NX_T1_ISOLATED=1`` used to be a second opt-in path (an in-process
    ``InMemoryVectorClient``, RDR-155 P4b P0a); it is retired (nexus-4lkmz)
    and now raises :class:`T1IsolatedLegRetiredError` instead of
    reaching this class.
    """


class T1Database:
    """T1 ChromaDB session scratch, shared across all agents in a session tree.

    RDR-105 P4: a single hybrid-discovery path. The constructor's
    ``_init_new_discovery`` is a four-branch fail-loud gate, Path A
    (env), Path B (addr file), Path C (explicit isolation), or Path
    D (raise). No legacy session-record resolver. Reconnect after a
    connectivity loss is unsupported; callers must construct a fresh
    ``T1Database`` to re-resolve.

    Pass ``client=`` to inject a custom client in tests; this bypasses
    the gate entirely.
    """

    @staticmethod
    def _resolve_session_id(arg: str | None) -> str:
        """Resolve the session_id used as the per-entry metadata filter.

        Delegates to :func:`nexus.session.resolve_active_session_id` and
        substitutes ``"unknown"`` when the chain returns ``None``.

        The per-entry session_id is the metadata filter key on every
        chunk; it must never be empty. ``"unknown"`` is the canonical
        sentinel: when no session is bound, the audit log
        (``mcp/core._record_tier_write``) and the T1 chunk store agree
        on attribution and operators can grep for "unknown" to find
        rows that did not bind to a Claude session.

        Pre-issue-#594 this method open-coded the chain and used
        ``uuid4()`` as the fallback, which made T1 writes impossible to
        correlate with the audit log when the on-disk pointer was
        missing -- the exact failure mode that PR #590 was supposed to
        close. Issue #594 / nexus-9e9a unifies the chain and the
        fallback so the three drift-prone sites
        (T1 / tier-write / launcher) have one source of truth.
        """
        return resolve_active_session_id(arg) or "unknown"

    def _init_new_discovery(self, session_id: str | None) -> None:
        """Single fail-loud constructor (RDR-155 P4b, retired further at
        nexus-4lkmz).

        The chromadb ``HttpClient`` discovery legs (env-pair inherit,
        session-id lease, ancestor-pid fallback) died with the chroma T1
        server; the ``NX_T1_ISOLATED=1`` in-process opt-in (Path C) that
        survived that retirement is itself retired now (T1 is PG-only —
        Hal determination 2026-07-28). What remains:

        Isolation requested (fail loud, named)
            ``NX_T1_ISOLATED`` set -> raise
            :class:`T1IsolatedLegRetiredError` naming the real remedy.
        Otherwise (fail loud, generic)
            -> raise :class:`T1ServerNotFoundError`. In service mode T1
            never reaches this constructor (``get_t1_database`` routes
            to ``HttpScratchStore``); a caller reaching here with
            neither an injected client nor a resolvable service
            endpoint has no T1 available in this process.
        """
        _raise_if_t1_isolated_requested()

        raise T1ServerNotFoundError(
            "T1 not configured for this process. The chroma-backed T1 "
            "server retired at RDR-155 P4b, and the isolated in-process "
            "leg retired at nexus-4lkmz (T1 is PG-only, no opt-out). T1 is "
            "service-backed in service mode (via get_t1_database); direct "
            "T1Database() construction requires client= injection or a "
            "resolvable NX_T1_SESSION."
        )

    def __init__(self, session_id: str | None = None, client=None) -> None:
        self._dead: bool = False

        if client is not None:
            # Test-injection path: caller supplies a client explicitly
            # (InMemoryVectorClient, mock).
            self._client = client
            self._session_id = self._resolve_session_id(session_id)
        else:
            self._init_new_discovery(session_id)

        self._col = self._client.get_or_create_collection(_COLLECTION)

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _reconnect(self) -> None:
        """Surface a connection loss as :class:`T1ServerNotFoundError`.

        RDR-105 P4 (nexus-jnx7): there is no in-place reconnect under
        the hybrid-discovery architecture. The legacy resolver chain
        consulted ``SESSIONS_DIR`` and the multi-writer record files,
        both of which are gone. Re-resolving via the addr file or env
        path requires constructing a fresh ``T1Database`` so the
        four-branch fail-loud gate fires; doing it inside an existing
        instance would mask the connectivity loss as a silent retry.

        Sets ``_dead=True`` so subsequent ``_exec`` calls re-raise
        immediately rather than looping.
        """
        if self._dead:
            return
        self._dead = True
        _log.warning(
            "t1_reconnect_unsupported",
            session_id=self._session_id,
        )
        raise T1ServerNotFoundError(
            "T1 connection lost. Use /clear or restart the MCP server "
            "to re-resolve the T1 endpoint via the four-branch discovery gate "
            "(env -> lease -> isolation -> raise). "
            "In-place reconnect is unsupported by design (RDR-105 P4 nexus-jnx7)."
        )

    @property
    def session_id(self) -> str:
        """Public accessor for the T1 session identifier."""
        return self._session_id

    def _exec(self, op: Callable[[], _T]) -> _T:
        """Execute a ChromaDB operation, reconnecting once on connection error."""
        try:
            return op()
        except Exception as exc:
            if self._dead:
                raise
            name = type(exc).__name__.lower()
            msg = str(exc).lower()
            if "connection" in name or "connect" in msg or "refused" in msg:
                self._reconnect()
                return op()
            raise

    def _to_row(self, doc_id: str, document: str, metadata: dict) -> dict:
        return {"id": doc_id, "content": document, **metadata}

    # ── Write ─────────────────────────────────────────────────────────────────

    def put(
        self,
        content: str,
        tags: str = "",
        persist: bool = False,
        flush_project: str = "",
        flush_title: str = "",
        agent: str = "",
    ) -> str:
        """Store *content* in T1. Returns the new document ID.

        If *persist* is True the entry is pre-flagged for SessionEnd flush.
        Auto-destination (when no explicit project/title): ``scratch_sessions``
        / ``{session_id}_{doc_id}``.

        ``agent`` (Phase 1B follow-up nexus-9clx) attributes the write to
        a subagent role for the tier-discipline observability loop. Empty
        string falls back to ``NX_AGENT`` env, then empty. Stored on
        chroma metadata; ``nx tier-status`` slices by agent via the
        ``tier_writes`` T2 mirror.
        """
        import os as _os  # noqa: PLC0415 — deliberate function-local import (branch-local env read)
        doc_id = str(uuid4())
        if persist:
            flush_project = flush_project or "scratch_sessions"
            flush_title = flush_title or f"{self._session_id}_{doc_id}"
        if not agent:
            agent = _os.environ.get("NX_AGENT", "")
        meta = {
            "session_id": self._session_id,
            "tags": tags,
            "flagged": persist,
            "flush_project": flush_project,
            "flush_title": flush_title,
            "access_count": 0,
            "last_accessed": "",
            "agent": agent,
        }
        self._exec(lambda: self._col.add(ids=[doc_id], documents=[content], metadatas=[meta]))
        return doc_id

    # ── Read ──────────────────────────────────────────────────────────────────

    def _resolve_id(self, id: str) -> tuple[str | None, list[str]]:
        """Exact-then-prefix id resolution scoped to this session.

        Mirrors :meth:`MemoryStore.resolve_title` (nexus-e59o):

        * Exact session-owned match found: returns ``(id, [])``.
        * No exact match, exactly one session-owned id whose value
          starts with *id*: returns ``(full_id, [])``.
        * Multiple session-owned prefix candidates: returns
          ``(None, [candidate_ids])`` so the caller can list them.
        * Nothing matches: returns ``(None, [])``.

        Used by :meth:`get` and :meth:`delete` so the operator can paste
        back the 8-char prefix that ``scratch list`` displays
        (nexus-zpw6) instead of being forced to type the full UUID.
        Ownership check: the prefix scan is constrained to the current
        ``session_id`` so a sibling session's id never leaks into the
        candidate list.
        """
        # Exact lookup against the FULL collection — ChromaDB's
        # ``ids=[id]`` filter is the cheapest path. A non-empty hit
        # short-circuits before the prefix scan, but we still verify
        # ownership downstream in get/delete (this method does NOT do
        # the access-count side effect; callers do).
        try:
            exact = self._exec(
                lambda: self._col.get(ids=[id], include=["metadatas"], sensitivity="include")
            )
        except Exception:  # noqa: BLE001 — boundary catch of undocumented chromadb get() failures; fall back to the prefix scan
            exact = {"ids": []}
        if exact["ids"]:
            owned = (
                (exact["metadatas"][0] or {}).get("session_id")
                == self._session_id
            )
            if owned:
                return id, []

        # Prefix fallback: enumerate this session's ids and filter.
        # Cheap because list_entries is already paginated to 300/page
        # and a session typically holds dozens of entries, not
        # thousands. The ergonomic case (8-char prefix unique) is
        # the common one; the ambiguous case surfaces a candidate list.
        try:
            session_ids = [e["id"] for e in self.list_entries()]
        except Exception:  # noqa: BLE001 — boundary catch of undocumented chromadb enumeration failures; resolution falls back to not-found
            return None, []
        candidates = [sid for sid in session_ids if sid.startswith(id)]
        if len(candidates) == 1:
            return candidates[0], []
        return None, candidates

    def get(self, id: str) -> dict | None:
        """Return the document dict for *id*, or None if not found.

        nexus-zpw6: ``id`` may be the full UUID (legacy / strict) OR a
        unique session-owned prefix matching the 8-char form
        ``scratch list`` displays. Ambiguous prefixes return None and
        log the candidates so the MCP layer can surface them; this
        method never picks silently.
        """
        resolved, ambiguous = self._resolve_id(id)
        if resolved is None:
            if ambiguous:
                _log.warning(
                    "t1_get_ambiguous_prefix",
                    requested_id=id,
                    candidates=ambiguous,
                    session_id=self._session_id,
                )
            return None
        result = self._exec(lambda: self._col.get(ids=[resolved], include=["documents", "metadatas"], sensitivity="include"))
        if not result["ids"]:
            # Bug 1 (nexus-bug-report-2026-04-22): users hit Not-found on
            # ids freshly returned by put(). The path is unreproducible in
            # isolation; this log captures the state the next time it fires
            # so the cause can be diagnosed (stale singleton after a silent
            # _reconnect, dual MCP servers writing to different chroma
            # collections, etc.).
            _log.warning(
                "t1_get_miss",
                requested_id=id,
                session_id=self._session_id,
                client_type=type(self._client).__name__,
                dead=self._dead,
            )
            return None
        # Update access tracking (F-3: preserve existing metadata)
        existing = result["metadatas"][0] or {}
        updated_meta = {
            **existing,
            "access_count": existing.get("access_count", 0) + 1,
            "last_accessed": _now_iso(),
        }
        try:
            self._exec(lambda: self._col.update(ids=[resolved], metadatas=[updated_meta]))
        except Exception:  # noqa: BLE001 — best-effort access-count telemetry must not crash the caller; surfaced via log.warning
            _log.warning("t1_access_count_update_failed", id=resolved)
        return self._to_row(result["ids"][0], result["documents"][0], updated_meta)

    def search(self, query: str, n_results: int = 10) -> list[dict]:
        """Semantic search using the local ONNX embedding model.

        Results are scoped to this session via ``session_id`` metadata filter.
        Returns results ordered by relevance (closest first).
        Returns an empty list when the session has no entries.
        """
        session_filter = {"session_id": self._session_id}

        def _query() -> list[dict]:
            # Count session-scoped documents to avoid n_results > matching count error.
            session_docs = self._col.get(where=session_filter, include=[], sensitivity="include")
            session_count = len(session_docs["ids"])
            if session_count == 0:
                return []
            actual_n = min(n_results, session_count)
            results = self._col.query(
                query_texts=[query],
                n_results=actual_n,
                where=session_filter,
                include=["documents", "metadatas", "distances"],
            )
            return [
                {"id": did, "content": doc, "distance": dist, **meta}
                for did, doc, meta, dist in zip(
                    results["ids"][0],
                    results["documents"][0],
                    results["metadatas"][0],
                    results["distances"][0],
                )
            ]

        # Phase 1: fetch results via _exec (reconnect-safe)
        rows = self._exec(_query)

        # Phase 2: update access_count across all returned rows in a single
        # batched ``col.update`` (search review S-3). The previous per-row
        # loop issued N serial HTTP round-trips to the T1 ChromaDB server,
        # adding measurable latency to every ``nx scratch search`` call
        # that routed through the session HTTP server.
        now = _now_iso()
        ids_to_update: list[str] = []
        metas_to_update: list[dict] = []
        for row in rows:
            existing_meta = {
                k: v for k, v in row.items()
                if k not in ("id", "content", "distance")
            }
            ids_to_update.append(row["id"])
            metas_to_update.append({
                **existing_meta,
                "access_count": existing_meta.get("access_count", 0) + 1,
                "last_accessed": now,
            })

        if ids_to_update:
            try:
                self._exec(
                    lambda ids=ids_to_update, metas=metas_to_update:
                    self._col.update(ids=ids, metadatas=metas)
                )
            except Exception:  # noqa: BLE001 — best-effort batch access-count telemetry must not crash the caller; surfaced via log.warning
                _log.warning(
                    "t1_access_count_batch_update_failed",
                    count=len(ids_to_update),
                )
        return rows

    def list_entries(self) -> list[dict]:
        """Return all entries belonging to this session.

        Paginates to avoid ChromaDB default limit truncation (nexus-885n).
        """
        all_ids: list[str] = []
        all_docs: list[str] = []
        all_metas: list[dict] = []
        offset = 0

        def _page() -> dict:
            return self._col.get(
                where={"session_id": self._session_id},
                include=["documents", "metadatas"],
                limit=300,
                offset=offset, sensitivity="include",
            )

        while True:
            result = self._exec(_page)
            all_ids.extend(result["ids"])
            all_docs.extend(result["documents"])
            all_metas.extend(result["metadatas"])
            if len(result["ids"]) < 300:
                break
            offset += 300

        return [
            self._to_row(did, doc, meta)
            for did, doc, meta in zip(all_ids, all_docs, all_metas)
        ]

    def flagged_entries(self) -> list[dict]:
        """Return all entries marked for SessionEnd flush."""
        return [e for e in self.list_entries() if e.get("flagged")]

    # ── Flag / unflag ─────────────────────────────────────────────────────────

    def flag(self, id: str, project: str = "", title: str = "") -> None:
        """Mark *id* for SessionEnd flush to T2.

        Auto-destination when *project*/*title* are omitted:
        ``scratch_sessions`` / ``{session_id}_{id}``.
        """
        def _do() -> None:
            existing = self._col.get(ids=[id], include=["metadatas"], sensitivity="include")
            if not existing["ids"]:
                raise KeyError(f"No scratch entry: {id!r}")
            meta = dict(existing["metadatas"][0])
            meta["flagged"] = True
            meta["flush_project"] = project or "scratch_sessions"
            meta["flush_title"] = title or f"{self._session_id}_{id}"
            self._col.update(ids=[id], metadatas=[meta])

        self._exec(_do)

    def unflag(self, id: str) -> None:
        """Remove the flush-on-SessionEnd marking from *id*."""
        def _do() -> None:
            existing = self._col.get(ids=[id], include=["metadatas"], sensitivity="include")
            if not existing["ids"]:
                raise KeyError(f"No scratch entry: {id!r}")
            meta = dict(existing["metadatas"][0])
            meta["flagged"] = False
            meta["flush_project"] = ""
            meta["flush_title"] = ""
            self._col.update(ids=[id], metadatas=[meta])

        self._exec(_do)

    # ── Promote ───────────────────────────────────────────────────────────────

    def promote(
        self, id: str, project: str, title: str, t2: T2Database,
    ) -> "PromotionReport":
        """Copy T1 entry *id* to T2 immediately. Returns a PromotionReport.

        *t2* is a ``T2Database``. It could also be a daemon-backed
        ``T2Client`` until that daemon retired (nexus-i711w Stage 2 sub-stage
        B); ``nx scratch promote`` still routes through
        ``mcp_infra.t2_index_write``, which now reaches the storage service
        rather than a daemon RPC. Only the ``.put`` / ``.memory`` surface is
        used here.

        Overlap detection (RDR-057): pulls the first few non-stopword content
        tokens from the scratch entry and FTS5-searches T2 for any existing
        entry under the same project that matches them. If candidates come
        back, confirms with Jaccard similarity (≥ 0.5) on the non-stopword
        word sets before reporting ``overlap_detected``.

        Why not MATCH the full snippet: FTS5 MATCH uses implicit AND, so a
        full-content query requires every token in the new entry to also
        appear in the existing entry. By construction, similar-but-not-
        identical content always has at least one new token, making the
        full-snippet approach unable to detect the common case (v3.8.0
        shakeout finding). Using a small token prefix for candidate
        retrieval plus Jaccard for precision matches the pattern already
        used by ``find_overlapping_memories`` (memory_store.py).
        """
        from nexus.types import PromotionReport  # noqa: PLC0415 — circular-dep avoidance (nexus.types imports from db)

        # Fetch without incrementing access_count (promote is a write-path, not a read)
        result = self._exec(lambda: self._col.get(ids=[id], include=["documents", "metadatas"], sensitivity="include"))
        if not result["ids"]:
            raise KeyError(f"No scratch entry: {id!r}")
        entry = self._to_row(result["ids"][0], result["documents"][0], result["metadatas"][0])

        matches = _find_promote_overlap_candidates(entry["content"], project, t2)
        if matches:
            best = matches[0]
            # merged=False: T2.put() writes the new entry as a separate row.
            # The agent must explicitly merge if that's the intent.
            report = PromotionReport(
                action="overlap_detected",
                existing_title=best["title"],
                merged=False,
            )
        else:
            report = PromotionReport(action="new")
        t2.put(project=project, title=title, content=entry["content"], tags=entry.get("tags", ""))
        return report


    def delete(self, id: str) -> bool:
        """Delete a scratch entry by its full ID OR unique session-owned prefix.

        nexus-zpw6: ``id`` may be the full UUID OR a unique session-
        owned prefix (matches the 8-char form ``scratch list``
        displays). Ambiguous prefixes return False without deleting
        and log the candidate ids so the MCP layer can surface them
        instead of silently picking. Verifies session ownership
        before deleting; entries belonging to other sessions return
        False without deleting.
        """
        resolved, ambiguous = self._resolve_id(id)
        if resolved is None:
            if ambiguous:
                _log.warning(
                    "t1_delete_ambiguous_prefix",
                    requested_id=id,
                    candidates=ambiguous,
                    session_id=self._session_id,
                )
            return False

        def _do() -> bool:
            result = self._col.get(ids=[resolved], include=["metadatas"], sensitivity="include")
            if not result["ids"]:
                return False
            if result["metadatas"][0].get("session_id") != self._session_id:
                return False
            self._col.delete(ids=[resolved])
            return True

        return self._exec(_do)

    def resolve_prefix_candidates(self, id: str) -> list[str]:
        """Return session-owned ids matching *id* as exact or prefix.

        Public companion to :meth:`_resolve_id` — exposes the
        ambiguous-candidate list so MCP / CLI wrappers can surface a
        clean disambiguation message rather than just "not found".
        Empty list when nothing matches; one-element list when a
        unique resolution exists; multi-element when ambiguous.
        """
        resolved, ambiguous = self._resolve_id(id)
        if resolved is not None:
            return [resolved]
        return ambiguous

    # ── Clear ─────────────────────────────────────────────────────────────────

    def clear(self) -> int:
        """Remove all session entries. Returns the count deleted.

        Paginates to avoid ChromaDB default limit truncation (nexus-885n).
        """
        def _do() -> int:
            all_ids: list[str] = []
            offset = 0
            while True:
                result = self._col.get(
                    where={"session_id": self._session_id},
                    include=[],
                    limit=300,
                    offset=offset, sensitivity="include",
                )
                all_ids.extend(result["ids"])
                if len(result["ids"]) < 300:
                    break
                offset += 300
            if all_ids:
                self._col.delete(ids=all_ids)
            return len(all_ids)

        return self._exec(_do)


# ── CLI-dedicated session (nexus-rn3wo.1) ──────────────────────────────────────
#
# Design history (LOCKED — see T2 nexus/design-t1-service-local-cutover-
# 2026-07-11.md for the full decision trail; do not relitigate without new
# evidence):
#
#   1. First draft: mint a FRESH random uuid4() session per bare-CLI
#      invocation. Safe (never collides) but gives zero cross-invocation
#      continuity -- every ``nx scratch`` call was its own island.
#   2. nx_plan_audit flagged this CRITICAL-adjacent and suggested deriving
#      the session id from resolve_active_session_id() (the same chain the
#      MCP server uses). Tested empirically and found ACTIVELY DANGEROUS:
#      resolve_active_session_id() resolves to the SAME id a live MCP
#      server for that Claude session has already minted a T1 token for.
#      HttpTokenStore.start_session() is ON CONFLICT DO UPDATE -- it
#      ROTATES. A bare CLI process deriving from resolve_active_session_id()
#      would rotate the live MCP's token out from under it.
#   3. FINAL (this module): a CLI-DEDICATED, PERSISTED session id --
#      generated once, cached to a local file, reused by every subsequent
#      bare-CLI invocation. NEVER derived from resolve_active_session_id(),
#      NX_SESSION_ID, or current_session -- a separate, purpose-built
#      identity namespace exclusively for bare-CLI T1 access, so it can
#      never collide with anything an MCP server would independently
#      compute. Gives real continuity across separate ``nx scratch`` calls
#      AND is collision-safe.
#   4. Second nx_plan_audit pass: PASS_WITH_CHANGES, one MEDIUM gap -- the
#      dedicated-id approach fixes CLI-vs-MCP collision but not CLI-vs-CLI
#      races (two concurrent bare ``nx scratch`` processes could each
#      re-mint the same dedicated id, rotating each other's token, causing
#      the loser's next request to 401). Fix: self-heal -- on a 401 from
#      HttpScratchStore when using the CLI-dedicated session, re-mint once
#      and retry the failed operation before propagating the error.

#: Cache-file name for the CLI-dedicated T1 session id. Lives directly under
#: ``nexus_config_dir()``, alongside the other per-install identity files
#: (``current_session``, ``t1_addr.<session_id>``). This file is read/written
#: ONLY by the no-inherited-session branch of :func:`get_t1_database`; the
#: inherited-live-MCP-session branch never touches it.
_CLI_DEDICATED_SESSION_FILENAME = "t1_cli_dedicated_session"


def _cli_dedicated_session_id(config_dir: Path) -> str:
    """Return the persisted CLI-dedicated T1 session id, minting one on first use.

    Race-safe first creation: two bare-CLI processes racing to create the
    cache file for the FIRST time converge on the SAME id rather than each
    generating a different one and silently picking one. Uses the same
    :func:`nexus._locking.lock_fd` election + temp-file/``os.replace``
    atomic-publish pattern as :mod:`nexus.daemon.service_registry` -- a
    blocking exclusive lock serializes the read-or-create critical
    section, and the publish itself can never be observed torn.
    """
    make_user_dir(config_dir)
    path = config_dir / _CLI_DEDICATED_SESSION_FILENAME
    lock_path = config_dir / f"{_CLI_DEDICATED_SESSION_FILENAME}.lock"

    lock_fd = os.open(str(lock_path), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        # Not a daemon-lifecycle election (RDR-149's ServiceRegistry._elect):
        # no TTL, no heartbeat, no owner_token, no generation fencing. This is
        # a one-shot idempotent "read-or-create a permanent identity file"
        # mutex; the id, once written, never changes. Routing it through
        # ServiceRegistry would misuse a leased-liveness primitive for a value
        # with no liveness concept.
        _locking.lock_fd(lock_fd, blocking=True)  # lifecycle-gate-allow: one-shot idempotent file-create mutex, not a lifecycle election
        try:
            try:
                existing = path.read_text(encoding="utf-8").strip()
            except OSError:
                existing = ""
            if existing:
                return existing

            new_id = str(uuid4())
            tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid4().hex}.tmp")
            fd = os.open(str(tmp), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
            try:
                os.write(fd, new_id.encode("utf-8"))
            finally:
                os.close(fd)
            os.replace(str(tmp), str(path))
            return new_id
        finally:
            _locking.unlock_fd(lock_fd)
    finally:
        os.close(lock_fd)


# ── Live-MCP-session lease (nexus-c8yvj) ────────────────────────────────────
#
# session_end_flush() (nexus/hooks.py) runs as a SEPARATE OS process from
# the live nx-mcp server -- a detached grandchild launched by
# nx-session-end-launcher, not a child of the MCP process -- so it never
# inherits the MCP's in-process os.environ["NX_T1_SESSION"] /
# ["NX_T1_SESSION_ID"] mutation (mcp/core.py's _t1_lifespan Branch
# 0). Before the CLI-dedicated-session work above, this was harmless: T1
# defaulted to the Chroma-backed T1Database, whose session_id resolved via
# resolve_active_session_id() -- the SAME on-disk chain any sibling process
# (including the hook) could compute, so hook and MCP always agreed on the
# session partition. Once T1 hard-defaults to SERVICE, a detached process
# with no inherited env falls into the CLI-dedicated branch below --
# resolving a PERSISTED id shared by every bare-CLI invocation on the
# machine, completely disjoint from the live MCP session. flagged_entries()
# then silently reads the WRONG (always-empty) session: no exception, just
# "Flushed 0" on every SessionEnd, forever.
#
# Fix: the live MCP publishes its minted (session_id, session_token) to a
# lease file the instant it mints (mirrors the existing
# t1_addr.<session_id> Chroma-lease pattern) and removes it on teardown.
# get_t1_database() checks for a live lease BEFORE falling into the
# CLI-dedicated path -- never by re-deriving/re-minting via
# resolve_active_session_id() (that chain resolves the SAME id a live MCP
# already minted a token for; re-minting ROTATES it via
# HttpTokenStore.start_session's ON CONFLICT DO UPDATE, the exact hazard
# the CLI-dedicated design above was built to avoid). This mechanism only
# ever READS a lease the MCP already published; it never mints.
_T1_SESSION_LEASE_PREFIX = "t1_session_lease."

#: nexus-ngcpo Finding 2: default freshness window stamped into a lease's
#: ``expires_at`` when the caller does not supply an explicit ``ttl_seconds``
#: (e.g. a legacy call site, or defensive fallback if a mint response is
#: somehow missing ``expires_in_seconds``). Mirrors the service's own
#: ``SessionTokenHandler.DEFAULT_TTL_SECONDS`` (24h) so the on-disk freshness
#: window matches what the server would apply to an unspecified-TTL mint.
#: Real call sites should pass the ACTUAL TTL from the mint response
#: (``HttpTokenStore.start_session``'s ``expires_in_seconds``) so the lease's
#: freshness window tracks the real server-side expiry, not this fallback.
_T1_SESSION_LEASE_DEFAULT_TTL_SECONDS: float = 86_400.0

#: nexus-jc33g critic fold: a lease within this many seconds of expiry reads
#: as ABSENT (borrow would 401 on first use; mint fresh instead).
_T1_LEASE_FRESHNESS_MARGIN_SECONDS: float = 5.0


def _t1_session_lease_path(session_id: str, config_dir: Path) -> Path:
    return config_dir / f"{_T1_SESSION_LEASE_PREFIX}{session_id}"


def _t1_session_mint_lock_path(session_id: str, config_dir: Path) -> Path:
    """Per-session lock-file path guarding :func:`_lock_guarded_mint_or_borrow`'s
    mint-or-borrow critical section (nexus-jwqjm).

    Mirrors :func:`_cli_dedicated_session_id`'s own per-purpose lock-file
    naming pattern (``config_dir / f"{name}.lock"``) -- a distinct file per
    ``session_id`` so concurrent recoverers for DIFFERENT sessions never
    serialize against each other.
    """
    return config_dir / f"t1_mint_{session_id}.lock"


def publish_t1_session_lease(
    session_id: str,
    session_token: str,
    config_dir: Path,
    *,
    ttl_seconds: float = _T1_SESSION_LEASE_DEFAULT_TTL_SECONDS,
) -> None:
    """Publish a live MCP session's minted T1 token to a lease file.

    Called by :mod:`nexus.mcp.core`'s ``_t1_lifespan`` Branch 0
    immediately after a successful mint (and, nexus-ngcpo, again on every
    periodic refresh -- see ``_t1_session_refresh_loop``). Atomic temp-file +
    ``os.replace`` publish (same pattern as :func:`_cli_dedicated_session_id`'s
    cache-file write) so a concurrent reader never observes a torn write.
    Mode ``0o600`` -- the token is a secret. Best-effort by convention at the
    call site: a failure here is a lost convenience lease for a detached
    hook process, not a correctness-critical failure for the live MCP
    session itself, so callers should log-and-continue rather than fail
    session startup on a publish error.

    nexus-ngcpo Finding 2: the lease file is now a small JSON object
    ``{"token": ..., "expires_at": <unix ts>}`` rather than the bare-token
    text the pre-ngcpo format used. ``ttl_seconds`` should be the ACTUAL TTL
    the token was minted with (the mint response's ``expires_in_seconds``)
    so the freshness window :func:`read_t1_session_lease` enforces matches
    reality; the module default is only a defensive fallback. Format-bump
    compatibility note: a lease written by the pre-ngcpo bare-token format is
    not valid JSON, so a reader on the new code treats it as absent/stale
    (fail-safe) rather than fail-open.
    """
    make_user_dir(config_dir)
    path = _t1_session_lease_path(session_id, config_dir)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid4().hex}.tmp")
    payload = json.dumps(
        {"token": session_token, "expires_at": time.time() + ttl_seconds}
    ).encode("utf-8")
    fd = open_private(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    replace_with_retry(str(tmp), str(path), raise_original=True)


def read_t1_session_lease(session_id: str, config_dir: Path) -> str | None:
    """Read a published T1 session lease token IF it is still fresh, else ``None``.

    nexus-ngcpo Finding 2: pre-ngcpo this was a bare read with NO liveness/TTL
    check at all -- any lease file that happened to exist on disk was
    trusted forever, including one abandoned by a prior MCP session that
    exited uncleanly (SIGKILL/OOM) or one whose token had long since expired
    server-side. That directly contradicted this module's own design intent
    to mirror the "liveness is lease freshness (TTL), not pid" pattern
    ``nexus.daemon.service_registry.ServiceRegistry`` uses (formerly also
    followed by ``nexus.daemon.t1_lease.discover_t1_lease``, retired
    nexus-8zfwv 2026-08-07 alongside the ``t1_addr.*`` format it read).

    Now: a lease past its stored ``expires_at`` (see
    :func:`publish_t1_session_lease`), or one that fails to parse as the new
    JSON format at all (a stale pre-ngcpo bare-token file, or any other
    corruption), is treated as ABSENT -- fail-safe, not fail-open. Every
    existing caller already treats a ``None`` return as "no lease, fall
    through to minting fresh" (``get_t1_database()``'s tier-2 borrow path,
    and ``mcp.core._t1_lifespan`` Branch 0's own self-check), so this
    tightening requires no new caller-side branching: a stale or corrupt
    lease is simply never borrowed blind.
    """
    path = _t1_session_lease_path(session_id, config_dir)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
        token = data["token"]
        expires_at = float(data["expires_at"])
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        # Pre-ngcpo bare-token format (or any other corruption): treat as
        # absent rather than trust an un-timestamped file indefinitely.
        return None
    if not token:
        return None
    # nexus-jc33g critic fold: a small freshness MARGIN, not a hard
    # boundary — borrowing a token with sub-second remaining TTL hands the
    # borrower a guaranteed first-op 401 (functionally recovered by the
    # self-heal, but paying the exact mint round trip the borrow exists to
    # avoid). A near-expiry lease reads as absent so the caller mints fresh.
    if time.time() >= expires_at - _T1_LEASE_FRESHNESS_MARGIN_SECONDS:
        return None
    return token


def _unlink_t1_session_lease(session_id: str, config_dir: Path) -> None:
    try:
        _t1_session_lease_path(session_id, config_dir).unlink()
    except OSError:
        pass


def _acquire_t1_mint_lock(
    session_id: str, config_dir: Path, *, deadline: float | None,
) -> int | None:
    """Open and lock ``session_id``'s mint lock; return the locked fd.

    ``deadline=None`` blocks. Otherwise the lock is polled non-blocking
    until ``deadline`` (``time.monotonic()``) and ``None`` comes back if a
    holder still has it.

    After locking, the fd is checked to still be the file at the lock path.
    An owner's teardown unlinks that file just before it releases the lock
    (nexus-g5mir); a waiter already queued on the old inode would otherwise
    hold "the" lock while a newcomer locks a fresh file at the same path,
    and both could mint. A stale lock is dropped and the open is retried.
    """
    path = _t1_session_mint_lock_path(session_id, config_dir)
    while True:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            if deadline is None:
                _locking.lock_fd(fd, blocking=True)  # lifecycle-gate-allow: one-shot mint-or-borrow mutex serializing concurrent stale-lease recoverers, not a lifecycle election
            else:
                while True:
                    try:
                        _locking.lock_fd(fd, blocking=False)  # lifecycle-gate-allow: bounded-poll variant of the same one-shot mint-or-borrow mutex
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            os.close(fd)
                            return None
                        time.sleep(0.02)
            locked = os.fstat(fd)
            try:
                named = os.stat(path)
                current = (named.st_dev, named.st_ino) == (locked.st_dev, locked.st_ino)
            except FileNotFoundError:
                current = False
            if current:
                return fd
            _locking.unlock_fd(fd)
        except BaseException:
            os.close(fd)
            raise
        os.close(fd)


#: How long an owner's teardown polls for the per-session mint lock
#: (nexus-g5mir). Teardown runs in the SIGTERM handler's synchronous chain,
#: so it never blocks on the lock.
_T1_TEARDOWN_LOCK_WAIT_SECONDS: float = 0.2


class T1TeardownOutcome(enum.StrEnum):
    """What :func:`end_owned_t1_session_lease` did."""

    #: The lease named a token this process never minted: a successor owns
    #: the session, so neither its lease nor its token was touched.
    DISPLACED = "displaced"
    #: Lease cleared and token revoked under the mint lock.
    ENDED = "ended"
    #: The mint lock stayed held past the poll. A borrow holds it for
    #: milliseconds, so the holder is almost certainly a successor minting;
    #: revoking by id would kill its new token. Nothing was touched; the
    #: owner's token is rotated by that mint or expires on its TTL.
    LEFT_TO_HOLDER = "left_to_holder"
    #: The lock file could not be opened or locked at all (not contention):
    #: the compare ran unlocked, the pre-g5mir behaviour.
    ENDED_UNLOCKED = "ended_unlocked"


def end_owned_t1_session_lease(
    session_id: str,
    config_dir: Path,
    owned_tokens: set[str],
    revoke: Callable[[], None],
    *,
    lock_wait_s: float = _T1_TEARDOWN_LOCK_WAIT_SECONDS,
) -> T1TeardownOutcome:
    """An owner's teardown: compare the lease, clear it and revoke, as one
    step against a successor's mint (nexus-g5mir).

    ``revoke`` closes the session server-side BY ID, so it kills whatever
    token the session holds at that moment. Read-compare, unlink and revoke
    therefore all run under the per-session mint lock
    (:func:`_lock_guarded_mint_or_borrow`'s lock): a successor re-minting
    the same session id waits until this owner is done, then mints on a
    clean slate, instead of minting in the gap and having its fresh lease
    deleted and its token revoked.

    The lock is polled non-blocking for ``lock_wait_s`` and never blocks a
    SIGTERM teardown. A displaced owner revokes nothing, its own token
    included: the revoke route cannot name a token, only the session, so
    the displaced token is left to expire on its TTL. ``revoke`` is bounded
    by the caller; a revoke thread that outlives that bound can still land
    after the lock is released (a wedged server, with process exit next).

    The lock file is unlinked only by an owner that holds it, before it
    releases; :func:`_acquire_t1_mint_lock` makes a waiter on the unlinked
    file retry on the path.

    Args:
        owned_tokens: every token this process minted for ``session_id``.
            Empty means "unknown", which is treated as owning the lease.
        revoke: closes the session server-side; bounded by the caller.
    """
    try:
        lock_fd = _acquire_t1_mint_lock(
            session_id, config_dir, deadline=time.monotonic() + lock_wait_s,
        )
    except OSError as exc:
        _log.warning("t1_teardown_mint_lock_unavailable", session_id=session_id, error=str(exc))
        lock_fd = -1
    if lock_fd is None:
        return T1TeardownOutcome.LEFT_TO_HOLDER
    ended = False
    try:
        published = read_t1_session_lease(session_id, config_dir)
        if published and owned_tokens and published not in owned_tokens:
            return T1TeardownOutcome.DISPLACED
        _unlink_t1_session_lease(session_id, config_dir)
        revoke()
        ended = True
    finally:
        if lock_fd >= 0:
            if ended:
                # The mint lock file is created on first mint-or-borrow and
                # was never removed: 706 zero-byte files had accumulated by
                # 2026-09-05. It goes at the session's end, unlinked while
                # still held, so a waiter queued on it wakes to a path that
                # no longer names its file and retries. (On Windows the
                # unlink of a file a waiter holds open fails and is ignored.)
                try:
                    _t1_session_mint_lock_path(session_id, config_dir).unlink()
                except OSError:
                    pass
            try:
                _locking.unlock_fd(lock_fd)
            finally:
                os.close(lock_fd)
    return T1TeardownOutcome.ENDED if lock_fd >= 0 else T1TeardownOutcome.ENDED_UNLOCKED


def clear_t1_session_lease_if_matches(
    session_id: str, config_dir: Path, expected_token: str,
) -> bool:
    """Delete a published T1 session lease ONLY if it still holds
    ``expected_token`` (nexus-r0d37 fix-round finding 1).

    A MID-PROCESS abandonment (an MCP handoff tick moving this process's
    T1 scope away from ``session_id``, as opposed to genuine process
    teardown) cannot unlink the lease unconditionally: a handoff-away does
    not make this process the lease's sole, permanent owner -- another live MCP sibling could independently win
    :func:`_lock_guarded_mint_or_borrow`'s flock for the SAME
    ``session_id`` and publish a fresh lease at any point between this
    caller checking its own ownership and the unlink running. An
    unconditional delete at that point would erase the SIBLING's live
    lease, not this process's stale one -- forcing the next reader to
    mint a COMPETING token instead of borrowing the sibling's, which is
    exactly the persistent 401-rotation churn ``nexus-jwqjm``'s flock
    exists to prevent (two owners of one session id each periodically
    invalidating the other's token via ``HttpTokenStore.start_session``'s
    ``ON CONFLICT DO UPDATE``).

    So this deletes ONLY the lease THIS process itself most recently
    published or refreshed -- verified by comparing the lease file's
    CURRENT ``token`` field against ``expected_token`` (the token this
    process still holds in its own env, captured before any swap) --
    performed under the SAME per-session flock
    (:func:`_t1_session_mint_lock_path`) the mint-or-borrow path uses, so
    the compare-then-delete is atomic with respect to a concurrent
    sibling's own mint-or-borrow publish. If the token has already
    changed (a sibling won the race and republished), this is a no-op:
    the sibling's fresher lease survives untouched.

    Deliberately does NOT unlink the mint-lock file (contrast
    :func:`end_owned_t1_session_lease`'s teardown-only cleanup of it) --
    this call happens mid-process, while the session may still be
    resumed and re-leased any number of further times.

    Args:
        session_id: the session whose lease to conditionally clear.
        config_dir: the nexus config directory (lock + lease files live
            here).
        expected_token: the token this caller believes is still the
            live, published one for ``session_id``. An empty string
            never matches (nothing is ever deleted for a caller with no
            token of its own to compare against).

    Returns:
        ``True`` if the lease was deleted (it still held
        ``expected_token``), ``False`` if left alone (already gone,
        unparseable, or -- the case this function exists for -- holds a
        DIFFERENT token because a sibling already republished a fresher
        lease).
    """
    if not expected_token:
        return False
    lock_fd = _acquire_t1_mint_lock(session_id, config_dir, deadline=None)
    if lock_fd is None:  # unreachable: a blocking acquire returns a fd
        return False
    try:
        try:
            path = _t1_session_lease_path(session_id, config_dir)
            try:
                raw = path.read_text(encoding="utf-8")
            except OSError:
                return False  # already gone -- nothing to do
            try:
                data = json.loads(raw)
                current_token = data["token"]
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                # Unparseable / foreign-format lease: not provably ours,
                # leave it for read_t1_session_lease's own fail-safe
                # absent-treatment rather than guessing.
                return False
            if current_token != expected_token:
                # A sibling already won the flock and republished a
                # fresher lease for this session id -- theirs survives.
                return False
            try:
                path.unlink()
            except OSError:
                pass
            return True
        finally:
            _locking.unlock_fd(lock_fd)
    finally:
        os.close(lock_fd)


class T1RoutingAction(enum.StrEnum):
    """The three actions :func:`resolve_t1_routing_tiers` can hand back.

    ``StrEnum`` (nexus-1si7z review, code-review-expert non-blocking
    suggestion): members compare equal to their string value, so every
    existing ``decision.action == T1RoutingAction.USE_INHERITED``-style
    comparison and ``T1RoutingDecision(action=T1RoutingAction.MINT)``-style
    construction keeps working unchanged -- this is a pure modernization
    (hand-rolled string constants -> the idiomatic Python 3.12+ construct
    CLAUDE.md favors), not a behavior change.
    """

    USE_INHERITED = "use_inherited"
    USE_LEASED = "use_leased"
    MINT = "mint"


@dataclass(frozen=True, slots=True, repr=False)
class T1RoutingDecision:
    """Result of :func:`resolve_t1_routing_tiers`.

    ``action`` is one of :class:`T1RoutingAction`'s three values:

    * ``USE_INHERITED`` -- ``NX_T1_SESSION`` (the TOKEN specifically, not
      ``NX_T1_SESSION_ID`` alone) is already live (a nested subprocess, or a
      live MCP session's own in-process env). Use it AS-IS. ``session_id``/
      ``session_token`` are always ``None`` for this action -- the caller
      reads the env directly. Every current producer sets/strips both env
      vars together (see the token-check comment in this function's body
      for why only the token, not "either var", gates this action).
    * ``USE_LEASED`` -- no inherited env, but ``session_id`` resolved to a
      real id AND a FRESH published lease exists for it. ``session_token``
      is the leased token. Bind to it directly; never mint.
    * ``MINT`` -- no inherited env, no fresh lease. ``session_id`` is
      whichever id :func:`nexus.session.resolve_active_session_id` resolved
      (``None`` if nothing resolved) -- callers decide independently what to
      mint for (a specific session id, a generic CLI-dedicated identity, or
      neither). ``session_token`` is always ``None`` for this action.

    In EVERY case, minting/rotating a token is never safe unless the action
    is ``MINT`` -- ``USE_INHERITED`` and ``USE_LEASED`` both mean "a live
    token already exists for a session id we do not necessarily own; use it,
    do not touch it."

    ``@dataclass(frozen=True, slots=True)`` (nexus-1si7z review,
    code-review-expert non-blocking suggestion): replaces the hand-rolled
    ``__slots__`` + manual ``__init__`` with the idiomatic Python 3.12+
    construct; ``repr=False`` keeps the custom ``__repr__`` below (dataclass
    would otherwise generate one that leaks ``session_token`` verbatim).

    NOTE beyond ``repr``: unlike the old hand-rolled class (identity-based
    ``__eq__``/``__hash__``, the ``object`` default), ``@dataclass`` also
    generates VALUE-based ``__eq__``/``__hash__`` here (frozen dataclasses
    are hashable by default) -- two decisions with the same
    action/session_id/session_token now compare equal and hash the same,
    where they did not before. Nothing in this codebase compares, hashes,
    or set/dict-keys a ``T1RoutingDecision`` today (nexus-1si7z review,
    substantive-critic: verified via grep across src/ and tests/), so this
    is a latent, not live, behavior change -- flagged here rather than
    silently left for a future ``decision == other_decision`` to discover
    the switch happened.
    """

    action: T1RoutingAction
    session_id: str | None = None
    session_token: str | None = None

    def __repr__(self) -> str:
        # A local variable instead of the ternary inline in the f-string
        # (nexus-1si7z review, code-review-expert: the prior inline form,
        # `{'<redacted>' if self.session_token else None!r}`, was CORRECT --
        # `!r` binds to the whole ternary, not just the trailing `None` --
        # but subtle enough to misread as leaking the raw token. Spelled out
        # here so there is nothing to misread.)
        redacted = "<redacted>" if self.session_token else None
        return (
            f"T1RoutingDecision(action={self.action!r}, "
            f"session_id={self.session_id!r}, "
            f"session_token={redacted!r})"
        )


def resolve_t1_routing_tiers(config_dir: Path) -> T1RoutingDecision:
    """The shared tier-1/tier-2 T1 session-routing decision (nexus-1si7z).

    Both :func:`get_t1_database` (the bare-CLI/detached-process path) and
    :mod:`nexus.mcp.core`'s ``_t1_lifespan`` Branch 0 (the live MCP
    server path) previously hand-wrote this SAME two-tier check
    independently -- "is there an already-inherited live token? if not, is
    there a fresh published lease for the resolvable session id?" -- kept in
    sync only by cross-referencing comments and a T2 design doc, not by any
    shared code or test that would fail if one drifted from the other. A
    future change to lease semantics (TTL, file format -- see nexus-ngcpo)
    in one caller was not mechanically forced to reach the other. This
    function is the fix: one implementation, called by both.

    Deliberately covers ONLY tiers 1-2 (never mint). Tier 3 (actual minting)
    stays caller-specific on purpose: `get_t1_database()`'s bare-CLI tier 3
    mints a separate, persisted, SHARED "CLI-dedicated" identity, unrelated
    to whatever session id resolves (deliberately -- it must never rotate a
    live MCP session's token it failed to detect a lease for). Branch 0's
    tier 3 mints FOR THE SPECIFIC RESOLVED SESSION ID and takes ownership
    (refresh loop, teardown) -- it never touches the CLI-dedicated identity.
    These are genuinely different actions with different safety properties;
    unifying tier 3 too would blur that distinction rather than clarify it.

    Args:
        config_dir: the nexus config directory to resolve the lease file
            against (``nexus_config_dir()`` in production; a per-test tmp
            dir in tests -- never hand-wave this, a wrong config_dir reads
            a lease that was never published, or misses a real one).

    Returns:
        A :class:`T1RoutingDecision`. See its docstring for the three
        actions and what each field means per action.
    """
    # Require the TOKEN specifically (NX_T1_SESSION), not "either var".
    # Stacked review of the nexus-1si7z extraction (code-review-expert +
    # substantive-critic, independently) caught a real widening here: the
    # pre-extraction Branch 0 check (mcp/core.py) was `NX_T1_SESSION` alone;
    # an earlier draft of this function used "either var" (matching
    # get_t1_database()'s own pre-extraction check), which meant Branch 0
    # would silently short-circuit to USE_INHERITED -- yielding without ever
    # setting a live token -- if only NX_T1_SESSION_ID were set with no
    # NX_T1_SESSION. Every current producer (operators/dispatch.py's
    # _build_dispatch_env, across all three dispatch modes) always sets or
    # strips both together, so this split state is not reachable today --
    # but "not reachable by inspection" is not "structurally prevented",
    # and the id-alone case is objectively BETTER served by falling through
    # to tier 2/3 (self-correct via lease-borrow or mint) than by returning
    # USE_INHERITED for a token that does not actually exist. Narrowing to
    # the token-only check restores Branch 0's original semantics exactly
    # AND improves get_t1_database()'s CLI path for this same edge case
    # (previously: constructed a doomed-to-401 HttpScratchStore with the
    # bare id used as a bogus token; now: self-corrects).
    if bool(os.environ.get("NX_T1_SESSION", "").strip()):
        return T1RoutingDecision(action=T1RoutingAction.USE_INHERITED)

    # Deliberate function-local import, shadowing the module-level binding
    # above: mcp.core's Branch 0 (a caller of this function) has existing
    # tests that monkeypatch `nexus.session.resolve_active_session_id`
    # directly (Python attribute patching, not a name-binding patch) --
    # only a fresh per-call `from nexus.session import ...` picks up that
    # patch; a name bound once at THIS module's own import time would not.
    #
    # This is NOT inconsistent with the module-level import at the top of
    # this file (nexus-1si7z review, substantive-critic Minor finding):
    # T1Database._resolve_session_id uses that module-level binding and is
    # UNAFFECTED by the split, because the one test that patches this name
    # at the `nexus.db.t1` level specifically (not `nexus.session`) targets
    # THAT call site, not this one -- see tests/test_session_resolver.py
    # (the dual monkeypatch.setattr on both `nexus.session.
    # resolve_active_session_id` and `nexus.db.t1.resolve_active_session_id`
    # documents exactly this pre-existing two-import-styles gotcha). Each
    # call site's import style matches which test-patching convention its
    # own callers rely on; this function follows the SAME local-import
    # convention the pre-refactor tier-2 code already used at this exact
    # call site, unchanged by this extraction.
    from nexus.session import resolve_active_session_id  # noqa: PLC0415 — deliberate: must re-resolve per call for test-patch visibility, see comment above

    candidate_id = resolve_active_session_id()
    if candidate_id and candidate_id != "unknown":
        leased_token = read_t1_session_lease(candidate_id, config_dir)
        if leased_token:
            return T1RoutingDecision(
                action=T1RoutingAction.USE_LEASED,
                session_id=candidate_id,
                session_token=leased_token,
            )

    return T1RoutingDecision(
        action=T1RoutingAction.MINT,
        session_id=candidate_id if candidate_id and candidate_id != "unknown" else None,
    )


def mint_t1_session_token(session_id: str, *, context: str) -> dict:
    """Mint a T1 session token, translating any exception into a clean
    RuntimeError. Shared by all three T1 tier-3 mint call sites --
    :func:`get_t1_database`'s CLI-dedicated mint, :meth:`_CliDedicatedScratchStore._remint`,
    and :mod:`nexus.mcp.core`'s Branch 0 session-specific mint (nexus-1si7z
    follow-up: stacked review of the tiers-1-2 extraction independently
    caught that this "call HttpTokenStore().start_session(), wrap the
    exception" mechanic was ALSO duplicated three times, identical modulo
    message wording -- the same "held together by cross-referencing
    comments" problem the tiers-1-2 extraction fixed, one layer deeper).

    Deliberately does NOT own lease-publish, ownership-tracking, or the
    CLI-dedicated-vs-session-specific identity choice -- those stay
    caller-specific, matching :func:`resolve_t1_routing_tiers`'s own
    "unify only the genuinely shared mechanic" scoping. A caller that needs
    extra behavior on failure (Branch 0 additionally logs via structlog and
    appends a Phase-E-specific remedy sentence) catches this function's
    RuntimeError and re-wraps it -- see mcp.core's Branch 0 for the pattern.

    Args:
        session_id: the session id to mint a token for.
        context: short caller-supplied label folded into the RuntimeError
            message VERBATIM -- the template does NOT append its own "mint"
            wording, so ``context`` must already end in the right verb
            (e.g. ``"CLI-dedicated session mint"``,
            ``"CLI-dedicated session re-mint"``, ``"session token mint"``)
            for the message to read the way it did before this extraction.
            (nexus-1si7z follow-up review, both code-review-expert and
            substantive-critic independently: an earlier draft's template
            appended its own trailing " mint failed", which doubled the
            word for the "...re-mint" context -- "T1 CLI-dedicated session
            re-mint mint failed...". Folding the verb into ``context``
            entirely removes that collision class rather than special-casing
            the one caller whose label happened to end in "-mint".)

    Returns:
        The mint response dict (``{"session_token": ..., ...}``).

    Raises:
        RuntimeError: on any mint failure (nexus-c8yvj finding 2:
            ``HttpTokenStore.start_session`` raises ``httpx.HTTPStatusError``
            on a non-2xx, e.g. a bad ``NX_SERVICE_TOKEN`` -- NOT a
            ``RuntimeError``, and would otherwise bypass callers'
            ``RuntimeError``-specific handling and
            ``commands/scratch.py``'s ``_clean_service_errors``, surfacing a
            raw traceback instead of a clean message). Note the deferred
            ``HttpTokenStore`` import below is OUTSIDE this try/except (an
            import-time failure -- e.g. a broken install -- propagates
            untranslated); this matches all three original call sites'
            pre-extraction behavior and is not a new gap.
    """
    from nexus.db.t2.http_token_store import HttpTokenStore  # noqa: PLC0415 — deferred import (rare/branch-local path)

    try:
        # nexus-maf9l: the session mint is a data-path action — on an armed
        # box the static token is mint-locked and the engine rejects it
        # here; the store presents the minted DATA token instead.
        with HttpTokenStore(prefer_data_token=True) as token_store:
            return token_store.start_session(session_id)
    except Exception as exc:  # noqa: BLE001 — clean-error boundary, see docstring
        raise RuntimeError(
            f"T1 {context} failed for session {session_id!r}: {exc}"
        ) from exc


def _lock_guarded_mint_or_borrow(
    session_id: str,
    config_dir: Path,
    *,
    context: str = "stale-lease recovery mint",
    deadline: float | None = None,
    stale_token: str | None = None,
) -> tuple[str, bool, float | None]:
    """Flock-guarded double-check-then-mint-or-borrow (nexus-jwqjm).

    Serializes concurrent stale-lease recoverers for the SAME ``session_id``
    so exactly one racer mints a fresh token while every other racer borrows
    the winner's published lease instead of independently minting a
    competing one. Two competing mints for the same session id is not just
    a one-time race: the server hard-ROTATES the token on every mint (``ON
    CONFLICT (tenant_id, session_id) DO UPDATE``), so two owners each
    periodically refreshing keep invalidating each other's token, producing
    PERSISTENT INTERMITTENT 401 churn for the lifetime of both processes.

    Mirrors :func:`_cli_dedicated_session_id`'s own flock pattern -- a
    blocking exclusive lock on a per-purpose lock file (see
    :func:`_t1_session_mint_lock_path`), released in a ``finally`` even on
    exception. Locked design: T2 ``nexus/design-jwqjm-t1-mint-race-flock.md``.

    Scope of what this closes (substantive-critic finding, round 1 of
    nexus-jwqjm.3): this closes the reported failure mode -- two processes
    independently observing a stale lease at STARTUP and both minting. It
    does NOT extend to :func:`nexus.mcp.core._t1_session_refresh_loop`'s
    own PERIODIC re-mint, which calls the token store directly, unlocked,
    on its own schedule. A structurally similar but much narrower race
    remains there (an owner's very late/delayed refresh colliding with a
    new recoverer's takeover) -- tracked as an accepted residual, not fixed
    by this bead. See nexus-ltwu4.

    Args:
        session_id: the T1 session id to mint or borrow a token for.
        config_dir: the nexus config directory (both the lock file and the
            lease file live here).
        stale_token: a token the caller has just seen the engine reject
            (nexus-k9sec: a borrower whose owner exited). A lease naming
            exactly this token is NOT borrowable, even though it reads as
            fresh: a crashed owner never cleared it, and re-adopting it
            would 401 again. Any OTHER fresh lease is a sibling recoverer's
            and is borrowed as usual, so N recoverers of one departed owner
            still end with exactly one mint.

    Returns:
        ``(token, minted, ttl_seconds)``. ``minted`` is ``True`` only for
        the caller that actually performed the mint; every other
        (borrowing) caller gets ``minted=False``. ``ttl_seconds`` is the
        SAME value used for the publish call on the minting path (never a
        post-hoc re-read of the lease file, which could observe a
        stale/unrelated file if the publish below silently failed --
        code-review-expert Medium finding, round 1) -- ``None`` on the
        borrow path, where no caller may use it (a borrower must never
        start its own refresh task).

    Raises:
        RuntimeError: propagated UNCHANGED from :func:`mint_t1_session_token`
            on a mint failure. The lock is always released first (the
            failure unwinds through this function's own ``finally``).
    """
    make_user_dir(config_dir)
    # Not a daemon-lifecycle election (RDR-149's ServiceRegistry._elect):
    # a one-shot "double-check the lease, mint if still stale" mutex for
    # a single session id, mirroring _cli_dedicated_session_id's own
    # one-shot idempotent lock above -- not a leased-liveness election.
    #
    # nexus-by875 (critic Critical): with a *deadline*, the lock wait is
    # BOUNDED — non-blocking acquire + short poll until the deadline —
    # so a sibling holding the lock through its own slow mint can never
    # wedge this caller past its wall-clock budget. Deadline-less
    # callers (the MCP Branch-0 stale-lease recovery path) keep the
    # original blocking semantics.
    lock_fd = _acquire_t1_mint_lock(session_id, config_dir, deadline=deadline)
    if lock_fd is None:
        raise RuntimeError(
            f"T1 {context}: could not acquire the mint lock "
            "within the wall-clock budget — a sibling process "
            "holds it (T1 service slow/unreachable?); check "
            "`nx doctor` / engine convergence "
            "(budget: NX_T1_CLI_BUDGET_S)"
        )
    try:
        try:
            leased_token = read_t1_session_lease(session_id, config_dir)
            if leased_token and leased_token != stale_token:
                # A concurrent recoverer already won the race and published
                # a fresh lease while we waited for the lock -- borrow it,
                # do not mint a competing token.
                return leased_token, False, None

            if deadline is not None and time.monotonic() >= deadline:
                # nexus-by875: never START the mint leg past the budget —
                # the mint itself is bounded only by its own httpx timeouts.
                raise RuntimeError(
                    f"T1 {context}: wall-clock budget exhausted before the "
                    "mint round trip could start — T1 service "
                    "slow/unreachable; check `nx doctor` / engine "
                    "convergence (budget: NX_T1_CLI_BUDGET_S)"
                )
            minted = mint_t1_session_token(session_id, context=context)
            mint_ttl = float(
                minted.get("expires_in_seconds")
                or _T1_SESSION_LEASE_DEFAULT_TTL_SECONDS
            )
            try:
                publish_t1_session_lease(
                    session_id, minted["session_token"], config_dir,
                    ttl_seconds=mint_ttl,
                )
            except Exception as exc:  # noqa: BLE001 — best-effort publish; must never fail an already-successful mint (mirrors nexus-c8yvj's Branch-0 publish, moved under this lock)
                _log.warning(
                    "t1_session_lease_publish_failed",
                    session_id=session_id, error=str(exc),
                )
            return minted["session_token"], True, mint_ttl
        finally:
            _locking.unlock_fd(lock_fd)
    finally:
        os.close(lock_fd)


#: nexus-by875: elapsed threshold past which a CLI T1 op emits a user-visible
#: slow-path warning (structlog -> stderr on the CLI path).
_T1_CLI_SLOW_NOTICE_SECONDS: float = 5.0


def _t1_cli_op_budget_seconds() -> float:
    """Total wall-clock budget for one CLI T1 invocation (nexus-by875):
    the construction-time mint/borrow (lock wait + mint-leg start) AND the
    per-op self-heal legs are all gated on it. The budget bounds which legs
    may START; an in-flight leg runs to its own httpx timeout, so the true
    worst case is ~budget + one leg's timeout, never a multi-leg stack.

    Env-tunable via ``NX_T1_CLI_BUDGET_S``; read per call so tests and
    operators adjust without process restarts. ``0`` (or negative) means
    "no retry legs ever" — the strictest setting, NOT unlimited. A
    malformed value falls back to the 60s default with a debug log."""
    raw = os.environ.get("NX_T1_CLI_BUDGET_S", "")
    if not raw.strip():
        return 60.0
    try:
        return float(raw)
    except ValueError:
        _log.debug(
            "t1_cli_budget_env_malformed", raw=raw, fallback_s=60.0,
        )
        return 60.0


class _CliDedicatedScratchStore:
    """T1Database-shaped wrapper around ``HttpScratchStore`` for the
    CLI-dedicated session path.

    Self-heals a stale/rotated token (nx_plan_audit MEDIUM finding, design
    history item 4 above): on a 401 (``SESSION_UNAUTHORIZED_MARKER``) from
    the wrapped store, re-mints the dedicated session's token once and
    retries the failed call before propagating. Exactly one retry -- a
    second failure on the same call propagates immediately rather than
    looping.
    """

    def __init__(self, dedicated_id: str, store, config_dir: Path | None = None) -> None:
        self._dedicated_id = dedicated_id
        self._store = store
        self._config_dir = config_dir

    def _remint(self) -> None:
        from nexus.db.http_scratch_store import HttpScratchStore  # noqa: PLC0415 — deferred import (rare/branch-local path)

        minted = mint_t1_session_token(
            self._dedicated_id, context="CLI-dedicated session re-mint"
        )
        # nexus-jc33g: republish the healed token (best-effort) so the NEXT
        # bare-CLI invocation borrows it instead of minting yet again. A
        # deliberate direct mint, NOT _lock_guarded_mint_or_borrow: the
        # published lease at this point is stale-but-unexpired (a sibling
        # rotated the server token), so a borrow would hand back the exact
        # token that just 401ed.
        if self._config_dir is not None:
            try:
                publish_t1_session_lease(
                    self._dedicated_id, minted["session_token"], self._config_dir,
                    ttl_seconds=float(
                        minted.get("expires_in_seconds")
                        or _T1_SESSION_LEASE_DEFAULT_TTL_SECONDS
                    ),
                )
            except Exception as exc:  # noqa: BLE001 — best-effort publish; must never fail an already-successful heal
                _log.warning(
                    "t1_cli_dedicated_lease_republish_failed",
                    session_id=self._dedicated_id, error=str(exc),
                )
        self._store = HttpScratchStore(
            session_id=self._dedicated_id,
            _session_token=minted["session_token"],
        )

    def _call(self, name: str, *args, **kwargs):
        from nexus.db.http_scratch_store import SESSION_UNAUTHORIZED_MARKER  # noqa: PLC0415 — deferred import (rare/branch-local path)

        start = time.monotonic()
        try:
            return getattr(self._store, name)(*args, **kwargs)
        except RuntimeError as exc:
            if SESSION_UNAUTHORIZED_MARKER not in str(exc):
                raise
            # nexus-by875: the mint->op->401->re-mint->retry stack is bounded
            # PER LEG (30s httpx timeouts, single retries) but compounds
            # across legs with zero user-facing signal. Gate every further
            # leg START on the remaining wall-clock budget — once exhausted,
            # stop compounding and surface the remedy instead. (An in-flight
            # leg is bounded by its own httpx timeouts; the budget bounds
            # which legs may start — reviewer H1 re-scope, enforced both
            # before the re-mint AND again before the retry.)
            budget = _t1_cli_op_budget_seconds()
            elapsed = time.monotonic() - start
            if elapsed >= budget:
                raise RuntimeError(
                    f"T1 op {name!r} exceeded its wall-clock budget "
                    f"({elapsed:.1f}s >= {budget:.0f}s) before the "
                    "self-heal retry could run — T1 service slow/unreachable; "
                    "check `nx doctor` / engine convergence "
                    "(budget: NX_T1_CLI_BUDGET_S)"
                ) from exc
            _log.warning(
                "t1_cli_dedicated_session_selfheal",
                session_id=self._dedicated_id,
                op=name,
            )
            self._remint()
            elapsed = time.monotonic() - start
            if elapsed >= budget:
                # The re-mint itself consumed the remaining budget — do not
                # start the retry leg on top of it.
                raise RuntimeError(
                    f"T1 op {name!r} exceeded its wall-clock budget "
                    f"({elapsed:.1f}s >= {budget:.0f}s) after the self-heal "
                    "re-mint — T1 service slow/unreachable; check "
                    "`nx doctor` / engine convergence "
                    "(budget: NX_T1_CLI_BUDGET_S)"
                ) from exc
            # Exactly one retry: a second failure propagates to the caller.
            return getattr(self._store, name)(*args, **kwargs)
        finally:
            elapsed = time.monotonic() - start
            if elapsed >= _T1_CLI_SLOW_NOTICE_SECONDS:
                # nexus-by875: never a silent multi-second grind. structlog
                # renders to stderr on the CLI path, so this IS user-visible
                # without a library-code print().
                _log.warning(
                    "t1_cli_slow",
                    op=name,
                    elapsed_s=round(elapsed, 1),
                    remedy="T1 service slow/unreachable — check `nx doctor` "
                           "/ engine convergence",
                )

    @property
    def session_id(self) -> str:
        return self._store.session_id

    def put(self, *args, **kwargs):
        return self._call("put", *args, **kwargs)

    def get(self, *args, **kwargs):
        return self._call("get", *args, **kwargs)

    def search(self, *args, **kwargs):
        return self._call("search", *args, **kwargs)

    def list_entries(self, *args, **kwargs):
        return self._call("list_entries", *args, **kwargs)

    def flagged_entries(self, *args, **kwargs):
        return self._call("flagged_entries", *args, **kwargs)

    def flag(self, *args, **kwargs):
        return self._call("flag", *args, **kwargs)

    def unflag(self, *args, **kwargs):
        return self._call("unflag", *args, **kwargs)

    def promote(self, *args, **kwargs):
        return self._call("promote", *args, **kwargs)

    def delete(self, *args, **kwargs):
        return self._call("delete", *args, **kwargs)

    def clear(self, *args, **kwargs):
        return self._call("clear", *args, **kwargs)

    def resolve_prefix_candidates(self, *args, **kwargs):
        return self._call("resolve_prefix_candidates", *args, **kwargs)


# ── Factory ───────────────────────────────────────────────────────────────────


def get_t1_database(
    session_id: str | None = None,
    client=None,
) -> "T1Database":
    """Return the authoritative T1 scratch store for this process.

    RDR-152 bead nexus-gmiaf.13 routing seam, extended by nexus-rn3wo.1 and
    nexus-c8yvj:

    * ``NX_STORAGE_BACKEND_T1=service`` (or global ``NX_STORAGE_BACKEND=service``,
      now the hard default -- see :mod:`nexus.db.storage_mode`):
        - Inherited live MCP session (``NX_T1_SESSION`` / ``NX_T1_SESSION_ID``
          set in env) → :class:`~nexus.db.http_scratch_store.HttpScratchStore`
          directly, unchanged from before.
        - No inherited session, but ``resolve_active_session_id()`` resolves
          a real id AND that live MCP session published a lease (nexus-c8yvj:
          :mod:`nexus.mcp.core`'s ``_t1_lifespan`` Branch 0 writes one
          right after its own mint) → :class:`~nexus.db.http_scratch_store.HttpScratchStore`
          bound to that SAME session/token, read via :func:`read_t1_session_lease`.
          Never mints/rotates -- this is how a detached process (the
          SessionEnd hook) reaches the live MCP session's T1 data.
        - No inherited session and no lease, and the resolved (if any)
          session id was **explicit** (``NX_SESSION_ID`` or
          ``CLAUDE_CODE_SESSION_ID`` env -- see
          :func:`nexus.session.resolve_explicit_session_id`) → raises
          :class:`T1ServerNotFoundError` (nexus-f7xyq). A caller naming a
          specific session with no usable lease for it must never be
          silently handed a DIFFERENT session's shared scope. Escape hatch
          (nexus-6a19f): ``NX_T1_ALLOW_SHARED_FALLBACK=1`` opts a caller
          back into the pre-fix shared CLI-dedicated fallback for THIS
          branch only (a structlog WARNING is emitted either way) --
          for established consumers (the bd-close gate, deleted at cleanup
          step A2, was one) that
          intentionally read the shared scope's cross-cutting markers under
          a forced ``NX_SESSION_ID``. Never consulted by
          :func:`resolve_t1_routing_tiers`, the MCP lifespan, or
          :func:`nexus.hooks.session_end_flush` (which forces it off for
          its own call -- the escape hatch is for marker reads/writes,
          never for ``session_end_flush``'s scope-``clear()``).
        - No inherited session, no lease, and no explicit session id (the
          genuinely-bare case -- including when a session id happens to
          resolve only via the machine-wide ``current_session`` file) →
          mints a CLI-dedicated, persisted session id (see
          :func:`_cli_dedicated_session_id`) and returns a
          :class:`_CliDedicatedScratchStore` (self-healing wrapper).
    * ``NX_T1_ISOLATED`` set (any truthy value) → raises
      :class:`T1IsolatedLegRetiredError` (nexus-4lkmz: T1 is PG-only, the
      isolated in-process leg is deleted, there is no opt-out). The
      ``=sqlite`` opt-out that used to route here as well hard-errors too
      (RDR-158 P3, nexus-7bomn). This check is FIRST, ahead of every
      branch above (including the explicit-session fail-loud gate) —
      mirrors the pre-retirement isolation-always-wins position, now as
      a hard failure instead of a silent redirect.

    The ``session_id`` and ``client`` arguments are accepted for backward
    compatibility but are now always unused no-ops: the only production
    path this factory ever returns from is the service branch, whose
    session_id is sourced from ``NX_T1_SESSION``/``NX_T1_SESSION_ID`` env,
    a published lease for a resolvable session id, or the CLI-dedicated
    cache file, in that order. Construct ``T1Database(session_id=...,
    client=...)`` directly for test injection instead.

    Returns a ``T1Database``-shaped object: callers use ``put``, ``get``,
    ``search``, ``list_entries``, ``flagged_entries``, ``flag``, ``unflag``,
    ``promote``, ``delete``, ``clear``, ``resolve_prefix_candidates``, and
    the ``session_id`` property.  All methods are available on every path.
    """
    from nexus.db.storage_mode import storage_backend_for  # noqa: PLC0415 — deliberate function-local import (factory-time env validation)

    # nexus-4lkmz: isolation is checked FIRST, ahead of every backend-routing
    # branch below — mirroring the pre-retirement position where
    # NX_T1_ISOLATED=1 always won (nexus-h8rf6). It now hard-fails instead of
    # silently redirecting to an in-process store; there is no opt-out.
    _raise_if_t1_isolated_requested()

    # RDR-158 P3 (nexus-7bomn): validation only — the =sqlite opt-out arm
    # (T1Database at the tail of this factory) died with the opt-out; a
    # stale NX_STORAGE_BACKEND[_T1]=sqlite export hard-errors here with the
    # stranded-install redirect instead of being silently ignored.
    storage_backend_for("t1")
    from nexus.db.http_scratch_store import HttpScratchStore  # noqa: PLC0415 — rare/branch-local import (SERVICE backend path only)

    from nexus.config import nexus_config_dir  # noqa: PLC0415 — rare/branch-local import (CLI-dedicated / lease path only)

    config_dir = nexus_config_dir()

    # nexus-1si7z: tiers 1-2 (inherited-wins, then borrow-a-fresh-lease)
    # are the SAME decision Branch 0 (mcp.core._t1_lifespan) makes
    # -- both now call the ONE shared implementation so they cannot
    # silently diverge again. See resolve_t1_routing_tiers's docstring
    # for the full "why one function, why not tier 3 too" reasoning.
    decision = resolve_t1_routing_tiers(config_dir)
    if decision.action == T1RoutingAction.USE_INHERITED:
        return HttpScratchStore()  # type: ignore[return-value]
    if decision.action == T1RoutingAction.USE_LEASED:
        return HttpScratchStore(  # type: ignore[return-value]
            session_id=decision.session_id, _session_token=decision.session_token
        )

    # nexus-f7xyq: an EXPLICIT session id (NX_SESSION_ID or
    # CLAUDE_CODE_SESSION_ID env) with no usable lease -- decision.action
    # == MINT covers BOTH "no lease was ever published" and "one was
    # published but read_t1_session_lease found it past its TTL" (the
    # freshness check above already collapses both to "absent", see
    # nexus-ngcpo) -- must FAIL LOUD rather than silently borrow the
    # shared CLI-dedicated identity below. Probe-proven 2026-08-03:
    # ``NX_SESSION_ID=<any-uuid-with-no-live-lease> nx scratch list``
    # returned the SAME shared entries for every such uuid, never scoping
    # to the named session and never erroring -- a session-isolation
    # violation this module's own comments (nexus-c8yvj, above) already
    # treat as security-relevant on the MCP side. The genuinely-bare case
    # (neither env var set -- including when a session id happens to
    # resolve via the machine-wide current_session file, tier 4 of
    # resolve_active_session_id's chain) is UNCHANGED: it is not making an
    # explicit-session claim, so it keeps falling through to the shared
    # CLI-dedicated identity below exactly as before.
    from nexus.session import resolve_explicit_session_id  # noqa: PLC0415 — deliberate: mirrors resolve_t1_routing_tiers's own per-call re-import for test-patch visibility, see that function's comment

    explicit_session_id = resolve_explicit_session_id()
    if explicit_session_id:
        # nexus-6a19f (round-1 critique CRITICAL fix): CLAUDE_CODE_SESSION_ID
        # is AMBIENT -- Claude Code stamps it on every subprocess regardless
        # of whether the CURRENT transcript's MCP server ever published a T1
        # lease for that exact id (the MCP process is frozen-at-spawn; a
        # detached CLI/hook invocation resolves the CURRENT transcript id --
        # they diverge routinely, not as a rare edge case). Some established
        # consumers (the bd-close gate, deleted at cleanup step A2)
        # deliberately exported NX_SESSION_ID to reach the shared CLI-dedicated
        # scope where cross-cutting markers (e.g. review-completed) live, and
        # were written against the PRE-f7xyq fallback behavior. Narrowing
        # "explicit" further would not help -- the hook sets NX_SESSION_ID
        # itself. NX_T1_ALLOW_SHARED_FALLBACK=1 is the surgical escape hatch:
        # checked ONLY in this branch (never in resolve_t1_routing_tiers, the
        # MCP lifespan, or the isolation check above), it restores the
        # pre-fix shared-scope read/write behavior for a caller that
        # explicitly opts in, while a structlog WARNING keeps the substitution
        # observable. Unset (the default for every other caller, including
        # `nx scratch` run interactively) keeps the new fail-loud contract.
        if os.environ.get("NX_T1_ALLOW_SHARED_FALLBACK") == "1":
            _log.warning(
                "t1_shared_scope_fallback",
                session_id=explicit_session_id,
                msg=(
                    "NX_T1_ALLOW_SHARED_FALLBACK=1 set; no usable lease for "
                    "this session id, so reads/writes route to the shared "
                    "CLI-dedicated scope instead of the named session"
                ),
            )
        else:
            _log.warning(
                "t1_explicit_session_no_usable_lease",
                session_id=explicit_session_id,
            )
            raise T1ServerNotFoundError(
                f"lease for {explicit_session_id!r} missing or expired; "
                "predecessor scopes are readable only while their lease is fresh"
            )

    # nexus-rn3wo.1: bare CLI, no inherited live MCP session, and no
    # published lease for a resolvable session id either
    # (decision.action == MINT). Mint (or reuse) the CLI-dedicated
    # persisted session id and self-heal on a rotated-token 401 from a
    # racing sibling bare-CLI invocation. Deliberately IGNORES
    # decision.session_id here -- the CLI-dedicated identity is a
    # separate, generic, shared-across-bare-invocations identity, never
    # tied to whatever (if anything) resolve_active_session_id() found;
    # see resolve_t1_routing_tiers's docstring for why tier 3 stays
    # caller-specific rather than unified too. (The explicit-session-id
    # case above has already been carved out and fails loud instead of
    # reaching here.)
    dedicated_id = _cli_dedicated_session_id(config_dir)
    # nexus-jc33g: the dedicated-id file gave cross-invocation id
    # continuity, but the TOKEN was re-minted unconditionally on every
    # fresh bare-CLI process — a full extra round trip preceding every
    # op (roughly DOUBLING the measured per-op latency). The token now
    # rides the same published-lease mechanism the live-MCP sessions
    # use (freshness-checked per nexus-ngcpo; 0600 atomic publish), so
    # a fresh invocation borrows a still-fresh cached token and only
    # mints when the cache is absent/expired — serialized under the
    # per-id flock so racing bare-CLI starts converge on ONE mint
    # instead of rotating each other (the CLI-vs-CLI churn the 401
    # self-heal below existed to mop up).
    # nexus-by875 (critic Critical): the construction-time mint/borrow is
    # part of "the whole op" — it gets the same wall-clock deadline the
    # per-op legs honor, bounding the lock wait and gating the mint-leg
    # start. An in-flight leg still runs to its own httpx timeout; the
    # budget bounds which legs may START.
    deadline = time.monotonic() + _t1_cli_op_budget_seconds()
    token, _minted, _ttl = _lock_guarded_mint_or_borrow(
        dedicated_id, config_dir, context="CLI-dedicated session mint",
        deadline=deadline,
    )
    store = HttpScratchStore(session_id=dedicated_id, _session_token=token)
    return _CliDedicatedScratchStore(dedicated_id, store, config_dir)  # type: ignore[return-value]

