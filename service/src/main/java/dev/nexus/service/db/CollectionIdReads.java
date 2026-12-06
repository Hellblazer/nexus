// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;

import dev.nexus.service.datamove.Gate3;
import org.jooq.Condition;
import org.jooq.Field;
import org.jooq.impl.DSL;

import java.util.Collection;

/**
 * RDR-229 P3.5c (nexus-p2m1x.25), item 6, "Readers during the stamp": the one way the catalog readers filter, join and select on a
 * collection once gate 3 has latched on the install.
 *
 * <p><b>The rule.</b> Every method takes the {@link Gate3} and reads {@link Gate3#holds()} when it builds the clause, never caching
 * it. While gate 3 does not hold the clause is the name clause the reader always had. From gate 3 every row carries its id, so the
 * clause is the id's: a caller's collection <em>label</em> (the registry's {@code name}, which is what a route, a client or a
 * rename hands in) resolves to {@code collection_id} through the registry, and the other tables are read by that id. A rename
 * rewrites the registry row alone (P3.7), so a row whose own name column still holds the old label is found by the new one.
 *
 * <p><b>A NULL id is no collection</b> (linda 2026-11-20). An empty or null label, and a label the registry does not hold,
 * resolve to NULL, and {@code id = NULL} matches nothing; the id path never falls back to a {@code ''} name. A row whose id is NULL
 * (its name column held {@code ''}) keeps no label either: {@link #labelOf} gives {@code ''} for it, as the name column did.
 *
 * <p><b>Which registry row a label names.</b> The live one ({@code superseded_by_id IS NULL}) when the label has one, else the
 * newest tombstone that holds it ({@code ORDER BY (superseded_by_id IS NOT NULL), collection_id DESC}). After P3.6's live-label
 * index a label may be held by a tombstone beside a live row; the reader of that label means the live collection.
 * {@link #is} and {@link #in} agree on that one row per label.
 *
 * <p><b>Id-only (RDR-229 P4.0 stage B, nexus-p2m1x.34).</b> The name arms are gone: every reader of these helpers sees the id clause whether or not
 * the {@link Gate3} holds, because the boot floor serves no collection route until gate 3 has latched, and P4.1 drops the name columns and
 * {@code superseded_by} these arms read (a statement naming a dropped column fails 42703, a typed reference fails to compile once the classes
 * are regenerated). The overloads that still take a {@link Gate3} and a name field exist for callers outside this class; they ignore both and
 * are removed with the last such caller.
 *
 * <p><b>The gate is the latched, monotone value</b> (linda 2026-11-23): once it holds on an install it never returns to false, so
 * a clause built from it does not have to survive a return to the names. It is still read on every call, never cached here, so
 * the switch needs no restart.
 */
public final class CollectionIdReads {

    private CollectionIdReads() {
    }

    /**
     * A scalar subselect giving the registry id of {@code label} in {@code tenant}: the live row's, else the newest tombstone's; NULL
     * for {@code ''}, {@code null} or a label with no row. Uncorrelated, so the planner runs it once.
     */
    static Field<Long> idOfLabel(String tenant, String label) {
        // CollectionIds.idOf is the one resolver of a label to an id in a statement: for a label the request named by id (P3.5a's
        // ExpectedCollectionIds) it matches THAT id and the label together, so a write under an id-addressed request never lands on
        // whichever row holds the label now (RDR-229 P3.5c, I7); otherwise it is the live row's id, else the newest tombstone's.
        return CollectionIds.idOf(tenant, label);
    }

    /** The order that picks one registry row of a label: the live one, else the newest tombstone (use with {@code limit(1)}). */
    static java.util.List<org.jooq.OrderField<?>> liveFirst() {
        return java.util.List.copyOf(CollectionRegistry.labelResolutionOrder());   // the one definition (P3.5a); the alias form below mirrors it
    }

    /** {@link #liveFirst()} over an alias of the registry ({@link CollectionRegistry#labelResolutionOrder()} cannot take one; the two are the same order). Live means not superseded ({@code superseded_by_id IS NULL}), not {@code lifecycle_state}. */
    static java.util.List<org.jooq.OrderField<?>> liveFirst(dev.nexus.service.jooq.nexus.tables.CatalogCollections t) {
        // every constant inline: a statement that uses this in a jOOQ batch template (CatalogIdStamps.keep inside CatalogMoves.rewrite's batch) must
        // carry no bind value of its own, or the batch's bind() leaves the template's parameters unset ("No value specified for parameter 4")
        return java.util.List.of(DSL.when(t.SUPERSEDED_BY_ID.isNull(), DSL.inline(1)).otherwise(DSL.inline(0)).desc(),
            t.COLLECTION_ID.desc());
    }

