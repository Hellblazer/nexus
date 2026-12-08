// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;

import dev.nexus.service.jooq.nexus.tables.CatalogCollections;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Record;
import org.jooq.SelectJoinStep;
import org.jooq.impl.DSL;

import java.util.ArrayList;
import java.util.List;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, cat2): the one {@code SELECT ... FROM catalog_collections} every {@link CollectionRegistry#rowOf} row read
 * starts from, in the form this engine can run ({@link RegistryLive}).
 *
 * <p>Before the latch the select names {@code catalog_collections.superseded_by}. From the latch it never reads that column, which P4.1 drops: the row's
 * {@code supersededBy} value is derived from {@code superseded_by_id}, the successor's label by a join on the registry itself, the marker
 * {@link CollectionIdReads#NO_SUCCESSOR_LABEL} when the successor's row is gone or the row names itself (a retired collection with no live successor, as
 * {@link CatalogIdOnly#successor} says on the wire), and the empty string when the id is NULL (a live row). The record field it fills is named {@code superseded_by} in both
 * forms, which is the name {@code rowOf} reads it by.
 */
final class RegistryRowRead {

    private static final CatalogCollections SUCCESSOR = CATALOG_COLLECTIONS.as("succ");

    private RegistryRowRead() {
    }

    /** {@code SELECT <the registry row's columns> FROM catalog_collections [LEFT JOIN its successor row]}, ready for the embedding-models join; {@code modelDimension} null leaves that column out. */
    static SelectJoinStep<Record> select(DSLContext ctx, Field<Integer> modelDimension) {
        boolean idOnly = RegistryLive.readIdOnly(ctx);
        // the marker is the literal of CollectionIdReads.NO_SUCCESSOR_LABEL (the inline-vs-bind rule admits only literals; Rdr229P41WireRowsIntegrationTest pins the text)
        Field<String> supersededBy = idOnly
            ? DSL.when(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull(), DSL.inline(""))
                .when(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.eq(CATALOG_COLLECTIONS.COLLECTION_ID), DSL.inline("retired_no_successor"))
                .otherwise(DSL.coalesce(SUCCESSOR.NAME, DSL.inline("retired_no_successor")))
                .as("superseded_by")
            : CATALOG_COLLECTIONS.SUPERSEDED_BY;
        List<Field<?>> columns = new ArrayList<>(List.of(
            CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.COLLECTION_ID,
            CATALOG_COLLECTIONS.CONTENT_TYPE, CATALOG_COLLECTIONS.OWNER_ID,
            CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.DIMENSION,
            CATALOG_COLLECTIONS.LIFECYCLE_STATE, supersededBy));
        if (modelDimension != null) {
            columns.add(modelDimension);
        }
        SelectJoinStep<Record> from = ctx.select(columns).from(CATALOG_COLLECTIONS);
        return idOnly
            ? from.leftJoin(SUCCESSOR).on(SUCCESSOR.TENANT_ID.eq(CATALOG_COLLECTIONS.TENANT_ID)
                .and(SUCCESSOR.COLLECTION_ID.eq(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)))
            : from;
    }

    /** The row's {@code supersededBy} as {@link #select} filled it. */
    static String supersededBy(Record r) {
        return r.get("superseded_by", String.class);
    }
}
