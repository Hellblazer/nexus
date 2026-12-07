// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.vectors.Rdr229SwapMove;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;

/**
 * RDR-229 P4.1 A5 (nexus-p2m1x.35): the child validation moves the chunks swap registers ({@link Rdr229SwapMove#validationLabel}) carry a re-stamp text
 * and its verification that name the child's name column ({@code collection}, {@code source_collection}). Step 2 drops that column. An operator who re-arms
 * one of those moves after the drop would run a text that fails 42703 on every attempt, as F's {@code Rdr229ChunksFk} registry texts did after step 5. The
 * texts read the column through {@code to_jsonb(t)}, NULL where it is gone: with the column there they stamp as they always did, without it they find nothing.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class A5SwapMoveRearmTextsIntegrationTest {

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;

    @BeforeAll
    void boot() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    private String textOf(String column, String child) {
        return ctx.select(DSL.field(DSL.name(column), String.class)).from(DSL.table(DSL.name("nexus", "data_moves")))
            .where(DSL.field(DSL.name("label"), String.class).eq(Rdr229SwapMove.validationLabel(child)))
            .fetchOne(0, String.class);
    }

    /**
     * Before the drop the same text still stamps: a manifest row whose id was nulled (its two CHECKs dropped inside one transaction that is rolled back
     * after, so the store stays as the drop move expects it) is given the registry id of its name. The seeded rows stay (committed).
     */
    private void stampsWhileTheNameColumnExists() throws Exception {
        String tenant = "a5sw-pre";
        String label = "knowledge__a5swpre__minilm-l6-v2-384__v1";
        String hexChash = dev.nexus.service.db.Chash.ofText("a5 swap move pre-drop").toHex();
        var manifest = DSL.table(DSL.name("nexus", "catalog_document_chunks"));
        var idCol = DSL.field(DSL.name("nexus", "catalog_document_chunks", "collection_id"), Long.class);
        var tenantCol = DSL.field(DSL.name("nexus", "catalog_document_chunks", "tenant_id"), String.class);
        // the rows are seeded and committed (a deferred foreign key check pending in the same transaction would refuse the ALTER below)
        dev.nexus.service.PgContainerHelper.insertCollection(ctx, tenant, label);
        dev.nexus.service.PgContainerHelper.insertChunks(ctx, tenant, label, java.util.List.of(hexChash), java.util.List.of("pre"),
            java.util.List.of(new float[384]), java.util.List.of(java.util.Map.<String, Object>of()));
        dev.nexus.service.PgContainerHelper.ownChunks(ctx, tenant, label, hexChash);
        su.setAutoCommit(false);
        try {
            Long registryId = ctx.select(DSL.field(DSL.name("nexus", "catalog_collections", "collection_id"), Long.class))
                .from(DSL.table(DSL.name("nexus", "catalog_collections")))
                .where(DSL.field(DSL.name("nexus", "catalog_collections", "tenant_id"), String.class).eq(tenant))
                .and(DSL.field(DSL.name("nexus", "catalog_collections", "name"), String.class).eq(label)).fetchOne(0, Long.class);
            for (String check : java.util.List.of("catalog_document_chunks_collection_id_check", "catalog_document_chunks_collection_id_not_null")) {
                ctx.alterTable(manifest).dropConstraintIfExists(DSL.name(check)).execute();
            }
            assertThat(ctx.update(manifest).set(idCol, (Long) null).where(tenantCol.eq(tenant)).execute())
                .as("setup: the manifest row's id is nulled").isEqualTo(1);
            MoveSql.runOnComplete(su, textOf("template", "catalog_document_chunks")
                .replace("<driving_table>", "nexus.catalog_document_chunks t").replace("<chunking_clause>", "t.tenant_id = '" + tenant + "'"));
            assertThat(ctx.select(idCol).from(manifest).where(tenantCol.eq(tenant)).fetchOne(0, Long.class))
                .as("while the name column exists the text stamps the registry id of the row's name").isEqualTo(registryId);
        } finally {
            su.rollback();
            su.setAutoCommit(true);
        }
    }

    @Test
    void theChildrensRestampAndVerificationRunAfterTheDropMoveDroppedTheNameColumns() throws Exception {
        for (String child : Rdr229SwapMove.CHILD_TABLES) {
            assertThat(textOf("template", child)).as("non-vacuity: the validation move of " + child + " is registered").isNotNull();
        }
        stampsWhileTheNameColumnExists();
        su.setAutoCommit(false);
        try {
            P41RealDrop.apply(su);
            su.commit();
        } finally {
            su.setAutoCommit(true);
        }
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "catalog_document_chunks", "collection")).as("the real on_complete ran").isFalse();

        for (String child : Rdr229SwapMove.CHILD_TABLES) {
            String template = textOf("template", child).replace("<driving_table>", "nexus." + child + " t").replace("<chunking_clause>", "t.tenant_id IS NOT NULL");
            String verification = textOf("verification", child).replace("$1", "NULL::text");
            // MoveSql runs a move's text as the worker does (the sanctioned raw-SQL path); a text that names a missing column raises 42703
            su.setAutoCommit(false);
            try {
                MoveSql.runOnComplete(su, template);
                MoveSql.runOnComplete(su, verification);
                su.commit();
            } catch (Exception e) {
                su.rollback();
                throw e;
            } finally {
                su.setAutoCommit(true);
            }
        }
    }
}
