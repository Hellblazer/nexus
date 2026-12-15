// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.datamove.Gate3;
import org.jooq.DSLContext;
import org.jooq.Field;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;

/**
 * RDR-229 P4.1 step 5 (nexus-p2m1x.35; ask {@code p41-label-reuse-scope}, option A): a label held by a RETIRED registry row that still has content does not
 * become the label of a live row. Once the name key is gone ({@link CollectionMint#nameKeyExists}) a tombstone and a live row may share a label, and twelve
 * client sites send a retired row's label back (A8, T2 {@code nexus/rdr229-p41-a8-label-roundtrip-2026-12-06}); they would reach the new holder. So a registration
 * that would make the label live asks this guard. Where it is asked:
 * <ul>
 *   <li>a mint ({@link CollectionMint}) and an upsert ({@link CatalogRepository#upsertCollection}): AFTER the registering INSERT, on a new statement snapshot, as
 *       {@link LabelReserved#requireFree} is, and only for a row that INSERT made fresh and that is not a tombstone. A live row the upsert's read found may be retired
 *       with content before its INSERT; the INSERT then makes a fresh live row, and this check sees the retired one. The exception rolls the INSERT back. An upsert
 *       also asks BEFORE its INSERT when it is about to register a new row, so a request that cannot be a new row (no model) is refused for the label first;</li>
 *   <li>a collection import (restore-ids), single or batch: BEFORE its INSERT, for a LIVE row that the import would write, against retired rows already in the TARGET
 *       store. Rows of the same file are not in the store when it runs, so a file that carries a tombstone and a live row of one label imports whole, and a re-sent
 *       row is skipped by the import's own existence check before it gets here. A fresh tombstone row cannot meet a retired holder: its (label, state) would be held, and
 *       it would be skipped. The tenant's import advisory lock orders imports among themselves, not against an upsert;</li>
 *   <li>a rename onto the label is covered by a stricter refusal of its own, {@link CollectionRenameChecks} ({@link CatalogRepository.CollectionMergeRefused}, a 409): a
 *       retired target with a row in ANY collection-scoped table, audit trails included, or a queued aspect task naming it, is refused there, so the rename path does
 *       not call this guard.</li>
 * </ul>
 * An upsert that registers a TOMBSTONE (it names a successor) makes no live row and is not judged.
 *
 * <p><b>Lock order.</b> The guard takes registry rows {@code FOR UPDATE}, so a caller takes its tuple advisory locks BEFORE it calls the guard (advisory locks, then registry
 * rows; {@link WriteRegistryMemo#assertNoneHeld}): {@link CollectionMint#requireReusableTupleFirst} for a named registration, {@link CollectionMint#requireReusableImport} for the
 * single import, {@link #keepImportable} (which takes them itself) for the batch, and the mint, which holds its tuple lock before its INSERT.
 *
 * <p><b>Content</b> is a row under a retired row's {@code collection_id}, of the tenant, in {@code chunks}, {@code catalog_document_chunks} (manifest rows),
 * {@code catalog_documents} (its physical collection) or {@code topics} (counted by the entries of {@link CatalogRepository#COLLECTION_SCOPED_TABLES}), or a queued
 * aspect task whose body names the label ({@link AspectTaskRefs#countNaming}, the check a rename makes: linda's ruling), or a row of a quarantine collection that is
 * the retired row's ({@link QuarantineOrigin#holdsRowsOfRetired}: tagged with its id, or untagged in {@code quarantine-<label>}). A retired row with none is emptied,
 * and its label may be reused.
 *
 * <p><b>The lock, and what keeps a retired row empty afterwards.</b> The retired rows of the label are taken {@code FOR UPDATE} (one id-ordered statement,
 * {@link RegistryRowLocks#forUpdateIfPresent}) before the count. A writer of {@code chunks}, {@code catalog_document_chunks} or {@code topics} holds its registry row
 * {@code FOR KEY SHARE} first: the explicit registry read of {@link CollectionRegistry} ({@code forKeyShare()}, the reads at its lines ~381 and ~472), which
 * {@code FOR UPDATE} conflicts with ({@code topics} also has a foreign key on the id; the other two have none, so for them the read is the whole guarantee). So none of
 * them lands a row under a retired row between the count and the end of the registering transaction. {@code catalog_documents} has no foreign key to the registry, and
 * an aspect task is a row of the tuple queue that names a label in its body, so the lock does not hold them. What keeps a retired row empty of those, once the label
 * is reused, is the writers' own registry read: a document write resolves its collection first and a retired id is refused there (409 {@code collection_superseded};
 * pinned by {@code Rdr229P41Step5LabelReuseDocumentWritesTest}), and a label resolves to the live row. A write already past that read when the guard counts is the same
 * READ COMMITTED window every registry statement has.
 *
 * <p>Every count carries the tenant predicate. Under {@code FORCE ROW LEVEL SECURITY} another tenant's rows are hidden already, so the predicate is defence in depth
 * (and the test of the cross-tenant case, which passes either way, pins the outcome, not the predicate).
 */
final class LabelReuseGuard {

    /** The {@link CatalogRepository#COLLECTION_SCOPED_TABLES} keys that are content (ask p41-label-reuse-scope, with bob's ruling: chunks, manifest rows, catalog documents or topics). */
    private static final Set<String> CONTENT = Set.of("chunks", "catalog_document_chunks", "catalog_documents", "topics");

