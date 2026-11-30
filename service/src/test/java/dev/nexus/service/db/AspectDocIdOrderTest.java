// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.PgContainerHelper;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-bocft: {@code document_aspects.doc_id} is not unique (the key is tenant, collection, source_path), so a
 * document can hold several rows, and {@link AspectRepository#getAspectByDocId} had no {@code ORDER BY}: which row a
 * reader saw was arbitrary. It now returns the newest {@code extracted_at}, then the smallest {@code source_path}
 * ({@code nx enrich aspects-duplicates} keeps the same row). Real Postgres. nexus-8ps97: the duplicates are those of a
 * store from before the unique index of aspects-006-2 (no writer leaves one any more, the import verbs included), so the index
 * is dropped and the rows are planted by SQL.
 *
 * <p>The rows go in oldest-first and the tie-break loser before the winner, so heap order (what an unordered SELECT
 * returns) is the WRONG answer: the test fails on the old query.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class AspectDocIdOrderTest {

    private static final String SVC_ROLE = "svc_aspect_order_test";
    private static final String SVC_PASS = "svc_aspect_order_pass";
    private static final String COLL = "knowledge__aspectorder__bge-base-en-v15-768__v1";
    private static final String TENANT = "aspect-order-1";

    PostgreSQLContainer<?> pg;
    com.zaxxer.hikari.HikariDataSource svcDs;
    CatalogRepository repo;
    AspectRepository aspects;
    MoveTestDb db;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        var config = new com.zaxxer.hikari.HikariConfig();
        config.setJdbcUrl(pg.getJdbcUrl());
        config.setUsername(SVC_ROLE);
        config.setPassword(SVC_PASS);
        config.setMaximumPoolSize(4);
        config.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(config);
        var scope = new TenantScope(svcDs);
        repo = new CatalogRepository(scope);
        aspects = new AspectRepository(scope);
        db = new MoveTestDb(pg);
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.allowLegacyDuplicateAspects(org.jooq.impl.DSL.using(su, org.jooq.SQLDialect.POSTGRES));
        }
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    private String doc(String title) throws Exception {
        db.registerCollection(TENANT, COLL);
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("tumbler_prefix", "1.1");
        o.put("name", "notes");
        o.put("owner_type", "curator");
        repo.upsertOwner(TENANT, o);
        Map<String, Object> f = new LinkedHashMap<>();
        f.put("title", title);
        f.put("content_type", "paper");
        f.put("corpus", "papers");
        f.put("physical_collection", COLL);
        return repo.registerDocument(TENANT, "1.1", f);
    }

    /** Planted by SQL, on a store with no unique index: no writer leaves a second row for a document any more. */
    private void plant(String docId, String sourcePath, String extractedAt) throws Exception {
        try (Connection su = pg.createConnection("")) {
            var ctx = org.jooq.impl.DSL.using(su, org.jooq.SQLDialect.POSTGRES);
            ctx.insertInto(DOCUMENT_ASPECTS, DOCUMENT_ASPECTS.TENANT_ID, DOCUMENT_ASPECTS.COLLECTION, DOCUMENT_ASPECTS.COLLECTION_ID,
                    DOCUMENT_ASPECTS.SOURCE_PATH, DOCUMENT_ASPECTS.EXTRACTED_AT, DOCUMENT_ASPECTS.MODEL_VERSION,
                    DOCUMENT_ASPECTS.EXTRACTOR_NAME, DOCUMENT_ASPECTS.SOURCE_URI, DOCUMENT_ASPECTS.DOC_ID,
                    DOCUMENT_ASPECTS.PROBLEM_FORMULATION, DOCUMENT_ASPECTS.CONFIDENCE)
                .values(TENANT, COLL, CollectionIds.require(ctx, TENANT, COLL), sourcePath,
                    java.time.OffsetDateTime.parse(extractedAt), "v1", "test", "file:///" + sourcePath, docId,
                    "problem for " + sourcePath, 0.9)
                .execute();
        }
    }

    private Object pick(String docId) {
        return aspects.getAspectByDocId(TENANT, docId).orElseThrow().get("source_path");
    }

    @Test
    void getAspectByDocIdIsDeterministicNewestExtractedAtThenSourcePath() throws Exception {
        String d = doc("order doc");
        plant(d, "m-old.pdf", "2026-06-01T10:00:00.000000Z");
        plant(d, "b-new.pdf", "2026-06-02T12:00:00.000000Z");
        plant(d, "a-new.pdf", "2026-06-02T12:00:00.000000Z");
        List<Map<String, Object>> rows = db.aspects(TENANT);
        assertThat(rows).as("the document holds three rows").hasSize(3);

        for (int i = 0; i < 5; i++) {
            assertThat(pick(d)).as("call %d: newest extracted_at wins, ties go to the smaller source_path", i)
                .isEqualTo("a-new.pdf");
        }

        // A newer extraction under a LATER-sorting path takes over: the order is by time first.
        plant(d, "z-newest.pdf", "2026-06-03T09:00:00.000000Z");
        assertThat(pick(d)).isEqualTo("z-newest.pdf");

        // An unknown document is still absent, not an error.
        assertThat(aspects.getAspectByDocId(TENANT, "9.9.9")).isEmpty();
    }
}
