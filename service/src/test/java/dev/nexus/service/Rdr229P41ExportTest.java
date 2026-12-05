// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.CollectionIds;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.security.MessageDigest;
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

    @BeforeAll
    void start() throws Exception {
        post2 = ImportTestEnv.startPostDrop(Shape.POST2);
    }

    @AfterAll
    void stop() {
        if (post2 != null) post2.close();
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
