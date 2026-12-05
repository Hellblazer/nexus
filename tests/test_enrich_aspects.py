# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""RDR-089 P2.2: ``nx enrich aspects <collection>`` CLI tests.

The subcommand iterates the catalog (one entry per source document)
and calls ``extract_aspects`` directly — bypassing the
``post_document_hook`` chain to avoid double-firing on documents
already extracted at ingest. AspectRecords are upserted to T2
``document_aspects``; an optional ``--validate-sample N%`` runs
``operator_verify`` on a random sample and writes disagreements to
``<nexus config dir>/aspect_validation_failures.jsonl`` (override via
``--validation-out``).

Phase 1 supports ``knowledge__*`` collections only; other prefixes
short-circuit at the ``select_config`` step.
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from nexus.aspect_extractor import AspectRecord
from nexus.commands import enrich as enrich_mod
from nexus.commands.enrich import _PER_PAPER_COST_USD, enrich
from nexus.db.t2 import T2Database
from tests._catalog_fixture_ops import ActiveCatalog, register_real_doc_id

pytestmark = pytest.mark.usefixtures("named_collection_rows")  # RDR-229 P2.9: prefix-named fixtures get a catalog row

# hygiene-001-1 (nexus-tk070.p6a follow-on): document_aspects.doc_id now
# carries a REAL FK to catalog_documents(tenant_id, tumbler) -- see the
# identical cache in tests/test_document_aspects_store.py for the full
# rationale. One real registration per test, memoized on the test's
# freshly-minted NX_SERVICE_TOKEN.
_doc_id_cache: dict[tuple[str, str], str] = {}


def _doc_id_for(source_path: str = "") -> str:
    """One real catalog document per (test, source_path). nexus-bocft: doc_id is the identity of an aspect
    row and the live upsert replaces a document's other rows, so rows that stand for different documents
    must carry different doc_ids; the same source_path always maps to the same document."""
    key = (os.environ.get("NX_SERVICE_TOKEN", ""), source_path)
    if key not in _doc_id_cache:
        _doc_id_cache[key] = register_real_doc_id(title=f"aspect fixture doc {source_path}")
    return _doc_id_cache[key]


# nexus-aqbrk: the dies-roster that used to cover 18 tests here was
# OVER-BROAD, and its reason was wrong. It read "rich SQLite Catalog stack
# ... dies at the RDR-155 P4b flip", but `nx enrich aspects` selects its work
# through make_catalog_reader() — it is service-AWARE. The failures were only
# that the env fixture seeded a local .catalog.db while the CLI iterated the
# service tenant. Seeding through ActiveCatalog recovered 10 of the 18
# outright; routing three raw document_aspects.conn COUNTs through
# list_by_collection recovered two more.
#
# What survives is TWO much narrower markers, because the residue is two
# different things and collapsing them is how the original got over-broad:
#
#   _service_mode_has_no_uninitialised_catalog — one test, a genuine
#   unsatisfiable assertion. "Catalog not initialized" is a LOCAL-only state;
#   in service mode make_catalog_reader always returns a handle.
#
#   _needs_diagnosis_nexus_t0nrd — RETIRED 2026-09-25 (nexus-3foc9 work
#   found it stale): its three surviving tests (persist routes through
#   t2_index_write, the re-extract outdated filter, single-row delete) pass
#   on the engine substrate, 3 of 3 runs, so the skip was hiding working
#   behaviour. nexus-t0nrd itself was closed as a duplicate of nexus-02avu.
#
# nexus-i711w Stage 1b (2026-07-28): the SQLite substrate is gone, so what
# remains is the t0nrd marker, now UNCONDITIONAL — a skipif whose predicate
# has one value is worse than saying "this does not run". Three of its five
# survive here because their bodies are portable and therefore still specify
# what a t0nrd fix must satisfy; the two that seeded through sqlite3 /
# document_aspects.conn were deleted and are recorded on the bead. The other
# two markers went with their tests: the local-only "Catalog not initialized"
# assertion is unsatisfiable on the only remaining substrate, and
# _rich_catalog_dies_at_flip had already been emptied by the aqbrk correction.


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@test.invalid")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@test.invalid")


@pytest.fixture(autouse=True)
def _llm_backend_is_the_cli(monkeypatch):
    """`nx enrich aspects` checks once that an LLM backend can run before it
    extracts (_require_llm_backend). These tests fake extraction at the
    extract_aspects boundary, so the box they run on (no `claude`, no key on CI)
    must not decide whether they run: the backend resolver answers "cli"."""
    monkeypatch.setattr(
        "nexus.operators.llm_backend.resolve_backend_name", lambda req: "cli",
    )
    monkeypatch.setattr("nexus.commands.enrich._claude_on_path", lambda: True)


def _make_record(
    *, source_path: str = "/p1.pdf",
    problem_formulation: str | None = "P",
    proposed_method: str | None = "M",
    model_version: str = "claude-haiku-4-5-20251001",
    doc_id: str | None = None,
    confidence: float | None = 0.9,
) -> AspectRecord:
    from nexus.aspect_readers import uri_for
    collection = "knowledge__delos"
    return AspectRecord(
        collection=collection,
        source_path=source_path,
        problem_formulation=problem_formulation,
        proposed_method=proposed_method,
        experimental_datasets=["d1"],
        experimental_baselines=["b1"],
        experimental_results="R",
        extras={"venue": "V"},
        confidence=confidence,
        extracted_at=datetime.now(UTC).isoformat(),
        model_version=model_version,
        extractor_name="scholarly-paper-v1",
        # Mirror the going-forward writer contract: extract_aspects'
        # _build_record / _empty_record populate source_uri via uri_for.
        source_uri=uri_for(collection, source_path),
        doc_id=doc_id if doc_id is not None else _doc_id_for(source_path),
    )


