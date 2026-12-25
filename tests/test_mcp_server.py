# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for nexus MCP server tools.

All tests use injected clients -- no API keys or network required.
- T1: chromadb.EphemeralClient (bundled ONNX MiniLM)
- T2: temp-file SQLite via T2Database
- T3: chromadb.EphemeralClient with DefaultEmbeddingFunction override
"""
from __future__ import annotations
from nexus.db.minilm_direct import MiniLMDirectEmbeddingFunction

import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from nexus.db.t1 import T1Database
from nexus.db.t2 import T2Database
from nexus.db.t3 import T3Database, VerifyResult
from nexus.mcp.core import _t2_ctx
from nexus.mcp_server import (
    _get_collection_names,
    _inject_t1,
    _inject_t3,
    _reset_singletons,
    _search_render,
    collection_info,
    collection_list,
    collection_verify,
    memory_get,
    memory_put,
    memory_search,
    answer_plan_save,
    answer_plan_delete,
    answer_plan_search,
    query,
    scratch,
    scratch_manage,
    search,
    store_delete,
    store_get,
    store_list,
    store_put,
)
from nexus.types import SearchResult
from tests._catalog_fixture_ops import seed_manifest_chunks
from tests.conftest import make_vector_test_client
from tests._module_seam import module_time

# RDR-109 Phase 2: this file asserts cloud-mode canonical behavior
# (voyage-* embedder names, canonical-set defaults). The cloud_mode
# fixture sets credentials and forces ``is_local_mode()`` to False so
# the assertions hold regardless of the host environment.
#
# RDR-204 Phase 1 (nexus-f5wwx) latent-mismatch note: this module-wide
# cloud_mode was ALWAYS a client-side-only mock — it patches
# ``nexus.config.is_local_mode``, never anything the already-running
# Java test-engine substrate (``t2_service_env``/``ensure_engine``)
# reads, and that substrate always boots local mode with the bge-768
# profile. Pre-Phase-1, the mismatch was invisible: the engine
# auto-registered a collection with whatever model the client claimed
# on first write, silently. Phase 1 made the engine the profile
# authority (a register call naming a model that disagrees with the
# real profile is a 422), which surfaces this file's latent defect for
# every ``store_put``-touching test: the client believes cloud/voyage,
# the substrate is local/bge, and the two now visibly disagree instead
# of silently diverging — exactly the GH #667 class RDR-204 closes.
# The ``local_mode_write`` fixture below re-patches ``is_local_mode``
# back to True for the specific tests that reach the real substrate
# write, so the client's belief matches the substrate's reality; every
# other test in this file keeps asserting cloud-mode dispatch logic
# (corpus resolution, embedder-name defaults) that never touches a
# real write and is unaffected.
pytestmark = pytest.mark.usefixtures("cloud_mode")

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


@pytest.fixture()
def local_mode_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo this module's cloud_mode mock for a test that reaches the
    REAL substrate write (store_put's manifest write / real
    register_collection call) — see the module docstring's RDR-204
    Phase 1 note. Depends on cloud_mode having already run (module
    ``pytestmark``), so this must be requested AFTER it resolves,
    which pytest guarantees here since fixtures from ``usefixtures``
    apply before a test's own explicit fixture parameters.
    """
    monkeypatch.setattr("nexus.config.is_local_mode", lambda: True)


def _service_reachable() -> bool:
    # nexus-o06g4: the spawned nx-mcp inherits cloud_mode env (is_local_mode
    # False) so its scratch/memory round-trip routes to the nexus-service.
    # Skip the live round-trip when no service endpoint resolves, instead of
    # false-failing with an AssertionError on an unreachable backend.
    try:
        from nexus.db.service_endpoint import resolve_service_config
        resolve_service_config()
        return True
    except Exception:
        return False


# ── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _reset():
    _reset_singletons()
    yield
    _reset_singletons()


@pytest.fixture()
def t1():
    client = make_vector_test_client()
    db = T1Database(session_id="test-session", client=client)
    _inject_t1(db)
    return db


@pytest.fixture()
def t1_isolated():
    client = make_vector_test_client()
    db = T1Database(session_id="test-session-iso", client=client)
    _inject_t1(db, isolated=True)
    return db


@pytest.fixture()
def t2_path():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        yield Path(f.name)


def _clear_ephemeral_collections(client) -> None:
    """Delete every collection in the client.

    Historical (nexus-st976): ``chromadb.EphemeralClient`` instances
    shared ONE in-process backend, so collections created by another
    test file's T3 fixture survived into a "fresh" client. The RDR-155
    P4b ``InMemoryVectorClient`` has real per-instance isolation, making
    this a no-op safeguard on a fresh client. ``store_put``
    resolves ``collection="fixture-subject"`` via ``t3_collection_name``, which
    probes ``list_collections()`` for a unique ``knowledge__*`` match and
    returns it verbatim — so a single leaked ``knowledge__<owner>__...``
    collection silently re-targets the write/read away from the expected
    ``knowledge__knowledge`` name. Clearing on entry (and teardown) makes
    the fixture order-independent.
    """
    for c in client.list_collections():
        name = getattr(c, "name", c)
        try:
            client.delete_collection(name)
        except Exception:  # noqa: BLE001 — best-effort cleanup of leaked shared-backend state
            pass


@pytest.fixture()
def t3(monkeypatch):
    client = make_vector_test_client()
    _clear_ephemeral_collections(client)
    ef = MiniLMDirectEmbeddingFunction()
    db = T3Database(_client=client, _ef_override=ef)
    _inject_t3(db)
    # RDR-223 P2.2 (nexus-z0o2p.12): store_put's note write is one request to the
    # real engine. These tests use store_put only to have a note to list, search or
    # get from this fake T3, so its note lands here (see tests/_note_write_double.py).
    from tests._note_write_double import route_note_writes_to

    route_note_writes_to(monkeypatch, db)

    # RDR-192 Step 3a (nexus-wbfpw.28): a real store_put/promote manifest
    # write now rolls back the whole call when it can't find the chash's
    # matching REAL nexus.chunks row, instead of degrading silently. This
    # fixture's T3 is a purely in-memory fake, so every real .put() here
    # needs the same FK-satisfying seed the suite's many hand-written
    # _seed_for_store_put helpers provide, done once here rather than at
    # each of this file's ~dozen store_put call sites.
    #
    # Registers the collection directly with the box's real (bge) model
    # first, exactly like tests/test_store_cmd.py's ``_seed_for_store_put``
    # (see that helper's docstring): this test's collections auto-promote
    # to a voyage-context-3-named 4-segment form, but the engine's
    # "knowledge" content_type embedding_profile was already locked to
    # bge by an earlier collection's first touch (one profile per
    # content_type, tenant-wide) — a plain ``upsert_chunks`` call would
    # try to register the voyage name for real and 422/EmbeddingProfile-
    # MismatchError against that lock. Caching the name in
    # ``_REGISTERED_COLLECTIONS`` stops this bead's own registration-retry
    # wiring from re-attempting that conflicting voyage registration
    # underneath the chunk write.
    import hashlib as _hashlib

    from nexus.corpus import _REGISTERED_COLLECTIONS, collection_registration_kwargs
    from nexus.db.local_ef import _MODEL_TOKENS, _TIER1_MODEL
    import tests._catalog_fixture_ops as _cfo

    _real_put = db.put
    _seeded_collections: set[str] = set()

    def _put_and_seed_manifest_chunk(*args: object, **kwargs: object) -> str:
        content = kwargs.get("content", args[0] if args else "")
        collection = kwargs.get("collection", args[1] if len(args) > 1 else "")
        if content and collection:
            col_name = str(collection)
            if col_name not in _seeded_collections:
                try:
                    from nexus.catalog.factory import make_catalog_writer

                    reg_kwargs = collection_registration_kwargs(col_name)
                    reg_kwargs["embedding_model"] = _MODEL_TOKENS[_TIER1_MODEL]
                    writer = make_catalog_writer()
                    try:
                        writer.register_collection(col_name, **reg_kwargs)
                    finally:
                        writer.close()
                    _REGISTERED_COLLECTIONS.add(col_name)
                except Exception:  # noqa: BLE001 — best-effort seed; a real failure surfaces from the actual manifest write below, unmasked
                    pass
                _seeded_collections.add(col_name)
            chash = _hashlib.sha256(str(content).encode()).hexdigest()
            try:
                # Looked up at call time so a test whose manifest write is
                # stubbed can turn the seed off (see the Greenfield test).
                _cfo.seed_manifest_chunks(col_name, [chash])
            except Exception:  # noqa: BLE001 — best-effort seed; a real failure surfaces from the actual manifest write below, unmasked
                pass
        return _real_put(*args, **kwargs)

    db.put = _put_and_seed_manifest_chunk

    yield db
    _clear_ephemeral_collections(client)


@pytest.fixture()
def subject_collection(t3):
    """``fixture-subject``'s collection already exists in the fake T3 (what a second write to a subject finds).

    RDR-229 P3.8: a write to a NEW knowledge subject registers it by attributes and goes to the label the engine
    mints, a ``c<id>`` this in-memory ``T3Database`` cannot hold (it refuses a client-supplied label of the
    minted form), and a read through it finds no row to resolve that label by. A test about what a stored note
    looks like to ``store_list``, ``store_get`` and ``search`` takes the subject as an existing one, so the write
    and the reads share the collection's conformant name, as they did before the mint."""
    from nexus.db.local_ef import _MODEL_TOKENS, _TIER1_MODEL

    name = f"knowledge__fixture-subject__{_MODEL_TOKENS[_TIER1_MODEL]}__v1"
    t3.get_or_create_collection(name)
    return name


@pytest.fixture(autouse=True)
def _patch_t2(t2_path, monkeypatch):
    import nexus.mcp.core as mod
    monkeypatch.setattr(mod, "_t2_ctx", lambda: T2Database(t2_path))
    # nexus-j5geq: answer_plan_save now routes through the daemon write seam;
    # in this daemonless E2E, execute the write callback directly.
    monkeypatch.setattr(mod, "_t2_index_write", lambda fn, **_kw: fn(T2Database(t2_path)))


# ── Helpers ──────────────────────────────────────────────────────────────────


def _warm_fanout_counts() -> None:
    """Load the counts the way an earlier search in this process would have (nexus-vpa9q): a
    cold cache gives the fan-out floor no counts, so it excludes nothing on that first search."""
    from nexus import mcp_infra

    mcp_infra.get_collection_counts()

def _mock_t3(collections: list[dict]) -> MagicMock:
    """Create a mock T3 with preset list_collections and inject it.

    RDR-204 Phase 3 THE REPOINT (nexus-ft04v.26): mcp_infra's collection
    cache (and therefore corpus.collection_content_type/collection_owner/
    collection_model, which now read it instead of parsing) is fed by
    exactly this ``list_collections()`` response. Every dict here that
    does not already carry a catalog-row field gets one derived from its
    name's first segment (the SAME convention the retired name parser
    used) -- a real Phase-2 engine joins these onto the identical
    ``/v1/vectors/stats`` response this mock replaces, so back-filling
    them here is what makes the mock a faithful stand-in, not a
    workaround. A caller that wants to test the NO-ROW case passes those
    keys explicitly omitted-and-then-popped, or a dict with them already
    set to something else -- this only fills gaps, never overwrites.
    """
    filled = []
    for c in collections:
        row = dict(c)
        name = row.get("name", "")
        row.setdefault("content_type", name.partition("__")[0] if "__" in name else "")
        row.setdefault("owner_id", name.partition("__")[2] if "__" in name else name)
        row.setdefault("embedding_model", "test-model")
        row.setdefault("lifecycle_state", "live")
        filled.append(row)
    mock = MagicMock()
    mock.list_collections.return_value = filled
    _inject_t3(mock)
    return mock


def _capture_search():
    """Return (captured, fake_fn) that records which collections are queried."""
    captured: list[list[str]] = []

    def fake(query, collections, n_results, t3, where=None, **kwargs):
        captured.append(list(collections))
        return []

    return captured, fake


def _seed_for_store_put(content: str, collection: str = "fixture-subject") -> None:
    """Pre-seed a REAL ``nexus.chunks`` row for what ``store_put(...)`` is
    about to write (nexus-dbzxb, RDR-191 Phase 5 Python collateral sweep).

    This file's ``t3`` fixture injects a FAKE in-memory T3 client (see the
    module docstring: "All tests use injected clients -- no API keys or
    network required"), but ``store_put``'s catalog manifest write always
    goes through the REAL engine catalog (autouse ``_pin_t2_substrate``).
    ``fk_catalog_chunks_chunk`` now requires the manifest's chash to have a
    matching REAL ``nexus.chunks`` row, which the fake T3 client can never
    provide.

    Computes the exact ``(collection, chash)`` pairs ``store_put`` will use
    via the SAME production helpers it calls internally
    (``t3_collection_name`` / ``note_pieces``), then seeds a real stub chunk
    for each — idiom 1/2 of the collateral sweep. Nothing under test reads
    these rows' content; every assertion in this file reads back through
    ``store_get`` / ``search`` / the fake ``t3`` client, never these real
    ones.

    Seeds EVERY piece, not just the first: a note longer than the
    collection model's token window is written as several chunks
    (nexus-spujb), each its own manifest row and so each its own FK. The
    single-chunk form assumed here before missed those and the manifest
    write 409'd on the second piece.
    """
    from nexus.catalog.store_hook import note_pieces
    from nexus.corpus import t3_collection_name
    from nexus.mcp_infra import get_t3

    col_name = t3_collection_name(collection, t3=get_t3())
    chashes = [
        hashlib.sha256(piece.encode()).hexdigest()
        for piece in note_pieces(content, col_name)
    ]
    seed_manifest_chunks(col_name, chashes)


def _put_id(content: str, collection: str = "fixture-subject", title: str = "t") -> str:
    """store_put then extract the doc ID."""
    _seed_for_store_put(content, collection)
    return store_put(content=content, collection=collection, title=title) \
        .split("Stored:")[1].strip().split(" ->")[0].strip()


# ── Search ───────────────────────────────────────────────────────────────────

@pytest.mark.t2_tenant
def test_search_returns_results(t3):
    t3.put(
        collection="knowledge__test__voyage-context-3__v1",
        content="chromadb vector database", title="doc1",
    )
    result = _search_render(
        query="vector database",
        corpus="knowledge__test__voyage-context-3__v1",
        limit=5, sensitivity="include",
    )
    assert not result.startswith("Error:")
    assert "vector database" in result.lower() or "doc1" in result


class TestNexusHmxiRoundTripGrandfathering:
    """nexus-hmxi: ``store_list`` and ``search`` must resolve the same
    user-typed legacy 2-segment ``--collection`` / ``--corpus`` to
    the same target collection. Pre-fix, ``store_list`` auto-promoted
    to conformant (miss for legacy data) while ``search`` used the
    qualified form as-is (hit for legacy data); the two CLI surfaces
    diverged on the same input.
    """

    def test_legacy_collection_grandfathered_when_present(self, t3, t2_service_env, local_mode_write):
        # RDR-229 P3.1: the put registers its collection before it catalogs the note, with the model the
        # mode derives; the stub seed below registers the legacy row under the substrate's bge profile, so
        # the write runs in local mode, where the derived model is that same one.
        # Pre-create a legacy 2-segment collection (simulating
        # operator's pre-Phase-5 state).
        t3.get_or_create_collection("knowledge__art", strict=False)
        # nexus-dbzxb (RDR-191 Phase 5 Python collateral): "knowledge__art"
        # is a genuinely non-conformant (2-segment) LEGACY collection name —
        # the whole point of this test. Every real /v1/vectors/* write
        # endpoint refuses a non-conformant collection unconditionally (a
        # server-side naming gate, not the FK), so a real backing chunk for
        # fk_catalog_chunks_chunk can never be produced through this file's
        # fake-T3-then-real-catalog write path (see _seed_for_store_put's
        # docstring for the general case). This is the one class idiom 1/2
        # cannot reach: bypass_fk_seed_chunk inserts the stub chunk directly
        # via the test substrate's own psql connection, satisfying the FK
        # without going through the naming gate at all.
        from nexus.catalog.store_hook import single_chunk_manifest_metadata
        from tests._catalog_fixture_ops import bypass_fk_seed_chunk

        pre_chash, _ = single_chunk_manifest_metadata("Pre-Phase-5 ART data")
        post_chash, _ = single_chunk_manifest_metadata("Post-Phase-5 ART addition")
        bypass_fk_seed_chunk(t2_service_env, "knowledge__art", pre_chash)
        bypass_fk_seed_chunk(t2_service_env, "knowledge__art", post_chash)
        # A note from before RDR-236 Phase 4 Step 1: the row carries the title its writer stamped.
        t3.get_or_create_collection("knowledge__art", strict=False).upsert(
            ids=[pre_chash], documents=["Pre-Phase-5 ART data"],
            metadatas=[{"chunk_text_hash": pre_chash, "title": "art-overview"}],
        )
        # ``store_put`` with the same short form must add to the
        # legacy collection (no split).
        result = store_put(
            content="Post-Phase-5 ART addition",
            collection="knowledge__art",
            title="art-followup",
        )
        assert "Stored" in result
        # Both docs reachable via ``store_list``.
        listing = store_list(collection="knowledge__art", limit=10)
        assert "art-overview" in listing
        assert "art-followup" in listing
        # And via ``search``.
        sresult = _search_render(
            query="ART data Phase-5",
            corpus="knowledge__art",
            limit=5, sensitivity="include",
        )
        assert not sresult.startswith("Error:")
        assert "art-overview" in sresult or "art-followup" in sresult

    @pytest.mark.t2_tenant
    def test_no_legacy_collection_promotes_to_conformant(self, t3, monkeypatch):
        """No pre-existing collection; ``store_put`` registers the subject by
        attributes and hands its sinks the label the engine minted (RDR-229 P3.8;
        before it auto-promoted the subject to a conformant name).

        RDR-204 Phase 1 (nexus-f5wwx): this test is about CLIENT-SIDE
        name promotion under the module's cloud_mode belief, not about
        landing a real write — the real substrate is always local/bge
        (see the module docstring's latent-mismatch note), so a genuine
        register_collection call naming voyage-context-3 would 422
        against it. Fakes what the flow reaches (the manifest write and
        document registration) and turns the ``t3`` fixture's chunk seed
        off (it inserts a real ``nexus.chunks`` row, which needs a
        registered collection), so nothing here touches the real substrate.

        WHAT IS ASSERTED, AND WHAT IS NOT (nexus-1xmv0). The collection is
        registered by the real ``write_note`` (``HttpCatalogClient.
        write_manifest_many`` -> ``ensure_collection_registered``), which this
        module replaces with ``tests/_note_write_double.py``: no registrar is
        reached on the store path here. This test used to assert a voyage
        ``register_collection`` on a fake writer; that call came from the
        aspect queue's 422-retry (``HttpAspectQueue.enqueue`` ->
        ``write_with_registration_retry``) under the table queue, and under
        the tuples default the queue's ensure is a cache hit (the ``t3``
        fixture seeds the collection, with the substrate's bge token, and caches
        it), so the assertion failed. It asserted a registration the store
        path never made. What the store path itself decides, and does here, is
        the promoted NAME it hands to both of its sinks (the document
        registration and the note write). That is asserted directly.

        NOT COVERED HERE, AND NOT ELSEWHERE: the registration of the promoted
        voyage-named collection by the real write. ``tests/test_z0o2p12_note_write.py``
        does not cover it (it uses bge names only), and this test's note double
        reaches no registrar. A kwargs assertion on ``collection_registration_kwargs(promoted)``
        was dropped: it is a pure function of the name and cannot fail from a
        ``store_put`` change. The missing coverage is nexus-a9inu.
        """
        from unittest.mock import MagicMock

        from nexus.catalog import note_write

        # The catalog writer is faked so the fixture seed and the note double's manifest seed
        # write nowhere: this test pins names, not a landed document. The calls it receives are
        # NOT asserted: they are the fixture's (bge token) and the queue's, not the store path's.
        # RDR-229 P3.8: a new subject is registered by attributes and the engine mints its label, so the
        # faked writer answers the minted row for that one call.
        from nexus.catalog.collection_name import CollectionAttributes

        def _fake_writer(**kw):
            writer = MagicMock()
            writer.register_collection.side_effect = lambda *a, **k: CollectionAttributes(
                collection_id=42, label="c42", content_type=k["content_type"], owner_id=k["owner_id"],
                embedding_model=k["embedding_model"], model_version=1, dimension=None, lifecycle_state="live",
            )
            return writer

        monkeypatch.setattr("nexus.catalog.factory.make_catalog_writer", _fake_writer)
        monkeypatch.setattr(
            "tests._catalog_fixture_ops.seed_manifest_chunks", lambda *a, **kw: None,
        )
        # RDR-192 Step 3a (nexus-wbfpw.28): this test is about client-side
        # collection-NAME promotion, not document registration —
        # a blank catalog_doc_id now turns into a fail-loud rollback rather
        # than the old degraded success. Give document registration a working
        # stand-in (recording what the store path asked it to register) so the
        # promotion assertions below are reached.
        registered_documents: list[dict] = []

        def _register_document(*a, **kw):
            registered_documents.append(kw)
            return ("9.9.9", True)

        monkeypatch.setattr("nexus.catalog.store_hook.catalog_store_hook_tracked", _register_document)
        note_writes: list[str] = []

        def _recording_write_note(**kw):
            # Records where the note goes and writes nowhere: the in-memory T3 cannot hold the engine's label
            # (it refuses one of the minted form), and this test pins names, not a landed note.
            note_writes.append(kw["collection"])
            return note_write.NoteWriteResult(
                catalog_doc_id=kw["catalog_doc_id"], collection=kw["collection"],
                chunk_ids=[hashlib.sha256(p.encode()).hexdigest() for p in kw["pieces"]],
                chunks_written=len(kw["pieces"]), completed=True,
            )

        monkeypatch.setattr(note_write, "write_note", _recording_write_note)

        promoted = "c42"  # the label the engine minted; no conformant name is rendered for a new subject
        result = store_put(
            content="Greenfield content",
            collection="knowledge__greenfield",
            title="greenfield-doc",
        )
        assert "Stored" in result
        assert promoted in result
        assert [d["collection_name"] for d in registered_documents] == [promoted], (
            "the store path registers the document under the promoted name"
        )
        assert note_writes == [promoted], "and writes the note under it"


