# SPDX-License-Identifier: AGPL-3.0-or-later
"""The two preamble blocks of ``/conexus:pdf-process`` that read something slow.

``pdf_files_block`` lists the PDFs under the working directory and
``knowledge_subjects_block`` lists the live knowledge subjects with their document
counts.  Both are bounded and neither raises: the command prints its preamble
whatever the file system or the engine does.

Worst case for the two together is about 10 s: ``git ls-files`` 3 s, then (when git
failed) the walk 2 s, then the subject read 5 s.
"""
from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

from nexus.bounded_subprocess import run_bounded

# ── PDF list ──────────────────────────────────────────────────────────────

#: Directories a PDF scan never enters: VCS metadata, dependency trees and caches.
_PDF_SCAN_SKIP_DIRS: frozenset[str] = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__"})
#: Paths skipped as a prefix: the agent worktrees are full copies of the checkout, so their PDFs duplicate the real ones.
_PDF_SCAN_SKIP_PATHS: tuple[tuple[str, ...], ...] = ((".claude", "worktrees"),)
_PDF_LIST_CAP: int = 20
#: ``git ls-files`` budget, seconds.
_GIT_LS_TIMEOUT: int = 3
#: The walk outside git stops at this many seconds, or this many directory entries, whichever comes first.
_PDF_WALK_DEADLINE_S: float = 2.0
_PDF_WALK_ENTRY_CAP: int = 50_000


def _pdf_path_skipped(parts: tuple[str, ...]) -> bool:
    """True when a relative path (as parts) sits under a skipped directory."""
    if any(part in _PDF_SCAN_SKIP_DIRS for part in parts[:-1]):
        return True
    return any(parts[: len(skip)] == skip for skip in _PDF_SCAN_SKIP_PATHS)


def _git_visible_pdfs(root: Path) -> list[str] | None:
    """PDFs git would show under *root* (tracked, or untracked and not ignored), or ``None`` when
    *root* is not in a git work tree or git failed.  One bounded ``git ls-files``: it honours
    ``.gitignore`` without a subprocess per directory."""
    try:
        proc = run_bounded(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard",
             "--", ":(icase)*.pdf"],
            timeout=_GIT_LS_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return [p for p in (proc.stdout or "").split("\0") if p]


def _walked_pdfs(root: Path) -> list[str]:
    """Breadth-first scan of *root* for PDFs, shallowest first, stopping at the cap, the deadline
    or the entry cap."""
    found: list[str] = []
    deadline = time.monotonic() + _PDF_WALK_DEADLINE_S
    seen = 0
    level = [root]
    try:
        while level and len(found) < _PDF_LIST_CAP:
            nxt: list[Path] = []
            for directory in level:
                if time.monotonic() >= deadline:
                    return found
                with os.scandir(directory) as it:
                    entries = sorted(it, key=lambda e: e.name)
                for entry in entries:
                    seen += 1
                    if seen > _PDF_WALK_ENTRY_CAP:
                        return found
                    rel_parts = (*directory.relative_to(root).parts, entry.name)
                    if entry.is_dir(follow_symlinks=False):
                        if not _pdf_path_skipped((*rel_parts, "")):
                            nxt.append(directory / entry.name)
                    elif entry.name.lower().endswith(".pdf") and not _pdf_path_skipped(rel_parts):
                        found.append("/".join(rel_parts))
                        if len(found) >= _PDF_LIST_CAP:
                            return found
            level = nxt
    except OSError:
        pass
    return found


def _git_mode_pdfs(root: Path, listed: list[str]) -> list[str]:
    """The shallowest *listed* paths that are still files, at most the cap: sorted first, so only
    the entries the cap can reach are stat-ed (a tracked file deleted in the work tree is still
    listed by git)."""
    candidates = sorted(
        (p for p in listed if p.lower().endswith(".pdf") and not _pdf_path_skipped(tuple(p.split("/")))),
        key=lambda p: (p.count("/"), p),
    )
    out: list[str] = []
    for p in candidates:
        if (root / p).is_file():
            out.append(p)
            if len(out) >= _PDF_LIST_CAP:
                break
    return out


