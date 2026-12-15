// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.ChunkReaper.Refusal;
import dev.nexus.service.ChunkReaper.Settings;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.LadderRepository;
import dev.nexus.service.db.Rdr192BackfillGate;
import dev.nexus.service.vectors.PgVectorRepository;
import dev.nexus.service.vectors.ReaperRepository;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35): a deadlock victim (40P01) in the reaper's move or expiry is a skip with its own reason, counted on its own and
 * never audited, like a lock timeout. The move and the expiry now take locks in a fixed order (sweep gate, then registry rows), so a 40P01 is not
 * expected; one that comes anyway (another writer's order) must not fall through to the generic {@code reaper_collection_failed} warn with a stack.
 * The repository is the real one with the statement replaced by one that raises the server's own 40P01 shape: a deadlock cannot be made to happen
 * on the move on demand, and the classification is what is under test.
 */
class ChunkReaperDeadlockSkipTest extends AtomicWriteTestBase {

    private static final Clock CLOCK = Clock.fixed(Instant.parse("2026-10-01T12:00:00Z"), ZoneOffset.UTC);

    private PgVectorRepository vectors;
    private LadderRepository ladder;
    private Rdr192BackfillGate gate;

    @BeforeAll
    void wire() {
        vectors = new PgVectorRepository(tenantScope, embedder, embedder);
        ladder = new LadderRepository(tenantScope);
        gate = new Rdr192BackfillGate(ladder, ChunkReaper.emptyTenantProbe(new ReaperRepository(tenantScope)));
    }

    private static org.jooq.exception.DataAccessException deadlock() {
        return new org.jooq.exception.DataAccessException("deadlock detected",
            new java.sql.SQLException("deadlock detected", "40P01"));
    }

    private String openTenant() {
        String t = "dl" + seq.incrementAndGet();
        ladder.record(t, Rdr192BackfillGate.RUNG_NAME, "7.99.0", "");
        return t;
    }

    private String col() {
        return "knowledge__dl" + seq.incrementAndGet() + "__minilm-l6-v2-384__v1";
    }

    private void seed(String tenant, String collection, String seed, Map<String, Object> metadata) throws Exception {
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(ctx, tenant, collection);
            PgContainerHelper.insertChunks(ctx, tenant, collection, List.of(Chash.ofText(collection + "/" + seed).toHex()),
                List.of(seed + " text"), List.of(new float[384]), List.of(metadata));
        }
    }

    private long chunkCount(String tenant, String collection) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(tenant).and(CHUNKS.COLLECTION.eq(collection)));
        }
    }

    @Test
    void aDeadlockVictimInTheMoveIsASkipWithItsOwnReason_notAFailureAndNotARefusal() throws Exception {
        String t = openTenant();
        String c = col();
        seed(t, c, "orphan", Map.of());
        ReaperRepository deadlocking = new ReaperRepository(tenantScope) {
            @Override
            public Pass move(String tenant, String collection, String quarantineCollection, String quarantinedAt, int rowLimit,
                             Duration grace, double floorFraction, int floorMinChunks, int statementTimeoutMs, int lockTimeoutMs) {
                throw deadlock();
            }
        };
        ChunkReaper r = new ChunkReaper(deadlocking, vectors, repo, gate, () -> List.of(t), Settings.defaults(), CLOCK);

        ChunkReaper.CollectionResult cr = r.runOnce(Duration.ZERO).tenant(t).collection(c);

        assertThat(cr.refusal()).isEqualTo(Refusal.DEADLOCK);
        assertThat(cr.error()).as("not a failure: no reaper_collection_failed with a stack").isNull();
        assertThat(r.deadlockTotal()).isEqualTo(1);
        assertThat(r.lockTimeoutTotal()).isZero();
        assertThat(r.gateBusyTotal()).isZero();
        assertThat(r.refusedTotal()).as("routine contention is not a refusal").isZero();
        assertThat(chunkCount(t, c)).as("nothing was moved").isEqualTo(1);
    }

    @Test
    void aDeadlockVictimInTheExpiryIsASkipWithItsOwnReason_notAFailure() throws Exception {
        String t = openTenant();
        String origin = col();
        String q = "quarantine-" + origin;
        String stamp = CLOCK.instant().minus(Duration.ofDays(60)).truncatedTo(java.time.temporal.ChronoUnit.SECONDS).toString();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.insertCollection(DSL.using(su, SQLDialect.POSTGRES), t, origin);
        }
        seed(t, q, "old", Map.of("quarantined_at", stamp, "origin_collection", origin,
            "quarantined_by", "engine-reaper", "reaper_quarantined_at", stamp));
        ReaperRepository deadlocking = new ReaperRepository(tenantScope) {
            @Override
            public Expiry expire(String tenant, String quarantineCollection, String originCollection, String cutoff,
                                 int rowLimit, int statementTimeoutMs, int lockTimeoutMs) {
                throw deadlock();
            }
        };
        ChunkReaper r = new ChunkReaper(deadlocking, vectors, repo, gate, () -> List.of(t), Settings.defaults(), CLOCK);

        ChunkReaper.TenantResult result = r.runOnce(null).tenant(t);

        assertThat(result.expiry(q).refusal()).isEqualTo(Refusal.DEADLOCK);
        assertThat(result.expiry(q).error()).as("not a failure").isNull();
        assertThat(result.errors()).isZero();
        assertThat(result.refused()).as("not a refusal").isZero();
        assertThat(result.skipped()).isEqualTo(1);
        assertThat(r.deadlockTotal()).isEqualTo(1);
        assertThat(r.lockTimeoutTotal()).isZero();
        assertThat(r.refusedTotal()).isZero();
        assertThat(chunkCount(t, q)).as("nothing was deleted").isEqualTo(1);
    }
}
