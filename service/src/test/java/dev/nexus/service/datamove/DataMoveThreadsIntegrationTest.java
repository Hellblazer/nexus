// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Clock;
import java.time.Duration;
import java.util.HexFormat;
import java.util.List;
import java.util.concurrent.TimeUnit;

/**
 * nexus-zzbtl: a local engine runs a move's chunks on more than one dml_utils worker ({@code NX_DATA_MOVE_THREADS}). The
 * worker is built with the setting a local engine would carry; the runs are real dml_utils runs on the pg_background image.
 *
 * <p>What has to hold with three workers at once: every row is moved exactly once ({@code n} is the move's counter, a row
 * moved once ends at 1), the run's progress counters add up, the table ends as the one-worker run leaves it, chunks really
 * overlap, and a run stopped part way resumes (at once, with chunk workers of the dead CALL still running, or later), with the
 * stored worker count brought to the setting up or down. A move that is not vetted, a throttled run, a host short of slots and a
 * failing read or write of the run's tuning each have their own case.
 *
 * <p>Test moves here are labelled {@code m-*}; the worker's vetted list is the product's, so {@link #threaded} replaces it with
 * "every move", and {@link #vetted} keeps it.
 */
class DataMoveThreadsIntegrationTest extends DataMoveIntegrationBase {

    private static final int ROWS = 100_000;
    /** 0.5 s a chunk: a run of {@value #SLOW_CHUNK} rows a chunk takes seconds, so a test can stop it part way. */
    private static final String SLOW = "slow-stamp-template.sql";
    private static final int SLOW_CHUNK = 5_000;

    private DataMoveWorker threaded(Integer sleepOverrideMs, Integer threadsOverride) {
        var w = worker(installed(), sleepOverrideMs, threadsOverride, FailureHandler.BLOCK_ALWAYS, MoveFinisher.RUNS_ONLY);
        w.threadedMoves = label -> true;
        return w;
    }

    /** A worker whose vetted list is the product's: only the registered stamp moves run on more than one worker. */
    private DataMoveWorker vetted(Integer sleepOverrideMs, Integer threadsOverride) {
        return worker(installed(), sleepOverrideMs, threadsOverride, FailureHandler.BLOCK_ALWAYS, MoveFinisher.RUNS_ONLY);
    }

    /** As {@link #threaded}, with the failure handler the engine runs: its retry count and backoff are the row's. */
    private DataMoveWorker engineHandled(Integer sleepOverrideMs, Integer threadsOverride) {
        var w = worker(installed(), sleepOverrideMs, threadsOverride, new DataMoveFailureHandler(adminConnection, WORKER_NAME, Clock.systemUTC()),
            MoveFinisher.RUNS_ONLY);
        w.threadedMoves = label -> true;
        return w;
    }

    /** The {@code threads} the run of {@code runLabel} stores (what a resumed CALL uses). */
    private int storedThreads(String runLabel) {
        return ctx().select(DSL.field(DSL.name("threads"), Integer.class)).from(table("dml_utils_data", "migration_run"))
            .where(LABEL.eq(runLabel)).and(DSL.field(DSL.name("archived_at")).isNull()).fetchOne(0, Integer.class);
    }

    private int storedSleepMs(String runLabel) {
        return ctx().select(DSL.field(DSL.name("sleep_ms"), Integer.class)).from(table("dml_utils_data", "migration_run"))
            .where(LABEL.eq(runLabel)).and(DSL.field(DSL.name("archived_at")).isNull()).fetchOne(0, Integer.class);
    }

    private int transientRetries(String label) {
        return ctx().select(DSL.field(DSL.name("transient_retries"), Integer.class)).from(table("nexus", "data_moves"))
            .where(LABEL.eq(label)).fetchOne(0, Integer.class);
    }

    /** How many pairs of the run's chunks were claimed and finished while another was: two chunks ran at once. */
    private int overlappingChunkPairs(String runLabel) {
        return overlappingChunkPairs(RUN_LABEL.eq(runLabel));
    }

    /** One hash of every row's key and counters: two runs that left the same table leave the same hash. */
    private String tableHash() throws Exception {
        Field<String> a = DSL.field(DSL.name("a"), String.class);
        Field<String> b = DSL.field(DSL.name("b"), String.class);
        Field<byte[]> c = DSL.field(DSL.name("c"), byte[].class);
        var md = MessageDigest.getInstance("MD5");
        for (var row : ctx().select(a, b, c, N, TOUCHED_BY).from(table("dm_test", "plain_rows")).orderBy(a, b, c).fetch()) {
            md.update((row.value1() + "/" + row.value2() + "/" + HexFormat.of().formatHex(row.value3()) + "/" + row.value4() + "/"
                + (row.value5() == null ? "-" : row.value5()) + ",").getBytes(StandardCharsets.UTF_8));
        }
        return HexFormat.of().formatHex(md.digest());
    }

