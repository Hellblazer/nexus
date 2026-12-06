// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.Condition;
import org.jooq.Field;
import org.jooq.impl.DSL;

import java.util.regex.Matcher;
import java.util.regex.Pattern;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): how a ledger table that keeps only a collection id ({@code chash_remap}, {@code reembed_jobs})
 * says which collection a row names. The row holds the registry id and nothing else: a label is the registry's current name of that
 * id, and a collection whose registry row is deleted has no label, so a caller asking by that label reaches none of its rows and a
 * reader of the row shows a stand-in ({@link #shown}) and the gone flag.
 *
 * <p>A ledger row's id has no foreign key to the registry (a row outlives a deleted collection), so the label is a scalar subselect,
 * not a join: it is NULL for an id with no registry row. A retired (tombstone) row keeps its name, so it still labels; it is not
 * live, so {@link #gone} is true for it, as {@code CollectionKey#gone} was.
 */
final class LedgerLabels {

    private LedgerLabels() {}

    /** The registry's name of the row's collection id, NULL when the id has no registry row. */
    static Field<String> label(String tenant, Field<Long> id) {
        var c = CATALOG_COLLECTIONS.as("ledl");
        return DSL.field(DSL.select(c.NAME).from(c).where(c.TENANT_ID.eq(tenant)).and(c.COLLECTION_ID.eq(id)));
    }

    /** True when no LIVE registry row has the id: the collection is deleted, or retired to a tombstone. */
    static Field<Boolean> gone(String tenant, Field<Long> id) {
        var c = CATALOG_COLLECTIONS.as("ledg");
        return DSL.field(DSL.notExists(DSL.selectOne().from(c)
            .where(c.TENANT_ID.eq(tenant)).and(c.COLLECTION_ID.eq(id)).and(c.SUPERSEDED_BY_ID.isNull())));
    }

    /**
     * The row's collection is the one {@code label} names now (the live row first, else the newest tombstone); no row for the label matches nothing.
     * A {@link #shown stand-in} names its id, so a deleted collection's rows are still found by the label a reader showed for them.
     */
    static Condition is(String tenant, Field<Long> id, String label) {
        Long standIn = standInId(label);
        return standIn != null ? id.eq(standIn) : id.eq(CollectionIds.idOf(tenant, label));
    }

    private static final Pattern STAND_IN = Pattern.compile("\\(deleted collection ([0-9]{1,18})\\)");

    /** The id a {@link #shown stand-in} names, or null when {@code label} is not one (a real label never is: it has no space or parenthesis). */
    static Long standInId(String label) {
        if (label == null) {
            return null;
        }
        Matcher m = STAND_IN.matcher(label);
        return m.matches() ? Long.valueOf(m.group(1)) : null;
    }

    /**
     * The label a reader shows for a ledger end: the registry's name of its id, or, for a collection whose registry row is deleted, a stand-in
     * that names the id. The stand-in has a space and parentheses, which no collection label has, so it never equals a real label and never
     * reaches a registry row; it reads well inside a sentence ("another source collection, (deleted collection 7), was re-embedded"), and the
     * reader's id and gone flag are what a client acts on.
     */
    static String shown(String label, Long id) {
        if (label != null) {
            return label;
        }
        return id == null ? "(no collection)" : "(deleted collection " + id + ")";
    }
}
