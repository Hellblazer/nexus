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
import java.time.OffsetDateTime;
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
 * <p>The sibling match is the collection's identity as the rest of the aspect writers read it: the row's {@code collection_id}, the
 * column the index is keyed on (RDR-229 P4.1: the name column is gone, and from the latch every row of a collection carries its id).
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

    /** Test-visible: the reruns {@link #retryOnRace} has issued, process-wide (a test snapshots it before and after). */
    private static final java.util.concurrent.atomic.AtomicLong RACE_RETRIES = new java.util.concurrent.atomic.AtomicLong();

    static long raceRetryCount() {
        return RACE_RETRIES.get();
    }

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

    /** The rows of the collection of this id. A NULL id (a label no registry row holds) matches nothing, and so does a row with no id. */
    static Condition inCollection(Long collectionId) {
        return DOCUMENT_ASPECTS.COLLECTION_ID.eq(collectionId);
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
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant).and(inCollection(collectionId))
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
            .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant).and(inCollection(collectionId))
                .and(DOCUMENT_ASPECTS.DOC_ID.eq(docId))
                .and(DOCUMENT_ASPECTS.SOURCE_PATH.ne(keepSourcePath)))
            .fetch(DOCUMENT_ASPECTS.ID);
        return ids.isEmpty() ? 0 : ctx.deleteFrom(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.ID.in(ids)).execute();
    }

    // ── the keep rule ───────────────────────────────────────────────────────────

    /**
     * The one rule that says which of a document's two rows in a collection survives wherever a write is not a plain replace
     * (the import verbs, a document move, a collection re-home or rename, a tenant load): the newer {@code extracted_at}, then the
     * smaller {@code source_path}. It is what {@code nx enrich aspects-duplicates} keeps. (The document-absorb move
     * {@code CatalogMoves.moveAspects} decides by role, the absorbing document's row against the absorbed one's, and compares nothing.)
     * A live write is not judged by it: the extraction just made replaces what is stored.
     *
     * <p>The path comparison is by code point, in all three places that apply the rule: here, the SQL form below ({@code COLLATE "C"},
     * which is code point order in a UTF-8 database whatever the cluster's default collation), and the Python {@code keep_order}.
     * {@code String.compareTo} compares UTF-16 units and would put a supplementary character before U+E000..U+FFFF, so it is not used.
     */
    static boolean beats(OffsetDateTime aAt, String aPath, OffsetDateTime bAt, String bPath) {
        int c = aAt.toInstant().compareTo(bAt.toInstant());
        return c > 0 || (c == 0 && compareCodePoints(aPath, bPath) < 0);
    }

    /** Order by Unicode code point (what PostgreSQL's {@code "C"} collation gives a UTF-8 text, and Python's {@code str} comparison). */
    static int compareCodePoints(String a, String b) {
        int i = 0;
        int j = 0;
        while (i < a.length() && j < b.length()) {
            int ca = a.codePointAt(i);
            int cb = b.codePointAt(j);
            if (ca != cb) {
                return Integer.compare(ca, cb);
            }
            i += Character.charCount(ca);
            j += Character.charCount(cb);
        }
        return Integer.compare(a.length() - i, b.length() - j);
    }

    /** SQL form of {@link #beats}: {@code a} beats {@code b} (the caller aliases the two row sets); the path tie-break is {@code COLLATE "C"}. */
    static Condition beats(Field<OffsetDateTime> aAt, Field<String> aPath, Field<OffsetDateTime> bAt, Field<String> bPath) {
        return aAt.gt(bAt).or(aAt.eq(bAt).and(aPath.collate(DSL.name("C")).lt(bPath)));
    }

    /** A bulk import's rows after the keep rule: one row per (collection, doc_id), and how many were dropped. */
    record Deduped(List<Map<String, Object>> rows, int dropped) { }

    /**
     * A bulk import's rows with one row per (collection, doc_id): the row that {@link #beats} the others of its document is kept,
     * whatever order the file lists them in. A row with no doc_id is kept as it is.
     */
    static Deduped newestPerDocument(List<Map<String, Object>> rows) {
        Map<String, Map<String, Object>> byDocument = new LinkedHashMap<>();
        List<Map<String, Object>> noDocument = new ArrayList<>();
        int dropped = 0;
        for (var row : rows) {
            Object doc = row.get("doc_id");
            if (!(doc instanceof String d) || d.isBlank()) {
                noDocument.add(row);
                continue;
            }
            String key = row.get("collection") + "\u0000" + d;
            var held = byDocument.get(key);
            if (held == null) {
                byDocument.put(key, row);
            } else {
                dropped++;
                if (beats(at(row), path(row), at(held), path(held))) {
                    byDocument.put(key, row);
                }
            }
        }
        List<Map<String, Object>> out = new ArrayList<>(byDocument.values());
        out.addAll(noDocument);
        return new Deduped(out, dropped);
    }

    private static OffsetDateTime at(Map<String, Object> row) {
        return AspectRepository.parseTs((String) row.get("extracted_at"));
    }

    private static String path(Map<String, Object> row) {
        return String.valueOf(row.get("source_path"));
    }

    /** Statement-sized batches of document ids: well under the driver's bind limit. */
    private static final int DOC_ID_CHUNK = 1000;

    /**
     * What an import verb does with the rows already stored for its documents: {@code losers} are the incoming rows a stored row
     * of the same document {@link #beats} (they are not written), {@code replaced} the stored rows an incoming row beats (deleted).
     */
    record Reconciled(java.util.Set<Map<String, Object>> losers, int replaced) { }

    /**
     * Apply the keep rule between a bulk import's rows (already one per document, {@link #newestPerDocument}) and the rows the
     * store holds for the same documents in the same collection under ANOTHER source_path. An incoming row that a stored row beats is
     * reported in {@code losers} and nothing of the store is deleted for it; an incoming row that beats every stored sibling deletes them.
     *
     * @param collectionIds collection label to the id the import writes the row under
     */
    static Reconciled reconcileImport(DSLContext ctx, String tenant, Map<String, Long> collectionIds, List<Map<String, Object>> rows) {
        Map<String, Map<String, Map<String, Object>>> wantedByCollection = new LinkedHashMap<>();   // collection -> doc_id -> row
        for (var row : rows) {
            Object doc = row.get("doc_id");
            if (doc instanceof String d && !d.isBlank() && row.get("collection") instanceof String c) {
                wantedByCollection.computeIfAbsent(c, k -> new HashMap<>()).put(d, row);
            }
        }
        java.util.Set<Map<String, Object>> losers = java.util.Collections.newSetFromMap(new java.util.IdentityHashMap<>());
        List<Long> stray = new ArrayList<>();
        for (var entry : wantedByCollection.entrySet()) {
            String collection = entry.getKey();
            Map<String, Map<String, Object>> wanted = entry.getValue();
            List<String> docIds = new ArrayList<>(wanted.keySet());
            for (int i = 0; i < docIds.size(); i += DOC_ID_CHUNK) {
                List<String> chunk = docIds.subList(i, Math.min(docIds.size(), i + DOC_ID_CHUNK));
                Map<String, List<Long>> strayByDoc = new HashMap<>();
                for (var r : ctx.select(DOCUMENT_ASPECTS.ID, DOCUMENT_ASPECTS.DOC_ID, DOCUMENT_ASPECTS.SOURCE_PATH, DOCUMENT_ASPECTS.EXTRACTED_AT)
                        .from(DOCUMENT_ASPECTS)
                        .where(DOCUMENT_ASPECTS.TENANT_ID.eq(tenant).and(inCollection(collectionIds.get(collection)))
                            .and(DOCUMENT_ASPECTS.DOC_ID.in(chunk)))
                        .fetch()) {
                    var incoming = wanted.get(r.value2());
                    if (r.value3().equals(path(incoming))) {
                        continue;   // the same row: the upsert overwrites it
                    }
                    if (beats(r.value4(), r.value3(), at(incoming), path(incoming))) {
                        losers.add(incoming);
                    }
                    strayByDoc.computeIfAbsent(r.value2(), k -> new ArrayList<>()).add(r.value1());
                }
                for (var e : strayByDoc.entrySet()) {
                    if (!losers.contains(wanted.get(e.getKey()))) {
                        stray.addAll(e.getValue());
                    }
                }
            }
        }
        int replaced = 0;
        for (int i = 0; i < stray.size(); i += DOC_ID_CHUNK) {
            replaced += ctx.deleteFrom(DOCUMENT_ASPECTS)
                .where(DOCUMENT_ASPECTS.ID.in(stray.subList(i, Math.min(stray.size(), i + DOC_ID_CHUNK)))).execute();
        }
        if (replaced > 0 || !losers.isEmpty()) {
            log.info("event=aspect_import_reconciled replaced_stored={} kept_stored_over_incoming={}", replaced, losers.size());
        }
        return new Reconciled(losers, replaced);
    }

    /**
     * A collection rename onto a collection that already holds rows of the same documents: for each document held on both sides the row
     * that {@link #beats} the other stays and the other is deleted, so the rename's UPDATE never meets the unique index. The caller has
     * already deleted every new-side row whose source_path an old-side row holds (the source side wins a same-path collision, nexus-v7mn),
     * so this decides only between rows at different paths. Label-keyed, as the name-path rename is. Returns the rows deleted.
     */
    static int resolveRenameCollisions(DSLContext ctx, String tenant, String oldColl, String newColl) {
        var o = DOCUMENT_ASPECTS.as("rename_old");
        var n = DOCUMENT_ASPECTS.as("rename_new");
        // RDR-229 P4.1: the label columns are named untyped; this runs only on the name-keyed rename arm, which a store without the
        // column never reaches (RenameGuard turns the rename into a no-op once the registry holds the label).
        Field<String> oColl = DSL.field(DSL.name("rename_old", "collection"), String.class);
        Field<String> nColl = DSL.field(DSL.name("rename_new", "collection"), String.class);
        // the new side's row loses to an old side's row that beats it
        int deleted = ctx.deleteFrom(n)
            .where(n.TENANT_ID.eq(tenant).and(nColl.eq(newColl))
                .and(DSL.exists(ctx.selectOne().from(o)
                    .where(o.TENANT_ID.eq(tenant).and(oColl.eq(oldColl)).and(o.DOC_ID.eq(n.DOC_ID))
                        .and(beats(o.EXTRACTED_AT, o.SOURCE_PATH, n.EXTRACTED_AT, n.SOURCE_PATH))))))
            .execute();
        // a new-side row that is left beats or ties every old row of its document: those old rows go
        deleted += ctx.deleteFrom(o)
            .where(o.TENANT_ID.eq(tenant).and(oColl.eq(oldColl))
                .and(DSL.exists(ctx.selectOne().from(n)
                    .where(n.TENANT_ID.eq(tenant).and(nColl.eq(newColl)).and(n.DOC_ID.eq(o.DOC_ID))))))
            .execute();
        return deleted;
    }

    /**
     * A tenant load's staged {@code document_aspects} rows with one row per document of one collection: the row that {@link #beats}
     * the others is kept, the rest are deleted from the STAGING table (never from the store), and the count is returned for the report.
     * A row with no {@code collection_id} in a file that carries the column is outside the rule, as it is outside the unique index.
     *
     * @param stage         the staged rows of the file
     * @param hasCollection whether the file carries a {@code collection_id} column (older files carry only the label)
     */
    static int dedupeStaged(DSLContext ctx, Table<?> stage, boolean hasCollection) {
        Table<?> s = stage.as("s");
        Table<?> t = stage.as("t");
        String keyColumn = hasCollection ? "collection_id" : "collection";
        Field<Object> sKey = DSL.field(DSL.name("s", keyColumn));
        Field<Object> tKey = DSL.field(DSL.name("t", keyColumn));
        Field<String> sDoc = DSL.field(DSL.name("s", "doc_id"), String.class);
        Field<String> tDoc = DSL.field(DSL.name("t", "doc_id"), String.class);
        return ctx.deleteFrom(s)
            .where(DSL.exists(ctx.selectOne().from(t)
                .where(sKey.eq(tKey).and(sDoc.eq(tDoc))
                    .and(beats(DSL.field(DSL.name("t", "extracted_at"), OffsetDateTime.class),
                            DSL.field(DSL.name("t", "source_path"), String.class),
                            DSL.field(DSL.name("s", "extracted_at"), OffsetDateTime.class),
                            DSL.field(DSL.name("s", "source_path"), String.class))))))
            .execute();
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
                    RACE_RETRIES.incrementAndGet();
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