@pytest.mark.t2_tenant
def test_search_no_results(t3):
    result = _search_render(query="nonexistent topic", corpus="knowledge__empty", sensitivity="include")
    assert not result.startswith("Error:")
    assert "no" in result.lower()


def _capture_search_kwargs():
    """Return (captured, fake_fn) that records all engine kwargs."""
    captured: list[dict] = []

    def fake(query, collections, n_results, t3, where=None, **kwargs):
        captured.append({"where": where, **kwargs})
        return []

    return captured, fake


def test_search_threshold_kwarg_routed_to_engine():
    """search(..., threshold=0.7) plumbs through as threshold_override=0.7."""
    _mock_t3([{"name": "knowledge__test", "count": 5}])
    captured, fake = _capture_search_kwargs()
    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render(query="vector db", corpus="knowledge__test", threshold=0.7, sensitivity="include")
    assert captured, "engine must be invoked"
    assert captured[0].get("threshold_override") == pytest.approx(0.7)


def test_search_no_threshold_kwarg_passes_none():
    """Omitting ``threshold`` leaves ``threshold_override`` at None (config default)."""
    _mock_t3([{"name": "knowledge__test", "count": 5}])
    captured, fake = _capture_search_kwargs()
    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render(query="vector db", corpus="knowledge__test", sensitivity="include")
    assert captured[0].get("threshold_override") is None


# ── MCP path applies hybrid scoring + quality boost ───────────
#
# Pre-fix, apply_hybrid_scoring/apply_quality_boost had exactly one call
# site (search_cmd.py, CLI-only); the MCP search()/query() paths ranked by
# raw vector distance and never read frecency_score or bib_citation_count.
# These tests pin the fix: both tools now call the shared
# search_engine.apply_ranking_boosts() and rank accordingly.

_HYBRID_DEFAULT_ON_CFG = {"search": {"hybrid_default": True, "query_sanitizer": False}}

# Three code__ chunks where raw-distance order and hybrid-score order
# diverge: the mid-distance chunk's huge frecency_score should outrank the
# closer-but-unfrecent chunk once frecency is blended in.
_DIVERGENT_RESULTS = [
    SearchResult(id="low_dist_no_boost", content="a", distance=0.10,
                 collection="code__test", metadata={"frecency_score": 0.0}),
    SearchResult(id="mid_dist_high_frecency", content="b", distance=0.30,
                 collection="code__test", metadata={"frecency_score": 100.0}),
    SearchResult(id="high_dist_no_boost", content="c", distance=0.90,
                 collection="code__test", metadata={"frecency_score": 0.0}),
]


@pytest.mark.t2_tenant
def test_search_ranks_by_hybrid_score_not_raw_distance():
    """MCP ``search()`` must rank via hybrid_score (frecency-boosted), not
    raw distance. Raw-distance order would be low/mid/high; hybrid scoring
    (vector_weight=0.7/frecency_weight=0.3) promotes the high-frecency
    mid-distance chunk to the top."""
    _mock_t3([{"name": "code__test", "count": 3}])

    def fake(*_a, **_kw):
        return [SearchResult(id=r.id, content=r.content, distance=r.distance,
                              collection=r.collection, metadata=dict(r.metadata))
                for r in _DIVERGENT_RESULTS]

    with patch("nexus.search_engine.search_cross_corpus", fake), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = _search_render(query="hybrid ranking pin", corpus="code__test",
                      cluster_by="", structured=True, sensitivity="include")
    assert out["ids"] == [
        "mid_dist_high_frecency", "low_dist_no_boost", "high_dist_no_boost",
    ]


def test_query_ranks_documents_by_hybrid_score_not_raw_distance():
    """MCP ``query()``'s document-level grouping must pick the "best chunk"
    per document, and order documents, by hybrid_score — same divergent
    fixture as the ``search()`` pin above, one doc per chunk (distinct
    doc_key via distinct titles)."""
    _mock_t3([{"name": "code__test", "count": 3}])

    def fake(*_a, **_kw):
        results = []
        for r in _DIVERGENT_RESULTS:
            meta = dict(r.metadata)
            meta["title"] = r.id
            results.append(SearchResult(id=r.id, content=r.content, distance=r.distance,
                                         collection=r.collection, metadata=meta))
        return results

    with patch("nexus.search_engine.search_cross_corpus", fake), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = query(question="hybrid ranking pin", corpus="code__test", structured=True)
    assert out["ids"][0] == "mid_dist_high_frecency"


@pytest.mark.t2_tenant
def test_search_and_cli_helper_rank_identically():
    """Parity: the same corpus+query, scored by the same shared
    search_engine.apply_ranking_boosts() the CLI (search_cmd.py) calls,
    ranks identically through the MCP search() path."""
    from nexus.config import get_tuning_config
    from nexus.search_engine import apply_ranking_boosts

    _mock_t3([{"name": "code__test", "count": 3}])

    def fake(*_a, **_kw):
        return [SearchResult(id=r.id, content=r.content, distance=r.distance,
                              collection=r.collection, metadata=dict(r.metadata))
                for r in _DIVERGENT_RESULTS]

    # "CLI helper" side: apply the exact function search_cmd.py calls,
    # with the same hybrid flag + tuning the MCP path resolves.
    cli_side = apply_ranking_boosts(
        [SearchResult(id=r.id, content=r.content, distance=r.distance,
                      collection=r.collection, metadata=dict(r.metadata))
         for r in _DIVERGENT_RESULTS],
        hybrid=True, tuning=get_tuning_config(), catalog=None,
    )
    cli_order = [r.id for r in cli_side]

    with patch("nexus.search_engine.search_cross_corpus", fake), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        mcp_out = _search_render(query="parity pin", corpus="code__test",
                          cluster_by="", structured=True, sensitivity="include")

    assert mcp_out["ids"] == cli_order


def _strip_pool_count(text: str) -> str:
    """The page text minus its footer: ``of N`` counts the rows the pool held, which
    legitimately grows with the fetch depth (nexus-cbg2s keeps it that way)."""
    return "\n".join(ln for ln in text.splitlines() if not ln.startswith("--- showing"))


@pytest.mark.t2_tenant
@pytest.mark.parametrize("limit", [10, 15])
def test_search_page_and_scores_do_not_depend_on_pool_depth(limit):
    """nexus-cbg2s: the same query fetched at depth 40, 60, 80, 120 and 300 renders the
    SAME page, ``s=`` included. The boosts used to be normalised over the whole pool, so
    a deeper fetch swapped near ties on a page whose nearest rows had not changed
    (nexus-ann50's k sweep: top-30 identical at every k, the boosted page not)."""
    from nexus.mcp import core as mcp_core
    from nexus.search_engine import boost_window_size
    from tests._boost_window_pool import DEPTHS, pool

    _mock_t3([{"name": "code__test", "count": 300}])
    pages: dict[int, str] = {}
    structured: dict[int, tuple] = {}
    # The guarantee holds for pools at least as deep as the window (30 at limit 10,
    # 45 at limit 15); a shallower pool IS the whole window and ranks as one.
    for depth in (d for d in DEPTHS if d >= boost_window_size(limit)):
        mcp_core._reset_page_cache_for_tests()
        with patch("nexus.search_engine.search_cross_corpus", lambda *_a, _d=depth, **_k: pool(_d)), \
             patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
            pages[depth] = _strip_pool_count(_search_render(
                query="boost window pin", corpus="code__test", cluster_by="", limit=limit, sensitivity="include"))
            mcp_core._reset_page_cache_for_tests()
            out = _search_render(
                query="boost window pin", corpus="code__test", cluster_by="",
                limit=limit, structured=True, sensitivity="include")
        structured[depth] = (out["ids"], out["hybrid_scores"])
    assert len(pages) >= 3
    assert all(" s=" in p for p in pages.values()), "the page must show s= or the pin proves nothing"
    assert len({p for p in pages.values()}) == 1, {d: p[:300] for d, p in pages.items()}
    assert len({repr(v) for v in structured.values()}) == 1


@pytest.mark.t2_tenant
def test_search_pool_count_still_follows_the_fetch_depth():
    """nexus-cbg2s leaves ``of N`` alone: it is the number of rows the pool held, so it
    differs with the fetch depth while the page above it does not."""
    from nexus.mcp import core as mcp_core
    from tests._boost_window_pool import pool

    _mock_t3([{"name": "code__test", "count": 300}])
    footers = []
    for depth in (40, 120):
        mcp_core._reset_page_cache_for_tests()
        with patch("nexus.search_engine.search_cross_corpus", lambda *_a, _d=depth, **_k: pool(_d)), \
             patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
            text = _search_render(query="boost window count", corpus="code__test", cluster_by="", sensitivity="include")
        footers.append([ln for ln in text.splitlines() if ln.startswith("--- showing")][0])
    assert footers[0].endswith("of 40. next: offset=10"), footers
    assert footers[1].endswith("of 120. next: offset=10"), footers


@pytest.mark.t2_tenant
def test_search_page_turns_past_the_window_continue_the_same_ordering():
    """Pages 1-3 are cut from the boost window, page 4 from the tail behind it: no row is
    repeated or skipped at the seam, at either fetch depth."""
    from nexus.mcp import core as mcp_core
    from tests._boost_window_pool import pool

    _mock_t3([{"name": "code__test", "count": 300}])
    for depth in (120, 300):
        seen: list[str] = []
        for offset in (0, 10, 20, 30, 40):
            mcp_core._reset_page_cache_for_tests()
            with patch("nexus.search_engine.search_cross_corpus", lambda *_a, _d=depth, **_k: pool(_d)), \
                 patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
                out = _search_render(query="boost window seam", corpus="code__test",
                                     cluster_by="", limit=10, offset=offset, structured=True, sensitivity="include")
            seen.extend(out["ids"])
        assert len(seen) == 50 and len(set(seen)) == 50, depth


@pytest.mark.t2_tenant
def test_cluster_by_semantic_discards_the_boosted_order():
    """critique 2026-08-19 (both reviewers): ``cluster_by="semantic"``
    computes the hybrid/bib boost (real cost: catalog lookup, tuning
    resolution, scoring) but its reordering is fully discarded to keep
    same-cluster results contiguous for the text renderer — pins the
    truthful behavior the corrected docstring now describes: the boost is
    genuinely inert for this mode. Same divergent fixture as
    ``test_search_ranks_by_hybrid_score_not_raw_distance`` above, which
    pins the OPPOSITE outcome (boosted order wins) for ``cluster_by=""``
    — the two tests together pin that the divergence is real, not
    incidental fixture noise."""
    _mock_t3([{"name": "code__test", "count": 3}])

    def fake(*_a, **_kw):
        return [SearchResult(id=r.id, content=r.content, distance=r.distance,
                              collection=r.collection, metadata=dict(r.metadata))
                for r in _DIVERGENT_RESULTS]

    with patch("nexus.search_engine.search_cross_corpus", fake), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = _search_render(query="cluster order pin", corpus="code__test",
                      cluster_by="semantic", structured=True, sensitivity="include")

    # NOT the hybrid-boosted order (mid/low/high) — the pre-boost order
    # search_cross_corpus produced, which is this fixture's own declaration
    # order (low/mid/high).
    assert out["ids"] == [
        "low_dist_no_boost", "mid_dist_high_frecency", "high_dist_no_boost",
    ]
    # structured=True never surfaces hybrid_score, in ANY cluster_by mode —
    # so even the inert boost computation leaves no trace in the output.
    assert "hybrid_score" not in out


def test_cluster_by_keeps_every_per_document_row_of_a_shared_chunk():
    """nexus-tko2w: a ``section_type`` where on a chunk several documents hold returns it once per
    document, so one chunk id arrives twice, each row carrying its own ``doc_id``. The cluster-order
    restore keyed the rows by id, which kept the last of the two and returned it twice (the other
    document's row vanished). It restores by row, so both survive, in the cluster order."""
    _mock_t3([{"name": "code__test", "count": 3}])
    shared, other = "a" * 64, "b" * 64

    def fake(*_a, **_kw):
        return [
            SearchResult(id=shared, content="x", distance=0.10, collection="code__test",
                         metadata={"doc_id": "1.1.1", "section_type": "references", "frecency_score": 0.0}),
            SearchResult(id=shared, content="x", distance=0.10, collection="code__test",
                         metadata={"doc_id": "1.1.2", "section_type": "", "frecency_score": 100.0}),
            SearchResult(id=other, content="y", distance=0.30, collection="code__test",
                         metadata={"doc_id": "1.1.2", "section_type": "body", "frecency_score": 0.0}),
        ]

    # No T1 session: the search trace it would record is best-effort, and skipping it keeps the
    # test off storage, so it needs no tenant (the storage-touch ratchet).
    with patch("nexus.search_engine.search_cross_corpus", fake), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG), \
         patch("nexus.mcp.core._get_t1", side_effect=RuntimeError("no T1 in this test")):
        out = _search_render(query="cluster duplicate ids", corpus="code__test",
                             cluster_by="semantic", structured=True, sensitivity="include")

    assert out["ids"] == [shared, shared, other]
    assert out["tumblers"] == ["1.1.1", "1.1.2", "1.1.2"]


# ── File diversity cap (RDR-006 supersession, nexus-0bmhd) ──────────────────
#
# RDR-006's chunk-count scoring penalty is removed from scoring entirely
# (test_scoring.py, test_hybrid_boost.py); domination control moves to
# search_engine.apply_file_diversity_cap, applied by _search_render right
# before pagination — gated on `structured` (the plan-runner's machine/
# precision signal gets the uncapped order) and skipped when `clustered`
# (the renderer needs cluster labels contiguous). It must apply on BOTH
# the fresh-compute path AND the page-cache HIT path (nexus-e4srp), and it
# must never mutate or poison the cached list itself.

def _dom_result(i: int) -> SearchResult:
    return SearchResult(id=f"dom{i}", content="x", distance=0.01 * i,
                         collection="code__test",
                         metadata={"doc_id": "dominant.py", "_display_path": "dominant.py"})


def _other_result(i: int) -> SearchResult:
    return SearchResult(id=f"o{i}", content="x", distance=0.5 + 0.01 * i,
                         collection="code__test",
                         metadata={"doc_id": f"other{i}.py", "_display_path": f"other{i}.py"})


@pytest.mark.t2_tenant
def test_structured_true_uncapped_structured_false_capped_same_cache_entry():
    """8 chunks from one dominant file + 10 distinct other files (the
    mandatory domination-check shape). Two `_search_render` calls with
    IDENTICAL query/corpus/cluster_by/where/topic/threshold share one
    page-cache entry (nexus-e4srp) — the second call is a cache HIT. The
    first call (structured=True) must see every dominant chunk, uncapped;
    the second (structured=False, cache hit) must see at most 2 — proving
    the cap applies on the cache-hit path too, and that capping never
    poisoned what got cached."""
    _mock_t3([{"name": "code__test", "count": 18}])
    fixture = [_dom_result(i) for i in range(8)] + [_other_result(i) for i in range(10)]

    def fake(*_a, **_kw):
        return [SearchResult(id=r.id, content=r.content, distance=r.distance,
                              collection=r.collection, metadata=dict(r.metadata))
                for r in fixture]

    with patch("nexus.search_engine.search_cross_corpus", fake), \
         patch("nexus.config.load_config", return_value={"search": {"query_sanitizer": False}}):
        structured_out = _search_render(query="diversity cap pin", corpus="code__test",
                                         cluster_by="", structured=True, limit=10, sensitivity="include")
        text_out = _search_render(query="diversity cap pin", corpus="code__test",
                                   cluster_by="", structured=False, limit=10, sensitivity="include")

    dom_ids_structured = [i for i in structured_out["ids"] if i.startswith("dom")]
    assert len(dom_ids_structured) == 8, (
        f"structured=True must see the uncapped order; got {structured_out['ids']}"
    )

    dom_count_text = text_out.count("dominant.py")
    assert dom_count_text == 2, (  # exactly 2, not <= 2: a render with no path labels counts 0
        f"structured=False (cache-hit path) must apply the file-diversity "
        f"cap; got {dom_count_text} dominant.py rows in:\n{text_out}"
    )


@pytest.mark.t2_tenant
def test_clustered_mode_skips_the_diversity_cap():
    """cluster_by="semantic" preserves the cluster-grouped display order
    contiguously for the text renderer — the diversity cap is skipped
    entirely in this mode, in both structured and text output."""
    _mock_t3([{"name": "code__test", "count": 18}])
    fixture = [_dom_result(i) for i in range(8)] + [_other_result(i) for i in range(10)]

    def fake(*_a, **_kw):
        return [SearchResult(id=r.id, content=r.content, distance=r.distance,
                              collection=r.collection, metadata=dict(r.metadata))
                for r in fixture]

    with patch("nexus.search_engine.search_cross_corpus", fake), \
         patch("nexus.config.load_config", return_value={"search": {"query_sanitizer": False}}):
        out = _search_render(query="clustered no cap pin", corpus="code__test",
                              cluster_by="semantic", structured=True, limit=10, sensitivity="include")
        # The falsifying half (code review [24005], Important): structured=True
        # bypasses the cap on its own, so only a TEXT render proves the
        # `clustered` skip does anything. Same fixture, same cache entry.
        text_out = _search_render(query="clustered no cap pin", corpus="code__test",
                                   cluster_by="semantic", structured=False, limit=10, sensitivity="include")

    dom_ids = [i for i in out["ids"] if i.startswith("dom")]
    assert len(dom_ids) == 8, (
        f"clustered mode must skip the diversity cap; got {out['ids']}"
    )
    dom_count_text = text_out.count("dominant.py")
    assert dom_count_text == 8, (
        f"clustered TEXT render must skip the diversity cap (cluster labels "
        f"must stay contiguous); got {dom_count_text} dominant.py rows in:\n{text_out}"
    )


