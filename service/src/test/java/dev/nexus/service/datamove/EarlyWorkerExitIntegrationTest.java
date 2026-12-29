// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.time.Duration;

import static org.jooq.impl.DSL.table;

/**
 * nexus-qouqu.1.18: a chunk worker that got a slot and exited before publishing its pid raises the same SQLSTATE as a full
 * worker pool (53000). It is a failure of the run, not a wait on a slot: it counts a retry, records its cause and has its own
 * public reason, even when the CALL had already completed chunks. The full-pool case is
 * {@code DataMoveThreadsIntegrationTest.aLaunchThatFindsNoSlotAfterChunksCommitted_isProgress_notARetry}.
 */
class EarlyWorkerExitIntegrationTest extends DataMoveIntegrationBase {

    @Test
    void aWorkerThatExitsAtStartAfterChunksCommitted_countsARetry_andIsNotReportedAsAWaitForASlot() throws Exception {
        register("m-early", "plain_rows", 25_000, 0);
        var clock = new DataMoveFailureIntegrationTest.MutableClock();
        var worker = worker(installed(), null, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock),
            MoveFinisher.RUNS_ONLY, true, clock);
        DataMoveTestFixtures.failSecondChunkLaunch(su);
        try {
            assertThat(worker.runCycle()).isEqualTo(1);

            var first = progress("m-early");
            assertThat(first.done()).as("one chunk committed before the fault").isEqualTo(1);
            assertThat(transientRetries("m-early")).as("a worker that died is a retry").isEqualTo(1);
            var state = worker.states().state("m-early").orElseThrow();
            assertThat(state.kind()).isEqualTo(MoveStates.Kind.BLOCKED);
            assertThat(state.reason()).contains("could not start background process");
            assertThat(MoveReasons.publicForm(state.reason()))
                .isEqualTo("retry 1: a background worker exited before it started");

            clock.advance(Duration.ofMinutes(1));
            assertThat(worker.runCycle()).isEqualTo(1);
        } finally {
            DataMoveTestFixtures.restoreChunkLaunch(su);
        }
        var run = DataMoveRuns.activeRun(ctx(), "m-early");
        assertThat(run.completedAt()).as("the run completes").isNotNull();
        assertThat(run.done()).isEqualTo(run.total());
        assertEveryRowMovedOnce("plain_rows", 100_000);
    }

    private int transientRetries(String label) {
        return ctx().select(DSL.field(DSL.name("transient_retries"), Integer.class)).from(table("nexus", "data_moves"))
            .where(DSL.field(DSL.name("label"), String.class).eq(label)).fetchOne(0, Integer.class);
    }
}
