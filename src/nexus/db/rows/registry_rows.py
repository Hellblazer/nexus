# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Registry rows keyed by ``collection_id``, with a label index (RDR-229 P4.1 A8, nexus-p2m1x.35).

A registry row is one collection; its label (``name``) is a name it holds. Until P4.1 a label named at most one row, and the client kept
``{name: row}`` maps everywhere. From the label-reuse step a tombstone and a live row can hold one label, and the engine's listings and
stats then send two rows of that name: a map keyed by name silently keeps the last. This module is the one place that states the rule, so
the sites that read a listing share it:

* a row's key is its ``collection_id`` when the engine sent one, its name otherwise (an engine before P3.5a, or a stats row with no id);
* a label resolves to its LIVE row, else its newest tombstone (the engine's rule: ``CollectionIdReads.liveFirst``);
* a row is a tombstone when it names a successor, by ``superseded_by_id`` where the engine sends it and by the ``superseded_by`` text
  otherwise. The text of a tombstone with no live successor is the fixed marker :data:`NO_SUCCESSOR_LABEL` from the engine of P4.1; before
  it, a dead successor's label. Both are non-empty, which is all a released client reads (so a row naming the marker is not live to it).

Nothing here parses a label.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

#: What the engine's ``superseded_by`` says for a retired collection that names no live successor (RDR-229 P4.1, Q4). A marker, never
#: a label to look up.
NO_SUCCESSOR_LABEL = "retired_no_successor"


def _id(row: Mapping[str, Any]) -> int | None:
    cid = row.get("collection_id")
    return cid if isinstance(cid, int) and not isinstance(cid, bool) else None


def row_key(row: Mapping[str, Any]) -> int | str:
    """The row's ``collection_id``, or its name when it carries none."""
    cid = _id(row)
    return cid if cid is not None else str(row.get("name") or "")


def is_tombstone(row: Mapping[str, Any]) -> bool:
    """Whether *row* names a successor: a retired collection, a rename's or a re-embed's old row."""
    return bool(row.get("superseded_by")) or row.get("superseded_by_id") is not None


def names_no_successor(row: Mapping[str, Any]) -> bool:
    """Whether *row* is a tombstone the engine says has no live successor: the marker, or an id that is its own."""
    if row.get("superseded_by") == NO_SUCCESSOR_LABEL:
        return True
    sid = row.get("superseded_by_id")
    return sid is not None and sid == row.get("collection_id")


def successor_label(row: Mapping[str, Any]) -> str:
    """The label *row* names as its successor, or ``""`` when it is live or names none (the marker is not a label)."""
    text = row.get("superseded_by")
    if not isinstance(text, str) or not text or text == NO_SUCCESSOR_LABEL:
        return ""
    return text


def by_id(rows: Iterable[Mapping[str, Any]]) -> dict[int | str, dict]:
    """Every row of *rows* by :func:`row_key`; two rows of one label are two entries."""
    out: dict[int | str, dict] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("name"):
            out[row_key(row)] = row
    return out


def _label_order(row: Mapping[str, Any]) -> tuple[bool, int]:
    # live first, then the newest tombstone (the highest id; a row with no id sorts as the oldest)
    cid = _id(row)
    return (is_tombstone(row), -(cid if cid is not None else -1))


def by_label(rows: Iterable[Mapping[str, Any]]) -> dict[str, list[dict]]:
    """Rows grouped by label, each group live row first, then tombstones newest first."""
    groups: dict[str, list[dict]] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("name"):
            groups.setdefault(str(row["name"]), []).append(row)
    for group in groups.values():
        group.sort(key=_label_order)
    return groups


def label_row(rows: Iterable[Mapping[str, Any]], name: str) -> dict | None:
    """The row *name* resolves to among *rows*: its live row, else its newest tombstone, else ``None``."""
    group = by_label([r for r in rows if isinstance(r, dict) and r.get("name") == name]).get(name)
    return group[0] if group else None


def label_rows_map(rows: Iterable[Mapping[str, Any]]) -> dict[str, dict]:
    """``{label: the row the label resolves to}``: a drop-in for ``{r["name"]: r for r in rows}`` that never lets a tombstone replace the
    live row of its label."""
    return {name: group[0] for name, group in by_label(rows).items()}


def retired_labels(rows: Iterable[Mapping[str, Any]]) -> set[str]:
    """The labels every row of which is a tombstone: a label that has a live row is not retired, whatever else once held it."""
    return {name for name, group in by_label(rows).items() if all(is_tombstone(r) for r in group)}
