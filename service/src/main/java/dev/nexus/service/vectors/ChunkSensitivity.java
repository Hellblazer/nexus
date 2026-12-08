// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.datamove.Gate3;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Record;
import org.jooq.impl.DSL;

import java.util.Collection;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.Set;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_SENSITIVE_MANY;

/**
 * The one spelling, for the jOOQ reads, of RDR-243's chunk sensitivity (nexus-rfvyy.7.4): a chunk is sensitive when ANY
 * LIVE owner of it is (a tombstoned owner counts for nothing), the rule {@code nexus.chunk_sensitive} runs and the
 * search functions of {@code vectors-055} write out inline.
 *
 * <p>Three things live here so that the get-by-id reads, the by-address catalog reads and the search hits share them:
 * the request value ({@link #excludeFlag}), the exclusion predicate ({@link #notSensitive}) and the batched flag
 * lookup ({@link #sensitiveChashes}).
 */
public final class ChunkSensitivity {

    private ChunkSensitivity() { }

    /**
     * The value of a request's optional {@code sensitivity}: {@code "exclude"} is true; absent or JSON null is false
     * (the read as it always was); anything else, another string, a number, a boolean or an array, is an {@link
     * IllegalArgumentException} naming the field (a 400): a typo must never silently include the rows the caller
     * meant to keep out.
     */
    public static boolean excludeFlag(Object val) {
        if (val == null) return false;
        if (val instanceof String s && s.equals("exclude")) return true;
        throw new IllegalArgumentException(
            "field 'sensitivity' must be \"exclude\" or absent, got " + (val instanceof String ? "\"" + val + "\"" : val));
    }

    /**
     * {@code NOT EXISTS} a live sensitive owner of the chunk at {@code (tenantId, collection, chash)}, to sit in the
     * WHERE of the read itself, so a page, its offset and its count are all taken over the rows that survive. The
     * join is the one {@code nexus.chunk_sensitive} runs, written out because the planner cannot inline a scalar SQL
     * function whose body holds a subquery.
     *
     * <p>Reads the chunk's collection by id once {@code gate3} holds (RDR-229 P3.5c,
     * item 6): the manifest row is matched on {@code collection_id = collectionId}, the chunk row's id column, so a one-row
     * rename that leaves the chunk's own name stale still finds the manifest. {@code collectionId} is unused before gate 3 (null
     * is fine). A chunk row whose id is NULL matches no manifest row: a NULL id is no collection.
     */
    public static Condition notSensitive(Gate3 gate3, Field<String> tenantId, Field<String> collection,
                                         Field<Long> collectionId, Field<byte[]> chash) {
        return notSensitive(tenantId, collectionId, chash);
    }

    /**
     * {@link #notSensitive(Gate3, Field, Field, Field, Field)} by the collection's id alone (RDR-229 P4.0 stage B): the chunk
     * table's name column goes with P4.1 step 2, so this form names none. The four-argument form above keeps its signature for the
     * callers that still pass the name column, and ignores it.
     */
    public static Condition notSensitive(Field<String> tenantId, Field<Long> collectionId, Field<byte[]> chash) {
        var m = CATALOG_DOCUMENT_CHUNKS;
        var d = CATALOG_DOCUMENTS;
        return DSL.notExists(DSL.selectOne().from(m)
            .join(d).on(d.TENANT_ID.eq(m.TENANT_ID).and(d.TUMBLER.eq(m.DOC_ID)))
            .where(m.TENANT_ID.eq(tenantId))
            .and(m.COLLECTION_ID.eq(collectionId))
            .and(m.CHASH.eq(chash))
            .and(d.DELETED_AT.isNull())
            .and(d.SENSITIVE));
    }

    /**
     * EXISTS a live sensitive document, in ANY collection of the tenant, whose manifest names the chunk text at {@code
     * chash} (nexus-rfvyy.9). The label of a reapable chunk ({@link ChunkOwnerLabel}) names a live owner in another
     * collection and shows the first characters of the shared text, so it is withheld when this holds. Not collection
     * scoped like {@link #notSensitive}: the same text held by a flagged document anywhere is that document's text.
     *
     * @param chash the chunk row's raw {@code bytea} chash column (not the hex-converted field)
     */
    public static Condition ownedSensitiveAnywhere(Field<String> tenantId, Field<byte[]> chash) {
        var m = CATALOG_DOCUMENT_CHUNKS;
        var d = CATALOG_DOCUMENTS;
        return DSL.exists(DSL.selectOne().from(m)
            .join(d).on(d.TENANT_ID.eq(m.TENANT_ID).and(d.TUMBLER.eq(m.DOC_ID)))
            .where(m.TENANT_ID.eq(tenantId))
            .and(m.CHASH.eq(chash))
            .and(d.DELETED_AT.isNull())
            .and(d.SENSITIVE));
    }

