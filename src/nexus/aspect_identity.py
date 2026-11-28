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

No Liquibase uniqueness constraint backs this yet: that waits for the existing
duplicates to be cleaned (``nx enrich aspects-duplicates --apply``).
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any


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
