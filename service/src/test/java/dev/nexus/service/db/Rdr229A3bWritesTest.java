// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.RemapRepository.RemapEntry;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;

import java.sql.Connection;
import java.util.List;
import java.util.function.Function;

import static dev.nexus.service.db.StageBSeeds.A;
import static dev.nexus.service.db.StageBSeeds.B;
import static dev.nexus.service.db.StageBSeeds.C;
import static dev.nexus.service.db.StageBSeeds.TENANT;
import static dev.nexus.service.db.StageBSeeds.c;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHASH_REMAP;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35), the first three write rows of the chash package: the writes that named a drop-list column stop naming it and
 * write the collection id only; the W-B name-from-id trigger (vectors-090) fills the name while the column exists, and the column is not there
 * after P4.1.
 *
 * <p>Two stores. The POST2 store (the chunk family's name columns gone, {@code chash_remap}'s and {@code reembed_jobs}' dropped here as step 4
 * drops them, the registry still carrying {@code superseded_by}) runs each write: one that still names its column fails with 42703. The pre-drop
 * store runs the same writes and reads the name column back: it must still hold the registry's label, filled by the trigger. Only the write
 * sites are asserted; every read in them is stage B's.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229A3bWritesTest {

    static final String X = "docs__a3b-x__minilm-l6-v2-384__v1";
    static final String Y = "docs__a3b-y__minilm-l6-v2-384__v1";
    static final String P = "docs__a3b-p__minilm-l6-v2-384__v1";
    static final String Q = "docs__a3b-q__minilm-l6-v2-384__v1";
    static final String R = "docs__a3b-r__minilm-l6-v2-384__v1";
    static final String S = "docs__a3b-s__minilm-l6-v2-384__v1";

    /** Both signals: the upsert's arbiter is the name key before gate 3 and the id key after it. */
    private static final List<Gate3> GATES = List.of(Gate3.never(), () -> true);

    private PostDropStore post;
    /** POST2 alone: reembed_jobs keeps its names, which the registry verbs outside this package (CatalogRepository.refuseUnderReembedJob) still read. */
    private PostDropStore post2;
    private PostDropStore pre;

    /** Collections the writes name, two chunks in X and one manifest row set over them, on top of the stage B ledgers. */
    private static void seed(DSLContext ctx) {
        StageBSeeds.ledgers(ctx);
        for (String name : new String[] {X, Y, P, Q, R, S}) {
            PgContainerHelper.insertCollection(ctx, TENANT, name);
        }
        for (int n : new int[] {1, 2}) {
            PgContainerHelper.insertChunk384(ctx, TENANT, X, c(n).toBytes(), StageBSeeds.vector());
        }
        PgContainerHelper.ownChunks(ctx, TENANT, X, c(1).toHex(), c(2).toHex());
    }

    @BeforeAll
    void reach() throws Exception {
        post = PostDropStore.reach(Shape.POST2, Rdr229A3bWritesTest::seed);
        post.dropNames("chash_remap", "source_collection", "target_collection");
        post.dropNames("reembed_jobs", "source_collection", "target_collection");
        post2 = PostDropStore.reach(Shape.POST2, Rdr229A3bWritesTest::seed);
        // its function body (vectors-021) names catalog_document_chunks.collection, a routine Phase C redefines; the Java write is what is under test
        post2.dropTrigger("catalog_document_chunks", "trg_catalog_chunks_stamp_on_update");
        pre = PostDropStore.reachPreDrop(Rdr229A3bWritesTest::seed);
    }

    @AfterAll
    void close() {
        if (post != null) {
            post.close();
        }
        if (post2 != null) {
            post2.close();
        }
        if (pre != null) {
            pre.close();
        }
    }

    private static <T> T su(PostDropStore store, Function<DSLContext, T> f) {
        try (Connection c = store.superuser()) {
            return f.apply(DSL.using(c, SQLDialect.POSTGRES));
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private static long idOf(PostDropStore store, String label) {
        return su(store, ctx -> CollectionIds.require(ctx, TENANT, label));
    }

    private static RemapEntry fact(String source, String oldId, int seed, String target) {
        return new RemapEntry(source, oldId, c(seed).toHex(), target, "a3b");
    }

    // -- chash_remap: RemapRepository.recordBatch ------------------------------------------------------------------

    /** The insert's column list and the conflict update name no collection column; a re-record moves the leg's target by id. */
    @Test
    @Order(1)
    void recordBatchInsertsAndReUpsertsByIdsOnTheSchemaWithoutTheNameColumns() {
        var repo = new RemapRepository(post.scope(), () -> true);
        repo.recordBatch(TENANT, List.of(fact(X, "n1", 11, Y), fact(X, "n2", 12, Y)));
        assertThat(repo.entriesForCollection(TENANT, X)).extracting(m -> m.get("old_id")).containsExactly("n1", "n2");
        assertThat(repo.entriesForCollection(TENANT, X)).extracting(m -> m.get("target_collection")).containsExactly(Y, Y);

        repo.recordBatch(TENANT, List.of(fact(X, "n1", 13, P)));   // the conflict arm: same (source id, old id), a new target
        var rows = repo.entriesForCollection(TENANT, X);
        assertThat(rows).extracting(m -> m.get("old_id")).containsExactly("n1", "n2");
        assertThat(rows).extracting(m -> m.get("target_collection")).containsExactly(P, Y);
        assertThat(rows).extracting(m -> m.get("target_collection_id")).containsExactly(String.valueOf(idOf(post, P)), String.valueOf(idOf(post, Y)));
        assertThat(rows.get(0).get("new_chash")).isEqualTo(c(13).toHex());
    }

    // -- reembed_jobs: ReembedJobRepository.startMarking and reenter ---------------------------------------------------

    @Test
    @Order(1)
    void aJobStartsByTheIdsOfItsEndsOnTheSchemaWithoutTheNameColumns() {
        var repo = new ReembedJobRepository(post.scope(), () -> true);
        var started = repo.startMarking(TENANT, P, Q, null, false, false, false);
        var job = repo.get(TENANT, started.job().jobId()).orElseThrow();
        assertThat(job.sourceCollection()).isEqualTo(P);
        assertThat(job.targetCollection()).isEqualTo(Q);
        assertThat(job.sourceCollectionId()).isEqualTo(idOf(post, P));
        assertThat(job.targetCollectionId()).isEqualTo(idOf(post, Q));
        assertThat(job.state()).isEqualTo("planned");
    }

    @Test
    @Order(1)
    void aKeptTombstonedJobReEntersByItsIdsOnTheSchemaWithoutTheNameColumns() {
        var repo = new ReembedJobRepository(post.scope(), () -> true);
        var jobId = repo.start(TENANT, R, S, null, true, false).jobId();
        su(post, ctx -> ctx.update(REEMBED_JOBS).set(REEMBED_JOBS.STATE, "done").set(REEMBED_JOBS.DISPOSITION, "kept_tombstoned")
            .where(REEMBED_JOBS.TENANT_ID.eq(TENANT)).and(REEMBED_JOBS.JOB_ID.eq(jobId)).execute());

        var back = repo.reenter(TENANT, jobId, "running").orElseThrow();
        assertThat(back.state()).isEqualTo("running");
        assertThat(back.sourceCollection()).isEqualTo(R);
        assertThat(back.targetCollection()).isEqualTo(S);
        assertThat(back.sourceCollectionId()).isEqualTo(idOf(post, R));
    }

    // -- chunks and catalog_document_chunks: ChashRepository.renameCollection's name-path body -----------------------------

    /**
     * The name-path re-home sets the target's id on chunks and manifest rows and names neither column (both gone at POST2). The method goes on
     * to {@code CatalogIdStamps.repairCascadedIds}, which still filters {@code topic_assignments.source_collection}, a stage B read of another
     * package: until that is id-only the transaction ends there with 42703 and rolls back. The two statements under test run before it, so the
     * failure must name that column and neither of theirs; when the read is fixed this expectation fails and the full effect is asserted instead.
     */
    @Test
    @Order(1)
    void renameCollectionRehomesChunksAndManifestRowsByIdOnTheSchemaWithoutTheirNameColumns() {
        long x = idOf(post2, X);
        long y = idOf(post2, Y);
        try {
            int moved = new ChashRepository(post2.scope(), Gate3.never()).renameCollection(TENANT, X, Y);
            assertThat(moved).isEqualTo(2);
            assertThat(chunksOf(post2, x)).isZero();
            assertThat(chunksOf(post2, y)).isEqualTo(2);
            assertThat(manifestRowsOf(post2, y)).as("the manifest rows follow").isEqualTo(2);
        } catch (org.jooq.exception.DataAccessException e) {
            assertThat(e.getMessage()).as("only CatalogIdStamps' own read may fail").contains("topic_assignments.source_collection does not exist")
                .doesNotContain("chunks.collection does not exist").doesNotContain("catalog_document_chunks.collection does not exist");
        }
    }

    private static int chunksOf(PostDropStore store, long id) {
        return su(store, ctx -> ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT), CHUNKS.COLLECTION_ID.eq(id)));
    }

    private static int manifestRowsOf(PostDropStore store, long id) {
        return su(store, ctx -> ctx.fetchCount(CATALOG_DOCUMENT_CHUNKS, CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT),
            CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.eq(id)));
    }

    // -- CatalogRepository.refuseUnderReembedJob: the guard every collection rename takes first -----------------------------

    private static void refuse(PostDropStore store, String from, String to) {
        store.scope().withTenant(TENANT, ctx -> {
            CatalogRepository.refuseUnderReembedJob(ctx, TENANT, "rename", from, to);
            return null;
        });
    }

    /** On the schema without reembed_jobs' names: a rename of collections no job holds passes, and one of a live job's ends is refused by id. */
    @Test
    @Order(1)
    void theRenameGuardReadsTheJobsByIdOnTheSchemaWithoutTheNameColumns() {
        refuse(post, X, Y);   // no job holds either: passes

        for (String[] ends : new String[][] {{A, X}, {X, A}, {B, X}, {X, B}}) {
            assertThatThrownBy(() -> refuse(post, ends[0], ends[1]))
                .as("%s to %s: A and B are the ends of the running A to B job", ends[0], ends[1])
                .isInstanceOf(CatalogRepository.CollectionHeldByReembedJob.class)
                .satisfies(e -> assertThat(((CatalogRepository.CollectionHeldByReembedJob) e).jobId()).isEqualTo(StageBSeeds.JOB_RUNNING_A_TO_B))
                .hasMessageContaining("re-embed job " + StageBSeeds.JOB_RUNNING_A_TO_B + " (running) is moving documents from " + A + " to " + B);
        }
    }

    // -- the unlatched store before the stamp reached a job: the guard must not miss it -------------------------------------

    /** A job whose id twins are still NULL is held by its names while the columns exist (the id arm alone would miss it and let the rename through). */
    @Test
    @Order(2)
    void theRenameGuardStillHoldsAJobWhoseIdsAreNotStampedYetBeforeTheDrop() {
        var jobId = new ReembedJobRepository(pre.scope(), Gate3.never()).start(TENANT, R, S, null, true, false).jobId();
        su(pre, ctx -> {
            for (String k : new String[] {"reembed_jobs_source_collection_id_check", "reembed_jobs_target_collection_id_check",
                    "reembed_jobs_source_collection_id_not_null", "reembed_jobs_target_collection_id_not_null"}) {
                ctx.alterTable(DSL.table(DSL.name("nexus", "reembed_jobs"))).dropConstraintIfExists(DSL.name(k)).execute();
            }
            return ctx.update(REEMBED_JOBS).setNull(REEMBED_JOBS.SOURCE_COLLECTION_ID).setNull(REEMBED_JOBS.TARGET_COLLECTION_ID)
                .where(REEMBED_JOBS.TENANT_ID.eq(TENANT)).and(REEMBED_JOBS.JOB_ID.eq(jobId)).execute();
        });

        assertThatThrownBy(() -> refuse(pre, R, X)).isInstanceOf(CatalogRepository.CollectionHeldByReembedJob.class)
            .satisfies(e -> assertThat(((CatalogRepository.CollectionHeldByReembedJob) e).jobId()).isEqualTo(jobId));
        assertThatThrownBy(() -> refuse(pre, X, S)).isInstanceOf(CatalogRepository.CollectionHeldByReembedJob.class);
        refuse(pre, X, Y);   // a rename of collections it does not hold passes
    }

    // -- the pre-drop store: the name column is still filled, now by the W-B trigger -------------------------------------

    @Test
    @Order(2)
    void beforeTheDropARecordedFactStillHoldsBothLabels() {
        for (Gate3 g : GATES) {
            var repo = new RemapRepository(pre.scope(), g);
            String old = "pre-" + (g.holds() ? "id" : "name");
            repo.recordBatch(TENANT, List.of(fact(A, old, 21, B)));
            assertThat(names(old)).as("the trigger fills both names from the ids").containsExactly(A, B);
            repo.recordBatch(TENANT, List.of(fact(A, old, 22, C)));
            assertThat(names(old)).as("the conflict update moved the target id and the trigger moved its name with it").containsExactly(A, C);
        }
    }

    private List<String> names(String oldId) {
        return su(pre, ctx -> {
            var r = ctx.select(CHASH_REMAP.SOURCE_COLLECTION, CHASH_REMAP.TARGET_COLLECTION).from(CHASH_REMAP)
                .where(CHASH_REMAP.TENANT_ID.eq(TENANT)).and(CHASH_REMAP.OLD_ID.eq(oldId)).fetchOne();
            return List.of(r.value1(), r.value2());
        });
    }

    @Test
    @Order(2)
    void beforeTheDropAStartedAndAReenteredJobStillHoldBothLabels() {
        var repo = new ReembedJobRepository(pre.scope(), Gate3.never());
        var jobId = repo.start(TENANT, P, Q, null, true, false).jobId();
        assertThat(jobNames(jobId)).containsExactly(P, Q);
        su(pre, ctx -> ctx.update(REEMBED_JOBS).set(REEMBED_JOBS.STATE, "done").set(REEMBED_JOBS.DISPOSITION, "kept_tombstoned")
            .where(REEMBED_JOBS.TENANT_ID.eq(TENANT)).and(REEMBED_JOBS.JOB_ID.eq(jobId)).execute());
        repo.reenter(TENANT, jobId, "running").orElseThrow();
        assertThat(jobNames(jobId)).containsExactly(P, Q);
    }

    private List<String> jobNames(java.util.UUID jobId) {
        return su(pre, ctx -> {
            var r = ctx.select(REEMBED_JOBS.SOURCE_COLLECTION, REEMBED_JOBS.TARGET_COLLECTION).from(REEMBED_JOBS)
                .where(REEMBED_JOBS.TENANT_ID.eq(TENANT)).and(REEMBED_JOBS.JOB_ID.eq(jobId)).fetchOne();
            return List.of(r.value1(), r.value2());
        });
    }

    @Test
    @Order(2)
    void beforeTheDropARenamedCollectionsChunksAndManifestRowsHoldTheNewLabel() {
        int moved = new ChashRepository(pre.scope(), Gate3.never()).renameCollection(TENANT, X, Y);
        assertThat(moved).isEqualTo(2);
        long y = idOf(pre, Y);
        List<String> chunkNames = su(pre, ctx -> ctx.selectDistinct(CHUNKS.COLLECTION).from(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.COLLECTION_ID.eq(y)).fetch(CHUNKS.COLLECTION));
        List<String> manifestNames = su(pre, ctx -> ctx.selectDistinct(CATALOG_DOCUMENT_CHUNKS.COLLECTION).from(CATALOG_DOCUMENT_CHUNKS)
            .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.eq(y))
            .fetch(CATALOG_DOCUMENT_CHUNKS.COLLECTION));
        assertThat(chunkNames).containsExactly(Y);
        assertThat(manifestNames).containsExactly(Y);
    }
}
