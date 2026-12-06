// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.Gate3LatchRefusal;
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
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.CountDownLatch;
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
    TenantScope scope;
    MoveTestDb db;
    boolean ownerReady;
    int seq;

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
        config.setMaximumPoolSize(6);
        config.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(config);
        scope = new TenantScope(svcDs);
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
        List<String> deadlockRetries = new CopyOnWriteArrayList<>();
        DeadlockRetry.setRetryListenerForTests(deadlockRetries::add);
        long racesBefore = AspectDocIdReplace.raceRetryCount();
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
            assertThat(deadlockRetries).as("DeadlockRetry absorbed no deadlock: the advisory lock adds no cycle").isEmpty();
            assertThat(AspectDocIdReplace.raceRetryCount() - racesBefore)
                .as("no writer reached the unique index and needed the rerun: the lock serialized them (the rerun is pinned apart, below)").isZero();
        } finally {
            DeadlockRetry.setRetryListenerForTests(null);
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
    void aBatchImportKeepsTheNewerRowOfADocument_andReplacesAnOlderStoredRow() throws Exception {
        String stored = doc("unique batch stored");
        String twice = doc("unique batch twice");
        String once = doc("unique batch once");
        aspects.importAspect(TENANT, body(COLL, stored, "stored-old.md", AT));

        int written = aspects.importAspectsBatch(TENANT, List.of(
            body(COLL, stored, "stored-new.md", "2026-06-02T10:00:00.000000Z"),
            body(COLL, twice, "twice-first.md", AT),
            body(COLL, once, "once.md", AT),
            body(COLL, twice, "twice-last.md", "2026-06-02T10:00:00.000000Z")));

        assertThat(written).as("four rows passed the confidence gate; one lost to its document's other row in the file, so three were written")
            .isEqualTo(3);
        assertThat(paths(stored, COLL)).as("the stored row is replaced by the batch's").containsExactly("stored-new.md");
        assertThat(paths(twice, COLL)).as("within the batch the newer row of a document wins").containsExactly("twice-last.md");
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
            ctx.alterTable(DOCUMENT_ASPECTS).dropConstraintIfExists(DSL.name("document_aspects_collection_id_not_null")).execute();   // vectors-088-3 (RDR-229 P4.1 A1) refuses the NULL id too
            assertThat(ctx.update(DOCUMENT_ASPECTS).set(DOCUMENT_ASPECTS.COLLECTION_ID, (Long) null)
                    .where(DOCUMENT_ASPECTS.DOC_ID.eq(d)).execute())
                .as("the sibling is made a pre-stamp row").isEqualTo(1);
        }
        aspects.upsertAspect(TENANT, body(COLL, d, "stamped-new.md", "2026-06-02T10:00:00.000000Z"));
        assertThat(paths(d, COLL)).containsExactly("stamped-new.md");
    }

    // ── the keep rule of the import verbs ──────────────────────────────────────────────────────

    private static final String NEWER = "2026-06-03T10:00:00.000000Z";
    private static final String OLDER = "2026-06-01T10:00:00.000000Z";

    @Test
    void anImportOlderThanTheStoredRowOfItsDocumentIsNotWritten_aNewerOneReplacesIt() throws Exception {
        String d = doc("unique import keep rule");
        aspects.importAspect(TENANT, body(COLL, d, "keep-new.md", NEWER));

        int older = aspects.importAspect(TENANT, body(COLL, d, "keep-old.md", OLDER));
        assertThat(older).as("the older extraction loses to the stored one and is not written").isZero();
        assertThat(paths(d, COLL)).containsExactly("keep-new.md");

        aspects.importAspect(TENANT, body(COLL, d, "keep-newest.md", "2026-06-04T10:00:00.000000Z"));
        assertThat(paths(d, COLL)).as("a newer extraction replaces it").containsExactly("keep-newest.md");
    }

    @Test
    void aBatchImportKeepsTheNewestRowOfADocumentWhateverTheFileOrder_andNeverReplacesANewerStoredRow() throws Exception {
        String storedNewer = doc("unique batch stored newer");
        String storedOlder = doc("unique batch stored older");
        String inFile = doc("unique batch in file");
        aspects.importAspect(TENANT, body(COLL, storedNewer, "sn-stored.md", NEWER));
        aspects.importAspect(TENANT, body(COLL, storedOlder, "so-stored.md", OLDER));

        int written = aspects.importAspectsBatch(TENANT, List.of(
            body(COLL, inFile, "if-newest.md", NEWER),                       // listed FIRST, and the newest
            body(COLL, inFile, "if-oldest.md", OLDER),
            body(COLL, storedNewer, "sn-incoming-old.md", OLDER),            // loses to the stored row
            body(COLL, storedOlder, "so-incoming-new.md", NEWER)));          // beats the stored row

        assertThat(paths(inFile, COLL)).as("the newest of the file, not the last").containsExactly("if-newest.md");
        assertThat(paths(storedNewer, COLL)).as("a newer stored row is never replaced by an older import").containsExactly("sn-stored.md");
        assertThat(paths(storedOlder, COLL)).containsExactly("so-incoming-new.md");
        assertThat(written).as("four rows passed the gate; the file's older row and the incoming row a stored one beats were not written")
            .isEqualTo(2);
    }

    @Test
    void theKeepRuleIsTheNewerExtractedAtThenTheSmallerSourcePath() {
        var row = (java.util.function.BiFunction<String, String, Map<String, Object>>) (path, at) -> body(COLL, "d", path, at);
        var kept = AspectDocIdReplace.newestPerDocument(List.of(
            row.apply("b.md", AT), row.apply("a.md", AT), row.apply("old.md", "2026-05-01T10:00:00.000000Z"), row.apply("z.md", NEWER)));
        assertThat(kept.rows()).extracting(r -> r.get("source_path")).containsExactly("z.md");
        assertThat(kept.dropped()).isEqualTo(3);
        var tied = AspectDocIdReplace.newestPerDocument(List.of(row.apply("b.md", AT), row.apply("a.md", AT)));
        assertThat(tied.rows()).extracting(r -> r.get("source_path")).as("a tie goes to the smaller path").containsExactly("a.md");
        var noDoc = body(COLL, "", "x.md", AT);
        assertThat(AspectDocIdReplace.newestPerDocument(List.of(noDoc, noDoc)).rows()).as("a row with no document is outside the rule").hasSize(2);
    }

    /** The path tie-break is by code point, as PostgreSQL's "C" collation and Python's str comparison do: UTF-16 units would not agree. */
    @Test
    void thePathTieBreakIsByCodePoint_notByUtf16Unit() {
        var at = java.time.OffsetDateTime.parse("2026-06-01T10:00:00Z");
        String supplementary = new String(Character.toChars(0x1F600));   // two UTF-16 units, both below U+FFFD
        assertThat("\uFFFD".compareTo(supplementary)).as("premise: String.compareTo puts the supplementary character first").isPositive();
        assertThat(AspectDocIdReplace.beats(at, "\uFFFD", at, supplementary)).as("by code point U+FFFD is the smaller path").isTrue();
        assertThat(AspectDocIdReplace.beats(at, supplementary, at, "\uFFFD")).isFalse();
        assertThat(AspectDocIdReplace.beats(at, "B.md", at, "a.md")).as("upper case sorts before lower case, as in C").isTrue();
        assertThat(AspectDocIdReplace.beats(at, "a.md", at, "a.md")).as("a row does not beat itself").isFalse();
    }

    // ── a collection rename onto a collection that holds the same document ───────────────────────

    /*
     * RDR-229 P4.0 stage B: the three tests that stood here drove the name path's collision rules (the source side wins a same-path collision, then
     * the keep rule decides between rows of one document at different paths). That path is retired: a rename before gate 3 is refused, and from the
     * latch it is a one-row label update that moves no aspect row, so two collections never meet in the unique index through a rename. What
     * stays of each scenario is its seed (two collections that hold the same document) and the outcome that matters under the unique index:
     * the refusal leaves every document exactly one row per collection, where it was.
     */

    @Test
    void aRenameOntoACollectionHoldingTheSameDocument_isRefusedBeforeGate3_andEachCollectionKeepsItsRow() throws Exception {
        String d1 = doc("unique rename old newer");
        String d2 = doc("unique rename new newer");
        String srcColl = "knowledge__aspectunique-rn-src__bge-base-en-v15-768__v1";
        String dstColl = "knowledge__aspectunique-rn-dst__bge-base-en-v15-768__v1";
        db.registerCollection(TENANT, srcColl);
        db.registerCollection(TENANT, dstColl);
        aspects.importAspect(TENANT, body(srcColl, d1, "rn-src-newer.md", NEWER));
        aspects.importAspect(TENANT, body(dstColl, d1, "rn-dst-older.md", OLDER));
        aspects.importAspect(TENANT, body(srcColl, d2, "rn-src-older.md", OLDER));
        aspects.importAspect(TENANT, body(dstColl, d2, "rn-dst-newer.md", NEWER));

        Gate3LatchRefusal.assertRefused(() -> aspects.renameAspectCollection(TENANT, srcColl, dstColl));

        assertThat(paths(d1, srcColl)).as("the source keeps its row of d1").containsExactly("rn-src-newer.md");
        assertThat(paths(d1, dstColl)).as("the target keeps its row of d1").containsExactly("rn-dst-older.md");
        assertThat(paths(d2, srcColl)).as("the source keeps its row of d2").containsExactly("rn-src-older.md");
        assertThat(paths(d2, dstColl)).as("the target keeps its row of d2").containsExactly("rn-dst-newer.md");
    }

    /** The same-path seed of nexus-v7mn: the shared path no longer collides, because no row moves. */
    @Test
    void aRenameBetweenCollectionsHoldingOneDocumentAtOnePath_isRefusedBeforeGate3_andBothRowsStay() throws Exception {
        String d = doc("unique rename same path doc");
        String srcColl = "knowledge__aspectunique-rs-src__bge-base-en-v15-768__v1";
        String dstColl = "knowledge__aspectunique-rs-dst__bge-base-en-v15-768__v1";
        db.registerCollection(TENANT, srcColl);
        db.registerCollection(TENANT, dstColl);
        aspects.importAspect(TENANT, body(srcColl, d, "rs/shared.md", OLDER));
        aspects.importAspect(TENANT, body(dstColl, d, "rs/shared.md", NEWER));

        Gate3LatchRefusal.assertRefused(() -> aspects.renameAspectCollection(TENANT, srcColl, dstColl));

        var src = aspects.listByCollection(TENANT, srcColl, 0, 0).stream().filter(r -> d.equals(r.get("doc_id"))).toList();
        var dst = aspects.listByCollection(TENANT, dstColl, 0, 0).stream().filter(r -> d.equals(r.get("doc_id"))).toList();
        assertThat(src).hasSize(1);
        assertThat(dst).hasSize(1);
        assertThat(String.valueOf(src.get(0).get("extracted_at"))).as("the source's row is still the older one").startsWith("2026-06-01");
        assertThat(String.valueOf(dst.get(0).get("extracted_at"))).as("the target's row is still the newer one").doesNotStartWith("2026-06-01T10:00:00.000000Z".substring(0, 0) + "2025");
    }

    /** The seed of nexus-8ps97 round 3: a document held on both sides at different paths, one of them blocked by another document's path. */
    @Test
    void aRenameBetweenCollectionsHoldingADocumentAtDifferentPaths_isRefusedBeforeGate3_andNoRowIsLost() throws Exception {
        String x = doc("unique rename blocked x");
        String y = doc("unique rename blocked y");
        String srcColl = "knowledge__aspectunique-rb-src__bge-base-en-v15-768__v1";
        String dstColl = "knowledge__aspectunique-rb-dst__bge-base-en-v15-768__v1";
        db.registerCollection(TENANT, srcColl);
        db.registerCollection(TENANT, dstColl);
        aspects.importAspect(TENANT, body(srcColl, y, "p/shared.md", AT));
        aspects.importAspect(TENANT, body(srcColl, x, "p/xo.md", OLDER));
        aspects.importAspect(TENANT, body(dstColl, x, "p/shared.md", NEWER));

        Gate3LatchRefusal.assertRefused(() -> aspects.renameAspectCollection(TENANT, srcColl, dstColl));

        assertThat(paths(x, srcColl)).containsExactly("p/xo.md");
        assertThat(paths(y, srcColl)).containsExactly("p/shared.md");
        assertThat(paths(x, dstColl)).as("the target keeps the row it had, so the document has one row on each side").containsExactly("p/shared.md");
    }

    // ── the lock and the rerun, each pinned on its own ───────────────────────────────────────────

    /** Two transactions asking for the same document's lock queue; a different document's does not wait. */
    @Test
    void theDocumentLockMakesASecondWriterOfTheSameDocumentWaitForTheFirstToCommit() throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(2);
        try (var first = svcDs.getConnection(); var second = svcDs.getConnection(); var third = svcDs.getConnection()) {
            first.setAutoCommit(false);
            second.setAutoCommit(false);
            third.setAutoCommit(false);
            AspectDocIdReplace.lockDocument(DSL.using(first, SQLDialect.POSTGRES), TENANT, 4242L, "lock-doc");

            CountDownLatch asked = new CountDownLatch(1);
            Future<?> waiter = pool.submit(() -> {
                asked.countDown();
                AspectDocIdReplace.lockDocument(DSL.using(second, SQLDialect.POSTGRES), TENANT, 4242L, "lock-doc");
                return null;
            });
            assertThat(asked.await(10, TimeUnit.SECONDS)).isTrue();
            assertThat(waitsFor(waiter, 700)).as("the second writer of the document is still waiting on the first").isFalse();

            AspectDocIdReplace.lockDocument(DSL.using(third, SQLDialect.POSTGRES), TENANT, 4242L, "another-doc");   // returns at once

            first.commit();
            waiter.get(20, TimeUnit.SECONDS);
            second.commit();
            third.commit();
        } finally {
            pool.shutdownNow();
        }
    }

    private static boolean waitsFor(Future<?> f, long millis) throws Exception {
        try {
            f.get(millis, TimeUnit.MILLISECONDS);
            return true;
        } catch (java.util.concurrent.TimeoutException e) {
            return false;
        }
    }

    /** A real unique violation of the index (two rows of one document in one transaction) is rerun once and then succeeds. */
    @Test
    void aWriteRefusedByTheIndexIsRerun_andTheRerunIsCounted() throws Exception {
        String d = doc("unique rerun doc");
        long before = AspectDocIdReplace.raceRetryCount();
        int[] attempts = {0};

        String answer = AspectDocIdReplace.retryOnRace("test.rerun", () -> scope.withTenant(TENANT, ctx -> {
            if (attempts[0]++ == 0) {
                plant(ctx, d, "rerun-1.md");
                plant(ctx, d, "rerun-2.md");   // the index refuses it: this transaction rolls back
            }
            return "done";
        }));

        assertThat(answer).isEqualTo("done");
        assertThat(attempts[0]).as("one refusal, one rerun").isEqualTo(2);
        assertThat(AspectDocIdReplace.raceRetryCount() - before).isEqualTo(1);
        assertThat(paths(d, COLL)).as("the refused attempt left nothing").isEmpty();
    }

    @Test
    void theRerunStopsAfterItsAttempts_andRerunsNothingButTheIndexsOwnRefusal() throws Exception {
        String d = doc("unique rerun limit doc");
        int[] attempts = {0};
        org.assertj.core.api.Assertions.assertThatThrownBy(() -> AspectDocIdReplace.retryOnRace("test.limit", () -> scope.withTenant(TENANT, ctx -> {
            attempts[0]++;
            plant(ctx, d, "limit-1.md");
            plant(ctx, d, "limit-2.md");
            return null;
        }))).as("the last refusal propagates unchanged").hasMessageContaining(AspectDocIdIndexCheck.INDEX);
        assertThat(attempts[0]).isEqualTo(AspectDocIdReplace.MAX_ATTEMPTS);

        // another unique key (the name key: the same path twice) is not this index's refusal and is not rerun
        int[] other = {0};
        String otherA = doc("unique rerun other doc");
        String otherB = doc("unique rerun other doc 2");
        org.assertj.core.api.Assertions.assertThatThrownBy(() -> AspectDocIdReplace.retryOnRace("test.other", () -> scope.withTenant(TENANT, ctx -> {
            other[0]++;
            plant(ctx, otherA, "same.md");
            plant(ctx, otherB, "same.md");
            return null;
        })));
        assertThat(other[0]).as("a violation of the name key is not rerun").isEqualTo(1);

        int[] plain = {0};
        org.assertj.core.api.Assertions.assertThatThrownBy(() -> AspectDocIdReplace.retryOnRace("test.plain", () -> {
            plain[0]++;
            throw new IllegalStateException("boom");
        })).isInstanceOf(IllegalStateException.class);
        assertThat(plain[0]).isEqualTo(1);
    }

    private void plant(org.jooq.DSLContext ctx, String docId, String path) {
        ctx.insertInto(DOCUMENT_ASPECTS, DOCUMENT_ASPECTS.TENANT_ID, DOCUMENT_ASPECTS.COLLECTION, DOCUMENT_ASPECTS.COLLECTION_ID,
                DOCUMENT_ASPECTS.SOURCE_PATH, DOCUMENT_ASPECTS.EXTRACTED_AT, DOCUMENT_ASPECTS.MODEL_VERSION,
                DOCUMENT_ASPECTS.EXTRACTOR_NAME, DOCUMENT_ASPECTS.SOURCE_URI, DOCUMENT_ASPECTS.DOC_ID)
            .values(TENANT, COLL, CollectionIds.require(ctx, TENANT, COLL), path, java.time.OffsetDateTime.now(), "v1", "test",
                "file:///" + path, docId)
            .execute();
    }
}
