# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``nx enrich aspects-duplicates``: list documents that hold more than one aspect row, and
clean them on request (nexus-bocft).

Rows written before the one-row-per-doc_id rule (or by a writer outside ``complete_aspect``)
left duplicates behind. The verb is read-only by default; ``--apply`` deletes every row but the
one it names as kept (newest ``extracted_at`` as an INSTANT, then ``source_path``). Nothing runs it
for you: no boot-time or implicit migration.

Real engine substrate. The duplicates are planted with ``document_aspects.upsert`` directly,
which is how they came to exist. Document C is the ordering trap: its newer row has the
LEXICALLY smaller ``extracted_at`` (a different UTC offset), so a string sort keeps the wrong one.

VACUITY (shown red before the fix): the verb did not exist (``No such command``, exit 2).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from nexus.commands.enrich import enrich
from nexus.db.t2.records import AspectRecord
from tests._catalog_fixture_ops import register_real_doc_id

COLLECTION = "knowledge__delos"


def _row(doc_id: str, source_path: str, at: str) -> AspectRecord:
    return AspectRecord(
        collection=COLLECTION, source_path=source_path, problem_formulation="pf",
        proposed_method=None, experimental_datasets=[], experimental_baselines=[],
        experimental_results=None, extras={}, confidence=0.9, extracted_at=at,
        model_version="test-model", extractor_name="test", source_uri=None,
        doc_id=doc_id, salient_sentences=[],
    )


def _run(*args: str):
    return CliRunner().invoke(enrich, ["aspects-duplicates", *args])


@pytest.mark.t2_tenant
def test_the_report_lists_duplicates_and_apply_cleans_them(tmp_path: Path) -> None:
    from nexus.db.t2 import T2Database  # noqa: PLC0415 — deferred: heavy import, kept out of collection

    a = register_real_doc_id(title="dup report a", physical_collection=COLLECTION)
    single = register_real_doc_id(title="dup report single", physical_collection=COLLECTION)
    c = register_real_doc_id(title="dup report c", physical_collection=COLLECTION)
    with T2Database(tmp_path / "t2.db") as db:
        for r in (
            _row(a, "a" * 64, "2026-11-28T10:00:00+00:00"),
            _row(a, "/papers/a.pdf", "2026-11-28T11:00:00+00:00"),
            _row(single, "/papers/single.pdf", "2026-11-28T10:00:00+00:00"),
            _row(c, "c-old", "2026-11-28T10:00:00+00:00"),
            _row(c, "c-new", "2026-11-28T09:00:00-05:00"),  # 14:00Z: newer, though it sorts first as text
        ):
            assert db.document_aspects.upsert(r) is True

        def paths() -> list[str]:
            return sorted(r.source_path for r in db.document_aspects.list_by_collection(COLLECTION))

        everything = sorted(["a" * 64, "/papers/a.pdf", "/papers/single.pdf", "c-old", "c-new"])
        assert paths() == everything, "step 0: the duplicates are planted"

        # Report, every collection (no --collection), read-only.
        result = _run("--json")
        assert result.exit_code == 0, result.output
        report = json.loads(result.stdout)
        groups = {g["doc_id"]: g for g in report["duplicates"] if g["collection"] == COLLECTION}
        assert set(groups) == {a, c}, "step 1: exactly the two duplicated documents, not the single one"
        assert groups[a]["keep"]["source_path"] == "/papers/a.pdf"
        assert [d["source_path"] for d in groups[a]["drop"]] == ["a" * 64]
        assert groups[c]["keep"]["source_path"] == "c-new", "step 1: newest by instant, not by string"
        assert [d["source_path"] for d in groups[c]["drop"]] == ["c-old"]
        assert report["applied"] is False and report["deleted"] == []
        assert paths() == everything, "step 1: the report deleted nothing"

        # --apply, one collection: deletes the others, prints what it deleted.
        result = _run("--collection", COLLECTION, "--apply")
        assert result.exit_code == 0, result.output
        assert "deleted" in result.output.lower() and "c-old" in result.output and ("a" * 64) in result.output
        assert paths() == sorted(["/papers/a.pdf", "/papers/single.pdf", "c-new"]), "step 2: one row per document"

        # Idempotent: a second run finds nothing to do.
        result = _run("--collection", COLLECTION, "--json")
        assert json.loads(result.stdout)["duplicates"] == [], "step 3: clean"
