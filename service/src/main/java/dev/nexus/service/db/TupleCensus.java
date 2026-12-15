// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.db.TupleRepository.SubspaceCensus;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.impl.DSL;

import java.time.OffsetDateTime;

import static dev.nexus.service.db.TupleRepository.CLAIM_STATE_CLAIMED;
import static dev.nexus.service.db.TupleRepository.CLAIM_STATE_DEAD;
import static dev.nexus.service.jooq.nexus.Tables.TUPLES;

/**
 * The per-subspace census of one subspace and the two row conditions it shares with {@link
 * TupleRepository#subspaceCensusQuery}, moved out of {@link TupleRepository} unchanged (RDR-265 Step 1, bead
 * nexus-9hs8z.1) so that file, which sits at its size pin, has room for the replace-clock branch Step 2 adds. Static
 * and stateless: the tenant scope and the template check stay in {@link TupleRepository#subspaceStats}.
 */
final class TupleCensus {

    private TupleCensus() {
    }

    /**
     * total counts LIVE rows only (available+claimed+dead); the two timestamps span
     * ALL rows including expired/consumed (the census needs the newest write, not the
     * newest live row) — RDR-205 §Technical Design "Operations".
     *
     * <p>nexus-5r2sc.2.1 (RDR-235 E1), decision: {@code available} does NOT subtract rows hidden by
     * {@code available_at}. A delayed or retry-pending task counts as available (gate observation O5
     * of RDR-235), so depth and the drain test stay conservative: a queue holding only retries that
     * have not come due is not reported empty. {@link TupleRepository#subspaceListPage}'s GROUP BY counts the same
     * way; the two are kept in step.
     */
    static SubspaceCensus computeCensus(DSLContext ctx, String tenant, String subspace) {
        Field<OffsetDateTime> now = DSL.currentOffsetDateTime();
        Condition live = TUPLES.CONSUMED_AT.isNull().and(TUPLES.EXPIRES_AT.gt(now));

        var rec = ctx.select(
                        DSL.count().filterWhere(live.and(TUPLES.CLAIM_STATE.isNull())).cast(Long.class),
                        DSL.count().filterWhere(live.and(TUPLES.CLAIM_STATE.eq(CLAIM_STATE_CLAIMED))).cast(Long.class),
                        DSL.count().filterWhere(live.and(TUPLES.CLAIM_STATE.eq(CLAIM_STATE_DEAD))).cast(Long.class),
                        DSL.count().filterWhere(TUPLES.CONSUMED_AT.isNotNull()).cast(Long.class),
                        DSL.count().filterWhere(TUPLES.CONSUMED_AT.isNull().and(TUPLES.EXPIRES_AT.le(now)))
                                .cast(Long.class),
                        DSL.min(TUPLES.CREATED_AT),
                        DSL.max(TUPLES.CREATED_AT),
                        DSL.count().filterWhere(live.and(TUPLES.CLAIM_STATE.eq(CLAIM_STATE_CLAIMED))
                                .and(TUPLES.LEASE_UNTIL.lt(now))).cast(Long.class),
                        DSL.count().filterWhere(delayedCond(live, now)).cast(Long.class),
                        DSL.min(TUPLES.CREATED_AT).filterWhere(claimableCond(live, now)))
                .from(TUPLES)
                .where(TUPLES.TENANT_ID.eq(tenant).and(TUPLES.SUBSPACE.eq(subspace)))
                .fetchOne();

        long available = rec.value1();
        long claimed = rec.value2();
        long dead = rec.value3();
        long consumed = rec.value4();
        long expiredUnpurged = rec.value5();
        OffsetDateTime oldest = rec.value6();
        OffsetDateTime newest = rec.value7();
        long lapsed = rec.value8();
        long delayed = rec.value9();
        OffsetDateTime oldestClaimable = rec.value10();
        return new SubspaceCensus(subspace, available + claimed + dead, available, claimed, dead,
                consumed, expiredUnpurged, oldest, newest, lapsed, delayed, oldestClaimable);
    }

    /**
     * nexus-p909o (RDR-235): a live unclaimed row whose {@code available_at} is still ahead of the
     * database clock. It is a SUBSET of {@code available} (which keeps counting it), so a reader can
     * tell a task waiting out a retry from one a worker could claim now.
     */
    static Condition delayedCond(Condition live, Field<OffsetDateTime> now) {
        return live.and(TUPLES.CLAIM_STATE.isNull()).and(TUPLES.AVAILABLE_AT.gt(now));
    }

    /**
     * nexus-p909o: a live unclaimed row a claim could take now ({@code available_at} NULL or reached).
     * {@code available} minus {@code delayed} counts these; the census reports the oldest one's
     * {@code created_at}, the age a stalled consumer shows.
     */
    static Condition claimableCond(Condition live, Field<OffsetDateTime> now) {
        return live.and(TUPLES.CLAIM_STATE.isNull())
                .and(TUPLES.AVAILABLE_AT.isNull().or(TUPLES.AVAILABLE_AT.le(now)));
    }
}