    private void assertRunAddsUp(String runLabel) {
        var run = DataMoveRuns.activeRun(ctx(), runLabel);
        assertThat(run).isNotNull();
        assertThat(run.completedAt()).as("the run completed").isNotNull();
        assertThat(run.done()).as("every chunk is counted done, once").isEqualTo(run.total());
        long rows = ctx().select(DSL.field(DSL.name("total_rows_affected"), Long.class)).from(table("dml_utils_data", "migration_run"))
            .where(LABEL.eq(runLabel)).and(DSL.field(DSL.name("archived_at")).isNull()).fetchOne(0, Long.class);
        assertThat(rows).as("the chunks' affected rows add up to the table").isEqualTo(ROWS);
    }

    /** Every {@code event=data_move_*} line the datamove loggers write while {@code body} runs. */
    private static List<String> logged(java.util.concurrent.Callable<?> body) throws Exception {
        Logger root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        ListAppender<ILoggingEvent> logs = new ListAppender<>();
        logs.start();
        root.addAppender(logs);
        try {
            body.call();
            return List.copyOf(logs.list).stream().filter(e -> e.getLoggerName().startsWith("dev.nexus.service.datamove"))
                .map(ILoggingEvent::getFormattedMessage).filter(m -> m.contains("event=data_move_")).toList();
        } finally {
            root.detachAppender(logs);
            logs.stop();
        }
    }

    @Test
    void threeWorkers_moveEveryRowOnce_theCountersAddUp_andChunksOverlap() throws Exception {
        register("m-t3", "plain_rows", 2_000, 0);

        assertThat(threaded(0, 3).runCycle()).isEqualTo(1);

        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertRunAddsUp("m-t3");
        assertThat(storedThreads("m-t3")).as("the run was created with the setting").isEqualTo(3);
        assertThat(overlappingChunkPairs("m-t3")).as("with three workers some chunks run at once").isPositive();
    }

    @Test
    void oneWorker_neverOverlaps_andAnEngineWithNoOverrideRunsOne() throws Exception {
        register("m-t1", "plain_rows", 2_000, 0);

        assertThat(threaded(0, null).runCycle()).isEqualTo(1);

        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertRunAddsUp("m-t1");
        assertThat(storedThreads("m-t1")).as("a managed engine's CALL names one worker").isEqualTo(1);
        assertThat(overlappingChunkPairs("m-t1")).isZero();
    }

    @Test
    void threeWorkers_leaveTheTableAsOneWorkerLeavesIt() throws Exception {
        register("m-eq1", "plain_rows", 2_000, 0);
        assertThat(threaded(0, 1).runCycle()).isEqualTo(1);
        assertEveryRowMovedOnce("plain_rows", ROWS);
        String withOne = tableHash();

        DataMoveTestFixtures.rebuild(su);   // the same rows again, moved by nobody
        ctx().deleteFrom(table("nexus", "data_moves")).execute();
        register("m-eq3", "plain_rows", 2_000, 0);
        assertThat(threaded(0, 3).runCycle()).isEqualTo(1);
        assertEveryRowMovedOnce("plain_rows", ROWS);

        assertThat(tableHash()).as("every row's key, counter and tenant mark").isEqualTo(withOne);
        assertThat(overlappingChunkPairs("m-eq3")).isPositive();
        assertThat(overlappingChunkPairs("m-eq1")).isZero();
    }

    // ── which moves, and how fast ───────────────────────────────────────────────────────────────────────────

    @Test
    void aMoveThatIsNotVetted_runsOneWorker_whateverTheSetting() throws Exception {
        register("m-novet", "plain_rows", 2_000, 0);

        assertThat(vetted(0, 3).runCycle()).isEqualTo(1);

        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertRunAddsUp("m-novet");
        assertThat(storedThreads("m-novet")).as("not on the list: the CALL names one worker").isEqualTo(1);
        assertThat(overlappingChunkPairs("m-novet")).isZero();
    }

    @Test
    void aMoveThatIsNotVetted_leavesAStoredCountAlone() throws Exception {
        register("m-novet-kill", "plain_rows", SLOW_CHUNK, 0, SLOW);
        killMidMove(vetted(0, 3), "m-novet-kill", 3, true);
        assertThat(storedThreads("m-novet-kill")).isEqualTo(1);
        ctx().select(DSL.function(DSL.name("dml_utils", "set_migration_run_threads"), Object.class, DSL.val("m-novet-kill"), DSL.val(2))).fetch();

        assertThat(vetted(0, 3).runCycle()).isEqualTo(1);

        assertThat(storedThreads("m-novet-kill")).as("no sync for a move that is not vetted").isEqualTo(2);
        assertEveryRowMovedOnce("plain_rows", ROWS);
    }

