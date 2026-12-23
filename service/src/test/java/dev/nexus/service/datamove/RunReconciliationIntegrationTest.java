// SPDX-License-Identifier: AGPL-3.0-or-later
package dev.nexus.service.datamove;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.DmlUtilsInstaller;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.time.Duration;
import java.util.ArrayList;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;

class RunReconciliationIntegrationTest extends DataMoveIntegrationBase {
    @Test
    void priorCoordinatorAloneDefersAdmissionUntilItExits() throws Exception {
        String label = "m-prior-coordinator";
        register(label, "plain_rows", 100_000, 0);
        var clock = new DataMoveFailureIntegrationTest.MutableClock();
        var replacement = worker(resetInstaller(), 0, FailureHandler.BLOCK_ALWAYS, MoveFinisher.RUNS_ONLY, true, clock);
        var calls = new AtomicInteger();
        replacement.beforeCallHook = calls::incrementAndGet;
        whilePriorCoordinatorActive(() -> {
            replacement.runCycle();
            assertThat(calls.get()).as("the old coordinator can still launch work").isZero();
            assertThat(DataMoveRuns.activeRun(ctx(), label)).isNull();
        });
        clock.advance(java.time.Duration.ofMillis(10));  // the fixture's blockedRetry
        replacement.runCycle();
        assertThat(calls.get()).isOne();
        assertEveryRowMovedOnce("plain_rows", 100_000);
    }

    @Test
    void noRunVisibleWhileAnAutonomousWorkerIsStillActive() throws Exception {
        String label = "m-creating";
        register(label, "plain_rows", 50_000, 0);
        var w = worker(resetInstaller(), 0);
        var calls = new AtomicInteger();
        w.beforeCallHook = calls::incrementAndGet;
        int free = MovePreflight.freeWorkerSlots(ctx());
        try (var connection = adminPool.getConnection()) {
            var admin = DSL.using(connection, org.jooq.SQLDialect.POSTGRES);
            var lock = admin.select(DSL.function("pg_advisory_xact_lock", Object.class, DSL.val(6721901L)));
            connection.setAutoCommit(false);
            try {
                lock.fetch();
                admin.select(DSL.function(DSL.name("public", "pg_background_launch"), Object.class,
                    DSL.val(admin.renderInlined(lock)), DSL.val(0), DSL.val("creating"))).fetch();
                awaitFreeSlots(free - 1);
                assertThat(DataMoveRuns.activeRun(ctx(), label)).isNull();
                w.runCycle();
                assertThat(calls.get()).as("no CALL while creation may still commit").isZero();
                assertThat(DataMoveRuns.activeRun(ctx(), label)).isNull();
            } finally {
                connection.rollback();
                awaitFreeSlots(free);
            }
        }
    }

    @Test
    void aPendingNonterminalBoundaryCannotHideBehindTwoUnderstatedCounters() throws Exception {
        String label = "m-undercount";
        register(label, "plain_rows", 50_000, 0);
        var advanced = new AtomicInteger();
        var w = worker(resetInstaller(), 0, FailureHandler.BLOCK_ALWAYS, context -> {
            advanced.incrementAndGet();
            return MoveFinisher.Result.leftOpen();
        });
        w.afterCallHook = () -> {
            var run = DataMoveRuns.activeRun(ctx(), label);
            assertThat(run.total()).isEqualTo(2);
            var rows = DSL.field(DSL.name("rows_affected"), Long.class);
            var id = DSL.field(DSL.name("run_id"), Long.class);
            var number = DSL.field(DSL.name("boundary_no"), Long.class);
            var boundaries = table("dml_utils_data", "migration_boundary");
            var first = ctx().select(rows).from(boundaries).where(id.eq(run.runId())).and(number.eq(0L)).fetchSingle().value1();
            setReplicationRole("replica");
            try {
                assertThat(ctx().update(boundaries).setNull(rows)
                    .setNull(DSL.field(DSL.name("completed_at"), java.time.OffsetDateTime.class))
                    .where(id.eq(run.runId())).and(number.eq(1L)).execute()).isOne();
                assertThat(ctx().update(table("dml_utils_data", "migration_run"))
                    .set(DSL.field(DSL.name("total_chunks"), Long.class), 1L)
                    .set(DSL.field(DSL.name("total_chunks_completed"), Long.class), 1L)
                    .set(DSL.field(DSL.name("total_rows_affected"), Long.class), first)
                    .where(id.eq(run.runId())).execute()).isOne();
            } finally {
                setReplicationRole("origin");
            }
        };
        w.runCycle();
        assertThat(DataMoveRuns.activeRun(ctx(), label).done()).isOne();
        assertThat(advanced.get()).isZero();
    }

    private void setReplicationRole(String role) {
        ctx().select(DSL.function("set_config", String.class, DSL.val("session_replication_role"), DSL.val(role),
            DSL.inline(false))).fetch();
    }