    /** {@code idCol = <the registry id of label>}: the live row's, else the newest tombstone's. */
    static Condition is(String tenant, Field<Long> idCol, String label) {
        return idCol.eq(idOfLabel(tenant, label));
    }

    /** {@link #is(String, Field, String)}; the gate and the name field are not read (see the class note). */
    static Condition is(Gate3 gate3, String tenant, Field<String> nameCol, Field<Long> idCol, String label) {
        return is(tenant, idCol, label);
    }

    /**
     * {@code idCol IN (the registry id of each label)}, the one row per label that {@link #is(String, Field, String)} resolves. An empty list
     * matches nothing.
     */
    static Condition in(String tenant, Field<Long> idCol, Collection<String> labels) {
        var c = CATALOG_COLLECTIONS.as("cir");
        var order = new java.util.ArrayList<org.jooq.OrderField<?>>();
        order.add(c.NAME.asc());
        order.addAll(liveFirst(c));
        return idCol.in(DSL.select(c.COLLECTION_ID).distinctOn(c.NAME).from(c)
            .where(c.TENANT_ID.eq(tenant).and(c.NAME.in(labels)))
            .orderBy(order));
    }

    /** {@link #in(String, Field, Collection)}; the gate and the name field are not read (see the class note). */
    static Condition in(Gate3 gate3, String tenant, Field<String> nameCol, Field<Long> idCol, Collection<String> labels) {
        return in(tenant, idCol, labels);
    }

    /** The label a stored row shows: the registry's current name of its id ({@code ''} for no id). */
    static Field<String> labelOf(Field<String> tenantCol, Field<Long> idCol) {
        var c = CATALOG_COLLECTIONS.as("cil");
        return DSL.coalesce(DSL.field(DSL.select(c.NAME).from(c)
            .where(c.TENANT_ID.eq(tenantCol).and(c.COLLECTION_ID.eq(idCol)))), DSL.inline(""));
    }

    /** {@link #labelOf(Field, Field)}; the gate and the name field are not read (see the class note). */
    static Field<String> labelOf(Gate3 gate3, Field<String> tenantCol, Field<String> nameCol, Field<Long> idCol) {
        return labelOf(tenantCol, idCol);
    }

    /** Two tables name the same collection: {@code a.id = b.id}. */
    static Condition same(Field<Long> idA, Field<Long> idB) {
        return idA.eq(idB);
    }

    /** {@link #same(Field, Field)}; the gate and the name fields are not read (see the class note). */
    static Condition same(Gate3 gate3, Field<String> nameA, Field<Long> idA, Field<String> nameB, Field<Long> idB) {
        return same(idA, idB);
    }

    /**
     * A registry row is live: {@code superseded_by_id IS NULL}. Exact while the registry CHECK {@code (superseded_by = '') = (superseded_by_id IS NULL)}
     * is VALID, which gate 3's latch implies (the validation changeset of P4.1's step 0); a retired tombstone with no successor carries its own id,
     * so it is not live either.
     */
    static Condition live(Field<Long> supersededById) {
        return supersededById.isNull();
    }

    /** {@link #live(Field)}; the gate and the {@code superseded_by} field are not read (see the class note). */
    static Condition live(Gate3 gate3, Field<String> supersededBy, Field<Long> supersededById) {
        return live(supersededById);
    }

    /** A registry row is a tombstone: the negation of {@link #live}. */
    static Condition tombstoned(Field<Long> supersededById) {
        return supersededById.isNotNull();
    }

    /** {@link #tombstoned(Field)}; the gate and the {@code superseded_by} field are not read (see the class note). */
    static Condition tombstoned(Gate3 gate3, Field<String> supersededBy, Field<Long> supersededById) {
        return tombstoned(supersededById);
    }

    /**
     * What {@code superseded_by} says on the wire for a retired row that names no live successor (RDR-229 P4.1, linda's Q4 ruling of
     * 2026-12-05, board ask rdr229-p41-no-successor-label). A fixed marker, not a label: P4.1 drops the stored label text, and the text
     * of a tombstone whose successor was deleted was a dead successor's label, which a later registration may take. It is NON-EMPTY, so
     * every released reader of {@code superseded_by} ("a row that names a successor is not live") still reads the row as not live; it is
     * a printed text that changes (a released client prints it where it printed the dead label).
     */
    public static final String NO_SUCCESSOR_LABEL = "retired_no_successor";

