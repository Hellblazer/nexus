// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.VectorSeeds;
import org.jooq.Condition;
import org.jooq.Field;
import org.jooq.Record;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.math.BigDecimal;
import java.time.Clock;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeSet;
import java.util.concurrent.TimeUnit;

/**
 * nexus-zzbtl: the registered {@code rdr229-stamp-chunks} move (the one that is 615 s of a 728 s upgrade on an 86,000-row
 * store), run for real on the production worker with the worker count a local engine carries. The registration is the one the
 * product changelog wrote; only the chunk size is made small so a few hundred rows are many chunks.
 *
 * <p>With three workers: every old row is stamped with the id of its registry row and written once, a stamped row is left
 * alone, the run's counters add up, and the result is the one a single worker gives. A run stopped part way resumes at the next
 * chunk and writes nothing the first run already stamped.
 */
class CollectionIdStampChunksThreadsIntegrationTest extends DataMoveIntegrationBase {

    private static final String TABLE = "chunks";
    /** Rows of the killed run: one-row chunks, with no pause between them, so enough that the kill lands part way. */
    private static final int ROWS_KILLED = 400;
    private static final String LABEL_CHUNKS = StampMoveSpecs.LABEL_PREFIX + TABLE;
    private static final Field<String> FAILURE = DSL.field(DSL.name("failure"), String.class);

    private static Map<String, Object> registered;

    private final List<String> tenantsUsed = new ArrayList<>();

    @BeforeAll
    void captureRegistration() {
        Record row = ctx().selectFrom(table("nexus", "data_moves")).where(LABEL.eq(LABEL_CHUNKS)).fetchOne();
        assertThat(row).as("the walk registers the move " + LABEL_CHUNKS).isNotNull();
        registered = new LinkedHashMap<>(row.intoMap());
    }

    @AfterEach
    void removeSeeds() {
        for (String t : tenantsUsed) {
            StampMoveSeeds.clean(ctx(), t);
        }
        tenantsUsed.clear();
        for (String run : new ArrayList<>(activeRuns(LABEL_CHUNKS))) {
            ctx().select(DSL.function(DSL.name("dml_utils", "archive_migration_run"), SQLDataType.BIGINT, DSL.val(run))).fetch();
        }
    }

    private String tenant(String scenario) {
        String t = "zzbtl-" + scenario;
        tenantsUsed.add(t);
        return t;
    }

    /** Puts the registration back as the walk wrote it, with a chunk size small enough for a few hundred rows to be many chunks. */
    private void register(int chunkSize) {
        Map<String, Object> row = new LinkedHashMap<>(registered);
        row.put("chunk_size", chunkSize);
        List<Field<?>> columns = new ArrayList<>();
        List<Object> values = new ArrayList<>();
        row.forEach((k, v) -> {
            columns.add(DSL.field(DSL.name(k)));
            values.add(v);
        });
        ctx().insertInto(table("nexus", "data_moves")).columns(columns).values(values).execute();
    }

    private DataMoveWorker productionWorker(int sleepMs, Integer threads) {
        return worker(resetInstaller(), sleepMs, threads, new DataMoveFailureHandler(adminConnection, WORKER_NAME, Clock.systemUTC()),
            new VerifyingFinisher());
    }

    private String failure() {
        return ctx().select(FAILURE).from(table("nexus", "data_moves")).where(LABEL.eq(LABEL_CHUNKS)).fetchOne(FAILURE);
    }

    private void assertStamped(String tenant, StampMoveSeeds.Seeded seeded, Map<String, StampMoveSeeds.RowState> before) {
        var after = StampMoveSeeds.rows(ctx(), TABLE, tenant);
        for (int n = 0; n < seeded.old().size(); n++) {
            String key = seeded.old().get(n);
            assertThat(after.get(key).ids().values()).as("row %d: the id of the registry row of its tenant and name", n)
                .containsExactly(StampMoveSeeds.id(ctx(), tenant, key));
        }
        assertThat(after.get(seeded.stamped())).as("a row the dual write stamped is not written again")
            .isEqualTo(before.get(seeded.stamped()));
    }

