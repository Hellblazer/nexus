// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Record1;
import org.jooq.Select;
import org.jooq.SelectJoinStep;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;

/**
 * RDR-229 P4.0 (nexus-p2m1x.34, Sam 2026-12-05, ask {@code rdr229-p40-one-role}, option 2): whether a table holds no row, proved from its storage and not
 * from a read. A table whose heap has no block ({@code pg_relation_size(rel, 'main') = 0}, summed over its partition tree) has never held a tuple since it
 * was created or truncated: a tuple, live, dead or in flight, occupies a block. The proof reads no row, so row-level security cannot narrow it, which is the
 * point: where the migrating role is {@code nexus_svc} itself (the one-role posture) no owner-read policy exists, and under FORCE row-level security neither
 * an {@code EXISTS} read nor a SECURITY DEFINER function owned by the same role sees another tenant's rows. The proof needs no table privilege and creates
 * nothing (no function, policy or changeset).
 *
 * <p><b>Conservative.</b> A table whose rows were all deleted and not yet vacuumed still has blocks and reads {@link Proof#HAS_PAGES}; so does a table with
 * a single row in one leaf of a partition tree (the parent's own heap is always empty, so the tree is summed). {@link Proof#HAS_PAGES} says the heap has
 * blocks, not that a row is live. A table or schema that is not there, and anything that is not an ordinary or partitioned table (a view has no heap),
 * is {@link Proof#UNKNOWN}, never {@link Proof#EMPTY}.
 *
 * <p>The tree is walked through {@code pg_inherits}, {@value #MAX_DEPTH} levels deep (a chunks tree is root, model partition, tenant leaf); a deeper tree is
 * {@link Proof#UNKNOWN}.
 */
final class StorageProof {

    private StorageProof() { /* static */ }

    /** What the storage of a table says about its rows. */
    enum Proof { EMPTY, HAS_PAGES, UNKNOWN }

    private static final Table<?> CLASS = DSL.table(DSL.name("pg_catalog", "pg_class"));
    private static final Table<?> NAMESPACE = DSL.table(DSL.name("pg_catalog", "pg_namespace"));
    private static final Table<?> INHERITS = DSL.table(DSL.name("pg_catalog", "pg_inherits"));

    /** The deepest partition level below the root the proof reads; the chunks tree uses two. */
    private static final int MAX_DEPTH = 4;

    private static Field<Object> col(String alias, String column) {
        return DSL.field(DSL.name(alias, column));
    }

    private static Field<String> text(String alias, String column) {
        return DSL.field(DSL.name(alias, column), String.class);
    }

    /**
     * The proof for {@code schema.table}, on any session (the answer does not depend on the role's row visibility).
     *
     * @return {@link Proof#EMPTY} when the root is a table and no relation of its tree has a block; {@link Proof#HAS_PAGES} when one has;
     *         {@link Proof#UNKNOWN} when the root is not there or not a table, or its tree is deeper than the proof reads
     */
    static Proof of(DSLContext ctx, String schema, String table) {
        return of(ctx, schema, table, MAX_DEPTH);
    }

    /**
     * As {@link #of(DSLContext, String, String)}, reading at most {@code maxDepth} partition levels below the root; a tree with a level below that is
     * {@link Proof#UNKNOWN}, never {@link Proof#EMPTY}. (The walk's SQL function, {@code nexus.data_move_complete_on_empty}, recurses with no bound: the
     * two agree wherever this answers, and this one declines a tree it cannot read to the end.)
     */
    static Proof of(DSLContext ctx, String schema, String table, int maxDepth) {
        var root = CLASS.as("root");
        var rn = NAMESPACE.as("rn");
        Condition rootIsThere = text("rn", "nspname").eq(schema).and(text("root", "relname").eq(table))
            .and(DSL.field(DSL.name("root", "relkind"), String.class).in(DSL.inline("r"), DSL.inline("p")));
        var rootJoin = DSL.selectOne().from(root).join(rn).on(col("rn", "oid").eq(col("root", "relnamespace")));
        if (!ctx.fetchExists(rootJoin.where(rootIsThere))) {
            return Proof.UNKNOWN;
        }
        if (ctx.fetchExists(DSL.selectOne().from(root).join(rn).on(col("rn", "oid").eq(col("root", "relnamespace")))
                .where(rootIsThere).and(DSL.exists(chain(maxDepth + 1, null))))) {
            return Proof.UNKNOWN;
        }
        var rel = CLASS.as("rel");
        Field<Long> size = DSL.function("pg_relation_size", SQLDataType.BIGINT, col("rel", "oid"), DSL.val("main"));
        Condition inTree = col("rel", "oid").eq(col("root", "oid"));
        for (int d = 1; d <= maxDepth; d++) {
            inTree = inTree.or(DSL.exists(chain(d, col("rel", "oid"))));
        }
        boolean pages = ctx.fetchExists(DSL.selectOne().from(root)
            .join(rn).on(col("rn", "oid").eq(col("root", "relnamespace")))
            .join(rel).on(inTree)
            .where(rootIsThere).and(size.gt(0L)));
        return pages ? Proof.HAS_PAGES : Proof.EMPTY;
    }

    /**
     * A chain of {@code depth} pg_inherits rows from {@code root} down; with a {@code leaf} field, the chain ends at that relation (it is exactly
     * {@code depth} levels under the root), without one it asks only whether such a chain exists.
     */
    private static Select<Record1<Integer>> chain(int depth, Field<Object> leaf) {
        SelectJoinStep<Record1<Integer>> sel = DSL.selectOne().from(INHERITS.as("h1"));
        Condition cond = col("h1", "inhparent").eq(col("root", "oid"));
        for (int i = 2; i <= depth; i++) {
            sel = sel.crossJoin(INHERITS.as("h" + i));
            cond = cond.and(col("h" + i, "inhparent").eq(col("h" + (i - 1), "inhrelid")));
        }
        if (leaf != null) {
            cond = cond.and(col("h" + depth, "inhrelid").eq(leaf));
        }
        return sel.where(cond);
    }
}
