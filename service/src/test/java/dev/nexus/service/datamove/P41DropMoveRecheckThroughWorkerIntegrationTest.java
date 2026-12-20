// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.BootWorkRegistry;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.DmlUtilsInstaller;
import org.jooq.DSLContext;
import org.jooq.Record;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

import java.sql.Connection;
import java.time.Duration;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, linda 2026-12-06): Phase C's real recheck through Phase B's real handling, with no stand-in SQL. The store is the
 * P4.1 starting state ({@link Rdr229PostDropSchemaFixture#bootPreDropStore}: the booted schema past the boot floor, every stamp complete, the id
 * unique indexes of {@link IdUniqueIndexPass#SPECS} built). One of those indexes is dropped or made INVALID, and the drop move
 * ({@link P41DropMove#LABEL}, registered with the production {@code on_complete}) is run by the production {@link DataMoveWorker} and
 * {@link DataMoveFailureHandler} on a fixed clock.
 *
 * <p>What it holds, each failure of the on_complete being Phase C's recheck (b), 55P03 naming the index: the first two failures are retried after
 * the policy's backoff ({@link MoveRetryPolicy#backoff}, read by the test, never waited for) and the move is not flagged; the third flags
 * needs-an-operator, the index name is in the recorded transient and the page reason, and no failure is ever written ({@code failed_at} stays
 * null). The move keeps retrying while flagged. Once the index is built again (the engine's own {@link IdUniqueIndexPass}, the thing an operator
 * runs by restarting the engine, or {@code nx} building it) the next retry completes the drop with no manual reset: completion is what clears the
 * flag.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class P41DropMoveRecheckThroughWorkerIntegrationTest {

    private static final String VERSION = "9.9.9-p41-recheck-worker";
    private static final String WORKER = "p41-recheck-worker-test";

    private DataMoveFailureIntegrationTest.MutableClock clock;   // a new one per test: the class's instance outlives a test
    private StoreClones stores;
    private Connection su;
    private DSLContext ctx;
    private AdminConnection admin;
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
        admin = new AdminConnection(su.getMetaData().getURL(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
        // the driving registry is empty, so the move has no run to make: it finishes on empty, which the test container has OFF (a fresh install has it on)
        PgContainerHelper.setCompleteOnEmpty(su, true);
        assertThat(P41DropMove.registerIfAbsent(ctx, VERSION)).as("the drop move is registered, with the production on_complete").isTrue();
        worker = new DataMoveWorker(admin, new DmlUtilsInstaller(true), new DataMoveWorker.Settings(Duration.ofMillis(50), Duration.ofMillis(10), 0),
            WORKER, clock, new MoveStates(clock), new DataMoveFailureHandler(admin, WORKER, clock), new VerifyingFinisher(new P41DropPass.Builds(true, true)), true);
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

    private Record row() {
        return ctx.select(DATA_MOVES.FAILED_AT, DATA_MOVES.FAILURE, DATA_MOVES.TRANSIENT_RETRIES, DATA_MOVES.COMPLETED_AT, DATA_MOVES.LAST_TRANSIENT)
            .from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne();
    }

    private boolean nameColumnStillThere() {
        return PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection");
    }

    /** One failure of the move at {@code expected} retries: counted, not failed, open, the index named, the drop rolled back whole. */
    private void assertFailureNo(int expected, String index) {
        Record r = row();
        assertThat(r.get(DATA_MOVES.FAILED_AT)).as("failure %d: never failed (failure: %s)", expected, r.get(DATA_MOVES.FAILURE)).isNull();
        assertThat(r.get(DATA_MOVES.FAILURE)).as("failure %d: no failure text", expected).isNull();
        assertThat(r.get(DATA_MOVES.TRANSIENT_RETRIES)).as("failure %d: the retry is counted", expected).isEqualTo(expected);
        assertThat(r.get(DATA_MOVES.COMPLETED_AT)).as("failure %d: the move is open", expected).isNull();
        assertThat(r.get(DATA_MOVES.LAST_TRANSIENT)).as("failure %d: the recorded error is Phase C's 55P03 and names the index", expected)
            .contains("55P03").contains(index);
        assertThat(nameColumnStillThere()).as("failure %d: the on_complete rolled back whole", expected).isTrue();
    }

    private MoveStates.State state() {
        return worker.states().state(P41DropMove.LABEL).orElseThrow();
    }

    @ParameterizedTest(name = "{0} {1}")
    @CsvSource({"idx_catalog_chunks_collection_id, missing", "idx_ta_tenant_by_source_id, invalid"})
    void aPersistentlyMissingIdIndexIsRetriedTwiceThenFlaggedNeedsAnOperatorNeverFailed_andTheBuiltIndexLetsItComplete(String index, String fault)
        throws Exception {
        assertThat(IdUniqueIndexPass.SPECS.stream().map(IdUniqueIndexPass.Spec::index)).as("non-vacuity: the pass builds %s", index).contains(index);
        assertThat(PgCatalogProbes.indexIsValid(ctx, index)).as("non-vacuity: %s is built and valid before the plant", index).isTrue();
        if (fault.equals("missing")) {
            PgContainerHelper.dropIndex(su, "nexus", index);
            assertThat(PgCatalogProbes.indexExists(ctx, "nexus", index)).as("non-vacuity: the plant dropped it").isFalse();
        } else {
            PgContainerHelper.markIndexInvalid(su, "nexus", index);
            assertThat(PgCatalogProbes.indexIsValid(ctx, index)).as("non-vacuity: the plant left it INVALID").isFalse();
        }
        assertThat(nameColumnStillThere()).as("non-vacuity: the store is pre-drop").isTrue();

        for (int failure = 1; failure <= 3; failure++) {
            worker.runCycle();
            assertFailureNo(failure, index);
            var state = state();
            assertThat(state.kind()).as("failure %d: blocked, waiting on its retry", failure).isEqualTo(MoveStates.Kind.BLOCKED);
            assertThat(state.reason()).as("failure %d: the page reason names the index", failure).contains(index);
            assertThat(state.needsOperator()).as("failure %d: needs-an-operator only from the third", failure).isEqualTo(failure == 3);
            if (failure < 3) {
                // the backoff is the policy's, on the test's clock: a tick one second short of it does nothing, the one at it retries
                clock.advance(MoveRetryPolicy.backoff(failure).minusSeconds(1));
                worker.runCycle();
                assertThat(row().get(DATA_MOVES.TRANSIENT_RETRIES)).as("before the backoff after failure %d: no new attempt", failure).isEqualTo(failure);
                clock.advance(Duration.ofSeconds(1));
            }
        }
        assertThat(state().reason()).as("the page says so").contains("needs an operator");

        // flagged is not failed: it keeps retrying at its backoff, stays flagged, and still never writes failed_at
        clock.advance(MoveRetryPolicy.backoff(3));
        worker.runCycle();
        assertFailureNo(4, index);
        assertThat(state().needsOperator()).as("still flagged on the fourth failure").isTrue();

        // the operator's repair: the index is built again (the engine's id index pass does it), and the next retry completes the drop
        var pass = new IdUniqueIndexPass(admin, new BootWorkRegistry(clock), () -> true);
        pass.runOnce();
        assertThat(PgCatalogProbes.indexIsValid(ctx, index)).as("the pass rebuilt %s", index).isTrue();
        clock.advance(MoveRetryPolicy.backoff(4));
        worker.runCycle();

        Record done = row();
        assertThat(done.get(DATA_MOVES.COMPLETED_AT)).as("the next retry completed the drop with no manual reset (failure: %s)", done.get(DATA_MOVES.FAILURE))
            .isNotNull();
        assertThat(done.get(DATA_MOVES.FAILED_AT)).as("never failed").isNull();
        assertThat(nameColumnStillThere()).as("the real on_complete dropped the name column").isFalse();
        assertThat(worker.states().state(P41DropMove.LABEL)).as("completion cleared the needs-an-operator flag").isEmpty();
    }
}
