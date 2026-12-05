// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_ORPHANED_AT;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.db.Chash;
import org.jooq.DSLContext;
import org.jooq.JSONB;
import org.jooq.Query;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.time.OffsetDateTime;

/**
 * RDR-229 P4.1 step 0, A3a fix round (nexus-p2m1x.35, review S1 and the weak-test follow-up): the W-B triggers (vectors-090) on the three chunk
 * children, {@code catalog_document_chunks}, {@code chunk_orphaned_at} and {@code topic_assignments}, against the state a ONE-ROW RENAME leaves
 * ({@link Rdr229ChildNameWorld#renamed}): the chunks keep the old label as their stored name, the registry holds the new one, and the child keys
 * into {@code nexus.chunks} are by NAME, so a child must carry the chunk's stored name.
 *
 * <p>vectors-079's row trigger fills a child's name from the chunk when it can find the chunk. W-B must agree with it: where a chunk of the
 * child's collection and chash exists, its stored name wins; the registry's label is only the answer where no chunk is found.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41NameFromIdChunkChildrenTest {

    private static final DSLContext DETACHED = DSL.using(SQLDialect.POSTGRES);
    private static final String WB_MANIFEST = "trg_catalog_document_chunks_name_from_id";
    private static final String WB_ORPHANED = "trg_chunk_orphaned_at_name_from_id";
    private static final String WB_ASSIGNED = "trg_topic_assignments_name_from_id";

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

    private Rdr229ChildNameWorld world(String tag) throws Exception {
        return Rdr229ChildNameWorld.renamed(engine, tag, Rdr229ChildNameWorld.MODEL_384, 384);
    }

    /** A second collection {@code tag} of the world's tenant, holding a chunk with {@code hash}: the collection the child rows start in. */
    private record Source(String name, long id) { }

    private Source sourceWithChunk(Rdr229ChildNameWorld w, String tag, byte[] hash) {
        String name = Rdr229ChildNameWorld.collection("p41src" + tag, w.model, 1);
        return engine.su(ctx -> {
            PgContainerHelper.insertCollection(ctx, w.tenant, name);
            long id = Rdr229RenameChecks.registryId(ctx, w.tenant, name);
            Rdr229ChildNameWorld.chunk(ctx, w.tenant, name, id, w.model, w.dim, "src-" + tag, hash);
            return new Source(name, id);
        });
    }

    /** One child row of each of the three tables in {@code src}, for {@code hash}. */
    private void childrenIn(Rdr229ChildNameWorld w, Source src, String doc, byte[] hash) {
        engine.su(ctx -> {
            ctx.insertInto(CATALOG_DOCUMENT_CHUNKS)
                .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, w.tenant).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
                .set(CATALOG_DOCUMENT_CHUNKS.POSITION, 0).set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, 0).set(CATALOG_DOCUMENT_CHUNKS.CHASH, hash)
                .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION, src.name()).set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, w.model)
                .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, src.id()).execute();
            ctx.insertInto(CHUNK_ORPHANED_AT)
                .set(CHUNK_ORPHANED_AT.TENANT_ID, w.tenant).set(CHUNK_ORPHANED_AT.COLLECTION, src.name()).set(CHUNK_ORPHANED_AT.CHASH, hash)
                .set(CHUNK_ORPHANED_AT.ORPHANED_AT, OffsetDateTime.now()).set(CHUNK_ORPHANED_AT.EMBEDDING_MODEL, w.model)
                .set(CHUNK_ORPHANED_AT.COLLECTION_ID, src.id()).execute();
            ctx.insertInto(TOPIC_ASSIGNMENTS)
                .set(TOPIC_ASSIGNMENTS.TENANT_ID, w.tenant).set(TOPIC_ASSIGNMENTS.DOC_ID, hash).set(TOPIC_ASSIGNMENTS.TOPIC_ID, w.topic)
                .set(TOPIC_ASSIGNMENTS.ASSIGNED_BY, "seed").set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION, src.name())
                .set(TOPIC_ASSIGNMENTS.EMBEDDING_MODEL, w.model).set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, src.id()).execute();
            return null;
        });
    }

    // ---- S1: an id-only UPDATE that moves the id --------------------------------------------------------------------------

    /**
     * The rehome shape of A3b: a child row moves to the renamed collection by writing the id only. The chunk of the destination holds the OLD
     * label (a one-row rename leaves it) and the child key wants that name, so the row must take it and not the registry's NEW label. Before the
     * fix W-B set the registry label over the chunk's name and the key refused the row.
     */
    @Test
    void anIdOnlyUpdateIntoARenamedCollection_takesTheChunksStoredName_onTheThreeChunkChildren() throws Exception {
        var w = world("s1");
        byte[] hash = w.ex[0];   // a chunk of the renamed collection, stored under its OLD label
        Source src = sourceWithChunk(w, "s1", hash);   // the same chash, in another collection
        childrenIn(w, src, "cn.s1.d0", hash);
        assertThat(w.childrenNotOnTheirChunksName()).as("start: every child on its chunk's name").isZero();

        engine.su(ctx -> {
            ctx.update(CATALOG_DOCUMENT_CHUNKS).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, w.id)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(w.tenant)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq("cn.s1.d0")).execute();
            ctx.update(CHUNK_ORPHANED_AT).set(CHUNK_ORPHANED_AT.COLLECTION_ID, w.id)
                .where(CHUNK_ORPHANED_AT.TENANT_ID.eq(w.tenant)).and(CHUNK_ORPHANED_AT.COLLECTION.eq(src.name())).execute();
            ctx.update(TOPIC_ASSIGNMENTS).set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, w.id)
                .where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(w.tenant)).and(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION.eq(src.name())).execute();
            return null;
        });

        assertThat(w.manifestNames("cn.s1.d0")).as("the manifest row carries the chunk's stored (old) name").containsExactly(w.oldName);
        assertThat(w.orphanedNames()).as("the orphan row too").contains(w.oldName).doesNotContain(w.newName);
        assertThat(w.assignmentNames()).as("and the assignment").contains(w.oldName).doesNotContain(w.newName);
        assertThat(w.childrenNotOnTheirChunksName()).as("every child is where the chunk key wants it").isZero();
    }

    /**
     * Where the destination holds NO chunk for the row, the registry's label is the answer. The manifest key is DEFERRABLE, so one transaction
     * can move the row, then write the chunk under that label; the commit is the check.
     */
    @Test
    void anIdOnlyUpdateWhereNoChunkIsFound_takesTheRegistryLabel() throws Exception {
        var w = world("s1b");
        byte[] hash = Chash.ofText("s1b/no-chunk-yet").toBytes();
        Source src = sourceWithChunk(w, "s1b", hash);
        engine.su(ctx -> {
            ctx.insertInto(CATALOG_DOCUMENT_CHUNKS)
                .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, w.tenant).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, "cn.s1b.d0")
                .set(CATALOG_DOCUMENT_CHUNKS.POSITION, 0).set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, 0).set(CATALOG_DOCUMENT_CHUNKS.CHASH, hash)
                .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION, src.name()).set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, w.model)
                .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, src.id()).execute();
            return null;
        });
        // one statement: the chunk of the renamed collection is written by a CTE the row trigger's snapshot cannot see, the row moves to its id
        Query move = DETACHED.with("c").as(DETACHED.insertInto(CHUNKS)
                .set(CHUNKS.TENANT_ID, w.tenant).set(CHUNKS.COLLECTION, w.newName).set(CHUNKS.CHASH, hash)
                .set(CHUNKS.EMBEDDING_MODEL, w.model).set(CHUNKS.CHUNK_TEXT, "fresh")
                .set(VectorSeeds.chunkEmbedding(w.dim), VectorSeeds.vec(w.dim, 0.1f))
                .set(CHUNKS.METADATA, JSONB.valueOf("{}")).set(CHUNKS.LAST_WRITTEN_AT, OffsetDateTime.now().minusDays(1))
                .set(CHUNKS.COLLECTION_ID, w.id).returning(CHUNKS.CHASH))
            .update(CATALOG_DOCUMENT_CHUNKS).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, w.id)
            .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(w.tenant)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq("cn.s1b.d0"));
        w.run(move);

        assertThat(w.manifestNames("cn.s1b.d0")).as("no chunk was found: the registry's label, which the chunk written beside it carries")
            .containsExactly(w.newName);
        assertThat(w.childrenNotOnTheirChunksName()).isZero();
    }

    // ---- 3: id-only INSERT where 079 cannot supply the name; the stored name is never overwritten --------------------------

    /**
     * An id-only INSERT for a chunk written by the SAME statement (a data-modifying CTE, which the child's row trigger cannot see): vectors-079
     * finds no chunk, so only W-B can supply the name. The control with W-B off is the NOT NULL violation of the name column on the manifest and
     * the orphan table, and again on the assignment (source_collection is NOT NULL at head).
     */
    @Test
    void anIdOnlyInsertForAChunkTheStatementWritesItself_getsItsNameFromW_B_andFailsWithoutIt() throws Exception {
        var w = world("i1");
        byte[] hash = Chash.ofText("i1/fresh").toBytes();
        Query manifest = withFreshChunk(w, hash).insertInto(CATALOG_DOCUMENT_CHUNKS)
            .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, w.tenant).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, "cn.i1.d0")
            .set(CATALOG_DOCUMENT_CHUNKS.POSITION, 0).set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, 0).set(CATALOG_DOCUMENT_CHUNKS.CHASH, hash)
            .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, w.model).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, w.id);

        assertThatThrownBy(() -> w.withoutTrigger("catalog_document_chunks", WB_MANIFEST, () -> w.run(manifest)))
            .as("control: without W-B the name column is NOT NULL and nothing else supplies it").hasStackTraceContaining("collection");
        w.run(manifest);
        assertThat(w.manifestNames("cn.i1.d0")).as("W-B supplied the registry's label, which the new chunk carries").containsExactly(w.newName);
        assertThat(w.childrenNotOnTheirChunksName()).isZero();

        byte[] hash2 = Chash.ofText("i1/fresh2").toBytes();
        Query orphan = withFreshChunk(w, hash2).insertInto(CHUNK_ORPHANED_AT)
            .set(CHUNK_ORPHANED_AT.TENANT_ID, w.tenant).set(CHUNK_ORPHANED_AT.CHASH, hash2).set(CHUNK_ORPHANED_AT.ORPHANED_AT, OffsetDateTime.now())
            .set(CHUNK_ORPHANED_AT.EMBEDDING_MODEL, w.model).set(CHUNK_ORPHANED_AT.COLLECTION_ID, w.id);
        assertThatThrownBy(() -> w.withoutTrigger("chunk_orphaned_at", WB_ORPHANED, () -> w.run(orphan)))
            .as("control: without W-B the orphan table's name is NOT NULL").hasStackTraceContaining("collection");
        w.run(orphan);
        assertThat(w.orphanedNames()).containsExactly(w.newName);
        assertThat(w.childrenNotOnTheirChunksName()).isZero();

        byte[] hash3 = Chash.ofText("i1/fresh3").toBytes();
        Query assignment = withFreshChunk(w, hash3).insertInto(TOPIC_ASSIGNMENTS)
            .set(TOPIC_ASSIGNMENTS.TENANT_ID, w.tenant).set(TOPIC_ASSIGNMENTS.DOC_ID, hash3).set(TOPIC_ASSIGNMENTS.TOPIC_ID, w.topic)
            .set(TOPIC_ASSIGNMENTS.ASSIGNED_BY, "seed").set(TOPIC_ASSIGNMENTS.EMBEDDING_MODEL, w.model)
            .set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, w.id);
        assertThatThrownBy(() -> w.withoutTrigger("topic_assignments", WB_ASSIGNED, () -> w.run(assignment)))
            .as("control: without W-B the assignment's name column (NOT NULL at head) is refused").hasStackTraceContaining("source_collection");
        byte[] hash4 = Chash.ofText("i1/fresh4").toBytes();
        w.run(withFreshChunk(w, hash4).insertInto(TOPIC_ASSIGNMENTS)
            .set(TOPIC_ASSIGNMENTS.TENANT_ID, w.tenant).set(TOPIC_ASSIGNMENTS.DOC_ID, hash4).set(TOPIC_ASSIGNMENTS.TOPIC_ID, w.topic)
            .set(TOPIC_ASSIGNMENTS.ASSIGNED_BY, "seed").set(TOPIC_ASSIGNMENTS.EMBEDDING_MODEL, w.model)
            .set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, w.id));
        assertThat(w.assignmentNames()).as("with W-B the assignment carries the registry's label, as its chunk does").containsExactly(w.newName);
        assertThat(w.childrenNotOnTheirChunksName()).isZero();
    }

    private static org.jooq.WithStep withFreshChunk(Rdr229ChildNameWorld w, byte[] hash) {
        return DETACHED.with("c").as(DETACHED.insertInto(CHUNKS)
            .set(CHUNKS.TENANT_ID, w.tenant).set(CHUNKS.COLLECTION, w.newName).set(CHUNKS.CHASH, hash)
            .set(CHUNKS.EMBEDDING_MODEL, w.model).set(CHUNKS.CHUNK_TEXT, "fresh")
            .set(VectorSeeds.chunkEmbedding(w.dim), VectorSeeds.vec(w.dim, 0.1f))
            .set(CHUNKS.METADATA, JSONB.valueOf("{}")).set(CHUNKS.LAST_WRITTEN_AT, OffsetDateTime.now().minusDays(1))
            .set(CHUNKS.COLLECTION_ID, w.id).returning(CHUNKS.CHASH));
    }

    /**
     * A row that names a chunk's DIVERGENT stored name keeps it: the registry's label is the NEW one and differs, and neither an INSERT that
     * carries the name nor an UPDATE that moves neither the id nor the name may replace it with the registry's.
     */
    @Test
    void aRowCarryingTheChunksDivergentStoredName_keepsIt_onInsertAndOnAnUpdateThatMovesNeitherKey() throws Exception {
        var w = world("n1");
        byte[] hash = w.ex[1];   // stored under the OLD label; the registry's label for the id is the NEW one
        w.run(w.manifestInsert("cn.n1.d0", 0, w.oldName, hash), w.orphanedInsert(w.oldName, hash), w.assignmentInsert(w.oldName, hash));
        assertThat(w.manifestNames("cn.n1.d0")).containsExactly(w.oldName);
        assertThat(w.orphanedNames()).containsExactly(w.oldName);
        assertThat(w.assignmentNames()).containsExactly(w.oldName);

        engine.su(ctx -> {
            ctx.update(CATALOG_DOCUMENT_CHUNKS).set(CATALOG_DOCUMENT_CHUNKS.LINE_START, 3)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(w.tenant)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq("cn.n1.d0")).execute();
            ctx.update(CHUNK_ORPHANED_AT).set(CHUNK_ORPHANED_AT.ORPHANED_AT, OffsetDateTime.now())
                .where(CHUNK_ORPHANED_AT.TENANT_ID.eq(w.tenant)).execute();
            ctx.update(TOPIC_ASSIGNMENTS).set(TOPIC_ASSIGNMENTS.ASSIGNED_BY, "again")
                .where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(w.tenant)).execute();
            return null;
        });
        assertThat(w.manifestNames("cn.n1.d0")).as("an UPDATE of another column leaves the name").containsExactly(w.oldName);
        assertThat(w.orphanedNames()).containsExactly(w.oldName);
        assertThat(w.assignmentNames()).containsExactly(w.oldName);
        assertThat(w.childrenNotOnTheirChunksName()).isZero();
    }
}
