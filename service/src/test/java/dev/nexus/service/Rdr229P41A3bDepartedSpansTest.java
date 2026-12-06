// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.RenameGuard;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.PgVectorRepository;
import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Disabled;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

/**
 * RDR-229 P4.1 A3b, the departed-writer-span clear of {@code DepartedWriterSpans} (nexus-p2m1x.35): after a document stops holding a chunk, the
 * statement that clears the departed writer's span from the chunk row finds the chunk by its collection id and names no name column, so it runs
 * on the schema where the chunk family has lost its name column. Pre-drop (the column exists and the W-B and name-from-chunk triggers fill it),
 * POST2 and POST5 of {@link Rdr229PostDropSchemaFixture}; each asserts the chunk row's metadata afterwards.
 *
 * <p>The departure goes through {@code CatalogRepository.writeManifest}, which also reads the registry ({@code catalog_collections.superseded_by})
 * and the document's {@code physical_collection}, which POST5 drops: that leg is POST2 and pre-drop only until the registry and catalog packages
 * are id-only.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41A3bDepartedSpansTest {

    private static final Gate3 LATCHED = () -> true;
    private static final String TENANT = "p41-a3b-manifest";
    private static final String COLL = "knowledge__p41a3bmanifest__minilm-l6-v2-384__v1";
    private static final String MODEL = "minilm-l6-v2-384";
    private static final String DOC_P = "a3b-doc-p";
    private static final String DOC_A = "a3b-doc-a";
    private static final String REGISTRY_BLOCKED =
        "POST5: writeManifest reads catalog_collections.superseded_by and catalog_documents.physical_collection (registry and catalog packages)";

    private static String chash(String name) {
        return Chash.ofText("a3b-manifest-" + name).toHex();
    }

    private record Store(PostgreSQLContainer<?> pg, HikariDataSource ds, TenantScope scope, CatalogRepository catalog) {
        void close() {
            ds.close();
            pg.stop();
        }
    }

    private Store pre;
    private Store post2;
    private Store post5;

    @BeforeAll
    void startAll() throws Exception {
        pre = start(null);
        post2 = start(Shape.POST2);
        post5 = start(Shape.POST5);
    }

    @AfterAll
    void stopAll() {
        for (Store s : new Store[] {pre, post2, post5}) {
            if (s != null) s.close();
        }
    }

    private static Store start(Shape shape) throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            PgContainerHelper.insertCollection(ctx, TENANT, COLL);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        var ds = new HikariDataSource(cfg);
        var scope = new TenantScope(ds);
        seed(pg, scope);
        if (shape != null) {
            try (Connection su = pg.createConnection("")) {
                Rdr229PostDropSchemaFixture.applyShapeOnly(shape, su);
                ImportTestEnv.dropStaleTriggers(su);
            }
        }
        return new Store(pg, ds, scope, new CatalogRepository(scope, LATCHED, RenameGuard.open()));
    }

    /**
     * The rows the scenarios start from, written BEFORE the shape (the rows a drop leaves), by id columns only: the chunks through the
     * repository's own write, the documents and manifest rows by the superuser.
     */
    private static void seed(PostgreSQLContainer<?> pg, TenantScope scope) throws Exception {
        var embedder = new PgVectorRepositoryContractTest.FakeEmbedder(384);
        var vec = new PgVectorRepository(scope, embedder, embedder, LATCHED);
        // x: written last by DOC_P, which holds it with the span; DOC_A holds it too and has none
        vec.upsertChunks(TENANT, COLL, List.of(chash("x")), List.of("chunk x"), List.of(spanMeta(500, 510, 5000, 5100)));
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            long id = CollectionIds.require(ctx, TENANT, COLL);
            OffsetDateTime indexed = OffsetDateTime.now().minusMinutes(1);
            for (String doc : List.of(DOC_P, DOC_A)) {
                ctx.insertInto(CATALOG_DOCUMENTS)
                    .set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, doc).set(CATALOG_DOCUMENTS.TITLE, doc)
                    .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, id).set(CATALOG_DOCUMENTS.INDEXED_AT, indexed)
                    .execute();
            }
            manifest(ctx, id, DOC_P, "x", 500, 510, 5000, 5100);
            manifest(ctx, id, DOC_A, "x", null, null, null, null);
        }
    }

    private static Map<String, Object> spanMeta(int ls, int le, int cs, int ce) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("line_start", ls);
        m.put("line_end", le);
        m.put("chunk_start_char", cs);
        m.put("chunk_end_char", ce);
        return m;
    }

    private static void manifest(DSLContext ctx, long id, String doc, String chunk, Integer ls, Integer le, Integer cs, Integer ce) {
        ctx.insertInto(CATALOG_DOCUMENT_CHUNKS)
            .set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, TENANT).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
            .set(CATALOG_DOCUMENT_CHUNKS.POSITION, 0)
            .set(CATALOG_DOCUMENT_CHUNKS.CHASH, HexFormat.of().parseHex(chash(chunk)))
            .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, id).set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, MODEL)
            .set(CATALOG_DOCUMENT_CHUNKS.LINE_START, ls).set(CATALOG_DOCUMENT_CHUNKS.LINE_END, le)
            .set(CATALOG_DOCUMENT_CHUNKS.CHAR_START, cs).set(CATALOG_DOCUMENT_CHUNKS.CHAR_END, ce)
            .execute();
    }

    // ---- DepartedWriterSpans: the clear after a departure --------------------------------------------------------------

    private void departedSpans(Store s) throws Exception {
        s.catalog().writeManifest(TENANT, DOC_P, COLL, List.of());
        try (Connection su = s.pg().createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            String metadata = ctx.select(CHUNKS.METADATA.cast(String.class)).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.COLLECTION_ID.eq(CollectionIds.require(ctx, TENANT, COLL)))
                .and(CHUNKS.CHASH.eq(HexFormat.of().parseHex(chash("x"))))
                .fetchOne(0, String.class);
            assertThat(metadata).as("the sole remaining holder has no span: the departed writer's span is cleared from the chunk")
                .doesNotContain("line_start").doesNotContain("chunk_end_char");
        }
    }

    @Test
    void preDrop_theDepartedWritersSpanIsClearedFromTheChunk() throws Exception {
        departedSpans(pre);
    }

    @Test
    void post2_theDepartedWritersSpanIsClearedFromTheChunk() throws Exception {
        departedSpans(post2);
    }

    @Test
    @Disabled(REGISTRY_BLOCKED)
    void post5_theDepartedWritersSpanIsClearedFromTheChunk() throws Exception {
        departedSpans(post5);
    }
}
