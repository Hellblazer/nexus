// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.P41DropGuard;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 1, review 7f85e7be7f finding 3): the rollbacks of vectors-088 (23 changesets), vectors-090 (15), vectors-091 (2), vectors-092 (1) and vectors-093 (1) refuse with
 * 55000 once the drop move is registered, in the state it has right after registration, and change nothing; without the row they run as before.
 * Modelled on {@code Rdr229P31DownStepIntegrationTest#everyVectors068RollbackRefusesOnceTheP41DropMoveIsRegistered_andRunsAsBeforeWithoutIt}.
 * The text is {@link Rdr229P41RollbackGuardsTest}'s; the checksum claim is there too.
 */
class Rdr229P41RollbackGuardsIntegrationTest {

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;

    @BeforeEach
    void start() throws Exception {
        pg = PgContainerHelper.start();
        su = pg.createConnection("");
        su.setAutoCommit(true);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
    }

    @AfterEach
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    private interface Action {
        void run() throws Exception;
    }

    private static String sqlState(Action a) {
        try {
            a.run();
        } catch (Exception e) {
            for (Throwable t = e; t != null; t = t.getCause()) {
                if (t instanceof SQLException se && se.getSQLState() != null) return se.getSQLState() + ": " + se.getMessage();
            }
            throw new AssertionError("failed without a SQLSTATE: " + e, e);
        }
        return "ok";
    }

    /** What the rollbacks can change: every CHECK constraint, function and column of the nexus schema, and the reembed move's row. */
    private Map<String, String> digest() {
        Map<String, String> out = new TreeMap<>();
        PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus")).forEach(c -> out.put("con " + c.table() + "." + c.conname(), c.definition()));
        PgCatalogProbes.functionDefinitionsIn(ctx, "nexus").forEach((k, v) -> out.put("fn " + k, v.definition()));
        PgCatalogProbes.columnsIn(ctx, List.of("nexus")).forEach(c -> out.put("col " + c.table() + "." + c.column(), c.dataType()));   // reembed_jobs.source_embedding_model, the arming table
        out.put("rows reembed move", Integer.toString(ctx.fetchCount(DATA_MOVES, DATA_MOVES.LABEL.eq("rdr229-reembed-source-model"))));   // the row vectors-091-2's rollback deletes
        return out;
    }

    /** The changesets in file order, which is the order they applied in: the reverse is the order a rollback runs them. */
    private static List<String[]> rollbacks() {
        List<String[]> out = new ArrayList<>();
        for (int i = 1; i <= 23; i++) out.add(new String[] {Rdr229P41RollbackGuardsTest.F088, "vectors-088-" + i});
        for (int i = 1; i <= 15; i++) out.add(new String[] {Rdr229P41RollbackGuardsTest.F090, "vectors-090-" + i});
        // fix round 2, review 54322 F1: the later changesets a rollback runs BEFORE it reaches 090's guard (093, 092, 091 come first in a rollbackCount)
        for (int i = 1; i <= 2; i++) out.add(new String[] {Rdr229P41RollbackGuardsTest.F091, "vectors-091-" + i});
        out.add(new String[] {Rdr229P41RollbackGuardsTest.F092, "vectors-092-1"});
        out.add(new String[] {Rdr229P41RollbackGuardsTest.F092, "vectors-092-2"});
        out.add(new String[] {Rdr229P41RollbackGuardsTest.F093, "vectors-093-1"});
        out.add(new String[] {Rdr229P41RollbackGuardsTest.F095, "vectors-095-1"});   // 8.7.1: the newest, so a rollback runs it first
        return out;
    }

    @Test
    void everyVectors088And090RollbackRefusesOnceTheP41DropMoveIsRegistered_andRunsAsBeforeWithoutIt() throws Exception {
        Map<String, String> before = digest();
        assertThat(before).as("non-vacuity: constraints and functions exist before").hasSizeGreaterThan(100);
        ctx.insertInto(DATA_MOVES)
            .set(DATA_MOVES.LABEL, P41DropGuard.LABEL).set(DATA_MOVES.TEMPLATE, "the template text of a move")
            .set(DATA_MOVES.DRIVING_SCHEMA, "nexus").set(DATA_MOVES.DRIVING_TABLE, "chunks").set(DATA_MOVES.CHUNK_SIZE, 1000)
            .set(DATA_MOVES.SLEEP_MS, 50).set(DATA_MOVES.STATEMENT_TIMEOUT_MS, 1400)
            .set(DATA_MOVES.VERIFICATION, "the verification query of a move").set(DATA_MOVES.CHANGESET_ID, "engine:" + P41DropGuard.LABEL + ":test").execute();
        int refused = 0;
        try {
            for (String[] r : rollbacks()) {
                String outcome = sqlState(() -> PgContainerHelper.replayChangesetRollback(su, r[0], r[1]));
                assertThat(outcome).as("the rollback of %s with the drop move registered", r[1]).startsWith("55000").contains("rollback refused");
                refused++;
            }
            assertThat(digest()).as("no refused rollback changed anything").isEqualTo(before);
        } finally {
            ctx.deleteFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropGuard.LABEL)).execute();
        }
        assertThat(refused).as("non-vacuity: every rollback of the six files was tried").isEqualTo(44);
        assertThat(before.get("rows reembed move")).as("non-vacuity: the reembed move's row is there for 091-2's rollback to lose").isEqualTo("1");

        List<String[]> reversed = new ArrayList<>(rollbacks());
        java.util.Collections.reverse(reversed);
        for (String[] r : reversed) {
            String outcome = sqlState(() -> PgContainerHelper.replayChangesetRollback(su, r[0], r[1]));
            assertThat(outcome).as("the rollback of %s without the drop move", r[1]).isEqualTo("ok");
        }
        assertThat(digest()).as("without the drop move the rollbacks changed the schema (non-vacuity: they do something)").isNotEqualTo(before);
    }
}