    private static final Table<?> RUN = DSL.table(DSL.name("dml_utils_data", "migration_run"));
    private static final Field<Long> ROWS_AFFECTED = DSL.field(DSL.name("total_rows_affected"), Long.class);
    private static final Field<Long> CHUNKS_DONE = DSL.field(DSL.name("total_chunks_completed"), Long.class);
    private static final Field<Long> CHUNKS_TOTAL = DSL.field(DSL.name("total_chunks"), Long.class);
    private static final Field<Integer> THREADS = DSL.field(DSL.name("threads"), Integer.class);
    private static final Field<?> ARCHIVED_AT = DSL.field(DSL.name("archived_at"));

    private static Condition tenantRuns(String tenant) {
        return LABEL.like(LABEL_CHUNKS + "/" + tenant + "/%");
    }

    /** The rows the tenant's runs of the move report affected, and how many chunks they ran. */
    private long[] runTotals(String tenant) {
        var r = ctx().select(DSL.coalesce(DSL.sum(ROWS_AFFECTED), BigDecimal.ZERO), DSL.coalesce(DSL.sum(CHUNKS_DONE), BigDecimal.ZERO),
                DSL.coalesce(DSL.sum(CHUNKS_TOTAL), BigDecimal.ZERO))
            .from(RUN).where(ARCHIVED_AT.isNull()).and(tenantRuns(tenant)).fetchOne();
        assertThat(r.value3().longValue()).as("every chunk of the runs is counted done").isEqualTo(r.value2().longValue());
        return new long[] {r.value1().longValue(), r.value2().longValue()};
    }

    private int overlappingChunkPairs(String tenant) {
        return overlappingChunkPairs(RUN_LABEL.like(LABEL_CHUNKS + "/" + tenant + "/%"));
    }

    private void waitForSlots(int baselineFree) throws InterruptedException {
        long drain = System.nanoTime() + Duration.ofMinutes(1).toNanos();
        while (MovePreflight.freeWorkerSlots(ctx()) < baselineFree && System.nanoTime() < drain) {
            Thread.sleep(50);
        }
    }

    /**
     * An HNSW index on the embedding of the tenant's leaf, as a user's has: every new row version the stamp writes is an insert into
     * it, which is what the move's time goes to (96% of a batch on the 86,000-row store). The seeds carry 768-wide vectors.
     */
    private void hnswOnLeaf(String tenant) throws Exception {
        var leaves = LeafCatalog.tenantLeaves(ctx(), "nexus", TABLE, tenant);
        assertThat(leaves).as("the seed made the tenant's leaf").isNotEmpty();
        for (var tl : leaves) {
            PgContainerHelper.createHnswIndex(su, tl.leaf().schema(), tl.leaf().name(), "idx_hnsw_" + tl.leaf().name(),
                VectorSeeds.chunkEmbedding(768).getName());
        }
    }

    @Test
    void threeWorkers_stampEveryOldRowOnce_leaveTheStampedRow_andTheMoveCompletes() throws Exception {
        String tenant = tenant("three");
        var seeded = StampMoveSeeds.seed(ctx(), TABLE, tenant, StampMoveSeeds.Plan.clean(600));
        hnswOnLeaf(tenant);
        var before = StampMoveSeeds.rows(ctx(), TABLE, tenant);
        register(25);

        assertThat(productionWorker(0, 3).runCycle()).as("the one registered move is worked").isEqualTo(1);

        assertThat(completedAt(LABEL_CHUNKS)).as("it completes: verified, and on_complete ran (failure: %s)", failure()).isNotNull();
        assertStamped(tenant, seeded, before);
        long[] totals = runTotals(tenant);
        assertThat(totals[0]).as("the chunks' affected rows are the old rows, each written once").isEqualTo(600);
        assertThat(totals[1]).as("a chunk of 25 rows").isGreaterThanOrEqualTo(24);
        assertThat(overlappingChunkPairs(tenant)).as("chunks ran at once").isPositive();
        assertThat(ctx().selectDistinct(THREADS).from(RUN).where(ARCHIVED_AT.isNull()).and(tenantRuns(tenant)).fetch(THREADS))
            .as("a run for each model's leaf, each created with the setting")
            .containsExactly(3);
    }

