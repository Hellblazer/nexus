// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Table;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Clock;
import java.time.Duration;
import java.time.OffsetDateTime;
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
    /** 8 s a chunk, five chunks of {@value #HOLD_CHUNK} rows: a dead CALL's workers outlast the next engine's start by seconds. */
    private static final String HOLD = "hold-stamp-template.sql";
    private static final int HOLD_CHUNK = 20_000;
    /** How long the new CALL's lock wait is sampled for: half the hold, so a slow host still samples inside it. */
    private static final Duration SAMPLE_WINDOW = Duration.ofSeconds(4);

    private DataMoveWorker threaded(Integer sleepOverrideMs, Integer threadsOverride) {
        var w = worker(resetInstaller(), sleepOverrideMs, threadsOverride, FailureHandler.BLOCK_ALWAYS, MoveFinisher.RUNS_ONLY);
        w.threadedMoves = label -> true;
        return w;
    }

    /** A worker whose vetted list is the product's: only the registered stamp moves run on more than one worker. */
    private DataMoveWorker vetted(Integer sleepOverrideMs, Integer threadsOverride) {
        return worker(resetInstaller(), sleepOverrideMs, threadsOverride, FailureHandler.BLOCK_ALWAYS, MoveFinisher.RUNS_ONLY);
    }

    /** As {@link #threaded}, with the failure handler the engine runs: its retry count and backoff are the row's. */
    private DataMoveWorker engineHandled(Integer sleepOverrideMs, Integer threadsOverride) {
        var w = worker(resetInstaller(), sleepOverrideMs, threadsOverride, new DataMoveFailureHandler(adminConnection, WORKER_NAME, Clock.systemUTC()),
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

    /** The database's clock, the one {@code migration_boundary}'s timestamps are read from. */
    private OffsetDateTime dbNow() {
        return ctx().select(DSL.function("clock_timestamp", SQLDataType.TIMESTAMPWITHTIMEZONE)).fetchOne(0, OffsetDateTime.class);
    }

    /** How many of the run's chunks were claimed before {@code at} and committed after it: a chunk that was running at {@code at}. */
    private int chunksRunningAt(String runLabel, OffsetDateTime at) {
        Table<?> b = table("dml_utils_data", "migration_boundary").as("b");
        Table<?> r = table("dml_utils_data", "migration_run").as("r");
        return ctx().selectCount().from(b).join(r).on(DSL.field(DSL.name("r", "run_id"), Long.class).eq(DSL.field(DSL.name("b", "run_id"), Long.class)))
            .where(DSL.field(DSL.name("r", "label"), String.class).eq(runLabel)).and(DSL.field(DSL.name("r", "archived_at")).isNull())
            .and(DSL.field(DSL.name("b", "started_at"), SQLDataType.TIMESTAMPWITHTIMEZONE).lt(at))
            .and(DSL.field(DSL.name("b", "completed_at"), SQLDataType.TIMESTAMPWITHTIMEZONE).gt(at))
            .fetchOne(0, Integer.class);
    }

    private static final Field<Integer> ACTIVITY_PID = DSL.field(DSL.name("pid"), Integer.class);

    /** The chunk workers running now: background backends whose statement is a {@code process_migration_chunk} call. */
    private java.util.Set<Integer> chunkWorkerPids() {
        return java.util.Set.copyOf(ctx().select(ACTIVITY_PID).from(table("pg_catalog", "pg_stat_activity"))
            .where(DSL.field(DSL.name("query"), String.class).like("%process_migration_chunk%"))
            .and(DSL.field(DSL.name("backend_type"), String.class).ne("client backend")).fetch(ACTIVITY_PID));
    }

    /**
     * Chunk workers other than {@code blockers} that a backend in {@code blockers} is blocking right now: a chunk's claim of a
     * boundary row that a named worker holds ({@code pg_blocking_pids}), so a lock wait on anything else does not count.
     */
    private int chunkWorkersBlockedBy(java.util.Set<Integer> blockers) {
        Field<Integer[]> blocking = DSL.function("pg_blocking_pids", SQLDataType.INTEGER.getArrayDataType(), ACTIVITY_PID);
        int n = 0;
        for (var row : ctx().select(ACTIVITY_PID, blocking).from(table("pg_catalog", "pg_stat_activity"))
            .where(DSL.field(DSL.name("query"), String.class).like("%process_migration_chunk%"))
            .and(DSL.field(DSL.name("backend_type"), String.class).ne("client backend")).fetch()) {
            Integer[] by = row.value2();
            if (!blockers.contains(row.value1()) && by != null && java.util.Arrays.stream(by).anyMatch(blockers::contains)) {
                n++;
            }
        }
        return n;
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
        return logged(ch.qos.logback.classic.Level.ALL, body);
    }

    /** As {@link #logged(java.util.concurrent.Callable)}, only the lines at {@code atLeast} or above. */
    private static List<String> logged(ch.qos.logback.classic.Level atLeast, java.util.concurrent.Callable<?> body) throws Exception {
        Logger root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        ListAppender<ILoggingEvent> logs = new ListAppender<>();
        logs.start();
        root.addAppender(logs);
        try {
            body.call();
            return List.copyOf(logs.list).stream().filter(e -> e.getLoggerName().startsWith("dev.nexus.service.datamove"))
                .filter(e -> e.getLevel().isGreaterOrEqual(atLeast))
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
        return killMidMove(first, label, afterChunks, drain, 0);
    }

    /** As above, and the kill waits until {@code inFlight} chunk workers hold a slot: they are the dead CALL's orphans. */
    private DataMoveRuns.Progress killMidMove(DataMoveWorker first, String label, long afterChunks, boolean drain, int inFlight)
        throws Exception {
        int baselineFree = MovePreflight.freeWorkerSlots(ctx());
        var cycle = async(first::runCycle);
        awaitProgress(label, afterChunks);
        long busyBy = System.nanoTime() + Duration.ofSeconds(30).toNanos();
        while (baselineFree - MovePreflight.freeWorkerSlots(ctx()) < inFlight && System.nanoTime() < busyBy) {
            Thread.sleep(5);
        }
        assertThat(baselineFree - MovePreflight.freeWorkerSlots(ctx())).as("chunk workers in flight when the CALL is ended")
            .isGreaterThanOrEqualTo(inFlight);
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
     * The new engine starts while the dead one's chunk workers are still inside their chunk. Each of those chunks takes 8 s, the
     * second worker is built before the kill (its schema migration is behind it), and the kill waits until two chunk workers
     * are in flight, so the new CALL starts well inside them. Its coordinator picks the lowest chunks not yet completed, which are
     * the ones the dead CALL's workers hold; each of its own workers blocks on the boundary's row lock, and sees the boundary
     * completed when the dead one's worker commits (the benign P0C01). Nothing is moved twice.
     *
     * <p>The overlap is asserted, not assumed: chunks of the run were claimed before the new CALL started and committed after it,
     * and while the orphans held their rows a chunk worker of the new CALL was waiting on a lock.
     */
    @Test
    void aRunResumedWhileTheDeadCallsChunkWorkersAreStillRunning_movesEveryRowOnce() throws Exception {
        register("m-nodrain", "plain_rows", HOLD_CHUNK, 0, HOLD);
        var first = threaded(0, 3);
        var second = threaded(0, 3);
        var callStart = new java.util.concurrent.atomic.AtomicReference<OffsetDateTime>();
        second.beforeCallHook = () -> callStart.set(dbNow());
        int baselineFree = MovePreflight.freeWorkerSlots(ctx());

        var midway = killMidMove(first, "m-nodrain", 3, false, 2);   // the first wave of three is done; chunks 4 and 5 are running
        assertThat(MovePreflight.freeWorkerSlots(ctx())).as("chunk workers of the dead CALL are still in their chunk")
            .isLessThanOrEqualTo(baselineFree - 2);

        var orphans = chunkWorkerPids();   // the dead CALL's workers: no other chunk worker exists yet
        assertThat(orphans).as("chunk workers of the dead CALL").hasSizeGreaterThanOrEqualTo(2);

        var resumed = async(second::runCycle);
        long blocked = 0;
        long until = System.nanoTime() + SAMPLE_WINDOW.toNanos();   // well inside the hold: the orphans are still in their chunk
        while (blocked == 0 && System.nanoTime() < until) {
            blocked = chunkWorkersBlockedBy(orphans);
            Thread.sleep(10);
        }
        assertThat(resumed.get(2, TimeUnit.MINUTES)).isEqualTo(1);

        assertThat(callStart.get()).as("the new CALL started").isNotNull();
        assertThat(blocked).as("a chunk worker of the new CALL was blocked by a worker of the dead CALL").isPositive();
        assertThat(chunksRunningAt("m-nodrain", callStart.get())).as("chunks of the dead CALL still running when the new CALL started")
            .isGreaterThanOrEqualTo(2);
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
     * A host that stays short of slots is told once, not on every pass: the second pass of the same run computes the same
     * count and says so at DEBUG, below the engine's log level. The first pass here ends blocked on a launch with no slot, so
     * the same worker takes a second pass at the same free-slot count.
     */
    @Test
    void aReductionThatDoesNotChangeBetweenPasses_isWarnedOnce() throws Exception {
        register("m-twice", "plain_rows", SLOW_CHUNK, 0, SLOW);
        var worker = threaded(0, 3);
        worker.beforeCallHook = () -> {
            try {
                leaveFreeSlots(1);   // the first CALL launches one chunk and finds no slot for the second
            } catch (Exception e) {
                throw new IllegalStateException(e);
            }
        };
        List<String> warned;
        try {
            leaveFreeSlots(3);   // threads = min(3, 3 - 1) = 2
            warned = logged(ch.qos.logback.classic.Level.WARN, () -> {
                assertThat(worker.runCycle()).isEqualTo(1);
                var part = progress("m-twice");
                assertThat(part.total()).as("the run exists").isPositive();
                assertThat(part.done()).as("the first pass ended part way").isBetween(1L, part.total() - 1);
                worker.beforeCallHook = null;
                leaveFreeSlots(3);   // the same short host for the second pass
                for (int i = 0; i < 20 && DataMoveRuns.activeRun(ctx(), "m-twice").completedAt() == null; i++) {
                    Thread.sleep(50);
                    worker.runCycle();
                }
                return null;
            });
        } finally {
            DataMoveTestFixtures.releaseWorkerSlots(su);
        }

        assertThat(DataMoveRuns.activeRun(ctx(), "m-twice").completedAt()).as("the run completed in a second pass").isNotNull();
        assertThat(storedThreads("m-twice")).isEqualTo(2);
        assertThat(warned.stream().filter(l -> l.contains("event=data_move_threads_reduced")).count())
            .as("one warning for a reduction that held across two passes").isEqualTo(1);
        assertEveryRowMovedOnce("plain_rows", ROWS);
    }

    /**
     * A move that completes is forgotten, and with it the worker count its runs last applied: the run labelled with the move's
     * own label and the runs of its tenants and leaves ({@code <label>/...}). A move whose label merely starts the same way
     * ({@code -rerun-10} against {@code -rerun-1}, {@code -1x}) and a run that ends in the label are not its runs.
     */
    @Test
    void aMoveThatCompletes_dropsItsOwnRunsFromTheLastAppliedMemory_andNoNearMiss() throws Exception {
        register("m-prune-rerun-1", "plain_rows", 2_000, 0);
        var worker = worker(resetInstaller(), 0, 3, FailureHandler.BLOCK_ALWAYS, new MoveFinisher() {
            @Override
            public Result finish(Context context) {
                return Result.completed();
            }
        });
        worker.threadedMoves = label -> true;
        worker.lastApplied.put("m-prune-rerun-1/t1/leaf_a", 2);
        worker.lastApplied.put("m-prune-rerun-10", 2);
        worker.lastApplied.put("m-prune-rerun-10/t1/leaf_a", 2);
        worker.lastApplied.put("m-prune-rerun-1x", 2);
        worker.lastApplied.put("other/m-prune-rerun-1", 2);

        assertThat(worker.runCycle()).isEqualTo(1);

        assertThat(worker.lastApplied).as("the move's own run (recorded by this pass) and its tenant run are gone, the rest stay")
            .containsOnlyKeys("m-prune-rerun-10", "m-prune-rerun-10/t1/leaf_a", "m-prune-rerun-1x", "other/m-prune-rerun-1");
    }

    /**
     * A slot is taken between the worker's read of the free slots and the CALL's launches (a parallel index build starting): the
     * second launch fails with 53000 after the first chunk committed. That is progress, not a failure: no retry is counted, no
     * backoff grows, and the move finishes.
     */
    @Test
    void aLaunchThatFindsNoSlotAfterChunksCommitted_isProgress_notARetry() throws Exception {
        // 0.5 s a chunk: the chunk that does launch is still running when the next launch fails, and the coordinator drains it
        register("m-slots", "plain_rows", SLOW_CHUNK, 0, SLOW);
        var forgotten = new java.util.concurrent.CopyOnWriteArrayList<String>();
        var worker = worker(resetInstaller(), 0, 3, new DataMoveFailureHandler(adminConnection, WORKER_NAME, Clock.systemUTC()),
            new MoveFinisher() {
                @Override
                public Result finish(Context context) {
                    return Result.leftOpen();
                }

                @Override
                public void forget(String label) {
                    forgotten.add(label);
                }
            });
        worker.threadedMoves = label -> true;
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
        assertThat(state.reason()).contains(first.done() + " of " + first.total());
        assertThat(MoveReasons.publicForm(state.reason())).as("what the status and nx upgrade read")
            .isEqualTo("waiting for a background worker slot");
        assertThat(forgotten).as("a pass that ends blocked ends the finisher's run of deferrals, as a failure does").contains("m-slots");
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