    /**
     * The {@code superseded_by} a registry row shows on the wire (RDR-229 P4.1 A8, nexus-p2m1x.35; Q4). Derived from {@code superseded_by_id}
     * alone: the successor's CURRENT label for a tombstone whose successor row exists; {@link #NO_SUCCESSOR_LABEL} for a tombstone that
     * names no live successor (its {@code superseded_by_id} is its own {@code collection_id}, or names no row); {@code ''} for a row with no
     * {@code superseded_by_id} (a live row). A row that has the id and a stale text shows the label of the id, never the text.
     */
    public static Field<String> successor(Gate3 gate3) {
        return successor();
    }

    /** {@link #successor(Gate3)} without the gate: the registry row's derived {@code superseded_by} text, read from its id alone. */
    public static Field<String> successor() {
        var t = CATALOG_COLLECTIONS;
        var c = CATALOG_COLLECTIONS.as("cis");
        return DSL.when(t.SUPERSEDED_BY_ID.isNull(), DSL.inline(""))
            .when(t.SUPERSEDED_BY_ID.eq(t.COLLECTION_ID), DSL.val(NO_SUCCESSOR_LABEL))
            .otherwise(DSL.coalesce(DSL.field(DSL.select(c.NAME).from(c)
                .where(c.TENANT_ID.eq(t.TENANT_ID).and(c.COLLECTION_ID.eq(t.SUPERSEDED_BY_ID)))), DSL.val(NO_SUCCESSOR_LABEL)));
    }

    /**
     * Whether {@code catalog_collections.superseded_by} exists on this install (P4.1 step 5 drops it): one {@code pg_attribute} read, no table scan.
     * A statement may name the column only when this is true; it is read per call, because the column can go while the engine runs.
     */
    static boolean supersededByPresent(org.jooq.DSLContext ctx) {
        var a = DSL.table(DSL.name("pg_catalog", "pg_attribute")).as("a");
        return ctx.fetchExists(DSL.selectOne().from(a)
            .where(DSL.field(DSL.name("a", "attrelid")).eq(DSL.function("to_regclass", Object.class, DSL.val("nexus.catalog_collections"))))
            .and(DSL.field(DSL.name("a", "attname"), String.class).eq("superseded_by"))
            .and(DSL.field(DSL.name("a", "attisdropped"), Boolean.class).isFalse()));
    }

    /**
     * The P4.0 stage B latch rule (nexus-p2m1x.34) for a read that tells a live row from a tombstone, or shows a tombstone's successor, on a
     * path a worker reaches before the latch (the boot floor is HTTP-only): {@code superseded_by_id} alone when {@code superseded_by} is gone, or when
     * the gate 3 latch row exists AND {@code catalog_collections_superseded_by_id_check} is VALID (then the two columns agree on every row). Otherwise
     * false: the caller reads both columns, because an unstamped tombstone (text set, id NULL) would read as live by the id alone.
     */
    static boolean supersededByIdOnly(org.jooq.DSLContext ctx) {
        if (!supersededByPresent(ctx)) {
            return true;
        }
        var k = DSL.table(DSL.name("pg_catalog", "pg_constraint")).as("k");
        Boolean valid = ctx.select(DSL.field(DSL.name("k", "convalidated"), Boolean.class)).from(k)
            .where(DSL.field(DSL.name("k", "conrelid")).eq(DSL.function("to_regclass", Object.class, DSL.val("nexus.catalog_collections"))))
            .and(DSL.field(DSL.name("k", "conname"), String.class).eq(dev.nexus.service.datamove.CompletionCheck.SUPERSEDED_BY_CHECK))
            .fetchOne(DSL.field(DSL.name("k", "convalidated"), Boolean.class));
        return Boolean.TRUE.equals(valid)
            && dev.nexus.service.datamove.CompletionCheck.readLatch(ctx, dev.nexus.service.datamove.CompletionCheck.GATE3).isPresent();
    }

