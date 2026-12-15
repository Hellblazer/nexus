# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""RDR-086 Phase 5: ``nx doc cite`` authoring CLI.

Closes Gap 6 (no one-shot "cite this claim" command). Composes
``search(structured=True)`` with the ``chunk_text_hash`` field surfaced
in Phase 3, emits a ready-to-paste ``[excerpt](chash:<hex>)`` markdown
link, and provides a ``--json`` schema for pipeline scripting.

Exit contract (RDR §Phase 5 Failure Modes):
  * 0 — cite emitted (JSON threshold_met flag reflects --min-similarity)
  * 1 — top result above --min-similarity; warning on stderr, stdout empty
        (JSON still returns candidates with threshold_met=false)
  * 2 — the store holds no chunks, the collection has no indexed content,
        or the resolver cannot open
"""
from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from tests.conftest import make_vector_test_client


def _parse_json_payload(stdout: str) -> dict:
    """JSON-load `stdout`, tolerating leading structlog warning lines.

    Under CliRunner in CI, stderr is merged into stdout. Process-scoped
    one-shot WARNINGs (e.g. ``_chash_fallback_warned``,
    ``migrate_document_aspects_pk_skip_no_catalog``) can fire on the
    first test that triggers them — and that test is order-dependent,
    so robust JSON-parsing here is cheaper than chasing every new
    one-shot through pre-consumption.

    Strategy: find the first ``{`` (the JSON payload always starts with
    an object) and ``raw_decode`` from there. ``raw_decode`` parses the
    first JSON value and ignores any trailing text, so a structlog/warning
    line landing AFTER the payload (stderr merged into stdout under
    CliRunner) no longer raises 'Extra data' (nexus-xdt7o); leading lines
    are skipped by the ``find('{')`` offset.
    """
    idx = stdout.find("{")
    if idx == -1:
        # No JSON object — let json.loads raise the standard error.
        return json.loads(stdout)
    obj, _end = json.JSONDecoder().raw_decode(stdout[idx:])
    return obj


def test_parse_json_payload_tolerates_surrounding_log_lines() -> None:
    """nexus-xdt7o: a log line BEFORE and AFTER the JSON payload must both be
    tolerated. The pre-fix helper json.loads'd from the first '{' to EOF, so a
    trailing structlog/warning line raised 'Extra data'."""
    payload = (
        "2026-01-01 warning event='leading_one_shot' level='warning'\n"
        '{"results": [1, 2, 3], "ok": true}\n'
        "2026-01-01 warning event='trailing_one_shot' level='warning'\n"
    )
    assert _parse_json_payload(payload) == {"results": [1, 2, 3], "ok": True}


# ── In-file fake chash index ─────────────────────────────────────────────────


class _FakeChashIndex:
    """In-file stand-in for the chash-index interface ``nx doc cite``
    consumes: ``is_empty`` (the fresh-install short-circuit) and
    ``lookup`` (via ``Catalog.resolve_chash`` for excerpts), plus
    ``close``. The SQLite ChashIndex was deleted with the 7.0.0 wave
    (nexus-i711w); the HTTP twin's wire contract is pinned in
    tests/db/test_http_chash_index.py."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], str] = {}

    def upsert(self, *, chash: str, collection: str) -> None:
        self.rows[(chash, collection)] = "2026-01-01T00:00:00+00:00"

    def lookup(self, chash: str) -> list[dict[str, str]]:
        return [
            {"collection": coll, "created_at": ts}
            for (ch, coll), ts in self.rows.items()
            if ch == chash
        ]

    def is_empty(self) -> bool:
        return not self.rows

    def close(self) -> None:
        pass


class _SpanResolvingCatalog:
    """resolve_chash shim honouring the INJECTED t3 + chash_index.

    nexus-i711w terminal deletion: the local ``Catalog.resolve_chash``
    (a delegating shell over ``catalog_spans.resolve_chash_globally``)
    died with the local Catalog; the cite command still calls
    ``cat.resolve_chash(chash, t3, chash_index)`` on whatever
    ``_phase4_catalog_t3_chash()`` hands back, and the service client
    ignores the injected collaborators — so these seeded-resolver tests
    keep the injected shape via the surviving resolution function.
    """

    def resolve_chash(self, chash, t3=None, chash_index=None, *,
                      prefer_collection=None):
        from nexus.catalog.catalog_spans import resolve_chash_globally
        return resolve_chash_globally(
            chash, t3, chash_index, prefer_collection=prefer_collection,
        )


# ── Fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture
def cite_env():
    """Resolver shim + T3 + fake chash index with one resolvable chunk."""
    cat = _SpanResolvingCatalog()

    t3 = make_vector_test_client()
    chash_hex = "c" * 64
    col = t3.get_or_create_collection("knowledge__cite")
    col.add(
        ids=["doc:0:chunk:0"],
        documents=["Orange foxes are clever and patient."],
        metadatas=[{"chunk_text_hash": chash_hex, "source_path": "p.pdf"}],
    )

    chash_index = _FakeChashIndex()
    chash_index.upsert(
        chash=chash_hex, collection="knowledge__cite",
    )
    yield cat, t3, chash_index, chash_hex
    chash_index.close()


# ── 5.1: cite emits markdown ─────────────────────────────────────────────────


class TestCiteEmitsMarkdownLink:
    def test_cite_emits_markdown_link_on_match(self, cite_env):
        from nexus.commands.doc import cite_cmd

        cat, t3, chash_index, chash = cite_env

        def _fake_search(**kwargs):
            return {
                "ids": ["doc:0:chunk:0"],
                "tumblers": [""],
                "distances": [0.12],
                "collections": ["knowledge__cite"],
                "chunk_text_hash": [chash],
            }

        with patch(
            "nexus.commands.doc._phase4_catalog_t3_chash",
            return_value=(cat, t3, chash_index),
        ), patch("nexus.commands.doc._phase5_search", _fake_search):
            runner = CliRunner()
            result = runner.invoke(
                cite_cmd, ["orange foxes", "--against", "knowledge__cite"],
            )

        assert result.exit_code == 0, result.output
        # Markdown link shape: [excerpt](chash:<hex>)
        assert "](chash:" in result.output
        assert chash in result.output


# ── 5.2: --min-similarity gate ───────────────────────────────────────────────


class TestCiteMinSimilarityGate:
    def test_above_threshold_exits_1_stdout_empty(self, cite_env):
        from nexus.commands.doc import cite_cmd

        cat, t3, chash_index, chash = cite_env

        # Distance far above the default threshold.
        def _fake_search(**kwargs):
            return {
                "ids": ["doc:0:chunk:0"],
                "tumblers": [""],
                "distances": [0.99],  # very poor match
                "collections": ["knowledge__cite"],
                "chunk_text_hash": [chash],
            }

        with patch(
            "nexus.commands.doc._phase4_catalog_t3_chash",
            return_value=(cat, t3, chash_index),
        ), patch("nexus.commands.doc._phase5_search", _fake_search):
            runner = CliRunner()
            result = runner.invoke(
                cite_cmd,
                [
                    "orange foxes", "--against", "knowledge__cite",
                    "--min-similarity", "0.30",
                ],
            )

        assert result.exit_code == 1, result.output
        # stdout should be empty for the markdown path — use separate stderr.
        # Click's CliRunner folds both; check the "above threshold" message.
        assert "threshold" in result.output.lower() or "above" in result.output.lower()


# ── 5.3: --json schema ──────────────────────────────────────────────────────


class TestCiteJsonSchema:
    def test_json_schema_matches_spec(self, cite_env):
        from nexus.commands.doc import cite_cmd

        cat, t3, chash_index, chash = cite_env

        def _fake_search(**kwargs):
            return {
                "ids": ["doc:0:chunk:0"],
                "tumblers": [""],
                "distances": [0.12],
                "collections": ["knowledge__cite"],
                "chunk_text_hash": [chash],
            }

        with patch(
            "nexus.commands.doc._phase4_catalog_t3_chash",
            return_value=(cat, t3, chash_index),
        ), patch("nexus.commands.doc._phase5_search", _fake_search):
            runner = CliRunner()
            result = runner.invoke(
                cite_cmd,
                ["orange foxes", "--against", "knowledge__cite", "--json"],
            )

        assert result.exit_code == 0, result.output
        payload = _parse_json_payload(result.stdout)
        assert "candidates" in payload
        assert "query" in payload
        assert "threshold_met" in payload
        assert len(payload["candidates"]) >= 1
        cand = payload["candidates"][0]
        for key in ("chash", "distance", "collection", "chunk_excerpt", "markdown_link"):
            assert key in cand, f"missing key {key!r} in candidate"
        assert cand["chash"] == chash
        assert cand["markdown_link"].endswith(f"](chash:{chash})")


# ── 5.4: empty-index short-circuit ──────────────────────────────────────────


class TestCiteEmptyIndexShortCircuit:
    def test_empty_chash_index_exits_2_with_actionable_message(self):
        from nexus.commands.doc import cite_cmd

        cat = _SpanResolvingCatalog()
        # Empty chash index (no rows) — is_empty() True trips the exit-2
        # fresh-install short-circuit.
        chash_index = _FakeChashIndex()
        t3 = make_vector_test_client()
        try:
            with patch(
                "nexus.commands.doc._phase4_catalog_t3_chash",
                return_value=(cat, t3, chash_index),
            ):
                runner = CliRunner()
                result = runner.invoke(
                    cite_cmd,
                    ["any claim", "--against", "knowledge__nope"],
                )
            assert result.exit_code == 2, result.output
            assert "index content first" in result.output
            assert "backfill-hash" not in result.output  # the verb is deleted (RDR-223 P3 follow-up)
        finally:
            chash_index.close()


# ── 5.5: tied candidates note ───────────────────────────────────────────────


class TestCiteTiedCandidatesNote:
    def test_tied_candidates_within_0_01_emit_note(self, cite_env):
        from nexus.commands.doc import cite_cmd

        cat, t3, chash_index, _ = cite_env
        c1, c2 = "a" * 64, "b" * 64

        # Register a second row so the empty-index guard passes.
        chash_index.upsert(
            chash=c1, collection="knowledge__cite",
        )
        chash_index.upsert(
            chash=c2, collection="knowledge__cite",
        )

        def _fake_search(**kwargs):
            return {
                "ids": ["id-a", "id-b"],
                "tumblers": ["", ""],
                "distances": [0.200, 0.205],  # within 0.01
                "collections": ["knowledge__cite"],
                "chunk_text_hash": [c1, c2],
            }

        with patch(
            "nexus.commands.doc._phase4_catalog_t3_chash",
            return_value=(cat, t3, chash_index),
        ), patch("nexus.commands.doc._phase5_search", _fake_search):
            runner = CliRunner()
            result = runner.invoke(
                cite_cmd,
                ["claim", "--against", "knowledge__cite", "--limit", "5"],
            )

        assert result.exit_code == 0, result.output
        assert "tied" in result.output.lower()

    def test_tied_candidates_json_returns_all(self, cite_env):
        from nexus.commands.doc import cite_cmd
        import nexus.catalog.catalog_spans as _spans

        # nexus-8g79.* fix: the chash-fallback warning is one-shot
        # per process and lands on stderr; when CliRunner merges
        # stderr -> stdout in CI, the warning prefixes the JSON
        # payload. Pre-consume the one-shot here so the warning has
        # already fired before this test's JSON assertion runs,
        # regardless of pytest collection order.
        _spans._chash_fallback_warned = True

        cat, t3, chash_index, _ = cite_env
        c1, c2 = "a" * 64, "b" * 64
        chash_index.upsert(
            chash=c1, collection="knowledge__cite",
        )
        chash_index.upsert(
            chash=c2, collection="knowledge__cite",
        )

        def _fake_search(**kwargs):
            return {
                "ids": ["id-a", "id-b"],
                "tumblers": ["", ""],
                "distances": [0.200, 0.205],
                "collections": ["knowledge__cite"],
                "chunk_text_hash": [c1, c2],
            }

        with patch(
            "nexus.commands.doc._phase4_catalog_t3_chash",
            return_value=(cat, t3, chash_index),
        ), patch("nexus.commands.doc._phase5_search", _fake_search):
            runner = CliRunner()
            result = runner.invoke(
                cite_cmd,
                [
                    "claim", "--against", "knowledge__cite",
                    "--limit", "5", "--json",
                ],
            )

        assert result.exit_code == 0, result.output
        payload = _parse_json_payload(result.stdout)
        assert len(payload["candidates"]) == 2
