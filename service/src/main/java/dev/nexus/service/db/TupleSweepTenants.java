// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;

import javax.sql.DataSource;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.List;

import static dev.nexus.service.jooq.nexus.Tables.TUPLE_TENANTS;

/**
 * The tuple sweep's view of {@code nexus.tuple_tenants} (RDR-205 Phase 1 Step 5, bead nexus-em75s.5): which
 * tenants to visit, in what order, and when each was last swept clean.
 *
 * <p>Both operations borrow their own connection and are safe to run again, so a lost connection is retried
 * (nexus-lyfv5): one reads, the other sets a timestamp to the value it was given. Neither goes through
 * {@link TenantScope}: {@code tuple_tenants} carries no RLS (it names tenants but holds no tenant-owned data),
 * and the list is read before any tenant is chosen.
 */
public final class TupleSweepTenants {

    /** One {@code nexus.tuple_tenants} row's sweep-order key. */
    public record Cursor(String tenantId, OffsetDateTime lastSweptAt) {
    }

    private TupleSweepTenants() {
    }

    /**
     * Every tenant, least recently swept first ({@code last_swept_at} ASC NULLS FIRST, a never-swept tenant before
     * any swept one), {@code tenant_id} as the tie-break (RDR-205 §Technical Design "Sweep").
     *
     * @param statementTimeout bounds this statement too: bounding the writes of a sweep cycle but not its
     *                         enumeration would leave the cycle unbounded
     */
    public static List<Cursor> list(DataSource dataSource, Duration statementTimeout) {
        return LostConnectionRetry.repeatable(dataSource, "tuple_sweep_tenants",
            () -> DSL.using(dataSource, SQLDialect.POSTGRES).transactionResult(cfg -> {
                DSLContext tx = DSL.using(cfg);
                SweepBounds.applyStatementTimeout(tx, statementTimeout);
                return tx.select(TUPLE_TENANTS.TENANT_ID, TUPLE_TENANTS.LAST_SWEPT_AT)
                    .from(TUPLE_TENANTS)
                    .orderBy(TUPLE_TENANTS.LAST_SWEPT_AT.asc().nullsFirst(), TUPLE_TENANTS.TENANT_ID.asc())
                    .fetch(r -> new Cursor(r.get(TUPLE_TENANTS.TENANT_ID), r.get(TUPLE_TENANTS.LAST_SWEPT_AT)));
            }));
    }

    /**
     * Set {@code last_swept_at = now} for a tenant whose sweep finished cleanly. A tenant whose sweep was cut
     * short keeps its old stamp (RDR-205 §Technical Design "Sweep"), so this is not called for it.
     */
    public static void stampSwept(DataSource dataSource, String tenant, OffsetDateTime now, Duration statementTimeout) {
        LostConnectionRetry.repeatable(dataSource, "tuple_sweep_stamp",
            () -> DSL.using(dataSource, SQLDialect.POSTGRES).transactionResult(cfg -> {
                DSLContext tx = DSL.using(cfg);
                SweepBounds.applyStatementTimeout(tx, statementTimeout);
                return tx.update(TUPLE_TENANTS)
                    .set(TUPLE_TENANTS.LAST_SWEPT_AT, now)
                    .where(TUPLE_TENANTS.TENANT_ID.eq(tenant))
                    .execute();
            }));
    }
}
