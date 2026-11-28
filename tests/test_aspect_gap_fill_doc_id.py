# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The gap-fill and ``aspects-list --missing`` match on ``doc_id``, not ``source_path`` (nexus-bocft).

A note stored through MCP gets its aspect row from the queue worker under its CHUNK HASH;
``nx enrich aspects`` looked for it under ``file_path or title`` and found nothing, so it
paid to extract the document again and wrote a second row (live, 2026-11-28: four notes in
``knowledge__agent-orchestration``). ``doc_id`` is the catalog tumbler, the row's real
identity, so a catalog entry whose tumbler already has a row under ANY ``source_path`` is
covered.

Runs on the real engine substrate: a real catalog document, a real aspect row keyed the
way the worker keys it, and the production ``_select_entries`` / ``aspects-list`` reading
both back. The control entry (no row at all) keeps the selection from passing vacuously.

VACUITY (shown red before the fix): with ``_select_entries`` and ``aspects_list_cmd`` still
comparing ``_aspect_identity(e)`` against ``source_path``, both assertions on the covered
note fail (the note is selected / listed as a gap).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from nexus.commands.enrich import _aspect_identity, _select_entries, aspects_list_cmd
from nexus.db.t2.records import AspectRecord
from tests._catalog_fixture_ops import register_real_doc_id

COLLECTION = "knowledge__delos"
_CHASH = "c" * 64


def _row(doc_id: str, source_path: str) -> AspectRecord:
    return AspectRecord(
        collection=COLLECTION, source_path=source_path, problem_formulation="pf",
        proposed_method=None, experimental_datasets=[], experimental_baselines=[],
        experimental_results=None, extras={}, confidence=0.9,
        extracted_at="2026-11-28T10:00:00+00:00", model_version="test-model",
        extractor_name="test", source_uri=None, doc_id=doc_id, salient_sentences=[],
    )


@pytest.mark.t2_tenant
def test_an_entry_with_a_row_under_another_source_path_is_covered(tmp_path: Path) -> None:
    from nexus.db.t2 import T2Database  # noqa: PLC0415 — deferred: heavy import, kept out of collection

    title = f"gap fill doc id {os.getpid()}"
    covered = register_real_doc_id(title=f"{title} covered", physical_collection=COLLECTION)
    gap = register_real_doc_id(title=f"{title} gap", physical_collection=COLLECTION)
    with T2Database(tmp_path / "t2.db") as db:
        # The worker's key for a note: the chunk hash, which is neither file_path nor title.
        assert db.document_aspects.upsert(_row(covered, _CHASH)) is True

    selected = _select_entries(collection=COLLECTION, re_extract=False, extractor_version="1")
    assert selected is not None
    got = {str(e.tumbler) for e in selected}
    assert gap in got, "the control entry has no row and must still be selected"
    assert covered not in got, (
        "the entry's tumbler already has a row (keyed by chunk hash); the gap-fill must not pay to extract it again"
    )

    result = CliRunner().invoke(aspects_list_cmd, ["--collection", COLLECTION, "--missing", "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    gaps = {g["tumbler"] for g in report["gaps"]}
    assert gap in gaps, "the control entry is a gap in --missing too"
    assert covered not in gaps, "--missing lists the covered note as a gap"
    assert gaps == got, "the two verbs must agree on what is missing"
    assert report["orphaned_aspect_rows"] == [], (
        "the hash-keyed row belongs to a live entry by doc_id; it is not an orphan"
    )
    assert _aspect_identity(next(e for e in selected if str(e.tumbler) == gap)) != _CHASH