    /**
     * Of {@code chashHexes}, the ones {@link #ownedSensitiveAnywhere} holds for, as lower-case hex; one statement.
     * For a label built in SQL (the gc quarantine sample, vectors-040) that the engine withholds after the call.
     */
    public static Set<String> ownedSensitiveAnywhere(DSLContext ctx, String tenant, Collection<String> chashHexes) {
        Set<String> out = new HashSet<>();
        if (chashHexes.isEmpty()) return out;
        var m = CATALOG_DOCUMENT_CHUNKS;
        var d = CATALOG_DOCUMENTS;
        var keys = chashHexes.stream().map(h -> HexFormat.of().parseHex(h)).toList();
        for (byte[] c : ctx.selectDistinct(m.CHASH).from(m)
                .join(d).on(d.TENANT_ID.eq(m.TENANT_ID).and(d.TUMBLER.eq(m.DOC_ID)))
                .where(m.TENANT_ID.eq(tenant))
                .and(m.CHASH.in(keys))
                .and(d.DELETED_AT.isNull())
                .and(d.SENSITIVE)
                .fetch(m.CHASH)) {
            out.add(HexFormat.of().formatHex(c));
        }
        return out;
    }

    /**
     * What an exclude read of a chunk by address may serve: it has a LIVE owner and none of its live owners is
     * sensitive (nexus-rfvyy.7.4 review fix F1). {@link #notSensitive} alone passes a chunk with no live owner (its
     * sensitive document tombstoned, the chunk not yet reaped), which search and get never serve because they require a
     * live owner; the by-address reads select straight from the chunk table, so they add the live-owner term here.
     *
     * <p>The collection by id (RDR-229 P3.5c; id-only since P4.0 stage B).
     *
     * @param chash the chunk row's raw {@code bytea} chash column (not the hex-converted field)
     */
    public static Condition servableUnderExclude(Gate3 gate3, Field<String> tenantId, Field<String> collection,
                                                 Field<Long> collectionId, Field<byte[]> chash) {
        return servableUnderExclude(tenantId, collectionId, chash);
    }

    /** {@link #servableUnderExclude(Gate3, Field, Field, Field, Field)} by the collection's id alone (RDR-229 P4.0 stage B). */
    public static Condition servableUnderExclude(Field<String> tenantId, Field<Long> collectionId, Field<byte[]> chash) {
        var m = CATALOG_DOCUMENT_CHUNKS;
        var d = CATALOG_DOCUMENTS;
        return DSL.exists(DSL.selectOne().from(m)
                .join(d).on(d.TENANT_ID.eq(m.TENANT_ID).and(d.TUMBLER.eq(m.DOC_ID)))
                .where(m.TENANT_ID.eq(tenantId))
                .and(m.COLLECTION_ID.eq(collectionId))
                .and(m.CHASH.eq(chash))
                .and(d.DELETED_AT.isNull()))
            .and(notSensitive(tenantId, collectionId, chash));
    }

    /**
     * {@link #notSensitive} by the chunk's collection id alone (RDR-229 P4.0 stage B, nexus-p2m1x.34): no name arm, so it names no drop-list
     * column and survives P4.1's drop of {@code catalog_document_chunks.collection}. A chunk row whose id is NULL matches no manifest row.
     */
    public static Condition notSensitiveById(Field<String> tenantId, Field<Long> collectionId, Field<byte[]> chash) {
        var m = CATALOG_DOCUMENT_CHUNKS;
        var d = CATALOG_DOCUMENTS;
        return DSL.notExists(DSL.selectOne().from(m)
            .join(d).on(d.TENANT_ID.eq(m.TENANT_ID).and(d.TUMBLER.eq(m.DOC_ID)))
            .where(m.TENANT_ID.eq(tenantId))
            .and(m.COLLECTION_ID.eq(collectionId))
            .and(m.CHASH.eq(chash))
            .and(d.DELETED_AT.isNull())
            .and(d.SENSITIVE));
    }

    /** {@link #servableUnderExclude} by the chunk's collection id alone (RDR-229 P4.0 stage B): the live-owner term and {@link #notSensitiveById}. */
    public static Condition servableUnderExcludeById(Field<String> tenantId, Field<Long> collectionId, Field<byte[]> chash) {
        var m = CATALOG_DOCUMENT_CHUNKS;
        var d = CATALOG_DOCUMENTS;
        return DSL.exists(DSL.selectOne().from(m)
                .join(d).on(d.TENANT_ID.eq(m.TENANT_ID).and(d.TUMBLER.eq(m.DOC_ID)))
                .where(m.TENANT_ID.eq(tenantId))
                .and(m.COLLECTION_ID.eq(collectionId))
                .and(m.CHASH.eq(chash))
                .and(d.DELETED_AT.isNull()))
            .and(notSensitiveById(tenantId, collectionId, chash));
    }

    /**
     * The chunks among {@code chashHexes} of {@code collection} that have a live sensitive owner, as lowercase hex:
     * ONE {@code nexus.chunk_sensitive_many} call, whatever the number of chashes, in the caller's tenant-scoped
     * transaction.
     */
    public static Set<String> sensitiveChashes(DSLContext ctx, String tenant, String collection,
                                               Collection<String> chashHexes) {
        Set<String> out = new HashSet<>();
        if (chashHexes.isEmpty()) return out;
        byte[][] chashes = chashHexes.stream().map(h -> HexFormat.of().parseHex(h)).toArray(byte[][]::new);
        var many = CHUNK_SENSITIVE_MANY.call(tenant, collection, chashes);
        for (Record r : ctx.selectFrom(many).fetch()) {
            if (Boolean.TRUE.equals(r.get(many.SENSITIVE))) {
                out.add(HexFormat.of().formatHex(r.get(many.CHASH)));
            }
        }
        return out;
    }
}
