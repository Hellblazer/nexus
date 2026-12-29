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
        w.priorWorkerLockWait = Duration.ZERO;
        w.runCycle();   // the runs complete; the move stays open, so the engine keeps looking at workers
        long run = DataMoveRuns.activeRun(ctx(), label).runId();

        holdKey(LOCK_KEY);
        try (Connection admin = adminPool.getConnection()) {
            int ours = launchChunkLookalike(admin, run, LOCK_KEY);
            int unregisteredRun = launchChunkLookalike(admin, run + 1_000, LOCK_KEY);
            int anotherRole = launchChunkLookalike(su, run, LOCK_KEY);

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
        holdKey(LOCK_KEY);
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
}