    /**
     * The conflict-target predicate of the registry's label upserts (G15, linda 2026-11-23): {@code ON CONFLICT (tenant_id, name)
     * WHERE superseded_by = '' AND superseded_by_id IS NULL} infers the live-label partial unique index (catalog-053-1, and
     * P4.1's re-creation over {@code superseded_by_id IS NULL}), so a label held only by a tombstone does not conflict: the write
     * inserts a new live row. The {@code ''} is inlined, not bound: PostgreSQL proves the index predicate from this one at parse
     * time and cannot do it through a parameter. Until P4.1 drops the name primary key, that key is an arbiter beside it, and a
     * tombstone's label still conflicts there.
     */
    static Condition liveLabelConflict() {
        return CATALOG_COLLECTIONS.SUPERSEDED_BY.eq(DSL.inline("")).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull());
    }

    /**
     * A history table's rows of the collection {@code label} ({@code relevance_log}, {@code search_telemetry}, {@code hook_failures},
     * {@code gc_audit}): their id column is nullable and no stamp fills it on an old row (p31-checks kind HISTORY). Before gate 3 the
     * name column. From gate 3 (linda's history ruling): the row's id; and a row whose collection is gone (an id no live registry row
     * holds, its name the label) so a deleted collection's audit trail still lists by its name. A NULL id never resolves to a
     * collection: those rows are {@link #historyPreId}'s. An empty or null label matches nothing.
     */
    static Condition historyIs(Gate3 gate3, String tenant, Field<String> nameCol, Field<Long> idCol, String label) {
        if (!gate3.holds()) {
            return nameCol.eq(label);
        }
        if (label == null || label.isEmpty()) {
            return DSL.falseCondition();
        }
        var c = CATALOG_COLLECTIONS.as("cihx");
        Condition noLiveHolder = DSL.notExists(DSL.selectOne().from(c)
            .where(c.TENANT_ID.eq(tenant).and(c.COLLECTION_ID.eq(idCol)).and(c.SUPERSEDED_BY_ID.isNull())));
        return idCol.eq(idOfLabel(tenant, label)).or(idCol.isNotNull().and(nameCol.eq(label)).and(noLiveHolder));
    }

    /**
     * The rows a history surface shows apart, marked: those with no id ({@code NULL}) written under {@code label}. From gate 3 only;
     * they are pre-id history, recorded under that label, which may belong to a collection since renamed (linda's history ruling).
     * Nothing attributes them to the label's current holder and nothing moves, counts or deletes by them.
     */
    static Condition historyPreId(Gate3 gate3, Field<String> nameCol, Field<Long> idCol, String label) {
        return !gate3.holds() || label == null || label.isEmpty() ? DSL.falseCondition() : idCol.isNull().and(nameCol.eq(label));
    }

    /** A history row's collection as a label: the registry's current name of its id, else its own name column. */
    static Field<String> historyLabel(Gate3 gate3, Field<String> tenantCol, Field<String> nameCol, Field<Long> idCol) {
        if (!gate3.holds()) {
            return nameCol;
        }
        var c = CATALOG_COLLECTIONS.as("cih");
        return DSL.coalesce(DSL.field(DSL.select(c.NAME).from(c).where(c.TENANT_ID.eq(tenantCol).and(c.COLLECTION_ID.eq(idCol)))), nameCol);
    }

    // ---- the three tables CatalogRepository reads most, spelled once ----------------------------------------------------

    /** {@code catalog_documents.physical_collection} as a label. */
    static Field<String> docLabel(Gate3 gate3) {
        return labelOf(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID);
    }

    /** {@code catalog_documents} rows of the collection {@code label}. */
    static Condition docIs(Gate3 gate3, String tenant, String label) {
        return is(tenant, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, label);
    }

    /** {@code catalog_documents} rows of any of the collections {@code labels}. */
    static Condition docIn(Gate3 gate3, String tenant, Collection<String> labels) {
        return in(tenant, CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, labels);
    }

    /** {@code catalog_document_chunks.collection} as a label. */
    static Field<String> manifestLabel(Gate3 gate3) {
        return labelOf(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID);
    }

    /** {@code catalog_document_chunks} rows of the collection {@code label}. */
    static Condition manifestIs(Gate3 gate3, String tenant, String label) {
        return is(tenant, CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, label);
    }

    /** {@code catalog_document_chunks} rows of any of the collections {@code labels}. */
    static Condition manifestIn(Gate3 gate3, String tenant, Collection<String> labels) {
        return in(tenant, CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, labels);
    }

    /** {@code chunks} rows of the collection {@code label}. */
    static Condition chunksIs(Gate3 gate3, String tenant, String label) {
        return is(tenant, CHUNKS.COLLECTION_ID, label);
    }

    /** {@code chunks} rows of any of the collections {@code labels}. */
    static Condition chunksIn(Gate3 gate3, String tenant, Collection<String> labels) {
        return in(tenant, CHUNKS.COLLECTION_ID, labels);
    }

    /** {@code chunks.collection} as a label. */
    static Field<String> chunksLabel(Gate3 gate3) {
        return labelOf(CHUNKS.TENANT_ID, CHUNKS.COLLECTION_ID);
    }
}
