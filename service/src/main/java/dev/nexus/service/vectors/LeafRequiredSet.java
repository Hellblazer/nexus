// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.vectors.PciReconcilePlanner.IdPlanInputs;
import dev.nexus.service.vectors.PciReconcilePlanner.RegistryRow;

import java.time.Instant;
import java.util.Collection;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;

/**
 * RDR-270 Step 2 SKELETON (nexus-w47y6.13): the per-leaf snapshot of the collections the PCI planner requires an id-predicate index for
 * (Technical Design, Leaf gate). The tests of Step 2 compile against this type; Step 3 (nexus-w47y6.14) gives it behaviour.
 *
 * @param collectionIds  the registry ids the leaf's PCI planner qualifies for an id index (the id-half candidates, nexus-w47y6.11)
 * @param qualifyingCount how many collections qualified, whether or not the cap trimmed {@code collectionIds}
 * @param cap             {@code NX_SEARCH_PCI_MAX_PER_LEAF} as the publishing pass read it
 * @param computedAt      the publishing pass's clock reading; the read half expires the snapshot by it (nexus-w47y6.8)
 */
public record LeafRequiredSet(Set<Long> collectionIds, int qualifyingCount, int cap, Instant computedAt) {

    public LeafRequiredSet {
        collectionIds = Set.copyOf(Objects.requireNonNull(collectionIds, "collectionIds"));
        Objects.requireNonNull(computedAt, "computedAt");
    }

    /**
     * The required set of one leaf as a reconciler pass computes it: the id-half candidates of
     * {@link PciReconcilePlanner#planWithIds} (a live, unsuperseded collection with a registry id and no null-id row, at
     * {@code buildMinRows} or the name-index carve-out, while gate 2 holds), counting a collection that already holds a valid
     * id index and still qualifies. Empty when gate 2 does not hold: with no id half there is nothing to require.
     */
    public static Optional<LeafRequiredSet> of(PciCatalog.Leaf leaf, Map<String, Integer> counts,
                                               Collection<RegistryRow> registry, PciSettings settings,
                                               IdPlanInputs ids, Instant now) {
        throw new UnsupportedOperationException("RDR-270 Step 3 (nexus-w47y6.14): LeafRequiredSet.of");
    }
}
