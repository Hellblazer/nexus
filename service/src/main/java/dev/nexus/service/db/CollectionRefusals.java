// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.jooq.Record;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.EMBEDDING_MODELS;

/**
 * The refusals a retiring verb owes a request that named its source by {@code collection_id} (RDR-229 P3.5a, row 16): the verb
 * (supersede, rename or delete) reads and locks the source row of the id it was asked about, in its own transaction, and refuses
 * there. The route boundary ({@code CollectionSelectorFilter}) resolved that id to a label in an earlier, shorter read; the label
 * can have been freed and taken by another row since, and a verb that went on by the label would retire or remove the other
 * collection.
 */
public final class CollectionRefusals {

    private CollectionRefusals() {
    }

    /**
     * The registry row of {@code id}, read {@code SELECT ... FOR UPDATE} by {@code collection_id} in {@code ctx}'s transaction. A plain
     * lock, so it is safe to call on a row this transaction already holds. Supersede and rename call it SECOND: their own ordered,
     * bounded lock ({@link CollectionTombstones#lockRows(DSLContext, String, long, String...)}) took the row first, and the second
     * {@code FOR UPDATE} of a row one holds does not wait. A supersede names its successor by id the same way (the ordered statement
     * took the successor's row too). The delete by id calls it THIRD, as they do: {@link CollectionDeleteFence#lockByIdFirst} took the
     * re-embed start guard shared, then the origin's row {@code FOR UPDATE} with its quarantine siblings' rows {@code FOR UPDATE} in one
     * id order, with no lock bound (linda), before any child row, so the delete's lock here is a no-wait re-lock that checks and consumes
     * the id. A re-lock that was the delete's FIRST lock of the row would wait behind a key share of its own and deadlock a second delete
     * of the same id. The delete takes no sweep gate before it, and supersede takes none at all.
     *
     * <p>The id the request named counts as consumed ({@link ExpectedCollectionIds}) once the row is read, whatever refusal follows, so
     * a handler that stops passing the id turns the route's census red instead of silent.
     *
     * @param expectedLabel the label the route boundary resolved {@code id} to, which the live row must still bear
     * @return the live row, locked
     * @throws UnknownCollectionIdException    the tenant has no row of that id (404 {@code unknown_collection_id})
     * @throws CollectionRetiredIdException    the row is retired (409 {@code collection_superseded}, naming its successor)
     * @throws CollectionIdMismatchException   the live row bears another label than {@code expectedLabel} (409
     *                                         {@code collection_id_mismatch}, naming the id and both labels)
     */
    public static CollectionRow requireSourceById(DSLContext ctx, String tenant, long id, String expectedLabel) {
        return requireById(ctx, tenant, id, expectedLabel, false);
    }

    /**
     * {@link #requireSourceById} for a re-embed job's own delete of its source (RDR-229 P4.1 A5): by then the source is superseded, which is the
     * state the job put it in, so a retired row is the row asked for; unknown and mislabelled rows are refused as before, and so is a row that is
     * NOT superseded (IllegalStateException): this verb takes a retired row and nothing else.
     */
    public static CollectionRow requireJobSourceById(DSLContext ctx, String tenant, long id, String expectedLabel) {
        return requireById(ctx, tenant, id, expectedLabel, true);
    }

    private static CollectionRow requireById(DSLContext ctx, String tenant, long id, String expectedLabel, boolean acceptRetired) {
        WriteRegistryMemo.exempt(ctx, "a retiring verb that locks its source row FOR UPDATE by id");
        ExpectedCollectionIds.beforeTransactionRead();   // test seam, once per request, before the first by-id read; a no-op in production
        var modelDimension = EMBEDDING_MODELS.DIMENSION.as("model_dimension");
        Record r = RegistryRowRead.select(ctx, modelDimension)
            .leftJoin(EMBEDDING_MODELS).on(EMBEDDING_MODELS.EMBEDDING_MODEL.eq(CATALOG_COLLECTIONS.EMBEDDING_MODEL))
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id))
            // the registry row alone: PostgreSQL refuses a row lock on the nullable side of the join. Unbounded here (linda and tamsin,
            // 2026-11-23): rename and supersede call this after their own bounded ordered lock has taken the row, and delete after the
            // fence's own unbounded ordered statement has taken it (a delete waits as the final DELETE it replaces always did). A bound on
            // delete would be a new wire answer, the label verbs' 503 rename_busy with a ledger line, not row 14's collection_busy (that
            // 409 means a re-embed job holds the collection).
            .forUpdate().of(CATALOG_COLLECTIONS)
            .fetchOne();
        if (r == null) {
            throw new UnknownCollectionIdException(tenant, id);
        }
        CollectionRow row = CollectionRegistry.rowOf(r, modelDimension, tenant);
        // the request's named id is read, in this transaction, whatever refusal follows (ExpectedCollectionIds, the census)
        ExpectedCollectionIds.consumed(ctx, expectedLabel);
        String label = row.label();
        if (row.isSuperseded() && !acceptRetired) {
            throw new CollectionRetiredIdException(tenant, id, label, CollectionSuccessor.of(ctx, tenant, id));
        }
        if (!label.equals(expectedLabel)) {
            throw new CollectionIdMismatchException(id, expectedLabel, label);
        }
        if (acceptRetired && !row.isSuperseded()) {
            // the by-id delete that takes a retired row is the cutover's, and the cutover supersedes the source first: a live row here is a caller's mistake, never a delete to run
            throw new IllegalStateException("collection " + id + " (" + label + ") is not superseded: a delete that accepts a retired row is for one");
        }
        return row;
    }
}
