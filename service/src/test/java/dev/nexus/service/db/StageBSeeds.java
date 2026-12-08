// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.CollectionIdSeeds;
import dev.nexus.service.jooq.binding.Vector;
import org.jooq.DSLContext;

import java.time.OffsetDateTime;
import java.util.UUID;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CHASH_REMAP;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_HIGHLIGHTS;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;

/**
 * Rows for the P4.0 stage B tests of the chash, remap and re-embed readers ({@link PostDropStore}): written through the superuser
 * while the name columns still exist, so each row carries its id and its name, and read back after the shape drops the names.
 *
 * <p>One tenant, five collections: {@link #A} and {@link #B} are live and hold chunks, {@link #C} and {@link #E} are live and empty, {@link #D}
 * is registered while the rows are written and deleted by {@link #deleteDelta} (a ledger row of a collection that is gone keeps its
 * id and, before the drop, its name).
 *
 * <p>The chunks: A holds c1, c2, c3 and B holds c1, c4. The documents: {@code own-A} (live, manifest A: c1, c2), {@code d-nm} (live,
 * homed at A, no manifest), {@code d-else} (live, homed at A, manifest B: c4), {@code d-tomb} (soft-deleted, homed at A, manifest A:
 * c3), {@code own-B} (live, manifest B: c1).
 */
final class StageBSeeds {

    static final String TENANT = "sbs-tenant";
    static final String A = "docs__sbs-alpha__minilm-l6-v2-384__v1";
    static final String B = "docs__sbs-beta__minilm-l6-v2-384__v1";
    static final String C = "docs__sbs-gamma__minilm-l6-v2-384__v1";
    static final String D = "docs__sbs-delta__minilm-l6-v2-384__v1";
    static final String E = "docs__sbs-eps__minilm-l6-v2-384__v1";
    static final String MODEL = "minilm-l6-v2-384";

    static final UUID JOB_RUNNING_A_TO_B = UUID.fromString("00000000-0000-0000-0000-0000000000a1");
    static final UUID JOB_DONE_C_TO_D = UUID.fromString("00000000-0000-0000-0000-0000000000a2");
    static final UUID JOB_DONE_B_TO_A = UUID.fromString("00000000-0000-0000-0000-0000000000a3");

    /** A running job on collections no other test reads, so the one test that walks a job through its states touches nothing else. */
    static final UUID JOB_RUNNING_E_TO_C = UUID.fromString("00000000-0000-0000-0000-0000000000a4");

    static final long TOPIC_OF_A = 9001L;

    private StageBSeeds() { /* static */ }

    static Chash c(int n) {
        return Chash.ofText("sbs-c" + n);
    }

    /** The four collections, registered with the 384-wide model. */
    static void register(DSLContext ctx) {
        for (String name : new String[] {A, B, C, D, E}) {
            PgContainerHelper.insertCollection(ctx, TENANT, name);
        }
    }

    static void chunks(DSLContext ctx) {
        register(ctx);
        for (int n : new int[] {1, 2, 3}) {
            PgContainerHelper.insertChunk384(ctx, TENANT, A, c(n).toBytes(), vector());
        }
        for (int n : new int[] {1, 4}) {
            PgContainerHelper.insertChunk384(ctx, TENANT, B, c(n).toBytes(), vector());
        }
    }