# ── Store ────────────────────────────────────────────────────────────────────

@pytest.mark.t2_tenant
def test_store_put(t3, local_mode_write):
    _seed_for_store_put("test content", "fixture-subject")
    result = store_put(content="test content", collection="fixture-subject", title="test-doc")
    assert "Stored:" in result
    assert "knowledge__fixture-subject" in result
    # RDR-204 Phase 1 (nexus-f5wwx): a real assertion the registration
    # landed with the substrate's actual (local, bge) profile — not
    # just that the write didn't 422.
    from nexus.catalog.http_catalog_client import HttpCatalogClient
    with HttpCatalogClient() as cat:
        row = cat.get_collection("knowledge__fixture-subject__bge-base-en-v15-768__v1")
    assert row is not None
    assert row.get("embedding_model") == "bge-base-en-v15-768"


@pytest.mark.t2_tenant
def test_store_list(t3, local_mode_write):
    # RDR-229 P3.1: the note's catalog document names a REGISTERED collection, so the write reaches the real
    # substrate in local mode (the engine registers only its own profile's model) and its chunk is seeded first.
    _put_id("listed entry", "fixture-subject", "list-test")
    result = store_list(collection="fixture-subject")
    assert not result.startswith("Error:")
    assert "entries" in result.lower() or "list-test" in result


@pytest.mark.t2_tenant
@pytest.mark.parametrize("content, collection, title, expect_in", [
    pytest.param("full document text here", "fixture-subject", "get-test",
                 ["full document text here"], id="full-content"),
    pytest.param("metadata content", "fixture-subject", "metadata-test-doc",
                 ["metadata-test-doc", "knowledge__fixture-subject"], id="metadata"),
    pytest.param("qualified content", "knowledge__fixture-subject", "qualified-test",
                 ["qualified content"], id="fully-qualified"),
])
def test_store_get_round_trip(t3, local_mode_write, content, collection, title, expect_in):
    doc_id = _put_id(content, collection, title)
    result = store_get(doc_id=doc_id, collection=collection)
    assert not result.startswith("Error:")
    for text in expect_in:
        assert text in result


@pytest.mark.t2_tenant
def test_store_get_not_found(t3):
    result = store_get(doc_id="nonexistent-id-12345", collection="fixture-subject")
    assert not result.startswith("Error:")
    assert "not found" in result.lower() or "nonexistent" in result.lower()


def test_store_get_empty_doc_id(t3):
    result = store_get(doc_id="", collection="fixture-subject")
    assert result.startswith("Error:")


@pytest.mark.t2_tenant
def test_store_get_no_ansi(t3, local_mode_write):
    doc_id = _put_id("ansi check content", title="ansi-get-test")
    result = store_get(doc_id=doc_id, collection="fixture-subject")
    assert not ANSI_RE.search(result), f"ANSI codes found in: {result[:100]}"


@pytest.mark.t2_tenant
def test_store_get_by_title_fallback(t3, local_mode_write):
    """store_get accepts an exact title when the input doesn't look like a
    16-char content hash — fixed in 4.9.6 follow-up (was silent Not found)."""
    _put_id("findable by title", title="title-lookup-test")
    result = store_get(doc_id="title-lookup-test", collection="fixture-subject")
    assert not result.startswith("Error:")
    assert "findable by title" in result


@pytest.mark.t2_tenant
def test_store_get_unknown_title_actionable_error(t3):
    """The Not-found message hints at the hash-vs-title distinction."""
    result = store_get(doc_id="totally-not-a-real-title", collection="fixture-subject")
    assert "not found" in result.lower()
    assert "content-hash" in result.lower() or "title" in result.lower()


@pytest.mark.t2_tenant
def test_store_list_docs_chunk_count_numeric(t3, local_mode_write):
    """--docs=true derives chunk count from the dedup pass; previously
    showed `?` for every entry because metadata didn't carry chunk_count."""
    _put_id("single chunk doc", "fixture-subject", "docs-count-test")
    result = store_list(collection="fixture-subject", docs=True)
    assert "?" not in result.split("\n")[1] if "\n" in result else True
    # A 1-chunk doc should report `1 chunks` (or `1 chunk`)
    assert "1 chunks" in result


def _docs_rows_for(result: str, title: str) -> list[str]:
    return [line for line in result.splitlines() if title in line]


@pytest.mark.t2_tenant
def test_store_list_docs_groups_a_split_note_as_one_document(t3, local_mode_write):
    """A note long enough to split is ONE document, not one row per piece.

    ``_store_list_docs`` grouped by each chunk row's ``content_hash``, on the
    premise that a ``store_put`` note is always one chunk. Note splitting
    (nexus-spujb, nexus-b2tld) falsified that: the pieces carry different
    content hashes under one catalog document, so a nine-piece note rendered
    as nine documents of "1 chunks" sharing a title. On 2026-09-19 that was
    read as nine duplicate copies and triggered a duplicate hunt over a
    correctly-stored note.
    """
    # Long enough to exceed the collection model's token window (so it
    # splits), short enough to stay under the 16 KB document quota.
    long_note = " ".join(
        f"Sentence {i} concerns quorum intersection under partition."
        for i in range(60)
    )
    _seed_for_store_put(long_note)
    store_put(content=long_note, collection="fixture-subject", title="split-note-test")

    result = store_list(collection="fixture-subject", docs=True)
    rows = _docs_rows_for(result, "split-note-test")
    assert len(rows) == 1, f"split note rendered as {len(rows)} documents:\n{result}"

    # Non-vacuity: this asserts the note ACTUALLY split. If it reports one
    # chunk the fixture no longer builds the condition the test names, and a
    # per-chunk grouping would pass it for the wrong reason.
    count = re.search(r"(\d+) chunks", rows[0])
    assert count is not None, rows[0]
    assert int(count.group(1)) > 1, (
        f"note did not split, so this test proves nothing about grouping: {rows[0]}"
    )


@pytest.mark.t2_tenant
def test_store_list_docs_lists_two_documents_that_share_every_chunk(t3, local_mode_write, subject_collection):
    """nexus-sis0m.5: identical text in one collection is one T3 row by
    design, so two titled notes with the same content share their chunk.
    Keying each chunk to one tumbler listed the pair as one document."""
    text = "identical body shared by two titled notes"
    store_put(content=text, collection="fixture-subject", title="shared-a")
    store_put(content=text, collection="fixture-subject", title="shared-b")

    result = store_list(collection="fixture-subject", docs=True)
    assert len(_docs_rows_for(result, "shared-a")) == 1, result
    assert len(_docs_rows_for(result, "shared-b")) == 1, result
    # Non-vacuity: the two really share one stored chunk.
    assert "(2 documents, 1 chunks)" in result, result


@pytest.mark.t2_tenant
def test_store_get_and_search_name_both_documents_that_share_a_chunk(t3, local_mode_write, subject_collection):
    """nexus-sis0m.5: a chunk row carries its last writer's title, so a hit
    or a get by id named only the second of two notes with the same text.
    A get by chash shows the live catalog documents holding the chunk; a search hit shows
    the one it is attributed to."""
    text = "sis0m5 identical body for the title display check"
    store_put(content=text, collection="fixture-subject", title="title-a")
    store_put(content=text, collection="fixture-subject", title="title-b")
    chash = hashlib.sha256(text.encode()).hexdigest()

    got = store_get(doc_id=chash, collection="fixture-subject")
    assert "title-a · title-b" in got, got
    # Asked by title, the answer names that title, not the last writer's.
    by_title = store_get(doc_id="title-a", collection="fixture-subject")
    assert not by_title.startswith("Not found"), by_title
    assert text in by_title and "title-b" not in by_title.split("\n")[0], by_title

    hits = search(query=text, corpus="knowledge__fixture-subject")
    line = next((ln for ln in hits.splitlines() if "title-a" in ln or "title-b" in ln), "")
    # nexus-fv2u4 (shakedown 7.94.0 class B): a search hit names the document it is attributed
    # to alone (the smallest doc_id, title-a), never a join of every holder.
    assert "title-a" in line and "title-b" not in line, hits


@pytest.mark.t2_tenant
def test_store_list_docs_keeps_a_manifest_less_chunk_as_its_own_row(t3, local_mode_write, subject_collection):
    """A chunk with no manifest row is never merged into a neighbour.

    That covers a manifest-less note (live by design — the ``live_chunks``
    contract) and a superseded chunk no sweep has reaped. Both must stay
    visible and separate; merging them away would hide exactly the rows an
    orphan hunt needs to see.
    """
    store_put(content="first standalone note", collection="fixture-subject", title="solo-a")
    store_put(content="second standalone note", collection="fixture-subject", title="solo-b")

    result = store_list(collection="fixture-subject", docs=True)
    assert len(_docs_rows_for(result, "solo-a")) == 1
    assert len(_docs_rows_for(result, "solo-b")) == 1


@pytest.mark.t2_tenant
def test_store_list_docs_says_so_when_the_catalog_cannot_be_read(t3, local_mode_write, monkeypatch, subject_collection):
    """A degraded grouping is announced, never silent (nexus-39upx hazard 4).

    Without the catalog the manifest is unavailable, so the view falls back
    to per-chunk grouping — which is the pre-fix behaviour and is wrong for
    split notes. It still prints, because a listing is more useful than an
    error, but the caller is told what it is looking at.
    """
    store_put(content="anything at all", collection="fixture-subject", title="degraded-test")

    def _boom(*_a, **_kw):
        raise RuntimeError("catalog down")

    monkeypatch.setattr(
        "nexus.catalog.factory.make_catalog_reader", _boom, raising=True,
    )
    result = store_list(collection="fixture-subject", docs=True)
    assert "grouped by chunk, not by manifest" in result
    assert "1 chunks" in result  # the title is the catalog's, which cannot be read here


# ── Memory ───────────────────────────────────────────────────────────────────

@pytest.mark.t2_tenant
def test_memory_put(t2_path):
    result = memory_put(content="test memory", project="testproj", title="finding.md")
    assert "Stored:" in result
    assert "testproj/finding.md" in result


@pytest.mark.t2_tenant
def test_memory_get_by_title(t2_path):
    memory_put(content="retrievable content", project="testproj", title="doc.md")
    assert "retrievable content" in memory_get(project="testproj", title="doc.md")


@pytest.mark.t2_tenant
def test_memory_get_shows_permanent_for_an_omitted_ttl(t2_path):
    """nexus-473mx (Sam, 2026-09-12): omitting ttl stores a PERMANENT row,
    and memory_get is the surface that says so.

    Was test_memory_get_shows_default_ttl_of_30_days, asserting "TTL: 30
    days", under nexus-sv152. Reversed rather than deleted: the old
    assertion was correct for the old default, and a reader who finds it in
    git history should see at the replacement that the default moved on
    purpose."""
    memory_put(content="kept", project="ttlproj", title="default.md")
    assert "TTL: permanent" in memory_get(project="ttlproj", title="default.md")


@pytest.mark.t2_tenant
def test_memory_get_shows_the_days_for_an_explicit_ttl(t2_path):
    """The other half of the reversal: a caller who ASKS for a clock still
    gets it, and memory_get still renders the days. Without this, the test
    above is equally satisfied by a tool that ignores ttl entirely."""
    memory_put(content="expires", project="ttlproj", title="clocked.md", ttl=30)
    assert "TTL: 30 days" in memory_get(project="ttlproj", title="clocked.md")


@pytest.mark.t2_tenant
def test_memory_get_shows_permanent_for_explicit_none_ttl(t2_path):
    """An explicit ttl=None still yields a permanent row — unchanged by
    nexus-473mx, which only moved what SILENCE means."""
    memory_put(content="forever", project="ttlproj", title="perm.md", ttl=None)
    assert "TTL: permanent" in memory_get(project="ttlproj", title="perm.md")


@pytest.mark.t2_tenant
def test_memory_get_empty_title_lists(t2_path):
    memory_put(content="entry1", project="listproj", title="a.md")
    memory_put(content="entry2", project="listproj", title="b.md")
    result = memory_get(project="listproj", title="")
    assert "2 entries" in result and "a.md" in result and "b.md" in result


@pytest.mark.t2_tenant
def test_memory_search(t2_path):
    memory_put(content="chromadb vector embeddings", project="testproj", title="vectors.md")
    assert "vector" in memory_search(query="chromadb").lower()


# ── Scratch ──────────────────────────────────────────────────────────────────

@pytest.mark.t2_tenant
def test_scratch_put(t1):
    result = scratch(action="put", content="scratch note")
    assert "Stored:" in result
    assert len(result.split("Stored:")[1].strip()) > 0


@pytest.mark.t2_tenant
def test_scratch_search(t1):
    scratch(action="put", content="semantic search hypothesis")
    result = scratch(action="search", query="semantic search")
    assert "semantic" in result.lower() or "hypothesis" in result.lower()


@pytest.mark.t2_tenant
def test_scratch_list(t1):
    scratch(action="put", content="listed scratch item")
    assert "listed scratch" in scratch(action="list")


@pytest.mark.t2_tenant
def test_scratch_manage_flag(t1):
    doc_id = scratch(action="put", content="flaggable entry").split("Stored:")[1].strip()
    assert "Flagged:" in scratch_manage(action="flag", entry_id=doc_id)


@pytest.mark.t2_tenant
def test_scratch_manage_promote(t1, t2_path):
    doc_id = scratch(action="put", content="promotable content").split("Stored:")[1].strip()
    result = scratch_manage(action="promote", entry_id=doc_id, project="promo", title="promoted.md")
    assert "Promoted:" in result
    with T2Database(t2_path) as t2:
        entry = t2.get(project="promo", title="promoted.md")
    assert entry is not None and entry["content"] == "promotable content"


# ── Error handling ───────────────────────────────────────────────────────────

def test_error_missing_params(t1):
    assert scratch(action="put", content="").startswith("Error:")
    assert scratch(action="search", query="").startswith("Error:")
    assert scratch(action="get", entry_id="").startswith("Error:")
    assert scratch_manage(action="promote", entry_id="fake-id").startswith("Error:")


def test_store_put_empty_content(t3):
    result = store_put(content="", collection="fixture-subject", title="empty")
    assert result.startswith("Error:") and "content" in result.lower()


@pytest.mark.t2_tenant
def test_store_put_category_persisted_in_metadata(t3, local_mode_write):
    """RDR-103 Phase 3b: ``store_put(..., category=X)`` stamps the
    ``category`` field on the chunk metadata so post-mortems can be
    queried via ``where={"category": "rdr_postmortem"}`` against the
    conformant knowledge collection (replacing the old per-collection
    isolation in ``knowledge__rdr_postmortem__<repo>``).
    """
    # RDR-229 P3.1: the catalog document names a registered collection, and the engine registers only its own
    # profile's model, so the conformant name carries the substrate's bge model (it was a voyage name).
    collection = "knowledge__1-1__bge-base-en-v15-768__v1"
    _seed_for_store_put("post-mortem body", collection)
    store_put(
        content="post-mortem body",
        collection=collection,
        title="rdr-103-postmortem",
        category="rdr_postmortem",
    )
    # RDR-236 Phase 4 Step 1: the category is the note's own fact, on its catalog entry; the shared
    # chunk row carries the CHUNK keys only.
    from nexus.catalog.factory import make_catalog_reader

    col = t3.get_or_create_collection(collection)
    rows = col.get(include=["metadatas"], sensitivity="include")
    assert rows["ids"] and all(set(m) <= {"chunk_text_hash", "embedding_model"} for m in rows["metadatas"])
    reader = make_catalog_reader()
    try:
        entries = [e for e in reader.list_by_collection(collection)
                   if e.title == "rdr-103-postmortem"]
    finally:
        reader.close()
    assert entries and (entries[0].meta or {}).get("category") == "rdr_postmortem"


@pytest.mark.t2_tenant
def test_store_put_category_default_empty(t3, local_mode_write):
    """When ``category`` is not passed, the stored chunk metadata
    treats it as empty so a category-filtered ``where`` query (e.g.
    ``where={"category": "rdr_postmortem"}``) does not match. This
    pins the absence of category leakage between unrelated store_put
    calls in the same collection.
    """
    # RDR-229 P3.1: a registered collection of the substrate's own model, as in the test above.
    collection = "knowledge__1-1__bge-base-en-v15-768__v1"
    _seed_for_store_put("ordinary body", collection)
    store_put(
        content="ordinary body",
        collection=collection,
        title="no-category",
    )
    col = t3.get_or_create_collection(collection)
    rows = col.get(include=["metadatas"], sensitivity="include")
    assert rows["ids"], "stored chunk must be retrievable"
    assert all("category" not in m for m in rows["metadatas"])  # no chunk row carries a category


def test_memory_put_empty_content(t2_path):
    result = memory_put(content="", project="testproj", title="empty.md")
    assert result.startswith("Error:") and "content" in result.lower()


@pytest.mark.t2_tenant
def test_no_ansi_in_output(t1, t3, t2_path):
    results = [
        scratch(action="put", content="ansi test"),
        scratch(action="list"),
        _search_render(query="test", corpus="knowledge", sensitivity="include"),
        memory_put(content="ansi check", project="test", title="ansi.md"),
        memory_get(project="test", title="ansi.md"),
        memory_search(query="ansi"),
        store_put(content="ansi store", collection="fixture-subject", title="ansi-doc"),
        store_list(collection="fixture-subject"),
    ]
    for r in results:
        assert not ANSI_RE.search(r), f"ANSI codes found in: {r[:100]}"


@pytest.mark.t2_tenant
def test_t1_isolated_prefix(t1_isolated):
    assert "[T1 isolated]" in scratch(action="put", content="isolated test")
    assert "[T1 isolated]" in scratch(action="list")


# ── Multi-corpus search routing (parametrized) ──────────────────────────────

@pytest.mark.parametrize("corpus_arg, available, expected_in, expected_not_in", [
    pytest.param(
        None,
        [{"name": "knowledge__notes", "count": 5}, {"name": "code__repo", "count": 10},
         {"name": "docs__manual", "count": 3}],
        ["knowledge__notes", "code__repo", "docs__manual"], [],
        id="default-multi-corpus",
    ),
    pytest.param(
        "knowledge",
        [{"name": "knowledge__notes", "count": 5}, {"name": "code__repo", "count": 10}],
        ["knowledge__notes"], ["code__repo"],
        id="single-corpus-backward-compat",
    ),
    pytest.param(
        "all",
        [{"name": "knowledge__notes", "count": 5}, {"name": "code__repo", "count": 10},
         {"name": "docs__manual", "count": 3}, {"name": "rdr__decisions", "count": 7}],
        ["knowledge__notes", "code__repo", "docs__manual", "rdr__decisions"], [],
        id="all-alias",
    ),
    pytest.param(
        # nexus-hmxi: a true fully-qualified 4-segment name passes
        # through the search corpus router untouched and ends up in
        # the target list verbatim.
        "knowledge__notes__voyage-context-3__v1",
        [{"name": "knowledge__notes__voyage-context-3__v1", "count": 5},
         {"name": "knowledge__other__voyage-context-3__v1", "count": 2}],
        ["knowledge__notes__voyage-context-3__v1"],
        ["knowledge__other__voyage-context-3__v1"],
        id="fully-qualified-collection",
    ),
])
def test_search_corpus_routing(corpus_arg, available, expected_in, expected_not_in):
    _mock_t3(available)
    captured, fake = _capture_search()
    kwargs = {"corpus": corpus_arg} if corpus_arg is not None else {}
    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render("test query", **kwargs, sensitivity="include")
    assert len(captured) == 1
    for name in expected_in:
        assert name in captured[0]
    for name in expected_not_in:
        assert name not in captured[0]