    @Test
    void threeWorkers_giveTheResultOneWorkerGives() throws Exception {
        String one = tenant("one");
        var seededOne = StampMoveSeeds.seed(ctx(), TABLE, one, StampMoveSeeds.Plan.clean(300));
        hnswOnLeaf(one);
        var beforeOne = StampMoveSeeds.rows(ctx(), TABLE, one);
        register(25);
        assertThat(productionWorker(0, 1).runCycle()).isEqualTo(1);
        assertThat(completedAt(LABEL_CHUNKS)).as("failure: %s", failure()).isNotNull();
        assertStamped(one, seededOne, beforeOne);
        long[] withOne = runTotals(one);
        assertThat(overlappingChunkPairs(one)).isZero();

        ctx().deleteFrom(table("nexus", "data_moves")).execute();   // the move again, over a second tenant's identical rows
        String three = tenant("three-b");
        var seededThree = StampMoveSeeds.seed(ctx(), TABLE, three, StampMoveSeeds.Plan.clean(300));
        hnswOnLeaf(three);
        var beforeThree = StampMoveSeeds.rows(ctx(), TABLE, three);
        register(25);
        assertThat(productionWorker(0, 3).runCycle()).isEqualTo(1);
        assertThat(completedAt(LABEL_CHUNKS)).as("failure: %s", failure()).isNotNull();
        assertStamped(three, seededThree, beforeThree);

        assertThat(runTotals(three)).as("rows affected and chunks done, as one worker").containsExactly(withOne);
        assertThat(overlappingChunkPairs(three)).isPositive();
    }

    @Test
    void aThreeWorkerRunKilledPartWay_resumesAtTheNextChunk_andDoesNotWriteWhatItAlreadyStamped() throws Exception {
        String tenant = tenant("kill");
        var seeded = StampMoveSeeds.seed(ctx(), TABLE, tenant, StampMoveSeeds.Plan.clean(ROWS_KILLED));
        hnswOnLeaf(tenant);
        var before = StampMoveSeeds.rows(ctx(), TABLE, tenant);
        register(1);   // one row a chunk, each an insert into the HNSW graph, three at a time: the run is in flight for seconds
        int baselineFree = MovePreflight.freeWorkerSlots(ctx());
        var first = worker(resetInstaller(), 0, 3, FailureHandler.BLOCK_ALWAYS, MoveFinisher.RUNS_ONLY);   // the engine that dies
        var cycle = async(first::runCycle);
        long deadline = System.nanoTime() + Duration.ofMinutes(2).toNanos();
        while (StampMoveSeeds.rows(ctx(), TABLE, tenant).values().stream().filter(r -> r.ids().values().stream().allMatch(java.util.Objects::nonNull))
                .count() < 6) {
            assertThat(System.nanoTime()).as("the run stamped six rows in two minutes").isLessThan(deadline);
            Thread.sleep(20);
        }
        int pid = -1;
        for (int i = 0; i < 100 && pid < 0; i++) {
            pid = callPid();
            Thread.sleep(20);
        }
        ctx().select(DSL.function("pg_terminate_backend", SQLDataType.BOOLEAN, DSL.val(pid))).fetch();   // the engine dies: its coordinator goes with it
        cycle.get(2, TimeUnit.MINUTES);
        first.close();
        waitForSlots(baselineFree);
        var midway = StampMoveSeeds.rows(ctx(), TABLE, tenant);
        var stamped = new TreeSet<String>();
        for (String key : seeded.old()) {
            if (midway.get(key).ids().values().stream().allMatch(java.util.Objects::nonNull)) stamped.add(key);
        }
        assertThat(stamped).as("some chunks committed before the kill, and not all").isNotEmpty().hasSizeLessThan(ROWS_KILLED);
        assertThat(completedAt(LABEL_CHUNKS)).as("the killed run did not finish the move").isNull();

        assertThat(productionWorker(0, 3).runCycle()).as("the next boot works the same move").isEqualTo(1);

        assertThat(completedAt(LABEL_CHUNKS)).as("and completes it (failure: %s)", failure()).isNotNull();
        assertStamped(tenant, seeded, before);
        var end = StampMoveSeeds.rows(ctx(), TABLE, tenant);
        for (String key : stamped) {
            assertThat(end.get(key).xmin()).as("%s was stamped before the kill and is not written by the resumed run", key)
                .isEqualTo(midway.get(key).xmin());
        }
        assertThat(runTotals(tenant)[0]).as("every old row was written by exactly one chunk, before the kill or after it").isEqualTo(ROWS_KILLED);
    }
}
