// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;

import java.util.List;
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
        if (CollectionMint.nameKeyExists(ctx)) {
            return;
        }
        List<Long> retired = RegistryRowLocks.forUpdateByLabelIfPresent(ctx, tenant, label).stream()
            .filter(CollectionRow::isSuperseded).map(CollectionRow::collectionId).toList();
        if (retired.isEmpty()) {
            return;
        }
        for (CatalogRepository.CollectionScopedTable t : CatalogRepository.COLLECTION_SCOPED_TABLES) {
            if (CONTENT.contains(t.countKey()) && ctx.fetchExists(ctx.selectOne().from(t.table()).where(t.collectionId().in(retired)))) {
                throw new LabelHeldByRetiredContentException(label, retired, t.countKey());
            }
        }
    }
}
