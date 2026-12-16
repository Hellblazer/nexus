// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

import java.time.Instant;

/**
 * {@link Rdr229P40bPciSupport#canaryFailures}: what the P4.0 stage B PCI worker tests take from a canary run. The RED read of CI run 49629198152
 * (queries=10, min_recall 0.9750, mean_recall 0.9986, top1_misses=1) is accepted; an unmeasured run, a run under the recall floor, a run
 * with more than two top-1 misses, a run with no queries and a result that is not the after-build measurement are not.
 */
class Rdr229P40bPciCanaryFailuresTest {

    private static final PciCanary.Target TARGET = new PciCanary.Target("nexus.chunks_minilm", "t", Rdr229P40bPciSupport.M384, "c", "pci_x");

    private static PciCanary.Result measured(PciCanary.State state, int queries, double min, double mean, int top1Misses) {
        return new PciCanary.Result(TARGET, "after_build", state, null, queries, min, mean, top1Misses, Instant.EPOCH, null, null);
    }

    @Test
    void greenPasses() {
        assertThat(Rdr229P40bPciSupport.canaryFailures("x", measured(PciCanary.State.GREEN, 10, 0.975, 0.9984, 0))).isEmpty();
    }

    @Test
    void aRedFromOneTopOneMissOfTheBuildPasses() {
        assertThat(Rdr229P40bPciSupport.canaryFailures("x", measured(PciCanary.State.RED, 10, 0.9750, 0.9986, 1))).isEmpty();
    }

    @Test
    void aBroadLossOfTopOnesFailsEvenAboveTheFloor() {
        assertThat(Rdr229P40bPciSupport.canaryFailures("x", measured(PciCanary.State.RED, 10, 0.95, 0.98, Rdr229P40bPciSupport.CANARY_MAX_TOP1_MISSES)))
            .isEmpty();
        assertThat(Rdr229P40bPciSupport.canaryFailures("x", measured(PciCanary.State.RED, 10, 0.95, 0.98, Rdr229P40bPciSupport.CANARY_MAX_TOP1_MISSES + 1)))
            .singleElement().asString().contains("top-1");
    }

    @Test
    void aRemeasureInPlaceOfTheAfterBuildResultFails() {
        var r = new PciCanary.Result(TARGET, "daily", PciCanary.State.GREEN, null, 10, 1.0, 1.0, 0, Instant.EPOCH, null, null);
        assertThat(Rdr229P40bPciSupport.canaryFailures("x", r)).isEmpty();
        assertThat(Rdr229P40bPciSupport.afterBuildCanaryFailures("x", r)).singleElement().asString().contains("after the build");
    }

    @Test
    void aCanaryThatReadNoChunkFails() {
        assertThat(Rdr229P40bPciSupport.canaryFailures("x", measured(PciCanary.State.RED, 10, 0.0, 0.0, 10)))
            .singleElement().asString().contains("recall is below");
    }

    @Test
    void theFloorIsInclusive() {
        double floor = Rdr229P40bPciSupport.CANARY_RECALL_FLOOR;
        assertThat(Rdr229P40bPciSupport.canaryFailures("x", measured(PciCanary.State.RED, 10, floor, floor, 1))).isEmpty();
        assertThat(Rdr229P40bPciSupport.canaryFailures("x", measured(PciCanary.State.RED, 10, floor, Math.nextDown(floor), 1)))
            .singleElement().asString().contains("recall is below");
    }

    @Test
    void anUnmeasuredRunFails() {
        var r = new PciCanary.Result(TARGET, "after_build", PciCanary.State.UNMEASURED, PciCanary.ERROR, 10, null, null, 0, Instant.EPOCH, null, "boom");
        assertThat(Rdr229P40bPciSupport.canaryFailures("x", r)).singleElement().asString().contains("did not measure");
    }

    @Test
    void aRunWithNoQueriesFails() {
        assertThat(Rdr229P40bPciSupport.canaryFailures("x", measured(PciCanary.State.GREEN, 0, 1.0, 1.0, 0)))
            .singleElement().asString().contains("no queries");
    }
}
