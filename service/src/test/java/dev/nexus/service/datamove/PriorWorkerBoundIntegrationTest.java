// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.BootWorkRegistry;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.sql.Connection;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-qouqu.1.18: the progress deadline cancels the CALL, but the pg_background chunk worker it launched keeps waiting on
 * whatever holds its target (statement_timeout, lock_timeout and worker_timeout are 0 in it) and nothing else starts while it
 * lives. The worker bounds it, says what it waits for, and marks the move as needing an operator. A real chunk worker on the
 * pg_background image, blocked on row locks held by another session.
 */
class PriorWorkerBoundIntegrationTest extends DataMoveIntegrationBase {

    private static final Field<Integer> PID = DSL.field(DSL.name("pid"), Integer.class);
    private static final Field<String> QUERY = DSL.field(DSL.name("query"), String.class);
    private static final Field<String> BACKEND_TYPE = DSL.field(DSL.name("backend_type"), String.class);
    private static final int ROWS = 100_000;

    private Connection holder;
    private final ListAppender<ILoggingEvent> logs = new ListAppender<>();
    private Logger root;

    @BeforeEach
    void captureLog() {
        root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        logs.list.clear();
        logs.start();
        root.addAppender(logs);
    }

    @AfterEach
    void releaseAndDetach() throws Exception {
        root.detachAppender(logs);
        logs.stop();
        if (holder != null) {
            holder.rollback();
            holder.close();
            holder = null;
        }
    }

    @Test
    void aChunkWorkerTheDeadlineLeftBehindIsEndedWithinItsBound_andTheRunStillCompletesOnce() throws Exception {
        String label = "m-held";
        register(label, "plain_rows", 25_000, 0);
        var clock = new DataMoveFailureIntegrationTest.MutableClock();
        var w = worker(resetInstaller(), 0, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock),
            MoveFinisher.RUNS_ONLY, true, clock);
        w.progressLimit = Duration.ofSeconds(2);
        w.priorWorkerBound = Duration.ofSeconds(25);
        var calls = new AtomicInteger();
        w.beforeCallHook = calls::incrementAndGet;
        holdRows();

        w.runCycle();   // the deadline cancels the CALL
        var survivors = chunkWorkers();
        assertThat(survivors).as("the chunk worker outlives its cancelled CALL").hasSize(1);
        int survivor = survivors.get(0);

        clock.advance(Duration.ofMinutes(1));
        w.runCycle();   // the worker is still inside its bound: the move waits for it
        assertThat(chunkWorkers()).containsExactly(survivor);
        assertThat(calls.get()).as("no CALL while a chunk worker lives").isOne();
        var waiting = w.states().state(label).orElseThrow();
        assertThat(waiting.kind()).isEqualTo(MoveStates.Kind.BLOCKED);
        assertThat(MoveReasons.publicForm(waiting.reason())).isEqualTo("waiting for earlier chunk workers to exit");
        assertThat(waiting.needsOperator()).isFalse();
        assertThat(events("data_move_waiting_for_prior_workers")).isNotEmpty()
            .allSatisfy(m -> assertThat(m).contains("label=\"m-held\"").contains("pid=" + survivor));

        awaitWorkerAge(survivor, w.priorWorkerBound);
        clock.advance(Duration.ofMinutes(5));
        w.runCycle();   // over the bound, with the lock still held: the worker is ended and the next CALL starts
        assertThat(chunkWorkers()).as("the worker is gone while the lock is still held").doesNotContain(survivor);
        assertThat(calls.get()).isEqualTo(2);
        assertThat(events("data_move_prior_worker_terminated")).singleElement()
            .satisfies(m -> assertThat(m).contains("pid=" + survivor).contains("exited=true"));
        assertThat(events("data_move_needs_operator")).singleElement()
            .satisfies(m -> assertThat(m).contains("label=\"m-held\"").contains("bound_ms=25000"));
        var escalated = w.states().state(label).orElseThrow();
        assertThat(escalated.needsOperator()).as("the latch survives the next CALL's own failure").isTrue();
        assertThat(MoveReasons.publicForm(escalated.reason())).endsWith("; needs an operator");
        var registry = new BootWorkRegistry(clock);
        try (var status = new MoveBootWork(registry, w.states(), adminConnection, WORKER_NAME + "-bootwork", clock,
                Duration.ofMinutes(15))) {
            assertThat(status.publish()).isOne();   // what /v1/status reads; close withdraws it
            assertThat(registry.snapshot()).singleElement()
                .satisfies(e -> assertThat(e.what()).contains("needs an operator"));
            assertThat(registry.dataMovesNeedOperator()).singleElement()
                .satisfies(n -> assertThat(n.label()).isEqualTo(label));
        }

