// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.board;

import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * A green on a descendant closes the reds on its ancestors when its carry was unknown at post time (2026-12-16: the red
 * at 78754fad47 stood after 02a3bbe17a went green, because Service CI was still running on 26692cd178 between them, so
 * 02a3bbe17a's done row carried null and was no verdict, and nothing read it again; nexus-xmqr2 was the push that
 * waited on it).
 *
 * <p>Chain: G green, A red (CI), B (CI and Service CI both running when D posts), D green on CI with carried null.
 */
class OwnerDecisionLateCarryTest {

    private static final String SCI_GREEN = "[[\"Service CI\",1,\"success\",\"G\"]]";

    private OwnerFixture incident() {
        OwnerFixture f = new OwnerFixture().seat("A").seat("B").seat("C");
        f.push("G", "G0", "A").doneWorkflows("G", "success", "success", null, "CI", "success", "Service CI", "success");
        f.push("A", "G", "A").doneWorkflows("A", "failure", "failure", SCI_GREEN, "CI", "failure");
        f.recordNow(f.decide());   // the red at A, owned by A
        f.push("B", "A", "B").push("D", "B", "C");
        f.doneWorkflows("D", "success", null, "null", "CI", "success");   // carry in flight: Service CI runs on B
        return f;
    }

    private static boolean clears(OwnerDecision.Decision d) {
        return d.post() != null && "clear".equals(d.post().kind());
    }

    @Test
    void theOpenRedStandsWhileTheCarriedRunIsStillInFlight() {
        OwnerFixture f = incident();

        assertThat(f.decide().post()).as("B has no done row: Service CI's result on develop is not known").isNull();
    }

    @Test
    void theDescendantsGreenClosesTheRedOnceTheInFlightRunSettlesGreenEvenWhenItsOwnTipIsRed() {
        OwnerFixture f = incident();
        // B settles: CI red there (D's CI covers it), Service CI green.
        f.doneWorkflows("B", "failure", "failure", null, "CI", "failure", "Service CI", "success");

        OwnerDecision.Decision d = f.decide();

        assertThat(d.post()).isNotNull();
        assertThat(d.post().kind()).isEqualTo("clear");
        assertThat(d.post().sha()).isEqualTo("D");
    }

    @Test
    void aCancelledInFlightTipWhoseGatedRunIsGreenStillLetsTheDescendantClear() {
        OwnerFixture f = incident();
        f.doneWorkflows("B", "cancelled", "cancelled", null, "CI", "cancelled", "Service CI", "success");

        assertThat(clears(f.decide())).isTrue();
    }

    @Test
    void aRedOfAWorkflowTheDescendantDidNotRunKeepsTheRedOpen() {
        OwnerFixture f = incident();
        f.doneWorkflows("B", "failure", "failure", null, "CI", "success", "Service CI", "failure");

        assertThat(clears(f.decide()))
            .as("Service CI is red on B and D did not run it: the lru2 carry rule still holds").isFalse();
    }

    @Test
    void aTipWithNoPushRecordBetweenTheGreenAndTheDescendantBlocksTheDerivation() {
        OwnerFixture f = new OwnerFixture().seat("A").seat("C");
        f.push("G", "G0", "A").doneWorkflows("G", "success", "success", null, "CI", "success", "Service CI", "success");
        f.push("A", "G", "A").doneWorkflows("A", "failure", "failure", SCI_GREEN, "CI", "failure");
        f.recordNow(f.decide());
        f.push("D", "H", "C");   // H: a hand push nobody recorded, so what ran on it cannot be read
        f.doneWorkflows("D", "success", null, "null", "CI", "success");

        assertThat(f.decide().post()).isNull();
    }

    @Test
    void anUnsettledRunOnAnIntermediateTipBlocksTheDerivation() {
        OwnerFixture f = incident();
        f.doneWorkflows("B", "failure", "failure", null, "CI", "failure", "Service CI", null);   // early failing post

        assertThat(clears(f.decide())).isFalse();
    }

    @Test
    void aWorkflowTheDescendantOnlySkippedDoesNotCoverAnEarlierRedOfIt() {
        OwnerFixture f = new OwnerFixture().seat("A").seat("B").seat("C");
        f.push("G", "G0", "A").doneWorkflows("G", "success", "success", null, "CI", "success", "Service CI", "success");
        f.push("A", "G", "A").doneWorkflows("A", "failure", "failure", SCI_GREEN, "Service CI", "failure");
        f.recordNow(f.decide());
        f.push("B", "A", "B").push("D", "B", "C");
        f.doneWorkflows("B", "failure", "failure", null, "CI", "success", "Service CI", "failure");
        f.doneWorkflows("D", "success", null, "null", "CI", "success", "Service CI", "skipped");

        assertThat(clears(f.decide())).as("a skipped run of a workflow answers nothing for its red, as in the carry rule")
            .isFalse();
    }

    @Test
    void aRedBetweenThatNamesNoFailingRunAndNoNonGreenCarryBlocksTheDerivation() {
        OwnerFixture f = incident();
        // B's row says failure through its branch_outcome, but nothing in it shows which workflow: not known to be covered.
        f.doneWorkflows("B", "success", "failure", null, "CI", "success", "Service CI", "success");

        assertThat(clears(f.decide())).isFalse();
    }

    @Test
    void aDescendantGreenResolvedLateLeavesNoNewEpisodeForTheRedItCovers() {
        OwnerFixture f = new OwnerFixture().seat("A").seat("B").seat("C");
        f.push("G", "G0", "A").doneWorkflows("G", "success", "success", null, "CI", "success", "Service CI", "success");
        f.push("B", "G", "B").push("D", "B", "C");
        f.doneWorkflows("B", "failure", "failure", null, "CI", "failure", "Service CI", "success");
        f.doneWorkflows("D", "success", null, "null", "CI", "success");

        assertThat(f.decide().post()).as("no open row and a green tip: no owner row of any kind").isNull();
    }
}
