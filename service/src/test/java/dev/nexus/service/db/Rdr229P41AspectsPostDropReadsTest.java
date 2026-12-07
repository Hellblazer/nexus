// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.Rdr229PostDropReadStore;
import dev.nexus.service.datamove.Gate3;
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
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.1 stage B (nexus-p2m1x.34), the aspect and highlight reads: each runs on the schema the engine meets after P4.1's step 5,
 * where {@code document_aspects.collection} and {@code document_highlights.collection} are gone and a statement that still names either
 * fails 42703. The rows are written on the pre-drop store by the real writers (name and id both filled), then
 * {@link Rdr229PostDropReadStore} shapes the store in place (the class doc of the store says which shape and why).
 *
 * <p>The reads run under both gates, {@code Gate3.never()} and a latched one: a read that renders the name column under either gate
 * cannot survive the drop. The deletes and salient-sentence writes run under the latched gate only: since A3b (nexus-p2m1x.35) no writer reads
 * the gate, they find their rows by the collection's id alone, and one gate covers them. Assertions are on the rows and labels read back.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41AspectsPostDropReadsTest {

    private static final String TENANT = "p41-aspects";
    private static final String C1 = "knowledge__p41asp-1__bge-base-en-v15-768__v1";
    private static final String C2 = "knowledge__p41asp-2__bge-base-en-v15-768__v1";
    private static final String D1 = "5.1.1";
    private static final String D2 = "5.2.1";
    private static final String D3 = "5.3.1";
    private static final String D4 = "5.4.1";
    private static final Gate3 LATCHED = () -> true;
    private static final List<Gate3> GATES = List.of(Gate3.never(), LATCHED);

    private Rdr229PostDropReadStore store;
    private long c1Id;

    @BeforeAll
    void bootSeedAndShape() throws Exception {
        store = Rdr229PostDropReadStore.boot();
        store.su(ctx -> {
            PgContainerHelper.insertCollection(ctx, TENANT, C1);
            PgContainerHelper.insertCollection(ctx, TENANT, C2);
            for (String d : List.of(D1, D2, D3, D4)) {
                PgContainerHelper.insertCatalogDocument(ctx, TENANT, d);
            }
            return null;
        });
        c1Id = store.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(C1)).fetchOne(0, Long.class));
        try (var pool = pool()) {
            var aspects = new AspectRepository(new TenantScope(pool));
            aspects.upsertAspect(TENANT, aspect(C1, "p1", D1));
            aspects.upsertAspect(TENANT, aspect(C2, "p2", D2));
            aspects.upsertAspect(TENANT, aspect(C1, "p3", D3));
            aspects.upsertAspect(TENANT, aspect(C1, "p4", D4));
            assertThat(aspects.upsertHighlight(TENANT, highlight(D1, C1, "nx://hl/1"))).isTrue();
            assertThat(aspects.upsertHighlight(TENANT, highlight(D2, C2, "nx://hl/2"))).isTrue();
        }
        store.toPost5KeepingRegistryText();
    }

    @AfterAll
    void stop() {
        if (store != null) store.close();
    }

    @Test
    @Order(1)
    void aspectReadsAnswerByIdAndLabelTheCollectionFromTheRegistry() throws Exception {
        for (Gate3 gate : GATES) {
            var aspects = new AspectRepository(scope(), gate);
            var one = aspects.getAspect(TENANT, C1, "p1").orElseThrow();
            assertThat(one).containsEntry("collection", C1).containsEntry("source_path", "p1").containsEntry("doc_id", D1)
                .containsEntry("problem_formulation", "problem for p1");
            assertThat(aspects.getAspect(TENANT, C2, "p1")).as("p1 is C1's, not C2's").isEmpty();
            var byDoc = aspects.getAspectByDocId(TENANT, D2).orElseThrow();
            assertThat(byDoc).containsEntry("collection", C2).containsEntry("source_path", "p2");
            assertThat(aspects.listByCollection(TENANT, C1, 0, 0)).extracting(r -> r.get("source_path")).containsExactly("p1", "p3", "p4");
            assertThat(aspects.listByCollection(TENANT, C2, 0, 0)).extracting(r -> r.get("source_path")).containsExactly("p2");
            assertThat(aspects.listByCollection(TENANT, C1, 2, 1)).extracting(r -> r.get("source_path")).as("a page").containsExactly("p3", "p4");
            var triage = aspects.listByExtractorVersion(TENANT, "ex", "v9");
            assertThat(triage).extracting(r -> r.get("collection")).containsExactlyInAnyOrder(C1, C1, C1, C2);
        }
    }

    @Test
    @Order(2)
    void highlightReadsAnswerByIdAndLabelTheCollectionFromTheRegistry() throws Exception {
        for (Gate3 gate : GATES) {
            var aspects = new AspectRepository(scope(), gate);
            assertThat(aspects.getHighlight(TENANT, D1).orElseThrow()).containsEntry("collection", C1).containsEntry("highlights_md", "hl " + D1);
            String uri2 = (String) aspects.getHighlight(TENANT, D2).orElseThrow().get("source_uri");
            assertThat(aspects.getHighlightBySourceUri(TENANT, uri2).orElseThrow()).containsEntry("collection", C2).containsEntry("doc_id", D2);
            assertThat(aspects.listHighlights(TENANT, 100, 0)).extracting(r -> r.get("collection")).containsExactlyInAnyOrder(C1, C2);
        }
    }

    @Test
    @Order(3)
    void theDocumentSiblingHelpersMatchTheCollectionByItsId() throws Exception {
        var scope = scope();
        // the incoming row names a trashed document at a path where a row is stored: the stored row's own doc_id is kept
        String kept = scope.<String>withTenant(TENANT, ctx -> AspectDocIdReplace.intendedDocId(ctx, TENANT, C1, c1Id, "p1", "5.9.9", true));
        assertThat(kept).isEqualTo(D1);
        String incoming = scope.<String>withTenant(TENANT, ctx -> AspectDocIdReplace.intendedDocId(ctx, TENANT, C1, c1Id, "nowhere", "5.9.9", true));
        assertThat(incoming).as("no row at the path: the incoming one").isEqualTo("5.9.9");
        // an import row for D1 at another path, older than the stored row: the stored row beats it
        Map<String, Object> older = new LinkedHashMap<>();
        older.put("collection", C1);
        older.put("doc_id", D1);
        older.put("source_path", "newer-path.md");
        older.put("extracted_at", "2026-01-01T00:00:00.000000Z");
        var reconciled = scope.withTenant(TENANT, ctx -> AspectDocIdReplace.reconcileImport(ctx, TENANT, Map.of(C1, c1Id), List.of(older)));
        assertThat(reconciled.losers()).as("the stored row of the same document beats the older import row").hasSize(1);
        assertThat(reconciled.replaced()).isZero();
        // D4's one row is a sibling of a write that keeps another path, in C1 and not in C2
        int dropped = scope.<Integer>withTenant(TENANT, ctx -> AspectDocIdReplace.dropSiblings(ctx, TENANT, C1, c1Id, D4, "kept-elsewhere.md"));
        assertThat(dropped).isEqualTo(1);
        assertThat(new AspectRepository(scope(), LATCHED).listByCollection(TENANT, C1, 0, 0)).extracting(r -> r.get("source_path"))
            .containsExactly("p1", "p3");
    }

    @Test
    @Order(4)
    void theDeletesAndTheSalientSentenceWritesFindTheirRowsByTheCollectionsId() throws Exception {
        var aspects = new AspectRepository(scope(), LATCHED);
        assertThat(aspects.setSalientSentencesByKey(TENANT, C1, "p1", "[\"by key\"]")).isEqualTo(1);
        assertThat(aspects.getSalientSentences(TENANT, D1)).contains("by key");
        assertThat(aspects.setSalientSentences(TENANT, D3, "[\"by doc\"]")).as("by doc_id: the doc's collections are read by id").isEqualTo(1);
        assertThat(aspects.getSalientSentences(TENANT, D3)).contains("by doc");
        assertThat(aspects.deleteAspect(TENANT, C2, "p2")).as("C2's one row").isEqualTo(1);
        assertThat(aspects.deleteAspect(TENANT, C1, "p2")).as("p2 is not C1's").isZero();
        assertThat(aspects.listByCollection(TENANT, C2, 0, 0)).isEmpty();
        assertThat(aspects.listByCollection(TENANT, C1, 0, 0)).hasSize(2);
        assertThat(aspects.deleteHighlight(TENANT, D2)).as("the highlight's collection is read by id").isTrue();
        assertThat(aspects.deleteHighlight(TENANT, D2)).as("gone").isFalse();
        assertThat(aspects.listHighlights(TENANT, 100, 0)).extracting(r -> r.get("doc_id")).containsExactly(D1);
        int left = store.<Integer>su(ctx -> ctx.fetchCount(DOCUMENT_ASPECTS));
        assertThat(left).as("the other collection's rows are untouched").isEqualTo(2);
    }

    private TenantScope scope() {
        return new TenantScope(store.servicePool());
    }

    private com.zaxxer.hikari.HikariDataSource pool() {
        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(store.container().getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(2);
        cfg.setAutoCommit(true);
        return new com.zaxxer.hikari.HikariDataSource(cfg);
    }

    private static Map<String, Object> aspect(String collection, String path, String docId) {
        Map<String, Object> b = new LinkedHashMap<>();
        b.put("collection", collection);
        b.put("source_path", path);
        b.put("doc_id", docId);
        b.put("problem_formulation", "problem for " + path);
        b.put("confidence", 0.9);
        b.put("extracted_at", "2026-06-01T10:00:00.000000Z");
        b.put("model_version", "v1");
        b.put("extractor_name", "ex");
        return b;
    }

    private static Map<String, Object> highlight(String docId, String collection, String sourceUri) {
        Map<String, Object> b = new LinkedHashMap<>();
        b.put("doc_id", docId);
        b.put("collection", collection);
        b.put("source_uri", sourceUri);
        b.put("ingested_at", "2026-06-01T10:00:00.000000Z");
        b.put("highlights_md", "hl " + docId);
        b.put("mentions_md", "");
        return b;
    }
}
