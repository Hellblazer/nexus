// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.jooq.types.DayToSecond;

import java.time.OffsetDateTime;

import static dev.nexus.service.jooq.nexus.Tables.TUPLES;

/**
 * RDR-265 Step 2 (bead nexus-9hs8z.2): the clock restart of a live replace on a template that declares
 * {@code replace_restarts_clock}. {@code TupleRepository.writeReplace} calls it from its live, unclaimed arm only.
 *
 * <p>It sets {@code created_at} to {@code clock_timestamp()} and {@code expires_at} to that same instant plus the
 * write's TTL interval, in one statement that reads the clock once: both columns take the one value, so
 * {@code expires_at - created_at} is the TTL exactly. {@code clock_timestamp()} and not {@code now()}, because
 * {@code now()} is the transaction's start stamp and a reader's {@code since} cursor skips a row whose stamp is
 * earlier than its commit (T2 nexus_rdr/264-research-6, 265-research-76); a stamp taken late in the transaction is
 * the nearest the engine gets to the commit. Retention then runs from the last change, not from the first post.
 *
 * <p>The dead, consumed and expired arms of {@code writeReplace} restart the clock themselves and do not call this.
 * A template without the flag never reaches it: the aspect queue re-enqueues by replace and the announce-path claim
 * orders by {@code created_at}, so restarting the clock there would reorder the queue.
 */
final class ReplaceClockRestart {

    private ReplaceClockRestart() {
    }

    /** Restarts the clock of the row {@code id} of {@code tenant}; {@code ttlInterval} is the write's own TTL. */
    static void apply(DSLContext ctx, String tenant, byte[] id, DayToSecond ttlInterval) {
        Table<?> stamp = DSL.select(DSL.function("clock_timestamp", SQLDataType.TIMESTAMPWITHTIMEZONE).as("ts"))
                .asTable("stamp");
        Field<OffsetDateTime> ts = stamp.field("ts", OffsetDateTime.class);
        ctx.update(TUPLES)
                .set(TUPLES.CREATED_AT, ts)
                .set(TUPLES.EXPIRES_AT, ts.add(ttlInterval))
                .from(stamp)
                .where(TUPLES.ID.eq(id).and(TUPLES.TENANT_ID.eq(tenant)))
                .execute();
    }
}