# ── Default corpus fan-out document-count floor (nexus-rbhci) ──────────────
#
# The floor is RELATIVE to fan-out sibling health, not a flat
# per-collection cutoff: a collection is excluded from a bare-prefix
# fan-out ("code", "knowledge,code,docs", "all") only when it is both
# below _FANOUT_MIN_COLLECTION_CHUNK_COUNT AND at least one OTHER collection
# under the same prefix is at or above it -- a thin collection riding
# beside a populous sibling is pure fan-out noise (the 2026-08-31
# search_telemetry baseline: code__1-4 at 95.9% zero-hit / 1 document,
# code__1-43 at 94.0% / 211), but a thin collection with no healthy
# sibling is simply what that corpus currently holds. A flat floor was
# tried and rejected in review: a fresh install's first note lands alone
# in knowledge__knowledge at 1 chunk, and a flat cutoff would make the
# very first search on the default corpus return nothing. Naming a
# collection explicitly always searches it regardless.

def test_fanout_floor_excludes_thin_collection_beside_healthy_sibling():
    """Tiny beside big, same prefix: the tiny one is fan-out noise and is
    dropped; the healthy one stays."""
    from nexus.mcp.core import _FANOUT_MIN_COLLECTION_CHUNK_COUNT
    _mock_t3([
        {"name": "code__thin", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT - 1},
        {"name": "code__healthy", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT + 10},
    ])
    _warm_fanout_counts()
    captured, fake = _capture_search()
    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render("test query", corpus="code", sensitivity="include")
    assert len(captured) == 1
    assert "code__healthy" in captured[0]
    assert "code__thin" not in captured[0]


def test_reset_singletons_drops_a_cached_search_page():
    """The search page cache (nexus.mcp.core) does not outlive reset_singletons(): a page an
    earlier test cached for the same query and target otherwise answers the next test's search
    without calling the engine (develop CI 38952af7f, shard 6, the test below got 0 calls)."""
    from nexus import mcp_infra
    from nexus.mcp import core as mcp_core

    _mock_t3([{"name": "knowledge__notes", "count": 1}])
    captured, fake = _capture_search()
    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render("test query", corpus="knowledge", sensitivity="include")
        assert len(captured) == 1
        _search_render("test query", corpus="knowledge", sensitivity="include")
        assert len(captured) == 1, "the second identical search is served from the page cache"
        mcp_infra.reset_singletons()
        _mock_t3([{"name": "knowledge__notes", "count": 1}])
        _search_render("test query", corpus="knowledge", sensitivity="include")
    assert len(captured) == 2, "after the reset the search reaches the engine again"
    assert mcp_core._page_cache_get(("absent",), 1) is None


def test_fanout_floor_keeps_single_tiny_collection_under_prefix():
    """A lone collection under a prefix -- however thin -- has no healthy
    sibling to be noise beside, so it is never excluded. This is the
    fresh-install case: the first note lands alone in knowledge__knowledge
    at 1 chunk, and the default corpus must still find it."""
    from nexus.mcp.core import _FANOUT_MIN_COLLECTION_CHUNK_COUNT
    _mock_t3([{"name": "knowledge__notes", "count": 1}])
    captured, fake = _capture_search()
    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render("test query", corpus="knowledge", sensitivity="include")
    assert len(captured) == 1
    assert captured[0] == ["knowledge__notes"]


def test_fanout_floor_keeps_two_tiny_siblings():
    """Two thin siblings under the same prefix, neither reaching the
    floor: no healthy sibling exists to mark either as noise BY
    COMPARISON, so both stay in the fan-out."""
    from nexus.mcp.core import _FANOUT_MIN_COLLECTION_CHUNK_COUNT
    _mock_t3([
        {"name": "code__a", "count": 1},
        {"name": "code__b", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT - 1},
    ])
    captured, fake = _capture_search()
    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render("test query", corpus="code", sensitivity="include")
    assert len(captured) == 1
    assert "code__a" in captured[0]
    assert "code__b" in captured[0]


def test_fanout_floor_honours_explicit_collection_name():
    """A below-floor collection named directly (not reached via prefix
    resolution) is always searched -- the floor only prunes fan-out."""
    from nexus.mcp.core import _FANOUT_MIN_COLLECTION_CHUNK_COUNT
    _mock_t3([{"name": "code__thin__voyage-code-3__v1", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT - 1}])
    captured, fake = _capture_search()
    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render("test query", corpus="code__thin__voyage-code-3__v1", sensitivity="include")
    assert len(captured) == 1
    assert captured[0] == ["code__thin__voyage-code-3__v1"]


def test_fanout_floor_applies_under_all_alias():
    """"all" just becomes a comma list of prefixes -- each prefix's
    fan-out group is still evaluated independently (a healthy code__
    sibling excludes the thin code__ collection; the lone knowledge__
    collection, healthy anyway, is unaffected)."""
    from nexus.mcp.core import _FANOUT_MIN_COLLECTION_CHUNK_COUNT
    _mock_t3([
        {"name": "code__thin", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT - 1},
        {"name": "code__healthy", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT + 10},
        {"name": "knowledge__notes", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT + 5},
    ])
    _warm_fanout_counts()
    captured, fake = _capture_search()
    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render("test query", corpus="all", sensitivity="include")
    assert len(captured) == 1
    assert "knowledge__notes" in captured[0]
    assert "code__healthy" in captured[0]
    assert "code__thin" not in captured[0]


def test_fanout_floor_boundary_exact():
    """count == floor stays IN; count == floor - 1 is dropped (given a
    healthy sibling -- here, the at-floor one -- to be noise beside).
    Pins the strict less-than comparison, not <=."""
    from nexus.mcp.core import _FANOUT_MIN_COLLECTION_CHUNK_COUNT
    _mock_t3([
        {"name": "code__at_floor", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT},
        {"name": "code__below_floor", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT - 1},
    ])
    _warm_fanout_counts()
    captured, fake = _capture_search()
    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render("test query", corpus="code", sensitivity="include")
    assert len(captured) == 1
    assert "code__at_floor" in captured[0]
    assert "code__below_floor" not in captured[0]


def test_fanout_floor_applies_to_query_tool_too():
    """``query()`` shares ``_resolve_corpus_target`` with ``search()``
    (nexus-z4j8d) -- the floor must apply identically there."""
    from nexus.mcp.core import _FANOUT_MIN_COLLECTION_CHUNK_COUNT
    _mock_t3([
        {"name": "code__thin", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT - 1},
        {"name": "code__healthy", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT + 10},
    ])
    _warm_fanout_counts()
    captured, fake = _capture_search()
    with patch("nexus.search_engine.search_cross_corpus", fake):
        query(question="test query", corpus="code")
    assert len(captured) == 1
    assert "code__healthy" in captured[0]
    assert "code__thin" not in captured[0]


def test_fanout_floor_fails_open_when_count_unknown():
    """A collection with no entry in ``get_collection_counts()`` (a T3
    backend that omits ``count``, or a stale cache read) stays IN the
    fan-out even beside a healthy sibling that would otherwise mark a
    KNOWN-thin collection as noise -- unknown never means dropped, and an
    unknown count never itself counts as the "healthy sibling" that would
    drop someone else."""
    import nexus.mcp.core as mcp_core

    _mock_t3([
        {"name": "code__mystery", "count": 5},
        {"name": "code__healthy", "count": 20},
    ])
    captured, fake = _capture_search()
    with patch.object(mcp_core, "_get_collection_counts",
                       return_value={"code__healthy": 20}), \
         patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render("test query", corpus="code", sensitivity="include")
    assert len(captured) == 1
    assert "code__mystery" in captured[0]
    assert "code__healthy" in captured[0]


def test_fanout_floor_negative_count_sentinel_fails_open():
    """CRITICAL review finding (code-review-nexus-rbhci-516701aa3):
    ``HttpVectorClient._list_collections_via_count``'s real failed-count
    output is ``{"name": ..., "count": -1}`` -- not an omitted key. Feed
    that exact shape through the REAL ``_mock_t3`` -> mcp_infra cache path
    (not a monkeypatched ``_get_collection_counts``) and confirm the -1
    collection is kept beside a healthy sibling, exactly like a missing
    count -- and never itself counts as the "healthy sibling" that would
    justify excluding someone else (a second, genuinely-thin collection
    stays in too)."""
    _mock_t3([
        {"name": "code__failed_count", "count": -1},
        {"name": "code__healthy", "count": 20},
        {"name": "code__thin", "count": 1},
    ])
    _warm_fanout_counts()
    captured, fake = _capture_search()
    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render("test query", corpus="code", sensitivity="include")
    assert len(captured) == 1
    assert "code__failed_count" in captured[0], (
        "a -1 (failed-count) collection must fail open, not read as a "
        "known-thin collection and be excluded"
    )
    assert "code__healthy" in captured[0]
    assert "code__thin" not in captured[0], (
        "the genuinely-thin sibling is still correctly excluded by the "
        "real healthy neighbour -- the -1 fix must not disable exclusion "
        "entirely"
    )


# ── Fan-out exclusion visibility (Significant review finding) ──────────────
#
# Silent exclusion reads as a genuine miss. search()/query() must name what
# the fan-out floor skipped, the same way _no_results_message already
# names backend-failed collections (nexus-pebfx.8).

@pytest.mark.t2_tenant
def test_fanout_floor_exclusion_visible_in_search_hit_footer():
    from nexus.mcp.core import _FANOUT_MIN_COLLECTION_CHUNK_COUNT
    _mock_t3([
        {"name": "code__thin", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT - 1},
        {"name": "code__healthy", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT + 10},
    ])
    _warm_fanout_counts()
    fake = lambda *a, **kw: [  # noqa: E731 — inline fixture fake, local to this test
        SearchResult(id="r1", content="hit", distance=0.1,
                     collection="code__healthy", metadata={})
    ]
    with patch("nexus.search_engine.search_cross_corpus", fake):
        out = _search_render("test query", corpus="code", sensitivity="include")
    assert "[excluded below fan-out floor: code__thin]" in out


@pytest.mark.t2_tenant
def test_fanout_floor_exclusion_visible_on_zero_hit():
    from nexus.mcp.core import _FANOUT_MIN_COLLECTION_CHUNK_COUNT
    _mock_t3([
        {"name": "code__thin", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT - 1},
        {"name": "code__healthy", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT + 10},
    ])
    _warm_fanout_counts()
    with patch("nexus.search_engine.search_cross_corpus", lambda *a, **kw: []):
        out = _search_render("test query", corpus="code", sensitivity="include")
    assert "[excluded below fan-out floor: code__thin]" in out


@pytest.mark.t2_tenant
def test_fanout_floor_no_footer_when_nothing_excluded():
    _mock_t3([{"name": "knowledge__notes", "count": 1}])
    fake = lambda *a, **kw: [  # noqa: E731 — inline fixture fake, local to this test
        SearchResult(id="r1", content="hit", distance=0.1,
                     collection="knowledge__notes", metadata={})
    ]
    with patch("nexus.search_engine.search_cross_corpus", fake):
        out = _search_render("test query", corpus="knowledge", sensitivity="include")
    assert "excluded below fan-out floor" not in out


@pytest.mark.t2_tenant
def test_fanout_floor_exclusion_visible_in_query_footer():
    """``query()`` shares the same visibility fix as ``search()``."""
    from nexus.mcp.core import _FANOUT_MIN_COLLECTION_CHUNK_COUNT
    _mock_t3([
        {"name": "code__thin", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT - 1},
        {"name": "code__healthy", "count": _FANOUT_MIN_COLLECTION_CHUNK_COUNT + 10},
    ])
    _warm_fanout_counts()
    fake = lambda *a, **kw: [  # noqa: E731 — inline fixture fake, local to this test
        SearchResult(id="r1", content="hit", distance=0.1,
                     collection="code__healthy", metadata={"title": "doc"})
    ]
    with patch("nexus.search_engine.search_cross_corpus", fake):
        out = query(question="test query", corpus="code")
    assert "[excluded below fan-out floor: code__thin]" in out


# ── query() corpus resolution parity with search() (nexus-z4j8d) ───────────

@pytest.mark.parametrize("corpus_arg, available, expected_in, expected_not_in", [
    pytest.param(
        "knowledge",
        [{"name": "knowledge__notes", "count": 5}, {"name": "code__repo", "count": 10}],
        ["knowledge__notes"], ["code__repo"],
        id="single-corpus-backward-compat",
    ),
    pytest.param(
        "all",
        [{"name": "knowledge__notes", "count": 5}, {"name": "code__repo", "count": 10},
         {"name": "docs__manual", "count": 3}, {"name": "rdr__decisions", "count": 7}],
        ["knowledge__notes", "code__repo", "docs__manual", "rdr__decisions"], [],
        id="all-alias",
    ),
    pytest.param(
        # A true fully-qualified 4-segment name passes through unchanged.
        "knowledge__notes__voyage-context-3__v1",
        [{"name": "knowledge__notes__voyage-context-3__v1", "count": 5},
         {"name": "knowledge__other__voyage-context-3__v1", "count": 2}],
        ["knowledge__notes__voyage-context-3__v1"],
        ["knowledge__other__voyage-context-3__v1"],
        id="fully-qualified-collection",
    ),
    pytest.param(
        # nexus-z4j8d bug repro: a 2-segment ``__``-qualified corpus with
        # no matching live collection must be auto-promoted to the
        # conformant 4-segment name (nexus-hmxi), exactly as search()
        # does via t3_collection_name -- not sent to the engine verbatim
        # (which 400s there as "not four-segment conformant").
        "knowledge__art",
        [{"name": "code__repo", "count": 10}],
        ["knowledge__art__voyage-context-3__v1"],
        ["knowledge__art"],
        id="legacy-2-segment-promoted-like-search",
    ),
])
def test_query_corpus_routing_matches_search(corpus_arg, available, expected_in, expected_not_in):
    """``query()`` must resolve a corpus argument identically to
    ``search()`` -- via the shared ``_resolve_corpus_target`` helper, not
    a hand-rolled copy that skips the ``t3_collection_name`` promotion."""
    mock = _mock_t3(available)
    # nexus-z4j8d review finding 3: an unconfigured MagicMock's
    # ``collection_exists`` is truthy by default, which for the
    # legacy-2-segment case took the "promoted already exists" shortcut
    # in ``t3_collection_name`` instead of exercising the real
    # "genuinely absent, synthesize promoted" branch the test means to
    # cover. Forcing it False here is a no-op for the other three cases
    # (bare-prefix corpus never calls collection_exists at all;
    # is_conformant_collection_name's early return for the fully-
    # qualified case fires before collection_exists is ever reached).
    mock.collection_exists.return_value = False
    captured, fake = _capture_search()
    with patch("nexus.search_engine.search_cross_corpus", fake):
        query(question="test query", corpus=corpus_arg)
    assert len(captured) == 1
    for name in expected_in:
        assert name in captured[0]
    for name in expected_not_in:
        assert name not in captured[0]


# ── collection_list ──────────────────────────────────────────────────────────

def test_collection_list_returns_names_and_counts():
    # The listing row carries the model (the registry row, RDR-229 P2.2): collection_list prints it.
    _mock_t3([
        {"name": "knowledge__test", "count": 42, "embedding_model": "voyage-context-3"},
        {"name": "code__repo", "count": 100, "embedding_model": "voyage-code-3"},
    ])
    result = collection_list()
    for s in ("knowledge__test", "42", "code__repo", "100", "voyage-context-3", "voyage-code-3"):
        assert s in result


def test_collection_list_prints_the_rows_model_not_the_names():
    """RDR-229 P2.2: a legacy name guesses a model from its prefix; the row says what the engine embeds with."""
    _mock_t3([{"name": "code__repo", "count": 1, "embedding_model": "bge-base-en-v15-768"}])
    assert "(bge-base-en-v15-768)" in collection_list()


def test_collection_list_empty():
    _mock_t3([])
    assert "no collections" in collection_list().lower()


def test_collection_list_sorted():
    _mock_t3([{"name": "knowledge__zzz", "count": 1}, {"name": "code__aaa", "count": 2}])
    result = collection_list()
    assert result.index("code__aaa") < result.index("knowledge__zzz")


# ── collection_info (parametrized) ───────────────────────────────────────────

@pytest.mark.parametrize("name, info_return, expect_in", [
    pytest.param("knowledge__test", {"count": 42, "metadata": {}},
                 ["knowledge__test", "42", "voyage-context-3"], id="knowledge-metadata"),
    pytest.param("code__myrepo", {"count": 10, "metadata": {}},
                 ["voyage-code-3"], id="code-both-models"),
    pytest.param("knowledge__test", {"count": 5, "metadata": {"source": "indexer", "version": "2"}},
                 ["source"], id="with-metadata"),
])
def test_collection_info_ok(name, info_return, expect_in):
    mock = MagicMock()
    mock.collection_info.return_value = info_return
    _inject_t3(mock)
    result = collection_info(name)
    for s in expect_in:
        assert s in result


def test_collection_info_not_found():
    mock = MagicMock()
    mock.collection_info.side_effect = KeyError("not found")
    _inject_t3(mock)
    result = collection_info("nonexistent")
    assert "not found" in result.lower() or "error" in result.lower()
    assert not result.startswith("Error: ")


# ── collection_verify (parametrized) ─────────────────────────────────────────

@pytest.mark.parametrize("name, verify_rv, side_effect, expect_in", [
    pytest.param("knowledge__test",
                 VerifyResult(status="healthy", doc_count=42, probe_doc_id="abc123",
                              distance=0.15, metric="l2"),
                 None, ["healthy", "42", "0.15"], id="healthy"),
    pytest.param("knowledge__tiny",
                 VerifyResult(status="skipped", doc_count=1),
                 None, ["skipped"], id="skipped"),
    pytest.param("nonexistent", None, KeyError("not found"), ["not found"], id="not-found"),
])
def test_collection_verify_cases(name, verify_rv, side_effect, expect_in):
    mock = MagicMock()
    _inject_t3(mock)
    with patch("nexus.mcp.core.verify_collection_deep") as mv:
        if side_effect:
            mv.side_effect = side_effect
        else:
            mv.return_value = verify_rv
        result = collection_verify(name)
    for s in expect_in:
        assert s in result.lower()


# ── Collection cache thread-safety ───────────────────────────────────────────

def test_collection_cache_thread_safe():
    import threading
    _mock_t3([{"name": "knowledge__test", "count": 5}])
    results: list[list[str]] = []
    errors: list[Exception] = []

    def worker():
        try:
            results.append(_get_collection_names())
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert all(len(r) > 0 for r in results), "Cache race: thread saw empty list"


def test_collections_cache_ttl_expiry_refetches():
    """nexus-8g79.25: after _COLLECTIONS_CACHE_TTL elapses, the next
    call MUST re-query T3. Pre-fix the TTL branch had no test; a
    regression that turned it into a forever-cache would have been
    invisible.
    """
    import nexus.mcp_infra as mi

    mock = _mock_t3([{"name": "knowledge__before", "count": 1}])
    # First call: cold cache → fetches and returns new names.
    first = _get_collection_names()
    assert first == ["knowledge__before"]
    initial_calls = mock.list_collections.call_count
    assert initial_calls == 1

    # Warm-cache call within TTL must NOT re-query.
    second = _get_collection_names()
    assert second == ["knowledge__before"]
    assert mock.list_collections.call_count == initial_calls, (
        "warm cache must serve without refetching T3"
    )

    # Force TTL expiry by rewinding the cached timestamp past the
    # TTL window, then update the mock to return a different set so
    # we can verify the re-fetch path returns fresh state.
    names, counts, rows, _ts = mi._collections_cache
    mi._collections_cache = (names, counts, rows, 0.0)  # 0.0 << time.monotonic() - TTL
    mock.list_collections.return_value = [{"name": "knowledge__after", "count": 1}]

    third = _get_collection_names()
    assert third == ["knowledge__after"], (
        "post-TTL call must return fresh names from T3"
    )
    assert mock.list_collections.call_count == initial_calls + 1, (
        "TTL expiry must trigger exactly one re-query"
    )


