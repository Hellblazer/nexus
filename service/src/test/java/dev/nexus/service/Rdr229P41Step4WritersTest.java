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
@org.junit.jupiter.api.TestMethodOrder(org.junit.jupiter.api.MethodOrderer.OrderAnnotation.class)
class Rdr229P41Step4WritersTest {

    private static final String TENANT = "p41-s4w";
    private static final String C1 = "knowledge__p41s4w-1__bge-base-en-v15-768__v1";
    private static final String C2 = "knowledge__p41s4w-2__bge-base-en-v15-768__v1";
    private static final String TS = "2026-06-01T10:00:00.000000Z";

    private static final String B1 = "knowledge__p41s4w-b1__bge-base-en-v15-768__v1";
    private static final String B2 = "knowledge__p41s4w-b2__bge-base-en-v15-768__v1";

    private record Side(PostDropWriterEnv env, String l1, String l2, long i1, long i2) { }

    private Side after() {
        return new Side(world, C1, C2, c1, c2);
    }

    private Side before() {
        return new Side(beforeStep4, B1, B2, b1, b2);
    }

    private PostDropWriterEnv world;
    private PostDropWriterEnv beforeStep4;
    private long c1;
    private long c2;
    private long b1;
    private long b2;

    @BeforeAll
    void boot() throws Exception {
        world = PostDropWriterEnv.startAfterRealStep4();
        c1 = world.collection(TENANT, C1);
        c2 = world.collection(TENANT, C2);
        beforeStep4 = PostDropWriterEnv.startPost2();
        b1 = beforeStep4.collection(TENANT, B1);
        b2 = beforeStep4.collection(TENANT, B2);
        for (PostDropWriterEnv env : List.of(world, beforeStep4)) env.su(ctx -> {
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
        if (beforeStep4 != null) beforeStep4.close();
    }

    private static String hex(String seed) {
        try {
            return HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256").digest(seed.getBytes(java.nio.charset.StandardCharsets.UTF_8)));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    // -- the coverage ----------------------------------------------------------------------------------------------------------

    /**
     * The eleven tables of the step-4 changesets (the retired list's rows of {@code rdr229-p41-step4-<table>}), each with the test of this class that runs its writers
     * ({@code test:<method>}) or the reason it has none here ({@code none:<reason>}). A table a later change adds to step 4 has neither, and
     * {@link #everyStep4TableHasAWriterTestOrANamedReasonForNone} fails until it does.
     */
    private static final Map<String, String> COVERAGE = Map.ofEntries(
        Map.entry("document_aspects", "test:theAspectWritersWriteByTheCollectionId"),
        Map.entry("document_highlights", "test:theHighlightWritersWriteByTheCollectionId"),
        Map.entry("pdf_pipeline", "test:thePipelineWritersWriteByTheCollectionId"),
        Map.entry("topics", "test:theTaxonomyWritersWriteByTheCollectionId"),
        Map.entry("taxonomy_meta", "test:theTaxonomyWritersWriteByTheCollectionId"),
        Map.entry("taxonomy_centroids", "test:theTaxonomyWritersWriteByTheCollectionId"),
        Map.entry("catalog_documents", "test:theCatalogDocumentWritersWritePhysicalCollectionIdByTheIdAfterStep4"),
        Map.entry("chash_remap", "test:theRemapWriterWritesBothCollectionsByTheId"),
        Map.entry("reembed_jobs", "test:theReembedJobWriterWritesBothCollectionsByTheId"),
        Map.entry("canary_query_ring", "none:written by the PciQueryRing flush, which Rdr229P41Step4FullWalkIntegrationTest order 6 runs on this same store"),
        Map.entry("aspect_extraction_queue", "none:the table does not exist on the fixture and is absent on most installs; step 4 records its changeset without applying it"));

    /** Runs after every writer test (the others are unordered, so they run first): a named test must have WRITTEN its table, not merely exist. */
    @Test
    @org.junit.jupiter.api.Order(Integer.MAX_VALUE)
    void everyStep4TableHasAWriterTestOrANamedReasonForNone() {
        java.util.Set<String> step4 = new java.util.TreeSet<>();
        dev.nexus.service.db.TenantExport.RETIRED.stream().filter(r -> r.changeset().startsWith(dev.nexus.service.db.TenantExport.P41_TABLE_CHANGESET_PREFIX))
            .forEach(r -> step4.add(r.table()));
        assertThat(step4).as("non-vacuity: the eleven step-4 tables").hasSize(11);
        assertThat(COVERAGE.keySet()).as("every step-4 table is named here, and no other").isEqualTo(step4);
        for (var e : COVERAGE.entrySet()) {
            if (e.getValue().startsWith("test:")) {
                String method = e.getValue().substring("test:".length());
                var found = java.util.Arrays.stream(Rdr229P41Step4WritersTest.class.getDeclaredMethods()).filter(m -> m.getName().equals(method)
                    && m.isAnnotationPresent(Test.class)).findAny();
                assertThat(found).as("%s: the test %s exists", e.getKey(), method).isPresent();
                // the boot seeds catalog_documents (and a test of this class may write another table's rows by hand), so the row the NAMED test wrote is asserted: its tumbler namespace
                org.jooq.Condition wrote = org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("tenant_id"), String.class).eq(TENANT);
                if ("catalog_documents".equals(e.getKey())) {
                    wrote = wrote.and(org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("tumbler"), String.class).like("9.2.%"));
                }
                final org.jooq.Condition rowsWritten = wrote;
                long rows = world.su(ctx -> (long) ctx.fetchCount(org.jooq.impl.DSL.table(org.jooq.impl.DSL.name("nexus", e.getKey())), rowsWritten));
                assertThat(rows).as("%s: %s left a row in the table (a test that writes nothing covers nothing)", e.getKey(), method).isPositive();
            } else {
                assertThat(e.getValue()).as("%s: a reason for no writer test", e.getKey()).startsWith("none:").hasSizeGreaterThan("none:".length() + 20);
            }
        }
    }

    // -- aspects, highlights, the pipeline ---------------------------------------------------------------------------------------

    @Test
    void theAspectWritersWriteByTheCollectionId() {
        theAspectWritersWriteByTheCollectionIdOn(after());
    }

    private void theAspectWritersWriteByTheCollectionIdOn(Side s) {
        var repo = new AspectRepository(s.env.scope, (Gate3) () -> true);
        repo.upsertAspect(TENANT, aspect(s.l1, "up", "9.1.0", "first"));
        repo.upsertAspect(TENANT, aspect(s.l1, "up", "9.1.0", "second"));
        assertThat(repo.importAspect(TENANT, aspect(s.l2, "imp", "9.1.1", "imported"))).isEqualTo(1);
        assertThat(repo.importAspectsBatch(TENANT, List.of(aspect(s.l1, "b1", "9.1.2", "b1"), aspect(s.l2, "b2", "9.1.3", "b2")))).isEqualTo(2);
        assertThat(repo.setSalientSentencesByKey(TENANT, s.l1, "up", "[\"key\"]")).isEqualTo(1);
        Map<String, Long> ids = s.env.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(DOCUMENT_ASPECTS.SOURCE_PATH, DOCUMENT_ASPECTS.COLLECTION_ID).from(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT))
                .fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(ids).containsEntry("up", s.i1).containsEntry("imp", s.i2).containsEntry("b1", s.i1).containsEntry("b2", s.i2);
    }

    @Test
    void theHighlightWritersWriteByTheCollectionId() {
        theHighlightWritersWriteByTheCollectionIdOn(after());
    }

    private void theHighlightWritersWriteByTheCollectionIdOn(Side s) {
        var repo = new AspectRepository(s.env.scope, (Gate3) () -> true);
        assertThat(repo.upsertHighlight(TENANT, highlight("9.1.4", s.l1, "nx://hl/0", "first"))).isTrue();
        assertThat(repo.upsertHighlight(TENANT, highlight("9.1.4", s.l2, "nx://hl/0", "re-homed"))).isTrue();
        assertThat(repo.importHighlight(TENANT, highlight("9.1.5", s.l1, "nx://hl/1", "imported"))).isEqualTo(1);
        assertThat(repo.importHighlightsBatch(TENANT, List.of(highlight("9.1.6", s.l1, "nx://hl/2", "b2"), highlight("9.1.7", s.l2, "nx://hl/3", "b3")))).isEqualTo(2);
        Map<String, Long> ids = s.env.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(DOCUMENT_HIGHLIGHTS.DOC_ID, DOCUMENT_HIGHLIGHTS.COLLECTION_ID).from(DOCUMENT_HIGHLIGHTS).where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT))
                .fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(ids).containsEntry("9.1.4", s.i2).containsEntry("9.1.5", s.i1).containsEntry("9.1.6", s.i1).containsEntry("9.1.7", s.i2);
    }

    @Test
    void thePipelineWritersWriteByTheCollectionId() {
        thePipelineWritersWriteByTheCollectionIdOn(after());
    }

    private void thePipelineWritersWriteByTheCollectionIdOn(Side s) {
        var repo = new PipelineRepository(s.env.scope, (Gate3) () -> true);
        var ref = PipelineRepository.PipelineRef.byDocument("h-1", s.l1, "/p/1.pdf");
        var created = repo.create(TENANT, "h-1", "/p/1.pdf", s.l1, true);
        assertThat(created.status()).isEqualTo("created");
        repo.updateProgress(TENANT, ref, Map.of("pages_extracted", 3));
        repo.markCompleted(TENANT, ref);
        var byHash = repo.create(TENANT, "hh-1", "/p/hh-1.pdf", s.l2, false);
        Map<Long, Long> ids = s.env.su(ctx -> {
            Map<Long, Long> m = new LinkedHashMap<>();
            ctx.select(PDF_PIPELINE.PIPELINE_ID, PDF_PIPELINE.COLLECTION_ID).from(PDF_PIPELINE).where(PDF_PIPELINE.TENANT_ID.eq(TENANT))
                .fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(ids).containsEntry(created.pipelineId(), s.i1).containsEntry(byHash.pipelineId(), s.i2);
    }

    // -- the taxonomy ------------------------------------------------------------------------------------------------------------

    @Test
    void theTaxonomyWritersWriteByTheCollectionId() {
        theTaxonomyWritersWriteByTheCollectionIdOn(after());
    }

    private void theTaxonomyWritersWriteByTheCollectionIdOn(Side s) {
        var repo = new TaxonomyRepository(s.env.scope, (Gate3) () -> true);
        var centroids = new TaxonomyCentroidRepository(s.env.scope, (Gate3) () -> true);
        long topic = repo.insertTopic(TENANT, "s4w-topic", null, s.l1, 0, null, null);
        repo.recordDiscoverCount(TENANT, s.l1, 5, TS);
        centroids.upsertCentroids(TENANT, List.of(new CentroidRecord(s.l1, topic, new float[768], "label-1", 1)));
        Long topicCid = s.env.su(ctx -> ctx.select(TOPICS.COLLECTION_ID).from(TOPICS).where(TOPICS.ID.eq(topic)).fetchOne(TOPICS.COLLECTION_ID));
        Long metaCid = s.env.su(ctx -> ctx.select(TAXONOMY_META.COLLECTION_ID).from(TAXONOMY_META).where(TAXONOMY_META.TENANT_ID.eq(TENANT))
            .and(TAXONOMY_META.COLLECTION_ID.eq(s.i1)).fetchOne(TAXONOMY_META.COLLECTION_ID));
        Long centroidCid = s.env.su(ctx -> ctx.select(TAXONOMY_CENTROIDS.COLLECTION_ID).from(TAXONOMY_CENTROIDS).where(TAXONOMY_CENTROIDS.TENANT_ID.eq(TENANT))
            .and(TAXONOMY_CENTROIDS.TOPIC_ID.eq(topic)).fetchOne(TAXONOMY_CENTROIDS.COLLECTION_ID));
        assertThat(topicCid).isEqualTo(s.i1);
        assertThat(metaCid).isEqualTo(s.i1);
        assertThat(centroidCid).isEqualTo(s.i1);
    }

    // -- the catalog documents, the remap, the reembed jobs --------------------------------------------------------------------------

    @Test
    void theCatalogDocumentWritersWritePhysicalCollectionIdByTheIdAfterStep4() {
        catalogDocumentWrites(world, c1, c2, C1, C2, false, "9.2");
    }

    /** The same writers on a store that carries this release but has not reached step 4: the W-B trigger fills the name column from the id, so the rows stay correct. */
    @Test
    void theCatalogDocumentWritersAlsoFillTheNameWhileTheColumnExists() {
        catalogDocumentWrites(beforeStep4, b1, b2, B1, B2, true, "9.3");
    }

    private void catalogDocumentWrites(PostDropWriterEnv env, long id1, long id2, String label1, String label2, boolean nameColumnLive, String ns) {
        var repo = new CatalogRepository(env.scope, (Gate3) () -> true, LatchedRename.guard());
        Map<String, Object> one = new LinkedHashMap<>();
        one.put("tumbler", ns + ".1");
        one.put("title", "a document");
        one.put("physical_collection", label1);
        repo.upsertDocument(TENANT, one);
        Map<String, Object> again = new LinkedHashMap<>(one);
        again.put("physical_collection", label2);   // the conflict arm moves the document to the other collection
        repo.upsertDocument(TENANT, again);
        List<Map<String, Object>> batch = new java.util.ArrayList<>();
        for (int i = 2; i <= 3; i++) {
            Map<String, Object> d = new LinkedHashMap<>();
            d.put("tumbler", ns + "." + i);
            d.put("title", "imported " + i);
            d.put("physical_collection", label1);
            batch.add(d);
        }
        repo.importDocumentsBatch(TENANT, batch);
        repo.upsertOwner(TENANT, Map.of("tumbler_prefix", ns + "00", "name", "owner-" + ns, "owner_type", "repo"));
        String registered = repo.registerDocument(TENANT, ns + "00", Map.of("title", "registered", "content_type", "code", "source_uri", "file:///" + ns + "/r.md",
            "physical_collection", label1));
        Map<String, Long> ids = env.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT))
                .and(CATALOG_DOCUMENTS.TUMBLER.like(ns + ".%").or(CATALOG_DOCUMENTS.TUMBLER.eq(registered)))
                .fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(ids).containsEntry(ns + ".1", id2).containsEntry(ns + ".2", id1).containsEntry(ns + ".3", id1).containsEntry(registered, id1);
        if (nameColumnLive) {
            Map<String, String> names = env.su(ctx -> documentLabels(ctx, TENANT, null));
            assertThat(names).containsEntry(ns + ".1", label2).containsEntry(ns + ".2", label1).containsEntry(registered, label1);
        }
    }

    // -- the update verbs, the upsert that moves a document to no collection, the register-many and import verbs (E review C1, C2, I2) --------------------

    @Test
    void theCatalogDocumentUpdatesAndMovesWriteTheIdAfterStep4() {
        catalogDocumentUpdatesAndMoves(world, c1, c2, C1, C2, false, "9.4");
    }

    @Test
    void theCatalogDocumentUpdatesAndMovesWriteTheIdAndFillTheNameBeforeStep4() {
        catalogDocumentUpdatesAndMoves(beforeStep4, b1, b2, B1, B2, true, "9.5");
    }

    @Test
    void anUpsertThatMovesACollectedDocumentToNoCollectionKeepsTheRowValidAfterStep4() {
        movedToNoCollection(world, c1, C1, false, "9.6");
    }

    @Test
    void anUpsertThatMovesACollectedDocumentToNoCollectionLeavesTheNameBlankBeforeStep4() {
        movedToNoCollection(beforeStep4, b1, B1, true, "9.7");
    }

    private void catalogDocumentUpdatesAndMoves(PostDropWriterEnv env, long id1, long id2, String label1, String label2, boolean nameColumnLive, String ns) {
        var repo = new CatalogRepository(env.scope, (Gate3) () -> true, LatchedRename.guard());
        for (int i = 1; i <= 6; i++) {
            Map<String, Object> d = new LinkedHashMap<>();
            d.put("tumbler", ns + "." + i);
            d.put("title", "doc " + i);
            d.put("physical_collection", label1);
            repo.upsertDocument(TENANT, d);
        }
        // a move BY ID: the client sends physical_collection_id alone, and DocumentCollectionRef.normalize puts the label back into the map (critique of E, C1)
        assertThat(repo.updateDocument(TENANT, ns + ".5", Map.of("physical_collection_id", id2))).isEqualTo(1);
        Map<String, Object> m6 = new LinkedHashMap<>();
        m6.put("tumbler", ns + ".6");
        m6.put("physical_collection_id", id2);
        Map<String, Object> m6b = new LinkedHashMap<>();
        m6b.put("tumbler", ns + ".1");
        m6b.put("title", "kept with the batch");
        assertThat(repo.updateDocumentsMany(TENANT, List.of(m6, m6b))).containsExactly(1, 1);
        // updateDocument: a collection-moving update (the RDR-231 moveTarget path) and a plain one
        assertThat(repo.updateDocument(TENANT, ns + ".1", Map.of("physical_collection", label2))).isEqualTo(1);
        assertThat(repo.updateDocument(TENANT, ns + ".2", Map.of("title", "retitled"))).isEqualTo(1);
        // updateDocumentsMany: the moving update in a batch with another
        Map<String, Object> m3 = new LinkedHashMap<>();
        m3.put("tumbler", ns + ".3");
        m3.put("physical_collection", label2);
        Map<String, Object> m4 = new LinkedHashMap<>();
        m4.put("tumbler", ns + ".4");
        m4.put("title", "batch retitled");
        assertThat(repo.updateDocumentsMany(TENANT, List.of(m3, m4))).containsExactly(1, 1);
        Map<String, Long> ids = env.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT))
                .and(CATALOG_DOCUMENTS.TUMBLER.like(ns + ".%")).fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(ids).containsEntry(ns + ".1", id2).containsEntry(ns + ".2", id1).containsEntry(ns + ".3", id2).containsEntry(ns + ".4", id1)
            .containsEntry(ns + ".5", id2).containsEntry(ns + ".6", id2);
        if (nameColumnLive) {
            Map<String, String> names = env.su(ctx -> documentLabels(ctx, TENANT, ns + ".%"));
            assertThat(names).containsEntry(ns + ".1", label2).containsEntry(ns + ".2", label1).containsEntry(ns + ".3", label2).containsEntry(ns + ".4", label1)
                .containsEntry(ns + ".5", label2).containsEntry(ns + ".6", label2);
        }
    }

    /** Each upsert verb (upsertDocument, importDocumentsBatch, importDocument) on a document that holds a collection, re-sent with none: the id goes NULL and the name '' where it exists. */
    private void movedToNoCollection(PostDropWriterEnv env, long id1, String label1, boolean nameColumnLive, String ns) {
        var repo = new CatalogRepository(env.scope, (Gate3) () -> true, LatchedRename.guard());
        for (int i = 1; i <= 3; i++) {
            Map<String, Object> d = new LinkedHashMap<>();
            d.put("tumbler", ns + "." + i);
            d.put("title", "doc " + i);
            d.put("physical_collection", label1);
            repo.upsertDocument(TENANT, d);
        }
        Map<String, Object> none1 = new LinkedHashMap<>(Map.of("tumbler", ns + ".1", "title", "no collection 1"));
        repo.upsertDocument(TENANT, none1);
        repo.importDocumentsBatch(TENANT, List.of(new LinkedHashMap<>(Map.of("tumbler", ns + ".2", "title", "no collection 2"))));
        repo.importDocument(TENANT, new LinkedHashMap<>(Map.of("tumbler", ns + ".3", "title", "no collection 3")));
        Map<String, Long> ids = env.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT))
                .and(CATALOG_DOCUMENTS.TUMBLER.like(ns + ".%")).fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(ids).as("the three upsert arms moved their documents to no collection").hasSize(3).containsEntry(ns + ".1", null)
            .containsEntry(ns + ".2", null).containsEntry(ns + ".3", null);
        if (nameColumnLive) {
            Map<String, String> names = env.su(ctx -> documentLabels(ctx, TENANT, ns + ".%"));
            assertThat(names).containsEntry(ns + ".1", "").containsEntry(ns + ".2", "").containsEntry(ns + ".3", "");
        }
        assertThat(id1).as("non-vacuity: the documents held a collection first").isPositive();
    }

    @Test
    void theRegisterManyAndImportVerbsWriteTheCollectionIdAfterStep4() {
        registerManyAndImports(world, c1, c2, C1, C2, "9.8");
    }

    @Test
    void theRegisterManyAndImportVerbsWriteTheCollectionIdBeforeStep4() {
        registerManyAndImports(beforeStep4, b1, b2, B1, B2, "9.9");
    }

    private void registerManyAndImports(PostDropWriterEnv env, long id1, long id2, String label1, String label2, String ns) {
        var repo = new CatalogRepository(env.scope, (Gate3) () -> true, LatchedRename.guard());
        repo.upsertOwner(TENANT, Map.of("tumbler_prefix", ns + "00", "name", "many-" + ns, "owner_type", "repo"));
        List<Map<String, Object>> many = new java.util.ArrayList<>();
        for (int i = 1; i <= 2; i++) {
            many.add(new LinkedHashMap<>(Map.of("title", "many " + i, "content_type", "code", "source_uri", "file:///" + ns + "/m" + i + ".md", "physical_collection", label1)));
        }
        var outcomes = repo.registerDocumentManyWithOutcome(TENANT, ns + "00", many);
        assertThat(outcomes).hasSize(2);
        repo.importDocument(TENANT, new LinkedHashMap<>(Map.of("tumbler", ns + ".51", "title", "imported", "physical_collection", label1)));
        repo.importDocument(TENANT, new LinkedHashMap<>(Map.of("tumbler", ns + ".51", "title", "imported again", "physical_collection", label2)));   // the conflict arm moves it
        repo.importDocumentsBatch(TENANT, List.of(new LinkedHashMap<>(Map.of("tumbler", ns + ".52", "title", "batch", "physical_collection", label1))));
        repo.importDocumentsBatch(TENANT, List.of(new LinkedHashMap<>(Map.of("tumbler", ns + ".52", "title", "batch again", "physical_collection", label2))));   // and the batch's
        Map<String, Long> ids = env.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT))
                .and(CATALOG_DOCUMENTS.TUMBLER.like(ns + ".%").or(CATALOG_DOCUMENTS.TUMBLER.like(ns + "00.%"))).fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(ids).containsEntry(ns + ".51", id2).containsEntry(ns + ".52", id2);
        long registered = ids.entrySet().stream().filter(e -> e.getKey().startsWith(ns + "00.")).filter(e -> e.getValue() != null && e.getValue() == id1).count();
        assertThat(registered).as("the two register-many documents are on the collection's id").isEqualTo(2);
    }

    /**
     * A gate that starts unlatched and latches, as an engine's does (Main builds it from the boot latch and the completion check; {@code Gate3} is monotone). The keep expressions
     * and the id writes are run on a store that still has the name columns (POST2) on both sides of the flip, and after the latch on the store step 4 leaves (where an unlatched gate would
     * name a dropped column).
     */
    @Test
    void theWritersRunOnBothSidesOfAGateThatLatches() {
        var latched = new java.util.concurrent.atomic.AtomicBoolean(false);
        Gate3 flipping = latched::get;
        assertThat(flipping.holds()).as("non-vacuity: it starts unlatched").isFalse();
        var before = new CatalogRepository(beforeStep4.scope, flipping, LatchedRename.guard());
        String ns = "6.3";
        for (int i = 1; i <= 4; i++) {
            before.upsertDocument(TENANT, new LinkedHashMap<>(Map.of("tumbler", ns + "." + i, "title", "doc " + i, "physical_collection", B1)));
        }
        assertThat(before.setAlias(TENANT, ns + ".2", ns + ".1")).as("unlatched: the keep expression reads the name").isEqualTo(1);
        latched.set(true);
        assertThat(flipping.holds()).isTrue();
        assertThat(before.updateDocument(TENANT, ns + ".1", Map.of("physical_collection", B2))).as("latched: the id alone").isEqualTo(1);
        assertThat(before.deleteDocument(TENANT, ns + ".3")).as("latched: the keep expression keeps the id").isEqualTo(1);
        Map<String, Long> ids = beforeStep4.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT))
                .and(CATALOG_DOCUMENTS.TUMBLER.like(ns + ".%")).fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(ids).containsEntry(ns + ".1", b2).containsEntry(ns + ".2", b1).containsEntry(ns + ".3", b1);
        // after the step: the same gate, latched, on the store without the columns
        var after = new CatalogRepository(world.scope, flipping, LatchedRename.guard());
        after.upsertDocument(TENANT, new LinkedHashMap<>(Map.of("tumbler", "6.4.1", "title", "d", "physical_collection", C1)));
        assertThat(after.updateDocument(TENANT, "6.4.1", Map.of("physical_collection", C2))).isEqualTo(1);
        var topics = new TaxonomyRepository(world.scope, flipping);
        long topic = topics.insertTopic(TENANT, "real-gate-topic", null, C1, 0, null, null);
        Long topicCid = world.su(ctx -> ctx.select(TOPICS.COLLECTION_ID).from(TOPICS).where(TOPICS.ID.eq(topic)).fetchOne(TOPICS.COLLECTION_ID));
        assertThat(topicCid).isEqualTo(c1);
    }

    /**
     * nexus-8ps97's dedupe of a file that holds two aspect rows for one document (an install from before the unique index) must run when the target no longer has
     * {@code document_aspects.collection}: the file's rows are keyed by the file's collection id. A file from the store before step 4, with the duplicates, restores onto the
     * store after it, one row for the document (the keep rule: newer extracted_at, then the smaller source_path), never a unique violation that fails the restore.
     */
    @Test
    void aFileWithTwoAspectRowsForOneDocumentRestoresDeduplicatedAfterStep4() throws Exception {
        String src = "p41-s4w-dup-src";
        String token = beforeStep4.env.newTenant(src);
        beforeStep4.collection(src, B1);
        beforeStep4.su(ctx -> {
            ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, src).set(CATALOG_DOCUMENTS.TUMBLER, "8.1.1").set(CATALOG_DOCUMENTS.TITLE, "d").execute();
            long cid = dev.nexus.service.db.CollectionIds.require(ctx, src, B1);
            ctx.setSchema("nexus").execute();   // jOOQ renders an index name unqualified
            ctx.dropIndexIfExists(org.jooq.impl.DSL.name("idx_doc_aspects_id_doc_id_uq")).execute();   // the install the file comes from predates it
            aspectRow(ctx, src, cid, "/dup/a.md", java.time.OffsetDateTime.parse("2026-06-01T10:00:00Z"), "file:///dup/a.md", "8.1.1");
            aspectRow(ctx, src, cid, "/dup/b.md", java.time.OffsetDateTime.parse("2026-06-02T10:00:00Z"), "file:///dup/b.md", "8.1.1");
            return null;
        });
        var file = beforeStep4.env.export(token);
        beforeStep4.su(ctx -> {
            ctx.deleteFrom(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.TENANT_ID.eq(src)).execute();
            ctx.setSchema("nexus").execute();
            ctx.createUniqueIndexIfNotExists(org.jooq.impl.DSL.name("idx_doc_aspects_id_doc_id_uq")).on(DOCUMENT_ASPECTS, DOCUMENT_ASPECTS.TENANT_ID, DOCUMENT_ASPECTS.COLLECTION_ID,
                DOCUMENT_ASPECTS.DOC_ID).execute();
            return null;
        });
        assertThat(file.rows("document_aspects")).as("non-vacuity: the file holds both rows").isEqualTo(2);
        String dst = "p41-s4w-dup-dst";
        var end = world.env.restore(world.env.newTenant(dst), file);
        assertThat(end.path("status").asText()).as(end.toString()).isEqualTo("committed");
        List<String> paths = world.su(ctx -> ctx.select(DOCUMENT_ASPECTS.SOURCE_PATH).from(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.TENANT_ID.eq(dst)).fetch(DOCUMENT_ASPECTS.SOURCE_PATH));
        assertThat(paths).as("one row for the document: the newer one").containsExactly("/dup/b.md");
    }

    /**
     * Before step 4 (the store carries this release but the step-4 changesets have not run): every writer family writes its rows by id and the W-B trigger fills the name column
     * beside it, so the name and the id agree for every table a writer test covers.
     */
    @Test
    void everyWriterFamilyLeavesTheNameBesideTheIdBeforeStep4() throws Exception {
        Side s = before();
        theAspectWritersWriteByTheCollectionIdOn(s);
        theHighlightWritersWriteByTheCollectionIdOn(s);
        thePipelineWritersWriteByTheCollectionIdOn(s);
        theTaxonomyWritersWriteByTheCollectionIdOn(s);
        theRemapWriterWritesBothCollectionsByTheIdFamilyOn(s);
        theReembedJobWriterWritesBothCollectionsByTheIdFamilyOn(s);
        catalogDocumentWrites(beforeStep4, b1, b2, B1, B2, true, "9.3b");
        int checkedPairs = 0;
        for (String[] r : Rdr229CompleteStamps.checkRows()) {
            if (!r[4].equals("NAME_ID") || !List.of("document_aspects", "document_highlights", "pdf_pipeline", "topics", "taxonomy_meta", "taxonomy_centroids", "catalog_documents",
                    "chash_remap", "reembed_jobs").contains(r[0])) continue;
            String table = r[0], nameCol = r[1], idCol = r[2];
            var t = org.jooq.impl.DSL.table(org.jooq.impl.DSL.name("nexus", table)).as("x");
            var tenantCol = org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("x", "tenant_id"), String.class);
            var idField = org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("x", idCol), Long.class);
            var nameField = org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("x", nameCol), String.class);
            var registryName = org.jooq.impl.DSL.field(org.jooq.impl.DSL.select(CATALOG_COLLECTIONS.NAME).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenantCol)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(idField)));
            long rows = beforeStep4.su(ctx -> (long) ctx.fetchCount(t, tenantCol.eq(TENANT).and(idField.isNotNull())));
            long disagree = beforeStep4.su(ctx -> (long) ctx.fetchCount(t, tenantCol.eq(TENANT).and(idField.isNotNull())
                .and(org.jooq.impl.DSL.coalesce(nameField, "").ne(org.jooq.impl.DSL.coalesce(registryName, "")))));
            assertThat(rows).as("non-vacuity: %s.%s holds rows with an id", table, idCol).isPositive();
            assertThat(disagree).as("%s.%s agrees with %s", table, nameCol, idCol).isZero();
            checkedPairs++;
        }
        assertThat(checkedPairs).as("the NAME_ID pairs of the nine tables with a writer test (catalog_documents, chash_remap and reembed_jobs have two or one)").isGreaterThanOrEqualTo(9);
    }

    /**
     * POST /v1/catalog/update and update_many on the store step 4 leaves, a move by {@code physical_collection_id} alone: 200, the row on the new id, and a batch whose one item moves
     * does not fail (a 42703 on one statement would fail the whole batch).
     */
    @Test
    void theUpdateRoutesMoveADocumentByIdAfterStep4() throws Exception {
        String tenant = "p41-s4w-http";
        String token = world.env.newTenant(tenant);
        long h1 = world.collection(tenant, C1);
        long h2 = world.collection(tenant, C2);
        world.su(ctx -> {
            for (int i = 1; i <= 4; i++) {
                ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, tenant).set(CATALOG_DOCUMENTS.TUMBLER, "4.1." + i)
                    .set(CATALOG_DOCUMENTS.TITLE, "doc " + i).set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, h1).execute();
            }
            return null;
        });
        var one = world.env.callJson("POST", "/v1/catalog/update", token, "{\"tumbler\":\"4.1.1\",\"physical_collection_id\":" + h2 + "}");
        assertThat(one.statusCode()).as(one.body()).isEqualTo(200);
        assertThat(one.body()).contains("\"updated\":1");
        var many = world.env.callJson("POST", "/v1/catalog/update_many", token, "{\"updates\":[{\"tumbler\":\"4.1.2\",\"physical_collection_id\":" + h2
            + "},{\"tumbler\":\"4.1.3\",\"title\":\"retitled\"},{\"tumbler\":\"4.1.4\",\"physical_collection\":\"" + C2 + "\"}]}");
        assertThat(many.statusCode()).as(many.body()).isEqualTo(200);
        assertThat(many.body()).contains("[1,1,1]");
        Map<String, Long> ids = world.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TENANT_ID.eq(tenant))
                .fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(ids).containsEntry("4.1.1", h2).containsEntry("4.1.2", h2).containsEntry("4.1.3", h1).containsEntry("4.1.4", h2);
    }

    @Test
    void theRemapWriterWritesBothCollectionsByTheId() {
        theRemapWriterWritesBothCollectionsByTheIdFamilyOn(after());
    }

    private void theRemapWriterWritesBothCollectionsByTheIdFamilyOn(Side s) {
        var repo = new RemapRepository(s.env.scope, (Gate3) () -> true);
        assertThat(repo.recordBatch(TENANT, List.of(new RemapRepository.RemapEntry(s.l1, "old-1", hex("new-1"), s.l2, "test")))).isEqualTo(1);
        var row = s.env.su(ctx -> ctx.select(CHASH_REMAP.SOURCE_COLLECTION_ID, CHASH_REMAP.TARGET_COLLECTION_ID).from(CHASH_REMAP)
            .where(CHASH_REMAP.TENANT_ID.eq(TENANT)).and(CHASH_REMAP.OLD_ID.eq("old-1")).fetchOne());
        assertThat(row.value1()).isEqualTo(s.i1);
        assertThat(row.value2()).isEqualTo(s.i2);
    }

    @Test
    void theReembedJobWriterWritesBothCollectionsByTheId() {
        theReembedJobWriterWritesBothCollectionsByTheIdFamilyOn(after());
    }

    private void theReembedJobWriterWritesBothCollectionsByTheIdFamilyOn(Side s) {
        var repo = new ReembedJobRepository(s.env.scope, (Gate3) () -> true);
        var job = repo.start(TENANT, s.l1, s.l2, null, false, false);
        var row = s.env.su(ctx -> ctx.select(REEMBED_JOBS.SOURCE_COLLECTION_ID, REEMBED_JOBS.TARGET_COLLECTION_ID).from(REEMBED_JOBS)
            .where(REEMBED_JOBS.TENANT_ID.eq(TENANT)).and(REEMBED_JOBS.JOB_ID.eq(job.jobId())).fetchOne());
        assertThat(row.value1()).isEqualTo(s.i1);
        assertThat(row.value2()).isEqualTo(s.i2);
        int registryRows = s.env.su(ctx -> ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)));
        assertThat(registryRows).as("non-vacuity: the registry rows are there").isEqualTo(2);
    }

    // -- the document move, the keep expressions, the import load ---------------------------------------------------------------

    /**
     * RDR-254's document move after step 4: S moves onto a URI T holds, so T is absorbed into S and S's aspect rows follow (moveAspects) and T's highlights row is
     * re-keyed to S (rekeyHighlights). Rows seeded by id alone, the writers under test being CatalogMoves'.
     */
    @Test
    void theDocumentMoveMovesAspectsAndRekeysHighlightsByTheCollectionId() {
        var repo = new CatalogRepository(world.scope, (Gate3) () -> true, LatchedRename.guard());
        repo.upsertOwner(TENANT, Map.of("tumbler_prefix", "5.1", "name", "curator-s4w", "owner_type", "curator"));
        for (int i = 1; i <= 2; i++) {
            Map<String, Object> d = new LinkedHashMap<>();
            d.put("tumbler", "5.1." + i);
            d.put("title", "doc " + i);
            d.put("physical_collection", C1);
            d.put("source_uri", i == 1 ? "file:///s/old.md" : "file:///t/new.md");
            d.put("file_path", i == 1 ? "/s/old.md" : "/t/new.md");
            d.put("content_type", "knowledge");
            repo.upsertDocument(TENANT, d);
        }
        world.su(ctx -> {
            aspectRow(ctx, TENANT, c1, "/s/old.md", java.time.OffsetDateTime.now(), "file:///s/old.md", "5.1.1");
            highlightRow(ctx, TENANT, "5.1.2", "file:///t/new.md", c1);
            return null;
        });
        new dev.nexus.service.db.CatalogMoves(repo).moveDocument(TENANT, "5.1.1", "file:///t/new.md", "/t/new.md", false);
        Map<String, Long> aspectIds = world.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(DOCUMENT_ASPECTS.SOURCE_URI, DOCUMENT_ASPECTS.COLLECTION_ID).from(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT))
                .and(DOCUMENT_ASPECTS.DOC_ID.eq("5.1.1")).fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(aspectIds).as("S's aspect row follows the move, on its own collection id").containsEntry("file:///t/new.md", c1);
        Map<String, Long> highlightIds = world.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(DOCUMENT_HIGHLIGHTS.DOC_ID, DOCUMENT_HIGHLIGHTS.COLLECTION_ID).from(DOCUMENT_HIGHLIGHTS).where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT))
                .and(DOCUMENT_HIGHLIGHTS.DOC_ID.in("5.1.1", "5.1.2")).fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(highlightIds).as("T's highlights row is re-keyed to S, on the collection id").containsEntry("5.1.1", c1);
    }

    /** The CatalogIdStamps.keepDocumentId(gate3) UPDATEs through their public callers: the trash, the alias, the index-run stamp. */
    @Test
    void theKeepDocumentIdUpdatesRunAfterStep4() {
        var repo = new CatalogRepository(world.scope, (Gate3) () -> true, LatchedRename.guard());
        for (int i = 1; i <= 3; i++) {
            Map<String, Object> d = new LinkedHashMap<>();
            d.put("tumbler", "6.1." + i);
            d.put("title", "doc " + i);
            d.put("physical_collection", C1);
            repo.upsertDocument(TENANT, d);
        }
        assertThat(repo.setAlias(TENANT, "6.1.2", "6.1.1")).isEqualTo(1);
        repo.beginIndexRun(TENANT, "6.1.1", "hash-1", "run-1", C1);
        assertThat(repo.deleteDocument(TENANT, "6.1.3")).isEqualTo(1);
        Map<String, Long> ids = world.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT))
                .and(CATALOG_DOCUMENTS.TUMBLER.like("6.1.%")).fetch().forEach(r -> m.put(r.value1(), r.value2()));
            return m;
        });
        assertThat(ids).as("each updated row keeps its collection id").containsEntry("6.1.1", c1).containsEntry("6.1.2", c1).containsEntry("6.1.3", c1);
    }

    /**
     * The tenant import load (TenantImportLoad's generic INSERT ... SELECT from the stage) into the store step 4 leaves: a tenant's aspects and highlights, written by id
     * (the seed is typed, by id), export from it and restore into a second tenant of the same store.
     */
    @Test
    void theImportLoadOfAspectsAndHighlightsMapsTheCollectionIdAfterStep4() throws Exception {
        String src = "p41-s4w-imp-src";
        String token = world.env.newTenant(src);
        long srcColl = world.collection(src, C1);
        world.su(ctx -> {
            ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, src).set(CATALOG_DOCUMENTS.TUMBLER, "7.1.1").set(CATALOG_DOCUMENTS.TITLE, "d").execute();
            aspectRow(ctx, src, srcColl, "/i/a.md", java.time.OffsetDateTime.now(), "file:///i/a.md", "7.1.1");
            highlightRow(ctx, src, "7.1.1", "file:///i/a.md", srcColl);
            return null;
        });
        var file = world.env.export(token);
        String dst = "p41-s4w-imp-dst";
        var end = world.env.restore(world.env.newTenant(dst), file);
        assertThat(end.path("status").asText()).as(end.toString()).isEqualTo("committed");
        long dstColl = world.su(ctx -> dev.nexus.service.db.CollectionIds.require(ctx, dst, C1));
        Long aspectCid = world.su(ctx -> ctx.select(DOCUMENT_ASPECTS.COLLECTION_ID).from(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.TENANT_ID.eq(dst))
            .fetchOne(DOCUMENT_ASPECTS.COLLECTION_ID));
        Long highlightCid = world.su(ctx -> ctx.select(DOCUMENT_HIGHLIGHTS.COLLECTION_ID).from(DOCUMENT_HIGHLIGHTS).where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(dst))
            .fetchOne(DOCUMENT_HIGHLIGHTS.COLLECTION_ID));
        assertThat(aspectCid).as("the aspect row is on the restored registry row's id").isEqualTo(dstColl);
        assertThat(highlightCid).as("the highlights row is on the restored registry row's id").isEqualTo(dstColl);
    }

    /** One aspect row by id alone (typed; the generated table names the head schema's columns, and only the ones set here are written). */
    private static void aspectRow(org.jooq.DSLContext ctx, String tenant, long collectionId, String path, java.time.OffsetDateTime extractedAt, String uri, String docId) {
        ctx.insertInto(DOCUMENT_ASPECTS).set(DOCUMENT_ASPECTS.TENANT_ID, tenant).set(DOCUMENT_ASPECTS.COLLECTION_ID, collectionId).set(DOCUMENT_ASPECTS.SOURCE_PATH, path)
            .set(DOCUMENT_ASPECTS.EXTRACTED_AT, extractedAt).set(DOCUMENT_ASPECTS.MODEL_VERSION, "v1").set(DOCUMENT_ASPECTS.EXTRACTOR_NAME, "ex")
            .set(DOCUMENT_ASPECTS.SOURCE_URI, uri).set(DOCUMENT_ASPECTS.DOC_ID, docId).execute();
    }

    /** One highlights row by id alone. */
    private static void highlightRow(org.jooq.DSLContext ctx, String tenant, String docId, String uri, long collectionId) {
        ctx.insertInto(DOCUMENT_HIGHLIGHTS).set(DOCUMENT_HIGHLIGHTS.TENANT_ID, tenant).set(DOCUMENT_HIGHLIGHTS.DOC_ID, docId).set(DOCUMENT_HIGHLIGHTS.SOURCE_URI, uri)
            .set(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, collectionId).set(DOCUMENT_HIGHLIGHTS.INGESTED_AT, java.time.OffsetDateTime.now()).set(DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD, "hl")
            .set(DOCUMENT_HIGHLIGHTS.MENTIONS_MD, "").execute();
    }

    /** The label column of the catalog documents of {@code tenant} whose tumbler matches {@code like} (null: all), by tumbler: the W-B trigger's name beside the id, before step 4. */
    private static Map<String, String> documentLabels(org.jooq.DSLContext ctx, String tenant, String like) {
        Map<String, String> m = new LinkedHashMap<>();
        var q = CATALOG_DOCUMENTS.TENANT_ID.eq(tenant);
        ctx.select(CATALOG_DOCUMENTS.TUMBLER, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION).from(CATALOG_DOCUMENTS)
            .where(like == null ? q : q.and(CATALOG_DOCUMENTS.TUMBLER.like(like))).fetch().forEach(r -> m.put(r.value1(), r.value2()));
        return m;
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
