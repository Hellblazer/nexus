// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.Rdr229PostDropReadStore;
import dev.nexus.service.datamove.Gate3;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_HIGHLIGHTS;
import static dev.nexus.service.jooq.nexus.Tables.PDF_PIPELINE;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35), the aspect, highlight and pipeline WRITES: each write path runs on the pre-drop schema, on the schema
 * after P4.1 step 2 and on the schema after step 5 ({@link Rdr229PostDropReadStore}), under {@code Gate3.never()} and under a latched
 * gate, and must leave the row with the collection's registry id and (while the column exists) its name, which the W-B trigger fills from
 * the id. A writer that names the name column, or the {@code COALESCE(id, id-of-name)} expression of the pre-latch arm, fails 42703 on
 * step 5's schema, where {@code document_aspects.collection}, {@code document_highlights.collection} and {@code pdf_pipeline.collection}
 * are gone.
 *
 * <p>The phases run in order on one store (the store is shaped in place, never back); every row a phase writes carries the phase's and the
 * gate's label in its path, so a later phase never reads an earlier one's. Assertions are on the rows written: the id column, the label
 * the repository reads back, and where the column exists the stored name read untyped.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41A3bAspectPipelineWritesTest {

    private static final String TENANT = "p41-a3b";
    private static final String C1 = "knowledge__p41a3b-1__bge-base-en-v15-768__v1";
    private static final String C2 = "knowledge__p41a3b-2__bge-base-en-v15-768__v1";
    private static final List<String> PHASES = List.of("pre", "post2", "post5");
    private static final List<String> GATES = List.of("never", "latched");

    private Rdr229PostDropReadStore store;
    private long c1Id;
    private final Map<String, Long> ids = new LinkedHashMap<>();

    @BeforeAll
    void bootAndSeed() throws Exception {
        store = Rdr229PostDropReadStore.boot();
        store.su(ctx -> {
            PgContainerHelper.insertCollection(ctx, TENANT, C1);
            PgContainerHelper.insertCollection(ctx, TENANT, C2);
            PgContainerHelper.insertCollection(ctx, TENANT, "");   // a no-collection highlight names the registry's '' row (the id of '' resolves to NULL)
            for (String p : PHASES) {
                for (String g : GATES) {
                    PgContainerHelper.insertCollection(ctx, TENANT, renameOld(p, g));
                    PgContainerHelper.insertCollection(ctx, TENANT, renameNew(p, g));
                    for (int n = 0; n < 12; n++) {
                        PgContainerHelper.insertCatalogDocument(ctx, TENANT, doc(p, g, n));
                    }
                }
            }
            return null;
        });
        for (String c : allCollections()) {
            ids.put(c, store.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(c)).fetchOne(0, Long.class)));
        }
        c1Id = ids.get(C1);
    }

    @AfterAll
    void stop() {
        if (store != null) store.close();
    }

    // ── the phases, in order ────────────────────────────────────────────────────

    @Test @Order(1)
    void preDrop_aspectWrites() throws Exception { aspectWrites("pre"); }

    @Test @Order(2)
    void preDrop_highlightWrites() throws Exception { highlightWrites("pre"); }

    @Test @Order(3)
    void preDrop_pipelineWrites() throws Exception { pipelineWrites("pre"); }

    @Test @Order(4)
    void preDrop_renames() throws Exception { renames("pre"); }

    @Test @Order(10)
    void shapeToStep2() throws Exception { store.toPost2(); }

    @Test @Order(11)
    void step2_aspectWrites() throws Exception { aspectWrites("post2"); }

    @Test @Order(12)
    void step2_highlightWrites() throws Exception { highlightWrites("post2"); }

    @Test @Order(13)
    void step2_pipelineWrites() throws Exception { pipelineWrites("post2"); }

    @Test @Order(14)
    void step2_renames() throws Exception { renames("post2"); }

    @Test @Order(20)
    void shapeToStep5() throws Exception { store.toPost5KeepingRegistryText(); }

    @Test @Order(21)
    void step5_aspectWrites() throws Exception { aspectWrites("post5"); }

    @Test @Order(22)
    void step5_highlightWrites() throws Exception { highlightWrites("post5"); }

    @Test @Order(23)
    void step5_pipelineWrites() throws Exception { pipelineWrites("post5"); }

    // no step5 renames: on POST5 a rename first reads reembed_jobs.source_collection (CatalogRepository.refuseUnderReembedJob, outside these
    // five files), which that fixture has dropped; the rename statements' id-only shape is proved on pre-drop and POST2

    // ── aspects ─────────────────────────────────────────────────────────────────

    private void aspectWrites(String phase) throws Exception {
        for (String g : GATES) {
            var repo = new AspectRepository(scope(), gate(g));
            String s = phase + "-" + g;
            // the live upsert, then its conflict branch
            repo.upsertAspect(TENANT, aspect(C1, "up-" + s, doc(phase, g, 0), "first"));
            assertAspectRow(phase, "up-" + s, C1, "first");
            repo.upsertAspect(TENANT, aspect(C1, "up-" + s, doc(phase, g, 0), "second"));
            assertAspectRow(phase, "up-" + s, C1, "second");
            assertThat(aspectCount("up-" + s)).as("one row after the conflict branch").isEqualTo(1);
            // the import verbs
            assertThat(repo.importAspect(TENANT, aspect(C2, "imp-" + s, doc(phase, g, 1), "imported"))).isEqualTo(1);
            assertAspectRow(phase, "imp-" + s, C2, "imported");
            assertThat(repo.importAspect(TENANT, aspect(C2, "imp-" + s, doc(phase, g, 1), "imported again"))).isEqualTo(1);
            assertAspectRow(phase, "imp-" + s, C2, "imported again");
            List<Map<String, Object>> batch = List.of(
                aspect(C1, "bat1-" + s, doc(phase, g, 2), "b1"), aspect(C2, "bat2-" + s, doc(phase, g, 3), "b2"));
            assertThat(repo.importAspectsBatch(TENANT, batch)).isEqualTo(2);
            assertAspectRow(phase, "bat1-" + s, C1, "b1");
            assertAspectRow(phase, "bat2-" + s, C2, "b2");
            assertThat(repo.importAspectsBatch(TENANT, batch)).as("the conflict branch of the batch").isEqualTo(2);
            assertThat(aspectCount("bat1-" + s)).isEqualTo(1);
            // the UPDATEs that name no collection
            assertThat(repo.setSalientSentencesByKey(TENANT, C1, "up-" + s, "[\"key\"]")).isEqualTo(1);
            assertThat(repo.getSalientSentences(TENANT, doc(phase, g, 0))).contains("key");
            assertThat(repo.setSalientSentences(TENANT, doc(phase, g, 1), "[\"doc\"]")).isEqualTo(1);
            assertThat(repo.getSalientSentences(TENANT, doc(phase, g, 1))).contains("doc");
            assertAspectRow(phase, "up-" + s, C1, "second");
            assertAspectRow(phase, "imp-" + s, C2, "imported again");
        }
    }

    private void assertAspectRow(String phase, String path, String collection, String problem) throws Exception {
        var row = store.su(ctx -> ctx.select(DOCUMENT_ASPECTS.COLLECTION_ID, DOCUMENT_ASPECTS.PROBLEM_FORMULATION).from(DOCUMENT_ASPECTS)
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_ASPECTS.SOURCE_PATH.eq(path)).fetchOne());
        assertThat(row).as("the row written at " + path).isNotNull();
        assertThat(row.value1()).as("collection_id of " + path).isEqualTo(ids.get(collection));
        assertThat(row.value2()).isEqualTo(problem);
        if (!"post5".equals(phase)) {
            String name = store.su(ctx -> ctx.select(DSL.field(DSL.name("collection"), String.class)).from(DOCUMENT_ASPECTS)
                .where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_ASPECTS.SOURCE_PATH.eq(path)).fetchOne(0, String.class));
            assertThat(name).as("the W-B trigger fills the name from the id while the column exists").isEqualTo(collection);
        }
    }

    private int aspectCount(String path) throws Exception {
        return store.<Integer>su(ctx -> ctx.fetchCount(DOCUMENT_ASPECTS, DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT).and(DOCUMENT_ASPECTS.SOURCE_PATH.eq(path))));
    }

    // ── highlights ──────────────────────────────────────────────────────────────

    private void highlightWrites(String phase) throws Exception {
        for (String g : GATES) {
            var repo = new AspectRepository(scope(), gate(g));
            String s = phase + "-" + g;
            String d0 = doc(phase, g, 4), d1 = doc(phase, g, 5), d2 = doc(phase, g, 6), d3 = doc(phase, g, 7);
            assertThat(repo.upsertHighlight(TENANT, highlight(d0, C1, "nx://hl/" + s + "/0", "first"))).isTrue();
            assertHighlightRow(phase, d0, C1, "first");
            assertThat(repo.upsertHighlight(TENANT, highlight(d0, C2, "nx://hl/" + s + "/0", "second"))).as("the conflict branch re-homes it").isTrue();
            assertHighlightRow(phase, d0, C2, "second");
            assertThat(repo.importHighlight(TENANT, highlight(d1, C1, "nx://hl/" + s + "/1", "imported"))).isEqualTo(1);
            assertHighlightRow(phase, d1, C1, "imported");
            assertThat(repo.importHighlight(TENANT, highlight(d1, C2, "nx://hl/" + s + "/1", "imported again"))).isEqualTo(1);
            assertHighlightRow(phase, d1, C2, "imported again");
            assertThat(repo.importHighlightsBatch(TENANT, List.of(
                highlight(d2, C1, "nx://hl/" + s + "/2", "b2"), highlight(d3, C2, "nx://hl/" + s + "/3", "b3")))).isEqualTo(2);
            assertHighlightRow(phase, d2, C1, "b2");
            assertHighlightRow(phase, d3, C2, "b3");
            assertThat(repo.importHighlightsBatch(TENANT, List.of(highlight(d2, C2, "nx://hl/" + s + "/2", "b2 again")))).isEqualTo(1);
            assertHighlightRow(phase, d2, C2, "b2 again");
            assertThat(repo.deleteHighlight(TENANT, d3)).as("the highlight's collection is read by id").isTrue();
            noCollectionHighlights(phase, g, repo, s);
        }
    }

    /**
     * A highlight with no collection has no id for the W-B trigger to fill the name from. While document_highlights.collection exists (NOT NULL,
     * hygiene-001) the writer names it '' itself, a constant, which the name/id CHECK accepts with a NULL id; once the column is dropped the row is
     * the id alone. Rows are read back by their typed id and, where the column exists, the untyped name.
     */
    private void noCollectionHighlights(String phase, String g, AspectRepository repo, String s) throws Exception {
        String d8 = doc(phase, g, 8), d9 = doc(phase, g, 9), d10 = doc(phase, g, 10), d11 = doc(phase, g, 11);
        var none = highlight(d8, null, "nx://hl/" + s + "/8", "no collection");
        none.remove("collection");
        assertThat(repo.upsertHighlight(TENANT, none)).isTrue();
        assertBlankHighlight(phase, d8, "no collection");
        assertThat(repo.importHighlight(TENANT, highlight(d9, "", "nx://hl/" + s + "/9", "blank import"))).isEqualTo(1);
        assertBlankHighlight(phase, d9, "blank import");
        assertThat(repo.importHighlightsBatch(TENANT, List.of(highlight(d10, "", "nx://hl/" + s + "/10", "blank batch"),
            highlight(d11, C1, "nx://hl/" + s + "/11", "real batch")))).isEqualTo(2);
        assertBlankHighlight(phase, d10, "blank batch");
        assertHighlightRow(phase, d11, C1, "real batch");
        // the re-home into a blank collection, and out of it again
        assertThat(repo.upsertHighlight(TENANT, highlight(d11, "", "nx://hl/" + s + "/11", "re-homed blank"))).isTrue();
        assertBlankHighlight(phase, d11, "re-homed blank");
        assertThat(repo.upsertHighlight(TENANT, highlight(d11, C2, "nx://hl/" + s + "/11", "re-homed out"))).isTrue();
        assertHighlightRow(phase, d11, C2, "re-homed out");
    }

    private void assertBlankHighlight(String phase, String docId, String highlights) throws Exception {
        var row = store.su(ctx -> ctx.select(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD).from(DOCUMENT_HIGHLIGHTS)
            .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId)).fetchOne());
        assertThat(row).as("the no-collection highlight of " + docId).isNotNull();
        assertThat(row.value1()).as("collection_id of " + docId).isNull();
        assertThat(row.value2()).isEqualTo(highlights);
        if (!"post5".equals(phase)) {
            String name = store.su(ctx -> ctx.select(DSL.field(DSL.name("collection"), String.class)).from(DOCUMENT_HIGHLIGHTS)
                .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId)).fetchOne(0, String.class));
            assertThat(name).as("the writer names the unset collection '' itself while the column exists").isEqualTo("");
        }
    }

    @Test @Order(5)
    void preDrop_theNameIdCheckAcceptsEmptyNameWithNullId() throws Exception {
        String def = store.su(ctx -> ctx.select(DSL.function("pg_get_constraintdef", String.class, DSL.field(DSL.name("oid"), Long.class)))
            .from(DSL.table(DSL.name("pg_catalog", "pg_constraint")))
            .where(DSL.field(DSL.name("conname"), String.class).eq("document_highlights_collection_id_check")).fetchOne(0, String.class));
        System.out.println("document_highlights_collection_id_check = " + def);
        assertThat(def).contains("NULLIF").contains("collection_id IS NULL");
    }

    private void assertHighlightRow(String phase, String docId, String collection, String highlights) throws Exception {
        var row = store.su(ctx -> ctx.select(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD).from(DOCUMENT_HIGHLIGHTS)
            .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId)).fetchOne());
        assertThat(row).as("the highlight of " + docId).isNotNull();
        assertThat(row.value1()).as("collection_id of " + docId).isEqualTo(ids.get(collection));
        assertThat(row.value2()).isEqualTo(highlights);
        if (!"post5".equals(phase)) {
            String name = store.su(ctx -> ctx.select(DSL.field(DSL.name("collection"), String.class)).from(DOCUMENT_HIGHLIGHTS)
                .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId)).fetchOne(0, String.class));
            assertThat(name).as("the W-B trigger fills (or re-fills, when the id moved) the name from the id").isEqualTo(collection);
        }
    }

    // ── pdf_pipeline ────────────────────────────────────────────────────────────

    private void pipelineWrites(String phase) throws Exception {
        for (String g : GATES) {
            var repo = new PipelineRepository(scope(), gate(g));
            String s = phase + "-" + g;
            String hash = "h-" + s;
            String path = "/p/" + s + ".pdf";
            var ref = PipelineRepository.PipelineRef.byDocument(hash, C1, path);
            var created = repo.create(TENANT, hash, path, C1, true);
            assertThat(created.status()).isEqualTo("created");
            assertPipelineRow(phase, created.pipelineId(), C1, "running");
            repo.updateProgress(TENANT, ref, Map.of("pages_extracted", 3));
            assertPipelineRow(phase, created.pipelineId(), C1, "running");
            repo.storeExtractionMeta(TENANT, ref, "{}");
            repo.markFailed(TENANT, ref, "boom");
            assertPipelineRow(phase, created.pipelineId(), C1, "failed");
            assertThat(repo.create(TENANT, hash, path, C1, true).status()).as("a takeover of the failed run").isEqualTo("resuming");
            assertPipelineRow(phase, created.pipelineId(), C1, "resuming");
            repo.resetUploaded(TENANT, ref);
            repo.clearOrphanWal(TENANT, ref);
            repo.markCompleted(TENANT, ref);
            assertPipelineRow(phase, created.pipelineId(), C1, "completed");
            assertThat(repo.create(TENANT, hash, path, C1, true).status()).as("the leftover reset of a completed run").isEqualTo("created");
            assertPipelineRow(phase, created.pipelineId(), C1, "running");
            // a by-hash row keyed another way
            var hashRef = PipelineRepository.PipelineRef.byHash("hh-" + s);
            var byHash = repo.create(TENANT, "hh-" + s, "/p/hh-" + s + ".pdf", C2, false);
            assertPipelineRow(phase, byHash.pipelineId(), C2, "running");
            assertThat(repo.get(TENANT, hashRef)).containsEntry("collection", C2);
        }
    }

    private void assertPipelineRow(String phase, long pipelineId, String collection, String status) throws Exception {
        var row = store.su(ctx -> ctx.select(PDF_PIPELINE.COLLECTION_ID, PDF_PIPELINE.STATUS).from(PDF_PIPELINE)
            .where(PDF_PIPELINE.TENANT_ID.eq(TENANT)).and(PDF_PIPELINE.PIPELINE_ID.eq(pipelineId)).fetchOne());
        assertThat(row).as("pipeline " + pipelineId).isNotNull();
        assertThat(row.value1()).as("collection_id of pipeline " + pipelineId).isEqualTo(ids.get(collection));
        assertThat(row.value2()).isEqualTo(status);
        if (!"post5".equals(phase)) {
            String name = store.su(ctx -> ctx.select(DSL.field(DSL.name("collection"), String.class)).from(PDF_PIPELINE)
                .where(PDF_PIPELINE.TENANT_ID.eq(TENANT)).and(PDF_PIPELINE.PIPELINE_ID.eq(pipelineId)).fetchOne(0, String.class));
            assertThat(name).as("the W-B trigger fills the name from the id while the column exists").isEqualTo(collection);
        }
    }

    // ── the name-path renames ───────────────────────────────────────────────────

    private void renames(String phase) throws Exception {
        for (String g : GATES) {
            var repo = new AspectRepository(scope(), gate(g));
            String s = phase + "-" + g;
            String oldC = renameOld(phase, g), newC = renameNew(phase, g);
            repo.upsertAspect(TENANT, aspect(oldC, "mv-a-" + s, doc(phase, g, 0), "moves"));
            repo.upsertAspect(TENANT, aspect(oldC, "mv-b-" + s, doc(phase, g, 1), "moves too"));
            repo.upsertAspect(TENANT, aspect(newC, "mv-a-" + s, doc(phase, g, 2), "collides on the path; the source side wins"));
            assertThat(repo.upsertHighlight(TENANT, highlight(doc(phase, g, 4), oldC, "nx://mv/" + s, "hl moves"))).isTrue();

            repo.renameAspectCollection(TENANT, oldC, newC);
            repo.renameHighlightsCollection(TENANT, oldC, newC);

            assertAspectRow(phase, "mv-a-" + s, newC, "moves");
            assertAspectRow(phase, "mv-b-" + s, newC, "moves too");
            assertThat(aspectCount("mv-a-" + s)).as("the new side's same-path row is gone").isEqualTo(1);
            assertHighlightRow(phase, doc(phase, g, 4), newC, "hl moves");
            assertThat(new AspectRepository(scope(), gate(g)).listByCollection(TENANT, oldC, 0, 0)).isEmpty();
        }
    }

    // ── helpers ─────────────────────────────────────────────────────────────────

    private static Gate3 gate(String g) {
        return "latched".equals(g) ? () -> true : Gate3.never();
    }

    private TenantScope scope() {
        return new TenantScope(store.servicePool());
    }

    private static String doc(String phase, String g, int n) {
        return "8." + (PHASES.indexOf(phase) * 2 + GATES.indexOf(g) + 1) + "." + (n + 1);
    }

    private static String renameOld(String phase, String g) {
        return "knowledge__p41a3b-" + phase + g + "-old__bge-base-en-v15-768__v1";
    }

    private static String renameNew(String phase, String g) {
        return "knowledge__p41a3b-" + phase + g + "-new__bge-base-en-v15-768__v1";
    }

    private static List<String> allCollections() {
        List<String> out = new ArrayList<>(List.of(C1, C2));
        for (String p : PHASES) {
            for (String g : GATES) {
                out.add(renameOld(p, g));
                out.add(renameNew(p, g));
            }
        }
        return out;
    }

    private static Map<String, Object> aspect(String collection, String path, String docId, String problem) {
        Map<String, Object> b = new LinkedHashMap<>();
        b.put("collection", collection);
        b.put("source_path", path);
        b.put("doc_id", docId);
        b.put("problem_formulation", problem);
        b.put("confidence", 0.9);
        b.put("extracted_at", "2026-06-01T10:00:00.000000Z");
        b.put("model_version", "v1");
        b.put("extractor_name", "ex");
        return b;
    }

    private static Map<String, Object> highlight(String docId, String collection, String sourceUri, String highlights) {
        Map<String, Object> b = new LinkedHashMap<>();
        b.put("doc_id", docId);
        b.put("collection", collection);
        b.put("source_uri", sourceUri);
        b.put("ingested_at", "2026-06-01T10:00:00.000000Z");
        b.put("highlights_md", highlights);
        b.put("mentions_md", "");
        return b;
    }
}
