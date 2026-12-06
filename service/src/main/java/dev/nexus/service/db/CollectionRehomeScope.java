// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.db.CatalogRepository.CollectionScopedTable;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Table;
import org.jooq.impl.DSL;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;

/**
 * Which rows a collection re-home reads and moves in each content table (RDR-229 P3.5a, bead nexus-p2m1x.23; linda's ruling
 * R-B: a re-home stays keyed by id, RDR-229 section "what this replaces").
 *
 * <p>Id-only since P4.0 stage B (nexus-p2m1x.34): the boot floor serves no route before gate 3 latches, and P4.1 drops the name columns, so no
 * reader here names one. The {@code gate3Holds} arguments and the name-field arguments that remain are ignored and kept for the callers
 * outside this class. The source and target labels resolve to their registry rows first (the live row first, else the newest tombstone:
 * {@link CollectionRegistry#labelResolutionOrder()}) and every content table is scoped by the resolved {@code collection_id}:
 * after a one-row rename the content's name columns still hold the old label, so a name would match no row (a re-home naming the
 * new label answering 200 "moved 0") or another row's. A label with no registry row has no id to scope by, so it matches nothing,
 * the same empty answer an unknown label gets.
 *
 * <p>Built once per re-home attempt (and per status read) from the repository's {@code Gate3} read at that moment, so the switch
 * needs no restart. What the moved rows are written with is unchanged: the target's label in the name columns, the target's id in
 * the id columns, the note URIs rewritten label to label (a one-row rename rewrites them, so they name the current label).
 */
final class CollectionRehomeScope {

    private final String source;
    private final String target;
    private final Long sourceId;
    private final Long targetId;

    private CollectionRehomeScope(String source, String target, Long sourceId, Long targetId) {
        this.source = source;
        this.target = target;
        this.sourceId = sourceId;
        this.targetId = targetId;
    }

    /** The scope of one attempt: the resolved ids ({@code target} may be null: a status read); {@code gate3Holds} is not read. */
    static CollectionRehomeScope resolve(DSLContext ctx, boolean gate3Holds, String tenant, String source, String target) {
        return new CollectionRehomeScope(source, target,
            CollectionPurgeScope.idOfLabel(ctx, tenant, source),
            target == null ? null : CollectionPurgeScope.idOfLabel(ctx, tenant, target));
    }

    /**
     * The scope of one attempt, built from the registry rows the transaction holds {@code FOR KEY SHARE}: the rows' CURRENT labels and
     * ids, so a name that was freed and taken again between the route and the lock selects nothing of the new holder's. {@code gate3Holds}
     * is not read.
     */
    static CollectionRehomeScope ofLocked(boolean gate3Holds, CollectionRow sourceRow, CollectionRow targetRow) {
        return new CollectionRehomeScope(sourceRow.label(), targetRow.label(),
            sourceRow.collectionId(), targetRow.collectionId());
    }

    String source() { return source; }

    String target() { return target; }

    /** True when the source label has no registry row, so the scope matches nothing at the source. */
    boolean sourceMatchesNothing() { return sourceId == null; }

    /** The id the moved rows take: the target's resolved id. */
    Long targetId(DSLContext ctx, String tenant) {
        return targetId;
    }

    /** The rows whose id column holds {@code id}; no row for a label with no registry row (a null id). */
    private static Condition of(Field<Long> idColumn, Long id) {
        return id == null ? DSL.falseCondition() : idColumn.eq(id);
    }

    /** The rows of the id column at the source. */
    Condition atSource(Field<Long> idColumn) {
        return of(idColumn, sourceId);
    }

    /** {@link #atSource(Field)}; the name field is not read (see the class note). */
    Condition atSource(Field<String> nameColumn, Field<Long> idColumn) {
        return atSource(idColumn);
    }

    /** The rows of {@code t} at the source. */
    Condition atSource(CollectionScopedTable t) {
        return atSource(t.collectionId());
    }

    Condition sourceChunks() {
        return atSource(CHUNKS.COLLECTION_ID);
    }

    Condition sourceDocuments() {
        return atSource(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID);
    }

