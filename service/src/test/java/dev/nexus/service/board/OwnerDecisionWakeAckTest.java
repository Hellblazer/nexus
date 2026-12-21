// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.board;

import org.junit.jupiter.api.Test;

import java.time.Duration;
import java.time.Instant;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-gpuil, the engine half. An owner ack counts only when it was written at or after the start of the current
 * episode (the owner row's {@code episode_at}), and an ack with {@code via=wake} is "seen", not "taken": the row's own
 * deadline and the half-deadline nudge stand, and only a hand ack (no {@code via}) holds the red for the stall window.
 *
 * <p>Layout as in {@code OwnerDecisionAuditTest}: A pushed X, C pushed Y, Y is red, so A owns it, C is next up, the
 * deadline is 20 minutes and the stall window three of them.
 */
class OwnerDecisionWakeAckTest {

    private static final Instant EPISODE = OwnerFixture.T0.plus(Duration.ofHours(1));

    private OwnerFixture openRed() {
        OwnerFixture f = new OwnerFixture().seat("A").seat("C");
        f.push("X", "G0", "A").push("Y", "X", "C").done("Y", "failure");
        f.recordNow(f.decide());
        return f;
    }

    private static Instant after(long minutes) {
        return EPISODE.plus(Duration.ofMinutes(minutes));
    }

    // ── the episode rule ─────────────────────────────────────────────────────────────────────────────────────

    @Test
    void anAckWrittenBeforeTheCurrentEpisodeIsIgnoredAndTheRedIsHandedOnAtTheOriginalDeadline() {
        OwnerFixture f = new OwnerFixture().seat("A").seat("C");
        f.push("X", "G0", "A").push("Y", "X", "C");
        f.at(after(-30)).ack("A", "Y");                  // an earlier episode's ack: same owner, same tip
        f.done("Y", "failure");
        f.now(after(0));
        f.recordNow(f.decide());
        f.now(after(5));

        OwnerDecision.Decision early = f.onDeadline();
        assertThat(early.deadline()).as("the stale ack moved no timer").isEqualTo(after(20));
        assertThat(early.nudgeAt()).as("and the nudge is still pending").isEqualTo(after(10));

        f.now(after(21));
        assertThat(OwnerFixture.bodyOf(f.onDeadline().post())).containsEntry("reason", "handoff").containsEntry("owner", "C");
    }

    @Test
    void anAckFromAfterTheEpisodeStartStillCountsAcrossARefreshOfTheRow() {
        OwnerFixture f = openRed();
        f.at(after(5)).ack("A", "Y");
        f.at(after(15)).push("Z", "Y", null).done("Z", "failure");   // an unattributed newer red tip, same earliest suspect: a refresh
        f.now(after(16));
        OwnerDecision.Decision refresh = f.decide();
        assertThat(OwnerFixture.bodyOf(refresh.post())).containsEntry("refresh", true);
        f.recordNow(refresh);
        f.now(after(30));

        OwnerDecision.Decision d = f.onDeadline();

        assertThat(d.post()).as("the refresh keeps the episode, so the ack from inside it still holds the red").isNull();
        assertThat(d.deadline()).isEqualTo(after(5).plus(Duration.ofMinutes(60)));
    }

    // ── a wake ack is seen, not taken ────────────────────────────────────────────────────────────────────────

    @Test
    void aWakeAckKeepsTheOriginalDeadlineAndTheNudgeAndTheRedIsHandedOnAtTheDeadline() {
        OwnerFixture f = openRed();
        f.at(after(2)).ackVia("A", "Y", "sA", "wake");
        f.now(after(9));

        OwnerDecision.Decision before = f.onDeadline();
        assertThat(before.post()).isNull();
        assertThat(before.deadline()).as("the row's own deadline, not the stall window").isEqualTo(after(20));
        assertThat(before.nudgeAt()).as("the nudge to next up still fires at half the deadline").isEqualTo(after(10));

        f.now(after(11));
        OwnerDecision.Decision nudge = f.onDeadline();
        assertThat(nudge.post().kind()).isEqualTo("nudge");
        assertThat(OwnerFixture.bodyOf(nudge.post())).containsEntry("next", "C").containsEntry("owner", "A");
        f.recordNow(nudge);

        f.now(after(21));
        assertThat(OwnerFixture.bodyOf(f.onDeadline().post())).as("nobody took it by hand: it goes to next up")
            .containsEntry("reason", "handoff").containsEntry("owner", "C");
    }

    @Test
    void aHandAckAfterAWakeAckTakesTheFullStallWindow() {
        OwnerFixture f = openRed();
        f.at(after(2)).ackVia("A", "Y", "sA", "wake");
        f.at(after(5)).ack("A", "Y");
        f.now(after(21));

        OwnerDecision.Decision d = f.onDeadline();

        assertThat(d.post()).as("past the 20-minute deadline, the hand ack holds the red").isNull();
        assertThat(d.deadline()).as("three deadlines from the hand ack, not from the wake ack").isEqualTo(after(5).plus(Duration.ofMinutes(60)));
        assertThat(d.nudgeAt()).isNull();
    }

    @Test
    void aHandAckBeforeAWakeAckIsNotWeakenedByIt() {
        OwnerFixture f = openRed();
        f.at(after(2)).ack("A", "Y");
        f.at(after(5)).ackVia("A", "Y", "sA", "wake");
        f.now(after(21));

        OwnerDecision.Decision d = f.onDeadline();

        assertThat(d.post()).isNull();
        assertThat(d.deadline()).isEqualTo(after(2).plus(Duration.ofMinutes(60)));
    }

    @Test
    void aHandAckAloneIsAsItWas() {
        OwnerFixture f = openRed();
        f.at(after(5)).ack("A", "Y");
        f.now(after(21));

        OwnerDecision.Decision d = f.onDeadline();

        assertThat(d.post()).isNull();
        assertThat(d.deadline()).isEqualTo(after(5).plus(Duration.ofMinutes(60)));
        assertThat(d.nudgeAt()).as("an acknowledged red is not nudged").isNull();
        f.now(after(66));
        assertThat(OwnerFixture.bodyOf(f.onDeadline().post())).containsEntry("reason", "escalated").containsEntry("stalled", true);
    }

    @Test
    void aSecondWakeAckChangesNothing() {
        OwnerFixture one = openRed();
        one.at(after(2)).ackVia("A", "Y", "sA", "wake");
        OwnerFixture two = openRed();
        two.at(after(2)).ackVia("A", "Y", "sA", "wake");
        two.at(after(8)).ackVia("A", "Y", "sA", "wake");
        one.now(after(12));
        two.now(after(12));

        OwnerDecision.Decision a = one.onDeadline();
        OwnerDecision.Decision b = two.onDeadline();

        assertThat(b.deadline()).isEqualTo(a.deadline()).isEqualTo(after(20));
        assertThat(b.nudgeAt()).isEqualTo(a.nudgeAt());
    }

    // ── a peer cannot use the marker to take or to hold the red ─────────────────────────────────────────────

    @Test
    void anAckFromAnyoneButTheOwnerCountsForNothingWhateverItsViaSays() {
        OwnerFixture f = openRed();
        f.at(after(2)).ack("C", "Y");                           // next up, no via
        f.at(after(3)).ackVia("C", "Y", "sC", "wake");          // next up, forging the wake marker
        f.at(after(4)).ackVia("C", "Y", "sC", "hand");          // next up, any other via
        f.now(after(21));

        OwnerDecision.Decision d = f.onDeadline();

        assertThat(OwnerFixture.bodyOf(d.post())).as("the red went on at the deadline; no peer's ack held it")
            .containsEntry("reason", "handoff").containsEntry("owner", "C");
    }

    @Test
    void anOwnersViaOtherThanWakeCountsAsAHandAckAndAViaSpoofOnlyDemotesTheOwnersOwnAck() {
        OwnerFixture f = openRed();
        f.at(after(2)).ackVia("A", "Y", "sA", "hand");
        f.now(after(21));
        assertThat(f.onDeadline().post()).as("any via but wake is a hand ack").isNull();

        OwnerFixture demoted = openRed();
        demoted.at(after(2)).ackVia("A", "Y", "sA", "wake");
        demoted.now(after(21));
        assertThat(OwnerFixture.bodyOf(demoted.onDeadline().post())).containsEntry("reason", "handoff");
    }

    // ── the fail-safe reads the same rule ───────────────────────────────────────────────────────────────────

    @Test
    void theFailSafeDoesNotCountAWakeAckOrAnAckFromBeforeTheEpisode() {
        OwnerFixture wake = openRed();
        wake.at(after(2)).ackVia("A", "Y", "sA", "wake");
        OwnerDecision.Input w = wake.input();
        assertThat(OwnerDecision.failSafeDue(w.group(), w.ids(), OwnerFixture.BASE, w.owners()))
            .as("a wake ack leaves the fail-safe at the row's deadline").isEqualTo(after(20));

        OwnerFixture stale = new OwnerFixture().seat("A").seat("C");
        stale.push("X", "G0", "A").push("Y", "X", "C");
        stale.at(after(-30)).ack("A", "Y");
        stale.done("Y", "failure");
        stale.now(after(0));
        stale.recordNow(stale.decide());
        OwnerDecision.Input s = stale.input();
        assertThat(OwnerDecision.failSafeDue(s.group(), s.ids(), OwnerFixture.BASE, s.owners()))
            .as("a stale ack leaves the fail-safe at the row's deadline").isEqualTo(after(20));

        OwnerFixture hand = openRed();
        hand.at(after(2)).ack("A", "Y");
        OwnerDecision.Input h = hand.input();
        assertThat(OwnerDecision.failSafeDue(h.group(), h.ids(), OwnerFixture.BASE, h.owners()))
            .as("a hand ack moves it to the stall window").isEqualTo(after(2).plus(Duration.ofMinutes(60)));
    }

    // ── boundaries, the identity-read-down path and a re-red of the same tip ────────────────────────────────

    @Test
    void anAckWrittenExactlyAtEpisodeAtCounts() {
        OwnerFixture f = openRed();
        f.at(after(0)).ack("A", "Y");                          // the owner row's episode_at is EPISODE
        f.now(after(21));

        OwnerDecision.Decision d = f.onDeadline();

        assertThat(d.post()).isNull();
        assertThat(d.deadline()).as("the ack at the boundary takes the stall window").isEqualTo(after(0).plus(Duration.ofMinutes(60)));
    }

    @Test
    void anAckOneMillisecondBeforeEpisodeAtDoesNotCount() {
        OwnerFixture f = openRed();
        f.at(EPISODE.minusMillis(1)).ack("A", "Y");
        f.now(after(21));

        assertThat(OwnerFixture.bodyOf(f.onDeadline().post())).containsEntry("reason", "handoff");
    }

    @Test
    void withNoIdentityReadTheFailSafeAndAckOnTipCountOnlyATakenAckFromTheCurrentEpisode() {
        OwnerFixture hand = openRed();
        hand.at(after(2)).ack("A", "Y");
        assertThat(OwnerDecision.failSafeDue(hand.input().group(), null, OwnerFixture.BASE, hand.input().owners()))
            .as("a hand ack counts on the from path").isEqualTo(after(2).plus(Duration.ofMinutes(60)));
        assertThat(OwnerDecision.ackOnTip(hand.input().owners())).isTrue();

        OwnerFixture wake = openRed();
        wake.at(after(2)).ackVia("A", "Y", "sA", "wake");
        assertThat(OwnerDecision.failSafeDue(wake.input().group(), null, OwnerFixture.BASE, wake.input().owners()))
            .as("a wake ack is not taken on the from path either").isEqualTo(after(20));
        assertThat(OwnerDecision.ackOnTip(wake.input().owners())).isFalse();

        OwnerFixture stale = new OwnerFixture().seat("A").seat("C");
        stale.push("X", "G0", "A").push("Y", "X", "C");
        stale.at(after(-30)).ack("A", "Y");
        stale.done("Y", "failure");
        stale.now(after(0));
        stale.recordNow(stale.decide());
        assertThat(OwnerDecision.failSafeDue(stale.input().group(), null, OwnerFixture.BASE, stale.input().owners()))
            .as("a stale ack is not counted on the from path").isEqualTo(after(20));
        assertThat(OwnerDecision.ackOnTip(stale.input().owners())).isFalse();

        OwnerFixture both = openRed();
        both.at(after(2)).ackVia("A", "Y", "sA", "wake");
        both.at(after(4)).ack("A", "Y");
        assertThat(OwnerDecision.ackOnTip(both.input().owners())).as("a hand ack after a wake ack is on the tip").isTrue();
    }

    @Test
    void anAckOfAnEarlierRedOnTheSameTipAndOwnerDoesNotHoldTheRedThatFollowsItsClear() {
        OwnerFixture f = openRed();
        f.at(after(2)).ack("A", "Y");                          // the first red's ack, same owner, same tip
        f.at(after(30)).done("Y", "success");                  // a rerun of Y goes green: the red clears
        f.now(after(31));
        OwnerDecision.Decision clear = f.decide();
        assertThat(clear.post().kind()).isEqualTo("clear");
        f.recordNow(clear);
        f.at(after(60)).done("Y", "failure");                  // and goes red again: a new episode on the same tip
        f.now(after(61));
        OwnerDecision.Decision again = f.decide();
        assertThat(OwnerFixture.bodyOf(again.post())).containsEntry("owner", "A");
        f.recordNow(again);
        f.now(after(82));

        OwnerDecision.Decision d = f.onDeadline();

        assertThat(OwnerFixture.bodyOf(d.post())).as("the old ack holds nothing of the new episode")
            .containsEntry("reason", "handoff").containsEntry("owner", "C");
    }
}
