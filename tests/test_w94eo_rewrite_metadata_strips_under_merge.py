# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-w94eo: ``nx collection rewrite-metadata`` strips legacy keys through
the REAL engine.

The engine merges chunk metadata instead of replacing it, so a rewrite that
sends only the canonical dict can never remove a key the stored row carries
and the canonical form lacks: the command reported "updated" on every run and
never converged. It now names those keys in ``delete_keys``. Round trip:
seed a row carrying a legacy key, rewrite, read it back, rewrite again.
"""
from __future__ import annotations

import hashlib

from nexus.db import make_t3
from nexus.db.t3 import _rewrite_collection_metadata
from nexus.metadata_schema import make_chunk_metadata
from tests._catalog_fixture_ops import give_chunks_a_live_owner
from tests._chunk_seed import seed_chunks_direct

_COLLECTION = "docs__w94eo-rewrite__bge-base-en-v15-768__v1"
_TEXT = "a chunk indexed before the canonical metadata schema existed"
_LEGACY = "store_type"


def _seed(t3) -> str:
    chash = hashlib.sha256(_TEXT.encode()).hexdigest()
    meta = make_chunk_metadata(
        content_type="markdown", chunk_text_hash=chash,
        embedding_model="bge-base-en-v15-768",
    )
    # A pre-canonical key, written the way an old client wrote it. Seeded by SQL: the engine's update-metadata
    # route refuses it from RDR-236 Phase 4 Step 2c on.
    meta[_LEGACY] = "markdown"
    # Substrate SQL with the engine's real embedding: the engine refuses an
    # ownerless upsert-chunks write from RDR-223 Phase 3 on.
    seed_chunks_direct(_COLLECTION, [chash], [_TEXT], [meta], embed=True)
    # RDR-192 Step 5 (nexus-wbfpw.10): get()/getWhere is a live-visibility
    # gated read; a raw upsert with no catalog manifest has no live owner.
    give_chunks_a_live_owner(_COLLECTION, [chash])
    return chash


def _seed_extra(chash: str, extra: dict) -> None:
    """Merge *extra* into the stored row by SQL (a repeat seed MERGES metadata, stored || incoming)."""
    seed_chunks_direct(_COLLECTION, [chash], [_TEXT], [extra], embed=True)


def _stored(t3, chash: str) -> dict:
    got = t3.get_or_create_collection(_COLLECTION).get(ids=[chash], include=["metadatas"], sensitivity="include")
    assert got["ids"] == [chash], got
    return got["metadatas"][0]


def test_rewrite_metadata_strips_a_legacy_key_and_converges(t2_service_env) -> None:
    t3 = make_t3()
    chash = _seed(t3)
    assert _LEGACY in _stored(t3, chash)  # non-vacuity: the engine kept it

    updated, skipped, total = _rewrite_collection_metadata(t3, _COLLECTION)
    assert (updated, total) == (1, 1)
    meta = _stored(t3, chash)
    assert _LEGACY not in meta, meta
    assert set(meta) <= {"chunk_text_hash", "embedding_model"}, meta  # RDR-236 Phase 4 Step 1: CHUNK keys only

    # Converged: a second run finds nothing to change.
    assert _rewrite_collection_metadata(t3, _COLLECTION) == (0, 1, 1)


def test_rewrite_metadata_keeps_bib_fields_and_strips_every_other_legacy_key(t2_service_env) -> None:
    """RDR-236 Phase 4 Step 1: the rewrite verb strips every non-CHUNK key EXCEPT ``bib_*`` and ``content_type``.
    Row-only bibliography from before the catalog bib columns may still be the only copy, so it stays until the
    Step 3 sweep (nexus-6pfgb.43), which runs after the backfill; the legacy key still goes."""
    t3 = make_t3()
    chash = _seed(t3)
    # Seeded by SQL beside the legacy key (the engine's routes refuse bib_year from Step 2c on).
    _seed_extra(chash, {"bib_year": 0})
    assert _stored(t3, chash).get("bib_year") == 0  # non-vacuity

    assert _rewrite_collection_metadata(t3, _COLLECTION)[0] == 1
    meta = _stored(t3, chash)
    assert meta.get("bib_year") == 0, meta
    assert _LEGACY not in meta, meta
    assert set(meta) <= {"chunk_text_hash", "embedding_model", "bib_year"}, meta

    assert _rewrite_collection_metadata(t3, _COLLECTION) == (0, 1, 1)
