// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.vectors.PciReconcilePlanner.IdPlanInputs;
import dev.nexus.service.vectors.PciReconcilePlanner.RegistryRow;
import org.junit.jupiter.api.Test;

import java.time.Instant;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;

import static dev.nexus.service.vectors.PciPlannerFixtures.MODEL;
import static dev.nexus.service.vectors.PciPlannerFixtures.TENANT;
import static dev.nexus.service.vectors.PciPlannerFixtures.leaf;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 (nexus-w47y6.14, critique SB3): a leaf whose gate 2 holds and whose collections are all too small to qualify has a computed required
 * set of zero ids. Published, it would open the gate over no collection, and a multi-collection search the router sends to the walk (the
 * sum is over T although every collection is small) would answer as exact arms: the exact bins of Alternative 3, rejected on warm cost. The
 * computed-empty set publishes nothing new (the pass only upserts, so an older row of the leaf ages out after {@code 3 * period + readBound}),
 * and once there is no row the leaf reads {@code no_snapshot} and the search takes today's single statement.
 */
class LeafRequiredSetComputedEmptyTest {

    private static final Instant NOW = Instant.parse("2026-12-16T00:00:00Z");
    /** Production's B: the default NX_SEARCH_PCI_BUILD_MIN_ROWS. */
    private static final PciSettings DEFAULT_B = new PciSettings(true, 20_000, 600, 16, null, false);
    private static final IdPlanInputs GATE2 = new IdPlanInputs(true, Set.of());

    private static RegistryRow liveWithId(String name, long id) {
        return new RegistryRow(name, "live", "", id);
    }

    /** Twenty collections of 1,000 rows each: 20,000 together, none near B. */
    private static Map<String, Integer> smallCollections(List<RegistryRow> registry) {
        Map<String, Integer> counts = new HashMap<>();
        registry.forEach(r -> counts.put(r.name(), 1_000));
        return counts;
    }

    @Test
    void aLeafOfSmallCollectionsAtDefaultB_computesNoSet() {
        var registry = java.util.stream.IntStream.rangeClosed(1, 20).mapToObj(i -> liveWithId("c" + i, i)).toList();

        Optional<LeafRequiredSet> set = LeafRequiredSet.of(leaf(), smallCollections(registry), registry, DEFAULT_B, GATE2, NOW);

        assertThat(set).as("zero qualifiers: nothing to require, so nothing to publish").isEmpty();
    }

    /** The planner reads that as no_snapshot, never as a partition over zero required collections. */
    @Test
    void thePlannerAnswersNoSnapshot_forAComputedEmptySet() {
        var registry = java.util.stream.IntStream.rangeClosed(1, 3).mapToObj(i -> liveWithId("c" + i, i)).toList();
        Optional<LeafRequiredSet> set = LeafRequiredSet.of(leaf(), smallCollections(registry), registry, DEFAULT_B, GATE2, NOW);
        var selection = registry.stream().map(r -> new SearchPartitionPlanner.Selected(r.name(), r.collectionId())).toList();

        var plan = SearchPartitionPlanner.plan(true, MODEL, TENANT, selection, set, new PciIndexSet() {
            @Override public boolean hasValidIndex(String model, String tenant, String collection) {
                return false;
            }

            @Override public boolean hasValidIdIndex(String model, String tenant, long collectionId) {
                return false;
            }
        });

        assertThat(plan.outcome()).isEqualTo(SearchPartitionPlanner.Outcome.NO_SNAPSHOT);
        assertThat(plan.arms()).isEmpty();
    }

    /** The control: one collection at B qualifies, so the set exists and carries it. */
    @Test
    void oneQualifier_makesTheSet() {
        var registry = List.of(liveWithId("big", 1), liveWithId("small", 2));

        Optional<LeafRequiredSet> set = LeafRequiredSet.of(leaf(), Map.of("big", 20_000, "small", 10), registry, DEFAULT_B, GATE2, NOW);

        assertThat(set).isPresent();
        assertThat(set.get().collectionIds()).containsExactly(1L);
    }

    /** A qualifier with a null-id row is dropped from the set; when it was the only one the set is empty too. */
    @Test
    void aSoleQualifierWithANullIdRow_leavesTheSetEmpty() {
        var registry = List.of(liveWithId("big", 1));

        Optional<LeafRequiredSet> set = LeafRequiredSet.of(leaf(), Map.of("big", 20_000), registry, DEFAULT_B,
            new IdPlanInputs(true, Set.of("big")), NOW);

        assertThat(set).isEmpty();
    }
}
