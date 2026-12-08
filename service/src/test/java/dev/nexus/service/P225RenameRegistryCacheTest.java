// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.CollectionRegistry;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.PgVectorRepository;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.PartitionScratch.expectedName;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-225 Phase 2 Step 1 (nexus-3wh8d.13), kept through RDR-229 P4.0 stage B (nexus-p2m1x.34): a catalog rename onto a retired row of the new label,
 * whose collection has another model, does not serve the new label from the registry row cached before the rename. It lives apart from
 * {@code P225WritePathIntegrationTest} because a rename needs a LATCHED store (the foreign keys on the registry's name dropped: {@link LatchedRename#latch}),
 * and that class asserts, on the same store, the composite foreign key a latched store no longer has.
 *
 * <p>The one-row rename keeps the renamed row's id and its model, deletes the retired row of the label it takes, and moves no chunk: the chunk stays
 * under the id it was filed with, which is now the new label's.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class P225RenameRegistryCacheTest {

    private static final String SVC_ROLE = "svc_p225_rename_cache";
    private static final String SVC_PASS = "svc_p225_rename_cache_pass";
    private static final String TA = "p225rc-a";
    private static final String CODE_3 = "voyage-code-3";
    private static final String CONTEXT_3 = "voyage-context-3";

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    TenantScope scope;
    CatalogRepository plain;
    CatalogRepository latched;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
            su.setAutoCommit(true);
            LatchedRename.latch(dsl(su), false);   // production shape: the chunk name keys stay until P4.1
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.seedServiceToken(dsl(su), "tok-p225rc-a", TA, "p225rc");   // the trigger makes the tenant's leaves
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        scope = new TenantScope(svcDs);
        plain = new CatalogRepository(scope);
        latched = new CatalogRepository(scope, () -> true, LatchedRename.guard());
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    private static DSLContext dsl(Connection c) {
        return DSL.using(c, SQLDialect.POSTGRES);
    }

    private static String h(int n) {
        return String.format("%064x", n);
    }

    private void register(String collection, String model) {
        plain.upsertCollection(TA, Map.of("name", collection, "content_type", collection.substring(0, collection.indexOf("__")),
            "owner_id", "p225rc-" + collection.split("__")[1], "embedding_model", model, "model_version", "v1"));
    }

    private void chunk(String collection, int n, String text) {
        var embedder = new PgVectorRepositoryContractTest.FakeEmbedder(1024);
        new PgVectorRepository(scope, embedder, embedder).upsertChunks(TA, collection, List.of(h(n)), List.of(text), List.of(Map.of()));
    }

    /** The chunks filed under the collection {@code label} names now, by the registry id (a one-row rename moves no chunk's name column). */
    private long countIn(String label) throws Exception {
        try (Connection su = pg.createConnection("")) {
            var ctx = dsl(su);
            return ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(TA), CHUNKS.COLLECTION_ID.eq(CollectionIds.require(ctx, TA, label)));
        }
    }

    private String leafHolding(String label) throws Exception {
        try (Connection su = pg.createConnection("")) {
            var ctx = dsl(su);
            return ctx.select(DSL.field(DSL.name("tableoid")).cast(org.jooq.impl.DefaultDataType.getDefaultDataType("regclass")).cast(String.class))
                .from(CHUNKS).where(CHUNKS.TENANT_ID.eq(TA)).and(CHUNKS.COLLECTION_ID.eq(CollectionIds.require(ctx, TA, label)))
                .limit(1).fetchOne(0, String.class);
        }
    }

    @Test
    void catalogRename_ontoARetiredRowOfAnotherModel_isNotServedFromAStaleRegistryRow() throws Exception {
        String x = "code__w10x__voyage-code-3__v1";
        String y = "docs__w10y__voyage-context-3__v1";
        register(x, CODE_3);
        register(y, CONTEXT_3);
        // Retire y as a superseded row (empty), so renaming x onto it deletes it and gives its label to x's row, with x's model.
        long xId;
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            CollectionIdSeeds.supersede(dsl(su), TA, y, "somewhere-else");
            xId = CollectionIds.require(dsl(su), TA, x);
        }
        chunk(x, 81, "to move");
        assertThat(CollectionRegistry.lookup(scope, TA, y).embeddingModel()).as("cached with the old model").isEqualTo(CONTEXT_3);

        latched.renameCollection(TA, x, y);

        assertThat(CollectionRegistry.lookup(scope, TA, y).embeddingModel()).as("re-read after the rename").isEqualTo(CODE_3);
        try (Connection su = pg.createConnection("")) {
            assertThat(CollectionIds.require(dsl(su), TA, y)).as("the renamed row keeps its id").isEqualTo(xId);
        }
        assertThat(countIn(y)).as("the chunk stays under the id it was filed with, now the new label's").isEqualTo(1);
        assertThat(leafHolding(y)).endsWith(expectedName("chunks", CODE_3, TA));
        // A write now lands under the row's model.
        chunk(y, 82, "after the rename");
        assertThat(countIn(y)).isEqualTo(2);
    }
}