    /** The embedding model of the source's registry row (the one the scope resolved, from gate 3), else of the row named {@code source}. */
    String sourceModel(DSLContext ctx, String tenant) {
        return model(ctx, tenant, source, sourceId);
    }

    String targetModel(DSLContext ctx, String tenant) {
        return model(ctx, tenant, target, targetId);
    }

    private String model(DSLContext ctx, String tenant, String name, Long id) {
        return ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
            .and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id))
            .orderBy(CollectionRegistry.labelResolutionOrder()).limit(1)
            .fetchOne(CATALOG_COLLECTIONS.EMBEDDING_MODEL);
    }

    /**
     * The manifest rows the chunk update carried to the target through the chunk foreign key, which need the target's id (the
     * statement is the caller's: {@code ManifestInsertGateTest} pins every manifest writer to its gated, retried method, so the
     * manifest's columns come in as arguments and this class never names the table). The rows of the source's id whose chunk
     * now carries the target's id, whatever name they hold (after a one-row rename the stored name is no label's), and not the rows of a chunk
     * a collision left behind, which keep the source's id. {@code collectionColumn} is not read.
     */
    Condition cascadedManifest(String tenant, Field<String> tenantColumn, Field<String> collectionColumn,
                               Field<byte[]> chashColumn, Field<Long> idColumn, Long targetId) {
        // The chunk the manifest row points at MOVED: it is at the target now and no longer at the source. Judged by the chunk's id, not by the
        // manifest row's name column: the mover does not rely on a foreign key's ON UPDATE cascade to carry the manifest (the chunks' name key and
        // the manifest's foreign key on it stay until P4.1, and a manifest row the cascade did not carry keeps the source's label). A chunk a collision left behind is
        // still at the source, so its manifest row stays.
        var c = CHUNKS.as("rcm");
        var left = CHUNKS.as("rcl");
        return tenantColumn.eq(tenant).and(idColumn.eq(sourceId))
            .and(DSL.exists(DSL.selectOne().from(c).where(c.TENANT_ID.eq(tenant))
                .and(c.CHASH.eq(chashColumn)).and(c.COLLECTION_ID.eq(targetId))))
            .and(DSL.notExists(DSL.selectOne().from(left).where(left.TENANT_ID.eq(tenant))
                .and(left.CHASH.eq(chashColumn)).and(left.COLLECTION_ID.eq(sourceId))));
    }

    /** The topic assignments and {@code chunk_orphaned_at} rows the chunk update carried, by id. */
    void repairCascaded(DSLContext ctx, String tenant, Long targetId) {
        CatalogIdStamps.repairCascadedIdsFrom(ctx, tenant, sourceId, targetId, target);
    }

    /**
     * RDR-231: refuse when a note URI of the source's own documents, rewritten label to label by {@link NoteUri#moveTo}, a
     * different live document already holds. Only the source's own documents move (home collection = the source).
     */
    void requireUrisFree(DSLContext ctx, String tenant, String operation) {
        var hit = CatalogRepository.moveUriCollisions(ctx, tenant, source, target,
            m -> of(m.PHYSICAL_COLLECTION_ID, sourceId)
                .and(NoteUri.namesCollection(m.SOURCE_URI, source)))
            .stream().findFirst().orElse(null);
        if (hit != null) {
            throw new CatalogRepository.SourceUriCollision(operation, hit.value2(), hit.value3(), hit.value4());
        }
    }

    /**
     * What a table needs done at the target before its rows move (nexus-8ps97): for {@code document_aspects}, the target's rows of a
     * document that a source row of the same document beats under the keep rule are deleted, so the move does not meet the unique
     * index and the newer extraction is the one that stays. Only a source row that can itself move may delete the target's: one whose path
     * another document holds on the target stays at the source (the path rule), and the target's row is then not touched. Nothing for any
     * other table. Returns the rows deleted.
     */
    int beforeMove(DSLContext ctx, CollectionScopedTable t) {
        if (!"document_aspects".equals(t.table().getName())) {
            return 0;
        }
        var src = DOCUMENT_ASPECTS.as("rehome_src_doc");
        var other = DOCUMENT_ASPECTS.as("rehome_other_doc");
        return ctx.deleteFrom(DOCUMENT_ASPECTS)
            .where(of(DOCUMENT_ASPECTS.COLLECTION_ID, targetId)
                .and(DSL.exists(ctx.selectOne().from(src)
                    .where(of(src.COLLECTION_ID, sourceId)
                        .and(src.TENANT_ID.eq(DOCUMENT_ASPECTS.TENANT_ID))
                        .and(src.DOC_ID.eq(DOCUMENT_ASPECTS.DOC_ID))
                        .and(AspectDocIdReplace.beats(src.EXTRACTED_AT, src.SOURCE_PATH,
                            DOCUMENT_ASPECTS.EXTRACTED_AT, DOCUMENT_ASPECTS.SOURCE_PATH))
                        // the source row can move: no OTHER document holds its path on the target
                        .and(DSL.notExists(ctx.selectOne().from(other)
                            .where(of(other.COLLECTION_ID, targetId)
                                .and(other.TENANT_ID.eq(src.TENANT_ID))
                                .and(other.SOURCE_PATH.eq(src.SOURCE_PATH))
                                .and(other.DOC_ID.ne(src.DOC_ID)))))))))
            .execute();
    }

    /**
     * The WHERE that selects rows at the source this operation CAN move: everything at the source except rows whose move would
     * collide with a row already at the target. The collision predicate is DERIVED from the table's own unique keys: for each key
     * that contains the collection column, a row is excluded when the target already holds a row agreeing on every OTHER column of
     * that key; "at the target" is the target's name from before gate 3 and its id from it. A table with no collection-bearing
     * key cannot collide.
     *
     * <p>Shared by the mover and the status read on purpose: if they disagreed about what is movable, {@code done()} would
     * either never fire or fire early, and both failures look like a correct 200 to a caller.
     */
    @SuppressWarnings({"unchecked", "rawtypes"})
    Condition movable(DSLContext ctx, CollectionScopedTable t) {
        Condition where = atSource(t);
        int aliasSeq = 0;
        // a key of the table that holds the collection is found by the id column's name or by the name column's (the id's name without its
        // _id suffix), whichever the generated class knows: before P4.1's drop a key carries the name column, after it the id. Nothing reads the
        // name column: its string only says which keys to match, and the match is by id.
        String idName = t.collectionId().getName();
        String nameName = idName.substring(0, idName.length() - "_id".length());
        for (org.jooq.UniqueKey<?> key : t.table().getKeys()) {
            boolean keyed = key.getFields().stream()
                .anyMatch(f -> f.getName().equals(idName) || f.getName().equals(nameName));
            if (!keyed) {
                continue;
            }
            Table<?> peer = t.table().as("rehome_peer_" + (aliasSeq++));
            Condition match = of((Field<Long>) peer.field(idName), targetId);
            for (Field<?> f : key.getFields()) {
                if (f.getName().equals(idName) || f.getName().equals(nameName)) {
                    continue;
                }
                match = match.and(((Field) peer.field(f.getName()))
                    .eq((Field) t.table().field(f.getName())));
            }
            where = where.and(DSL.notExists(ctx.selectOne().from(peer).where(match)));
        }
        if ("document_aspects".equals(t.table().getName())) {
            // nexus-8ps97: the unique index of aspects-006-2 (tenant, collection id, doc_id) is not a UniqueKey of the generated table, so
            // the loop above cannot see it. A row moves only when the keep rule (newer extracted_at, then smaller source_path) gives it
            // the place over the target's row of the same document; beforeMove deleted the target rows such a row beats, so a row that
            // is left behind is one a target row beats or ties.
            var peer = DOCUMENT_ASPECTS.as("rehome_peer_doc");
            where = where.and(DSL.notExists(ctx.selectOne().from(peer)
                .where(of(peer.COLLECTION_ID, targetId)
                    .and(peer.TENANT_ID.eq(DOCUMENT_ASPECTS.TENANT_ID))
                    .and(peer.DOC_ID.eq(DOCUMENT_ASPECTS.DOC_ID))
                    .and(DSL.not(AspectDocIdReplace.beats(DOCUMENT_ASPECTS.EXTRACTED_AT, DOCUMENT_ASPECTS.SOURCE_PATH,
                        peer.EXTRACTED_AT, peer.SOURCE_PATH))))));
        }
        return where;
    }
}
