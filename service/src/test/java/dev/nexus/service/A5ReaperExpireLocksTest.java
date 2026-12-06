// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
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
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.function.Function;

/**
 * RDR-229 P4.1 A5, D2 (nexus-p2m1x.35): the reaper's two expiry calls ({@code ReaperRepository#expire} and {@code #expireClientMoved}) name the origin and
 * the quarantine collection by label to a SQL function that reads their registry rows with no lock. They now take the sweep gate and both labels' registry
 * rows {@code FOR KEY SHARE} first (every row of each label, retired ones included, in collection_id order), as the delete and the rename do, so a rename or a
 * retire that is mid-flight on either row finishes before the expiry reads it, and the label the function resolves is the row held.
 *
 * <p>A hand session holds the ORIGIN's registry row {@code FOR UPDATE}, as a rename or a delete of it does. The expiry must wait on that row (seen through
 * {@code pg_stat_activity}, never a sleep) and finish once the row is released. Without the lock it ran straight through.
 */
class A5ReaperExpireLocksTest extends AtomicWriteTestBase {

    private static final String CUTOFF = "2999-01-01T00:00:00Z";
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

    private void expiryWaitsOnTheOriginsRow(Function<String[], Future<?>> call) throws Exception {
        String origin = "knowledge__a5ex" + seq.incrementAndGet() + "__minilm-l6-v2-384__v1";
        String quarantine = "quarantine-" + origin;
        registerCollection(origin);
        registerCollection(quarantine);
        Future<?> expiry;
        try (Connection verb = pg.createConnection("")) {
            verb.setAutoCommit(false);
            DSLContext d = DSL.using(verb, SQLDialect.POSTGRES);
            d.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(origin)).forUpdate().fetch();
            expiry = call.apply(new String[] {quarantine, origin});

            assertThat(PgActivityProbe.waitsOnALock(pg, "%key share%catalog_collections%"))
                .as("the expiry waits on the origin's registry row, read FOR KEY SHARE, held FOR UPDATE by the verb").isTrue();
            assertThat(expiry.isDone()).as("and has not finished").isFalse();
            verb.rollback();
        }
        expiry.get(60, TimeUnit.SECONDS);
    }

    @Timeout(120)
    @Test
    void expireWaitsOnTheOriginsRegistryRow() throws Exception {
        expiryWaitsOnTheOriginsRow(a -> pool.submit(() -> reaper().expire(TENANT, a[0], a[1], CUTOFF, 10, 60_000, 60_000)));
    }

    @Timeout(120)
    @Test
    void expireClientMovedWaitsOnTheOriginsRegistryRow() throws Exception {
        expiryWaitsOnTheOriginsRow(a -> pool.submit(() -> reaper().expireClientMoved(TENANT, a[0], a[1], CUTOFF, 10, 60_000, 60_000)));
    }
}
