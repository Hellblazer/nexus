// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.jooq.Field;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Duration;
import java.util.HexFormat;
import java.util.concurrent.TimeUnit;

/**
 * nexus-zzbtl: a local engine runs a move's chunks on more than one dml_utils worker ({@code NX_DATA_MOVE_THREADS}). The
 * worker is built with the setting a local engine would carry; the runs are real dml_utils runs on the pg_background image.
 *
 * <p>What has to hold with three workers at once: every row is moved exactly once ({@code n} is the move's counter, a row
 * moved once ends at 1), the run's progress counters add up, the table ends as the one-worker run leaves it, chunks really
 * overlap, and a run stopped part way resumes, with the stored worker count brought to the setting.
 */
class DataMoveThreadsIntegrationTest extends DataMoveIntegrationBase {

    private static final int ROWS = 100_000;

    private DataMoveWorker threaded(Integer sleepOverrideMs, Integer threadsOverride) {
        return worker(installed(), sleepOverrideMs, threadsOverride, FailureHandler.BLOCK_ALWAYS, MoveFinisher.RUNS_ONLY);
    }

    /** The {@code threads} the run of {@code runLabel} stores (what a resumed CALL uses). */
    private int storedThreads(String runLabel) {
        return ctx().select(DSL.field(DSL.name("threads"), Integer.class)).from(table("dml_utils_data", "migration_run"))
            .where(LABEL.eq(runLabel)).and(DSL.field(DSL.name("archived_at")).isNull()).fetchOne(0, Integer.class);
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

    /** The engine's coordinator backend is ended part way, as the base's kill test does; chunk workers already launched finish their chunk. */
    private DataMoveRuns.Progress killMidMove(DataMoveWorker first, String label, long afterChunks) throws Exception {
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
        long drain = System.nanoTime() + Duration.ofMinutes(1).toNanos();
        while (MovePreflight.freeWorkerSlots(ctx()) < baselineFree && System.nanoTime() < drain) {
            Thread.sleep(50);
        }
        assertThat(MovePreflight.freeWorkerSlots(ctx())).as("the chunk workers in flight finished").isGreaterThanOrEqualTo(baselineFree);
        var midway = progress(label);
        assertThat(midway.done()).as("some chunks committed before the kill, and not all").isBetween(1L, midway.total() - 1);
        assertThat(ctx().fetchCount(table("dm_test", "plain_rows"), N.gt(1))).as("no row moved twice before the stop").isZero();
        return midway;
    }

    @Test
    void aThreeWorkerRunStoppedPartWay_resumesWithThree_andMovesEveryRowOnce() throws Exception {
        register("m-kill3", "plain_rows", 1_000, 10);
        var midway = killMidMove(threaded(10, 3), "m-kill3", 8);
        assertThat(storedThreads("m-kill3")).isEqualTo(3);

        assertThat(threaded(0, 3).runCycle()).as("the next boot works the same move").isEqualTo(1);

        var end = progress("m-kill3");
        assertThat(end.done()).isGreaterThanOrEqualTo(midway.done()).isEqualTo(end.total()).isEqualTo(midway.total());
        assertEveryRowMovedOnce("plain_rows", ROWS);
        assertRunAddsUp("m-kill3");
        assertThat(storedThreads("m-kill3")).isEqualTo(3);
    }

    @Test
    void aRunStartedWithOneWorker_isBroughtToTheSettingWhenItResumes() throws Exception {
        register("m-up", "plain_rows", 1_000, 10);
        var midway = killMidMove(threaded(10, 1), "m-up", 8);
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
    void aManagedEngine_leavesAStoredCountAlone() throws Exception {
        register("m-managed", "plain_rows", 1_000, 10);
        killMidMove(threaded(10, 1), "m-managed", 8);
        ctx().select(DSL.function(DSL.name("dml_utils", "set_migration_run_threads"), Object.class, DSL.val("m-managed"), DSL.val(2))).fetch();

        assertThat(threaded(0, null).runCycle()).isEqualTo(1);

        assertThat(storedThreads("m-managed")).as("no override: the worker does not touch the run's count").isEqualTo(2);
        assertEveryRowMovedOnce("plain_rows", ROWS);
    }

    @Test
    void theHostsFreeSlotsAreRead_notAssumed() {
        assertThat(MovePreflight.freeWorkerSlots(ctx())).as("slots the clamp reads").isGreaterThanOrEqualTo(3);
    }
}
