// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.db.CollectionIds;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.Gate3LatchRefusal;
import dev.nexus.service.NexusService;
import dev.nexus.service.PgActivityProbe;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.tuples.TemplateRegistry;
import dev.nexus.service.vectors.EmbedResult;
import dev.nexus.service.vectors.Embedder;
import dev.nexus.service.vectors.EmbedderRouter;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.function.Function;
import java.util.concurrent.atomic.AtomicInteger;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.TUPLES;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-235 Test Plan scenarios 17, 18, 19 and 22 (bead nexus-5r2sc.2.6), on a real Postgres: a collection's
 * unconsumed {@code aspects} tasks name it in their body, so every engine verb that renames, moves, re-homes
 * or purges the collection, or asks whether it holds anything, must act on those tasks in its own
 * transaction.
 *
 * <p>Every re-home scenario seeds the three kinds of unconsumed task (one available, one claimed by a
 * worker, one dead-lettered) and asserts all three name the new collection afterwards, the claimed one is
 * still claimed by the same claim, and the dead one is still dead.
 *
 * <p>The rename scenarios (17, and the lock order of the rename) are in {@link AspectTaskRefsOneRowRenameTest}: the rename runs only on a latched
 * store now (RDR-229 P4.0 stage B), and this class's store is not latched.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class AspectTaskRefsRenameTest extends AspectTaskRefsFixture {
    // ── scenario 17: the aspects route's rename, and the re-home ───────────

    /**
     * The aspects rename route used to rewrite the three tasks (nexus-hbnml). The name path is retired: before gate 3 it is refused and the tasks
     * still name the source; from the latch it is a no-op, because the catalog's one-row rename has already rewritten them
     * ({@code AspectTaskRefsOneRowRenameTest}).
     */
    @Test
    void renameThroughTheAspectsRenameRoute_isRefusedBeforeGate3_andLeavesTheTasksNamingTheSource() {
        String tenant = freshTenant("queue-rename");
        String a = coll("a");
        String b = coll("b");
        register(tenant, a);
        register(tenant, b);
        Seeded s = seedThree(tenant, a, "1.2");

        Gate3LatchRefusal.assertRefused(() -> aspects.renameAspectCollection(tenant, a, b));

        assertThreeNamed(tenant, s, a);
    }

    @Test
    void aWholeCollectionRehome_rewritesAllThreeTasks_andReportsThem() {
        String tenant = freshTenant("rehome");
        String a = coll("a");
        String b = coll("b");
        register(tenant, a);
        register(tenant, b);
        Seeded s = seedThree(tenant, a, "1.3");
        assertThat(catalog.rehomeStatus(tenant, a).remainingByTable())
            .as("before the re-home the status counts the tasks").containsEntry("aspects_tasks", 3);

        // The tasks are the only thing naming the source, so the movable total is exactly the three: a status
        // that left them out of it would report done() for a collection whose tasks have not moved.
        var before = catalog.rehomeStatus(tenant, a);
        assertThat(before.remainingRows()).as("the three tasks are all that names the source").isEqualTo(3);
        assertThat(before.remainingMovableRows()).as("every task is movable").isEqualTo(3);
        assertThat(before.done()).as("not done while the tasks name the source").isFalse();
        assertThat(catalog.rehomeStatus(tenant, a, b).remainingMovableRows())
            .as("movable with the target named: no task can collide").isEqualTo(3);

        var result = catalog.rehomeCollection(tenant, a, b);

        assertThat(result.movedByTable()).containsEntry("aspects_tasks", 3);
        assertThat(result.status().remainingByTable()).as("nothing names the source afterwards")
            .doesNotContainKey("aspects_tasks");
        assertThat(result.status().remainingMovableRows()).as("no task is left to move").isZero();
        assertThat(result.status().done()).isTrue();
        assertThat(catalog.rehomeStatus(tenant, a).remainingByTable()).doesNotContainKey("aspects_tasks");
        assertThreeNamed(tenant, s, b);
    }

    @Test
    void aReembedMoveOfOneDocument_rewritesThatDocumentsTaskOnly() {
        String tenant = freshTenant("move");
        String owner = "mv" + seq.incrementAndGet();
        String src = "knowledge__" + owner + "__" + BGE + "__v1";
        String tgt = "knowledge__" + owner + "__" + MINI + "__v1";
        register(tenant, src);
        register(tenant, tgt);
        // documents 1.4.1 (claimed task), 1.4.2 (dead task), 1.4.3 (available task) move; 1.4.4 stays
        for (int d = 1; d <= 4; d++) {
            seedDocument(tenant, src, "1.4." + d);
        }
        Seeded s = seedThree(tenant, src, "1.4");
        outTask(tenant, src, "1.4.4");

        for (int d = 1; d <= 3; d++) {
            move(tenant, src, tgt, "1.4." + d);
        }

        assertThreeNamed(tenant, s, tgt);
        assertThat(state(tenant, "1.4.4").collection()).as("the document that did not move keeps its task on the source")
            .isEqualTo(src);
    }


    // ── scenario 18: a collection that only a queued task names ────────────

    @Test
    void aCollectionWithOnlyAQueuedTask_namesAspectsTasksAsItsBlockingTable_andIsNotSweptAsAGhost() {
        String tenant = freshTenant("blocking");
        String held = coll("held");
        String empty = coll("empty");
        register(tenant, held);
        register(tenant, empty);
        outTask(tenant, held, "1.5.1");

        var blocker = catalog.blockingTable(tenant, held);
        assertThat(blocker).as("a queued task blocks").isPresent();
        assertThat(blocker.get().table()).isEqualTo("aspects_tasks");
        assertThat(blocker.get().auditOnly()).as("a task is content, not an audit breadcrumb").isFalse();
        assertThat(catalog.blockingTable(tenant, empty)).as("control: a collection naming nothing is not blocked").isEmpty();
        assertThat(catalog.collectionIsEmpty(tenant, held)).isFalse();

        var swept = catalog.sweepGhostsAndMarkDormant(tenant);

        assertThat(swept.ghostNames()).as("control: the sweep ran and reclaimed the empty registration").contains(empty);
        assertThat(swept.ghostNames()).as("the registry row a queued task names is not a ghost").doesNotContain(held);
        assertThat(registered(tenant, held)).isTrue();
    }


    // ── scenario 22: purge ─────────────────────────────────────────────────

    @Test
    void purgeDeletesTheCollectionsUnconsumedTasks_andLeavesAnotherCollectionsAlone() {
        String tenant = freshTenant("purge");
        String doomed = coll("doomed");
        String kept = coll("kept");
        register(tenant, doomed);
        register(tenant, kept);
        Seeded s = seedThree(tenant, doomed, "1.7");
        outTask(tenant, kept, "2.7.1");

        catalog.deleteCollection(tenant, doomed);

        Map<String, String> left = collectionsByDoc(tenant);
        assertThat(left).as("the purged collection's available, claimed and dead tasks are gone")
            .doesNotContainKeys(s.claimedDoc(), s.deadDoc(), s.availableDoc());
        assertThat(left).as("another collection's task is untouched").containsEntry("2.7.1", kept).hasSize(1);
    }

    /**
     * nexus-eyynd M4: the purge deletes a CLAIMED task too, so its holder learns at once. The holder's fenced
     * aspect write and its ack both answer 404 {@code ClaimNotFound}, and the write puts nothing under the name.
     */
    @Test
    void aHoldersWriteAndAckAfterAPurge_answerClaimNotFound() {
        String tenant = freshTenant("purge-holder");
        String doomed = coll("doomed");
        register(tenant, doomed);
        Seeded s = seedThree(tenant, doomed, "1.14");
        assertThat(state(tenant, s.claimedDoc()).claimId()).as("positive control: the claim is live before the purge")
            .isEqualTo(s.claimId());

        catalog.deleteCollection(tenant, doomed);

        Map<String, Object> write = new java.util.LinkedHashMap<>();
        write.put("collection", doomed);
        write.put("source_path", "p/" + s.claimedDoc() + ".md");
        write.put("doc_id", s.claimedDoc());
        write.put("confidence", 0.9);
        write.put("extracted_at", "2026-11-03T00:00:00.000000Z");
        write.put("model_version", "v1");
        write.put("extractor_name", "scholarly-paper");
        write.put("claim_id", s.claimId());
        write.put("claimant", WORKER);
        assertThatThrownBy(() -> aspects.upsertAspect(tenant, write)).isInstanceOf(ClaimNotFoundException.class);
        assertThatThrownBy(() -> tuples.ack(tenant, s.claimId(), WORKER)).isInstanceOf(ClaimNotFoundException.class);
        assertThat(aspects.getAspect(tenant, doomed, "p/" + s.claimedDoc() + ".md")).as("nothing was written").isEmpty();
    }

    /**
     * nexus-eyynd M4: a re-enqueue whose body is byte-identical to the stored one still dirties a claimed task.
     * The engine does not compare bodies, so the holder's ack returns the task to available and the document is
     * extracted once more. That one extra extraction is the price of not diffing, and it is the same on the
     * re-enqueue after a rename, whose rewritten body equals the producer's.
     */
    @Test
    void anIdenticalBodyReplaceOnAClaimedTask_dirtiesIt_andTheAckRequeuesIt() {
        String tenant = freshTenant("identical");
        String a = coll("a");
        register(tenant, a);
        Seeded s = seedThree(tenant, a, "1.15");
        String doc = s.claimedDoc();
        String stored = su(ctx -> ctx.select(TUPLES.BODY).from(TUPLES)
            .where(TUPLES.TENANT_ID.eq(tenant)).and(TUPLES.CLAIM_ID.eq(s.claimId())).fetchOne(TUPLES.BODY));
        assertThat(stored).as("positive control: the replace below is byte-identical").isEqualTo(taskBody(a, doc));
        assertThat(claimedRowDirty(tenant, s.claimId())).as("not dirty before").isFalse();

        var res = reenqueue(tenant, a, doc);

        assertThat(res.outcome()).isEqualTo(TupleRepository.OutOutcome.DIRTIED);
        assertThat(claimedRowDirty(tenant, s.claimId())).as("dirtied although nothing changed").isTrue();
        tuples.ack(tenant, s.claimId(), WORKER);
        TaskState after = state(tenant, doc);
        assertThat(after.claimState()).as("the ack of a dirty claim returns the task to available").isNull();
        assertThat(after.claimId()).isNull();
    }

    boolean claimedRowDirty(String tenant, String claimId) {
        return Boolean.TRUE.equals(su(ctx -> ctx.select(TUPLES.DIRTY).from(TUPLES)
            .where(TUPLES.TENANT_ID.eq(tenant)).and(TUPLES.CLAIM_ID.eq(claimId)).fetchOne(TUPLES.DIRTY)));
    }

    // ── re-home: the source stays registered (nexus-eyynd M2) ──────────────

    /**
     * A re-home rewrites a claimed task to the target but leaves the source registered, so its holder's fenced
     * write, which still names the source, is NOT refused: the fence compares the doc_id only. The aspect row
     * lands under the source, a row a later re-home of the source moves. (A rename retires the old name, so
     * the same write answers 409 there.) The RDR accepted this for a one-document move; this pins it for a
     * re-home, as documented in the RDR and on {@link AspectTaskRefs}.
     */
    @Test
    void aHoldersWriteAfterARehome_landsUnderTheStillRegisteredSource() {
        String tenant = freshTenant("rehome-holder");
        String a = coll("a");
        String b = coll("b");
        register(tenant, a);
        register(tenant, b);
        Seeded s = seedThree(tenant, a, "1.16");
        // document_aspects.doc_id is a foreign key to the catalog: a bare catalog row, no chunks, is enough
        catalog.upsertDocument(tenant, Map.of("tumbler", s.claimedDoc(), "title", "title-" + s.claimedDoc(),
            "content_type", "knowledge", "corpus", "knowledge", "physical_collection", a, "chunk_count", 0));
        catalog.rehomeCollection(tenant, a, b);
        assertThat(state(tenant, s.claimedDoc()).collection()).as("the task now names the target").isEqualTo(b);
        assertThat(registered(tenant, a)).as("the source stays registered").isTrue();

        Map<String, Object> write = new java.util.LinkedHashMap<>();
        write.put("collection", a); // what the holder read when it claimed
        write.put("source_path", "p/" + s.claimedDoc() + ".md");
        write.put("doc_id", s.claimedDoc());
        write.put("confidence", 0.9);
        write.put("extracted_at", "2026-11-03T00:00:00.000000Z");
        write.put("model_version", "v1");
        write.put("extractor_name", "scholarly-paper");
        write.put("claim_id", s.claimId());
        write.put("claimant", WORKER);

        assertThat(aspects.upsertAspect(tenant, write)).as("not refused").isPositive();
        assertThat(aspects.getAspect(tenant, a, "p/" + s.claimedDoc() + ".md")).as("the row sits under the source").isPresent();
        assertThat(aspects.getAspect(tenant, b, "p/" + s.claimedDoc() + ".md")).as("and not under the target").isEmpty();
        assertThat(catalog.rehomeStatus(tenant, a).remainingByTable()).as("the source still names a row")
            .containsKey("document_aspects");
    }

    // ── the re-embed residue and the plan's delete counts see the tasks ─────

    /**
     * {@code ReembedSourceReader#residue} counts the unconsumed tasks naming the source (the purge deletes them),
     * and {@code deleteCounts} counts those whose document the job does not move. Document 1.11.1 is in the
     * source with a manifest, so it moves; 1.11.2 and 1.11.3 have no catalog document, so they stay naming the
     * source. A task naming another collection counts nowhere.
     */
    @Test
    void theReembedResidueAndDeleteCounts_includeTheTasksNamingTheSource_andTheNotMovedPredicateExcludesAMovedDoc() {
        String tenant = freshTenant("reembed-counts");
        String owner = "rc" + seq.incrementAndGet();
        String src = "knowledge__" + owner + "__" + BGE + "__v1";
        String other = "knowledge__" + owner + "o__" + BGE + "__v1";
        register(tenant, src);
        register(tenant, other);
        seedDocument(tenant, src, "1.11.1");
        outTask(tenant, src, "1.11.1");
        outTask(tenant, src, "1.11.2");
        outTask(tenant, src, "1.11.3");
        outTask(tenant, other, "1.11.4");
        var reader = new ReembedSourceReader(scope);

        var residue = reader.residue(tenant, src);
        var counts = reader.deleteCounts(tenant, src);

        assertThat(residue.aspectTasks()).as("every unconsumed task naming the source").isEqualTo(3);
        assertThat(residue.satelliteRows()).isEqualTo(3);
        assertThat(residue.describeSatellites()).contains("3 aspects task(s)");
        assertThat(counts.unmatchedSatelliteRows())
            .as("the two tasks whose document the job does not move, not the moved document's").isEqualTo(2);
        assertThat(reader.residue(tenant, other).aspectTasks()).as("another collection's own count").isEqualTo(1);
    }



    /**
     * A delete by id against a claim-fenced aspect write of the same collection, the writer in the order {@code AspectRepository.upsertAspect}
     * really takes (RDR-229 P3.5a row 14, B1; the canonical order, registry row before tuple rows): the collection's registry row
     * {@code FOR KEY SHARE} first, then the claim's task row {@code FOR NO KEY UPDATE}. The delete takes the origin's row {@code FOR UPDATE}
     * and waits for the writer's key share holding nothing, so the writer reaches its task row and both finish. A delete that held the task rows
     * before it asked for the registry row (the aspect task lock this class once pinned, {@code AspectTaskRefs.lockOnly}) would hold what the
     * writer wants while it waits for what the writer holds: 40P01, which the deadlock retry turns into a clean answer, so the retry listener
     * is what shows none happened.
     */
    @Test
    void aDeleteById_againstAClaimFencedAspectWriteInItsRealOrder_registryRowThenTheClaimRow_neitherDeadlocks() throws Exception {
        String tenant = freshTenant("delete-real-order");
        String a = coll("rlo");
        register(tenant, a);
        long id = su(ctx -> CollectionIds.require(ctx, tenant, a));
        outTask(tenant, a, "1.9.1");
        var claimed = tuples.inp(tenant, "aspects", Map.of("queue", "aspects"), WORKER, 600L).orElseThrow();

        List<String> retries = new java.util.concurrent.CopyOnWriteArrayList<>();
        DeadlockRetry.setRetryListenerForTests(retries::add);
        CountDownLatch keyShared = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        ExecutorService pool = Executors.newFixedThreadPool(2);
        try {
            CompletableFuture<Object> writer = CompletableFuture.supplyAsync(() -> DeadlockRetry.run("aspect.upsert fenced", () -> scope.withTenant(tenant, ctx -> {
                ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                    .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).forKeyShare().fetch();
                keyShared.countDown();
                try {
                    assertThat(release.await(30, TimeUnit.SECONDS)).isTrue();
                } catch (InterruptedException e) {
                    throw new IllegalStateException(e);
                }
                ctx.select(TUPLES.ID).from(TUPLES)
                    .where(TUPLES.TENANT_ID.eq(tenant)).and(TUPLES.CLAIM_ID.eq(claimed.claimId())).forNoKeyUpdate().fetch();
                return (Object) "ok";
            })), pool);
            assertThat(keyShared.await(30, TimeUnit.SECONDS)).as("the writer holds the registry row").isTrue();

            CompletableFuture<Map<String, Integer>> delete =
                CompletableFuture.supplyAsync(() -> catalog.deleteCollectionById(tenant, a, id, false), pool);
            assertThat(PgActivityProbe.waitsOnALock(pg, "%for update%"))
                .as("the delete is parked on the registry row FOR UPDATE").isTrue();
            release.countDown();

            writer.get(60, TimeUnit.SECONDS);
            Map<String, Integer> counts = delete.get(60, TimeUnit.SECONDS);
            assertThat(counts).as("the delete answered").isNotNull();
            int tasks = su(ctx -> ctx.fetchCount(TUPLES, TUPLES.TENANT_ID.eq(tenant).and(TUPLES.SUBSPACE.eq("aspects"))));
            assertThat(tasks).as("the collection's task went with it").isZero();
            assertThat(retries).as("no 40P01 for the writer or the delete").isEmpty();
        } finally {
            DeadlockRetry.setRetryListenerForTests(null);
            pool.shutdownNow();
        }
    }

    /**
     * A delete by id against a one-row rename in its order (registry row {@code FOR UPDATE}, then the tuple rows the rename rewrites, as
     * {@code CollectionOneRowRename} and {@code renameAspectCollection} do): the rename holds the origin's row and wants the task rows; the
     * delete waits for the origin's row holding nothing, the rename takes the task rows and commits, and the delete goes on. A delete that
     * held the task rows first would cycle with it (40P01, absorbed by the deadlock retry: the listener shows none).
     */
    @Test
    void aDeleteById_againstAOneRowRenamesOrder_registryRowThenTheTaskRows_neitherDeadlocks() throws Exception {
        String tenant = freshTenant("delete-vs-rename");
        String a = coll("dvr");
        register(tenant, a);
        long id = su(ctx -> CollectionIds.require(ctx, tenant, a));
        outTask(tenant, a, "1.9.2");

        List<String> retries = new java.util.concurrent.CopyOnWriteArrayList<>();
        DeadlockRetry.setRetryListenerForTests(retries::add);
        CountDownLatch holding = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        ExecutorService pool = Executors.newFixedThreadPool(2);
        try {
            CompletableFuture<Object> rename = CompletableFuture.supplyAsync(() -> DeadlockRetry.run("one-row rename", () -> scope.withTenant(tenant, ctx -> {
                ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                    .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).forUpdate().fetch();
                holding.countDown();
                try {
                    assertThat(release.await(30, TimeUnit.SECONDS)).isTrue();
                } catch (InterruptedException e) {
                    throw new IllegalStateException(e);
                }
                ctx.select(TUPLES.ID).from(TUPLES)
                    .where(TUPLES.TENANT_ID.eq(tenant)).and(TUPLES.SUBSPACE.eq("aspects")).forNoKeyUpdate().fetch();
                return (Object) "ok";
            })), pool);
            assertThat(holding.await(30, TimeUnit.SECONDS)).as("the rename holds the registry row").isTrue();

            CompletableFuture<Map<String, Integer>> delete =
                CompletableFuture.supplyAsync(() -> catalog.deleteCollectionById(tenant, a, id, false), pool);
            assertThat(PgActivityProbe.waitsOnALock(pg, "%for update%"))
                .as("the delete is parked on the registry row FOR UPDATE").isTrue();
            release.countDown();

            rename.get(60, TimeUnit.SECONDS);
            Map<String, Integer> counts = delete.get(60, TimeUnit.SECONDS);
            assertThat(counts).as("the delete answered").isNotNull();
            assertThat(retries).as("no 40P01 for the rename or the delete").isEmpty();
        } finally {
            DeadlockRetry.setRetryListenerForTests(null);
            pool.shutdownNow();
        }
    }
}
