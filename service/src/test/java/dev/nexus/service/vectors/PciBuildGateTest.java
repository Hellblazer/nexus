// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.Test;

import java.time.Instant;
import java.util.HashMap;
import java.util.Map;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;

/** RDR-270 (nexus-w47y6.19): the build gate of a partitioned search and the set that applies it. No database. */
class PciBuildGateTest {

    private static final Instant NOW = Instant.parse("2026-12-22T00:00:00Z");

    private static PciCatalog.Anchor anchor(PciCatalog.BuildParams build) {
        return new PciCatalog.Anchor(NOW, 100, 1000, PciCatalog.ORIGIN_BUILT).withBuildParams(build);
    }

    private static PciCatalog.BuildParams b(int m, int efc) {
        return new PciCatalog.BuildParams(m, efc);
    }

    @Test
    void m16WithEfConstructionAtLeast200_passes() {
        assertThat(PciBuildGate.passes(Optional.of(anchor(b(16, 200))))).isTrue();
        assertThat(PciBuildGate.passes(Optional.of(anchor(b(16, 400))))).as("the red-canary remedy's rebuild").isTrue();
        assertThat(PciBuildGate.passes(Optional.of(anchor(b(16, 201))))).isTrue();
    }

    @Test
    void anyOtherBuild_fails() {
        assertThat(PciBuildGate.passes(Optional.of(anchor(b(32, 200))))).as("an engine up to 0.1.212's index").isFalse();
        assertThat(PciBuildGate.passes(Optional.of(anchor(b(16, 128))))).as("the unreleased first nexus-w47y6.1 build").isFalse();
        assertThat(PciBuildGate.passes(Optional.of(anchor(b(16, 150))))).isFalse();
        assertThat(PciBuildGate.passes(Optional.of(anchor(b(24, 400))))).as("more m is not more of the measured build").isFalse();
        assertThat(PciBuildGate.passes(Optional.of(anchor(b(8, 400))))).isFalse();
    }

    @Test
    void anAnchorWithNoRecordedBuild_andNoAnchor_fail() {
        assertThat(PciBuildGate.passes(Optional.of(anchor(null))))
            .as("a legacy 16/64 build, or an index adopted at it, records no build").isFalse();
        assertThat(PciBuildGate.passes(Optional.empty())).as("just built, the next pass writes its anchor").isFalse();
    }

    @Test
    void describe_isOneWordWithNoSpaces() {
        assertThat(PciBuildGate.describe(Optional.of(anchor(b(32, 200))))).isEqualTo("32/200");
        assertThat(PciBuildGate.describe(Optional.of(anchor(null)))).isEqualTo("unrecorded");
        assertThat(PciBuildGate.describe(Optional.empty())).isEqualTo("no_anchor");
    }

    /** What an engine builds today must be taken: the gate and {@link PciRedRemedy#NEW_BUILD} cannot drift apart. */
    @Test
    void theBuildThisEngineMakes_andTheRemedysRebuild_pass() {
        assertThat(PciBuildGate.passes(PciRedRemedy.NEW_BUILD)).isTrue();
        assertThat(PciBuildGate.passes(PciRedRemedyPolicy.current().rebuildAt())).as("the remedy in force").isTrue();
        assertThat(PciBuildGate.passes(PciRedRemedy.LEGACY_BUILD)).isFalse();
        for (PciCatalog.BuildParams p : PciRedRemedy.BUILT_PAIRS) {
            assertThat(PciBuildGate.passes(p)).as(p.toString()).isEqualTo(p.efConstruction() >= 200);
        }
    }

    // ---- the set a partitioned search reads ------------------------------------------------------------------------------

    private static class Engine implements PciIndexSet {
        final Map<Long, PciCatalog.Anchor> valid = new HashMap<>();
        final Map<String, PciCatalog.Anchor> validByName = new HashMap<>();

        @Override public boolean hasValidIndex(String model, String tenant, String collection) {
            return validByName.containsKey(collection);
        }

        @Override public Optional<PciCatalog.Anchor> anchor(String model, String tenant, String collection) {
            return Optional.ofNullable(validByName.get(collection));
        }

        @Override public boolean hasValidIdIndex(String model, String tenant, long collectionId) {
            return valid.containsKey(collectionId);
        }

        @Override public Optional<PciCatalog.Anchor> anchorById(String model, String tenant, long collectionId) {
            return Optional.ofNullable(valid.get(collectionId));
        }
    }

    @Test
    void theSet_hidesAnIndexTheGateLeavesOut_andItsAnchor() {
        var engine = new Engine();
        engine.valid.put(1L, anchor(b(16, 200)));
        engine.valid.put(2L, anchor(b(32, 200)));
        engine.valid.put(3L, anchor(null));
        engine.validByName.put("a", anchor(b(16, 400)));
        engine.validByName.put("b", anchor(b(16, 128)));
        var set = new PciPartitionIndexSet(engine);

        assertThat(set.hasValidIdIndex("m", "t", 1L)).isTrue();
        assertThat(set.anchorById("m", "t", 1L)).isPresent();
        assertThat(set.validIdIndex("m", "t", 1L)).isPresent();
        for (long gated : new long[] {2L, 3L}) {
            assertThat(set.hasValidIdIndex("m", "t", gated)).isFalse();
            assertThat(set.validIdIndex("m", "t", gated)).isEmpty();
            assertThat(set.anchorById("m", "t", gated)).as("no anchor, so no exact route either").isEmpty();
            assertThat(set.gatedOutById("m", "t", gated)).isTrue();
        }
        assertThat(set.gatedOutById("m", "t", 1L)).isFalse();
        assertThat(set.gatedOutById("m", "t", 99L)).as("an index the engine holds none of is missing, not gated").isFalse();
        assertThat(set.hasValidIndex("m", "t", "a")).isTrue();
        assertThat(set.hasValidIndex("m", "t", "b")).isFalse();
        assertThat(set.anchor("m", "t", "b")).isEmpty();
        assertThat(set.describeById("m", "t", 2L)).isEqualTo("32/200");
    }

    @Test
    void theSet_passesTheRequiredSetThrough() {
        var engine = new Engine() {
            @Override public Optional<LeafRequiredSet> requiredSet(String model, String tenant) {
                return Optional.of(new LeafRequiredSet(java.util.Set.of(5L), 1, 16, NOW));
            }
        };
        assertThat(new PciPartitionIndexSet(engine).requiredSet("m", "t")).isPresent();
    }
}
