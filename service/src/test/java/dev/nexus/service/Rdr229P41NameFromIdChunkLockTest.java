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
import org.jooq.Query;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.time.OffsetDateTime;
import java.util.List;

/**
 * RDR-229 P4.1 step 0, A1 round 2 (nexus-p2m1x.35, first-round review S2): the W-B triggers (vectors-090) on the three chunk children read the
 * chunk row's stored name with {@code FOR KEY SHARE}, so a concurrent rename or delete of the chunk key waits for the child write.
 *
 * <p>The child tables' own foreign keys into {@code nexus.chunks} take the same lock when they check a row, so this class drops them first: the
 * only reader of the chunk row left on the write path is the trigger, and the lock observed is its. It is a class of its own because the
 * constraints are dropped for the life of the engine.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41NameFromIdChunkLockTest {

    private static final DSLContext DETACHED = DSL.using(SQLDialect.POSTGRES);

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

    /** Drops every foreign key of the three child tables into nexus.chunks (the id twins and the name keys), so no constraint reads the chunk row. */
    private void dropTheChildKeysIntoChunks() {
        engine.su(ctx -> {
            var defs = PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus"));
            int dropped = 0;
            for (var d : defs) {
                if (List.of("catalog_document_chunks", "chunk_orphaned_at", "topic_assignments").contains(d.table())
                    && d.definition().startsWith("FOREIGN KEY") && d.definition().contains("REFERENCES nexus.chunks(")) {
                    ctx.alterTable(DSL.table(DSL.name("nexus", d.table()))).dropConstraint(DSL.name(d.conname())).execute();
                    dropped++;
                }
            }
            assertThat(dropped).as("non-vacuity: the three tables carry keys into nexus.chunks").isGreaterThanOrEqualTo(3);
            return null;
        });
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

    /**
     * The three triggers read the chunk's stored name to write it on the child. Without a lock a concurrent rename or delete of the chunk key
     * slips between the read and the child write (A3b's rename race). The lookup takes FOR KEY SHARE on the chunk row: while a session has
     * moved a child row to the renamed collection and not yet committed, a second session's UPDATE of the chunk's key column waits, and
     * {@code lock_timeout} turns the wait into SQLSTATE 55P03, which is what is observed here (no sleep). Without the lock the UPDATE goes through. After the first session ends, the
     * same UPDATE is not refused for a lock (the control: the lock is the trigger's, not the chunk's own).
     */
    @Test
    void theNameLookupHoldsAKeyShareLockOnTheChunk_untilTheChildWriteEnds_onTheThreeChunkChildren() throws Exception {
        var w = world("s2");
        byte[] hash = w.ex[2];   // a chunk of the renamed collection, under its OLD label
        Source src = sourceWithChunk(w, "s2", hash);
        childrenIn(w, src, "cn.s2.d0", hash);
        dropTheChildKeysIntoChunks();
        byte[] moved = Chash.ofText("s2/moved").toBytes();

        record Move(String table, java.util.function.Function<DSLContext, Query> update) { }
        var moves = java.util.List.of(
            new Move("catalog_document_chunks", c -> c.update(CATALOG_DOCUMENT_CHUNKS).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, w.id)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(w.tenant)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq("cn.s2.d0"))),
            new Move("chunk_orphaned_at", c -> c.update(CHUNK_ORPHANED_AT).set(CHUNK_ORPHANED_AT.COLLECTION_ID, w.id)
                .where(CHUNK_ORPHANED_AT.TENANT_ID.eq(w.tenant)).and(CHUNK_ORPHANED_AT.COLLECTION.eq(src.name()))),
            new Move("topic_assignments", c -> c.update(TOPIC_ASSIGNMENTS).set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, w.id)
                .where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(w.tenant)).and(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION.eq(src.name()))));

        for (Move m : moves) {
            try (var writer = engine.pg.createConnection(""); var renamer = engine.pg.createConnection("")) {
                writer.setAutoCommit(false);
                renamer.setAutoCommit(false);
                DSLContext wd = DSL.using(writer, SQLDialect.POSTGRES);
                DSLContext rd = DSL.using(renamer, SQLDialect.POSTGRES);
                // the writer is the service role under row-level security, as in production: a row lock needs UPDATE on the chunk and passes its policy
                wd.set(DSL.name("role"), DSL.inline(PgContainerHelper.SVC_USERNAME)).execute();
                wd.set(DSL.name("nexus.tenant"), DSL.inline(w.tenant)).execute();
                assertThat(wd.execute(m.update().apply(wd))).as("%s: the child row moved, uncommitted", m.table()).isEqualTo(1);

                rd.set(DSL.name("lock_timeout"), DSL.inline("300ms")).execute();
                assertThatThrownBy(() -> rd.execute(DETACHED.update(CHUNKS).set(CHUNKS.CHASH, moved)
                        .where(CHUNKS.TENANT_ID.eq(w.tenant)).and(CHUNKS.COLLECTION_ID.eq(w.id)).and(CHUNKS.CHASH.eq(hash))
                        .and(CHUNKS.EMBEDDING_MODEL.eq(w.model))))
                    .as("%s: the chunk key cannot change while the child write is open", m.table())
                    .isInstanceOfSatisfying(org.jooq.exception.DataAccessException.class,
                        e -> assertThat(e.sqlState()).as("lock_not_available").isEqualTo("55P03"));
                renamer.rollback();
                writer.rollback();

                // control: nothing holds the chunk now, so the same UPDATE is not refused for a lock
                rd.set(DSL.name("lock_timeout"), DSL.inline("300ms")).execute();
                try {
                    rd.execute(DETACHED.update(CHUNKS).set(CHUNKS.CHASH, moved)
                        .where(CHUNKS.TENANT_ID.eq(w.tenant)).and(CHUNKS.COLLECTION_ID.eq(w.id)).and(CHUNKS.CHASH.eq(hash))
                        .and(CHUNKS.EMBEDDING_MODEL.eq(w.model)));
                } catch (org.jooq.exception.DataAccessException e) {
                    assertThat(e.sqlState()).as("%s control: refused for a reason other than a lock", m.table()).isNotEqualTo("55P03");
                }
                renamer.rollback();
            }
        }
    }
}
