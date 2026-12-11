// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.TenantExport;
import dev.nexus.service.db.TenantExportKeys;
import dev.nexus.service.db.TenantExportReads;
import dev.nexus.service.db.TenantExportSessions;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.security.MessageDigest;
import java.time.Clock;
import java.time.Duration;
import java.util.Comparator;
import java.util.HexFormat;
import java.util.ArrayList;
import java.util.List;

/**
 * RDR-229 P4.1 Phase C (nexus-p2m1x.35, P41-C): a tenant EXPORT from the store the drop move's real {@code on_complete} leaves ("post2": the chunk
 * family has no collection-name column). The chunk family's declared keys named {@code collection}, so once the move committed every page of
 * {@code chunks} and {@code chunk_orphaned_at} failed on a column that no longer exists. The store is {@link ImportTestEnv#startPostDrop}: the
 * stamped pre-drop store plus {@code P41DropMove.onComplete()} itself, no copy of its statements.
 *
 * <p>The seed writes ids only, as a post-drop engine does. The export is paged in full (every table, every page) and the file restores onto a
 * second tenant of the same store with every chunk-family row, so the keys the importer pages and stages by are the ones the exporter declared.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41ExportTest {

    private static final String BGE = "bge-base-en-v15-768";

    private ImportTestEnv post2;
    private ImportTestEnv pre;

    @BeforeAll
    void start() throws Exception {
        post2 = ImportTestEnv.startPostDrop(Shape.POST2);
        pre = ImportTestEnv.startStampedPreDrop();
    }

    @AfterAll
    void stop() {
        if (post2 != null) post2.close();
        if (pre != null) pre.close();
    }

    @Test
    void theChunkFamilyExportsAndRestoresFromTheStoreTheRealDropMoveLeaves() throws Exception {
        String src = "t-p41-exp-src";
        String token = post2.newTenant(src);
        String coll = TenantExportBatteryTest.Seed.collection(src, 768);
        long[] counts = post2.su(ctx -> seed(ctx, src, coll));
        assertThat(counts).as("non-vacuity: chunks, manifest rows, orphan rows seeded").containsExactly(5, 3, 2);

        ImportTestEnv.BackupFile file = post2.export(token);
        for (String table : List.of("chunks", "catalog_document_chunks", "chunk_orphaned_at")) {
            assertThat(file.tableNames()).as("the header lists " + table).contains(table);
        }
        assertThat(file.rows("chunks")).as("every chunk is in the file").isEqualTo(counts[0]);
        assertThat(file.rows("catalog_document_chunks")).isEqualTo(counts[1]);
        assertThat(file.rows("chunk_orphaned_at")).isEqualTo(counts[2]);
        for (String table : List.of("chunks", "catalog_document_chunks", "chunk_orphaned_at")) {
            assertThat(columns(file, table)).as(table + " carries no collection-name column, which the store no longer has").doesNotContain("collection");
        }

        String dst = "t-p41-exp-dst";
        JsonNode end = post2.restore(post2.newTenant(dst), file);
        assertThat(end.path("status").asText()).as(end.toString()).isEqualTo("committed");
        assertThat(post2.count("chunks", dst)).isEqualTo(counts[0]);
        assertThat(post2.count("catalog_document_chunks", dst)).isEqualTo(counts[1]);
        assertThat(post2.count("chunk_orphaned_at", dst)).isEqualTo(counts[2]);
    }

    /**
     * The chunk family's export over SEVERAL pages on the real post-step-2 store: the header's key, the rows' order, and the cursor. The key on a
     * post-drop store is the collection id (a bigint), not the name, so the cursor is parsed and bound as a bigint and the ordered scan runs on
     * the id key. Two collections of one tenant, so the id (not only the hash) decides the order; pages of a few rows.
     */
    @Test
    void aMultiPageExportKeepsTheIdKeyInTheHeaderAndItsCursorRoundTrips() throws Exception {
        String t = "t-p41-exp-pages";
        post2.newTenant(t);
        String c1 = TenantExportBatteryTest.Seed.collection(t, 768);
        String c2 = TenantExportBatteryTest.Seed.collection(t, 768, "b");
        List<List<String>> chunkKeys = new ArrayList<>();
        List<List<String>> orphanKeys = new ArrayList<>();
        post2.su(ctx -> {
            seedCollection(ctx, t, c1, 7, 3, chunkKeys, orphanKeys);
            seedCollection(ctx, t, c2, 6, 2, chunkKeys, orphanKeys);
            return null;
        });
        // key order: collection id, then chash (the hex of the unsigned bytes sorts as bytea does)
        Comparator<List<String>> order = Comparator.<List<String>>comparingLong(k -> Long.parseLong(k.get(1))).thenComparing(k -> k.get(2));
        chunkKeys.sort(order);
        orphanKeys.sort(order);
        assertThat(chunkKeys).as("non-vacuity: 13 chunks over two collection ids").hasSize(13);
        assertThat(chunkKeys.stream().map(k -> k.get(1)).distinct().count()).isEqualTo(2);
        assertThat(orphanKeys).hasSize(5);

        var config = TenantExportSessions.Config.defaults().withLockTimeoutMs(300).withSweepInterval(Duration.ofHours(1));
        try (var sessions = new TenantExportSessions(post2.ds, config, Clock.systemUTC())) {
            var opened = sessions.open(t);
            var header = opened.header().tables();
            assertThat(header.stream().filter(h -> h.name().equals("chunks")).findFirst().orElseThrow().primaryKey())
                .as("the header's key for chunks").containsExactly("tenant_id", "collection_id", "chash", "embedding_model");
            assertThat(header.stream().filter(h -> h.name().equals("chunk_orphaned_at")).findFirst().orElseThrow().primaryKey())
                .as("the header's key for chunk_orphaned_at").containsExactly("tenant_id", "collection_id", "chash");
            String snapshot = opened.session().snapshotId();
            assertThat(pagedKeys(sessions, snapshot, t, header, "chunks", 4, 4)).as("every chunk, in key order, across pages").isEqualTo(chunkKeys);
            assertThat(pagedKeys(sessions, snapshot, t, header, "chunk_orphaned_at", 2, 3)).as("every orphan row, in key order").isEqualTo(orphanKeys);
        }
    }

    /**
     * A cursor that decodes as neither the declared key nor its id twin is a 400 before any session read, on the store before the drop and on the
     * one after it. A cursor of the declared (name) shape on a post-drop store passes that first check and is refused by the read's own decode
     * against the key its snapshot has: still a 400, never a 500.
     */
    @Test
    void aMalformedCursorIs400BeforeAndAfterTheDrop() throws Exception {
        for (var env : List.of(pre, post2)) {
            String tenant = env == pre ? "t-p41-bad-pre" : "t-p41-bad-post";
            String token = env.newTenant(tenant);
            var open = env.call("POST", "/v1/tenant/export", token);
            assertThat(open.statusCode()).as(open.body()).isEqualTo(200);
            String id = ImportTestEnv.json(open).get("session_id").asText();
            String wrongArity = TenantExportKeys.encode(List.of("only-one-part"));
            for (String after : List.of("!!not-base64", wrongArity)) {
                var r = env.call("GET", "/v1/tenant/export/" + id + "/rows?table=chunks&after=" + ImportTestEnv.enc(after), token);
                assertThat(r.statusCode()).as("%s: after=%s -> %s", tenant, after, r.body()).isEqualTo(400);
                assertThat(r.body()).contains("malformed_after");
            }
            if (env == post2) {
                String nameShaped = TenantExportKeys.encode(List.of(tenant, "docs__some-collection__m__v1", "aa", "bge-base-en-v15-768"));
                var r = env.call("GET", "/v1/tenant/export/" + id + "/rows?table=chunks&after=" + ImportTestEnv.enc(nameShaped), token);
                assertThat(r.statusCode()).as("a name-shaped cursor on the id key: %s", r.body()).isEqualTo(400);
                assertThat(r.body()).contains("malformed_after");
            }
            assertThat(env.call("DELETE", "/v1/tenant/export/" + id, token).statusCode()).isEqualTo(200);
        }
    }

    /**
     * RDR-229 Q5 (nexus-p2m1x.35.6): the registry is keyed on {@code (tenant_id, collection_id)} on the stores that have not run step 5 (both of these still have
     * {@code superseded_by} and the name as primary key, the id a UNIQUE beside it): the header's key, the order the rows come in and the cursor are the id's. Two
     * collections inserted in the opposite order to their names, so a read in name order would come out the other way, paged one row at a time.
     */
    @Test
    void theRegistryIsKeyedOnTheIdOnAStoreBeforeStep5() throws Exception {
        for (var env : List.of(pre, post2)) {
            String t = env == pre ? "t-p41-reg-pre" : "t-p41-reg-post2";
            String token = env.newTenant(t);
            String byNameFirst = TenantExportBatteryTest.Seed.collection(t, 768), byNameSecond = TenantExportBatteryTest.Seed.collection(t, 768, "b");
            assertThat(byNameFirst).as("non-vacuity: the names sort in the order opposite to the inserts").isLessThan(byNameSecond);
            List<Long> ids = env.su(ctx -> {
                PgContainerHelper.insertCollection(ctx, t, byNameSecond, BGE);
                PgContainerHelper.insertCollection(ctx, t, byNameFirst, BGE);
                return List.of(CollectionIds.require(ctx, t, byNameSecond), CollectionIds.require(ctx, t, byNameFirst));
            });
            assertThat(ids.get(0)).isLessThan(ids.get(1));
            var declared = TenantExport.exportable("catalog_collections").orElseThrow();
            boolean hasSupersededBy = env.<Boolean>su(ctx -> ctx.fetchExists(DSL.select().from(DSL.table(DSL.name("information_schema", "columns")))
                .where(DSL.field(DSL.name("table_schema")).eq("nexus"), DSL.field(DSL.name("table_name")).eq("catalog_collections"),
                    DSL.field(DSL.name("column_name")).eq("superseded_by"))));
            assertThat(hasSupersededBy).as("non-vacuity: this store still has superseded_by, so step 5 has not run").isTrue();
            List<String> constraints = env.su(ctx -> ctx.fetch("select pg_get_constraintdef(oid) from pg_constraint where conrelid = 'nexus.catalog_collections'::regclass and contype in ('p', 'u')")
                .getValues(0, String.class));
            assertThat(constraints).as("non-vacuity: the primary key is still the name and the id a UNIQUE beside the tenant")
                .contains("PRIMARY KEY (tenant_id, name)", "UNIQUE (tenant_id, collection_id)");
            var config = TenantExportSessions.Config.defaults().withLockTimeoutMs(300).withSweepInterval(Duration.ofHours(1));
            try (var sessions = new TenantExportSessions(env.ds, config, Clock.systemUTC())) {
                var opened = sessions.open(t);
                assertThat(opened.header().tables().stream().filter(h -> h.name().equals("catalog_collections")).findFirst().orElseThrow().primaryKey())
                    .as("the header's key for the registry").containsExactly("tenant_id", "collection_id");
                List<List<String>> lastKeys = new ArrayList<>();
                String cursor = null;
                for (int pages = 0; pages < 5; pages++) {
                    var page = sessions.reads().pageAfterText(opened.session().snapshotId(), t, declared, cursor, 1 << 20, 1);
                    if (page.rows() > 0) {
                        lastKeys.add(TenantExportKeys.decode(page.lastKey(), declared.primaryKey()));
                        cursor = page.lastKey();
                    }
                    if (page.done()) break;
                }
                assertThat(lastKeys).as("one row a page, in collection id order").containsExactly(
                    List.of(t, Long.toString(ids.get(0))), List.of(t, Long.toString(ids.get(1))));
            }
            var open = env.call("POST", "/v1/tenant/export", token);
            String id = ImportTestEnv.json(open).get("session_id").asText();
            String idCursor = TenantExportKeys.encode(List.of(t, Long.toString(ids.get(0))));
            var ok = env.call("GET", "/v1/tenant/export/" + id + "/rows?table=catalog_collections&after=" + ImportTestEnv.enc(idCursor), token);
            assertThat(ok.statusCode()).as("an id cursor of the registry: %s", ok.body()).isEqualTo(200);
            var byName = env.call("GET", "/v1/tenant/export/" + id + "/rows?table=catalog_collections&after="
                + ImportTestEnv.enc(TenantExportKeys.encode(List.of(t, byNameFirst))), token);
            assertThat(byName.statusCode()).as("a name cursor of the registry is no cursor of its key: %s", byName.body()).isEqualTo(400);
            assertThat(byName.body()).contains("malformed_after");
            assertThat(env.call("DELETE", "/v1/tenant/export/" + id, token).statusCode()).isEqualTo(200);
        }
    }

    /**
     * An export session open across the drop move's {@code on_complete}: the snapshot still shows {@code chunks.collection}, the statement is
     * planned on the new shape and fails 42703. That is a 410 session_closed ("open a new session"), not a 500; a new session then exports.
     */
    @Test
    void aSessionOpenAcrossTheDropIsGoneAndANewOneExports() throws Exception {
        ImportTestEnv env = ImportTestEnv.startStampedPreDrop();
        try {
            String tenant = "t-p41-across";
            String token = env.newTenant(tenant);
            List<String> failures = new ArrayList<>();
            env.su(ctx -> {
                TenantExportBatteryTest.Seed.rows(ctx, tenant, 1, failures);
                return null;
            });
            assertThat(failures).as("the seed").isEmpty();
            var open = env.call("POST", "/v1/tenant/export", token);
            assertThat(open.statusCode()).as(open.body()).isEqualTo(200);
            String id = ImportTestEnv.json(open).get("session_id").asText();

            try (var su = env.pg.createConnection("")) {
                dev.nexus.service.datamove.P41RealDrop.apply(su);
            }
            var page = env.call("GET", "/v1/tenant/export/" + id + "/rows?table=chunks", token);
            assertThat(page.statusCode()).as("a page of the session that was open when the drop committed: %s", page.body()).isEqualTo(410);
            assertThat(page.body()).contains("session_closed").contains("open a new session");

            ImportTestEnv.BackupFile file = env.export(token);
            assertThat(file.rows("chunks")).as("a new session exports the chunks on the new shape").isPositive();
            assertThat(columns(file, "chunks")).doesNotContain("collection");
        } finally {
            env.close();
        }
    }

    /**
     * Walks {@code table} in pages of {@code maxRows} through the cursor TEXT (the route's path) and returns every row's key, read from the
     * page's own bytes as [tenant_id, collection_id, hex chash, model] (the model only for chunks). Each page's cursor must be its last row's key,
     * and the next page starts after it.
     */
    private static List<List<String>> pagedKeys(TenantExportSessions sessions, String snapshot, String tenant,
                                                List<TenantExportReads.TableHeader> header, String table, int maxRows, int expectedPages) {
        var declared = TenantExport.exportable(table).orElseThrow();
        var live = header.stream().filter(h -> h.name().equals(table)).findFirst().orElseThrow();
        List<String> names = live.columns().stream().map(TenantExport.Column::name).toList();
        int tenantAt = names.indexOf("tenant_id"), idAt = names.indexOf("collection_id"), chashAt = names.indexOf("chash"),
            modelAt = names.indexOf("embedding_model");
        assertThat(idAt).as("%s exports collection_id", table).isNotNegative();
        List<TenantExport.Column> keyColumns = live.primaryKey().stream()
            .map(n -> new TenantExport.Column(n, n.equals("collection_id") ? "bigint" : n.equals("chash") ? "bytea" : "text")).toList();
        List<List<String>> keys = new ArrayList<>();
        String cursor = null;
        int pages = 0;
        while (true) {
            TenantExportReads.Page page = sessions.reads().pageAfterText(snapshot, tenant, declared, cursor, 1 << 20, maxRows);
            pages++;
            var rows = BinaryCopyTestSupport.parse(page.body()).rows();
            assertThat(rows).hasSize(page.rows());
            List<String> last = null;
            for (var r : rows) {
                var f = r.fields();
                last = new ArrayList<>(List.of(new String(f.get(tenantAt), java.nio.charset.StandardCharsets.UTF_8),
                    Long.toString(java.nio.ByteBuffer.wrap(f.get(idAt)).getLong()), HexFormat.of().formatHex(f.get(chashAt))));
                if (table.equals("chunks")) {
                    last.add(new String(f.get(modelAt), java.nio.charset.StandardCharsets.UTF_8));
                }
                keys.add(last);
            }
            if (last != null) {
                assertThat(TenantExportKeys.decode(page.lastKey(), keyColumns)).as("page %d's cursor is its last row's key", pages).isEqualTo(last);
                cursor = page.lastKey();
            }
            if (page.done()) break;
            assertThat(page.rows()).as("a page that is not the last holds rows").isPositive();
            assertThat(pages).isLessThan(20);
        }
        assertThat(pages).as("%s pages of at most %d rows", table, maxRows).isEqualTo(expectedPages);
        return keys;
    }

    /** {@code n} chunks of {@code coll}, the last {@code orphans} of them with an orphan row; the keys are recorded as [tenant, id, hex chash, model]. */
    private static void seedCollection(DSLContext ctx, String t, String coll, int n, int orphans, List<List<String>> chunkKeys,
                                       List<List<String>> orphanKeys) {
        PgContainerHelper.insertCollection(ctx, t, coll, BGE);
        long collId = CollectionIds.require(ctx, t, coll);
        for (int i = 0; i < n; i++) {
            byte[] chash = sha256(coll + "/chunk" + i);
            insert(ctx, "chunks", List.of(col("tenant_id"), col("collection_id"), col("chash"), col("embedding_model"), col("chunk_text"),
                    VectorSeeds.chunkEmbedding(768)),
                t, collId, chash, BGE, "chunk " + i, DSL.val(TenantExportBatteryTest.Seed.vector(768, i), VectorSeeds.chunkEmbedding(768)));
            chunkKeys.add(List.of(t, Long.toString(collId), HexFormat.of().formatHex(chash), BGE));
            if (i >= n - orphans) {
                insert(ctx, "chunk_orphaned_at", List.of(col("tenant_id"), col("collection_id"), col("chash"), col("orphaned_at"), col("embedding_model")),
                    t, collId, chash, DSL.currentOffsetDateTime(), BGE);
                orphanKeys.add(List.of(t, Long.toString(collId), HexFormat.of().formatHex(chash)));
            }
        }
    }

    private static List<String> columns(ImportTestEnv.BackupFile file, String table) {
        List<String> names = new ArrayList<>();
        file.table(table).withArray("columns").forEach(c -> names.add(c.isTextual() ? c.asText() : c.path("name").asText()));
        return names;
    }

    /** One collection, five chunks of it, three manifest rows over the first three, two orphan rows over the last two: ids only. */
    private static long[] seed(DSLContext ctx, String t, String coll) {
        PgContainerHelper.insertCollection(ctx, t, coll, BGE);
        long collId = CollectionIds.require(ctx, t, coll);
        for (int i = 1; i <= 3; i++) {
            insert(ctx, "catalog_documents", List.of(col("tenant_id"), col("tumbler"), col("title"), col("physical_collection"), col("physical_collection_id")),
                t, "1.1." + i, "doc " + i, coll, collId);
        }
        List<byte[]> chashes = new ArrayList<>();
        for (int i = 0; i < 5; i++) {
            byte[] chash = sha256(t + "chunk" + i);
            chashes.add(chash);
            insert(ctx, "chunks", List.of(col("tenant_id"), col("collection_id"), col("chash"), col("embedding_model"), col("chunk_text"),
                    VectorSeeds.chunkEmbedding(768)),
                t, collId, chash, BGE, "chunk " + i, DSL.val(TenantExportBatteryTest.Seed.vector(768, i), VectorSeeds.chunkEmbedding(768)));
        }
        for (int i = 0; i < 3; i++) {
            insert(ctx, "catalog_document_chunks", List.of(col("tenant_id"), col("doc_id"), col("position"), col("chash"), col("chunk_index"),
                    col("collection_id"), col("embedding_model")),
                t, "1.1." + (i % 2 + 1), i, chashes.get(i), i, collId, BGE);
        }
        for (int i = 3; i < 5; i++) {
            insert(ctx, "chunk_orphaned_at", List.of(col("tenant_id"), col("collection_id"), col("chash"), col("orphaned_at"), col("embedding_model")),
                t, collId, chashes.get(i), DSL.currentOffsetDateTime(), BGE);
        }
        return new long[] {5, 3, 2};
    }

    private static Field<Object> col(String name) {
        return DSL.field(DSL.name(name));
    }

    /** One INSERT into {@code nexus.<table>}: a value that is a field goes in as it is, any other is bound by its Java type. */
    private static void insert(DSLContext ctx, String table, List<Field<?>> columns, Object... values) {
        ctx.insertInto(DSL.table(DSL.name("nexus", table)), columns)
            .values(java.util.Arrays.stream(values).<Field<?>>map(v -> v instanceof Field<?> f ? f : DSL.val(v)).toList()).execute();
    }

    private static byte[] sha256(String text) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(text.getBytes(java.nio.charset.StandardCharsets.UTF_8));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
