// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.Condition;
import org.jooq.Field;
import org.jooq.impl.DSL;

import java.util.Optional;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;

/**
 * RDR-229 P4.1 stage B (nexus-p2m1x.34): the reads of a collection that name its id column and nothing else, whatever gate 3 says. The
 * engine meets a store whose name columns are gone (P4.1 steps 2 and 5), and the floor serves no collection route before gate 3 has
 * latched, so a reader that names the name column on any arm is a reader that fails 42703 after the drop. {@link CollectionKey} keeps both
 * arms for the readers P3.5c switched on the latch; these methods are the id arm alone, taking no name column, so a caller cannot name one.
 *
 * <p><b>A NULL id is no collection</b> ({@link CollectionKey}): a label that is {@code ''}, {@code null} or unregistered resolves to NULL,
 * {@code id = NULL} matches nothing, and a row whose id is NULL matches nothing.
 */
final class IdOnlyReads {

    private IdOnlyReads() {
    }

    /** {@code id = registry id of value}: matches nothing for a value no registry row bears. */
    static Condition eq(String tenant, Field<Long> id, String value) {
        return id.eq(CollectionIds.idOf(tenant, value));
    }

    /**
     * The collection's label as an output column: the registry's CURRENT label of the row's id (a one-row rename leaves no stale name
     * to read), NULL for a row with no id or an id no registry row holds. Not aliased: the reader aliases it where a name read is wanted.
     */
    static Field<String> label(String tenant, Field<Long> id) {
        return label(DSL.val(tenant), id);
    }

    /** As {@link #label(String, Field)} for a statement that reads rows of more than one tenant: the registry row is the row's own tenant's. */
    static Field<String> label(Field<String> tenant, Field<Long> id) {
        var c = CATALOG_COLLECTIONS.as("idl");
        return DSL.field(DSL.select(c.NAME).from(c).where(c.TENANT_ID.eq(tenant)).and(c.COLLECTION_ID.eq(id)));
    }

    /**
     * The rows of the collection a write read the registry row of ({@link RequestedCollectionRead}): those that carry its id. With no
     * registry row there is no id to match, and a row filed under a label no registry row holds is not reachable by that label.
     */
    static Condition owned(Optional<CollectionRow> row, Field<Long> id) {
        return row.isEmpty() ? DSL.falseCondition() : id.eq(row.get().collectionId());
    }
}
