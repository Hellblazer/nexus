# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""One aspect row per document: ``doc_id`` is the identity, ``source_path`` is not (nexus-bocft).

``document_aspects`` is upserted on ``(tenant, collection, source_path)``, but
the writers choose different ``source_path`` values for one document: the queue
worker uses the chunk hash for an MCP-stored note, ``nx enrich aspects`` uses
``file_path or title``, and a re-index from another path enqueues the new path.
Each choice wrote a second row for a document that already had one, and the
gap-fill, which compared ``source_path`` and never ``doc_id``, paid to extract
the document again.

``doc_id`` (the catalog tumbler, foreign-keyed to ``catalog_documents``) is the
real identity. This module holds the rules that follow from that:

* :class:`AspectCoverage` -- does a catalog entry already have a row under ANY
  ``source_path``? One batched read per collection feeds it, never a call per
  entry.
* :func:`drop_stale_siblings` -- after a successful upsert, the rows the same
  document holds under another ``source_path`` are removed.
* :func:`plan_duplicates` -- the read-only census of duplicates that already
  exist, and which row to keep (newest ``extracted_at``, then ``source_path``:
  the order ``AspectRepository.getAspectByDocId`` returns them in).

No Liquibase uniqueness constraint backs this yet: that waits for the existing
duplicates to be cleaned (``nx enrich aspects-duplicates --apply``).
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import structlog

_log = structlog.get_logger(__name__)

#: One page of the sibling sweep (the repo's paging ceiling, ``nexus.db.limits.MAX_QUERY_RESULTS``).
_SWEEP_PAGE = 300


def _doc_id(row: Any) -> str:
    return str(getattr(row, "doc_id", "") or "")


class AspectCoverage:
    """Which catalog entries already have an aspect row, whatever its ``source_path``.

    A row that carries a ``doc_id`` covers the entry with that tumbler and
    nothing else. A row with no ``doc_id`` (a legacy row, or a test double)
    falls back to the old key, ``source_path`` equal to the entry's identity,
    because that is all it can say.
    """

    def __init__(self, rows: Iterable[Any]) -> None:
        self._doc_ids: set[str] = set()
        self._legacy_paths: set[str] = set()
        n = 0
        for r in rows:
            n += 1
            if d := _doc_id(r):
                self._doc_ids.add(d)
            else:
                self._legacy_paths.add(str(r.source_path))
        self.row_count = n

    def covers(self, entry: Any, identity: str) -> bool:
        """True when *entry* (identity = ``file_path or title``) has a row."""
        if str(getattr(entry, "tumbler", "") or "") in self._doc_ids:
            return True
        return identity in self._legacy_paths

    def orphans(self, rows: Iterable[Any], entries: Iterable[Any], identity: Callable[[Any], str]) -> list[str]:
        """``source_path`` of every row no current entry claims, sorted."""
        tumblers = {str(getattr(e, "tumbler", "") or "") for e in entries}
        claimed = {identity(e) for e in entries}
        out: list[str] = []
        for r in rows:
            d = _doc_id(r)
            if d:
                if d not in tumblers:
                    out.append(str(r.source_path))
            elif str(r.source_path) not in claimed:
                out.append(str(r.source_path))
        return sorted(out)


def _stamp(row: Any) -> tuple[float, str]:
    """Sort key: ``extracted_at`` as an instant (an unparseable value sorts oldest)."""
    raw = str(getattr(row, "extracted_at", "") or "")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (dt.timestamp(), raw)
    except ValueError:
        return (float("-inf"), raw)


def keep_order(rows: Iterable[Any]) -> list[Any]:
    """*rows* of one document, the one to keep first: newest ``extracted_at``,
    then ``source_path`` ascending (the engine's ``get_by_doc_id`` order)."""
    ordered = sorted(rows, key=lambda r: str(r.source_path))
    return sorted(ordered, key=lambda r: _stamp(r)[0], reverse=True)


@dataclass(frozen=True)
class DuplicateGroup:
    """One document that holds more than one row in a collection."""

    collection: str
    doc_id: str
    keep: Any
    drop: tuple[Any, ...]


def plan_duplicates(rows: Iterable[Any]) -> list[DuplicateGroup]:
    """Every ``doc_id`` with more than one row in *rows* (one collection), sorted by ``doc_id``."""
    by_doc: dict[str, list[Any]] = {}
    for r in rows:
        if d := _doc_id(r):
            by_doc.setdefault(d, []).append(r)
    out = []
    for d in sorted(by_doc):
        group = by_doc[d]
        if len(group) < 2:
            continue
        ordered = keep_order(group)
        out.append(DuplicateGroup(
            collection=str(ordered[0].collection), doc_id=d,
            keep=ordered[0], drop=tuple(ordered[1:]),
        ))
    return out


def probe_before_write(store: Any, doc_id: str, collection: str, source_path: str) -> bool:
    """True when *doc_id* already holds a row under a DIFFERENT ``source_path`` in *collection*.

    One indexed read before the write. ``None`` (a first extraction) and a row
    at the same path (a plain re-extraction, overwritten in place) are the
    common cases and cost nothing more. A failed probe is logged and read as
    "no stray": the extraction was paid for and must still be stored, and
    ``nx enrich aspects-duplicates`` is the backstop.
    """
    if not doc_id:
        return False
    try:
        existing = store.get_by_doc_id(doc_id)
    except Exception as exc:  # noqa: BLE001 — best-effort probe; logged, the write goes ahead
        _log.warning("aspect_sibling_probe_failed", doc_id=doc_id, error=str(exc), error_type=type(exc).__name__)
        return False
    return (
        existing is not None
        and existing.collection == collection
        and existing.source_path != source_path
    )


def drop_stale_siblings(store: Any, record: Any) -> list[str]:
    """Delete the rows ``record.doc_id`` holds in its collection under another ``source_path``.

    Called after a successful upsert, and only when :func:`probe_before_write`
    saw a stray: the sweep reads the collection (paged), so it is paid on an
    identity change, never on a plain re-extraction. Returns the deleted
    ``source_path`` values. A failure is logged, not raised: the new row is
    stored and the paid extraction must not be reported lost.
    """
    dropped: list[str] = []
    try:
        offset = 0
        strays: list[str] = []
        while True:
            page = store.list_by_collection(record.collection, limit=_SWEEP_PAGE, offset=offset)
            strays.extend(
                r.source_path for r in page
                if _doc_id(r) == record.doc_id and r.source_path != record.source_path
            )
            if len(page) < _SWEEP_PAGE:
                break
            offset += _SWEEP_PAGE
        for path in strays:
            if store.delete(record.collection, path):
                dropped.append(path)
    except Exception as exc:  # noqa: BLE001 — best-effort cleanup; logged, never fails a stored extraction
        _log.warning(
            "aspect_sibling_cleanup_failed", doc_id=record.doc_id, collection=record.collection,
            error=str(exc), error_type=type(exc).__name__,
        )
    if dropped:
        _log.info(
            "aspect_siblings_dropped", doc_id=record.doc_id, collection=record.collection,
            kept=record.source_path, dropped=dropped,
        )
    return dropped
