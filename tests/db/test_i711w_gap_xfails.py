# SPDX-License-Identifier: AGPL-3.0-or-later
"""Service-side contract tests for importer-sweep GAP items 13-17 (nexus-i711w.1).

Each test in this module states the CORRECT contract the service catalog owes.
They were written as ``xfail(strict=True)`` pins against their FILED DEFECT
beads; ALL of those defects are now fixed and every marker has been removed, so
these are live regression tests. They remain the sole repo-wide pins on their
contracts (the local-catalog tests that used to pin them died with the
nexus-i711w SQLite deletion).

If a future defect of this shape is filed, the same protocol applies: mark it
``xfail(strict=True)`` naming the bead, and REMOVE THE MARKER when the fix
lands — never delete the test.

⚠ These pins run ONLY under ``-m integration``, which CI does not run. Items 13
and 15 sat XPASS-red for a full session after their fixes landed because nobody
re-ran this file (nexus-5opzu tracks making that visible).

Items and their beads:

  13  T3-GC tombstone safety, method-level
      (both engine reads); the verb-level twin
      moved to tests/test_wbfpw18_t3_gc_substrate.py
      when `nx t3 gc` was rewritten onto the engine's
      reapable route (nexus-wbfpw.18)         -> nexus-mqd6t (CLOSED; xfails
                                                  removed 2026-07-31)
  14  supersede_collection semantics + guards  -> nexus-cecqy, nexus-g8z8n
                                                  (all four g8z8n guards:
                                                  1 unknown old_name, 2
                                                  already-superseded, 3
                                                  dangling new_name, 4
                                                  superseded_at NULL) — FIXED,
                                                  xfails removed, these five are
                                                  now the live regression pins
  15  resolve_path repo_root recombination
      + curator guard                          -> nexus-5i864 (CLOSED; xfails
                                                  removed 2026-07-31)
  16  legacy_grandfathered derivation on the
      bare register_collection path            -> nexus-cecqy (scope-corrected
                                                  comment, 2026-07-29) — FIXED,
                                                  xfail removed, the test is now
                                                  the live regression pin
  17  orphan-chunks audit degradation is
      REPORTED, never silent                   -> nexus-e9ru2 (CLOSED; the pin
                                                  is fully hermetic, so it
                                                  MOVED to the non-integration
                                                  tests/test_i711w_gap_item17_
                                                  orphan_audit.py and runs on
                                                  every push — see the pointer
                                                  comment at the bottom of
                                                  this file)

Fixture stack: same real-engine pattern as tests/db/test_http_catalog_integration.py
(hermetic PG + Liquibase-managed schema + shaded service JAR + HttpCatalogClient).
The module-scoped fixtures are imported from that module; pytest caches
module-scoped fixtures per requesting module, so this file gets its own fresh
PG + service instance and cannot contaminate (or be contaminated by) the
sibling module's data.

Run locally:
    cd service && mvn package -DskipTests
    uv run pytest tests/db/test_i711w_gap_xfails.py -m integration -q
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

# pytest resolves imported fixtures by name (same pattern as
# tests/db/test_http_shape_parity_integration.py). Each module gets its own
# module-scoped instances — fresh PG + fresh service for this file.
from tests.db.test_http_catalog_integration import (  # noqa: F401, PLC2701 — pytest resolves imported fixtures by name
    _ALL_PREREQS,
    _JAR,
    _JAVA,
    _PG_CTL,
    _seed_chunk,
    cat,
    pg_instance,
    service,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not _ALL_PREREQS,
        reason=(
            "skipped: missing jar or PG binaries "
            f"(jar={_JAR.exists()}, pg={_PG_CTL.exists()}, java={_JAVA})"
        ),
    ),
]


def _ch(seed: str) -> str:
    """Canonical fixture chash: the FULL 64-lowercase-hex sha256 (RDR-180)."""
    return hashlib.sha256(seed.encode()).hexdigest()


# ── item 13: T3-GC verb-level tombstone safety ──────────────────────────────
# nexus-i711w.1 item 13 -> nexus-mqd6t


class TestT3GcTombstoneSafety:
    """Two catalog reads that feed T3 GC and search attribution, with
    DIFFERENT tombstone contracts.

    nexus-mqd6t (ORIGINAL, Hal ruling): two engine reads missed the
    ``deleted_at IS NULL`` filter that nexus-23wlw added to their twenty
    siblings, so a tombstoned document's chunks stayed visible to both. The
    old local-catalog test (tests/test_catalog_manifest_read_api.py::
    TestChashesForCollection::test_chashes_for_collection_skips_deleted_documents)
    passed for a SUBSTRATE accident — SQLite hard-deletes — not a
    behavioural guarantee.

    nexus-dkymw (Sam's second 2026-09-07 ruling, SUPERSEDES mqd6t for
    ``chashesForCollection`` only): that immediate exclusion let ``nx t3
    gc``'s own ``--orphan-window`` clock reap a just-tombstoned document's
    chunks inside ``nx catalog restore``'s recovery window. The T3 GC
    alive-set (``chashes_for_collection``) now PROTECTS a
    tombstoned-but-not-yet-purged document's chashes until ``nx catalog
    purge-trash`` physically reclaims the row. Search attribution
    (``docs_for_chashes``) is UNCHANGED — it is a read surface, not a GC
    input, and still excludes tombstoned documents immediately.
    """

    _OWNER_PREFIX = "1.5"

    @staticmethod
    def _register_collection(cat, coll: str) -> None:
        """RDR-229 P3.1: the engine refuses a document under a collection with no registry row. This engine's
        profile is bge-768 whatever the name says (the stub chunks below follow it)."""
        cat.register_collection(
            coll, content_type="code", owner_id="i711w-gc-owner",
            embedding_model="bge-base-en-v15-768", model_version="v1")

    def _owner(self, cat) -> str:
        cat.register_owner(
            name="i711w-gc-owner",
            owner_type="repo",
            tumbler_prefix=self._OWNER_PREFIX,
        )
        return self._OWNER_PREFIX

    # nexus-i711w.1 item 13 -> nexus-mqd6t (BUG 1, ORIGINAL) -> nexus-dkymw (SUPERSEDES)
    def test_chashes_for_collection_protects_tombstoned_doc_until_purge(self, cat, pg_instance) -> None:
        """ORIGINAL (nexus-mqd6t, Hal ruling): a tombstoned document's chunks
        left the T3 GC alive-set immediately.

        SUPERSEDED (nexus-dkymw, Sam's second 2026-09-07 ruling): that
        immediate exclusion let ``nx t3 gc``'s own ``--orphan-window`` clock
        reap a just-tombstoned document's chunks inside ``nx catalog
        restore``'s recovery window, resurrecting an empty shell. The
        alive-set now PROTECTS a tombstoned-but-not-yet-purged document's
        chashes -- they leave the alive-set only once ``nx catalog
        purge-trash`` physically reclaims the row.
        """
        owner = self._owner(cat)
        coll = "code__i711w-gc1__voyage-code-3__v1"
        self._register_collection(cat, coll)
        t = cat.register(
            owner,
            "GC Tombstone Doc 1",
            content_type="code",
            physical_collection=coll,
            source_uri="file:///i711w/gc1/doc.md",
        )
        h = _ch("i711w-gc1-chunk")
        _seed_chunk(pg_instance, "default", coll, h)
        cat.write_manifest(str(t), [{"chash": h, "position": 0}], collection=coll)

        # NON-VACUITY guard: the chunk is visible while the doc is live.
        assert h in cat.chashes_for_collection(coll), (
            "guard: manifest write must surface the chash before the delete"
        )

        assert cat.delete_document(t) is True

        # CORRECT CONTRACT (nexus-dkymw): a tombstoned-but-not-yet-purged
        # document must STAY in the T3 GC alive-set.
        assert h in cat.chashes_for_collection(coll), (
            "a tombstoned-but-not-yet-purged doc's chunks must stay in the "
            "T3 GC alive-set (nexus-dkymw, superseding nexus-mqd6t's "
            "original exclusion)"
        )
        # The actual physical-reclaim half (purge_trash removes the row and
        # the join then yields nothing) is pinned at the engine layer —
        # CatalogEngineDefects70Test.mqd6t_chashesForCollection_protects
        # TombstonedDocUntilPurge and CatalogRestoreTrashTest.restore_
        # chashesForCollection_protectsTombstonedDocUntilRestore — since the
        # wire-level purge-trash endpoint refuses older_than_days < 1
        # (no way to reclaim a moments-old tombstone from this client
        # without backdating deleted_at, which this fixture has no helper
        # for).

    # nexus-i711w.1 item 13 -> nexus-mqd6t (BUG 2)
    def test_docs_for_chashes_excludes_tombstoned_doc(self, cat, pg_instance) -> None:
        owner = self._owner(cat)
        coll = "code__i711w-gc2__voyage-code-3__v1"
        self._register_collection(cat, coll)
        t = cat.register(
            owner,
            "GC Tombstone Doc 2",
            content_type="code",
            physical_collection=coll,
            source_uri="file:///i711w/gc2/doc.md",
        )
        h = _ch("i711w-gc2-chunk")
        _seed_chunk(pg_instance, "default", coll, h)
        cat.write_manifest(str(t), [{"chash": h, "position": 0}], collection=coll)

        # NON-VACUITY guard: while live, the chash attributes to the doc.
        before = cat.docs_for_chashes([h])
        assert before.get(h) == [str(t)], (
            "guard: reverse lookup must attribute the chash before the delete"
        )

        assert cat.delete_document(t) is True

        # CORRECT CONTRACT: a deleted document is never attributed.
        after = cat.docs_for_chashes([h])
        assert str(t) not in after.get(h, [])

    # The VERB-level twin (``nx t3 gc`` against a tombstoned document's chunk) lived here until
    # nexus-wbfpw.18 rewrote the verb onto the engine's reapable route (RDR-192 Step 8). It drove
    # the retired client-side alive-set path through a make_t3 stand-in and asserted the retired
    # "Protected by pending tombstones" report line. The nexus-dkymw contract it pinned (a
    # tombstoned-but-unpurged document's chunk is not garbage) is now structural: the engine's
    # chunk_is_reapable counts a tombstoned owner as an owner. It is pinned against a real engine,
    # through the verb, by tests/test_wbfpw18_t3_gc_substrate.py::
    # test_a_tombstoned_documents_chunk_survives_the_move_until_purge_trash (and the engine-side
    # predicate by ChunkIsReapableIntegrationTest).


# ── item 14: supersede_collection semantics ─────────────────────────────────
# nexus-i711w.1 item 14 -> nexus-cecqy + nexus-g8z8n


class TestSupersedeCollectionSemantics:
    """The supersede contract: ``supersede_collection(old, new)`` leaves the OLD
    row present, marked superseded, naming its successor — the documented
    "keeps the event log and projection in sync" contract, and a Stage-2 exit
    criterion (no service-side semantic test existed at all; the only one
    asserted wire shape). RDR-229 P4.0: a RENAME no longer leaves that row (a
    fresh store renames in place and frees the old label), so the tests that
    used rename to make the pair now pin what a rename leaves instead: nothing
    under the old label, a refusal to supersede it.

    RDR-204 (nexus-f5wwx): every register_collection call in this class
    uses bge-base-en-v15-768, not the historical voyage-code-3 -- this
    fixture's java_service is a pure ONNX local engine (no voyage key),
    and EmbedderRouter.contentTypeModelTokens' local branch maps every
    content type (code included) to the single injected local embedder's
    token. A voyage-* literal here 422s regardless of client posture.
    """

    # nexus-i711w.1 item 14 -> nexus-cecqy
    def test_supersede_of_a_label_a_rename_freed_is_refused_and_writes_nothing(self, cat) -> None:
        old = "code__i711w-sup__bge-base-en-v15-768__v1"
        new = "code__i711w-sup__bge-base-en-v15-768__v2"
        cat.register_collection(
            old,
            content_type="code",
            owner_id="i711w-sup",
            embedding_model="bge-base-en-v15-768", model_version="v1",
        )
        # NON-VACUITY guard: the old row exists before the rename.
        assert cat.get_collection(old) is not None

        cat.rename_collection(old, new)
        assert cat.get_collection(new) is not None, (
            "guard: rename must have produced the new registry row"
        )

        # RDR-229 P3.7 / P4.0: a fresh store has latched gate 3, so the rename is the one-row rename: the registry row takes the new
        # label and nothing is left under the old one, so there is no row to supersede and the pair is refused with nothing
        # written. The tombstone contract (old row present, superseded_by, superseded_at) is pinned for a row that does exist by
        # test_supersede_records_timestamp_without_caller_supplied_at below.
        assert cat.get_collection(old) is None, "the one-row rename leaves nothing under the old label"
        with pytest.raises(ValueError, match="collection not found"):
            cat.supersede_collection(old, new)
        assert cat.get_collection(old) is None
        assert cat.get_collection(new) is not None
        assert old not in {c["name"] for c in cat.list_collections()}

    # nexus-i711w.1 item 14 -> nexus-g8z8n (guard 4)
    def test_supersede_records_timestamp_without_caller_supplied_at(
        self, cat
    ) -> None:
        old = "code__i711w-supat__bge-base-en-v15-768__v1"
        new = "code__i711w-supat__bge-base-en-v15-768__v2"
        cat.register_collection(
            old,
            content_type="code",
            owner_id="i711w-supat",
            embedding_model="bge-base-en-v15-768", model_version="v1",
        )
        cat.register_collection(
            new,
            content_type="code",
            owner_id="i711w-supat",
            # RDR-229 P3.8: a tuple has one live collection, so the successor is the next version of it, as its name says.
            embedding_model="bge-base-en-v15-768", model_version="v2",
        )

        cat.supersede_collection(old, new)

        row = cat.get_collection(old)
        assert row is not None
        # Always held (the UPDATE does set superseded_by on a surviving row):
        assert row["superseded_by"] == new
        # The actual g8z8n guard-4 defect: the engine now stamps now() when the
        # caller supplies no superseded_at, so the supersession is datable.
        assert row.get("superseded_at"), "superseded_at must be non-NULL"

    # nexus-i711w.1 item 14 -> nexus-g8z8n (guard 1)
    def test_supersede_unknown_old_name_raises(self, cat) -> None:
        new = "code__i711w-supguard__bge-base-en-v15-768__v2"
        cat.register_collection(
            new,
            content_type="code",
            owner_id="i711w-supguard",
            embedding_model="bge-base-en-v15-768", model_version="v1",
        )
        missing = "code__i711w-nosuch__bge-base-en-v15-768__v1"
        assert cat.get_collection(missing) is None  # guard: truly unregistered

        # try/except-then-assert (not pytest.raises): an unexpected exception
        # TYPE propagates and fails loudly rather than being absorbed as a pass.
        raised = False
        try:
            cat.supersede_collection(missing, new)
        except ValueError:
            raised = True
        assert raised, (
            "supersede of an unregistered old_name must raise ValueError "
            "(local parity), not silently no-op"
        )

    # nexus-i711w.1 item 14 -> nexus-g8z8n (guard 2)
    def test_supersede_already_superseded_old_row_conflicts(self, cat) -> None:
        old = "code__i711w-resup__bge-base-en-v15-768__v1"
        new1 = "code__i711w-resup__bge-base-en-v15-768__v2"
        new2 = "code__i711w-resup__bge-base-en-v15-768__v3"
        for name, ver in ((old, "v1"), (new1, "v2"), (new2, "v3")):
            cat.register_collection(
                name,
                content_type="code",
                owner_id="i711w-resup",
                embedding_model="bge-base-en-v15-768",
                model_version=ver,
            )

        cat.supersede_collection(old, new1)

        # NON-VACUITY guard (holds pre- AND post-fix): the precondition state
        # this guard is about — old is ALREADY superseded, by new1 — is real.
        row = cat.get_collection(old)
        assert row is not None
        assert row["superseded_by"] == new1, (
            "guard: first supersede must have landed before probing the "
            "re-supersede path"
        )

        raised = False
        try:
            cat.supersede_collection(old, new2)
        except ValueError:
            raised = True
        assert raised, (
            "supersede of an already-superseded row must conflict loudly "
            "(local parity: ValueError), not silently overwrite the chain"
        )
        # And the ORIGINAL pointer must survive the refused re-supersede.
        assert cat.get_collection(old)["superseded_by"] == new1

    # nexus-cecqy: the carve-out guard 2 has to leave open, pinned explicitly.
    def test_resupersede_to_the_same_target_is_idempotent(self, cat) -> None:
        """Re-asserting the SAME supersession is not "chaining a second
        supersede event" — it is the ordinary state of affairs after a rename,
        which now tombstones old -> new itself and whose caller then issues
        supersede(old, new). Guard 2 must not turn that into a hard failure.

        Idempotent means genuinely idempotent: the recorded instant must NOT
        move, or every retry would relabel when the supersession happened.
        """
        old = "code__i711w-idem__bge-base-en-v15-768__v1"
        new = "code__i711w-idem__bge-base-en-v15-768__v2"
        for name, ver in ((old, "v1"), (new, "v2")):
            cat.register_collection(
                name,
                content_type="code",
                owner_id="i711w-idem",
                embedding_model="bge-base-en-v15-768",
                model_version=ver,
            )

        assert cat.supersede_collection(old, new) == 1
        first = cat.get_collection(old)
        assert first["superseded_by"] == new
        stamp = first["superseded_at"]
        # NON-VACUITY: there IS a recorded instant to hold still.
        assert stamp, "guard: the first supersede must have stamped superseded_at"

        # Re-assert: must not raise, must report a marked row, must not re-stamp.
        assert cat.supersede_collection(old, new) == 1
        again = cat.get_collection(old)
        assert again["superseded_by"] == new
        assert again["superseded_at"] == stamp, (
            "a repeated supersede to the same target must not move the "
            "recorded supersession instant"
        )

    # nexus-i711w.1 item 14 -> nexus-g8z8n (guard 3)
    def test_supersede_unregistered_new_name_raises(self, cat) -> None:
        old = "code__i711w-dangl__bge-base-en-v15-768__v1"
        cat.register_collection(
            old,
            content_type="code",
            owner_id="i711w-dangl",
            embedding_model="bge-base-en-v15-768", model_version="v1",
        )
        missing_new = "code__i711w-dangl-nosuch__bge-base-en-v15-768__v2"

        # NON-VACUITY guards: the target really is unregistered, and the old
        # row starts un-superseded (so a dangling write would be observable).
        assert cat.get_collection(missing_new) is None
        row = cat.get_collection(old)
        assert row is not None
        assert not row.get("superseded_by")

        raised = False
        try:
            cat.supersede_collection(old, missing_new)
        except ValueError:
            raised = True
        assert raised, (
            "supersede to an unregistered new_name must raise ValueError "
            "(local parity), not write a dangling superseded_by pointer"
        )
        # And nothing may have been written to the old row.
        assert not cat.get_collection(old).get("superseded_by")


# ── item 15: resolve_path repo_root recombination + curator guard ───────────
# nexus-i711w.1 item 15 -> nexus-5i864


class TestResolvePathServiceParity:
    """HttpCatalogClient.resolve_path must implement the documented local
    resolution order (catalog_docs.py:462+), not a bare
    ``Path(entry.file_path)``.

    These are the service-side forms of the PORT-BLOCKED tests in
    tests/test_catalog_path.py::TestResolvePath — the ONLY repo-wide
    coverage of resolve_path. The service client today (
    http_catalog_client.py:1150-1152) drops the owner lookup entirely:
    no repo_root recombination, no curator guard, no empty-repo_root
    None. Consequence: the auto-linker (link_generator.py:131/:219)
    silently emits ZERO links in service mode from any CWD that is not
    the repo root — or WRONG links if the CWD collides (nexus-3e4s
    contamination class, one layer out).
    """

    # nexus-i711w.1 item 15 -> nexus-5i864 (defect 1: repo_root recombination)
    def test_relative_file_path_anchors_on_owner_repo_root(self, cat) -> None:
        repo_root = "/i711w/anchored-repo"
        cat.register_owner(
            name="i711w-anchored-repo",
            owner_type="repo",
            repo_root=repo_root,
            tumbler_prefix="1.7",
        )
        t = cat.register(
            "1.7",
            "Anchored Doc",
            content_type="code",
            file_path="src/anchored.py",
            source_uri="file:///i711w/anchored-repo/src/anchored.py",
        )

        resolved = cat.resolve_path(t)
        assert resolved == Path(repo_root) / "src" / "anchored.py"

    # nexus-i711w.1 item 15 -> nexus-5i864 (defect 2: curator guard)
    def test_curator_owner_resolves_none(self, cat) -> None:
        cat.register_owner(
            name="i711w-papers",
            owner_type="curator",
            tumbler_prefix="1.8",
        )
        # Absolute file_path on purpose: makes the assertion unambiguous —
        # only the curator guard (not path recombination) can produce None.
        t = cat.register(
            "1.8",
            "Curator PDF",
            content_type="paper",
            file_path="/i711w/library/paper.pdf",
            source_uri="file:///i711w/library/paper.pdf",
        )

        assert cat.resolve_path(t) is None

    # nexus-i711w.1 item 15 -> nexus-5i864 (defect 1, legacy-owner leg)
    def test_empty_repo_root_owner_resolves_none(self, cat) -> None:
        cat.register_owner(
            name="i711w-legacy-repo",
            owner_type="repo",
            tumbler_prefix="1.9",
        )
        t = cat.register(
            "1.9",
            "Legacy Owner Doc",
            content_type="code",
            file_path="src/legacy.py",
            source_uri="file:///i711w/legacy/src/legacy.py",
        )

        assert cat.resolve_path(t) is None


# ── item 16: legacy_grandfathered derivation ────────────────────────────────
# nexus-i711w.1 item 16 -> nexus-cecqy


class TestLegacyGrandfatheredDerivation:
    """RDR-229 P3.8 and P4.2 (item 11, ``legacy_grandfathered`` goes): the client no longer derives the flag from a
    name, and the column is gone (catalog-054-1). A non-conformant collection name registered with its attributes
    lands a row with no ``legacy_grandfathered`` key; the flag it used to carry (nexus-cecqy) is no longer written
    by any registration or read from any row.
    """

    def test_registering_a_nonconformant_name_does_not_flag_it_legacy(self, cat) -> None:
        from nexus.catalog.rows.legacy_names import is_conformant_collection_name

        name = "docs__i711w-legacy71b"
        assert not is_conformant_collection_name(name)  # non-vacuity guard: the name the old derivation flagged

        cat.register_collection(
            name, content_type="docs", owner_id="i711w-legacy",
            embedding_model="bge-base-en-v15-768", model_version="v1",
        )

        row = cat.get_collection(name)
        assert row is not None
        assert "legacy_grandfathered" not in row

    def test_conformant_name_not_flagged_legacy(self, cat) -> None:
        """Passing companion (correct today): a CONFORMANT name stays
        un-flagged. Pins the other half of the derivation so a future 'fix'
        that blanket-flags every service registration True also fails."""
        from nexus.catalog.rows.legacy_names import is_conformant_collection_name

        name = "docs__i711w-conf__bge-base-en-v15-768__v1"
        assert is_conformant_collection_name(name)

        cat.register_collection(
            name,
            content_type="docs",
            owner_id="i711w-conf",
            embedding_model="bge-base-en-v15-768", model_version="v1",
        )

        row = cat.get_collection(name)
        assert row is not None
        assert "legacy_grandfathered" not in row


# ── item 17: orphan-chunks audit degradation must be REPORTED ───────────────
# nexus-i711w.1 item 17 -> nexus-e9ru2 (CLOSED; reporting landed via nexus-kmo9h)
#
# MOVED (2026-07-29, stacked-review HIGH finding):
# TestOrphanAuditServiceModeDegradation now lives in
# tests/test_i711w_gap_item17_orphan_audit.py. The test is fully hermetic
# (monkeypatch-only — no engine, no PG, no network), but this module's
# pytestmark gates everything behind `-m integration` + jar/PG prereqs, so
# leaving it here meant the pin NEVER ran in the routine suite. As a plain
# unit test it now runs on every push.