    @Test
    void aThrottledRun_usesOneWorker() throws Exception {
        register("m-throttled", "plain_rows", 20_000, 5);

        assertThat(threaded(null, 3).runCycle()).as("the row's own sleep_ms is 5 ms").isEqualTo(1);

        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertThat(storedThreads("m-throttled")).as("a pause between chunks, so no second worker").isEqualTo(1);
        assertThat(overlappingChunkPairs("m-throttled")).isZero();
    }

    @Test
    void aRunStoredAtThreeAndThenThrottled_isBroughtDownToOne() throws Exception {
        register("m-thr-down", "plain_rows", SLOW_CHUNK, 0, SLOW);
        killMidMove(threaded(0, 3), "m-thr-down", 3, true);
        assertThat(storedThreads("m-thr-down")).isEqualTo(3);

        assertThat(threaded(7, 3).runCycle()).isEqualTo(1);

        assertThat(storedThreads("m-thr-down")).isEqualTo(1);
        assertThat(storedSleepMs("m-thr-down")).isEqualTo(7);
        assertEveryRowMovedOnce("plain_rows", ROWS);
    }

    // ── stop and resume ─────────────────────────────────────────────────────────────────────────────────────

    /**
     * The engine's coordinator backend is ended part way, as the base's kill test does. With {@code drain} the chunk workers
     * already launched are waited out; without it the caller goes on while they still run their chunk.
     */
    private DataMoveRuns.Progress killMidMove(DataMoveWorker first, String label, long afterChunks, boolean drain) throws Exception {
        int baselineFree = MovePreflight.freeWorkerSlots(ctx());
        var cycle = async(first::runCycle);
        awaitProgress(label, afterChunks);
        int pid = -1;
        for (int i = 0; i < 100 && pid < 0; i++) {
            pid = callPid();
            Thread.sleep(20);
        }
        ctx().select(DSL.function("pg_terminate_backend", SQLDataType.BOOLEAN, DSL.val(pid))).fetch();
        cycle.get(2, TimeUnit.MINUTES);
        first.close();
        assertThat(first.states().state(label).orElseThrow().kind()).isEqualTo(MoveStates.Kind.BLOCKED);
        if (drain) {
            long deadline = System.nanoTime() + Duration.ofMinutes(1).toNanos();
            while (MovePreflight.freeWorkerSlots(ctx()) < baselineFree && System.nanoTime() < deadline) {
                Thread.sleep(50);
            }
            assertThat(MovePreflight.freeWorkerSlots(ctx())).as("the chunk workers in flight finished").isGreaterThanOrEqualTo(baselineFree);
        }
        var midway = progress(label);
        assertThat(midway.done()).as("some chunks committed before the kill, and not all").isBetween(1L, midway.total() - 1);
        assertThat(ctx().fetchCount(table("dm_test", "plain_rows"), N.gt(1))).as("no row moved twice before the stop").isZero();
        return midway;
    }

    @Test
    void aThreeWorkerRunStoppedPartWay_resumesWithThree_andMovesEveryRowOnce() throws Exception {
        register("m-kill3", "plain_rows", SLOW_CHUNK, 0, SLOW);
        var midway = killMidMove(threaded(0, 3), "m-kill3", 4, true);
        assertThat(storedThreads("m-kill3")).isEqualTo(3);

        assertThat(threaded(0, 3).runCycle()).as("the next boot works the same move").isEqualTo(1);

        var end = progress("m-kill3");
        assertThat(end.done()).isGreaterThanOrEqualTo(midway.done()).isEqualTo(end.total()).isEqualTo(midway.total());
        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertRunAddsUp("m-kill3");
        assertThat(storedThreads("m-kill3")).isEqualTo(3);
    }