def test_prime_collections_cache_serves_get_collection_row_without_a_fetch():
    """RDR-204 Phase 3 fix round (nexus-ft04v.28 S1): a caller that
    already fetched ``list_collections()`` for its own reasons (e.g.
    ``nx search``'s ``--corpus`` resolver) can prime this module's cache
    with that SAME response -- a subsequent ``get_collection_row`` call
    must be served from the primed cache, never trigger its own
    ``list_collections()`` round trip."""
    import nexus.mcp_infra as mi

    mock = _mock_t3([{"name": "knowledge__unused", "count": 0}])
    rows = [
        {
            "name": "code__nexus-1-1__bge-base-en-v15-768__v1", "count": 3,
            "content_type": "code", "owner_id": "nexus-1-1",
            "embedding_model": "bge-base-en-v15-768", "lifecycle_state": "live",
        },
    ]

    mi.prime_collections_cache(rows)

    row = mi.get_collection_row("code__nexus-1-1__bge-base-en-v15-768__v1")
    assert row == {
        "content_type": "code", "owner_id": "nexus-1-1",
        "embedding_model": "bge-base-en-v15-768", "lifecycle_state": "live",
    }
    mock.list_collections.assert_not_called()


def test_prime_collections_cache_overwrites_a_still_fresh_cache():
    """A caller's own fetch is always FRESHER than whatever mcp_infra
    already has cached -- prime_collections_cache overwrites even when
    the existing entry has not gone stale yet, never "the first write
    wins"."""
    import nexus.mcp_infra as mi

    mi.prime_collections_cache([
        {"name": "knowledge__old", "count": 1, "content_type": "knowledge",
         "owner_id": "old", "embedding_model": "minilm-l6-v2-384",
         "lifecycle_state": "live"},
    ])
    mi.prime_collections_cache([
        {"name": "knowledge__new", "count": 2, "content_type": "knowledge",
         "owner_id": "new", "embedding_model": "minilm-l6-v2-384",
         "lifecycle_state": "live"},
    ])

    assert mi.get_collection_row("knowledge__old") is None
    assert mi.get_collection_row("knowledge__new") is not None


# ── Pagination ───────────────────────────────────────────────────────────────


def _fresh_page_cache(monkeypatch):
    from nexus.mcp import core as mcp_core
    mcp_core._reset_page_cache_for_tests()


@pytest.mark.t2_tenant
def test_page_turn_serves_from_lookahead_without_reembedding(monkeypatch):
    """nexus-e4srp: page 1 over-fetches a lookahead window; page 2 of the SAME
    retrieval identity serves from it — ONE engine call (one server-side query
    embed) for the page-turn burst, no refetch amplification."""
    from nexus.mcp import core as mcp_core
    _fresh_page_cache(monkeypatch)
    _mock_t3([{"name": "knowledge__test", "count": 9}])
    calls: list[int] = []

    def fake(query, collections, n_results, t3, where=None, **kw):
        calls.append(n_results)
        return [
            SearchResult(id=f"r{i}", content=f"c{i}", distance=0.1 + i * 0.01,
                         collection="knowledge__test", metadata={})
            for i in range(min(n_results, 9))
        ]

    with patch("nexus.search_engine.search_cross_corpus", fake):
        page1 = _search_render(query="q", corpus="knowledge__test", limit=2, offset=0, sensitivity="include")
        page2 = _search_render(query="q", corpus="knowledge__test", limit=2, offset=2, sensitivity="include")

    assert len(calls) == 1, f"page-turn must reuse the lookahead fetch, got {calls}"
    assert calls[0] >= 4  # the first fetch covered at least two pages
    assert "r0" in page1 and "r2" in page2 and "r0" not in page2


@pytest.mark.t2_tenant
def test_page_cache_misses_on_different_query(monkeypatch):
    from nexus.mcp import core as mcp_core
    _fresh_page_cache(monkeypatch)
    _mock_t3([{"name": "knowledge__test", "count": 5}])
    calls: list[str] = []

    def fake(query, collections, n_results, t3, where=None, **kw):
        calls.append(query)
        return [SearchResult(id="a", content="c", distance=0.1,
                             collection="knowledge__test", metadata={})]

    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render(query="first", corpus="knowledge__test", limit=2, offset=0, sensitivity="include")
        _search_render(query="second", corpus="knowledge__test", limit=2, offset=0, sensitivity="include")

    assert calls == ["first", "second"]


@pytest.mark.t2_tenant
def test_page_cache_expires_on_ttl(monkeypatch):
    from nexus.mcp import core as mcp_core
    _fresh_page_cache(monkeypatch)
    _mock_t3([{"name": "knowledge__test", "count": 5}])
    t = {"now": 1000.0}
    module_time(monkeypatch, mcp_core).monotonic = lambda: t["now"]
    calls: list[int] = []

    def fake(query, collections, n_results, t3, where=None, **kw):
        calls.append(1)
        return [SearchResult(id=f"r{i}", content="c", distance=0.1 + i * 0.01,
                             collection="knowledge__test", metadata={})
                for i in range(6)]

    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render(query="q", corpus="knowledge__test", limit=2, offset=0, sensitivity="include")
        t["now"] += mcp_core._PAGE_CACHE_TTL_S + 1
        _search_render(query="q", corpus="knowledge__test", limit=2, offset=2, sensitivity="include")

    assert len(calls) == 2, "an expired cache entry must refetch"


@pytest.mark.t2_tenant
def test_page_beyond_lookahead_refetches_wider(monkeypatch):
    from nexus.mcp import core as mcp_core
    _fresh_page_cache(monkeypatch)
    _mock_t3([{"name": "knowledge__test", "count": 50}])
    calls: list[int] = []

    def fake(query, collections, n_results, t3, where=None, **kw):
        calls.append(n_results)
        return [SearchResult(id=f"r{i}", content="c", distance=0.1 + i * 0.001,
                             collection="knowledge__test", metadata={})
                for i in range(n_results)]

    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render(query="q", corpus="knowledge__test", limit=2, offset=0, sensitivity="include")   # covers ~3 pages
        _search_render(query="q", corpus="knowledge__test", limit=2, offset=20, sensitivity="include")  # beyond lookahead

    assert len(calls) == 2
    assert calls[1] >= 22  # refetched wide enough for the requested window

@pytest.mark.t2_tenant
def test_store_put_invalidates_page_cache(t3, monkeypatch, local_mode_write, subject_collection):
    """Batch-f1655f55 critique fold: a write inside the TTL window must not
    leave a same-identity page burst serving pre-write results — store_put
    clears the page cache so the next search refetches.

    local_mode_write (coordinator ruling 2026-09-09): this test reaches
    the REAL substrate write, which registers under the box's actual live
    embedding profile (bge for this box) -- the module's cloud_mode
    default would register with voyage-context-3 instead, 422ing against
    that real profile. The test's own assumption to fix, not the engine's.
    """
    from nexus.mcp import core as mcp_core
    _fresh_page_cache(monkeypatch)
    store_put(content="seed doc", collection="fixture-subject", title="cache-seed")
    calls: list[int] = []

    def fake(query, collections, n_results, t3, where=None, **kw):
        calls.append(1)
        return [SearchResult(id=f"r{i}", content="c", distance=0.1 + i * 0.01,
                             collection="knowledge__fixture-subject", metadata={})
                for i in range(6)]

    # nexus-rbhci: the freshly-seeded collection holds exactly 1 chunk and
    # is the ONLY collection under the "knowledge" prefix -- a lone
    # collection is never excluded by the fan-out floor (no healthy
    # sibling to be noise beside), so the bare prefix must still reach it.
    # This is now the regression test for that rule: a flat per-collection
    # floor would make this assertion fail by returning "No collections
    # match corpus 'knowledge'" instead of searching.
    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render(query="q", corpus="knowledge", limit=2, offset=0, sensitivity="include")
        _search_render(query="q", corpus="knowledge", limit=2, offset=2, sensitivity="include")
        assert len(calls) == 1, "page-turn burst must serve from cache pre-write"
        store_put(content="written mid-burst", collection="fixture-subject",
                  title="cache-inval")
        _search_render(query="q", corpus="knowledge", limit=2, offset=2, sensitivity="include")

    assert len(calls) == 2, (
        "a store_put must invalidate the page cache — a repeat search "
        "served stale pre-write results"
    )


@pytest.mark.t2_tenant
def test_store_delete_invalidates_page_cache(t3, monkeypatch, local_mode_write):
    from nexus.mcp import core as mcp_core
    _fresh_page_cache(monkeypatch)
    _seed_for_store_put("delete me", "fixture-subject")
    put_result = store_put(
        content="delete me", collection="fixture-subject", title="cache-del"
    )
    real_doc_id = put_result.split("Stored: ")[1].split()[0]
    calls: list[int] = []

    def fake(query, collections, n_results, t3, where=None, **kw):
        calls.append(1)
        return [SearchResult(id=f"r{i}", content="c", distance=0.1 + i * 0.01,
                             collection="knowledge__fixture-subject", metadata={})
                for i in range(6)]

    # nexus-rbhci: same lone-collection-under-a-prefix rule as the sibling
    # test above -- the bare "knowledge" prefix must still reach it.
    with patch("nexus.search_engine.search_cross_corpus", fake):
        _search_render(query="q", corpus="knowledge", limit=2, offset=0, sensitivity="include")
        assert len(calls) == 1
        store_delete(doc_id=real_doc_id, collection="fixture-subject")
        _search_render(query="q", corpus="knowledge", limit=2, offset=0, sensitivity="include")

    assert len(calls) == 2, "a store_delete must invalidate the page cache"


@pytest.mark.t2_tenant
def test_store_put_invalidates_collections_cache(t3, monkeypatch, local_mode_write):
    """Cache-coherence review finding (Important, code-review-nexus-
    rbhci-516701aa3): unlike ``_page_cache``, ``_collections_cache``
    (names + fan-out-floor counts) was TTL-only -- a collection crossing
    ``_FANOUT_MIN_COLLECTION_CHUNK_COUNT`` from below to at-or-above
    stayed excluded from the default fan-out for up to
    ``_COLLECTIONS_CACHE_TTL`` seconds after the write that should have
    un-excluded it. ``store_put`` must invalidate it immediately, mirroring
    the existing ``_page_cache_invalidate()`` call at the same site."""
    from nexus.mcp import core as mcp_core
    spy = MagicMock()
    monkeypatch.setattr(mcp_core, "_invalidate_collections_cache", spy)
    _seed_for_store_put("cache invalidation trigger", "fixture-subject")
    store_put(content="cache invalidation trigger", collection="fixture-subject",
              title="civ-put")
    assert spy.called, (
        "store_put must call invalidate_collections_cache() on a "
        "committed write"
    )


@pytest.mark.t2_tenant
def test_store_delete_invalidates_collections_cache(t3, monkeypatch, local_mode_write):
    """Same cache-coherence review finding as the store_put test above,
    for the delete path."""
    from nexus.mcp import core as mcp_core
    _seed_for_store_put("civ delete me", "fixture-subject")
    put_result = store_put(
        content="civ delete me", collection="fixture-subject", title="civ-del"
    )
    real_doc_id = put_result.split("Stored: ")[1].split()[0]
    spy = MagicMock()
    monkeypatch.setattr(mcp_core, "_invalidate_collections_cache", spy)
    store_delete(doc_id=real_doc_id, collection="fixture-subject")
    assert spy.called, (
        "store_delete must call invalidate_collections_cache() on a "
        "committed delete"
    )


def test_cached_zero_hit_preserves_threshold_diag(monkeypatch):
    """Batch-f1655f55 critique fold: a repeat zero-hit inside the TTL must
    keep the nexus-uro6c closest-dropped-candidate hint — the cache stores
    the diagnostics alongside the (empty) result list, so the cached path
    cannot degrade the message to a bare 'No results.'."""
    from nexus.search_engine import SearchDiagnostics
    _fresh_page_cache(monkeypatch)
    _mock_t3([{"name": "knowledge__test", "count": 5}])
    calls: list[int] = []

    def fake(query, collections, n_results, t3, where=None,
             diagnostics_out=None, **kw):
        calls.append(1)
        if diagnostics_out is not None:
            d = SearchDiagnostics()
            d.per_collection["knowledge__test"] = (3, 3, 0.4, 0.55)
            d.total_dropped = 3
            d.total_raw = 3
            diagnostics_out.append(d)
        return []

    with patch("nexus.search_engine.search_cross_corpus", fake):
        first = _search_render(query="q", corpus="knowledge__test", limit=2, offset=0, sensitivity="include")
        second = _search_render(query="q", corpus="knowledge__test", limit=2, offset=0, sensitivity="include")

    assert len(calls) == 1, "the repeat zero-hit must serve from cache"
    assert "dropped at distance" in first, "uncached path must carry the hint"
    assert second == first, (
        "cached zero-hit lost the threshold diagnostic (uro6c hint)"
    )


@pytest.mark.t2_tenant
def test_search_pagination_first_page(t3):
    coll = "knowledge__pag__voyage-context-3__v1"
    for i in range(5):
        t3.put(collection=coll, content=f"document about topic {i}", title=f"doc{i}")
    result = _search_render(query="topic", corpus=coll, limit=2, offset=0, sensitivity="include")
    assert "showing 1-2" in result and "offset=2" in result


@pytest.mark.t2_tenant
def test_search_pagination_pages_differ(t3):
    coll = "knowledge__pag2__voyage-context-3__v1"
    for i in range(6):
        t3.put(collection=coll, content=f"unique searchable content number {i}", title=f"doc{i}")
    page1 = _search_render(query="searchable content", corpus=coll, limit=2, offset=0, sensitivity="include")
    page2 = _search_render(query="searchable content", corpus=coll, limit=2, offset=2, sensitivity="include")
    assert not page2.startswith("Error:")
    p1 = {l.split("]")[0] for l in page1.split("\n") if l.startswith("[")}
    p2 = {l.split("]")[0] for l in page2.split("\n") if l.startswith("[")}
    assert p1.isdisjoint(p2), f"Pages overlap: {p1 & p2}"


@pytest.mark.t2_tenant
def test_search_pagination_last_page(t3):
    coll = "knowledge__pag3__voyage-context-3__v1"
    t3.put(collection=coll, content="only document about finality", title="solo")
    assert "(end)" in _search_render(query="finality", corpus=coll, limit=10, offset=0, sensitivity="include")


@pytest.mark.t2_tenant
def test_search_pagination_offset_beyond_end(t3):
    coll = "knowledge__pag4__voyage-context-3__v1"
    t3.put(collection=coll, content="small collection", title="one")
    assert "No results at offset 100" in _search_render(query="small", corpus=coll, limit=10, offset=100, sensitivity="include")


@pytest.mark.t2_tenant
def test_store_list_pagination(t3, local_mode_write):
    for i in range(5):
        _put_id(f"entry {i}", "knowledge__pagtest", f"page-test-{i}")
    page1 = store_list(collection="knowledge__pagtest", limit=2, offset=0)
    assert "showing 1-2; 5 stored" in page1 and "next: offset=2" in page1
    assert "showing 3-4; 5 stored" in store_list(collection="knowledge__pagtest", limit=2, offset=2)


@pytest.mark.t2_tenant
def test_store_list_pagination_offset_beyond_end(t3, local_mode_write):
    _put_id("solo entry", "knowledge__pagend", "one")
    assert "No entries at offset 100" in store_list(collection="knowledge__pagend", limit=10, offset=100)


def test_store_list_collection_not_found(t3):
    assert "Collection not found" in store_list(collection="knowledge__doesnotexist", limit=10)


@pytest.mark.t2_tenant
def test_memory_search_pagination(t2_path, monkeypatch):
    """Against the engine (RDR-209 Phase 0b, nexus-1gdv0.1.5): memory_search sends its page, the engine
    answers the page and the total, and only the rows on the page are stamped. One tenant test carries
    all of it, so the paged search adds none to tests/storage_touch_ceiling.toml."""
    for i in range(5):
        memory_put(content=f"finding about pagination topic {i}", project="testproj", title=f"page{i}.md")

    def counts() -> dict[str, int]:
        with _t2_ctx() as db:
            return {r["title"]: r["access_count"]
                    for r in db.search("pagination", project="testproj", access="silent")}

    asked: list[tuple[int, int]] = []
    real = T2Database.search_page

    def spy(self, query, project=None, limit=20, offset=0, access="track"):
        asked.append((limit, offset))
        return real(self, query, project=project, limit=limit, offset=offset, access=access)

    monkeypatch.setattr(T2Database, "search_page", spy)
    before = counts()
    page1 = memory_search(query="pagination", limit=2, offset=0)
    after = counts()
    assert asked == [(2, 0)], "the page must reach the engine"
    assert "showing 1-2 of 5" in page1 and "next: offset=2" in page1
    stamped = {t for t in after if after[t] == before[t] + 1}
    assert len(stamped) == 2 and all(after[t] == before[t] for t in after if t not in stamped), (before, after)
    assert "showing 3-4 of 5" in memory_search(query="pagination", limit=2, offset=2)
    assert "showing 5-5 of 5 (end)" in memory_search(query="pagination", limit=2, offset=4)


@pytest.mark.t2_tenant
def test_memory_search_pagination_offset_beyond_end(t2_path):
    memory_put(content="solitary finding about offsets", project="testproj", title="solo.md")
    assert "No results at offset 100" in memory_search(query="offsets", limit=10, offset=100)


@pytest.mark.parametrize("limit", [0, -3])
def test_memory_search_with_a_limit_below_one_is_a_usage_error_and_sends_nothing(monkeypatch, limit):
    """RDR-209 Phase 0b (nexus-1gdv0.1.5): the page goes to the engine, so a page of no rows is refused
    before the store is opened."""
    def no_store():
        raise AssertionError("memory_search opened T2 for a limit below 1")

    monkeypatch.setattr("nexus.mcp.core._t2_ctx", no_store)
    out = memory_search(query="anything", limit=limit)
    assert "limit" in out.lower() and str(limit) in out
    assert "opened T2" not in out


def test_memory_search_with_a_negative_offset_is_a_usage_error_and_sends_nothing(monkeypatch):
    def no_store():
        raise AssertionError("memory_search opened T2 for a negative offset")

    monkeypatch.setattr("nexus.mcp.core._t2_ctx", no_store)
    out = memory_search(query="anything", limit=5, offset=-1)
    assert "offset" in out and "-1" in out
    assert "opened T2" not in out


# ── Result size cap (nexus-2xjge) ───────────────────────────────────────────
#
# None of these tools clamp a caller-supplied ``limit`` (nor, for
# store_list(docs=True)/memory_search/answer_plan_search, is the underlying fetch
# paginated at all before Python does its own slicing) -- see
# nexus.mcp.core._TEXT_RESULT_CAP_CHARS's docstring for the full audit.
# Each pair below monkeypatches the cap down to a small value so a handful
# of real fixture entries is enough to exceed it, then asserts (a) the
# trailing marker fires with the expected tool name and (b) an ordinary,
# far-under-cap result is untouched -- byte-identical to every other
# assertion in this file that already exercises these tools' normal path.

