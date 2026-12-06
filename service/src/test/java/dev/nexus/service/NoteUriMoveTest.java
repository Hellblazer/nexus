// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.AspectRepository;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.PgVectorRepository;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_HIGHLIGHTS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-231 (nexus-ql5m5): the collection rename and the re-home rewrite a moved note's
 * source_uri in both spellings, in every table that holds one, and refuse a move whose
 * rewritten URI a live document already holds. RDR Test Plan rows 550, 551 and 552.
 *
 * <p>Each satellite row's URI is checked against its own derivation (catalog: the title;
 * aspect: the source_path, seeded different from the title), never against the catalog
 * row's URI (critique Significant 8).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class NoteUriMoveTest {

    private static final String SVC_ROLE = "svc_note_uri_move_test";
    private static final String SVC_PASS = "svc_note_uri_move_test_pass";
    private static final String TENANT = "note-uri-move-tenant";
    private static final String TS = "2026-10-27T00:00:00Z";

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    TenantScope tenantScope;
    CatalogRepository catalogRepo;
    /** RDR-229 P4.0 stage B: the repositories a rename runs on (gate 3 read as latched, the rename ready), over the store {@link #startAll} latched. */
    CatalogRepository latchedCatalogRepo;
    AspectRepository latchedAspectRepo;
    AspectRepository aspectRepo;
    PgVectorRepository vecRepo;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
            dev.nexus.service.AspectIdTwinIndexFixture.ensure(su);
            // the name path is retired: a rename is the one-row rename, past the gate 3 latch
            su.setAutoCommit(true);
            LatchedRename.latch(DSL.using(su, SQLDialect.POSTGRES), false);   // production shape: the chunk name keys stay until P4.1
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(5);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        tenantScope = new TenantScope(svcDs);
        catalogRepo = new CatalogRepository(tenantScope);
        aspectRepo = new AspectRepository(tenantScope);
        latchedCatalogRepo = new CatalogRepository(tenantScope, () -> true, LatchedRename.guard());
        latchedAspectRepo = new AspectRepository(tenantScope, () -> true, LatchedRename.guard());
        var embedder = new PgVectorRepositoryContractTest.FakeEmbedder(384);
        vecRepo = new PgVectorRepository(tenantScope, embedder, embedder);
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    // ── re-home (Test Plan rows 551, 552) ─────────────────────────────────────

    @Test
    void rehome_rewritesNoteUrisInEveryTable_andTheTargetLookupFindsTheNote() throws Exception {
        String src = coll("rh-src");
        String dst = coll("rh-dst");
        register(src, dst);
        seedNote("rh-note", src, "nx-note://" + src + "/decision");
        seedAspect("rh-note", src, "notes/decision.md", "nx-note://" + src + "/notes/decision.md");
        seedHighlight("rh-note", src, "nx-note://" + src + "/decision");
        seedNote("rh-legacy", src, "chroma://" + src + "/legacy-note");
        seedNote("rh-gone", src, "nx-note://" + src + "/gone");
        tombstone("rh-gone");
        seedNote("rh-file", src, "file:///papers/a.pdf");

        catalogRepo.rehomeCollection(TENANT, src, dst);

        assertThat(docUri("rh-note")).isEqualTo("nx-note://" + dst + "/decision");
        assertThat(aspectUri("rh-note")).isEqualTo("nx-note://" + dst + "/notes/decision.md");
        assertThat(highlightUri("rh-note")).isEqualTo("nx-note://" + dst + "/decision");
        assertThat(docUri("rh-legacy")).as("P2.10: no path moves a chroma:// value; it stays on its old segment")
            .isEqualTo("chroma://" + src + "/legacy-note");
        assertThat(physicalCollection("rh-legacy")).as("the document itself moved").isEqualTo(dst);
        assertThat(docUri("rh-gone")).as("a tombstone moves with its URI rewritten")
            .isEqualTo("nx-note://" + dst + "/gone");
        assertThat(docUri("rh-file")).isEqualTo("file:///papers/a.pdf");
        assertThat(columnsHolding("nx-note://" + src + "/")).isEmpty();
        assertThat(columnsHolding("chroma://" + src + "/")).as("the legacy value stays where it was")
            .containsExactly("catalog_documents.source_uri");

        // The lookup a re-put under the target makes finds the moved note, in either spelling.
        for (String asked : List.of("nx-note://" + dst + "/decision", "chroma://" + dst + "/decision")) {
            var found = catalogRepo.documentsBySourceUri(TENANT, asked, 0, 0);
            assertThat(found).as(asked).hasSize(1);
            assertThat(found.get(0).get("tumbler")).isEqualTo("rh-note");
        }
    }

    @Test
    void rehome_ontoATakenUri_refusesWholeNamingTheHolder() throws Exception {
        for (String scheme : List.of("nx-note://")) {
            String slug = "rht";
            String src = coll(slug + "-src");
            String dst = coll(slug + "-dst");
            register(src, dst);
            seedNote(slug + "-mover", src, scheme + src + "/t");
            seedNote(slug + "-other", src, "nx-note://" + src + "/other");
            seedNote(slug + "-holder", dst, scheme + dst + "/t");
            String chash = Chash.ofText(slug + "-mover-text").toHex();
            vecRepo.upsertChunks(TENANT, src, List.of(chash), List.of(slug + " mover text"), List.of(Map.of()));
            catalogRepo.writeManifest(TENANT, slug + "-mover", src, List.of(Map.of("position", 0, "chash", chash)));

            assertThatThrownBy(() -> catalogRepo.rehomeCollection(TENANT, src, dst))
                .as(scheme)
                .isInstanceOfSatisfying(CatalogRepository.SourceUriCollision.class, e -> {
                    assertThat(e.holder()).isEqualTo(slug + "-holder");
                    assertThat(e.getMessage()).contains("re-homing " + src).contains(slug + "-holder")
                        .contains(scheme + dst + "/t");
                });

            assertThat(physicalCollection(slug + "-mover")).isEqualTo(src);
            assertThat(physicalCollection(slug + "-other")).isEqualTo(src);
            assertThat(docUri(slug + "-mover")).isEqualTo(scheme + src + "/t");
            assertThat(docUri(slug + "-other")).isEqualTo("nx-note://" + src + "/other");
            assertThat(manifestCollections(slug + "-mover")).containsOnly(src);
            assertThat(chunkCount(src)).isEqualTo(1);
        }
    }

    /** P2.10: a chroma:// value is never rewritten, so the value a move would have made cannot collide. */
    @Test
    void rehome_aChromaValueTheMoveWouldHaveTakenIsNoCollision() throws Exception {
        String src = coll("rhl-src");
        String dst = coll("rhl-dst");
        register(src, dst);
        seedNote("rhl-mover", src, "chroma://" + src + "/t");
        seedNote("rhl-holder", dst, "chroma://" + dst + "/t");

        catalogRepo.rehomeCollection(TENANT, src, dst);

        assertThat(physicalCollection("rhl-mover")).isEqualTo(dst);
        assertThat(docUri("rhl-mover")).isEqualTo("chroma://" + src + "/t");
        assertThat(docUri("rhl-holder")).isEqualTo("chroma://" + dst + "/t");
    }

    @Test
    void rehome_aTombstonedHolderDoesNotBlock() throws Exception {
        String src = coll("rhd-src");
        String dst = coll("rhd-dst");
        register(src, dst);
        seedNote("rhd-mover", src, "nx-note://" + src + "/t");
        seedNote("rhd-dead", dst, "nx-note://" + dst + "/t");
        tombstone("rhd-dead");

        catalogRepo.rehomeCollection(TENANT, src, dst);

        assertThat(docUri("rhd-mover")).isEqualTo("nx-note://" + dst + "/t");
    }

    // ── rename (Test Plan row 550) ────────────────────────────────────────────

    @Test
    void rename_rewritesNoteSpelling_leavesLegacyResidueAndLookalikesAlone() throws Exception {
        String oldName = coll("rn_old");
        String newName = coll("rn-new");
        // '_' is a LIKE wildcard: this lookalike collection name differs from oldName at the '_'.
        String lookalike = oldName.replace("rn_old", "rnXold");
        register(oldName);
        seedNote("rn-note", oldName, "nx-note://" + oldName + "/n");
        seedNote("rn-legacy", oldName, "chroma://" + oldName + "/l");
        seedNote("rn-like", oldName, "nx-note://" + lookalike + "/x");
        seedNote("rn-rdr", oldName, "chroma://rdr__1-1__voyage-context-3__v1/docs/a.md");
        seedAspect("rn-note", oldName, "src/n.md", "nx-note://" + oldName + "/src/n.md");
        seedHighlight("rn-note", oldName, "nx-note://" + oldName + "/n");

        long id = idOf(oldName);

        latchedCatalogRepo.renameCollection(TENANT, oldName, newName);

        assertThat(idOf(newName)).as("the one-row rename keeps the collection's id").isEqualTo(id);
        assertThat(docUri("rn-note")).isEqualTo("nx-note://" + newName + "/n");
        assertThat(docUri("rn-legacy")).as("P2.10: the chroma:// spelling is left on its old segment")
            .isEqualTo("chroma://" + oldName + "/l");
        assertThat(docUri("rn-like")).isEqualTo("nx-note://" + lookalike + "/x");
        assertThat(docUri("rn-rdr")).isEqualTo("chroma://rdr__1-1__voyage-context-3__v1/docs/a.md");
        assertThat(aspectUri("rn-note")).isEqualTo("nx-note://" + newName + "/src/n.md");
        assertThat(highlightUri("rn-note")).isEqualTo("nx-note://" + newName + "/n");
    }

    @Test
    void rename_preCheckFiresForTheNewSpelling() throws Exception {
        String oldName = coll("rnc-old");
        String newName = coll("rnc-new");
        String elsewhere = coll("rnc-else");
        register(oldName, elsewhere);
        seedNote("rnc-mover", oldName, "nx-note://" + oldName + "/t");
        seedNote("rnc-holder", elsewhere, "nx-note://" + newName + "/t");

        assertThatThrownBy(() -> latchedCatalogRepo.renameCollection(TENANT, oldName, newName))
            .isInstanceOfSatisfying(CatalogRepository.SourceUriCollision.class,
                e -> assertThat(e.holder()).isEqualTo("rnc-holder"));
        assertThat(docUri("rnc-mover")).isEqualTo("nx-note://" + oldName + "/t");
        assertThat(physicalCollection("rnc-mover")).isEqualTo(oldName);
        assertThat(idOf(oldName)).as("nothing was renamed: the old label is still the registry row's").isPositive();
        assertThat(labelOfId(idOf(oldName))).isEqualTo(oldName);
    }

    // ── collection update (Test Plan row 555, nexus-bivz3.3) ──────────────────

    @Test
    void update_movesANoteRewritingItsUri_andRefusesATakenOne() throws Exception {
        String a = coll("up-a");
        String b = coll("up-b");
        register(a, b);
        seedNote("up-note", a, "nx-note://" + a + "/x");
        seedNote("up-legacy", a, "chroma://" + a + "/l");

        catalogRepo.updateDocument(TENANT, "up-note", Map.of("physical_collection", b));
        catalogRepo.updateDocument(TENANT, "up-legacy", Map.of("physical_collection", b));

        assertThat(physicalCollection("up-note")).isEqualTo(b);
        assertThat(docUri("up-note")).isEqualTo("nx-note://" + b + "/x");
        assertThat(physicalCollection("up-legacy")).isEqualTo(b);
        assertThat(docUri("up-legacy")).as("P2.10: the chroma:// spelling is left on its old segment")
            .isEqualTo("chroma://" + a + "/l");

        seedNote("up-blocked", a, "nx-note://" + a + "/x");
        assertThatThrownBy(() -> catalogRepo.updateDocument(TENANT, "up-blocked", Map.of("physical_collection", b)))
            .isInstanceOfSatisfying(CatalogRepository.SourceUriCollision.class, e -> {
                assertThat(e.holder()).isEqualTo("up-note");
                assertThat(e.getMessage()).contains("up-blocked").contains("up-note");
            });
        assertThat(physicalCollection("up-blocked")).isEqualTo(a);
        assertThat(docUri("up-blocked")).isEqualTo("nx-note://" + a + "/x");
    }

    @Test
    void update_aCallerSourceUriIsStoredCanonical_andTheMoveDoesNotRewriteIt() throws Exception {
        String a = coll("upc-a");
        String b = coll("upc-b");
        register(a, b);
        seedNote("upc-note", a, "nx-note://" + a + "/x");

        catalogRepo.updateDocument(TENANT, "upc-note",
            Map.of("physical_collection", b, "source_uri", "chroma://" + b + "/renamed"));

        assertThat(docUri("upc-note")).isEqualTo("nx-note://" + b + "/renamed");
    }

    @Test
    void updateMany_oneTakenUri_refusesTheWholeRequest() throws Exception {
        String a = coll("um-a");
        String b = coll("um-b");
        register(a, b);
        seedNote("um-free", a, "nx-note://" + a + "/free");
        seedNote("um-taken", a, "nx-note://" + a + "/t");
        seedNote("um-hash", a, "nx-note://" + a + "/h");
        seedNote("um-holder", b, "nx-note://" + b + "/t");

        assertThatThrownBy(() -> catalogRepo.updateDocumentsMany(TENANT, List.of(
                Map.of("tumbler", "um-free", "physical_collection", b),
                Map.of("tumbler", "um-taken", "physical_collection", b),
                Map.of("tumbler", "um-hash", "head_hash", "deadbeef"))))
            .isInstanceOfSatisfying(CatalogRepository.SourceUriCollision.class,
                e -> assertThat(e.holder()).isEqualTo("um-holder"));

        assertThat(physicalCollection("um-free")).isEqualTo(a);
        assertThat(docUri("um-free")).isEqualTo("nx-note://" + a + "/free");
        assertThat(physicalCollection("um-taken")).isEqualTo(a);
        assertThat(headHash("um-hash")).isNotEqualTo("deadbeef");
    }

    @Test
    void updateMany_twoRowsRewritingToOneUri_areRefusedBeforeExecute() throws Exception {
        String a = coll("ud-a");
        String c = coll("ud-c");
        String b = coll("ud-b");
        register(a, c, b);
        seedNote("ud-one", a, "nx-note://" + a + "/same");
        seedNote("ud-two", c, "nx-note://" + c + "/same");

        assertThatThrownBy(() -> catalogRepo.updateDocumentsMany(TENANT, List.of(
                Map.of("tumbler", "ud-one", "physical_collection", b),
                Map.of("tumbler", "ud-two", "physical_collection", b))))
            .isInstanceOf(CatalogRepository.SourceUriCollision.class)
            .hasMessageContaining("nx-note://" + b + "/same");

        assertThat(physicalCollection("ud-one")).isEqualTo(a);
        assertThat(physicalCollection("ud-two")).isEqualTo(c);
    }

    @Test
    void update_aUriTheMoveLeavesUnchangedNeverCollidesWithItself() throws Exception {
        String a = coll("un-a");
        String b = coll("un-b");
        register(a, b);
        seedNote("un-file", a, "file:///papers/un.pdf");
        seedNote("un-exp", a, "nxexp://" + b + "/nx-note://" + a + "/e");
        seedNote("un-dead-holder", b, "nx-note://" + b + "/d");
        tombstone("un-dead-holder");
        seedNote("un-note", a, "nx-note://" + a + "/d");

        catalogRepo.updateDocumentsMany(TENANT, List.of(
            Map.of("tumbler", "un-file", "physical_collection", b),
            Map.of("tumbler", "un-exp", "physical_collection", b),
            Map.of("tumbler", "un-note", "physical_collection", b)));

        assertThat(docUri("un-file")).isEqualTo("file:///papers/un.pdf");
        assertThat(docUri("un-exp")).isEqualTo("nxexp://" + b + "/nx-note://" + a + "/e");
        assertThat(docUri("un-note")).as("a tombstoned holder does not block")
            .isEqualTo("nx-note://" + b + "/d");
        assertThat(physicalCollection("un-file")).isEqualTo(b);
    }

    // ── bivz3 fix round 1 ─────────────────────────────────────────────────────

    /**
     * Test Plan row 558: an aspect or highlight rename does not rewrite a note's URI (Gap 4). RDR-229 P4.0 stage B: from the latch the per-store
     * rename is a no-op after the registry's own rename (the one-row rename rewrites no child row), so the registry row is renamed in place first,
     * as the one-row rename leaves it, and the per-store verbs then change nothing: the three URIs stay byte-identical, and so does the name column.
     */
    @Test
    void aspectAndHighlightRename_leaveEveryUriByteIdentical() throws Exception {
        String a = coll("ar-a");
        String b = coll("ar-b");
        register(a);
        seedNote("ar-note", a, "nx-note://" + a + "/the-title");
        seedAspect("ar-note", a, "notes/other-path.md", "nx-note://" + a + "/notes/other-path.md");
        seedHighlight("ar-note", a, "nx-note://" + a + "/the-title");
        String docBefore = docUri("ar-note");
        String aspectBefore = aspectUri("ar-note");
        String highlightBefore = highlightUri("ar-note");
        assertThat(aspectBefore).as("fixture: the aspect URI is not the catalog URI").isNotEqualTo(docBefore);
        long id = idOf(a);
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            assertThat(DSL.using(su, SQLDialect.POSTGRES).update(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS)
                .set(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.NAME, b)
                .where(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)
                    .and(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.NAME.eq(a))).execute())
                .as("setup: the registry row took its new label, as the one-row rename leaves it").isEqualTo(1);
        }
        assertThat(idOf(b)).isEqualTo(id);

        assertThat(latchedAspectRepo.renameAspectCollection(TENANT, a, b)).as("a no-op: no aspect row is rewritten").isZero();
        assertThat(latchedAspectRepo.renameHighlightsCollection(TENANT, a, b)).as("a no-op: no highlight row is rewritten").isZero();

        assertThat(docUri("ar-note")).isEqualTo(docBefore);
        assertThat(aspectUri("ar-note")).isEqualTo(aspectBefore);
        assertThat(highlightUri("ar-note")).isEqualTo(highlightBefore);
        assertThat(aspectCollection("ar-note")).as("the per-store rename moved nothing: the name column keeps the old label").isEqualTo(a);
    }

    /** Critique S7: a tombstoned mover is not a collision; catalog-016 constrains live rows only. */
    @Test
    void rename_aTombstonedMoverBesideALiveHolderMoves() throws Exception {
        String oldName = coll("rt-old");
        String newName = coll("rt-new");
        String elsewhere = coll("rt-else");
        register(oldName, elsewhere);
        seedNote("rt-dead", oldName, "nx-note://" + oldName + "/t");
        tombstone("rt-dead");
        seedNote("rt-holder", elsewhere, "nx-note://" + newName + "/t");

        latchedCatalogRepo.renameCollection(TENANT, oldName, newName);

        assertThat(docUri("rt-dead")).isEqualTo("nx-note://" + newName + "/t");
        assertThat(docUri("rt-holder")).isEqualTo("nx-note://" + newName + "/t");
    }

    @Test
    void rehome_aTombstonedMoverBesideALiveHolderMoves() throws Exception {
        String src = coll("rtd-src");
        String dst = coll("rtd-dst");
        register(src, dst);
        seedNote("rtd-dead", src, "nx-note://" + src + "/t");
        tombstone("rtd-dead");
        seedNote("rtd-holder", dst, "nx-note://" + dst + "/t");

        catalogRepo.rehomeCollection(TENANT, src, dst);

        assertThat(docUri("rtd-dead")).isEqualTo("nx-note://" + dst + "/t");
        assertThat(physicalCollection("rtd-dead")).isEqualTo(dst);
    }

    /** Item 6: two entries resolving to one target; a move in either one counts. */
    @Test
    void updateMany_aMoveInEitherEntryForOneTargetIsChecked() throws Exception {
        String a = coll("ut-a");
        String b = coll("ut-b");
        register(a, b);
        seedNote("ut-mover", a, "nx-note://" + a + "/t");
        seedNote("ut-holder", b, "nx-note://" + b + "/t");

        for (var entries : List.of(
                List.<Map<String, Object>>of(
                    Map.of("tumbler", "ut-mover", "physical_collection", b),
                    Map.of("tumbler", "ut-mover", "title", "later")),
                List.<Map<String, Object>>of(
                    Map.of("tumbler", "ut-mover", "title", "earlier"),
                    Map.of("tumbler", "ut-mover", "physical_collection", b)))) {
            assertThatThrownBy(() -> catalogRepo.updateDocumentsMany(TENANT, entries))
                .isInstanceOfSatisfying(CatalogRepository.SourceUriCollision.class,
                    e -> assertThat(e.holder()).isEqualTo("ut-holder"));
            assertThat(physicalCollection("ut-mover")).isEqualTo(a);
            assertThat(docUri("ut-mover")).isEqualTo("nx-note://" + a + "/t");
        }
    }

    /** Item 9: an explicit JSON null source_uri is absent: the move still rewrites and still checks. */
    @Test
    void update_aNullSourceUriIsAbsent_theMoveRewritesAndChecks() throws Exception {
        String a = coll("nu-a");
        String b = coll("nu-b");
        register(a, b);
        seedNote("nu-mover", a, "nx-note://" + a + "/t");
        seedNote("nu-blocked", a, "nx-note://" + a + "/h");
        seedNote("nu-holder", b, "nx-note://" + b + "/h");

        Map<String, Object> move = new HashMap<>();
        move.put("physical_collection", b);
        move.put("source_uri", null);
        catalogRepo.updateDocument(TENANT, "nu-mover", move);
        assertThat(docUri("nu-mover")).isEqualTo("nx-note://" + b + "/t");

        assertThatThrownBy(() -> catalogRepo.updateDocument(TENANT, "nu-blocked", new HashMap<>(move)))
            .isInstanceOfSatisfying(CatalogRepository.SourceUriCollision.class,
                e -> assertThat(e.holder()).isEqualTo("nu-holder"));
        assertThat(physicalCollection("nu-blocked")).isEqualTo(a);

        // update_many takes the same two paths.
        seedNote("nu-many", a, "nx-note://" + a + "/m");
        Map<String, Object> manyMove = new HashMap<>(move);
        manyMove.put("tumbler", "nu-many");
        catalogRepo.updateDocumentsMany(TENANT, List.of(manyMove));
        assertThat(docUri("nu-many")).isEqualTo("nx-note://" + b + "/m");
    }

    /**
     * Item 4: an update that does not move a collection resolves the alias once (the SET builder's own
     * read), never a second time for the move pre-check; a move resolves it once too.
     */
    @Test
    void update_resolvesTheAliasOnce_moveOrNot() throws Exception {
        String a = coll("ac-a");
        String b = coll("ac-b");
        register(a, b);
        seedNote("ac-doc", a, "nx-note://" + a + "/t");
        List<String> sql = new ArrayList<>();
        var recorded = new CatalogRepository(new TenantScope(recordingDataSource(svcDs, sql)));

        recorded.updateDocument(TENANT, "ac-doc", Map.of("title", "retitled"));
        assertThat(aliasSelects(sql)).as("a non-move update: the SET builder's one read").isEqualTo(1);

        sql.clear();
        recorded.updateDocument(TENANT, "ac-doc", Map.of("physical_collection", b));
        assertThat(aliasSelects(sql)).as("a move: resolved once, shared with the SET builder").isEqualTo(1);
        assertThat(docUri("ac-doc")).isEqualTo("nx-note://" + b + "/t");
    }

    private static long aliasSelects(List<String> sql) {
        return sql.stream().filter(s -> s.startsWith("select") && s.contains("alias_of")).count();
    }

    /** A DataSource whose connections record the SQL text of every statement prepared on them. */
    private static javax.sql.DataSource recordingDataSource(javax.sql.DataSource real, List<String> sink) {
        return (javax.sql.DataSource) java.lang.reflect.Proxy.newProxyInstance(
            NoteUriMoveTest.class.getClassLoader(), new Class<?>[] {javax.sql.DataSource.class}, (p, m, a) -> {
                Object r = invoke(m, real, a);
                if (m.getName().equals("getConnection") && r instanceof Connection c) {
                    return java.lang.reflect.Proxy.newProxyInstance(
                        NoteUriMoveTest.class.getClassLoader(), new Class<?>[] {Connection.class}, (p2, m2, a2) -> {
                            if (m2.getName().startsWith("prepare") && a2 != null && a2.length > 0
                                    && a2[0] instanceof String s) {
                                sink.add(s.toLowerCase(java.util.Locale.ROOT).replace("\"", "").stripLeading());
                            }
                            return invoke(m2, c, a2);
                        });
                }
                return r;
            });
    }

    private static Object invoke(java.lang.reflect.Method m, Object target, Object[] args) throws Throwable {
        try {
            return m.invoke(target, args);
        } catch (java.lang.reflect.InvocationTargetException e) {
            throw e.getCause();
        }
    }

    private String aspectCollection(String docId) {
        return tenantScope.withTenant(TENANT, ctx -> ctx.select(DOCUMENT_ASPECTS.COLLECTION)
            .from(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.DOC_ID.eq(docId)).fetchOne(0, String.class));
    }

    // ── helpers ───────────────────────────────────────────────────────────────

    private String headHash(String tumbler) {
        return tenantScope.withTenant(TENANT, ctx -> ctx.select(CATALOG_DOCUMENTS.HEAD_HASH)
            .from(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler)).fetchOne(0, String.class));
    }

    private long idOf(String label) {
        return tenantScope.withTenant(TENANT, ctx -> dev.nexus.service.db.CollectionIds.require(ctx, TENANT, label));
    }

    private String labelOfId(long id) {
        return tenantScope.withTenant(TENANT, ctx -> ctx.select(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.NAME)
            .from(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS)
            .where(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(0, String.class));
    }

    private static String coll(String slug) {
        return "knowledge__" + slug + "__minilm-l6-v2-384__v1";
    }

    private void register(String... names) throws Exception {
        try (Connection su = pg.createConnection("")) {
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            for (String n : names) PgContainerHelper.insertCollection(dsl, TENANT, n);
        }
    }

    private void seedNote(String tumbler, String collection, String uri) throws Exception {
        if (uri.startsWith("chroma://")) {
            // A legacy row as the backfill finds it: written below the repository, which
            // would store the nx-note:// spelling.
            catalogRepo.upsertDocument(TENANT, Map.of(
                "tumbler", tumbler, "title", tumbler, "content_type", "knowledge",
                "corpus", "knowledge", "physical_collection", collection));
            setUri(tumbler, uri);
            return;
        }
        catalogRepo.upsertDocument(TENANT, Map.of(
            "tumbler", tumbler, "title", tumbler, "content_type", "knowledge",
            "corpus", "knowledge", "physical_collection", collection, "source_uri", uri));
    }

    private void seedAspect(String docId, String collection, String sourcePath, String uri) {
        Map<String, Object> body = new HashMap<>();
        body.put("doc_id", docId);
        body.put("collection", collection);
        body.put("source_path", sourcePath);
        body.put("source_uri", uri);
        body.put("extracted_at", TS);
        body.put("model_version", "test");
        body.put("extractor_name", "test");
        body.put("confidence", 0.9);
        aspectRepo.upsertAspect(TENANT, body);
    }

    private void seedHighlight(String docId, String collection, String uri) {
        aspectRepo.upsertHighlight(TENANT, Map.of(
            "doc_id", docId, "collection", collection, "source_uri", uri,
            "highlights_md", "- a highlight", "ingested_at", TS));
    }

    private void tombstone(String tumbler) throws Exception {
        try (Connection su = pg.createConnection("")) {
            DSL.using(su, SQLDialect.POSTGRES).update(CATALOG_DOCUMENTS)
                .set(CATALOG_DOCUMENTS.DELETED_AT, java.time.OffsetDateTime.now())
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT).and(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler)))
                .execute();
        }
    }

    private void setUri(String tumbler, String uri) throws Exception {
        try (Connection su = pg.createConnection("")) {
            DSL.using(su, SQLDialect.POSTGRES).update(CATALOG_DOCUMENTS)
                .set(CATALOG_DOCUMENTS.SOURCE_URI, uri)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT).and(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler)))
                .execute();
        }
    }

    private String docUri(String tumbler) {
        return tenantScope.withTenant(TENANT, ctx -> ctx.select(CATALOG_DOCUMENTS.SOURCE_URI)
            .from(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler)).fetchOne(0, String.class));
    }

    private String aspectUri(String docId) {
        return tenantScope.withTenant(TENANT, ctx -> ctx.select(DOCUMENT_ASPECTS.SOURCE_URI)
            .from(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.DOC_ID.eq(docId)).fetchOne(0, String.class));
    }

    private String highlightUri(String docId) {
        return tenantScope.withTenant(TENANT, ctx -> ctx.select(DOCUMENT_HIGHLIGHTS.SOURCE_URI)
            .from(DOCUMENT_HIGHLIGHTS).where(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId)).fetchOne(0, String.class));
    }

    private String physicalCollection(String tumbler) {
        return tenantScope.withTenant(TENANT, ctx -> ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION)
            .from(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler)).fetchOne(0, String.class));
    }

    private List<String> manifestCollections(String tumbler) {
        return tenantScope.withTenant(TENANT, ctx -> ctx.select(CATALOG_DOCUMENT_CHUNKS.COLLECTION)
            .from(CATALOG_DOCUMENT_CHUNKS).where(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(tumbler)).fetch(0, String.class));
    }

    private int chunkCount(String collection) {
        return tenantScope.withTenant(TENANT, ctx -> ctx.fetchCount(CHUNKS, CHUNKS.COLLECTION.eq(collection)));
    }

    /** Every (table.column) in nexus whose text value contains {@code needle}, over all source_uri columns. */
    private List<String> columnsHolding(String needle) throws Exception {
        try (Connection su = pg.createConnection("")) {
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            var col = DSL.field(DSL.name("columns", "table_name"), String.class);
            var tables = dsl.select(col).from(DSL.table(DSL.name("information_schema", "columns")).as("columns"))
                .join(DSL.table(DSL.name("information_schema", "tables")).as("tables"))
                .on(DSL.field(DSL.name("tables", "table_name"), String.class).eq(col)
                    .and(DSL.field(DSL.name("tables", "table_schema"), String.class)
                        .eq(DSL.field(DSL.name("columns", "table_schema"), String.class))))
                .where(DSL.field(DSL.name("columns", "table_schema"), String.class).eq("nexus"))
                .and(DSL.field(DSL.name("columns", "column_name"), String.class).eq("source_uri"))
                .and(DSL.field(DSL.name("tables", "table_type"), String.class).eq("BASE TABLE"))
                .fetch(0, String.class);
            assertThat(tables).as("the sweep must see the URI columns it checks").contains("catalog_documents");
            List<String> hits = new ArrayList<>();
            for (String t : tables) {
                boolean holds = dsl.fetchExists(dsl.selectOne().from(DSL.table(DSL.name("nexus", t)))
                    .where(DSL.function("strpos", Integer.class,
                        DSL.field(DSL.name("source_uri"), String.class), DSL.val(needle)).gt(0)));
                if (holds) hits.add(t + ".source_uri");
            }
            return hits;
        }
    }
}
