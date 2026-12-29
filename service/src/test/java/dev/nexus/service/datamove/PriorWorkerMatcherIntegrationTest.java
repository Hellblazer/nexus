// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.Duration;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;
import static org.jooq.impl.DSL.table;

/** nexus-qouqu.1.18: which background workers the engine may end or page a move for: the chunk workers of its own moves. */
class PriorWorkerMatcherIntegrationTest extends PriorWorkerTestBase {

    private static final long LOCK_KEY = 6721905L;

    @Test
    void onlyAChunkWorkerOfARegisteredMove_runByThisRole_isEnded() throws Exception {
        String label = "m-lookalikes";
        register(label, "plain_rows", 50_000, 0);
        var w = quickDeadlineWorker();
        w.progressLimit = Duration.ofMinutes(5);
        w.runCycle();   // the runs complete; the move stays open, so the engine keeps looking at workers
        long run = DataMoveRuns.activeRun(ctx(), label).runId();

        holdKey();
        try (Connection admin = adminPool.getConnection()) {
            int ours = launch(admin, run);
            int unregisteredRun = launch(admin, run + 1_000);
            int anotherRole = launch(su, run);

            clock.advance(Duration.ofMinutes(1));
            w.runCycle();
            clock.advance(Duration.ofMinutes(11));
            w.runCycle();

            assertThat(alive(ours)).as("a blocked chunk worker of the move").isFalse();
            assertThat(alive(unregisteredRun)).as("a chunk worker of a run no registered move owns").isTrue();
            assertThat(alive(anotherRole)).as("a worker another role runs").isTrue();
            assertThat(events("data_move_prior_worker_terminated")).singleElement()
                .satisfies(m -> assertThat(m).contains("pid=" + ours));
        } finally {
            release();
            awaitNoChunkWorkers();
        }
    }

    @Test
    void aWorkerThatIsNotAChunkIsNeverEnded_andPagesNoMove() throws Exception {
        String label = "m-unrelated";
        register(label, "plain_rows", 50_000, 0);
        var w = quickDeadlineWorker();
        w.priorWorkerBound = Duration.ofMillis(1);
        var calls = new AtomicInteger();
        w.beforeCallHook = calls::incrementAndGet;
        int free = MovePreflight.freeWorkerSlots(ctx());
        holdKey();
        try (Connection admin = adminPool.getConnection()) {
            var ctx = DSL.using(admin, org.jooq.SQLDialect.POSTGRES);
            var wait = ctx.select(DSL.function("pg_advisory_lock", Object.class, DSL.val(LOCK_KEY)));
            ctx.select(DSL.function(DSL.name("public", "pg_background_launch"), Object.class,
                DSL.val(ctx.renderInlined(wait)), DSL.val(0), DSL.val("unrelated"))).fetch();
            awaitFreeSlots(free - 1);

            w.runCycle();
            clock.advance(Duration.ofMinutes(11));
            w.runCycle();
            clock.advance(Duration.ofMinutes(1));
            w.runCycle();

            assertThat(MovePreflight.freeWorkerSlots(ctx())).as("an unrelated worker keeps its slot").isEqualTo(free - 1);
            assertThat(calls.get()).isZero();
            assertThat(events("data_move_prior_worker_terminated")).isEmpty();
            assertThat(listed(status(w, clock))).as("no move owns it").isEmpty();
            assertThat(events("data_move_prior_worker_overdue")).hasSize(1);
        } finally {
            release();
            awaitFreeSlots(free);
        }
    }

    private void holdKey() throws Exception {
        holder = pg.createConnection("");
        holder.setAutoCommit(false);
        DSL.using(holder, org.jooq.SQLDialect.POSTGRES)
            .select(DSL.function("pg_advisory_xact_lock", Object.class, DSL.val(LOCK_KEY))).fetch();
    }

    /**
     * A background worker whose statement reads like a chunk of {@code run} and waits on the held key: the argument is
     * evaluated before the function is called, so the chunk itself never runs.
     *
     * @return the worker's pid
     */
    private int launch(Connection as, long run) throws Exception {
        String statement = PriorWorkers.CHUNK_CALL + run + ", 1, length(pg_advisory_lock_shared(" + LOCK_KEY + ")::text)::text)";
        var before = chunkPids();
        DSL.using(as, org.jooq.SQLDialect.POSTGRES).select(DSL.function(DSL.name("public", "pg_background_launch"),
            Object.class, DSL.val(statement), DSL.val(0), DSL.val("lookalike"))).fetch();
        long deadline = System.nanoTime() + Duration.ofSeconds(20).toNanos();
        while (true) {
            var now = chunkPids();
            now.removeAll(before);
            if (now.size() == 1) {
                return now.get(0);
            }
            assertThat(System.nanoTime()).as("the worker never appeared").isLessThan(deadline);
            Thread.sleep(50);
        }
    }

    private java.util.List<Integer> chunkPids() {
        return new java.util.ArrayList<>(ctx().select(PID).from(table("pg_catalog", "pg_stat_activity"))
            .where(QUERY.contains("dml_utils_lib.process_migration_chunk(")).and(BACKEND_TYPE.eq("pg_background"))
            .and(DSL.field(DSL.name("wait_event_type"), String.class).eq("Lock")).fetch(PID));
    }
}
