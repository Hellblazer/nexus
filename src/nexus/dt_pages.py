# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which catalog documents are PDFs kept in DEVONthink, and the line that tells a reader how to see their pages.

A search hit carries text only. For a PDF that lives in DEVONthink, a reader that wants the pages (a
figure, an equation) needs the way to the file, so ``search`` and ``query`` print one line naming
``nx dt path`` (nexus-1gmnm). Everything here reads fields of a catalog entry already in hand: no
lookup of its own, and nothing to do on an install without DEVONthink documents.
"""
from __future__ import annotations

import re
import sys
from collections.abc import Callable, Sequence
from typing import Any

import structlog

__all__ = ["DT_PDF_FACT", "DT_PDF_KEY", "DT_SCHEME", "database_pdf_of", "is_dt_pdf", "pages_line", "pages_lines_for_rows", "select_dt_uri"]

DT_SCHEME = "x-devonthink-item://"
_log = structlog.get_logger(__name__)
_TUMBLER = re.compile(r"\d+(\.\d+)+")

#: The key :func:`nexus.context_annotations.entry_facts` states for a DEVONthink PDF.
DT_PDF_FACT = "dt_pdf"
#: The key a search hit's metadata carries when its document is one; the value is that document's tumbler.
DT_PDF_KEY = "_dt_pdf"
#: Where a DEVONthink database package keeps the files it has imported.
_DATABASE_FILES = ".dtbase2/files.noindex/"


def _text(entry: object, name: str) -> str:
    value = getattr(entry, name, "")
    return value if isinstance(value, str) else ""


def _local_paths(entry: object) -> tuple[str, str]:
    """The entry's file path, and the path its raw ``file://`` source_uri names (``""`` for another scheme)."""
    uri = _text(entry, "source_uri")
    return _text(entry, "file_path"), uri.removeprefix("file://") if uri.startswith("file://") else ""


def select_dt_uri(entry: object) -> str | None:
    """Pick the ``x-devonthink-item://`` URI off a catalog entry.

    Pure function over an entry-shaped object (anything exposing
    ``meta`` and ``source_uri``). Resolution order mirrors the
    substrate at ``catalog._resolve_via_devonthink``:

    1. ``meta.devonthink_uri`` if it starts with ``x-devonthink-item://``
       (the canonical reverse-lookup recorded on entries that came in
       via DEVONthink, e.g. anything indexed via ``nx dt index``).
    2. ``source_uri`` if it starts with ``x-devonthink-item://``
       (entries registered with a DT identity from the start).
    3. ``None`` otherwise — caller decides how to surface this.
    """
    meta = getattr(entry, "meta", {}) or {}
    if isinstance(meta, dict):
        dt_uri = meta.get("devonthink_uri", "")
        if isinstance(dt_uri, str) and dt_uri.startswith(DT_SCHEME):
            return dt_uri
    source_uri = _text(entry, "source_uri")
    return source_uri if source_uri.startswith(DT_SCHEME) else None


def database_pdf_of(entry: object) -> str:
    """The entry's PDF inside a DEVONthink database package, or ``""``."""
    return next(
        (p for p in _local_paths(entry) if _DATABASE_FILES in p.lower() and p.lower().endswith(".pdf")), "",
    )


def is_dt_pdf(entry: Any) -> bool:
    """Whether *entry* is a PDF kept in DEVONthink: it has a DEVONthink URI, or its file is in a database."""
    if database_pdf_of(entry):
        return True
    return select_dt_uri(entry) is not None and any(p.lower().endswith(".pdf") for p in _local_paths(entry))


def pages_line(doc_id: str) -> str:
    """The route to the pages of the DEVONthink PDF *doc_id*, or ``""`` where ``nx dt path`` cannot run."""
    if not doc_id or sys.platform != "darwin":
        return ""
    return f"pages: nx dt path {doc_id}, then open that file with your file reader and give it a page range"


def pages_lines_for_rows(doc_ids: Sequence[str], catalog: Callable[[], Any]) -> list[str]:
    """One entry per row: the route line on the first row of each DEVONthink PDF, ``""`` elsewhere.

    *doc_ids* holds ``""`` for a row that gets no line, and anything that is not a tumbler (a chunk
    hash) is ignored. One ``resolve_many`` for the whole page; none where there is nothing to ask.
    A failed read leaves the lines out: it never breaks a search.
    """
    lines = [""] * len(doc_ids)
    wanted = sorted({d for d in doc_ids if _TUMBLER.fullmatch(d)}) if sys.platform == "darwin" else []
    if not wanted:
        return lines
    try:
        cat = catalog()
        entries = cat.resolve_many(wanted) if cat is not None else {}
    except Exception as exc:  # noqa: BLE001 — a display extra, see the docstring
        _log.debug("dt_pages_lookup_failed", error=str(exc))
        return lines
    named: set[str] = set()
    for i, doc_id in enumerate(doc_ids):
        if doc_id in entries and doc_id not in named and is_dt_pdf(entries[doc_id]):
            named.add(doc_id)
            lines[i] = pages_line(doc_id)
    return lines
