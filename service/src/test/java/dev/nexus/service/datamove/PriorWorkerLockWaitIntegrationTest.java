// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.Duration;
import java.time.OffsetDateTime;

import static org.assertj.core.api.Assertions.assertThat;
import static org.jooq.impl.DSL.table;

/**
 * nexus-qouqu.1.18: a chunk worker past its bound is ended only for one lock wait that has lasted. A wait met in passing, at
 * one look or at two, is a working chunk. Also which moves a worker is matched to: a tenant's run, and a move that is no
 * longer open.
 */
class PriorWorkerLockWaitIntegrationTest extends PriorWorkerTestBase {

    private static final long FIRST = 6721911L;
    private static final long SECOND = 6721912L;

    @Test
    void aMomentaryLockWaitAtTwoLooks_doesNotEndTheWorker() throws Exception {
        String label = "m-momentary";
        var w = movedAndStillOpen(label, "plain_rows");
        w.priorWorkerLockWait = Duration.ofSeconds(5);
        Connection key = holdKey(FIRST);
        try (Connection admin = adminPool.getConnection()) {
            int worker = launchChunkLookalike(admin, run(label), FIRST);
            w.runCycle();
            clock.advance(Duration.ofMinutes(11));
            w.runCycle();
            w.runCycle();

            assertThat(alive(worker)).as("two looks on a wait younger than the minimum").isTrue();
            assertThat(events("data_move_prior_worker_terminated")).isEmpty();

            awaitLockWait(worker, FIRST, w.priorWorkerLockWait);
            w.runCycle();

            assertThat(alive(worker)).as("the same wait, now older than the minimum").isFalse();
            assertThat(events("data_move_prior_worker_terminated")).singleElement()
                .satisfies(m -> assertThat(m).contains("pid=" + worker).contains("blockers=" + pidOf(key)));
        } finally {
            release();
            awaitNoChunkWorkers();
        }
    }

    @Test
    void aWorkerThatProgressedBetweenTwoLooks_isNotEnded() throws Exception {
        String label = "m-progressed";
        var w = movedAndStillOpen(label, "plain_rows");
        w.priorWorkerLockWait = Duration.ofSeconds(3);
        Connection first = holdKey(FIRST);
        try (Connection second = holdKey(SECOND); Connection admin = adminPool.getConnection()) {
            int worker = launchChunkLookalike(admin, run(label), FIRST, SECOND);
            w.runCycle();
            awaitLockWait(worker, FIRST, w.priorWorkerLockWait.plusSeconds(1));   // long enough, but before the bound
            clock.advance(Duration.ofMinutes(11));
            first.rollback();
            awaitLockWait(worker, SECOND, Duration.ZERO);   // it has moved on, and met another lock
            w.runCycle();

            assertThat(alive(worker)).as("waiting at both looks, on two different waits").isTrue();
            assertThat(events("data_move_prior_worker_terminated")).isEmpty();
            second.rollback();
        } finally {
            release();
            awaitNoChunkWorkers();
        }
    }

    @Test
    void aChunkWorkerOfATenantsRun_isMatchedToItsMove() throws Exception {
        String label = "m-tenant";
        var w = movedAndStillOpen(label, "tenant_rows");
        w.priorWorkerLockWait = Duration.ZERO;
        holdKey(FIRST);
        try (Connection admin = adminPool.getConnection()) {
            assertThat(DataMoveRuns.activeRun(ctx(), label)).as("no run carries the bare label").isNull();
            int worker = launchChunkLookalike(admin, DataMoveRuns.activeRun(ctx(), label + "/acme").runId(), FIRST);
            w.runCycle();
            clock.advance(Duration.ofMinutes(11));
            w.runCycle();

            assertThat(alive(worker)).isFalse();
            assertThat(events("data_move_prior_worker_terminated")).singleElement()
                .satisfies(m -> assertThat(m).contains("label=\"m-tenant\""));
        } finally {
            release();
            awaitNoChunkWorkers();
        }
    }

    @Test
    void aBlockedWorkerOfAMoveThatFailed_isStillEnded_withNoMoveOpen() throws Exception {
        String label = "m-gone";
        var w = movedAndStillOpen(label, "plain_rows");
        w.priorWorkerLockWait = Duration.ZERO;
        long run = run(label);
        ctx().update(table("nexus", "data_moves"))
            .set(DSL.field(DSL.name("failed_at"), OffsetDateTime.class), OffsetDateTime.now())
            .set(DSL.field(DSL.name("failure"), String.class), "test")
            .where(DSL.field(DSL.name("label"), String.class).eq(label)).execute();
        holdKey(FIRST);
        try (Connection admin = adminPool.getConnection()) {
            int worker = launchChunkLookalike(admin, run, FIRST);
            w.runCycle();
            clock.advance(Duration.ofMinutes(11));
            w.runCycle();

            assertThat(alive(worker)).as("nothing else would ever end it").isFalse();
            assertThat(listed(status(w, clock))).isEmpty();
        } finally {
            release();
            awaitNoChunkWorkers();
        }
    }

    /** A move whose runs have all completed and that the registry still holds open, so every pass looks at workers. */
    private DataMoveWorker movedAndStillOpen(String label, String tableName) throws Exception {
        register(label, tableName, 50_000, 0);
        var w = quickDeadlineWorker();
        w.progressLimit = Duration.ofMinutes(5);
        w.runCycle();
        return w;
    }

    private long run(String label) {
        return DataMoveRuns.activeRun(ctx(), label).runId();
    }

    private int pidOf(Connection c) throws Exception {
        return DSL.using(c, org.jooq.SQLDialect.POSTGRES)
            .select(DSL.function("pg_backend_pid", Integer.class)).fetchSingle().value1();
    }
}