        holder.rollback();   // the second CALL's worker, still waiting, commits its chunk after its CALL was retired
        long deadline = System.nanoTime() + Duration.ofSeconds(60).toNanos();
        while (!chunkWorkers().isEmpty()) {
            assertThat(System.nanoTime()).as("the released worker never exited").isLessThan(deadline);
            Thread.sleep(100);
        }
        w.progressLimit = Duration.ofMinutes(5);
        clock.advance(Duration.ofMinutes(20));
        w.runCycle();

        var run = DataMoveRuns.activeRun(ctx(), label);
        assertThat(run.completedAt()).isNotNull();
        assertThat(run.done()).isEqualTo(run.total()).isEqualTo(4);
        assertThat(DataMoveRuns.reconciled(ctx(), run.runId())).as("boundaries and affected rows agree").isTrue();
        assertEveryRowMovedOnce("plain_rows", ROWS);
    }

    @Test
    void anOverdueBackgroundWorkerThatIsNotAChunkOfAMoveIsNeverEnded_butPagesTheWaitingMove() throws Exception {
        String label = "m-other";
        register(label, "plain_rows", 50_000, 0);
        var w = worker(resetInstaller(), 0);
        w.priorWorkerBound = Duration.ofMillis(1);
        var calls = new AtomicInteger();
        w.beforeCallHook = calls::incrementAndGet;
        int free = MovePreflight.freeWorkerSlots(ctx());
        try (var connection = adminPool.getConnection()) {
            var admin = DSL.using(connection, org.jooq.SQLDialect.POSTGRES);
            var lock = admin.select(DSL.function("pg_advisory_xact_lock", Object.class, DSL.val(6721905L)));
            connection.setAutoCommit(false);
            try {
                lock.fetch();
                admin.select(DSL.function(DSL.name("public", "pg_background_launch"), Object.class,
                    DSL.val(admin.renderInlined(lock)), DSL.val(0), DSL.val("unrelated"))).fetch();
                awaitFreeSlots(free - 1);

                w.runCycle();

                assertThat(MovePreflight.freeWorkerSlots(ctx())).as("an unrelated worker keeps its slot").isEqualTo(free - 1);
                assertThat(events("data_move_prior_worker_terminated")).isEmpty();
                assertThat(calls.get()).isZero();
                var state = w.states().state(label).orElseThrow();
                assertThat(state.needsOperator()).isTrue();
                assertThat(MoveReasons.publicForm(state.reason()))
                    .isEqualTo("waiting for earlier chunk workers to exit; needs an operator");
                assertThat(events("data_move_needs_operator")).singleElement();
            } finally {
                connection.rollback();
                awaitFreeSlots(free);
            }
        }
    }

    /** Locks every row of the driving table from a session of its own, so each chunk's UPDATE waits. */
    private void holdRows() throws Exception {
        holder = pg.createConnection("");
        holder.setAutoCommit(false);
        DSL.using(holder, org.jooq.SQLDialect.POSTGRES).selectOne().from(table("dm_test", "plain_rows")).forUpdate().fetch();
    }

    private List<Integer> chunkWorkers() {
        return ctx().select(PID).from(table("pg_catalog", "pg_stat_activity"))
            .where(QUERY.contains("dml_utils_lib.process_migration_chunk("))
            .and(BACKEND_TYPE.eq("pg_background")).fetch(PID);
    }

    private void awaitWorkerAge(int pid, Duration age) throws InterruptedException {
        var started = DSL.field(DSL.name("backend_start"), SQLDataType.TIMESTAMPWITHTIMEZONE);
        var row = ctx().select(started, DSL.function("clock_timestamp", SQLDataType.TIMESTAMPWITHTIMEZONE))
            .from(table("pg_catalog", "pg_stat_activity")).where(PID.eq(pid)).fetchSingle();
        long waitMs = age.toMillis() - Duration.between(row.value1(), row.value2()).toMillis();
        if (waitMs > 0) {
            Thread.sleep(waitMs + 500);
        }
    }

    private List<String> events(String event) {
        return List.copyOf(logs.list).stream().map(ILoggingEvent::getFormattedMessage)
            .filter(m -> m.startsWith("event=" + event + " ")).toList();
    }
}
