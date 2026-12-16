// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.vectors.PciCatalog.Index;
import dev.nexus.service.vectors.PciCatalog.Leaf;
import dev.nexus.service.vectors.PciReconcilePlanner.RegistryRow;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.ArrayList;
import java.util.Collection;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * RDR-270 (nexus-w47y6.14 for nexus-w47y6.15): the rows of the collections that have no per-collection index, per leaf and per pass, one
 * line each, so the sizing of Step 3b reads them from the engine's own log (the published required set carries ids and counts only).
 *
 * <p>The figures are the ones the reconciler pass already counted for its plan, so the line costs no statement. A count stops at
 * {@code B + 1} rows ({@code count_cap}), or at {@code 2B + 1} for a collection the pass recounted for its build slots: a figure at or
 * above {@code count_cap} says "at least that many". The line is bounded: the {@link #MAX_NAMES} largest collections are named, with the
 * number and the summed rows of all of them; a leaf whose every counted collection has an index logs nothing.
 */
final class PciUnindexedLog {

    private PciUnindexedLog() { }

    private static final Logger log = LoggerFactory.getLogger(PciUnindexedLog.class);

    /** The most collections one line names. */
    static final int MAX_NAMES = 20;

    /** The line for one leaf, or {@code null} when every counted collection has a valid index (nothing to log). */
    static String line(Leaf leaf, Map<String, Integer> counts, Collection<RegistryRow> registry, int buildMinRows) {
        Set<String> indexedNames = new HashSet<>();
        Set<Long> indexedIds = new HashSet<>();
        for (Index index : leaf.indexes()) {
            if (!index.valid()) {
                continue;
            }
            if (index.parsed()) {
                indexedNames.add(index.collection());
            } else if (index.idParsed()) {
                indexedIds.add(index.collectionId());
            }
        }
        List<Map.Entry<String, Integer>> unindexed = new ArrayList<>();
        long total = 0;
        for (Map.Entry<String, Integer> e : counts.entrySet()) {
            Long id = PciIdBuilds.idOfLabel(registry, e.getKey());
            if (indexedNames.contains(e.getKey()) || (id != null && indexedIds.contains(id))) {
                continue;
            }
            unindexed.add(e);
            total += e.getValue();
        }
        if (unindexed.isEmpty()) {
            return null;
        }
        unindexed.sort(Map.Entry.<String, Integer>comparingByValue(Comparator.reverseOrder()).thenComparing(Map.Entry.comparingByKey()));
        StringBuilder named = new StringBuilder();
        int shown = Math.min(MAX_NAMES, unindexed.size());
        for (int i = 0; i < shown; i++) {
            named.append(i == 0 ? "" : ",").append(unindexed.get(i).getKey()).append(':').append(unindexed.get(i).getValue());
        }
        return "event=pci_unindexed_counts leaf=" + PciReconciler.leafId(leaf) + " model=" + leaf.model() + " tenant=" + leaf.tenant()
            + " count_cap=" + (buildMinRows + 1L) + " collections=" + unindexed.size() + " rows_total=" + total + " shown=" + shown
            + " rows=" + named;
    }

    /** Log {@link #line}, if there is one. */
    static void log(Leaf leaf, Map<String, Integer> counts, Collection<RegistryRow> registry, int buildMinRows) {
        String line = line(leaf, counts, registry, buildMinRows);
        if (line != null) {
            log.info("{}", line);
        }
    }
}