@pytest.mark.t2_tenant
def test_search_caps_oversized_result(monkeypatch):
    from nexus.mcp import core as mcp_core

    monkeypatch.setattr(mcp_core, "_TEXT_RESULT_CAP_CHARS", 100)
    _mock_t3([{"name": "code__test", "count": 20}])
    results = [
        SearchResult(id=f"r{i}", content=f"padding content number {i} " * 10,
                     distance=0.1, collection="code__test", metadata={})
        for i in range(20)
    ]
    with patch("nexus.search_engine.search_cross_corpus", lambda *a, **kw: results), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = _search_render(query="padding", corpus="code__test", limit=20, sensitivity="include")
    assert "[search: result capped at 100 chars" in out
    assert out.endswith("narrow the query, lower limit, or page with offset=...]")


@pytest.mark.t2_tenant
def test_search_under_cap_is_unaffected():
    _mock_t3([{"name": "code__test", "count": 1}])
    with patch("nexus.search_engine.search_cross_corpus",
               lambda *a, **kw: [SearchResult(id="r1", content="small", distance=0.1,
                                              collection="code__test", metadata={})]), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = _search_render(query="small", corpus="code__test", sensitivity="include")
    assert "result capped" not in out


# ── Wire shape of the search tool (nexus-099mn, shakeout F13) ─────────────
#
# Default mode returns the human-readable text and nothing else. From
# nexus-6jlki it also returned a CallToolResult carrying a structuredContent
# envelope; Claude Code displays structuredContent in place of the text,
# so the model read a JSON dump. ``structured=True`` returns the bare dict.

def _search_hit(*a, **kw):
    return [SearchResult(id="r1", content="vector database internals",
                         distance=0.1234, collection="code__test",
                         metadata={"tumbler": "1.1", "chunk_text_hash": "ab" * 32})]


@pytest.mark.t2_tenant
def test_search_default_mode_returns_the_text_on_consecutive_calls(monkeypatch):
    """Shakeout F13 reported plain text on the first call and a JSON
    envelope on later ones. Default, structured, default: the later calls
    are served by the page-turn cache (one backend search), and each call
    has its own mode's shape."""
    _fresh_page_cache(monkeypatch)
    _mock_t3([{"name": "code__test", "count": 1}])
    calls: list[str] = []

    def _counted(*a, **kw):
        calls.append("search")
        return _search_hit()

    with patch("nexus.search_engine.search_cross_corpus", _counted), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        first = search(query="vector database", corpus="code__test")
        middle = search(query="vector database", corpus="code__test", structured=True)
        last = search(query="vector database", corpus="code__test")
    assert calls == ["search"], "the later calls must come from the page-turn cache"

    for result in (first, last):
        assert type(result) is str, f"default-mode search returned {type(result).__name__}"
    assert first == last
    assert "vector database internals" in first.lower()
    assert type(middle) is dict
    assert middle["ids"] == ["r1"]


@pytest.mark.t2_tenant
def test_search_text_carries_the_truncation_marker(monkeypatch):
    from nexus.mcp import core as mcp_core

    monkeypatch.setattr(mcp_core, "_TEXT_RESULT_CAP_CHARS", 100)
    _mock_t3([{"name": "code__test", "count": 20}])
    results = [
        SearchResult(id=f"r{i}", content=f"padding content number {i} " * 10,
                     distance=0.1, collection="code__test", metadata={})
        for i in range(20)
    ]
    with patch("nexus.search_engine.search_cross_corpus", lambda *a, **kw: results), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        result = search(query="padding", corpus="code__test", limit=20)

    assert type(result) is str
    assert "[search: result capped at 100 chars" in result


def test_search_corpus_resolution_error_is_text():
    _mock_t3([])
    result = search(query="q", corpus="zzznope")
    assert type(result) is str
    assert "No collections match corpus" in result


@pytest.mark.t2_tenant
def test_search_structured_true_wire_call_unchanged():
    """``structured=True`` returns the bare dict the plan runner reads,
    with no text-rendering keys."""
    _mock_t3([{"name": "code__test", "count": 1}])
    with patch("nexus.search_engine.search_cross_corpus",
               lambda *a, **kw: [SearchResult(id="r1", content="x", distance=0.1,
                                              collection="code__test", metadata={})]), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        result = search(query="x", corpus="code__test", structured=True)
    assert isinstance(result, dict)
    assert set(result.keys()) == {
        "ids", "tumblers", "distances", "hybrid_scores", "collections",
        "chunk_collections", "chunk_text_hash",
    }
    assert "truncated" not in result
    assert "truncated_chars" not in result


@pytest.mark.t2_tenant
def test_search_structured_tumblers_carry_the_attached_doc_id():
    """nexus-kkqv7: every structured row's tumbler was "" because the
    envelope read metadata["tumbler"] while search_cross_corpus attaches the
    catalog tumbler as metadata["doc_id"]. A plan step reading
    $stepN.tumblers (plan 473's traverse seeds) got empties. This runs the
    REAL attach step, so the test fails whenever the two sides disagree on
    the key, not just when this read changes."""
    from nexus.search_engine import _attach_doc_ids_from_catalog

    _mock_t3([{"name": "code__test", "count": 1}])

    class _Catalog:
        def docs_for_chashes(self, chashes):
            return {c: ["1.1.4830"] for c in chashes}

    def _cross_corpus(*a, **kw):
        rows = [SearchResult(id="r1", content="x", distance=0.1,
                             collection="code__test",
                             metadata={"chunk_text_hash": "a" * 64})]
        _attach_doc_ids_from_catalog(rows, _Catalog())
        return rows

    with patch("nexus.search_engine.search_cross_corpus", _cross_corpus), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        # A query no other test uses: the page-turn cache (nexus-e4srp) is
        # process-wide and would serve another test's rows for query="x".
        result = search(query="kkqv7 tumbler probe", corpus="code__test", structured=True)
    assert result["tumblers"] == ["1.1.4830"]


@pytest.mark.t2_tenant
def test_search_structured_partial_mismatch_carries_warnings_key():
    """nexus-vply6 fix round 2, point 2: a call that DID return results
    but also skipped a collection (the SAME SearchDiagnostics.
    failed_collections the CLI/text surfaces already render) carries an
    ADDITIVE ``warnings`` key in the structured envelope -- reachable by
    the plan runner as ``$stepN.warnings`` -- while the CLEAN case above
    stays exactly as pinned (the key is present only when there is
    something to warn about, never unconditionally)."""
    from nexus.search_engine import SearchDiagnostics

    _mock_t3([{"name": "code__test", "count": 1}])

    def _fake_cross_corpus(*a, **kw):
        diag_out = kw.get("diagnostics_out")
        if diag_out is not None:
            diag_out.append(SearchDiagnostics(
                per_collection={"code__test": (1, 0, None, None)},
                total_dropped=0, total_raw=1,
                failed_collections={"knowledge__seam": "HTTP 400: dim mismatch"},
            ))
        return [SearchResult(id="r1", content="x", distance=0.1,
                             collection="code__test", metadata={})]

    # A query distinct from the sibling clean-case test above -- the
    # search() page cache keys on (query, target, where, cluster_by,
    # topic, threshold, lexical), NOT on `structured`, so reusing the
    # same query string would read back THAT test's cached (warning-free)
    # diag instead of exercising this test's fake dispatcher.
    with patch("nexus.search_engine.search_cross_corpus", _fake_cross_corpus), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        result = search(query="x-vply6-partial-mismatch", corpus="code__test", structured=True)

    assert result["ids"] == ["r1"]
    assert result["warnings"] == [
        "Note: 1 collection(s) were excluded by service errors and NOT "
        "searched: knowledge__seam: HTTP 400: dim mismatch",
    ]

    with patch("nexus.search_engine.search_cross_corpus", _fake_cross_corpus), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        text_result = search(query="x-vply6-partial-mismatch-text", corpus="code__test")
    rendered = text_result
    assert "excluded by service errors" in rendered
    assert "knowledge__seam" in rendered


def test_scoped_search_tools_cap_oversized_results(monkeypatch):
    """Critique [23267] Significant 1: search_metadata_scoped,
    search_topic_scoped and search_graph_hop share the unbounded
    limit+content shape of search()/query() and were missed by the
    first cap sweep. One test per tool, same monkeypatched-cap idiom."""
    from nexus.mcp import core as mcp_core

    monkeypatch.setattr(mcp_core, "_TEXT_RESULT_CAP_CHARS", 100)
    _mock_t3([{"name": "knowledge__k", "count": 20}])
    rows = [
        {"id": f"1.1.{i}", "collection": "knowledge__k", "distance": 0.1,
         "content": f"padding content number {i} " * 10, "chash": ""}
        for i in range(20)
    ]
    # The text render asks the catalog for DEVONthink route lines on darwin (nexus.dt_pages); a stub keeps that
    # lookup off the real catalog, which this tenant-less test must not reach.
    with patch("nexus.db.http_vector_client.is_service_backed", return_value=True), \
         patch.object(mcp_core, "_grouped_combined_query", return_value=list(rows)), \
         patch.object(mcp_core, "_get_catalog", return_value=None):
        out = mcp_core.search_metadata_scoped(query="padding", corpus="knowledge__k")
        assert "[search_metadata_scoped: result capped at 100 chars" in out
        out = mcp_core.search_graph_hop(query="padding", seeds=["1.1"],
                                        corpus="knowledge__k")
        assert "[search_graph_hop: result capped at 100 chars" in out


@pytest.mark.t2_tenant
def test_query_caps_oversized_result(monkeypatch):
    from nexus.mcp import core as mcp_core

    monkeypatch.setattr(mcp_core, "_TEXT_RESULT_CAP_CHARS", 100)
    _mock_t3([{"name": "code__test", "count": 20}])
    results = [
        SearchResult(id=f"r{i}", content=f"padding content number {i} " * 10,
                     distance=0.1, collection="code__test",
                     metadata={"title": f"doc{i}"})
        for i in range(20)
    ]
    with patch("nexus.search_engine.search_cross_corpus", lambda *a, **kw: results), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = query(question="padding", corpus="code__test", limit=20)
    assert "[query: result capped at 100 chars" in out
    assert out.endswith("narrow the query, lower limit, or page with offset=...]")


@pytest.mark.t2_tenant
def test_query_under_cap_is_unaffected():
    _mock_t3([{"name": "code__test", "count": 1}])
    with patch("nexus.search_engine.search_cross_corpus",
               lambda *a, **kw: [SearchResult(id="r1", content="small", distance=0.1,
                                              collection="code__test",
                                              metadata={"title": "solo"})]), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = query(question="small", corpus="code__test")
    assert "result capped" not in out


@pytest.mark.t2_tenant
def test_store_list_caps_oversized_result(t3, monkeypatch, local_mode_write):
    from nexus.mcp import core as mcp_core

    monkeypatch.setattr(mcp_core, "_TEXT_RESULT_CAP_CHARS", 100)
    for i in range(10):
        _put_id(f"entry {i}", "knowledge__capstore", f"cap-test-{i}")
    out = store_list(collection="knowledge__capstore", limit=10)
    assert "[store_list: result capped at 100 chars" in out
    assert out.endswith("narrow the query, lower limit, or page with offset=...]")


@pytest.mark.t2_tenant
def test_store_list_under_cap_is_unaffected(t3, local_mode_write):
    _put_id("solo entry", "knowledge__nocapstore", "one")
    out = store_list(collection="knowledge__nocapstore", limit=10)
    assert "result capped" not in out


@pytest.mark.t2_tenant
def test_store_list_docs_caps_oversized_result(t3, monkeypatch, local_mode_write):
    # docs=True EXPLICITLY ignores limit/offset and scans the full
    # collection (nexus-2xjge audit's clearest unbounded case).
    from nexus.mcp import core as mcp_core

    monkeypatch.setattr(mcp_core, "_TEXT_RESULT_CAP_CHARS", 100)
    for i in range(10):
        _put_id(f"docs-entry {i}", "knowledge__capdocs", f"cap-doc-{i}")
    out = store_list(collection="knowledge__capdocs", docs=True)
    assert "[store_list: result capped at 100 chars" in out


@pytest.mark.t2_tenant
def test_memory_search_caps_oversized_result(t2_path, monkeypatch):
    from nexus.mcp import core as mcp_core

    monkeypatch.setattr(mcp_core, "_TEXT_RESULT_CAP_CHARS", 100)
    for i in range(10):
        memory_put(content=f"finding about capping topic {i}", project="capproj", title=f"cap{i}.md")
    out = memory_search(query="capping", limit=10)
    assert "[memory_search: result capped at 100 chars" in out
    assert out.endswith("narrow the query, lower limit, or page with offset=...]")


@pytest.mark.t2_tenant
def test_memory_search_under_cap_is_unaffected(t2_path):
    memory_put(content="a small finding", project="nocapproj", title="one.md")
    out = memory_search(query="small", limit=10)
    assert "result capped" not in out


@pytest.mark.t2_tenant
def test_plan_search_caps_oversized_result(t2_path, monkeypatch):
    from nexus.mcp import core as mcp_core

    monkeypatch.setattr(mcp_core, "_TEXT_RESULT_CAP_CHARS", 100)
    for i in range(10):
        answer_plan_save(
            query=f"capping plan query {i}",
            plan_json='{"steps": [{"tool": "search", "args": {"query": "$input"}}]}',
            verb="analyze", answer_kind="unknown", project="capplanproj", tags="cap",
        )
    out = answer_plan_search(query="capping plan", project="capplanproj", limit=10)
    assert "[answer_plan_search: result capped at 100 chars" in out
    assert out.endswith("narrow the query, lower limit, or page with offset=...]")


@pytest.mark.t2_tenant
def test_plan_search_under_cap_is_unaffected(t2_path):
    answer_plan_save(
        query="a small plan", plan_json='{"steps": []}',
        verb="analyze", answer_kind="unknown", project="nocapplanproj",
    )
    out = answer_plan_search(query="small plan", project="nocapplanproj")
    assert "result capped" not in out


@pytest.mark.t2_tenant
def test_scratch_search_caps_oversized_result(t1, monkeypatch):
    from nexus.mcp import core as mcp_core

    monkeypatch.setattr(mcp_core, "_TEXT_RESULT_CAP_CHARS", 100)
    for i in range(10):
        scratch(action="put", content=f"capping scratch note number {i}")
    out = scratch(action="search", query="capping scratch", limit=10)
    assert "[scratch: result capped at 100 chars" in out
    assert out.endswith("narrow the query, lower limit, or page with offset=...]")


@pytest.mark.t2_tenant
def test_scratch_search_under_cap_is_unaffected(t1):
    scratch(action="put", content="a small note")
    out = scratch(action="search", query="small")
    assert "result capped" not in out


@pytest.mark.t2_tenant
def test_scratch_list_caps_oversized_result(t1, monkeypatch):
    from nexus.mcp import core as mcp_core

    monkeypatch.setattr(mcp_core, "_TEXT_RESULT_CAP_CHARS", 100)
    for i in range(10):
        scratch(action="put", content=f"listed capping item number {i}")
    out = scratch(action="list", limit=10)
    assert "[scratch: result capped at 100 chars" in out
    assert out.endswith("narrow the query, lower limit, or page with offset=...]")


@pytest.mark.t2_tenant
def test_scratch_list_under_cap_is_unaffected(t1):
    scratch(action="put", content="a small listed item")
    out = scratch(action="list")
    assert "result capped" not in out


# ── Plans ────────────────────────────────────────────────────────────────────

@pytest.mark.t2_tenant
def test_plan_save_and_search(t2_path):
    result = answer_plan_save(
        query="compare error handling",
        plan_json='{"steps": [{"tool": "search", "args": {"query": "$input"}}]}',
        verb="analyze", answer_kind="unknown",
        project="testproj", tags="search,compare",
    )
    assert "Saved plan:" in result
    assert "compare error handling" in answer_plan_search(query="error handling", project="testproj")


@pytest.mark.t2_tenant
def test_plan_save_refuses_verbless(t2_path):
    # nexus-fiovt: the MCP answer_plan_save tool must refuse a verb-less write — the
    # source of the NULL-verb pollution (implementation plans keyed by task
    # description that false-match non-verb-filtered nx_answer questions).
    result = answer_plan_save(
        query="RDR-999 phased execution plan: do the thing",
        plan_json='{"steps": []}',
        project="testproj",
    )
    assert "Plan not saved" in result
    assert "verb" in result.lower()
    # And it did NOT persist — a search finds nothing.
    assert "No matching plans" in answer_plan_search(query="RDR-999 phased execution", project="testproj")


@pytest.mark.t2_tenant
def test_plan_search_empty(t2_path):
    assert "No matching plans" in answer_plan_search(query="nonexistent")


@pytest.mark.t2_tenant
def test_plan_delete_round_trip(t2_path):
    # nexus-v92zj: answer_plan_save's destructive counterpart — a throwaway probe
    # entry must be removable via MCP without direct DB access.
    answer_plan_save(
        query="throwaway shakeout probe entry",
        plan_json='{"steps": [{"tool": "search", "args": {"query": "$input"}}]}',
        verb="query", answer_kind="unknown",
        project="testproj", tags="shakeout-probe",
    )
    out = answer_plan_search(query="shakeout probe", project="testproj")
    plan_id = int(out.split("]")[0].lstrip("["))
    result = answer_plan_delete(plan_id=plan_id)
    assert f"Deleted plan id={plan_id}" in result
    assert "throwaway shakeout probe" in result
    assert "No matching plans" in answer_plan_search(query="shakeout probe", project="testproj")


@pytest.mark.t2_tenant
def test_plan_delete_not_found(t2_path):
    assert "Not found: plan id 999999" in answer_plan_delete(plan_id=999999)


# ── _get_catalog error propagation ───────────────────────────────────────────

# ── Query catalog-routing ────────────────────────────────────────────────────

@pytest.fixture()
def catalog_with_docs(monkeypatch):
    # nexus-i711w terminal deletion: seed through the ACTIVE (service)
    # catalog — query()'s catalog-routing resolves the same per-test
    # tenant, so the old local-Catalog pin on _get_catalog is gone with
    # the local Catalog itself.
    from tests._catalog_fixture_ops import ActiveCatalog
    # RDR-229 P3.1: the seed registers each collection before its documents, and the registration derives
    # the model from the mode. The module's cloud_mode mock would derive voyage, which the substrate's
    # engine (bge profile) refuses, so only the seeding runs as local mode; the test body keeps cloud mode.
    with monkeypatch.context() as seeding:
        seeding.setattr("nexus.config.is_local_mode", lambda: True)
        return _seed_catalog_with_docs(ActiveCatalog())


def _seed_catalog_with_docs(cat):
    o1 = cat.register_owner("nexus", "repo", repo_hash="571b8edd")
    o2 = cat.register_owner("papers", "curator")
    # RDR-229 P3.1: a document names a registered collection, and the engine registers only its own
    # profile's model (bge here), so these collections carry it (they were voyage names). ActiveCatalog
    # registers each before the document.
    code_col = "code__nexus__bge-base-en-v15-768__v1"
    papers_col = "knowledge__papers__bge-base-en-v15-768__v1"
    cat.register(o1, "indexer.py", content_type="code", file_path="src/nexus/indexer.py",
                 physical_collection=code_col, chunk_count=10, author="hal")
    cat.register(o1, "chunker.py", content_type="code", file_path="src/nexus/chunker.py",
                 physical_collection=code_col, chunk_count=5, author="hal")
    cat.register(o2, "Attention Paper", content_type="paper",
                 physical_collection=papers_col, chunk_count=20, author="Vaswani")
    cat.register(o2, "BERT Paper", content_type="paper",
                 physical_collection=papers_col, chunk_count=15, author="Devlin")
    # nexus-fgxmk: exact titles, never find()[0] — both seeds share the token "paper".
    cat.link(cat.find_by_title_exact("Attention Paper")[0].tumbler,
             cat.find_by_title_exact("BERT Paper")[0].tumbler, "cites", created_by="test")
    return cat


