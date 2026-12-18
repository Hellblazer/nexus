// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession.PciSettings;
import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;
import java.util.Set;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 (nexus-w47y6.8, nexus-w47y6.14): the read half's holder serves a leaf's required set from the last successful read, answers empty
 * once the sweep's own set has expired and once the row is older than {@code 3 * period + readBound}, and never reads the database to answer.
 * No database: the snapshots are built in memory. The persisted shape is {@code PciLeafRequiredSetSnapshotIntegrationTest}'s.
 */
class PciIndexSweepRequiredSetTest {

    static final String M = "minilm-l6-v2-384";
    static final String T = "sweep-tenant";
    static final PciSettings SETTINGS = new PciSettings(true, 20_000, 600, 16);   // period 600 s
    static final Instant T0 = Instant.parse("2026-12-16T12:00:00Z");
    static final Duration READ_BOUND = Duration.ofSeconds(30);                    // the age bound is 3 * 600 + 30 = 1830 s

    private static PciCatalog.Snapshot snapshotWith(LeafRequiredSet set) {
        var snapshot = new PciCatalog.Snapshot(List.of(new PciCatalog.Leaf("nexus", "chunks_leaf", M, T, List.of())));
        snapshot.attachRequiredSets(Map.of(PciCatalog.leafKey(M, T), set));
        return snapshot;
    }

    private static LeafRequiredSet computedAt(Instant when) {
        return new LeafRequiredSet(Set.of(7L, 8L), 2, 16, when);
    }

    @Test
    void beforeTheFirstRead_noSetIsKnown() {
        var sweep = new PciIndexSweep(() -> snapshotWith(computedAt(T0)), SETTINGS, new TestClock(T0), READ_BOUND);

        assertThat(sweep.requiredSet(M, T)).isEmpty();
    }

    @Test
    void aSetOfTheLastRead_isServed_forTheLeafItWasPublishedFor() {
        var sweep = new PciIndexSweep(() -> snapshotWith(computedAt(T0)), SETTINGS, new TestClock(T0), READ_BOUND);
        sweep.refresh();

        assertThat(sweep.requiredSet(M, T)).hasValueSatisfying(r -> assertThat(r.collectionIds()).containsExactlyInAnyOrder(7L, 8L));
        assertThat(sweep.requiredSet(M, "another-tenant")).as("a set is one leaf's").isEmpty();
        assertThat(sweep.requiredSet("another-model", T)).isEmpty();
    }

    @Test
    void aSetOlderThanThreePeriodsPlusTheReadBound_isNotServed() {
        var clock = new TestClock(T0);
        var sweep = new PciIndexSweep(() -> snapshotWith(computedAt(T0)), SETTINGS, clock, READ_BOUND);
        sweep.refresh();

        clock.set(T0.plusSeconds(1830));
        assertThat(sweep.requiredSet(M, T)).as("at the bound the set still answers").isPresent();

        clock.set(T0.plusSeconds(1831));
        assertThat(sweep.requiredSet(M, T)).as("past it the pass that wrote the row is no longer vouched for").isEmpty();
    }

    @Test
    void aFreshSet_isNotServed_afterTheSweepItselfExpired() {
        var clock = new TestClock(T0);
        // The row is stamped well after the read that carried it, as a pass that ran just before this engine's last read would leave it.
        var sweep = new PciIndexSweep(() -> snapshotWith(computedAt(T0.plusSeconds(1000))), SETTINGS, clock, READ_BOUND);
        sweep.refresh();

        clock.set(T0.plusSeconds(1831));   // the sweep's last read is now past 3 * period + readBound; the row itself is 831 s old
        assertThat(sweep.requiredSet(M, T)).isEmpty();
    }

    @Test
    void aReadThatCarriesNoSet_servesNone() {
        var sweep = new PciIndexSweep(() -> new PciCatalog.Snapshot(List.of(new PciCatalog.Leaf("nexus", "chunks_leaf", M, T, List.of()))),
            SETTINGS, new TestClock(T0), READ_BOUND);
        sweep.refresh();

        assertThat(sweep.requiredSet(M, T)).isEmpty();
    }

    private static final class TestClock extends Clock {
        private volatile Instant now;

        TestClock(Instant now) {
            this.now = now;
        }

        void set(Instant t) {
            now = t;
        }

        @Override public ZoneId getZone() {
            return ZoneOffset.UTC;
        }

        @Override public Clock withZone(ZoneId zone) {
            return this;
        }

        @Override public Instant instant() {
            return now;
        }
    }
}
