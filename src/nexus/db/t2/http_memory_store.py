# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""HttpMemoryStore — thin HTTP client over the RDR-152 Java memory service.

Drop-in replacement for :class:`~nexus.db.t2.memory_store.MemoryStore`.
Activated by setting ``NX_STORAGE_BACKEND=service`` (or
``NX_STORAGE_BACKEND_MEMORY=service``).

Config:
    NX_SERVICE_HOST  — service host (default: 127.0.0.1)
    NX_SERVICE_PORT  — service port (required; raises if missing)
    NX_SERVICE_TOKEN — bearer token (required; raises if missing)

All methods send ``Authorization: Bearer <token>`` and
``X-Nexus-Tenant: default`` (``DEFAULT_TENANT``) on every request.

Server-side vs client-composed methods:

Server-side (all storage/SQL logic runs on the Java service):
    put, put_or_merge, get, resolve_title, search, list_entries,
    get_projects_with_prefix, search_glob, search_by_tag, get_all,
    delete, expire, merge_memories, flag_stale_memories,
    reap, restore, list_quarantined, insert_summary, list_summaries (RDR-207)

    put_or_merge is server-side (POST /v1/memory/put_or_merge):
    the Jaccard scan + conditional merge-or-upsert runs atomically
    in a single Java transaction.  Moving it server-side eliminates
    the TOCTOU window of the former client-composed path and ensures
    that Phase-2 stores inherit the correct pattern.

Client-composed (pure-Python logic over server-side data):
    find_overlapping_memories — Jaccard computation is Python;
        the underlying data is fetched via get_all (server-side).
        Kept client-composed because it is a pure read; no atomicity
        requirement.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
import structlog

# ── Constants ──────────────────────────────────────────────────────────────────

_log = structlog.get_logger(__name__)

#: Default tenant matching TenantConstants.DEFAULT_TENANT in the Java service.
DEFAULT_TENANT: str = "default"

#: Prefix of the T2 project a seat keeps its own notes in (RDR-253): ``identity/<id>``.
IDENTITY_PROJECT_PREFIX: str = "identity/"


def identity_project(identity_id: str) -> str:
    """The T2 project of one identity's own notes. Keyed by the identity id, never by a name, so a rename moves nothing."""
    return f"{IDENTITY_PROJECT_PREFIX}{identity_id}"


def _check_identity_notes_write(project: str) -> None:
    """Refuse a write to ``identity/<id>`` unless the caller is that seat (RDR-253 Step 6 part 3, nexus-hczdo;
    :mod:`nexus.identity.notes`). Costs nothing for any other project. Called by every project-keyed write: ``put``,
    ``put_or_merge``, ``put_replacing``, ``import_entry``, ``import_entries_batch``, ``delete`` by project and title,
    ``insert_summary``. The id-keyed paths (``delete`` by id, ``merge_memories``, ``restore``) are NOT covered."""
    if project.startswith(IDENTITY_PROJECT_PREFIX):
        from nexus.identity.notes import check_write  # noqa: PLC0415 — deferred: only an identity project pays

        check_write(project)


def _announce_board_write(project: str, title: str, content: str) -> None:
    """A landed threads-board write may carry a blocking ask the user asked to be told about
    (:mod:`nexus.hooks.ask_notify`; off unless ``ask_notify_url`` is set). Costs nothing for any other project. Called by
    ``put``, ``put_replacing``, ``put_or_merge`` and ``merge_memories``; imports and restores are not announced."""
    if project != "threads":
        return
    try:
        from nexus.hooks.ask_notify import board_written  # noqa: PLC0415 — deferred: only a board write pays

        board_written(project, title, content)
    except Exception as exc:  # noqa: BLE001 — the write already landed; a notifier never turns it into a failure
        _log.warning("ask_notify_hook_failed", entry=title, error=f"{type(exc).__name__}: {exc}")


#: Stopwords shared with MemoryStore for Jaccard overlap computation.
_STOPWORDS: frozenset[str] = frozenset({
    "the", "a", "an", "in", "of", "for", "to", "and", "or", "is", "are", "was",
    "it", "that", "this", "with", "on", "at", "by", "from", "as", "be", "not",
})

#: All-pairs threshold: projects with ≤ this many entries get full-recall Jaccard.
_ALL_PAIRS_MAX_ENTRIES = 1000

#: The engine clamps a ``/v1/memory/search`` page at this many rows (as ``/v1/memory/list`` clamps its
#: own, a7adca21b); :meth:`HttpMemoryStore.search_page`'s old-engine fallback cuts at the same size.
SEARCH_PAGE_LIMIT_CEILING: int = 10_000


# RDR-152 nexus-fjwxh: env-only resolution replaced by the centralized
# resolver (env halves -> ServiceRegistry lease -> fail loud), so the
# T2 service-mode default works wherever the supervisor is running.
# nexus-bikit.4: construction, credential/endpoint refresh-on-401, and the
# HTTP transport itself (_post/_get/_delete) are now inherited wholesale
# from RefreshableHttpStoreMixin — HttpMemoryStore no longer bakes a
# ``self._headers`` dict or a ``httpx.Client(base_url=..., headers=...)``
# at construction time, which is what let a rotated bearer or a
# supervisor-restart port change go silently stale for the life of the
# instance. See ``nx memory get -p nexus -t design-bikit-refreshable-http-store-mixin.md``.
from nexus.db.t2._attribution import resolve_attribution
from nexus.db.t2._raw_handle_guard import RawHandleGuardMixin
from nexus.db.t2._refreshable_client import RefreshableHttpStoreMixin
from nexus.db.t2_reads import RDR_STATUS_TITLE


# ── HttpMemoryStore ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class MemoryExpireResult:
    """What one ``expire()`` sweep did (RDR-207 Phase 1, bead nexus-l3yuc.9).

    ``deleted_ids`` is empty from engine-service RDR-207 Phase 1 on and is
    kept for the response shape; ``quarantined_ids`` names the rows the sweep
    hid. ``swept`` is the count callers that only ever wanted "how many rows
    left view" read.
    """

    deleted_ids: list[int] = field(default_factory=list)
    quarantined_ids: list[int] = field(default_factory=list)

    @property
    def swept(self) -> int:
        return len(self.deleted_ids) + len(self.quarantined_ids)

    def describe(self, prefix: str = "") -> str:
        """One sentence for the user, worded off which list is non-empty.

        An engine older than RDR-207 still deletes on expiry and reports it
        in ``deleted_ids``. Calling that a quarantine would tell the user the
        rows are recoverable when they are gone, which is RDR-207's Gap 2.
        """
        def _n(count: int) -> str:
            return f"{count} {prefix}{'entry' if count == 1 else 'entries'}"

        if not self.deleted_ids:
            return f"Quarantined {_n(len(self.quarantined_ids))}."
        deleted = (
            f"Deleted {_n(len(self.deleted_ids))} (this engine predates RDR-207 "
            "quarantine, so expiry deleted them)"
        )
        if self.quarantined_ids:
            return f"{deleted}; quarantined {len(self.quarantined_ids)}."
        return f"{deleted}."


