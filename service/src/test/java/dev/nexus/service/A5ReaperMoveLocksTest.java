// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.vectors.ReaperRepository;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

import java.sql.Connection;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35): the reaper's MOVE ({@code ReaperRepository#move}, {@code nexus.reaper_quarantine_chunks}) names the origin by label to a SQL
 * function that resolves the label to a registry id BEFORE it takes the sweep gate, then moves that id's chunks but judges reapability, copies the sibling's
 * attributes, tags {@code origin_collection_id} and files the audit row's id by label again. A one-row rename (a registry row renamed in place, keeping its id)
 * that holds the gate shared and commits while the move waits for the gate, plus a registration of the vacated label, makes the label name a different
 * collection than the one the function chose. The move now takes the gate EXCLUSIVE first (the order of the gc routes) and then every registry row of both
 * labels {@code FOR KEY SHARE}, as the two expiry calls do ({@link A5ReaperExpireLocksTest}), so the label is held by one row from the function's first read to
 * its last write, and a rename or a retire that is mid-flight finishes before the move reads.
 *
 * <p>The rename here is the rename's own effect on the registry (the row's {@code name} updated in place, its id kept), made in one hand transaction that holds the
 * gate shared (as the rename does) and registers a new row under the vacated label, committed while the move is seen waiting on a lock through
 * {@code pg_stat_activity}, never after a sleep.
 */
class A5ReaperMoveLocksTest extends AtomicWriteTestBase {

    private static final String QUARANTINED_AT = "2026-12-11T00:00:00Z";
    private ExecutorService pool;

    @BeforeEach
    void startPool() {
        pool = Executors.newCachedThreadPool();
    }

    @AfterEach
    void stopPool() {
        pool.shutdownNow();
    }

    private ReaperRepository reaper() {
        return new ReaperRepository(tenantScope, () -> true);
    }

    private ReaperRepository.Pass move(String origin, int lockMs) {
        return reaper().move(TENANT, origin, "quarantine-" + origin, QUARANTINED_AT, 300, Duration.ZERO, 1.0, 100, 60_000, lockMs);
    }

