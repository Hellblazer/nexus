// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CHASH_REMAP;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_HIGHLIGHTS;
import static dev.nexus.service.jooq.nexus.Tables.PDF_PIPELINE;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_CENTROIDS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_META;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.db.AspectRepository;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.PipelineRepository;
import dev.nexus.service.db.ReembedJobRepository;
import dev.nexus.service.db.RemapRepository;
import dev.nexus.service.db.TaxonomyRepository;
import dev.nexus.service.vectors.TaxonomyCentroidRepository;
import dev.nexus.service.vectors.TaxonomyCentroidRepository.CentroidRecord;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * RDR-229 P4.1 Phase E (nexus-p2m1x.35): every Java writer family of the eleven tables step 4 drops a collection-name column from, run through its real repository
 * method on the store the REAL step 4 leaves ({@link PostDropWriterEnv#startAfterRealStep4}: the drop move's on_complete, then the migrator applying the
 * {@code rdr229-p41-step4-<table>} changesets), latched as an engine that reached step 4 is. Each write must succeed (a statement that names a dropped column fails
 * 42703) and leave its row on the collection's registry id. The families: aspects, highlights and the pdf pipeline (AspectRepository, PipelineRepository), the taxonomy
 * (topics, taxonomy_meta, taxonomy_centroids), the catalog documents' {@code physical_collection_id}, the remap and the reembed jobs. The canary ring's writer is run by
 * the full walk's order 6 on this same store; {@code aspect_extraction_queue} does not exist on the fixture, so it has no writer to run. This test is what holds step 4's
 * release behind the writers (the A3b branch): a writer that still names a dropped column makes it red.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step4WritersTest {

    private static final String TENANT = "p41-s4w";
    private static final String C1 = "knowledge__p41s4w-1__bge-base-en-v15-768__v1";
    private static final String C2 = "knowledge__p41s4w-2__bge-base-en-v15-768__v1";
    private static final String TS = "2026-06-01T10:00:00.000000Z";

    private PostDropWriterEnv world;
    private long c1;
    private long c2;

    @BeforeAll
    void boot() throws Exception {
        world = PostDropWriterEnv.startAfterRealStep4();
        c1 = world.collection(TENANT, C1);
        c2 = world.collection(TENANT, C2);
        world.su(ctx -> {
            for (int i = 0; i < 12; i++) {
                ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, "9.1." + i)
                    .set(CATALOG_DOCUMENTS.TITLE, "doc " + i).execute();
            }
            return null;
        });
    }

    @AfterAll
    void stop() {
        if (world != null) world.close();
    }

    private static String hex(String seed) {
        try {
            return HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256").digest(seed.getBytes(java.nio.charset.StandardCharsets.UTF_8)));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    // -- aspects, highlights, the pipeline ---------------------------------------------------------------------------------------

    @Test
    void theAspectWritersWriteByTheCollectionId() {
        var repo = new AspectRepository(world.scope, (Gate3) () -> true);
        repo.upsertAspect(TENANT, aspect(C1, "up", "9.1.0", "first"));
        repo.upsertAspect(TENANT, aspect(C1, "up", "9.1.0", "second"));
        assertThat(repo.importAspect(TENANT, aspect(C2, "imp", "9.1.1", "imported"))).isEqualTo(1);
        assertThat(repo.importAspectsBatch(TENANT, List.of(aspect(C1, "b1", "9.1.2", "b1"), aspect(C2, "b2", "9.1.3", "b2")))).isEqualTo(2);
        assertThat(repo.setSalientSentencesByKey(TENANT, C1, "up", "[\"key\"]")).isEqualTo(1);
        Map<String, Long> ids = world.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(DOCUMENT_ASPECTS.SOURCE_PATH, DOCUMENT_ASPECTS.COLLECTION_ID).from(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT))
                .fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(ids).containsEntry("up", c1).containsEntry("imp", c2).containsEntry("b1", c1).containsEntry("b2", c2).hasSize(4);
    }

    @Test
    void theHighlightWritersWriteByTheCollectionId() {
        var repo = new AspectRepository(world.scope, (Gate3) () -> true);
        assertThat(repo.upsertHighlight(TENANT, highlight("9.1.4", C1, "nx://hl/0", "first"))).isTrue();
        assertThat(repo.upsertHighlight(TENANT, highlight("9.1.4", C2, "nx://hl/0", "re-homed"))).isTrue();
        assertThat(repo.importHighlight(TENANT, highlight("9.1.5", C1, "nx://hl/1", "imported"))).isEqualTo(1);
        assertThat(repo.importHighlightsBatch(TENANT, List.of(highlight("9.1.6", C1, "nx://hl/2", "b2"), highlight("9.1.7", C2, "nx://hl/3", "b3")))).isEqualTo(2);
        Map<String, Long> ids = world.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(DOCUMENT_HIGHLIGHTS.DOC_ID, DOCUMENT_HIGHLIGHTS.COLLECTION_ID).from(DOCUMENT_HIGHLIGHTS).where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT))
                .fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(ids).containsEntry("9.1.4", c2).containsEntry("9.1.5", c1).containsEntry("9.1.6", c1).containsEntry("9.1.7", c2).hasSize(4);
    }

    @Test
    void thePipelineWritersWriteByTheCollectionId() {
        var repo = new PipelineRepository(world.scope, (Gate3) () -> true);
        var ref = PipelineRepository.PipelineRef.byDocument("h-1", C1, "/p/1.pdf");
        var created = repo.create(TENANT, "h-1", "/p/1.pdf", C1, true);
        assertThat(created.status()).isEqualTo("created");
        repo.updateProgress(TENANT, ref, Map.of("pages_extracted", 3));
        repo.markCompleted(TENANT, ref);
        var byHash = repo.create(TENANT, "hh-1", "/p/hh-1.pdf", C2, false);
        Map<Long, Long> ids = world.su(ctx -> {
            Map<Long, Long> m = new LinkedHashMap<>();
            ctx.select(PDF_PIPELINE.PIPELINE_ID, PDF_PIPELINE.COLLECTION_ID).from(PDF_PIPELINE).where(PDF_PIPELINE.TENANT_ID.eq(TENANT))
                .fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(ids).containsEntry(created.pipelineId(), c1).containsEntry(byHash.pipelineId(), c2);
    }

    // -- the taxonomy ------------------------------------------------------------------------------------------------------------

    @Test
    void theTaxonomyWritersWriteByTheCollectionId() {
        var repo = new TaxonomyRepository(world.scope, (Gate3) () -> true);
        var centroids = new TaxonomyCentroidRepository(world.scope, (Gate3) () -> true);
        long topic = repo.insertTopic(TENANT, "s4w-topic", null, C1, 0, null, null);
        repo.recordDiscoverCount(TENANT, C1, 5, TS);
        centroids.upsertCentroids(TENANT, List.of(new CentroidRecord(C1, topic, new float[768], "label-1", 1)));
        Long topicCid = world.su(ctx -> ctx.select(TOPICS.COLLECTION_ID).from(TOPICS).where(TOPICS.ID.eq(topic)).fetchOne(TOPICS.COLLECTION_ID));
        Long metaCid = world.su(ctx -> ctx.select(TAXONOMY_META.COLLECTION_ID).from(TAXONOMY_META).where(TAXONOMY_META.TENANT_ID.eq(TENANT))
            .and(TAXONOMY_META.COLLECTION_ID.eq(c1)).fetchOne(TAXONOMY_META.COLLECTION_ID));
        Long centroidCid = world.su(ctx -> ctx.select(TAXONOMY_CENTROIDS.COLLECTION_ID).from(TAXONOMY_CENTROIDS).where(TAXONOMY_CENTROIDS.TENANT_ID.eq(TENANT))
            .and(TAXONOMY_CENTROIDS.TOPIC_ID.eq(topic)).fetchOne(TAXONOMY_CENTROIDS.COLLECTION_ID));
        assertThat(topicCid).isEqualTo(c1);
        assertThat(metaCid).isEqualTo(c1);
        assertThat(centroidCid).isEqualTo(c1);
    }

    // -- the catalog documents, the remap, the reembed jobs --------------------------------------------------------------------------

    @Test
    void theCatalogDocumentWriterWritesPhysicalCollectionIdByTheId() {
        var repo = new CatalogRepository(world.scope, (Gate3) () -> true, LatchedRename.guard());
        Map<String, Object> request = new LinkedHashMap<>();
        request.put("tumbler", "9.2.1");
        request.put("title", "a document");
        request.put("physical_collection", C1);
        repo.upsertDocument(TENANT, request);
        Long cid = world.su(ctx -> ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT))
            .and(CATALOG_DOCUMENTS.TUMBLER.eq("9.2.1")).fetchOne(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID));
        assertThat(cid).isEqualTo(c1);
    }

    @Test
    void theRemapWriterWritesBothCollectionsByTheId() {
        var repo = new RemapRepository(world.scope, (Gate3) () -> true);
        assertThat(repo.recordBatch(TENANT, List.of(new RemapRepository.RemapEntry(C1, "old-1", hex("new-1"), C2, "test")))).isEqualTo(1);
        var row = world.su(ctx -> ctx.select(CHASH_REMAP.SOURCE_COLLECTION_ID, CHASH_REMAP.TARGET_COLLECTION_ID).from(CHASH_REMAP)
            .where(CHASH_REMAP.TENANT_ID.eq(TENANT)).and(CHASH_REMAP.OLD_ID.eq("old-1")).fetchOne());
        assertThat(row.value1()).isEqualTo(c1);
        assertThat(row.value2()).isEqualTo(c2);
    }

    @Test
    void theReembedJobWriterWritesBothCollectionsByTheId() {
        var repo = new ReembedJobRepository(world.scope, (Gate3) () -> true);
        var job = repo.start(TENANT, C1, C2, null, false, false);
        var row = world.su(ctx -> ctx.select(REEMBED_JOBS.SOURCE_COLLECTION_ID, REEMBED_JOBS.TARGET_COLLECTION_ID).from(REEMBED_JOBS)
            .where(REEMBED_JOBS.TENANT_ID.eq(TENANT)).and(REEMBED_JOBS.JOB_ID.eq(job.jobId())).fetchOne());
        assertThat(row.value1()).isEqualTo(c1);
        assertThat(row.value2()).isEqualTo(c2);
        int registryRows = world.su(ctx -> ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)));
        assertThat(registryRows).as("non-vacuity: the registry rows are there").isEqualTo(2);
    }

    // -- bodies --------------------------------------------------------------------------------------------------------------------

    private static Map<String, Object> aspect(String collection, String path, String docId, String problem) {
        Map<String, Object> b = new LinkedHashMap<>();
        b.put("collection", collection);
        b.put("source_path", path);
        b.put("doc_id", docId);
        b.put("problem_formulation", problem);
        b.put("confidence", 0.9);
        b.put("extracted_at", TS);
        b.put("model_version", "v1");
        b.put("extractor_name", "ex");
        return b;
    }

    private static Map<String, Object> highlight(String docId, String collection, String sourceUri, String highlights) {
        Map<String, Object> b = new LinkedHashMap<>();
        b.put("doc_id", docId);
        b.put("collection", collection);
        b.put("source_uri", sourceUri);
        b.put("ingested_at", TS);
        b.put("highlights_md", highlights);
        b.put("mentions_md", "");
        return b;
    }
}
