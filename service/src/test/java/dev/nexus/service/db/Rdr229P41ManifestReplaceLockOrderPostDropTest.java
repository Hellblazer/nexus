// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PostDropWriterEnv;
import dev.nexus.service.datamove.Gate3;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import org.jooq.exception.DataAccessException;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, review 7f85e7be7f S5): the chunk pre-lock of {@link ManifestReplace#replace} takes its chunk rows in the order the
 * manifest triggers take theirs. On POST2 (the drop move's real on_complete has redefined {@code stamp_chunks_on_manifest_delete} and {@code _update} to lock
 * {@code ORDER BY tenant_id, collection_id, chash}) the pre-lock orders by id; before the drop it orders by the registry's label of the id then the id, which
 * is the vectors-077 triggers' (tenant_id, collection name, chash).
 *
 * <p>The collections are made so the two orders disagree: A is registered first (the lower id) and B second, and B's label sorts before A's. Two documents list
 * the same two chunks, one in each collection. A pre-lock in label order (B, A) against a trigger in id order (A, B) deadlocks as soon as the two interleave,
 * so each case runs many pairs behind a barrier (a deadlock costs the server's one second {@code deadlock_timeout}), and neither side may see 40P01:
 * <ul>
 *   <li>two concurrent replaces (both pre-lock the same set, so they agree whatever the order is: the case the review asked for);</li>
 *   <li>a replace against a plain DELETE of the other document's manifest rows (its trigger takes the chunk rows itself, in id order: the case where the
 *       two orders meet), interleaved on purpose, with the server's deadlock counter read as well as the callers' outcomes.</li>
 * </ul>
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41ManifestReplaceLockOrderPostDropTest {

    private static final String TENANT = "p41-lockorder";
    private static final Gate3 LATCHED = () -> true;
    private static final int PAIRS = 25;
    private static final String SQLSTATE_DEADLOCK = "40P01";

    private PostDropWriterEnv world;
    private long collectionA;
    private long collectionB;
    private byte[] chashA;
    private byte[] chashB;
    private String labelA;
    private int seq;

    @BeforeAll
    void boot() throws Exception {
        world = PostDropWriterEnv.startPost2();
        // A first (lower id), its label sorting AFTER B's: label order is (B, A), id order is (A, B)
        labelA = "knowledge__zzlockorder__bge-base-en-v15-768__v1";
        String labelB = "knowledge__aalockorder__bge-base-en-v15-768__v1";
        collectionA = world.collection(TENANT, labelA);
        collectionB = world.collection(TENANT, labelB);
        assertThat(collectionA).as("A has the lower id").isLessThan(collectionB);
        assertThat(labelB).as("B's label sorts first").isLessThan(labelA);
        String hexA = Chash.ofText("lockorder-a").toHex();
        String hexB = Chash.ofText("lockorder-b").toHex();
        world.chunk(TENANT, collectionA, hexA);
        world.chunk(TENANT, collectionB, hexB);
        chashA = Chash.fromHex(hexA).toBytes();
        chashB = Chash.fromHex(hexB).toBytes();
    }

    @AfterAll
    void stop() {
        if (world != null) {
            world.close();
        }
    }

    /** A document whose manifest lists chunk A at position 0 and chunk B at position 1. */
    private String manifested() {
        String doc = "lockorder-doc-" + (seq++);
        world.document(TENANT, doc);
        String model = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(collectionA)).fetchOne(CATALOG_COLLECTIONS.EMBEDDING_MODEL));
        long[] ids = {collectionA, collectionB};
        byte[][] chashes = {chashA, chashB};
        for (int i = 0; i < 2; i++) {
            final int position = i;
            world.su(ctx -> ctx.insertInto(CATALOG_DOCUMENT_CHUNKS)
                .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, TENANT).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
                .set(CATALOG_DOCUMENT_CHUNKS.POSITION, position).set(CATALOG_DOCUMENT_CHUNKS.CHASH, chashes[position])
                .set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, position).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, ids[position])
                .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, model).execute());
        }
        return doc;
    }

    private interface Work {
        void run() throws Exception;
    }

    /** Runs the two jobs together behind a barrier; returns the deadlocks (40P01) either one hit. */
    private static List<String> together(Work first, Work second) throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(2);
        try {
            CyclicBarrier barrier = new CyclicBarrier(2);
            List<Future<String>> futures = new ArrayList<>();
            for (Work w : List.of(first, second)) {
                futures.add(pool.submit(() -> {
                    barrier.await();
                    try {
                        w.run();
                        return null;
                    } catch (DataAccessException e) {
                        return e.sqlState() == null ? e.toString() : e.sqlState();
                    }
                }));
            }
            List<String> failures = new ArrayList<>();
            for (Future<String> f : futures) {
                String r = f.get();
                if (r != null) failures.add(r);
            }
            return failures;
        } finally {
            pool.shutdownNow();
        }
    }

    private void replaceWithNothing(String doc) {
        world.scope.withTenant(TENANT, ctx -> ManifestReplace.replace(ctx, TENANT, doc, labelA, List.of(), LATCHED));
    }

    @Test
    void twoConcurrentReplacesOverTheSameTwoChunksNeverDeadlock() throws Exception {
        List<String> failures = new ArrayList<>();
        for (int i = 0; i < PAIRS; i++) {
            String d1 = manifested();
            String d2 = manifested();
            failures.addAll(together(() -> replaceWithNothing(d1), () -> replaceWithNothing(d2)));
        }
        assertThat(failures).as("no replace of " + PAIRS + " concurrent pairs failed, 40P01 least of all").isEmpty();
    }

    /** The server's own count of deadlocks it has resolved in this database: a retry that hides a 40P01 from the caller does not hide it from here. */
    private long deadlocks() {
        var stat = org.jooq.impl.DSL.table(org.jooq.impl.DSL.name("pg_catalog", "pg_stat_database"));
        var datname = org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("datname"), String.class);
        var count = org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("deadlocks"), Long.class);
        return world.su(ctx -> ctx.select(count).from(stat).where(datname.eq(org.jooq.impl.DSL.function("current_database", String.class)))
            .fetchOne(count));
    }

    /** True once some backend is parked on a heavyweight lock: here the replace's pre-lock, waiting for the chunk the other side holds. */
    private boolean someBackendWaitsOnALock() {
        var activity = org.jooq.impl.DSL.table(org.jooq.impl.DSL.name("pg_catalog", "pg_stat_activity"));
        var waitType = org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("wait_event_type"), String.class);
        return world.su(ctx -> ctx.fetchExists(activity, waitType.eq("Lock")));
    }

    /**
     * The one interleaving that deadlocks a label-ordered pre-lock, made on purpose rather than by timing. Side T holds chunk A (the first row of the id
     * order, which is where a manifest trigger starts) and has not yet deleted; side R, the replace, pre-locks both chunks and parks on A. Only then does T
     * delete its document's manifest rows, whose trigger needs chunk B. If R's pre-lock ran in label order (B, A) it holds B and waits on A while T waits on
     * B: PostgreSQL resolves the cycle and one side gets 40P01. In id order (A, B) R holds nothing while it waits on A, T finishes, and R goes on.
     * The server's deadlock counter is read as well, so a retry that turns the 40P01 into a success does not hide it.
     */
    @Test
    void aReplaceAgainstATriggerOnlyDeleteOfTheSameChunksNeverDeadlocks() throws Exception {
        List<String> failures = new ArrayList<>();
        long before = deadlocks();
        for (int i = 0; i < 3; i++) {
            String d1 = manifested();
            String d2 = manifested();
            java.util.concurrent.CountDownLatch holdsA = new java.util.concurrent.CountDownLatch(1);
            java.util.concurrent.CountDownLatch go = new java.util.concurrent.CountDownLatch(1);
            ExecutorService pool = Executors.newFixedThreadPool(2);
            try {
                Future<String> trigger = pool.submit(() -> attempt(() -> world.scope.withTenant(TENANT, ctx -> {
                    ctx.selectOne().from(dev.nexus.service.jooq.nexus.Tables.CHUNKS)
                        .where(org.jooq.impl.DSL.row(dev.nexus.service.jooq.nexus.Tables.CHUNKS.TENANT_ID, dev.nexus.service.jooq.nexus.Tables.CHUNKS.COLLECTION_ID,
                            dev.nexus.service.jooq.nexus.Tables.CHUNKS.CHASH).eq(TENANT, collectionA, chashA))
                        .forNoKeyUpdate().fetch();
                    holdsA.countDown();
                    try {
                        assertThat(go.await(30, java.util.concurrent.TimeUnit.SECONDS)).as("the replace parked").isTrue();
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                        throw new IllegalStateException(e);
                    }
                    return ctx.deleteFrom(CATALOG_DOCUMENT_CHUNKS).where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT))
                        .and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(d2)).execute();
                })));
                assertThat(holdsA.await(30, java.util.concurrent.TimeUnit.SECONDS)).as("side T holds chunk A").isTrue();
                Future<String> replace = pool.submit(() -> attempt(() -> replaceWithNothing(d1)));
                long deadline = System.nanoTime() + java.util.concurrent.TimeUnit.SECONDS.toNanos(20);
                while (!someBackendWaitsOnALock() && System.nanoTime() < deadline) {
                    Thread.sleep(20);
                }
                assertThat(someBackendWaitsOnALock()).as("non-vacuity: the replace is parked on the chunk the trigger side holds").isTrue();
                go.countDown();
                for (Future<String> f : List.of(trigger, replace)) {
                    String r = f.get();
                    if (r != null) failures.add(r);
                }
            } finally {
                go.countDown();
                pool.shutdownNow();
            }
        }
        Thread.sleep(1500);   // the server folds its deadlock count into the statistics a moment after the transaction ends
        assertThat(failures).as("neither side failed: " + SQLSTATE_DEADLOCK + " is a lock-order mismatch").isEmpty();
        assertThat(deadlocks() - before).as("the server resolved no deadlock in this test").isZero();
    }

    private static String attempt(Work w) {
        try {
            w.run();
            return null;
        } catch (DataAccessException e) {
            return e.sqlState() == null ? e.toString() : e.sqlState();
        } catch (Exception e) {
            return e.toString();
        }
    }
}