    private long idOf(String label) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(label)).fetchSingle().value1();
        }
    }

    private List<String> seedChunks(String collection, int n) {
        List<String> hexes = new ArrayList<>();
        List<String> texts = new ArrayList<>();
        List<float[]> vectors = new ArrayList<>();
        List<Map<String, Object>> metas = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            hexes.add(ch(collection + "/" + i));
            texts.add("chunk " + i + " of " + collection);
            vectors.add(new float[384]);
            metas.add(Map.of());
        }
        tenantScope.withTenant(TENANT, ctx -> {
            PgContainerHelper.insertChunks(ctx, TENANT, collection, hexes, texts, vectors, metas);
            return null;
        });
        return hexes;
    }

    private static void gateShared(DSLContext d, String label) {
        d.select(DSL.function("pg_advisory_xact_lock_shared", Object.class,
            DSL.function("hashtext", Integer.class, DSL.val("sweepgate:" + TENANT + "/" + label)))).fetch();
    }

    @Timeout(180)
    @Test
    void aRenameAndAReRegistrationDuringTheGateWaitDoNotMoveOrTagTheOldCollectionsChunksUnderTheNewHolder() throws Exception {
        int n = seq.incrementAndGet();
        String x = "knowledge__a5mv" + n + "__minilm-l6-v2-384__v1";
        String c = "knowledge__a5mv" + n + "c__minilm-l6-v2-384__v1";
        registerCollection(x);
        long idA = idOf(x);
        List<String> chunksOfA = seedChunks(x, 3);
        try (Connection su = pg.createConnection("")) {
            RegistryRenameSupport.dropForeignKeysOntoTheRegistry(DSL.using(su, SQLDialect.POSTGRES));   // a one-row rename cascades nowhere
        }

        Future<ReaperRepository.Pass> move;
        try (Connection rename = pg.createConnection("")) {
            rename.setAutoCommit(false);
            DSLContext d = DSL.using(rename, SQLDialect.POSTGRES);
            gateShared(d, x);                                        // the rename's own shared take of the gate
            RegistryRenameSupport.rename(d, TENANT, x, c);           // A keeps its id and takes the label C
            PgContainerHelper.insertCollection(d, TENANT, x);        // a new row B takes the vacated label X
            move = pool.submit(() -> move(x, 60_000));
            assertThat(PgActivityProbe.waitsOnALock(pg, "%"))
                .as("the move waits on a lock (the sweep gate, held shared by the rename) while the rename is uncommitted").isTrue();
            rename.commit();
        }
        ReaperRepository.Pass pass = move.get(90, TimeUnit.SECONDS);

        long idB = idOf(x);
        assertThat(idB).as("setup: the label X is held by a new row B").isNotEqualTo(idA);
        assertThat(idOf(c)).as("setup: A kept its id under the label C").isEqualTo(idA);
        try (Connection su = pg.createConnection("")) {
            DSLContext d = DSL.using(su, SQLDialect.POSTGRES);
            var engineMoved = DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, "quarantined_by").eq("engine-reaper");
            List<Long> taggedOrigins = d.select(DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, "origin_collection_id")).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(TENANT)).and(engineMoved).fetch(0, String.class).stream()
                .map(t -> t == null ? null : Long.valueOf(t)).toList();
            assertThat(taggedOrigins)
                .as("every chunk the reaper moved came from A, so its origin tag is A's id %s, never the new holder's %s", idA, idB)
                .allMatch(t -> t == null || t == idA);
            List<Long> audited = d.select(DSL.field(DSL.name("collection_id"), Long.class)).from(DSL.table(DSL.name("nexus", "gc_audit")))
                .where(DSL.field(DSL.name("tenant_id"), String.class).eq(TENANT)).and(DSL.field(DSL.name("operation"), String.class).eq("reaper_quarantine"))
                .fetch(0, Long.class);
            assertThat(audited).as("no reaper_quarantine audit row names the new holder B (%s), whose label the move was given", idB).doesNotContain(idB);
            // a chunk with no quarantine tag is not moved (the coalesce: a NULL tag must not drop the row from the count)
            long stillInA = d.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT), CHUNKS.COLLECTION_ID.eq(idA), DSL.coalesce(DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, "quarantined_by"), "").ne("engine-reaper"))   // a NULL tag is not moved;
            assertThat(stillInA).as("A's three chunks are not moved on a judgement made against B's manifest").isEqualTo(chunksOfA.size());
            assertThat(pass.moved()).as("the move, given the label X, acts on B (which holds no chunk), not on A").isZero();
        }
    }

    @Timeout(120)
    @Test
    void theMoveWaitsOnTheOriginsRegistryRow() throws Exception {
        String origin = "knowledge__a5mvr" + seq.incrementAndGet() + "__minilm-l6-v2-384__v1";
        registerCollection(origin);
        Future<ReaperRepository.Pass> move;
        try (Connection verb = pg.createConnection("")) {
            verb.setAutoCommit(false);
            DSLContext d = DSL.using(verb, SQLDialect.POSTGRES);
            d.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(origin)).forUpdate().fetch();
            move = pool.submit(() -> move(origin, 60_000));
            assertThat(PgActivityProbe.waitsOnALock(pg, "%key share%catalog_collections%"))
                .as("the move waits on the origin's registry row, read FOR KEY SHARE, held FOR UPDATE by the verb").isTrue();
            assertThat(move.isDone()).as("and has not finished").isFalse();
            verb.rollback();
        }
        move.get(60, TimeUnit.SECONDS);
    }

    /** What ChunkReaper reads from a failed move: the SQLSTATE of the chain, and whether the chain names the sweep gate (a skip as gate_busy, else lock_timeout). */
    private record Failure(String sqlState, boolean namesTheGate) { }

    private Failure failureOf(String origin, int lockMs) {
        try {
            move(origin, lockMs);
        } catch (RuntimeException e) {
            String state = null;
            StringBuilder messages = new StringBuilder();
            Throwable t = e;
            for (int depth = 0; t != null && depth < 32; depth++, t = t.getCause()) {
                if (state == null && t instanceof java.sql.SQLException se && se.getSQLState() != null) state = se.getSQLState();
                if (t.getMessage() != null) messages.append(t.getMessage()).append(' ');
            }
            return new Failure(state, messages.toString().contains("RDR-191 sweep gate"));
        }
        throw new AssertionError("the move was expected to time out on a lock");
    }

    @Timeout(120)
    @Test
    void aRowLockTimeoutIsALockTimeoutNotAGateTimeout() throws Exception {
        String origin = "knowledge__a5mvt" + seq.incrementAndGet() + "__minilm-l6-v2-384__v1";
        registerCollection(origin);
        try (Connection verb = pg.createConnection("")) {
            verb.setAutoCommit(false);
            DSL.using(verb, SQLDialect.POSTGRES).select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(origin)).forUpdate().fetch();
            Failure f = failureOf(origin, 500);
            assertThat(f.sqlState()).as("ChunkReaper skips a 55P03").isEqualTo("55P03");
            assertThat(f.namesTheGate()).as("a row lock names no sweep gate, so ChunkReaper counts it as lock_timeout, not gate_busy").isFalse();
            verb.rollback();
        }
    }

    @Timeout(120)
    @Test
    void aGateTimeoutNamesTheSweepGate() throws Exception {
        String origin = "knowledge__a5mvg" + seq.incrementAndGet() + "__minilm-l6-v2-384__v1";
        registerCollection(origin);
        try (Connection writer = pg.createConnection("")) {
            writer.setAutoCommit(false);
            gateShared(DSL.using(writer, SQLDialect.POSTGRES), origin);
            Failure f = failureOf(origin, 500);
            assertThat(f.sqlState()).as("ChunkReaper skips a 55P03").isEqualTo("55P03");
            assertThat(f.namesTheGate()).as("the gate's timeout carries the RDR-191 sweep gate marker (gate_busy)").isTrue();
            writer.rollback();
        }
    }
}