def _register_entries(cat: Catalog, source_paths: list[str]) -> dict[str, str]:
    """Register one paper-style entry per source_path under the
    knowledge__delos physical collection. Returns {source_path: tumbler}."""
    owner = cat.register_owner("knowledge", "curator")
    tumblers: dict[str, str] = {}
    for sp in source_paths:
        tumblers[sp] = str(cat.register(
            owner, Path(sp).stem,
            content_type="paper",
            physical_collection="knowledge__delos",
            file_path=sp,
        ))
    return tumblers


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Create an isolated environment: real tmp catalog + tmp T2 DB.
    Patches catalog_path() and default_db_path() so the CLI reads/writes
    only inside tmp_path. Returns (catalog_dir, db_path, cat)."""
    # nexus-i711w terminal deletion: the local Catalog.init seeding is gone —
    # ActiveCatalog routes to the live service catalog, no init step needed.
    catalog_dir = tmp_path / "catalog"

    db_path = tmp_path / "enrich_aspects.db"

    # nexus.config.catalog_path is the seam used by the CLI's
    # _select_entries function; patch it directly.
    import nexus.config
    monkeypatch.setattr(nexus.config, "catalog_path", lambda: catalog_dir)
    monkeypatch.setenv("NEXUS_CATALOG_PATH", str(catalog_dir))

    # nexus-aqbrk: seed through the LIVE catalog rather than the local
    # Catalog object. `nx enrich aspects` selects its work by iterating
    # make_catalog_reader(), so seeding a local .catalog.db under the engine
    # substrate left the CLI iterating an empty service tenant ("No documents
    # to process") — which is what the dies-roster on this file recorded as a
    # flip casualty. It is not one: the verb is service-aware, so the same
    # test body can and should exercise it against whichever catalog is real.
    cat = ActiveCatalog()

    # default_db_path is imported lazily inside the CLI; patch the
    # canonical location.
    monkeypatch.setattr("nexus.config.default_db_path", lambda: db_path)

    # RDR-128 P3: the `enrich aspects delete` command now routes through
    # mcp_infra.t2_index_write, whose direct-fallback opens
    # T2Database(mcp_infra.default_db_path()). Force that fallback (no
    # at the test db_path so the write lands here.
    monkeypatch.setattr("nexus.mcp_infra.default_db_path", lambda: db_path)

    # (No daemon stub needed: `t2_index_write` stopped routing through the T2
    # daemon in nexus-i711w Stage 2 sub-stage B, so the SQLite write already
    # lands directly on db_path.)

    return catalog_dir, db_path, cat


# ── Routing / unsupported collection ────────────────────────────────────────


class TestRouting:
    def test_unsupported_collection_aborts_cleanly(self, env) -> None:
        runner = CliRunner()
        result = runner.invoke(enrich, ["aspects", "code__nexus"])
        assert result.exit_code == 0
        assert "No extractor config" in result.output
        assert "knowledge__" in result.output

    @pytest.mark.t2_tenant
    def test_unsupported_docs_collection_names_the_opt_in(self, env) -> None:
        """nexus-ft04v.23 kept a docs__-specific note on this refusal; since
        nexus-kk4ut it names the opt-in instead of the old z70w explanation,
        and still fires only for a docs__ collection (code__nexus above gets
        the generic message)."""
        runner = CliRunner()
        result = runner.invoke(enrich, ["aspects", "docs__manual"])
        assert result.exit_code == 0
        assert "No extractor config" in result.output
        assert "aspects.docs_collections" in result.output
        assert "docs__manual" in result.output


# ── --dry-run ───────────────────────────────────────────────────────────────


@pytest.mark.t2_tenant
class TestDryRun:
    def test_dry_run_reports_count_and_cost_no_subprocess(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """--dry-run prints document count + cost estimate and NEVER
        calls subprocess.run (the bead's load-bearing constraint).
        The prediction loop's T3 fetch is force-failed so the test
        exercises only the count/cost output path.
        """
        _, _, cat = env
        _register_entries(cat, [f"/papers/p{i}.pdf" for i in range(5)])

        # Block prediction loop's T3 fetch — keeps the test deterministic
        # in environments without chroma access.
        def _no_t3():
            raise RuntimeError("test: no t3")
        monkeypatch.setattr("nexus.mcp_infra.get_t3", _no_t3)

        with patch("subprocess.run", side_effect=AssertionError("must not call subprocess")):
            runner = CliRunner()
            result = runner.invoke(
                enrich, ["aspects", "knowledge__delos", "--dry-run"],
            )

        assert result.exit_code == 0, result.output
        assert "5 document(s)" in result.output
        assert "knowledge__delos" in result.output
        assert f"${5 * _PER_PAPER_COST_USD:.2f}" in result.output
        assert "--dry-run: skipping extraction" in result.output
        # Prediction step gracefully skipped when T3 is unavailable.
        assert "read-side prediction skipped" in result.output

    def test_dry_run_all_readable_proceeds(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When the read-side check finds every entry readable, the
        dry-run reports 'All entries readable' without listing
        individual entries or recomputing cost.
        """
        from nexus.aspect_readers import ReadOk

        _, _, cat = env
        _register_entries(cat, [f"/papers/p{i}.pdf" for i in range(3)])

        class _FakeT3:
            pass
        monkeypatch.setattr("nexus.mcp_infra.get_t3", lambda: _FakeT3())
        monkeypatch.setattr(
            "nexus.aspect_readers.read_source",
            lambda uri, t3=None, **_kw: ReadOk(text="ok", metadata={}),
        )

        with patch("subprocess.run", side_effect=AssertionError("must not call subprocess")):
            runner = CliRunner()
            result = runner.invoke(
                enrich, ["aspects", "knowledge__delos", "--dry-run"],
            )

        assert result.exit_code == 0, result.output
        assert "All entries readable" in result.output
        # Skip listing should not appear when nothing is skipped.
        assert "Planned skips" not in result.output
        assert "by_reason" not in result.output

    def test_dry_run_predicts_skips_via_read_source(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """--dry-run runs the read-side check per entry (no Claude
        subprocess) to enumerate ExtractFail entries that would be
        skipped, with by_reason summary. Closes the planning gap that
        let operators run a $5 extraction only to discover most entries
        would skip.
        """
        from nexus.aspect_readers import ReadFail, ReadOk

        _, _, cat = env
        _register_entries(cat, [
            "/papers/good1.pdf",
            "/papers/good2.pdf",
            "/papers/ghost1.pdf",
            "/papers/ghost2.pdf",
            "/papers/ghost3.pdf",
        ])

        # Force prediction path to succeed — return ReadOk for paths
        # containing 'good', ReadFail otherwise.
        class _FakeT3:
            pass
        monkeypatch.setattr("nexus.mcp_infra.get_t3", lambda: _FakeT3())

        def fake_read(uri, t3=None, **_kw):
            if "good" in uri:
                return ReadOk(text="content", metadata={})
            if "ghost1" in uri:
                return ReadFail(reason="empty", detail="no chunks")
            return ReadFail(reason="unreachable", detail="get_collection failed")

        monkeypatch.setattr("nexus.aspect_readers.read_source", fake_read)

        with patch("subprocess.run", side_effect=AssertionError("must not call subprocess")):
            runner = CliRunner()
            result = runner.invoke(
                enrich, ["aspects", "knowledge__delos", "--dry-run"],
            )

        assert result.exit_code == 0, result.output
        # Three entries would skip (1 empty, 2 unreachable).
        assert "Planned skips: 3 of 5" in result.output
        assert "empty=1" in result.output
        assert "unreachable=2" in result.output
        # Predicted cost reflects the 2 readable entries.
        assert f"${2 * _PER_PAPER_COST_USD:.2f}" in result.output


# ── nexus-ow9f: cost estimate distinguishes deterministic extractor ─────────


@pytest.mark.t2_tenant
class TestDeterministicCostEstimate:
    """The ``rdr-frontmatter-v1`` extractor is a pure-Python parser
    (``parser_fn`` set, ``prompt_template`` empty). Reporting an LLM-dispatch
    cost estimate for it is misleading — the user runs the command
    expecting LLM cost and instead gets ~free deterministic parsing.
    Deterministic extractors must report ``$0.00`` / "no API cost".
    """

    def _register_rdr_entries(self, cat: Catalog, source_paths: list[str]) -> None:
        owner = cat.register_owner("rdr", "rdr-curator")
        for sp in source_paths:
            cat.register(
                owner, Path(sp).stem,
                content_type="rdr",
                physical_collection="rdr__nexus-foo",
                file_path=sp,
            )

    def test_dry_run_rdr_collection_reports_no_api_cost(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _, _, cat = env
        self._register_rdr_entries(
            cat, [f"/repo/docs/rdr/RDR-{i:03d}.md" for i in range(5)],
        )

        def _no_t3():
            raise RuntimeError("test: no t3")
        monkeypatch.setattr("nexus.mcp_infra.get_t3", _no_t3)

        runner = CliRunner()
        result = runner.invoke(
            enrich, ["aspects", "rdr__nexus-foo", "--dry-run"],
        )
        assert result.exit_code == 0, result.output
        assert "5 document(s)" in result.output
        # Reports the no-API-cost branch, not the measured-estimate branch.
        assert "deterministic parser" in result.output
        assert "$0" in result.output
        assert "typical for paper-sized" not in result.output

    def test_dry_run_knowledge_collection_still_reports_measured_cost(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Regression guard: the new branch must not swallow the cost
        estimate for LLM-backed extractors. ``knowledge__*`` keeps the
        measured-estimate output."""
        _, _, cat = env
        _register_entries(cat, [f"/papers/p{i}.pdf" for i in range(3)])

        def _no_t3():
            raise RuntimeError("test: no t3")
        monkeypatch.setattr("nexus.mcp_infra.get_t3", _no_t3)

        runner = CliRunner()
        result = runner.invoke(
            enrich, ["aspects", "knowledge__delos", "--dry-run"],
        )
        assert result.exit_code == 0, result.output
        assert "model claude-haiku-5-5;" in result.output
        assert f"${3 * _PER_PAPER_COST_USD:.2f}" in result.output


# ── nexus-kk4ut: the pre-run banner must not claim a single extractor for a
# shape-routed collection ────────────────────────────────────────────────────


@pytest.mark.t2_tenant
class TestExtractorBanner:
    """The pre-run "N document(s) in 'x' (extractor=..., ...)" line named
    only ``select_config``'s BASE extractor for ``knowledge__*``, which is a
    lie the instant one document in the batch is general prose
    (nexus-kmbys). Literal-text pin for the fixed wording."""

    def _register_rdr_entries(self, cat: Catalog, source_paths: list[str]) -> None:
        owner = cat.register_owner("rdr", "rdr-curator")
        for sp in source_paths:
            cat.register(
                owner, Path(sp).stem,
                content_type="rdr",
                physical_collection="rdr__nexus-foo",
                file_path=sp,
            )

    def test_knowledge_collection_says_routed_per_document(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _, _, cat = env
        _register_entries(cat, ["/papers/p1.pdf"])

        def _no_t3():
            raise RuntimeError("test: no t3")
        monkeypatch.setattr("nexus.mcp_infra.get_t3", _no_t3)

        runner = CliRunner()
        result = runner.invoke(
            enrich, ["aspects", "knowledge__delos", "--dry-run"],
        )
        assert result.exit_code == 0, result.output
        assert (
            "extractor=routed per document (scholarly-paper-v1 or general-prose-v1)"
            in result.output
        )
        # The base config's name never appears bare (unqualified) as the
        # banner's extractor= value -- it only ever appears inside the
        # "routed per document (...)" phrase.
        assert "extractor=scholarly-paper-v1," not in result.output

    def test_rdr_collection_names_the_single_extractor(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """rdr__* is never shape-routed, so the banner keeps naming one
        extractor plainly -- this pins that the fix did not regress the
        non-shape-routed prefix."""
        _, _, cat = env
        self._register_rdr_entries(cat, ["/repo/docs/rdr/RDR-001.md"])

        def _no_t3():
            raise RuntimeError("test: no t3")
        monkeypatch.setattr("nexus.mcp_infra.get_t3", _no_t3)

        runner = CliRunner()
        result = runner.invoke(
            enrich, ["aspects", "rdr__nexus-foo", "--dry-run"],
        )
        assert result.exit_code == 0, result.output
        assert "extractor=rdr-frontmatter-v1," in result.output
        assert "routed per document" not in result.output


# ── nexus-ow9f: source_uri visibility in dry-run skips ──────────────────────


class TestDryRunSurfacesSourceUri:
    """When dry-run flags an entry as a skip, the per-entry line should
    surface the entry's ``source_uri`` (when distinct from the
    ``file_path``-derived URI). This makes cross-collection
    contamination obvious — the operator sees a ``file:///Users/.../X/``
    URI under a ``rdr__Y`` collection at a glance.

    Recovered from ART-lhk1: 140 of 245 catalog rows in
    ``rdr__ART-8c2e74c0`` had ``source_uri = file:///.../nexus/...``,
    a distinct file root from the collection's owner. Without that
    URI in the skip line, the bare ``empty`` reason masked the actual
    diagnosis (cross-project catalog corruption).
    """

    @pytest.mark.t2_tenant
    def test_dry_run_skip_lines_include_source_uri(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from nexus.aspect_readers import ReadFail

        _, _, cat = env
        owner = cat.register_owner("rdr", "rdr-curator")
        # Register an entry with a source_uri pointing at a *different*
        # repo than the collection owner — exactly the ART-lhk1 shape.
        cat.register(
            owner, "RDR-MISROUTED",
            content_type="rdr",
            physical_collection="rdr__myproject",
            file_path="docs/rdr/RDR-MISROUTED.md",
            source_uri="file:///Users/test/elsewhere/docs/rdr/RDR-MISROUTED.md",
        )

        class _FakeT3:
            pass
        monkeypatch.setattr("nexus.mcp_infra.get_t3", lambda: _FakeT3())
        monkeypatch.setattr(
            "nexus.aspect_readers.read_source",
            lambda uri, t3=None, **_kw: ReadFail(
                reason="empty", detail="no chunks",
            ),
        )

        runner = CliRunner()
        result = runner.invoke(
            enrich, ["aspects", "rdr__myproject", "--dry-run"],
        )
        assert result.exit_code == 0, result.output
        assert "RDR-MISROUTED.md" in result.output
        # The skip line names the source_uri so contamination is obvious.
        assert "/Users/test/elsewhere/" in result.output


# ── nexus-v9az: relative-vs-absolute path mismatch ─────────────────────────


@pytest.mark.t2_tenant
class TestSourceUriResolutionForChromaLookup:
    """nexus-v9az: when an entry's ``file_path`` is relative (the
    nexus-3e4s anchor guard rewrites them at register time) but T3
    chunks were ingested with absolute ``source_path`` metadata, the
    chroma reader must build its lookup URI from the absolute path,
    not the relative file_path.

    Without the fix, every entry from a docs__<repo> collection that
    went through ``--from-t3`` recovery skips with reason='empty'
    (zero chunks match `where={source_path: <relative>}`). The
    register-time ``source_uri`` already holds the correct absolute
    URI; the fix uses that as the lookup key when present.

    Live repro 2026-04-30: ``nx enrich aspects docs__ART-8c2e74c0
    --dry-run`` reported 365/365 empty skips against a freshly-
    recovered catalog. After the fix, those entries reach the chroma
    reader with the absolute path that matches the chunks' source_path
    field.
    """

    def test_dry_run_uses_source_uri_abspath_when_available(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from nexus.aspect_readers import ReadOk

        _, _, cat = env
        # Register an owner with a repo_root, then an entry whose
        # file_path is relative (anchored). The source_uri at register
        # time is the absolute file:// URI.
        owner = cat.register_owner(
            "myrepo", "repo", repo_hash="abcd1234",
            repo_root="/Users/test/myrepo",
        )
        cat.register(
            owner=owner, title="paper.pdf",
            content_type="prose",
            physical_collection="docs__myrepo-abcd1234",
            file_path="docs/paper.pdf",
        )

        # Capture the URIs the reader is asked to read.
        seen_uris: list[str] = []

        def fake_read(uri, t3=None, **_kw):
            seen_uris.append(uri)
            return ReadOk(text="content", metadata={})

        class _FakeT3:
            pass
        monkeypatch.setattr("nexus.mcp_infra.get_t3", lambda: _FakeT3())
        monkeypatch.setattr("nexus.aspect_readers.read_source", fake_read)

        # docs__ collections route through scholarly-paper-v1; that
        # config is registered in aspect_extractor's _REGISTRY for
        # ``docs__`` prefix at runtime — patch select_config to return
        # a stub if needed. nexus-z70w removed docs__ from the
        # production _REGISTRY, so this test must seed a stub
        # explicitly to exercise the LLM path.
        from nexus.aspect_extractor import ExtractorConfig, _REGISTRY
        if "docs" not in _REGISTRY:
            monkeypatch.setitem(_REGISTRY, "docs", ExtractorConfig(
                extractor_name="test-stub",
                model_version="test",
                prompt_template="",
                required_fields=(
                    "problem_formulation", "proposed_method",
                    "experimental_datasets", "experimental_baselines",
                    "experimental_results",
                ),
                parser_fn=None,
            ))

        runner = CliRunner()
        result = runner.invoke(
            enrich, ["aspects", "docs__myrepo-abcd1234", "--dry-run"],
        )
        assert result.exit_code == 0, result.output
        # The constructed URI must reference the ABSOLUTE path so the
        # chroma reader's ``where={source_path: <abs>}`` lookup matches
        # what the indexer actually wrote.
        assert any("/Users/test/myrepo/docs/paper.pdf" in u for u in seen_uris), (
            f"expected chroma URI with absolute source_path; got {seen_uris!r}"
        )
        # And explicitly NOT the bare relative path that doesn't match
        # absolute-path chunk metadata.
        assert not any(u.endswith("/docs/paper.pdf") and "/Users/" not in u for u in seen_uris), (
            f"reader should not be queried with bare relative path; got {seen_uris!r}"
        )

    def test_dry_run_falls_back_to_file_path_when_source_uri_empty(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Curator-owned entries (no repo_root) and pre-fix legacy
        rows have empty source_uri. The lookup must fall back to
        file_path so existing flows aren't regressed."""
        from nexus.aspect_readers import ReadOk

        _, _, cat = env
        # Curator owners legitimately span sources; no repo_root.
        owner = cat.register_owner("papers", "curator")
        # Register with absolute file_path (the legacy paper path).
        cat.register(
            owner=owner, title="legacy.pdf",
            content_type="paper",
            physical_collection="knowledge__delos",
            file_path="/abs/path/to/legacy.pdf",
        )

        seen_uris: list[str] = []

        def fake_read(uri, t3=None, **_kw):
            seen_uris.append(uri)
            return ReadOk(text="content", metadata={})

        class _FakeT3:
            pass
        monkeypatch.setattr("nexus.mcp_infra.get_t3", lambda: _FakeT3())
        monkeypatch.setattr("nexus.aspect_readers.read_source", fake_read)

        runner = CliRunner()
        result = runner.invoke(
            enrich, ["aspects", "knowledge__delos", "--dry-run"],
        )
        assert result.exit_code == 0, result.output
        # source_uri ends up as file:///abs/path/... at register time
        # (curator owners get the abspath fallback in
        # _normalize_source_uri); the lookup uses that.
        assert any("/abs/path/to/legacy.pdf" in u for u in seen_uris), (
            f"reader should be queried with the absolute path; got {seen_uris!r}"
        )


# ── default extraction path (no validate, no re-extract) ────────────────────


@pytest.mark.t2_tenant
class TestDefaultExtraction:
    def test_extracts_and_upserts_each_entry(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Without flags: iterate catalog, call extract_aspects per
        entry, upsert document_aspects."""
        _, db_path, cat = env
        _register_entries(cat, ["/papers/p1.pdf", "/papers/p2.pdf"])

        extracted_calls: list[str] = []

        def fake_extract(content, source_path, collection, **_kw):
            extracted_calls.append(source_path)
            # The real extractor builds a record with NO doc_id; the verb stamps the
            # catalog entry's tumbler. A shared fixture doc_id would make the two entries
            # one document, and one row per doc_id (nexus-bocft) would leave one.
            return _make_record(source_path=source_path, doc_id="")

        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects", fake_extract,
        )

        runner = CliRunner()
        result = runner.invoke(
            enrich,
            ["aspects", "knowledge__delos", "--validate-sample", "0"],
        )
        assert result.exit_code == 0, result.output
        assert "2 extracted" in result.output
        assert sorted(extracted_calls) == ["/papers/p1.pdf", "/papers/p2.pdf"]

        from nexus.db.t2 import T2Database
        with T2Database(db_path) as db:
            count = len(db.document_aspects.list_by_collection("knowledge__delos"))
        assert count == 2

        # ── nexus-bocft, folded into this tenant test (a new test would mint a tenant of its own):
        # doc_id is the identity of an aspect row, source_path only its upsert key. Three notes with
        # NO file_path, the shape of an MCP store_put document.
        self._doc_id_is_the_identity(db_path, cat)

    @staticmethod
    def _doc_id_is_the_identity(db_path, cat) -> None:
        from nexus.commands.enrich import _select_entries, aspects_list_cmd  # noqa: PLC0415 — deferred: heavy import, kept out of collection
        from nexus.db.t2 import T2Database  # noqa: PLC0415 — deferred: heavy import, kept out of collection
        from nexus.db.t2.http_document_aspects_store import _record_to_body  # noqa: PLC0415 — deferred: heavy import, kept out of collection

        owner = cat.register_owner("knowledge", "curator")

        def note(title: str) -> str:
            return str(cat.register(owner, title, content_type="paper", physical_collection="knowledge__delos"))

        covered = note("bocft covered note")   # a row under its CHUNK HASH, which is neither file_path nor title
        gap = note("bocft gap note")           # no row at all: the control
        dup = note("bocft duplicated note")    # two rows, as writers left them before the one-row rule
        # nexus-8ps97: the engine's unique index (aspects-006-2) refuses a second row for a document, and every writer (the live
        # upsert and both import verbs) replaces a document's other row. A store that holds duplicates is one from before the
        # index, so the index is dropped here, the second row is copied in by SQL, and the index goes back after step 4 has
        # cleaned the duplicates.
        from tests.upgrade._substrate_sql import lit, psql  # noqa: PLC0415 — deferred: boots the substrate lazily
        had_index = psql("SELECT to_regclass('nexus.idx_doc_aspects_id_doc_id_uq') IS NOT NULL").strip() == "t"
        psql("DROP INDEX IF EXISTS nexus.idx_doc_aspects_id_doc_id_uq")
        try:
            with T2Database(db_path) as db:
                assert db.document_aspects.upsert(_make_record(source_path="c" * 64, doc_id=covered)) is True
                db.document_aspects.import_aspect(_record_to_body(
                    dataclasses.replace(_make_record(source_path="d" * 64, doc_id=dup), extracted_at="2026-11-28T10:00:00+00:00")))
            psql(
                "INSERT INTO nexus.document_aspects (tenant_id, collection, collection_id, source_path, extracted_at, "
                "model_version, extractor_name, source_uri, doc_id) "
                f"SELECT tenant_id, collection, collection_id, {lit('bocft duplicated note')}, '2026-11-28T11:00:00+00:00', "
                "model_version, extractor_name, source_uri, doc_id "
                f"FROM nexus.document_aspects WHERE doc_id = {lit(dup)} AND source_path = {lit('d' * 64)}"
            )

            # 1. gap-fill and --missing match on doc_id: the covered note is not paid for again.
            selected = {str(e.tumbler) for e in _select_entries(
                collection="knowledge__delos", re_extract=False, extractor_version="1")}
            assert gap in selected, "step 1: the control note has no row and must be selected"
            assert covered not in selected and dup not in selected, "step 1: a row under another source_path covers the note"
            listed = CliRunner().invoke(aspects_list_cmd, ["--collection", "knowledge__delos", "--missing", "--json"])
            assert listed.exit_code == 0, listed.output
            missing = json.loads(listed.stdout)
            assert {g["tumbler"] for g in missing["gaps"]} == selected, "step 1: the two verbs agree on what is missing"
            assert "c" * 64 not in missing["orphaned_aspect_rows"], "step 1: the hash-keyed row has a live entry; not an orphan"

            # 2. aspects-show finds a title-only, hash-keyed note (it used to refuse an entry with no file_path).
            shown = CliRunner().invoke(enrich, ["aspects-show", covered, "--json"])
            assert shown.exit_code == 0, shown.output
            assert json.loads(shown.stdout)["source_path"] == "c" * 64, "step 2: aspects-show reads by doc_id"

            # 3. aspects-duplicates: refuses an unknown collection, says what it examined, reports then cleans.
            bogus = CliRunner().invoke(enrich, ["aspects-duplicates", "--collection", "knowledge__no-such-collection"])
            assert bogus.exit_code != 0 and "No catalog rows in" in bogus.output, "step 3: an unknown collection is refused"
            report = CliRunner().invoke(enrich, ["aspects-duplicates", "--json"])
            assert report.exit_code == 0, report.output
            out = json.loads(report.stdout)
            assert out["examined"]["rows"] >= 5, "step 3: the report counts what it looked at (p1, p2, covered and two of dup)"
            groups = {g["doc_id"]: g for g in out["duplicates"] if g["collection"] == "knowledge__delos"}
            assert set(groups) == {dup}, "step 3: exactly the duplicated note"
            assert groups[dup]["keep"]["source_path"] == "bocft duplicated note", "step 3: the newer row is kept"
            assert [d["source_path"] for d in groups[dup]["drop"]] == ["d" * 64]
            with T2Database(db_path) as db:
                assert len([r for r in db.document_aspects.list_by_collection("knowledge__delos") if r.doc_id == dup]) == 2
            applied = CliRunner().invoke(enrich, ["aspects-duplicates", "--collection", "knowledge__delos", "--apply"])
            assert applied.exit_code == 0, applied.output
            assert "d" * 64 in applied.output, "step 3: names what it deleted"
            with T2Database(db_path) as db:
                left = [r.source_path for r in db.document_aspects.list_by_collection("knowledge__delos") if r.doc_id == dup]
            assert left == ["bocft duplicated note"], "step 3: one row per document"
            again = json.loads(CliRunner().invoke(enrich, ["aspects-duplicates", "--collection", "knowledge__delos", "--json"]).stdout)
            assert again["duplicates"] == [], "step 3: clean"

            # 4. a collection whose documents are ALL trashed holds rows the unique index still counts: the verb scans the registry, not
            # only the collections a live document names (nexus-8ps97).
            ghost_collection = "knowledge__trashed-only"
            ghost = str(cat.register(owner, "bocft trashed-only note", content_type="paper", physical_collection=ghost_collection))
            with T2Database(db_path) as db:
                db.document_aspects.import_aspect(_record_to_body(dataclasses.replace(
                    _make_record(source_path="t" * 64, doc_id=ghost), collection=ghost_collection,
                    extracted_at="2026-11-28T10:00:00+00:00")))
            psql(
                "INSERT INTO nexus.document_aspects (tenant_id, collection, collection_id, source_path, extracted_at, "
                "model_version, extractor_name, source_uri, doc_id) "
                f"SELECT tenant_id, collection, collection_id, {lit('bocft trashed note')}, '2026-11-28T11:00:00+00:00', "
                "model_version, extractor_name, source_uri, doc_id "
                f"FROM nexus.document_aspects WHERE doc_id = {lit(ghost)} AND source_path = {lit('t' * 64)}"
            )
            assert cat.delete_document(ghost), "step 4: the document is trashed"
            assert ghost_collection not in cat.distinct_doc_collections(), "step 4 non-vacuity: no live document names the collection"
            seen = json.loads(CliRunner().invoke(enrich, ["aspects-duplicates", "--json"]).stdout)
            found = {g["doc_id"]: g for g in seen["duplicates"]}
            assert ghost in found and found[ghost]["collection"] == ghost_collection, "step 4: the trashed-only collection is scanned"
            applied = CliRunner().invoke(enrich, ["aspects-duplicates", "--collection", ghost_collection, "--apply"])
            assert applied.exit_code == 0 and "t" * 64 in applied.output, applied.output
            with T2Database(db_path) as db:
                left = [r.source_path for r in db.document_aspects.list_by_collection(ghost_collection) if r.doc_id == ghost]
            assert left == ["bocft trashed note"], "step 4: one row per document"

        finally:
            if had_index:   # put back only an index the store had, and never fail the cleanup of a test that already failed
                with contextlib.suppress(AssertionError):
                    psql("CREATE UNIQUE INDEX IF NOT EXISTS idx_doc_aspects_id_doc_id_uq "
                         "ON nexus.document_aspects (tenant_id, collection_id, doc_id)")

    def test_done_summary_reports_by_extractor_when_shape_routed(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """nexus-kk4ut: the post-run "Done:" summary must report what was
        ACTUALLY written, not the pre-run estimate's base config name --
        the only honest source for a shape-routed batch is the routed
        records themselves."""
        import dataclasses

        _, _, cat = env
        _register_entries(cat, ["/papers/paper1.pdf", "/papers/prose1.pdf"])

        def fake_extract(content, source_path, collection, **_kw):
            name = "general-prose-v1" if "prose" in source_path else "scholarly-paper-v1"
            return dataclasses.replace(
                _make_record(source_path=source_path), extractor_name=name,
            )

        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects", fake_extract,
        )

        runner = CliRunner()
        result = runner.invoke(
            enrich,
            ["aspects", "knowledge__delos", "--validate-sample", "0"],
        )
        assert result.exit_code == 0, result.output
        assert "2 extracted" in result.output
        assert "by_extractor: general-prose-v1=1, scholarly-paper-v1=1" in result.output

    def test_done_summary_omits_by_extractor_when_only_one_name_used(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A batch that never actually mixed extractors carries no
        by_extractor breakdown -- nothing to disambiguate."""
        _, _, cat = env
        _register_entries(cat, ["/papers/p1.pdf", "/papers/p2.pdf"])

        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects",
            lambda content, source_path, collection, **_kw: _make_record(
                source_path=source_path,
            ),
        )

        runner = CliRunner()
        result = runner.invoke(
            enrich,
            ["aspects", "knowledge__delos", "--validate-sample", "0"],
        )
        assert result.exit_code == 0, result.output
        assert "2 extracted" in result.output
        assert "by_extractor" not in result.output

    def test_aspect_persist_routes_through_t2_index_write(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """RDR-137 followup (nexus-hb99x): the per-paper aspect persist
        must route through t2_index_write (daemon-serialized writer)
        rather than a direct db.document_aspects.upsert that competes
        for the WAL writer lock and crashes on 'database is locked'.

        Spy on t2_index_write: it must be called once per extracted
        record, and the records must still persist (the test has no
        daemon, so t2_index_write's direct-fallback does the write)."""
        _, db_path, cat = env
        _register_entries(cat, ["/papers/p1.pdf", "/papers/p2.pdf"])

        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects",
            # No doc_id, as the real extractor builds it: the verb stamps each entry's tumbler.
            lambda content, source_path, collection, **_kw: _make_record(
                source_path=source_path, doc_id="",
            ),
        )

        # Wrap the real t2_index_write so we both count calls AND let
        # the direct-fallback persist the row.
        import nexus.mcp_infra as _mi
        real = _mi.t2_index_write
        calls: list[int] = []

        def _spy(write_fn):
            calls.append(1)
            return real(write_fn)

        monkeypatch.setattr(_mi, "t2_index_write", _spy)

        runner = CliRunner()
        result = runner.invoke(
            enrich,
            ["aspects", "knowledge__delos", "--validate-sample", "0"],
        )
        assert result.exit_code == 0, result.output
        assert "2 extracted" in result.output

        # One routed write per extracted record.
        assert len(calls) == 2, (
            f"expected 2 t2_index_write calls (one per aspect upsert); "
            f"saw {len(calls)}. A direct db.document_aspects.upsert "
            f"would bypass routing and regress nexus-hb99x."
        )

        # And the rows actually persisted (routed write landed).
        from nexus.db.t2 import T2Database
        with T2Database(db_path) as db:
            count = len(db.document_aspects.list_by_collection("knowledge__delos"))
        assert count == 2

    @pytest.mark.parametrize(("registry_id", "expected"), [(77, {"collection_id": 77}), (None, {})], ids=["id read", "no id"])
    def test_aspect_persist_goes_by_the_collection_id_read_as_the_work_starts(
        self, env, monkeypatch: pytest.MonkeyPatch, registry_id: int | None, expected: dict,
    ) -> None:
        """RDR-229 P4.0: the collection's registry id is read once, before the extractions, and every write names the collection by
        it, so a rename during the run lands the rows in the renamed collection instead of registering the freed label again.
        With no id (no registry row, or a registry that cannot answer) the write is by label, as it was."""
        _, _db_path, cat = env
        _register_entries(cat, ["/papers/p1.pdf", "/papers/p2.pdf"])
        reads: list[str] = []
        monkeypatch.setattr(
            "nexus.aspect_worker_tuples.registry_collection_id", lambda label: reads.append(label) or registry_id,
        )
        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects",
            lambda content, source_path, collection, **_kw: _make_record(source_path=source_path, doc_id=""),
        )
        written: list[dict] = []

        class _Db:
            def complete_aspect(self, fields: dict, **kw: object) -> bool:
                written.append(kw)
                return True

        import nexus.mcp_infra as _mi

        monkeypatch.setattr(_mi, "t2_index_write", lambda fn: fn(_Db()))
        result = CliRunner().invoke(enrich, ["aspects", "knowledge__delos", "--validate-sample", "0"])
        assert result.exit_code == 0, result.output
        assert reads == ["knowledge__delos"], "one registry read, as the work starts"
        assert written == [expected, expected]


    def test_null_fields_record_counted_separately(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When extract_aspects returns a null-fields record (extractor
        failed 3x), the record is upserted but NOT counted as a
        success — and excluded from the validate-sample pool."""
        _, _, cat = env
        _register_entries(cat, ["/papers/p1.pdf"])

        def fake_extract(content, source_path, collection, **_kw):
            return _make_record(
                source_path=source_path,
                problem_formulation=None,
                proposed_method=None,
            )

        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects", fake_extract,
        )

        runner = CliRunner()
        result = runner.invoke(
            enrich,
            ["aspects", "knowledge__delos", "--validate-sample", "0"],
        )
        assert result.exit_code == 0, result.output
        assert "0 extracted, 1 null-fields" in result.output


@pytest.mark.t2_tenant
class TestRejectedRowsAndBackendGate:
    """7.86.1 shakeout fixes: a row the engine's confidence gate refuses is not
    "extracted"; a null-fields line does not claim 3 attempts; a run with no LLM
    backend stops up front instead of writing nothing and exiting 0; the cost
    line says what it assumes.

    This module provisions a T2 tenant per test, and the provisioned-tenant ceiling
    (tests/storage_touch_ceiling.toml) has no room for one per case: only the case
    that needs the engine's real confidence gate lives here. The backend gate, the
    cost line and the floor pin are in tests/test_enrich_aspects_backend_gate.py."""

    def test_rows_below_the_floor_and_null_rows_are_not_counted_as_extracted(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _, db_path, cat = env
        _register_entries(cat, ["/papers/low.pdf", "/papers/good.pdf", "/papers/null.pdf"])

        def fake_extract(content, source_path, collection, **_kw):
            if source_path.endswith("null.pdf"):
                return _make_record(
                    source_path=source_path, problem_formulation=None,
                    proposed_method=None, confidence=None,
                )
            return _make_record(
                source_path=source_path,
                confidence=0.05 if source_path.endswith("low.pdf") else 0.9,
            )

        monkeypatch.setattr("nexus.aspect_extractor.extract_aspects", fake_extract)

        result = CliRunner().invoke(
            enrich, ["aspects", "knowledge__delos", "--validate-sample", "0"],
        )
        assert result.exit_code == 0, result.output
        low_line = next(
            line for line in result.output.splitlines() if "low.pdf:" in line
        )
        assert "below the confidence floor (0.3), not stored" in low_line, result.output
        assert "extracted" not in low_line, result.output
        assert "1 extracted" in result.output, result.output
        assert "1 below the confidence floor (0.3, not stored)" in result.output, result.output
        # A null-fields line does not claim three attempts: a hard failure makes one.
        assert "null-fields (extraction failed)" in result.output, result.output
        assert "3x" not in result.output

        with T2Database(db_path) as db:
            rows = db.document_aspects.list_by_collection("knowledge__delos")
        assert [r.source_path for r in rows] == ["/papers/good.pdf"], "the summary must match what was stored"


# ── --re-extract --extractor-version ─────────────────────────────────────────


class TestReExtract:
    @pytest.mark.t2_tenant
    def test_re_extract_filters_to_outdated_rows(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """With --re-extract --extractor-version v, only entries whose
        existing aspect row has model_version < v (or no row at all)
        are processed."""
        _, db_path, cat = env
        docs = _register_entries(cat, [
            "/papers/p1.pdf", "/papers/p2.pdf", "/papers/p3.pdf",
        ])

        # Pre-populate document_aspects: p1 at old version, p2 at new
        # version, p3 has no row. Each row names ITS entry's tumbler:
        # coverage is by doc_id (nexus-bocft), so rows sharing one fixture
        # doc_id would all be "the same document".
        from nexus.db.t2 import T2Database
        with T2Database(db_path) as db:
            db.document_aspects.upsert(_make_record(
                source_path="/papers/p1.pdf",
                model_version="claude-haiku-4-1",
                doc_id=docs["/papers/p1.pdf"],
            ))
            db.document_aspects.upsert(_make_record(
                source_path="/papers/p2.pdf",
                model_version="claude-haiku-4-5-20251001",
                doc_id=docs["/papers/p2.pdf"],
            ))

        re_extracted: list[str] = []

        def fake_extract(content, source_path, collection, **_kw):
            re_extracted.append(source_path)
            return _make_record(source_path=source_path)

        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects", fake_extract,
        )

        runner = CliRunner()
        result = runner.invoke(enrich, [
            "aspects", "knowledge__delos",
            "--re-extract",
            "--extractor-version", "claude-haiku-4-5-20251001",
            "--validate-sample", "0",
        ])
        assert result.exit_code == 0, result.output
        # p1 (outdated) + p3 (missing) re-extracted; p2 (current) skipped.
        assert "/papers/p1.pdf" in re_extracted
        assert "/papers/p3.pdf" in re_extracted
        assert "/papers/p2.pdf" not in re_extracted

    def test_re_extract_requires_extractor_version_flag(self, env) -> None:
        """--re-extract without --extractor-version aborts with a
        clear error (no extraction attempted)."""
        runner = CliRunner()
        result = runner.invoke(enrich, [
            "aspects", "knowledge__delos", "--re-extract",
        ])
        assert result.exit_code == 0
        assert "--re-extract requires --extractor-version" in result.output


# ── --validate-sample ───────────────────────────────────────────────────────


class TestValidateSample:
    @pytest.mark.t2_tenant
    def test_validate_sample_skipped_when_zero(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """--validate-sample 0 skips validation entirely."""
        _, _, cat = env
        _register_entries(cat, ["/papers/p1.pdf"])

        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects",
            lambda content, source_path, collection, **_kw: _make_record(
                source_path=source_path,
            ),
        )

        verify_calls: list = []

        async def never_called_verify(claim, evidence, timeout=60.0):
            verify_calls.append(claim)
            return {"verified": True, "reason": "", "citations": []}

        monkeypatch.setattr(
            "nexus.mcp.core.operator_verify", never_called_verify,
        )

        runner = CliRunner()
        result = runner.invoke(enrich, [
            "aspects", "knowledge__delos", "--validate-sample", "0",
        ])
        assert result.exit_code == 0, result.output
        assert "Validating" not in result.output
        assert verify_calls == []

    @pytest.mark.t2_tenant
    def test_validate_sample_runs_verify_and_writes_failures(
        self,
        env,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A 100% sample with operator_verify returning verified=False
        writes one ``validation_failures.jsonl`` row per disagreement."""
        _, _, cat = env

        src1 = tmp_path / "p1.txt"
        src1.write_text("paper content 1")
        src2 = tmp_path / "p2.txt"
        src2.write_text("paper content 2")

        _register_entries(cat, [str(src1), str(src2)])

        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects",
            lambda content, source_path, collection, **_kw: _make_record(
                source_path=source_path,
            ),
        )

        # nexus-vwns1: validation now verifies against the INDEXED chunk
        # text, not the raw file bytes. Capture the evidence passed to the
        # verifier to assert that.
        seen_evidence: list[str] = []
        monkeypatch.setattr(
            "nexus.aspect_extractor.read_indexed_text",
            lambda **_kw: "reassembled OCR prose from T3 chunks",
        )

        async def disagree(claim, evidence, timeout=60.0):
            seen_evidence.append(evidence)
            return {
                "verified": False,
                "reason": "claim cites datasets not in evidence",
                "citations": ["page 3"],
            }

        monkeypatch.setattr(
            "nexus.mcp.core.operator_verify", disagree,
        )

        from nexus.config import nexus_config_dir

        runner = CliRunner()
        with runner.isolated_filesystem():
            result = runner.invoke(enrich, [
                "aspects", "knowledge__delos",
                "--validate-sample", "100",
            ])
            assert result.exit_code == 0, result.output
            assert "Validating" in result.output
            assert "disagreement" in result.output
            # nexus-xwvwx: the failures log must NEVER land in the CWD.
            assert not Path("validation_failures.jsonl").exists()
        failures_path = nexus_config_dir() / "aspect_validation_failures.jsonl"
        assert str(failures_path) in result.output
        assert failures_path.exists()
        lines = failures_path.read_text().strip().splitlines()
        assert len(lines) == 2
        for line in lines:
            row = json.loads(line)
            assert row["operator_verify_reason"] == "claim cites datasets not in evidence"
            assert row["citations"] == ["page 3"]
            assert "extracted_aspects" in row
            assert "timestamp" in row
            assert row["evidence_truncated"] is False
            assert row["evidence_chars"] == row["document_chars"]
        # The verifier saw the indexed chunk text, never the raw file bytes.
        assert seen_evidence
        assert all(e == "reassembled OCR prose from T3 chunks" for e in seen_evidence)
        assert all("paper content" not in e for e in seen_evidence)

    @pytest.mark.t2_tenant
    def test_validate_sample_skips_when_indexed_text_unavailable(
        self,
        env,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """nexus-vwns1: when the indexed text can't be re-fetched, the
        sample is counted as errored and NO raw-file fallback runs — the
        verifier is never invoked against file bytes."""
        _, _, cat = env

        src1 = tmp_path / "p1.txt"
        src1.write_text("raw file bytes that must never reach the verifier")
        _register_entries(cat, [str(src1)])

        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects",
            lambda content, source_path, collection, **_kw: _make_record(
                source_path=source_path,
            ),
        )
        monkeypatch.setattr(
            "nexus.aspect_extractor.read_indexed_text",
            lambda **_kw: None,
        )

        verify_calls: list[str] = []

        async def never_verify(claim, evidence, timeout=60.0):
            verify_calls.append(evidence)
            return {"verified": True, "reason": "", "citations": []}

        monkeypatch.setattr("nexus.mcp.core.operator_verify", never_verify)

        runner = CliRunner()
        with runner.isolated_filesystem():
            result = runner.invoke(enrich, [
                "aspects", "knowledge__delos", "--validate-sample", "100",
            ])
            assert result.exit_code == 0, result.output
            assert not Path("validation_failures.jsonl").exists()
            # All-errored must be surfaced loudly, not read as a quiet pass.
            assert "WARNING" in result.output
            assert "0 samples" in result.output
        assert verify_calls == []

    def test_validate_sample_default_is_5_percent(self, env) -> None:
        """The CLI default --validate-sample is 5% per the RDR's
        original Phase 2 spec. operator_verify catches hallucinations
        on the sample; strict-equality cross-run stability is a
        methodology metric not a model-quality metric and does not
        belong in the default-rate decision."""
        from nexus.commands.enrich import _DEFAULT_VALIDATE_SAMPLE_PCT
        assert _DEFAULT_VALIDATE_SAMPLE_PCT == 5

    @pytest.mark.t2_tenant
    def test_validate_sample_never_writes_to_cwd(
        self,
        env,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """nexus-xwvwx: with no --validation-out, the failures log defaults
        under nexus_config_dir() -- never the CWD, even when every sample
        verifies (the all-verified branch must still name the path)."""
        from nexus.config import nexus_config_dir

        _, _, cat = env
        src1 = tmp_path / "p1.txt"
        src1.write_text("paper content 1")
        _register_entries(cat, [str(src1)])

        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects",
            lambda content, source_path, collection, **_kw: _make_record(
                source_path=source_path,
            ),
        )
        monkeypatch.setattr(
            "nexus.aspect_extractor.read_indexed_text",
            lambda **_kw: "reassembled prose",
        )

        async def agree(claim, evidence, timeout=60.0):
            return {"verified": True, "reason": "", "citations": []}

        monkeypatch.setattr("nexus.mcp.core.operator_verify", agree)

        runner = CliRunner()
        with runner.isolated_filesystem():
            result = runner.invoke(enrich, [
                "aspects", "knowledge__delos", "--validate-sample", "100",
            ])
            assert result.exit_code == 0, result.output
            assert not Path("validation_failures.jsonl").exists()
        expected_path = nexus_config_dir() / "aspect_validation_failures.jsonl"
        assert str(expected_path) in result.output

    @pytest.mark.t2_tenant
    def test_validate_sample_validation_out_override(
        self,
        env,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """--validation-out PATH overrides the default config-dir location."""
        _, _, cat = env
        src1 = tmp_path / "p1.txt"
        src1.write_text("paper content 1")
        _register_entries(cat, [str(src1)])

        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects",
            lambda content, source_path, collection, **_kw: _make_record(
                source_path=source_path,
            ),
        )
        monkeypatch.setattr(
            "nexus.aspect_extractor.read_indexed_text",
            lambda **_kw: "reassembled prose",
        )

        async def disagree(claim, evidence, timeout=60.0):
            return {"verified": False, "reason": "nope", "citations": []}

        monkeypatch.setattr("nexus.mcp.core.operator_verify", disagree)

        custom_out = tmp_path / "custom" / "failures.jsonl"
        runner = CliRunner()
        result = runner.invoke(enrich, [
            "aspects", "knowledge__delos", "--validate-sample", "100",
            "--validation-out", str(custom_out),
        ])
        assert result.exit_code == 0, result.output
        assert str(custom_out) in result.output
        assert custom_out.exists()
        row = json.loads(custom_out.read_text().strip().splitlines()[0])
        assert row["evidence_truncated"] is False

    @pytest.mark.t2_tenant
    def test_validate_sample_full_hydration_beyond_prior_truncation_point(
        self,
        env,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """nexus-xwvwx: the evidence handed to operator_verify must be the
        FULL indexed document text, not the prior hardcoded first-50000-char
        slice. A marker placed past char 50000 must reach the verifier."""
        _, _, cat = env
        src1 = tmp_path / "p1.txt"
        src1.write_text("paper content 1")
        _register_entries(cat, [str(src1)])

        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects",
            lambda content, source_path, collection, **_kw: _make_record(
                source_path=source_path,
            ),
        )

        # 60,000 chars total -- past the OLD hardcoded 50,000-char slice --
        # with a marker at the very end, well under the defensive cap.
        full_text = ("x" * 59_990) + "END-OF-DOCUMENT-MARKER"
        monkeypatch.setattr(
            "nexus.aspect_extractor.read_indexed_text",
            lambda **_kw: full_text,
        )

        seen_evidence: list[str] = []

        async def agree(claim, evidence, timeout=60.0):
            seen_evidence.append(evidence)
            return {"verified": True, "reason": "", "citations": []}

        monkeypatch.setattr("nexus.mcp.core.operator_verify", agree)

        runner = CliRunner()
        result = runner.invoke(enrich, [
            "aspects", "knowledge__delos", "--validate-sample", "100",
        ])
        assert result.exit_code == 0, result.output
        assert seen_evidence == [full_text]
        assert "END-OF-DOCUMENT-MARKER" in seen_evidence[0]

    @pytest.mark.t2_tenant
    def test_validate_sample_truncated_evidence_is_unverifiable_not_disagreement(
        self,
        env,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """nexus-xwvwx: when the document exceeds the defensive evidence
        cap and operator_verify reports non-verified against the truncated
        window, the row is classified 'unverifiable' (partial evidence),
        never counted as a 'disagreement' -- and carries the truncation
        metadata."""
        from nexus.commands.enrich import _VALIDATION_EVIDENCE_CHAR_CAP

        _, _, cat = env
        src1 = tmp_path / "p1.txt"
        src1.write_text("paper content 1")
        _register_entries(cat, [str(src1)])

        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects",
            lambda content, source_path, collection, **_kw: _make_record(
                source_path=source_path,
            ),
        )

        full_text = "y" * (_VALIDATION_EVIDENCE_CHAR_CAP + 12_345)
        monkeypatch.setattr(
            "nexus.aspect_extractor.read_indexed_text",
            lambda **_kw: full_text,
        )

        seen_evidence: list[str] = []

        async def disagree(claim, evidence, timeout=60.0):
            seen_evidence.append(evidence)
            return {
                "verified": False,
                "reason": "claim references content outside the sampled window",
                "citations": [],
            }

        monkeypatch.setattr("nexus.mcp.core.operator_verify", disagree)

        runner = CliRunner()
        result = runner.invoke(enrich, [
            "aspects", "knowledge__delos", "--validate-sample", "100",
        ])
        assert result.exit_code == 0, result.output
        # The evidence handed to the verifier is bounded by the cap, not
        # the full 500,012-char document.
        assert len(seen_evidence[0]) == _VALIDATION_EVIDENCE_CHAR_CAP
        # Never counted as a disagreement.
        assert "0 disagreement(s)" in result.output
        assert "1 unverifiable (evidence truncated)" in result.output

        from nexus.config import nexus_config_dir
        failures_path = nexus_config_dir() / "aspect_validation_failures.jsonl"
        row = json.loads(failures_path.read_text().strip().splitlines()[0])
        assert row["evidence_truncated"] is True
        assert row["evidence_chars"] == _VALIDATION_EVIDENCE_CHAR_CAP
        assert row["document_chars"] == len(full_text)


# ── RDR-189 P1 (nexus-z1d0l.1.6): the all-outcomes validation record ─────────
#
# Almost every test here drives ``_run_validation_sample`` (and the row/path/retention helpers)
# directly, with the two catalog lookups and the indexed-text reader patched: no tenant, no engine
# (tests/AGENTS.md § The tenant is opt-in; the storage-touch ceiling has tolerance 0). Exactly two
# tests are CLI tests on a tenant: the one that proves ``--validation-out`` / ``--validation-all-out``
# reach the run, and the one that proves the trace flag does.

_VTUMBLER = "1.9.42"
_VCOLL = "knowledge__delos"
_VPATH = "/p/x.txt"
_VCHUNKS = [
    ("a" * 64, "alpha chunk text about datasets"),
    ("b" * 64, "beta chunk text about baselines"),
]
_LEGACY_KEYS = {
    "source_path", "extracted_aspects", "operator_verify_reason", "citations",
    "timestamp", "evidence_truncated", "evidence_chars", "document_chars",
}
_SUPPORTS_ALPHA = {"item_id": "c1", "quote": "alpha chunk text", "role": "supports"}


def _indexed_with_chunks(monkeypatch: pytest.MonkeyPatch, chunks=_VCHUNKS) -> str:
    """read_indexed_text fake that also reports chunk identities through
    ``chunks_out`` (the host-side manifest-confirmed (chash, text) pairs)."""
    content = "\n\n".join(t for _, t in chunks)

    def fake(**kw):
        out = kw.get("chunks_out")
        if out is not None:
            out.extend(chunks)
        return content

    monkeypatch.setattr("nexus.aspect_extractor.read_indexed_text", fake)
    return content


def _one_paper(env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **record_kw) -> str:
    """Register one paper, fake extraction and the catalog tumbler lookup."""
    _, _, cat = env
    src = tmp_path / "p1.txt"
    src.write_text("paper content 1")
    _register_entries(cat, [str(src)])
    monkeypatch.setattr(
        "nexus.aspect_extractor.extract_aspects",
        lambda content, source_path, collection, **_kw: _make_record(
            source_path=source_path, **record_kw,
        ),
    )
    monkeypatch.setattr(
        "nexus.commands.enrich._build_catalog_doc_id_lookup",
        lambda: (lambda collection, source_id: _VTUMBLER),
    )
    return str(src)


def _validate(tmp_path: Path, *extra: str, name: str = "run"):
    """Drive ``enrich aspects --validate-sample 100`` with explicit output paths."""
    fail = tmp_path / f"{name}-failures.jsonl"
    allout = tmp_path / f"{name}-all.jsonl"
    result = CliRunner().invoke(enrich, [
        "aspects", _VCOLL, "--all", "--validate-sample", "100",
        "--validation-out", str(fail), "--validation-all-out", str(allout), *extra,
    ])
    return result, fail, allout


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def _record(**kw) -> SimpleNamespace:
    """The five fields ``_run_validation_sample`` reads off an extracted record."""
    return SimpleNamespace(**{
        "problem_formulation": "P", "proposed_method": "M", "experimental_datasets": ["d1"],
        "experimental_baselines": ["b1"], "experimental_results": "R", **kw,
    })


def _sample(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verify, *, trace: bool = True,
    chunks=_VCHUNKS, read=None, extracted=None, window_cap: int | None = None,
    fail_out: str | None = None, all_out: str | None = None,
) -> tuple[Path, Path]:
    """Run ``_run_validation_sample`` at 100% with no tenant: the catalog lookups, the reader and
    ``operator_verify`` are patched. The files are ``f.jsonl`` and ``a.jsonl`` under *tmp_path*
    unless a path is given. Returns ``(failures_path, all_outcomes_path)``."""
    monkeypatch.setattr(enrich_mod, "_build_catalog_doc_id_lookup", lambda: (lambda c, s: _VTUMBLER))
    monkeypatch.setattr(enrich_mod, "_build_catalog_manifest_lookup", lambda: (lambda d: []))
    if window_cap is not None:
        monkeypatch.setattr(enrich_mod, "_VALIDATION_EVIDENCE_CHAR_CAP", window_cap)
    if read is not None:
        monkeypatch.setattr("nexus.aspect_extractor.read_indexed_text", read)
    else:
        _indexed_with_chunks(monkeypatch, chunks)
    monkeypatch.setattr("nexus.mcp.core.operator_verify", verify)
    fail = tmp_path / "f.jsonl" if fail_out is None else Path(fail_out)
    allout = tmp_path / "a.jsonl" if all_out is None else Path(all_out)
    enrich_mod._run_validation_sample(
        extracted if extracted is not None else [(_VPATH, _record(), "")],
        collection=_VCOLL, sample_pct=100,
        validation_out=str(fail), validation_all_out=str(allout), trace=trace,
    )
    return fail, allout


def _verdict(**payload):
    """An ``operator_verify`` stand-in that returns *payload*."""
    async def verify(claim, evidence, timeout=60.0):
        return payload

    return verify


class TestValidationAllOutcomes:
    """RDR-189 P1: every sampled record writes one row to aspect_validation.jsonl."""

    def test_verified_row_is_host_bound_and_model_identity_is_ignored(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        shown: list[str] = []

        async def verify(claim, evidence, timeout=60.0):
            shown.append(evidence)
            return {
                "verified": True, "reason": "supported by the alpha chunk",
                "evidence": [{
                    **_SUPPORTS_ALPHA,
                    # identity the model must never be able to set
                    "chash": "f" * 64, "tumbler": "9.9.9", "collection": "evil__coll",
                }],
            }

        fail, allout = _sample(tmp_path, monkeypatch, verify)
        # The verifier saw one item per chunk, ids minted by the host.
        assert [i["id"] for i in json.loads(shown[0])] == ["c1", "c2"]
        (row,) = _rows(allout)
        assert row["schema_version"] == 1
        assert row["status"] == "verified" and row["reason_code"] == "verified"
        assert row["tumbler"] == _VTUMBLER and row["collection"] == _VCOLL
        assert row["verify_reason"] == "supported by the alpha chunk"
        assert row["evidence_truncated"] is False
        assert row["evidence_chars"] == row["document_chars"] == 64
        assert row["witness"] == [{
            "item_id": "c1", "role": "supports", "state": "bound",
            "span": {"start": 0, "end": 16}, "tumbler": _VTUMBLER,
            "chash": "a" * 64, "collection": _VCOLL, "quote": "alpha chunk text",
        }]
        assert row["witness_counts"] == {
            "bound": 1, "unattributed": 0, "unresolved": 0, "ambiguous": 0, "rejected": 0,
        }
        assert row["trace"] is True and row["redacted"] == []
        assert row["extracted_claims"]["proposed_method"] == "M"
        assert "source_path" not in row
        assert not fail.exists()  # a verified sample never wrote a failures row

    def test_disagreement_row_and_legacy_failures_row_keep_their_schema(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        verify = _verdict(verified=False, reason="datasets are not in the text", evidence=[
            {"item_id": "c2", "quote": "beta chunk text", "role": "contradicts"},
            {"item_id": "zz", "quote": "x", "role": "neutral"},  # not an item shown
        ])
        fail, allout = _sample(tmp_path, monkeypatch, verify)
        (row,) = _rows(allout)
        assert row["status"] == "disagreement" and row["reason_code"] == "verifier_rejected"
        assert [(w["item_id"], w["state"], w["chash"]) for w in row["witness"]] == [
            ("c2", "bound", "b" * 64),
        ]
        assert row["witness_counts"]["rejected"] == 1
        # The legacy file: exactly its old key set and values, nothing from the new schema.
        (legacy,) = _rows(fail)
        assert set(legacy) == _LEGACY_KEYS
        assert legacy["source_path"] == _VPATH
        assert legacy["extracted_aspects"] == {
            "problem_formulation": "P", "proposed_method": "M",
            "experimental_datasets": ["d1"], "experimental_baselines": ["b1"],
            "experimental_results": "R",
        }
        assert legacy["operator_verify_reason"] == "datasets are not in the text"
        assert legacy["citations"] == ["beta chunk text"]
        assert (legacy["evidence_truncated"], legacy["evidence_chars"], legacy["document_chars"]) == (False, 64, 64)
        assert "status" not in legacy and "schema_version" not in legacy

    def test_truncated_window_is_unverifiable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        shown: list[str] = []

        async def reject(claim, evidence, timeout=60.0):
            shown.append(evidence)
            return {"verified": False, "reason": "outside the window", "evidence": []}

        fail, allout = _sample(tmp_path, monkeypatch, reject, window_cap=40)
        # 31 chars of chunk 1, the 2-char separator, then the window ends 7 chars into chunk 2.
        assert [i["text"] for i in json.loads(shown[0])] == [_VCHUNKS[0][1], "beta ch"]
        (row,) = _rows(allout)
        assert (row["status"], row["reason_code"]) == ("unverifiable", "evidence_truncated")
        assert (row["evidence_truncated"], row["evidence_chars"], row["document_chars"]) == (True, 40, 64)
        assert _rows(fail)[0]["evidence_truncated"] is True
        assert "1 unverifiable (evidence truncated)" in capsys.readouterr().out

    def test_true_verdict_without_a_bound_supporting_item_is_unverifiable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        verify = _verdict(verified=True, reason="looks right", evidence=[
            {"item_id": "c1", "quote": "text the chunk does not hold", "role": "supports"},
        ])
        fail, allout = _sample(tmp_path, monkeypatch, verify)
        (row,) = _rows(allout)
        assert (row["status"], row["reason_code"]) == ("unverifiable", "verified_unwitnessed")
        assert [w["state"] for w in row["witness"]] == ["unresolved"]
        assert not fail.exists()
        assert "1 unverifiable (no bound witness)" in capsys.readouterr().out

    def test_a_read_without_chunk_identities_binds_nothing_and_copies_no_identity(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seen: list[str] = []

        async def verify(claim, evidence, timeout=60.0):
            seen.append(evidence)
            return {"verified": True, "reason": "ok", "evidence": [{
                "item_id": "e1", "quote": "plain text", "role": "supports", "state": "bound",
                "chash": "f" * 64, "tumbler": "9.9.9", "collection": "evil__coll",
            }]}

        _, allout = _sample(tmp_path, monkeypatch, verify, read=lambda **_kw: "plain text only")
        assert seen == ["plain text only"]  # the plain-text call, as before RDR-189
        (row,) = _rows(allout)
        assert (row["status"], row["reason_code"]) == ("unverifiable", "verified_unwitnessed")
        (item,) = row["witness"]
        assert (item["tumbler"], item["chash"], item["collection"]) == (None, None, None)

    def test_errored_when_the_indexed_text_is_unavailable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[str] = []

        async def never(claim, evidence, timeout=60.0):
            calls.append(claim)
            return {"verified": True}

        fail, allout = _sample(tmp_path, monkeypatch, never, read=lambda **_kw: None)
        (row,) = _rows(allout)
        assert (row["status"], row["reason_code"]) == ("errored", "indexed_text_unavailable")
        assert row["witness"] is None and row["verify_reason"] is None
        assert (row["evidence_truncated"], row["evidence_chars"], row["document_chars"]) == (None, None, None)
        assert set(row["witness_counts"].values()) == {0}
        assert row["extracted_claims"]["proposed_method"] == "M"
        assert calls == [] and not fail.exists()

    def test_errored_when_the_verify_call_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def boom(claim, evidence, timeout=60.0):
            raise RuntimeError("dispatch died")

        fail, allout = _sample(tmp_path, monkeypatch, boom)
        (row,) = _rows(allout)
        assert (row["status"], row["reason_code"]) == ("errored", "verify_exception")
        assert row["witness"] is None and row["verify_reason"] is None
        assert row["document_chars"] == 64 and row["evidence_truncated"] is False
        assert not fail.exists()

    def test_both_rows_carry_the_same_utc_timestamp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        fail, allout = _sample(tmp_path, monkeypatch, _verdict(verified=False, reason="no", evidence=[]))
        (row,), (legacy,) = _rows(allout), _rows(fail)
        stamp = datetime.fromisoformat(row["timestamp"])
        assert stamp.utcoffset() == timedelta(0) and legacy["timestamp"] == row["timestamp"]

    def test_errored_when_the_verdict_is_missing_and_the_legacy_row_stays(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        fail, allout = _sample(tmp_path, monkeypatch, _verdict(reason="no verdict key", evidence=[]))
        (row,) = _rows(allout)
        assert (row["status"], row["reason_code"]) == ("errored", "malformed_verify_result")
        # The legacy path read a missing verdict as non-verified and appended a row; that stays.
        (legacy,) = _rows(fail)
        assert legacy["operator_verify_reason"] == "no verdict key"

    def test_an_unwritable_output_directory_is_not_reported_as_written_and_exits_nonzero(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        import click

        ro = tmp_path / "ro"
        ro.write_text("a file, not a directory: nothing can be created under it, root or not")
        fail, allout = ro / "f.jsonl", ro / "a.jsonl"
        with pytest.raises(click.exceptions.Exit) as exc:
            _sample(
                tmp_path, monkeypatch, _verdict(verified=False, reason="no", evidence=[]),
                fail_out=str(fail), all_out=str(allout),
            )
        assert exc.value.exit_code != 0
        out = capsys.readouterr().out
        assert not fail.exists() and not allout.exists()
        assert f"written to {fail}" not in out.replace(f"could not be written to {fail}", "")
        assert f"written to {allout}" not in out.replace(f"could not be written to {allout}", "")
        # Each unwritten file is named, with how many rows it lost.
        assert f"1 row(s) could not be written to {fail}" in out
        assert f"1 row(s) could not be written to {allout}" in out

    def test_only_the_file_that_failed_is_named_unwritten(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        import click

        ro = tmp_path / "ro"
        ro.write_text("a file, not a directory: nothing can be created under it, root or not")
        fail, allout = ro / "f.jsonl", tmp_path / "a.jsonl"
        with pytest.raises(click.exceptions.Exit):
            _sample(
                tmp_path, monkeypatch, _verdict(verified=False, reason="no", evidence=[]),
                fail_out=str(fail), all_out=str(allout),
            )
        out = capsys.readouterr().out
        assert f"All outcomes written to {allout}" in out
        assert f"1 row(s) could not be written to {fail}" in out
        assert f"written to {fail}" not in out.replace(f"could not be written to {fail}", "")
        assert len(_rows(allout)) == 1

    @pytest.mark.parametrize("code", ["verify_exception", "malformed_verify_result"])
    def test_the_all_errored_warning_names_the_reason_not_unavailable_text(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], code: str,
    ) -> None:
        async def boom(claim, evidence, timeout=60.0):
            raise RuntimeError("dispatch died")

        verify = boom if code == "verify_exception" else _verdict(reason="no verdict", evidence=[])
        _sample(tmp_path, monkeypatch, verify)
        err = capsys.readouterr().err
        assert "verified 0 samples" in err and f"{code}=1" in err
        assert "unavailable" not in err and "T3" not in err

    def test_the_all_errored_warning_keeps_the_t3_hint_for_unavailable_text(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        _sample(tmp_path, monkeypatch, _verdict(verified=True), read=lambda **_kw: None)
        err = capsys.readouterr().err
        assert "indexed_text_unavailable=1" in err and "T3 reachable" in err

    @pytest.mark.parametrize("case", [
        "verified", "verified_unwitnessed", "verifier_rejected", "evidence_truncated",
        "indexed_text_unavailable", "verify_exception", "malformed_verify_result",
        "malformed_truthy_non_boolean", "malformed_non_mapping",
    ])
    def test_legacy_row_appears_exactly_when_the_outcome_table_says(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str,
    ) -> None:
        """Every row of the table is driven, so every ``legacy_failures_row`` flag is pinned. A truthy
        non-boolean verdict and a reply that is not a mapping get the same reason_code as a missing
        verdict, so they are the same row and write a failures row too (new rows by decision: before
        RDR-189 the truthy case read as verified and a non-mapping crashed)."""
        from nexus.tables.aspect_validation_outcomes import rows as outcome_rows

        code = "malformed_verify_result" if case.startswith("malformed_") else case
        wanted = {r.reason_code: r.legacy_failures_row for r in outcome_rows()}[code]

        async def boom(claim, evidence, timeout=60.0):
            raise RuntimeError("dispatch died")

        async def not_a_mapping(claim, evidence, timeout=60.0):
            return "verified"

        kw: dict = {}
        verify = {
            "verified": _verdict(verified=True, reason="", evidence=[_SUPPORTS_ALPHA]),
            "verified_unwitnessed": _verdict(verified=True, reason="", evidence=[]),
            "verifier_rejected": _verdict(verified=False, reason="no", evidence=[]),
            "evidence_truncated": _verdict(verified=False, reason="no", evidence=[]),
            "indexed_text_unavailable": _verdict(verified=True),
            "verify_exception": boom,
            "malformed_verify_result": _verdict(reason="no", evidence=[]),
            "malformed_truthy_non_boolean": _verdict(verified="yes", reason="no", evidence=[]),
            "malformed_non_mapping": not_a_mapping,
        }[case]
        if case == "evidence_truncated":
            kw["window_cap"] = 40
        if case == "indexed_text_unavailable":
            kw["read"] = lambda **_kw: None
        fail, allout = _sample(tmp_path, monkeypatch, verify, **kw)
        assert _rows(allout)[0]["reason_code"] == code
        assert (fail.exists() and bool(fail.read_text().strip())) is wanted
        if wanted:
            (legacy,) = _rows(fail)
            assert set(legacy) == _LEGACY_KEYS

    def test_every_outcome_table_row_is_driven_by_the_legacy_row_test(self) -> None:
        """The parametrize above must name every table row, or a new row's flag would be unpinned."""
        import inspect

        from nexus.tables.aspect_validation_outcomes import rows as outcome_rows

        src = inspect.getsource(type(self).test_legacy_row_appears_exactly_when_the_outcome_table_says)
        assert all(f'"{r.reason_code}"' in src for r in outcome_rows())

    def test_equal_validation_paths_are_rejected_before_any_extraction(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A CLI test with no tenant: the refusal comes before ``select_config``, so a trap there
        proves it ran first (a refusal that came late would reach the trap and exit 1, not 2)."""
        reached: list[str] = []

        def trap(*args, **kw):
            reached.append("select_config")
            raise AssertionError("select_config reached: the path check ran too late")

        monkeypatch.setattr("nexus.aspect_extractor.select_config", trap)
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "cfg"))
        same = tmp_path / "same.jsonl"
        (tmp_path / "sub").mkdir()
        spellings = [str(same), str(tmp_path / "sub" / ".." / "same.jsonl")]
        runner = CliRunner()
        result = runner.invoke(enrich, [
            "aspects", _VCOLL, "--validate-sample", "100",
            "--validation-out", spellings[0], "--validation-all-out", spellings[1],
        ])
        assert result.exit_code == 2 and "same" in result.output.lower()
        assert reached == [] and not same.exists()
        # The default all-outcomes path counts too: naming it as the failures file collides.
        default_all = tmp_path / "cfg" / "aspect_validation.jsonl"
        result = runner.invoke(enrich, [
            "aspects", _VCOLL, "--validate-sample", "100",
            "--validation-out", str(default_all),
        ])
        assert result.exit_code == 2
        assert reached == [] and not default_all.exists()

    def test_default_all_outcomes_path_is_under_the_config_dir_and_apart_from_failures(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert enrich_mod._VALIDATION_ALL_OUTCOMES_FILENAME == "aspect_validation.jsonl"
        assert enrich_mod._VALIDATION_ALL_OUTCOMES_FILENAME != enrich_mod._VALIDATION_FAILURES_FILENAME
        # The options default to "" (the config-dir default), so the CLI adds no path of its own.
        defaults = {p.name: p.default for p in enrich.get_command(None, "aspects").params}
        assert defaults["validation_out"] == "" and defaults["validation_all_out"] == ""
        assert defaults["validation_trace"] is True  # free text is kept unless --no-validation-trace
        cfg, cwd = tmp_path / "cfg", tmp_path / "cwd"
        cwd.mkdir()
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(cfg))
        monkeypatch.chdir(cwd)
        verify = _verdict(verified=True, reason="", evidence=[_SUPPORTS_ALPHA])
        monkeypatch.setattr(enrich_mod, "_build_catalog_doc_id_lookup", lambda: (lambda c, s: _VTUMBLER))
        monkeypatch.setattr(enrich_mod, "_build_catalog_manifest_lookup", lambda: (lambda d: []))
        _indexed_with_chunks(monkeypatch)
        monkeypatch.setattr("nexus.mcp.core.operator_verify", verify)
        enrich_mod._run_validation_sample(
            [(_VPATH, _record(), "")], collection=_VCOLL, sample_pct=100,
        )
        expected = cfg / "aspect_validation.jsonl"
        assert expected.exists() and _rows(expected)[0]["status"] == "verified"
        assert list(cwd.iterdir()) == []  # nothing left in the working directory
        out = capsys.readouterr().out
        assert str(expected) in out and str(cfg / "aspect_validation_failures.jsonl") in out

    def test_trace_on_puts_the_free_text_in_both_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Control for the next test: the markers do reach the files when the trace is on,
        so their absence under --no-validation-trace is redaction, not an unwired fixture."""
        fail, allout, marks = self._marked(tmp_path, monkeypatch, trace=True)
        assert all(m in fail.read_text() for m in marks.values() if m != marks["quote"])
        assert all(m in allout.read_text() for m in marks.values())

    def test_no_trace_keeps_free_text_out_of_both_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        fail, allout, marks = self._marked(tmp_path, monkeypatch, trace=False)
        text = fail.read_text() + allout.read_text()
        assert not any(m in text for m in marks.values())
        # Legacy file: same key set, free-text fields nulled, source_path kept (its consumers locate by it).
        (legacy,) = _rows(fail)
        assert set(legacy) == _LEGACY_KEYS
        assert legacy["extracted_aspects"] is None and legacy["operator_verify_reason"] is None
        assert legacy["citations"] == [] and legacy["source_path"] == _VPATH
        assert legacy["evidence_chars"] == legacy["document_chars"]
        # All-outcomes file: fields nulled and named, state and ids kept.
        (row,) = _rows(allout)
        assert row["trace"] is False
        assert row["extracted_claims"] is None and row["verify_reason"] is None
        assert row["redacted"] == ["extracted_claims", "verify_reason", "witness.quote"]
        assert [(w["item_id"], w["state"], w["quote"]) for w in row["witness"]] == [("c1", "bound", None)]
        assert row["witness"][0]["chash"] == "c" * 64 and row["status"] == "disagreement"

    @staticmethod
    def _marked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, trace: bool):
        marks = {
            "claim": "MARK-CLAIM-7f3a", "quote": "MARK-QUOTE-91bc", "reason": "MARK-REASON-5d2e",
        }
        verify = _verdict(verified=False, reason=marks["reason"], evidence=[
            {"item_id": "c1", "quote": marks["quote"], "role": "contradicts"},
        ])
        fail, allout = _sample(
            tmp_path, monkeypatch, verify, trace=trace,
            chunks=[("c" * 64, f"intro {marks['quote']} outro"), ("d" * 64, "second chunk")],
            extracted=[(_VPATH, _record(
                problem_formulation=marks["claim"], proposed_method=marks["claim"]), "")],
        )
        return fail, allout, marks

    def test_retention_prunes_each_file_to_its_newest_rows_without_mixing_schemas(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert enrich_mod._VALIDATION_MAX_ROWS == 10_000
        fail = tmp_path / "f.jsonl"
        allout = tmp_path / "a.jsonl"
        # The failures file is the user's own, behind a symlink and with its own mode; its tail is torn.
        real = tmp_path / "real-failures.jsonl"
        legacy_row = dict.fromkeys(_LEGACY_KEYS)
        real.write_text(
            "".join(json.dumps({**legacy_row, "n": i}) + "\n" for i in range(10_005))
            + '{"torn": '
        )
        real.chmod(0o640)
        fail.symlink_to(real)
        allout.write_text("".join(
            json.dumps({"schema_version": 1, "status": "verified", "n": i}) + "\n" for i in range(10_004)
        ))
        _sample(tmp_path, monkeypatch, _verdict(verified=False, reason="no", evidence=[]))
        legacy_rows, all_rows = _rows(real), _rows(allout)
        assert len(legacy_rows) == len(all_rows) == 10_000
        # Newest kept: the run's own row is last, the oldest rows are the ones gone.
        assert set(legacy_rows[-1]) == _LEGACY_KEYS and legacy_rows[-1]["operator_verify_reason"] == "no"
        assert legacy_rows[0]["n"] == 6 and all_rows[0]["n"] == 5
        assert all_rows[-1]["status"] == "disagreement"
        # No row crossed over.
        assert all("schema_version" not in r for r in legacy_rows)
        assert all(r.get("schema_version") == 1 for r in all_rows)
        # The prune wrote the link's target, kept its mode, and left no stray temp file.
        assert fail.is_symlink() and fail.resolve() == real.resolve()
        assert (real.stat().st_mode & 0o777) == 0o640
        assert sorted(p.name for p in tmp_path.iterdir() if p.name.endswith((".tmp", ".new"))) == []

    def test_a_torn_tail_is_dropped_on_append_and_on_prune_and_new_files_are_private(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        torn = tmp_path / "f.jsonl"
        torn.write_text('{"schema_version": 1, "keep": 1}\n{"half": ')
        _, allout = _sample(tmp_path, monkeypatch, _verdict(verified=False, reason="no", evidence=[]))
        # Append: the fragment is cut off, the earlier row stays, the new row is whole on its own line.
        lines = torn.read_text().splitlines()
        assert json.loads(lines[0]) == {"schema_version": 1, "keep": 1} and len(lines) == 2
        assert json.loads(lines[1])["operator_verify_reason"] == "no"
        assert (allout.stat().st_mode & 0o777) == 0o600  # a file the run created is private

        # Prune: a run that appends nothing to the failures file still drops a torn tail from it.
        with torn.open("a") as f:
            f.write('{"half": ')
        _sample(tmp_path, monkeypatch, _verdict(verified=True), read=lambda **_kw: None)
        assert len(torn.read_text().splitlines()) == 2 and torn.read_text().endswith("\n")

    @pytest.mark.t2_tenant
    def test_the_cli_run_writes_both_named_files(
        self, env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The one end-to-end run: ``--validation-out`` and ``--validation-all-out`` reach the run,
        each file gets its own schema, and the summary names both."""
        src = _one_paper(env, tmp_path, monkeypatch)
        _indexed_with_chunks(monkeypatch)
        monkeypatch.setattr("nexus.mcp.core.operator_verify", _verdict(
            verified=False, reason="datasets are not in the text",
            evidence=[{"item_id": "c2", "quote": "beta chunk text", "role": "contradicts"}],
        ))
        result, fail, allout = _validate(tmp_path)
        assert result.exit_code == 0, result.output
        (legacy,) = _rows(fail)
        assert set(legacy) == _LEGACY_KEYS and legacy["source_path"] == src
        (row,) = _rows(allout)
        assert row["status"] == "disagreement" and row["tumbler"] == _VTUMBLER
        assert f"Failures written to {fail}" in result.output
        assert f"All outcomes written to {allout}" in result.output

    @pytest.mark.t2_tenant
    def test_trace_flag_reaches_the_validation_sample(
        self, env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _one_paper(env, tmp_path, monkeypatch)
        seen: list[dict] = []
        monkeypatch.setattr(
            "nexus.commands.enrich._run_validation_sample",
            lambda extracted, **kw: seen.append(kw),
        )
        for args, expected in [([], True), (["--validation-trace"], True), (["--no-validation-trace"], False)]:
            seen.clear()
            result = CliRunner().invoke(enrich, [
                "aspects", _VCOLL, "--all", "--validate-sample", "100", *args,
            ])
            assert result.exit_code == 0, result.output
            assert len(seen) == 1 and seen[0]["trace"] is expected, args


class TestValidationRulePins:
    """Rules the mutation sweep of 716b0cc27 found unpinned (nexus-z1d0l.1.6 fix round 2),
    and three behaviours the review round changed. All tenant-free."""

    # ── what counts as a witness ───────────────────────────────────────────

    def test_only_a_bound_supporting_item_is_a_witness(self) -> None:
        def has(items, trusted=True):
            return enrich_mod._has_bound_support({"evidence": items}, trusted)

        assert has([{"state": "bound", "role": "supports"}]) is True
        assert has([{"state": "bound", "role": "contradicts"}]) is False
        assert has([{"state": "bound", "role": "neutral"}]) is False
        assert has([{"state": "bound"}]) is False
        assert has([{"state": "unresolved", "role": "supports"}]) is False
        assert has([{"state": "bound", "role": "supports"}], trusted=False) is False

    def test_a_true_verdict_whose_bound_item_does_not_support_is_unverifiable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        verify = _verdict(verified=True, reason="r", evidence=[
            {"item_id": "c1", "quote": "alpha chunk text", "role": "contradicts"},
        ])
        _, allout = _sample(tmp_path, monkeypatch, verify)
        (row,) = _rows(allout)
        assert [(w["state"], w["role"]) for w in row["witness"]] == [("bound", "contradicts")]
        assert (row["status"], row["reason_code"]) == ("unverifiable", "verified_unwitnessed")

    # ── the quote cap ──────────────────────────────────────────────────────

    def test_a_witness_quote_is_cut_to_300_characters(self) -> None:
        def quote_len(n: int, *, trace: bool = True):
            result = {"evidence": [{"item_id": "c1", "quote": "q" * n, "role": "supports", "state": "bound"}]}
            (item,), _ = enrich_mod._witness_items(result, identity_trusted=True, trace=trace)
            return None if item["quote"] is None else len(item["quote"])

        assert quote_len(299) == 299
        assert quote_len(300) == 300
        assert quote_len(301) == 300
        assert quote_len(5_000) == 300
        assert quote_len(5_000, trace=False) is None

    # ── the file lock ──────────────────────────────────────────────────────

    @pytest.mark.parametrize("op", ["append", "prune"])
    def test_a_held_file_lock_keeps_an_append_and_a_prune_off_the_file(
        self, tmp_path: Path, op: str,
    ) -> None:
        import threading

        p = tmp_path / "rows.jsonl"
        before = '{"schema_version": 1, "n": 1}\n{"schema_version": 1, "n": 2}\n{"schema_version": 1, "n": 3}\n'
        p.write_text(before)
        done = threading.Event()

        def work() -> None:
            if op == "append":
                enrich_mod._append_validation_row(p, {"schema_version": 1, "n": 4})
            else:
                enrich_mod._prune_validation_file(p, keep=1)
            done.set()

        with enrich_mod._validation_file_lock(p.resolve()):
            worker = threading.Thread(target=work, daemon=True)
            worker.start()
            # Without the lock this finishes in milliseconds; with it, it waits for the release below.
            assert not done.wait(0.5)
            assert p.read_text() == before
        assert done.wait(10)
        worker.join(10)
        last = '{"schema_version": 1, "n": 3}\n'
        assert p.read_text() == (before + '{"schema_version": 1, "n": 4}\n' if op == "append" else last)

    # ── the row's ids and digests ──────────────────────────────────────────

    @staticmethod
    def _row(*, payload=None, collection: str = _VCOLL, source_path: str = _VPATH) -> dict:
        return enrich_mod._all_outcomes_row(
            reason_code="verifier_rejected", collection=collection, source_path=source_path,
            tumbler=None, claim_payload=payload if payload is not None else {"proposed_method": "M"},
            result=None, window=(None, None, None), identity_trusted=False, trace=True, timestamp="t",
        )

    def test_claim_id_is_sha256_of_the_policy_string(self) -> None:
        import hashlib

        row = self._row()
        # aspects/v1 NUL collection NUL source_path, as RDR-189 decision 3 says.
        assert row["claim_id"] == hashlib.sha256(f"aspects/v1\0{_VCOLL}\0{_VPATH}".encode()).hexdigest()
        assert row["claim_id"] == "b4b893a84a39354adca1bf420b3efe7ebfdad95e7bbb54ec68df6679c3ba8a7b"
        assert self._row(collection="knowledge__other")["claim_id"] != row["claim_id"]
        assert self._row(source_path="/p/y.txt")["claim_id"] != row["claim_id"]
        assert _VPATH not in json.dumps(row)  # the id is a hash; the path never rides along

    def test_claim_digest_is_stable_across_key_order_and_unicode_compatibility_forms(self) -> None:
        import hashlib
        import unicodedata

        a = self._row(payload={"proposed_method": "M", "problem_formulation": "P"})["claim_digest"]
        b = self._row(payload={"problem_formulation": "P", "proposed_method": "M"})["claim_digest"]
        assert a == b  # sort_keys
        text = json.dumps({"problem_formulation": "P", "proposed_method": "M"}, sort_keys=True)
        assert a == hashlib.sha256(unicodedata.normalize("NFKC", text).encode()).hexdigest()
        assert a != self._row(payload={"proposed_method": "N", "problem_formulation": "P"})["claim_digest"]
        # NFKC: the fi ligature (U+FB01) and plain "fi" are one claim. json.dumps must not escape the
        # ligature to ﬁ before the normalisation sees it.
        ligature = self._row(payload={"proposed_method": "ﬁne-tune"})["claim_digest"]
        plain = self._row(payload={"proposed_method": "fine-tune"})["claim_digest"]
        assert ligature == plain

    # ── the legacy row when the verifier says nothing ──────────────────────

    @pytest.mark.parametrize("bound", [True, False], ids=["bound-path", "plain-text-path"])
    def test_a_verifier_that_omits_its_reason_leaves_the_legacy_reason_empty_not_null(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bound: bool,
    ) -> None:
        """Before RDR-189 the failures row read ``result.get("reason", "")``: "" when the verifier gave
        no reason. The host-side bind writes ``reason: None`` for an absent one; the row keeps ``""``."""
        kwargs = {} if bound else {"read": lambda **_kw: "plain text only"}
        fail, allout = _sample(
            tmp_path, monkeypatch, _verdict(verified=False, evidence=[]), **kwargs,
        )
        (legacy,) = _rows(fail)
        assert legacy["operator_verify_reason"] == ""
        assert _rows(allout)[0]["verify_reason"] is None  # the new file never invents a reason

    # ── a truthy verdict that is not a boolean ─────────────────────────────

    @staticmethod
    def _two_records(truthy_second_status: str) -> list:
        return [
            (_VPATH, _record(proposed_method="TRUTHY"), ""),
            ("/p/other.txt", _record(proposed_method=truthy_second_status), ""),
        ]

    @staticmethod
    def _by_claim(other: dict):
        async def verify(claim, evidence, timeout=60.0):
            if "TRUTHY" in claim:
                return {"verified": "yes", "reason": "not a bool", "evidence": [_SUPPORTS_ALPHA]}
            return other

        return verify

    def test_a_truthy_non_boolean_verdict_is_counted_errored_beside_a_verified_sample(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        verify = self._by_claim({"verified": True, "reason": "ok", "evidence": [_SUPPORTS_ALPHA]})
        fail, allout = _sample(tmp_path, monkeypatch, verify, extracted=self._two_records("OTHER"))
        assert sorted((r["status"], r["reason_code"]) for r in _rows(allout)) == [
            ("errored", "malformed_verify_result"), ("verified", "verified"),
        ]
        # A malformed verdict writes the legacy failures row (the outcome table), as it counted as a failure before RDR-189.
        (legacy,) = _rows(fail)
        assert legacy["source_path"] == _VPATH  # the truthy "yes" sample; the verified one wrote none
        # The all-verified line: the errored sample is counted as errored, not verified or unwitnessed.
        assert capsys.readouterr().out.splitlines()[-1] == (
            f"Validation: all 1 sample(s) verified (1 errored). Output: {fail}. "
            f"All outcomes written to {allout}."
        )

    def test_a_truthy_non_boolean_verdict_is_counted_errored_in_the_mixed_summary(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        verify = self._by_claim({"verified": False, "reason": "wrong", "evidence": []})
        fail, allout = _sample(tmp_path, monkeypatch, verify, extracted=self._two_records("OTHER"))
        assert sorted(r["reason_code"] for r in _rows(allout)) == [
            "malformed_verify_result", "verifier_rejected",
        ]
        # Both the disagreement and the malformed verdict write a failures row.
        assert sorted(r["source_path"] for r in _rows(fail)) == ["/p/other.txt", _VPATH]
        assert capsys.readouterr().out.splitlines()[-1] == (
            "Validation: 0 verified, 1 disagreement(s), 0 unverifiable (evidence truncated), "
            "0 unverifiable (no bound witness), 1 errored. "
            f"Failures written to {fail}. All outcomes written to {allout}."
        )


# ── operator_verify timeout scaling (code-review T2 [24110] xwvwx finding) ──


class TestScaledVerifyTimeout:
    """``_scaled_verify_timeout``: 60s base + 1s per 5k evidence chars,
    capped at 300s. A flat 60s under-serves the large-paper validation
    samples the evidence-cap removal (nexus-xwvwx) specifically targets --
    a timeout land silently in 'errored' instead of 'disagreement' /
    'unverifiable', undermining that fix's own goal."""

    def test_zero_evidence_is_the_base(self) -> None:
        from nexus.commands.enrich import _scaled_verify_timeout

        assert _scaled_verify_timeout(0) == 60.0

    def test_scales_one_second_per_five_thousand_chars(self) -> None:
        from nexus.commands.enrich import _scaled_verify_timeout

        assert _scaled_verify_timeout(5_000) == 62.5
        assert _scaled_verify_timeout(25_000) == 72.5

    def test_at_the_evidence_char_cap_ceiling(self) -> None:
        from nexus.commands.enrich import (
            _VALIDATION_EVIDENCE_CHAR_CAP,
            _scaled_verify_timeout,
        )

        # 500_000 chars -> 60 + 250 = 310s, under the 600s cap (rate doubled
        # after critique [24114] S2 measured near-zero margin at 160s).
        assert _scaled_verify_timeout(_VALIDATION_EVIDENCE_CHAR_CAP) == 310.0

    def test_capped_at_six_hundred_seconds(self) -> None:
        from nexus.commands.enrich import _scaled_verify_timeout

        assert _scaled_verify_timeout(10_000_000) == 600.0

    def test_negative_evidence_length_does_not_go_below_base(self) -> None:
        # Defensive: len() never returns negative, but the helper must not
        # produce a timeout below its own base on a malformed input.
        from nexus.commands.enrich import _scaled_verify_timeout

        assert _scaled_verify_timeout(-100) == 60.0


class TestVerifyUsesScaledTimeout:
    """``_verify()`` (the async wrapper ``nx enrich aspects
    --validate-sample`` calls per sample) must pass the SCALED timeout to
    operator_verify, not the old flat 60.0 -- proven end to end through
    the real ``_verify`` coroutine, not just the pure helper above."""

    def test_verify_passes_scaled_timeout_to_operator_verify(self) -> None:
        import asyncio

        from nexus.commands.enrich import _scaled_verify_timeout, _verify

        captured: dict = {}

        async def _fake_operator_verify(*, claim, evidence, timeout):
            captured["timeout"] = timeout
            captured["evidence_len"] = len(evidence)
            return {"verified": True, "reason": "", "citations": []}

        with patch("nexus.mcp.core.operator_verify", _fake_operator_verify):
            evidence = "x" * 200_000
            asyncio.run(_verify('{"claim": "x"}', evidence))

        assert captured["evidence_len"] == 200_000
        assert captured["timeout"] == _scaled_verify_timeout(200_000)
        assert captured["timeout"] > 60.0  # proves it actually scaled, not the old flat value


# ── Group structure ─────────────────────────────────────────────────────────


class TestGroupStructure:
    def test_enrich_is_a_click_group(self) -> None:
        """The post-restructure ``enrich`` is a click group with at
        least the ``bib`` and ``aspects`` subcommands."""
        import click
        assert isinstance(enrich, click.Group)
        cmds = enrich.list_commands(ctx=None)  # type: ignore[arg-type]
        assert "bib" in cmds
        assert "aspects" in cmds

    def test_enrich_help_lists_subcommands(self) -> None:
        runner = CliRunner()
        result = runner.invoke(enrich, ["--help"])
        assert result.exit_code == 0
        assert "bib" in result.output
        assert "aspects" in result.output


# ── Day 2 Operations: list / info / delete ──────────────────────────────────


@pytest.mark.t2_tenant
class TestDay2Ops:
    """RDR-089 §Day 2 Operations: list, info, delete."""

    def test_list_prints_rows_with_population_count(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from nexus.db.t2 import T2Database

        _, db_path, _ = env
        with T2Database(db_path) as db:
            db.document_aspects.upsert(_make_record(
                source_path="/p1.pdf", problem_formulation="P1",
            ))
            db.document_aspects.upsert(_make_record(
                source_path="/p2.pdf",
                problem_formulation=None, proposed_method=None,
            ))

        runner = CliRunner()
        result = runner.invoke(
            enrich, ["list", "knowledge__delos"],
        )
        assert result.exit_code == 0, result.output
        assert "/p1.pdf" in result.output
        assert "/p2.pdf" in result.output
        assert "5/5" in result.output  # p1 fully populated
        assert "3/5" in result.output  # p2 with two None scalars
        assert "2 row(s)" in result.output

    def test_list_empty_collection(self, env) -> None:
        runner = CliRunner()
        result = runner.invoke(
            enrich, ["list", "knowledge__nope"],
        )
        assert result.exit_code == 0
        assert "No aspect rows" in result.output

    def test_list_respects_limit(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from nexus.db.t2 import T2Database

        _, db_path, _ = env
        with T2Database(db_path) as db:
            for i in range(5):
                db.document_aspects.upsert(_make_record(
                    source_path=f"/p{i}.pdf",
                ))

        runner = CliRunner()
        result = runner.invoke(
            enrich, ["list", "knowledge__delos", "--limit", "2"],
        )
        assert result.exit_code == 0
        assert "2 row(s)" in result.output

    def test_info_prints_full_record_json(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import json
        from nexus.db.t2 import T2Database

        _, db_path, _ = env
        with T2Database(db_path) as db:
            db.document_aspects.upsert(_make_record(
                source_path="/p1.pdf",
            ))

        runner = CliRunner()
        result = runner.invoke(
            enrich, ["info", "knowledge__delos", "/p1.pdf"],
        )
        assert result.exit_code == 0, result.output
        parsed = json.loads(result.stdout)
        assert parsed["collection"] == "knowledge__delos"
        assert parsed["source_path"] == "/p1.pdf"
        assert parsed["problem_formulation"] == "P"
        assert parsed["experimental_datasets"] == ["d1"]
        assert parsed["extras"] == {"venue": "V"}
        assert parsed["extractor_name"] == "scholarly-paper-v1"

    def test_list_renders_scheme_column(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """RDR-096 P3.2: ``nx enrich list`` shows the URI scheme as
        a ``[<scheme>]`` prefix on each row so operators can see at
        a glance which reader will dispatch.
        """
        from nexus.aspect_readers import uri_for
        from nexus.db.t2 import T2Database
        from nexus.db.t2.records import AspectRecord

        _, db_path, _ = env
        with T2Database(db_path) as db:
            # knowledge__delos with nx-note:// URI (paper-shape).
            db.document_aspects.upsert(_make_record(
                source_path="/papers/aleph.pdf",
            ))
            # Legacy row with NULL source_uri (mimic backfill skip).
            from datetime import UTC, datetime
            db.document_aspects.upsert(AspectRecord(
                collection="knowledge__delos",
                source_path="/legacy.pdf",
                problem_formulation="P", proposed_method="M",
                experimental_datasets=["d1"], experimental_baselines=["b1"],
                experimental_results="R", extras={"venue": "V"},
                confidence=0.9,
                extracted_at=datetime.now(UTC).isoformat(),
                model_version="claude-haiku-4-5-20251001",
                extractor_name="scholarly-paper-v1",
                source_uri=None,  # legacy / unbackfilled
                doc_id=_doc_id_for("/legacy.pdf"),
            ))

        runner = CliRunner()
        result = runner.invoke(enrich, ["list", "knowledge__delos"])
        assert result.exit_code == 0, result.output
        # nexus-6xp2: post-ocu9.11, upsert auto-derives source_uri via
        # uri_for() when the writer omits it, so the legacy ``[-]``
        # rendering is no longer reachable for knowledge__ rows. Both
        # rows now carry the nx-note scheme.
        assert "[nx-note" in result.output
        # Sanity: the URI scheme matches what uri_for produces.
        assert uri_for("knowledge__delos", "/papers/aleph.pdf").startswith("nx-note://")

    def test_list_filter_by_scheme(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """RDR-096 P3.2: ``--scheme=nx-note`` filters to only nx-note
        URI rows. file:// + legacy entries are excluded.
        """
        from datetime import UTC, datetime
        from nexus.db.t2 import T2Database
        from nexus.db.t2.records import AspectRecord

        _, db_path, _ = env
        with T2Database(db_path) as db:
            # chroma row (knowledge collection).
            db.document_aspects.upsert(_make_record(
                source_path="/papers/aleph.pdf",
            ))
            # file:// row (rdr collection — but use _make_record pattern).
            db.document_aspects.upsert(AspectRecord(
                collection="knowledge__delos",
                source_path="/local.md",
                problem_formulation="P", proposed_method="M",
                experimental_datasets=["d1"], experimental_baselines=["b1"],
                experimental_results="R", extras={"venue": "V"},
                confidence=0.9,
                extracted_at=datetime.now(UTC).isoformat(),
                model_version="claude-haiku-4-5-20251001",
                extractor_name="scholarly-paper-v1",
                source_uri="file:///local.md",
                doc_id=_doc_id_for("/local.md"),
            ))

        runner = CliRunner()
        result = runner.invoke(
            enrich, ["list", "knowledge__delos", "--scheme", "nx-note"],
        )
        assert result.exit_code == 0, result.output
        assert "/papers/aleph.pdf" in result.output
        assert "/local.md" not in result.output
        assert "matching scheme='nx-note'" in result.output

        # Filter by file:// — opposite slice.
        result2 = runner.invoke(
            enrich, ["list", "knowledge__delos", "--scheme", "file"],
        )
        assert result2.exit_code == 0
        assert "/local.md" in result2.output
        assert "/papers/aleph.pdf" not in result2.output
        # nx-note hint on the retired spelling only (RDR-231, nexus-bivz3.15): --scheme chroma now matches
        # only legacy residue, so an empty answer names the scheme to use instead of staying silent. Folded
        # into this test so it shares its tenant (tests/storage_touch_ceiling.toml).
        result3 = runner.invoke(enrich, ["list", "knowledge__delos", "--scheme", "chroma"])
        assert result3.exit_code == 0, result3.output
        assert "--scheme nx-note" in result3.output
        assert "/papers/aleph.pdf" not in result3.output
        assert "--scheme nx-note for notes" not in result.output

    def test_info_includes_source_uri_and_scheme(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """RDR-096 P3.2: ``nx enrich info`` JSON output includes
        ``source_uri`` and ``scheme`` so operators can see which
        reader will dispatch.
        """
        import json
        from nexus.db.t2 import T2Database

        _, db_path, _ = env
        with T2Database(db_path) as db:
            db.document_aspects.upsert(_make_record(
                source_path="/papers/aleph.pdf",
            ))

        runner = CliRunner()
        result = runner.invoke(
            enrich, ["info", "knowledge__delos", "/papers/aleph.pdf"],
        )
        assert result.exit_code == 0, result.output
        parsed = json.loads(result.stdout)
        assert parsed["source_uri"].startswith("nx-note://knowledge__delos/")
        assert parsed["scheme"] == "nx-note"

    def test_info_missing_row_prints_notice(self, env) -> None:
        runner = CliRunner()
        result = runner.invoke(
            enrich, ["info", "knowledge__delos", "/missing.pdf"],
        )
        assert result.exit_code == 0
        assert "No aspect row" in result.output

    def test_delete_removes_row(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from nexus.db.t2 import T2Database

        _, db_path, _ = env
        with T2Database(db_path) as db:
            db.document_aspects.upsert(_make_record(
                source_path="/p1.pdf",
            ))

        runner = CliRunner()
        result = runner.invoke(
            enrich,
            ["delete", "knowledge__delos", "/p1.pdf", "--yes"],
        )
        assert result.exit_code == 0, result.output
        assert "Deleted" in result.output

        with T2Database(db_path) as db:
            assert db.document_aspects.get(
                "knowledge__delos", "/p1.pdf",
            ) is None

    def test_delete_idempotent_on_missing_row(self, env) -> None:
        runner = CliRunner()
        result = runner.invoke(
            enrich,
            ["delete", "knowledge__delos", "/missing.pdf", "--yes"],
        )
        assert result.exit_code == 0
        assert "nothing to delete" in result.output

    def test_delete_requires_confirmation_without_yes(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Without --yes, delete prompts for confirmation. Aborting at
        the prompt leaves the row in place."""
        from nexus.db.t2 import T2Database

        _, db_path, _ = env
        with T2Database(db_path) as db:
            db.document_aspects.upsert(_make_record(
                source_path="/p1.pdf",
            ))

        runner = CliRunner()
        # Send "n\n" to the prompt to abort.
        result = runner.invoke(
            enrich,
            ["delete", "knowledge__delos", "/p1.pdf"],
            input="n\n",
        )
        assert result.exit_code != 0  # click.confirm abort -> non-zero

        with T2Database(db_path) as db:
            assert db.document_aspects.get(
                "knowledge__delos", "/p1.pdf",
            ) is not None


# ── nexus-3foc9: nx enrich delete COLLECTION --all (bulk removal) ────────────


class TestDeleteAll:
    """`nx enrich delete COLLECTION --all`: bulk removal of every aspect
    row in one collection. Dry-run by default; `--no-dry-run --yes` (or
    the confirmation prompt) actually deletes. The cleanup step for a
    collection opted out of `aspects.docs_collections` (nexus-kk4ut),
    whose rows extraction wrote stay behind and fully visible to
    aspect-scoped search/groupby until removed."""

    @staticmethod
    def _seed(db_path: Path, *, collection: str, source_paths: list[str]) -> None:
        from nexus.aspect_readers import uri_for
        from nexus.db.t2 import T2Database
        from nexus.db.t2.records import AspectRecord

        with T2Database(db_path) as db:
            for sp in source_paths:
                db.document_aspects.upsert(AspectRecord(
                    collection=collection,
                    source_path=sp,
                    problem_formulation="P", proposed_method="M",
                    experimental_datasets=["d1"], experimental_baselines=["b1"],
                    experimental_results="R", extras={"venue": "V"},
                    confidence=0.9,
                    extracted_at=datetime.now(UTC).isoformat(),
                    model_version="claude-haiku-4-5-20251001",
                    extractor_name="scholarly-paper-v1",
                    source_uri=uri_for(collection, sp),
                    doc_id=_doc_id_for(sp),
                ))

    # ── argument validation ──────────────────────────────────────────────

    def test_requires_source_path_or_all(self, env) -> None:
        runner = CliRunner()
        result = runner.invoke(enrich, ["delete", "knowledge__delos"])
        assert result.exit_code != 0
        assert "Pass SOURCE_PATH, or --all" in result.output

    def test_rejects_both_source_path_and_all(self, env) -> None:
        runner = CliRunner()
        result = runner.invoke(
            enrich, ["delete", "knowledge__delos", "/p1.pdf", "--all"],
        )
        assert result.exit_code != 0
        assert "not both" in result.output

    # ── dry-run default ──────────────────────────────────────────────────

    @pytest.mark.t2_tenant
    def test_dry_run_reports_count_and_writes_nothing(self, env) -> None:
        from nexus.db.t2 import T2Database

        _, db_path, _ = env
        self._seed(
            db_path, collection="knowledge__delos",
            source_paths=["/p1.pdf", "/p2.pdf", "/p3.pdf"],
        )

        runner = CliRunner()
        result = runner.invoke(enrich, ["delete", "knowledge__delos", "--all"])
        assert result.exit_code == 0, result.output
        assert "3 aspect row(s) in 'knowledge__delos'" in result.output
        assert "dry-run" in result.output.lower()

        with T2Database(db_path) as db:
            assert len(db.document_aspects.list_by_collection("knowledge__delos")) == 3

    # ── actual bulk delete ───────────────────────────────────────────────

    @pytest.mark.t2_tenant
    def test_no_dry_run_removes_every_row_for_collection_only(
        self, env,
    ) -> None:
        """--no-dry-run --yes removes every row of the named collection and
        none of a different collection's rows."""
        from nexus.db.t2 import T2Database

        _, db_path, _ = env
        self._seed(
            db_path, collection="knowledge__delos",
            source_paths=["/p1.pdf", "/p2.pdf"],
        )
        self._seed(
            db_path, collection="knowledge__other",
            source_paths=["/o1.pdf"],
        )

        runner = CliRunner()
        result = runner.invoke(
            enrich,
            ["delete", "knowledge__delos", "--all", "--no-dry-run", "--yes"],
        )
        assert result.exit_code == 0, result.output
        assert "Deleted 2 aspect row(s)" in result.output

        with T2Database(db_path) as db:
            assert db.document_aspects.list_by_collection("knowledge__delos") == []
            assert len(db.document_aspects.list_by_collection("knowledge__other")) == 1

    @pytest.mark.t2_tenant
    def test_no_dry_run_requires_confirmation_without_yes(self, env) -> None:
        from nexus.db.t2 import T2Database

        _, db_path, _ = env
        self._seed(
            db_path, collection="knowledge__delos", source_paths=["/p1.pdf"],
        )

        runner = CliRunner()
        # Send "n\n" to the prompt to abort.
        result = runner.invoke(
            enrich,
            ["delete", "knowledge__delos", "--all", "--no-dry-run"],
            input="n\n",
        )
        assert result.exit_code != 0

        with T2Database(db_path) as db:
            assert len(db.document_aspects.list_by_collection("knowledge__delos")) == 1

    # ── unknown / empty collection ───────────────────────────────────────

    @pytest.mark.t2_tenant
    def test_unknown_collection_refuses(self, env) -> None:
        """A name with zero aspect rows AND zero catalog entries is a
        refusal, not a silent zero-row dry run."""
        runner = CliRunner()
        result = runner.invoke(
            enrich, ["delete", "knowledge__totally-unregistered-xyz", "--all"],
        )
        assert result.exit_code != 0
        assert "No catalog rows in" in result.output

    @pytest.mark.t2_tenant
    def test_known_collection_with_no_aspect_rows_is_a_noop(self, env) -> None:
        """A collection the catalog DOES know (has documents) but with zero
        aspect rows is a no-op, not a refusal -- there is nothing wrong
        with it, just nothing to delete."""
        _, _, cat = env
        _register_entries(cat, ["/untouched.pdf"])

        runner = CliRunner()
        result = runner.invoke(enrich, ["delete", "knowledge__delos", "--all"])
        assert result.exit_code == 0, result.output
        assert "nothing to delete" in result.output


# ── nexus-r0kum (review S2): the CLI batch path applies the same refusal ──────


@pytest.mark.t2_tenant
class TestCliBatchAttribution:
    """`nx enrich aspects <collection>` is the third complete_aspect writer
    (after the worker's row and batch paths). A file-routed record whose
    extractor left source_uri empty takes the catalog entry's source_uri;
    one that still has none is refused, never upserted."""

    def _register_rdr_entries(self, cat: Catalog, source_paths: list[str]) -> None:
        owner = cat.register_owner("rdr", "rdr-curator")
        for sp in source_paths:
            cat.register(
                owner, Path(sp).stem, content_type="rdr",
                physical_collection="rdr__nexus-foo", file_path=sp,
            )

    def test_empty_source_uri_is_attributed_from_the_entry(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import dataclasses as _dc

        _, db_path, cat = env
        self._register_rdr_entries(cat, ["/repo/docs/rdr/RDR-001.md"])

        def fake_extract(content, source_path, collection, **_kw):
            rec = _make_record(source_path=source_path)
            return _dc.replace(rec, collection=collection, source_uri="")  # the r0kum writer shape

        monkeypatch.setattr("nexus.aspect_extractor.extract_aspects", fake_extract)
        result = CliRunner().invoke(
            enrich, ["aspects", "rdr__nexus-foo", "--validate-sample", "0"],
        )
        assert result.exit_code == 0, result.output
        assert "1 extracted" in result.output
        from nexus.db.t2 import T2Database
        with T2Database(db_path) as db:
            rows = db.document_aspects.list_by_collection("rdr__nexus-foo")
        assert len(rows) == 1
        assert rows[0].source_uri, "source_uri must be attributed from the catalog entry"
        assert rows[0].source_uri.startswith("file://")

    def test_unattributable_record_is_refused_not_upserted(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import dataclasses as _dc

        _, db_path, cat = env
        self._register_rdr_entries(cat, ["/repo/docs/rdr/RDR-002.md"])
        monkeypatch.setattr(
            "nexus.aspect_extractor.extract_aspects",
            lambda content, source_path, collection, **_kw: _dc.replace(
                _make_record(source_path=source_path), collection=collection, source_uri="",
            ),
        )
        # Force the refusal branch: the guard is the worker's, imported at the
        # call site, so patching its home module is what the CLI sees.
        monkeypatch.setattr("nexus.aspect_worker._is_unattributable", lambda _r: True)
        result = CliRunner().invoke(
            enrich, ["aspects", "rdr__nexus-foo", "--validate-sample", "0"],
        )
        assert result.exit_code == 0, result.output
        assert "skipped (reason=unattributable_identity)" in result.output
        from nexus.db.t2 import T2Database
        with T2Database(db_path) as db:
            assert db.document_aspects.list_by_collection("rdr__nexus-foo") == []


@pytest.mark.t2_tenant
class TestDocsOptInEnrich:
    """nexus-kk4ut: ``nx enrich aspects`` on an opted-in docs__ collection
    extracts its prose files only, and a collection whose files are all
    non-prose is skipped with a message, never refused as empty."""

    @staticmethod
    def _opt_in(monkeypatch, pattern: str) -> None:
        monkeypatch.setattr(
            "nexus.config.load_config",
            lambda *a, **k: {"aspects": {"docs_collections": [pattern]}},
        )

    def _register(self, cat, files: list[str]) -> None:
        owner = cat.register_owner("optrepo", "repo", repo_hash="feed1234", repo_root="/Users/test/optrepo")
        for f in files:
            cat.register(owner=owner, title=f, content_type="prose",
                         physical_collection="docs__optrepo-feed1234", file_path=f)

    def test_only_prose_files_are_dispatched(self, env, monkeypatch: pytest.MonkeyPatch) -> None:
        from nexus.aspect_readers import ReadOk

        _, _, cat = env
        self._opt_in(monkeypatch, "docs__optrepo-*")
        self._register(cat, ["docs/guide.md", "data/rows.jsonl", "notes.txt"])
        seen: list[str] = []

        def fake_read(uri, t3=None, **_kw):
            seen.append(uri)
            return ReadOk(text="content", metadata={})

        class _FakeT3:
            pass
        monkeypatch.setattr("nexus.mcp_infra.get_t3", lambda: _FakeT3())
        monkeypatch.setattr("nexus.aspect_readers.read_source", fake_read)

        result = CliRunner().invoke(enrich, ["aspects", "docs__optrepo-feed1234", "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "Skipping 1 non-prose document(s)" in result.output
        assert not any("rows.jsonl" in u for u in seen), seen

    def test_a_collection_of_only_non_prose_files_is_not_refused_as_empty(
        self, env, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _, _, cat = env
        self._opt_in(monkeypatch, "docs__optrepo-*")
        self._register(cat, ["data/rows.jsonl", "graph.dot"])
        result = CliRunner().invoke(enrich, ["aspects", "docs__optrepo-feed1234", "--dry-run"])
        assert "Skipping 2 non-prose document(s)" in result.output
        assert "No catalog rows" not in result.output


class TestDocIdLookupSurfacesTransportFailures:
    """nexus-5r2sc.3.10 (critique r2): the catalog doc_id lookup swallowed every
    exception to "", so a catalog blip read as "no doc_id mapped" and the reader
    dropped the document; now a transport failure is raised, the same way the
    manifest lookup raises it, and the reader maps it to ReadFail(transport)."""

    def _lookup_with(self, monkeypatch, exc):
        import httpx

        from nexus.commands import enrich

        class _Cat:
            def resolve_doc_id(self, *a, **k):  # noqa: ANN002, ANN003, ANN202
                raise exc

            def __getattr__(self, name):  # noqa: ANN001, ANN204
                def _boom(*a, **k):  # noqa: ANN002, ANN003, ANN202
                    raise exc
                return _boom

        monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", lambda: _Cat())
        lookup = enrich._build_catalog_doc_id_lookup()
        assert lookup is not None
        return lookup, httpx

    def test_a_transport_failure_is_raised(self, monkeypatch):
        import httpx

        from nexus.aspect_readers import TransportReadFailure

        lookup, _ = self._lookup_with(monkeypatch, httpx.ConnectError("catalog down"))
        with pytest.raises(TransportReadFailure):
            lookup("docs__x", "a.md")

    def test_any_other_failure_still_degrades_to_empty(self, monkeypatch):
        lookup, _ = self._lookup_with(monkeypatch, KeyError("no such column"))
        assert lookup("docs__x", "a.md") == ""


class TestValidationFileSafety:
    """No complete line of anyone's file is lost to the append or the prune (code review of 716b0cc27, B1),
    an unwritable file does not end a run, and the path refusal covers links and case. Helper-level: no tenant."""

    def test_a_file_with_no_newline_keeps_its_content(self, tmp_path: Path) -> None:
        from nexus.commands.enrich import _append_validation_row

        p = tmp_path / "notes.txt"
        p.write_text("my only line, no newline")
        _append_validation_row(p, {"a": 1})
        assert p.read_text() == 'my only line, no newline\n{"a": 1}\n'

    def test_a_complete_row_without_its_newline_is_kept(self, tmp_path: Path) -> None:
        from nexus.commands.enrich import _append_validation_row

        p = tmp_path / "rows.jsonl"
        p.write_text('{"n": 1}\n{"n": 2}')
        _append_validation_row(p, {"a": 1})
        assert p.read_text() == '{"n": 1}\n{"n": 2}\n{"a": 1}\n'

    def test_a_torn_row_after_a_row_is_dropped(self, tmp_path: Path) -> None:
        from nexus.commands.enrich import _append_validation_row

        p = tmp_path / "rows.jsonl"
        p.write_text('{"schema_version": 1, "n": 1}\n{"half": ')
        _append_validation_row(p, {"a": 1})
        assert p.read_text() == '{"schema_version": 1, "n": 1}\n{"a": 1}\n'

    def test_an_unterminated_line_in_a_file_of_non_rows_is_kept(self, tmp_path: Path) -> None:
        from nexus.commands.enrich import _append_validation_row

        p = tmp_path / "log.txt"
        p.write_text("line one\nline two")
        _append_validation_row(p, {"a": 1})
        assert p.read_text() == 'line one\nline two\n{"a": 1}\n'

    def test_a_device_target_is_written_without_a_lock_file(self, tmp_path: Path) -> None:
        from nexus.commands.enrich import _append_validation_row

        _append_validation_row(Path(os.devnull), {"a": 1})
        assert not Path(os.devnull + ".lock").exists()

    def test_an_unwritable_directory_is_logged_not_raised(self, tmp_path: Path) -> None:
        from structlog.testing import capture_logs

        from nexus.commands.enrich import _append_validation_row_logged

        ro = tmp_path / "ro"
        ro.write_text("a file, not a directory: nothing can be created under it, root or not")
        with capture_logs() as logs:
            assert _append_validation_row_logged(ro / "rows.jsonl", {"a": 1}) is False
        assert any(e["event"] == "validation_file_append_failed" for e in logs)

    def test_a_device_target_needs_no_o_nonblock(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Windows has no ``os.O_NONBLOCK``: a non-regular target (NUL) must not raise AttributeError
        past the OSError-only wrapper. Faked for ``enrich`` alone, never on the shared ``os``."""
        from tests._module_seam import delattr_in

        delattr_in(monkeypatch, enrich_mod, "os.O_NONBLOCK")
        assert not hasattr(enrich_mod.os, "O_NONBLOCK") and hasattr(os, "O_NONBLOCK")
        enrich_mod._append_validation_row_logged(Path(os.devnull), {"a": 1})

    def test_the_prune_replacement_is_made_through_open_private(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """mkstemp's file carries the default ACL on Windows and os.chmod does not move a DACL, so the
        replacement of an owner-only file is created through ``open_private`` and keeps the old mode."""
        import nexus._winsec as winsec

        p = tmp_path / "rows.jsonl"
        p.write_text("".join(f'{{"schema_version": 1, "n": {i}}}\n' for i in range(12)))
        p.chmod(0o640)
        made: list[Path] = []
        real = winsec.open_private

        def spy(path, flags, **kw):
            made.append(Path(path))
            assert flags & os.O_EXCL and flags & os.O_CREAT, "the replacement must never open an existing file"
            return real(path, flags, **kw)

        monkeypatch.setattr(winsec, "open_private", spy)
        enrich_mod._prune_validation_file(p, keep=5)
        assert len(made) == 1 and made[0].parent == p.parent and made[0] != p
        assert len(p.read_text().splitlines()) == 5
        assert (p.stat().st_mode & 0o777) == 0o640  # an existing named file keeps its mode
        assert sorted(x.name for x in tmp_path.iterdir()) == ["rows.jsonl", "rows.jsonl.lock"]

    def test_a_failed_prune_replace_leaves_no_temp_file_and_the_original_whole(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from tests._module_seam import setattr_in

        p = tmp_path / "rows.jsonl"
        body = "".join(f'{{"schema_version": 1, "n": {i}}}\n' for i in range(12))
        p.write_text(body)

        def refuse(_src, _dst):
            raise OSError("replace refused")

        setattr_in(monkeypatch, enrich_mod, "os.replace", refuse)
        with pytest.raises(OSError, match="replace refused"):
            enrich_mod._prune_validation_file(p, keep=5)
        assert p.read_text() == body
        assert sorted(x.name for x in tmp_path.iterdir()) == ["rows.jsonl", "rows.jsonl.lock"]

    def test_prune_leaves_a_file_of_non_rows_alone(self, tmp_path: Path) -> None:
        from nexus.commands.enrich import _prune_validation_file

        p = tmp_path / "log.txt"
        body = "".join(f"line {i}\n" for i in range(12))
        p.write_text(body)
        _prune_validation_file(p, keep=5)
        assert p.read_text() == body

    def test_prune_counts_a_complete_unterminated_row(self, tmp_path: Path) -> None:
        from nexus.commands.enrich import _prune_validation_file

        p = tmp_path / "rows.jsonl"
        row = '{{"schema_version": 1, "n": {}}}'
        p.write_text("".join(row.format(i) + "\n" for i in range(4)) + row.format(4))
        _prune_validation_file(p, keep=2)
        assert p.read_text() == row.format(3) + "\n" + row.format(4) + "\n"

    def test_names_differing_only_in_case_are_refused(self, tmp_path: Path) -> None:
        import click

        from nexus.commands.enrich import _validation_paths

        with pytest.raises(click.UsageError):
            _validation_paths(str(tmp_path / "Foo.jsonl"), str(tmp_path / "foo.jsonl"))

    def test_a_hard_link_to_the_other_file_is_refused(self, tmp_path: Path) -> None:
        import click

        from nexus.commands.enrich import _validation_paths

        a = tmp_path / "a.jsonl"
        a.write_text("")
        (tmp_path / "sub").mkdir()
        b = tmp_path / "sub" / "b.jsonl"
        os.link(a, b)
        with pytest.raises(click.UsageError):
            _validation_paths(str(a), str(b))

    def test_chunks_that_do_not_join_the_evidence_bind_nothing_and_are_logged(self) -> None:
        from structlog.testing import capture_logs

        from nexus.commands.enrich import _window_records

        with capture_logs() as logs:
            out = _window_records([("a" * 64, "one"), ("b" * 64, "two")], "one\n\nTWO", 1000, tumbler="1.1.1", collection="c")
        assert out is None
        assert any(e["event"] == "validate_sample_chunks_do_not_join_evidence" for e in logs)

    def test_prune_leaves_a_one_line_file_without_a_newline_alone(self, tmp_path: Path) -> None:
        from nexus.commands.enrich import _prune_validation_file

        p = tmp_path / "notes.txt"
        p.write_text("precious notes no newline")
        _prune_validation_file(p, keep=5)
        assert p.read_text() == "precious notes no newline"

    def test_an_unterminated_text_line_after_a_row_is_kept_on_append(self, tmp_path: Path) -> None:
        from nexus.commands.enrich import _append_validation_row

        p = tmp_path / "events.jsonl"
        p.write_text('{"schema_version": 1, "a": 1}\nERROR something')
        _append_validation_row(p, {"b": 2})
        assert p.read_text() == '{"schema_version": 1, "a": 1}\nERROR something\n{"b": 2}\n'

    def test_prune_leaves_a_users_own_jsonl_alone(self, tmp_path: Path) -> None:
        from nexus.commands.enrich import _prune_validation_file

        p = tmp_path / "events.jsonl"
        body = "".join(f'{{"event": {i}}}\n' for i in range(12))
        p.write_text(body)
        _prune_validation_file(p, keep=5)
        assert p.read_text() == body

    def test_a_fifo_without_a_reader_fails_fast_and_is_logged(self, tmp_path: Path) -> None:
        from structlog.testing import capture_logs

        from nexus.commands.enrich import _append_validation_row_logged

        fifo = tmp_path / "pipe"
        os.mkfifo(fifo)
        with capture_logs() as logs:
            _append_validation_row_logged(fifo, {"a": 1})
        assert any(e["event"] == "validation_file_append_failed" for e in logs)

    def test_a_lone_surrogate_in_a_claim_or_path_yields_ids_not_an_error(self) -> None:
        from nexus.commands.enrich import _all_outcomes_row

        row = _all_outcomes_row(
            reason_code="verifier_rejected", collection="c", source_path="doc\udcff.md", tumbler=None,
            claim_payload={"a": "x\ud800y"}, result={"verified": False, "reason": "", "evidence": []},
            window=(False, 0, 0),
            identity_trusted=False, trace=True, timestamp="2026-11-01T00:00:00Z",
        )
        assert len(row["claim_id"]) == 64 and len(row["claim_digest"]) == 64
