// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PostDropWriterEnv;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.P41RealDrop;
import java.sql.Connection;
import java.util.List;
import java.util.concurrent.atomic.AtomicReference;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 3: critic S2, review M1): the TRANSITION of {@link ManifestReplace}'s chunk pre-lock. The steady states are
 * {@code Rdr229P41ManifestReplaceLockOrderPostDropTest}'s. Here the replace reads the drop state ("name column present: lock in label order") and the drop's real
 * {@code on_complete} is already waiting to run: the failure to rule out is the replace pre-locking in label order while the drop's manifest triggers lock in id
 * order, or the two parking on each other (a cycle: the drop holds one table and waits for the other, the replace the reverse).
 *
 * <p>The replace parks (through {@link ManifestReplace#afterManifestLockForTests}) once its select of the document's manifest rows has locked
 * {@code catalog_document_chunks}, before it reads the state or touches {@code chunks}; the drop is started there on a superuser connection and the test waits
 * until it is parked on an ACCESS EXCLUSIVE request for {@code catalog_document_chunks}, the first table it alters. The replace then goes on in the label order it
 * read, commits, and the drop must complete behind it with no deadlock (the server's counter) and no failure on either side. A ROW SHARE lock on {@code chunks}
 * taken first would be the wrong repair: it would hold chunks while the drop holds catalog_document_chunks, which is the cycle.
 *
 * <p>Red-first: with the state read moved to the top of {@link ManifestReplace#replace}, ahead of every lock, the first test stays green (the replace reads "present" and the
 * drop is behind it either way) and the second one fails: the replace read the state before the drop and chose the label order after it. No statement fails for that order (a
 * pre-lock in label order succeeds on a registry that still has its labels); only a concurrent writer in id order would deadlock with it. So the test reads the decision itself,
 * through {@code ManifestReplace.idOrderChosenForTests}. The critic's literal mutation, the read moved ahead of the manifest select but after the registry reads, cannot be told
 * from the shipped order: the replace holds the registry's lock from its first registry read, so the drop cannot complete in between (test 1 shows the drop parked behind it).
 */
class Rdr229P41ManifestReplaceDropTransitionTest {

    private static final String TENANT = "p41-transition";
    private static final Gate3 LATCHED = () -> true;

    @Test
    void aReplaceThatReadTheColumnPresentWhileTheDropWaitsBehindItNeitherDeadlocksNorBreaksTheDrop() throws Exception {
        try (PostDropWriterEnv world = PostDropWriterEnv.startPreDrop()) {
            String labelA = "knowledge__zztransition__bge-base-en-v15-768__v1";
            String labelB = "knowledge__aatransition__bge-base-en-v15-768__v1";
            long collectionA = world.collection(TENANT, labelA);
            long collectionB = world.collection(TENANT, labelB);
            assertThat(collectionB).as("B's id is the higher, its label the lower: the two orders disagree").isGreaterThan(collectionA);
            String hexA = Chash.ofText("transition-a").toHex();
            String hexB = Chash.ofText("transition-b").toHex();
            world.chunk(TENANT, collectionA, hexA);
            world.chunk(TENANT, collectionB, hexB);
            String doc = "transition-doc";
            world.document(TENANT, doc);
            String model = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(collectionA)).fetchOne(CATALOG_COLLECTIONS.EMBEDDING_MODEL));
            long[] ids = {collectionA, collectionB};
            byte[][] chashes = {Chash.fromHex(hexA).toBytes(), Chash.fromHex(hexB).toBytes()};
            for (int i = 0; i < 2; i++) {
                final int position = i;
                world.su(ctx -> ctx.insertInto(CATALOG_DOCUMENT_CHUNKS)
                    .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, TENANT).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
                    .set(CATALOG_DOCUMENT_CHUNKS.POSITION, position).set(CATALOG_DOCUMENT_CHUNKS.CHASH, chashes[position])
                    .set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, position).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, ids[position])
                    .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, model).execute());
            }
            boolean preDrop = world.su(ctx -> PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection"));
            assertThat(preDrop).as("non-vacuity: pre-drop").isTrue();
            long deadlocksBefore = deadlocks(world);

            AtomicReference<Throwable> dropFailure = new AtomicReference<>();
            AtomicReference<Boolean> dropWasParked = new AtomicReference<>(false);
            Thread drop = new Thread(() -> {
                try (Connection su = world.superuserConnection()) {
                    P41RealDrop.apply(su);
                } catch (Throwable t) {
                    dropFailure.set(t);
                }
            }, "p41-transition-drop");
            ManifestReplace.afterManifestLockForTests = () -> {
                drop.start();
                long deadline = System.nanoTime() + java.util.concurrent.TimeUnit.SECONDS.toNanos(60);
                while (System.nanoTime() < deadline && !dropWasParked.get()) {
                    if (dropParkedOnCatalogDocumentChunks(world)) {
                        dropWasParked.set(true);
                    } else {
                        try {
                            Thread.sleep(25);
                        } catch (InterruptedException e) {
                            Thread.currentThread().interrupt();
                            throw new IllegalStateException(e);
                        }
                    }
                }
            };
            try {
                // the document's manifest is replaced by nothing: both rows are deleted, so the chunk pre-lock runs
                world.scope.withTenant(TENANT, ctx -> ManifestReplace.replace(ctx, TENANT, doc, labelA, List.of(), LATCHED));
            } finally {
                ManifestReplace.afterManifestLockForTests = null;
            }
            drop.join(java.util.concurrent.TimeUnit.SECONDS.toMillis(90));

            assertThat(dropWasParked.get()).as("non-vacuity: the drop was parked on catalog_document_chunks behind the replace's lock when the replace went on").isTrue();
            assertThat(dropFailure.get()).as("the drop completed behind the replace, no failure (40P01 included)").isNull();
            assertThat(drop.isAlive()).isFalse();
            boolean stillThere = world.su(ctx -> PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection"));
            assertThat(stillThere).as("the drop ran: the name column is gone").isFalse();
            int left = world.su(ctx -> ctx.fetchCount(CATALOG_DOCUMENT_CHUNKS, CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT), CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(doc)));
            assertThat(left).as("the replace committed: the manifest rows are gone").isZero();
            Thread.sleep(1500);   // the server folds its deadlock count into the statistics a moment after the transaction ends
            assertThat(deadlocks(world) - deadlocksBefore).as("the server resolved no deadlock").isZero();
        }
    }

    /**
     * The other direction of the same transition, and the order the critic named: the replace parks ON ENTRY (through {@link ManifestReplace#atEntryForTests}, having read
     * and locked nothing), and the whole drop runs to completion there, so the column is gone when the replace goes on. The state must be read after the locks that
     * exclude the drop, not before them: a replace that read "present" first would pre-lock in label order on a column that no longer exists. Reading it at the top of
     * the method fails this test and not the one above. (Parking later, after the registry reads and before the manifest select, cannot show the difference: from its
     * first registry read the replace holds {@code catalog_collections}, which the drop's on_complete needs ACCESS EXCLUSIVE on, so the drop cannot complete there; a test
     * that waits for it there deadlocks with the drop, and the server's report names {@code catalog_document_chunks} and {@code catalog_collections}.)
     */
    @Test
    void aReplaceThatWasParkedOnEntryReadsTheStateTheDropLeftAndCommits() throws Exception {
        try (PostDropWriterEnv world = PostDropWriterEnv.startPreDrop()) {
            String labelA = "knowledge__zztransition__bge-base-en-v15-768__v1";
            String labelB = "knowledge__aatransition__bge-base-en-v15-768__v1";
            long collectionA = world.collection(TENANT, labelA);
            long collectionB = world.collection(TENANT, labelB);
            String hexA = Chash.ofText("transition-a").toHex();
            String hexB = Chash.ofText("transition-b").toHex();
            world.chunk(TENANT, collectionA, hexA);
            world.chunk(TENANT, collectionB, hexB);
            String doc = "transition-doc";
            world.document(TENANT, doc);
            String model = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(collectionA)).fetchOne(CATALOG_COLLECTIONS.EMBEDDING_MODEL));
            long[] ids = {collectionA, collectionB};
            byte[][] chashes = {Chash.fromHex(hexA).toBytes(), Chash.fromHex(hexB).toBytes()};
            for (int i = 0; i < 2; i++) {
                final int position = i;
                world.su(ctx -> ctx.insertInto(CATALOG_DOCUMENT_CHUNKS)
                    .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, TENANT).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
                    .set(CATALOG_DOCUMENT_CHUNKS.POSITION, position).set(CATALOG_DOCUMENT_CHUNKS.CHASH, chashes[position])
                    .set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, position).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, ids[position])
                    .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, model).execute());
            }
            boolean preDrop = world.su(ctx -> PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection"));
            assertThat(preDrop).as("non-vacuity: pre-drop").isTrue();
            long deadlocksBefore = deadlocks(world);

            AtomicReference<Throwable> dropFailure = new AtomicReference<>();
            Thread drop = new Thread(() -> {
                try (Connection su = world.superuserConnection()) {
                    P41RealDrop.apply(su);
                } catch (Throwable t) {
                    dropFailure.set(t);
                }
            }, "p41-transition-drop-first");
            AtomicReference<Boolean> columnGoneAtTheSeam = new AtomicReference<>(false);
            AtomicReference<Boolean> idOrderChosen = new AtomicReference<>();
            ManifestReplace.idOrderChosenForTests = idOrderChosen::set;
            ManifestReplace.atEntryForTests = () -> {
                drop.start();
                try {
                    drop.join(java.util.concurrent.TimeUnit.SECONDS.toMillis(90));
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    throw new IllegalStateException(e);
                }
                columnGoneAtTheSeam.set(!world.su(ctx -> PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")));
            };
            try {
                world.scope.withTenant(TENANT, ctx -> ManifestReplace.replace(ctx, TENANT, doc, labelA, List.of(), LATCHED));
            } catch (org.jooq.exception.DataAccessException e) {
                throw new AssertionError(e.getMessage() + "\nrelations: " + relationNames(world, e.getMessage()), e);
            } finally {
                ManifestReplace.atEntryForTests = null;
                ManifestReplace.idOrderChosenForTests = null;
            }

            assertThat(dropFailure.get()).as("the drop completed while the replace waited at the seam").isNull();
            assertThat(idOrderChosen.get()).as("the replace chose its chunk-lock order after the drop finished: by id (no statement fails for the wrong order; a concurrent writer would deadlock)").isTrue();
            assertThat(columnGoneAtTheSeam.get()).as("non-vacuity: the column was gone before the replace read or locked anything").isTrue();
            int left = world.su(ctx -> ctx.fetchCount(CATALOG_DOCUMENT_CHUNKS, CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT), CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(doc)));
            assertThat(left).as("the replace read the state the drop left (id order) and committed: the manifest rows are gone").isZero();
            Thread.sleep(1500);
            assertThat(deadlocks(world) - deadlocksBefore).as("the server resolved no deadlock").isZero();
        }
    }

    /** The names of the relations a server message names by oid ({@code relation 17809}), for a failure that has to say which tables a lock cycle ran through. */
    private static String relationNames(PostDropWriterEnv world, String message) {
        var out = new java.util.ArrayList<String>();
        var m = java.util.regex.Pattern.compile("relation (\\d+)").matcher(message == null ? "" : message);
        while (m.find()) {
            long oid = Long.parseLong(m.group(1));
            String name = world.su(ctx -> ctx.select(DSL.field(DSL.name("relname"), String.class)).from(DSL.table(DSL.name("pg_catalog", "pg_class")))
                .where(DSL.field(DSL.name("oid"), Long.class).eq(oid)).fetchOne(0, String.class));
            out.add(oid + "=" + name);
        }
        return String.join(", ", out);
    }

    private static long deadlocks(PostDropWriterEnv world) {
        var stat = DSL.table(DSL.name("pg_catalog", "pg_stat_database"));
        var datname = DSL.field(DSL.name("datname"), String.class);
        var count = DSL.field(DSL.name("deadlocks"), Long.class);
        return world.su(ctx -> ctx.select(count).from(stat).where(datname.eq(DSL.function("current_database", String.class))).fetchOne(count));
    }

    /** True while some backend waits for an ACCESS EXCLUSIVE lock on {@code nexus.catalog_document_chunks}: the drop's first ALTER, behind the replace's ROW SHARE. */
    private static boolean dropParkedOnCatalogDocumentChunks(PostDropWriterEnv world) {
        var locks = DSL.table(DSL.name("pg_catalog", "pg_locks")).as("l");
        var cls = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var relOid = DSL.field(DSL.name("c", "oid"), Long.class);
        var lockRel = DSL.field(DSL.name("l", "relation"), Long.class);
        var granted = DSL.field(DSL.name("l", "granted"), Boolean.class);
        var mode = DSL.field(DSL.name("l", "mode"), String.class);
        var relname = DSL.field(DSL.name("c", "relname"), String.class);
        return world.su(ctx -> ctx.fetchExists(DSL.selectOne().from(locks).join(cls).on(relOid.eq(lockRel))
            .where(granted.isFalse()).and(mode.eq("AccessExclusiveLock")).and(relname.eq("catalog_document_chunks"))));
    }
}
