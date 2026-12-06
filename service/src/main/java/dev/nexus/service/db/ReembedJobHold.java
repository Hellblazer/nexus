// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.impl.DSL;


import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;

/**
 * Which {@code reembed_jobs} rows hold a collection (RDR-229 P3.5a, bead nexus-p2m1x.23; linda's FK-less ledger rule): the
 * guard a rename or a re-home takes ({@link CatalogRepository#refuseUnderReembedJob}) matches a job end by the row's id, so a
 * job whose source was moved on by a one-row rename still holds it under its new label.
 *
 * <p>Unconditional, not gated on gate 3: every registry row has an id from the start, so an id match is right in both regimes
 * and a label that has no row simply contributes no id. A job end whose collection was deleted holds nothing: the job keeps the
 * id and, from P4.1 (nexus-p2m1x.34, stage B), no label, so there is no label to match it by.
 */
final class ReembedJobHold {

    private ReembedJobHold() {}

    /**
     * The job rows (any state; the caller adds the lock-state filter) one of whose ends is the collection {@code from} or {@code to}.
     * {@code ctx} is unused: the ids are read inside the statement, and the caller's signature stays.
     */
    static Condition holding(DSLContext ctx, String tenant, String from, String to) {
        Field<Long> fromId = CollectionIds.idOf(tenant, from);
        Field<Long> toId = CollectionIds.idOf(tenant, to);
        return REEMBED_JOBS.SOURCE_COLLECTION_ID.in(fromId, toId).or(REEMBED_JOBS.TARGET_COLLECTION_ID.in(fromId, toId));
    }

    /**
     * The name arm for a job whose id twin is not stamped yet: only while the name columns exist (before P4.1's step 4), a job end with no id is
     * held by its stored name. The id arm ({@link #holding}) alone would miss such a job on a store whose stamp has not reached it, and a rename
     * would be let through. The columns are named untyped, as the typed references go with them, and they are probed in the statement's own
     * transaction; once they are gone this is {@code false}.
     */
    static Condition holdingUnstamped(DSLContext ctx, String from, String to) {
        if (!nameColumnsExist(ctx)) {
            return DSL.falseCondition();
        }
        Field<String> sourceName = DSL.field(DSL.name("nexus", "reembed_jobs", "source_collection"), String.class);
        Field<String> targetName = DSL.field(DSL.name("nexus", "reembed_jobs", "target_collection"), String.class);
        return REEMBED_JOBS.SOURCE_COLLECTION_ID.isNull().and(sourceName.in(from, to))
            .or(REEMBED_JOBS.TARGET_COLLECTION_ID.isNull().and(targetName.in(from, to)));
    }

    private static boolean nameColumnsExist(DSLContext ctx) {
        var a = DSL.table(DSL.name("pg_catalog", "pg_attribute")).as("a");
        var c = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var n = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        return ctx.fetchExists(DSL.selectOne().from(a)
            .join(c).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("a", "attrelid"))))
            .join(n).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("c", "relname"), String.class).eq("reembed_jobs"))
            .and(DSL.field(DSL.name("a", "attname"), String.class).eq("source_collection"))
            .and(DSL.field(DSL.name("a", "attisdropped"), Boolean.class).isFalse()));
    }

    /** One job end against ONE collection, the match {@link #holding} makes: the job's stored id is the collection's id. */
    static Condition endIs(Field<Long> idColumn, long id) {
        return idColumn.eq(id);
    }

    /**
     * {@link #endIs(Field, long)} for a caller that still passes the end's name column and the collection's label ({@code CollectionDeleteFence}):
     * neither is rendered, since the job keeps no name after P4.1, so the caller's reference to the column is its own to retire.
     */
    // stage-B compile shim: delete at merge (lifecycle package owns CollectionDeleteFence)
    static Condition endIs(Field<Long> idColumn, Field<String> labelColumn, String tenant, long id, String label) {
        return endIs(idColumn, id);
    }
}
