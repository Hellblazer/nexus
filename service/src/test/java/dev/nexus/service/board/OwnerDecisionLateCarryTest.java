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

    // ── what the derivation reads between the green and the descendant ──────────────────────────────────────────────

    /** G green, A red (CI), then X and Y, then D (CI green, carry unknown); X and Y are red on CI/Service CI as given. */
    private OwnerFixture twoIntermediates(String xServiceCi, String yServiceCi) {
        OwnerFixture f = new OwnerFixture().seat("A").seat("B").seat("C");
        f.push("G", "G0", "A").doneWorkflows("G", "success", "success", null, "CI", "success", "Service CI", "success");
        f.push("A", "G", "A").doneWorkflows("A", "failure", "failure", SCI_GREEN, "CI", "failure");
        f.recordNow(f.decide());
        f.push("X", "A", "B").push("Y", "X", "B").push("D", "Y", "C");
        f.doneWorkflows("X", "failure", "failure", null, "CI", "success", "Service CI", xServiceCi);
        f.doneWorkflows("Y", "failure", "failure", null, "CI", "failure", "Service CI", yServiceCi);
        f.doneWorkflows("D", "success", null, "null", "CI", "success");
        return f;
    }

    @Test
    void ofTwoIntermediatesThatDisagreeOnAWorkflowDidNotRunTheNewerOneAnswers() {
        assertThat(clears(twoIntermediates("failure", "success").decide()))
            .as("Service CI was red on X and green on Y, the newer: it stands green").isTrue();
        assertThat(clears(twoIntermediates("success", "failure").decide()))
            .as("Service CI was green on X and red on Y, the newer: it stands red").isFalse();
    }

    @Test
    void aRedAfterTheDescendantMakesTheDescendantTheGreenAnchorAndTheSuspectsTheTipsAfterIt() {
        OwnerFixture f = incident();
        f.doneWorkflows("B", "failure", "failure", null, "CI", "failure", "Service CI", "success");
        f.push("Z", "D", "B");
        f.doneWorkflows("Z", "failure", "failure", null, "CI", "failure");

        OwnerDecision.Decision d = f.decide();

        assertThat(d.post()).isNotNull();
        assertThat(d.post().kind()).isEqualTo("owner");
        assertThat(d.post().sha()).isEqualTo("Z");
        assertThat(OwnerFixture.bodyOf(d.post()).get("suspects")).as("D's derived green is the anchor, not G")
            .isEqualTo(java.util.List.of("Z"));
    }

    @Test
    void aDescendantOfAResolvedDescendantResolvesOffThatOneAndTheLogNamesBoth() {
        OwnerFixture f = new OwnerFixture().seat("A").seat("B").seat("C");
        f.push("G", "G0", "A").doneWorkflows("G", "success", "success", null, "CI", "success", "Service CI", "success");
        f.push("A", "G", "A").doneWorkflows("A", "failure", "failure", SCI_GREEN, "CI", "failure");
        f.recordNow(f.decide());
        f.push("B", "A", "B").push("D1", "B", "C").push("D2", "D1", "C");
        f.doneWorkflows("B", "failure", "failure", null, "CI", "failure", "Service CI", "success");
        f.doneWorkflows("D1", "success", null, "null", "CI", "success");
        f.doneWorkflows("D2", "success", null, "null", "CI", "success");

        try (LogCapture log = new LogCapture()) {
            OwnerDecision.Decision d = f.decide();

            assertThat(d.post().kind()).isEqualTo("clear");
            assertThat(d.post().sha()).isEqualTo("D2");
            assertThat(log.lines()).containsExactly(
                "event=board_late_carry base=nexus-develop tip=D2 from=D1");
        }
    }

    @Test
    void aClearThroughTheLateReadLogsTheTipAndTheGreenItRestsOn() {
        OwnerFixture f = incident();
        f.doneWorkflows("B", "cancelled", "cancelled", null, "CI", "cancelled", "Service CI", "success");

        try (LogCapture log = new LogCapture()) {
            assertThat(clears(f.decide())).isTrue();

            assertThat(log.lines()).containsExactly("event=board_late_carry base=nexus-develop tip=D from=G");
        }
    }

    @Test
    void anOrdinaryGreenLogsNothing() {
        OwnerFixture f = new OwnerFixture().seat("A");
        f.push("G", "G0", "A").doneWorkflows("G", "failure", "failure", null, "CI", "failure");
        f.recordNow(f.decide());
        f.push("D", "G", "A").doneWorkflows("D", "success", "success", null, "CI", "success");

        try (LogCapture log = new LogCapture()) {
            assertThat(clears(f.decide())).isTrue();

            assertThat(log.lines()).isEmpty();
        }
    }

    @Test
    void aWorkflowCarriedAsNotGreenThatNoTipBetweenRanBlocksTheDerivation() {
        OwnerFixture f = new OwnerFixture().seat("A").seat("B").seat("C");
        f.push("G", "G0", "A").doneWorkflows("G", "success", "success", null, "CI", "success", "Service CI", "success");
        // A is red on CI and its row carries Service CI as failed: no tip between ran Service CI again.
        f.push("A", "G", "A").doneWorkflows("A", "failure", "failure", "[[\"Service CI\",1,\"failure\",\"G\"]]", "CI", "failure");
        f.recordNow(f.decide());
        f.push("B", "A", "B").push("D", "B", "C");
        f.doneWorkflows("B", "failure", "failure", null, "CI", "failure");
        f.doneWorkflows("D", "success", null, "null", "CI", "success");

        assertThat(clears(f.decide())).as("the carried red of Service CI is nobody's to close here").isFalse();
    }

    @Test
    void aRunsListWithFewerEntriesThanItsCountBlocksTheDerivationAndACompleteOneDoesNot() {
        OwnerFixture trimmed = incident();
        trimmed.doneRaw("B", "failure", "failure", "{\"state\":\"concluded\",\"sha\":\"B\",\"n\":3,\"runs\":"
            + "[[1,1,\"CI\",\"failure\"],[2,1,\"Service CI\",\"success\"]]}");
        OwnerFixture whole = incident();
        whole.doneRaw("B", "failure", "failure", "{\"state\":\"concluded\",\"sha\":\"B\",\"n\":2,\"runs\":"
            + "[[1,1,\"CI\",\"failure\"],[2,1,\"Service CI\",\"success\"]]}");

        assertThat(clears(trimmed.decide())).as("a dropped run may be the gated workflow's").isFalse();
        assertThat(clears(whole.decide())).isTrue();
    }

    @Test
    void aDescendantMoreThanMaxLinksAwayFromTheGreenIsNotDerivedAndOneJustInsideIs() {
        // MAX_LINKS is 50 base links read, counted from D; the literals keep the test from moving with the constant.
        assertThat(clears(longChain(48).decide())).as("the green is the 50th link: read").isTrue();
        assertThat(clears(longChain(49).decide())).as("the green is the 51st link: given up").isFalse();
    }

    /** G green, A red, {@code n} cancelled tips, D: the green is {@code n + 2} base links from D. */
    private OwnerFixture longChain(int n) {
        OwnerFixture f = new OwnerFixture().seat("A").seat("C");
        f.push("G", "G0", "A").doneWorkflows("G", "success", "success", null, "CI", "success", "Service CI", "success");
        f.push("A", "G", "A").doneWorkflows("A", "failure", "failure", SCI_GREEN, "CI", "failure");
        f.recordNow(f.decide());
        String prev = "A";
        for (int i = 1; i <= n; i++) {
            f.push("I" + i, prev, "A").doneWorkflows("I" + i, "cancelled", null, null, "CI", "cancelled");
            prev = "I" + i;
        }
        f.push("D", prev, "C").doneWorkflows("D", "success", null, "null", "CI", "success");
        return f;
    }

    @Test
    void aCycleOfBasesLeavesNoVerdict() {
        OwnerFixture f = new OwnerFixture().seat("A").seat("C");
        f.push("D", "B", "C").push("B", "D", "A");
        f.doneWorkflows("B", "failure", "failure", null, "CI", "failure");
        f.doneWorkflows("D", "success", null, "null", "CI", "success");

        assertThat(LateCarry.resolve(PushChain.order(f.pushes, java.util.Map.of()), f.pushes, newest(f), new java.util.LinkedHashMap<>()))
            .isEmpty();
    }

    private static java.util.Map<String, BoardRow> newest(OwnerFixture f) {
        java.util.Map<String, BoardRow> out = new java.util.LinkedHashMap<>();
        f.dones.forEach(d -> out.put(d.sha(), d));
        return out;
    }

    // ── the descendant's own row, and the verdict's life ──────────────────────────────────────────────────────────────

    @Test
    void aDescendantWhoseOwnRunsHoldAFailureIsNotDerivedWhateverItsOutcomeSays() {
        OwnerFixture f = incident();
        f.doneWorkflows("B", "failure", "failure", null, "CI", "failure", "Service CI", "success");
        f.doneWorkflows("D", "success", null, "null", "CI", "success", "Lint", "failure");   // outcome and runs disagree

        assertThat(clears(f.decide())).as("a failure in its own runs is a failure, as DoneVerdict says").isFalse();
    }

    @Test
    void aLaterRedRowOnATipBetweenWithdrawsTheDerivedGreenAndTheRedOpensAgain() {
        OwnerFixture f = incident();
        f.doneWorkflows("B", "cancelled", "cancelled", null, "CI", "cancelled", "Service CI", "success");
        OwnerDecision.Decision cleared = f.decide();
        assertThat(clears(cleared)).isTrue();
        f.recordNow(cleared);
        f.at(OwnerFixture.T0.plus(java.time.Duration.ofHours(2)));   // the rerun lands after every row so far

        f.doneWorkflows("B", "failure", "failure", null, "CI", "failure", "Service CI", "failure");   // a rerun that fails

        OwnerDecision.Decision d = f.decide();
        assertThat(d.post()).as("D's verdict rested on B's earlier row: with B's new row it is gone").isNotNull();
        assertThat(d.post().kind()).isEqualTo("owner");
        assertThat(d.post().sha()).isEqualTo("B");
    }

    /** Collects the info lines this decision logs about the late read. */
    private static final class LogCapture implements AutoCloseable {
        private final ch.qos.logback.classic.Logger logger =
            (ch.qos.logback.classic.Logger) org.slf4j.LoggerFactory.getLogger(OwnerDecision.class);
        private final ch.qos.logback.core.read.ListAppender<ch.qos.logback.classic.spi.ILoggingEvent> appender =
            new ch.qos.logback.core.read.ListAppender<>();

        LogCapture() {
            appender.start();
            logger.addAppender(appender);
        }

        java.util.List<String> lines() {
            return appender.list.stream().map(ch.qos.logback.classic.spi.ILoggingEvent::getFormattedMessage)
                .filter(m -> m.contains("event=board_late_carry")).toList();
        }

        @Override
        public void close() {
            logger.detachAppender(appender);
        }
    }
}
