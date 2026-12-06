// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.jooq.binding.Vector;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.nio.charset.StandardCharsets;
import java.sql.Connection;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-s80u9 (7.77.0 shakeout N5): {@code nx collection rename A B} followed by {@code nx collection delete B}
 * left a ghost registry row for A.
 *
 * <p>A retired row A ({@code superseded_by = B}) that holds nothing is debris once B is deleted, and the ghost sweep
 * (and {@code nx doctor}'s "Ghost collections" row) counted it. Deleting B removes the retired rows that name it and
 * hold no content. A retired row that still holds content (a plain supersede moves nothing) is the data's only home
 * and stays.
 *
 * <p>RDR-229 P4.0 stage B: the name-path rename that used to leave A behind as an empty tombstone is retired; the
 * one-row rename changes the registry row's label and leaves no second row. A retired predecessor now comes from a
 * supersede of an empty source ({@link #retire}), the same shape on the registry (installs that renamed before the
 * stage still carry such rows). The rename tests here pin what the one-row rename leaves: one row, the new label.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CatalogDeleteRetiredPredecessorTest {

    private static final String SVC_ROLE = "svc_del_retired";
    private static final String SVC_PASS = "svc_del_retired_pass";

    PostgreSQLContainer<?> pg;
    com.zaxxer.hikari.HikariDataSource svcDs;
    CatalogRepository repo;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(cfg);
        // RDR-229 P4.0 stage B: the store is latched (the one-row rename runs only past the latch). A rename leaves no tombstone, so the retired
        // predecessors these tests are about come from a supersede, the only writer of one now
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            LatchedRename.latch(DSL.using(su, SQLDialect.POSTGRES), false);   // production shape: the chunk name keys stay until P4.1
        }
        repo = new CatalogRepository(new TenantScope(svcDs), () -> true, LatchedRename.guard());
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    @Test
    void renameThenDeleteTheSuccessor_leavesNoRowForTheOldName_andNoGhost() throws Exception {
        String tenant = "del-retired-a";
        String a = "knowledge__drp-a__minilm-l6-v2-384__v1";
        String b = "knowledge__drp-a__minilm-l6-v2-384__v2";
        seed(tenant, a, true);

        repo.renameCollection(tenant, a, b);
        assertThat(rowNames(tenant)).as("the one-row rename moves A's row to B's label and leaves no tombstone")
            .contains(b).doesNotContain(a);

        repo.deleteCollection(tenant, b);

        assertThat(rowNames(tenant)).as("neither name is left in the registry").doesNotContain(a, b);
        assertThat(repo.sweepGhostsAndMarkDormant(tenant, true).ghostNames())
            .as("nx doctor's Ghost collections row reads zero").isEmpty();
    }

    @Test
    void aChainOfRetiredRows_isRemovedWhole_whenTheLastSuccessorIsDeleted() throws Exception {
        String tenant = "del-retired-chain";
        String a = "knowledge__drp-c__minilm-l6-v2-384__v1";
        String b = "knowledge__drp-c__minilm-l6-v2-384__v2";
        String c = "knowledge__drp-c__minilm-l6-v2-384__v3";
        retireChain(tenant, a, b, c);
        assertThat(rowNames(tenant)).contains(a, b, c);

        repo.deleteCollection(tenant, c);

        // B named C and A named B: once C goes, B is debris, and once B goes, so is A.
        assertThat(rowNames(tenant)).doesNotContain(a, b, c);
    }

    @Test
    void aRetiredRowThatStillHoldsContent_isKept_whenItsSuccessorIsDeleted() throws Exception {
        String tenant = "del-retired-keep";
        String a = "knowledge__drp-k__minilm-l6-v2-384__v1";
        String b = "knowledge__drp-k__minilm-l6-v2-384__v2";
        seed(tenant, a, true);
        seed(tenant, b, false);
        // A plain supersede moves nothing: A keeps its chunks and now names B as its successor.
        repo.supersedeCollection(tenant, a, b, null);

        repo.deleteCollection(tenant, b);

        assertThat(rowNames(tenant)).as("A is the only home of its chunk, so its row stays").contains(a);
    }

    @Test
    void anotherTenantsRetiredRowNamingTheSameSuccessorName_isUntouched() throws Exception {
        String t1 = "del-retired-t1";
        String t2 = "del-retired-t2";
        String a = "knowledge__drp-t__minilm-l6-v2-384__v1";
        String b = "knowledge__drp-t__minilm-l6-v2-384__v2";
        retire(t1, a, b);
        retire(t2, a, b);

        repo.deleteCollection(t1, b);

        assertThat(rowNames(t1)).doesNotContain(a, b);
        assertThat(rowNames(t2)).as("tenant 2 still holds B, and A's tombstone names it").contains(a, b);
    }

    @Test
    void deletingTheSuccessorWithKeepQuarantine_keepsTheTombstone_theReindexPath() throws Exception {
        // nx collection reindex deletes with keep_quarantine=true and re-registers the SAME name straight away,
        // so the tombstone still names a live successor and is the redirect `nx collection info A` reads.
        String tenant = "del-retired-reindex";
        String a = "knowledge__drp-r__minilm-l6-v2-384__v1";
        String b = "knowledge__drp-r__minilm-l6-v2-384__v2";
        retire(tenant, a, b);

        repo.deleteCollection(tenant, b, true);

        assertThat(rowNames(tenant)).as("A's tombstone survives a reindex of B").contains(a).doesNotContain(b);
        assertThat(supersededBy(tenant, a)).isEqualTo(b);

        // And the default (false) still removes it: the keep is the explicit opt-out.
        seed(tenant, b, false);
        // the registration of the name again re-points the tombstones that name it (CollectionTombstones.repointTombstonesNaming); the raw seed does not,
        // and a tombstone is its successor's by id (P4.0 stage B), so the test does what the registration does
        repointTombstoneAt(tenant, a, b);
        repo.deleteCollection(tenant, b, false);
        assertThat(rowNames(tenant)).doesNotContain(a, b);
    }

    @Test
    void aRetiredRowWhoseRowsSitInQuarantine_isKept_whenItsSuccessorIsDeleted() throws Exception {
        // The QuarantineOrigin.holdsRowsOf arm of the removal predicate: A holds no content of its own, but a
        // registered quarantine collection holds a row that is A's, and A's registry row is that row's only origin.
        String tenant = "del-retired-quar";
        String a = "knowledge__drp-q__minilm-l6-v2-384__v1";
        String b = "knowledge__drp-q__minilm-l6-v2-384__v2";
        retire(tenant, a, b);
        String sibling = "quarantine-" + a;
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(ctx, tenant, sibling);
            String hex = dev.nexus.service.db.Chash.ofText(sibling + "/kept").toHex();
            PgContainerHelper.insertChunks(ctx, tenant, sibling, java.util.List.of(hex),
                java.util.List.of("kept text"), java.util.List.of(new float[384]),
                java.util.List.of(java.util.Map.of("origin_collection", a, "origin_collection_id", String.valueOf(idOf(ctx, tenant, a)),
                    "quarantined_at", "2026-09-01T00:00:00Z")));
        }

        repo.deleteCollection(tenant, b);

        assertThat(rowNames(tenant)).as("A is the origin of a quarantined row, so its row stays").contains(a);
    }

    // ── ghost sweep: a tombstone with a live successor is a redirect, not a ghost ──

    @Test
    void theGhostSweep_keepsATombstoneWhoseSuccessorIsLive_inDryRunAndApply() throws Exception {
        String tenant = "sweep-retired-live";
        String a = "knowledge__sw-a__minilm-l6-v2-384__v1";
        String b = "knowledge__sw-a__minilm-l6-v2-384__v2";
        retire(tenant, a, b);

        var dry = repo.sweepGhostsAndMarkDormant(tenant, true);
        assertThat(dry.ghostNames()).as("nx doctor's Ghost collections row reads zero after a retire").isEmpty();
        assertThat(dry.ghostsDeleted()).isZero();

        var applied = repo.sweepGhostsAndMarkDormant(tenant, false);
        assertThat(applied.ghostNames()).isEmpty();
        assertThat(rowNames(tenant)).as("--apply does not delete the redirect").contains(a, b);
        assertThat(supersededBy(tenant, a)).isEqualTo(b);
    }

    @Test
    void theGhostSweep_stillReclaimsATombstoneWhoseSuccessorIsGone() throws Exception {
        String tenant = "sweep-retired-dangling";
        String a = "knowledge__sw-d__minilm-l6-v2-384__v1";
        String b = "knowledge__sw-d__minilm-l6-v2-384__v2";
        retire(tenant, a, b);
        // keep_quarantine skips the tombstone removal (the reindex path), so B is gone and A names nothing.
        repo.deleteCollection(tenant, b, true);
        assertThat(rowNames(tenant)).contains(a).doesNotContain(b);

        assertThat(repo.sweepGhostsAndMarkDormant(tenant, true).ghostNames()).containsExactly(a);
        assertThat(repo.sweepGhostsAndMarkDormant(tenant, false).ghostNames()).containsExactly(a);
        assertThat(rowNames(tenant)).doesNotContain(a);
    }

    @Test
    void theGhostSweep_keepsEveryRowOfAChainWhileTheLastSuccessorIsLive() throws Exception {
        String tenant = "sweep-retired-chain";
        String a = "knowledge__sw-c__minilm-l6-v2-384__v1";
        String b = "knowledge__sw-c__minilm-l6-v2-384__v2";
        String c = "knowledge__sw-c__minilm-l6-v2-384__v3";
        retireChain(tenant, a, b, c);

        var result = repo.sweepGhostsAndMarkDormant(tenant, false);

        assertThat(result.ghostNames()).isEmpty();
        assertThat(rowNames(tenant)).contains(a, b, c);
    }

    // ── fixture ──────────────────────────────────────────────────────────────

    /** {@code from} retired by a supersede onto {@code to}: an empty retired row naming a successor that holds the content. */
    private void retire(String tenant, String from, String to) throws Exception {
        seed(tenant, from, false);
        seed(tenant, to, true);
        repo.supersedeCollection(tenant, from, to, null);
    }

    /** {@code names} in order, each retired onto the next, every row empty but the last (the live end of the chain). */
    private void retireChain(String tenant, String... names) throws Exception {
        for (int i = 0; i < names.length - 1; i++) {
            seed(tenant, names[i], false);
        }
        seed(tenant, names[names.length - 1], true);
        for (int i = 0; i < names.length - 1; i++) {
            repo.supersedeCollection(tenant, names[i], names[i + 1], null);
        }
    }

    private java.util.List<String> rowNames(String tenant) throws Exception {
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            return ctx.select(CATALOG_COLLECTIONS.NAME).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).fetch(CATALOG_COLLECTIONS.NAME);
        }
    }

    private static Long idOf(DSLContext ctx, String tenant, String name) {
        return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant).and(CATALOG_COLLECTIONS.NAME.eq(name))).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    private void repointTombstoneAt(String tenant, String tombstone, String successor) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, idOf(ctx, tenant, successor))
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant).and(CATALOG_COLLECTIONS.NAME.eq(tombstone))).execute();
        }
    }

    private String supersededBy(String tenant, String name) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).select(CATALOG_COLLECTIONS.SUPERSEDED_BY)
                .from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant).and(CATALOG_COLLECTIONS.NAME.eq(name)))
                .fetchOne(0, String.class);
        }
    }

    /** Register {@code name} under {@code tenant}, optionally with one chunk in it. Superuser; bypasses RLS. */
    private void seed(String tenant, String name, boolean withChunk) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(ctx, tenant, name);
            if (withChunk) {
                float[] v = new float[384];
                java.util.Arrays.fill(v, 0.1f);
                String label = ("ab" + Math.abs((tenant + name).hashCode()) + "0".repeat(32)).substring(0, 32);
                PgContainerHelper.insertChunk384(ctx, tenant, name,
                    label.replaceAll("[^0-9a-f]", "a").getBytes(StandardCharsets.US_ASCII), Vector.of(v));
            }
        }
    }
}
