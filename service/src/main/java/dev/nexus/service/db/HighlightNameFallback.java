// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Table;
import org.jooq.impl.DSL;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): a highlight with no collection has no id for the W-B trigger
 * ({@code trg_document_highlights_name_from_id}) to fill the name from, and {@code document_highlights.collection} is NOT NULL (hygiene-001) until
 * P4.1 step 4 drops it. While the column exists the writer therefore names such a row's collection {@code ''} itself, a constant, which the
 * name/id CHECK {@code (NULLIF(collection, '') IS NULL) = (collection_id IS NULL)} accepts with a NULL id. The column is named untyped, so no
 * generated constant refers to a column the drop removes, and only when the catalog still has it, so the statement is the id alone after the drop.
 */
final class HighlightNameFallback {

    /** The name column, untyped: the generated table has no such field once it is regenerated after the drop. */
    static final Field<String> NAME = DSL.field(DSL.name("collection"), String.class);

    private HighlightNameFallback() { /* static */ }

    /** Whether {@code nexus.document_highlights} still has its name column: a live (not dropped) attribute, read from the catalog on each call. */
    static boolean nameColumnExists(DSLContext ctx) {
        Table<?> a = DSL.table(DSL.name("pg_catalog", "pg_attribute")).as("a");
        Table<?> c = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        Table<?> n = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        return ctx.fetchExists(ctx.selectOne().from(a)
            .join(c).on(DSL.field(DSL.name("a", "attrelid"), Long.class).eq(DSL.field(DSL.name("c", "oid"), Long.class)))
            .join(n).on(DSL.field(DSL.name("c", "relnamespace"), Long.class).eq(DSL.field(DSL.name("n", "oid"), Long.class)))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("c", "relname"), String.class).eq("document_highlights"))
            .and(DSL.field(DSL.name("a", "attname"), String.class).eq("collection"))
            .and(DSL.field(DSL.name("a", "attnum"), Integer.class).gt(0))
            .and(DSL.field(DSL.name("a", "attisdropped"), Boolean.class).isFalse()));
    }
}
