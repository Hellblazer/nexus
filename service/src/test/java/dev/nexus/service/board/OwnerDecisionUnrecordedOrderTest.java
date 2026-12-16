// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.board;

import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * Two tips with no push record (a hand push, a back-merge) are ordered by the time of each one's first verdict post.
 * A late re-post of an older tip's done row (the adapter posts again once a carried run settles) must not move that
 * tip past a later one.
 */
class OwnerDecisionUnrecordedOrderTest {

    @Test
    void aLateGreenRepostOfAnEarlierUnrecordedTipDoesNotClearTheRedOnALaterOne() {
        OwnerFixture f = new OwnerFixture().seat("A");
        f.done("X", "success").done("Y", "failure");
        OwnerDecision.Decision raised = f.decide();
        assertThat(raised.post()).as("Y, the later tip, is red").isNotNull();
        assertThat(raised.post().kind()).isNotEqualTo("clear");
        f.recordNow(raised);

        f.done("X", "success");   // the adapter posts X's done row again, after Y's red

        assertThat(f.decide().post())
            .as("Y is still the newest tip with a verdict and it is red: X's re-post clears nothing")
            .isNull();
    }

    @Test
    void aLateRedRepostOfAnEarlierUnrecordedTipDoesNotRaiseAgainstALaterGreen() {
        OwnerFixture f = new OwnerFixture().seat("A");
        f.done("X", "failure").done("Y", "success");
        assertThat(f.decide().post()).as("Y, the later tip, is green").isNull();

        f.done("X", "failure");   // re-posted after Y's green

        assertThat(f.decide().post()).as("Y is still the newest tip with a verdict and it is green").isNull();
    }
}
