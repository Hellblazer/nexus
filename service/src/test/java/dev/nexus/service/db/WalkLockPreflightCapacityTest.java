// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

/** F13 measurements on the bundled PostgreSQL 19.0, nexus-3rc7t.5 and .33. */
class WalkLockPreflightCapacityTest {
    @Test
    void countsTheMeasuredSlotsOn19AndPreservesTheOlderLowerBound() {
        // connections, autovacuum slots (or workers on 17), worker processes, WAL senders, prepared transactions
        for (int version : new int[] {170012, 180000, 200000}) {
            assertThat(WalkLockPreflight.lockSlots(version, 20, 3, 8, 10, 0)).isEqualTo(42);
        }
        assertThat(WalkLockPreflight.lockSlots(190000, 20, 16, 8, 10, 0)).isEqualTo(56);
        assertThat(WalkLockPreflight.lockSlots(190001, 50, 3, 8, 10, 5)).isEqualTo(78);
    }

    @Test
    void estimatesCoverMeasuredWalksWithinTheCorrespondingLockBudgets() {
        long pg17 = WalkLockPreflight.lockSlots(170012, 20, 3, 8, 10, 0);
        long pg19 = WalkLockPreflight.lockSlots(190000, 20, 16, 8, 10, 0);
        for (long perTransaction : new long[] {128, 256}) {
            assertThat(WalkLockPreflight.estimatedLocks(4, 168)).isBetween(3466L, perTransaction * pg17);
            assertThat(WalkLockPreflight.estimatedLocks(7, 70)).isBetween(1899L, perTransaction * pg17);
            assertThat(WalkLockPreflight.estimatedLocks(4, 312)).isBetween(6249L, perTransaction * pg19);
        }
        // F13 measured 5,504 shared lock entries with three autovacuum slots.
        // Crediting a third special worker would also admit 34 tenants (5,588 locks).
        long small = 128 * WalkLockPreflight.lockSlots(190000, 20, 3, 8, 10, 0);
        assertThat(small).isEqualTo(5504);
        assertThat(WalkLockPreflight.estimatedLocks(4, 33 * 8)).isLessThanOrEqualTo(small);
        assertThat(WalkLockPreflight.estimatedLocks(4, 34 * 8)).isGreaterThan(small);
        long larger = WalkLockPreflight.estimatedLocks(4, 712);
        assertThat(larger).isGreaterThan(128 * pg19).isBetween(13799L, 256 * pg19);
        assertThat(256 * pg19 - 13799).isEqualTo(537);
    }

    @Test
    void sevenModelWalksFitAtTheLargestAdmittedTenantCountsOn19() {
        // Measured end-of-walk notices on chas, v1.0.3 PG19.0, seven registered models.
        long slots = WalkLockPreflight.lockSlots(190000, 20, 16, 8, 10, 0);
        assertThat(WalkLockPreflight.estimatedLocks(7, 70)).isGreaterThanOrEqualTo(1780);
        assertThat(WalkLockPreflight.estimatedLocks(7, 24 * 14)).isBetween(6701L, 128 * slots);
        assertThat(WalkLockPreflight.estimatedLocks(7, 25 * 14)).isGreaterThan(128 * slots);
        assertThat(WalkLockPreflight.estimatedLocks(7, 51 * 14)).isBetween(13694L, 256 * slots);
        assertThat(WalkLockPreflight.estimatedLocks(7, 52 * 14)).isGreaterThan(256 * slots);
    }
}
