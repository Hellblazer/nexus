# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""RDR-101 Phase 6: ``nx catalog backfill-collections`` verb.

The collections projection ships empty in existing catalogs because the
table is added by the Phase 6 schema and CollectionCreated events were
no-ops in Phases 1-5. This verb walks both T3 (live ChromaDB) and the
catalog ``documents.physical_collection`` column, unions their
collection-name sets, and emits a CollectionCreated event for each
name not already in the projection.

Conformance is decided by the projection layer via
``is_conformant_collection_name``, not by the caller.

nexus-i711w terminal deletion: ported off the local SQLite ``Catalog``
(pinned-tumbler raw INSERT seeding, ``_get_catalog`` patches,
``_db.execute`` reads) onto ``ActiveCatalog`` — the verb survives and
the CLI's own ``_get_catalog()`` resolves the same live catalog the
tests now seed.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest
from click.testing import CliRunner

from nexus.cli import main
from nexus.corpus import _write_intent_embedding_model
from tests._catalog_fixture_ops import ActiveCatalog

pytestmark = pytest.mark.t2_tenant

# RDR-204 Phase 1 follow-up (nexus-f5wwx): the engine pins an install-scoped
# embedding profile per (tenant, content_type) on first write — the backfill
# verb parses the model straight from a conformant T3 name, so a hardcoded
# "voyage-code-3" literal here 422s against the box's real (bge) profile.
#
# RDR-204 Phase 3 item 3 (nexus-ft04v.26): computed via
# _write_intent_embedding_model, not effective_embedding_model_for_writes --
# the latter now makes a REAL network call (validates against the engine's
# embedding_profile), unsafe at MODULE COLLECTION TIME with no engine
# substrate guaranteed to be resolvable yet. The intent-only helper gives
# the identical value in every correctly-configured environment (local
# mode is "structurally incapable of disagreeing" with its own profile —
# see effective_embedding_model_for_writes's own docstring).
_CODE_MODEL = _write_intent_embedding_model("code")


@pytest.fixture()
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture()
def catalog() -> ActiveCatalog:
    return ActiveCatalog()


def _seed_document(catalog: ActiveCatalog, *, tumbler: str, collection: str) -> None:
    # Was a raw pinned-tumbler INSERT; the verb only needs SOME documents
    # row whose physical_collection is *collection*.
    owner = catalog.register_owner("backfill-seed", "curator", repo_hash="")
    catalog.register(
        owner, f"doc-{tumbler}", content_type="text",
        file_path=f"/tmp/{tumbler}.md", physical_collection=collection,
    )


def _projection_names(catalog: ActiveCatalog) -> list[str]:
    return sorted(r["name"] for r in catalog.list_collections())


class _FakeT3:
    """Minimal stand-in for T3Database.list_collections.

    Returns a list of {"name": str} dicts, mirroring the real method's
    shape (matches usage in commands/t3.py prune-stale).
    """

    def __init__(self, names: list[str]) -> None:
        self._names = names

    def list_collections(self) -> list[dict]:
        return [{"name": n} for n in self._names]


def test_backfill_registers_t3_and_catalog_collections(catalog, runner):
    """Every name from T3 and from documents.physical_collection becomes
    a row in the collections projection.
    """
    fake_t3 = _FakeT3(
        names=[
            f"code__1-1__{_CODE_MODEL}__v1",  # conformant
            "knowledge__delos",              # legacy
            "rdr__nexus-571b8edd",           # legacy
        ]
    )
    _seed_document(catalog, tumbler="1.1.1", collection="docs__nexus-571b8edd")

    with patch("nexus.db.make_t3", return_value=fake_t3):
        result = runner.invoke(main, ["catalog", "backfill-collections", "--no-dry-run"])

    assert result.exit_code == 0, result.output
    assert _projection_names(catalog) == [
        f"code__1-1__{_CODE_MODEL}__v1",
        "docs__nexus-571b8edd",
        "knowledge__delos",
        "rdr__nexus-571b8edd",
    ]


# nexus-cecqy item-16 family: xfail REMOVED — the derivation now lives in
# HttpCatalogClient.register_collection, which is what this backfill loop's
# bare non-conformant branch calls. Its engine-backed twin is item 16 in
# tests/db/test_i711w_gap_xfails.py.
def test_backfill_reports_an_unregistered_quarantine_sibling_and_does_not_count_it(catalog, runner, monkeypatch):
    """nexus-ny7j4: the registration seam skips a quarantine sibling on the
    name-derived path, so backfill's non-conformant branch would otherwise
    print it under "new" without a row ever being written. The T3 listing
    already drops quarantine- names (_BYPASS_SCHEMA_PREFIXES), so the
    sibling reaches backfill only through a document's physical_collection;
    it is reported and left out of the count.

    RDR-229 P3.1 (nexus-p2m1x.17) and P4.0: the engine refuses a document under a collection with no registry row, and a fresh
    store has latched gate 3, so it reads a document's collection by id: a pre-P3.1 document (a name, a NULL id, no registry row)
    is no longer in what ``distinct_doc_collections`` answers, and no route writes one. An install upgraded from before the cut
    still answers with that name, so the answer is built here the way that install gives it: the engine's real answer plus the
    sibling's name. The rest of the verb (the T3 listing, the registry reads and writes) runs against the real engine.
    """
    from nexus.catalog.http_catalog_client import HttpCatalogClient

    fake_t3 = _FakeT3(names=[f"code__1-41__{_CODE_MODEL}__v1"])
    sibling = f"quarantine-code__1-41__{_CODE_MODEL}__v1"
    real = HttpCatalogClient.distinct_doc_collections
    monkeypatch.setattr(HttpCatalogClient, "distinct_doc_collections", lambda self: [*real(self), sibling])

    with patch("nexus.db.make_t3", return_value=fake_t3):
        result = runner.invoke(main, ["catalog", "backfill-collections", "--no-dry-run"])

    assert result.exit_code == 0, result.output
    assert _projection_names(catalog) == [f"code__1-41__{_CODE_MODEL}__v1"]
    assert "Done: 1 new" in result.output
    assert f"skipping {sibling}: a quarantine sibling" in result.output