    /** Documents, manifest rows, aspects, highlights, topics and assignments over {@link #chunks}. */
    static void documents(DSLContext ctx) {
        chunks(ctx);
        PgContainerHelper.ownChunks(ctx, TENANT, A, c(1).toHex(), c(2).toHex());          // own-sbs-alpha
        PgContainerHelper.ownChunks(ctx, TENANT, B, c(1).toHex());                        // own-sbs-beta
        CollectionIdSeeds.ownerDocument(ctx, TENANT, "d-nm", A);
        CollectionIdSeeds.ownerDocument(ctx, TENANT, "d-else", A);
        CollectionIdSeeds.manifestRows(ctx, TENANT, "d-else", B, 0, c(4).toHex());
        CollectionIdSeeds.ownerDocument(ctx, TENANT, "d-tomb", A);
        CollectionIdSeeds.manifestRows(ctx, TENANT, "d-tomb", A, 0, c(3).toHex());
        ctx.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.DELETED_AT, OffsetDateTime.now())
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq("d-tomb")).execute();

        long idA = CollectionIds.require(ctx, TENANT, A);
        long idB = CollectionIds.require(ctx, TENANT, B);
        for (String doc : new String[] {"own-" + A, "d-tomb"}) {
            ctx.insertInto(DOCUMENT_ASPECTS, DOCUMENT_ASPECTS.TENANT_ID, DOCUMENT_ASPECTS.COLLECTION, DOCUMENT_ASPECTS.SOURCE_PATH,
                    DOCUMENT_ASPECTS.EXTRACTED_AT, DOCUMENT_ASPECTS.MODEL_VERSION, DOCUMENT_ASPECTS.EXTRACTOR_NAME, DOCUMENT_ASPECTS.DOC_ID,
                    DOCUMENT_ASPECTS.SOURCE_URI, DOCUMENT_ASPECTS.COLLECTION_ID)
                .values(TENANT, A, "/p/" + doc + ".md", OffsetDateTime.now(), "v1", "docling", doc, "file:///p/" + doc + ".md", idA)
                .execute();
            ctx.insertInto(DOCUMENT_HIGHLIGHTS, DOCUMENT_HIGHLIGHTS.TENANT_ID, DOCUMENT_HIGHLIGHTS.DOC_ID, DOCUMENT_HIGHLIGHTS.COLLECTION,
                    DOCUMENT_HIGHLIGHTS.SOURCE_URI, DOCUMENT_HIGHLIGHTS.HIGHLIGHTS_MD, DOCUMENT_HIGHLIGHTS.INGESTED_AT,
                    DOCUMENT_HIGHLIGHTS.COLLECTION_ID)
                .values(TENANT, doc, A, "file:///p/" + doc + "-hl", "hi", OffsetDateTime.now(), idA)
                .execute();
        }
        ctx.insertInto(TOPICS, TOPICS.ID, TOPICS.TENANT_ID, TOPICS.LABEL, TOPICS.COLLECTION, TOPICS.DOC_COUNT, TOPICS.CREATED_AT,
                TOPICS.REVIEW_STATUS, TOPICS.COLLECTION_ID)
            .values(TOPIC_OF_A, TENANT, "topic-of-a", A, 0, OffsetDateTime.now(), "pending", idA)
            .execute();
        // an assignment of A's own chunk to A's topic, and one of B's chunk to it (the cascade of A's delete would take that one)
        ctx.insertInto(TOPIC_ASSIGNMENTS, TOPIC_ASSIGNMENTS.TENANT_ID, TOPIC_ASSIGNMENTS.DOC_ID, TOPIC_ASSIGNMENTS.TOPIC_ID,
                TOPIC_ASSIGNMENTS.ASSIGNED_BY, TOPIC_ASSIGNMENTS.SOURCE_COLLECTION, TOPIC_ASSIGNMENTS.ASSIGNED_AT,
                TOPIC_ASSIGNMENTS.EMBEDDING_MODEL, TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID)
            .values(TENANT, c(2).toBytes(), TOPIC_OF_A, "projection", A, OffsetDateTime.now(), MODEL, idA)
            .values(TENANT, c(4).toBytes(), TOPIC_OF_A, "projection", B, OffsetDateTime.now(), MODEL, idB)
            .execute();
    }

    /** chash_remap facts: A to B (o1, o2), A to D (o5), B to A (o3), D to A (o6); and the three re-embed jobs. */
    static void ledgers(DSLContext ctx) {
        register(ctx);
        long idA = CollectionIds.require(ctx, TENANT, A);
        long idB = CollectionIds.require(ctx, TENANT, B);
        long idC = CollectionIds.require(ctx, TENANT, C);
        long idD = CollectionIds.require(ctx, TENANT, D);
        long idE = CollectionIds.require(ctx, TENANT, E);
        remap(ctx, A, idA, "o1", 1, B, idB);
        remap(ctx, A, idA, "o2", 2, B, idB);
        remap(ctx, A, idA, "o5", 5, D, idD);
        remap(ctx, B, idB, "o3", 3, A, idA);
        remap(ctx, D, idD, "o6", 6, A, idA);

        OffsetDateTime t0 = OffsetDateTime.now().minusMinutes(10);
        job(ctx, JOB_RUNNING_A_TO_B, A, idA, B, idB, "running", t0);
        job(ctx, JOB_DONE_C_TO_D, C, idC, D, idD, "done", t0.plusSeconds(1));
        job(ctx, JOB_DONE_B_TO_A, B, idB, A, idA, "done", t0.plusSeconds(2));
        job(ctx, JOB_RUNNING_E_TO_C, E, idE, C, idC, "running", t0.plusSeconds(3));
    }

    /** The registry row of {@link #D} is deleted: the ledger rows that name it keep its id and no label. */
    static void deleteDelta(DSLContext ctx) {
        ctx.deleteFrom(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(D)).execute();
    }

    private static void remap(DSLContext ctx, String source, long sourceId, String oldId, int newChashSeed, String target, long targetId) {
        ctx.insertInto(CHASH_REMAP, CHASH_REMAP.TENANT_ID, CHASH_REMAP.SOURCE_COLLECTION, CHASH_REMAP.OLD_ID, CHASH_REMAP.NEW_CHASH,
                CHASH_REMAP.TARGET_COLLECTION, CHASH_REMAP.CREATED_AT, CHASH_REMAP.PROVENANCE, CHASH_REMAP.SOURCE_COLLECTION_ID,
                CHASH_REMAP.TARGET_COLLECTION_ID)
            .values(TENANT, source, oldId, c(newChashSeed).toBytes(), target, OffsetDateTime.now(), "test", sourceId, targetId)
            .execute();
    }

    private static void job(DSLContext ctx, UUID id, String source, long sourceId, String target, long targetId, String state,
                            OffsetDateTime startedAt) {
        ctx.insertInto(REEMBED_JOBS)
            .set(REEMBED_JOBS.TENANT_ID, TENANT)
            .set(REEMBED_JOBS.JOB_ID, id)
            .set(REEMBED_JOBS.SOURCE_COLLECTION, source)
            .set(REEMBED_JOBS.TARGET_COLLECTION, target)
            .set(REEMBED_JOBS.SOURCE_COLLECTION_ID, sourceId)
            .set(REEMBED_JOBS.TARGET_COLLECTION_ID, targetId)
            .set(REEMBED_JOBS.STATE, state)
            .set(REEMBED_JOBS.STARTED_AT, startedAt)
            .set(REEMBED_JOBS.UPDATED_AT, startedAt)
            .execute();
    }

    /** The registry id of each of the five collections, read while they are registered. */
    static java.util.Map<String, Long> ids(DSLContext ctx) {
        var out = new java.util.LinkedHashMap<String, Long>();
        for (String name : new String[] {A, B, C, D, E}) {
            out.put(name, CollectionIds.require(ctx, TENANT, name));
        }
        return out;
    }

    static Vector vector() {
        float[] v = new float[384];
        java.util.Arrays.fill(v, 0.1f);
        return Vector.of(v);
    }
}