    /**
     * The new engine starts while the dead one's chunk workers are still inside their chunk: its coordinator claims a boundary
     * one of them holds, waits for the row lock, and sees it completed when the worker commits. Nothing is moved twice.
     */
    @Test
    void aRunResumedWhileTheDeadCallsChunkWorkersAreStillRunning_movesEveryRowOnce() throws Exception {
        register("m-nodrain", "plain_rows", SLOW_CHUNK, 0, SLOW);
        int baselineFree = MovePreflight.freeWorkerSlots(ctx());
        var midway = killMidMove(threaded(0, 3), "m-nodrain", 4, false);
        assertThat(MovePreflight.freeWorkerSlots(ctx())).as("chunk workers of the dead CALL are still in their chunk")
            .isLessThan(baselineFree);

        assertThat(threaded(0, 3).runCycle()).isEqualTo(1);

        var end = progress("m-nodrain");
        assertThat(end.done()).isEqualTo(end.total()).isEqualTo(midway.total());
        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertRunAddsUp("m-nodrain");
    }

    @Test
    void aRunStartedWithOneWorker_isBroughtToTheSettingWhenItResumes() throws Exception {
        register("m-up", "plain_rows", SLOW_CHUNK, 0, SLOW);
        var midway = killMidMove(threaded(0, 1), "m-up", 3, true);
        assertThat(storedThreads("m-up")).as("started by an engine that ran one worker").isEqualTo(1);
        assertThat(overlappingChunkPairs("m-up")).isZero();

        assertThat(threaded(0, 3).runCycle()).isEqualTo(1);

        assertThat(storedThreads("m-up")).as("a resumed run keeps its stored count, so the worker set it").isEqualTo(3);
        assertThat(progress("m-up").done()).isEqualTo(midway.total());
        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertRunAddsUp("m-up");
        assertThat(overlappingChunkPairs("m-up")).as("the rest of the run used the workers").isPositive();
    }

    @Test
    void aRunStartedWithThreeWorkers_isBroughtDownToTheSettingWhenItResumes() throws Exception {
        register("m-down", "plain_rows", SLOW_CHUNK, 0, SLOW);
        var midway = killMidMove(threaded(0, 3), "m-down", 4, true);
        assertThat(storedThreads("m-down")).isEqualTo(3);
        int overlapBefore = overlappingChunkPairs("m-down");
        assertThat(overlapBefore).as("the first CALL ran its chunks at once").isPositive();

        assertThat(threaded(0, 1).runCycle()).isEqualTo(1);

        assertThat(storedThreads("m-down")).as("an operator who lowered the setting is obeyed on resume").isEqualTo(1);
        assertThat(progress("m-down").done()).isEqualTo(midway.total());
        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertRunAddsUp("m-down");
        assertThat(overlappingChunkPairs("m-down")).as("the resumed chunks ran one at a time").isEqualTo(overlapBefore);
    }

    @Test
    void aManagedEngine_leavesAStoredCountAlone() throws Exception {
        register("m-managed", "plain_rows", SLOW_CHUNK, 0, SLOW);
        killMidMove(threaded(0, 1), "m-managed", 3, true);
        ctx().select(DSL.function(DSL.name("dml_utils", "set_migration_run_threads"), Object.class, DSL.val("m-managed"), DSL.val(2))).fetch();

        assertThat(threaded(0, null).runCycle()).isEqualTo(1);

        assertThat(storedThreads("m-managed")).as("no override: the worker does not touch the run's count").isEqualTo(2);
        assertEveryRowMovedOnce("plain_rows", ROWS);
    }

    // ── a host short of slots ───────────────────────────────────────────────────────────────────────────────

    @Test
    void aHostWithFewFreeSlots_lowersTheCallsWorkerCount_andSaysSo() throws Exception {
        register("m-few", "plain_rows", 2_000, 0);
        leaveFreeSlots(3);   // threads = min(3, free - 1): one slot is the coordinator's

        var lines = logged(() -> threaded(0, 3).runCycle());
        DataMoveTestFixtures.releaseWorkerSlots(su);

        assertThat(lines).anyMatch(l -> l.contains("event=data_move_threads_reduced") && l.contains("free_slots=3") && l.contains("applied=2"));
        assertThat(storedThreads("m-few")).as("two workers and the coordinator's slot").isEqualTo(2);
        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertRunAddsUp("m-few");
    }

    @Test
    void aHostWithPlentyOfSlots_isNotReduced() throws Exception {
        register("m-many", "plain_rows", 2_000, 0);

        var lines = logged(() -> threaded(0, 3).runCycle());

        assertThat(lines).noneMatch(l -> l.contains("event=data_move_threads_reduced"));
        assertThat(storedThreads("m-many")).isEqualTo(3);
    }

