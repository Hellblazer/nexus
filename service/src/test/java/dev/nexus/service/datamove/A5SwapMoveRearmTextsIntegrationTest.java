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

    @Test
    void theChildrensRestampAndVerificationRunAfterTheDropMoveDroppedTheNameColumns() throws Exception {
        for (String child : Rdr229SwapMove.CHILD_TABLES) {
            assertThat(textOf("template", child)).as("non-vacuity: the validation move of " + child + " is registered").isNotNull();
        }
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
