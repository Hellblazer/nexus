// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.vectors.PciCatalog.Index;
import dev.nexus.service.vectors.PciCatalog.Leaf;

import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * What the recall canary measures after a pass, apart from {@link PciReconciler} (which is at its size cap). Moved whole, no behaviour change
 * (nexus-zzbtl): {@link #of} is the target list {@code runCanaries} built inline, {@link #family} the {@code canaryFamily} of a leaf.
 */
final class PciCanaryTargets {

    private PciCanaryTargets() { }

    /**
     * The family the serving statement selects by. Before gate 3 has latched, every valid name index the snapshot lists that the pass did not
     * drop; once it has, the valid id indexes; and every index the pass built, of either family.
     */
    static List<PciCanary.Target> of(PciCatalog.Snapshot snapshot, Set<String> droppedIndexes, boolean gate3, Map<String, String> idLabels,
                                     Collection<PciCanary.Target> built) {
        Map<String, PciCanary.Target> targets = new LinkedHashMap<>();
        for (Leaf leaf : snapshot.leaves()) {
            if (leaf.model() == null || leaf.tenant() == null) {
                continue;
            }
            for (Index index : leaf.indexes()) {
                if (!index.valid() || droppedIndexes.contains(index.name())) {
                    continue;
                }
                if (!gate3 && index.parsed()) {
                    targets.put(index.name(), new PciCanary.Target(PciReconciler.leafId(leaf), leaf.tenant(), leaf.model(),
                        index.collection(), index.name()));
                } else if (gate3 && index.idParsed()) {
                    // Latched: the name family retires, the serving statement selects by id, so the canary follows it. The label is the
                    // registry's current one for the id, read by this pass's counting transaction; an id it did not read is not measured.
                    String label = PciReindexPhase.idLabel(idLabels, leaf, index.collectionId());
                    if (label != null) {
                        targets.put(index.name(), new PciCanary.Target(PciReconciler.leafId(leaf), leaf.tenant(), leaf.model(), label,
                            index.name(), index.collectionId()));
                    }
                }
            }
        }
        for (PciCanary.Target b : built) {
            targets.put(b.index(), b);
        }
        return List.copyOf(targets.values());
    }

    /** The names of the leaf's valid indexes the canary measures and the plan keeps: the id-predicate ones once the latch holds, the name-predicate ones before. */
    static List<String> family(Leaf leaf, Set<String> dropping, boolean latched) {
        return leaf.indexes().stream()
            .filter(i -> (latched ? i.idParsed() : i.parsed()) && i.valid() && !dropping.contains(i.name())).map(Index::name).toList();
    }
}
