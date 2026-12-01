# SPDX-License-Identifier: AGPL-3.0-or-later
"""E2E tests for the PDF indexing pipeline.

Real PDF extraction + chunking + local embedding + EphemeralClient.
No API keys required — uses DefaultEmbeddingFunction (ONNX MiniLM-L6-v2)
and chromadb.EphemeralClient.

AC-E1 through AC-E4 from RDR-011.
"""
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from tests._catalog_fixture_ops import (
    seed_row_when_profile_refuses,  # noqa: F401 — an autouse fixture: the pre-flight's registration meets the substrate's bge profile
)
from tests.conftest import fake_credentials
import pytest
from nexus.db.minilm_direct import MiniLMDirectEmbeddingFunction as DefaultEmbeddingFunction

from nexus.corpus import index_model_for_collection
from nexus.doc_indexer import index_pdf
from nexus.indexer import _index_pdf_file

#: the collection labels this file's writers register in the pipeline twin's registry (nexus-clfse.3)
_LABELS = ("docs__pdf-e2e-multipage__voyage-context-3__v1", "docs__pdf-e2e-staleness__voyage-context-3__v1", "docs__pdf-e2e-git__voyage-context-3__v1", "docs__pdf-e2e-simple__voyage-context-3__v1")

pytestmark = pytest.mark.t2_tenant

_local_ef = DefaultEmbeddingFunction()




@pytest.fixture(autouse=True)
def _fake_pipeline_engine(monkeypatch):
    """RDR-186 .16: the streaming path's default buffer is the engine-backed
    HttpPipelineDB; wire it to the in-memory fake (one engine per test, shared
    across same-test index_pdf calls so resume/staleness state persists)."""
    from tests.pipeline_fake_engine import make_fake_engine_db

    db, engine = make_fake_engine_db(collections=_LABELS)
    monkeypatch.setattr("nexus.pipeline_stages.HttpPipelineDB", lambda: db)
    return engine

# nexus-sghyo (2026-08-06): the ``_legacy_vector_backend`` autouse fixture
# that force-pinned this whole module to NX_STORAGE_BACKEND_VECTORS=local
# is RETIRED — every test below now passes ``embed_fn=_local_embed``
# explicitly (checked FIRST, before any mode/credential dispatch), so the
# client-side ONNX embed path this file exercises no longer depends on
# ambient mode at all. Client-side Voyage embedding (the OTHER thing that
# env var used to steer around) is retired outright (Hal determination
# 2026-07-28: "we do no embedding on the client") — unrelated to the
# local ONNX path this file tests, which is unaffected by that retirement.


