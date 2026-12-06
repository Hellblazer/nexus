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
 *       two orders meet).</li>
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

    @Test
    void aReplaceAgainstATriggerOnlyDeleteOfTheSameChunksNeverDeadlocks() throws Exception {
        List<String> failures = new ArrayList<>();
        for (int i = 0; i < PAIRS; i++) {
            String d1 = manifested();
            String d2 = manifested();
            failures.addAll(together(() -> replaceWithNothing(d1), () -> world.scope.withTenant(TENANT, ctx ->
                ctx.deleteFrom(CATALOG_DOCUMENT_CHUNKS).where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT))
                    .and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(d2)).execute())));
        }
        assertThat(failures).as("neither side of " + PAIRS + " pairs failed: " + SQLSTATE_DEADLOCK + " is a lock-order mismatch").isEmpty();
    }
}
