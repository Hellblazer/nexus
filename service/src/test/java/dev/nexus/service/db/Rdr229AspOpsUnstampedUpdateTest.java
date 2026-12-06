// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.Rdr229CompleteStamps;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_HIGHLIGHTS;
import static dev.nexus.service.jooq.nexus.Tables.PDF_PIPELINE;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-229 P3.1 stage 2b, the ASPECTS and OPS families (nexus-p2m1x.17): every UPDATE that names no collection column
 * still sets the id. The NOT VALID CHECK looks at every updated row, and a row the stamp has not reached has a name and
 * no id, so an update that leaves the id alone is refused 23514 from the first release that has the CHECK until the
 * stamp finishes.
 *
 * <p>The seed is a row with a name and a NULL id: write it through the repository, then drop the CHECK and null the id
 * (a CHECK that is in place refuses to hold such a row, and it cannot be seeded another way). Each test checks that
 * the repository's update puts the registry's id back. The container is this class's own, so dropping the CHECKs
 * touches no other test. {@link Rdr229AspOpsDualWriteTest} holds the writers' inserts with the CHECKs in force.
 *
 * <p>The reembed_jobs tests are the exception, by chash's design (8ae74df363, 7e28b840c8): a job's UPDATE never changes a stored id, so
 * an end that is NULL stays NULL until the data move rdr229-stamp-reembed_jobs fills it, and the runner skips the job meanwhile.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229AspOpsUnstampedUpdateTest {

    private static final String SVC_ROLE = "svc_rdr229_aspops_u";
    private static final String SVC_PASS = "svc_rdr229_aspops_u_pass";
    private static final String T = "aspops-unstamped";
    private static final String COLL = "docs__aspopsu__bge-base-en-v15-768__v1";
    private static final String TGT = "docs__aspopsu-tgt__minilm-l6-v2-384__v1";

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    TenantScope scope;
    long collId;
    long tgtId;

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
            dev.nexus.service.AspectIdTwinIndexFixture.ensure(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        try (Connection su = pg.createConnection("")) {
            DSLContext dsl = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(dsl, T, COLL);
            PgContainerHelper.insertCollection(dsl, T, TGT);
            for (String tumbler : List.of("1.1.1", "1.1.2", "1.1.3", "1.1.4")) {
                dsl.insertInto(CATALOG_DOCUMENTS)
                    .set(CATALOG_DOCUMENTS.TENANT_ID, T).set(CATALOG_DOCUMENTS.TUMBLER, tumbler)
                    .set(CATALOG_DOCUMENTS.TITLE, "fixture " + tumbler)
                    .onConflict(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.TUMBLER).doNothing().execute();
            }
            collId = registryId(dsl, COLL);
            tgtId = registryId(dsl, TGT);
            PgContainerHelper.dropConstraint(su, DOCUMENT_ASPECTS, "document_aspects_collection_id_check");
            PgContainerHelper.dropConstraint(su, DOCUMENT_HIGHLIGHTS, "document_highlights_collection_id_check");
            PgContainerHelper.dropConstraint(su, PDF_PIPELINE, "pdf_pipeline_collection_id_check");
            PgContainerHelper.dropConstraint(su, REEMBED_JOBS, "reembed_jobs_source_collection_id_check");
            PgContainerHelper.dropConstraint(su, REEMBED_JOBS, "reembed_jobs_target_collection_id_check");
            // vectors-088's CHECK (<id> IS NOT NULL) refuses an unstamped row too (RDR-229 P4.1 step 0, A1)
            PgContainerHelper.dropConstraint(su, DOCUMENT_ASPECTS, "document_aspects_collection_id_not_null");
            PgContainerHelper.dropConstraint(su, PDF_PIPELINE, "pdf_pipeline_collection_id_not_null");
            PgContainerHelper.dropConstraint(su, REEMBED_JOBS, "reembed_jobs_source_collection_id_not_null");
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        scope = new TenantScope(svcDs);
    }

    @AfterAll
    void stop() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    private static long registryId(DSLContext dsl, String name) {
        return dsl.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    private <R> R su(java.util.function.Function<DSLContext, R> work) throws Exception {
        try (Connection c = pg.createConnection("")) {
            return work.apply(DSL.using(c, SQLDialect.POSTGRES));
        }
    }

    // ── document_aspects ────────────────────────────────────────────────────────

    private void seedUnstampedAspect(String path, String docId) throws Exception {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("collection", COLL);
        m.put("source_path", path);
        m.put("confidence", 0.9);
        m.put("extracted_at", "2026-06-01T10:00:00.000000Z");
        m.put("model_version", "v1");
        m.put("extractor_name", "x");
        m.put("doc_id", docId);
        m.put("source_uri", "file:///" + path);
        new AspectRepository(scope).upsertAspect(T, m);
        su(d -> d.update(DOCUMENT_ASPECTS).setNull(DOCUMENT_ASPECTS.COLLECTION_ID)
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(T)).and(DOCUMENT_ASPECTS.SOURCE_PATH.eq(path)).execute());
        assertThat(aspectId(path)).as("the seed is unstamped").isNull();
    }

    private Long aspectId(String path) throws Exception {
        return su(d -> d.select(DOCUMENT_ASPECTS.COLLECTION_ID).from(DOCUMENT_ASPECTS)
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(T)).and(DOCUMENT_ASPECTS.SOURCE_PATH.eq(path))
            .fetchOne(DOCUMENT_ASPECTS.COLLECTION_ID));
    }

    /**
     * RDR-229 P4.1 A3b: the update still reaches the unstamped row (one row, as before) but no longer sets its collection_id, so a row with no id
     * keeps none. This pins the removed id SET of this one writer; it says nothing about the name column or the other writers.
     */
    @Test
    void setSalientSentences_leavesAnUnstampedRowsIdAlone() throws Exception {
        seedUnstampedAspect("ss.pdf", "1.1.4");
        assertThat(new AspectRepository(scope).setSalientSentences(T, "1.1.4", "[\"s\"]")).isEqualTo(1);
        assertThat(aspectId("ss.pdf")).as("the update does not stamp").isNull();
    }

    /** RDR-229 P4.1: a collection label names the rows that carry its id; a row with no id is not addressed by the label (the name column is gone). */
    @Test
    void setSalientSentencesByKey_doesNotReachAnUnstampedRow() throws Exception {
        seedUnstampedAspect("ssk.pdf", "1.1.2");
        assertThat(new AspectRepository(scope).setSalientSentencesByKey(T, COLL, "ssk.pdf", "[\"s\"]")).isZero();
        assertThat(aspectId("ssk.pdf")).as("left as it was").isNull();
    }

    @Test
    void upsertAspect_ontoAnUnstampedRow_isRefusedByTheNameKeyWhileItExists() throws Exception {
        // A3b: the id arbiter does not see a row whose id is NULL, so the insert meets the name key (kept until P4.1's drop): refused, not stamped
        seedUnstampedAspect("cf.pdf", "1.1.3");
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("collection", COLL);
        m.put("source_path", "cf.pdf");
        m.put("confidence", 0.9);
        m.put("extracted_at", "2026-06-01T10:00:00.000000Z");
        m.put("model_version", "v2");
        m.put("extractor_name", "x");
        m.put("doc_id", "1.1.3");
        m.put("source_uri", "file:///cf.pdf");
        assertThatThrownBy(() -> new AspectRepository(scope).upsertAspect(T, m)).hasMessageContaining("document_aspects_tenant_col_path_uq");
        assertThat(aspectId("cf.pdf")).isNull();
    }

    @Test
    void importAspectsBatch_ontoAnUnstampedRow_isRefusedByTheNameKeyWhileItExists() throws Exception {
        seedUnstampedAspect("cfb.pdf", "1.1.1");
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("collection", COLL);
        m.put("source_path", "cfb.pdf");
        m.put("confidence", 0.9);
        m.put("extracted_at", "2026-06-01T10:00:00.000000Z");
        m.put("model_version", "v2");
        m.put("extractor_name", "x");
        m.put("doc_id", "1.1.1");
        m.put("source_uri", "file:///cfb.pdf");
        assertThatThrownBy(() -> new AspectRepository(scope).importAspectsBatch(T, List.of(m))).hasMessageContaining("document_aspects_tenant_col_path_uq");
        assertThat(aspectId("cfb.pdf")).isNull();
    }

    // ── document_highlights ─────────────────────────────────────────────────────

    @Test
    void upsertHighlight_conflictBranch_stampsAnUnstampedRow() throws Exception {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("doc_id", "1.1.1");
        m.put("collection", COLL);
        m.put("source_uri", "file:///hl");
        m.put("highlights_md", "h");
        m.put("mentions_md", "m");
        m.put("ingested_at", "2026-06-01T10:00:00.000000Z");
        var repo = new AspectRepository(scope);
        repo.upsertHighlight(T, m);
        su(d -> d.update(DOCUMENT_HIGHLIGHTS).setNull(DOCUMENT_HIGHLIGHTS.COLLECTION_ID)
            .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(T)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq("1.1.1")).execute());
        repo.upsertHighlight(T, m);
        Long stamped = su(d -> d.select(DOCUMENT_HIGHLIGHTS.COLLECTION_ID).from(DOCUMENT_HIGHLIGHTS)
            .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(T)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq("1.1.1"))
            .fetchOne(DOCUMENT_HIGHLIGHTS.COLLECTION_ID));
        assertThat(stamped).isEqualTo(collId);
    }

    // ── pdf_pipeline ────────────────────────────────────────────────────────────

    private long unstampedPipeline(String hash) throws Exception {
        long id = new PipelineRepository(scope).create(T, hash, "/p/" + hash + ".pdf", COLL, true).pipelineId();
        su(d -> d.update(PDF_PIPELINE).setNull(PDF_PIPELINE.COLLECTION_ID)
            .where(PDF_PIPELINE.TENANT_ID.eq(T)).and(PDF_PIPELINE.PIPELINE_ID.eq(id)).execute());
        assertThat(pipelineIdOf(id)).as("the seed is unstamped").isNull();
        return id;
    }

    private Long pipelineIdOf(long pipelineId) throws Exception {
        return su(d -> d.select(PDF_PIPELINE.COLLECTION_ID).from(PDF_PIPELINE)
            .where(PDF_PIPELINE.TENANT_ID.eq(T)).and(PDF_PIPELINE.PIPELINE_ID.eq(pipelineId))
            .fetchOne(PDF_PIPELINE.COLLECTION_ID));
    }

    /**
     * RDR-229 P4.1: a pipeline ref names the collection by its label, resolved to the registry's id, so a run whose id is NULL is found by
     * no ref (the name column is gone after the drop): the updates reach no row and leave it as it was.
     */
    @Test
    void everyPipelineUpdate_leavesAnUnstampedRowAlone() throws Exception {
        var repo = new PipelineRepository(scope);
        var ref = PipelineRepository.PipelineRef.byDocument("h-upd", COLL, "/p/h-upd.pdf");

        long id = unstampedPipeline("h-upd");
        assertThat(repo.resolve(T, ref)).as("no ref finds a run with no id").isNull();
        repo.updateProgress(T, ref, Map.of("pages_extracted", 3));
        assertThat(pipelineIdOf(id)).as("updateProgress").isNull();
        repo.markFailed(T, ref, "boom");
        assertThat(pipelineIdOf(id)).as("markFailed").isNull();
    }

    // ── reembed_jobs ────────────────────────────────────────────────────────────

    private ReembedJobRepository.Job unstampedJob(String src, String tgt) throws Exception {
        su(d -> { PgContainerHelper.insertCollection(d, T, src); PgContainerHelper.insertCollection(d, T, tgt); return null; });
        var job = new ReembedJobRepository(scope).start(T, src, tgt, null, false, false);
        unstamp(job.jobId());
        return job;
    }

    private void unstamp(UUID jobId) throws Exception {
        su(d -> d.update(REEMBED_JOBS).setNull(REEMBED_JOBS.SOURCE_COLLECTION_ID).setNull(REEMBED_JOBS.TARGET_COLLECTION_ID)
            .where(REEMBED_JOBS.TENANT_ID.eq(T)).and(REEMBED_JOBS.JOB_ID.eq(jobId)).execute());
    }

    /**
     * An UPDATE never changes an id already stored, and so never gives one to a row that has none (chash 8ae74df363 dropped the own-id
     * sets and the name subselects, 7e28b840c8 made ReembedRunner.drive skip a job with a NULL end): the ends stay NULL until the
     * data move rdr229-stamp-reembed_jobs, which {@link Rdr229CompleteStamps#stampEveryRow} is the typed twin of, fills them.
     */
    private void assertEndsStayNull(UUID jobId, String what) throws Exception {
        var row = su(d -> d.select(REEMBED_JOBS.SOURCE_COLLECTION_ID, REEMBED_JOBS.TARGET_COLLECTION_ID).from(REEMBED_JOBS)
            .where(REEMBED_JOBS.TENANT_ID.eq(T)).and(REEMBED_JOBS.JOB_ID.eq(jobId)).fetchOne());
        assertThat(row.value1()).as(what + " leaves the source id NULL").isNull();
        assertThat(row.value2()).as(what + " leaves the target id NULL").isNull();
    }

    private void assertTheMoveFillsTheEnds(UUID jobId, String src, String tgt) throws Exception {
        su(d -> { try { Rdr229CompleteStamps.stampEveryRow(d); } catch (java.io.IOException e) { throw new IllegalStateException(e); } return null; });
        var row = su(d -> d.select(REEMBED_JOBS.SOURCE_COLLECTION_ID, REEMBED_JOBS.TARGET_COLLECTION_ID).from(REEMBED_JOBS)
            .where(REEMBED_JOBS.TENANT_ID.eq(T)).and(REEMBED_JOBS.JOB_ID.eq(jobId)).fetchOne());
        assertThat(row.value1()).as("the stamp move fills the source id").isEqualTo(su(d -> registryId(d, src)));
        assertThat(row.value2()).as("the stamp move fills the target id").isEqualTo(su(d -> registryId(d, tgt)));
    }

    @Test
    void everyReembedJobUpdate_leavesAnUnstampedEndNull_untilTheMoveStampsIt() throws Exception {
        String src = "docs__aspopsu-rsrc__bge-base-en-v15-768__v1";
        String tgt = "docs__aspopsu-rtgt__minilm-l6-v2-384__v1";
        var repo = new ReembedJobRepository(scope);
        var job = unstampedJob(src, tgt);
        UUID id = job.jobId();

        repo.applyTransition(T, id, ReembedJobRepository.PLANNED, null, ReembedJobRepository.RUNNING,
            ReembedJobRepository.Transition.NONE);
        assertEndsStayNull(id, "applyTransition");

        unstamp(id);
        repo.advanceAfterBatch(T, id, new ReembedJobRepository.BatchResult(List.of(), 1, 0, 1, "1.1.1"));
        assertEndsStayNull(id, "advanceAfterBatch");

        unstamp(id);
        repo.startNextPass(T, id, 1);
        assertEndsStayNull(id, "startNextPass");

        unstamp(id);
        repo.setLastError(T, id, ReembedJobRepository.RUNNING, "blocked");
        assertEndsStayNull(id, "setLastError");

        repo.applyTransition(T, id, ReembedJobRepository.RUNNING, null, ReembedJobRepository.CUTOVER,
            ReembedJobRepository.Transition.NONE);
        unstamp(id);
        repo.setCutoverStep(T, id, "superseded");
        assertEndsStayNull(id, "setCutoverStep");

        unstamp(id);
        repo.rescan(T, id, "superseded");
        assertEndsStayNull(id, "rescan");

        unstamp(id);
        scope.withTenant(T, ctx -> { ReembedJobRepository.recordMoveInTxn(ctx, T, id, "1.1.1"); return 0; });
        assertEndsStayNull(id, "recordMoveInTxn");

        assertTheMoveFillsTheEnds(id, src, tgt);
    }

    @Test
    void reembedReenterAndTheRevivedMark_leaveAnUnstampedEndNull_untilTheMoveStampsIt() throws Exception {
        String src = "docs__aspopsu-esrc__bge-base-en-v15-768__v1";
        String tgt = "docs__aspopsu-etgt__minilm-l6-v2-384__v1";
        var repo = new ReembedJobRepository(scope);
        var job = unstampedJob(src, tgt);
        UUID id = job.jobId();
        repo.applyTransition(T, id, ReembedJobRepository.PLANNED, null, ReembedJobRepository.DONE,
            ReembedJobRepository.Transition.disposition("kept_tombstoned"));

        unstamp(id);
        // the earlier job is matched by its ends' ids (ReembedJobHold.endIs), so with the ends NULL no job is found to mark: the mark waits for the move
        assertThat(repo.startMarking(T, tgt, src, null, false, false, true).revived()).isEmpty();
        assertEndsStayNull(id, "markRevivedIn");
        assertTheMoveFillsTheEnds(id, src, tgt);

        // reenter, on a second job that is done with kept_tombstoned
        var again = unstampedJob("docs__aspopsu-e2src__bge-base-en-v15-768__v1", "docs__aspopsu-e2tgt__minilm-l6-v2-384__v1");
        repo.applyTransition(T, again.jobId(), ReembedJobRepository.PLANNED, null, ReembedJobRepository.DONE,
            ReembedJobRepository.Transition.disposition("kept_tombstoned"));
        unstamp(again.jobId());
        // a job whose ends carry no id names no registered collection: the re-entry is refused (typed), changes nothing, and waits for the move
        org.assertj.core.api.Assertions.assertThatThrownBy(() -> repo.reenter(T, again.jobId(), ReembedJobRepository.RUNNING))
            .isInstanceOf(ReembedJobRepository.EndRefused.class);
        assertEndsStayNull(again.jobId(), "a refused reenter");
        assertTheMoveFillsTheEnds(again.jobId(), "docs__aspopsu-e2src__bge-base-en-v15-768__v1", "docs__aspopsu-e2tgt__minilm-l6-v2-384__v1");
        assertThat(repo.reenter(T, again.jobId(), ReembedJobRepository.RUNNING)).as("once the move has stamped the ends").isPresent();
    }
}
