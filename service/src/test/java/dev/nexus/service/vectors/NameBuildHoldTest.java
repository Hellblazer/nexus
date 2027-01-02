// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

/** nexus-hnpy4: what the reconciler reads before each name build ({@link NameBuildHold}), the reasons it logs, and that an unreadable hold does not hold. */
class NameBuildHoldTest {

    @Test
    void theStopWinsWithGate2_theHoldSkipsWithoutIt_andNothingSkipsByDefault() {
        var ids = new PciIdBuilds();
        assertThat(ids.nameHold.skip(ids, true)).as("nothing wired: the build starts").isNull();

        ids.stopNameBuilds(() -> true);
        assertThat(ids.nameHold.skip(ids, true)).isEqualTo(NameBuildHold.STOPPED);
        assertThat(ids.nameHold.skip(ids, false)).as("the stop needs gate 2").isNull();

        ids.nameHold.when(() -> true);
        assertThat(ids.nameHold.skip(ids, true)).as("the stop is named first").isEqualTo(NameBuildHold.STOPPED);
        assertThat(ids.nameHold.skip(ids, false)).isEqualTo(NameBuildHold.COMPLETION_WAITING);

        ids.nameHold.when(() -> false);
        assertThat(ids.nameHold.skip(ids, false)).isNull();
        ids.nameHold.when(null);
        assertThat(ids.nameHold.skip(ids, false)).as("null clears it").isNull();
    }

    @Test
    void aHoldThatThrows_doesNotHoldTheBuilds() {
        var ids = new PciIdBuilds();
        ids.nameHold.when(() -> {
            throw new IllegalStateException("the worker is gone");
        });
        assertThat(ids.nameHold.skip(ids, false)).isNull();
    }
}
