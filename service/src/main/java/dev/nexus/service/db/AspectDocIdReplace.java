// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.sql.SQLException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Supplier;

import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;

/**
 * nexus-8ps97: a document holds one {@code document_aspects} row per collection, and a write for a document that already has
 * one REPLACES it. With the unique index {@code idx_doc_aspects_id_doc_id_uq} (changeset aspects-006-2) present, a write
 * that inserted its row first and removed the document's other rows after would be refused by the database, so every aspect
 * writer removes the document's other rows BEFORE it writes, and this class is the one place that says which rows those are.
 *
 * <p>The sibling match is the collection's identity as the rest of the aspect writers read it: the row's {@code collection_id},
 * or its label while its id is still NULL (vectors-068 added the id with a NOT VALID check, and the rows written before
 * RDR-229 are stamped by a data move that runs after boot). The id is what the index is keyed on, so a label a one-row
 * rename left stale on an old row does not hide it.
 *
 * <p>Two writers of one document can still race: both read no sibling, both insert, and the second waits for the first to
 * commit and is refused by the index. {@link #lockDocument} makes the live write wait instead; {@link #retryOnRace}
 * is the backstop for a writer that does not take it (the two import verbs), and reruns the refused transaction, whose sibling read now sees the
 * first row and replaces it. It retries only a unique violation OF THIS INDEX, never another constraint.
 */
final class AspectDocIdReplace {

    private static final Logger log = LoggerFactory.getLogger(AspectDocIdReplace.class);

    /** The index of changeset aspects-006-2. */
    static final String INDEX = AspectDocIdIndexCheck.INDEX;

    /** Total attempts (initial try + retries) of a write that lost the race to another writer of the same document. */
    static final int MAX_ATTEMPTS = 3;

    private static final String SQLSTATE_UNIQUE_VIOLATION = "23505";

    private AspectDocIdReplace() { }

    /**
     * Serialize the writers of one document in one collection for the rest of this transaction: a transaction-scoped advisory
     * lock on (tenant, collection id, doc_id), taken BEFORE the sibling read, so a second writer of the document waits for the
     * first to commit and then replaces its row instead of racing it to the index. Two documents that hash alike only wait for
     * each other. Taken after the catalog row's {@code FOR SHARE} and before any {@code document_aspects} statement, and no
     * other path takes it, so it adds no edge to the lock order {@link AspectRepository#upsertAspect} documents.
     */
    static void lockDocument(DSLContext ctx, String tenant, Long collectionId, String docId) {
        if (docId == null || docId.isBlank()) {
            return;
        }
        // SELECT pg_advisory_xact_lock(hashtextextended(key, 0)); the key joins its parts with a unit separator (Postgres text cannot hold NUL)
        ctx.select(DSL.function("pg_advisory_xact_lock", Object.class,
                DSL.function("hashtextextended", Long.class,
                    DSL.val("aspect-doc\u001f" + tenant + "\u001f" + collectionId + "\u001f" + docId), DSL.inline(0L))))
            .fetch();
    }

    /** The rows of {@code collection} (by id, or by label while the row's id is NULL). */
    static Condition inCollection(String collection, Long collectionId) {
        return DOCUMENT_ASPECTS.COLLECTION_ID.eq(collectionId)
            .or(DOCUMENT_ASPECTS.COLLECTION_ID.isNull().and(DOCUMENT_ASPECTS.COLLECTION.eq(collection)));
    }

