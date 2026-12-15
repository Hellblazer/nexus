# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-emptychunk-client: a repo-walk PDF that chunks to nothing is a recorded per-file skip.

``_index_pdf_file`` used to return 0 for it, the same value as "unchanged, skipped", so the walk
reported success for a registered document that never got a chunk. It now fence-fails the document
and raises ``UnextractableContentError``, the type ``run_file_loop`` skips per file (and the one
``prose_indexer`` raises for the same condition); ``UnchunkableContentError`` would not be caught
there and would abort the whole walk.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from nexus.errors import UnextractableContentError
from nexus.indexer import _index_pdf_file
from nexus.indexer_utils import run_file_loop

_DOC = "1.1.blankpdf"


def _index(pdf: Path, tmp_path: Path) -> int:
    return _index_pdf_file(
        pdf, tmp_path, "docs__repo__voyage-context-3__v1", "voyage-context-3", None, MagicMock(), "",
        "2026-12-14T00:00:00+00:00", 0.0,
        force=True, embed_fn=lambda texts: [[] for _ in texts],
        doc_id_resolver=lambda _p: _DOC, hooks=None, batcher=None,
    )


@pytest.fixture
def chunks_to_nothing():
    with patch("nexus.doc_indexer._pdf_chunks", return_value=[]), \
            patch("nexus.sensitive_write.catalog_sensitive", return_value=False), \
            patch("nexus.doc_indexer._fence_fail") as fence_fail:
        yield fence_fail


def test_pdf_that_chunks_to_nothing_fence_fails_and_raises(tmp_path, chunks_to_nothing):
    pdf = tmp_path / "blank.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    with pytest.raises(UnextractableContentError, match="no chunks produced"):
        _index(pdf, tmp_path)
    chunks_to_nothing.assert_called_once()
    assert chunks_to_nothing.call_args.args[0] == _DOC


def test_one_such_pdf_does_not_abort_the_walk(tmp_path, chunks_to_nothing):
    blank = tmp_path / "blank.pdf"
    blank.write_bytes(b"%PDF-1.4\n")
    good = tmp_path / "good.pdf"
    good.write_bytes(b"%PDF-1.4\n")
    skipped: list[tuple[Path, str, str]] = []

    def index_one(file: Path, score: float, timers: object | None) -> int:
        return _index(file, tmp_path) if file == blank else 3

    written = run_file_loop(
        [(1.0, blank), (0.5, good)], index_one, concurrency=1,
        on_file=None, on_stage_timers=None,
        on_skip=lambda f, reason, cls: skipped.append((f, reason, cls)),
    )
    assert written == 1, "the second PDF is still indexed"
    assert [(f, cls) for f, _r, cls in skipped] == [(blank, "UnextractableContentError")]
    assert "no chunks produced" in skipped[0][1]
