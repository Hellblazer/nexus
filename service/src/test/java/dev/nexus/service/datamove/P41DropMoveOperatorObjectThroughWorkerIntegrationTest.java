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
import dev.nexus.service.jooq.nexus.Tables;
import org.jooq.DSLContext;
import org.jooq.Record;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.sql.Connection;
import java.sql.SQLException;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 1, review 7f85e7be7f and critique S4): the twin of {@link P41DropMoveRecheckThroughWorkerIntegrationTest}, for 2BP01.
 * An operator's view over {@code nexus.chunks.collection} is an object the drop move's {@code DROP COLUMN ... RESTRICT} would refuse. The REAL
 * {@code on_complete} (no stand-in SQL) is run by the production {@link DataMoveWorker} and {@link DataMoveFailureHandler} on a fixed clock.
 *
 * <p>The first failure flags the move needs-an-operator (an object an operator must drop does not go away by waiting), names the view, writes no
 * {@code failed_at} and changes nothing; once the view is dropped the next retry completes the move with no manual reset.
 *
 * <p><b>No table lock is asked for before the refusal</b> (review finding: without a pre-lock probe, items 4 to 6 take ACCESS EXCLUSIVE locks on the chunks tree
 * and the three children before item 7 refuses, and every needs-operator retry stalls the chunk writers for its lock wait, every backoff, indefinitely). A second
 * session holds ACCESS SHARE on the four tables; with the view in place the on_complete ends 2BP01 under a 300 ms lock_timeout, and with the view gone (the
 * control) the same on_complete waits on the holder and ends 55P03. (A {@code pg_locks} read of the refused session after the failure shows nothing: the
 * failed transaction is not readable that way here, so the property is measured by what the move can and cannot wait on.)
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class P41DropMoveOperatorObjectThroughWorkerIntegrationTest {

    private static final String VERSION = "9.9.9-p41-operator-object";
    private static final String WORKER = "p41-operator-object-test";
    private static final String VIEW = "p41_operator_view";

    private DataMoveFailureIntegrationTest.MutableClock clock;   // a new one per test: the class's instance outlives a test
    private StoreClones stores;
    private Connection su;
    private DSLContext ctx;
    private DataMoveWorker worker;

    @BeforeAll
    void bootTemplate() throws Exception {
        stores = StoreClones.boot(Rdr229PostDropSchemaFixture::bootPreDropStore);
    }

    @BeforeEach
    void copy() throws Exception {
        clock = new DataMoveFailureIntegrationTest.MutableClock();
        su = stores.copy();
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        ctx.createView(DSL.name("nexus", VIEW)).as(DSL.select(DSL.field(DSL.name("collection"))).from(DSL.table(DSL.name("nexus", "chunks")))).execute();
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("non-vacuity: the store is pre-drop").isTrue();
        PgContainerHelper.setCompleteOnEmpty(su, true);   // the driving registry is empty: the move finishes on empty, which the test container has OFF
        assertThat(P41DropMove.registerIfAbsent(ctx, VERSION)).as("the drop move is registered, with the production on_complete").isTrue();
    }

    @AfterEach
    void stop() throws Exception {
        if (worker != null) {
            worker.close();
            worker = null;
        }
        if (stores != null) {
            stores.dropCopies();
        }
    }

    @AfterAll
    void stopTemplate() throws Exception {
        if (stores != null) {
            stores.close();
        }
    }

    private void startWorker() throws Exception {
        var admin = new AdminConnection(su.getMetaData().getURL(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
        worker = new DataMoveWorker(admin, new DmlUtilsInstaller(true), new DataMoveWorker.Settings(Duration.ofMillis(50), Duration.ofMillis(10), 0),
            WORKER, clock, new MoveStates(clock), new DataMoveFailureHandler(admin, WORKER, clock), new VerifyingFinisher(new P41DropPass.Builds(true, true)), true);
    }

    private Record row() {
        return ctx.select(DATA_MOVES.FAILED_AT, DATA_MOVES.FAILURE, DATA_MOVES.TRANSIENT_RETRIES, DATA_MOVES.COMPLETED_AT, DATA_MOVES.LAST_TRANSIENT)
            .from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne();
    }

    @Test
    void anOperatorsViewOnTheNameColumn_flagsTheMoveAtOnce_neverFailsIt_changesNothing_andCompletesOnceTheViewIsGone() throws Exception {
        startWorker();
        Map<String, Object> before = digest();

        worker.runCycle();

        Record first = row();
        assertThat(first.get(DATA_MOVES.FAILED_AT)).as("never failed (failure: %s)", first.get(DATA_MOVES.FAILURE)).isNull();
        assertThat(first.get(DATA_MOVES.FAILURE)).isNull();
        assertThat(first.get(DATA_MOVES.TRANSIENT_RETRIES)).as("the retry is counted").isEqualTo(1);
        assertThat(first.get(DATA_MOVES.COMPLETED_AT)).as("the move is open").isNull();
        assertThat(first.get(DATA_MOVES.LAST_TRANSIENT)).as("the recorded error names the object").contains(VIEW);
        var state = worker.states().state(P41DropMove.LABEL).orElseThrow();
        assertThat(state.kind()).isEqualTo(MoveStates.Kind.BLOCKED);
        assertThat(state.needsOperator()).as("flagged on the FIRST failure, not after three").isTrue();
        assertThat(state.reason()).as("the page names the object and says an operator is needed").contains(VIEW).contains("needs an operator");
        assertThat(digest()).as("the refused on_complete changed nothing").isEqualTo(before);
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("the name column is still there").isTrue();

        ctx.dropView(DSL.name("nexus", VIEW)).execute();
        clock.advance(MoveRetryPolicy.backoff(1));
        worker.runCycle();

        Record done = row();
        assertThat(done.get(DATA_MOVES.COMPLETED_AT)).as("the next retry completed the move with no manual reset (failure: %s)", done.get(DATA_MOVES.FAILURE)).isNotNull();
        assertThat(done.get(DATA_MOVES.FAILED_AT)).as("never failed").isNull();
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("the real on_complete dropped the name column").isFalse();
        assertThat(worker.states().state(P41DropMove.LABEL)).as("completion cleared the flag").isEmpty();
    }

    @Test
    void theRefusalComesBeforeAnyTableLockIsAskedFor() throws Exception {
        // A second session holds ACCESS SHARE on the four tables, to the end of its transaction: any ACCESS EXCLUSIVE lock the move asks for waits on it.
        // The move's own session gives up a wait after 300 ms (lock_timeout), so a move that asked for a table lock before refusing ends with 55P03 and
        // a move that refused first ends with 2BP01.
        PgContainerHelper.installTestObjectsAfterProductSchema(su);   // the nexus_test.lock_table helper the holder takes its locks through
        try (Connection holder = stores.sessionOf(su)) {
            holder.setAutoCommit(false);
            for (var table : List.of(Tables.CHUNKS, Tables.CATALOG_DOCUMENT_CHUNKS, Tables.CHUNK_ORPHANED_AT, Tables.TOPIC_ASSIGNMENTS)) {
                PgContainerHelper.lockTable(holder, table, PgContainerHelper.LockMode.ACCESS_SHARE);
            }
            ctx.set(DSL.name("lock_timeout"), DSL.inline("300ms")).execute();
            su.setAutoCommit(false);
            try {
                assertThat(onCompleteSqlState()).as("with the operator's view in place: refused before any lock was asked for").isEqualTo("2BP01");
                su.rollback();

                ctx.dropView(DSL.name("nexus", VIEW)).execute();
                assertThat(onCompleteSqlState())
                    .as("control, the view gone: the same on_complete does ask for a table lock, and the holder makes it wait out the 300 ms and give up")
                    .isEqualTo("55P03");
            } finally {
                su.rollback();
                su.setAutoCommit(true);
                holder.rollback();
            }
        }
    }

    /** Runs the real on_complete on the move's session, in its open transaction; the SQLSTATE it ends with, or null when it ran. */
    private String onCompleteSqlState() {
        try {
            P41RealDrop.apply(su);
            return null;
        } catch (SQLException e) {
            return e.getSQLState();
        }
    }

    /** The schema, as far as the drop can change it: columns and index definitions of the four tables, and the two views. */
    private Map<String, Object> digest() {
        Map<String, Object> out = new TreeMap<>();
        for (String t : List.of("chunks", "catalog_document_chunks", "chunk_orphaned_at", "topic_assignments")) {
            out.put("cols " + t, PgCatalogProbes.columnNames(ctx, "nexus", t));
            out.put("idx " + t, PgCatalogProbes.indexDefs(ctx, "nexus", t));
        }
        for (String v : List.of("live_chunks", "collection_vector_stats", VIEW)) {
            out.put("view " + v, PgCatalogProbes.viewDefinition(ctx, "nexus", v));
        }
        return out;
    }
}
