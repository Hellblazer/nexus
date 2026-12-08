// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.datamove.CompletionCheck;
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
 * lifecycle read by {@link #live}: {@link RegistryLive}'s form, so the name-side {@code superseded_by}, one of the columns P4.1 drops, is read only
 * before the latch. A label the request named by id ({@link ExpectedCollectionIds}) is that id.
 */
public final class TaxonomyIdKey {

    /**
     * The registry row {@code c} is live: it names no successor, by {@link RegistryLive}, the one definition (the id alone once the latch row is there
     * and the registry CHECK {@value CompletionCheck#SUPERSEDED_BY_CHECK} is validated, or {@code catalog_collections.superseded_by} is gone;
     * {@code superseded_by = '' AND superseded_by_id IS NULL} before, so an unstamped tombstone never reads live). The form is chosen when the
     * statement renders, against the database it runs on.
     */
    public static Condition live(CatalogCollections c) {
        return RegistryLive.of(c);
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
            .orderBy(DSL.field(live(c)).desc(), c.COLLECTION_ID.desc()).limit(1));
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
            .orderBy(c.NAME, DSL.field(live(c)).desc(), c.COLLECTION_ID.desc()));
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
