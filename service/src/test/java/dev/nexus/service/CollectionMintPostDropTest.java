// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.MintedLabel;
import dev.nexus.service.db.RenameGuard;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.slf4j.LoggerFactory;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

/**
 * RDR-229 P4.1 A4 (nexus-p2m1x.35), fix round 1: the mint on the real POST5 ({@link PostDropWriterEnv#startLatched}: {@code superseded_by} gone, the name key
 * replaced by the id key, the live-label and live-tuple indexes over {@code superseded_by_id IS NULL}). Before step 5 the name key shadows the live-label index
 * (the oldest unique index is the one Postgres reports), so {@link CollectionMintLabelRaceTest} cannot reach the live-label disjunct of the mint's lost-race
 * match; here the key is on the id, so a lost label can only be reported by {@code idx_catalog_collections_live_label}, and removing that disjunct makes the
 * blocked rounds a raw 23505.
 * <ul>
 *   <li>a mint writes a live row with no text column and answers it, and its {@code ON CONFLICT} infers the id-only tuple index: no
 *       {@code collection_tuple_index_not_inferable} fallback is logged (a wrong arbiter falls back to the tuple lock silently otherwise);</li>
 *   <li>two truly concurrent mints of one tuple leave one row and answer the same collection;</li>
 *   <li>a label held by an uncommitted live row, with or without a tombstone sharing the label, is the named conflict, naming the live holder.</li>
 * </ul>
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CollectionMintPostDropTest {

    private static final String TENANT = "a4-mint-post5";
    private static final String MODEL = "minilm-l6-v2-384";
    private static final String FALLBACK_EVENT = "collection_tuple_index_not_inferable";

    private PostDropWriterEnv world;
    private CatalogRepository repo;
    private ListAppender<ILoggingEvent> logs;
    private ch.qos.logback.classic.Logger mintLog;

    @BeforeAll
    void boot() throws Exception {
        world = PostDropWriterEnv.startLatched();
        repo = new CatalogRepository(world.scope, () -> true, RenameGuard.open());
        mintLog = (ch.qos.logback.classic.Logger) LoggerFactory.getLogger("dev.nexus.service.db.CollectionMint");
        mintLog.setLevel(Level.WARN);
        logs = new ListAppender<>();
        logs.start();
        mintLog.addAppender(logs);
        // the ON CONFLICT inference is only exercised against an index that is there: assert it, so a clean log is not an absent index
        boolean tupleIndex = world.su(CollectionMintSupport::indexPresent);
        assertThat(tupleIndex).as("catalog_collections_live_tuple_uq is in the POST5 store under test").isTrue();
    }

    @AfterAll
    void stop() {
        if (mintLog != null) mintLog.detachAppender(logs);
        if (world != null) world.close();
    }

    private static Map<String, Object> attrs(String owner) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("content_type", "knowledge");
        m.put("owner_id", owner);
        m.put("embedding_model", MODEL);
        m.put("model_version", "v1");
        return m;
    }

    private long rowsOfOwner(String owner) {
        return world.su(ctx -> (long) ctx.fetchCount(CATALOG_COLLECTIONS,
            CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.OWNER_ID.eq(owner))));
    }

    private List<String> fallbackEvents() {
        return logs.list.stream().map(ILoggingEvent::getFormattedMessage).filter(m -> m.contains(FALLBACK_EVENT)).toList();
    }

    @Test
    void aMintWritesALiveRowWithNoTextColumn_andItsOnConflictInfersTheIdOnlyTupleIndex() {
        int before = fallbackEvents().size();
        Map<String, Object> row = repo.mintCollection(TENANT, attrs("m5-one"), true);

        assertThat((String) row.get("name")).startsWith("c");
        assertThat(rowsOfOwner("m5-one")).isEqualTo(1);
        Long successor = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.OWNER_ID.eq("m5-one"))
            .fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
        assertThat(successor).as("live").isNull();
        // the insert took the ON CONFLICT arm (the tuple index is there); an arbiter the index cannot be inferred from (42P10) falls back and logs
        assertThat(fallbackEvents().size() - before).as("no fallback to the tuple lock: %s", fallbackEvents()).isZero();
        // a second mint of the tuple finds the row
        assertThat(repo.mintCollection(TENANT, attrs("m5-one"), true).get("collection_id")).isEqualTo(row.get("collection_id"));
        assertThat(rowsOfOwner("m5-one")).isEqualTo(1);
    }

    @Test
    void twoTrulyConcurrentMintsOfOneTupleLeaveOneRowAndOneAnswer() throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(2);
        try {
            for (int i = 0; i < 25; i++) {
                String owner = "m5-conc-" + i;
                var gate = new CyclicBarrier(2);
                List<Future<Map<String, Object>>> both = new ArrayList<>();
                for (int t = 0; t < 2; t++) {
                    both.add(pool.submit(() -> {
                        gate.await(30, TimeUnit.SECONDS);
                        return repo.mintCollection(TENANT, attrs(owner), true);
                    }));
                }
                Object first = both.get(0).get(60, TimeUnit.SECONDS).get("collection_id");
                Object second = both.get(1).get(60, TimeUnit.SECONDS).get("collection_id");
                assertThat(second).as("round %d answers one collection", i).isEqualTo(first);
                assertThat(rowsOfOwner(owner)).as("round %d leaves one row", i).isEqualTo(1);
            }
        } finally {
            pool.shutdownNow();
        }
        assertThat(fallbackEvents()).as("the ON CONFLICT arm never fell back").isEmpty();
    }

    /** What a blocked mint came to, as a name. */
    private String outcome(Future<?> mint, List<String> messages) throws Exception {
        try {
            mint.get(60, TimeUnit.SECONDS);
            return "minted";
        } catch (ExecutionException e) {
            if (e.getCause() instanceof MintedLabel.LabelsTakenException named) {
                messages.add(named.getMessage());
                return "named-conflict";
            }
            return "OTHER-" + e.getCause();
        }
    }

    /**
     * A superuser connection holds, uncommitted, a live row of the label the mint will draw (and, when {@code withTombstone}, a retired row that shares the
     * label, which POST5 allows); the mint's insert waits on it, the holder commits, and the mint's loss is the live-label index's own 23505.
     */
    private Map<String, Integer> blockedRounds(int rounds, boolean withTombstone, List<String> messages) throws Exception {
        Map<String, Integer> counts = new TreeMap<>();
        ExecutorService pool = Executors.newSingleThreadExecutor();
        try {
            for (int i = 0; i < rounds; i++) {
                String holderOwner = "m5-holder-" + withTombstone + "-" + i;
                String mintOwner = "m5-lost-" + withTombstone + "-" + i;
                long next = world.su(CollectionMintSupport::nextSequenceValue);
                String label = "c" + next;
                try (Connection holder = world.superuserConnection()) {
                    holder.setAutoCommit(false);
                    DSLContext h = DSL.using(holder, SQLDialect.POSTGRES);
                    // the retired row first, so heap order cannot put the live one first and hide a missing live-first ordering
                    if (withTombstone) {
                        long own = -next - 1_000_000L;
                        h.insertInto(CATALOG_COLLECTIONS)
                            .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.NAME, label)
                            .set(CATALOG_COLLECTIONS.COLLECTION_ID, own)
                            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, holderOwner + "-old")
                            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
                            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live")
                            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, own)   // retired, no successor
                            .execute();
                    }
                    CollectionMintSupport.insertLiveRow(h, TENANT, label, holderOwner, MODEL, -next);
                    Future<?> mint = pool.submit(() -> repo.mintCollection(TENANT, attrs(mintOwner), true));
                    boolean contended = false;
                    long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(60);
                    while (!mint.isDone() && System.nanoTime() < deadline) {
                        if (world.su(CollectionMintSupport::someSessionWaitsOnALock)) {
                            contended = true;
                            break;
                        }
                        Thread.sleep(10);
                    }
                    holder.commit();
                    counts.merge(contended ? "contended" : "uncontended", 1, Integer::sum);
                    counts.merge(outcome(mint, messages), 1, Integer::sum);
                }
            }
        } finally {
            pool.shutdownNow();
        }
        System.err.println("MINT-POST5 blocked withTombstone=" + withTombstone + " " + counts);
        return counts;
    }

    @Test
    void aLiveRowTakingTheDrawnLabelUncommittedIsANamedConflict_afterStep5() throws Exception {
        List<String> messages = new ArrayList<>();
        int rounds = 30;
        Map<String, Integer> counts = blockedRounds(rounds, false, messages);
        assertThat(counts).as("every round the mint actually waited on the holder (a floor on contended rounds)")
            .containsEntry("contended", rounds).containsEntry("named-conflict", rounds).hasSize(2);
        assertThat(messages).allSatisfy(m -> assertThat(m).contains("m5-holder-false-").contains("was taken by another registration"));
    }

    @Test
    void aLabelSharedByALiveRowAndATombstone_isStillTheNamedConflictNamingTheLiveHolder() throws Exception {
        List<String> messages = new ArrayList<>();
        int rounds = 15;
        Map<String, Integer> counts = blockedRounds(rounds, true, messages);
        assertThat(counts).containsEntry("contended", rounds).containsEntry("named-conflict", rounds).hasSize(2);
        // the holder lookup takes the live row of the label (two rows share it), and says which tuple it is
        assertThat(messages).allSatisfy(m -> assertThat(m).contains("m5-holder-true-").doesNotContain("-old"));
    }
}
