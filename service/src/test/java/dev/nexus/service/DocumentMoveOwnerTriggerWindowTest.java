// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.CombinedWriteService;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.EmbedderRouter;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, fix round 3: review 0d32958a77 M2): a document move fires the {@code catalog_documents} owner trigger on the
 * store whose {@code vectors-078-4} is not yet recorded. That changeset is CONTINUE-gated on every stamp label being complete, so an engine that has just
 * run this tree's changelog serves for a while, until the stamps finish and the next boot, with the catalog-044 definition:
 * {@code AFTER INSERT OR UPDATE OF physical_collection, deleted_at}. {@code UPDATE OF} fires on the columns the statement NAMES in its SET list, and a
 * column a BEFORE trigger rewrites does not count. {@code completeMove} writes the id only (so it runs after the drop), which named neither, and the owner
 * derivation of the target collection stopped running for moved documents in that window. The window is reachable on every engine that upgrades through
 * this tree, so the statement names {@code deleted_at} (unchanged: its WHERE says it is null) and the trigger fires on both definitions.
 *
 * <p>The store is the product schema with the old definition put back, and a probe trigger of the same event list records each firing, so the test
 * does not depend on what the owner derivation computes for the collection's content type.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class DocumentMoveOwnerTriggerWindowTest {

    private static final String SVC_ROLE = "svc_owner_window_test";
    private static final String SVC_PASS = "svc_owner_window_test_pass";
    private static final String TENANT = "owner-window-tenant";
    private static final String BGE = "bge-base-en-v15-768";
    private static final String MINI = "minilm-l6-v2-384";

    private PostgreSQLContainer<?> pg;
    private HikariDataSource svcDs;
    private TenantScope scope;
    private CatalogRepository catalog;
    private CombinedWriteService srcSvc;
    private CombinedWriteService moveSvc;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        scope = new TenantScope(svcDs);
        catalog = new CatalogRepository(scope);
        srcSvc = new CombinedWriteService(scope, catalog, new EmbedderRouter(new DocumentMoveTest.Fake(BGE, 768), "document"));
        moveSvc = new CombinedWriteService(scope, catalog, new EmbedderRouter(new DocumentMoveTest.Fake(MINI, 384), "document"));
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    private <T> T su(java.util.function.Function<DSLContext, T> f) {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return f.apply(DSL.using(c, SQLDialect.POSTGRES));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    private void installProbe() {
        if (su(ctx -> ctx.fetchOne("select to_regclass('nexus.zz_owner_window_probe')").get(0)) != null) return;   // idempotent: the probe is installed once per store
        try (Connection c = pg.createConnection("")) {
            PgContainerHelper.runSuperuserTestChangelog(c, "db/changelog-test/db.changelog-test-owner-window-probe.xml",
                "databasechangelog_test_owner_window_probe", Map.of());
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    /**
     * The update, update_many and import verbs that move a document name {@code physical_collection_id} alone since step 4 (E review round), so each also names
     * {@code deleted_at} (unchanged) or the owner trigger of this window does not fire for a document they move.
     */
    @Test
    void theUpdateAndImportVerbsThatMoveADocumentFireTheOwnerTriggerOfTheWindowToo() {
        installProbe();
        String owner = "ow2";
        String a = "knowledge__" + owner + "__" + BGE + "__v1";
        String b = "knowledge__" + owner + "b__" + BGE + "__v1";
        for (String c : List.of(a, b)) {
            scope.withTenant(TENANT, ctx -> {
                PgContainerHelper.insertCollection(ctx, TENANT, c);
                return null;
            });
        }
        for (String d : List.of("ow2.u", "ow2.m", "ow2.i", "ow2.b")) {
            catalog.upsertDocument(TENANT, Map.of("tumbler", d, "title", d, "content_type", "knowledge", "corpus", "knowledge", "physical_collection", a, "chunk_count", 0));
        }
        su(ctx -> ctx.truncate(DSL.table(DSL.name("nexus", "zz_owner_window_probe"))).execute());
        catalog.updateDocument(TENANT, "ow2.u", Map.of("physical_collection", b));
        catalog.updateDocumentsMany(TENANT, List.of(Map.of("tumbler", "ow2.m", "physical_collection", b)));
        catalog.importDocument(TENANT, Map.of("tumbler", "ow2.i", "title", "ow2.i", "physical_collection", b));
        catalog.importDocumentsBatch(TENANT, List.of(Map.of("tumbler", "ow2.b", "title", "ow2.b", "physical_collection", b)));
        List<String> fired = su(ctx -> ctx.select(DSL.field(DSL.name("tumbler"), String.class)).from(DSL.table(DSL.name("nexus", "zz_owner_window_probe"))).fetch(0, String.class));
        assertThat(fired).as("each verb's move fired the trigger").contains("ow2.u", "ow2.m", "ow2.i", "ow2.b");
    }

    @Test
    void aDocumentMoveFiresTheOwnerTriggerOfTheStoreWhoseChangeset078_4IsNotYetRecorded() {
        installProbe();
        String owner = "ow1";
        String src = "knowledge__" + owner + "__" + BGE + "__v1";
        String tgt = "knowledge__" + owner + "__" + MINI + "__v1";
        for (String c : List.of(src, tgt)) {
            scope.withTenant(TENANT, ctx -> {
                PgContainerHelper.insertCollection(ctx, TENANT, c);
                return null;
            });
        }
        String docId = "ow.1.doc";
        String text = "owner window chunk";
        String chash = Chash.ofText(text).toHex();
        catalog.upsertDocument(TENANT, Map.of("tumbler", docId, "title", "title-" + docId, "content_type", "knowledge",
            "corpus", "knowledge", "physical_collection", src, "chunk_count", 0));
        List<Map<String, Object>> rows = List.of(Map.of("position", 0, "chash", chash, "chunk_index", 0));
        var written = srcSvc.writeManyCombined(TENANT, src, List.of(Map.of("chash", chash, "text", text, "metadata", Map.of())),
            List.of(Map.of("doc_id", docId, "rows", rows)), null, false, false);
        assertThat((List<?>) written.response().get("failed_doc_ids")).as("the seed write").isEmpty();
        int seeded = su(ctx -> ctx.fetchCount(DSL.table(DSL.name("nexus", "zz_owner_window_probe"))));
        assertThat(seeded).as("non-vacuity: the probe trigger fires on the document's own writes").isGreaterThanOrEqualTo(1);
        su(ctx -> ctx.truncate(DSL.table(DSL.name("nexus", "zz_owner_window_probe"))).execute());

        var response = moveSvc.moveDocsCombined(TENANT, src, tgt, List.of(Map.of("chash", chash, "text", text, "metadata", Map.of())),
            List.of(Map.of("doc_id", docId, "rows", rows)), Map.of(docId, new ArrayList<>(List.of(chash)))).response();

        assertThat((List<?>) response.get("failed_doc_ids")).as("the move: %s", response).isEmpty();
        String physical = su(ctx -> ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(docId)).fetchOne(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION));
        assertThat(physical).as("the document moved, and its name followed by the W-B trigger").isEqualTo(tgt);
        List<String> fired = su(ctx -> ctx.select(DSL.field(DSL.name("tumbler"), String.class)).from(DSL.table(DSL.name("nexus", "zz_owner_window_probe"))).fetch(0, String.class));
        assertThat(fired).as("the move's UPDATE fired the trigger of the catalog-044-2 definition (UPDATE OF physical_collection, deleted_at)").contains(docId);
    }
}
