// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_ORPHANED_AT;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.time.OffsetDateTime;
import java.util.List;

/**
 * RDR-229 P4.1 step 0, A3b (nexus-p2m1x.35): the two name triggers of the three chunk children (catalog_document_chunks, chunk_orphaned_at,
 * topic_assignments) agree on an id-only write. vectors-079's {@code trg_<table>_name_from_chunk} and the W-B trigger of vectors-090,
 * {@code trg_<table>_name_from_id}, are both BEFORE INSERT OR UPDATE row triggers; PostgreSQL fires them in name order, so the chunk one
 * runs first, and a child written by id alone ends with the stored name of its chunk, which a one-row rename leaves under the OLD label
 * while the registry holds the new one. The A3b writers leave the name column out and rely on exactly this.
 *
 * <p>The world is {@link Rdr229ChildNameWorld}'s: one collection renamed one-row, so its {@code ex} chunks are stored under the old label,
 * its {@code nw} chunks under the new, and the registry's label is the new one. For each table the test asserts the firing order read from
 * pg_trigger, then an id-only INSERT and an id-only UPDATE (the id moved, the name left as it was) for a chunk stored under the old label
 * (the stored name differs from the registry's) and for one stored under the new label (they agree). Last, with the child tables' keys into
 * chunks dropped, a child of a chash no chunk holds takes the registry's label.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41NameFromIdTriggerOrderTest {

    private static final List<String> CHILDREN = List.of("catalog_document_chunks", "chunk_orphaned_at", "topic_assignments");

    private Rdr229RenameEngine engine;

    @BeforeAll
    void boot() throws Exception {
        engine = new Rdr229RenameEngine();
        Rdr229RenameRestartPrecondition.reach(engine).reached().require();
    }

    @AfterAll
    void stop() {
        if (engine != null) {
            engine.close();
        }
    }

    /** The names of the BEFORE ROW triggers of {@code nexus.table}, in the order PostgreSQL fires them (name order). */
    private static List<String> beforeRowTriggers(DSLContext ctx, String table) {
        var tg = DSL.table(DSL.name("pg_catalog", "pg_trigger")).as("tg");
        var c = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var n = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        var name = DSL.field(DSL.name("tg", "tgname"), String.class);
        var type = DSL.field(DSL.name("tg", "tgtype"), Integer.class);
        return ctx.select(name, type).from(tg)
            .join(c).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("tg", "tgrelid"))))
            .join(n).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("c", "relname"), String.class).eq(table))
            .and(DSL.not(DSL.field(DSL.name("tg", "tgisinternal"), Boolean.class)))
            .fetch().stream()
            .filter(r -> (r.value2() & 1) != 0 && (r.value2() & 2) != 0)   // ROW and BEFORE
            .map(r -> r.value1()).sorted().toList();
    }

    @Test
    void theChunkTriggerFiresBeforeTheIdTrigger_onTheThreeChunkChildren() {
        engine.su(ctx -> {
            for (String t : CHILDREN) {
                List<String> fired = beforeRowTriggers(ctx, t);
                String fromChunk = "trg_" + t + "_name_from_chunk";
                String fromId = "trg_" + t + "_name_from_id";
                assertThat(fired).as("%s: both name triggers are BEFORE ROW triggers (non-vacuity)", t).contains(fromChunk, fromId);
                assertThat(fired.indexOf(fromChunk)).as("%s: %s fires before %s (name order): %s", t, fromChunk, fromId, fired)
                    .isLessThan(fired.indexOf(fromId));
            }
            return null;
        });
    }

    private record Source(String name, long id) { }

    /** A second collection of the world's tenant that holds a chunk of {@code hash}: where the child rows start before an id-only UPDATE moves them. */
    private Source sourceWithChunk(Rdr229ChildNameWorld w, String tag, byte[] hash) {
        String name = Rdr229ChildNameWorld.collection("p41ord" + tag, w.model, 1);
        return engine.su(ctx -> {
            PgContainerHelper.insertCollection(ctx, w.tenant, name);
            long id = Rdr229RenameChecks.registryId(ctx, w.tenant, name);
            Rdr229ChildNameWorld.chunk(ctx, w.tenant, name, id, w.model, w.dim, "src-" + tag, hash);
            return new Source(name, id);
        });
    }

    /** An id-only INSERT of one child of {@code table} for {@code hash} in the world's collection. */
    private static void insertIdOnly(DSLContext ctx, Rdr229ChildNameWorld w, String table, String doc, byte[] hash) {
        switch (table) {
            case "catalog_document_chunks" -> ctx.insertInto(CATALOG_DOCUMENT_CHUNKS)
                .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, w.tenant).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
                .set(CATALOG_DOCUMENT_CHUNKS.POSITION, 0).set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, 0).set(CATALOG_DOCUMENT_CHUNKS.CHASH, hash)
                .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, w.model).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, w.id).execute();
            case "chunk_orphaned_at" -> ctx.insertInto(CHUNK_ORPHANED_AT)
                .set(CHUNK_ORPHANED_AT.TENANT_ID, w.tenant).set(CHUNK_ORPHANED_AT.CHASH, hash)
                .set(CHUNK_ORPHANED_AT.ORPHANED_AT, OffsetDateTime.now()).set(CHUNK_ORPHANED_AT.EMBEDDING_MODEL, w.model)
                .set(CHUNK_ORPHANED_AT.COLLECTION_ID, w.id).execute();
            default -> ctx.insertInto(TOPIC_ASSIGNMENTS)
                .set(TOPIC_ASSIGNMENTS.TENANT_ID, w.tenant).set(TOPIC_ASSIGNMENTS.DOC_ID, hash).set(TOPIC_ASSIGNMENTS.TOPIC_ID, w.topic)
                .set(TOPIC_ASSIGNMENTS.ASSIGNED_BY, "seed").set(TOPIC_ASSIGNMENTS.EMBEDDING_MODEL, w.model)
                .set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, w.id).execute();
        }
    }

    /** A child of {@code table} filed under {@code src} (name and id), for {@code hash}. */
    private static void insertIn(DSLContext ctx, Rdr229ChildNameWorld w, Source src, String table, String doc, byte[] hash) {
        switch (table) {
            case "catalog_document_chunks" -> ctx.insertInto(CATALOG_DOCUMENT_CHUNKS)
                .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, w.tenant).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
                .set(CATALOG_DOCUMENT_CHUNKS.POSITION, 0).set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, 0).set(CATALOG_DOCUMENT_CHUNKS.CHASH, hash)
                .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION, src.name()).set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, w.model)
                .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, src.id()).execute();
            case "chunk_orphaned_at" -> ctx.insertInto(CHUNK_ORPHANED_AT)
                .set(CHUNK_ORPHANED_AT.TENANT_ID, w.tenant).set(CHUNK_ORPHANED_AT.COLLECTION, src.name()).set(CHUNK_ORPHANED_AT.CHASH, hash)
                .set(CHUNK_ORPHANED_AT.ORPHANED_AT, OffsetDateTime.now()).set(CHUNK_ORPHANED_AT.EMBEDDING_MODEL, w.model)
                .set(CHUNK_ORPHANED_AT.COLLECTION_ID, src.id()).execute();
            default -> ctx.insertInto(TOPIC_ASSIGNMENTS)
                .set(TOPIC_ASSIGNMENTS.TENANT_ID, w.tenant).set(TOPIC_ASSIGNMENTS.DOC_ID, hash).set(TOPIC_ASSIGNMENTS.TOPIC_ID, w.topic)
                .set(TOPIC_ASSIGNMENTS.ASSIGNED_BY, "seed").set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION, src.name())
                .set(TOPIC_ASSIGNMENTS.EMBEDDING_MODEL, w.model).set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, src.id()).execute();
        }
    }

    /** An id-only UPDATE: the child of {@code hash} (found by the source's id) takes the world's id, the name column left as it was. */
    private static int moveIdOnly(DSLContext ctx, Rdr229ChildNameWorld w, Source src, String table, byte[] hash) {
        return switch (table) {
            case "catalog_document_chunks" -> ctx.update(CATALOG_DOCUMENT_CHUNKS).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, w.id)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(w.tenant)).and(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.eq(src.id()))
                .and(CATALOG_DOCUMENT_CHUNKS.CHASH.eq(hash)).execute();
            case "chunk_orphaned_at" -> ctx.update(CHUNK_ORPHANED_AT).set(CHUNK_ORPHANED_AT.COLLECTION_ID, w.id)
                .where(CHUNK_ORPHANED_AT.TENANT_ID.eq(w.tenant)).and(CHUNK_ORPHANED_AT.COLLECTION_ID.eq(src.id()))
                .and(CHUNK_ORPHANED_AT.CHASH.eq(hash)).execute();
            default -> ctx.update(TOPIC_ASSIGNMENTS).set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, w.id)
                .where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(w.tenant)).and(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID.eq(src.id()))
                .and(TOPIC_ASSIGNMENTS.DOC_ID.eq(hash)).execute();
        };
    }

    /** The stored name of the child of {@code hash} in the world's collection (by id), or null when there is none. */
    private static String storedName(DSLContext ctx, Rdr229ChildNameWorld w, String table, byte[] hash) {
        return switch (table) {
            case "catalog_document_chunks" -> ctx.select(CATALOG_DOCUMENT_CHUNKS.COLLECTION).from(CATALOG_DOCUMENT_CHUNKS)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(w.tenant)).and(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.eq(w.id))
                .and(CATALOG_DOCUMENT_CHUNKS.CHASH.eq(hash)).fetchOne(CATALOG_DOCUMENT_CHUNKS.COLLECTION);
            case "chunk_orphaned_at" -> ctx.select(CHUNK_ORPHANED_AT.COLLECTION).from(CHUNK_ORPHANED_AT)
                .where(CHUNK_ORPHANED_AT.TENANT_ID.eq(w.tenant)).and(CHUNK_ORPHANED_AT.COLLECTION_ID.eq(w.id))
                .and(CHUNK_ORPHANED_AT.CHASH.eq(hash)).fetchOne(CHUNK_ORPHANED_AT.COLLECTION);
            default -> ctx.select(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION).from(TOPIC_ASSIGNMENTS)
                .where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(w.tenant)).and(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID.eq(w.id))
                .and(TOPIC_ASSIGNMENTS.DOC_ID.eq(hash)).fetchOne(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION);
        };
    }

    /** Drops every foreign key of the three child tables into nexus.chunks, so a child of a chash no chunk holds can be written. */
    private void dropTheChildKeysIntoChunks() {
        engine.su(ctx -> {
            for (var d : PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus"))) {
                if (CHILDREN.contains(d.table()) && d.definition().startsWith("FOREIGN KEY") && d.definition().contains("REFERENCES nexus.chunks(")) {
                    ctx.alterTable(DSL.table(DSL.name("nexus", d.table()))).dropConstraint(DSL.name(d.conname())).execute();
                }
            }
            return null;
        });
    }

    @Test
    void anIdOnlyWriteTakesTheChunksStoredName_andTheRegistrysLabelOnlyWhereNoChunkIsFound() throws Exception {
        var w = Rdr229ChildNameWorld.renamed(engine, "ord", Rdr229ChildNameWorld.MODEL_384, 384);
        assertThat(w.oldName).as("non-vacuity: the rename left the chunks under another label than the registry's").isNotEqualTo(w.newName);

        // INSERT, id only: a chunk stored under the OLD label (the stored name differs from the registry's label), then one stored under the new
        for (String t : CHILDREN) {
            byte[] old = w.ex[0];
            byte[] fresh = w.nw[0];
            String oldDoc = "cn.ord.d0";
            String freshDoc = "cn.ord.d1";
            engine.su(ctx -> {
                insertIdOnly(ctx, w, t, oldDoc, old);
                insertIdOnly(ctx, w, t, freshDoc, fresh);
                return null;
            });
            assertThat(engine.<String>su(ctx -> storedName(ctx, w, t, old)))
                .as("%s: an id-only INSERT for a chunk stored under the old label takes that stored name, not the registry's", t)
                .isEqualTo(w.oldName);
            assertThat(engine.<String>su(ctx -> storedName(ctx, w, t, fresh)))
                .as("%s: an id-only INSERT for a chunk stored under the new label takes the registry's label", t).isEqualTo(w.newName);
        }

        // UPDATE, id only: the child starts in another collection that holds a chunk of the same chash, then takes the world's id
        for (String t : CHILDREN) {
            byte[] old = w.ex[2];
            byte[] fresh = w.nw[2];
            Source srcOld = sourceWithChunk(w, t + "o", old);
            Source srcNew = sourceWithChunk(w, t + "n", fresh);
            engine.su(ctx -> {
                insertIn(ctx, w, srcOld, t, "cn.ord.d2", old);
                insertIn(ctx, w, srcNew, t, "cn.ord.d3", fresh);
                return null;
            });
            assertThat(engine.<Integer>su(ctx -> moveIdOnly(ctx, w, srcOld, t, old))).as("%s: the old-label child moved", t).isEqualTo(1);
            assertThat(engine.<Integer>su(ctx -> moveIdOnly(ctx, w, srcNew, t, fresh))).as("%s: the new-label child moved", t).isEqualTo(1);
            assertThat(engine.<String>su(ctx -> storedName(ctx, w, t, old)))
                .as("%s: an id-only UPDATE that moves the id re-decides the name: the old-label chunk's stored name", t).isEqualTo(w.oldName);
            assertThat(engine.<String>su(ctx -> storedName(ctx, w, t, fresh)))
                .as("%s: an id-only UPDATE for a chunk stored under the new label: the registry's label", t).isEqualTo(w.newName);
        }

        // no chunk at all: the registry's label (the keys into chunks dropped, so the row is accepted)
        dropTheChildKeysIntoChunks();
        byte[] none = dev.nexus.service.db.Chash.ofText("ord/no-chunk").toBytes();
        for (String t : List.of("chunk_orphaned_at", "topic_assignments")) {
            engine.su(ctx -> {
                insertIdOnly(ctx, w, t, "cn.ord.d4", none);
                return null;
            });
            assertThat(engine.<String>su(ctx -> storedName(ctx, w, t, none)))
                .as("%s: a child of a chash no chunk holds takes the registry's label", t).isEqualTo(w.newName);
        }
    }
}
