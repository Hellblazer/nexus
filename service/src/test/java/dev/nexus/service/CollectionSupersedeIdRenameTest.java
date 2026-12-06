// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionTombstones;
import dev.nexus.service.db.TenantScope;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.SQLException;
import java.util.Map;
import java.util.function.Function;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P3.1 stage 2b (nexus-p2m1x.17), residual R7 (nexus-p2m1x.46), kept through RDR-229 P4.0 stage B (nexus-p2m1x.34): a rename onto the label a
 * tombstone names re-points that tombstone at the renamed row. It lives apart from {@link CollectionSupersedeIdTest} because a rename needs a LATCHED
 * store, and that class's other tests are about the writers and readers BEFORE the latch (the by-name repair arm, the unstamped tombstone), which a
 * latch row in the store would change (liveness reads by id alone from the latch row: {@code RegistryLive}).
 *
 * <p>The name path made a new row at the new label and re-pointed the tombstone at its new id. The one-row rename moves the renamed collection's own
 * row to the label, keeps its id, and re-points the tombstone at that id: the tombstone ends naming the id the renamed row already had.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CollectionSupersedeIdRenameTest {

    private static final String T = "ss-id-rn";
    private static final String SVC_ROLE = "svc_ss_id_rn";
    private static final String SVC_PASS = "svc_ss_id_rn_pass";

    PostgreSQLContainer<?> pg;
    com.zaxxer.hikari.HikariDataSource svcDs;
    CatalogRepository repo;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
            su.setAutoCommit(true);
            LatchedRename.latchKeepingChunkKeys(DSL.using(su, SQLDialect.POSTGRES));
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
        repo = new CatalogRepository(new TenantScope(svcDs), () -> true, LatchedRename.guard());
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    private <R> R su(Function<DSLContext, R> work) {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return work.apply(DSL.using(c, SQLDialect.POSTGRES));
        } catch (SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String name(String stem) {
        return "knowledge__" + stem + "__minilm-l6-v2-384__v1";
    }

    private void register(String... names) {
        su(ctx -> {
            for (String n : names) PgContainerHelper.insertCollection(ctx, T, n);
            return null;
        });
    }

    /** A registered collection that holds content: one document homed in it. */
    private void registerWithDocument(String collection) {
        register(collection);
        repo.upsertDocument(T, Map.of("tumbler", "doc-" + collection, "title", "holds content", "content_type", "paper",
            "corpus", "knowledge", "physical_collection", collection, "chunk_count", 0));
    }

    private Long id(String name) {
        return su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    private Long supersededId(String name) {
        return su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
    }

    @Test
    void aRenameOntoANameATombstoneNames_repointsTheTombstoneAtTheRenamedRow() {
        String t = name("p5-t"), gone = name("p5-gone"), x = name("p5-x");
        registerWithDocument(t);
        register(gone, x);
        repo.supersedeCollection(T, t, gone, "");
        repo.deleteCollection(T, gone);
        assertThat(supersededId(t)).as("setup: the successor is gone, so the tombstone names its own id").isEqualTo(id(t));
        long xId = id(x);

        repo.renameCollection(T, x, gone);

        assertThat(id(gone)).as("the one-row rename keeps the renamed row's id").isEqualTo(xId);
        assertThat(supersededId(t)).as("the renamed row is the one the name t names").isEqualTo(xId);
        int violations = su(ctx -> CollectionTombstones.invariantViolations(ctx, T));
        assertThat(violations).as("after the rename: catalog_collections rows that break the superseded_by invariant").isZero();
    }
}
