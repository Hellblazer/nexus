// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;

import org.jooq.Condition;
import org.jooq.Field;
import org.jooq.impl.DSL;

import java.util.Collection;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, package cat2): the catalog repository's reads of a collection by its registry id and nothing else.
 * P4.1 drops the name columns of the content tables and {@code catalog_collections.superseded_by}; a read that still names one fails with 42703
 * the moment its column is gone, so these never name a dropped column, and none takes the {@code Gate3} signal: the boot floor serves no
 * collection route before gate 3 has latched, and the latch implies the id CHECKs hold (design draft section 6, "The Java cut-over").
 *
 * <p>{@link CollectionIdReads} keeps the gated forms its other callers use; a read here that has no caller left there is its owner's to retire.
 */
final class CatalogIdOnly {

    private CatalogIdOnly() {
    }

    /** A registry row is live: it names no successor ({@link RegistryLive}: the id alone from the latch, the two columns before it). */
    static Condition live() {
        return RegistryLive.ofRegistry();
    }

    /**
     * {@code idCol IN (the registry id of each label)}, the one row per label that {@link CollectionIdReads#is} resolves (the live row, else the
     * newest tombstone). An empty list matches nothing.
     */
    static Condition idIn(String tenant, Field<Long> idCol, Collection<String> labels) {
        var c = CATALOG_COLLECTIONS.as("cio");
        return idCol.in(DSL.select(c.COLLECTION_ID).distinctOn(c.NAME).from(c)
            .where(c.TENANT_ID.eq(tenant).and(c.NAME.in(labels)))
            .orderBy(c.NAME.asc(), DSL.when(c.SUPERSEDED_BY_ID.isNull(), DSL.inline(1)).otherwise(DSL.inline(0)).desc(), c.COLLECTION_ID.desc()));
    }

    /** The label a stored row shows: the registry's current name of its id ({@code ''} for no id). */
    static Field<String> labelOf(Field<String> tenantCol, Field<Long> idCol) {
        var c = CATALOG_COLLECTIONS.as("cil");
        return DSL.coalesce(DSL.field(DSL.select(c.NAME).from(c)
            .where(c.TENANT_ID.eq(tenantCol).and(c.COLLECTION_ID.eq(idCol)))), DSL.inline(""));
    }

    /**
     * What {@code superseded_by} says on the wire for a registry row ({@link CollectionIdReads#successor}'s meaning, from the id alone): {@code ''}
     * for a live row; {@link CollectionIdReads#NO_SUCCESSOR_LABEL} for a tombstone that names no live successor (its own id, or an id no row holds);
     * else the successor's current label. The marker is inlined, as a literal of {@link CollectionIdReads#NO_SUCCESSOR_LABEL}, not bound: {@link CollectionIdReads#successor} renders this form or the column
     * by the database's state, and the two must bind alike.
     */
    static Field<String> successor() {
        var t = CATALOG_COLLECTIONS;
        var c = CATALOG_COLLECTIONS.as("cis");
        return DSL.when(t.SUPERSEDED_BY_ID.isNull(), DSL.inline(""))
            .when(t.SUPERSEDED_BY_ID.eq(t.COLLECTION_ID), DSL.inline("retired_no_successor"))
            .otherwise(DSL.coalesce(DSL.field(DSL.select(c.NAME).from(c)
                .where(c.TENANT_ID.eq(t.TENANT_ID).and(c.COLLECTION_ID.eq(t.SUPERSEDED_BY_ID)))), DSL.inline("retired_no_successor")));
    }
}
