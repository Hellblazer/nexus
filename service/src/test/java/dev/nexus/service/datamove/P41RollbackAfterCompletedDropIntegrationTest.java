// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.DmlUtilsInstaller;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.SQLException;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 2, review 54322 F1): a rollback AFTER the drop move has completed. A rollback runs the changesets newest first, so
 * vectors-095 (8.7.1: the re-embed source label column), 093, 092 and 091 are undone before vectors-090's guard is reached. Without a guard of their own the four commit (the arming table dropped, the
 * restamp function put back to a body that names a column the drop removed, the reembed move's row and the jobs' source models deleted) and the 090 guard then
 * refuses: a half rollback that loses what Phase E's step 4 reads. The drop is completed by the production worker with stage B declared; each rollback, replayed
 * newest first as the walk runs them, is then refused with 55000 and the store is byte for byte what it was.
 */
class P41RollbackAfterCompletedDropIntegrationTest {

    private static final String WORKER = "p41-rollback-after-drop-test";
    private static final String F091 = "db/changelog/vectors-091-reembed-source-model.xml";
    private static final String F092 = "db/changelog/vectors-092-rdr229-p41-restamp-dropped-column.xml";
    private static final String F093 = "db/changelog/vectors-093-rdr229-p41-arming.xml";
    private static final String F095 = "db/changelog/vectors-095-reembed-source-label.xml";

    @Test
    void theRollbacksOf093_092_091_areRefusedAfterTheDropHasCompleted_andNothingIsLost() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.setCompleteOnEmpty(su, true);
            var clock = new DataMoveFailureIntegrationTest.MutableClock();
            var admin = new AdminConnection(su.getMetaData().getURL(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
            assertThat(P41DropMove.registerIfAbsent(ctx, "9.9.9-rollback-after-drop")).isTrue();
            try (var worker = new DataMoveWorker(admin, new DmlUtilsInstaller(true), new DataMoveWorker.Settings(Duration.ofMillis(50), Duration.ofMillis(10), 0),
                    WORKER, clock, new MoveStates(clock), new DataMoveFailureHandler(admin, WORKER, clock),
                    new VerifyingFinisher(new P41DropPass.Builds(true, true)), true)) {
                worker.runCycle();
            }
            assertThat(ctx.select(DATA_MOVES.COMPLETED_AT).from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne(0)).as("the drop has completed").isNotNull();
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("non-vacuity: the name column is gone").isFalse();

            Map<String, String> before = digest(ctx);
            assertThat(before.get("rows reembed move")).as("non-vacuity: the row a rollback of 091-2 would delete").isEqualTo("1");
            assertThat(before).as("non-vacuity: the source model column and the arming table are there").containsKey("col reembed_jobs.source_embedding_model")
                .containsKey("col irreversible_move_arms.move_label").containsKey("col reembed_jobs.source_label");
            List<String[]> newestFirst = List.of(
                new String[] {F095, "vectors-095-1"},
                new String[] {F093, "vectors-093-1"},
                new String[] {F092, "vectors-092-2"},
                new String[] {F092, "vectors-092-1"},
                new String[] {F091, "vectors-091-2"},
                new String[] {F091, "vectors-091-1"});
            for (String[] r : newestFirst) {
                String outcome = outcome(() -> PgContainerHelper.replayChangesetRollback(su, r[0], r[1]));
                assertThat(outcome).as("the rollback of %s after the drop completed", r[1]).startsWith("55000").contains("rollback refused");
                assertThat(digest(ctx)).as("after the refusal of %s nothing is lost", r[1]).isEqualTo(before);
            }
        } finally {
            pg.stop();
        }
    }

    private interface Action {
        void run() throws Exception;
    }

    private static String outcome(Action a) {
        try {
            a.run();
        } catch (Exception e) {
            for (Throwable t = e; t != null; t = t.getCause()) {
                if (t instanceof SQLException se && se.getSQLState() != null) {
                    return se.getSQLState() + ": " + se.getMessage();
                }
            }
            throw new AssertionError("failed without a SQLSTATE: " + e, e);
        }
        return "ok";
    }

    /** What the three rollbacks change: functions (the restamp body), columns (the source model, the arming table) and the reembed move's row. */
    private static Map<String, String> digest(DSLContext ctx) {
        Map<String, String> out = new TreeMap<>();
        PgCatalogProbes.functionDefinitionsIn(ctx, "nexus").forEach((k, v) -> out.put("fn " + k, v.definition()));
        PgCatalogProbes.columnsIn(ctx, List.of("nexus")).forEach(c -> out.put("col " + c.table() + "." + c.column(), c.dataType()));
        out.put("rows reembed move", Integer.toString(ctx.fetchCount(DATA_MOVES, DATA_MOVES.LABEL.eq("rdr229-reembed-source-model"))));
        return out;
    }
}
