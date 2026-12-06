// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_HIGHLIGHTS;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PostDropWriterEnv;
import dev.nexus.service.datamove.Gate3;
import org.jooq.JSONB;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.time.OffsetDateTime;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): the id stamps of {@link CatalogIdStamps} and the manifest fill's UPDATE ({@link ManifestFill#updateStatement}) on the
 * store P4.1 leaves, where {@code catalog_document_chunks.collection}, {@code catalog_documents.physical_collection}, {@code document_aspects.collection},
 * {@code document_highlights.collection}, the registry's {@code superseded_by} and the two cascaded name columns are gone. From gate 3 each stamp keeps
 * the id as it stands and reads no name column; a statement that still reads one fails 42703. The environment is {@link PostDropWriterEnv#start}: POST5
 * with the registry's text column back, bare and nullable, because the seed helpers resolve a label through the registry's own reads (another branch's);
 * nothing under test here reads or writes that column, and a statement that names one of the other dropped columns fails.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41IdStampsPostDropTest {

    private static final String TENANT = "a3b-stamps";
    private static final OffsetDateTime NOW = OffsetDateTime.parse("2026-12-06T00:00:00Z");
    private static final String STAMP = "2026-10-01T11:59:00+00:00";
    private static final Gate3 LATCHED = () -> true;

    private PostDropWriterEnv world;
    private int seq;

    @BeforeAll
    void boot() throws Exception {
        world = PostDropWriterEnv.start();
    }

    @AfterAll
    void stop() {
        if (world != null) {
            world.close();
        }
    }

    private String label(String tag) {
        return "knowledge__a3b" + tag + (seq++) + "__bge-base-en-v15-768__v1";
    }

    private String model(long collectionId) {
        return world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(collectionId)).fetchOne(CATALOG_COLLECTIONS.EMBEDDING_MODEL));
    }

    /** One document of {@code collectionId} with one manifest row at position 0 (legacy: no labels, no spans) over a chunk whose metadata is {@code metadata}. */
    private String manifested(long collectionId, String metadata) {
        String doc = "a3b-doc-" + (seq++);
        String chash = Chash.ofText(doc).toHex();
        world.document(TENANT, doc);
        world.su(ctx -> ctx.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.INDEXED_AT, OffsetDateTime.parse("2026-10-01T12:00:00+00:00"))
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(doc)).execute());
        world.chunk(TENANT, collectionId, chash);
        world.su(ctx -> ctx.update(CHUNKS).set(CHUNKS.METADATA, JSONB.valueOf(metadata))
            .where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.COLLECTION_ID.eq(collectionId))
            .and(CHUNKS.CHASH.eq(Chash.fromHex(chash).toBytes())).execute());
        world.su(ctx -> ctx.insertInto(CATALOG_DOCUMENT_CHUNKS)
            .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, TENANT).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
            .set(CATALOG_DOCUMENT_CHUNKS.POSITION, 0).set(CATALOG_DOCUMENT_CHUNKS.CHASH, Chash.fromHex(chash).toBytes())
            .set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, 0).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, collectionId)
            .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, model(collectionId)).execute());
        return doc;
    }

    private int fill(ManifestFillableCount.Kind kind, String doc) {
        return world.scope.withTenant(TENANT, ctx ->
            ManifestFill.updateStatement(ctx, TENANT, kind, null, new ManifestFill.Cursor(doc, 0), false, LATCHED).execute());
    }

    private record Filled(Boolean labelsWritten, String title, String type, Integer lineStart, Long collectionId) { }

    private Filled filled(String doc) {
        return world.su(ctx -> {
            var r = ctx.select(CATALOG_DOCUMENT_CHUNKS.LABELS_WRITTEN, CATALOG_DOCUMENT_CHUNKS.SECTION_TITLE, CATALOG_DOCUMENT_CHUNKS.SECTION_TYPE,
                    CATALOG_DOCUMENT_CHUNKS.LINE_START, CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID).from(CATALOG_DOCUMENT_CHUNKS)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(doc)).fetchOne();
            return new Filled(r.value1(), r.value2(), r.value3(), r.value4(), r.value5());
        });
    }

    @Test
    void theLabelsFill_writesTheLabelsAndKeepsTheRowsId_withNoNameColumnToRead() {
        long cid = world.collection(TENANT, label("fl"));
        String doc = manifested(cid, "{\"section_title\":\"Intro\",\"indexed_at\":\"" + STAMP + "\"}");

        assertThat(fill(ManifestFillableCount.Kind.LABELS, doc)).as("one manifest row filled").isEqualTo(1);

        assertThat(filled(doc)).isEqualTo(new Filled(true, "Intro", "", null, cid));
    }

    @Test
    void theSpansFill_writesTheSpansAndKeepsTheRowsId_withNoNameColumnToRead() {
        long cid = world.collection(TENANT, label("fs"));
        String doc = manifested(cid, "{\"line_start\":5,\"indexed_at\":\"" + STAMP + "\"}");

        assertThat(fill(ManifestFillableCount.Kind.SPANS, doc)).as("one manifest row filled").isEqualTo(1);

        assertThat(filled(doc)).isEqualTo(new Filled(false, null, null, 5, cid));
    }

    @Test
    void keepDocumentId_keepsTheDocumentsId_withNoNameColumnToRead() {
        long cid = world.collection(TENANT, label("kd"));
        String doc = "a3b-kd-" + (seq++);
        world.document(TENANT, doc);
        world.su(ctx -> ctx.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, cid)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(doc)).execute());

        int n = world.scope.withTenant(TENANT, ctx -> ctx.update(CATALOG_DOCUMENTS)
            .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, CatalogIdStamps.keepDocumentId(LATCHED))
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(doc)).execute());

        assertThat(n).isEqualTo(1);
        Long stored = world.su(ctx -> ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(doc))
            .fetchOne(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID));
        assertThat(stored).isEqualTo(cid);
    }

    @Test
    void keepAspectIdAndKeepHighlightId_keepTheRowsId_withNoNameColumnToRead() {
        long cid = world.collection(TENANT, label("ka"));
        String doc = "a3b-ka-" + (seq++);
        world.document(TENANT, doc);
        world.su(ctx -> ctx.insertInto(DOCUMENT_ASPECTS)
            .set(DOCUMENT_ASPECTS.TENANT_ID, TENANT).set(DOCUMENT_ASPECTS.COLLECTION_ID, cid)
            .set(DOCUMENT_ASPECTS.SOURCE_PATH, "a3b/" + doc).set(DOCUMENT_ASPECTS.PROPOSED_METHOD, "a3b")
            .set(DOCUMENT_ASPECTS.EXTRACTED_AT, NOW).set(DOCUMENT_ASPECTS.MODEL_VERSION, "test-model")
            .set(DOCUMENT_ASPECTS.EXTRACTOR_NAME, "test-extractor").set(DOCUMENT_ASPECTS.SOURCE_URI, "a3b://" + doc)
            .set(DOCUMENT_ASPECTS.DOC_ID, doc).execute());
        world.su(ctx -> ctx.insertInto(DOCUMENT_HIGHLIGHTS)
            .set(DOCUMENT_HIGHLIGHTS.TENANT_ID, TENANT).set(DOCUMENT_HIGHLIGHTS.DOC_ID, doc)
            .set(DOCUMENT_HIGHLIGHTS.SOURCE_URI, "a3b://" + doc).set(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, cid)
            .set(DOCUMENT_HIGHLIGHTS.INGESTED_AT, NOW).execute());

        int aspects = world.scope.withTenant(TENANT, ctx -> ctx.update(DOCUMENT_ASPECTS)
            .set(DOCUMENT_ASPECTS.COLLECTION_ID, CatalogIdStamps.keepAspectId(LATCHED))
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_ASPECTS.DOC_ID.eq(doc)).execute());
        int highlights = world.scope.withTenant(TENANT, ctx -> ctx.update(DOCUMENT_HIGHLIGHTS)
            .set(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, CatalogIdStamps.keepHighlightId(LATCHED))
            .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(doc)).execute());

        assertThat(aspects).isEqualTo(1);
        assertThat(highlights).isEqualTo(1);
        Long aspectId = world.su(ctx -> ctx.select(DOCUMENT_ASPECTS.COLLECTION_ID).from(DOCUMENT_ASPECTS)
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_ASPECTS.DOC_ID.eq(doc)).fetchOne(DOCUMENT_ASPECTS.COLLECTION_ID));
        Long highlightId = world.su(ctx -> ctx.select(DOCUMENT_HIGHLIGHTS.COLLECTION_ID).from(DOCUMENT_HIGHLIGHTS)
            .where(DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT)).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq(doc)).fetchOne(DOCUMENT_HIGHLIGHTS.COLLECTION_ID));
        assertThat(aspectId).isEqualTo(cid);
        assertThat(highlightId).isEqualTo(cid);
    }

    @Test
    void keepSupersededId_keepsALiveRowsNullAndATombstonesSuccessor_withNoTextColumnToRead() {
        long live = world.registry(TENANT, label("kl"), "kl-live-owner");
        long successor = world.registry(TENANT, label("ks"), "kl-succ-owner");
        long tombstone = world.registry(TENANT, label("kt"), "kl-tomb-owner");
        world.su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successor)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(tombstone)).execute());

        int n = world.scope.withTenant(TENANT, ctx -> ctx.update(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CatalogIdStamps.keepSupersededId(true))
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.in(live, tombstone)).execute());

        assertThat(n).isEqualTo(2);
        assertThat(successorOf(live)).as("a live row stays live").isNull();
        assertThat(successorOf(tombstone)).as("a tombstone keeps its successor").isEqualTo(successor);
    }

    private Long successorOf(long id) {
        return world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
    }

    @Test
    void repairCascadedIds_fromGate3HasNoCascadeByNameToRepair_andWritesNothing() {
        long src = world.collection(TENANT, label("rs"));
        long tgt = world.collection(TENANT, label("rt"));
        String chash = Chash.ofText("a3b-rc-" + (seq++)).toHex();
        world.chunk(TENANT, src, chash);
        long topic = world.su(ctx -> ctx.insertInto(TOPICS, TOPICS.TENANT_ID, TOPICS.LABEL, TOPICS.DOC_COUNT, TOPICS.REVIEW_STATUS,
                TOPICS.COLLECTION_ID, TOPICS.CREATED_AT)
            .values(TENANT, "a3b-rc-topic", 0, "pending", src, NOW).returningResult(TOPICS.ID).fetchOne().get(TOPICS.ID));
        world.su(ctx -> ctx.insertInto(TOPIC_ASSIGNMENTS, TOPIC_ASSIGNMENTS.TENANT_ID, TOPIC_ASSIGNMENTS.DOC_ID, TOPIC_ASSIGNMENTS.TOPIC_ID,
                TOPIC_ASSIGNMENTS.ASSIGNED_BY, TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, TOPIC_ASSIGNMENTS.ASSIGNED_AT, TOPIC_ASSIGNMENTS.EMBEDDING_MODEL)
            .values(TENANT, Chash.fromHex(chash).toBytes(), topic, "hdbscan", src, NOW, model(src)).execute());

        world.scope.withTenant(TENANT, ctx -> {
            CatalogIdStamps.repairCascadedIds(ctx, TENANT, "unused-label", tgt, LATCHED);
            return null;
        });

        Long assigned = world.su(ctx -> ctx.select(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID).from(TOPIC_ASSIGNMENTS)
            .where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(TENANT)).and(TOPIC_ASSIGNMENTS.TOPIC_ID.eq(topic))
            .fetchOne(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID));
        assertThat(assigned).as("the assignment is as it was").isEqualTo(src);
    }
}
