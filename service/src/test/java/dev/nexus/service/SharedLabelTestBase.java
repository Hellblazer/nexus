// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;

import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;

import java.sql.Connection;
import java.util.function.Function;

/**
 * RDR-229 P4.1 A5 (nexus-p2m1x.35): the harness of the label-correct site tests. It drops the registry's name unique keys (what step 5
 * swaps for the id key), so a retired row and a live row can share a label on a store that is otherwise the head schema; the live-label
 * index of catalog-053 stays, so two live rows still cannot.
 *
 * <p>{@link #sharedLabel} builds the state every A5 test needs: label L held by a tombstone (retired, no successor) and by a live row.
 */
public abstract class SharedLabelTestBase extends AtomicWriteTestBase {

    public static final String MODEL = "minilm-l6-v2-384";

    /** A label held by a tombstone and by a live row, with both ids. */
    public record Shared(String label, long tombstoneId, long liveId) { }

    @BeforeAll
    protected void dropTheNameKeys() throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext d = DSL.using(su, SQLDialect.POSTGRES);
            RegistryRenameSupport.dropForeignKeysOntoTheRegistry(d);
            PgContainerHelper.dropConstraint(su, CATALOG_COLLECTIONS, "catalog_collections_pk");
            PgContainerHelper.dropConstraint(su, CATALOG_COLLECTIONS, "catalog_collections_tenant_name_model_uq");
        }
    }

    protected String label(String tag) {
        return "knowledge__" + tag + seq.incrementAndGet() + "__" + MODEL + "__v1";
    }

    protected <T> T su(Function<DSLContext, T> body) throws Exception {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return body.apply(DSL.using(c, SQLDialect.POSTGRES));
        }
    }

    /** A live registry row of {@code name} for {@code owner}; its collection_id. */
    protected long registerLive(String name, String owner) throws Exception {
        return registerLive(name, owner, "knowledge", MODEL);
    }

    protected long registerLive(String name, String owner, String contentType, String model) throws Exception {
        return registerLive(name, owner, contentType, model, "live");
    }

    protected long registerLive(String name, String owner, String contentType, String model, String lifecycleState) throws Exception {
        return su(d -> d.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, contentType).set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, model).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, lifecycleState).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "")
            .returning(CATALOG_COLLECTIONS.COLLECTION_ID).fetchOne().getCollectionId());
    }

    /** Retires the row {@code id}: a tombstone with no successor (its superseded_by_id is its own id, R7). */
    protected void retire(long id) throws Exception {
        su(d -> d.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "retired-" + id)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, id)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).execute());
    }

    /** Retires the row {@code id} as the predecessor of {@code successorId}: its text is the successor's label. */
    protected void retire(long id, long successorId, String successorLabel) throws Exception {
        su(d -> d.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, successorLabel)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successorId)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).execute());
    }

    /**
     * A fresh label held by a live row (owner {@code liveOwner}) and by a tombstone (owner {@code tombOwner}). The tombstone is the physically
     * LAST tuple: it is registered live under another label and then renamed and retired in one UPDATE, so a read that keeps the last row per
     * label (a map put, a fetchMap) keeps the tombstone and the wrong answer is deterministic, never a heap-order accident.
     */
    protected Shared sharedLabel(String tag, String tombOwner, String liveOwner) throws Exception {
        return sharedLabel(tag, tombOwner, "knowledge", liveOwner, "knowledge");
    }

    protected Shared sharedLabel(String tag, String tombOwner, String tombContentType, String liveOwner, String liveContentType)
            throws Exception {
        return sharedLabel(tag, tombOwner, tombContentType, liveOwner, liveContentType, "live");
    }

    /** {@link #sharedLabel} whose live holder has {@code liveState}, set when it is registered so the tombstone is still the last tuple. */
    protected Shared sharedLabel(String tag, String tombOwner, String liveOwner, String liveState) throws Exception {
        return sharedLabel(tag, tombOwner, "knowledge", liveOwner, "knowledge", liveState);
    }

    protected Shared sharedLabel(String tag, String tombOwner, String tombContentType, String liveOwner, String liveContentType,
                                 String liveState) throws Exception {
        return sharedLabelOfModels(tag, tombOwner, tombContentType, MODEL, liveOwner, liveContentType, MODEL, liveState);
    }

    /** {@link #sharedLabel} with a registered embedding model per row, so a read that picks the wrong row is told apart by the model it reads. */
    protected Shared sharedLabelOfModels(String tag, String tombOwner, String tombModel, String liveOwner, String liveModel) throws Exception {
        return sharedLabelOfModels(tag, tombOwner, "knowledge", tombModel, liveOwner, "knowledge", liveModel, "live");
    }

    private Shared sharedLabelOfModels(String tag, String tombOwner, String tombContentType, String tombModel, String liveOwner,
                                       String liveContentType, String liveModel, String liveState) throws Exception {
        String name = label(tag);
        long live = registerLive(name, liveOwner, liveContentType, liveModel, liveState);
        long tomb = registerLive(label(tag + "tmp"), tombOwner, tombContentType, tombModel);
        su(d -> d.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "retired-" + tomb).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, tomb)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(tomb)).execute());
        return new Shared(name, tomb, live);
    }
}
