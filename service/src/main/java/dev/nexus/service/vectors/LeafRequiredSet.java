// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.vectors.PciReconcilePlanner.IdPlanInputs;
import dev.nexus.service.vectors.PciReconcilePlanner.RegistryRow;

import java.time.Instant;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;
import java.util.TreeSet;

/**
 * RDR-270 (nexus-w47y6.14): the per-leaf snapshot of the collections the PCI planner requires an id-predicate index for (Technical
 * Design, Leaf gate). A reconciler pass computes it ({@link #of}) and publishes it at its end ({@link PciRequiredSetStore}); the sweep's
 * read half serves it to the search gate on every engine ({@link PciIndexSet#requiredSet}).
 *
 * @param collectionIds   the registry ids the leaf's PCI planner qualifies for an id index (the id-half candidates, nexus-w47y6.11)
 * @param qualifyingCount how many collections qualified, whether or not the cap trimmed what the planner builds; {@code collectionIds} is
 *                        never trimmed
 * @param cap             {@code NX_SEARCH_PCI_MAX_PER_LEAF} as the publishing pass read it
 * @param computedAt      the publishing pass's clock reading; the read half expires the snapshot by it (nexus-w47y6.8)
 */
public record LeafRequiredSet(Set<Long> collectionIds, int qualifyingCount, int cap, Instant computedAt) {

    public LeafRequiredSet {
        collectionIds = Set.copyOf(Objects.requireNonNull(collectionIds, "collectionIds"));
        Objects.requireNonNull(computedAt, "computedAt");
    }

    /**
     * The required set of one leaf as a reconciler pass computes it. It is the id-half candidate rule of
     * {@link PciReconcilePlanner#planWithIds}, kept in step with it by a parity test: a live, unsuperseded collection with a registry id,
     * at {@code buildMinRows} rows, or, while it keeps a name index, at zero rows or at least half of {@code buildMinRows} (gate 3 needs an
     * id index for every collection with a valid name index), and with no null-id chunk row (such a collection gets no id build). A
     * collection that already holds its valid id index is counted by the same rule, so it stays in the set while it still qualifies. Backoff
     * and the free slots of the cap are not part of it: a candidate whose build failed, is backed off or won no slot is a member, and the gate
     * stays shut over it until a later pass builds it (nexus-w47y6.9).
     *
     * <p>Empty when gate 2 does not hold, or the settings are off, or the leaf's model or tenant did not parse, or no collection qualifies:
     * with no id half there is nothing to require, and a set of zero ids would open the gate over no collection, so every multi-collection
     * search the router sends to the walk would be answered as exact arms, the exact bins the RDR rejected on warm cost (Alternative 3).
     * No snapshot is the safe reading: the search reads {@code no_snapshot} and takes today's single statement (critique SB3).
     */
    public static Optional<LeafRequiredSet> of(PciCatalog.Leaf leaf, Map<String, Integer> counts,
                                               Collection<RegistryRow> registry, PciSettings settings,
                                               IdPlanInputs ids, Instant now) {
        Objects.requireNonNull(leaf, "leaf");
        Objects.requireNonNull(counts, "counts");
        Objects.requireNonNull(registry, "registry");
        Objects.requireNonNull(settings, "settings");
        Objects.requireNonNull(ids, "ids");
        if (!ids.gate2() || !settings.enabled() || leaf.model() == null || leaf.tenant() == null) {
            return Optional.empty();
        }
        long b = settings.buildMinRows();
        Set<String> nameIndexed = new HashSet<>();
        for (PciCatalog.Index index : leaf.indexes()) {
            if (index.parsed()) {
                nameIndexed.add(index.collection());
            }
        }
        List<RegistryRow> candidates = new ArrayList<>();
        for (RegistryRow row : registry) {
            if (row.collectionId() == null || !row.live() || row.superseded()) {
                continue;
            }
            int n = counts.getOrDefault(row.name(), 0);
            if (n >= b || (nameIndexed.contains(row.name()) && (n == 0 || (long) n * 2 >= b))) {
                candidates.add(row);
            }
        }
        Set<String> unstamped = candidates.isEmpty() ? Set.of() : ids.reads().nullIdCollections(candidates);
        Set<Long> qualifying = new TreeSet<>();
        for (RegistryRow row : candidates) {
            if (!unstamped.contains(row.name())) {
                qualifying.add(row.collectionId());
            }
        }
        if (qualifying.isEmpty()) {
            return Optional.empty();
        }
        return Optional.of(new LeafRequiredSet(qualifying, qualifying.size(), settings.maxPerLeaf(), now));
    }
}
