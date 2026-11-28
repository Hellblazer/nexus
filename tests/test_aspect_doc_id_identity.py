# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``doc_id`` is the identity of an aspect row; ``source_path`` is only the upsert key (nexus-bocft).

Writers chose different ``source_path`` values for one document (the queue worker keys a note by
its chunk hash, ``nx enrich aspects`` by ``file_path or title``, a re-index by the new path), so a
document could hold several rows and the gap-fill, which compared ``source_path`` and never
``doc_id``, paid to extract it again (live, 2026-11-28: four notes in one collection).

ONE scenario on the real engine substrate (one tenant: the three behaviours share a collection and
a journey, and a tenant per behaviour would raise the storage-touch ceiling), each step on its own
documents and named in its assertion messages:

1. gap-fill: an entry whose tumbler has a row under another ``source_path`` is NOT selected by
   ``_select_entries`` and is not a gap in ``aspects-list --missing``; a control entry with no row is.
2. writer: ``complete_aspect`` (the one persist call the queue worker, ``nx enrich aspects`` and a
   re-index all use) leaves one row per document when it comes back under a new ``source_path``;
   another document's row is untouched, a same-path re-extraction overwrites in place, and a write
   the confidence gate refuses removes nothing.
3. report: ``nx enrich aspects-duplicates`` lists planted duplicates (read-only), ``--apply`` deletes
   all but the kept row and prints what it deleted. Document C is the ordering trap: its newer row has
   the lexically SMALLER ``extracted_at`` (another UTC offset), so a string sort keeps the wrong one.