def with_lineage_line(content: str, replaces: str) -> str:
    """Return *content* ending with the line ``replaces: <old title>`` (RDR-238).

    Deterministic, and idempotent: content whose last line already is that line is
    returned unchanged (a trailing newline after it included). Otherwise the line
    is appended after the content as given, with one ``\n`` inserted unless the
    content is empty or already ends with a newline. Nothing is stripped, so the
    stored content equals what was sent and the writer's own text is untouched.
    """
    line = f"replaces: {replaces}"
    body = content.rstrip("\n")
    if body == line or body.endswith("\n" + line):
        return content
    if not content or content.endswith("\n"):
        return content + line
    return content + "\n" + line


@dataclass(frozen=True)
class ReplacePutResult:
    """What a replacing put did (RDR-238 P1 S2): the new row and the quarantined one.

    ``sent_content`` is the content actually posted, lineage line included;
    ``_verify_t2_write_landed`` compares the re-read row against it, not against
    the writer's argument (K1). ``replaced_id``, ``replaced_title`` and
    ``replaced_content`` are the engine's echo of the row it quarantined (nexus-ov3zi):
    the row is hidden from every read, kept by ``reap``, and ``restore(replaced_id)``
    (``nx memory restore <id>``) brings it back.
    """

    id: int
    sent_content: str
    replaced_id: int
    replaced_title: str
    replaced_content: str


def quarantined_row_hint(row: dict[str, Any]) -> str:
    """One line saying why a title that reads as not found is quarantined, and the way back.

    ``row`` is a ``list_quarantined`` / ``find_quarantined`` record. A quarantined row
    with ``ttl`` None can only be one a replace quarantined (expiry stamps only rows
    that have a ttl), so it is never reaped; one that still has its ``ttl`` expired,
    and ``nx memory reap`` deletes it once a rollup has marked it.
    """
    name = f"{row['project']}/{row['title']}"
    if row.get("ttl") is None:
        why = "replaced by a later put; it is kept for good (never reaped)"
    else:
        why = "expired (past its TTL); `nx memory reap` deletes it once a rollup has marked it"
    return (
        f"{name} is quarantined, not deleted (id {row['id']}), {why}. "
        f"Bring it back with: nx memory restore {row['id']}"
    )


class ReplacesEchoMissingError(RuntimeError):
    """A put that sent ``replaces`` got no echo: the engine does not know the field."""

    def __init__(self, project: str, title: str, replaces: str) -> None:
        super().__init__(
            f"the engine lacks replaces: it answered without the replaced_id, replaced_title and "
            f"replaced_content echo. The new row {project}/{title} WAS written; the old "
            f"row {project}/{replaces} may still be alive (an engine with no replaces ignores the "
            f"field and leaves it; an engine built before quarantine replaced it without an id). "
            f"Check with memory_get. Upgrade the engine, then delete "
            f"{project}/{replaces} by hand if it is alive and should go."
        )


class ReplacesOutcomeUnknownError(RuntimeError):
    """The response to a replacing put was lost: the replace may or may not have landed."""

    def __init__(self, project: str, title: str, replaces: str) -> None:
        super().__init__(
            f"the outcome of the replace is unknown: the request to replace "
            f"{project}/{replaces} with {project}/{title} got no usable answer. A replacing "
            f"put is never retried. Check with memory_get whether {project}/{title} exists "
            f"and {project}/{replaces} is gone from reads; if {project}/{replaces} is still there, put again. "
            f"If {project}/{title} is present and {project}/{replaces} is gone from reads, the replace "
            f"landed and the old row is quarantined, not deleted: `nx memory list --quarantined` shows "
            f"its id and `nx memory restore <id>` brings it back. Its id was in the lost response."
        )


#: Gateway statuses that mean "the answer was lost", not "the engine refused".
_GATEWAY_LOST_STATUSES = frozenset({502, 503, 504})