class TestQueryCatalogRouting:
    @pytest.mark.t2_tenant
    def test_backward_compat(self, t3):
        t3.put(
            collection="knowledge__test__voyage-context-3__v1",
            content="vector database chunking", title="doc1",
        )
        assert not query(question="vector database", corpus="knowledge__test").startswith("Error:")

    @pytest.mark.t2_tenant
    @pytest.mark.parametrize("kwargs, collection, content, expect_in", [
        pytest.param({"author": "Vaswani"}, "knowledge__papers__voyage-context-3__v1",
                     "transformer attention mechanism",
                     ["knowledge__papers__voyage-context-3__v1"], id="author"),
        pytest.param({"content_type": "code"}, "code__nexus__voyage-code-3__v1",
                     "def index_repo(): chunking pipeline", [], id="content-type"),
        pytest.param({"subtree": "1.1"}, "code__nexus__voyage-code-3__v1",
                     "def chunk_file(): ast parsing", [], id="subtree"),
        pytest.param({"follow_links": "cites"}, "knowledge__papers__voyage-context-3__v1",
                     "transformer attention is all you need", [], id="follow-links"),
    ])
    def test_catalog_filter_on_non_service_t3_is_loud_rejected(
        self, t3, catalog_with_docs, kwargs, collection, content, expect_in,
    ):
        """RDR-156 P4.2c (nexus-2bqpn): this file's ``t3`` fixture injects a
        non-service ``InMemoryVectorClient`` (module docstring: "no API
        keys or network required"). Catalog params used to route through
        the app-side dance against exactly this substrate; the dance is
        deleted, so catalog params + non-service T3 now loud-reject instead
        of retrieving real content — real-content assertions moved to the
        service-mode fake-backed coverage in tests/test_query_repoint.py."""
        t3.put(collection=collection, content=content, title="t")
        result = query(question=content.split(":")[0] if ":" in content else content[:20], **kwargs)
        assert result.startswith("Error:")
        assert "HttpVectorClient-backed" in result

    def test_catalog_params_without_catalog(self, t3, monkeypatch):
        import nexus.mcp.core as mod
        monkeypatch.setattr(mod, "_get_catalog", lambda: None)
        assert "catalog not initialized" in query(question="test", author="someone").lower()

    @pytest.mark.t2_tenant
    @pytest.mark.parametrize("kwargs", [
        pytest.param({"author": "NonexistentAuthor"}, id="author-no-match"),
        pytest.param({"subtree": "9.9"}, id="subtree-empty"),
    ])
    def test_catalog_no_match_on_non_service_t3_is_loud_rejected(self, t3, catalog_with_docs, kwargs):
        """RDR-156 P4.2c (nexus-2bqpn): same non-service substrate as above —
        the catalog-not-initialized guard runs first (still reachable), but
        with a real catalog present the next gate is now the service-mode
        loud reject, not a dance-produced 'no documents found'."""
        result = query(question="anything", **kwargs)
        assert result.startswith("Error:")
        assert "HttpVectorClient-backed" in result


# ── Cluster output (RDR-056) ────────────────────────────────────────────────

def _make_clustered_results() -> list[SearchResult]:
    return [
        SearchResult(id="a1", content="HNSW tail failures in approximate search",
                     distance=0.41, collection="knowledge__papers",
                     metadata={"_cluster_label": "HNSW Robustness", "title": "HNSW paper"}),
        SearchResult(id="a2", content="Graph-based index failures compound in pipelines",
                     distance=0.52, collection="knowledge__papers",
                     metadata={"_cluster_label": "HNSW Robustness", "title": "Pipeline paper"}),
        SearchResult(id="b1", content="Ward hierarchical clustering groups results",
                     distance=0.45, collection="docs__manual",
                     metadata={"_cluster_label": "Result Clustering", "title": "Clustering doc"}),
        SearchResult(id="b2", content="Semantic grouping improves LLM comprehension",
                     distance=0.55, collection="docs__manual",
                     metadata={"_cluster_label": "Result Clustering", "title": "LLM doc"}),
    ]


def _search_clustered(results, corpus="knowledge,docs", cluster_by="semantic"):
    collections = [{"name": "knowledge__papers", "count": 10}]
    if "docs" in corpus:
        collections.append({"name": "docs__manual", "count": 5})
    _mock_t3(collections)
    with patch("nexus.search_engine.search_cross_corpus",
               lambda q, c, n_results=10, t3=None, where=None, **kw: results):
        return _search_render("test query", corpus=corpus, cluster_by=cluster_by, sensitivity="include")


@pytest.mark.t2_tenant
def test_cluster_labels_in_output():
    output = _search_clustered(_make_clustered_results())
    assert "HNSW Robustness" in output and "Result Clustering" in output


@pytest.mark.t2_tenant
def test_cluster_order_preserved():
    output = _search_clustered(_make_clustered_results())
    positions = [output.find(s) for s in (
        "HNSW tail failures", "Graph-based index", "Ward hierarchical", "Semantic grouping")]
    assert positions == sorted(positions) and all(p >= 0 for p in positions)


@pytest.mark.t2_tenant
def test_flat_search_no_cluster_headers():
    results = [SearchResult(id="r1", content="some result", distance=0.3,
                            collection="knowledge__papers", metadata={"title": "Paper"})]
    output = _search_clustered(results, corpus="knowledge", cluster_by="")
    assert "---" not in output.split("\n--- showing")[0]


# ── T1 session sharing ──────────────────────────────────────────────────────

def test_t1_shared_session():
    client = make_vector_test_client()
    t1a = T1Database(session_id="shared-42", client=client)
    t1b = T1Database(session_id="shared-42", client=client)
    doc_id = t1a.put("shared entry from A")
    entry = t1b.get(doc_id)
    assert entry is not None and entry["content"] == "shared entry from A"
    assert any("shared entry from A" in r["content"] for r in t1b.search("shared entry", n_results=5))


def test_t1_session_isolation():
    client = make_vector_test_client()
    t1a = T1Database(session_id="session-alpha", client=client)
    t1b = T1Database(session_id="session-beta", client=client)
    t1a.put("alpha only")
    t1b.put("beta only")
    assert all(e["content"] != "beta only" for e in t1a.list_entries())
    assert all(e["content"] != "alpha only" for e in t1b.list_entries())





# ── MCP client SDK round-trip (integration) ──────────────────────────────────

@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.skipif(
    not _service_reachable(),
    reason="nexus-o06g4: live MCP round-trip in cloud_mode needs a reachable "
    "nexus-service (start with 'nx daemon service start' or export "
    "NX_SERVICE_URL/NX_SERVICE_TOKEN)",
)
async def test_mcp_server_round_trip():
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client

    nx_mcp = Path(sys.executable).parent / "nx-mcp"
    if not nx_mcp.exists():
        pytest.skip("nx-mcp entry point not found; run 'uv sync' first")

    # Resolve the endpoint inside the ISOLATED test env (the autouse fixture
    # points NEXUS_CONFIG_DIR at a per-test tmp dir): the module skipif ran at
    # collection time against the ambient config dir, so it can be reachable
    # there yet unresolvable here. Skip rather than false-fail in that case —
    # this test must never round-trip against the live install's endpoint.
    from nexus.db.service_endpoint import resolve_service_config
    try:
        host, port, token = resolve_service_config()
    except RuntimeError:
        # nexus-4doqz: inside local-service-gate.sh this used to skip with
        # a message prescribing... running the gate. The gate's
        # NX_SERVICE_* exports are (correctly) scrubbed by the autouse
        # _isolate_service_endpoint_env fixture, so resolution failed even
        # when the gate had provisioned a real service. The gate now ALSO
        # exports NX_GATE_SERVICE_* — names the scrub does not strip,
        # carrying the gate's own provisioned endpoint, never ambient
        # operator credentials. Under the gate (marker set) an unresolvable
        # endpoint is a FAILURE, never a skip: the gate's own passed-count
        # is evidence, and a test that silently declines inside its named
        # enabler is the success-shaped-emptiness class (nexus-moht0).
        if os.environ.get("NX_GATE_SERVICE_EXPECTED") == "1":
            host = os.environ.get("NX_GATE_SERVICE_HOST", "")
            port_s = os.environ.get("NX_GATE_SERVICE_PORT", "")
            token = os.environ.get("NX_GATE_SERVICE_TOKEN", "")
            if not (host and port_s and token):
                pytest.fail(
                    "local-service-gate.sh set NX_GATE_SERVICE_EXPECTED=1 "
                    "but the NX_GATE_SERVICE_{HOST,PORT,TOKEN} triplet is "
                    "incomplete — the gate promised an endpoint it did not "
                    "deliver (nexus-4doqz: never skip inside the enabler)"
                )
            port = int(port_s)
        else:
            pytest.skip(
                "no service endpoint resolvable in the isolated test env "
                "(export NX_SERVICE_PORT/NX_SERVICE_TOKEN or run via "
                "tests/e2e/local-service-gate.sh)"
            )

    # nexus-f4wcg: StdioServerParameters(env=None) does NOT inherit os.environ
    # — the MCP SDK strips the child env to a 6-var safe set (HOME, PATH, ...).
    # The spawned nx-mcp therefore resolved the REAL ~/.config/nexus: on a dev
    # box with config.yml service_url set it round-tripped against the
    # production service; in CI (empty runner config) it failed loud. Build the
    # child env explicitly: forward the nexus/test isolation vars, then pin the
    # endpoint this test just resolved (NX_SERVICE_URL is dropped so the pinned
    # host/port halves cannot be outranked by a cloud URL leg). The explicit
    # get_default_environment() base is deliberate — stdio_client happens to
    # re-merge it internally today, but that's an SDK implementation detail.
    env = get_default_environment()
    env.update(
        {k: v for k, v in os.environ.items()
         if k.startswith(("NX_", "NEXUS_", "CHROMA_", "VOYAGE_"))}
    )
    env.pop("NX_SERVICE_URL", None)
    # The autouse _isolate_t1_sessions fixture minted NX_T1_SESSION /
    # NX_T1_SESSION_ID against the TEST SUBSTRATE engine; forwarding them
    # makes the child's T1 routing take USE_INHERITED and present a token
    # the pinned endpoint below never issued (401 on /v1/t1/put, no lease
    # to self-heal from in the isolated config dir). Strip them so the
    # spawned server MINTS its own session against the endpoint it is
    # actually pointed at. Latent since the fixture landed; first surfaced
    # when c847182ce made this test actually RUN under the gate.
    for t1_var in ("NX_T1_SESSION", "NX_T1_SESSION_ID", "NX_T1_HOST", "NX_T1_PORT", "NX_T1_ISOLATED"):
        env.pop(t1_var, None)
    # With the inherited token gone the child takes the MINT branch, which
    # needs a resolvable session id (NX_SESSION_ID — resolve_session_id's
    # env tier; CLAUDE_CODE_SESSION_ID is not forwarded and the isolated child
    # has no token file). A fresh uuid makes the child mint its own
    # session against the endpoint pinned below — the same MINT code path a
    # real MCP spawn executes at session start (production usually resolves
    # the id via CLAUDE_CODE_SESSION_ID instead; the mint itself is identical).
    from uuid import uuid4
    env.update({
        "NX_STORAGE_BACKEND": "service",
        "NX_SERVICE_HOST": host,
        "NX_SERVICE_PORT": str(port),
        "NX_SERVICE_TOKEN": token,
        "NX_SESSION_ID": str(uuid4()),
    })
    server_params = StdioServerParameters(command=str(nx_mcp), args=[], env=env)
    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tool_names = [t.name for t in (await session.list_tools()).tools]
            # All 15 core tools must be present
            expected_core_tools = {
                "search", "query", "store_put", "store_get", "store_list",
                "memory_put", "memory_get", "memory_delete", "memory_search", "memory_consolidate",
                "scratch", "scratch_manage", "collection_list",
                "answer_plan_save", "answer_plan_search", "answer_plan_delete",
            }
            for expected in expected_core_tools:
                assert expected in tool_names, f"core tool missing: {expected}"

            # Demoted tools must NOT be registered
            for demoted in ("store_delete", "collection_info", "collection_verify"):
                assert demoted not in tool_names, f"demoted tool registered: {demoted}"

            # Catalog-only tools must NOT appear in core server
            for catalog_tool in ("show", "register", "links", "link_query", "resolve", "stats"):
                assert catalog_tool not in tool_names, f"catalog tool in core: {catalog_tool}"

            r = await session.call_tool("scratch", {"action": "put", "content": "integration test entry", "tags": "test"})
            assert "Stored:" in r.content[0].text or "isolated" in r.content[0].text.lower()

            r = await session.call_tool("scratch", {"action": "list"})
            assert "integration test" in r.content[0].text or "No scratch" in r.content[0].text

            r = await session.call_tool("memory_put", {"content": "integration memory test", "project": "mcp-integ", "title": "round-trip.md"})
            assert "Stored:" in r.content[0].text

            r = await session.call_tool("memory_get", {"project": "mcp-integ", "title": "round-trip.md"})
            assert "integration memory test" in r.content[0].text

            r = await session.call_tool("memory_search", {"query": "integration", "project": "mcp-integ"})
            assert "integration" in r.content[0].text.lower()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_mcp_catalog_server_round_trip():
    """Verify nexus-catalog server registers exactly the 10 catalog tools."""
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client

    nx_mcp_catalog = Path(sys.executable).parent / "nx-mcp-catalog"
    if not nx_mcp_catalog.exists():
        pytest.skip(
            f"nx-mcp-catalog entry point not found next to {sys.executable}; "
            "run 'uv sync' in a dev checkout, or 'nx self install' if this "
            "interpreter is a generation (nexus-utpuw.19: the old message "
            "named scripts/reinstall-tool.sh, which installs the TOOL and so "
            "would not have fixed a dev venv missing its entry points)"
        )

    # Same child-env discipline as test_mcp_server_round_trip: the SDK's
    # default env strips os.environ, so forward the isolation vars
    # (NEXUS_CONFIG_DIR / NEXUS_CATALOG_PATH tmp redirects in particular)
    # instead of letting the child read the real ~/.config/nexus.
    env = get_default_environment()
    env.update(
        {k: v for k, v in os.environ.items()
         if k.startswith(("NX_", "NEXUS_", "CHROMA_", "VOYAGE_"))}
    )
    server_params = StdioServerParameters(command=str(nx_mcp_catalog), args=[], env=env)
    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tool_names = [t.name for t in (await session.list_tools()).tools]

            expected_catalog_tools = {
                "search", "show", "list",
                "register", "update",
                "link", "links", "link_query",
                "resolve", "stats",
            }
            for expected in expected_catalog_tools:
                assert expected in tool_names, f"catalog tool missing: {expected}"

            # Demoted catalog tools must NOT be registered (check both old and short names)
            for demoted in ("catalog_unlink", "catalog_link_audit", "catalog_link_bulk",
                            "unlink", "link_audit", "link_bulk"):
                assert demoted not in tool_names, f"demoted tool registered: {demoted}"

            # Core-specific tools must NOT appear in catalog server
            for core_tool in ("query", "store_put", "memory_put", "scratch"):
                assert core_tool not in tool_names, f"core tool in catalog: {core_tool}"

            # Smoke test
            r = await session.call_tool("stats", {})
            assert r.content[0].text

            # nexus-cnzei.1: `search` over the wire takes the arguments every
            # skill passes. For three weeks it was backed by a private
            # two-argument helper and only an in-process import was tested.
            tools = {t.name: t for t in (await session.list_tools()).tools}
            assert "query" in tools["search"].input_schema.get("properties", {})
            r = await session.call_tool("search", {"query": "nexus"})
            assert not r.is_error, r.content


def test_mcp_shim_imports():
    """Verify mcp_server.py shim re-exports all expected symbols."""
    from nexus.mcp_server import (
        search, query, store_put, store_get, store_list, store_delete,
        memory_put, memory_get, memory_delete, memory_search, memory_consolidate,
        scratch, scratch_manage, collection_list, collection_info,
        collection_verify, answer_plan_save, answer_plan_search, answer_plan_delete,
        plan_save, plan_search, plan_delete,  # deprecated old names, importable for one client release (nexus-sby49.4)
        catalog_search, catalog_show, catalog_list, catalog_register,
        catalog_update, catalog_link, catalog_links, catalog_unlink,
        catalog_link_audit, catalog_link_bulk, catalog_link_query,
        catalog_resolve, catalog_stats,
        _inject_t1, _inject_t3, _reset_singletons,
        _get_t1, _get_t3, _get_catalog,
    )
    for fn in (search, query, store_put, catalog_search, _inject_t1, _reset_singletons):
        assert callable(fn)



# nexus-0fw11: the MCP write tool has no default subject and refuses placeholders.


def test_store_put_has_no_default_collection() -> None:
    import inspect

    from nexus.mcp.core import store_put

    param = inspect.signature(store_put).parameters["collection"]
    assert param.default is inspect.Parameter.empty


def test_store_put_refuses_a_placeholder_collection() -> None:
    from nexus.mcp.core import store_put

    result = store_put(content="a note", collection="knowledge", title="placeholder-probe")
    assert result.startswith("Error:"), result
    assert "placeholder" in result and "docs/collections.md" in result


# ── nexus-onn7s: annotated context block on the text renders ────────────────


@pytest.mark.t2_tenant
def test_search_render_leads_with_the_reader_instruction_and_annotates_age(t3):
    from nexus.context_annotations import READER_INSTRUCTION

    coll = "knowledge__ctxblock__voyage-context-3__v1"
    t3.put(collection=coll, content="a note about annotated retrieval context", title="ctxnote")
    out = _search_render(query="annotated retrieval context", corpus=coll, limit=5, offset=0, sensitivity="include")
    assert out.startswith(READER_INSTRUCTION), out[:120]
    # nexus-6pfgb.11: the age line is the OWNING document's, read from the catalog; the chunk
    # row's own indexed_at is the last writer's and is not read. This note has no catalog
    # document (t3.put registers none), so its hit prints no age line ...
    assert "indexed 20" not in out and "d ago)" not in out, out
    # ... and the same hit with a catalog owner prints that owner's.
    from types import SimpleNamespace

    from nexus.catalog.tumbler import Tumbler
    from nexus.catalog.types import CatalogEntry

    chash = _search_render(
        query="annotated retrieval context", corpus=coll, limit=5, offset=0, structured=True, sensitivity="include",
    )["chunk_text_hash"][0]
    owner = CatalogEntry(
        tumbler=Tumbler.parse("1.1.1"), title="ctxnote", author="", year=0, content_type="knowledge",
        file_path="", corpus="", physical_collection=coll, chunk_count=1, head_hash="",
        indexed_at="2026-09-01T00:00:00+00:00",
    )
    catalog = SimpleNamespace(
        chash_positions=lambda chashes: [
            {"chash": chash, "doc_id": "1.1.1", "position": 0, "chunk_count": 1, "collection": coll},
        ],
        resolve_many=lambda doc_ids: {"1.1.1": owner},
    )
    with patch("nexus.mcp.core._get_catalog", return_value=catalog):
        # A new query string: the first query's result list is cached with its (owner-less) metadata.
        owned = _search_render(query="a note about annotated retrieval context", corpus=coll, limit=5, offset=0, sensitivity="include")
    assert "indexed 2026-09-01" in owned and "d ago)" in owned, owned
    # structured output is untouched by the annotation
    structured = _search_render(query="annotated retrieval context", corpus=coll, limit=5, offset=0, structured=True, sensitivity="include")
    assert set(structured) == {
        "ids", "tumblers", "distances", "hybrid_scores", "collections",
        "chunk_collections", "chunk_text_hash",
    }


