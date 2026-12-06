// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.LatchedRename;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.PostDropWriterEnv;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.db.CatalogRepository.ManifestInsertMode;
import dev.nexus.service.jooq.binding.Vector;
import java.sql.Connection;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Function;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

/**
 * RDR-229 P4.1 A3b, the CatalogRepository writers of the chunk family's name columns (nexus-p2m1x.35): the manifest insert
 * ({@code insertManifestChunkRows}, the one statement behind {@code importChunksBatch}, the append routes and the manifest rewrite) and the
 * collection re-home's cascade to the manifest. Both write the collection's registry id and never the name, so they run on the schema where
 * {@code catalog_document_chunks.collection} and {@code chunks.collection} are gone (POST5, the real shape, with the gate 3 latch row) and on
 * the pre-drop store, where the W-B triggers ({@code trg_catalog_document_chunks_name_from_id}, {@code trg_chunks_name_from_id}) fill the name from the id.
 *
 * <p>Each test asserts the rows written (the id of every row, the chash and chunk index the conflict arm left), not a bare success; the pre-drop
 * store also asserts the name the trigger filled. The statement is called directly for the three {@link ManifestInsertMode}s (so the arms are
 * proved apart from {@code writeManifestRows}, which other work converts), and through the public {@code importChunksBatch} and
 * {@code rehomeCollection}. The pre-drop tests are guards: the statements named the column and the triggers agree with the label the old
 * statements wrote, so they pass before the fix; the POST5 tests are the red ones (42703 on the column).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41A3bCatalogRepoWritersTest {

    private static final String TENANT = "a3b-catrepo";
    private static final String MODEL_SUFFIX = "__bge-base-en-v15-768__v1";

    /** One store under test: its superuser seeding and reading, and the service role's tenant scope. */
    private abstract static class Store implements AutoCloseable {
        abstract <T> T su(Function<DSLContext, T> body);

        abstract TenantScope scope();

        /** The repository the engine builds over this store: gate 3 latched where the store holds the latch row. */
        abstract CatalogRepository repo();

        /** Whether the name columns still exist (the pre-drop store). */
        abstract boolean hasNames();

        @Override
        public abstract void close();
    }

    private static final class PreDrop extends Store {
        private final PostgreSQLContainer<?> pg;
        private final HikariDataSource ds;
        private final TenantScope scope;

        PreDrop() throws Exception {
            pg = BootedSchema.startContainer();
            try (Connection su = pg.createConnection("")) {
                Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            }
            var cfg = new HikariConfig();
            cfg.setJdbcUrl(pg.getJdbcUrl());
            cfg.setUsername(PgContainerHelper.SVC_USERNAME);
            cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
            cfg.setMaximumPoolSize(4);
            cfg.setAutoCommit(true);
            ds = new HikariDataSource(cfg);
            scope = new TenantScope(ds);
        }

        @Override
        <T> T su(Function<DSLContext, T> body) {
            try (Connection c = pg.createConnection("")) {
                c.setAutoCommit(true);
                return body.apply(DSL.using(c, SQLDialect.POSTGRES));
            } catch (java.sql.SQLException e) {
                throw new IllegalStateException(e);
            }
        }

        @Override
        TenantScope scope() {
            return scope;
        }

        @Override
        CatalogRepository repo() {
            return new CatalogRepository(scope);
        }

        @Override
        boolean hasNames() {
            return true;
        }

        @Override
        public void close() {
            ds.close();
            pg.stop();
        }
    }

    private static final class Post5 extends Store {
        private final PostDropWriterEnv world;

        Post5() throws Exception {
            world = PostDropWriterEnv.startLatched();
        }

        @Override
        <T> T su(Function<DSLContext, T> body) {
            return world.su(body);
        }

        @Override
        TenantScope scope() {
            return world.scope;
        }

        @Override
        CatalogRepository repo() {
            return new CatalogRepository(world.scope, () -> true, LatchedRename.guard());
        }

        @Override
        boolean hasNames() {
            return false;
        }

        @Override
        public void close() {
            world.close();
        }
    }

    private Store pre;
    private Store post5;
    private int seq;

    @BeforeAll
    void startAll() throws Exception {
        pre = new PreDrop();
        post5 = new Post5();
    }

    @AfterAll
    void stopAll() {
        for (Store s : new Store[] {pre, post5}) {
            if (s != null) s.close();
        }
    }

    // -- seeding, by id alone (the name columns of POST5 are gone, and the pre-drop store's triggers fill them) ---------------------

    private String label() {
        return "knowledge__a3bcr" + (seq++) + MODEL_SUFFIX;
    }

    private long collection(Store s, String label) {
        return s.su(ctx -> {
            PgContainerHelper.insertCollection(ctx, TENANT, label);
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            return CollectionIds.require(ctx, TENANT, label);
        });
    }

    private String chunk(Store s, long collectionId, String seed) {
        String hex = Chash.ofText("a3b-catrepo-" + seed).toHex();
        s.su(ctx -> {
            String model = ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(collectionId)).fetchOne(CATALOG_COLLECTIONS.EMBEDDING_MODEL);
            return ctx.insertInto(CHUNKS)
                .set(CHUNKS.TENANT_ID, TENANT).set(CHUNKS.CHASH, Chash.fromHex(hex).toBytes())
                .set(CHUNKS.EMBEDDING_MODEL, model).set(CHUNKS.COLLECTION_ID, collectionId)
                .set(CHUNKS.CHUNK_TEXT, "seed " + seed).set(CHUNKS.EMBEDDING_768, Vector.of(new float[768]))
                .execute();
        });
        return hex;
    }

    private String document(Store s, long physicalCollectionId) {
        String doc = "a3b-catrepo-doc-" + (seq++);
        s.su(ctx -> ctx.insertInto(CATALOG_DOCUMENTS)
            .set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, doc)
            .set(CATALOG_DOCUMENTS.TITLE, "fixture " + doc).set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, physicalCollectionId)
            .execute());
        return doc;
    }

    private static Map<String, Object> row(int position, String chash, int chunkIndex) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("position", position);
        m.put("chash", chash);
        m.put("chunk_index", chunkIndex);
        return m;
    }

    private void insert(Store s, String doc, String label, List<Map<String, Object>> rows, ManifestInsertMode mode) {
        s.scope().withTenant(TENANT, ctx -> {
            CatalogRepository.insertManifestChunkRows(ctx, TENANT, doc, label, rows, mode, Gate3.never());
            return null;
        });
    }

    /** What a manifest row holds: its chash hex, chunk index and collection id, by position. */
    private record Held(String chash, int chunkIndex, long collectionId) { }

    private Map<Integer, Held> manifest(Store s, String doc) {
        return s.su(ctx -> {
            Map<Integer, Held> out = new LinkedHashMap<>();
            ctx.select(CATALOG_DOCUMENT_CHUNKS.POSITION, CATALOG_DOCUMENT_CHUNKS.CHASH, CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX,
                    CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID)
                .from(CATALOG_DOCUMENT_CHUNKS)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(doc))
                .orderBy(CATALOG_DOCUMENT_CHUNKS.POSITION)
                .forEach(r -> out.put(r.value1(), new Held(HexFormat.of().formatHex(r.value2()), r.value3(), r.value4())));
            return out;
        });
    }

    /** The name column of the manifest rows of {@code doc}, by position: the pre-drop store only, named by string so no typed column is named. */
    private Map<Integer, String> manifestNames(Store s, String doc) {
        return s.su(ctx -> {
            Map<Integer, String> out = new LinkedHashMap<>();
            ctx.select(CATALOG_DOCUMENT_CHUNKS.POSITION, DSL.field(DSL.name("collection"), String.class))
                .from(CATALOG_DOCUMENT_CHUNKS)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(doc))
                .forEach(r -> out.put(r.value1(), r.value2()));
            return out;
        });
    }

    private List<String> chunkNames(Store s, long collectionId) {
        return s.su(ctx -> ctx.selectDistinct(DSL.field(DSL.name("collection"), String.class)).from(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.COLLECTION_ID.eq(collectionId)).fetch(0, String.class));
    }

    // -- insertManifestChunkRows -------------------------------------------------------------------------------------------------

    private void insertWritesTheIdAndTheConflictArmRewritesTheRow(Store s, ManifestInsertMode arm) {
        String label = label();
        long cid = collection(s, label);
        String a = chunk(s, cid, "a" + arm + s.hasNames());
        String b = chunk(s, cid, "b" + arm + s.hasNames());
        String c = chunk(s, cid, "c" + arm + s.hasNames());
        String doc = document(s, cid);

        insert(s, doc, label, List.of(row(0, a, 0), row(1, b, 1)), ManifestInsertMode.PLAIN);
        assertThat(manifest(s, doc)).as("the plain insert filed both rows under the collection's id")
            .containsEntry(0, new Held(a, 0, cid)).containsEntry(1, new Held(b, 1, cid)).hasSize(2);

        insert(s, doc, label, List.of(row(1, c, 5)), arm);
        Map<Integer, Held> after = manifest(s, doc);
        assertThat(after.get(1)).as(arm + ": the conflict arm re-pointed position 1 at the new chunk, under the same id")
            .isEqualTo(new Held(c, arm == ManifestInsertMode.UPSERT_IMPORT ? 5 : 1, cid));
        assertThat(after.get(0)).as("position 0 is untouched").isEqualTo(new Held(a, 0, cid));
        if (s.hasNames()) {
            assertThat(manifestNames(s, doc)).as("the W-B trigger kept the name the registry gives the id")
                .containsEntry(0, label).containsEntry(1, label);
        }
    }

    @Test
    void preDrop_insertAndAppendArm() {
        insertWritesTheIdAndTheConflictArmRewritesTheRow(pre, ManifestInsertMode.UPSERT_APPEND);
    }

    @Test
    void preDrop_insertAndImportArm() {
        insertWritesTheIdAndTheConflictArmRewritesTheRow(pre, ManifestInsertMode.UPSERT_IMPORT);
    }

    @Test
    void post5_insertAndAppendArm() {
        insertWritesTheIdAndTheConflictArmRewritesTheRow(post5, ManifestInsertMode.UPSERT_APPEND);
    }

    @Test
    void post5_insertAndImportArm() {
        insertWritesTheIdAndTheConflictArmRewritesTheRow(post5, ManifestInsertMode.UPSERT_IMPORT);
    }

    private void aConflictThatRepointsTheRowAtAnotherCollectionMovesItsId(Store s, ManifestInsertMode arm) {
        String label1 = label();
        String label2 = label();
        long id1 = collection(s, label1);
        long id2 = collection(s, label2);
        String a = chunk(s, id1, "r-a" + arm + s.hasNames());
        String b = chunk(s, id1, "r-b" + arm + s.hasNames());
        String d = chunk(s, id2, "r-d" + arm + s.hasNames());
        String doc = document(s, id1);

        insert(s, doc, label1, List.of(row(0, a, 0), row(1, b, 1)), ManifestInsertMode.PLAIN);
        insert(s, doc, label2, List.of(row(0, d, 0)), arm);

        Map<Integer, Held> after = manifest(s, doc);
        assertThat(after.get(0)).as(arm + ": the conflict arm filed position 0 under the other collection's id")
            .isEqualTo(new Held(d, 0, id2));
        assertThat(after.get(1)).as("position 1 stays under the first collection").isEqualTo(new Held(b, 1, id1));
        if (s.hasNames()) {
            assertThat(manifestNames(s, doc)).as("the trigger re-decided the name of the row whose id moved")
                .containsEntry(0, label2).containsEntry(1, label1);
        }
    }

    @Test
    void preDrop_importArmMovesARowToAnotherCollection() {
        aConflictThatRepointsTheRowAtAnotherCollectionMovesItsId(pre, ManifestInsertMode.UPSERT_IMPORT);
    }

    @Test
    void preDrop_appendArmMovesARowToAnotherCollection() {
        aConflictThatRepointsTheRowAtAnotherCollectionMovesItsId(pre, ManifestInsertMode.UPSERT_APPEND);
    }

    @Test
    void post5_importArmMovesARowToAnotherCollection() {
        aConflictThatRepointsTheRowAtAnotherCollectionMovesItsId(post5, ManifestInsertMode.UPSERT_IMPORT);
    }

    @Test
    void post5_appendArmMovesARowToAnotherCollection() {
        aConflictThatRepointsTheRowAtAnotherCollectionMovesItsId(post5, ManifestInsertMode.UPSERT_APPEND);
    }

    // -- importChunksBatch -------------------------------------------------------------------------------------------------------

    private void importChunksBatchFilesTheRowsByIdAndConverges(Store s) {
        String label = label();
        long cid = collection(s, label);
        String a = chunk(s, cid, "ib-a" + s.hasNames());
        String b = chunk(s, cid, "ib-b" + s.hasNames());
        String c = chunk(s, cid, "ib-c" + s.hasNames());
        String doc = document(s, cid);
        CatalogRepository repo = s.repo();

        assertThat(repo.importChunksBatch(TENANT, doc, label, List.of(row(0, a, 0), row(1, b, 1)))).isEqualTo(2);
        assertThat(manifest(s, doc)).containsEntry(0, new Held(a, 0, cid)).containsEntry(1, new Held(b, 1, cid)).hasSize(2);

        // the converging re-import: a changed chunk at position 1 replaces the stored one (the full-column upsert)
        assertThat(repo.importChunksBatch(TENANT, doc, label, List.of(row(0, a, 0), row(1, c, 7)))).isEqualTo(2);
        assertThat(manifest(s, doc)).as("the second import converged on the new state")
            .containsEntry(0, new Held(a, 0, cid)).containsEntry(1, new Held(c, 7, cid)).hasSize(2);
        if (s.hasNames()) {
            assertThat(manifestNames(s, doc)).containsEntry(0, label).containsEntry(1, label);
        }
    }

    @Test
    void preDrop_importChunksBatch() {
        importChunksBatchFilesTheRowsByIdAndConverges(pre);
    }

    @Test
    void post5_importChunksBatch() {
        importChunksBatchFilesTheRowsByIdAndConverges(post5);
    }

    // -- rehomeCollection ----------------------------------------------------------------------------------------------------------

    private void rehomeMovesTheChunksAndTheManifestByIdAlone(Store s) {
        String srcLabel = label();
        String dstLabel = label();
        long src = collection(s, srcLabel);
        long dst = collection(s, dstLabel);
        String a = chunk(s, src, "rh-a" + s.hasNames());
        String b = chunk(s, src, "rh-b" + s.hasNames());
        String doc = document(s, src);
        s.su(ctx -> {
            String model = ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(src)).fetchOne(CATALOG_COLLECTIONS.EMBEDDING_MODEL);
            int p = 0;
            for (String hex : List.of(a, b)) {
                ctx.insertInto(CATALOG_DOCUMENT_CHUNKS)
                    .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, TENANT).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
                    .set(CATALOG_DOCUMENT_CHUNKS.POSITION, p).set(CATALOG_DOCUMENT_CHUNKS.CHASH, Chash.fromHex(hex).toBytes())
                    .set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, p).set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, src)
                    .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, model).execute();
                p++;
            }
            return null;
        });

        CatalogRepository.RehomeResult result = s.repo().rehomeCollection(TENANT, srcLabel, dstLabel);

        assertThat(result.movedChunks()).as("both chunks moved").isEqualTo(2);
        assertThat(result.movedDocuments()).as("the document moved").isEqualTo(1);
        assertThat(result.status().done()).as("nothing movable still names the source").isTrue();
        assertThat(manifest(s, doc)).as("the manifest rows the chunk update carried are filed under the target's id")
            .containsEntry(0, new Held(a, 0, dst)).containsEntry(1, new Held(b, 1, dst)).hasSize(2);
        long chunksAtTarget = s.su(ctx -> (long) ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION_ID.eq(dst))));
        long chunksAtSource = s.su(ctx -> (long) ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION_ID.eq(src))));
        assertThat(chunksAtTarget).isEqualTo(2);
        assertThat(chunksAtSource).isZero();
        if (s.hasNames()) {
            assertThat(chunkNames(s, dst)).as("the W-B trigger gave the moved chunks the target's name").containsExactly(dstLabel);
            assertThat(manifestNames(s, doc)).as("and the manifest rows too").containsEntry(0, dstLabel).containsEntry(1, dstLabel);
        }
    }

    @Test
    void preDrop_rehomeCollection() {
        rehomeMovesTheChunksAndTheManifestByIdAlone(pre);
    }

    @Test
    void post5_rehomeCollection() {
        rehomeMovesTheChunksAndTheManifestByIdAlone(post5);
    }
}
