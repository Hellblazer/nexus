// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Table;

import java.util.Set;
import java.util.TreeSet;

import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_HIGHLIGHTS;

/**
 * RDR-229 P3.5a (nexus-p2m1x.23, row 14): the registry check of a write that names an aspect or highlight row by {@code doc_id} alone. The
 * row's collection is whatever the row says it is, so the writer reads the collections of the doc's rows {@code FOR KEY SHARE} in its own
 * write transaction before it writes, by each row's STORED {@code collection_id}, in one {@code collection_id}-ordered statement (the order
 * a retiring verb locks in). The write then touches only the rows of the collections it holds: a row a verb re-homed while the writer
 * waited is not written, and the read repeats until the doc's rows are all held. A row with no id names no collection (RDR-229 P4.1: the
 * name column is gone), so there is no registry row to lock for it: it is written with the doc's other rows (it is the doc's row by its
 * doc_id, and holds no reference to a registry row that a retiring verb could take away).
 *
 * <p>The read is TOLERANT ({@link RegistryRowLocks#keyShareIfPresent}): a row stamped to a collection that is retired or gone is locked if
 * it is there and the write goes ahead, so these routes answer what they answered before the read existed (supersede does not re-home
 * children, so such rows persist; a 409 or 404 here would be a new refusal on a released route).
 */
final class AspectDocCollectionLocks {

    /** Rounds of read-lock-reread before the write goes ahead restricted to the rows held (a re-home storm cannot spin it). */
    private static final int MAX_ROUNDS = 4;

    private AspectDocCollectionLocks() {}

    /** The collections held, by stored id, and whether the doc has a row that names none (no id). */
    record Held(Set<Long> ids, boolean unstamped) {
        /** The rows of the held collections, and the doc's rows that carry no id (no registry row to hold). */
        Condition owns(Field<Long> idColumn) {
            return unstamped ? idColumn.in(ids).or(idColumn.isNull()) : idColumn.in(ids);
        }

        boolean isEmpty() {
            return ids.isEmpty() && !unstamped;
        }
    }

    static Held requireForWriteDocAspects(DSLContext ctx, String tenant, String docId) {
        return lockCollectionsOfDoc(ctx, tenant, DOCUMENT_ASPECTS, DOCUMENT_ASPECTS.DOC_ID, DOCUMENT_ASPECTS.COLLECTION_ID, docId);
    }

    static Held requireForWriteDocHighlight(DSLContext ctx, String tenant, String docId) {
        return lockCollectionsOfDoc(ctx, tenant, DOCUMENT_HIGHLIGHTS, DOCUMENT_HIGHLIGHTS.DOC_ID, DOCUMENT_HIGHLIGHTS.COLLECTION_ID, docId);
    }

    private static Held lockCollectionsOfDoc(DSLContext ctx, String tenant, Table<?> table, Field<String> docIdColumn,
                                     Field<Long> idColumn, String docId) {
        Set<Long> ids = new TreeSet<>();
        boolean unstamped = false;
        for (int round = 0; round < MAX_ROUNDS; round++) {
            boolean grew = false;
            for (Long id : ctx.selectDistinct(idColumn).from(table).where(docIdColumn.eq(docId)).fetch(idColumn)) {
                if (id == null) {
                    unstamped = true;
                } else {
                    grew |= ids.add(id);
                }
            }
            if (!grew) {
                break;   // every collection the doc's rows are in is held
            }
            RegistryRowLocks.keyShareIfPresent(ctx, tenant, ids, Set.of());   // tolerant: a row stamped to a retired or gone collection is still written
        }
        return new Held(ids, unstamped);
    }
}
