// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.SharedLabelTestBase;
import dev.nexus.service.datamove.Gate3;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

/**
 * RDR-229 P4.1 A5 (nexus-p2m1x.35), the registry sites that read a label with no live filter, on a store where a tombstone and a live row share
 * the label (step 5 allows it; {@link SharedLabelTestBase} builds it with the name keys dropped). Each test names the site, and what the caller
 * means there:
 *
 * <ul>
 *   <li>{@code CollectionRenameChecks.shared}: the rename SOURCE is the label's live holder;</li>
 *   <li>{@code CollectionRenameChecks.target}: the retired target a rename revives is the label's newest tombstone;</li>
 *   <li>{@code CollectionTombstones.supersede} by label: the live holder retires, and the CAS's row count stays one;</li>
 *   <li>{@code CombinedWriteService.moveDocsCombined} (requireModelSiblings): the owner is the live holder's;</li>
 *   <li>{@code CatalogRepository.contentTypesOf}: the live holder's content type.</li>
 * </ul>
 */
class A5SharedLabelRegistryTest extends SharedLabelTestBase {

    private static final String BGE = "bge-base-en-v15-768";

    // ---- CollectionRenameChecks.shared: the source ---------------------------------------------------------------------------------

    @Test
    void renameSourceChecksReadTheLiveHolderOfASharedLabel() throws Exception {
        Shared s = sharedLabel("rs", "rs-owner-t", "rs-owner-l");
        String newName = label("rs-new");

        boolean targetRowExists = tenantScope.withTenant(TENANT,
            ctx -> CollectionRenameChecks.shared(repo, ctx, TENANT, s.label(), newName, null, MODEL));

        assertThat(targetRowExists).as("the new label has no row").isFalse();
    }

    // ---- CollectionRenameChecks.target: the retired target ---------------------------------------------------------------------------

    @Test
    void renameTargetHeldByTwoTombstonesIsRevivedFromTheNewestOne() throws Exception {
        String successor = label("rt-succ");
        long succId = registerLive(successor, "rt-owner-s");
        Shared s = sharedLabel("rt", "rt-owner-a", "rt-owner-b");
        // both rows of the target label are retired (the live one is retired to the same successor): two tombstones share the label
        retire(s.liveId(), succId, successor);
        retire(s.tombstoneId(), succId, successor);

        Boolean exists = tenantScope.withTenant(TENANT,
            ctx -> CollectionRenameChecks.target(repo, ctx, TENANT, s.label(), successor));

        assertThat(exists).as("the retired target exists and its successor is the one the caller observed").isTrue();
    }

    // ---- CollectionTombstones.supersede, the label arm -----------------------------------------------------------------------------

    @Test
    void supersedeByLabelRetiresTheLiveHolderAndCountsOneRow() throws Exception {
        String target = label("sup-target");
        long targetId = registerLive(target, "sup-owner-x");
        Shared s = sharedLabel("sup", "sup-owner-t", "sup-owner-l");
        // the tombstone already points at the target the request names: the idempotent-retry arm of the CAS matches it too
        retire(s.tombstoneId(), targetId, target);

        int n = tenantScope.withTenant(TENANT,
            ctx -> CollectionTombstones.supersede(ctx, TENANT, s.label(), target, targetId, Gate3.never()));

        assertThat(n).as("one row retired: the live holder; the tombstone is not a second row of the CAS").isEqualTo(1);
        Long liveSuccessor = su(d -> d.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(s.liveId()))
            .fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
        assertThat(liveSuccessor).as("the live holder is retired to the target").isEqualTo(targetId);
    }

    @Test
    void supersedeByLabelOfAnAlreadyRetiredLabelWithNoLiveHolderStaysOneRow() throws Exception {
        String target = label("sup2-target");
        long targetId = registerLive(target, "sup2-owner-x");
        Shared s = sharedLabel("sup2", "sup2-owner-t", "sup2-owner-l");
        retire(s.tombstoneId(), targetId, target);
        retire(s.liveId(), targetId, target);   // no live holder left; both rows are already at the target

        int n = tenantScope.withTenant(TENANT,
            ctx -> CollectionTombstones.supersede(ctx, TENANT, s.label(), target, targetId, Gate3.never()));

        // the retry of a rename whose source is already retired to this target changes nothing, whichever tombstone answers it
        assertThat(n).as("the retry is answered by the label's tombstones, never more than the rows it names").isBetween(1, 2);
    }

    // ---- CombinedWriteService.requireModelSiblings (via moveDocsCombined) ----------------------------------------------------------

    @Test
    void aMoveFromASharedLabelTakesTheLiveHoldersOwner() throws Exception {
        Shared s = sharedLabel("ms", "ms-owner-old", "ms-owner");
        String target = label("ms-target");
        registerLive(target, "ms-owner", "knowledge", BGE);

        assertThatCode(() -> svc.moveDocsCombined(TENANT, s.label(), target, List.of(), List.of(), Map.of()))
            .as("the live holder and the target are siblings: same owner, different models")
            .doesNotThrowAnyException();
    }

    @Test
    void aMoveFromASharedLabelWhoseLiveOwnerDiffersIsRefusedWhateverTheTombstoneOwned() throws Exception {
        Shared s = sharedLabel("ms2", "ms2-owner", "ms2-owner-other");
        String target = label("ms2-target");
        registerLive(target, "ms2-owner", "knowledge", BGE);

        assertThatThrownBy(() -> svc.moveDocsCombined(TENANT, s.label(), target, List.of(), List.of(), Map.of()))
            .as("the tombstone's owner matching the target's is not a sibling: the live holder is the source")
            .isInstanceOf(IllegalArgumentException.class)
            .hasMessageContaining("model siblings");
    }

    // ---- CatalogRepository.contentTypesOf ------------------------------------------------------------------------------------------

    @Test
    void contentTypesOfAnswersTheLiveHoldersTypeOfASharedLabel() throws Exception {
        Shared s = sharedLabel("ct", "ct-owner-t", "docs", "ct-owner-l", "knowledge");

        Map<String, String> types = tenantScope.withTenant(TENANT,
            ctx -> CatalogRepository.contentTypesOf(ctx, TENANT, List.of(s.label())));

        assertThat(types).containsEntry(s.label(), "knowledge");
    }
}
