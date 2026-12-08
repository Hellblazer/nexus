// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CANARY_QUERY_RING;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHASH_REMAP;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_ORPHANED_AT;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_HIGHLIGHTS;
import static dev.nexus.service.jooq.nexus.Tables.PDF_PIPELINE;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_CENTROIDS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_META;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.jooq.binding.Vector;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

/**
 * RDR-229 P4.1 step 0, A3a (nexus-p2m1x.35, P41-A3a): the W-B triggers. On each of the 15 tables that carry a collection name column (the 17 name
 * columns of p31-checks.tsv), a BEFORE INSERT OR UPDATE row trigger sets the name from the registry by id, so a Java writer can write the id
 * only (A3b) and the name column still holds the registry's label while it exists. The retired queue is the fifteenth and is absent on a head
 * schema: its guard is tested beside the other fourteen's behaviour here.
 *
 * <p>Each table is driven twice on a fully migrated database: an INSERT that names the id and leaves the name out gets the registry's name; an
 * UPDATE that moves the id and leaves the name as it was gets the registry's name for the NEW id. Two-pair tables (chash_remap, reembed_jobs)
 * are driven on both pairs at once. A row that is written with its name is not touched (the third test).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41NameFromIdTriggersTest {

    static final String TENANT = "p41wb";
    static final String MODEL = "minilm-l6-v2-384";
    static final String NAME_A = "docs__p41wb-a__minilm-l6-v2-384__v1";
    static final String NAME_B = "docs__p41wb-b__minilm-l6-v2-384__v1";
    static final String DOC = "1.1.1";
    static final byte[] CH0 = chash(0);

    PostgreSQLContainer<?> pg;
    Connection su;
    DSLContext ctx;
    Long idA;
    Long idB;
    Long topicId;

    /** Writes one row of a table under the ids (names null: left out) and returns the condition that finds it again after the row's id moves. */
    interface Plant {
        Condition plant(DSLContext c, List<Long> ids, List<String> names, int k);
    }

    record Case(String table, Table<?> t, List<Field<String>> names, List<Field<Long>> ids, Plant plant) { }

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection s = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(s);
        }
        su = pg.createConnection("");
        su.setAutoCommit(true);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
        PgContainerHelper.insertCollection(ctx, TENANT, NAME_A, MODEL);
        PgContainerHelper.insertCollection(ctx, TENANT, NAME_B, MODEL);
        PgContainerHelper.insertCatalogDocument(ctx, TENANT, DOC);
        idA = registryId(NAME_A);
        idB = registryId(NAME_B);
        PgContainerHelper.insertChunk384(ctx, TENANT, NAME_A, CH0, vec());
        PgContainerHelper.insertChunk384(ctx, TENANT, NAME_B, CH0, vec());
        topicId = ctx.insertInto(TOPICS).set(TOPICS.TENANT_ID, TENANT).set(TOPICS.LABEL, "base").set(TOPICS.COLLECTION, NAME_A)
            .set(TOPICS.COLLECTION_ID, idA).set(TOPICS.CREATED_AT, OffsetDateTime.now()).returning(TOPICS.ID).fetchOne(TOPICS.ID);
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    private Long registryId(String name) {
        return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    static byte[] chash(int k) {
        byte[] b = new byte[32];
        b[0] = (byte) (k + 1);
        b[31] = (byte) 0x5a;
        return b;
    }

    static Vector vec() {
        float[] v = new float[384];
        v[0] = 1f;
        return Vector.of(v);
    }

    /** The 14 tables present on a head schema, each with how to plant one row. */
    List<Case> cases() {
        var now = OffsetDateTime.now();
        List<Case> all = new ArrayList<>();
        all.add(new Case("chunks", CHUNKS, List.of(CHUNKS.COLLECTION), List.of(CHUNKS.COLLECTION_ID), (c, ids, names, k) -> {
            var s = c.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, TENANT).set(CHUNKS.CHASH, chash(k)).set(CHUNKS.EMBEDDING_MODEL, MODEL)
                .set(CHUNKS.EMBEDDING_384, vec()).set(CHUNKS.CHUNK_TEXT, "t").set(CHUNKS.COLLECTION_ID, ids.get(0));
            if (names != null) s = s.set(CHUNKS.COLLECTION, names.get(0));
            s.execute();
            return CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.CHASH.eq(chash(k)));
        }));
        all.add(new Case("taxonomy_centroids", TAXONOMY_CENTROIDS, List.of(TAXONOMY_CENTROIDS.COLLECTION),
            List.of(TAXONOMY_CENTROIDS.COLLECTION_ID), (c, ids, names, k) -> {
                var s = c.insertInto(TAXONOMY_CENTROIDS).set(TAXONOMY_CENTROIDS.TENANT_ID, TENANT).set(TAXONOMY_CENTROIDS.TOPIC_ID, (long) k)
                    .set(TAXONOMY_CENTROIDS.LABEL, "l" + k).set(TAXONOMY_CENTROIDS.EMBEDDING_MODEL, MODEL)
                    .set(TAXONOMY_CENTROIDS.EMBEDDING_384, vec()).set(TAXONOMY_CENTROIDS.COLLECTION_ID, ids.get(0));
                if (names != null) s = s.set(TAXONOMY_CENTROIDS.COLLECTION, names.get(0));
                s.execute();
                return TAXONOMY_CENTROIDS.TENANT_ID.eq(TENANT).and(TAXONOMY_CENTROIDS.TOPIC_ID.eq((long) k));
            }));
        all.add(new Case("catalog_document_chunks", CATALOG_DOCUMENT_CHUNKS, List.of(CATALOG_DOCUMENT_CHUNKS.COLLECTION),
            List.of(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID), (c, ids, names, k) -> {
                var s = c.insertInto(CATALOG_DOCUMENT_CHUNKS).set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, TENANT)
                    .set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, DOC).set(CATALOG_DOCUMENT_CHUNKS.POSITION, k).set(CATALOG_DOCUMENT_CHUNKS.CHASH, CH0)
                    .set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, k).set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, MODEL)
                    .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, ids.get(0));
                if (names != null) s = s.set(CATALOG_DOCUMENT_CHUNKS.COLLECTION, names.get(0));
                s.execute();
                return CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(DOC))
                    .and(CATALOG_DOCUMENT_CHUNKS.POSITION.eq(k));
            }));
        all.add(new Case("chunk_orphaned_at", CHUNK_ORPHANED_AT, List.of(CHUNK_ORPHANED_AT.COLLECTION),
            List.of(CHUNK_ORPHANED_AT.COLLECTION_ID), (c, ids, names, k) -> {
                // a chunk written without an owner is orphaned by the engine's own trigger: clear those rows so the fixture's key is free
                c.deleteFrom(CHUNK_ORPHANED_AT).where(CHUNK_ORPHANED_AT.TENANT_ID.eq(TENANT)).execute();
                var s = c.insertInto(CHUNK_ORPHANED_AT).set(CHUNK_ORPHANED_AT.TENANT_ID, TENANT).set(CHUNK_ORPHANED_AT.CHASH, CH0)
                    .set(CHUNK_ORPHANED_AT.EMBEDDING_MODEL, MODEL).set(CHUNK_ORPHANED_AT.ORPHANED_AT, now)
                    .set(CHUNK_ORPHANED_AT.COLLECTION_ID, ids.get(0));
                if (names != null) s = s.set(CHUNK_ORPHANED_AT.COLLECTION, names.get(0));
                s.execute();
                return CHUNK_ORPHANED_AT.TENANT_ID.eq(TENANT).and(CHUNK_ORPHANED_AT.CHASH.eq(CH0));
            }));
        all.add(new Case("topic_assignments", TOPIC_ASSIGNMENTS, List.of(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION),
            List.of(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID), (c, ids, names, k) -> {
                var s = c.insertInto(TOPIC_ASSIGNMENTS).set(TOPIC_ASSIGNMENTS.TENANT_ID, TENANT).set(TOPIC_ASSIGNMENTS.DOC_ID, CH0)
                    .set(TOPIC_ASSIGNMENTS.TOPIC_ID, topicId).set(TOPIC_ASSIGNMENTS.EMBEDDING_MODEL, MODEL)
                    .set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, ids.get(0));
                if (names != null) s = s.set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION, names.get(0));
                s.execute();
                return TOPIC_ASSIGNMENTS.TENANT_ID.eq(TENANT).and(TOPIC_ASSIGNMENTS.DOC_ID.eq(CH0));
            }));
        all.add(new Case("document_aspects", DOCUMENT_ASPECTS, List.of(DOCUMENT_ASPECTS.COLLECTION), List.of(DOCUMENT_ASPECTS.COLLECTION_ID),
            (c, ids, names, k) -> {
                var s = c.insertInto(DOCUMENT_ASPECTS).set(DOCUMENT_ASPECTS.TENANT_ID, TENANT).set(DOCUMENT_ASPECTS.SOURCE_PATH, "p" + k)
                    .set(DOCUMENT_ASPECTS.EXTRACTED_AT, now).set(DOCUMENT_ASPECTS.MODEL_VERSION, "v").set(DOCUMENT_ASPECTS.EXTRACTOR_NAME, "x")
                    .set(DOCUMENT_ASPECTS.SOURCE_URI, "file:///p" + k).set(DOCUMENT_ASPECTS.DOC_ID, DOC)
                    .set(DOCUMENT_ASPECTS.COLLECTION_ID, ids.get(0));
                if (names != null) s = s.set(DOCUMENT_ASPECTS.COLLECTION, names.get(0));
                s.execute();
                return DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT).and(DOCUMENT_ASPECTS.SOURCE_PATH.eq("p" + k));
            }));
        all.add(new Case("topics", TOPICS, List.of(TOPICS.COLLECTION), List.of(TOPICS.COLLECTION_ID), (c, ids, names, k) -> {
            var s = c.insertInto(TOPICS).set(TOPICS.TENANT_ID, TENANT).set(TOPICS.LABEL, "l" + k).set(TOPICS.CREATED_AT, now)
                .set(TOPICS.COLLECTION_ID, ids.get(0));
            if (names != null) s = s.set(TOPICS.COLLECTION, names.get(0));
            s.execute();
            return TOPICS.TENANT_ID.eq(TENANT).and(TOPICS.LABEL.eq("l" + k));
        }));
        all.add(new Case("taxonomy_meta", TAXONOMY_META, List.of(TAXONOMY_META.COLLECTION), List.of(TAXONOMY_META.COLLECTION_ID),
            (c, ids, names, k) -> {
                var s = c.insertInto(TAXONOMY_META).set(TAXONOMY_META.TENANT_ID, TENANT).set(TAXONOMY_META.COLLECTION_ID, ids.get(0));
                if (names != null) s = s.set(TAXONOMY_META.COLLECTION, names.get(0));
                s.execute();
                return TAXONOMY_META.TENANT_ID.eq(TENANT);
            }));
        all.add(new Case("document_highlights", DOCUMENT_HIGHLIGHTS, List.of(DOCUMENT_HIGHLIGHTS.COLLECTION),
            List.of(DOCUMENT_HIGHLIGHTS.COLLECTION_ID), (c, ids, names, k) -> {
                var s = c.insertInto(DOCUMENT_HIGHLIGHTS).set(DOCUMENT_HIGHLIGHTS.TENANT_ID, TENANT).set(DOCUMENT_HIGHLIGHTS.DOC_ID, DOC)
                    .set(DOCUMENT_HIGHLIGHTS.SOURCE_URI, "u" + k).set(DOCUMENT_HIGHLIGHTS.INGESTED_AT, now)
                    .set(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, ids.get(0));
                if (names != null) s = s.set(DOCUMENT_HIGHLIGHTS.COLLECTION, names.get(0));
                s.execute();
                return DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT).and(DOCUMENT_HIGHLIGHTS.SOURCE_URI.eq("u" + k));
            }));
        all.add(new Case("canary_query_ring", CANARY_QUERY_RING, List.of(CANARY_QUERY_RING.COLLECTION),
            List.of(CANARY_QUERY_RING.COLLECTION_ID), (c, ids, names, k) -> {
                var s = c.insertInto(CANARY_QUERY_RING).set(CANARY_QUERY_RING.TENANT_ID, TENANT).set(CANARY_QUERY_RING.EMBEDDING_MODEL, MODEL)
                    .set(CANARY_QUERY_RING.EMBEDDING_384, vec()).set(CANARY_QUERY_RING.VECTOR_DIGEST, chash(k))
                    .set(CANARY_QUERY_RING.ADDED_AT, now).set(CANARY_QUERY_RING.COLLECTION_ID, ids.get(0));
                if (names != null) s = s.set(CANARY_QUERY_RING.COLLECTION, names.get(0));
                s.execute();
                return CANARY_QUERY_RING.TENANT_ID.eq(TENANT).and(CANARY_QUERY_RING.VECTOR_DIGEST.eq(chash(k)));
            }));
        all.add(new Case("catalog_documents", CATALOG_DOCUMENTS, List.of(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION),
            List.of(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID), (c, ids, names, k) -> {
                var s = c.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, "9.9." + k)
                    .set(CATALOG_DOCUMENTS.TITLE, "t" + k).set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, ids.get(0));
                if (names != null) s = s.set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION, names.get(0));
                s.execute();
                return CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT).and(CATALOG_DOCUMENTS.TUMBLER.eq("9.9." + k));
            }));
        all.add(new Case("chash_remap", CHASH_REMAP, List.of(CHASH_REMAP.SOURCE_COLLECTION, CHASH_REMAP.TARGET_COLLECTION),
            List.of(CHASH_REMAP.SOURCE_COLLECTION_ID, CHASH_REMAP.TARGET_COLLECTION_ID), (c, ids, names, k) -> {
                var s = c.insertInto(CHASH_REMAP).set(CHASH_REMAP.TENANT_ID, TENANT).set(CHASH_REMAP.OLD_ID, "o" + k)
                    .set(CHASH_REMAP.NEW_CHASH, chash(k)).set(CHASH_REMAP.CREATED_AT, now).set(CHASH_REMAP.PROVENANCE, "p")
                    .set(CHASH_REMAP.SOURCE_COLLECTION_ID, ids.get(0)).set(CHASH_REMAP.TARGET_COLLECTION_ID, ids.get(1));
                if (names != null) s = s.set(CHASH_REMAP.SOURCE_COLLECTION, names.get(0)).set(CHASH_REMAP.TARGET_COLLECTION, names.get(1));
                s.execute();
                return CHASH_REMAP.TENANT_ID.eq(TENANT).and(CHASH_REMAP.OLD_ID.eq("o" + k));
            }));
        all.add(new Case("pdf_pipeline", PDF_PIPELINE, List.of(PDF_PIPELINE.COLLECTION), List.of(PDF_PIPELINE.COLLECTION_ID),
            (c, ids, names, k) -> {
                var s = c.insertInto(PDF_PIPELINE).set(PDF_PIPELINE.TENANT_ID, TENANT).set(PDF_PIPELINE.CONTENT_HASH, "h" + k)
                    .set(PDF_PIPELINE.PDF_PATH, "/p" + k).set(PDF_PIPELINE.STARTED_AT, now).set(PDF_PIPELINE.UPDATED_AT, now)
                    .set(PDF_PIPELINE.COLLECTION_ID, ids.get(0));
                if (names != null) s = s.set(PDF_PIPELINE.COLLECTION, names.get(0));
                s.execute();
                return PDF_PIPELINE.TENANT_ID.eq(TENANT).and(PDF_PIPELINE.CONTENT_HASH.eq("h" + k));
            }));
        all.add(new Case("reembed_jobs", REEMBED_JOBS, List.of(REEMBED_JOBS.SOURCE_COLLECTION, REEMBED_JOBS.TARGET_COLLECTION),
            List.of(REEMBED_JOBS.SOURCE_COLLECTION_ID, REEMBED_JOBS.TARGET_COLLECTION_ID), (c, ids, names, k) -> {
                UUID job = UUID.nameUUIDFromBytes(("p41wb-" + k).getBytes());
                var s = c.insertInto(REEMBED_JOBS).set(REEMBED_JOBS.TENANT_ID, TENANT).set(REEMBED_JOBS.JOB_ID, job)
                    .set(REEMBED_JOBS.STATE, "planned").set(REEMBED_JOBS.STARTED_AT, now).set(REEMBED_JOBS.UPDATED_AT, now)
                    .set(REEMBED_JOBS.SOURCE_COLLECTION_ID, ids.get(0)).set(REEMBED_JOBS.TARGET_COLLECTION_ID, ids.get(1));
                if (names != null) s = s.set(REEMBED_JOBS.SOURCE_COLLECTION, names.get(0)).set(REEMBED_JOBS.TARGET_COLLECTION, names.get(1));
                s.execute();
                return REEMBED_JOBS.TENANT_ID.eq(TENANT).and(REEMBED_JOBS.JOB_ID.eq(job));
            }));
        return all;
    }

    private List<Long> idsFor(Case c, Long first, Long second) {
        return c.ids().size() == 1 ? List.of(first) : List.of(first, second);
    }

    private List<String> namesOf(DSLContext c, Case cs, Condition row) {
        var rec = c.select(cs.names()).from(cs.t()).where(row).fetchOne();
        List<String> out = new ArrayList<>();
        for (int i = 0; i < cs.names().size(); i++) out.add(rec.get(i, String.class));
        return out;
    }

    private void remove(Case cs, Condition row) {
        ctx.deleteFrom(cs.t()).where(row).execute();
    }

    @Test
    void thereAreFourteenTablesHereAndTheFifteenthIsTheRetiredQueue() {
        assertThat(cases()).as("the head schema carries 14 of the 15 tables; the queue is retired").hasSize(14);
        for (Case cs : cases()) {
            assertThat(PgCatalogProbes.routineExists(ctx, "nexus", cs.table() + "_name_from_id"))
                .as("nexus.%s_name_from_id() exists", cs.table()).isTrue();
        }
        assertThat(PgCatalogProbes.tableExists(ctx, "nexus", "aspect_extraction_queue")).as("premise: the queue is absent on a head schema").isFalse();
        assertThat(PgCatalogProbes.routineExists(ctx, "nexus", "aspect_extraction_queue_name_from_id"))
            .as("the queue's guard created nothing without the table").isFalse();
    }

    @Test
    void anInsertThatNamesTheIdAndLeavesTheNameOutGetsTheRegistryName() {
        for (Case cs : cases()) {
            Condition row = cs.plant().plant(ctx, idsFor(cs, idA, idB), null, 100);
            assertThat(namesOf(ctx, cs, row)).as("%s: an id-only INSERT takes the registry's name for the id", cs.table())
                .isEqualTo(cs.ids().size() == 1 ? List.of(NAME_A) : List.of(NAME_A, NAME_B));
            remove(cs, row);
        }
    }

    @Test
    void anUpdateThatMovesTheIdAndLeavesTheNameAsItWasGetsTheRegistryNameForTheNewId() {
        for (Case cs : cases()) {
            // planted under B (and A for a second pair) with both name and id, as every writer does today
            Condition row = cs.plant().plant(ctx, idsFor(cs, idB, idA), cs.ids().size() == 1 ? List.of(NAME_B) : List.of(NAME_B, NAME_A), 101);
            assertThat(namesOf(ctx, cs, row)).as("%s: premise: the row carries B's name", cs.table())
                .isEqualTo(cs.ids().size() == 1 ? List.of(NAME_B) : List.of(NAME_B, NAME_A));
            var up = ctx.update(cs.t()).set(cs.ids().get(0), idA);
            var upMore = cs.ids().size() == 1 ? up : up.set(cs.ids().get(1), idB);
            upMore.where(row).execute();
            assertThat(namesOf(ctx, cs, row)).as("%s: an id-only UPDATE takes the registry's name for the new id", cs.table())
                .isEqualTo(cs.ids().size() == 1 ? List.of(NAME_A) : List.of(NAME_A, NAME_B));
            remove(cs, row);
        }
    }

    @Test
    void aRowWrittenWithItsNameIsNotTouched() {
        for (Case cs : cases()) {
            Condition row = cs.plant().plant(ctx, idsFor(cs, idA, idB), cs.ids().size() == 1 ? List.of(NAME_A) : List.of(NAME_A, NAME_B), 102);
            assertThat(namesOf(ctx, cs, row)).as("%s: name and id together, as today's writers write them", cs.table())
                .isEqualTo(cs.ids().size() == 1 ? List.of(NAME_A) : List.of(NAME_A, NAME_B));
            remove(cs, row);
        }
    }
}