class HttpMemoryStore(RawHandleGuardMixin, RefreshableHttpStoreMixin):
    """MemoryStore drop-in that delegates to the RDR-152 Java HTTP service.

    Uses a keep-alive :class:`httpx.Client` connection pool via
    :class:`~nexus.db.t2._refreshable_client.RefreshableHttpStoreMixin`,
    which resolves ``NX_SERVICE_HOST``, ``NX_SERVICE_PORT``, and
    ``NX_SERVICE_TOKEN`` (or a managed ``service_url``/``service_token``)
    fresh on construction AND self-heals (re-resolve + retry once) on a
    401 or a connection-refused/reset — see the mixin's own docstring for
    the full resolution order. ``__init__`` is inherited unchanged (this
    class's constructor signature — ``(base_url=None, tenant=DEFAULT_TENANT,
    *, _token=None)`` — matches the mixin's pinned contract exactly, so no
    override is needed).

    Args:
        base_url: Optional override for the service base URL
            (``http://<host>:<port>``).  When supplied without ``_token``,
            only the token half is re-resolved (host/port need not also be
            independently resolvable).
        tenant:   Tenant to stamp on every request (default: ``DEFAULT_TENANT``).
    """

    # ── Write ──────────────────────────────────────────────────────────────────

    def put(
        self,
        project: str,
        title: str,
        content: str,
        tags: str = "",
        ttl: int | None = None,  # nexus-473mx: omission means permanent
        agent: str | None = None,
        session: str | None = None,
    ) -> int:
        """Upsert a memory entry. Returns the row id.

        The ``agent`` / ``session`` fallback chain is applied HERE, not left
        to the engine: it resolves from the CLIENT's process env
        (``NX_AGENT``) and the client's session resolver, neither of which
        the service can see. The session resolves through
        ``resolve_session_id``: a process with no session env and no Claude
        ancestor's token file labels its rows NULL (nexus-d8yul). Omitting the chain silently returned
        both columns to NULL in service mode, undoing nexus-9clx — see
        :mod:`nexus.db.t2._attribution`.
        """
        _check_identity_notes_write(project)
        agent, session = resolve_attribution(agent, session)
        payload: dict[str, Any] = {
            "project": project,
            "title": title,
            "content": content,
            "tags": tags or "",
            "ttl": ttl,
        }
        if agent is not None:
            payload["agent"] = agent
        if session is not None:
            payload["session"] = session

        resp = self._post("/v1/memory/put", payload)
        row_id = int(resp["id"])
        _announce_board_write(project, title, content)
        return row_id

    def put_replacing(
        self,
        project: str,
        title: str,
        content: str,
        replaces: str,
        tags: str = "",
        ttl: int | None = None,
        agent: str | None = None,
        session: str | None = None,
    ) -> ReplacePutResult:
        """Write ``title`` and quarantine the row titled ``replaces`` in one engine
        transaction (RDR-238 Technical Design 1; quarantine, not delete: nexus-ov3zi).
        Returns a :class:`ReplacePutResult`.

        Kept apart from :meth:`put` so a plain put still returns the row id.

        * ``replaces`` is an exact title in the same project, never an id. The line
          ``replaces: <title>`` becomes the content's last line (:func:`with_lineage_line`).
        * K5: the post is ``idempotent=False``. Under the retrying post a lost
          response followed by a retry finds the target already quarantined and is
          refused, so the writer would see a refusal for a replace that landed.
          A lost response raises :class:`ReplacesOutcomeUnknownError` instead.
        * An engine refusal (missing, quarantined, audit-record target; the row
          itself) is a definitive ``httpx.HTTPStatusError``: nothing was written.
        * A response without the echo raises :class:`ReplacesEchoMissingError`:
          an engine without ``replaces`` ignores the field and has already
          written the new row.
        """
        if not replaces or not replaces.strip():
            raise ValueError("replaces must name the exact title of the row to replace.")
        _check_identity_notes_write(project)
        sent = with_lineage_line(content, replaces)
        agent, session = resolve_attribution(agent, session)
        payload: dict[str, Any] = {
            "project": project,
            "title": title,
            "content": sent,
            "tags": tags or "",
            "ttl": ttl,
            "replaces": replaces,
        }
        if agent is not None:
            payload["agent"] = agent
        if session is not None:
            payload["session"] = session

        try:
            resp = self._post("/v1/memory/put", payload, idempotent=False)
        except httpx.TransportError as exc:
            raise ReplacesOutcomeUnknownError(project, title, replaces) from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in _GATEWAY_LOST_STATUSES:
                raise ReplacesOutcomeUnknownError(project, title, replaces) from exc
            raise

        echo_id = resp.get("replaced_id")
        echo_title = resp.get("replaced_title")
        echo_content = resp.get("replaced_content")
        if echo_id is None or echo_title is None or echo_content is None:
            raise ReplacesEchoMissingError(project, title, replaces)
        _announce_board_write(project, title, sent)
        return ReplacePutResult(
            id=int(resp["id"]),
            sent_content=sent,
            replaced_id=int(echo_id),
            replaced_title=str(echo_title),
            replaced_content=str(echo_content),
        )

    def import_entry(
        self,
        project: str,
        title: str,
        content: str,
        timestamp: str,
        tags: str = "",
        ttl: int | None = None,
        agent: str | None = None,
        session: str | None = None,
        access_count: int = 0,
        last_accessed: str | None = None,
        chosen_count: int | None = None,
        chosen_at: str | None = None,
    ) -> int:
        """Fidelity-preserving ETL import (bead nexus-gmiaf.8, RDR-152 P1.8).

        Unlike :meth:`put` (which routes through ``/v1/memory/put`` and
        lets the Java service stamp ``timestamp=now()``), this method calls
        ``POST /v1/memory/import`` which writes ``timestamp``,
        ``access_count``, and ``last_accessed`` **verbatim** from the
        source row.  This is the correct path for any ETL that must
        preserve event-time (e.g. the telemetry store .12, where
        ``timestamp`` IS the event-time).

        The Java side uses ``ON CONFLICT (tenant_id, project, title)
        DO UPDATE SET … = EXCLUDED.*`` so re-runs are idempotent and
        content changes in the source propagate on the next run, while
        source ``timestamp`` / ``access_count`` are preserved.

        Args:
            project:       Project namespace.
            title:         Entry title (unique within project).
            content:       Entry body.
            timestamp:     ISO-8601 UTC string, e.g. ``"2026-05-15T08:30:00Z"``.
            tags:          Comma-separated tag string (default ``""``).
            ttl:           Time-to-live in days (``None`` for permanent).
            agent:         Optional agent attribution.
            session:       Optional session id.
            access_count:  Source access count (default 0).
            last_accessed: ISO-8601 UTC string or ``None``
                           (``None`` means never accessed — stored as SQL NULL).
            chosen_count:  Source chosen count (RDR-271). ``None`` (default)
                           sends neither this nor *chosen_at*, so the engine
                           keeps the stored pair; a number is written verbatim.
            chosen_at:     ISO-8601 UTC string of the last chosen read, sent
                           as JSON null when ``None``. Needs *chosen_count*:
                           without one it raises ``ValueError``.

        Returns:
            The Postgres row id (BIGSERIAL, always positive).
        """
        _check_identity_notes_write(project)
        _check_chosen_pair(chosen_count, chosen_at)
        payload: dict[str, Any] = {
            "project":      project,
            "title":        title,
            "content":      content,
            "tags":         tags or "",
            "ttl":          ttl,
            "timestamp":    timestamp,
            "access_count": access_count,
        }
        if agent is not None:
            payload["agent"] = agent
        if session is not None:
            payload["session"] = session
        if last_accessed is not None:
            payload["last_accessed"] = last_accessed
        if chosen_count is not None:
            payload["chosen_count"] = chosen_count
            payload["chosen_at"] = chosen_at

        resp = self._post("/v1/memory/import", payload)
        return int(resp["id"])

    @staticmethod
    def build_import_row(
        project: str,
        title: str,
        content: str,
        timestamp: str,
        tags: str = "",
        ttl: int | None = None,
        agent: str | None = None,
        session: str | None = None,
        access_count: int = 0,
        last_accessed: str | None = None,
        chosen_count: int | None = None,
        chosen_at: str | None = None,
    ) -> dict[str, Any]:
        """Build one ``import_entries_batch`` row dict (same field shape as
        :meth:`import_entry`'s payload). Optional fields omitted when ``None``;
        a row with no *chosen_count* carries neither chosen key, so the engine
        keeps the stored pair (see :meth:`import_entry`)."""
        _check_chosen_pair(chosen_count, chosen_at)
        row: dict[str, Any] = {
            "project": project, "title": title, "content": content,
            "tags": tags or "", "ttl": ttl, "timestamp": timestamp,
            "access_count": access_count,
        }
        if agent is not None:
            row["agent"] = agent
        if session is not None:
            row["session"] = session
        if last_accessed is not None:
            row["last_accessed"] = last_accessed
        if chosen_count is not None:
            row["chosen_count"] = chosen_count
            row["chosen_at"] = chosen_at
        return row

    def import_entries_batch(self, rows: list[dict[str, Any]]) -> int:
        """RDR-176 P3 (bead nexus-t9rmg.18): fidelity-preserving BULK import.

        POSTs all *rows* (built via :meth:`build_import_row`) to
        ``/v1/memory/import_batch`` in ONE request — the service lands them in a
        single multi-row INSERT under one tenant transaction. Collapses an
        N-row migration leg from N round-trips to ceil(N/batch). The caller is
        responsible for keeping each batch within the per-write quota (≤300).
        Returns the number of rows imported. An empty list is a no-op.
        """
        if not rows:
            return 0
        for row_project in sorted({str(r.get("project", "")) for r in rows}):    # one refused row sends none of them
            _check_identity_notes_write(row_project)
        resp = self._post("/v1/memory/import_batch", {"rows": rows})
        return int(resp.get("imported", 0))

    # ── Read ───────────────────────────────────────────────────────────────────

    def get(
        self,
        project: str | None = None,
        title: str | None = None,
        id: int | None = None,
        *,
        chosen: bool = False,
        timeout: float | None = None,
        retry_read_timeout: bool = True,
    ) -> dict[str, Any] | None:
        """Retrieve a single entry by (project, title) or by numeric ID.

        ``chosen`` (RDR-271): ``True`` marks the read as a person's pick and
        the engine also counts it in ``chosen_count`` / ``chosen_at``. It is
        sent as ``chosen=true`` only then; ``False`` sends no parameter, so
        the request is the one an older engine already answers (it ignores
        a parameter it does not know).

        ``timeout`` (nexus-8t9w8 fold-in): the same optional per-request
        override ``_get``/``_post`` have carried since nexus-y9t08/
        nexus-m20mf -- ``None`` (default) rides the client-wide default
        unchanged. Added so a bounded caller issuing several calls
        against a SHARED wall-clock budget (``t2_prefix_scan``'s
        per-namespace snippet fetch loop) can shrink each individual
        call's timeout to what is actually left of that budget, rather
        than every call independently risking the full client-wide
        timeout regardless of how much of the budget prior calls in the
        same loop already spent.

        ``retry_read_timeout`` (nexus-8t9w8 fold-in): see ``_get``'s own
        docstring. Default ``True`` (unchanged behavior); a caller
        passing a shrinking budget-clamp as *timeout* should also pass
        ``False`` here, or a timed-out call gets retried with the SAME
        clamp, silently doubling the wait.
        """
        if id is not None:
            params: dict[str, Any] = {"id": id}
        elif project is not None and title is not None:
            params = {"project": project, "title": title}
        else:
            raise ValueError("Provide either id or both project and title.")
        if chosen:
            params["chosen"] = "true"

        # The mixin's _get raises httpx.HTTPStatusError on ANY non-2xx
        # (including 404 — self-heal retry only applies to 401/connection
        # errors, per _is_retryable_endpoint_error, so a genuine 404
        # propagates immediately). get()'s contract is "not found -> None",
        # not an exception, so catch specifically the 404 case here and
        # re-raise anything else untouched.
        try:
            resp = self._get(
                "/v1/memory/get",
                params=params,
                timeout=timeout,
                retry_read_timeout=retry_read_timeout,
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return None
            raise
        return _normalize(resp)

    def resolve_title(
        self,
        project: str,
        title: str,
        *,
        chosen: bool = False,
        timeout: float | None = None,
        retry_read_timeout: bool = True,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Exact-then-prefix title resolution.

        ``chosen``: see :meth:`get` (the engine counts only the resolved entry).

        Returns ``(entry, [])`` on unique match,
        ``(None, candidates)`` on multiple prefix matches,
        ``(None, [])`` when nothing matches.

        ``timeout``/``retry_read_timeout``: see :meth:`get`'s identical
        parameters (``None``/``True`` ride the client defaults unchanged).
        """
        params = {"project": project, "title": title}
        if chosen:
            params["chosen"] = "true"
        data = self._get(
            "/v1/memory/resolve",
            params=params,
            timeout=timeout,
            retry_read_timeout=retry_read_timeout,
        )
        entry = _normalize(data.get("entry")) if data.get("entry") is not None else None
        candidates = [_normalize(c) for c in (data.get("candidates") or [])]
        return entry, candidates

    def search(
        self,
        query: str,
        project: str | None = None,
        access: str = "track",
        *,
        timeout: float | None = None,
        retry_read_timeout: bool = True,
    ) -> list[dict[str, Any]]:
        """FTS search. Returns rows ordered by relevance.

        Args:
            query:   Search query (sanitized server-side by plainto_tsquery).
            project: Optional project filter.
            access:  Access tracking policy: ``"track"`` (default) increments
                     access_count on returned rows; ``"silent"`` skips it
                     (for internal consolidation scans).
            timeout: Per-request override, see :meth:`get`'s identical
                     parameter (``None`` rides the client default).
            retry_read_timeout: see :meth:`get` (default ``True``, unchanged).

        Raises:
            ValueError: the query has no searchable terms — e.g. every word
                is an English stopword (``"and"``, bare ``"NOT"``) or the
                query is punctuation-only. The engine returns a 400 for this
                case instead of a 200 with ``[]``, so an empty memory search
                is never ambiguous with a query the engine could not use at
                all (nexus-senub). Matches the retired SQLite arm's
                ``ValueError`` contract in spirit, though the underlying
                substrate mechanism differs (stopword reduction, not FTS5
                operator syntax — there is no operator grammar here).

                This is CORPUS-DEPENDENT, not a blanket rejection of
                stopword-shaped queries: a query whose every word is a
                stopword can still resolve a REAL hit through the title/tag
                index (which does not strip stopwords) and return normally —
                e.g. searching ``"and"`` finds a title like
                ``"and-design.md"``. What is stable, corpus-independent, and
                the actual subject of this exception is narrower:
                ``content`` specifically can never be reached by a
                stopword-only query, because content is indexed only through
                the leg that strips them. The raise fires only when a search
                already came back completely empty; it never discards a
                real result to "purify" the response.
        """
        payload: dict[str, Any] = {"query": query, "access": access}
        if project:
            payload["project"] = project
        resp = self._raise_degenerate_query_as_value_error(
            lambda: self._post(
                "/v1/memory/search",
                payload,
                mutates=False,
                timeout=timeout,
                retry_read_timeout=retry_read_timeout,
            ),
            query,
        )
        if isinstance(resp, list):
            return [_normalize(r) for r in resp]
        return []

    def search_page(
        self,
        query: str,
        project: str | None = None,
        limit: int = 20,
        offset: int = 0,
        access: str = "track",
        *,
        timeout: float | None = None,
        retry_read_timeout: bool = True,
    ) -> tuple[list[dict[str, Any]], int]:
        """One page of :meth:`search`: ``(rows, matching_total)`` (RDR-209 Phase 0b).

        The engine reads and stamps only the page it returns and answers ``{rows, matching_total}``,
        an empty page past the end still carrying the total. An engine older than the page ignores
        ``limit`` and answers every match, already stamped (RDR-209 A6); the page is then cut here
        and the list's length is the total. The engine clamps ``limit`` at
        :data:`SEARCH_PAGE_LIMIT_CEILING`, and the fallback cuts at the same ceiling, so the page size
        does not depend on the engine. An answer of any other shape (a dict whose ``rows`` is not a
        list or whose ``matching_total`` is not an integer included) reads as ``([], 0)``. A
        stopword-only query raises ``ValueError`` as :meth:`search` does.

        Raises:
            ValueError: ``limit`` below 1 or ``offset`` below 0, before any request; or the query
                has no searchable terms.
        """
        if limit < 1:
            raise ValueError(f"limit must be a positive integer, got {limit}")
        if offset < 0:
            raise ValueError(f"offset must be 0 or more, got {offset}")
        payload: dict[str, Any] = {"query": query, "access": access, "limit": limit, "offset": offset}
        if project:
            payload["project"] = project
        resp = self._raise_degenerate_query_as_value_error(
            lambda: self._post(
                "/v1/memory/search",
                payload,
                mutates=False,
                timeout=timeout,
                retry_read_timeout=retry_read_timeout,
            ),
            query,
        )
        if isinstance(resp, dict):
            rows, total = resp.get("rows"), resp.get("matching_total")
            if isinstance(rows, list) and isinstance(total, int) and not isinstance(total, bool):
                return [_normalize(r) for r in rows], total
            return [], 0
        if isinstance(resp, list):
            every = [_normalize(r) for r in resp]
            return every[offset:offset + min(limit, SEARCH_PAGE_LIMIT_CEILING)], len(every)
        return [], 0

    def list_entries(
        self,
        project: str | None = None,
        agent: str | None = None,
        limit: int | None = None,
        *,
        timeout: float | None = None,
        retry_read_timeout: bool = True,
    ) -> list[dict[str, Any]]:
        """List entries (summary view) ordered by timestamp descending.

        *limit* bounds the rows to the newest N (nexus-xn9ut); the engine
        reads only those. An engine older than the parameter ignores it and
        returns every row, so the result is also cut here: callers get at
        most *limit* rows either way, only the cost differs.

        ``timeout``/``retry_read_timeout``: see :meth:`get`'s identical
        parameters.
        """
        if limit is not None and limit < 1:
            raise ValueError(f"limit must be a positive integer, got {limit}")
        params: dict[str, str] = {}
        if project:
            params["project"] = project
        if agent:
            params["agent"] = agent
        if limit is not None:
            params["limit"] = str(limit)
        resp = self._get(
            "/v1/memory/list",
            params=params,
            timeout=timeout,
            retry_read_timeout=retry_read_timeout,
        )
        rows = [_normalize_summary(r) for r in resp]
        return rows[:limit] if limit is not None else rows

    def get_projects_with_prefix(self, prefix: str) -> list[dict[str, Any]]:
        """Return distinct project namespaces starting with *prefix*."""
        if not prefix:
            return []
        return self._get("/v1/memory/projects", params={"prefix": prefix})

    def search_glob(self, query: str, project_glob: str) -> list[dict[str, Any]]:
        """FTS search scoped to projects matching a GLOB pattern.

        Raises:
            ValueError: see :meth:`search` — the same degenerate-query 400
                (nexus-senub) applies here; both surfaces share the engine's
                ``ftsQuery``.
        """
        resp = self._raise_degenerate_query_as_value_error(
            lambda: self._post(
                "/v1/memory/search_glob",
                {"query": query, "project_glob": project_glob},
                mutates=False,
            ),
            query,
        )
        if isinstance(resp, list):
            return [_normalize(r) for r in resp]
        return []

    def search_by_tag(self, query: str, tag: str) -> list[dict[str, Any]]:
        """FTS search scoped to entries whose tags contain *tag*.

        Raises:
            ValueError: see :meth:`search` — the same degenerate-query 400
                (nexus-senub) applies here; both surfaces share the engine's
                ``ftsQuery``.
        """
        resp = self._raise_degenerate_query_as_value_error(
            lambda: self._post(
                "/v1/memory/search_by_tag", {"query": query, "tag": tag}, mutates=False
            ),
            query,
        )
        if isinstance(resp, list):
            return [_normalize(r) for r in resp]
        return []

    #: The engine's discriminator for the nexus-senub degenerate-query 400
    #: (``MemoryRepository.DegenerateQueryException`` /
    #: ``MemoryHandler.sendDegenerateQueryError``). Matches the house
    #: convention already used by ``http_catalog_client``'s
    #: ``"dangling_endpoint"`` code — a structured ``"code"`` field on the
    #: JSON error body, not the bare HTTP status.
    _DEGENERATE_QUERY_CODE = "no_searchable_terms"

    @staticmethod
    def _raise_degenerate_query_as_value_error(
        call: Callable[[], Any], query: str
    ) -> Any:
        """Run *call*; convert ONLY the degenerate-query 400 to ``ValueError``.

        nexus-senub, critic follow-up (review [21909]): all three memory FTS
        surfaces (``search``, ``search_glob``, ``search_by_tag``) share the
        engine's ``MemoryRepository.ftsQuery`` and, with it, the same
        ``guardAgainstDegenerateQuery`` 400 for a query with no searchable
        terms. Centralising the conversion here is the client-side twin of
        ``ftsQuery`` being one owner on the engine side (nexus-22r1f) — three
        independent try/except copies is exactly how a future divergence
        hides in the surface nobody re-checked.

        The 400 is discriminated on the ``"code"`` field
        (:data:`_DEGENERATE_QUERY_CODE`), NEVER on the bare status code.
        ``MemoryHandler.requireString`` (missing/blank ``query`` or other
        required field) ALSO returns a 400 with the identical
        ``{"error": ...}`` shape and no ``"code"`` key — a bare-400 check
        would mislabel that caller bug as "your query has no searchable
        terms" and, worse, ``nexus/db/t1.py``'s pre-existing
        ``except ValueError: return []`` around this exact call would then
        silently swallow it, recreating the exact caller-cannot-distinguish
        ambiguity this bead exists to eliminate. Any 400 WITHOUT the
        discriminator propagates untouched as its natural
        ``httpx.HTTPStatusError`` — fail loud, never mislabeled.
        """
        try:
            return call()
        except httpx.HTTPStatusError as exc:
            if exc.response is None or exc.response.status_code != 400:
                raise
            code = ""
            detail = exc.response.text
            with contextlib.suppress(Exception):
                body = exc.response.json()
                if isinstance(body, dict):
                    code = str(body.get("code", ""))
                    if body.get("error"):
                        detail = body["error"]
            if code != HttpMemoryStore._DEGENERATE_QUERY_CODE:
                # A different (or discriminator-less) 400 — a caller bug or
                # some other validation failure. Propagate as-is; do not
                # relabel it as a degenerate-query rejection.
                raise
            raise ValueError(
                f"memory search query {query!r} rejected: {detail} "
                "(content is unreachable by a stopword-only query regardless "
                "of corpus — but a title/tag hit can still exist and would "
                "have been returned instead of this error)"
            ) from exc

    def get_all(
        self,
        project: str,
        *,
        title_kinds: Collection[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Return all entries for *project* with full column data.

        *title_kinds* (nexus-pxp44) narrows the read to rows whose title is
        any of the named kinds in :data:`TITLE_KINDS`: ``rdr_status`` (the bare
        number or ``RDR-<n>``) and ``gate_latest`` (any ``...-gate-latest``).
        The engine filters, so a project of 1,500 rows of which 380 are wanted
        crosses the wire as 380. ``None`` or empty reads every row.

        An engine older than the parameter ignores it and answers every row, so
        the result is cut here too: callers get exactly the matching rows either
        way, only the cost differs. An engine that answers the parameter with a
        400 is read again without it, for the same reason. An unknown kind
        raises ``ValueError`` before any request.
        """
        kinds = _validated_title_kinds(title_kinds)
        params: dict[str, Any] = {"project": project}
        if not kinds:
            return [_normalize(r) for r in self._get("/v1/memory/all", params=params)]
        params["title_kinds"] = ",".join(kinds)
        try:
            resp = self._get("/v1/memory/all", params=params)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 400:
                raise
            _log.warning("memory_all_title_kinds_refused", project=project, kinds=list(kinds))
            resp = self._get("/v1/memory/all", params={"project": project})
        return [row for row in map(_normalize, resp) if _title_matches_any(row, kinds)]

    # ── Delete ─────────────────────────────────────────────────────────────────

    def delete(
        self,
        project: str | None = None,
        title: str | None = None,
        id: int | None = None,
    ) -> bool:
        """Delete an entry by (project, title) or by numeric id."""
        if id is not None:
            params: dict[str, Any] = {"id": id}
        elif project is not None and title is not None:
            _check_identity_notes_write(project)
            params = {"project": project, "title": title}
        else:
            raise ValueError("Provide either id or both project and title.")
        resp = self._delete("/v1/memory/delete", params=params)
        return bool(resp.get("deleted", False))

    # ── Housekeeping ───────────────────────────────────────────────────────────

    def expire(self) -> MemoryExpireResult:
        """Sweep TTL-expired memory entries (RDR-207: quarantine, not deletion).

        From engine-service RDR-207 Phase 1 on, ``POST /v1/memory/expire``
        stamps ``quarantined_at`` on every row past its heat-weighted TTL and
        reports them in ``quarantined_ids``; ``deleted_ids`` stays in the
        response and is always empty. Against an older engine the response
        carries ``deleted_ids`` only, so ``quarantined_ids`` reads as empty
        here: both directions parse (docs/wire-contract-pending.md,
        ``[additive]``). A quarantined row is hidden from every read exactly
        as a deleted one was; ``nx memory restore <id>`` (Phase 2) brings it
        back.
        """
        # idempotent=False (nexus-ll31n sibling): a TTL sweep over a
        # discovered population. A retry after a lost response
        # re-evaluates the same heat-weighted-TTL predicate against rows
        # already quarantined by attempt 1 and reports fewer (often zero)
        # -- misreporting a completed sweep as having done little.
        resp = self._post("/v1/memory/expire", {}, idempotent=False)
        return MemoryExpireResult(
            deleted_ids=[int(i) for i in resp.get("deleted_ids", [])],
            quarantined_ids=[int(i) for i in resp.get("quarantined_ids", [])],
        )

    # ── Quarantine and rollup (RDR-207) ────────────────────────────────────────
    #
    # Every route below is new in the engine carrying RDR-207 Phase 1. An older
    # engine answers each with 404, which propagates as httpx.HTTPStatusError;
    # find_quarantined is the one exception (see its docstring).

    def reap(self) -> list[int]:
        """Delete every quarantined row that carries a rollup mark; return the ids.

        ``POST /v1/memory/reap``. An unmarked quarantined row is never touched,
        and there is no age horizon. The engine runs no taxonomy cascade; a
        caller that wants one runs it from the rows it listed before reaping.
        """
        # idempotent=False (nexus-ll31n sibling): "every marked-quarantined
        # row" is a discovered population, not a caller-supplied id set.
        resp = self._post("/v1/memory/reap", {}, idempotent=False)
        return [int(i) for i in resp.get("deleted_ids", [])]

    def restore(self, id: int) -> bool:
        """Bring a quarantined row back as a permanent entry.

        ``POST /v1/memory/{id}/restore`` clears ``quarantined_at`` and
        ``rolled_up_at`` and makes the row permanent (``ttl`` None). ``False``
        when the tenant has no quarantined row with that id.
        """
        resp = self._post(f"/v1/memory/{int(id)}/restore", {})
        return bool(resp.get("restored", False))

    def list_quarantined(self, project: str | None = None) -> list[dict[str, Any]]:
        """Every quarantined row: the full ``get`` record plus both stamps.

        ``GET /v1/memory/quarantined``, the one read that sees quarantined rows.
        No *project* lists the whole tenant. ``quarantined_at`` and
        ``rolled_up_at`` are UTC second strings, ``None`` when unset.
        """
        params = {"project": project} if project else {}
        resp = self._get("/v1/memory/quarantined", params=params)
        return [_normalize(r) for r in resp]

    def find_quarantined(
        self,
        project: str | None = None,
        title: str | None = None,
        id: int | None = None,
    ) -> dict[str, Any] | None:
        """One quarantined row by numeric id or by (project, title), or ``None``.

        For the explicit single-row delete of a quarantined entry (RDR-207
        §Day 2 Operations): ``get`` hides quarantined rows, so a caller that
        resolves a row before deleting it looks here when ``get`` finds
        nothing. Filters :meth:`list_quarantined` client-side. An engine older
        than RDR-207 has no quarantine and answers the listing with 404, which
        reads as ``None`` here, the same answer ``get`` gave.
        """
        if id is None and (project is None or title is None):
            raise ValueError("Provide either id or both project and title.")
        try:
            rows = self.list_quarantined(project=project if id is None else None)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return None
            raise
        for row in rows:
            if id is not None:
                if row["id"] == id:
                    return row
            elif row["project"] == project and row["title"] == title:
                return row
        return None

    def insert_summary(
        self,
        project: str,
        content: str,
        source_ids: list[int],
        model: str,
        produced_by: str | None = None,
    ) -> int:
        """Store a rollup summary and mark its source rows; return the summary id.

        ``POST /v1/memory/summaries``, one engine transaction. The engine
        refuses with 409 (``"code": "unknown_source_id"``), writing nothing,
        when a source id is not a row of *project*, and with 409
        (``"code": "replaced_source_id"``) when one is a row a replace
        quarantined (quarantined with ``ttl`` None): such a row is never marked,
        so ``reap`` never deletes it.
        """
        _check_identity_notes_write(project)
        payload: dict[str, Any] = {
            "project": project,
            "content": content,
            "source_ids": [int(i) for i in source_ids],
            "model": model,
        }
        if produced_by is not None:
            payload["produced_by"] = produced_by
        resp = self._post("/v1/memory/summaries", payload)
        return int(resp["id"])

    def list_summaries(self, project: str | None = None) -> list[dict[str, Any]]:
        """Every rollup summary, newest shape ``{id, project, content,
        source_ids, produced_at, model, produced_by}``.

        ``GET /v1/memory/summaries``; no *project* lists the whole tenant.
        """
        params = {"project": project} if project else {}
        resp = self._get("/v1/memory/summaries", params=params)
        return [
            {**r, "id": int(r["id"]), "source_ids": [int(i) for i in r.get("source_ids") or []]}
            for r in resp
        ]

    # ── Consolidation (RDR-061 E6) ─────────────────────────────────────────────

    def find_overlapping_memories(
        self,
        project: str,
        min_similarity: float = 0.7,
        limit: int = 50,
    ) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """CLIENT-COMPOSED: Jaccard overlap computed in Python over server-fetched data.

        Fetches all entries via get_all, then applies the same Jaccard logic
        as MemoryStore.find_overlapping_memories. The actual data retrieval is
        server-side; the overlap computation is client-side.
        """
        entries = self.get_all(project)
        if len(entries) < 2:
            return []

        def _words(text: str) -> set[str]:
            return {
                w.lower() for w in text.split()
                if len(w) > 2 and w.lower() not in _STOPWORDS
            }

        word_sets: list[tuple[dict[str, Any], set[str]]] = [
            (e, _words(e.get("content", ""))) for e in entries
        ]
        word_sets = [(e, w) for e, w in word_sets if w]

        pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []

        # Full-recall all-pairs path for normal-sized projects.
        if len(word_sets) <= _ALL_PAIRS_MAX_ENTRIES:
            for i in range(len(word_sets)):
                e1, w1 = word_sets[i]
                for j in range(i + 1, len(word_sets)):
                    e2, w2 = word_sets[j]
                    jaccard = len(w1 & w2) / len(w1 | w2)
                    if jaccard >= min_similarity:
                        pairs.append((e1, e2))
                        if len(pairs) >= limit:
                            return pairs
            return pairs

        # Large-project: FTS prefilter (bounded recall, O(n^2) protection).
        by_id: dict[Any, set[str]] = {e["id"]: w for e, w in word_sets}
        seen: set[tuple[int, int]] = set()
        for e1, w1 in word_sets:
            words = [
                w for w in e1.get("content", "").split()[:5]
                if w.lower() not in _STOPWORDS and len(w) > 2
            ]
            snippet = " ".join(words[:3])
            if not snippet:
                continue
            try:
                candidates = self.search(snippet, project=project, access="silent")
            except (ValueError, httpx.HTTPError, OSError):
                # OSError: _is_retryable_endpoint_error anticipates a bare
                # ConnectionRefused/Reset (OSError subclasses, NOT
                # httpx.HTTPError) leaking through _send's second attempt —
                # this branch is best-effort, so degrade, don't crash
                # (nexus-fzgd6).
                continue
            for e2 in candidates:
                if e2["id"] == e1["id"]:
                    continue
                pair_key = tuple(sorted((e1["id"], e2["id"])))
                if pair_key in seen:
                    continue
                seen.add(pair_key)
                w2 = by_id.get(e2["id"])
                if not w2:
                    continue
                jaccard = len(w1 & w2) / len(w1 | w2)
                if jaccard >= min_similarity:
                    pairs.append((e1, e2))
                    if len(pairs) >= limit:
                        return pairs
        return pairs

    def merge_memories(
        self,
        keep_id: int,
        delete_ids: list[int],
        merged_content: str,
    ) -> None:
        """SERVER-SIDE: atomic UPDATE + DELETE in one transaction on the Java service."""
        if keep_id in delete_ids:
            raise ValueError(
                f"keep_id ({keep_id}) must not be in delete_ids — "
                "would discard the entry meant to be kept"
            )
        # Same shape as get()'s 404-as-None handling above: a 409 here is a
        # semantic "not found" signal (not retryable per
        # _is_retryable_endpoint_error), so catch it specifically and
        # re-raise anything else untouched.
        try:
            # idempotent=False (critic 2026-07-22, nexus-tjvgf class): the
            # merge DELETEs rows — a lost-response gateway retry after a
            # successful merge replays against already-deleted delete_ids,
            # 409s, and mislabels a completed merge as "keep_id not found".
            self._post(
                "/v1/memory/merge",
                {"keep_id": keep_id, "delete_ids": delete_ids, "merged_content": merged_content},
                idempotent=False,
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 409:
                raise KeyError(
                    f"keep_id {keep_id} not found — aborted merge to prevent data loss"
                ) from exc
            raise
        self._announce_row_write(keep_id, merged_content)

    def _announce_row_write(self, row_id: int, content: str) -> None:
        """For a merge, which names a row and not a title: read which entry it is, then announce *content*. Reads nothing
        when ``ask_notify_url`` is unset or *content* has no ``ask:`` line."""
        try:
            from nexus.hooks.ask_notify import may_announce  # noqa: PLC0415 — deferred: only a merge pays

            if not may_announce(content):
                return
            row = self.get(id=row_id)
        except Exception as exc:  # noqa: BLE001 — the merge already landed
            _log.warning("ask_notify_hook_failed", row_id=row_id, error=f"{type(exc).__name__}: {exc}")
            return
        if row:
            _announce_board_write(str(row.get("project", "")), str(row.get("title", "")), content)

    def put_or_merge(
        self,
        project: str,
        title: str,
        content: str,
        tags: str = "",
        ttl: int | None = None,  # nexus-473mx: omission means permanent
        agent: str | None = None,
        session: str | None = None,
        min_similarity: float = 0.5,
    ) -> tuple[int, str]:
        """SERVER-SIDE: Jaccard scan + conditional merge or insert in one transaction.

        Delegates to ``POST /v1/memory/put_or_merge``.  The Jaccard overlap
        computation and the conditional UPDATE/INSERT run atomically on the
        Java service, eliminating the TOCTOU window of the former client-composed
        path (get_all → merge_memories).

        Returns ``(row_id, action)`` where ``action`` is ``"inserted"`` or
        ``"merged"``.
        """
        _check_identity_notes_write(project)
        payload: dict[str, Any] = {
            "project": project,
            "title": title,
            "content": content,
            "tags": tags or "",
            "ttl": ttl,
            "min_similarity": min_similarity,
        }
        if agent is not None:
            payload["agent"] = agent
        if session is not None:
            payload["session"] = session
        # nexus-tjvgf: the MERGE branch appends incoming content server-side
        # (MemoryRepository.putOrMerge) — a lost-response retry appends the
        # same content TWICE. Single attempt; callers see the raise.
        resp = self._post("/v1/memory/put_or_merge", payload, idempotent=False)
        row_id, action = int(resp["id"]), str(resp["action"])
        if project == "threads":
            if action == "merged":  # the row merged into may have another title
                self._announce_row_write(row_id, content)
            else:
                _announce_board_write(project, title, content)
        return row_id, action

    def flag_stale_memories(
        self,
        project: str,
        idle_days: int = 30,
    ) -> list[dict[str, Any]]:
        """SERVER-SIDE: SQL date comparison on the Java service."""
        resp = self._get(
            "/v1/memory/flag_stale",
            params={"project": project, "idle_days": str(idle_days)},
        )
        return [_normalize(r) for r in resp]


# ── Normalisation helpers ──────────────────────────────────────────────────────

#: The named title shapes :meth:`HttpMemoryStore.get_all` can narrow a read to
#: (nexus-pxp44), as the engine names them on ``/v1/memory/all?title_kinds=``.
TITLE_KINDS: tuple[str, ...] = ("rdr_status", "gate_latest")

#: Client-side mirror of the engine's per-kind title test, so an engine that
#: ignores the parameter yields the same rows. The status pattern is the
#: engine's regex, ASCII digits only, applied to the whole title; the pattern is
#: :data:`nexus.db.t2_reads.RDR_STATUS_TITLE`, shared with the rdr hook.
_TITLE_KIND_TESTS: dict[str, Callable[[str], bool]] = {
    "rdr_status": lambda title: RDR_STATUS_TITLE.fullmatch(title) is not None,
    "gate_latest": lambda title: title.endswith("-gate-latest"),
}


def _validated_title_kinds(kinds: Collection[str] | None) -> tuple[str, ...]:
    """*kinds* as a de-duplicated tuple in :data:`TITLE_KINDS` order, or raise."""
    if not kinds:
        return ()
    if isinstance(kinds, str):
        raise ValueError("title_kinds must be a collection of kind names, not one string")
    unknown = sorted(set(kinds) - set(TITLE_KINDS))
    if unknown:
        raise ValueError(f"unknown title kind(s) {unknown}; known kinds: {list(TITLE_KINDS)}")
    return tuple(k for k in TITLE_KINDS if k in set(kinds))


def _title_matches_any(row: dict[str, Any], kinds: tuple[str, ...]) -> bool:
    title = row.get("title") or ""
    return any(_TITLE_KIND_TESTS[k](title) for k in kinds)


def _check_chosen_pair(chosen_count: int | None, chosen_at: str | None) -> None:
    if chosen_at is not None and chosen_count is None:
        raise ValueError("chosen_at needs chosen_count: the engine refuses a time with no count")


def _normalize(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Convert a service response row to MemoryStore-compatible dict.

    Normalization rules that match ``dict(zip(_COLUMNS, row))`` from SQLite MemoryStore:

    - ``id``, ``access_count``, ``ttl``: cast to ``int`` (JSON may send as float)
    - ``tags``: guaranteed to be a string by the Java service (``""`` if no tags);
      fallback to ``""`` here for defence-in-depth
    - ``last_accessed``: Java service sends ``""`` when NULL (matching SQLite
      ``DEFAULT ''``); ensure it's always a string (never ``None`` in the dict)
    - ``chosen_count``, ``chosen_at`` (RDR-271): cast to ``int`` / ``""`` for NULL when
      present; a row from an engine without the columns keeps neither key
    - ``timestamp``: Java service sends UTC second-precision ISO string
      (``"YYYY-MM-DDTHH:MM:SSZ"``); pass through as-is
    """
    if row is None:
        return None
    # Numeric fields
    if "id" in row and row["id"] is not None:
        row["id"] = int(row["id"])
    if "access_count" in row and row["access_count"] is not None:
        row["access_count"] = int(row["access_count"])
    if "ttl" in row and row["ttl"] is not None:
        row["ttl"] = int(row["ttl"])
    # chosen pair (RDR-271): present only from an engine that has the columns; an older engine's row keeps neither
    # key. chosen_at is "" for NULL, as last_accessed is.
    if "chosen_count" in row and row["chosen_count"] is not None:
        row["chosen_count"] = int(row["chosen_count"])
    if "chosen_count" in row and row.get("chosen_at") is None:
        row["chosen_at"] = ""
    # tags: always a string (Java service guarantees ""; defence-in-depth)
    if row.get("tags") is None:
        row["tags"] = ""
    # last_accessed: always a string; Java sends "" for NULL rows
    if row.get("last_accessed") is None:
        row["last_accessed"] = ""
    return row


def _normalize_summary(row: dict[str, Any]) -> dict[str, Any]:
    """Normalise a list_entries summary row."""
    if "id" in row and row["id"] is not None:
        row["id"] = int(row["id"])
    return row