    /**
     * The {@code doc_id} the row at {@code (collection, sourcePath)} ends with once {@code incomingDocId} is written there:
     * the incoming one, except where it names a trashed or alias document and a row is already at the path, which then keeps its
     * own ({@link AspectDocIdAttribution}).
     */
    static String intendedDocId(DSLContext ctx, String tenant, String collection, Long collectionId, String sourcePath,
                                String incomingDocId, boolean incomingNamesNonLiveDocument) {
        if (!incomingNamesNonLiveDocument) {
            return incomingDocId;
        }
        String own = ctx.select(DOCUMENT_ASPECTS.DOC_ID).from(DOCUMENT_ASPECTS)
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant).and(inCollection(collection, collectionId))
                .and(DOCUMENT_ASPECTS.SOURCE_PATH.eq(sourcePath)))
            .fetchOne(DOCUMENT_ASPECTS.DOC_ID);
        return own == null || own.isBlank() ? incomingDocId : own;
    }

    /**
     * Delete the rows of {@code docId} in the collection other than the one at {@code keepSourcePath}; the count deleted.
     * Two steps, so the DELETE is keyed by the rows' primary keys: it removes the rows of ONE document, not a collection's
     * work (the collection only picks which of the document's rows are siblings).
     */
    static int dropSiblings(DSLContext ctx, String tenant, String collection, Long collectionId, String docId,
                            String keepSourcePath) {
        if (docId == null || docId.isBlank()) {
            return 0;
        }
        List<Long> ids = ctx.select(DOCUMENT_ASPECTS.ID).from(DOCUMENT_ASPECTS)
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant).and(inCollection(collection, collectionId))
                .and(DOCUMENT_ASPECTS.DOC_ID.eq(docId))
                .and(DOCUMENT_ASPECTS.SOURCE_PATH.ne(keepSourcePath)))
            .fetch(DOCUMENT_ASPECTS.ID);
        return ids.isEmpty() ? 0 : ctx.deleteFrom(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.ID.in(ids)).execute();
    }

    /**
     * A bulk import's rows with one row per (collection, doc_id): the LAST row of a document wins, in the order given, like the
     * (collection, source_path) dedupe the import already applies. A row with no doc_id is kept as it is.
     */
    static List<Map<String, Object>> lastPerDocument(List<Map<String, Object>> rows) {
        Map<String, Map<String, Object>> byDocument = new LinkedHashMap<>();
        List<Map<String, Object>> noDocument = new ArrayList<>();
        for (var row : rows) {
            Object doc = row.get("doc_id");
            if (!(doc instanceof String d) || d.isBlank()) {
                noDocument.add(row);
            } else {
                String key = row.get("collection") + "\u0000" + d;
                byDocument.remove(key);   // re-insert: the later row takes the later position
                byDocument.put(key, row);
            }
        }
        List<Map<String, Object>> out = new ArrayList<>(byDocument.values());
        out.addAll(noDocument);
        return out;
    }

    /** Statement-sized batches of document ids: well under the driver's bind limit. */
    private static final int DOC_ID_CHUNK = 1000;

    /**
     * Delete, for every row of a bulk import (already one per document, {@link #lastPerDocument}), the rows its document holds in
     * the same collection under ANOTHER source_path: the import's row replaces them, as the live write does.
     *
     * @param collectionIds collection label to the id the import writes the row under
     */
    static int dropSiblingsOfImport(DSLContext ctx, String tenant, Map<String, Long> collectionIds, List<Map<String, Object>> rows) {
        Map<String, Map<String, String>> wantedByCollection = new LinkedHashMap<>();   // collection -> doc_id -> source_path
        for (var row : rows) {
            Object doc = row.get("doc_id");
            if (doc instanceof String d && !d.isBlank() && row.get("collection") instanceof String c) {
                wantedByCollection.computeIfAbsent(c, k -> new HashMap<>()).put(d, String.valueOf(row.get("source_path")));
            }
        }
        int dropped = 0;
        for (var entry : wantedByCollection.entrySet()) {
            String collection = entry.getKey();
            Map<String, String> wanted = entry.getValue();
            List<String> docIds = new ArrayList<>(wanted.keySet());
            for (int i = 0; i < docIds.size(); i += DOC_ID_CHUNK) {
                List<String> chunk = docIds.subList(i, Math.min(docIds.size(), i + DOC_ID_CHUNK));
                List<Long> stray = new ArrayList<>();
                for (var r : ctx.select(DOCUMENT_ASPECTS.ID, DOCUMENT_ASPECTS.DOC_ID, DOCUMENT_ASPECTS.SOURCE_PATH)
                        .from(DOCUMENT_ASPECTS)
                        .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant).and(inCollection(collection, collectionIds.get(collection)))
                            .and(DOCUMENT_ASPECTS.DOC_ID.in(chunk)))
                        .fetch()) {
                    if (!r.value3().equals(wanted.get(r.value2()))) {
                        stray.add(r.value1());
                    }
                }
                if (!stray.isEmpty()) {
                    dropped += ctx.deleteFrom(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.ID.in(stray)).execute();
                }
            }
        }
        return dropped;
    }

    /**
     * A tenant load of a file that holds two aspect rows for one document of one collection is refused while the unique index
     * stands: the load is a fidelity copy and does not choose which row to drop. The answer names the document and the step
     * that clears it on the source install, {@value AspectDocIdIndexCheck#REMEDY}; {@code null} when the file holds none, or the
     * index is absent (the rows then load as they are).
     *
     * @param stage         the staged {@code document_aspects} rows of the file
     * @param hasCollection whether the file carries a {@code collection_id} column (older files carry only the label)
     */
    static String stagedDuplicate(DSLContext ctx, Table<?> stage, boolean hasCollection) {
        if (!ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("pg_catalog", "pg_indexes")))
                .where(DSL.field(DSL.name("schemaname"), String.class).eq("nexus"))
                .and(DSL.field(DSL.name("indexname"), String.class).eq(INDEX)))) {
            return null;
        }
        Field<String> label = DSL.field(DSL.name("s", "collection"), String.class);
        Field<Object> key = hasCollection ? DSL.field(DSL.name("s", "collection_id")) : DSL.field(DSL.name("s", "collection"));
        Field<String> doc = DSL.field(DSL.name("s", "doc_id"), String.class);
        var hit = ctx.select(DSL.min(label), doc).from(stage.as("s"))
            .where(doc.isNotNull())
            .groupBy(key, doc).having(DSL.count().gt(1))
            .orderBy(doc).limit(1).fetchOne();
        return hit == null ? null
            : "the file holds more than one aspect row for document " + hit.value2() + " in collection " + hit.value1()
                + ", and the engine holds one per document: run `" + AspectDocIdIndexCheck.REMEDY + "` on the install the file "
                + "came from, export again, and load that file";
    }

    /**
     * Run {@code write} (one whole database transaction, free of external side effects), rerunning it when it lost a race to
     * another writer of the same document and was refused by {@value #INDEX}. Any other failure, and the last attempt's,
     * propagates unchanged.
     */
    static <T> T retryOnRace(String context, Supplier<T> write) {
        int attempt = 0;
        while (true) {
            try {
                return write.get();
            } catch (RuntimeException ex) {
                if (refusedByIndex(ex) && ++attempt < MAX_ATTEMPTS) {
                    log.info("event=aspect_doc_id_race_retry context={} attempt={} maxAttempts={}", context, attempt, MAX_ATTEMPTS);
                    continue;
                }
                throw ex;
            }
        }
    }

    /** True when a unique violation (23505) of {@value #INDEX} appears anywhere in {@code t}'s cause chain. */
    static boolean refusedByIndex(Throwable t) {
        Throwable c = t;
        for (int depth = 0; c != null && depth < 32; depth++, c = c.getCause()) {
            if (c instanceof SQLException se && SQLSTATE_UNIQUE_VIOLATION.equals(se.getSQLState())
                    && se.getMessage() != null && se.getMessage().contains(INDEX)) {
                return true;
            }
        }
        return false;
    }
}
