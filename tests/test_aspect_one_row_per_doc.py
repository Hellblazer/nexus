# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Every Python writer leaves ONE aspect row per document (nexus-bocft).

``T2Database.complete_aspect`` is the one persist call the queue worker, ``nx enrich aspects``
and a re-index's enqueue-then-worker path all go through. A document that comes back under a
new ``source_path`` (a PDF re-indexed from another path enqueues the new path; the enrich verb
keys a note by title where the worker keyed it by chunk hash) used to gain a second row. After a
successful upsert for ``(doc_id D, source_path P)``, the rows D holds under another
``source_path`` in that collection are now removed.

Real engine substrate: real catalog documents, real rows. The control document keeps its row
(the sweep is scoped to D), a same-path re-extraction overwrites in place, and a write the
confidence gate refuses removes nothing.

VACUITY (shown red before the fix): with ``complete_aspect`` upserting and nothing else, the
second write leaves two rows for D and the first assertion fails.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from nexus.db.t2.records import AspectRecord
from tests._catalog_fixture_ops import register_real_doc_id

COLLECTION = "knowledge__delos"


def _record(doc_id: str, source_path: str, *, at: str) -> AspectRecord:
    return AspectRecord(
        collection=COLLECTION, source_path=source_path, problem_formulation="pf",
        proposed_method=None, experimental_datasets=[], experimental_baselines=[],
        experimental_results=None, extras={}, confidence=0.9, extracted_at=at,
        model_version="test-model", extractor_name="test", source_uri=None,
        doc_id=doc_id, salient_sentences=[],
    )


def _paths(db, doc_id: str) -> list[str]:
    return sorted(
        r.source_path for r in db.document_aspects.list_by_collection(COLLECTION)
        if r.doc_id == doc_id
    )


@pytest.mark.t2_tenant
def test_a_document_under_a_new_source_path_keeps_one_row(tmp_path: Path) -> None:
    from nexus.db.t2 import T2Database  # noqa: PLC0415 — deferred: heavy import, kept out of collection

    moved = register_real_doc_id(title="one row moved", physical_collection=COLLECTION)
    control = register_real_doc_id(title="one row control", physical_collection=COLLECTION)
    with T2Database(tmp_path / "t2.db") as db:
        def write(doc_id: str, path: str, at: str) -> bool:
            return db.complete_aspect(dataclasses.asdict(_record(doc_id, path, at=at)))

        assert write(moved, "a" * 64, "2026-11-28T10:00:00+00:00"), "step 1: first write"
        assert write(control, "/control/kept.md", "2026-11-28T10:00:00+00:00"), "step 1: control write"
        assert _paths(db, moved) == ["a" * 64]

        # Re-index from another path: the worker enqueues the new path for the same tumbler.
        assert write(moved, "/papers/new-home.pdf", "2026-11-28T11:00:00+00:00"), "step 2: new path"
        assert _paths(db, moved) == ["/papers/new-home.pdf"], "step 2: the old-path row must be gone"
        assert _paths(db, control) == ["/control/kept.md"], "step 2: another document's row is untouched"

        # A third identity (the enrich verb's title key) replaces the second.
        assert write(moved, "one row moved", "2026-11-28T12:00:00+00:00"), "step 3: title key"
        assert _paths(db, moved) == ["one row moved"], "step 3: still exactly one row"

        # A plain re-extraction at the same path overwrites in place.
        assert write(moved, "one row moved", "2026-11-28T13:00:00+00:00"), "step 4: same path"
        rows = [r for r in db.document_aspects.list_by_collection(COLLECTION) if r.doc_id == moved]
        assert [(r.source_path, r.extracted_at[:13]) for r in rows] == [("one row moved", "2026-11-28T13")]

        # The confidence gate refuses a row below 0.3 (upsert returns False): the row the document
        # already has must survive, because cleanup follows a STORED write only.
        weak = dataclasses.replace(_record(moved, "/refused.md", at="2026-11-28T14:00:00+00:00"), confidence=0.1)
        assert db.complete_aspect(dataclasses.asdict(weak)) is False, "step 5: the gate refuses"
        assert _paths(db, moved) == ["one row moved"], "step 5: a refused write removes nothing"
