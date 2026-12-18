// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.vectors.PciReconcilePlanner.RegistryRow;
import org.junit.jupiter.api.Test;

import java.util.HashMap;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.vectors.PciPlannerFixtures.B;
import static dev.nexus.service.vectors.PciPlannerFixtures.leaf;
import static dev.nexus.service.vectors.PciPlannerFixtures.valid;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 (nexus-w47y6.14 for nexus-w47y6.15): the per-leaf line of the row counts of the collections that have no per-collection index,
 * the figures Step 3b sizes from. A collection with a valid name index or a valid id index is not on it; the line is bounded.
 */
class PciUnindexedLogTest {

    private static RegistryRow row(String name, long id) {
        return new RegistryRow(name, "live", "", id);
    }

    private static PciCatalog.Index validId(long id) {
        return new PciCatalog.Index(PciCatalog.indexNameById("m", "t", id), true, null, null, null, null, id);
    }

    @Test
    void theLineNamesTheCollectionsWithNoIndex_withTheirCounts_andLeavesOutTheIndexedOnes() {
        var registry = List.of(row("nameIdx", 1), row("idIdx", 2), row("bare", 3), row("tiny", 4));
        Map<String, Integer> counts = Map.of("nameIdx", B + 1, "idIdx", B + 1, "bare", B + 1, "tiny", 7);

        String line = PciUnindexedLog.line(leaf(valid("nameIdx"), validId(2)), counts, registry, B);

        assertThat(line).startsWith("event=pci_unindexed_counts leaf=").contains(" collections=2 ").contains(" rows_total=" + (B + 1 + 7))
            .contains(" count_cap=" + (B + 1)).contains(" rows=bare:" + (B + 1) + ",tiny:7");
        assertThat(line).doesNotContain("nameIdx:").doesNotContain("idIdx:");
    }

    @Test
    void anInvalidIndexIsNoIndex() {
        var registry = List.of(row("half", 1));
        var invalidName = PciPlannerFixtures.invalid("half");

        String line = PciUnindexedLog.line(leaf(invalidName), Map.of("half", 50), registry, B);

        assertThat(line).contains(" collections=1 ").contains(" rows=half:50");
    }

    @Test
    void whenEveryCountedCollectionHasAnIndex_thereIsNoLine() {
        var registry = List.of(row("a", 1));

        assertThat(PciUnindexedLog.line(leaf(valid("a")), Map.of("a", 10), registry, B)).isNull();
    }

    @Test
    void theLineIsBounded_theLargestAreNamed_theTotalsCoverAll() {
        List<RegistryRow> registry = new java.util.ArrayList<>();
        Map<String, Integer> counts = new HashMap<>();
        long total = 0;
        for (int i = 1; i <= 25; i++) {
            registry.add(row("c" + i, i));
            counts.put("c" + i, i * 10);
            total += i * 10L;
        }

        String line = PciUnindexedLog.line(leaf(), counts, registry, B);

        assertThat(line).contains(" collections=25 ").contains(" rows_total=" + total).contains(" shown=" + PciUnindexedLog.MAX_NAMES);
        String rows = line.substring(line.indexOf(" rows=") + " rows=".length());
        assertThat(rows.split(",")).hasSize(PciUnindexedLog.MAX_NAMES);
        assertThat(rows).startsWith("c25:250,c24:240").doesNotContain("c5:50,").doesNotContain("c1:10");
    }
}
