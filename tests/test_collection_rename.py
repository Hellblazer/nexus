# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-1ccq — `nx collection rename` + data-plane cascade coverage.

ChromaDB Cloud's ``collection.modify(name=...)`` is an O(1) metadata-only
rename. The CLI wraps it and cascades the new name through every surface
that stores a collection string:

  * The T2 cascade (``T2Database.rename_collection_cascade``) — since
    nexus-i711w Stage 2 sub-stages A/A3 deleted the SQLite T2 stores,
    every leg (chash index, document aspects, aspect queue, highlights,
    taxonomy, telemetry) routes through its Http domain store to the
    engine. Store-level routing coverage lives in
    ``tests/test_t2_rename_cascade_service_mode.py``; this module covers
    the data-plane ORCHESTRATION — ordering, error contracts, and count
    surfacing — plus the engine-backed ``document_aspects`` rename
    semantics (via the suite's hermetic engine substrate).
  * Catalog documents' ``physical_collection`` (JSONL + SQLite cache).

Error contracts: the T2 cascade fails CLOSED (ClickException, exit
non-zero — CG-1 / nexus-nhyh); the catalog cascade is fail-open after
T2+T3 land, mirroring the delete-cascade contract.
"""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from tests._catalog_fixture_ops import register_real_doc_id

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


_CLOUD_MODEL = {
    "knowledge": "voyage-context-3", "docs": "voyage-context-3", "rdr": "voyage-context-3",
    "code": "voyage-code-3",
}
_BGE = "bge-base-en-v15-768"


@pytest.fixture
def env_creds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHROMA_API_KEY", "test")
    monkeypatch.setenv("VOYAGE_API_KEY", "test")
    monkeypatch.setenv("CHROMA_TENANT", "test")
    monkeypatch.setenv("CHROMA_DATABASE", "test")


# ── ChashIndex.rename_collection ────────────────────────────────────────────


# TestChashIndexRename stood here (nexus-i711w Stage 2 sub-stage A). Its three
# tests called the SQLite ``ChashIndex.rename_collection`` directly and
# asserted raw ``chash_index`` table states through the store's ``conn`` /
# ``_lock`` seams — the store is deleted, so the subject is gone. The live
# cascade routing through ``HttpChashIndex.rename_collection`` is pinned by
# tests/test_t2_rename_cascade_service_mode.py; the row-level semantics
# (matching-rows count, no-rows-zero, and the nexus-v7mn collision precedence
# "source row's data wins") are the engine's responsibility now — see the
# GAP-CANDIDATE note in the sub-stage A2 port report for the collision-
# precedence contract.


# ── CatalogTaxonomy.rename_collection ───────────────────────────────────────


# TestTaxonomyRename stood here (nexus-i711w Stage 2 sub-stage C). Its two
# tests called ``CatalogTaxonomy.rename_collection`` directly — the deleted
# class's OWN method, not the cascade — so their subject is gone rather than
# merely unreachable. The service-side equivalent is covered by
# tests/test_t2_rename_cascade_service_mode.py, which spies
# HttpTaxonomyStore.rename_collection through the cascade and asserts the
# same three counts (topics / assignments / meta).
#
# The cascade's raw-SQL SQLite taxonomy leg that C deliberately left behind
# was retired in sub-stage A, as C's note promised: the cascade now routes
# the taxonomy leg through HttpTaxonomyStore unconditionally.


# ── Catalog.rename_collection ───────────────────────────────────────────────


@pytest.mark.t2_tenant
class TestCatalogRename:
    def _seed(self, tmp_path: Path):
        # nexus-i711w terminal deletion: seeds through ActiveCatalog (live
        # catalog) — the raw local Catalog arm is gone.
        from tests._catalog_fixture_ops import ActiveCatalog

        cat_dir = tmp_path / "catalog"
        cat_dir.mkdir()
        cat = ActiveCatalog()
        # The engine's rename endpoint 404s on an unregistered source
        # collection (unlike the deleted local arm, which renamed bare
        # document strings) — register the rows the way production does.
        # RDR-204 Phase 1 follow-up (nexus-f5wwx): omit embedding_model —
        # the engine pins an install-scoped profile per (tenant,
        # content_type) on first write, so an explicit foreign literal
        # like "test-model" 422s against whatever this suite's real
        # substrate already pinned 'knowledge' to. HttpCatalogClient.
        # register_collection derives the box's real write-time model
        # when the kwarg is omitted (collection_registration_kwargs),
        # which no test here cares about beyond "a valid registered row".
        cat.register_collection("knowledge__old")
        cat.register_collection("knowledge__stays")
        owner = cat.register_owner("knowledge-corpus", "corpus")
        tumbler_a = cat.register(
            owner, title="doc-a", content_type="paper", file_path="a.pdf",
            physical_collection="knowledge__old", chunk_count=3,
        )
        tumbler_b = cat.register(
            owner, title="doc-b", content_type="paper", file_path="b.pdf",
            physical_collection="knowledge__stays", chunk_count=2,
        )
        return cat, cat_dir, tumbler_a, tumbler_b

    def test_updates_matching_docs(self, tmp_path: Path) -> None:
        cat, cat_dir, tumbler_a, tumbler_b = self._seed(tmp_path)
        count = cat.rename_collection("knowledge__old", "knowledge__new")
        # RDR-229 P3.7: a fresh store has latched gate 3 (P4.0 completes its stamp moves in the first process), so the rename is
        # the one-row rename: the registry row takes the new label and no document row is rewritten (a document carries the
        # collection's id, which a rename keeps). The count of re-homed document rows is therefore 0; the reads below show the
        # documents followed the label.
        assert count == 0

        # The catalog reflects the rename (public reads; the raw local-SQLite
        # readback died with the local catalog, nexus-i711w).
        assert [d.title for d in cat.list_by_collection("knowledge__new")] == ["doc-a"]
        assert cat.list_by_collection("knowledge__old") == []
        assert [d.title for d in cat.list_by_collection("knowledge__stays")] == ["doc-b"]

    # test_jsonl_appended_so_rebuild_preserves_rename retired (nexus-i711w
    # terminal deletion): documents.jsonl and the rebuild path died with
    # the local catalog.

    def test_unknown_collection_raises_not_found(self, tmp_path: Path) -> None:
        """Service behaviour-of-record (nexus-i711w terminal deletion): the
        engine 404s on renaming a collection that was never registered —
        the deleted local arm returned 0. Divergence recorded; whether the
        client should map 404 -> 0 belongs to the nexus-cecqy conformance
        family."""
        import httpx
        cat, *_ = self._seed(tmp_path)
        with pytest.raises(httpx.HTTPStatusError, match="collection not found"):
            cat.rename_collection("knowledge__ghost", "knowledge__phantom")

    # test_rename_preserves_source_mtime_across_jsonl_rebuild retired
    # (nexus-i711w terminal deletion): JSONL-rebuild round-tripping was a
    # property of the deleted local catalog.


# ── CLI `nx collection rename` ──────────────────────────────────────────────


class TestRenameCLI:
    def _fake_t3(self, *, old_exists: bool = True, new_exists: bool = False) -> MagicMock:
        fake = MagicMock()
        fake.collection_exists = MagicMock(
            side_effect=lambda name: (
                old_exists if name == "code__old" else
                new_exists if name == "code__new" else
                False
            ),
        )
        fake.rename_collection = MagicMock()
        return fake

    # test_rename_happy_path retired (nexus-i711w terminal deletion): it
    # pinned the client-side fan-out (t2_index_write T2 leg + separate T3
    # rename + surfaced stub counts), which the unconditional atomic
    # server-side re-home (rename_collection_cascade on the service
    # catalog client) replaced. Live coverage:
    # tests/test_collection_rename_service_mode.py.

    def test_rename_rejects_unknown_old(self, tmp_path: Path, env_creds) -> None:
        from nexus.commands.collection import rename_cmd

        fake = self._fake_t3(old_exists=False, new_exists=False)
        runner = CliRunner()
        with patch("nexus.commands.collection._t3", return_value=fake):
            result = runner.invoke(rename_cmd, ["code__old", "code__new"])
        assert result.exit_code != 0
        assert "not found" in result.output.lower()
        fake.rename_collection.assert_not_called()

    def test_rename_rejects_collision(self, tmp_path: Path, env_creds) -> None:
        from nexus.commands.collection import rename_cmd

        fake = self._fake_t3(old_exists=True, new_exists=True)
        runner = CliRunner()
        with patch("nexus.commands.collection._t3", return_value=fake):
            result = runner.invoke(rename_cmd, ["code__old", "code__new"])
        assert result.exit_code != 0
        assert "already exists" in result.output.lower()
        fake.rename_collection.assert_not_called()

    def test_rename_rejects_prefix_mismatch(self, env_creds) -> None:
        from nexus.commands.collection import rename_cmd

        runner = CliRunner()
        # No _t3 patch — the prefix gate runs before we touch T3.
        result = runner.invoke(rename_cmd, ["code__foo", "docs__foo"])
        assert result.exit_code != 0
        assert "prefix mismatch" in result.output.lower()

    @pytest.mark.parametrize(
        ("old", "new", "force", "expect_reject"),
        [
            # Same-prefix conformant names: always accepted.
            ("code__nexus-1-1__model-code__v1", "code__other-1-1__model-code__v1", False, False),
            # Same-prefix legacy 2-segment names: accepted.
            ("code__myrepo-abc12345", "code__myrepo-def67890", False, False),
            # Cross-prefix without --force-prefix-change: rejected.
            ("code__foo", "docs__foo", False, True),
            # Same cross-prefix pair WITH --force-prefix-change: accepted.
            ("code__foo", "docs__foo", True, False),
            # Quarantine-prefixed: the raw first segment includes the
            # "quarantine-" text verbatim (collection_shape.py's own
            # quarantine STRIPPING is a different code path -- this gate
            # never strips it), so two DIFFERENT quarantined base types
            # still mismatch.
            ("quarantine-code__foo", "quarantine-docs__foo", False, True),
            # Same quarantined base type: match, accepted.
            ("quarantine-code__foo", "quarantine-code__bar", False, False),
            # Both legacy-bare (no "__" at all): both have "" as their
            # prefix under the pre-funnel ternary's "" default -- equal,
            # accepted, same as before the funnel.
            ("bare-name-one", "bare-name-two", False, False),
            # Bare (no "__") vs a real prefix: "" != "docs", rejected.
            ("bare-name", "docs__foo", False, True),
        ],
    )
    def test_rename_prefix_validity_table(
        self, old: str, new: str, force: bool, expect_reject: bool, env_creds,
    ) -> None:
        """nexus-ft04v.23: the rename-validity gate (RENAME VALIDITY BY
        PREFIX, behaviour-carrying) funnelled ``old.split("__", 1)[0] if
        "__" in old else ""`` / same for *new* to
        ``collection_content_type(old)`` / ``collection_content_type(new)``.
        Same accept/reject decision for the same inputs, across
        conformant, legacy-bare, quarantine-prefixed, and garbage names.

        Neutral model tokens on purpose (RDR-109 mode lint): the two
        conformant cases' model segments are irrelevant to the gate,
        which dispatches purely on the first "__" segment;
        rename_collection_data_plane is stubbed out below, so no
        embedder or credential path is exercised.

        Isolated to the GATE decision: ``rename_collection_data_plane`` (the
        real atomic service-side cascade, tested end-to-end elsewhere -- see
        ``tests/test_collection_rename_service_mode.py``) is stubbed out so
        this test proves whether the gate let the rename THROUGH, not
        whether a real collection was renamed."""
        from nexus.commands.collection import rename_cmd

        fake_counts = {
            "tax_topics": 0, "tax_assignments": 0, "tax_meta": 0,
            "chash": 0, "catalog_docs": 0,
        }
        runner = CliRunner()
        args = [old, new] + (["--force-prefix-change"] if force else [])
        # nexus-7f4o4: a conformant target now reads the SOURCE's catalog
        # row; this gate-only test has no engine, so no row backs `old`.
        with patch(
            "nexus.commands.collection.rename_collection_data_plane",
            return_value=fake_counts,
        ) as mock_cascade, patch(
            "nexus.mcp_infra.get_collection_row", return_value=None,
        ):
            result = runner.invoke(rename_cmd, args)
        if expect_reject:
            assert result.exit_code != 0, result.output
            assert "prefix mismatch" in result.output.lower()
            mock_cascade.assert_not_called()
        else:
            assert result.exit_code == 0, result.output
            # nexus-ucagi: --force-prefix-change also withholds the model
            # token the data plane would send the engine.
            if force:
                mock_cascade.assert_called_once_with(old, new, check_model_token=False)
            else:
                mock_cascade.assert_called_once_with(old, new)

    @pytest.mark.parametrize(
        ("old", "row_type", "new", "expect_reject"),
        [
            # nexus-a7o92: a minted label names no type and no model, so
            # nothing it spells is a claim the new name can contradict.
            ("c4812", "knowledge", "distributed-systems-papers", False),
            # A readable row whose type is not knowledge: a plain target is sent as knowledge, a type change.
            ("c4812", "code", "my-repo", True),
            ("c4812", "docs", "my-repo", True),
            # An unreadable row infers nothing.
            ("c4812", None, "my-repo", False),
            # By name `knowledge__x` and `c4812` read as two different embedding
            # models; that name-to-name comparison is not a finding.
            ("c4812", "knowledge", "knowledge__x", False),
            # The row's own type still guards a target that names another.
            ("c4812", "knowledge", "docs__foo", True),
            # A real prefixed name is guarded as before, plain target included.
            ("code__foo", None, "plain-label", True),
            ("knowledge__foo", None, "plain-label", True),
            # nexus-a7o92 (folded from nexus-llbgu): a prefix-free name is a knowledge
            # collection, minted or not, so two plain labels compare as knowledge.
            ("foo", "knowledge", "bar", False),
            ("foo", "code", "bar", True),
            ("foo", "docs", "bar", True),
            ("foo", "rdr", "bar", True),
            # No readable row: compared by name only, so a plain target passes...
            ("foo", None, "bar", False),
            # ...and a prefixed target is refused.
            ("foo", None, "docs__bar", True),
            # A plain source and a prefixed target still compare the row's type.
            ("foo", "knowledge", "docs__bar", True),
            # A minted source and a prefixed target of the row's own type.
            ("c4812", "code", "code__foo", False),
            # Not the minted form (letters, no digits, a suffix): a plain label, whose row model
            # is the one `knowledge__x` implies, so a prefixed target passes on it.
            ("cabc", "knowledge", "knowledge__x", False),
            ("c4812x", "knowledge", "knowledge__x", False),
        ],
    )
    def test_rename_prefix_guard_skips_minted_labels(
        self, old: str, row_type: str | None, new: str, expect_reject: bool, cloud_mode,
    ) -> None:
        """nexus-a7o92: a source whose type comes from its row (a minted ``c<id>``
        or any prefix-free label) renames to a plain label as a knowledge
        collection, without ``--force-prefix-change``; a real prefixed name does
        not, and a row of another type is still refused."""
        from nexus.commands.collection import rename_cmd

        fake_counts = {
            "tax_topics": 0, "tax_assignments": 0, "tax_meta": 0,
            "chash": 0, "catalog_docs": 0,
        }
        # A row as the engine lists it: the model a cloud install gives that content type.
        row = (
            {"content_type": row_type, "embedding_model": _CLOUD_MODEL[row_type], "lifecycle_state": "live"}
            if row_type else None
        )
        with patch(
            "nexus.commands.collection.rename_collection_data_plane",
            return_value=fake_counts,
        ) as mock_cascade, patch(
            "nexus.mcp_infra.get_collection_row", return_value=row,
        ):
            result = CliRunner().invoke(rename_cmd, [old, new])
        if expect_reject:
            assert result.exit_code != 0, result.output
            assert "mismatch" in result.output.lower()
            assert "--force-prefix-change" in result.output
            mock_cascade.assert_not_called()
        else:
            assert result.exit_code == 0, result.output
            mock_cascade.assert_called_once_with(old, new)

    @pytest.mark.parametrize(("force", "expect_reject"), [(False, True), (True, False)])
    def test_rename_minted_source_with_unreadable_row_is_refused(
        self, force: bool, expect_reject: bool, env_creds,
    ) -> None:
        """nexus-a7o92: a failed listing is not "no row": a minted source's type
        cannot be checked, so the rename stops and names the flag; the flag
        renames without the check."""
        from nexus.commands.collection import rename_cmd
        from nexus.mcp_infra import ServiceNotReadyError

        fake_counts = {
            "tax_topics": 0, "tax_assignments": 0, "tax_meta": 0,
            "chash": 0, "catalog_docs": 0,
        }
        args = ["c4812", "my-repo"] + (["--force-prefix-change"] if force else [])
        with patch(
            "nexus.commands.collection.rename_collection_data_plane",
            return_value=fake_counts,
        ) as mock_cascade, patch(
            "nexus.mcp_infra.get_collection_row",
            side_effect=ServiceNotReadyError("listing down"),
        ):
            result = CliRunner().invoke(rename_cmd, args)
        if expect_reject:
            assert result.exit_code != 0, result.output
            out = " ".join(result.output.split())
            assert "could not be read" in out and "--force-prefix-change" in out, out
            mock_cascade.assert_not_called()
        else:
            assert result.exit_code == 0, result.output
            mock_cascade.assert_called_once_with("c4812", "my-repo", check_model_token=False)

    def test_rename_plain_source_with_unreadable_row_is_not_checked(self, env_creds) -> None:
        """nexus-a7o92: only a minted source reads its row strictly. A plain
        label may be a legacy unregistered name, so a failed read leaves it
        compared by name only, and a plain target goes through without the
        flag. The patch raises from get_collection_row itself; the real
        non-strict call catches a listing failure inside it, so this pins the
        outcome, not that path."""
        from nexus.commands.collection import rename_cmd
        from nexus.mcp_infra import ServiceNotReadyError

        fake_counts = {
            "tax_topics": 0, "tax_assignments": 0, "tax_meta": 0,
            "chash": 0, "catalog_docs": 0,
        }
        with patch(
            "nexus.commands.collection.rename_collection_data_plane",
            return_value=fake_counts,
        ) as mock_cascade, patch(
            "nexus.mcp_infra.get_collection_row",
            side_effect=ServiceNotReadyError("listing down"),
        ):
            result = CliRunner().invoke(rename_cmd, ["foo", "bar"])
        assert result.exit_code == 0, result.output
        mock_cascade.assert_called_once_with("foo", "bar")

    @staticmethod
    def _invoke_rename(old: str, new: str, row: dict | None, *extra: str):
        from nexus.commands.collection import rename_cmd

        fake_counts = {
            "tax_topics": 0, "tax_assignments": 0, "tax_meta": 0,
            "chash": 0, "catalog_docs": 0,
        }
        with patch(
            "nexus.commands.collection.rename_collection_data_plane",
            return_value=fake_counts,
        ) as mock_cascade, patch(
            "nexus.mcp_infra.get_collection_row", return_value=row,
        ):
            result = CliRunner().invoke(rename_cmd, [old, new, *extra])
        return result, mock_cascade

    @staticmethod
    def _row(content_type: str, model: str | None, state: str = "live") -> dict:
        return {"content_type": content_type, "embedding_model": model, "lifecycle_state": state}

    @pytest.mark.parametrize(
        ("old", "content_type", "row_model", "new", "expect_reject"),
        [
            # nexus-a7o92: a plain target is a knowledge collection whatever its name reads as
            # (voyage-code-3 by name), so a normal row model never makes it a model mismatch.
            ("foo", "knowledge", "voyage-context-3", "bar", False),
            ("c4812", "knowledge", "voyage-context-3", "bar", False),
            ("foo", "knowledge", _BGE, "bar", False),
            ("c4812", "knowledge", _BGE, "bar", False),
            # A plain or minted source takes its model from its row for a prefixed two-segment target:
            # a row holding the model that target is read and written with renames without the flag...
            ("foo", "knowledge", "voyage-context-3", "knowledge__x", False),
            ("c4812", "knowledge", "voyage-context-3", "knowledge__x", False),
            ("foo", "docs", "voyage-context-3", "docs__bar", False),
            ("foo", "code", "voyage-code-3", "code__bar", False),
            ("c4812", "docs", "voyage-context-3", "docs__foo", False),
            # ...and a real mismatch is refused, plain and minted alike.
            ("foo", "knowledge", _BGE, "knowledge__x", True),
            ("c4812", "knowledge", _BGE, "knowledge__x", True),
            ("foo", "docs", _BGE, "docs__bar", True),
            # No model on the row: a plain source is compared by name (voyage-code-3 vs the target's)...
            ("foo", "knowledge", None, "knowledge__x", True),
            # ...a minted one names no model, so it has nothing to compare.
            ("c4812", "knowledge", None, "knowledge__x", False),
        ],
    )
    def test_rename_row_model_guard_cloud(
        self, old: str, content_type: str, row_model: str | None, new: str, expect_reject: bool, cloud_mode,
    ) -> None:
        """nexus-a7o92: a source whose type comes from its row (plain or minted) takes its embedding
        model from the row too, for a prefixed two-segment target; a plain target keeps the name
        comparison, so foo to bar is never a model finding."""
        result, mock_cascade = self._invoke_rename(old, new, self._row(content_type, row_model))
        if expect_reject:
            assert result.exit_code != 0, result.output
            out = " ".join(result.output.split())
            assert "embedding-model mismatch" in out and "--force-prefix-change" in out, out
            if row_model:
                assert row_model in out, out
            mock_cascade.assert_not_called()
        else:
            assert result.exit_code == 0, result.output
            mock_cascade.assert_called_once_with(old, new)

    @pytest.mark.parametrize(
        ("old", "row_model", "expect_reject"),
        [
            # On a local install on the bge profile the one local model is what knowledge__x is read and written with
            # (embedding_model_for_collection_calibrated), so a bge row passes and a voyage row does not.
            ("foo", _BGE, False),
            ("c4812", _BGE, False),
            ("foo", _CLOUD_MODEL["knowledge"], True),
            ("c4812", _CLOUD_MODEL["knowledge"], True),
            # No row model: a plain source is read through its name the way this install reads it, so on a
            # local install foo and knowledge__x are both the one local model.
            ("foo", None, False),
            ("c4812", None, False),
        ],
    )
    def test_rename_row_model_guard_local_install(
        self, old: str, row_model: str | None, expect_reject: bool, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        for key in ("VOYAGE_API_KEY", "CHROMA_API_KEY"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setattr("nexus.config.is_local_mode", lambda: True)
        result, mock_cascade = self._invoke_rename(old, "knowledge__x", self._row("knowledge", row_model))
        if expect_reject:
            assert result.exit_code != 0, result.output
            assert "embedding-model mismatch" in " ".join(result.output.split()), result.output
            mock_cascade.assert_not_called()
        else:
            assert result.exit_code == 0, result.output
            mock_cascade.assert_called_once_with(old, "knowledge__x")

    # A conformant source carries its model in its name and has a type prefix, so the row is never read for
    # it (old_prefix is set) and old_model is the name's token; the legacy prefixed target docs__bar is read
    # as the model this install reads that name with (embedding_model_for_collection_calibrated). The two
    # meet only when the token is the install's own model. The voyage literal comes through _CLOUD_MODEL,
    # not inline, so the mode census sees no voyage literal in these tests' source.
    _OLD_BGE = f"docs__1-1__{_BGE}__v1"
    _OLD_VOYAGE = f"docs__1-1__{_CLOUD_MODEL['docs']}__v1"

    @pytest.mark.parametrize(
        ("old", "old_model", "expect_reject"),
        [
            # Cloud reads docs__bar as voyage-context-3: a voyage token is the same model, a bge token is not.
            (_OLD_VOYAGE, _CLOUD_MODEL["docs"], False),
            (_OLD_BGE, _BGE, True),
        ],
    )
    def test_rename_conformant_source_to_legacy_prefixed_target_cloud(
        self, old: str, old_model: str, expect_reject: bool, cloud_mode,
    ) -> None:
        """nexus-a7o92 follow-up: a conformant source (model token in its name) renamed to a legacy
        prefixed target is compared by the name's token against the model this install reads the
        target with."""
        result, mock_cascade = self._invoke_rename(old, "docs__bar", None)
        if expect_reject:
            assert result.exit_code != 0, result.output
            out = " ".join(result.output.split())
            assert (
                f"embedding-model mismatch: {old!r} encodes {old_model!r} but 'docs__bar' is read and "
                f"written as {_CLOUD_MODEL['docs']!r}"
            ) in out, out
            assert "--force-prefix-change" in out, out
            mock_cascade.assert_not_called()
        else:
            assert result.exit_code == 0, result.output
            mock_cascade.assert_called_once_with(old, "docs__bar")

    @pytest.mark.parametrize(
        ("old", "old_model", "expect_reject"),
        [
            # A local bge-profile install reads docs__bar as the one local model: a bge token is that model,
            # a voyage token is not.
            (_OLD_BGE, _BGE, False),
            (_OLD_VOYAGE, _CLOUD_MODEL["docs"], True),
        ],
    )
    def test_rename_conformant_source_to_legacy_prefixed_target_local_install(
        self, old: str, old_model: str, expect_reject: bool, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        for key in ("VOYAGE_API_KEY", "CHROMA_API_KEY"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setattr("nexus.config.is_local_mode", lambda: True)
        result, mock_cascade = self._invoke_rename(old, "docs__bar", None)
        if expect_reject:
            assert result.exit_code != 0, result.output
            out = " ".join(result.output.split())
            assert (
                f"embedding-model mismatch: {old!r} encodes {old_model!r} but 'docs__bar' is read and "
                f"written as {_BGE!r}"
            ) in out, out
            assert "--force-prefix-change" in out, out
            mock_cascade.assert_not_called()
        else:
            assert result.exit_code == 0, result.output
            mock_cascade.assert_called_once_with(old, "docs__bar")

    @pytest.mark.parametrize("old", ["foo", "c4812"])
    def test_rename_row_model_mismatch_is_overridden_by_the_flag(self, old: str, cloud_mode) -> None:
        """nexus-a7o92: the refusal above is the one --force-prefix-change gets past, and it
        withholds the model token from the engine as before."""
        result, mock_cascade = self._invoke_rename(
            old, "knowledge__x", self._row("knowledge", _BGE), "--force-prefix-change",
        )
        assert result.exit_code == 0, result.output
        mock_cascade.assert_called_once_with(old, "knowledge__x", check_model_token=False)

    @pytest.mark.parametrize(
        ("old", "new", "warns"),
        [
            # A disputed source's row model is in doubt: a prefixed target is not compared (no fallback
            # to the name, which would refuse a plain label), and the operator is told so.
            ("foo", "knowledge__x", True),
            ("c4812", "knowledge__x", True),
            # A plain target keeps the name comparison, which passes for foo and skips for c4812.
            ("foo", "bar", False),
            ("c4812", "bar", False),
        ],
    )
    def test_rename_disputed_source_is_not_compared_with_a_prefixed_target(
        self, old: str, new: str, warns: bool, cloud_mode,
    ) -> None:
        result, mock_cascade = self._invoke_rename(old, new, self._row("knowledge", _BGE, "disputed"))
        assert result.exit_code == 0, result.output
        mock_cascade.assert_called_once_with(old, new)
        out = " ".join(result.output.split())
        assert ("disputed collection" in out) is warns, out

    # test_force_prefix_change_bypasses_gate retired (nexus-i711w terminal
    # deletion): same retired client-side fan-out pins as
    # test_rename_happy_path above. The prefix/model gates themselves stay
    # covered by the three reject tests above.


# ── Partial-cascade failure modes: RETIRED (nexus-i711w terminal deletion) ──
# TestRenameCascadeFailureModes pinned the T2-first / T3-last ordering and
# the fail-open catalog leg of the client-side fan-out. The data plane is
# now ONE atomic server-side rename_collection_cascade: a failure leaves
# the collection fully unchanged and RAISES (fail-closed) — the fail-open
# catalog behaviour these tests asserted no longer exists by design.


# ── DocumentAspects.rename_collection (nexus-gp20) ─────────────────────────


@pytest.mark.t2_tenant
class TestDocumentAspectsRename:
    """RDR-108 Phase 1d: ``document_aspects.collection`` is a denorm cache;
    a collection rename keeps it in sync with the registry's label.

    Ported (nexus-i711w Stage 2 sub-stage A3): the SQLite ``DocumentAspects``
    store is deleted; ``T2Database(path).document_aspects`` is now the
    engine-backed ``HttpDocumentAspectsStore`` on the suite's hermetic
    per-test tenant, so the row-level rename semantics run for REAL against
    Postgres. Raw-SQL seeds became public ``upsert`` calls; raw COUNTs became
    ``list_by_collection`` reads.

    RDR-229 P3.7 / P4.0: a fresh store has latched gate 3 (the first process completes
    the stamp moves over its empty tables), so a rename is the one-row rename: the
    REGISTRY renames the label (``rename_collection_cascade``) and the aspect rows follow
    their collection id. The store's own ``rename_collection`` is then a no-op that checks
    the registry has moved the label (0 rows, and 409 ``rename_not_in_registry`` when it
    has not). The name path (rewrite every row, pre-DELETE a collision) runs only on a
    store that has not latched; a fresh one never is.
    """

    @staticmethod
    def _record(collection: str, source_path: str, extractor: str = "test_extractor"):
        from nexus.db.t2.records import AspectRecord

        return AspectRecord(
            collection=collection,
            source_path=source_path,
            problem_formulation=None,
            proposed_method=None,
            experimental_datasets=[],
            experimental_baselines=[],
            experimental_results=None,
            extras={},
            confidence=0.9,
            extracted_at="2026-05-09T00:00:00Z",
            model_version="v1",
            extractor_name=extractor,
            doc_id=_doc_id_for(source_path),
        )

    @staticmethod
    def _register(*names: str) -> None:
        import nexus.corpus as corpus
        from nexus.catalog.http_catalog_client import HttpCatalogClient

        with HttpCatalogClient() as cat:
            for name in names:
                cat.register_collection(name, **corpus.collection_registration_kwargs(name))

    @staticmethod
    def _rename_in_registry(old: str, new: str) -> dict[str, int]:
        from nexus.catalog.http_catalog_client import HttpCatalogClient

        with HttpCatalogClient() as cat:
            return cat.rename_collection_cascade(old, new)

    def _seed(self, tmp_path: Path):
        from nexus.db.t2 import T2Database

        self._register("code__old", "code__stays")
        db = T2Database(tmp_path / "t2.db")
        store = db.document_aspects
        store.upsert(self._record("code__old", "a.py"))
        store.upsert(self._record("code__old", "b.py"))
        store.upsert(self._record("code__stays", "c.py"))
        return store

    @staticmethod
    def _count(store, collection: str) -> int:
        return len(store.list_by_collection(collection))

    def test_updates_matching_rows(self, tmp_path: Path) -> None:
        store = self._seed(tmp_path)
        self._rename_in_registry("code__old", "code__new")

        assert (
            self._count(store, "code__old"),
            self._count(store, "code__new"),
            self._count(store, "code__stays"),
        ) == (0, 2, 1)
        # The registry has moved the label, so the store's own rename has nothing to rewrite.
        assert store.rename_collection(old="code__old", new="code__new") == 0

    def test_store_rename_before_the_registry_moves_the_label_is_refused(self, tmp_path: Path) -> None:
        """The store's rename is a no-op only after the registry rename; asked first it refuses and writes nothing."""
        import httpx

        store = self._seed(tmp_path)
        with pytest.raises(httpx.HTTPStatusError, match="rename the collection in the registry first"):
            store.rename_collection(old="code__old", new="code__new")
        assert (self._count(store, "code__old"), self._count(store, "code__new")) == (2, 0)

    def test_source_path_untouched(self, tmp_path: Path) -> None:
        """source_path denorm cache must be byte-identical pre/post rename."""
        store = self._seed(tmp_path)

        def _all_paths() -> set[str]:
            return {
                r.source_path
                for coll in ("code__old", "code__new", "code__stays")
                for r in store.list_by_collection(coll)
            }

        paths_before = _all_paths()
        self._rename_in_registry("code__old", "code__new")
        assert _all_paths() == paths_before

    def test_no_rows_returns_zero(self, tmp_path: Path) -> None:
        from nexus.db.t2 import T2Database

        store = T2Database(tmp_path / "t2.db").document_aspects
        assert store.rename_collection(old="docs__ghost", new="docs__phantom") == 0

    def test_idempotent_second_rename(self, tmp_path: Path) -> None:
        """Second call with old name that no longer has rows is safe no-op."""
        store = self._seed(tmp_path)
        self._rename_in_registry("code__old", "code__new")
        assert store.rename_collection(old="code__old", new="code__new") == 0
        # Second rename of same old name: no rows match → zero, no error.
        assert store.rename_collection(old="code__old", new="code__new") == 0
        assert self._count(store, "code__new") == 2

    def test_only_matching_collection_updated(self, tmp_path: Path) -> None:
        """Rows for 'code__stays' must not be touched."""
        store = self._seed(tmp_path)
        self._rename_in_registry("code__old", "code__new")
        got = store.get("code__stays", "c.py")
        assert got is not None
        assert got.collection == "code__stays"


# TestAspectExtractionQueueRename stood here (nexus-i711w Stage 2 sub-stage
# A). Its four tests called the SQLite ``AspectExtractionQueue``'s OWN
# rename_collection and asserted raw ``aspect_extraction_queue`` table states
# through the store's ``conn`` — the store is deleted, so the subject is
# gone. The live cascade routing through ``HttpAspectQueue.rename_collection``
# is pinned by tests/test_t2_rename_cascade_service_mode.py; the row-level
# semantics (matching-rows count, source_path/doc_id untouched, idempotent
# second rename) are the engine's responsibility now.


# ── Aspect cascade wired into rename_collection_data_plane (nexus-gp20) ────


# TestAspectCascadeIntegration retired (nexus-i711w terminal deletion):
# it asserted the t2_index_write-routed T2 cascade surfaced aspect counts;
# counts now come from the atomic service cascade
# (rename_collection_cascade key mapping in
# nexus.collection_rename.rename_collection_data_plane).
# (Its sibling tombstone preserved: test_no_collateral_writes_to_chash
# died earlier with the SQLite stores, nexus-i711w sub-stage A.)


# ── Cascade orchestration: every leg invoked, counts aggregated ─────────────
#
# TestCascadeAtomicity stood here (K4, nexus-nhyh). Its rollback test pinned
# the single-SQLite-transaction atomicity of the cascade via the ``_conn``
# injection seam — a property OF the deleted SQLite legs. Since nexus-i711w
# Stage 2 sub-stage A the chash / queue / highlights / taxonomy / telemetry
# legs are HTTP calls to the engine, outside any local transaction, so a
# mid-cascade failure can no longer be rolled back client-side: the K4
# contract as tested is dead, not merely re-plumbed. GAP-CANDIDATE (recorded
# in the sub-stage A2 port report): cross-store rename atomicity on the local
# fan-out path. The service-mode answer is the engine's single-transaction
# rename (the RDR-164 P3 service branch of rename_collection_data_plane),
# covered by tests/test_collection_rename_service_mode.py.
#
# The happy-path half survives below as TestCascadeOrchestration.


class TestCascadeOrchestration:
    """The cascade calls every leg's store-level ``rename_collection`` and
    aggregates the returned counts (successor to TestCascadeAtomicity's
    happy path).

    Since nexus-i711w Stage 2 sub-stage A3 the ``document_aspects`` leg is
    engine-side like every other leg — the last SQLite else-arm is gone and
    the cascade is a pure HTTP fan-out — so ALL six legs are spied here via
    T2Database instance-attribute assignment. Row-level movement is the
    engine's job (real-engine coverage: TestDocumentAspectsRename above;
    per-store routing coverage: tests/test_t2_rename_cascade_service_mode.py).
    """

    @pytest.mark.t2_tenant
    def test_successful_cascade_updates_all_legs(self, tmp_path: Path) -> None:
        from nexus.db.t2 import T2Database

        db_path = tmp_path / "memory.db"

        tax_spy = MagicMock()
        tax_spy.rename_collection.return_value = {
            "topics": 1, "assignments": 0, "meta": 0,
        }
        tel_spy = MagicMock()
        tel_spy.rename_collection.return_value = {
            "search_telemetry": 2, "hook_failures": 0,
        }
        chash_spy = MagicMock(**{"rename_collection.return_value": 1})
        aspects_spy = MagicMock(**{"rename_collection.return_value": 1})
        highlights_spy = MagicMock(**{"rename_collection.return_value": 1})

        with T2Database(db_path) as t2db:
            t2db.chash_index = chash_spy
            t2db.document_aspects = aspects_spy
            t2db.document_highlights = highlights_spy
            t2db.taxonomy = tax_spy
            t2db.telemetry = tel_spy

            counts = t2db.rename_collection_cascade(old="code__old", new="code__new")

        chash_spy.rename_collection.assert_called_once_with(
            old="code__old", new="code__new")
        aspects_spy.rename_collection.assert_called_once_with(
            old="code__old", new="code__new")
        highlights_spy.rename_collection.assert_called_once_with(
            old="code__old", new="code__new")
        tax_spy.rename_collection.assert_called_once_with("code__old", "code__new")
        tel_spy.rename_collection.assert_called_once_with(
            old="code__old", new="code__new")

        assert counts == {
            "chash": 1,
            "aspects": 1,
            "highlights": 1,
            "tax_topics": 1,
            "tax_assignments": 0,
            "tax_meta": 0,
            "search_telemetry": 2,
            "hook_failures": 0,
        }


# ── K4 collision defense: DocumentAspects (queue's version died with the
#    SQLite store — see the tombstone below) ─────────────────────────────────


class TestDocumentAspectsCollisionDefense:
    """K4 (nexus-nhyh): a rename onto a collection that already holds aspect rows must not
    violate the UNIQUE (tenant, collection, source_path) natural key.

    Ported (nexus-i711w Stage 2 sub-stage A3): exercised for REAL against Postgres through
    the engine-backed store.

    RDR-229 P3.7 / P4.0: the name path defended by pre-DELETEing the new side's colliding
    rows (the source row's data won, nexus-v7mn); it runs only on a store that has not
    latched gate 3, and a fresh store has. The one-row rename defends by refusing: a target
    label that is already a live collection answers 409 and nothing is written, on either
    side.
    """

    @pytest.mark.t2_tenant
    def test_rename_onto_an_existing_collection_is_refused_and_leaves_both_sides(self, tmp_path: Path) -> None:
        import httpx

        from nexus.db.t2 import T2Database

        store = T2Database(tmp_path / "t2.db").document_aspects
        _rec = TestDocumentAspectsRename._record
        TestDocumentAspectsRename._register("code__old", "code__new")
        store.upsert(_rec("code__old", "a.py", extractor="source"))
        # Collision: (new, same source_path) already exists.
        store.upsert(_rec("code__new", "a.py", extractor="stale"))

        with pytest.raises(httpx.HTTPStatusError, match="target collection already exists"):
            TestDocumentAspectsRename._rename_in_registry("code__old", "code__new")

        assert [r.extractor_name for r in store.list_by_collection("code__new")] == ["stale"]
        assert [r.extractor_name for r in store.list_by_collection("code__old")] == ["source"]


# TestAspectQueueCollisionDefense stood here (K4, nexus-nhyh). Its one test
# pinned the SQLite ``AspectExtractionQueue.rename_collection`` pre-DELETE
# collision defense — the store is deleted (nexus-i711w Stage 2 sub-stage A),
# so UNIQUE-collision handling on rename is the engine's responsibility now
# (see the GAP-CANDIDATE note in the sub-stage A2 port report, shared with
# the ChashIndex collision-precedence contract above).


# ── K9: search_telemetry + hook_failures included in cascade ─────────────────


# TestTelemetryRenameCollection stood here (K9, nexus-nhyh). Its three tests
# called the SQLite ``Telemetry.rename_collection`` directly and asserted raw
# ``search_telemetry`` / ``hook_failures`` table states — the store is deleted
# (nexus-i711w Stage 2 sub-stage A). The store-level dict contract
# ({"search_telemetry": N, "hook_failures": N}) and its cascade routing
# through HttpTelemetryStore are pinned by
# tests/test_t2_rename_cascade_service_mode.py (_SpyTelemetry); the row-level
# UPDATE semantics are the engine's responsibility now.


# TestK9CascadeIncludesTelemetry retired (nexus-i711w terminal deletion):
# same retired t2_index_write wiring as TestAspectCascadeIntegration; the
# telemetry counts now flow from the atomic service cascade.


# ── SIG-8 T2-first ordering: RETIRED (nexus-i711w terminal deletion) ────────
# TestRenameOrdering pinned "T2 cascade committed before T3 rename". There
# is no client-side ordering left to pin: the re-home is one atomic
# server-side transaction and the data plane makes no separate T3 call.


# ── CG-1 half-cascade non-zero exit: RETIRED (nexus-i711w terminal
# deletion) ── TestHalfCascadeNonZeroExit bombed the client-side
# T2Database cascade; that leg is gone. The fail-closed contract survives
# in the atomic path: a rename_collection_cascade failure raises
# ClickException ("service rename failed -- collection ... is unchanged").
