// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;

import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-8ps97: with the unique index {@code idx_doc_aspects_id_doc_id_uq} on {@code document_aspects (tenant_id, collection_id,
 * doc_id)} in force (aspects-006-2 builds it on a database with no duplicate), every aspect writer REPLACES the document's other
 * row in its collection instead of colliding with it. Real Postgres, index present: the first test pins that premise, so
 * no test here can pass because the index was never built.
 *
 * <p>Fails on the old writers: the live upsert inserted first and removed the sibling after (a 23505 the HTTP layer answers 409
 * or 500), and the import verbs planted whatever they were given.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class AspectDocIdUniqueWritersTest {

    private static final String SVC_ROLE = "svc_aspect_unique_test";
    private static final String SVC_PASS = "svc_aspect_unique_pass";
    private static final String COLL = "knowledge__aspectunique__bge-base-en-v15-768__v1";
    private static final String OTHER_COLL = "knowledge__aspectunique2__bge-base-en-v15-768__v1";
    private static final String TENANT = "aspect-unique-1";
    private static final String AT = "2026-06-01T10:00:00.000000Z";

    PostgreSQLContainer<?> pg;
    com.zaxxer.hikari.HikariDataSource svcDs;
    CatalogRepository repo;
    AspectRepository aspects;
    MoveTestDb db;
    boolean ownerReady;
    int seq;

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
        config.setMaximumPoolSize(6);
        config.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(config);
        var scope = new TenantScope(svcDs);
        repo = new CatalogRepository(scope);
        aspects = new AspectRepository(scope);
        db = new MoveTestDb(pg);
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.ensureAspectDocIdIndex(DSL.using(su, SQLDialect.POSTGRES));   // the template's clone has no worker: its stamp move never completes
        }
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
    void thePremise_theUniqueIndexIsBuilt() throws Exception {
        try (Connection su = pg.createConnection("")) {
            assertThat(PgCatalogProbes.indexExists(DSL.using(su, SQLDialect.POSTGRES), "nexus", AspectDocIdIndexCheck.INDEX))
                .as("the fixture built the index: no test here can pass for want of it").isTrue();
        }
    }

    @Test
    void aSecondLiveWriteForTheDocumentReplacesItsRow_itDoesNotCollideWithIt() throws Exception {
        String d = doc("unique live doc");
        aspects.upsertAspect(TENANT, body(COLL, d, "a".repeat(64), AT));
        aspects.upsertAspect(TENANT, body(OTHER_COLL, d, "elsewhere.md", AT));
        assertThat(paths(d, COLL)).containsExactly("a".repeat(64));

        long id = aspects.upsertAspect(TENANT, body(COLL, d, "/papers/new-home.pdf", "2026-06-02T10:00:00.000000Z"));
        assertThat(id).as("written, not refused by the index").isPositive();
        assertThat(paths(d, COLL)).as("one row for the document, the new one").containsExactly("/papers/new-home.pdf");
        assertThat(paths(d, OTHER_COLL)).as("the document's row in another collection stands").containsExactly("elsewhere.md");

        aspects.upsertAspect(TENANT, body(COLL, d, "/papers/third.pdf", "2026-06-03T10:00:00.000000Z"));
        assertThat(paths(d, COLL)).containsExactly("/papers/third.pdf");
        aspects.upsertAspect(TENANT, body(COLL, d, "/papers/third.pdf", "2026-06-04T10:00:00.000000Z"));
        assertThat(paths(d, COLL)).as("a same-path rewrite is in place").containsExactly("/papers/third.pdf");
    }

    /** Two writers of one document, each under its own source_path, at the same moment: both answer, one row is left. */
    @Test
    void concurrentWritersOfOneDocumentBothSucceed_andLeaveOneRow() throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(4);
        try {
            for (int round = 0; round < 12; round++) {
                String d = doc("unique race doc " + round);
                CyclicBarrier go = new CyclicBarrier(4);
                List<Future<Long>> writes = new ArrayList<>();
                for (int w = 0; w < 4; w++) {
                    String path = "race-" + round + "-" + w + ".md";
                    writes.add(pool.submit(() -> {
                        go.await(30, TimeUnit.SECONDS);
                        return aspects.upsertAspect(TENANT, body(COLL, d, path, AT));
                    }));
                }
                for (var f : writes) {
                    assertThat(f.get(60, TimeUnit.SECONDS)).as("every writer is answered, none refused by the index").isPositive();
                }
                assertThat(paths(d, COLL)).as("round %d: one row for the document", round).hasSize(1);
            }
        } finally {
            pool.shutdownNow();
        }
    }

    @Test
    void anImportOfADocumentAlreadyStoredUnderAnotherPathReplacesThatRow() throws Exception {
        String d = doc("unique import doc");
        aspects.importAspect(TENANT, body(COLL, d, "imp-1.md", AT));
        aspects.importAspect(TENANT, body(COLL, d, "imp-2.md", "2026-06-02T10:00:00.000000Z"));
        assertThat(paths(d, COLL)).as("the second import replaces the first, it does not collide").containsExactly("imp-2.md");

        aspects.importAspect(TENANT, body(OTHER_COLL, d, "imp-other.md", AT));
        assertThat(paths(d, OTHER_COLL)).as("another collection's row stands").containsExactly("imp-other.md");
        assertThat(paths(d, COLL)).containsExactly("imp-2.md");
    }

    @Test
    void aBatchImportKeepsTheLastRowOfADocument_andReplacesWhatIsStored() throws Exception {
        String stored = doc("unique batch stored");
        String twice = doc("unique batch twice");
        String once = doc("unique batch once");
        aspects.importAspect(TENANT, body(COLL, stored, "stored-old.md", AT));

        int written = aspects.importAspectsBatch(TENANT, List.of(
            body(COLL, stored, "stored-new.md", "2026-06-02T10:00:00.000000Z"),
            body(COLL, twice, "twice-first.md", AT),
            body(COLL, once, "once.md", AT),
            body(COLL, twice, "twice-last.md", "2026-06-02T10:00:00.000000Z")));

        assertThat(written).as("the count of rows that passed the confidence gate, as before").isEqualTo(4);
        assertThat(paths(stored, COLL)).as("the stored row is replaced by the batch's").containsExactly("stored-new.md");
        assertThat(paths(twice, COLL)).as("within the batch the last row of a document wins").containsExactly("twice-last.md");
        assertThat(paths(once, COLL)).containsExactly("once.md");
    }

    /**
     * collection_id is nullable (vectors-068): a row the stamp move has not reached carries only its label and is outside the
     * index (NULLs are distinct), and a write for its document still replaces it, matching the label.
     */
    @Test
    void aSiblingNotYetStampedWithItsCollectionIdIsStillReplaced() throws Exception {
        String d = doc("unique unstamped doc");
        aspects.upsertAspect(TENANT, body(COLL, d, "unstamped-old.md", AT));
        try (Connection su = pg.createConnection("")) {
            var ctx = DSL.using(su, SQLDialect.POSTGRES);
            ctx.alterTable(DOCUMENT_ASPECTS).dropConstraintIfExists(DSL.name("document_aspects_collection_id_check")).execute();
            assertThat(ctx.update(DOCUMENT_ASPECTS).set(DOCUMENT_ASPECTS.COLLECTION_ID, (Long) null)
                    .where(DOCUMENT_ASPECTS.DOC_ID.eq(d)).execute())
                .as("the sibling is made a pre-stamp row").isEqualTo(1);
        }
        aspects.upsertAspect(TENANT, body(COLL, d, "stamped-new.md", "2026-06-02T10:00:00.000000Z"));
        assertThat(paths(d, COLL)).containsExactly("stamped-new.md");
    }
}
