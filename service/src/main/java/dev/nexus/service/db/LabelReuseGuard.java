// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * RDR-229 P4.1 step 5 (nexus-p2m1x.35; ask {@code p41-label-reuse-scope}, option A): a label held by a RETIRED registry row that still has content does not
 * become the label of a live row. Once the name key is gone ({@link CollectionMint#nameKeyExists}) a tombstone and a live row may share a label, and twelve
 * client sites send a retired row's label back (A8, T2 {@code nexus/rdr229-p41-a8-label-roundtrip-2026-12-06}); they would reach the new holder. So a registration
 * that would make the label live (a mint, an upsert of a label only a tombstone holds) first asks this guard. A rename onto the label is covered by a stricter
 * refusal of its own, {@link CollectionRenameChecks} ({@link CatalogRepository.CollectionMergeRefused}, a 409): a retired target with a row in ANY collection-scoped
 * table, audit trails included, is refused there, so the rename path does not call this guard.
 *
 * <p><b>Content</b> is a row under a retired row's {@code collection_id} in {@code chunks}, {@code catalog_document_chunks} (manifest rows),
 * {@code catalog_documents} (its physical collection) or {@code topics}, counted by the entries of {@link CatalogRepository#COLLECTION_SCOPED_TABLES}; a retired row with none is emptied, and its label may be reused.
 *
 * <p><b>The lock.</b> The retired rows of the label are taken {@code FOR UPDATE} (one id-ordered statement, {@link RegistryRowLocks#forUpdateByLabelIfPresent}) before
 * the count. Every writer of a child row holds the registry row {@code FOR KEY SHARE} through its foreign key, which {@code FOR UPDATE} conflicts with, so no
 * content lands under a retired row between the count and the end of the registering transaction. The guard runs AFTER the registering statement, on a new
 * statement snapshot, as {@link LabelReserved#requireFree} does: a live row of the label now exists, so no further retired row of it can appear (a row is retired
 * from a live one), and one that was committed before the statement is seen.
 *
 * <p><b>Imports</b> (restore-ids): {@link #requireImportable} and {@link #keepImportable} judge a LIVE import row against retired rows already in the TARGET store
 * only. A tombstone row is never judged, and the rows of one file are not in the store when it is judged, so a file carrying a tombstone and a live row of one label
 * (the shared-label round trip) imports whole.
 */
final class LabelReuseGuard {

    /** The {@link CatalogRepository#COLLECTION_SCOPED_TABLES} keys that are content (ask p41-label-reuse-scope, with bob's ruling: chunks, manifest rows, catalog documents or topics). */
    private static final Set<String> CONTENT = Set.of("chunks", "catalog_document_chunks", "catalog_documents", "topics");

    private LabelReuseGuard() { /* static */ }

    /**
     * Refuses {@code label} when a retired row bears it and holds content. A no-op while the name key still stands (a retired label is then a revive, which keeps
     * its own content).
     *
     * @throws LabelHeldByRetiredContentException a retired holder of the label has content; the caller's transaction rolls back and nothing is written
     */
    static void requireReusable(DSLContext ctx, String tenant, String label) {
        LabelHeldByRetiredContentException held = heldBy(ctx, tenant, label);
        if (held != null) {
            throw held;
        }
    }

    /** The refusal {@link #requireReusable} would raise for {@code label}, or null when no retired holder of it has content. */
    private static LabelHeldByRetiredContentException heldBy(DSLContext ctx, String tenant, String label) {
        if (CollectionMint.nameKeyExists(ctx)) {
            return null;
        }
        List<Long> retired = RegistryRowLocks.forUpdateByLabelIfPresent(ctx, tenant, label).stream()
            .filter(CollectionRow::isSuperseded).map(CollectionRow::collectionId).toList();
        if (retired.isEmpty()) {
            return null;
        }
        for (CatalogRepository.CollectionScopedTable t : CatalogRepository.COLLECTION_SCOPED_TABLES) {
            if (CONTENT.contains(t.countKey())
                    && ctx.fetchExists(ctx.selectOne().from(t.table()).where(t.collectionId().in(retired)))) {
                return new LabelHeldByRetiredContentException(label, retired, t.countKey());
            }
        }
        return null;
    }

    /** True when an import row names no successor: it is a live row, the one that would take the label. */
    private static boolean isLiveRow(Map<String, Object> coll) {
        String successor = CatalogRepository.s(coll, "superseded_by");
        return successor == null || successor.isEmpty();
    }

    /**
     * A single collection import (RDR-229 P4.1 step 5, restore-ids): a LIVE row onto a label that a retired row ALREADY IN THE TARGET STORE bears, with content, is refused.
     * A tombstone row is not judged (it does not make the label live), and rows that arrive in the same file are not in the store yet, so a file that carries a tombstone
     * and a live row of one label still imports whole (they are a consistent snapshot of the source).
     */
    static void requireImportable(DSLContext ctx, String tenant, Map<String, Object> coll) {
        if (isLiveRow(coll)) {
            requireReusable(ctx, tenant, CatalogRepository.s(coll, "name"));
        }
    }

    /**
     * The batch form of {@link #requireImportable}: the rows of {@code fresh} without the live rows whose label a target-resident retired row bears with content. Each
     * of those is refused as a row of the report ({@link LabelHeldByRetiredContentException#REASON}), for its live state alone, and the rest of the batch goes on. Run
     * before the batch's first INSERT, so the retired rows it sees are the store's own.
     */
    static List<Map<String, Object>> keepImportable(DSLContext ctx, String tenant, List<Map<String, Object>> fresh, ImportLabelRefusals refusals) {
        List<Map<String, Object>> kept = new ArrayList<>(fresh.size());
        for (Map<String, Object> coll : fresh) {
            LabelHeldByRetiredContentException held = isLiveRow(coll) ? heldBy(ctx, tenant, CatalogRepository.s(coll, "name")) : null;
            if (held == null) {
                kept.add(coll);
            } else {
                refusals.refuseState(held.label(), false, LabelHeldByRetiredContentException.REASON, held.getMessage());
            }
        }
        return kept;
    }
}
