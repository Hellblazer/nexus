// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.MintedLabel;
import dev.nexus.service.db.TenantScope;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.TreeMap;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.locks.LockSupport;
import java.util.function.Function;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.1 A4 (nexus-p2m1x.35): a mint that loses its drawn label (or its drawn id) to a concurrent writer is the
 * named {@link MintedLabel.LabelsTakenException}, never a bare 23505, on the store as the walk leaves it BEFORE step 5
 * (the name is still the primary key, {@code idx_catalog_collections_live_label} sits beside it, and the unique
 * {@code (tenant_id, collection_id)} constraint of vectors-068 guards the id). Postgres reports the first unique index
 * it checks that the new row violates, and a row of a label violates the key AND the live-label index, so which name the
 * error carries is the thing under test; each test counts the outcomes it saw and asserts none was a raw violation.
 *
 * <p>Reach, as of this tree: the registry rows a production path inserts take their {@code collection_id} from the column's own sequence: the mint draws
 * {@code nextval}; the registry upserts, the imports and the SQL restore/quarantine functions leave the column to its identity default; the tenant import and
 * restore do insert an explicit id, drawn from the same sequence ({@code RestoreIdFill.drawRegistryIds}). So a row holding the id a concurrent mint will draw
 * needs a writer that supplies an id from outside the sequence (a superuser or operator insert); the id-holder rounds model that, and the match on the id key is
 * defence, not a shipped fault. This class runs the store BEFORE step 5, where the name key shadows the live-label index; the live-label disjunct is driven on
 * POST5 by {@link CollectionMintPostDropTest}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CollectionMintLabelRaceTest {

    private static final Logger log = LoggerFactory.getLogger(CollectionMintLabelRaceTest.class);
    private static final String TENANT = "mint-label-race-tenant";
    private static final String SVC_ROLE = "svc_mint_label_race";
    private static final String SVC_PASS = "svc_mint_label_race_pass";
    private static final String MODEL = "bge-base-en-v15-768";

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    /** The messages of the named conflicts the last rounds saw. */
    final List<String> messages = new java.util.concurrent.CopyOnWriteArrayList<>();
    CatalogRepository repo;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        var config = new HikariConfig();
        config.setJdbcUrl(pg.getJdbcUrl());
        config.setUsername(SVC_ROLE);
        config.setPassword(SVC_PASS);
        config.setMaximumPoolSize(6);
        config.setAutoCommit(true);
        svcDs = new HikariDataSource(config);
        repo = new CatalogRepository(new TenantScope(svcDs));
        // non-vacuity: the verdict on the live-label index is about a store that has it
        boolean labelIndex = su(ctx -> ctx.fetchExists(ctx.selectOne().where(
            DSL.function("to_regclass", Object.class, DSL.val("nexus.idx_catalog_collections_live_label")).isNotNull())));
        assertThat(labelIndex).as("idx_catalog_collections_live_label is in the store under test").isTrue();
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    private <T> T su(Function<DSLContext, T> work) {
        try (Connection c = pg.createConnection("")) {
            return work.apply(DSL.using(c, SQLDialect.POSTGRES));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    private void indexState(boolean tupleIndex) {
        su(ctx -> {
            if (tupleIndex) {
                CollectionMintSupport.createIndex(ctx);
            } else {
                CollectionMintSupport.dropIndex(ctx);
            }
            return null;
        });
    }

    private static Map<String, Object> attrs(String owner) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("content_type", "knowledge");
        m.put("owner_id", owner);
        m.put("embedding_model", MODEL);
        m.put("model_version", "v1");
        return m;
    }

    private void clean() {
        su(ctx -> ctx.deleteFrom(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).execute());
    }

    /** What a mint came to: its name, for a count. */
    private String outcome(Future<?> mint) throws Exception {
        try {
            mint.get(60, TimeUnit.SECONDS);
            return "minted";
        } catch (ExecutionException e) {
            Throwable c = e.getCause();
            if (c instanceof MintedLabel.LabelsTakenException named) {
                messages.add(named.getMessage());
                return "named-conflict";
            }
            if (c instanceof DataAccessException dae) {
                return "RAW-" + dae.sqlState() + "-" + constraintOf(dae);
            }
            return "OTHER-" + c.getClass().getSimpleName();
        }
    }

    private static String constraintOf(Throwable e) {
        for (Throwable t = e; t != null; t = t.getCause() == t ? null : t.getCause()) {
            String m = t.getMessage();
            int at = m == null ? -1 : m.indexOf("constraint \"");
            if (at >= 0) {
                return m.substring(at + 12, m.indexOf('"', at + 12));
            }
            if (m != null && m.contains("unique constraint")) {
                int q = m.indexOf('"', m.indexOf("unique constraint"));
                return m.substring(q + 1, m.indexOf('"', q + 1));
            }
        }
        return "?";
    }

    /**
     * A writer holds the label the mint will draw (or the id it will draw) in an uncommitted transaction; the mint reaches its
     * insert, waits on it, and the writer commits. Deterministic: the mint always meets the violation.
     */
    private Map<String, Integer> blockedRounds(int rounds, boolean tupleIndex, boolean holdTheLabel, boolean holderIsLive) throws Exception {
        indexState(tupleIndex);
        messages.clear();
        Map<String, Integer> counts = new TreeMap<>();
        ExecutorService pool = Executors.newSingleThreadExecutor();
        try {
            for (int i = 0; i < rounds; i++) {
                clean();
                int round = i;
                long next = su(CollectionMintSupport::nextSequenceValue);
                String label = "c" + next;
                try (Connection blocker = pg.createConnection("")) {
                    blocker.setAutoCommit(false);
                    DSLContext b = DSL.using(blocker, SQLDialect.POSTGRES);
                    if (holdTheLabel && holderIsLive) {
                        CollectionMintSupport.insertLiveRow(b, TENANT, label, "lr-other-" + i, MODEL, -next);
                    } else if (holdTheLabel) {
                        // a superseded row of the drawn label, under an explicit id no draw will reach (the helper would draw one)
                        b.insertInto(CATALOG_COLLECTIONS)
                            .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.NAME, label)
                            .set(CATALOG_COLLECTIONS.COLLECTION_ID, -next)
                            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "lr-other-" + i)
                            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
                            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live")
                            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "lr-successor").set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, 1L)
                            .execute();
                    } else {
                        // a row that holds the id the mint will draw, under a label of its own (a restore or an import that supplied the id)
                        CollectionMintSupport.insertLiveRow(b, TENANT, "lr-idholder-" + i, "lr-other-" + i, MODEL, next);
                    }
                    Future<?> mint = pool.submit(() -> repo.mintCollection(TENANT, attrs("lr-mint-" + round), true));
                    long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(60);
                    while (!su(CollectionMintSupport::someSessionWaitsOnALock)) {
                        if (mint.isDone() || System.nanoTime() > deadline) {
                            break;
                        }
                        Thread.sleep(10);
                    }
                    blocker.commit();
                    counts.merge(outcome(mint), 1, Integer::sum);
                }
            }
        } finally {
            pool.shutdownNow();
            clean();
        }
        return counts;
    }

    /**
     * Two writers of one label with no blocker: a raw writer inserts the label the mint will draw, a random few microseconds
     * after the mint starts, both released by one barrier. The mint wins, loses before its insert (the label is then taken at the
     * draw: it moves on), or loses AT the insert, and in the last case must be the named conflict.
     */
    private Map<String, Integer> freeRaceRounds(int maxRounds, int lostAtInsertFloor, boolean tupleIndex) throws Exception {
        indexState(tupleIndex);
        Map<String, Integer> counts = new TreeMap<>();
        Random delay = new Random(229);
        ExecutorService pool = Executors.newFixedThreadPool(2);
        int lostAtInsert = 0;
        try {
            for (int i = 0; i < maxRounds && lostAtInsert < lostAtInsertFloor; i++) {
                clean();
                long next = su(CollectionMintSupport::nextSequenceValue);
                String label = "c" + next;
                int round = i;
                long pause = delay.nextInt(3000) * 1000L;
                var gate = new CyclicBarrier(2);
                // the raw writer's connection is open before the barrier, so its skew is the pause and not a connection setup
                try (Connection rawConn = pg.createConnection("")) {
                    rawConn.setAutoCommit(true);
                    Future<String> raw = pool.submit(() -> {
                        gate.await(30, TimeUnit.SECONDS);
                        LockSupport.parkNanos(pause);
                        try {
                            CollectionMintSupport.insertLiveRow(DSL.using(rawConn, SQLDialect.POSTGRES), TENANT, label, "lr-other-" + round, MODEL, -next);
                            return "raw-won";
                        } catch (RuntimeException e) {
                            return "raw-lost";
                        }
                    });
                    Future<?> mint = pool.submit(() -> {
                        gate.await(30, TimeUnit.SECONDS);
                        return repo.mintCollection(TENANT, attrs("lr-mint-" + round), true);
                    });
                    String rawOutcome = raw.get(60, TimeUnit.SECONDS);
                    String mintOutcome = outcome(mint);
                    if ("named-conflict".equals(mintOutcome)) {
                        lostAtInsert++;
                    }
                    counts.merge("mint:" + mintOutcome + "/" + rawOutcome, 1, Integer::sum);
                }
            }
        } finally {
            pool.shutdownNow();
            clean();
        }
        counts.put("lost-at-insert", lostAtInsert);
        return counts;
    }

    private static void noRawViolation(String what, Map<String, Integer> counts) {
        log.info("event=mint_label_race_outcomes case={} counts={}", what, counts);
        System.err.println("MINT-LABEL-RACE " + what + " " + counts);
        assertThat(counts.keySet()).as("%s: outcomes %s", what, counts).noneMatch(k -> k.contains("RAW-") || k.contains("OTHER-"));
    }

    @Test
    void aLiveRowTakingTheDrawnLabelUncommittedIsANamedConflict_tupleIndexAbsent() throws Exception {
        var counts = blockedRounds(40, false, true, true);
        noRawViolation("blocked-live-label/no-tuple-index", counts);
        assertThat(counts).containsOnlyKeys("named-conflict");
    }

    @Test
    void aLiveRowTakingTheDrawnLabelUncommittedIsANamedConflict_tupleIndexPresent() throws Exception {
        var counts = blockedRounds(40, true, true, true);
        noRawViolation("blocked-live-label/tuple-index", counts);
        assertThat(counts).containsOnlyKeys("named-conflict");
    }

    @Test
    void aTombstoneTakingTheDrawnLabelUncommittedIsANamedConflict() throws Exception {
        var counts = blockedRounds(40, true, true, false);
        noRawViolation("blocked-tombstone-label/tuple-index", counts);
        assertThat(counts).containsOnlyKeys("named-conflict");
    }

    @Test
    void aRowTakingTheDrawnIdUncommittedIsANamedConflict_tupleIndexAbsent() throws Exception {
        var counts = blockedRounds(40, false, false, true);
        noRawViolation("blocked-id/no-tuple-index", counts);
        assertThat(counts).containsOnlyKeys("named-conflict");
        assertThat(messages).as("an id loss says so, not that a label was taken").allSatisfy(m -> assertThat(m).contains("the id ").contains("lr-other-"));
    }

    @Test
    void aRowTakingTheDrawnIdUncommittedIsANamedConflict_tupleIndexPresent() throws Exception {
        var counts = blockedRounds(40, true, false, true);
        noRawViolation("blocked-id/tuple-index", counts);
        assertThat(counts).containsOnlyKeys("named-conflict");
        assertThat(messages).as("an id loss says so, not that a label was taken").allSatisfy(m -> assertThat(m).contains("the id ").contains("lr-other-"));
    }

    @Test
    void twoFreeWritersOfOneLabelLeaveTheMintAWinnerOrANamedConflict_tupleIndexAbsent() throws Exception {
        var counts = freeRaceRounds(1500, 3, false);
        noRawViolation("free-race/no-tuple-index", counts);
        assertThat(counts.get("lost-at-insert")).as("the race landed at the insert at least 3 times: %s", counts).isGreaterThanOrEqualTo(3);
    }

    @Test
    void twoFreeWritersOfOneLabelLeaveTheMintAWinnerOrANamedConflict_tupleIndexPresent() throws Exception {
        var counts = freeRaceRounds(1500, 3, true);
        noRawViolation("free-race/tuple-index", counts);
        assertThat(counts.get("lost-at-insert")).as("the race landed at the insert at least 3 times: %s", counts).isGreaterThanOrEqualTo(3);
    }
}
