// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.vectors.PciCatalog;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.stream.IntStream;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 (nexus-w47y6.19), Sam's ruling of 2026-12-22 (T2 {@code nexus/sam-rdr270-old-indexes-2026-12-22}): a per-collection index is an arm
 * only when its anchor records a build at m 16 and ef_construction at least 200. Any other collection takes the route it takes with no
 * PCI, and the decision line says how many indexes were left out. The fixture is {@link PartitionSearchFixture}'s (a P collection holds 12
 * rows, an L collection 30, the router threshold is 20), so a left-out L collection walks wide on the shared index and a left-out P
 * collection is exact: those are the routes the arm lines show.
 */
class SearchPartitionBuildGateIntegrationTest extends PartitionSearchFixture {

    private static List<String> p(int... idx) {
        return IntStream.of(idx).mapToObj(P::get).toList();
    }

    private void assertDecision(String outcome, int gated) {
        assertThat(decisions()).as("one decision line per trigger search").hasSize(1);
        Map<String, String> d = kv(decisions().get(0));
        assertThat(d.get("outcome")).isEqualTo(outcome);
        assertThat(d.get("build_gated")).as("the valid indexes the gate left out: " + decisions()).isEqualTo(Integer.toString(gated));
    }

    /** 16/200 is the build the D4 benchmark measured, and 16/400 is the red-canary remedy's: both are arms, nothing is left out. */
    @Test
    void indexesBuiltAt16x200AndAbove_areArms_nothingIsGated() {
        List<String> selection = List.of(L.get(0), L.get(1), L.get(2));
        open(selection);
        pci.builds.put(id(L.get(1)), new PciCatalog.BuildParams(16, 400));

        search(selection);

        assertDecision("partitioned", 0);
        assertThat(decisions().get(0)).doesNotContain("gated_builds=");
        assertThat(arm(L.get(0))).as("a PCI arm walks its own index").containsEntry("walked_wide", "false");
        assertThat(arm(L.get(1))).containsEntry("walked_wide", "false");
        assertThat(kv(partitioned().get(0))).containsEntry("p", "3").containsEntry("o", "0");
    }

    /**
     * An index outside the leaf's required set is still an arm of its own when it is valid; built at 32/200 it is not. The collection is
     * large, so with no PCI its arm walks the shared index wide, which is the route the arm line shows, and it counts in O, not P.
     */
    @Test
    void anOutsideSetIndexAt32x200_isNotAnArm_itsCollectionTakesTheRouteWithNoPci() {
        open(p(0, 1));
        pci.valid.add(id(L.get(0)));
        pci.builds.put(id(L.get(0)), new PciCatalog.BuildParams(32, 200));

        search(List.of(P.get(0), P.get(1), L.get(0)));

        assertDecision("partitioned", 1);
        assertThat(decisions().get(0)).contains("gated_builds=32/200x1");
        assertThat(arm(L.get(0))).as("no PCI: the large collection walks the shared index wide").containsEntry("exact", "false")
            .containsEntry("walked_wide", "true");
        assertThat(kv(partitioned().get(0))).containsEntry("p", "2").containsEntry("o", "1");
    }

    /** The control of the test above: the same index at 16/200 is a PCI arm, so the 32/200 result is the gate's doing. */
    @Test
    void theSameOutsideSetIndexAt16x200_isAnArm() {
        open(p(0, 1));
        pci.valid.add(id(L.get(0)));

        search(List.of(P.get(0), P.get(1), L.get(0)));

        assertDecision("partitioned", 0);
        assertThat(arm(L.get(0))).containsEntry("walked_wide", "false");
        assertThat(kv(partitioned().get(0))).containsEntry("p", "3").containsEntry("o", "0");
    }

    /** 16/128 (the unreleased first nexus-w47y6.1 build) is below the ef_construction line. */
    @Test
    void anOutsideSetIndexAt16x128_isNotAnArm() {
        open(p(0, 1));
        pci.valid.add(id(L.get(0)));
        pci.builds.put(id(L.get(0)), new PciCatalog.BuildParams(16, 128));

        search(List.of(P.get(0), P.get(1), L.get(0)));

        assertDecision("partitioned", 1);
        assertThat(decisions().get(0)).contains("gated_builds=16/128x1");
        assertThat(arm(L.get(0))).containsEntry("walked_wide", "true");
    }

    /** An index whose anchor records no build is a legacy 16/64 build, or was adopted at it: not an arm. */
    @Test
    void anOutsideSetIndexWithNoRecordedBuild_isNotAnArm() {
        open(p(0, 1));
        pci.valid.add(id(L.get(0)));
        pci.unrecorded.add(id(L.get(0)));

        search(List.of(P.get(0), P.get(1), L.get(0)));

        assertDecision("partitioned", 1);
        assertThat(decisions().get(0)).contains("gated_builds=unrecordedx1");
        assertThat(arm(L.get(0))).containsEntry("walked_wide", "true");
    }

    /**
     * A member of the leaf's required set that the gate leaves out is a required index that is not usable, as an unbuilt one is: the gate
     * shuts, and the search is today's single statement. The decision line says why.
     */
    @Test
    void aRequiredSetMemberAt32x200_shutsTheGate_andTheLineSaysWhy() {
        open(p(0, 1, 2));
        pci.builds.put(id(P.get(2)), new PciCatalog.BuildParams(32, 200));

        search(p(0, 1, 2));

        assertDecision("gate_shut", 1);
        assertThat(decisions().get(0)).contains("gated_builds=32/200x1");
        assertThat(partitioned()).isEmpty();
        assertThat(arms()).isEmpty();
    }

    /** A required-set member the selection does not name still counts: the gate reads the whole set, and so does the line. */
    @Test
    void aRequiredSetMemberOutsideTheSelection_thatTheGateLeavesOut_isCounted() {
        open(p(0, 1, 2));
        pci.builds.put(id(P.get(2)), new PciCatalog.BuildParams(16, 64));

        search(p(0, 1));

        assertDecision("gate_shut", 1);
        assertThat(decisions().get(0)).contains("gated_builds=16/64x1");
    }

    /** The gate is for the partitioned search: a search of one collection still uses an older index, as it did. */
    @Test
    void aSearchOfOneCollection_stillUsesAnOlderIndex() {
        open(p(0));
        pci.builds.put(id(P.get(0)), new PciCatalog.BuildParams(32, 200));

        List<Map<String, Object>> page = search(p(0));

        assertThat(page).isNotEmpty();
        assertThat(decisions()).as("one collection is not a trigger search: no decision, no gate").isEmpty();
    }

    /** The decision's outcome is the planner's, whatever the gate did: no snapshot is still no snapshot, and the line counts what the gate left out. */
    @Test
    void noSnapshot_isStillNoSnapshot_andTheLineCountsTheLeftOutIndex() {
        open(p(0, 1));
        pci.snapshot = Optional.empty();
        pci.builds.put(id(P.get(1)), new PciCatalog.BuildParams(32, 200));

        search(p(0, 1));

        assertDecision("no_snapshot", 1);
    }
}