VACUITY (each step shown red before its fix, recorded in the bead): step 1 with the gap-fill still
comparing ``_aspect_identity(e)`` to ``source_path`` (the covered note is selected); step 2 with
``complete_aspect`` upserting and nothing else (two rows after the move); step 3 before the verb
existed (``No such command``, exit 2).
"""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from nexus.commands.enrich import _select_entries, aspects_list_cmd, enrich
from nexus.db.t2.records import AspectRecord
from tests._catalog_fixture_ops import register_real_doc_id

COLLECTION = "knowledge__delos"
_CHASH = "c" * 64


def _row(doc_id: str, source_path: str, at: str = "2026-11-28T10:00:00+00:00") -> AspectRecord:
    return AspectRecord(
        collection=COLLECTION, source_path=source_path, problem_formulation="pf",
        proposed_method=None, experimental_datasets=[], experimental_baselines=[],
        experimental_results=None, extras={}, confidence=0.9, extracted_at=at,
        model_version="test-model", extractor_name="test", source_uri=None,
        doc_id=doc_id, salient_sentences=[],
    )


@pytest.mark.t2_tenant
def test_doc_id_is_the_identity_of_an_aspect_row(tmp_path: Path) -> None:
    from nexus.db.t2 import T2Database  # noqa: PLC0415 — deferred: heavy import, kept out of collection

    covered = register_real_doc_id(title="identity covered", physical_collection=COLLECTION)
    gap = register_real_doc_id(title="identity gap", physical_collection=COLLECTION)
    moved = register_real_doc_id(title="identity moved", physical_collection=COLLECTION)
    control = register_real_doc_id(title="identity control", physical_collection=COLLECTION)
    dup_a = register_real_doc_id(title="identity dup a", physical_collection=COLLECTION)
    dup_single = register_real_doc_id(title="identity dup single", physical_collection=COLLECTION)
    dup_c = register_real_doc_id(title="identity dup c", physical_collection=COLLECTION)

    with T2Database(tmp_path / "t2.db") as db:
        def paths(*doc_ids: str) -> list[str]:
            return sorted(
                r.source_path for r in db.document_aspects.list_by_collection(COLLECTION)
                if r.doc_id in doc_ids
            )

        def write(doc_id: str, path: str, at: str) -> bool:
            return db.complete_aspect(dataclasses.asdict(_row(doc_id, path, at)))

        # ── 1. gap-fill and --missing match on doc_id ────────────────────────────────────
        # The worker's key for a note is the chunk hash: neither file_path nor title.
        assert db.document_aspects.upsert(_row(covered, _CHASH)) is True

        selected = _select_entries(collection=COLLECTION, re_extract=False, extractor_version="1")
        assert selected is not None
        got = {str(e.tumbler) for e in selected}
        assert gap in got, "step 1: the control entry has no row and must still be selected"
        assert covered not in got, "step 1: a row under another source_path covers the entry; the gap-fill must not pay again"

        result = CliRunner().invoke(aspects_list_cmd, ["--collection", COLLECTION, "--missing", "--json"])
        assert result.exit_code == 0, result.output
        report = json.loads(result.stdout)
        gaps = {g["tumbler"] for g in report["gaps"]}
        assert gap in gaps and covered not in gaps, "step 1: --missing agrees with the gap-fill"
        assert gaps == got, "step 1: the two verbs must agree on what is missing"
        assert _CHASH not in report["orphaned_aspect_rows"], (
            "step 1: the hash-keyed row belongs to a live entry by doc_id; it is not an orphan"
        )

        # ── 2. complete_aspect leaves one row per doc_id ─────────────────────────────────
        assert write(moved, "a" * 64, "2026-11-28T10:00:00+00:00"), "step 2: first write"
        assert write(control, "/control/kept.md", "2026-11-28T10:00:00+00:00"), "step 2: control write"
        assert paths(moved) == ["a" * 64]

        # Re-index from another path: the worker enqueues the new path for the same tumbler.
        assert write(moved, "/papers/new-home.pdf", "2026-11-28T11:00:00+00:00"), "step 2: new path"
        assert paths(moved) == ["/papers/new-home.pdf"], "step 2: the old-path row must be gone"
        assert paths(control) == ["/control/kept.md"], "step 2: another document's row is untouched"

        # A third identity (the enrich verb's title key) replaces the second.
        assert write(moved, "identity moved", "2026-11-28T12:00:00+00:00"), "step 2: title key"
        assert paths(moved) == ["identity moved"], "step 2: still exactly one row"

        # A plain re-extraction at the same path overwrites in place.
        assert write(moved, "identity moved", "2026-11-28T13:00:00+00:00"), "step 2: same path"
        rows = [r for r in db.document_aspects.list_by_collection(COLLECTION) if r.doc_id == moved]
        assert [(r.source_path, r.extracted_at[:13]) for r in rows] == [("identity moved", "2026-11-28T13")]

        # The confidence gate refuses a row below 0.3 (upsert returns False): the row the
        # document already has must survive, because cleanup follows a STORED write only.
        weak = dataclasses.replace(_row(moved, "/refused.md", "2026-11-28T14:00:00+00:00"), confidence=0.1)
        assert db.complete_aspect(dataclasses.asdict(weak)) is False, "step 2: the gate refuses"
        assert paths(moved) == ["identity moved"], "step 2: a refused write removes nothing"

        # ── 3. aspects-duplicates reports and cleans planted duplicates ───────────────────
        # Planted with upsert directly, which is how they came to exist.
        hash_b = "a" * 63 + "b"
        for r in (
            _row(dup_a, hash_b, "2026-11-28T10:00:00+00:00"),
            _row(dup_a, "/papers/a.pdf", "2026-11-28T11:00:00+00:00"),
            _row(dup_single, "/papers/single.pdf"),
            _row(dup_c, "c-old", "2026-11-28T10:00:00+00:00"),
            _row(dup_c, "c-new", "2026-11-28T09:00:00-05:00"),  # 14:00Z: newer, though it sorts first as text
        ):
            assert db.document_aspects.upsert(r) is True
        dup_ids = (dup_a, dup_single, dup_c)
        planted = sorted([hash_b, "/papers/a.pdf", "/papers/single.pdf", "c-old", "c-new"])
        assert paths(*dup_ids) == planted, "step 3: the duplicates are planted"

        # Report over every collection (no --collection), read-only.
        result = CliRunner().invoke(enrich, ["aspects-duplicates", "--json"])
        assert result.exit_code == 0, result.output
        out = json.loads(result.stdout)
        groups = {g["doc_id"]: g for g in out["duplicates"] if g["collection"] == COLLECTION}
        assert set(groups) == {dup_a, dup_c}, "step 3: exactly the two duplicated documents; steps 1 and 2 left none"
        assert groups[dup_a]["keep"]["source_path"] == "/papers/a.pdf"
        assert [d["source_path"] for d in groups[dup_a]["drop"]] == [hash_b]
        assert groups[dup_c]["keep"]["source_path"] == "c-new", "step 3: newest by instant, not by string"
        assert [d["source_path"] for d in groups[dup_c]["drop"]] == ["c-old"]
        assert out["applied"] is False and out["deleted"] == []
        assert paths(*dup_ids) == planted, "step 3: the report deleted nothing"

        # --apply, one collection: deletes the others, prints what it deleted.
        result = CliRunner().invoke(enrich, ["aspects-duplicates", "--collection", COLLECTION, "--apply"])
        assert result.exit_code == 0, result.output
        assert "c-old" in result.output and hash_b in result.output, "step 3: names what it deleted"
        assert paths(*dup_ids) == sorted(["/papers/a.pdf", "/papers/single.pdf", "c-new"]), "step 3: one row per document"

        # Idempotent: a second run finds nothing to do.
        result = CliRunner().invoke(enrich, ["aspects-duplicates", "--collection", COLLECTION, "--json"])
        assert json.loads(result.stdout)["duplicates"] == [], "step 3: clean"