    /**
     * A slot is taken between the worker's read of the free slots and the CALL's launches (a parallel index build starting): the
     * second launch fails with 53000 after the first chunk committed. That is progress, not a failure: no retry is counted, no
     * backoff grows, and the move finishes.
     */
    @Test
    void aLaunchThatFindsNoSlotAfterChunksCommitted_isProgress_notARetry() throws Exception {
        register("m-slots", "plain_rows", 2_000, 0);
        var worker = engineHandled(0, 3);
        worker.beforeCallHook = () -> {
            try {
                leaveFreeSlots(1);
            } catch (Exception e) {
                throw new IllegalStateException(e);
            }
        };

        assertThat(worker.runCycle()).isEqualTo(1);

        var first = progress("m-slots");
        assertThat(first.done()).as("the chunk that did launch committed").isBetween(1L, first.total() - 1);
        assertThat(transientRetries("m-slots")).as("no retry is counted for a full slot pool after progress").isZero();
        var state = worker.states().state("m-slots").orElseThrow();
        assertThat(state.kind()).isEqualTo(MoveStates.Kind.BLOCKED);
        assertThat(state.reason()).contains("background worker slots").contains(first.done() + " of " + first.total());
        assertThat(completedAt("m-slots")).isNull();

        worker.beforeCallHook = null;
        DataMoveTestFixtures.releaseWorkerSlots(su);
        long freed = System.nanoTime() + Duration.ofSeconds(30).toNanos();
        while (MovePreflight.freeWorkerSlots(ctx()) < 4 && System.nanoTime() < freed) {
            Thread.sleep(50);
        }
        for (int i = 0; i < 10 && DataMoveRuns.activeRun(ctx(), "m-slots").completedAt() == null; i++) {
            Thread.sleep(50);   // the blocked move waits out its retry (10 ms here)
            worker.runCycle();
            assertThat(transientRetries("m-slots")).as("never past one, however many passes").isLessThanOrEqualTo(1);
        }
        assertThat(DataMoveRuns.activeRun(ctx(), "m-slots").completedAt()).as("the run completes").isNotNull();
        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertRunAddsUp("m-slots");
        assertThat(transientRetries("m-slots")).isZero();
    }

    // ── the tuning writes are not the move's fault ─────────────────────────────────────────────────────────

    private static DataMoveWorker.RunTuning failing(boolean slots, boolean threads, boolean sleep) {
        return new DataMoveWorker.RunTuning() {
            @Override
            public int freeSlots(DSLContext ctx) {
                if (slots) {
                    throw new DataAccessException("the free slots could not be read");
                }
                return DataMoveWorker.DEFAULT_TUNING.freeSlots(ctx);
            }

            @Override
            public void setThreads(DSLContext ctx, String runLabel, int n) {
                if (threads) {
                    throw new DataAccessException("the worker count could not be written");
                }
                DataMoveWorker.DEFAULT_TUNING.setThreads(ctx, runLabel, n);
            }

            @Override
            public void setSleepMs(DSLContext ctx, String runLabel, int ms) {
                if (sleep) {
                    throw new DataAccessException("the throttle could not be written");
                }
                DataMoveWorker.DEFAULT_TUNING.setSleepMs(ctx, runLabel, ms);
            }
        };
    }

    @Test
    void aFailedReadOfTheFreeSlots_runsOneWorker_andTheMoveGoesOn() throws Exception {
        register("m-noread", "plain_rows", 2_000, 0);
        var worker = threaded(0, 3);
        worker.tuning = failing(true, false, false);

        var lines = logged(worker::runCycle);

        assertThat(lines).anyMatch(l -> l.contains("event=data_move_threads_failed"));
        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertRunAddsUp("m-noread");
        assertThat(storedThreads("m-noread")).as("a new run: one worker").isEqualTo(1);
        assertThat(transientRetries("m-noread")).isZero();
    }

    @Test
    void aFailedWriteOfTheWorkerCountOrTheThrottle_keepsTheStoredOnes_andTheMoveGoesOn() throws Exception {
        register("m-nowrite", "plain_rows", SLOW_CHUNK, 0, SLOW);
        killMidMove(threaded(5, 1), "m-nowrite", 3, true);
        assertThat(storedThreads("m-nowrite")).isEqualTo(1);
        assertThat(storedSleepMs("m-nowrite")).isEqualTo(5);
        var worker = threaded(0, 3);
        worker.tuning = failing(false, true, true);

        var lines = logged(worker::runCycle);

        assertThat(lines).anyMatch(l -> l.contains("event=data_move_threads_failed"));
        assertThat(lines).anyMatch(l -> l.contains("event=data_move_sleep_failed"));
        assertThat(storedThreads("m-nowrite")).as("the stored count stands").isEqualTo(1);
        assertThat(storedSleepMs("m-nowrite")).as("the stored throttle stands").isEqualTo(5);
        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertRunAddsUp("m-nowrite");
        assertThat(transientRetries("m-nowrite")).isZero();
    }
}
