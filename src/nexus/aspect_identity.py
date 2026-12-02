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

``doc_id`` (the catalog tumbler, foreign-keyed to ``catalog_documents`` and NOT
NULL since hygiene-001) is the real identity. This module holds the rules that
follow from that:

* :class:`AspectCoverage` -- does a catalog entry already have a row under ANY
  ``source_path``? One batched read per collection feeds it, never a call per
  entry.
* :func:`probe_before_write` and :func:`drop_stale_siblings` -- the client's
  half of "a write replaces the document's other rows". The engine now does
  this itself, in the upsert's own transaction; this half is the bridge for an
  engine that does not yet carry that change, and it removes only the stray rows
  it can SEE. It cannot see: a stray written between its probe and the upsert
  by another process (``RENAME_LOCK`` is per process), nor a document that
  already holds two old rows when the writer's own path is the newest of them.
  ``nx enrich aspects-duplicates --apply`` cleans what remains.
* :func:`plan_duplicates` and :func:`group_unchanged` -- the read-only census of
  duplicates that already exist, which row to keep (newest ``extracted_at``,
  then ``source_path``: the order ``AspectRepository.getAspectByDocId`` returns
  them in), and the re-read that stops ``--apply`` deleting from a stale plan.

The engine's unique index on ``(tenant_id, collection_id, doc_id)`` (changeset ``aspects-006-2``,
nexus-8ps97) backs this from the engine release that carries it. It is built only on a store with no
duplicate: a store that still holds some skips it at every boot and the engine logs one warning naming
``nx enrich aspects-duplicates --apply``, which is the step that clears them.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import structlog

_log = structlog.get_logger(__name__)

#: Strays one write removes at most, after the probe's own: the loop exists for an engine whose
#: ``get_by_doc_id`` has no order, and a document holds a handful of rows at worst.
_MAX_EXTRA_STRAYS = 8


def _doc_id(row: Any) -> str:
    return str(getattr(row, "doc_id", "") or "")


class AspectCoverage:
    """Which catalog entries already have an aspect row, whatever its ``source_path``.

    A row covers the entry whose tumbler is its ``doc_id`` and nothing else.
    ``doc_id`` is NOT NULL since hygiene-001 and the engine upsert refuses a blank
    one, so a row without it cannot exist on a PG install and covers nothing here.
    """

    def __init__(self, rows: Iterable[Any]) -> None:
        self._doc_ids: set[str] = set()
        n = 0
        for r in rows:
            n += 1
            if d := _doc_id(r):
                self._doc_ids.add(d)
        self.row_count = n

    def covers(self, entry: Any) -> bool:
        """True when *entry* (a catalog entry, by tumbler) has a row."""
        return str(getattr(entry, "tumbler", "") or "") in self._doc_ids

    def orphans(self, rows: Iterable[Any], entries: Iterable[Any]) -> list[str]:
        """``source_path`` of every row whose ``doc_id`` no current entry has, sorted."""
        tumblers = {str(getattr(e, "tumbler", "") or "") for e in entries}
        return sorted(str(r.source_path) for r in rows if _doc_id(r) not in tumblers)


def _stamp(row: Any) -> float:
    """Sort key: ``extracted_at`` as an instant (an unparseable value sorts oldest)."""
    raw = str(getattr(row, "extracted_at", "") or "")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return float("-inf")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def keep_order(rows: Iterable[Any]) -> list[Any]:
    """*rows* of one document, the one to keep first: newest ``extracted_at``
    (as an instant), then ``source_path`` ascending (the engine's ``get_by_doc_id`` order)."""
    ordered = sorted(rows, key=lambda r: str(r.source_path))
    return sorted(ordered, key=_stamp, reverse=True)


@dataclass(frozen=True)
class DuplicateGroup:
    """One document that holds more than one row in a collection."""

    collection: str
    doc_id: str
    keep: Any
    drop: tuple[Any, ...]


def plan_duplicates(rows: Iterable[Any], *, collection: str | None = None) -> list[DuplicateGroup]:
    """Every ``doc_id`` with more than one row in *rows* (one collection), sorted by ``doc_id``.

    *collection* is the name the rows were READ under. The engine reads and deletes by the collection's id, so that name
    reaches every row of the collection, while a row's own ``collection`` can still hold a label a rename left behind
    (nexus-8ps97); the group is named by the name the rows were read under, so ``--apply`` deletes through a name the
    engine resolves. Without it the group carries the label of its kept row."""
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
            collection=str(collection or ordered[0].collection), doc_id=d,
            keep=ordered[0], drop=tuple(ordered[1:]),
        ))
    return out


def group_unchanged(store: Any, group: DuplicateGroup) -> bool:
    """True when every row of *group* is still as the plan read it.

    Re-reads each planned row by ``(collection, source_path)`` just before ``--apply``
    deletes: a worker that wrote the document since the plan has replaced the kept row
    (or changed a dropped one), and deleting from the stale plan could leave the document
    with no row. A row that is gone or has another ``extracted_at`` is a change.
    """
    for planned in (group.keep, *group.drop):
        now = store.get(group.collection, planned.source_path)
        if now is None or str(now.extracted_at) != str(planned.extracted_at):
            return False
    return True


def probe_before_write(store: Any, doc_id: str, collection: str, source_path: str) -> str | None:
    """The ``source_path`` of a row *doc_id* already holds in *collection* under a DIFFERENT path, or ``None``.

    One indexed read before the write. ``None`` (a first extraction) and a row at the same
    path (a plain re-extraction, overwritten in place) are the common cases and cost nothing
    more. The probe sees the ONE row ``get_by_doc_id`` returns: with two old rows it sees the
    newest (on an engine that orders) or an arbitrary one. A failed probe is logged and read
    as "no stray": the extraction was paid for and must still be stored.
    """
    if not doc_id:
        return None
    try:
        existing = store.get_by_doc_id(doc_id)
    except Exception as exc:  # noqa: BLE001 — best-effort probe; logged, the write goes ahead
        _log.warning("aspect_sibling_probe_failed", doc_id=doc_id, error=str(exc), error_type=type(exc).__name__)
        return None
    if existing is not None and existing.collection == collection and existing.source_path != source_path:
        return str(existing.source_path)
    return None


def drop_stale_siblings(store: Any, record: Any, stray_path: str) -> list[str]:
    """Delete the stray *stray_path* the probe saw, one direct call; return the deleted paths.

    Called after a successful upsert, and only when :func:`probe_before_write` saw a stray.
    It does not page the collection (the old sweep did, under ``RENAME_LOCK``). On an engine
    whose ``get_by_doc_id`` has no order a second old row may remain: a bounded re-probe removes
    the ones it sees. A failure is logged, not raised: the new row is stored and the paid
    extraction must not be reported lost.
    """
    dropped: list[str] = []
    try:
        if store.delete(record.collection, stray_path):
            dropped.append(stray_path)
        for _ in range(_MAX_EXTRA_STRAYS):
            again = store.get_by_doc_id(record.doc_id)
            if (
                again is None or again.collection != record.collection
                or again.source_path == record.source_path
            ):
                break
            if not store.delete(record.collection, again.source_path):
                break
            dropped.append(str(again.source_path))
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
