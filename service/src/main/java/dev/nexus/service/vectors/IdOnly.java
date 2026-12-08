// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.TenantScope;
import java.util.Collection;
import java.util.List;
import org.jooq.DSLContext;
import org.jooq.Condition;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): the reads of the chunk family select a collection by its id and nothing else. After P4.1 step 2
 * the four chunk-family tables have no name column, so a reader that can still name one fails with 42703; before it, the engine serves no
 * collection route until gate 3 has latched ({@code BootFloor}), so a read that runs is a read over a latched store, and the id arm is the one
 * it takes. This class is that arm, with no name column in its signature: {@link #selector} resolves labels to ids, and {@link #collectionIs} and {@link #collectionIn} are its statement-level predicates with the label resolved
 * through the registry the way the id arm of {@code CollectionSelector.collectionIs} resolves it.
 *
 * <p>A label that resolves to no id selects nothing; <b>a NULL id is no collection</b>, never a fall back to a name (linda 2026-11-20).
 */
public final class IdOnly {

    private static final Field<String> UNUSED_NAME = DSL.inline("", SQLDataType.VARCHAR);

    private IdOnly() {
    }

    /** {@code idCol} is the collection {@code name} resolves to for {@code tenant}: false for an empty label or one the registry does not hold. */
    public static Condition collectionIs(String tenant, Field<Long> idCol, String name) {
        return CollectionSelector.collectionIsById(tenant, idCol, name);
    }

    /** {@code idCol} is one of the collections the {@code names} resolve to; false when none resolves. */
    public static Condition collectionIn(String tenant, Field<Long> idCol, Collection<String> names) {
        return CollectionSelector.collectionInById(tenant, idCol, names);
    }

    /** The labels resolved to registry ids in {@code ctx}: the id path, whatever the gate. */
    public static CollectionSelector selector(DSLContext ctx, String tenant, Collection<String> names) {
        return CollectionSelector.ofIds(ctx, tenant, names);
    }

    /** {@link #selector(DSLContext, String, Collection)} for one label. */
    public static CollectionSelector selector(DSLContext ctx, String tenant, String name) {
        return CollectionSelector.ofIds(ctx, tenant, name == null ? List.<String>of() : List.of(name));
    }

    /** {@link #selector(DSLContext, String, Collection)} in its own tenant transaction. */
    public static CollectionSelector selector(TenantScope scope, String tenant, Collection<String> names) {
        return CollectionSelector.ofIds(scope, tenant, names);
    }

    /** {@link #selector(TenantScope, String, Collection)} for one label. */
    public static CollectionSelector selector(TenantScope scope, String tenant, String name) {
        return CollectionSelector.ofIds(scope, tenant, name == null ? List.<String>of() : List.of(name));
    }

    /** {@code selector}'s collections, by {@code idCol}: false when it resolved none. */
    public static Condition in(CollectionSelector selector, Field<Long> idCol) {
        return selector.in(UNUSED_NAME, idCol);
    }

    /** {@link #in} for the one label of a single-label selector. */
    public static Condition eq(CollectionSelector selector, Field<Long> idCol) {
        return selector.eq(UNUSED_NAME, idCol);
    }
}
