// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.Rdr229PostDropReadStore;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_HIGHLIGHTS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35), the guards the writers' happy-path test ({@link Rdr229P41A3bAspectPipelineWritesTest}) does not reach:
 * <ul>
 *   <li>the two renames move rows by the collection id, not by the name column (a row whose stored name differs from its id's label still
 *       moves with the id; a row that bears the old name but another id stays);</li>
 *   <li>a highlight batch that mixes rows with no collection and rows with one, written twice, on the pre-drop schema (the name column is NOT
 *       NULL, so the batch carries it) and on the schema after P4.1 step 5 (it does not);</li>
 *   <li>an aspect with no collection is refused as a client error by each writer, never reaching the NOT NULL name column (23502 is a 500).</li>
 * </ul>
 * The phases run in order on one store, shaped in place: pre-drop, then step 2 (the aspect, highlight and pipeline name columns still exist),
 * then step 5.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41A3bWriterGuardsTest {

    private static final String TENANT = "p41-a3b-guards";
    private static final String C1 = "knowledge__p41a3bg-1__bge-base-en-v15-768__v1";
    private static final String C2 = "knowledge__p41a3bg-2__bge-base-en-v15-768__v1";
    private static final List<String> PHASES = List.of("pre", "post2", "post5");
    private static final Field<String> NAME = DSL.field(DSL.name("collection"), String.class);

    private Rdr229PostDropReadStore store;
    private final Map<String, Long> ids = new LinkedHashMap<>();

    @BeforeAll
    void bootAndSeed() throws Exception {
        store = Rdr229PostDropReadStore.boot();
        store.su(ctx -> {
            PgContainerHelper.insertCollection(ctx, TENANT, C1);
            PgContainerHelper.insertCollection(ctx, TENANT, C2);
            PgContainerHelper.insertCollection(ctx, TENANT, "");   // the registry's '' row: the highlight with no collection names it, and an aspect's '' would meet it
            for (String p : PHASES) {
                PgContainerHelper.insertCollection(ctx, TENANT, renameOld(p));
                PgContainerHelper.insertCollection(ctx, TENANT, renameNew(p));
                for (int n = 0; n < 12; n++) {
                    PgContainerHelper.insertCatalogDocument(ctx, TENANT, doc(p, n));
                }
            }
            return null;
        });
        List<String> names = new java.util.ArrayList<>(List.of(C1, C2));
        for (String p : PHASES) { names.add(renameOld(p)); names.add(renameNew(p)); }
        for (String c : names) {
            ids.put(c, store.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(c)).fetchOne(0, Long.class)));
        }
    }

    @AfterAll
    void stop() {
        if (store != null) store.close();
    }

    // ── phases ──────────────────────────────────────────────────────────────────

    @Test @Order(1) void preDrop_renamesMoveRowsById() throws Exception { renamesMoveRowsById("pre"); }
    @Test @Order(2) void preDrop_mixedHighlightBatchTwice() throws Exception { mixedHighlightBatchTwice("pre"); }
    @Test @Order(3) void preDrop_blankCollectionAspectIsAClientError() throws Exception { blankCollectionAspectIsAClientError("pre"); }

    @Test @Order(10) void shapeToStep2() throws Exception { store.toPost2(); }
    @Test @Order(11) void step2_renamesMoveRowsById() throws Exception { renamesMoveRowsById("post2"); }

    @Test @Order(20) void shapeToStep5() throws Exception { store.toPost5KeepingRegistryText(); }
    @Test @Order(21) void step5_mixedHighlightBatchTwice() throws Exception { mixedHighlightBatchTwice("post5"); }
    @Test @Order(22) void step5_blankCollectionAspectIsAClientError() throws Exception { blankCollectionAspectIsAClientError("post5"); }

    // ── the renames key on the id ───────────────────────────────────────────────

    /**
     * While the name column exists a row's stored name can differ from its id's label (a stale name; a name set by a writer that did not name
     * the id). The renames must follow the id: the mover bears another collection's name but the old id, so it moves; the decoy bears the old
     * name but another id, so it stays. A rename whose WHERE keyed the name column would do the opposite on both.
     */
    private void renamesMoveRowsById(String phase) throws Exception {
        String oldC = renameOld(phase), newC = renameNew(phase);
        var repo = new AspectRepository(scope());
        repo.upsertAspect(TENANT, aspect(oldC, "mover-" + phase, doc(phase, 0), "moves"));
        repo.upsertAspect(TENANT, aspect(C1, "decoy-" + phase, doc(phase, 1), "stays"));
        assertThat(repo.upsertHighlight(TENANT, highlight(doc(phase, 2), oldC, "nx://g/" + phase + "/mover", "hl moves"))).isTrue();
        assertThat(repo.upsertHighlight(TENANT, highlight(doc(phase, 3), C1, "nx://g/" + phase + "/decoy", "hl stays"))).isTrue();
        store.su(ctx -> {
            ctx.update(DOCUMENT_ASPECTS).set(NAME, C2).where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT).and(DOCUMENT_ASPECTS.SOURCE_PATH.eq("mover-" + phase))).execute();
            ctx.update(DOCUMENT_ASPECTS).set(NAME, oldC).where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT).and(DOCUMENT_ASPECTS.SOURCE_PATH.eq("decoy-" + phase))).execute();
            ctx.update(DOCUMENT_HIGHLIGHTS).set(NAME, C2).where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(doc(phase, 2)))).execute();
            ctx.update(DOCUMENT_HIGHLIGHTS).set(NAME, oldC).where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(doc(phase, 3)))).execute();
            return null;
        });

        assertThat(repo.renameAspectCollection(TENANT, oldC, newC)).as("the one aspect row of the old id").isEqualTo(1);
        assertThat(repo.renameHighlightsCollection(TENANT, oldC, newC)).as("the one highlight row of the old id").isEqualTo(1);

        assertThat(aspectId("mover-" + phase)).as("the aspect row of the old id moved").isEqualTo(ids.get(newC));
        assertThat(aspectId("decoy-" + phase)).as("the aspect row that only bears the old name stayed").isEqualTo(ids.get(C1));
        assertThat(highlightId(doc(phase, 2))).as("the highlight row of the old id moved").isEqualTo(ids.get(newC));
        assertThat(highlightId(doc(phase, 3))).as("the highlight row that only bears the old name stayed").isEqualTo(ids.get(C1));
        assertThat(aspectName("mover-" + phase)).as("the W-B trigger re-names a row whose id moved").isEqualTo(newC);
        assertThat(highlightName(doc(phase, 2))).isEqualTo(newC);
    }

    // ── a mixed highlight batch, written twice ──────────────────────────────────

    /**
     * The batch carries the name column only when it holds a row with no collection (and the column exists): '' for that row, NULL for the rows
     * with an id (the W-B trigger fills them before the NOT NULL check, and EXCLUDED carries the filled name into the conflict branch). The
     * second write meets the first's rows: the blank row moves into a collection, a real row moves out to none, the third stays.
     */
    private void mixedHighlightBatchTwice(String phase) throws Exception {
        var repo = new AspectRepository(scope());
        String d0 = doc(phase, 4), d1 = doc(phase, 5), d2 = doc(phase, 6);
        String uri = "nx://g/" + phase + "/mixed/";
        assertThat(repo.importHighlightsBatch(TENANT, List.of(
            highlight(d0, "", uri + 0, "blank one"), highlight(d1, C1, uri + 1, "real one"), highlight(d2, C2, uri + 2, "real two")))).isEqualTo(3);
        assertHighlight(phase, d0, "", "blank one");
        assertHighlight(phase, d1, C1, "real one");
        assertHighlight(phase, d2, C2, "real two");

        assertThat(repo.importHighlightsBatch(TENANT, List.of(
            highlight(d0, C1, uri + 0, "blank became real"), highlight(d1, "", uri + 1, "real became blank"), highlight(d2, C2, uri + 2, "real two again"))))
            .as("the conflict branch of a mixed batch (no 23502)").isEqualTo(3);
        assertHighlight(phase, d0, C1, "blank became real");
        assertHighlight(phase, d1, "", "real became blank");
        assertHighlight(phase, d2, C2, "real two again");
    }

    private void assertHighlight(String phase, String docId, String collection, String text) throws Exception {
        var row = store.su(ctx -> ctx.select(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD).from(DOCUMENT_HIGHLIGHTS)
            .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId)).fetchOne());
        assertThat(row).as("the highlight of " + docId).isNotNull();
        assertThat(row.value1()).as("collection_id of " + docId).isEqualTo(collection.isEmpty() ? null : ids.get(collection));
        assertThat(row.value2()).isEqualTo(text);
        if (!"post5".equals(phase)) {
            assertThat(highlightName(docId)).as("the stored name of " + docId + ": the label of its id, '' for no id").isEqualTo(collection);
        }
    }

    // ── an aspect with no collection ────────────────────────────────────────────

    /**
     * CollectionIds.require is NULL for '', so an aspect written under '' has no id for the W-B trigger to fill the name from and meets the NOT
     * NULL name column (23502, a 500 at the handler). Each writer refuses it before the transaction as an IllegalArgumentException, which
     * AspectHandler answers 400, and nothing is written (a batch is refused whole).
     */
    private void blankCollectionAspectIsAClientError(String phase) throws Exception {
        var repo = new AspectRepository(scope());
        assertThatThrownBy(() -> repo.upsertAspect(TENANT, aspect("", "blank-up-" + phase, doc(phase, 7), "x")))
            .as("writeAspect").isInstanceOf(IllegalArgumentException.class).hasMessageContaining("collection");
        assertThatThrownBy(() -> repo.importAspect(TENANT, aspect("", "blank-imp-" + phase, doc(phase, 8), "x")))
            .as("doImportAspect").isInstanceOf(IllegalArgumentException.class).hasMessageContaining("collection");
        assertThatThrownBy(() -> repo.importAspectsBatch(TENANT, List.of(
                aspect(C1, "blank-ok-" + phase, doc(phase, 9), "fine"), aspect("", "blank-bat-" + phase, doc(phase, 10), "x"))))
            .as("importAspectsBatch").isInstanceOf(IllegalArgumentException.class).hasMessageContaining("collection");
        for (String path : List.of("blank-up-", "blank-imp-", "blank-ok-", "blank-bat-")) {
            assertThat(aspectCount(path + phase)).as("nothing written at " + path + phase).isZero();
        }
    }

    // ── helpers ─────────────────────────────────────────────────────────────────

    private TenantScope scope() {
        return new TenantScope(store.servicePool());
    }

    private Long aspectId(String path) throws Exception {
        return store.su(ctx -> ctx.select(DOCUMENT_ASPECTS.COLLECTION_ID).from(DOCUMENT_ASPECTS)
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_ASPECTS.SOURCE_PATH.eq(path)).fetchOne(0, Long.class));
    }

    private String aspectName(String path) throws Exception {
        return store.su(ctx -> ctx.select(NAME).from(DOCUMENT_ASPECTS)
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_ASPECTS.SOURCE_PATH.eq(path)).fetchOne(0, String.class));
    }

    private Long highlightId(String docId) throws Exception {
        return store.su(ctx -> ctx.select(DOCUMENT_HIGHLIGHTS.COLLECTION_ID).from(DOCUMENT_HIGHLIGHTS)
            .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId)).fetchOne(0, Long.class));
    }

    private String highlightName(String docId) throws Exception {
        return store.su(ctx -> ctx.select(NAME).from(DOCUMENT_HIGHLIGHTS)
            .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId)).fetchOne(0, String.class));
    }

    private int aspectCount(String path) throws Exception {
        return store.<Integer>su(ctx -> ctx.fetchCount(DOCUMENT_ASPECTS, DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT).and(DOCUMENT_ASPECTS.SOURCE_PATH.eq(path))));
    }

    private static String doc(String phase, int n) {
        return "7." + (PHASES.indexOf(phase) + 1) + "." + (n + 1);
    }

    private static String renameOld(String phase) {
        return "knowledge__p41a3bg-" + phase + "-old__bge-base-en-v15-768__v1";
    }

    private static String renameNew(String phase) {
        return "knowledge__p41a3bg-" + phase + "-new__bge-base-en-v15-768__v1";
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
