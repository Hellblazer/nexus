// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.Chash;
import dev.nexus.service.vectors.ReaperRepository;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

import java.sql.Connection;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

/**
 * RDR-229 P4.1 A5 (nexus-p2m1x.35): what the reaper's expiry holds when a label is shared by a tombstone, or is about to be.
 *
 * <p>{@code ReaperRepository#holdTheRows} takes every registry row of the two labels {@code FOR KEY SHARE}, retired ones too, before it calls the SQL
 * function that resolves the labels live-first. Two interleavings are pinned, on a store where a tombstone and a live row can share a label
 * ({@link SharedLabelTestBase}):
 * <ul>
 *   <li>the reaper's hold comes first: a registration of a label only a tombstone holds waits for it ({@code LabelReuseGuard} takes the retired row
 *       {@code FOR UPDATE});</li>
 *   <li>the registration comes first: it holds the tombstone {@code FOR UPDATE} and commits the live row while the reaper's hold waits. A locking
 *       statement under READ COMMITTED that waited resumes with its first snapshot, so that live row is not in what it locked; the hold's second
 *       statement is.</li>
 * </ul>
 * The expiry function bounds its own lock wait to 2 s ({@code set_config('lock_timeout', '2000', true)}), so the reaper's transaction stays open for
 * at most 2 s after it blocks on the chunk a hand session holds. The assertions read the lock state in that window, as soon as the probe sees the block.
 */
class A5ReaperHoldsTombstonesTest extends SharedLabelTestBase {

    private static final String CUTOFF = "2999-01-01T00:00:00Z";
    private static final String OLD = "2020-01-01T00:00:00Z";

    private ExecutorService pool;
    private CatalogRepository registrations;

    @BeforeEach
    void startPool() {
        pool = Executors.newCachedThreadPool();
        registrations = new CatalogRepository(tenantScope, () -> true, LatchedRename.guard());
    }

    @AfterEach
    void stopPool() {
        pool.shutdownNow();
    }

    private ReaperRepository reaper() {
        return new ReaperRepository(tenantScope, () -> true);
    }

    /** A quarantine sibling holding one row the expiry would delete (the engine's own, from {@code origin}, past the cutoff, named by no manifest row). */
    private String quarantineWithAnExpiringRow(String origin) throws Exception {
        String q = "quarantine-" + origin;
        registerCollection(q);
        su(d -> {
            PgContainerHelper.insertChunks(d, TENANT, q, List.of(Chash.ofText(q + "/old").toHex()), List.of("old"), List.of(new float[384]),
                List.of(Map.<String, Object>of("origin_collection", origin, "quarantined_by", "engine-reaper", "quarantined_at", OLD,
                    "reaper_quarantined_at", OLD)));
            return null;
        });
        return q;
    }

    /** Holds the quarantine's chunk rows {@code FOR UPDATE} on a hand session, so the function's delete blocks on it (for the function's own 2 s). */
    private static void holdTheChunks(Connection c, String quarantine) {
        DSL.using(c, SQLDialect.POSTGRES).select(CHUNKS.CHASH).from(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.COLLECTION.eq(quarantine)).forUpdate().fetch();
    }

