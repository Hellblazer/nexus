// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_META;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.TenantExportKeys;
import dev.nexus.service.db.TenantExportParityBridge;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.net.http.HttpResponse;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * RDR-229 P4.1 Phase E restore-ids (nexus-p2m1x.35): a tenant EXPORT from the store step 4 leaves ("post5": the tables the ten step-4 changesets
 * touch have no collection-name column) and its RESTORE onto a second tenant of the same store. The seed writes ids only, as a post-step-4 engine
 * does; the file carries no name column for these tables, every row's collection id is the source tenant's and is mapped to the id the restore
 * drew for the same registry row. The entries still DECLARE the name foreign key and name columns (the pin of the full walk's order 5); the restore passes
 * with them as declared because the import reads an entry's references only for the columns the target has and at the parent table, never by name.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step4RestoreIdsTest {

    private static final String BGE = "bge-base-en-v15-768";
    /** The tables of the five foreign-key gaps and the taxonomy tables of the goneColumns gap that an export carries. */
    private static final List<String> TABLES = List.of("document_aspects", "document_highlights", "topics", "taxonomy_meta", "taxonomy_centroids");

    private ImportTestEnv post5;

    @BeforeAll
    void start() throws Exception {
        post5 = ImportTestEnv.startPostDrop(Shape.POST5);
    }

    @AfterAll
    void stop() {
        if (post5 != null) post5.close();
    }

    @Test
    void theTablesStep4LeavesExportWithoutNamesAndRestoreWithTheIdsOfTheNewRegistryRow() throws Exception {
        String src = "t-p41-ids-src";
        String token = post5.newTenant(src);
        String coll = TenantExportBatteryTest.Seed.collection(src, 768);
        post5.su(ctx -> {
            seed(ctx, src, coll);
            return null;
        });
        for (String table : TABLES) {
            assertThat(post5.count(table, src)).as("non-vacuity: %s seeded", table).isPositive();
        }

        for (String table : List.of("document_aspects", "document_highlights", "topics", "taxonomy_meta")) {
            assertThat(dev.nexus.service.db.TenantExport.entry(table).orElseThrow().references()).as("non-vacuity: %s's entry still declares the name foreign key", table)
                .anySatisfy(r -> assertThat(r.columns()).contains("collection"));
        }
        ImportTestEnv.BackupFile file = post5.export(token);
        for (String table : TABLES) {
            assertThat(file.tableNames()).as("the header lists " + table).contains(table);
            assertThat(file.rows(table)).as("every %s row is in the file", table).isEqualTo(post5.count(table, src));
            assertThat(columns(file, table)).as("%s carries no collection-name column, which the store no longer has", table).doesNotContain("collection");
            assertThat(columns(file, table)).as("%s carries the id", table).contains("collection_id");
        }

        String dst = "t-p41-ids-dst";
        JsonNode end = post5.restore(post5.newTenant(dst), file);
        assertThat(end.path("status").asText()).as(end.toString()).isEqualTo("committed");
        // the registry row of the restore carries an id of its own (drawn by the engine), the rows hold that one and not the source's
        long srcId = post5.su(ctx -> CollectionIds.require(ctx, src, coll));
        long dstId = post5.su(ctx -> CollectionIds.require(ctx, dst, coll));
        assertThat(dstId).as("a restore mints the registry row's id, so it is not the source's").isNotEqualTo(srcId);
        for (String table : TABLES) {
            assertThat(post5.count(table, dst)).as("%s restored in full", table).isEqualTo(post5.count(table, src));
            long onNewId = post5.su(ctx -> (long) ctx.fetchCount(DSL.table(DSL.name("nexus", table)),
                DSL.field(DSL.name("tenant_id"), String.class).eq(dst).and(DSL.field(DSL.name("collection_id"), Long.class).eq(dstId))));
            assertThat(onNewId).as("every restored %s row is filed under the restored registry row's id", table).isEqualTo(post5.count(table, dst));
        }
    }

    /**
     * K3 (the coordinator's ruling, 2026-12-06): after step 5 the registry keys on {@code (tenant_id, collection_id)}. Every registry-parity check agrees on the
     * shaped store (the key, the named reassignedId exception, the id foreign keys, no gone column, no trigger gap), so the entry's export key is the live key.
     */
    @Test
    void theRegistryKeysOnTheIdAndItsParityChecksAgreeOnTheStoreStep5Leaves() {
        // the live primary key, by the database's own metadata (key order), not a pg_catalog string query
        List<String> livePk = post5.su(ctx -> java.util.Arrays.stream(
            ctx.meta().getTables(DSL.name("nexus", "catalog_collections")).get(0).getPrimaryKey().getFieldsArray()).map(Field::getName).toList());
        assertThat(livePk).as("non-vacuity: step 5 swapped the registry's primary key").containsExactly("tenant_id", "collection_id");
        Map<String, List<String>> found = post5.su(ctx -> TenantExportParityBridge.mismatches(ctx, Set.of("catalog_collections")));
        found.forEach((check, lines) -> assertThat(lines).as("registry parity, %s", check).isEmpty());
    }

    /**
     * K3 (tamsin's bar, a) to (c): a live collection and a tombstone of the same label, each with children, export and restore. The file's registry key is
     * {@code (tenant_id, collection_id)} and a cursor on it decodes; every child row's id is the new id of ITS registry row (the live's children on the live
     * row, the tombstone's on the tombstone), assert per child; and the tombstone's successor is the restored live row.
     */
    @Test
    void aLiveCollectionAndATombstoneOfOneLabelRestoreEachWithItsOwnChildren() throws Exception {
        String src = "t-p41-tomb-src";
        String token = post5.newTenant(src);
        String coll = TenantExportBatteryTest.Seed.collection(src, 768);
        Map<String, Long> srcIds = post5.su(ctx -> {
            PgContainerHelper.insertCollection(ctx, src, coll, BGE);
            long live = CollectionIds.require(ctx, src, coll);
            long tomb = cloneRegistryRowAsTombstone(ctx, src, live);
            for (int i = 1; i <= 2; i++) {
                insert(ctx, "topics", List.of(col("tenant_id"), col("label"), col("collection_id"), col("created_at")), src, "live-topic-" + i, live, DSL.currentOffsetDateTime());
                insert(ctx, "topics", List.of(col("tenant_id"), col("label"), col("collection_id"), col("created_at")), src, "tomb-topic-" + i, tomb, DSL.currentOffsetDateTime());
            }
            insert(ctx, "taxonomy_meta", List.of(col("tenant_id"), col("collection_id")), src, tomb);
            Map<String, Long> ids = new LinkedHashMap<>();
            ids.put("live", live);
            ids.put("tomb", tomb);
            return ids;
        });
        assertThat(srcIds.get("tomb")).as("non-vacuity: a second registry row of the same label").isNotEqualTo(srcIds.get("live"));
        long sameLabel = post5.su(ctx -> (long) ctx.fetchCount(DSL.table(DSL.name("nexus", "catalog_collections")),
            DSL.field(DSL.name("tenant_id"), String.class).eq(src).and(DSL.field(DSL.name("name"), String.class).eq(coll))));
        assertThat(sameLabel).as("both rows carry the label").isEqualTo(2);

        ImportTestEnv.BackupFile file = post5.export(token);
        assertThat(keyOf(file, "catalog_collections")).as("the file keys the registry on the id (a)").containsExactly("tenant_id", "collection_id");
        String dst = "t-p41-tomb-dst";
        JsonNode end = post5.restore(post5.newTenant(dst), file);
        assertThat(end.path("status").asText()).as(end.toString()).isEqualTo("committed");
        Map<String, Long> dstIds = post5.su(ctx -> {
            Map<String, Long> ids = new LinkedHashMap<>();
            for (var r : ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID, CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
                    .where(CATALOG_COLLECTIONS.TENANT_ID.eq(dst)).and(CATALOG_COLLECTIONS.NAME.eq(coll)).fetch()) {
                ids.put(r.get(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID) == null ? "live" : "tomb", r.get(CATALOG_COLLECTIONS.COLLECTION_ID));
            }
            return ids;
        });
        assertThat(dstIds).as("the restore holds one live row and one tombstone of the label").containsOnlyKeys("live", "tomb");
        Map<String, Long> topicsDst = post5.su(ctx -> {
            Map<String, Long> m = new LinkedHashMap<>();
            ctx.select(TOPICS.LABEL, TOPICS.COLLECTION_ID).from(TOPICS).where(TOPICS.TENANT_ID.eq(dst)).orderBy(TOPICS.LABEL)
                .forEach(r -> m.put(r.get(TOPICS.LABEL), r.get(TOPICS.COLLECTION_ID)));
            return m;
        });
        assertThat(topicsDst).as("each child on the new id of its own registry row, not on the label's other row")
            .containsEntry("live-topic-1", dstIds.get("live")).containsEntry("live-topic-2", dstIds.get("live"))
            .containsEntry("tomb-topic-1", dstIds.get("tomb")).containsEntry("tomb-topic-2", dstIds.get("tomb")).hasSize(4);
        Long metaId = post5.su(ctx -> ctx.select(TAXONOMY_META.COLLECTION_ID).from(TAXONOMY_META).where(TAXONOMY_META.TENANT_ID.eq(dst)).fetchOne().value1());
        assertThat(metaId).as("the tombstone's taxonomy_meta row is on the tombstone's new id").isEqualTo(dstIds.get("tomb"));
        Long successor = post5.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(dst)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(dstIds.get("tomb"))).fetchOne().value1());
        assertThat(successor).as("the tombstone names the restored live row as its successor").isEqualTo(dstIds.get("live"));
        assertThat(dstIds.values()).as("a restore draws new ids").doesNotContainAnyElementsOf(srcIds.values());
    }

    /**
     * The registry's cursor is the id key (tamsin's bar (a), the critique's minors): after the live row's key one row is left, the tombstone's, whose last key decodes
     * against the id key to (tenant, its id); after that key nothing is left and the page is the last; a cursor of the name shape is a 400.
     */
    @Test
    void theRegistrysCursorsAreOnTheIdKeyAtTheBoundaryAndAFalseNameCursorIsRefused() throws Exception {
        String src = "t-p41-cursor-src";
        String token = post5.newTenant(src);
        String coll = TenantExportBatteryTest.Seed.collection(src, 768);
        Map<String, Long> srcIds = post5.su(ctx -> {
            PgContainerHelper.insertCollection(ctx, src, coll, BGE);
            long live = CollectionIds.require(ctx, src, coll);
            Map<String, Long> ids = new LinkedHashMap<>();
            ids.put("live", live);
            ids.put("tomb", cloneRegistryRowAsTombstone(ctx, src, live));
            return ids;
        });
        String afterLive = TenantExportKeys.encode(List.of(src, String.valueOf(srcIds.get("live"))));
        HttpResponse<String> opened = post5.call("POST", "/v1/tenant/export", token);
        assertThat(opened.statusCode()).as(opened.body()).isEqualTo(200);
        String session = ImportTestEnv.json(opened).get("session_id").asText();
        try {
            // after the live row's key the one row left is the tombstone's, and its last key decodes against the id key to (tenant, the tombstone's id)
            HttpResponse<byte[]> page = registryPage(token, session, afterLive);
            assertThat(page.statusCode()).isEqualTo(200);
            assertThat(page.headers().firstValue("X-Nexus-Export-Rows")).as("the rows after the live row's key").contains("1");
            assertThat(page.headers().firstValue("X-Nexus-Export-Last-Key").map(k -> TenantExportKeys.decode(k, dev.nexus.service.db.TenantExport.entry("catalog_collections").orElseThrow().primaryKey())))
                .as("the last key of that page is the tombstone's (tenant, id)").contains(List.of(src, String.valueOf(srcIds.get("tomb"))));
            // the boundary: after the last row's key there is nothing, and the page says it is the last
            HttpResponse<byte[]> end = registryPage(token, session, TenantExportKeys.encode(List.of(src, String.valueOf(srcIds.get("tomb")))));
            assertThat(end.statusCode()).isEqualTo(200);
            assertThat(end.headers().firstValue("X-Nexus-Export-Rows")).as("no row after the last key").contains("0");
            assertThat(end.headers().firstValue("X-Nexus-Export-Done")).contains("true");
            // a cursor of the name shape (the declared key) is no cursor of the id-keyed registry: a plain 400, before a read is opened
            HttpResponse<byte[]> byName = registryPage(token, session, TenantExportKeys.encode(List.of(src, coll)));
            assertThat(byName.statusCode()).as(new String(byName.body(), java.nio.charset.StandardCharsets.UTF_8)).isEqualTo(400);
        } finally {
            post5.call("DELETE", "/v1/tenant/export/" + session, token);
        }

    }

    /**
     * linda's check: a restore never inserts a file's collection id as it is. The registry stage's ids are drawn from the registry's sequence ({@code RestoreIdFill#drawRegistryIds},
     * {@code nextval}), so the sequence is past every id the restore wrote, and a collection minted afterwards gets a fresh id instead of a 23505 on
     * {@code catalog_collections_tenant_collection_id_key}. The file comes from a store whose sequence sits exactly where the target's next mint would draw.
     */
    @Test
    void aRestoreOfAFileWhoseIdsSitAtTheTargetsSequenceLeavesTheNextMintAFreshId() throws Exception {
        ImportTestEnv source = ImportTestEnv.startPostDrop(Shape.POST5);
        try {
            long last = post5.su(ctx -> ctx.select(DSL.field(DSL.name("last_value"), Long.class))
                .from(DSL.table(DSL.name("nexus", "catalog_collections_collection_id_seq"))).fetchOne().value1());
            source.su(ctx -> ctx.select(DSL.function("setval", Long.class,
                DSL.function("to_regclass", Object.class, DSL.val("nexus.catalog_collections_collection_id_seq")), DSL.val(last), DSL.inline(true)))
                .fetchOne().value1());
            String src = "t-p41-seq-src";
            String token = source.newTenant(src);
            String coll = TenantExportBatteryTest.Seed.collection(src, 768);
            long srcId = source.su(ctx -> {
                PgContainerHelper.insertCollection(ctx, src, coll, BGE);
                return CollectionIds.require(ctx, src, coll);
            });
            assertThat(srcId).as("non-vacuity: the file's id is the one the target's next mint would draw").isEqualTo(last + 1);
            ImportTestEnv.BackupFile file = source.export(token);

            String dst = "t-p41-seq-dst";
            JsonNode end = post5.restore(post5.newTenant(dst), file);
            assertThat(end.path("status").asText()).as(end.toString()).isEqualTo("committed");
            long restored = post5.su(ctx -> CollectionIds.require(ctx, dst, coll));
            long minted = post5.su(ctx -> {
                PgContainerHelper.insertCollection(ctx, dst, coll + "-minted", BGE);
                return CollectionIds.require(ctx, dst, coll + "-minted");
            });
            assertThat(minted).as("the mint after the restore draws a fresh id").isGreaterThan(restored).isNotEqualTo(restored);
        } finally {
            source.close();
        }
    }

    /** The registry row {@code live} cloned with every column but its id, as a tombstone naming {@code live} as successor; returns its id. */
    static long cloneRegistryRowAsTombstone(DSLContext ctx, String tenant, long live) {
        var info = DSL.table(DSL.name("information_schema", "columns"));
        List<Field<Object>> cols = ctx.select(DSL.field(DSL.name("column_name"), String.class)).from(info)
            .where(DSL.field(DSL.name("table_schema"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("table_name"), String.class).eq("catalog_collections"))
            .and(DSL.field(DSL.name("is_generated"), String.class).eq("NEVER"))
            .and(DSL.field(DSL.name("column_name"), String.class).notIn("collection_id", "superseded_by_id"))
            .orderBy(DSL.field(DSL.name("ordinal_position")))
            .fetch(0, String.class).stream().map(c -> DSL.field(DSL.name(c))).toList();
        List<Field<?>> into = new ArrayList<>(cols);
        into.add(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID);
        List<Field<?>> from = new ArrayList<>(cols);
        from.add(DSL.val(live));
        return ctx.insertInto(CATALOG_COLLECTIONS, into)
            .select(ctx.select(from).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(live)))
            .returning(CATALOG_COLLECTIONS.COLLECTION_ID).fetchOne().getCollectionId();
    }

    private HttpResponse<byte[]> registryPage(String token, String session, String after) throws Exception {
        return post5.http.send(TestHttp.request(post5.url("/v1/tenant/export/" + session + "/rows?table=catalog_collections&after="
            + java.net.URLEncoder.encode(after, java.nio.charset.StandardCharsets.UTF_8))).header("Authorization", "Bearer " + token).GET().build(),
            HttpResponse.BodyHandlers.ofByteArray());
    }

    private static List<String> keyOf(ImportTestEnv.BackupFile file, String table) {
        List<String> key = new ArrayList<>();
        file.table(table).withArray("primary_key").forEach(c -> key.add(c.asText()));
        return key;
    }

    private static void seed(DSLContext ctx, String t, String coll) {
        PgContainerHelper.insertCollection(ctx, t, coll, BGE);
        long collId = CollectionIds.require(ctx, t, coll);
        for (int i = 1; i <= 2; i++) {
            insert(ctx, "catalog_documents", List.of(col("tenant_id"), col("tumbler"), col("title"), col("physical_collection_id")), t, "1.1." + i, "doc " + i, collId);
        }
        for (int i = 1; i <= 2; i++) {
            insert(ctx, "document_aspects", List.of(col("tenant_id"), col("collection_id"), col("source_path"), col("extracted_at"), col("model_version"),
                col("extractor_name"), col("source_uri"), col("doc_id")), t, collId, "p" + i, DSL.currentOffsetDateTime(), "m", "e", "u" + i, "1.1." + i);
            insert(ctx, "document_highlights", List.of(col("tenant_id"), col("doc_id"), col("source_uri"), col("collection_id"), col("ingested_at")),
                t, "1.1." + i, "u" + i, collId, DSL.currentOffsetDateTime());
        }
        for (int i = 1; i <= 3; i++) {
            insert(ctx, "topics", List.of(col("tenant_id"), col("label"), col("collection_id"), col("created_at")), t, "topic " + i, collId, DSL.currentOffsetDateTime());
        }
        insert(ctx, "taxonomy_meta", List.of(col("tenant_id"), col("collection_id")), t, collId);
        long topic = ctx.select(DSL.max(DSL.field(DSL.name("id"), Long.class))).from(DSL.table(DSL.name("nexus", "topics")))
            .where(DSL.field(DSL.name("tenant_id"), String.class).eq(t)).fetchOne().value1();
        insert(ctx, "taxonomy_centroids", List.of(col("tenant_id"), col("collection_id"), col("topic_id"), col("label"), col("embedding_model"), VectorSeeds.centroidEmbedding(768)),
            t, collId, topic, "centroid", BGE, DSL.val(TenantExportBatteryTest.Seed.vector(768, 3), VectorSeeds.centroidEmbedding(768)));
    }

    private static List<String> columns(ImportTestEnv.BackupFile file, String table) {
        List<String> names = new ArrayList<>();
        file.table(table).withArray("columns").forEach(c -> names.add(c.isTextual() ? c.asText() : c.path("name").asText()));
        return names;
    }

    private static Field<Object> col(String name) {
        return DSL.field(DSL.name(name));
    }

    /** One INSERT into {@code nexus.<table>}: a value that is a field goes in as it is, any other is bound by its Java type. */
    private static void insert(DSLContext ctx, String table, List<Field<?>> columns, Object... values) {
        ctx.insertInto(DSL.table(DSL.name("nexus", table)), columns)
            .values(java.util.Arrays.stream(values).<Field<?>>map(v -> v instanceof Field<?> f ? f : DSL.val(v)).toList()).execute();
    }
}