# ── RDR-204 Phase 3 funnel (nexus-ft04v.21): _resolve_corpus_target ─────────

@pytest.mark.t2_tenant
def test_resolve_corpus_target_funnel_pinned(monkeypatch):
    """The two raw sites in ``_resolve_corpus_target`` (the ``corpus ==
    "all"`` prefix-collection loop's ``n.split("__", 1)[0]``, and the
    per-part ``"__" in part`` dispatch) became funnel-helper calls. Pin:
    a dunder-free collection name, a quarantine-prefixed non-conformant
    name, and a conformant name all resolve exactly as the raw string ops
    used to."""
    from nexus.mcp import core as mcp_core

    all_names = ["rgcache", "quarantine-docs__x", "code__myrepo__voyage-code-3__v1"]
    monkeypatch.setattr(mcp_core, "_get_collection_names", lambda: all_names)
    monkeypatch.setattr(
        mcp_core, "_get_collection_counts", lambda: dict.fromkeys(all_names, 100),
    )

    target = mcp_core._resolve_corpus_target(
        "rgcache,quarantine-docs__x,code__myrepo__voyage-code-3__v1", t3=None,
    )
    assert target == all_names


def test_search_refuses_a_limit_past_the_documented_cap():
    """nexus-zdzm5: limit=301 returned 301 rows (118 KB) though the tool
    documents limit <= 300. It is refused, with the paging remedy."""
    text = search(query="zdzm5 limit probe", corpus="code__test", limit=301)
    assert text.startswith("Error: limit must be between 1 and 300, got 301")
    assert "offset" in text
    assert search(query="zdzm5 limit probe", corpus="code__test", limit=0,
                  structured=True)["error"].startswith("limit must be")


def test_search_error_is_the_text(monkeypatch):
    """nexus-zdzm5: a failed search rode out as empty ids in a success-shaped
    structuredContent, so a client reading structuredContent saw "no hits".
    Since nexus-099mn there is no structuredContent; the error is the text.
    The background fan-out counts refresh is stubbed: on a loaded runner it
    outlived the 2 s teardown join, ran after the mock T3 was gone and reached
    storage with no tenant (7.84.0 PR CI shard 1)."""
    from nexus import mcp_infra  # noqa: PLC0415 — local, matches this file's per-test imports

    monkeypatch.setattr(mcp_infra, "_start_fanout_counts_refresh", lambda: None)
    _mock_t3([{"name": "code__test", "count": 1}])
    result = search(query="zdzm5 error probe", corpus="no_such_corpus_zz")
    assert type(result) is str
    assert "no_such_corpus_zz" in result


@pytest.mark.t2_tenant
def test_lexical_search_asks_for_the_rerank_and_orders_by_it():
    """nexus-zdzm5 (surface A A2, RDR-217): MCP search never requested the
    server rerank, so a lexical row (vector distance usually the worst in the
    window) was ordered by distance and cut; lexical=true changed the scores
    and not the rows. It now reranks, and rerank-scored rows lead."""
    t3 = _mock_t3([{"name": "code__test", "count": 1}])
    t3.supports_server_rerank = True
    seen: dict = {}

    def _cross_corpus(*a, **kw):
        seen.update(kw)
        return [
            SearchResult(id="vector-near", content="x", distance=0.1,
                         collection="code__test", metadata={}),
            SearchResult(id="lexical-far", content="x", distance=0.9,
                         collection="code__test", metadata={"rerank_score": 0.95}),
            SearchResult(id="scored-mid", content="x", distance=0.2,
                         collection="code__test", metadata={"rerank_score": 0.5}),
        ]

    with patch("nexus.search_engine.search_cross_corpus", _cross_corpus), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        result = search(query="zdzm5 lexical probe", corpus="code__test",
                        lexical=True, structured=True)
    assert seen["rerank"] is True
    assert result["ids"] == ["lexical-far", "scored-mid", "vector-near"]


@pytest.mark.t2_tenant
def test_a_non_lexical_search_does_not_ask_for_the_rerank():
    t3 = _mock_t3([{"name": "code__test", "count": 1}])
    t3.supports_server_rerank = True
    seen: dict = {}

    def _cross_corpus(*a, **kw):
        seen.update(kw)
        return [SearchResult(id="r1", content="x", distance=0.1,
                             collection="code__test", metadata={})]

    with patch("nexus.search_engine.search_cross_corpus", _cross_corpus), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        search(query="zdzm5 plain probe", corpus="code__test", structured=True)
    assert seen["rerank"] is False


@pytest.mark.t2_tenant
def test_semantic_clustering_keeps_the_lexical_rerank_order():
    """Review finding on a463fa4ce: cluster_by="semantic" restored the
    pre-rerank cluster order after the rerank, putting a lexical row back
    at its distance position. Clusters stay contiguous; the rerank orders
    clusters and rows within them."""
    t3 = _mock_t3([{"name": "code__test", "count": 1}])
    t3.supports_server_rerank = True

    def _cross_corpus(*a, **kw):
        return [
            SearchResult(id="near-a", content="x", distance=0.1, collection="code__test",
                         metadata={"_cluster_label": "A", "rerank_score": 0.2}),
            SearchResult(id="near-a2", content="x", distance=0.15, collection="code__test",
                         metadata={"_cluster_label": "A", "rerank_score": 0.1}),
            SearchResult(id="lexical-b", content="x", distance=0.9, collection="code__test",
                         metadata={"_cluster_label": "B", "rerank_score": 0.95}),
        ]

    with patch("nexus.search_engine.search_cross_corpus", _cross_corpus), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        result = search(query="zdzm5 cluster probe", corpus="code__test",
                        lexical=True, cluster_by="semantic", structured=True)
    assert result["ids"] == ["lexical-b", "near-a", "near-a2"]


@pytest.mark.t2_tenant
def test_topic_grouped_clusters_stay_contiguous_under_the_lexical_rerank():
    """Review finding on 312751471: topic grouping labels rows _topic_label,
    not _cluster_label; keying on _cluster_label alone collapsed every row
    into one group and interleaved the topics."""
    t3 = _mock_t3([{"name": "code__test", "count": 1}])
    t3.supports_server_rerank = True

    def _cross_corpus(*a, **kw):
        return [
            SearchResult(id="a1", content="x", distance=0.1, collection="code__test",
                         metadata={"_topic_label": "A", "rerank_score": 0.9}),
            SearchResult(id="b1", content="x", distance=0.2, collection="code__test",
                         metadata={"_topic_label": "B", "rerank_score": 0.8}),
            SearchResult(id="a2", content="x", distance=0.3, collection="code__test",
                         metadata={"_topic_label": "A", "rerank_score": 0.1}),
        ]

    with patch("nexus.search_engine.search_cross_corpus", _cross_corpus), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        result = search(query="topic cluster probe", corpus="code__test",
                        lexical=True, cluster_by="semantic", structured=True)
    assert result["ids"] == ["a1", "a2", "b1"]


def test_the_page_cache_returns_the_note_of_the_entry_it_returns():
    """312751471: the degrade note is read with its entry, under one lock."""
    from nexus.mcp import core as _core

    _core._page_cache_put(("k1",), ["r"], 10, [], note="degraded-1")
    assert _core._page_cache_get(("k1",), 5) == (["r"], [], "degraded-1")
    _core._page_cache_put(("k2",), ["s"], 10, [], note=None)
    assert _core._page_cache_get(("k1",), 5) is None
    assert _core._page_cache_get(("k2",), 5) == (["s"], [], None)


@pytest.mark.t2_tenant
def test_a_topic_grouped_text_render_prints_the_topic_headers():
    """Critique of 29fab0df4/634cc2b66: the text header read only
    _cluster_label, so topic-grouped results printed no headers."""
    _mock_t3([{"name": "code__test", "count": 1}])

    def _cross_corpus(*a, **kw):
        return [
            SearchResult(id="a1", content="alpha", distance=0.1, collection="code__test",
                         metadata={"_topic_label": "Topic Alpha"}),
            SearchResult(id="b1", content="beta", distance=0.2, collection="code__test",
                         metadata={"_topic_label": "Topic Beta"}),
        ]

    with patch("nexus.search_engine.search_cross_corpus", _cross_corpus), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        text = search(query="topic header probe", corpus="code__test",
                      cluster_by="semantic")
    assert "── Topic Alpha ──" in text
    assert "── Topic Beta ──" in text


def test_query_groups_a_shared_chunk_under_the_row_owner_not_the_first_holder():
    """nexus-tko2w (RDR-236 Phase 3 client half): ``query()``'s document
    grouping keyed a hit by ``sorted(docs_for_chashes(chash))[0]``, the
    tenant-wide first holder, ahead of the row's own ``doc_id``. A search row
    names its owner (the engine's collection-scoped first owner from
    engine-service-v0.1.170, else the client's chash_positions pairing), and
    ``search_cross_corpus`` stamps that owner's manifest length as
    ``chunk_count`` on the hit. nexus-6pfgb.12 (RDR-236 Phase 2): the grouping
    reads those stamps and makes no catalog call of its own, so the fake
    catalog here refuses every call."""
    _mock_t3([{"name": "code__test", "count": 1}])
    chash = "ab" * 32

    def fake(*_a, **_kw):
        # Two hits on the one chunk, each attributed to a different owner. A grouping that keyed on
        # sorted(_owner_doc_ids)[0] (the first holder) would merge them into one card; keyed on the
        # row's own doc_id they stay two.
        return [
            SearchResult(
                id="r1", content="shared text", distance=0.1, collection="code__test",
                metadata={"chunk_text_hash": chash, "doc_id": "1.1.9", "chunk_count": 7,
                          "_owner_doc_ids": ["1.1.2", "1.1.9"], "_display_title": "owner-doc"},
            ),
            SearchResult(
                id="r2", content="shared text", distance=0.2, collection="code__test",
                metadata={"chunk_text_hash": chash, "doc_id": "1.1.2", "chunk_count": 3,
                          "_owner_doc_ids": ["1.1.2", "1.1.9"], "_display_title": "first-holder-doc"},
            ),
        ]

    refusing = _RefusingCatalog()
    with patch("nexus.search_engine.search_cross_corpus", fake), \
         patch("nexus.mcp.core._get_catalog", return_value=refusing), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = query(question="shared chunk owner", corpus="code__test")
    assert refusing.calls == [], "query() reached the catalog (an except Exception would swallow the refusal)"
    assert "Found 2 documents" in out, "one card per attributed owner, not one for the first holder"
    assert "owner-doc" in out and "first-holder-doc" in out
    assert "7 chunks" in out and "3 chunks" in out


class _RefusingCatalog:
    """nexus-6pfgb.12: ``query()`` reads the stamps ``search_cross_corpus``
    put on each hit; any catalog call of its own is the duplicated lookup
    RF-10 removed. Every call is RECORDED as well as refused: the refusal is
    an ``AssertionError``, which a reintroduced ``except Exception`` in
    ``query()`` would swallow, so each test asserts :attr:`calls` is empty
    afterwards (Phase 2 review, M2)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def docs_for_chashes(self, chashes):
        self.calls.append(("docs_for_chashes", chashes))
        raise AssertionError(f"query() must not reverse-look-up {chashes}")

    def get_manifests(self, doc_ids):
        self.calls.append(("get_manifests", doc_ids))
        raise AssertionError(f"query() must not fetch manifests for {doc_ids}")

    def get_manifest(self, doc_id):
        self.calls.append(("get_manifest", doc_id))
        raise AssertionError(f"query() must not fetch the manifest of {doc_id}")


def test_query_groups_a_row_that_names_no_owner_under_its_legacy_key_without_a_lookup():
    """nexus-tko2w, re-pinned for nexus-6pfgb.12: a row that names its owner
    is grouped under it with the stamped chunk count; a row the catalog could
    not resolve (no ``doc_id`` stamp) is grouped under its legacy key and
    shows no chunk count. Neither reaches the catalog from ``query()``: the
    reverse lookup for unresolved rows happens once per page in
    ``search_engine.attach_doc_ids``."""
    _mock_t3([{"name": "code__test", "count": 2}])
    named, unnamed = "ab" * 32, "cd" * 32

    def fake(*_a, **_kw):
        return [
            SearchResult(
                id="r1", content="named row", distance=0.1, collection="code__test",
                metadata={"chunk_text_hash": named, "doc_id": "1.1.9", "chunk_count": 7,
                          "_display_title": "named-doc"},
            ),
            SearchResult(
                id="r2", content="unnamed row", distance=0.2, collection="code__test",
                metadata={"chunk_text_hash": unnamed, "_display_title": "unnamed-doc"},
            ),
        ]

    refusing = _RefusingCatalog()
    with patch("nexus.search_engine.search_cross_corpus", fake), \
         patch("nexus.mcp.core._get_catalog", return_value=refusing), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = query(question="mixed owners", corpus="code__test")
    assert refusing.calls == [], "query() reached the catalog (an except Exception would swallow the refusal)"
    assert "named-doc" in out and "unnamed-doc" in out
    assert "7 chunks" in out
    assert "5 chunks" not in out


def test_query_keeps_one_card_per_owner_of_a_label_expanded_shared_chunk():
    """nexus-tko2w: under a label filter the engine returns a shared chunk
    once per owning document (same id and collection, a different ``doc_id``).
    The identical-chunk collapse kept only the first, so the second owner
    vanished; each owner now keeps its card, and an exact repeat still
    collapses. The chunk counts are the stamps on each owner's row."""
    _mock_t3([{"name": "code__test", "count": 1}])
    chash = "ef" * 32

    def row(doc_id: str, title: str, distance: float, count: int) -> SearchResult:
        return SearchResult(
            id=chash, content="shared text", distance=distance, collection="code__test",
            metadata={"chunk_text_hash": chash, "doc_id": doc_id, "chunk_count": count,
                      "_display_title": title},
        )

    def fake(*_a, **_kw):
        return [row("1.1.2", "first-owner", 0.1, 3), row("1.1.9", "second-owner", 0.1, 7),
                row("1.1.9", "second-owner", 0.1, 7)]

    refusing = _RefusingCatalog()
    with patch("nexus.search_engine.search_cross_corpus", fake), \
         patch("nexus.mcp.core._get_catalog", return_value=refusing), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = query(question="label expanded", corpus="code__test")
    assert refusing.calls == [], "query() reached the catalog (an except Exception would swallow the refusal)"
    assert "first-owner" in out and "second-owner" in out
    assert out.count("second-owner") == 1
    assert "3 chunks" in out and "7 chunks" in out


def test_query_card_shows_the_owners_manifest_count_not_a_stale_row_chunk_count():
    """Phase 2 review H1 (nexus-6pfgb.12): a legacy chunk row still carries the last
    writer's ``chunk_count`` (99). The attach step stamps the attributed owner's manifest
    count under ``OWNER_CHUNK_COUNT_KEY`` (7), and the card reads that first; the legacy key
    only serves a hit the catalog did not resolve (the second row)."""
    from nexus.context_annotations import OWNER_CHUNK_COUNT_KEY

    _mock_t3([{"name": "code__test", "count": 2}])
    resolved, unresolved = "ab" * 32, "cd" * 32

    def fake(*_a, **_kw):
        return [
            SearchResult(
                id="r1", content="resolved row", distance=0.1, collection="code__test",
                metadata={"chunk_text_hash": resolved, "doc_id": "1.1.9", "chunk_count": 99,
                          OWNER_CHUNK_COUNT_KEY: 7, "_display_title": "resolved-doc"},
            ),
            SearchResult(
                id="r2", content="unresolved row", distance=0.2, collection="code__test",
                metadata={"chunk_text_hash": unresolved, "chunk_count": 4, "_display_title": "unresolved-doc"},
            ),
        ]

    refusing = _RefusingCatalog()
    with patch("nexus.search_engine.search_cross_corpus", fake), \
         patch("nexus.mcp.core._get_catalog", return_value=refusing), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = query(question="stale row count", corpus="code__test")
    assert refusing.calls == []
    assert "7 chunks" in out
    assert "99 chunks" not in out
    assert "4 chunks" in out, "an unresolved hit falls back to the legacy row key"


# -- nexus-fv2u4: the label is the catalog title, never the chunk row's --------

#: A code chunk's row title is its LAST writer's ``rel_path:line_start-line_end``.
_STALE_ROW_TITLE = "other/doc.py:40-60"


def _shared_chunk_hits() -> list[SearchResult]:
    """One shared chunk attributed to ``owner/doc.py`` and one the catalog did not resolve."""
    return [
        SearchResult(
            id="resolved-id", content="shared text", distance=0.1, collection="code__test",
            metadata={"chunk_text_hash": "ab" * 32, "doc_id": "1.1.9", "title": _STALE_ROW_TITLE,
                      "_display_title": "owner/doc.py"},
        ),
        SearchResult(
            id="unresolved-id", content="orphan text", distance=0.2, collection="code__test",
            metadata={"chunk_text_hash": "cd" * 32, "title": _STALE_ROW_TITLE},
        ),
    ]


def test_search_labels_a_shared_chunk_with_the_owners_catalog_title_and_an_unresolved_hit_with_its_id():
    _mock_t3([{"name": "code__test", "count": 2}])
    with patch("nexus.search_engine.search_cross_corpus", lambda *_a, **_kw: _shared_chunk_hits()), \
         patch("nexus.mcp.core._get_t1", side_effect=RuntimeError("no T1 in this test")), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = search(query="shared chunk label", corpus="code__test")
    assert "owner/doc.py" in out
    assert "unresolved-id" in out, "an unresolved hit shows its id"
    assert _STALE_ROW_TITLE not in out and "other/doc.py" not in out


def test_query_card_is_titled_by_the_owners_catalog_title_and_an_unresolved_hit_by_its_id():
    _mock_t3([{"name": "code__test", "count": 2}])
    refusing = _RefusingCatalog()
    with patch("nexus.search_engine.search_cross_corpus", lambda *_a, **_kw: _shared_chunk_hits()), \
         patch("nexus.mcp.core._get_catalog", return_value=refusing), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = query(question="shared chunk card", corpus="code__test")
    assert refusing.calls == []
    assert "owner/doc.py" in out
    assert "unresolved-id" in out, "an unresolved hit's card shows its id"
    assert _STALE_ROW_TITLE not in out and "other/doc.py" not in out


def test_query_does_not_group_unresolved_chunks_under_a_shared_row_title():
    """Two unresolved chunks whose rows carry the same (last writer's) title are two documents,
    not one: the row title is no grouping key either."""
    _mock_t3([{"name": "code__test", "count": 2}])
    hits = [
        SearchResult(id=f"u{i}", content=f"text {i}", distance=0.1 * i, collection="code__test",
                     metadata={"title": _STALE_ROW_TITLE})
        for i in (1, 2)
    ]
    with patch("nexus.search_engine.search_cross_corpus", lambda *_a, **_kw: hits), \
         patch("nexus.mcp.core._get_catalog", return_value=_RefusingCatalog()), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = query(question="same row title", corpus="code__test")
    assert "Found 2 documents" in out


def test_query_card_of_a_resolved_document_with_no_title_or_path_shows_its_document_key():
    """nexus-fv2u4 fix round: the last-resort card title is the document key (its tumbler),
    not the chunk hash of the best hit."""
    _mock_t3([{"name": "code__test", "count": 1}])
    hit = SearchResult(id="chunkhash-not-a-title", content="body", distance=0.1,
                       collection="code__test", metadata={"doc_id": "1.9.77"})
    with patch("nexus.search_engine.search_cross_corpus", lambda *_a, **_kw: [hit]), \
         patch("nexus.mcp.core._get_catalog", return_value=_RefusingCatalog()), \
         patch("nexus.config.load_config", return_value=_HYBRID_DEFAULT_ON_CFG):
        out = query(question="untitled document", corpus="code__test")
    assert "1.9.77" in out
    assert "chunkhash-not-a-title" not in out
