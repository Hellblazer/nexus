// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.P31CheckReplay;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;

/**
 * RDR-229 P4.1 phase C, round 4 (nexus-p2m1x.35, P41-C): {@code nexus.rdr229_restamp} on a table with TWO name columns when only one of them is
 * gone. chash_remap (source_collection, target_collection) and reembed_jobs are the two such tables; the drop move takes neither column, so the
 * state is made by hand here, on this class's own store (the migrated head schema, name columns present): the stamp move of chash_remap is
 * registered and complete, {@code target_collection} is dropped (its CHECK goes with it), and the sibling CHECK
 * {@code chash_remap_source_collection_id_check} is NOT VALID, as the expand leaves it.
 *
 * <p>The function's probe loop then skips the row of the dropped column and could probe the surviving one, find no orphan, and register a rerun of
 * the stamp move. That rerun's vectors-070 template names BOTH columns, so it could not run. The function refuses when ANY name column of the table
 * is gone: it says so, names the CHECK that is still NOT VALID and that it needs VALIDATE CONSTRAINT (the id column survives), and registers nothing.
 *
 * <p>The function is vectors-092-1 (vectors-091 is develop's P4.3 reembed changeset; this one was vectors-091-1 until the rebase onto it).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229RestampDroppedNameColumnIntegrationTest {

    private static final Table<?> MOVES = DSL.table(DSL.name("nexus", "data_moves"));
    private static final Table<?> REMAP = DSL.table(DSL.name("nexus", "chash_remap"));
    private static final String SOURCE_CHECK = "chash_remap_source_collection_id_check";

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.start();
        su = pg.createConnection("");
        su.setAutoCommit(true);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    private static Field<String> text(String name) {
        return DSL.field(DSL.name(name), String.class);
    }

    private String restamp(String table) {
        return ctx.select(DSL.function(DSL.name("nexus", "rdr229_restamp"), SQLDataType.VARCHAR, DSL.val(table))).fetchOne(0, String.class);
    }

    @Test
    void aTwoNameTableThatLostOneNameColumnRefusesNamesTheCheckToValidateAndRegistersNothing() {
        // the expand's state: both CHECKs present and NOT VALID over no row; the stamp move registered and complete
        P31CheckReplay.lift(ctx, "vectors-068-14");
        P31CheckReplay.restore(ctx, "vectors-068-14");
        ctx.deleteFrom(MOVES).execute();   // the boot registered the stamp moves, unfinished: this test registers its own, complete
        ctx.insertInto(MOVES)
            .set(text("label"), "rdr229-stamp-chash_remap").set(text("template"), "T").set(text("driving_schema"), "nexus")
            .set(text("driving_table"), "chash_remap")
            .set(DSL.field(DSL.name("chunk_size"), Integer.class), 7).set(DSL.field(DSL.name("sleep_ms"), Integer.class), 11)
            .set(DSL.field(DSL.name("statement_timeout_ms"), Integer.class), 12_345)
            .set(text("verification"), "V").set(text("on_complete"), "C").set(text("changeset_id"), "cs")
            .set(DSL.field(DSL.name("completed_at"), SQLDataType.TIMESTAMPWITHTIMEZONE), OffsetDateTime.now()).execute();
        assertThat(PgCatalogProbes.constraintValidated(ctx, SOURCE_CHECK)).as("non-vacuity: the sibling CHECK is NOT VALID").isFalse();
        assertThat(restamp("chash_remap")).as("control: with both name columns present and no orphan the move is registered again")
            .isEqualTo("registered: rdr229-stamp-chash_remap-rerun-1");
        ctx.deleteFrom(MOVES).where(text("label").eq("rdr229-stamp-chash_remap-rerun-1")).execute();

        ctx.alterTable(REMAP).dropColumn(DSL.name("target_collection")).execute();
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chash_remap", "target_collection")).as("the plant: one name column is gone").isFalse();
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chash_remap", "source_collection")).as("the plant: its sibling is not").isTrue();
        assertThat(PgCatalogProbes.constraintValidated(ctx, SOURCE_CHECK)).as("the sibling CHECK is still NOT VALID").isFalse();
        int movesBefore = ctx.fetchCount(MOVES);

        String answer = restamp("chash_remap");

        assertThat(answer).as("rdr229_restamp('chash_remap') with one of its two name columns gone")
            .startsWith("not registered: chash_remap has lost a name column").contains(SOURCE_CHECK).contains("VALIDATE CONSTRAINT");
        assertThat(ctx.fetchCount(MOVES)).as("nothing was registered").isEqualTo(movesBefore);
    }
}
