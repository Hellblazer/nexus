// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.Test;

import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.Set;

import static dev.nexus.service.vectors.SearchPartitionPlanner.Outcome;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 (nexus-w47y6.7): the order in which the planner's outcomes win when more than one holds. The order is OFF, OVER_256, NO_SNAPSHOT,
 * OVER_CAP, GATE_SHUT, then PARTITIONED; a search that is both off and over 256 collections is {@code off}, because the switch is what the
 * operator turned and the decision line must say it.
 */
class SearchPartitionPlannerPrecedenceTest {

    static final String M = "minilm-l6-v2-384";
    static final String T = "t";
    static final Instant NOW = Instant.parse("2026-12-16T00:00:00Z");

    private static List<SearchPartitionPlanner.Selected> selection(int n) {
        List<SearchPartitionPlanner.Selected> out = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            out.add(new SearchPartitionPlanner.Selected("c" + i, i));
        }
        return out;
    }

    /** An index set that knows no valid index. */
    private static final PciIndexSet NONE_VALID = PciIndexSet.NONE;

    private static Outcome outcome(boolean enabled, int collections, Optional<LeafRequiredSet> required, PciIndexSet pci) {
        return SearchPartitionPlanner.plan(enabled, M, T, selection(collections), required, pci).outcome();
    }

    @Test
    void off_winsOverEverything() {
        assertThat(outcome(false, 257, Optional.empty(), NONE_VALID)).isEqualTo(Outcome.OFF);
    }

    @Test
    void over256_winsOverNoSnapshot() {
        assertThat(outcome(true, 257, Optional.empty(), NONE_VALID)).isEqualTo(Outcome.OVER_256);
    }

    @Test
    void noSnapshot_winsOverOverCapAndGateShut() {
        assertThat(outcome(true, 3, Optional.empty(), NONE_VALID)).isEqualTo(Outcome.NO_SNAPSHOT);
    }

    @Test
    void overCap_winsOverGateShut() {
        var set = Optional.of(new LeafRequiredSet(Set.of(0L, 1L), 5, 3, NOW));   // 5 qualify, the cap is 3, and no member has an index

        assertThat(outcome(true, 3, set, NONE_VALID)).isEqualTo(Outcome.OVER_CAP);
    }

    @Test
    void exactly256_isNotOver256() {
        var set = Optional.of(new LeafRequiredSet(Set.of(0L), 1, 16, NOW));

        assertThat(outcome(true, 256, set, NONE_VALID)).isEqualTo(Outcome.GATE_SHUT);
    }
}