@pytest.fixture(autouse=True)
def _stub_fence_complete(monkeypatch):
    """nexus-5xn3k.4 RUNFENCE C2: this file's T3 substrate (``local_t3`` — a
    raw ``chromadb.EphemeralClient``, per the module docstring's "Real PDF
    extraction + chunking + local embedding + EphemeralClient") is
    DELIBERATELY DECOUPLED from the engine's Postgres that
    ``complete_index_run`` verifies chunk presence against — these tests
    prove the PDF E2E pipeline (extraction, chunking, local embedding,
    fence-first staleness skip, nexus-3ajpd) minus
    fence/catalog integration. Once ``.4`` wired real begin/complete calls
    into ``_index_document``/``pipeline_index_pdf``, the engine's genuine
    verify-then-stamp correctly (but irrelevantly, for this file's scope)
    finds 0 chunks present and raises ``IndexRunVerifyRefused``. Stub the
    fence tail the same way as ``tests/test_pipeline_stages.py``'s
    ``_stub_fence_complete``. The GENUINE fence integration proof — chunks
    and manifest landing in the SAME substrate the engine verifies — is
    explicitly deferred to nexus-5xn3k.7 (the falsification-gate bead); do
    NOT rewire ``local_t3`` to the engine substrate here.
    """
    monkeypatch.setattr("nexus.doc_indexer._fence_begin", lambda *a, **k: None)
    monkeypatch.setattr("nexus.doc_indexer._fence_complete", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def _owner_writes(monkeypatch, local_t3):
    """RDR-223: the PDF paths write a document's chunks and owner rows to the REAL engine in one
    request, while this file's subject is extraction, chunking and local search over its in-memory
    T3. Recorders stand in for both writes and put the chunks into ``local_t3``; the writes
    themselves are pinned against the real engine in tests/integration/test_rdr223_pdf_journey.py."""
    from tests import _owner_write_double

    _owner_write_double.install(monkeypatch).forward_to(local_t3)
    _owner_write_double.install_streaming_writer(monkeypatch, forward_to=local_t3)


def _local_embed(chunks, model, api_key="", input_type="document", timeout=120.0, on_progress=None):
    """Local embed stub: wraps ONNX MiniLM-L6-v2 — no API keys needed.

    Returns (embeddings, model) — the ``embed_fn(texts, target_model) ->
    (embeddings, actual_model)`` shape ``index_pdf``/``_index_pdf_file``
    dispatch to when ``embed_fn`` is supplied (nexus-sghyo, 2026-08-06:
    this used to be the return contract of the now-deleted
    ``_embed_with_fallback``; ``api_key`` defaults to "" so this doubles
    directly as an ``embed_fn=`` value). Passing model through (not
    "test-local") keeps the stored embedding_model matching target_model,
    which is required for the staleness guard (AC-E3) to trigger
    correctly on re-index.

    RDR-155 P4b P3: this used ``[v.tolist() for v in _local_ef(chunks)]``
    because chroma's ONNX EF returned numpy float32 rows. The nexus EF
    (minilm_direct) already returns plain ``list[list[float]]``, so the
    conversion is not just unnecessary — it raised AttributeError on a list.
    Coerce defensively rather than assuming either shape, so the stub survives
    an EF that goes back to returning arrays.
    """
    return [list(v) for v in _local_ef(chunks)], model


# ── AC-E1 / AC-E2 / AC-E3 — index_pdf E2E ────────────────────────────────────

#: The page sources that are MinerU parses (pdf_extractor: rung 1 and the no-formula rung 2).
_MINERU_RUNGS: frozenset[str] = frozenset({"mineru", "mineru-no-formula"})


def _pages_outside_mineru(method: str, pages: dict[str, list[int]]) -> dict[str, list[int]] | None:
    """None when MinerU's weights parsed every page (rung 1, or rung 2 after a rung-1 timeout); else the
    pages that came from elsewhere ("pymupdf-text", "unextracted"), or {} when the method names no MinerU."""
    if method == "mineru":
        return None
    if method == "mineru+degraded" and pages:
        outside = {m: p for m, p in pages.items() if m not in _MINERU_RUNGS}
        return outside or None
    return {}


@pytest.mark.parametrize(("method", "pages", "by_mineru"), [
    ("mineru", {}, True),
    ("mineru+degraded", {"mineru-no-formula": [1]}, True),  # CI 43055109589: rung 1 timed out, rung 2 parsed
    ("mineru+degraded", {"mineru-no-formula": [1], "pymupdf-text": [2]}, False),
    ("mineru+degraded", {"unextracted": [1]}, False),
    ("mineru+degraded", {}, False),
    ("pymupdf", {}, False),
])
def test_a_page_counts_as_mineru_only_on_a_mineru_rung(method: str, pages: dict, by_mineru: bool) -> None:
    assert (_pages_outside_mineru(method, pages) is None) is by_mineru


class TestIndexPdfE2E:
    """AC-E1 / AC-E2 / AC-E3: index_pdf with real extraction + local embedding.

    AC-E1 keeps the default extractor, so this file keeps one end-to-end index through real MinerU
    (tests/test_pdf_subsystem.py's slow tests have more). AC-E2 (page attribution), AC-E3 (staleness)
    and AC-E4 (the git-repo wiring) are not about the extractor; they use pymupdf, which does not load
    MinerU's model (about 1 GB a parse on a CI shard, labrun-pex)."""

    # The one real MinerU index runs in the nightly slow leg, where MinerU's weights are primed (Sam 2026-11-19,
    # suite audit item 3: about 170 s a push on a CI shard). The slow leg's junit check requires it passed there.
    @pytest.mark.slow
    def test_e2e_simple_pdf_queryable(self, simple_pdf: Path, local_t3, cloud_mode) -> None:
        """AC-E1: simple.pdf indexed → query returns a pdf chunk with distance < 1.0.

        The one end-to-end index through real MinerU in this file (labrun-pex), so it asserts MinerU
        produced the text: a failed parse falls back to the PyMuPDF text layer and would pass every
        assertion below. The suite's fenced HOME has MinerU's weights only where CI primes them
        (``MINERU_TOOLS_CONFIG_JSON``); without them the test skips instead of passing on the fallback."""
        settled: list[dict] = []
        with patch("nexus.config.get_credential", side_effect=fake_credentials()):
            count = index_pdf(simple_pdf, "pdf-e2e-simple", t3=local_t3, embed_fn=_local_embed,
                              on_extraction=settled.append)
        method = settled[0]["extraction_method"] if settled else ""
        pages = settled[0].get("extraction_pages") or {} if settled else {}
        # Both of MinerU's rungs prove the weights parsed the PDF: rung 1 ("mineru") and rung 2
        # ("mineru-no-formula", the ladder's retry without the formula model when rung 1 times out, as it
        # did under shard load in CI 43055109589: rung 1 hit its 180 s limit, rung 2 extracted page 1).
        # Only a page outside MinerU ("pymupdf-text", "unextracted") is the fallback this test exists to catch.
        outside = _pages_outside_mineru(method, pages)
        if outside is not None:
            # The lab pool's self-hosted runners have the weights (this test parses with MinerU there), so a
            # fallback there is a failure, never a quiet skip of the suite's one real-MinerU index.
            expected = os.environ.get("MINERU_TOOLS_CONFIG_JSON") or os.environ.get("RUNNER_ENVIRONMENT") == "self-hosted"
            if expected:
                pytest.fail(f"MinerU's weights are expected here but pages came from outside MinerU "
                            f"({outside or method!r}): {settled}")
            pytest.skip(f"no MinerU weights in the fenced HOME (MINERU_TOOLS_CONFIG_JSON unset, not a pool "
                        f"runner); extracted by {method!r}")

        assert count > 0, "Expected at least one chunk indexed"
        results = local_t3.search("hello world test document", ["docs__pdf-e2e-simple__voyage-context-3__v1"], sensitivity="include")
        assert results, "Expected search results after indexing"
        assert results[0]["distance"] < 1.0, f"distance={results[0]['distance']} too large"
        # RDR-236 Phase 4 Step 1: the content type is the catalog document's, not a chunk row's.
        assert "content_type" not in results[0]

    def test_e2e_multipage_page_attribution(self, multipage_pdf: Path, local_t3, cloud_mode) -> None:
        """AC-E2: multipage.pdf → query for 'database transactions' returns page 2 chunk."""
        with patch("nexus.config.get_credential", side_effect=fake_credentials()):
            count = index_pdf(multipage_pdf, "pdf-e2e-multipage", t3=local_t3, embed_fn=_local_embed,
                              extractor="pymupdf")

        assert count > 3, (  # the top-3 'transaction' check below needs more than three chunks
            "Expected multiple chunks from multipage_pdf so page attribution is testable"
        )
        results = local_t3.search(
            "database transactions ACID consistency storage systems",
            ["docs__pdf-e2e-multipage__voyage-context-3__v1"],
            n_results=3, sensitivity="include",
        )
        assert results, "Expected search results for database transactions query"
        # RDR-236 Phase 4 Step 1: the page is the manifest row's, not a chunk row's, so the proof that the
        # right chunk comes back is its text (the page-2 text of the fixture) and the absent row label.
        assert all("page_number" not in r for r in results)
        assert any("transaction" in r["content"].lower() for r in results), (
            "Expected the page 2 (database transactions) chunk in the top-3 results"
        )

    def test_e2e_staleness_guard(self, simple_pdf: Path, local_t3, cloud_mode) -> None:
        """AC-E3: Re-indexing the same PDF returns 0 and document count is unchanged.

        RUNFENCE topology note (nexus-5xn3k.3): this harness writes chunks to
        a raw EphemeralClient T3 deliberately decoupled from the engine
        catalog's Postgres, so the catalog knows nothing of these chunks. The
        fence's real coverage lives in tests/test_5xn3k_staleness_three_way.py
        and the .7 integration gate; this test pins the skip itself, so the
        catalog side is told (nexus-3ajpd, the skip is decided from the
        catalog document): the fence reads 'complete' at the file's hash and
        the manifest probe reads the collection's first row (same pattern as
        test_doc_indexer's decoupled-T3 test).
        """
        from nexus.doc_indexer import _sha256

        file_hash = _sha256(simple_pdf)
        with patch("nexus.config.get_credential", side_effect=fake_credentials()), \
             patch("nexus.doc_indexer._index_fence_state", return_value=("complete", file_hash)), \
             patch(
                 "nexus.doc_indexer._own_chunk_metadata",
                 side_effect=lambda col, doc_id: next(
                     iter(col.get(limit=1, include=["metadatas"], sensitivity="include")["metadatas"]), None,
                 ),
             ):
            first = index_pdf(simple_pdf, "pdf-e2e-staleness", t3=local_t3, embed_fn=_local_embed,
                              extractor="pymupdf")
            second = index_pdf(simple_pdf, "pdf-e2e-staleness", t3=local_t3, embed_fn=_local_embed,
                               extractor="pymupdf")

        assert first > 0
        assert second == 0, "Second index of unchanged PDF must return 0"
        col = local_t3.get_or_create_collection("docs__pdf-e2e-staleness__voyage-context-3__v1")
        assert col.count() == first, "Document count must not change after staleness skip"


# ── AC-E4 — _index_pdf_file E2E with real git repo ───────────────────────────

@pytest.fixture(scope="module")
def pdf_git_repo_e2e(tmp_path_factory: pytest.TempPathFactory, simple_pdf: Path) -> Path:
    """Real git repo with simple.pdf committed — module-scoped, created once."""
    import shutil
    repo = tmp_path_factory.mktemp("pdf-e2e-git")
    dest = repo / "docs" / "simple.pdf"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(simple_pdf, dest)

    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@nexus"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Nexus Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "Add PDF fixture"], cwd=repo, check=True, capture_output=True)
    return repo


class TestIndexPdfFileE2E:
    """AC-E4: _index_pdf_file E2E with real git repo + local embedding."""

    def test_pdf_chunks_queryable_after_e2e_index(
        self, pdf_git_repo_e2e: Path, local_t3, cloud_mode,
    ) -> None:
        """AC-E4: indexed PDF chunks are queryable.

        RDR-101 Phase 5c (nexus-o6aa.13) dropped ``git_meta`` from the
        chunk schema; git provenance is now carried at the catalog
        Document level. The git_project_name assertion is removed —
        if needed, query the catalog Document by doc_id instead of
        the chunk metadata.
        """
        pdf = pdf_git_repo_e2e / "docs" / "simple.pdf"
        collection_name = "docs__pdf-e2e-git__voyage-context-3__v1"
        model = index_model_for_collection(collection_name)
        col = local_t3.get_or_create_collection(collection_name)
        now_iso = datetime.now(UTC).isoformat()

        # nexus-sghyo: nexus.indexer._index_pdf_file's embed_fn shape is
        # (texts) -> embeddings (single return) — DIFFERENT from
        # doc_indexer.index_pdf's (texts, model) -> (embeddings, model)
        # shape that _local_embed matches directly. Adapt.
        _index_pdf_file(
            file=pdf,
            repo=pdf_git_repo_e2e,
            collection_name=collection_name,
            target_model=model,
            col=col,
            db=local_t3,
            voyage_key="vk_test",
            now_iso=now_iso,
            score=0.5,
            embed_fn=lambda texts: _local_embed(texts, model)[0],
            extractor="pymupdf",  # the git-repo wiring is the subject, not the extractor (labrun-pex)
        )

        results = local_t3.search("hello world test document", [collection_name], sensitivity="include")
        assert results, "Expected search results after indexing"
        # RDR-236 Phase 4 Step 1: the agent and tags are the catalog document's, not a chunk row's.
        assert "source_agent" not in results[0] and "tags" not in results[0]
        # git_meta is dropped post-Phase-5c — chunk metadata carries
        # only schema-canonical fields now.
        assert "git_meta" not in results[0]
