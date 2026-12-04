// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.zaxxer.hikari.HikariConfig;
import dev.nexus.service.db.CollectionIds;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.CollectionRegistry;
import dev.nexus.service.db.CollectionRow;
import dev.nexus.service.db.CombinedWriteService;
import dev.nexus.service.db.NoteUri;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.EmbedResult;
import dev.nexus.service.vectors.Embedder;
import dev.nexus.service.vectors.EmbedderRouter;
import dev.nexus.service.vectors.PgVectorRepository;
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
import java.util.HashMap;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Function;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_HIGHLIGHTS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.api.Assertions.catchThrowable;

/**
 * RDR-210 Phase 6 Step 1 (bead nexus-0khi2): the engine-internal per-document MOVE into the model
 * sibling, {@link CombinedWriteService#moveDocsCombined}, on a real Postgres (Testcontainers, the product
 * schema, the service role, so RLS applies to every engine read and write).
 *
 * <p>Embedders: two seeded-random fakes with the real tokens and widths, {@code bge-base-en-v15-768} for
 * the source and {@code minilm-l6-v2-384} for the target, each behind its own {@link EmbedderRouter}
 * (a router holds one local embedder). The source is seeded through the source router's combined write,
 * the move runs through the target router's, so the target embedder's call count IS the number of chunks
 * the move embedded. No real model is loaded; the spike (210-research-18) measured the real ones.
 *
 * <p>Every read of a table goes through typed jOOQ over a superuser connection; no raw SQL.
 *
 * <p>Run: {@code -Dtest=DocumentMoveTest,CrossModelDispositionParityTest}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class DocumentMoveTest {

    private static final String SVC_ROLE = "svc_doc_move_test";
    private static final String SVC_PASS = "svc_doc_move_test_pass";
    private static final String TENANT = "doc-move-tenant";
    private static final String BGE = "bge-base-en-v15-768";
    private static final String MINI = "minilm-l6-v2-384";
    private static final String MOVE_PRECONDITION_FAILED = "move_precondition_failed";

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    TenantScope scope;
    CatalogRepository catalog;
    Fake srcEmbed;
    Fake tgtEmbed;
    CombinedWriteService srcSvc;
    CombinedWriteService moveSvc;
    PgVectorRepository srcSearch;
    PgVectorRepository tgtSearch;
    final AtomicInteger seq = new AtomicInteger();
    /** doc id -> the chunk texts it was last written with (the test's memory of "what the client wrote"). */
    final Map<String, List<String>> docTexts = new HashMap<>();

    record Fx(String tag, String src, String tgt) {}

    record Plan(List<Map<String, Object>> chunks, List<Map<String, Object>> docs,
                Map<String, List<String>> expected) {}

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(8);
        cfg.setConnectionTimeout(10_000);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        scope = new TenantScope(svcDs);
        catalog = new CatalogRepository(scope);
        srcEmbed = new Fake(BGE, 768);
        tgtEmbed = new Fake(MINI, 384);
        var srcRouter = new EmbedderRouter(srcEmbed, "document");
        var tgtRouter = new EmbedderRouter(tgtEmbed, "document");
        srcSvc = new CombinedWriteService(scope, catalog, srcRouter);
        moveSvc = new CombinedWriteService(scope, catalog, tgtRouter);
        srcSearch = new PgVectorRepository(scope, srcRouter, srcRouter);
        tgtSearch = new PgVectorRepository(scope, tgtRouter, tgtRouter);
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    // ── fixtures ────────────────────────────────────────────────────────────────

    /** Deterministic unit vectors seeded by the text, counting every text embedded. */
    static final class Fake implements Embedder {
        final String token;
        final int dim;
        final AtomicInteger calls = new AtomicInteger();

        Fake(String token, int dim) {
            this.token = token;
            this.dim = dim;
        }

        @Override
        public List<float[]> embed(List<String> texts) {
            calls.addAndGet(texts.size());
            List<float[]> out = new ArrayList<>(texts.size());
            for (String t : texts) {
                Random r = new Random(t.hashCode());
                float[] v = new float[dim];
                double norm = 0;
                for (int i = 0; i < dim; i++) {
                    v[i] = (float) r.nextGaussian();
                    norm += v[i] * v[i];
                }
                float n = (float) Math.sqrt(norm);
                for (int i = 0; i < dim; i++) v[i] /= n;
                out.add(v);
            }
            return out;
        }

        @Override
        public EmbedResult embedWithUsage(List<String> texts) {
            return new EmbedResult(embed(texts), texts.size());
        }

        @Override
        public String modelToken() {
            return token;
        }
    }

    <T> T su(Function<DSLContext, T> f) {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return f.apply(DSL.using(c, SQLDialect.POSTGRES));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    void register(String collection) {
        scope.withTenant(TENANT, ctx -> {
            PgContainerHelper.insertCollection(ctx, TENANT, collection);
            return null;
        });
    }

    /** A fresh source/target sibling pair: same content type and owner, bge-768 and minilm-384. */
    Fx pair(String tag) {
        String t = tag + seq.incrementAndGet();
        String owner = "dm" + t;
        Fx fx = new Fx(t, "knowledge__" + owner + "__" + BGE + "__v1", "knowledge__" + owner + "__" + MINI + "__v1");
        register(fx.src());
        register(fx.tgt());
        return fx;
    }

    static String ch(String text) {
        return Chash.ofText(text).toHex();
    }

    static String hex(byte[] b) {
        return HexFormat.of().formatHex(b);
    }

    /** Registers the document in the source and writes {@code texts} as its chunks, one manifest row each. */
    String seedDoc(Fx fx, String name, List<String> texts) {
        String docId = "dm." + fx.tag() + "." + name;
        catalog.upsertDocument(TENANT, Map.of("tumbler", docId, "title", "title-" + docId, "content_type", "knowledge",
            "corpus", "knowledge", "physical_collection", fx.src(), "chunk_count", 0));
        clientWrite(fx.src(), docId, texts);
        return docId;
    }

    /** A client manifest write of {@code texts} into {@code collection} through the combined write. */
    void clientWrite(String collection, String docId, List<String> texts) {
        List<Map<String, Object>> chunks = new ArrayList<>();
        List<Map<String, Object>> rows = new ArrayList<>();
        for (int k = 0; k < texts.size(); k++) {
            chunks.add(Map.of("chash", ch(texts.get(k)), "text", texts.get(k), "metadata", Map.of()));
            rows.add(Map.of("position", k, "chash", ch(texts.get(k)), "chunk_index", k));
        }
        var r = srcSvc.writeManyCombined(TENANT, collection, chunks,
            List.of(Map.of("doc_id", docId, "rows", rows)), null, false, false);
        assertThat((List<?>) r.response().get("failed_doc_ids")).as("client write of " + docId).isEmpty();
        docTexts.put(docId, texts);
    }

    List<String> seedDocs(Fx fx, int n, int perDoc) {
        List<String> ids = new ArrayList<>();
        for (int d = 0; d < n; d++) {
            List<String> texts = new ArrayList<>();
            for (int k = 0; k < perDoc; k++) texts.add("doc " + fx.tag() + " d" + d + " chunk " + k + " lorem ipsum");
            ids.add(seedDoc(fx, "d" + d, texts));
        }
        return ids;
    }

    // ── the job's read side and the move call ───────────────────────────────────

    /** What the job reads from the source for these documents: manifest rows in order, chunk text. */
    Plan readPlan(Fx fx, List<String> docIds) {
        Map<String, List<String>> expected = new LinkedHashMap<>();
        List<Map<String, Object>> docs = new ArrayList<>();
        Set<String> chashes = new LinkedHashSet<>();
        for (String docId : docIds) {
            List<String> order = new ArrayList<>();
            List<Map<String, Object>> rows = new ArrayList<>();
            for (Map<String, Object> m : catalog.getManifest(TENANT, docId)) {
                String chash = (String) m.get("chash");
                int position = ((Number) m.get("position")).intValue();
                order.add(chash);
                rows.add(Map.of("position", position, "chash", chash, "chunk_index", position));
            }
            expected.put(docId, order);
            chashes.addAll(order);
            docs.add(Map.of("doc_id", docId, "rows", rows));
        }
        List<byte[]> keys = chashes.stream().map(h -> Chash.fromHex(h).toBytes()).toList();
        List<Map<String, Object>> chunks = new ArrayList<>();
        if (!keys.isEmpty()) {
            su(ctx -> ctx.select(CHUNKS.CHASH, CHUNKS.CHUNK_TEXT).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.COLLECTION.eq(fx.src())).and(CHUNKS.CHASH.in(keys))
                .fetch()).forEach(r -> chunks.add(Map.of("chash", hex(r.value1()), "text", r.value2(), "metadata", Map.of())));
        }
        return new Plan(chunks, docs, expected);
    }

    Map<String, Object> execute(Fx fx, Plan p) {
        return moveSvc.moveDocsCombined(TENANT, fx.src(), fx.tgt(), p.chunks(), p.docs(), p.expected()).response();
    }

    Map<String, Object> move(Fx fx, List<String> docIds) {
        return execute(fx, readPlan(fx, docIds));
    }

    // ── reads ───────────────────────────────────────────────────────────────────

    String physical(String docId) {
        return su(ctx -> ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(docId))
            .fetchOne(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION));
    }

    /** The collections the document's manifest rows name (tombstone-blind, straight from the table). */
    Set<String> manifestCollections(String docId) {
        return new LinkedHashSet<>(su(ctx -> ctx.selectDistinct(CATALOG_DOCUMENT_CHUNKS.COLLECTION)
            .from(CATALOG_DOCUMENT_CHUNKS)
            .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(docId))
            .fetch(CATALOG_DOCUMENT_CHUNKS.COLLECTION)));
    }

    int manifestRows(String docId) {
        return su(ctx -> ctx.fetchCount(CATALOG_DOCUMENT_CHUNKS, CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT),
            CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(docId)));
    }

    int chunkCount(String collection) {
        return su(ctx -> ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT), CHUNKS.COLLECTION.eq(collection)));
    }

    boolean chunkIn(String collection, String chashHex) {
        return su(ctx -> ctx.fetchExists(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT), CHUNKS.COLLECTION.eq(collection),
            CHUNKS.CHASH.eq(Chash.fromHex(chashHex).toBytes())));
    }

    @SuppressWarnings("unchecked")
    static List<Map<String, Object>> failed(Map<String, Object> response) {
        return (List<Map<String, Object>>) response.get("failed");
    }

    @SuppressWarnings("unchecked")
    static List<String> failedIds(Map<String, Object> response) {
        return (List<String>) response.get("failed_doc_ids");
    }

    @SuppressWarnings("unchecked")
    static Map<String, Integer> satellites(Map<String, Object> response) {
        return (Map<String, Integer>) ((Map<String, Object>) response.get("move")).get("satellites");
    }

    // ── satellites ──────────────────────────────────────────────────────────────

    void seedAspect(String collection, String docId, String path, String marker) {
        seedAspect(collection, docId, path, marker, OffsetDateTime.now());
    }

    void seedAspect(String collection, String docId, String path, String marker, OffsetDateTime extractedAt) {
        su(ctx -> ctx.insertInto(DOCUMENT_ASPECTS, DOCUMENT_ASPECTS.TENANT_ID, DOCUMENT_ASPECTS.COLLECTION,
                DOCUMENT_ASPECTS.SOURCE_PATH, DOCUMENT_ASPECTS.EXTRACTED_AT, DOCUMENT_ASPECTS.MODEL_VERSION,
                DOCUMENT_ASPECTS.EXTRACTOR_NAME, DOCUMENT_ASPECTS.DOC_ID, DOCUMENT_ASPECTS.SOURCE_URI, DOCUMENT_ASPECTS.COLLECTION_ID)
            .values(TENANT, collection, path, extractedAt, marker, "docling", docId, "file:///" + path, CollectionIds.require(ctx, TENANT, collection))
            .execute());
    }

    void seedHighlight(String collection, String docId) {
        su(ctx -> ctx.insertInto(DOCUMENT_HIGHLIGHTS, DOCUMENT_HIGHLIGHTS.TENANT_ID, DOCUMENT_HIGHLIGHTS.DOC_ID,
                DOCUMENT_HIGHLIGHTS.COLLECTION, DOCUMENT_HIGHLIGHTS.SOURCE_URI, DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD,
                DOCUMENT_HIGHLIGHTS.INGESTED_AT, DOCUMENT_HIGHLIGHTS.COLLECTION_ID)
            .values(TENANT, docId, collection, "file:///hl/" + docId, "highlight", OffsetDateTime.now(), CollectionIds.require(ctx, TENANT, collection))
            .execute());
    }

    /** {@code collection|source_path|marker} per aspect row of the document, sorted. */
    List<String> aspectRows(String docId) {
        return su(ctx -> ctx.select(DOCUMENT_ASPECTS.COLLECTION, DOCUMENT_ASPECTS.SOURCE_PATH, DOCUMENT_ASPECTS.MODEL_VERSION)
            .from(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_ASPECTS.DOC_ID.eq(docId))
            .orderBy(DOCUMENT_ASPECTS.SOURCE_PATH).fetch(r -> r.value1() + "|" + r.value2() + "|" + r.value3()));
    }

    List<String> highlightCollections(String docId) {
        return su(ctx -> ctx.select(DOCUMENT_HIGHLIGHTS.COLLECTION).from(DOCUMENT_HIGHLIGHTS)
            .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId))
            .fetch(DOCUMENT_HIGHLIGHTS.COLLECTION));
    }

    // ═════════════════════════════════════════════════════════════════════════════
    // acceptance: a document moves whole
    // ═════════════════════════════════════════════════════════════════════════════

    @Test
    void wholeDocumentMove_chunksManifestPhysicalCollectionAndSatellites() {
        Fx fx = pair("whole");
        List<String> docs = seedDocs(fx, 2, 3);
        String moved = docs.get(0);
        String stays = docs.get(1);
        seedAspect(fx.src(), moved, "p/moved.md", "v1");
        seedHighlight(fx.src(), moved);
        seedAspect(fx.src(), stays, "p/stays.md", "v1");
        seedHighlight(fx.src(), stays);
        List<String> chashes = docTexts.get(moved).stream().map(DocumentMoveTest::ch).toList();
        int embedBefore = tgtEmbed.calls.get();
        int sourceChunksBefore = chunkCount(fx.src());

        Map<String, Object> r = move(fx, List.of(moved));

        assertThat(failedIds(r)).isEmpty();
        assertThat(r.get("docs")).isEqualTo(1);
        // chunks: the document's three, embedded with the target's model, written to the target
        assertThat(tgtEmbed.calls.get() - embedBefore).isEqualTo(3);
        assertThat(chunkCount(fx.tgt())).isEqualTo(3);
        for (String h : chashes) assertThat(chunkIn(fx.tgt(), h)).isTrue();
        // manifest: same chashes in the same order, every row naming the target; physical_collection too
        assertThat(manifestCollections(moved)).containsExactly(fx.tgt());
        assertThat(catalog.getManifest(TENANT, moved).stream().map(m -> (String) m.get("chash")).toList())
            .containsExactlyElementsOf(chashes);
        assertThat(physical(moved)).isEqualTo(fx.tgt());
        // satellites follow the document
        assertThat(aspectRows(moved)).containsExactly(fx.tgt() + "|p/moved.md|v1");
        assertThat(highlightCollections(moved)).containsExactly(fx.tgt());
        assertThat(satellites(r)).containsEntry("document_aspects_moved", 1).containsEntry("document_aspects_replaced", 0)
            .containsEntry("document_highlights_moved", 1)
            .doesNotContainKey("aspect_extraction_queue_moved").doesNotContainKey("aspect_extraction_queue_replaced");
        // the source's chunks stay (LEAVE) until the job deletes the source
        assertThat(chunkCount(fx.src())).isEqualTo(sourceChunksBefore);
        // the other document is untouched in every table
        assertThat(manifestCollections(stays)).containsExactly(fx.src());
        assertThat(physical(stays)).isEqualTo(fx.src());
        assertThat(aspectRows(stays)).containsExactly(fx.src() + "|p/stays.md|v1");
        assertThat(highlightCollections(stays)).containsExactly(fx.src());
    }

    @Test
    void noDocLessSatelliteRowCanExist_theRdrsPathArmMatchesNothing() {
        // RDR-210 named a second arm for aspects and the (since retired) queue: an empty doc_id with a source_path equal to
        // the document's path. doc_id is NOT NULL with a composite foreign key to catalog_documents, so
        // such a row cannot be written, and the move matches by doc_id alone. If this ever stops failing,
        // the move needs the path arm (and a test that seeds it).
        Fx fx = pair("nodocless");
        // '' fails the composite foreign key (23503). NULL would pass a MATCH SIMPLE foreign key, so it is
        // the NOT NULL half (23502) that keeps it out: pinned separately.
        assertThatThrownBy(() -> seedAspect(fx.src(), "", "p/orphan.md", "v1"))
            .hasMessageContaining("violates foreign key constraint");
        assertThat(sqlState(catchThrowable(() -> seedAspect(fx.src(), "", "p/orphan.md", "v1")))).isEqualTo("23503");
        assertThat(sqlState(catchThrowable(() -> seedAspect(fx.src(), null, "p/orphan.md", "v1"))))
            .as("NULL doc_id on document_aspects: not_null_violation").isEqualTo("23502");
    }

    static String sqlState(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof java.sql.SQLException se) return se.getSQLState();
        }
        return null;
    }

    // ═════════════════════════════════════════════════════════════════════════════
    // acceptance: the target row with the same unique key stands
    // ═════════════════════════════════════════════════════════════════════════════

    private static final OffsetDateTime OLDER = OffsetDateTime.parse("2026-06-01T10:00:00Z");
    private static final OffsetDateTime NEWER = OffsetDateTime.parse("2026-06-02T10:00:00Z");

    @Test
    void sameUniqueKeyTargetRowStands_sourceRowIsDeleted() {
        Fx fx = pair("stands");
        String doc = seedDocs(fx, 1, 2).get(0);
        // the unique key of aspects is (tenant, collection, source_path); a document holds one row per collection (nexus-8ps97),
        // and the row with the newer extracted_at stays (the rule aspects-duplicates and CatalogMoves.moveAspects keep)
        seedAspect(fx.tgt(), doc, "p/a.md", "target-wins", NEWER);
        seedAspect(fx.src(), doc, "p/a.md", "source-loses", OLDER);

        Map<String, Object> r = move(fx, List.of(doc));

        assertThat(failedIds(r)).isEmpty();
        assertThat(aspectRows(doc)).containsExactly(fx.tgt() + "|p/a.md|target-wins");
        assertThat(satellites(r)).containsEntry("document_aspects_moved", 0).containsEntry("document_aspects_replaced", 1);
    }

    /** nexus-8ps97: the same key, and the SOURCE row is the newer extraction: it replaces the target's and moves. */
    @Test
    void sameUniqueKeyNewerSourceRowReplacesTheTargetRow() {
        Fx fx = pair("standsnew");
        String doc = seedDocs(fx, 1, 2).get(0);
        seedAspect(fx.tgt(), doc, "p/a.md", "target-loses", OLDER);
        seedAspect(fx.src(), doc, "p/a.md", "source-wins", NEWER);

        Map<String, Object> r = move(fx, List.of(doc));

        assertThat(failedIds(r)).isEmpty();
        assertThat(aspectRows(doc)).containsExactly(fx.tgt() + "|p/a.md|source-wins");
        assertThat(satellites(r)).containsEntry("document_aspects_moved", 1).containsEntry("document_aspects_replaced", 1);
    }

    /**
     * nexus-8ps97: the target already holds a row of THIS document under another path. A document holds one row per
     * collection (the unique index of aspects-006-2), so the move cannot add the source's row beside it: the newer
     * extraction stays, whichever side it is on. Here the target's is newer.
     */
    @Test
    void aTargetRowOfTheSameDocumentUnderAnotherPath_newerTargetStands_sourceRowIsDeleted() {
        su(ctx -> { PgContainerHelper.ensureAspectDocIdIndex(ctx); return null; });   // the template's clone has no worker, so no stamp move completes
        Fx fx = pair("standsdoc");
        String doc = seedDocs(fx, 1, 2).get(0);
        seedAspect(fx.tgt(), doc, "p/t.md", "target-wins", NEWER);
        seedAspect(fx.src(), doc, "p/s.md", "source-loses", OLDER);

        Map<String, Object> r = move(fx, List.of(doc));

        assertThat(failedIds(r)).as("the move is not refused by the index").isEmpty();
        assertThat(aspectRows(doc)).containsExactly(fx.tgt() + "|p/t.md|target-wins");
        assertThat(satellites(r)).containsEntry("document_aspects_moved", 0).containsEntry("document_aspects_replaced", 1);
    }

    /**
     * nexus-8ps97 round 3: on exactly equal extracted_at the smaller path wins by code point (the SQL form is COLLATE "C"), so mixed-case paths
     * order as Java and Python order them. 'B.md' is smaller than 'a.md' in C and larger in a case-insensitive collation; a flipped comparison
     * leaves the target's row.
     */
    @Test
    void anEqualExtractedAtGoesToTheSmallerPathByCodePoint() {
        su(ctx -> { PgContainerHelper.ensureAspectDocIdIndex(ctx); return null; });
        Fx fx = pair("tiebreak");
        String doc = seedDocs(fx, 1, 2).get(0);
        seedAspect(fx.tgt(), doc, "a.md", "target-larger-path", NEWER);
        seedAspect(fx.src(), doc, "B.md", "source-smaller-path", NEWER);

        Map<String, Object> r = move(fx, List.of(doc));

        assertThat(failedIds(r)).isEmpty();
        assertThat(aspectRows(doc)).containsExactly(fx.tgt() + "|B.md|source-smaller-path");
        assertThat(satellites(r)).containsEntry("document_aspects_moved", 1).containsEntry("document_aspects_replaced", 1);
    }

    /** The other way: the source row is the newer extraction, so it moves and the target's older row goes (S6: the newer extraction is not deleted). */
    @Test
    void aTargetRowOfTheSameDocumentUnderAnotherPath_newerSourceMoves_targetRowIsReplaced() {
        su(ctx -> { PgContainerHelper.ensureAspectDocIdIndex(ctx); return null; });
        Fx fx = pair("standsdoc2");
        String doc = seedDocs(fx, 1, 2).get(0);
        seedAspect(fx.tgt(), doc, "p/t.md", "target-loses", OLDER);
        seedAspect(fx.src(), doc, "p/s.md", "source-wins", NEWER);

        Map<String, Object> r = move(fx, List.of(doc));

        assertThat(failedIds(r)).as("the move is not refused by the index").isEmpty();
        assertThat(aspectRows(doc)).containsExactly(fx.tgt() + "|p/s.md|source-wins");
        assertThat(satellites(r)).containsEntry("document_aspects_moved", 1).containsEntry("document_aspects_replaced", 1);
    }

    /**
     * nexus-8ps97 round 3: the keep rule must not run before the path collision. The target holds X at p/xt.md (older) and ANOTHER
     * document's row at p/shared.md; the source holds X at p/shared.md (newer). The newer X would win the keep rule, but its path is
     * taken by the other document on the target, so it cannot move and is dropped by the path rule; if the keep rule had already deleted
     * the target's older X, X would end with no row at all. X keeps exactly one row, the target's.
     */
    @Test
    void aWinnerBlockedByAnotherDocumentsRowAtItsPath_leavesTheDocumentItsOtherRow() {
        su(ctx -> { PgContainerHelper.ensureAspectDocIdIndex(ctx); return null; });
        Fx fx = pair("blocked");
        List<String> docs = seedDocs(fx, 2, 2);
        String x = docs.get(0);
        String y = docs.get(1);
        seedAspect(fx.tgt(), x, "p/xt.md", "x-target-older", OLDER);
        seedAspect(fx.src(), x, "p/shared.md", "x-source-newer", NEWER);
        seedAspect(fx.tgt(), y, "p/shared.md", "y-target", NEWER);

        Map<String, Object> r = move(fx, List.of(x));

        assertThat(failedIds(r)).as("the move is not refused").isEmpty();
        assertThat(aspectRows(x)).as("the document keeps exactly one row: the target's").containsExactly(fx.tgt() + "|p/xt.md|x-target-older");
        assertThat(aspectRows(y)).as("the other document's row at the contested path stands").containsExactly(fx.tgt() + "|p/shared.md|y-target");
    }

    /**
     * nexus-hbnml: a document move on an install that KEPT the retired queue table. The move has no statement on the
     * table any more; the document's leftover row names the source, which still exists (a move leaves the source's
     * chunks for the job), so the move completes and the row is neither blocking nor lost.
     *
     * <p>Run on the RESTRICT form of the foreign key ({@link RetiredAspectQueueTable#restoreRestrict}), on purpose
     * (nexus-uq4gy): a move changes documents and chunks, never the registry row the leftover row names, so the
     * foreign key's action is never exercised and this test passes under RESTRICT as well as under aspects-005-1's
     * CASCADE. It is an inertness pin, not a pin on the swap (the collection-delete and re-embed tests carry
     * that); on RESTRICT it goes red if the move ever deletes or renames the source's registry row.
     */
    @Test
    void moveIsInertTowardAKeptPopulatedQueueTable_onRestrictForm_andTheLeftoverRowIsNotLost() throws Exception {
        Fx fx = pair("kept");
        String doc = seedDocs(fx, 1, 2).get(0);
        su(ctx -> {
            try {
                RetiredAspectQueueTable.restoreRestrict(ctx);
            } catch (Exception e) {
                throw new IllegalStateException(e);
            }
            RetiredAspectQueueTable.seed(ctx, TENANT, fx.src(), doc, "p/kept.md", "pending");
            return null;
        });
        try {
            Map<String, Object> r = move(fx, List.of(doc));
            assertThat(failedIds(r)).isEmpty();
            assertThat(physical(doc)).isEqualTo(fx.tgt());
            assertThat(this.<Integer>su(ctx -> RetiredAspectQueueTable.rows(ctx, TENANT, fx.src())))
                .as("the leftover row is not lost").isEqualTo(1);
        } finally {
            su(ctx -> {
                RetiredAspectQueueTable.drop(ctx);
                return null;
            });
        }
    }

    // ═════════════════════════════════════════════════════════════════════════════
    // acceptance: precondition and typed refusals
    // ═════════════════════════════════════════════════════════════════════════════

    @Test
    void documentChangedAfterTheRead_isSkippedWithMovePreconditionFailed_andTheNextPassMovesIt() {
        Fx fx = pair("changed");
        List<String> docs = seedDocs(fx, 3, 3);
        Plan plan = readPlan(fx, docs);
        // a client re-indexes docs[0] in the source between the job's read and its move
        List<String> rewritten = new ArrayList<>(docTexts.get(docs.get(0)));
        rewritten.add("a chunk the client added after the job read the document");
        clientWrite(fx.src(), docs.get(0), rewritten);

        Map<String, Object> r = execute(fx, plan);

        assertThat(failedIds(r)).containsExactly(docs.get(0));
        assertThat(failed(r)).hasSize(1);
        assertThat(failed(r).get(0).get("reason")).as("typed reason, never 'internal error'")
            .isEqualTo(MOVE_PRECONDITION_FAILED);
        assertThat(r.get("docs")).isEqualTo(2);
        // the skipped document is exactly as the client left it, and nothing of it reached the target
        assertThat(physical(docs.get(0))).isEqualTo(fx.src());
        assertThat(manifestCollections(docs.get(0))).containsExactly(fx.src());
        assertThat(manifestRows(docs.get(0))).isEqualTo(4);
        for (String text : docTexts.get(docs.get(0))) assertThat(chunkIn(fx.tgt(), ch(text))).isFalse();
        // the other two moved
        for (String d : docs.subList(1, 3)) {
            assertThat(physical(d)).isEqualTo(fx.tgt());
            assertThat(manifestCollections(d)).containsExactly(fx.tgt());
        }
        // the next pass reads the document where the client put it and moves it
        Map<String, Object> pass2 = move(fx, List.of(docs.get(0)));
        assertThat(failedIds(pass2)).isEmpty();
        assertThat(physical(docs.get(0))).isEqualTo(fx.tgt());
        assertThat(manifestCollections(docs.get(0))).containsExactly(fx.tgt());
        assertThat(manifestRows(docs.get(0))).isEqualTo(4);
    }

    @Test
    void stalePlanForADocumentAlreadyMoved_isSkippedWithMovePreconditionFailed() {
        Fx fx = pair("stale");
        String doc = seedDocs(fx, 1, 2).get(0);
        Plan plan = readPlan(fx, List.of(doc));
        assertThat(failedIds(execute(fx, plan))).isEmpty();

        Map<String, Object> again = execute(fx, plan);

        assertThat(failedIds(again)).containsExactly(doc);
        assertThat(failed(again).get(0).get("reason")).isEqualTo(MOVE_PRECONDITION_FAILED);
        assertThat(physical(doc)).isEqualTo(fx.tgt());
        assertThat(manifestCollections(doc)).containsExactly(fx.tgt());
    }

    @Test
    void tombstonedDocument_isRefusedTyped_andLeftInTheSource() {
        Fx fx = pair("tomb");
        List<String> docs = seedDocs(fx, 2, 2);
        Plan plan = readPlan(fx, docs);
        assertThat(catalog.deleteDocument(TENANT, docs.get(0))).isEqualTo(1);

        Map<String, Object> r = execute(fx, plan);

        assertThat(failedIds(r)).containsExactly(docs.get(0));
        String reason = (String) failed(r).get(0).get("reason");
        assertThat(reason).contains("tombstoned").doesNotContain("internal error");
        assertThat(r.get("docs")).isEqualTo(1);
        assertThat(physical(docs.get(0))).isEqualTo(fx.src());
        assertThat(manifestCollections(docs.get(0))).containsExactly(fx.src());
        assertThat(manifestRows(docs.get(0))).isEqualTo(2);
        assertThat(physical(docs.get(1))).isEqualTo(fx.tgt());
    }

    @Test
    void moveRefusesCollectionsThatAreNotModelSiblings() {
        Fx fx = pair("sib");
        Fx other = pair("sibother");
        // same model as the source, different owner: not the model sibling
        assertThatThrownBy(() -> moveSvc.moveDocsCombined(TENANT, fx.src(), other.src(), List.of(), List.of(), Map.of()))
            .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("model siblings");
        // a different owner under the target's model
        assertThatThrownBy(() -> moveSvc.moveDocsCombined(TENANT, fx.src(), other.tgt(), List.of(), List.of(), Map.of()))
            .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("model siblings");
        // the collection itself
        assertThatThrownBy(() -> moveSvc.moveDocsCombined(TENANT, fx.src(), fx.src(), List.of(), List.of(), Map.of()))
            .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("model siblings");
    }

    // ═════════════════════════════════════════════════════════════════════════════
    // acceptance: a shared chunk is embedded once
    // ═════════════════════════════════════════════════════════════════════════════

    @Test
    void chunkSharedByTwoDocuments_isEmbeddedOnce_inOneCall() {
        Fx fx = pair("shared");
        String shared = "the chunk both documents carry " + fx.tag();
        String a = seedDoc(fx, "a", List.of(shared, "only in a " + fx.tag()));
        String b = seedDoc(fx, "b", List.of(shared, "only in b " + fx.tag()));
        int before = tgtEmbed.calls.get();

        Map<String, Object> r = move(fx, List.of(a, b));

        assertThat(failedIds(r)).isEmpty();
        assertThat(tgtEmbed.calls.get() - before).as("three distinct chunks, the shared one once").isEqualTo(3);
        assertThat(r.get("embed_embedded")).isEqualTo(3);
        assertThat(chunkCount(fx.tgt())).isEqualTo(3);
        assertThat(manifestCollections(a)).containsExactly(fx.tgt());
        assertThat(manifestCollections(b)).containsExactly(fx.tgt());
    }

    @Test
    void chunkSharedByTwoDocuments_isEmbeddedOnce_acrossCalls_andTheSourceKeepsItForTheDocumentLeft() {
        Fx fx = pair("sharedtwo");
        String shared = "the chunk two documents carry across passes " + fx.tag();
        String c = seedDoc(fx, "c", List.of(shared, "only in c " + fx.tag()));
        String d = seedDoc(fx, "d", List.of(shared, "only in d " + fx.tag()));
        int before = tgtEmbed.calls.get();

        assertThat(failedIds(move(fx, List.of(c)))).isEmpty();
        assertThat(tgtEmbed.calls.get() - before).isEqualTo(2);
        // d still reads the shared chunk in the source
        assertThat(manifestCollections(d)).containsExactly(fx.src());
        assertThat(chunkIn(fx.src(), ch(shared))).isTrue();

        Map<String, Object> second = move(fx, List.of(d));

        assertThat(failedIds(second)).isEmpty();
        assertThat(tgtEmbed.calls.get() - before).as("the shared chunk is not embedded again").isEqualTo(3);
        assertThat(second.get("embed_skipped")).isEqualTo(1);
        assertThat(second.get("embed_embedded")).isEqualTo(1);
        assertThat(chunkCount(fx.tgt())).isEqualTo(3);
    }

    // ═════════════════════════════════════════════════════════════════════════════
    // acceptance: a client write of a moved document back into the source
    // ═════════════════════════════════════════════════════════════════════════════

    @Test
    void clientWriteBackIntoTheSource_barManifestWriteLeavesPhysicalCollectionOnTheTarget_nextPassMovesAgain() {
        // RDR-210 :927-930 inferred, not read: whether a client write into the source also sets
        // physical_collection back. Read in CatalogRepository.writeManifestRows: the manifest write
        // (writeManyCombined, the path a client takes for a document it already registered) does NOT; it
        // replaces the manifest rows and folds chunk_count and nothing else. This test pins that. So the
        // two disagree until something registers the document again (next test) or the job moves it.
        Fx fx = pair("writeback");
        String doc = seedDocs(fx, 1, 3).get(0);
        assertThat(failedIds(move(fx, List.of(doc)))).isEmpty();
        assertThat(physical(doc)).isEqualTo(fx.tgt());

        clientWrite(fx.src(), doc, docTexts.get(doc));

        assertThat(manifestCollections(doc)).as("the manifest moved back").containsExactly(fx.src());
        assertThat(physical(doc)).as("pinned: the bare manifest write leaves physical_collection on the target")
            .isEqualTo(fx.tgt());

        Map<String, Object> next = move(fx, List.of(doc));

        assertThat(failedIds(next)).isEmpty();
        assertThat(manifestCollections(doc)).containsExactly(fx.tgt());
        assertThat(physical(doc)).isEqualTo(fx.tgt());
    }

    @Test
    void clientWriteBackIntoTheSource_withTheRegistrationUpsert_agrees_andNextPassMovesAgain() {
        // A client that registers the document (upsertDocument, the /register route) before it writes
        // the manifest does set physical_collection: the upsert's conflict arm takes the excluded value.
        Fx fx = pair("writebackreg");
        String doc = seedDocs(fx, 1, 3).get(0);
        assertThat(failedIds(move(fx, List.of(doc)))).isEmpty();

        catalog.upsertDocument(TENANT, Map.of("tumbler", doc, "title", "title-" + doc, "content_type", "knowledge",
            "corpus", "knowledge", "physical_collection", fx.src(), "chunk_count", 0));
        clientWrite(fx.src(), doc, docTexts.get(doc));

        assertThat(manifestCollections(doc)).containsExactly(fx.src());
        assertThat(physical(doc)).isEqualTo(fx.src());

        Map<String, Object> next = move(fx, List.of(doc));

        assertThat(failedIds(next)).isEmpty();
        assertThat(manifestCollections(doc)).containsExactly(fx.tgt());
        assertThat(physical(doc)).isEqualTo(fx.tgt());
    }

    // ═════════════════════════════════════════════════════════════════════════════
    // acceptance: a mid-move search returns each document once, one request per sibling
    // ═════════════════════════════════════════════════════════════════════════════

    @Test
    void midMoveSearch_eachDocumentIsInExactlyOneSibling_oneRequestPerSibling() {
        // Engine level: PgVectorRepository.search, one request naming one sibling, each with the
        // embedder of that sibling's model. The client's per-model grouping and union
        // (search_engine.py) is not reachable from Java; this is the engine half of it: the union of
        // the two per-sibling answers is every live chunk, and no chunk is in both.
        Fx fx = pair("midmove");
        List<String> docs = seedDocs(fx, 4, 3);
        assertThat(failedIds(move(fx, docs.subList(0, 2)))).isEmpty();

        Set<String> inSource = searchIds(srcSearch, fx.src());
        Set<String> inTarget = searchIds(tgtSearch, fx.tgt());

        for (String d : docs.subList(0, 2)) {
            for (String text : docTexts.get(d)) {
                assertThat(inTarget).as("moved doc " + d).contains(ch(text));
                assertThat(inSource).as("moved doc " + d + " is gone from the source's answer").doesNotContain(ch(text));
            }
        }
        for (String d : docs.subList(2, 4)) {
            for (String text : docTexts.get(d)) {
                assertThat(inSource).as("unmoved doc " + d).contains(ch(text));
                assertThat(inTarget).as("unmoved doc " + d + " is not in the target yet").doesNotContain(ch(text));
            }
        }
        Set<String> union = new LinkedHashSet<>(inSource);
        union.addAll(inTarget);
        Set<String> all = new LinkedHashSet<>();
        for (String d : docs) for (String text : docTexts.get(d)) all.add(ch(text));
        assertThat(union).isEqualTo(all);
        assertThat(inSource.size() + inTarget.size()).as("no chunk answers from both siblings").isEqualTo(all.size());
    }

    Set<String> searchIds(PgVectorRepository repo, String collection) {
        Set<String> ids = new LinkedHashSet<>();
        for (Map<String, Object> row : repo.search(TENANT, "lorem ipsum chunk", List.of(collection), 300, null)) {
            ids.add((String) row.get("id"));
        }
        return ids;
    }

    // ═════════════════════════════════════════════════════════════════════════════
    // lock ordering: the precondition is decided under the document's write locks
    // ═════════════════════════════════════════════════════════════════════════════

    /** What happened to a writer started from inside a move, at the point the move had decided its precondition. */
    record Concurrent(Map<String, Object> moveResponse, boolean sawWaiter, boolean doneInsideTheMove, Future<?> future) {}

    /**
     * Runs the move of {@code doc} and, from the seam that fires right after the move's precondition was
     * decided (still inside the move's transaction), starts {@code concurrent} on another thread. The
     * move waits there, with a bounded poll of pg_locks, until the other thread shows up as a waiter on an
     * advisory lock or finishes; then it carries on and commits. The caller joins {@code future()}.
     */
    Concurrent moveWith(Fx fx, String doc, Runnable concurrent) {
        ExecutorService pool = Executors.newSingleThreadExecutor();
        AtomicReference<Future<?>> started = new AtomicReference<>();
        AtomicBoolean sawWaiter = new AtomicBoolean();
        AtomicBoolean doneInside = new AtomicBoolean();
        Plan plan = readPlan(fx, List.of(doc));
        catalog.setAfterMovePreconditionHookForTests(id -> {
            if (!id.equals(doc)) return;
            Future<?> f = pool.submit(concurrent);
            started.set(f);
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(30);
            try (Connection probe = pg.createConnection("")) {
                var probeCtx = DSL.using(probe, SQLDialect.POSTGRES);
                while (!f.isDone() && System.nanoTime() < deadline) {
                    if (PgCatalogProbes.advisoryLockWaiters(probeCtx) > 0) {
                        sawWaiter.set(true);
                        break;
                    }
                    Thread.sleep(20); // polling an observable state under a deadline, not a sync
                }
            } catch (java.sql.SQLException | InterruptedException e) {
                throw new IllegalStateException(e);
            }
            doneInside.set(f.isDone());
        });
        Map<String, Object> response;
        try {
            response = execute(fx, plan);
        } finally {
            catalog.setAfterMovePreconditionHookForTests(null);
            pool.shutdown();
        }
        return new Concurrent(response, sawWaiter.get(), doneInside.get(), started.get());
    }

    @Test
    void clientManifestWriteDuringAMove_waitsOnTheIndexRunLock_untilTheMoveCommits() throws Exception {
        // The seam fires right after requireMovePrecondition returned. A client manifest write of the same
        // document started there must be held out by the move's index-run lock (it is the only advisory
        // lock an exclusive holder contends on), and must run after the move commits. Were the
        // precondition moved above acquireIndexRunLock, the seam would fire before the move held the lock
        // (it is placed at the precondition, not at the later read), the write would complete inside the
        // move, and sawWaiter / doneInsideTheMove below would flip: that is the failure this test pins.
        Fx fx = pair("lockorder");
        String doc = seedDocs(fx, 1, 2).get(0);
        List<String> original = List.copyOf(docTexts.get(doc));
        List<String> client = List.of("client rewrite one " + fx.tag(), "client rewrite two " + fx.tag());

        Concurrent c = moveWith(fx, doc, () -> clientWrite(fx.src(), doc, client));

        assertThat(c.sawWaiter()).as("the client write is parked on the index-run lock while the move is open").isTrue();
        assertThat(c.doneInsideTheMove()).as("the client write did not complete before the move committed").isFalse();
        assertThat(failedIds(c.moveResponse())).isEmpty();
        assertThat(c.moveResponse().get("docs")).isEqualTo(1);
        c.future().get(30, TimeUnit.SECONDS);
        // the move committed first (the original chunks are in the target), the client wrote after it
        for (String t : original) assertThat(chunkIn(fx.tgt(), ch(t))).isTrue();
        assertThat(catalog.getManifest(TENANT, doc).stream().map(m -> (String) m.get("chash")).toList())
            .containsExactlyElementsOf(client.stream().map(DocumentMoveTest::ch).toList());
        assertThat(manifestCollections(doc)).containsExactly(fx.src());
        assertThat(physical(doc)).as("the bare manifest write leaves physical_collection on the target").isEqualTo(fx.tgt());
        // consistent: the next pass reads the client's rows and moves them
        assertThat(failedIds(move(fx, List.of(doc)))).isEmpty();
        assertThat(manifestCollections(doc)).containsExactly(fx.tgt());
        assertThat(catalog.getManifest(TENANT, doc).stream().map(m -> (String) m.get("chash")).toList())
            .containsExactlyElementsOf(client.stream().map(DocumentMoveTest::ch).toList());
        assertThat(physical(doc)).isEqualTo(fx.tgt());
    }

    @Test
    void purgeDuringAMove_waitsForTheMove_andPurgesWhatTheMoveWrote_nothingIsResurrected() throws Exception {
        // purgeManifest takes the document's index-run lock. Started at the seam, it waits for the move to
        // commit and then purges the rows the move wrote (the target's). Without the lock it would delete
        // the SOURCE rows and commit inside the move's window, and the move would then write the target
        // rows over the purge: manifestRows would be 2 and chunk_count 2, not 0.
        Fx fx = pair("purge");
        String doc = seedDocs(fx, 1, 2).get(0);

        Concurrent c = moveWith(fx, doc, () -> catalog.purgeManifest(TENANT, doc));

        assertThat(c.sawWaiter()).as("the purge is parked on the index-run lock while the move is open").isTrue();
        assertThat(c.doneInsideTheMove()).isFalse();
        assertThat(failedIds(c.moveResponse())).isEmpty();
        c.future().get(30, TimeUnit.SECONDS);
        assertThat(manifestRows(doc)).as("the purge ran after the move and removed the rows it wrote").isZero();
        assertThat(manifestCollections(doc)).isEmpty();
        assertThat(physical(doc)).isEqualTo(fx.tgt());
        Integer folded = su(ctx -> ctx.select(CATALOG_DOCUMENTS.CHUNK_COUNT).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(doc))
            .fetchOne(CATALOG_DOCUMENTS.CHUNK_COUNT));
        assertThat(folded).as("chunk_count folded to 0 by the purge").isEqualTo(0);
    }

    @Test
    void importChunksBatchDuringAMove_waitsForTheMove() throws Exception {
        // importChunk / importChunksBatch write manifest rows (UPSERT_IMPORT), so they take the same lock.
        // The row re-points position 0 at the SOURCE chunk (still there: the source's chunks are LEAVE);
        // after the move that is the ETL leg's convergent upsert, and it lands after the move, not inside it.
        Fx fx = pair("importbatch");
        String doc = seedDocs(fx, 1, 2).get(0);
        String first = ch(docTexts.get(doc).get(0));

        Concurrent c = moveWith(fx, doc, () -> catalog.importChunksBatch(TENANT, doc, fx.src(),
            List.of(Map.of("position", 0, "chash", first, "chunk_index", 0))));

        assertThat(c.sawWaiter()).isTrue();
        assertThat(c.doneInsideTheMove()).isFalse();
        assertThat(failedIds(c.moveResponse())).isEmpty();
        c.future().get(30, TimeUnit.SECONDS);
        assertThat(catalog.getManifest(TENANT, doc).stream().map(m -> (String) m.get("collection")).toList())
            .containsExactly(fx.src(), fx.tgt());
    }

    @Test
    void importChunkDuringAMove_waitsForTheMove() throws Exception {
        Fx fx = pair("importone");
        String doc = seedDocs(fx, 1, 2).get(0);
        String first = ch(docTexts.get(doc).get(0));

        Concurrent c = moveWith(fx, doc, () -> catalog.importChunk(TENANT, doc, fx.src(),
            Map.of("position", 0, "chash", first, "chunk_index", 0)));

        assertThat(c.sawWaiter()).isTrue();
        assertThat(c.doneInsideTheMove()).isFalse();
        assertThat(failedIds(c.moveResponse())).isEmpty();
        c.future().get(30, TimeUnit.SECONDS);
        assertThat(catalog.getManifest(TENANT, doc).stream().map(m -> (String) m.get("collection")).toList())
            .containsExactly(fx.src(), fx.tgt());
    }

    // ═════════════════════════════════════════════════════════════════════════════
    // the rows the caller supplies are the chashes it says it read
    // ═════════════════════════════════════════════════════════════════════════════

    @Test
    void suppliedRowsThatDisagreeWithExpectedChashes_areRefusedAsACallerBug_nothingEmbeddedOrWritten() {
        Fx fx = pair("rowsmismatch");
        String doc = seedDocs(fx, 1, 3).get(0);
        Plan plan = readPlan(fx, List.of(doc));
        List<String> order = plan.expected().get(doc);
        int embedBefore = tgtEmbed.calls.get();

        List<String> reversed = new ArrayList<>(order);
        java.util.Collections.reverse(reversed);
        for (Map<String, List<String>> bad : List.of(
                Map.of(doc, reversed),
                Map.of(doc, order.subList(0, 2)),
                Map.<String, List<String>>of())) {
            assertThatThrownBy(() -> moveSvc.moveDocsCombined(TENANT, fx.src(), fx.tgt(), plan.chunks(), plan.docs(), bad))
                .isInstanceOf(IllegalArgumentException.class);
        }
        assertThat(tgtEmbed.calls.get()).as("nothing was embedded").isEqualTo(embedBefore);
        assertThat(chunkCount(fx.tgt())).isZero();
        assertThat(physical(doc)).isEqualTo(fx.src());
        assertThat(manifestCollections(doc)).containsExactly(fx.src());

        // the rows may arrive in any list order: they are compared and written by position
        List<Map<String, Object>> shuffled = new ArrayList<>(((List<?>) plan.docs().get(0).get("rows")).stream()
            .map(o -> {
                @SuppressWarnings("unchecked") Map<String, Object> m = (Map<String, Object>) o;
                return m;
            }).toList());
        java.util.Collections.reverse(shuffled);
        Plan reordered = new Plan(plan.chunks(), List.of(Map.of("doc_id", doc, "rows", shuffled)), plan.expected());
        assertThat(failedIds(execute(fx, reordered))).isEmpty();
        assertThat(catalog.getManifest(TENANT, doc).stream().map(m -> (String) m.get("chash")).toList())
            .containsExactlyElementsOf(order);
        assertThat(physical(doc)).isEqualTo(fx.tgt());
    }

    // ═════════════════════════════════════════════════════════════════════════════
    // siblings need a content type and an owner
    // ═════════════════════════════════════════════════════════════════════════════

    @Test
    void collectionsWithoutAContentTypeAreNotSiblings_andTheOwnerIsReadFromTheRowNotTheCache() {
        // The columns are NOT NULL, so a null cannot be read from the table; the registry cache is the
        // seam that can hand the check a row with one (CollectionRegistry#markKnown is its test door).
        Fx fx = pair("nullowner");
        try {
            // nexus-afkjy: the owners come from the rows, so a cached owner (here a null) no longer decides; the pair's
            // real owners agree, and the move is not refused as non-siblings.
            CollectionRegistry.markKnown(TENANT, fx.src(), new CollectionRow("knowledge", null, BGE, 768, "live", ""));
            CollectionRegistry.markKnown(TENANT, fx.tgt(), new CollectionRow("knowledge", null, MINI, 384, "live", ""));
            assertThat(String.valueOf(catchThrowable(
                    () -> moveSvc.moveDocsCombined(TENANT, fx.src(), fx.tgt(), List.of(), List.of(), Map.of()))))
                .as("a cached null owner is not read; the rows' owners agree")
                .doesNotContain("model siblings");

            CollectionRegistry.markKnown(TENANT, fx.src(), new CollectionRow(null, "o", BGE, 768, "live", ""));
            CollectionRegistry.markKnown(TENANT, fx.tgt(), new CollectionRow(null, "o", MINI, 384, "live", ""));
            assertThatThrownBy(() -> moveSvc.moveDocsCombined(TENANT, fx.src(), fx.tgt(), List.of(), List.of(), Map.of()))
                .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("model siblings");
        } finally {
            CollectionRegistry.evict(TENANT, fx.src());
            CollectionRegistry.evict(TENANT, fx.tgt());
        }
    }

    // ═════════════════════════════════════════════════════════════════════════════
    // one transaction per document: a failure after physical_collection changed leaves nothing
    // ═════════════════════════════════════════════════════════════════════════════

    @Test
    void failureAfterPhysicalCollectionIsUpdated_rollsTheWholeDocumentBack() {
        Fx fx = pair("rollback");
        List<String> docs = seedDocs(fx, 2, 3);
        String failing = docs.get(0);
        String fine = docs.get(1);
        seedAspect(fx.src(), failing, "p/f.md", "v1");
        seedHighlight(fx.src(), failing);
        List<String> chashesBefore = catalog.getManifest(TENANT, failing).stream().map(m -> (String) m.get("chash")).toList();
        // the seam fires after completeMove: physical_collection and the satellites are already updated
        catalog.setAfterMoveCompletedHookForTests(id -> {
            if (id.equals(failing)) throw new IllegalStateException("planted failure after physical_collection was updated");
        });
        Map<String, Object> r;
        try {
            r = move(fx, docs);
        } finally {
            catalog.setAfterMoveCompletedHookForTests(null);
        }

        assertThat(failedIds(r)).containsExactly(failing);
        assertThat(r.get("docs")).isEqualTo(1);
        assertThat(physical(failing)).isEqualTo(fx.src());
        assertThat(manifestCollections(failing)).containsExactly(fx.src());
        assertThat(catalog.getManifest(TENANT, failing).stream().map(m -> (String) m.get("chash")).toList())
            .containsExactlyElementsOf(chashesBefore);
        assertThat(aspectRows(failing)).containsExactly(fx.src() + "|p/f.md|v1");
        assertThat(highlightCollections(failing)).containsExactly(fx.src());
        for (String text : docTexts.get(failing)) assertThat(chunkIn(fx.tgt(), ch(text))).as("no target chunk for the rolled-back document").isFalse();
        assertThat(chunkCount(fx.tgt())).as("only the other document's three chunks").isEqualTo(3);
        // the other document is not affected by its neighbour's failure
        assertThat(physical(fine)).isEqualTo(fx.tgt());
        assertThat(manifestCollections(fine)).containsExactly(fx.tgt());
    }

    // ═════════════════════════════════════════════════════════════════════════════
    // a document with no manifest rows is compared by physical_collection
    // ═════════════════════════════════════════════════════════════════════════════

    String registerEmptyDoc(Fx fx, String name, String physicalCollection) {
        String docId = "dm." + fx.tag() + "." + name;
        catalog.upsertDocument(TENANT, Map.of("tumbler", docId, "title", "title-" + docId, "content_type", "knowledge",
            "corpus", "knowledge", "physical_collection", physicalCollection, "chunk_count", 0));
        return docId;
    }

    Map<String, Object> moveEmpty(Fx fx, List<String> docIds) {
        List<Map<String, Object>> docs = new ArrayList<>();
        Map<String, List<String>> expected = new LinkedHashMap<>();
        for (String d : docIds) {
            docs.add(Map.of("doc_id", d, "rows", List.of()));
            expected.put(d, List.of());
        }
        return moveSvc.moveDocsCombined(TENANT, fx.src(), fx.tgt(), List.of(), docs, expected).response();
    }

    @Test
    void documentWithNoManifestRows_physicalCollectionNamesSource_moves() {
        Fx fx = pair("emptymatch");
        String doc = registerEmptyDoc(fx, "e", fx.src());

        Map<String, Object> r = moveEmpty(fx, List.of(doc));

        assertThat(failedIds(r)).isEmpty();
        assertThat(r.get("docs")).isEqualTo(1);
        assertThat(physical(doc)).isEqualTo(fx.tgt());
        assertThat(manifestRows(doc)).isZero();
    }

    @Test
    void documentWithNoManifestRows_physicalCollectionNamesAnotherCollection_isSkipped() {
        Fx fx = pair("emptymismatch");
        Fx other = pair("emptyother");
        String inTarget = registerEmptyDoc(fx, "t", fx.tgt());
        String elsewhere = registerEmptyDoc(fx, "x", other.src());

        Map<String, Object> r = moveEmpty(fx, List.of(inTarget, elsewhere));

        assertThat(failedIds(r)).containsExactlyInAnyOrder(inTarget, elsewhere);
        for (Map<String, Object> f : failed(r)) assertThat(f.get("reason")).isEqualTo(MOVE_PRECONDITION_FAILED);
        assertThat(r.get("docs")).isEqualTo(0);
        assertThat(physical(inTarget)).isEqualTo(fx.tgt());
        assertThat(physical(elsewhere)).isEqualTo(other.src());
    }

    // ═════════════════════════════════════════════════════════════════════════════
    // RDR-231 step 4: the move rewrites a note's source_uri; a taken URI refuses that document alone
    // ═════════════════════════════════════════════════════════════════════════════

    /** Registers a document in the source whose source_uri is {@code uri}, written straight so a legacy spelling survives. */
    String seedNote(Fx fx, String name, String uri, List<String> texts) {
        String docId = seedDoc(fx, name, texts);
        su(ctx -> ctx.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.SOURCE_URI, uri)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(docId)).execute());
        return docId;
    }

    /** A live document in the target that holds {@code uri}; returns its tumbler. */
    String seedHolder(Fx fx, String name, String uri) {
        String docId = "dm." + fx.tag() + "." + name;
        catalog.upsertDocument(TENANT, Map.of("tumbler", docId, "title", "title-" + docId, "content_type", "knowledge",
            "corpus", "knowledge", "physical_collection", fx.tgt(), "chunk_count", 0));
        su(ctx -> ctx.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.SOURCE_URI, uri)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(docId)).execute());
        return docId;
    }

    String sourceUri(String docId) {
        return su(ctx -> ctx.select(CATALOG_DOCUMENTS.SOURCE_URI).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(docId))
            .fetchOne(CATALOG_DOCUMENTS.SOURCE_URI));
    }

    List<String> aspectUris(String docId) {
        return su(ctx -> ctx.select(DOCUMENT_ASPECTS.SOURCE_URI).from(DOCUMENT_ASPECTS)
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_ASPECTS.DOC_ID.eq(docId))
            .fetch(DOCUMENT_ASPECTS.SOURCE_URI));
    }

    List<String> highlightUris(String docId) {
        return su(ctx -> ctx.select(DOCUMENT_HIGHLIGHTS.SOURCE_URI).from(DOCUMENT_HIGHLIGHTS)
            .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId))
            .fetch(DOCUMENT_HIGHLIGHTS.SOURCE_URI));
    }

    /**
     * Points the document's aspect and highlight rows at their own URIs. They differ from the catalog row's
     * and from each other, so each is checked against its own derivation, never against the document's.
     */
    void setSatelliteUris(String docId, String aspectUri, String highlightUri) {
        su(ctx -> ctx.update(DOCUMENT_ASPECTS).set(DOCUMENT_ASPECTS.SOURCE_URI, aspectUri)
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_ASPECTS.DOC_ID.eq(docId)).execute());
        su(ctx -> ctx.update(DOCUMENT_HIGHLIGHTS).set(DOCUMENT_HIGHLIGHTS.SOURCE_URI, highlightUri)
            .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(docId)).execute());
    }

    /**
     * RDR-229 P2.10: a file-routed collection's documents carry {@code chroma://} residue and an
     * {@code nx-note://<file-routed>} value. A re-embed move onto a model sibling whose label is prefix-free leaves
     * both on their old segment, in all three tables, still classed file-routed by {@code NoteUri.isNote}, and the
     * stale-note repair skips them.
     */
    @Test
    void reembedMoveOfFileRoutedDocsOntoAPrefixFreeSibling_leavesResidueAndTheNoteValueOnTheirOldSegment() {
        String t = "p210" + seq.incrementAndGet();
        String owner = "dm" + t;
        Fx fx = new Fx(t, "docs__" + owner + "__" + BGE + "__v1", "plainlabel" + t);
        register(fx.src());
        register(fx.tgt());
        su(ctx -> ctx.update(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "docs")
            .set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MINI)
            .set(CATALOG_COLLECTIONS.DIMENSION, 384)   // the seed file stamps the registered model's width, which this row's model change leaves behind
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT))
            .and(CATALOG_COLLECTIONS.NAME.eq(fx.tgt())).execute());
        CollectionRegistry.evict(TENANT, fx.tgt());
        String residueUri = "chroma://" + fx.src() + "/a.md";
        String noteUri = "nx-note://" + fx.src() + "/b.md";
        String residue = seedNote(fx, "residue", residueUri, List.of("residue a " + fx.tag()));
        String note = seedNote(fx, "filenote", noteUri, List.of("note a " + fx.tag()));
        for (String d : List.of(residue, note)) {
            seedAspect(fx.src(), d, "p/" + d + ".md", "v1");
            seedHighlight(fx.src(), d);
        }
        setSatelliteUris(residue, residueUri, residueUri);
        setSatelliteUris(note, noteUri, noteUri);

        Map<String, Object> r = move(fx, List.of(residue, note));

        assertThat(failedIds(r)).isEmpty();
        for (String d : List.of(residue, note)) {
            String expected = d.equals(residue) ? residueUri : noteUri;
            assertThat(physical(d)).as("the document moved").isEqualTo(fx.tgt());
            assertThat(sourceUri(d)).isEqualTo(expected);
            assertThat(aspectUris(d)).containsExactly(expected);
            assertThat(highlightUris(d)).containsExactly(expected);
            assertThat(NoteUri.isNote(expected)).as("still file-routed").isFalse();
        }
        for (String row : List.of(residueUri, noteUri)) {
            assertThat(catalog.documentsBySourceUri(TENANT, row, 0, 0)).as(row).hasSize(1);
        }
        var census = catalog.repairStaleNoteUris(TENANT, false, 10_000, 10_000);
        List<String> listed = new ArrayList<>();
        for (Object bucket : ((Map<?, ?>) census.get("sample")).values()) {
            for (Object row : (List<?>) bucket) {
                listed.add((String) ((Map<?, ?>) row).get("tumbler"));
            }
        }
        assertThat(listed).as("the stale-note repair skips both values: they are not notes").doesNotContain(residue, note);
    }

    @Test
    void reembedMoveOfANote_theUriNamesTheSibling_aspectsAndHighlightsMatch_andARePutUnderTheSiblingFindsIt() {
        // RDR-231 Test Plan row 553.
        Fx fx = pair("noteuri");
        String note = seedNote(fx, "note", "nx-note://" + fx.src() + "/my-title",
            List.of("note a " + fx.tag(), "note b " + fx.tag()));
        String legacy = seedNote(fx, "legacy", "chroma://" + fx.src() + "/old-title", List.of("legacy a " + fx.tag()));
        String file = seedNote(fx, "file", "file:///tmp/" + fx.tag() + "/plain.md", List.of("file a " + fx.tag()));
        for (String d : List.of(note, legacy, file)) {
            seedAspect(fx.src(), d, "p/" + d + ".md", "v1");
            seedHighlight(fx.src(), d);
        }
        setSatelliteUris(note, "nx-note://" + fx.src() + "/p/asp-note.md", "nx-note://" + fx.src() + "/hl-note");
        setSatelliteUris(legacy, "chroma://" + fx.src() + "/p/asp-legacy.md", "chroma://" + fx.src() + "/hl-legacy");
        setSatelliteUris(file, "file:///tmp/" + fx.tag() + "/asp-file.md", "file:///tmp/" + fx.tag() + "/hl-file.md");

        Map<String, Object> r = move(fx, List.of(note, legacy, file));

        assertThat(failedIds(r)).isEmpty();
        assertThat(sourceUri(note)).isEqualTo("nx-note://" + fx.tgt() + "/my-title");
        assertThat(sourceUri(legacy)).as("P2.10: a legacy spelling is not moved; it keeps its segment")
            .isEqualTo("chroma://" + fx.src() + "/old-title");
        assertThat(sourceUri(file)).as("a non-note URI is not touched")
            .isEqualTo("file:///tmp/" + fx.tag() + "/plain.md");
        for (String d : List.of(note, legacy, file)) {
            assertThat(physical(d)).isEqualTo(fx.tgt());
        }
        // each satellite row is checked against its own derivation: a different leaf than the document's
        assertThat(aspectUris(note)).containsExactly("nx-note://" + fx.tgt() + "/p/asp-note.md");
        assertThat(highlightUris(note)).containsExactly("nx-note://" + fx.tgt() + "/hl-note");
        assertThat(aspectUris(legacy)).as("P2.10: a legacy spelling is not moved")
            .containsExactly("chroma://" + fx.src() + "/p/asp-legacy.md");
        assertThat(highlightUris(legacy)).containsExactly("chroma://" + fx.src() + "/hl-legacy");
        assertThat(aspectUris(file)).as("a non-note URI is not touched")
            .containsExactly("file:///tmp/" + fx.tag() + "/asp-file.md");
        assertThat(highlightUris(file)).containsExactly("file:///tmp/" + fx.tag() + "/hl-file.md");
        // a re-put under the sibling (store_put with the same title) derives the new URI and finds the document
        String again = catalog.registerDocument(TENANT, "dm", Map.of("title", "my-title", "content_type", "knowledge",
            "corpus", "knowledge", "physical_collection", fx.tgt(), "source_uri", "nx-note://" + fx.tgt() + "/my-title"));
        assertThat(again).isEqualTo(note);
    }

    @Test
    void reembedMoveWhereTheRewrittenUriIsTaken_refusesThatDocumentAlone_namingTheHolder_theOthersMove() {
        // RDR-231 Test Plan row 554 at the engine: the race backstop in completeMove, with no pre-check in front of it.
        Fx fx = pair("urtaken");
        String taken = seedNote(fx, "taken", "nx-note://" + fx.src() + "/clash",
            List.of("taken a " + fx.tag(), "taken b " + fx.tag()));
        String fine = seedNote(fx, "fine", "nx-note://" + fx.src() + "/free", List.of("fine a " + fx.tag()));
        seedAspect(fx.src(), taken, "p/t.md", "v1");
        seedHighlight(fx.src(), taken);
        String holder = seedHolder(fx, "holder", "nx-note://" + fx.tgt() + "/clash");

        Map<String, Object> r = move(fx, List.of(taken, fine));

        assertThat(failedIds(r)).containsExactly(taken);
        String reason = (String) failed(r).get(0).get("reason");
        assertThat(reason).isEqualTo(CatalogRepository.MOVE_SOURCE_URI_TAKEN + holder)
            .doesNotContain("internal error");
        assertThat(r.get("docs")).isEqualTo(1);
        assertThat(physical(taken)).isEqualTo(fx.src());
        assertThat(sourceUri(taken)).isEqualTo("nx-note://" + fx.src() + "/clash");
        assertThat(manifestCollections(taken)).containsExactly(fx.src());
        assertThat(aspectRows(taken)).containsExactly(fx.src() + "|p/t.md|v1");
        assertThat(highlightCollections(taken)).containsExactly(fx.src());
        assertThat(physical(fine)).isEqualTo(fx.tgt());
        assertThat(sourceUri(fine)).isEqualTo("nx-note://" + fx.tgt() + "/free");
        assertThat(sourceUri(holder)).as("the holder is untouched").isEqualTo("nx-note://" + fx.tgt() + "/clash");
    }

    @Test
    void aTombstonedDocumentHoldingTheUri_doesNotBlockTheMove() {
        Fx fx = pair("urtomb");
        String doc = seedNote(fx, "doc", "nx-note://" + fx.src() + "/was-deleted", List.of("doc a " + fx.tag()));
        String dead = seedHolder(fx, "dead", "nx-note://" + fx.tgt() + "/was-deleted");
        assertThat(catalog.deleteDocument(TENANT, dead)).isEqualTo(1);

        assertThat(catalog.moveUriHolders(TENANT, fx.src(), fx.tgt(), List.of(doc))).isEmpty();
        Map<String, Object> r = move(fx, List.of(doc));

        assertThat(failedIds(r)).isEmpty();
        assertThat(sourceUri(doc)).isEqualTo("nx-note://" + fx.tgt() + "/was-deleted");
    }

    @Test
    void aTombstonedMoverBesideALiveHolder_isNotReportedAsACollision_andIsRefusedAsTombstoned() {
        // Pinned current behaviour (critique S4): the pre-check selects live movers only, so a tombstoned mover
        // never reads as a collision; the move itself then refuses it with the typed tombstone reason.
        Fx fx = pair("urtombmover");
        String dead = seedNote(fx, "dead", "nx-note://" + fx.src() + "/clash", List.of("dead a " + fx.tag()));
        String holder = seedHolder(fx, "holder", "nx-note://" + fx.tgt() + "/clash");
        assertThat(catalog.deleteDocument(TENANT, dead)).isEqualTo(1);

        assertThat(catalog.moveUriHolders(TENANT, fx.src(), fx.tgt(), List.of(dead))).isEmpty();
        Map<String, Object> r = move(fx, List.of(dead));

        assertThat(failedIds(r)).containsExactly(dead);
        assertThat((String) failed(r).get(0).get("reason")).contains("tombstoned")
            .doesNotContain(CatalogRepository.MOVE_SOURCE_URI_TAKEN);
        assertThat(sourceUri(holder)).isEqualTo("nx-note://" + fx.tgt() + "/clash");
    }

    @Test
    void moveUriHolders_namesTheLiveHolderOfEachRewrittenNoteUri_andNothingForFreeLegacyNonNoteOrOwnUris() {
        Fx fx = pair("urholders");
        String taken = seedNote(fx, "taken", "nx-note://" + fx.src() + "/a", List.of("h a " + fx.tag()));
        String legacy = seedNote(fx, "legacy", "chroma://" + fx.src() + "/b", List.of("h b " + fx.tag()));
        String free = seedNote(fx, "free", "nx-note://" + fx.src() + "/c", List.of("h c " + fx.tag()));
        String file = seedNote(fx, "file", "file:///tmp/" + fx.tag() + "/f.md", List.of("h f " + fx.tag()));
        String h1 = seedHolder(fx, "h1", "nx-note://" + fx.tgt() + "/a");
        String h2 = seedHolder(fx, "h2", "chroma://" + fx.tgt() + "/b");

        Map<String, String> holders =
            catalog.moveUriHolders(TENANT, fx.src(), fx.tgt(), List.of(taken, legacy, free, file));

        // P2.10: a chroma:// value is never rewritten, so its would-be target holds nothing against it
        assertThat(holders).containsOnlyKeys(taken);
        assertThat(holders).containsEntry(taken, h1).doesNotContainKey(legacy).doesNotContainValue(h2);
        assertThat(catalog.moveUriHolders(TENANT, fx.src(), fx.tgt(), List.of())).isEmpty();
    }
}
