// SPDX-License-Identifier: AGPL-3.0-or-later
package dev.nexus.service.datamove;

import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;

class RunReconciliationIntegrationTest extends DataMoveIntegrationBase {
    @Test
    void activityTrackingMustBeAvailableBeforeAdmittingARetry() {
        ctx().select(DSL.function("set_config", String.class, DSL.val("track_activities"), DSL.val("off"), DSL.val(false))).fetch();
        try {
            assertThat(DataMoveRuns.drained(ctx(), 42L)).isFalse();
        } finally {
            ctx().select(DSL.function("set_config", String.class, DSL.val("track_activities"), DSL.val("on"), DSL.val(false))).fetch();
        }
        assertThat(DataMoveRuns.drained(ctx(), 42L)).isTrue();
    }

    @Test
    void aSlowRunCanOutliveTheDeadlineWhileChunksKeepCommitting() throws Exception {
        register("m-progressing", "plain_rows", 10_000, 0, "slow-stamp-template.sql");
        var w = worker(resetInstaller(), 0);
        w.progressLimit = java.time.Duration.ofSeconds(2);
        w.runCycle();
        assertThat(DataMoveRuns.activeRun(ctx(), "m-progressing").completedAt()).isNotNull();
        assertEveryRowMovedOnce("plain_rows", 100_000);
    }

    @Test
    void stalledCallIsCancelledBeforeTheHeldChunkCompletes() throws Exception {
        register("m-stalled", "plain_rows", 100_000, 0, "hold-stamp-template.sql");
        var w = worker(resetInstaller(), 0);
        w.progressLimit = java.time.Duration.ofSeconds(1);
        var calls = new AtomicInteger();
        w.beforeCallHook = calls::incrementAndGet;
        w.runCycle();
        assertThat(calls.get()).isOne();
        assertThat(w.states().state("m-stalled").orElseThrow().kind()).isEqualTo(MoveStates.Kind.BLOCKED);
        assertThat(DataMoveRuns.activeRun(ctx(), "m-stalled").completedAt()).isNull();
    }

    @Test
    void rejectsMismatchedTotalsBothAfterCallAndOnRestart() throws Exception {
        String label = "m-reconcile";
        register(label, "plain_rows", 50_000, 0);
        var advanced = new AtomicInteger();
        MoveFinisher finisher = context -> {
            advanced.incrementAndGet();
            return MoveFinisher.Result.leftOpen();
        };
        var first = worker(resetInstaller(), 0, FailureHandler.BLOCK_ALWAYS, finisher);
        var rows = DSL.field(DSL.name("total_rows_affected"), Long.class);
        var runs = table("dml_utils_data", "migration_run").as("r");
        first.afterCallHook = () -> assertThat(ctx().update(runs).set(rows, rows.plus(1L))
            .where(RUN_LABEL.eq(label)).execute()).isOne();
        first.runCycle();
        assertEveryRowMovedOnce("plain_rows", 100_000);
        assertThat(DataMoveRuns.activeRun(ctx(), label).completedAt()).isNotNull();
        assertThat(advanced.get()).as("post-CALL must reconcile affected rows").isZero();
        first.close();
        var second = worker(resetInstaller(), 0, FailureHandler.BLOCK_ALWAYS, finisher);
        second.beforeCallHook = () -> { throw new AssertionError("never replay a completed run"); };
        second.runCycle();
        assertThat(advanced.get()).as("completed runs need the same check after restart").isZero();
        assertThat(ctx().update(runs).set(rows, rows.minus(1L)).where(RUN_LABEL.eq(label)).execute()).isOne();
        worker(resetInstaller(), 0, FailureHandler.BLOCK_ALWAYS, finisher).runCycle();
        assertThat(advanced.get()).as("healthy control").isOne();
        assertEveryRowMovedOnce("plain_rows", 100_000);
    }
}
