// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.datamove.CompletionCheck;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.jooq.nexus.tables.CatalogCollections;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.impl.DSL;

import java.util.Collection;
import java.util.List;
import java.util.Objects;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): how a taxonomy reader names a collection once the name columns are gone, by the id column alone.
 * {@link CollectionKey} renders a name arm until gate 3 latches and takes the name column as an argument, which is a typed reference to a column
 * P4.1 drops; the taxonomy readers (topics, topic_assignments, taxonomy_meta, taxonomy_centroids) use this class instead, so no statement of
 * theirs names a name column and none needs the latch to avoid it. The engine serves collection routes only past the boot floor, which holds
 * gate 3, so every row of these tables carries its id (the P3.1 CHECK: a name is set exactly when the id is) and a label that resolves to no
 * id selects nothing ({@code id = NULL} matches no row, and a row whose id is NULL is no collection).
 *
 * <p><b>Which row a label names.</b> The live registry row first, else the newest tombstone, as {@link CollectionIds#idOf} does, with the
 * lifecycle read by {@link #live}: {@code superseded_by_id} alone once the registry CHECK holds, so the name-side {@code superseded_by}, one of
 * the columns P4.1 drops, is read only before that. A label the request named by id ({@link ExpectedCollectionIds}) is that id.
 */
public final class TaxonomyIdKey {

    private final Gate3 gate3;
    /**
     * True once the live predicate is the column-free one. Remembered because the latch never goes back and a dropped column does not
     * return. It does not rely on the registry CHECK staying: nothing enforces that the CHECK is dropped only with the column, and that is
     * not load-bearing, because every writer dual-writes {@code superseded_by_id} with {@code superseded_by}, so the id column keeps saying
     * what the name column said whether or not the CHECK is still there.
     */
    private volatile boolean columnFree;

    /** {@code gate3} is the install's latch signal ({@code Main}'s one instance), read when the live predicate is chosen. */
    public TaxonomyIdKey(Gate3 gate3) {
        this.gate3 = Objects.requireNonNull(gate3, "gate3");
    }

    /**
     * The registry row {@code c} is live: it names no successor. The column-free form, {@code superseded_by_id IS NULL}, holds when the latch
     * holds and the registry CHECK {@value CompletionCheck#SUPERSEDED_BY_CHECK} is validated (the CHECK makes the id column say what
     * {@code superseded_by} says), or when {@code catalog_collections.superseded_by} is gone. Before either, a tombstone may name its
     * successor by label with {@code superseded_by_id} still NULL, so the form is {@code superseded_by = '' AND superseded_by_id IS NULL}.
     *
     * <p>The name column is found by string on the table alias, never as a typed reference, so this compiles once the jOOQ classes are
     * regenerated without it; the shape is read from the catalog in {@code ctx}'s transaction, not in a static initializer.
     *
     * <p>TODO(nexus-p2m1x.34): replace with CollectionIds.live(c) at the stage B merge.
     *
     * <p>When the regenerated jOOQ class has no {@code superseded_by} field, this caches the column-free form without proving the live
     * database's shape. That is safe only if the column drop and the jOOQ regeneration ship together: a store whose CONTINUE-gated drop was
     * skipped, with an unstamped name-only tombstone (superseded_by set, superseded_by_id NULL), would read that row as live.
     */
    public Condition live(DSLContext ctx, CatalogCollections c) {
        if (!columnFree && !(gate3.holds() && checkValidated(ctx)) && !supersededByAbsent(ctx)) {
            Field<String> supersededBy = c.field("superseded_by", String.class);
            if (supersededBy != null) {
                return supersededBy.eq("").and(c.SUPERSEDED_BY_ID.isNull());
            }
        }
        columnFree = true;
        return c.SUPERSEDED_BY_ID.isNull();
    }

    private static boolean checkValidated(DSLContext ctx) {
        var k = DSL.table(DSL.name("pg_catalog", "pg_constraint")).as("k");
        var cl = DSL.table(DSL.name("pg_catalog", "pg_class")).as("cl");
        var n = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        return ctx.fetchExists(DSL.selectOne().from(k)
            .join(cl).on(DSL.field(DSL.name("cl", "oid")).eq(DSL.field(DSL.name("k", "conrelid"))))
            .join(n).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("cl", "relnamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("cl", "relname"), String.class).eq("catalog_collections"))
            .and(DSL.field(DSL.name("k", "conname"), String.class).eq(CompletionCheck.SUPERSEDED_BY_CHECK))
            .and(DSL.field(DSL.name("k", "convalidated"), Boolean.class).isTrue()));
    }

    private static boolean supersededByAbsent(DSLContext ctx) {
        var a = DSL.table(DSL.name("pg_catalog", "pg_attribute")).as("a");
        var cl = DSL.table(DSL.name("pg_catalog", "pg_class")).as("cl");
        var n = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        return !ctx.fetchExists(DSL.selectOne().from(a)
            .join(cl).on(DSL.field(DSL.name("cl", "oid")).eq(DSL.field(DSL.name("a", "attrelid"))))
            .join(n).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("cl", "relnamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("cl", "relname"), String.class).eq("catalog_collections"))
            .and(DSL.field(DSL.name("a", "attname"), String.class).eq("superseded_by"))
            .and(DSL.field(DSL.name("a", "attisdropped"), Boolean.class).isFalse()));
    }

    /**
     * A scalar subselect giving the registry's {@code collection_id} for {@code (tenant, label)}; NULL for {@code ''}, {@code null} or a label no
     * row holds.
     */
    public Field<Long> idOf(DSLContext ctx, String tenant, String label) {
        Objects.requireNonNull(tenant, "tenant");
        if (label == null || label.isEmpty()) {
            return DSL.castNull(Long.class);
        }
        var c = CATALOG_COLLECTIONS.as("tkid");
        long requested = ExpectedCollectionIds.of(label).orElse(0L);
        if (requested > 0) {
            return DSL.field(DSL.select(c.COLLECTION_ID).from(c).where(c.TENANT_ID.eq(tenant)).and(c.COLLECTION_ID.eq(requested)));
        }
        return DSL.field(DSL.select(c.COLLECTION_ID).from(c).where(c.TENANT_ID.eq(tenant)).and(c.NAME.eq(label))
            .orderBy(DSL.field(live(ctx, c)).desc(), c.COLLECTION_ID.desc()).limit(1));
    }

    /** {@code idColumn} is the id of the collection {@code label} names: the row's collection is {@code label}. Matches nothing for an unresolved label. */
    public Condition eq(DSLContext ctx, String tenant, Field<Long> idColumn, String label) {
        return idColumn.eq(idOf(ctx, tenant, label));
    }

    /** {@code idColumn} is the id of one of the collections {@code labels} name; nothing when none is a collection. */
    public Condition in(DSLContext ctx, String tenant, Field<Long> idColumn, Collection<String> labels) {
        List<String> nonEmpty = labels.stream().filter(l -> l != null && !l.isEmpty()).distinct().toList();
        if (nonEmpty.isEmpty()) {
            return DSL.falseCondition();
        }
        var c = CATALOG_COLLECTIONS.as("tkin");
        // one id per label: live first, then the newest tombstone
        return idColumn.in(DSL.select(c.COLLECTION_ID).distinctOn(c.NAME).from(c)
            .where(c.TENANT_ID.eq(tenant)).and(c.NAME.in(nonEmpty))
            .orderBy(c.NAME, DSL.field(live(ctx, c)).desc(), c.COLLECTION_ID.desc()));
    }

    /** The registry's current label of {@code idColumn}'s collection, NULL for a row with no id: the label a reader returns, never a stored name. */
    public static Field<String> label(String tenant, Field<Long> idColumn) {
        return label(DSL.val(tenant), idColumn);
    }

    /** {@link #label(String, Field)} for a statement over the rows of several tenants: the registry row is the one of the row's own tenant. */
    public static Field<String> label(Field<String> tenantColumn, Field<Long> idColumn) {
        var c = CATALOG_COLLECTIONS.as("tklab");
        return DSL.field(DSL.select(c.NAME).from(c).where(c.TENANT_ID.eq(tenantColumn)).and(c.COLLECTION_ID.eq(idColumn)));
    }
}