def pdf_files_block(root: Path) -> list[str]:
    """Return PDF files found under *root*, up to 20, shallowest first.

    Skips ``.git``, ``.venv``, ``node_modules`` and ``.claude/worktrees`` (full copies of the
    checkout), and, inside a git work tree, anything git ignores (one ``git ls-files``).  The
    shallowest paths win the cap, so a file in the working directory is never hidden behind a
    fixture tree.

    Args:
        root: The directory to scan.

    Returns:
        ``["### PDF Files in Current Directory", ...]`` with relative paths,
        or a fallback when none found.
    """
    header = "### PDF Files in Current Directory"
    listed = _git_visible_pdfs(root)
    pdfs = _walked_pdfs(root) if listed is None else _git_mode_pdfs(root, listed)
    if not pdfs:
        return [header, "No PDF files found"]
    return [header] + pdfs


# ── Knowledge subjects ───────────────────────────────────────────────────

#: Seconds the subject listing may take before the preamble prints its fallback line.
_SUBJECTS_TIMEOUT: float = 5.0
#: Subjects printed, largest first; the rest are counted, not listed.
_SUBJECTS_LISTED: int = 40
_SUBJECTS_FALLBACK: str = (
    "(could not list subjects here; `nx collection list` shows them, "
    "the OWNER column of the knowledge rows)"
)


def _is_placeholder_subject(subject: str) -> bool:
    """True for a subject ``nx index pdf --collection`` refuses to write to (default, test, ...)."""
    from nexus.corpus import PlaceholderCollectionError, _refuse_placeholder_subject  # noqa: PLC0415 — command-local import (corpus)

    try:
        _refuse_placeholder_subject(subject)
    except PlaceholderCollectionError:
        return True
    return False


def _knowledge_subjects() -> list[tuple[str, int]]:
    """``(subject, documents)`` for every live knowledge subject a write can use, largest first.

    Rows come from the live routing listing, read STRICT so a 500 or 401 raises instead of
    reading as an empty tenant; a row's ``owner_id`` is its subject (a minted ``c<id>`` label
    is not).  Document counts come from the catalog.  Raises on any failure, including an
    unavailable catalog; the caller owns the fallback.
    """
    from nexus.catalog.factory import make_catalog_reader  # noqa: PLC0415 — command-local import (catalog)
    from nexus.db import make_t3  # noqa: PLC0415 — command-local import (db)
    from nexus.db.http_vector_client import is_live_collection_row  # noqa: PLC0415 — command-local import (http_vector_client)

    rows = [
        row for row in make_t3().list_collections("live", strict=True, routing=True)
        if isinstance(row, dict) and row.get("content_type") == "knowledge" and is_live_collection_row(row)
    ]
    reader = make_catalog_reader()
    if reader is None:
        raise RuntimeError("catalog reader unavailable")
    counts = reader.collection_doc_counts()
    docs: dict[str, int] = {}
    for row in rows:
        name = str(row.get("name", ""))
        subject = str(row.get("owner_id") or name)
        if subject and not _is_placeholder_subject(subject):
            docs[subject] = docs.get(subject, 0) + int(counts.get(name, 0))
    return sorted(docs.items(), key=lambda kv: (-kv[1], kv[0]))


def knowledge_subjects_block() -> list[str]:
    """The "Existing Indexed Collections" section: bare subject names with document counts.

    Bounded by ``_SUBJECTS_TIMEOUT`` (the read runs on a daemon thread) and by
    ``_SUBJECTS_LISTED`` lines.  Any failure or timeout prints one fallback line; it never
    raises, and a failed read is never reported as "no subjects".
    """
    header = "### Existing Indexed Collections"
    box: list[list[tuple[str, int]]] = []

    def _read() -> None:
        try:
            box.append(_knowledge_subjects())
        except Exception:  # noqa: BLE001 — a preamble probe never aborts the command
            pass

    worker = threading.Thread(target=_read, name="pdf-process-subjects", daemon=True)
    worker.start()
    worker.join(_SUBJECTS_TIMEOUT)
    if worker.is_alive() or not box:
        return [header, "", _SUBJECTS_FALLBACK]
    subjects = box[0]
    if not subjects:
        return [header, "", "(no knowledge subjects yet; the first `nx index pdf --collection <subject>` creates one)"]
    lines = [header, "", "Knowledge subjects (reuse one when it fits):"]
    lines += [f"- {name} ({n} documents)" for name, n in subjects[:_SUBJECTS_LISTED]]
    if len(subjects) > _SUBJECTS_LISTED:
        lines.append(f"- ... and {len(subjects) - _SUBJECTS_LISTED} more (`nx collection list`)")
    return lines
