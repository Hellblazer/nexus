// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.db.TenantConstants;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.*;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-164 P3 — HTTP coverage for {@code POST /v1/catalog/collections/rename}
 * ({@link dev.nexus.service.http.CatalogHandler#handleCollectionRename}). The repo-level
 * coherent re-home is exhaustively covered by {@link CatalogRenameCollectionTest}; this
 * exercises the HTTP glue the repo test cannot: the {@code old_name/new_name} canonical
 * keys, the {@code old/new} compat alias, the 400 missing-key guard, the 405 method guard,
 * and the {@code {"renamed": {...}}} response shape.
 *
 * <p>Also covers its PAIRED verb {@code POST /collections/supersede} — the two are one
 * operation from the CLI's point of view ({@code nx catalog rename-collection} calls
 * rename and then supersede), the guards live in the same handler, and they share this
 * fixture exactly. See {@link dev.nexus.service.http.CatalogHandler
 * #handleCollectionSupersede}: nexus-g8z8n's four guards and nexus-cecqy's
 * tombstone/idempotence contract.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CatalogHandlerRenameTest {

    private static final String TOKEN = "catalog-rename-handler-token-def456";
    private static final String SVC_ROLE = "svc_cat_ren_handler";
    private static final String SVC_PASS = "svc_cat_ren_handler_pass";
    private static final String TENANT = TenantConstants.DEFAULT_TENANT;
    private static final TypeReference<Map<String, Object>> MAP_T = new TypeReference<>() {};

    PostgreSQLContainer<?> pg;
    NexusService service;
    HttpClient http;
    com.zaxxer.hikari.HikariDataSource svcDs;
    ObjectMapper mapper;

    @BeforeAll
    void startAll() throws Exception {
        mapper = new ObjectMapper();
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
            // RDR-229 P4.0 stage B: a rename is the one-row rename, past the gate 3 latch, or it is refused. This class is about what the route does
            // after a rename, so its store is latched and its service reads the latch (the refusal before it is pinned below).
            su.setAutoCommit(true);
            LatchedRename.latchForService(DSL.using(su, SQLDialect.POSTGRES));
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
            PgContainerHelper.seedServiceToken(
                DSL.using(su, SQLDialect.POSTGRES), TOKEN, TENANT, "test-bound");
        }
        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(cfg);
        service = LatchedRename.latchedService(TOKEN, svcDs);
        service.start();
        http = HttpClient.newHttpClient();

        // RDR-204 Phase 1 (bead nexus-ft04v.3): AuthFilter runs the per-tenant,
        // once-per-process ghost sweep on whichever request is TENANT's first
        // against this service instance, and DELETES any collection it finds
        // registered-but-chunkless at that moment. The warmup MUST run before
        // the two rows below are registered at all (measured, nexus-ft04v
        // Phase 1: registering first and warming up second let the warmup
        // ITSELF trigger the sweep and delete the rows it had just
        // registered, out from under this suite's own rename assertions).
        // Burn the sweep here first, THEN register.
        var warmup = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + service.getPort() + "/v1/catalog/collections/list"))
            .header("Authorization", "Bearer " + TOKEN)
            .GET().build();
        http.send(warmup, HttpResponse.BodyHandlers.ofString());

        // Seed two registry rows to rename (one per route-shape test). RDR-204
        // nexus-ft04v.4/.5: routed through PgContainerHelper.insertCollection.
        try (Connection su = pg.createConnection("")) {
            LatchedRename.seed(DSL.using(su, SQLDialect.POSTGRES), TENANT, "hren__old");
            LatchedRename.seed(DSL.using(su, SQLDialect.POSTGRES), TENANT, "hren__old-alias");
        }
    }

    @AfterAll
    void stopAll() throws Exception {
        if (service != null) service.stop();
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    @Test
    void post_canonicalKeys_returns200WithRenamedCounts() throws Exception {
        long idBefore = idOf("hren__old");
        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__old\",\"new_name\":\"hren__new\"}");
        assertThat(resp.statusCode()).isEqualTo(200);
        var body = mapper.readValue(resp.body(), MAP_T);
        assertThat(body).containsKey("renamed");
        @SuppressWarnings("unchecked")
        Map<String, Object> renamed = (Map<String, Object>) body.get("renamed");
        // RDR-229 P4.0 stage B: the one-row rename updates the registry row's label and writes no new row and no tombstone
        assertThat(((Number) renamed.get("catalog_collections_renamed")).intValue())
            .as("the registry row's label updated via HTTP").isEqualTo(1);
        assertThat(renamed).as("the name path's counts are gone").doesNotContainKeys("catalog_collections_inserted", "catalog_collections_superseded");
        assertThat(((Number) body.get("collection_id")).longValue()).as("the answer names the row's own id").isEqualTo(idBefore);
        assertThat(body.get("ids_stable")).isEqualTo(true);
        assertThat(idOf("hren__new")).as("the new label holds the same collection_id").isEqualTo(idBefore);
        assertThat(collectionRow("hren__old")).as("the old label is gone, not left as a tombstone").isNull();
    }

    @Test
    void post_oldNewAlias_returns200() throws Exception {
        // The handler accepts old/new as a compat alias for old_name/new_name.
        var resp = post("/v1/catalog/collections/rename",
            "{\"old\":\"hren__old-alias\",\"new\":\"hren__new-alias\"}");
        assertThat(resp.statusCode()).isEqualTo(200);
        var body = mapper.readValue(resp.body(), MAP_T);
        @SuppressWarnings("unchecked")
        Map<String, Object> renamed = (Map<String, Object>) body.get("renamed");
        assertThat(((Number) renamed.get("catalog_collections_renamed")).intValue())
            .as("alias old/new resolved").isEqualTo(1);
    }

    @Test
    void post_missingKeys_returns400() throws Exception {
        var resp = post("/v1/catalog/collections/rename", "{}");
        assertThat(resp.statusCode()).isEqualTo(400);
    }

    @Test
    void post_missingNewName_returns400() throws Exception {
        var resp = post("/v1/catalog/collections/rename", "{\"old_name\":\"hren__whatever\"}");
        assertThat(resp.statusCode()).isEqualTo(400);
    }

    @Test
    void post_renameMissingCollection_returns404() throws Exception {
        // nexus-hz785: renaming an unregistered collection must fail loud with 404, not
        // silently return 200 with all-zero counts.
        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__never-registered-xyz\",\"new_name\":\"hren__missing-target\"}");
        assertThat(resp.statusCode()).isEqualTo(404);
        assertThat(resp.body()).contains("collection not found");
    }

    @Test
    void post_renameOntoExistingCollection_returns409() throws Exception {
        // nexus-gaou3: a rename onto an already-registered collection is a collision — 409.
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            LatchedRename.seed(DSL.using(su, SQLDialect.POSTGRES), TENANT, "hren__c409-src");
            LatchedRename.seed(DSL.using(su, SQLDialect.POSTGRES), TENANT, "hren__c409-tgt");
        }
        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__c409-src\",\"new_name\":\"hren__c409-tgt\"}");
        assertThat(resp.statusCode()).isEqualTo(409);
        assertThat(resp.body()).contains("target collection already exists");
    }

    @Test
    void post_aBodyStillCarryingCrossModel_ontoALiveTarget_is409AndMovesNothing() throws Exception {
        // nexus-avjrb: the RDR-162 cross_model COPY repoint is gone. A body that still carries the
        // flag is a plain rename onto a live target: the same 409, and the document stays put.
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            LatchedRename.seed(DSL.using(su, SQLDialect.POSTGRES), TENANT, "hren__xm-src");
            LatchedRename.seed(DSL.using(su, SQLDialect.POSTGRES), TENANT, "hren__xm-tgt");
            DSL.using(su, SQLDialect.POSTGRES).insertInto(CATALOG_DOCUMENTS)
                .set(CATALOG_DOCUMENTS.TENANT_ID, TENANT)
                .set(CATALOG_DOCUMENTS.TUMBLER, "xm-doc-1")
                .set(CATALOG_DOCUMENTS.TITLE, "XM")
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION, "hren__xm-src")
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID,
                    dev.nexus.service.db.CollectionIds.require(DSL.using(su, SQLDialect.POSTGRES), TENANT, "hren__xm-src"))
                .onConflictDoNothing()
                .execute();
        }
        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__xm-src\",\"new_name\":\"hren__xm-tgt\",\"cross_model\":true}");
        assertThat(resp.statusCode()).isEqualTo(409);
        assertThat(resp.body()).contains("target collection already exists");
        try (Connection su = pg.createConnection("")) {
            assertThat(DSL.using(su, SQLDialect.POSTGRES).select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION)
                .from(CATALOG_DOCUMENTS).where(CATALOG_DOCUMENTS.TUMBLER.eq("xm-doc-1"))
                .fetchOne(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION))
                .as("the document was not repointed").isEqualTo("hren__xm-src");
        }
    }

    // ── POST /collections/supersede — the guards (nexus-g8z8n, nexus-cecqy) ─────
    // The route had NONE of these: every refusal below replied 200 {"updated":0},
    // and HttpCatalogClient discarded the count, so all four were silent.

    private void seedCollections(String... names) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            for (String n : names) {
                LatchedRename.seed(DSL.using(su, SQLDialect.POSTGRES), TENANT, n);
            }
        }
    }

    /** Seed a document row INTO a collection, so the collection is not empty.
     *  nexus-v6za0 round 2: seedCollections creates a registry row ONLY. Every rename pin
     *  written before this helper existed therefore exercised an EMPTY target, which is
     *  precisely the case the merge hazard does not apply to — so they could not have
     *  caught it, and the original P0 pin passed on its identity check alone. */
    private void seedDocumentIn(String collection, String tumbler) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSL.using(su, SQLDialect.POSTGRES).insertInto(CATALOG_DOCUMENTS)
                .set(CATALOG_DOCUMENTS.TENANT_ID, TENANT)
                .set(CATALOG_DOCUMENTS.TUMBLER, tumbler)
                .set(CATALOG_DOCUMENTS.TITLE, "seeded")
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION, collection)
                .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID,
                    dev.nexus.service.db.CollectionIds.require(DSL.using(su, SQLDialect.POSTGRES), TENANT, collection))
                .onConflictDoNothing()
                .execute();
        }
    }

    private Map<String, Object> collectionRow(String name) throws Exception {
        var resp = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + service.getPort()
                + "/v1/catalog/collections/get?name=" + name))
            .header("Authorization", "Bearer " + TOKEN)
            .header("X-Nexus-Tenant", TENANT)
            .GET().build();
        var r = http.send(resp, HttpResponse.BodyHandlers.ofString());
        return r.statusCode() == 200 ? mapper.readValue(r.body(), MAP_T) : null;
    }

    @Test
    void post_supersede_stampsSupersededAtWithoutCallerSuppliedValue() throws Exception {
        // nexus-g8z8n guard 4: superseded_at was bound ONLY from the request body and no
        // caller ever sent one, so every supersession landed undatable.
        seedCollections("hsup__t-old", "hsup__t-new");
        assertThat(collectionRow("hsup__t-old").get("superseded_at"))
            .as("guard: starts un-stamped").isIn(null, "");

        var resp = post("/v1/catalog/collections/supersede",
            "{\"name\":\"hsup__t-old\",\"superseded_by\":\"hsup__t-new\"}");
        assertThat(resp.statusCode()).isEqualTo(200);

        var row = collectionRow("hsup__t-old");
        assertThat(row.get("superseded_by")).isEqualTo("hsup__t-new");
        assertThat((String) row.get("superseded_at"))
            .as("the supersession must be datable without the caller supplying an instant")
            .isNotBlank();
    }

    @Test
    void post_supersede_toItself_returns400() throws Exception {
        // A self-referential supersession retires a live collection with nothing to
        // redirect to: collectionForTuple skips any row with superseded_by set, so the
        // name becomes permanently unresolvable while still existing.
        seedCollections("hsup__g0-self");
        var resp = post("/v1/catalog/collections/supersede",
            "{\"name\":\"hsup__g0-self\",\"superseded_by\":\"hsup__g0-self\"}");
        assertThat(resp.statusCode()).isEqualTo(400);
        assertThat(resp.body()).contains("cannot supersede itself");
        assertThat((String) collectionRow("hsup__g0-self").get("superseded_by"))
            .as("a refused self-supersede must write nothing").isEmpty();
    }

    @Test
    void post_supersede_unknownOldName_returns404() throws Exception {
        // nexus-g8z8n guard 1: a typo on an explicit action must fail loud.
        seedCollections("hsup__g1-new");
        var resp = post("/v1/catalog/collections/supersede",
            "{\"name\":\"hsup__never-registered\",\"superseded_by\":\"hsup__g1-new\"}");
        assertThat(resp.statusCode()).isEqualTo(404);
        assertThat(resp.body()).contains("collection not found");
    }

    @Test
    void post_supersede_unregisteredNewName_returns404AndWritesNothing() throws Exception {
        // nexus-g8z8n guard 3: an unvalidated superseded_by leaves a pointer that
        // resolves to nothing and no join can follow.
        seedCollections("hsup__g3-old");
        var resp = post("/v1/catalog/collections/supersede",
            "{\"name\":\"hsup__g3-old\",\"superseded_by\":\"hsup__g3-nosuch\"}");
        assertThat(resp.statusCode()).isEqualTo(404);
        assertThat(resp.body()).contains("unregistered collection");
        assertThat((String) collectionRow("hsup__g3-old").get("superseded_by"))
            .as("a refused supersede must write nothing").isEmpty();
    }

    @Test
    void post_supersede_targetIsTheOldLabelOfARename_returns404AndWritesNothing() throws Exception {
        // nexus-laa8j, shape (a), in the one-row regime (RDR-229 P4.0 stage B). A rename used to leave the old label as an EMPTY tombstone, and a
        // supersede onto it had to 409 naming the tombstone's own superseded_by (guard 3). The one-row rename leaves no tombstone: the old label
        // names no row, so a supersede onto it is the unregistered-target refusal. The shape (b) tombstone, which supersede itself writes, is
        // still refused below.
        seedCollections("hsup__g3r-old", "hsup__g3r-tgt-src");
        long id = idOf("hsup__g3r-tgt-src");
        assertThat(post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hsup__g3r-tgt-src\",\"new_name\":\"hsup__g3r-tgt\"}")
            .statusCode()).isEqualTo(200);
        // NON-VACUITY: the rename happened and left no row at the old label
        assertThat(idOf("hsup__g3r-tgt")).isEqualTo(id);
        assertThat(collectionRow("hsup__g3r-tgt-src")).as("no tombstone at the old label").isNull();

        var resp = post("/v1/catalog/collections/supersede",
            "{\"name\":\"hsup__g3r-old\",\"superseded_by\":\"hsup__g3r-tgt-src\"}");
        assertThat(resp.statusCode()).isEqualTo(404);
        assertThat(resp.body()).contains("unregistered collection");
        assertThat((String) collectionRow("hsup__g3r-old").get("superseded_by"))
            .as("a refused supersede must write nothing").isEmpty();
    }

    @Test
    void post_supersede_targetIsASupersedeTombstone_returns409NamingItsSupersededBy() throws Exception {
        // nexus-laa8j, shape (b): a SUPERSEDE tombstone — FULLY POPULATED, since
        // supersedeCollection is a pure UPDATE that never touches chunks. superseded_by
        // cannot distinguish this from shape (a) above (nexus-v6za0's lesson), and guard 3
        // does not need to: both shapes refuse identically here.
        seedCollections("hsup__g3s-old", "hsup__g3s-tgt", "hsup__g3s-successor");
        assertThat(post("/v1/catalog/collections/supersede",
            "{\"name\":\"hsup__g3s-tgt\",\"superseded_by\":\"hsup__g3s-successor\"}")
            .statusCode()).isEqualTo(200);
        // NON-VACUITY: the target really is superseded.
        assertThat(collectionRow("hsup__g3s-tgt").get("superseded_by")).isEqualTo("hsup__g3s-successor");

        var resp = post("/v1/catalog/collections/supersede",
            "{\"name\":\"hsup__g3s-old\",\"superseded_by\":\"hsup__g3s-tgt\"}");
        assertThat(resp.statusCode()).isEqualTo(409);
        assertThat(resp.body()).contains("is itself superseded by").contains("hsup__g3s-successor");
        assertThat((String) collectionRow("hsup__g3s-old").get("superseded_by"))
            .as("a refused supersede must write nothing").isEmpty();
    }

    @Test
    void post_supersede_concurrentHardDelete_returns404NotAFalseConflict() throws Exception {
        // nexus-0svvu (b): the zero-rows branch used to assert a cause it never
        // observed — "superseded to a different target concurrently" — but a concurrent
        // HARD DELETE (POST /collections/delete) also yields zero rows from the same
        // UPDATE, and the correct answer there is 404 (the row is gone), not a 409
        // naming a supersession that never happened.
        //
        // Force the race deterministically instead of hoping two HTTP calls interleave:
        // hold the target row's lock in a manually-managed transaction (FOR UPDATE) BEFORE
        // starting the supersede request. The request's own guards are plain SELECTs and
        // are not blocked by the lock (MVCC readers do not wait on writers), so they see
        // the row live and proceed to the UPDATE, which DOES need the lock and blocks.
        // Deleting-and-committing on the lock-holding connection then lets Postgres
        // re-evaluate the blocked UPDATE's WHERE against the now-gone row: it matches
        // zero rows, exactly the concurrent-delete shape this test exists to pin.
        seedCollections("hsup__del409-old", "hsup__del409-new");

        var pool = java.util.concurrent.Executors.newFixedThreadPool(1);
        try (Connection lockConn = pg.createConnection("")) {
            lockConn.setAutoCommit(false);
            DSL.using(lockConn, SQLDialect.POSTGRES)
                .selectOne().from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.NAME.eq("hsup__del409-old"))
                .forUpdate()
                .fetch();
            var supersedeFuture = pool.submit(() ->
                post("/v1/catalog/collections/supersede",
                    "{\"name\":\"hsup__del409-old\",\"superseded_by\":\"hsup__del409-new\"}"));
            // Let the request's guard reads (unblocked SELECTs) complete before its
            // UPDATE reaches the same row and blocks on the lock this connection holds.
            Thread.sleep(300);
            DSL.using(lockConn, SQLDialect.POSTGRES)
                .deleteFrom(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.NAME.eq("hsup__del409-old"))
                .execute();
            lockConn.commit();

            var resp = supersedeFuture.get(10, java.util.concurrent.TimeUnit.SECONDS);
            assertThat(resp.statusCode())
                .as("a concurrent hard delete must read as 404 (row gone), not a 409 "
                    + "naming a supersession that never happened")
                .isEqualTo(404);
            assertThat(resp.body()).contains("collection not found");
        } finally {
            pool.shutdownNow();
        }
    }

    /**
     * RDR-229 R7 (nexus-p2m1x.25): the zero-rows branch of a supersede names what the source was retired to by asking
     * {@code CollectionSuccessor}, found by id, not by printing the row's {@code superseded_by} text. The race is forced as in
     * {@link #post_supersede_concurrentHardDelete_returns404NotAFalseConflict}: a lock on the source row, then the retirement committed
     * while the request's UPDATE waits. {@code retireTo} is the label the rival retirement writes, {@code successorId} the id it
     * names (a null id is the row's own id: a successor that was deleted).
     */
    private String supersedeLosingARaceToARetirement(String old, String target, String retireTo, String successorLabel) throws Exception {
        var pool = java.util.concurrent.Executors.newFixedThreadPool(1);
        try (Connection lockConn = pg.createConnection("")) {
            lockConn.setAutoCommit(false);
            var jooq = DSL.using(lockConn, SQLDialect.POSTGRES);
            jooq.selectOne().from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.NAME.eq(old)).forUpdate().fetch();
            var future = pool.submit(() -> post("/v1/catalog/collections/supersede",
                "{\"name\":\"" + old + "\",\"superseded_by\":\"" + target + "\"}"));
            Thread.sleep(300);   // the request's guard reads complete; its UPDATE now waits on the lock above
            jooq.update(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.SUPERSEDED_BY, retireTo)
                .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successorLabel == null
                    ? CATALOG_COLLECTIONS.COLLECTION_ID
                    : dev.nexus.service.db.CollectionIds.idOf(TENANT, successorLabel))
                .where(CATALOG_COLLECTIONS.NAME.eq(old)).execute();
            lockConn.commit();
            var resp = future.get(10, java.util.concurrent.TimeUnit.SECONDS);
            assertThat(resp.statusCode()).as(resp.body()).isEqualTo(409);
            return mapper.readValue(resp.body(), MAP_T).get("error").toString();
        } finally {
            pool.shutdownNow();
        }
    }

    @Test
    void post_supersede_losingARaceToARetirementWithALiveSuccessor_409NamesThatSuccessor() throws Exception {
        seedCollections("hsup__r7race-old", "hsup__r7race-new", "hsup__r7race-rival");
        String error = supersedeLosingARaceToARetirement("hsup__r7race-old", "hsup__r7race-new",
            "hsup__r7race-rival", "hsup__r7race-rival");
        assertThat(error).isEqualTo("collection hsup__r7race-old was superseded to hsup__r7race-rival concurrently; "
            + "refusing to chain a second supersede to hsup__r7race-new");
    }

    @Test
    void post_supersede_losingARaceToARetirementWithNoLiveSuccessor_409SaysItHasNoneAndPrintsNoDeadLabel() throws Exception {
        seedCollections("hsup__r7none-old", "hsup__r7none-new");
        String dead = "hsup__r7none-deleted";
        String error = supersedeLosingARaceToARetirement("hsup__r7none-old", "hsup__r7none-new", dead, null);
        assertThat(error).isEqualTo("collection hsup__r7none-old was retired and names no live successor concurrently; "
            + "refusing to chain a second supersede to hsup__r7none-new");
        assertThat(error).doesNotContain(dead);
    }

    @Test
    void post_supersede_alreadySupersededToDifferentTarget_returns409() throws Exception {
        // nexus-g8z8n guard 2: a second supersession rewrote the chain unaudited.
        seedCollections("hsup__g2-old", "hsup__g2-new1", "hsup__g2-new2");
        assertThat(post("/v1/catalog/collections/supersede",
            "{\"name\":\"hsup__g2-old\",\"superseded_by\":\"hsup__g2-new1\"}").statusCode()).isEqualTo(200);

        var resp = post("/v1/catalog/collections/supersede",
            "{\"name\":\"hsup__g2-old\",\"superseded_by\":\"hsup__g2-new2\"}");
        assertThat(resp.statusCode()).isEqualTo(409);
        assertThat(resp.body()).contains("already superseded by");
        assertThat(collectionRow("hsup__g2-old").get("superseded_by"))
            .as("the ORIGINAL pointer survives a refused re-supersede").isEqualTo("hsup__g2-new1");
    }

    @Test
    void post_supersede_sameTargetIsIdempotentAndDoesNotRestamp() throws Exception {
        // nexus-cecqy: the carve-out guard 2 must leave open. The canonical rename now
        // tombstones X -> Y itself and its caller then issues supersede(X, Y); that has
        // to succeed. Idempotent means the recorded instant holds still, too — otherwise
        // every retry relabels when the supersession happened.
        seedCollections("hsup__idem-old", "hsup__idem-new");
        var first = post("/v1/catalog/collections/supersede",
            "{\"name\":\"hsup__idem-old\",\"superseded_by\":\"hsup__idem-new\"}");
        assertThat(first.statusCode()).isEqualTo(200);
        String stamp = (String) collectionRow("hsup__idem-old").get("superseded_at");
        assertThat(stamp).as("guard: the first supersede stamped an instant").isNotBlank();

        var again = post("/v1/catalog/collections/supersede",
            "{\"name\":\"hsup__idem-old\",\"superseded_by\":\"hsup__idem-new\"}");
        assertThat(again.statusCode()).isEqualTo(200);
        assertThat(mapper.readValue(again.body(), MAP_T).get("updated"))
            .as("a re-assertion still reports a marked row — the CLI gates its "
                + "CollectionSuperseded message on this count")
            .isEqualTo(1);
        assertThat((String) collectionRow("hsup__idem-old").get("superseded_at"))
            .as("a repeat must not move the recorded supersession instant").isEqualTo(stamp);
    }

    @Test
    void post_supersede_afterRename_findsNoTombstoneToMark_andRetiresNothing() throws Exception {
        // nexus-cecqy end to end over HTTP, in the one-row regime (RDR-229 P4.0 stage B). The rename used to retire X as a tombstone that the
        // paired supersede call re-asserted. The one-row rename leaves no tombstone, so the paired call finds no row at the old label: 404, and the
        // renamed collection is not retired by it.
        seedCollections("hsup__ren-old");
        long id = idOf("hsup__ren-old");
        assertThat(post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hsup__ren-old\",\"new_name\":\"hsup__ren-new\"}").statusCode()).isEqualTo(200);

        assertThat(collectionRow("hsup__ren-old")).as("the rename leaves no tombstone at the old label").isNull();
        assertThat(idOf("hsup__ren-new")).as("the renamed row keeps its id").isEqualTo(id);

        var resp = post("/v1/catalog/collections/supersede",
            "{\"name\":\"hsup__ren-old\",\"superseded_by\":\"hsup__ren-new\"}");
        assertThat(resp.statusCode()).as("the paired supersede finds no row at the old label").isEqualTo(404);
        assertThat(resp.body()).contains("collection not found");
        assertThat((String) collectionRow("hsup__ren-new").get("superseded_by")).as("the renamed collection stays live").isEmpty();
    }

    @Test
    void post_renameBackOntoTheLabelItWasRenamedFrom_takesItBack() throws Exception {
        // nexus-cecqy REGRESSION, in the one-row regime (RDR-229 P4.0 stage B). Undoing a rename is the operation the tombstone change was built
        // around. There is no tombstone to revive now: the old label is reserved until P4.1 for the collection that was renamed away from it, and
        // that collection takes it back (a different collection may not: Rdr229P37LabelReservedTest). The row keeps its id the whole way.
        seedCollections("hren__rt-a");
        long id = idOf("hren__rt-a");
        assertThat(post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__rt-a\",\"new_name\":\"hren__rt-b\"}").statusCode()).isEqualTo(200);
        // NON-VACUITY: the forward rename moved the label and left nothing at the old one
        assertThat(collectionRow("hren__rt-a")).isNull();
        assertThat(idOf("hren__rt-b")).isEqualTo(id);

        var back = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__rt-b\",\"new_name\":\"hren__rt-a\"}");
        assertThat(back.statusCode())
            .as("renaming back onto the label the collection was renamed from is allowed: an operator undoing a rename has no other verb")
            .isEqualTo(200);

        var restored = collectionRow("hren__rt-a");
        assertThat(restored.get("superseded_by")).as("live again").isEqualTo("");
        assertThat(idOf("hren__rt-a")).as("the same collection, the same id").isEqualTo(id);
        assertThat(collectionRow("hren__rt-b")).as("the label it was renamed to is free again").isNull();
    }

    @Test
    void post_renameOntoALIVEcollection_still409s() throws Exception {
        // The other half: making the guard tombstone-aware must NOT weaken the nexus-gaou3
        // collision check it was added for. A LIVE target is still a collision.
        seedCollections("hren__live-src", "hren__live-tgt");
        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__live-src\",\"new_name\":\"hren__live-tgt\"}");
        assertThat(resp.statusCode()).isEqualTo(409);
        assertThat(resp.body()).contains("target collection already exists");
    }

    @Test
    void post_renameOntoASupersedeMarkedCollection_409sAndPreservesTheChain() throws Exception {
        // nexus-v6za0 — THE REGRESSION 1232585d introduced. A tombstone has two provenances
        // and the widened guard reasoned about only one:
        //   (a) renameCollectionTxn step 3 leaves an EMPTY tombstone (children re-homed first);
        //   (b) POST /collections/supersede leaves a FULLY POPULATED one — supersedeCollection
        //       is a pure UPDATE that never touches chunks.
        // liveCollectionExists() is false for BOTH, so before this fix a rename onto (b) passed
        // the collision guard, took the canonical FULL-REHOME branch, overwrote the target's
        // metadata with the source's, ERASED its superseded_by, and re-homed the source's
        // chunks on top of the target's rows: two collections merged across two vector spaces.
        seedCollections("hren__v6-src", "hren__v6-tgt", "hren__v6-successor");
        // The hazard is a tombstone that STILL HOLDS DATA. Seed it, or this pin proves
        // nothing about merging (nexus-v6za0 round 2).
        seedDocumentIn("hren__v6-tgt", "9.601");

        // Mark the target superseded — the RDR-101 P6 / cross-model migration marking. Its
        // data is untouched by design.
        assertThat(post("/v1/catalog/collections/supersede",
            "{\"name\":\"hren__v6-tgt\",\"superseded_by\":\"hren__v6-successor\"}")
            .statusCode()).isEqualTo(200);
        assertThat(collectionRow("hren__v6-tgt").get("superseded_by")).isEqualTo("hren__v6-successor");

        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__v6-src\",\"new_name\":\"hren__v6-tgt\"}");
        assertThat(resp.statusCode()).isEqualTo(409);
        assertThat(resp.body()).contains("merge");

        // The supersession chain must survive the refusal — erasing it was the unaudited
        // chain rewrite handleCollectionSupersede guard 2 exists to refuse.
        assertThat(collectionRow("hren__v6-tgt").get("superseded_by")).isEqualTo("hren__v6-successor");
        // ...and the source must be untouched: no half-done rename.
        assertThat(collectionRow("hren__v6-src").get("superseded_by")).isEqualTo("");
    }

    @Test
    void post_renameThereAndBack_leavesTheCollectionsDocumentsOnItsId() throws Exception {
        // The counterpart to the pin above, for the rows the collection holds: the one-row rename re-homes nothing, so a document filed in the
        // collection keeps the collection's id through the round trip (the name path moved it to a new row and back).
        seedCollections("hren__v6-rt");
        seedDocumentIn("hren__v6-rt", "9.603");
        long id = idOf("hren__v6-rt");
        assertThat(post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__v6-rt\",\"new_name\":\"hren__v6-rt2\"}")
            .statusCode()).isEqualTo(200);
        assertThat(documentCollectionId("9.603")).as("the document stays on the collection's id").isEqualTo(id);

        assertThat(post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__v6-rt2\",\"new_name\":\"hren__v6-rt\"}")
            .statusCode()).isEqualTo(200);
        assertThat(collectionRow("hren__v6-rt").get("superseded_by")).isEqualTo("");
        assertThat(idOf("hren__v6-rt")).isEqualTo(id);
        assertThat(documentCollectionId("9.603")).isEqualTo(id);
    }

    @Test
    void post_renameToItself_400s() throws Exception {
        // nexus-mxzxs. handleCollectionSupersede's guard 0 comment claims this sibling refuses
        // old==new "for the same reason" — true only INCIDENTALLY (collectionExists(newName)
        // was true when newName==oldName), and 1232585d's widening removed that cover for
        // tombstones. X->X onto a tombstoned X would revive it in step 1, no-op in step 2, and
        // have step 3 stamp superseded_by = X ON X: the self-superseded row guard 0 calls fatal.
        seedCollections("hren__self");
        assertThat(post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__self\",\"new_name\":\"hren__self\"}")
            .statusCode()).isEqualTo(400);

        // The renamed-away variant, the one the widened guard actually let through while a rename left a tombstone: the guard comes before any
        // lookup, so the old label of a one-row rename (no row there now) is refused the same way and nothing is written.
        assertThat(post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__self\",\"new_name\":\"hren__self2\"}")
            .statusCode()).isEqualTo(200);
        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__self\",\"new_name\":\"hren__self\"}");
        assertThat(resp.statusCode()).isEqualTo(400);
        assertThat(collectionRow("hren__self")).as("no row came back under the old label").isNull();
        assertThat(collectionRow("hren__self2").get("superseded_by")).as("the renamed collection is untouched").isEqualTo("");
    }

    @Test
    void post_renameFromARetiredSource_409s() throws Exception {
        // nexus-c29vr. Step 1's INSERT used to copy superseded_by/at from the source row, so
        // renaming a RETIRED X onto a free name produced a BORN-DEAD target: permanently
        // filtered out of collectionForTuple, with all of X's data re-homed onto it. The
        // select-list now clears those columns explicitly AND the source must be live.
        seedCollections("hren__c29-src", "hren__c29-successor");
        assertThat(post("/v1/catalog/collections/supersede",
            "{\"name\":\"hren__c29-src\",\"superseded_by\":\"hren__c29-successor\"}")
            .statusCode()).isEqualTo(200);

        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__c29-src\",\"new_name\":\"hren__c29-fresh\"}");
        assertThat(resp.statusCode()).isEqualTo(409);
        assertThat(resp.body()).contains("retired");
        // The would-be born-dead row must not exist at all.
        assertThat(collectionRow("hren__c29-fresh")).isNull();
    }

    @Test
    void post_supersedeThenRenameSuccessorOntoIt_409sInsteadOfMerging() throws Exception {
        // nexus-v6za0, SECOND ROUND. The 351874c5 identity gate discriminated
        // DIRECTION, not PROVENANCE, and this is the arrangement that proved it:
        // both reviewers found it independently and a probe confirmed 200-not-409.
        // supersede(old -> its OWN successor) is the DOMINANT real shape (it is what
        // `nx catalog doctor --collections-drift` steers operators into, nexus-e1k14);
        // the original pin picked a THIRD-PARTY successor, the one arrangement where
        // identity and provenance happen to agree.
        // supersede(X -> Y) leaves X POPULATED with superseded_by = Y.
        // Then rename Y -> X gives oldName == tgtSuperseded == Y, so the identity
        // gate matches and permits the revive -> canonical FULL-REHOME -> merge.
        seedCollections("hren__prov-x", "hren__prov-y");
        seedDocumentIn("hren__prov-x", "9.602");
        assertThat(post("/v1/catalog/collections/supersede",
            "{\"name\":\"hren__prov-x\",\"superseded_by\":\"hren__prov-y\"}")
            .statusCode()).isEqualTo(200);
        assertThat(collectionRow("hren__prov-x").get("superseded_by")).isEqualTo("hren__prov-y");

        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__prov-y\",\"new_name\":\"hren__prov-x\"}");
        assertThat(resp.statusCode())
            .as("a POPULATED supersede tombstone must not be revived just because it points at the source")
            .isEqualTo(409);
        // NAME THE CONDITION. identityOk is TRUE here (superseded_by == oldName), so the only
        // thing that can refuse is emptiness — assert the emptiness branch's text, or this pin
        // would keep passing if the refusal ever came from somewhere else. Same lesson the
        // Python half of this change records: a red test tells you SOMETHING caught it.
        //
        // nexus-34wrg option (c): the message now NAMES which table blocked (here,
        // catalog_documents via seedDocumentIn) instead of the bare "still holds data" —
        // an operator can tell real data from an audit breadcrumb without guessing.
        assertThat(resp.body()).contains("still holds real data in 'catalog_documents'");
        // ...and the target's data must be untouched by the refusal.
        assertThat(collectionRow("hren__prov-x").get("superseded_by")).isEqualTo("hren__prov-y");
    }

    @Test
    void post_renameOntoAnEMPTYTombstoneSupersededToAThirdParty_409sOnIdentity() throws Exception {
        // The one arrangement where IDENTITY is the SOLE refusing condition. Without this,
        // deleting identityOk from the handler leaves every test green (found in review):
        // the merge pins all have emptiness false too, and the revive pin has identity true.
        // Here the tombstone is EMPTY but points at a THIRD party, so reviving it would erase
        // that supersession unaudited — the chain rewrite handleCollectionSupersede guard 2 refuses.
        // RDR-229 P4.0 stage B: a rename no longer leaves the empty tombstone, so the supersede verb writes it
        // (an empty collection retired in favour of id-y).
        seedCollections("hren__id-x", "hren__id-y", "hren__id-z");
        assertThat(post("/v1/catalog/collections/supersede",
            "{\"name\":\"hren__id-x\",\"superseded_by\":\"hren__id-y\"}")
            .statusCode()).isEqualTo(200);
        // NON-VACUITY: the tombstone must be empty, or this pins emptiness rather than identity.
        assertThat(collectionRow("hren__id-x").get("superseded_by")).isEqualTo("hren__id-y");

        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__id-z\",\"new_name\":\"hren__id-x\"}");
        assertThat(resp.statusCode()).isEqualTo(409);
        assertThat(resp.body())
            .as("must refuse on the IDENTITY half, not the emptiness half")
            .contains("Unwind the rename chain");
    }

    // ── nexus-ucagi: the model token the client reads off the new name ───────────────────────────

    private static final String MINILM = "minilm-l6-v2-384";
    private static final String BGE = "bge-base-en-v15-768";

    private void seedCollectionWithModel(String name, String model) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            LatchedRename.seed(DSL.using(su, SQLDialect.POSTGRES), TENANT, name, model);
        }
    }

    private long idOf(String name) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return dev.nexus.service.db.CollectionIds.require(DSL.using(su, SQLDialect.POSTGRES), TENANT, name);
        }
    }

    private long documentCollectionId(String tumbler) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID)
                .from(CATALOG_DOCUMENTS)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler))
                .fetchOne(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID);
        }
    }

    private String documentCollection(String tumbler) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION)
                .from(CATALOG_DOCUMENTS)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler))
                .fetchOne(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION);
        }
    }

    @Test
    void post_newNameTokenDisagreesWithTheSourceRowsModel_409sAndWritesNothing() throws Exception {
        String old = "hren__mm-old";
        String neu = "hren__mm-new";
        seedCollectionWithModel(old, MINILM);
        seedDocumentIn(old, "9.710");

        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"" + old + "\",\"new_name\":\"" + neu + "\",\"embedding_model\":\"" + BGE + "\"}");

        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(409);
        var body = mapper.readValue(resp.body(), MAP_T);
        assertThat(body.get("reason")).isEqualTo("collection_model_mismatch");
        assertThat(body.get("source_collection")).isEqualTo(old);
        assertThat(body.get("source_model")).isEqualTo(MINILM);
        assertThat(body.get("target_collection")).isEqualTo(neu);
        assertThat(body.get("target_model")).isEqualTo(BGE);
        assertThat((String) body.get("error")).contains("rename").contains(MINILM).contains(BGE);
        // NOTHING WRITTEN: no new row, the source is still live under its own model, its document
        // still names it. (The refusal is raised inside the rename transaction, before step 1.)
        assertThat(collectionRow(neu)).as("no row for the refused new name").isNull();
        var src = collectionRow(old);
        assertThat(src.get("embedding_model")).isEqualTo(MINILM);
        assertThat(src.get("superseded_by")).as("source not retired").isIn(null, "");
        assertThat(documentCollection("9.710")).isEqualTo(old);
    }

    @Test
    void post_newNameTokenMatchesTheSourceRowsModel_renames() throws Exception {
        String old = "hren__mm-ok-old";
        String neu = "hren__mm-ok-new";
        seedCollectionWithModel(old, MINILM);
        seedDocumentIn(old, "9.711");
        long idBefore = idOf(old);

        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"" + old + "\",\"new_name\":\"" + neu + "\",\"embedding_model\":\"" + MINILM + "\"}");

        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        assertThat(collectionRow(neu).get("embedding_model")).isEqualTo(MINILM);
        // one-row rename (RDR-229 P4.0 stage B): the document is the renamed collection's by its id, which the rename did not change
        assertThat(idOf(neu)).as("the same row").isEqualTo(idBefore);
        assertThat(documentCollectionId("9.711")).isEqualTo(idBefore);
    }

    @Test
    void post_noEmbeddingModelField_anOlderClientStillRenames() throws Exception {
        // OLD client + NEW engine: the field is absent, so there is no check and the rename keeps
        // the source row's model exactly as before. A name that would have been refused with the
        // field is accepted without it; that is the additive contract, not a hole to close here.
        String old = "hren__mm-oldclient-old";
        String neu = "hren__mm-oldclient-new";
        seedCollectionWithModel(old, MINILM);

        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"" + old + "\",\"new_name\":\"" + neu + "\"}");

        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        assertThat(collectionRow(neu).get("embedding_model")).isEqualTo(MINILM);
    }

    @Test
    void post_disputedSource_isNotComparedWithTheToken() throws Exception {
        // hygiene-002: a disputed row's bytes disagree with its model, so the row's model is itself
        // in doubt and the client verbs skip the comparison with a warning; the engine matches.
        String old = "hren__mm-disp-old";
        String neu = "hren__mm-disp-new";
        seedCollectionWithModel(old, MINILM);
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSL.using(su, SQLDialect.POSTGRES).update(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "disputed")
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(old))
                .execute();
        }

        var resp = post("/v1/catalog/collections/rename",
            "{\"old_name\":\"" + old + "\",\"new_name\":\"" + neu + "\",\"embedding_model\":\"" + BGE + "\"}");

        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
    }

    @Test
    void post_blankOrNonStringEmbeddingModel_is400() throws Exception {
        seedCollectionWithModel("hren__mm-bad-old", MINILM);
        assertThat(post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__mm-bad-old\",\"new_name\":\"hren__mm-bad-new\",\"embedding_model\":\"\"}")
            .statusCode()).as("blank").isEqualTo(400);
        assertThat(post("/v1/catalog/collections/rename",
            "{\"old_name\":\"hren__mm-bad-old\",\"new_name\":\"hren__mm-bad-new\",\"embedding_model\":7}")
            .statusCode()).as("non-string").isEqualTo(400);
        assertThat(collectionRow("hren__mm-bad-new")).as("neither request wrote").isNull();
    }

    @Test
    void get_returns405() throws Exception {
        var req = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + service.getPort() + "/v1/catalog/collections/rename"))
            .header("Authorization", "Bearer " + TOKEN)
            .header("X-Nexus-Tenant", TENANT)
            .GET().build();
        var resp = http.send(req, HttpResponse.BodyHandlers.ofString());
        assertThat(resp.statusCode()).isEqualTo(405);
    }

    private HttpResponse<String> post(String path, String body) throws Exception {
        var req = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + service.getPort() + path))
            .header("Authorization", "Bearer " + TOKEN)
            .header("X-Nexus-Tenant", TENANT)
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(body))
            .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }
}
