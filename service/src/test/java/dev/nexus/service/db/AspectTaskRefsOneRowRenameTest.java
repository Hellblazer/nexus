// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.db.CollectionIds;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.LatchedRename;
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
 * RDR-235 Test Plan scenario 17 (bead nexus-5r2sc.2.6) and the rename's lock order, on a store that has latched gate 3 (RDR-229 P4.0 stage B,
 * nexus-p2m1x.34): the name path is retired, so the rename that rewrites a collection's queued {@code aspects} tasks is the catalog's one-row
 * rename, which runs only past the latch. The store here is latched ({@link LatchedRename#latch}) and the repositories carry the production
 * one-row guard. The one-row rename rewrites the tasks (they name the collection in their body, the one thing a re-index keys on) and
 * leaves every other row where it is, under the collection's unchanged id.
 *
 * <p>Each scenario seeds the unconsumed tasks as {@link AspectTaskRefsRenameTest} does and asserts the tasks name the new label afterwards,
 * the claimed one still claimed by the same claim, the dead one still dead.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class AspectTaskRefsOneRowRenameTest extends AspectTaskRefsFixture {

    @Override
    void prepare(DSLContext su) {
        LatchedRename.latch(su);
    }

    @Override
    CatalogRepository newCatalog(TenantScope s) {
        RegistryLive.resetForTest();
        CollectionRegistry.evictAll();
        return new CatalogRepository(s, () -> true, LatchedRename.guard());
    }

    @Override
    AspectRepository newAspects(TenantScope s) {
        return new AspectRepository(s, () -> true, LatchedRename.guard());
    }

    // ── scenario 17: rename ────────────────────────────────────────────────


    @Test
    void renameThroughTheCatalogRoute_rewritesAllThreeTasks_andReportsThem() {
        String tenant = freshTenant("catalog-rename");
        String a = coll("a");
        String b = coll("b");
        register(tenant, a);
        Seeded s = seedThree(tenant, a, "1.1");

        Map<String, Integer> counts = catalog.renameCollection(tenant, a, b);

        assertThat(counts).as("the rename's counts map reports the tasks under aspects_tasks").containsEntry("aspects_tasks", 3);
        assertThreeNamed(tenant, s, b);
    }


    /**
     * The client's re-index after a rename enqueues with the doc_id as nonce and {@code mode=replace}. The task's
     * id is keys+nonce, never the collection, so the replace must land on the row the rename already rewrote:
     * the available and the dead task are {@code replaced}, the claimed one is {@code dirtied}, and the tenant
     * holds exactly three tasks, each naming the new collection.
     */
    @Test
    void aReenqueueAfterTheRename_replacesTheSameTask() {
        String tenant = freshTenant("reenqueue");
        String a = coll("a");
        String b = coll("b");
        register(tenant, a);
        Seeded s = seedThree(tenant, a, "1.12");
        catalog.renameCollection(tenant, a, b);
        assertThreeNamed(tenant, s, b);

        var available = reenqueue(tenant, b, s.availableDoc());
        var dead = reenqueue(tenant, b, s.deadDoc());
        var claimed = reenqueue(tenant, b, s.claimedDoc());

        assertThat(available.outcome()).as("an available task is replaced, not created again")
            .isEqualTo(TupleRepository.OutOutcome.REPLACED);
        assertThat(dead.outcome()).as("a dead task is revived by the replace")
            .isEqualTo(TupleRepository.OutOutcome.REPLACED);
        assertThat(claimed.outcome()).as("a live-claimed task takes the body and is marked dirty")
            .isEqualTo(TupleRepository.OutOutcome.DIRTIED);
        int rows = su(ctx -> ctx.fetchCount(TUPLES, TUPLES.TENANT_ID.eq(tenant).and(TUPLES.SUBSPACE.eq("aspects"))));
        assertThat(rows).as("the tenant still holds exactly its three tasks").isEqualTo(3);
        assertThat(collectionsByDoc(tenant)).as("each task names the new collection, one row per doc_id")
            .containsOnly(Map.entry(s.claimedDoc(), b), Map.entry(s.deadDoc(), b), Map.entry(s.availableDoc(), b));
        assertThat(state(tenant, s.claimedDoc()).claimId()).as("the dirtied task keeps its claim").isEqualTo(s.claimId());
    }


    /**
     * A name a re-embed job in a lock state holds is not renamed underneath it. The refusal aborts the rename's
     * own transaction, so no task is rewritten: all three still name the source.
     */
    @Test
    void aRenameUnderAReembedJob_isRefused_andLeavesTheTasksNamingTheSource() {
        String tenant = freshTenant("reembed-refusal");
        String a = coll("a");
        String b = coll("b");
        String jobTarget = coll("jobtarget");
        register(tenant, a);
        register(tenant, jobTarget);   // RDR-229 P3.1: a job row carries both ends' registry ids, so its target is registered first
        Seeded s = seedThree(tenant, a, "1.13");
        new ReembedJobRepository(scope).start(tenant, a, jobTarget, null, false, false);

        assertThatThrownBy(() -> catalog.renameCollection(tenant, a, b))
            .isInstanceOf(CatalogRepository.CollectionHeldByReembedJob.class)
            .hasMessageContaining("cannot rename " + a);

        assertThreeNamed(tenant, s, a);
        assertThat(registered(tenant, a)).as("the source is still registered").isTrue();
        assertThat(registered(tenant, b)).as("the target was never created").isFalse();
    }


    @Test
    void renamingOntoARetiredCollectionAQueuedTaskNames_isRefusedNamingAspectsTasks() {
        String tenant = freshTenant("merge-refusal");
        String a = coll("a");
        String retired = coll("retired");
        register(tenant, a);
        register(tenant, retired);
        su(ctx -> { dev.nexus.service.CollectionIdSeeds.supersede(ctx, tenant, retired, "elsewhere"); return null; });
        outTask(tenant, retired, "1.6.1");

        assertThatThrownBy(() -> catalog.renameCollection(tenant, a, retired))
            .isInstanceOf(CatalogRepository.CollectionMergeRefused.class)
            .hasMessageContaining("aspects_tasks");
    }


    /**
     * A claim-fenced aspect write holds its task's row lock and then writes document_aspects (E5). A rename
     * that wrote document_aspects before it locked the task rows would deadlock against it; the one-row rename
     * locks the task rows before any document_aspects statement, so the rename waits at the task row, the
     * write finishes, and the rename completes.
     */
    @Test
    void aRenameConcurrentWithAFencedStyleWrite_waitsForTheTaskRow_andCompletesWithoutDeadlock() throws Exception {
        String tenant = freshTenant("lock-order");
        String owner = "lo" + seq.incrementAndGet();
        String a = "knowledge__" + owner + "__" + BGE + "__v1";
        String b = "knowledge__" + owner + "x__" + BGE + "__v1";
        register(tenant, a);
        long id = su(ctx -> CollectionIds.require(ctx, tenant, a));
        // a bare catalog row is what document_aspects' foreign key needs: the manifest write of seedDocument targets an index this unit store does not build
        catalog.upsertDocument(tenant, Map.of("tumbler", "1.8.1", "title", "title-1.8.1", "content_type", "knowledge",
            "corpus", "knowledge", "physical_collection", a, "chunk_count", 0));
        su(ctx -> ctx.insertInto(DOCUMENT_ASPECTS, DOCUMENT_ASPECTS.TENANT_ID, DOCUMENT_ASPECTS.COLLECTION,
                DOCUMENT_ASPECTS.SOURCE_PATH, DOCUMENT_ASPECTS.EXTRACTED_AT, DOCUMENT_ASPECTS.MODEL_VERSION,
                DOCUMENT_ASPECTS.EXTRACTOR_NAME, DOCUMENT_ASPECTS.DOC_ID, DOCUMENT_ASPECTS.SOURCE_URI, DOCUMENT_ASPECTS.COLLECTION_ID)
            .values(tenant, a, "p/1.8.1.md", OffsetDateTime.now(), "v1", "docling", "1.8.1", "file:///p/1.8.1.md", CollectionIds.require(ctx, tenant, a))
            .execute());
        outTask(tenant, a, "1.8.1");
        var claimed = tuples.inp(tenant, "aspects", Map.of("queue", "aspects"), WORKER, 600L).orElseThrow();

        CountDownLatch locked = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        ExecutorService pool = Executors.newFixedThreadPool(2);
        try {
            CompletableFuture<Void> writer = CompletableFuture.runAsync(() -> scope.withTenant(tenant, ctx -> {
                ctx.select(TUPLES.ID).from(TUPLES)
                    .where(TUPLES.TENANT_ID.eq(tenant)).and(TUPLES.CLAIM_ID.eq(claimed.claimId())).forUpdate().fetch();
                locked.countDown();
                try {
                    assertThat(release.await(30, TimeUnit.SECONDS)).isTrue();
                } catch (InterruptedException e) {
                    throw new IllegalStateException(e);
                }
                ctx.update(DOCUMENT_ASPECTS).set(DOCUMENT_ASPECTS.MODEL_VERSION, "fenced")
                    .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant)).and(DOCUMENT_ASPECTS.COLLECTION.eq(a)).execute();
                return null;
            }), pool);
            assertThat(locked.await(30, TimeUnit.SECONDS)).as("the writer holds the task row").isTrue();

            CompletableFuture<Map<String, Integer>> rename =
                CompletableFuture.supplyAsync(() -> catalog.renameCollection(tenant, a, b), pool);
            assertThat(PgActivityProbe.waitsOnALock(pg, "%no key update%"))
                .as("the rename reached the task row lock and is waiting there, before any document_aspects statement")
                .isTrue();
            assertThat(rename.isDone()).as("the rename is blocked behind the writer").isFalse();
            release.countDown();

            writer.get(30, TimeUnit.SECONDS);
            Map<String, Integer> counts = rename.get(30, TimeUnit.SECONDS);

            assertThat(counts).containsEntry("aspects_tasks", 1);
            assertThat(state(tenant, "1.8.1").collection()).isEqualTo(b);
            assertThat(state(tenant, "1.8.1").claimId()).as("the claim survived").isEqualTo(claimed.claimId());
            // the one-row rename moves no aspect row: it still names the old label (the dead name column) and carries the collection's id
            List<String> versions = su(ctx -> ctx.select(DOCUMENT_ASPECTS.MODEL_VERSION).from(DOCUMENT_ASPECTS)
                .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant)).and(DOCUMENT_ASPECTS.COLLECTION_ID.eq(id))
                .fetch(DOCUMENT_ASPECTS.MODEL_VERSION));
            assertThat(versions).as("the fenced-style write landed on the row the collection's id names, which the rename left in place")
                .containsExactly("fenced");
            Long idUnderTheNewLabel = su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(b))
                .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
            assertThat(idUnderTheNewLabel).as("the registry row keeps its id under the new label").isEqualTo(id);
        } finally {
            release.countDown();
            pool.shutdownNow();
        }
    }


    @Test
    void aTaskWhoseBodyIsNotJson_isSkippedByTheHelper_andDoesNotBreakTheRename() {
        String tenant = freshTenant("non-json");
        String a = coll("a");
        String b = coll("b");
        register(tenant, a);
        tuples.out(tenant, "aspects", Map.of("queue", "aspects"), Map.of(), "this is not json", "1.9.1", null);
        outTask(tenant, a, "1.9.2");

        Map<String, Integer> counts = catalog.renameCollection(tenant, a, b);

        assertThat(counts).containsEntry("aspects_tasks", 1);
        assertThat(state(tenant, "1.9.2").collection()).isEqualTo(b);
        List<String> bodies = su(ctx -> ctx.select(TUPLES.BODY).from(TUPLES)
            .where(TUPLES.TENANT_ID.eq(tenant)).and(TUPLES.SUBSPACE.eq("aspects")).fetch(TUPLES.BODY));
        assertThat(bodies).as("the body that is not JSON is left exactly as it was").contains("this is not json");
    }


    /**
     * {@code body IS JSON} accepts a NUL escape (backslash-u-0000) inside a string, but the {@code ::jsonb} cast
     * refuses it, so a guard of {@code IS JSON} would let the cast run and abort the rename's statement for the
     * whole tenant. The guard is {@code pg_input_is_valid(body, 'jsonb')}: the body is skipped, counted in the
     * {@code aspect_task_refs_non_json_skipped} log event, and the rename completes.
     */
    @Test
    void aTaskWhoseBodyIsJsonButNotValidJsonb_isSkippedAndCounted_andTheRenameCompletes() {
        String tenant = freshTenant("nul-escape");
        String a = coll("a");
        String b = coll("b");
        register(tenant, a);
        // Java source: the doubled backslash makes the body carry the six characters backslash-u-0 0 0 0.
        String nulBody = "{\"collection\":\"" + a + "\",\"doc_id\":\"1.10.1\",\"bad\":\"\\u0000\"}";
        var asText = DSL.cast(DSL.val(nulBody), org.jooq.impl.SQLDataType.CLOB);
        Boolean isJson = this.<Boolean>su(ctx -> ctx.select(DSL.field(asText.isJson())).fetchOne(0, Boolean.class));
        Boolean isJsonb = this.<Boolean>su(ctx -> ctx.select(
            DSL.function("pg_input_is_valid", org.jooq.impl.SQLDataType.BOOLEAN, asText, DSL.inline("jsonb")))
            .fetchOne(0, Boolean.class));
        assertThat(isJson).as("premise: IS JSON accepts it").isTrue();
        assertThat(isJsonb).as("premise: jsonb refuses it").isFalse();
        tuples.out(tenant, "aspects", Map.of("queue", "aspects"), Map.of(), nulBody, "1.10.1", null);
        outTask(tenant, a, "1.10.2");

        var logger = (ch.qos.logback.classic.Logger) org.slf4j.LoggerFactory.getLogger(AspectTaskRefs.class);
        var logs = new ch.qos.logback.core.read.ListAppender<ch.qos.logback.classic.spi.ILoggingEvent>();
        logs.start();
        logger.addAppender(logs);
        Map<String, Integer> counts;
        try {
            counts = catalog.renameCollection(tenant, a, b);
        } finally {
            logger.detachAppender(logs);
        }

        assertThat(counts).as("only the valid task is rewritten").containsEntry("aspects_tasks", 1);
        assertThat(state(tenant, "1.10.2").collection()).isEqualTo(b);
        List<String> bodies = su(ctx -> ctx.select(TUPLES.BODY).from(TUPLES)
            .where(TUPLES.TENANT_ID.eq(tenant)).and(TUPLES.SUBSPACE.eq("aspects")).fetch(TUPLES.BODY));
        assertThat(bodies).as("the body jsonb refuses is left exactly as it was").contains(nulBody);
        assertThat(logs.list).extracting(ch.qos.logback.classic.spi.ILoggingEvent::getFormattedMessage)
            .as("counted in the non-JSON log event")
            .anyMatch(m -> m.contains("aspect_task_refs_non_json_skipped") && m.contains("skipped=1"));
    }

    /**
     * The aspects rename route after the catalog's rename has moved the label: a no-op that answers zero (nothing is rewritten, because ids
     * do not move), and the tasks the catalog rename rewrote still name the new label.
     */
    @Test
    void renameThroughTheAspectsRenameRoute_afterTheCatalogRename_isANoOp_andTheTasksStayNamingTheNewLabel() {
        String tenant = freshTenant("queue-rename");
        String a = coll("a");
        String b = coll("b");
        register(tenant, a);
        Seeded s = seedThree(tenant, a, "1.2");
        catalog.renameCollection(tenant, a, b);
        assertThreeNamed(tenant, s, b);

        int answered = aspects.renameAspectCollection(tenant, a, b);

        assertThat(answered).as("the per-store verb rewrites nothing").isZero();
        assertThreeNamed(tenant, s, b);
    }
}