    @Test
    void activityTrackingMustBeAvailableBeforeAdmittingARetry() {
        ctx().select(DSL.function("set_config", String.class, DSL.val("track_activities"), DSL.val("off"), DSL.val(false))).fetch();
        try {
            assertThat(DataMoveRuns.drained(ctx(), CALL_APPLICATION_NAME)).isFalse();
        } finally {
            ctx().select(DSL.function("set_config", String.class, DSL.val("track_activities"), DSL.val("on"), DSL.val(false))).fetch();
        }
        assertThat(DataMoveRuns.drained(ctx(), CALL_APPLICATION_NAME)).isTrue();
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

    @org.junit.jupiter.params.ParameterizedTest
    @org.junit.jupiter.params.provider.ValueSource(booleans = {false, true})
    void stalledCallIsCancelledBeforeTheHeldChunkCompletes(boolean loseCancel) throws Exception {
        String label = loseCancel ? "m-cancel-lost" : "m-stalled";
        register(label, "plain_rows", 100_000, 0, "hold-stamp-template.sql");
        var w = worker(resetInstaller(), 0);
        w.progressLimit = java.time.Duration.ofSeconds(1);
        var calls = new AtomicInteger();
        var attempts = new AtomicInteger();
        if (loseCancel) {
            w.stallCancel = ignored -> attempts.incrementAndGet();
        }
        w.beforeCallHook = calls::incrementAndGet;
        w.runCycle();
        assertThat(attempts.get()).isEqualTo(loseCancel ? 1 : 0);
        assertThat(calls.get()).isOne();
        assertThat(w.states().state(label).orElseThrow().kind()).isEqualTo(MoveStates.Kind.BLOCKED);
        assertThat(DataMoveRuns.activeRun(ctx(), label).completedAt()).isNull();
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

    @Test
    void emptyFinishWaitsForPriorCoordinator() throws Exception {
        DataMoveTestFixtures.dropLibraryRoles(su);
        var noLibs = installed();
        assertThat(noLibs.status().state()).isEqualTo(DmlUtilsInstaller.State.SKIPPED);
        PgContainerHelper.setCompleteOnEmpty(su, true);
        var label = StampLabels.all().get(0);
        var driving = table("dm_test", "tenant_plain");
        ctx().deleteFrom(driving).execute();
        assertThat(ctx().fetchCount(driving)).isZero();
        register(label, "tenant_plain", 50, 0);
        var clock = new DataMoveFailureIntegrationTest.MutableClock();
        var finished = new ArrayList<String>();
        var replacement = worker(noLibs, null, FailureHandler.BLOCK_ALWAYS, context -> {
            finished.add(context.move().label());
            return MoveFinisher.Result.leftOpen();
        }, true, clock);

        whilePriorCoordinatorActive(() -> {
            assertThat(replacement.runCycle()).isOne();
            assertThat(finished).as("a prior coordinator could still launch work").isEmpty();
            assertThat(replacement.states().state(label).orElseThrow().kind()).isEqualTo(MoveStates.Kind.BLOCKED);
        });
        clock.advance(Duration.ofMillis(10));
        assertThat(replacement.runCycle()).isOne();
        assertThat(finished).containsExactly(label);
    }

    @Test
    void vanishedArchiveWaitsForPriorCoordinator() throws Exception {
        String label = "m-vanished";
        String run = label + "/globex/leafed_m2_globex";
        register(label, "leafed", 50, 0);
        assertThat(worker(resetInstaller(), null).runCycle()).isOne();
        var before = activeRuns(label);
        assertThat(before).hasSize(6).contains(run);
        DataMoveTestFixtures.dropGlobexLeaf(su);
        var clock = new DataMoveFailureIntegrationTest.MutableClock();
        var replacement = worker(installed(), null, FailureHandler.BLOCK_ALWAYS, MoveFinisher.RUNS_ONLY, true, clock);

        whilePriorCoordinatorActive(() -> {
            assertThat(replacement.runCycle()).isOne();
            assertThat(activeRuns(label)).as("the vanished leaf's run must remain active").isEqualTo(before);
            assertThat(replacement.states().state(label).orElseThrow().kind()).isEqualTo(MoveStates.Kind.BLOCKED);
        });
        clock.advance(Duration.ofMillis(10));
        assertThat(replacement.runCycle()).isOne();
        assertThat(activeRuns(label)).hasSize(5).doesNotContain(run);
        assertThat(ctx().fetchCount(table("dml_utils_data", "migration_run"),
            DSL.field(DSL.name("label"), String.class).eq(run)
                .and(DSL.field(DSL.name("archived_at")).isNotNull()))).isOne();
    }

    private void whilePriorCoordinatorActive(Runnable check) throws Exception {
        int free = MovePreflight.freeWorkerSlots(ctx());
        var key = DSL.val(6721903L);
        String name = DataMoveWorker.APPLICATION_NAME_PREFIX + "previous-call";
        try (var connection = adminPool.getConnection()) {
            var prior = DSL.using(connection, org.jooq.SQLDialect.POSTGRES);
            connection.setAutoCommit(false);
            prior.select(DSL.function("set_config", String.class, DSL.val("application_name"),
                DSL.val(name), DSL.val(true))).fetch();
            ctx().select(DSL.function("pg_advisory_lock", Object.class, key)).fetch();
            try {
                var blocked = prior.select(DSL.function("pg_advisory_xact_lock", Object.class, key)).fetchAsync();
                try {
                    var active = ctx().selectOne().from(table("pg_catalog", "pg_stat_activity"))
                        .where(DSL.field(DSL.name("application_name"), String.class).eq(name))
                        .and(DSL.field(DSL.name("state"), String.class).eq("active"))
                        .and(DSL.field(DSL.name("wait_event_type"), String.class).eq("Lock"));
                    long deadline = System.nanoTime() + Duration.ofSeconds(10).toNanos();
                    while (!ctx().fetchExists(active) && System.nanoTime() < deadline) {
                        Thread.sleep(25);
                    }
                    assertThat(ctx().fetchExists(active)).isTrue();
                    assertThat(MovePreflight.freeWorkerSlots(ctx())).isEqualTo(free);
                    check.run();
                } finally {
                    ctx().select(DSL.function("pg_advisory_unlock", Boolean.class, key)).fetch();
                    blocked.toCompletableFuture().get(10, TimeUnit.SECONDS);
                }
            } finally {
                connection.rollback();
            }
        }
    }
}
