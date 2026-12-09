// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.stream.Collectors;

import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-bocft: {@code doc_id} is the identity of an aspect row, {@code source_path} only its upsert key, and writers
 * choose different source paths for one document (chunk hash, title, a new path after a re-index). The live upsert
 * ({@link AspectRepository#upsertAspect}) now REPLACES the document's other rows in the same collection, in its own
 * transaction. Real Postgres. nexus-8ps97: the import verbs replace a document's row too now (the unique index of
 * aspects-006-2, see {@link AspectDocIdUniqueWritersTest}); the one test here that needs duplicates drops the index first, as an
 * install that predates it holds them. Formerly: no unique index, which waits for the
 * existing duplicates to be cleaned.
 *
 * <p>Fails on the old writer: the second upsert leaves two rows.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class AspectUpsertReplacesSiblingsTest {

    private static final String SVC_ROLE = "svc_aspect_replace_test";
    private static final String SVC_PASS = "svc_aspect_replace_pass";
    private static final String COLL = "knowledge__aspectreplace__bge-base-en-v15-768__v1";
    private static final String OTHER_COLL = "knowledge__aspectreplace2__bge-base-en-v15-768__v1";
    private static final String TENANT = "aspect-replace-1";

    PostgreSQLContainer<?> pg;
    com.zaxxer.hikari.HikariDataSource svcDs;
    CatalogRepository repo;
    AspectRepository aspects;
    MoveTestDb db;
    boolean ownerReady;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
            dev.nexus.service.AspectIdTwinIndexFixture.ensure(su);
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
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    private String doc(String title) throws Exception {
        db.registerCollection(TENANT, COLL);
        db.registerCollection(TENANT, OTHER_COLL);
        if (!ownerReady) {
            Map<String, Object> o = new LinkedHashMap<>();
            o.put("tumbler_prefix", "1.1");
            o.put("name", "notes");
            o.put("owner_type", "curator");
            repo.upsertOwner(TENANT, o);
            ownerReady = true;
        }
        Map<String, Object> f = new LinkedHashMap<>();
        f.put("title", title);
        f.put("content_type", "paper");
        f.put("corpus", "papers");
        f.put("physical_collection", COLL);
        return repo.registerDocument(TENANT, "1.1", f);
    }

    private Map<String, Object> body(String collection, String docId, String sourcePath, String at) {
        Map<String, Object> b = new LinkedHashMap<>();
        b.put("collection", collection);
        b.put("source_path", sourcePath);
        b.put("doc_id", docId);
        b.put("problem_formulation", "problem for " + sourcePath);
        b.put("confidence", 0.9);
        b.put("extracted_at", at);
        b.put("model_version", "v1");
        b.put("extractor_name", "test");
        return b;
    }

    private List<String> paths(String docId, String collection) {
        return aspects.listByCollection(TENANT, collection, 0, 0).stream()
            .filter(r -> docId.equals(r.get("doc_id")))
            .map(r -> (String) r.get("source_path"))
            .sorted()
            .collect(Collectors.toList());
    }

    @Test
    void aLiveUpsertReplacesTheDocumentsOtherRowsInItsCollection() throws Exception {
        String d = doc("replace doc");
        String control = doc("replace control");

        aspects.upsertAspect(TENANT, body(COLL, d, "a".repeat(64), "2026-06-01T10:00:00.000000Z"));
        aspects.upsertAspect(TENANT, body(COLL, control, "control.md", "2026-06-01T10:00:00.000000Z"));
        aspects.upsertAspect(TENANT, body(OTHER_COLL, d, "elsewhere.md", "2026-06-01T10:00:00.000000Z"));
        assertThat(paths(d, COLL)).as("first write").containsExactly("a".repeat(64));

        // The document comes back under a new source_path (a re-index from another path, or a title key).
        long id = aspects.upsertAspect(TENANT, body(COLL, d, "/papers/new-home.pdf", "2026-06-02T10:00:00.000000Z"));
        assertThat(id).isPositive();
        assertThat(paths(d, COLL)).as("the old-path row is replaced").containsExactly("/papers/new-home.pdf");
        assertThat(paths(control, COLL)).as("another document's row is untouched").containsExactly("control.md");
        assertThat(paths(d, OTHER_COLL)).as("the same document's row in ANOTHER collection is untouched")
            .containsExactly("elsewhere.md");

        // A same-path rewrite overwrites in place and removes nothing else.
        aspects.upsertAspect(TENANT, body(COLL, d, "/papers/new-home.pdf", "2026-06-03T10:00:00.000000Z"));
        assertThat(paths(d, COLL)).containsExactly("/papers/new-home.pdf");

        // A write the confidence gate drops replaces nothing.
        var weak = body(COLL, d, "/papers/weak.pdf", "2026-06-04T10:00:00.000000Z");
        weak.put("confidence", 0.1);
        assertThat(aspects.upsertAspect(TENANT, weak)).isEqualTo(-1L);
        assertThat(paths(d, COLL)).as("a refused write removes nothing").containsExactly("/papers/new-home.pdf");
    }

    /**
     * collection_id is nullable (vectors-068) and the rows written before RDR-229 are stamped by a data move that runs after
     * boot, so a sibling can still carry only its label. The replace matches the label when the sibling's id is NULL.
     * The row is made so as the superuser: the NOT VALID check (collection set, collection_id NULL) is dropped first, as it
     * is not yet in force on the install this stands for.
     */
    @Test
    void aSiblingNotYetStampedWithItsCollectionIdIsReplacedToo() throws Exception {
        String d = doc("replace unstamped doc");
        aspects.upsertAspect(TENANT, body(COLL, d, "unstamped-old.md", "2026-06-01T10:00:00.000000Z"));
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            ctx.alterTable(DOCUMENT_ASPECTS).dropConstraintIfExists(DSL.name("document_aspects_collection_id_check")).execute();
            ctx.alterTable(DOCUMENT_ASPECTS).dropConstraintIfExists(DSL.name("document_aspects_collection_id_not_null")).execute();   // vectors-088-3 (RDR-229 P4.1 A1) refuses the NULL id too
            assertThat(ctx.update(DOCUMENT_ASPECTS).set(DOCUMENT_ASPECTS.COLLECTION_ID, (Long) null)
                    .where(DOCUMENT_ASPECTS.DOC_ID.eq(d)).execute())
                .as("the sibling is made a pre-stamp row").isEqualTo(1);
        }
        aspects.upsertAspect(TENANT, body(COLL, d, "stamped-new.md", "2026-06-02T10:00:00.000000Z"));
        assertThat(paths(d, COLL)).as("the unstamped sibling is replaced").containsExactly("stamped-new.md");
    }

    /**
     * A store that holds duplicates from before engine-service-v0.1.205 has no index (aspects-006-2 waits for them to be
     * cleaned), and a live write there still collapses them to the one it wrote. The index is dropped to be that store.
     */
    @Test
    void onAStoreWithoutTheIndex_aLiveWriteCollapsesLegacyDuplicates() throws Exception {
        String d = doc("replace import doc");
        try (Connection su = pg.createConnection("")) {
            var ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.allowLegacyDuplicateAspects(ctx);
            for (String path : List.of("imp-1.md", "imp-2.md")) {   // planted in the table: the import verbs replace a document's row now
                ctx.insertInto(DOCUMENT_ASPECTS, DOCUMENT_ASPECTS.TENANT_ID, DOCUMENT_ASPECTS.COLLECTION, DOCUMENT_ASPECTS.COLLECTION_ID,
                        DOCUMENT_ASPECTS.SOURCE_PATH, DOCUMENT_ASPECTS.EXTRACTED_AT, DOCUMENT_ASPECTS.MODEL_VERSION,
                        DOCUMENT_ASPECTS.EXTRACTOR_NAME, DOCUMENT_ASPECTS.SOURCE_URI, DOCUMENT_ASPECTS.DOC_ID)
                    .values(TENANT, COLL, CollectionIds.require(ctx, TENANT, COLL), path, java.time.OffsetDateTime.now(), "v1", "test",
                        "file:///" + path, d)
                    .execute();
            }
        }
        assertThat(paths(d, COLL)).as("legacy duplicates").containsExactly("imp-1.md", "imp-2.md");

        // Then the first live write for the document collapses them to the one it wrote.
        aspects.upsertAspect(TENANT, body(COLL, d, "live.md", "2026-06-03T10:00:00.000000Z"));
        assertThat(paths(d, COLL)).containsExactly("live.md");
    }
}