    /** The {@link LabelHeldByRetiredContentException#contentTable()} of a refusal for a queued aspect task naming the label. */
    static final String ASPECT_TASKS = "aspect_tasks";

    /** The {@link LabelHeldByRetiredContentException#contentTable()} of a refusal for quarantined rows of a retired holder. */
    static final String QUARANTINE = "quarantine";

    private LabelReuseGuard() { /* static */ }

    /**
     * Refuses {@code label} when a retired row bears it and holds content. A no-op while the name key still stands (a retired label is then a revive, which keeps
     * its own content).
     *
     * @throws LabelHeldByRetiredContentException a retired holder of the label has content; the caller's transaction rolls back and nothing is written
     */
    static void requireReusable(DSLContext ctx, String tenant, String label, Gate3 gate3) {
        requireReusable(ctx, tenant, label, gate3, CollectionMint.nameKeyExists(ctx));
    }

    /** {@link #requireReusable} for a caller that has just read {@link CollectionMint#nameKeyExists} and passes it, so the store is probed once. */
    static void requireReusable(DSLContext ctx, String tenant, String label, Gate3 gate3, boolean nameKeyStands) {
        if (nameKeyStands) {
            return;
        }
        LabelHeldByRetiredContentException held = heldBy(ctx, tenant, label, gate3);
        if (held != null) {
            throw held;
        }
    }

    /** The refusal {@link #requireReusable} would raise for {@code label} once the name key is gone, or null when no retired holder of it has content. */
    private static LabelHeldByRetiredContentException heldBy(DSLContext ctx, String tenant, String label, Gate3 gate3) {
        List<Long> retiredIds = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(label)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNotNull())
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID).fetch(CATALOG_COLLECTIONS.COLLECTION_ID);
        if (retiredIds.isEmpty()) {
            return null;
        }
        // only the retired rows are locked; a live row of the label is not touched (its own writers go on). Re-read under the lock: a row deleted since is gone.
        List<Long> retired = RegistryRowLocks.forUpdateIfPresent(ctx, tenant, retiredIds).stream()
            .filter(CollectionRow::isSuperseded).map(CollectionRow::collectionId).toList();
        if (retired.isEmpty()) {
            return null;
        }
        for (CatalogRepository.CollectionScopedTable t : CatalogRepository.COLLECTION_SCOPED_TABLES) {
            if (!CONTENT.contains(t.countKey())) {
                continue;
            }
            Field<String> tenantColumn = Objects.requireNonNull(t.table().field("tenant_id", String.class), t.countKey() + " has no tenant_id");
            if (ctx.fetchExists(ctx.selectOne().from(t.table()).where(tenantColumn.eq(tenant)).and(t.collectionId().in(retired)))) {
                return new LabelHeldByRetiredContentException(label, retired, t.countKey());
            }
        }
        if (AspectTaskRefs.countNaming(ctx, tenant, label) > 0) {
            return new LabelHeldByRetiredContentException(label, retired, ASPECT_TASKS);
        }
        for (long id : retired) {
            if (QuarantineOrigin.holdsRowsOfRetired(ctx, tenant, label, id, gate3)) {
                return new LabelHeldByRetiredContentException(label, retired, QUARANTINE);
            }
        }
        return null;
    }

    /**
     * The batch form for a collection import: the rows of {@code fresh} without the rows whose label a target-resident retired row bears with content. Each of those is
     * refused as a row of the report ({@link LabelHeldByRetiredContentException#REASON}), for its live state alone, and the rest of the batch goes on. Run before the batch's
     * first INSERT, so the retired rows it sees are the store's own. No row is a tombstone that matters here: a fresh tombstone's (label, state) is not held, so no
     * retired row bears the label.
     */
    static List<Map<String, Object>> keepImportable(DSLContext ctx, String tenant, List<Map<String, Object>> fresh, ImportLabelRefusals refusals, Gate3 gate3) {
        if (fresh.isEmpty() || CollectionMint.nameKeyExists(ctx)) {
            return fresh;
        }
        CollectionMint.lockImportTuplesFirst(ctx, tenant, fresh);   // advisory locks first, then the registry rows below
        // one lock pass over the batch: every retired row of every label in it, in ascending collection_id order, as the delete fence takes its ids, so no two
        // batches (or a batch and a delete) meet crosswise. heldBy then re-takes the rows it needs, which the transaction already holds.
        List<String> labels = fresh.stream().map(c -> CatalogRepository.s(c, "name")).distinct().toList();
        List<Long> batchRetired = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.in(labels)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNotNull())
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID).fetch(CATALOG_COLLECTIONS.COLLECTION_ID);
        RegistryRowLocks.forUpdateIfPresent(ctx, tenant, batchRetired);
        List<Map<String, Object>> kept = new ArrayList<>(fresh.size());
        for (Map<String, Object> coll : fresh) {
            LabelHeldByRetiredContentException held = heldBy(ctx, tenant, CatalogRepository.s(coll, "name"), gate3);
            if (held == null) {
                kept.add(coll);
            } else {
                refusals.refuseState(held.label(), false, LabelHeldByRetiredContentException.REASON, held.getMessage());
            }
        }
        return kept;
    }
}