def test_backfill_no_longer_marks_legacy_via_projector(catalog, runner):
    """RDR-229 P3.8 and P4.2 (item 11): the registration derives and writes no legacy flag (the column is gone), so
    a non-conformant name registers like a conformant one and its row carries no such key.
    """
    fake_t3 = _FakeT3(
        names=[
            f"code__1-1__{_CODE_MODEL}__v1",
            "knowledge__delos",
        ]
    )

    with patch("nexus.db.make_t3", return_value=fake_t3):
        result = runner.invoke(main, ["catalog", "backfill-collections", "--no-dry-run"])

    assert result.exit_code == 0, result.output
    for name in ("knowledge__delos", f"code__1-1__{_CODE_MODEL}__v1"):
        row = catalog.get_collection(name)
        assert row is not None and "legacy_grandfathered" not in row


def test_backfill_idempotent(catalog, runner):
    """Re-running backfill on an already-backfilled catalog produces
    one row per name (no duplicates) and reports zero new rows.
    """
    fake_t3 = _FakeT3(names=["knowledge__delos"])

    with patch("nexus.db.make_t3", return_value=fake_t3):
        runner.invoke(main, ["catalog", "backfill-collections", "--no-dry-run"])
        result = runner.invoke(main, ["catalog", "backfill-collections", "--no-dry-run"])

    assert result.exit_code == 0
    rows = [r for r in catalog.list_collections()
            if r["name"] == "knowledge__delos"]
    assert len(rows) == 1


def test_backfill_dry_run_no_writes(catalog, runner):
    """``--dry-run`` reports the candidates and writes nothing."""
    fake_t3 = _FakeT3(names=["knowledge__delos", "docs__nexus-571b8edd"])
    before = _projection_names(catalog)

    with patch("nexus.db.make_t3", return_value=fake_t3):
        result = runner.invoke(
            main, ["catalog", "backfill-collections", "--dry-run"],
        )

    assert result.exit_code == 0, result.output
    assert "knowledge__delos" in result.output
    assert "docs__nexus-571b8edd" in result.output
    assert "would register" in result.output
    assert _projection_names(catalog) == before


def test_backfill_empty_t3_and_catalog(catalog, runner):
    """Nothing to backfill produces a clean zero summary."""
    fake_t3 = _FakeT3(names=[])

    with patch("nexus.db.make_t3", return_value=fake_t3):
        result = runner.invoke(main, ["catalog", "backfill-collections", "--no-dry-run"])

    assert result.exit_code == 0
    assert "Nothing to backfill" in result.output
    assert "0 new" in result.output


def test_backfill_skips_already_registered(catalog, runner):
    """Names already in the collections projection are not re-emitted."""
    catalog.register_collection("knowledge__delos")
    fake_t3 = _FakeT3(names=["knowledge__delos", "docs__nexus-571b8edd"])

    with patch("nexus.db.make_t3", return_value=fake_t3):
        result = runner.invoke(main, ["catalog", "backfill-collections", "--no-dry-run"])

    assert result.exit_code == 0, result.output
    assert _projection_names(catalog) == [
        "docs__nexus-571b8edd", "knowledge__delos",
    ]
    assert "Done: 1 new" in result.output


def test_backfill_aborts_on_t3_failure(catalog, runner):
    """T3 list_collections raising must abort the verb with a non-zero
    exit, NOT silently fall back to a catalog-only partial backfill.

    A partial backfill is operationally hostile: the operator gets a
    green exit and half the projection missing. Re-running the verb
    after T3 recovers would silently fix it, but the operator never
    learned T3 was down to begin with.
    """
    class _BrokenT3:
        def list_collections(self):
            raise RuntimeError("t3 unreachable")

    _seed_document(catalog, tumbler="1.1.1", collection="docs__nexus-571b8edd")
    before = _projection_names(catalog)

    with patch("nexus.db.make_t3", return_value=_BrokenT3()):
        result = runner.invoke(
            main, ["catalog", "backfill-collections", "--no-dry-run"],
        )
    assert result.exit_code != 0
    assert "Failed to list T3 collections" in result.output
    # No partial backfill happened.
    assert _projection_names(catalog) == before


def test_backfill_registers_conformant_name_with_its_own_version_segment(catalog, runner):
    """nexus-ft04v.27: a conformant name whose ``v<n>`` segment is NOT
    ``v1`` must still register with that real version -- proves
    model_version is read off the name (via the funnel-style
    ``model_version_for_collection_name`` helper), not hardcoded, now
    that the retired ``parse_conformant_collection_name`` no longer backs
    this site."""
    name = f"code__1-1__{_CODE_MODEL}__v2"
    fake_t3 = _FakeT3(names=[name])

    with patch("nexus.db.make_t3", return_value=fake_t3):
        result = runner.invoke(main, ["catalog", "backfill-collections", "--no-dry-run"])

    assert result.exit_code == 0, result.output
    row = catalog.get_collection(name)
    assert row is not None, f"{name!r} was not registered: {_projection_names(catalog)}"
    assert row["content_type"] == "code"
    assert row["owner_id"] == "1-1"
    assert row["embedding_model"] == _CODE_MODEL
    assert row["model_version"] == "v2"