    /** What the registry says about the row {@code id}: true when a {@code FOR UPDATE NOWAIT} of it is refused (55P03), that is, when another transaction holds it. */
    private boolean isHeldByAnotherTransaction(long id) throws Exception {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            try {
                DSL.using(c, SQLDialect.POSTGRES).select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                    .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).forUpdate().noWait().fetch();
                return false;
            } catch (org.jooq.exception.DataAccessException e) {
                assertThat(e.sqlState()).as("the only refusal of a NOWAIT is a lock not available").isEqualTo("55P03");
                return true;
            }
        }
    }

    private static Map<String, Object> registrationOf(String label, String owner) {
        Map<String, Object> m = new HashMap<>();
        m.put("name", label);
        m.put("content_type", "knowledge");
        m.put("owner_id", owner);
        m.put("embedding_model", MODEL);
        m.put("model_version", "v1");
        return m;
    }

    /**
     * The registration came first. A hand session stands in for it: it holds the tombstone {@code FOR UPDATE} (what {@code LabelReuseGuard} takes) and commits a
     * new live row of the label while the reaper's hold waits on the tombstone. Once the hold is through and the function is running, both rows of the label
     * must be held: a {@code FOR UPDATE NOWAIT} of the new live row is refused. Without the second statement only the tombstone is.
     */
    @Timeout(180)
    @Test
    void aLiveRowACommittedRegistrationAddedWhileTheHoldWaitedIsHeldToo() throws Exception {
        String label = label("a5hr");
        long tombstone = registerLive(label, "a5hr-owner-t");
        retire(tombstone);
        String quarantine = quarantineWithAnExpiringRow(label);

        Future<ReaperRepository.Expiry> expiry;
        long newLive;
        try (Connection registration = pg.createConnection(""); Connection chunkHolder = pg.createConnection("")) {
            chunkHolder.setAutoCommit(false);
            holdTheChunks(chunkHolder, quarantine);
            registration.setAutoCommit(false);
            DSLContext d = DSL.using(registration, SQLDialect.POSTGRES);
            d.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(tombstone)).forUpdate().fetch();

            expiry = pool.submit(() -> reaper().expire(TENANT, quarantine, label, CUTOFF, 10, 120_000, 60_000));
            assertThat(PgActivityProbe.waitsOnALock(pg, "%key share%catalog_collections%"))
                .as("the hold waits on the tombstone's row, FOR KEY SHARE against the registration's FOR UPDATE").isTrue();

            newLive = d.insertInto(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.NAME, label)
                .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "a5hr-owner-l")
                .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
                .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "")
                .returning(CATALOG_COLLECTIONS.COLLECTION_ID).fetchOne().getCollectionId();
            registration.commit();   // the hold's first statement resumes with a snapshot that predates this row

            assertThat(PgActivityProbe.waitsOnALock(pg, "%reaper_expire_quarantine%"))
                .as("non-vacuity: the reaper is past its hold and inside the function, blocked on the chunk a hand session holds").isTrue();
            assertThat(isHeldByAnotherTransaction(tombstone)).as("the tombstone is held by the reaper").isTrue();
            assertThat(isHeldByAnotherTransaction(newLive))
                .as("the live row the registration committed while the hold waited is held too: the function resolves the label live-first, to this row").isTrue();
            chunkHolder.rollback();
        }
        try {
            expiry.get(60, TimeUnit.SECONDS);
        } catch (java.util.concurrent.ExecutionException timedOutOnTheChunk) {
            // the function's own 2 s bound may run out first; what is under test is read above
        }
    }

    /**
     * The reaper's hold came first, on a label only a tombstone holds. A registration of the label must wait for it (its guard takes the retired row
     * {@code FOR UPDATE}) and commit only after the reaper's transaction ends. Pins that the hold covers a RETIRED row, the one the function's resolve falls
     * back to when no live row exists.
     */
    @Timeout(180)
    @Test
    void aRegistrationOfALabelOnlyATombstoneHoldsWaitsForTheReapersHoldOnTheTombstone() throws Exception {
        String label = label("a5ht");
        long tombstone = registerLive(label, "a5ht-owner-t");
        retire(tombstone);
        String quarantine = quarantineWithAnExpiringRow(label);
        registrations.upsertCollection(TENANT, registrationOf(label("a5htwarm"), "a5ht-warm"), true);   // the code path warm, so the window below is the wait and not class loading

        Future<ReaperRepository.Expiry> expiry;
        Future<?> registration;
        try (Connection chunkHolder = pg.createConnection("")) {
            chunkHolder.setAutoCommit(false);
            holdTheChunks(chunkHolder, quarantine);

            expiry = pool.submit(() -> reaper().expire(TENANT, quarantine, label, CUTOFF, 10, 120_000, 60_000));
            assertThat(PgActivityProbe.waitsOnALock(pg, "%reaper_expire_quarantine%"))
                .as("non-vacuity: the reaper holds the rows of both labels and is inside the function, blocked on the chunk a hand session holds").isTrue();
            registration = pool.submit(() -> registrations.upsertCollection(TENANT, registrationOf(label, "a5ht-new"), true));

            boolean waited = PgActivityProbe.waitsOnALock(pg, "%catalog_collections%");
            assertThat(waited).as("the registration's guard waits on the tombstone's row the reaper holds").isTrue();
            assertThat(registration.isDone()).as("and has not committed while the hold stands").isFalse();
            assertThat(liveRowsOf(label)).as("no live row of the label exists yet").isZero();
            chunkHolder.rollback();
        }
        registration.get(60, TimeUnit.SECONDS);
        try {
            expiry.get(60, TimeUnit.SECONDS);
        } catch (java.util.concurrent.ExecutionException timedOutOnTheChunk) {
            // the function's own 2 s bound ends the reaper's transaction, which is what releases the registration
        }
        assertThat(liveRowsOf(label)).as("the reaper's transaction ended and the registration committed its live row").isEqualTo(1);
    }

    private int liveRowsOf(String label) throws Exception {
        return su(d -> d.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT), CATALOG_COLLECTIONS.NAME.eq(label),
            CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull()));
    }
}
