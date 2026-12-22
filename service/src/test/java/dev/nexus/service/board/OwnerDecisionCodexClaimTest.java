// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.board;

import dev.nexus.service.db.TokenHashing;
import org.junit.jupiter.api.Test;

import java.time.Duration;
import java.time.Instant;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-o5x5r: a Codex thread that holds the claim code of a push it made owns the red that push caused. The push
 * script writes {@code claim_sha256} into the record of the push, the {@code ci_push_claim} tool adds a later row for
 * the tip with the code in {@code claim}, and the engine counts the claimer as the pusher only when the code hashes to
 * the commitment, the base is the same and not null, and the claimer's stamp maps to an identity.
 *
 * <p>Tests the issue says cannot pass before the change start from push rows and a claim and go through
 * {@link OwnerDecision#decide}, never from an owner row naming the ephemeral: the timers of an owner row already work
 * for any owner, and the one thing that changes is the first decision.
 */
class OwnerDecisionCodexClaimTest {

    private static final Instant E0 = OwnerFixture.T0.plus(Duration.ofHours(1));   // the episode: the fixture's now

    private static Map<String, Object> body(OwnerDecision.Decision d) {
        assertThat(d.post()).isNotNull();
        return OwnerFixture.bodyOf(d.post());
    }

    private static void owns(OwnerDecision.Decision d, String owner, String reason) {
        assertThat(body(d)).containsEntry("owner", owner).containsEntry("reason", reason).containsEntry("refresh", false);
    }

    /** X pushed by a Codex shell (committed, unstamped), claimed by the live ephemeral E, and red. */
    private OwnerFixture claimedRed() {
        OwnerFixture f = new OwnerFixture().ephemeral("E");
        f.pushCommitted("X", "G0", null).claim("X", "G0", OwnerFixture.CODE, "E").done("X", "failure");
        return f;
    }

    /** X committed and never claimed. */
    private OwnerFixture unclaimedRed() {
        OwnerFixture f = new OwnerFixture().ephemeral("E");
        f.pushCommitted("X", "G0", null).done("X", "failure");
        return f;
    }

    @Test
    void theSharedTestVectorHashesTheWayTheScriptAndTheToolDo() {
        // The same code and hash are asserted in tests/scripts/test_git_push_develop_sh_claim.py (shell) and
        // tests/test_ci_push_claim.py (Python): a drift in the hash (a trailing newline, a case) breaks all three.
        assertThat(TokenHashing.sha256Hex(OwnerFixture.CODE)).isEqualTo(OwnerFixture.CODE_SHA256);
    }

    // ── who owns ─────────────────────────────────────────────────────────────

    @Test
    void aValidClaimFromALiveEphemeralOwnsTheRedWithoutJoiningTheGroup() {
        OwnerDecision.Decision d = claimedRed().decide();

        owns(d, "E", OwnerDecision.REASON_EARLIEST);
        assertThat(d.deadline()).as("the same 20 minutes as any owner").isEqualTo(E0.plus(Duration.ofMinutes(20)));
    }

    @Test
    void theSameWhenTheEarlierRowHasAStampThatMapsToNobody() {
        OwnerFixture f = new OwnerFixture().ephemeral("E");
        f.pushCommitted("X", "G0", "ghost").claim("X", "G0", OwnerFixture.CODE, "E").done("X", "failure");

        owns(f.decide(), "E", OwnerDecision.REASON_EARLIEST);
    }

    @Test
    void aValidClaimFromAMemberSeatOwns() {
        OwnerFixture f = new OwnerFixture().seat("M");
        f.pushCommitted("X", "G0", null).claim("X", "G0", OwnerFixture.CODE, "M").done("X", "failure");

        owns(f.decide(), "M", OwnerDecision.REASON_EARLIEST);
    }

    @Test
    void theEarliestOfTwoValidClaimsWins() {
        OwnerFixture f = new OwnerFixture().ephemeral("E1").ephemeral("E2");
        f.pushCommitted("X", "G0", null).claim("X", "G0", OwnerFixture.CODE, "E1")
            .claim("X", "G0", OwnerFixture.CODE, "E2").done("X", "failure");

        owns(f.decide(), "E1", OwnerDecision.REASON_EARLIEST);
    }

    @Test
    void aClaimWhoseStampMapsToNobodyIsSkippedAndTheNextValidOneCounts() {
        OwnerFixture f = new OwnerFixture().ephemeral("E");
        f.pushCommitted("X", "G0", null).claim("X", "G0", OwnerFixture.CODE, "ghost")
            .claim("X", "G0", OwnerFixture.CODE, "E").done("X", "failure");

        owns(f.decide(), "E", OwnerDecision.REASON_EARLIEST);
    }

    @Test
    void anEarlierRowThatIsStampedAndMappedIsNeverDisplaced() {
        OwnerFixture f = new OwnerFixture().seat("A").ephemeral("E");
        f.pushCommitted("X", "G0", "A").claim("X", "G0", OwnerFixture.CODE, "E").done("X", "failure");

        owns(f.decide(), "A", OwnerDecision.REASON_EARLIEST);
    }

    // ── who does not own: the leader keeps it, with the reason it always had or the new one ──────────────────

    @Test
    void aWrongOrMissingCodeLeavesTheLeaderWithTheUnclaimedReason() {
        OwnerFixture wrong = new OwnerFixture().ephemeral("E");
        wrong.pushCommitted("X", "G0", null).claim("X", "G0", "ffffffffffffffffffffffffffffffff", "E").done("X", "failure");
        owns(wrong.decide(), "L", OwnerDecision.REASON_CODEX_UNCLAIMED);

        OwnerFixture missing = new OwnerFixture().ephemeral("E");
        missing.pushCommitted("X", "G0", null).pushBody("X", "sE", "{\"base\":\"G0\",\"sha\":\"X\"}").done("X", "failure");
        owns(missing.decide(), "L", OwnerDecision.REASON_CODEX_UNCLAIMED);

        OwnerFixture short32 = new OwnerFixture().ephemeral("E");
        short32.pushCommitted("X", "G0", null).claim("X", "G0", OwnerFixture.CODE.substring(1), "E").done("X", "failure");
        owns(short32.decide(), "L", OwnerDecision.REASON_CODEX_UNCLAIMED);
    }

    @Test
    void aCodeThatIsNotAJsonStringCountsForNothing() {
        OwnerFixture f = new OwnerFixture().ephemeral("E");
        f.pushCommitted("X", "G0", null)
            .pushBody("X", "sE", "{\"base\":\"G0\",\"claim\":[\"" + OwnerFixture.CODE + "\"]}").done("X", "failure");

        owns(f.decide(), "L", OwnerDecision.REASON_CODEX_UNCLAIMED);
    }

    @Test
    void aClaimOnARecordWithNoCommitmentChangesNothing() {
        OwnerFixture f = new OwnerFixture().ephemeral("E");
        f.push("X", "G0", null).claim("X", "G0", OwnerFixture.CODE, "E").done("X", "failure");

        owns(f.decide(), "L", "no_record");
    }

    @Test
    void aDifferentBaseOrANullBaseOnEitherRowIsNoClaim() {
        OwnerFixture other = new OwnerFixture().ephemeral("E");
        other.pushCommitted("X", "G0", null).claim("X", "G9", OwnerFixture.CODE, "E").done("X", "failure");
        owns(other.decide(), "L", OwnerDecision.REASON_CODEX_UNCLAIMED);

        OwnerFixture nullClaim = new OwnerFixture().ephemeral("E");
        nullClaim.pushCommitted("X", "G0", null)
            .pushBody("X", "sE", "{\"claim\":\"" + OwnerFixture.CODE + "\"}").done("X", "failure");
        owns(nullClaim.decide(), "L", OwnerDecision.REASON_CODEX_UNCLAIMED);

        OwnerFixture nullFirst = new OwnerFixture().ephemeral("E");
        nullFirst.pushBody("X", null, "{\"claim_sha256\":\"" + OwnerFixture.CODE_SHA256 + "\"}")
            .claim("X", "G0", OwnerFixture.CODE, "E").done("X", "failure");
        owns(nullFirst.decide(), "L", OwnerDecision.REASON_CODEX_UNCLAIMED);

        OwnerFixture both = new OwnerFixture().ephemeral("E");
        both.pushBody("X", null, "{\"claim_sha256\":\"" + OwnerFixture.CODE_SHA256 + "\"}")
            .pushBody("X", "sE", "{\"claim\":\"" + OwnerFixture.CODE + "\"}").done("X", "failure");
        owns(both.decide(), "L", OwnerDecision.REASON_CODEX_UNCLAIMED);
    }

    @Test
    void aLapsedOrUnleasedEphemeralClaimerGetsTheReasonAnyNonLiveOwnerGets() {
        owns(claimedRed().state("E", "lapsed", "leased").kind("E", "ephemeral").decide(), "L", "owner_not_live");
        owns(claimedRed().state("E", "live", "unleased").kind("E", "ephemeral").decide(), "L", "owner_unleased");
        owns(claimedRed().state("E", "ended", null).kind("E", "ephemeral").decide(), "L", "owner_not_live");
    }

    @Test
    void aSeatOutsideTheGroupWithAValidClaimGoesToTheLeader() {
        OwnerFixture f = new OwnerFixture().seat("S").notMember("S");
        f.pushCommitted("X", "G0", null).claim("X", "G0", OwnerFixture.CODE, "S").done("X", "failure");

        owns(f.decide(), "L", "owner_not_member");
    }

    @Test
    void aCommittedPushNobodyClaimedIsTheLeadersAsUnclaimed() {
        OwnerFixture f = new OwnerFixture();
        f.pushCommitted("X", "G0", null).done("X", "failure");

        owns(f.decide(), "L", OwnerDecision.REASON_CODEX_UNCLAIMED);
    }

    @Test
    void aPushWithNoCommitmentKeepsNoRecordWhateverElseIsOnTheTip() {
        OwnerFixture f = new OwnerFixture().seat("A");
        f.push("X", "G0", null).done("X", "failure");

        owns(f.decide(), "L", "no_record");
    }

    @Test
    void aClaimedTipIsNeverLabelledUnclaimedWhenANewerRedTipHasNoRecord() {
        OwnerFixture claimed = new OwnerFixture().ephemeral("E");
        claimed.pushCommitted("X", "G0", null).claim("X", "G0", OwnerFixture.CODE, "E");
        claimed.done("Z", "failure");   // a hand push: only its CI post names it

        owns(claimed.decide(), "L", "no_record");
    }

    @Test
    void aNewerUnrecordedRedTipDoesNotChangeTheLabelOfAnUnclaimedPush() {
        OwnerFixture f = new OwnerFixture().ephemeral("E");
        f.pushCommitted("X", "G0", null);
        f.done("Z", "failure");

        owns(f.decide(), "L", OwnerDecision.REASON_CODEX_UNCLAIMED);
    }

    @Test
    void theUnclaimedReasonIsKeptOnARefreshAndTheOwnerStaysTheLeader() {
        OwnerFixture f = unclaimedRed();
        OwnerDecision.Decision first = f.decide();
        owns(first, "L", OwnerDecision.REASON_CODEX_UNCLAIMED);
        f.recordNow(first);

        f.seat("A").push("Y", "X", "A").done("Y", "failure");
        OwnerDecision.Decision refreshed = f.decide();

        assertThat(body(refreshed)).containsEntry("owner", "L").containsEntry("reason", OwnerDecision.REASON_CODEX_UNCLAIMED)
            .containsEntry("refresh", true);
    }

    // ── a claim never moves an owner who already has the red ─────────────────────────────────────────────

    @Test
    void aClaimAfterTheRedOpenedDoesNotMoveTheOwnerOrTheDeadline() {
        OwnerFixture f = unclaimedRed();
        OwnerDecision.Decision first = f.decide();
        f.recordNow(first);
        Instant due = first.deadline();

        f.claim("X", "G0", OwnerFixture.CODE, "E");
        OwnerDecision.Decision after = f.decide();

        assertThat(after.post()).as("the leader keeps the red").isNull();
        assertThat(after.deadline()).isEqualTo(due);
    }

    // ── the old-client guard: nothing changes for a pusher with no commitment ───────────────────────────────

    @Test
    void aStampedRowOfAnotherSeatWithNoCommitmentChangesNeitherOwnerNorDeadline() {
        OwnerFixture withN = new OwnerFixture().seat("N");
        withN.push("X", "G0", null).push("X", "G0", "N").done("X", "failure");
        OwnerFixture without = new OwnerFixture().seat("N");
        without.push("X", "G0", null).done("X", "failure");

        OwnerDecision.Decision d = withN.decide();

        owns(d, "L", "no_record");
        assertThat(d.deadline()).isEqualTo(without.decide().deadline());
    }

    @Test
    void theSameForAFixPushAndItsDeadline() {
        OwnerFixture withN = new OwnerFixture().seat("N");
        withN.push("X", "G0", null).done("X", "failure");
        OwnerFixture without = new OwnerFixture().seat("N");
        without.push("X", "G0", null).done("X", "failure");
        withN.recordNow(withN.decide());
        without.recordNow(without.decide());

        withN.push("F", "X", null).push("F", "X", "N");
        without.push("F", "X", null);
        OwnerDecision.Decision a = withN.now(E0.plus(Duration.ofMinutes(5))).decide();
        OwnerDecision.Decision b = without.now(E0.plus(Duration.ofMinutes(5))).decide();

        assertThat(a.post()).isNull();
        assertThat(a.deadline()).as("N's later stamped row without a commitment moves nothing").isEqualTo(b.deadline());
        assertThat(a.nudgeAt()).isEqualTo(b.nudgeAt());
    }

    // ── an ephemeral owner has the clock of any owner, from push rows and a claim ───────────────────────────

    private OwnerFixture claimedAndOwned() {
        OwnerFixture f = claimedRed().seat("M");
        OwnerDecision.Decision d = f.decide();
        owns(d, "E", OwnerDecision.REASON_EARLIEST);
        assertThat(body(d)).as("next up is the leader, a live seat").containsEntry("next", "L");
        return f.recordNow(d);
    }

    @Test
    void nextUpIsNudgedAtTenMinutesAndHasTheRedAtTwenty() {
        OwnerFixture f = claimedAndOwned();

        OwnerDecision.Decision nudge = f.now(E0.plus(Duration.ofMinutes(10))).decide();
        assertThat(nudge.post().kind()).isEqualTo("nudge");
        assertThat(OwnerFixture.bodyOf(nudge.post())).containsEntry("owner", "E").containsEntry("next", "L");
        f.recordNow(nudge);   // the engine posts the nudge row once; a decision that is not told of it still finds it due

        OwnerDecision.Decision before = f.now(E0.plus(Duration.ofMinutes(19))).onDeadline();
        assertThat(before.post()).isNull();

        OwnerDecision.Decision handoff = f.now(E0.plus(Duration.ofMinutes(20))).onDeadline();
        assertThat(body(handoff)).containsEntry("owner", "L").containsEntry("reason", OwnerDecision.REASON_HANDOFF);
    }

    @Test
    void theLeaderHasItAtFortyAfterTheHandoff() {
        OwnerFixture f = claimedAndOwned();
        f.recordNow(f.now(E0.plus(Duration.ofMinutes(20))).onDeadline());

        OwnerDecision.Decision d = f.now(E0.plus(Duration.ofMinutes(40))).onDeadline();

        assertThat(body(d)).containsEntry("owner", "L").containsEntry("reason", OwnerDecision.REASON_ESCALATED);
    }

    @Test
    void theOwnersAckMovesTheDeadlineToTheStallWindowAndTheStallEscalatesAtSixty() {
        OwnerFixture f = claimedAndOwned();
        f.ack("E", "X");

        assertThat(f.now(E0.plus(Duration.ofMinutes(30))).onDeadline().post()).as("acknowledged: no hand-off at 20").isNull();
        OwnerDecision.Decision stall = f.now(E0.plus(Duration.ofMinutes(61))).onDeadline();

        assertThat(body(stall)).containsEntry("reason", OwnerDecision.REASON_ESCALATED).containsEntry("stalled", true)
            .containsEntry("stalled_owner", "E");
    }

    @Test
    void theHardCapEscalatesAtOneHundredTwentyWhateverTheSigns() {
        OwnerFixture f = claimedAndOwned();
        f.at(E0.plus(Duration.ofMinutes(15))).ack("E", "X");   // before the hand-off at 20, so E still owns the red
        f.at(E0.plus(Duration.ofMinutes(70))).ack("E", "X");   // inside the stall window of the first ack

        assertThat(f.now(E0.plus(Duration.ofMinutes(119))).onDeadline().post()).isNull();
        OwnerDecision.Decision cap = f.now(E0.plus(Duration.ofMinutes(120))).onDeadline();

        assertThat(body(cap)).containsEntry("reason", OwnerDecision.REASON_ESCALATED).containsEntry("stalled", true);
    }

    @Test
    void theOwnersDisclaimHandsTheRedOnAtOnce() {
        OwnerFixture f = claimedAndOwned();
        f.disclaim("E", "X");

        assertThat(body(f.now(E0.plus(Duration.ofMinutes(1))).decide()))
            .containsEntry("owner", "L").containsEntry("reason", OwnerDecision.REASON_DISCLAIMED);
    }

    @Test
    void aClaimedFixPushCountsAsTheOwnersAckAndHoldsTheHandoff() {
        OwnerFixture f = claimedAndOwned();
        f.pushCommitted("F", "X", null).claim("F", "X", OwnerFixture.CODE, "E");

        OwnerDecision.Decision d = f.now(E0.plus(Duration.ofMinutes(21))).onDeadline();

        assertThat(d.post()).as("the claimed fix is the owner's sign of life: no hand-off at 20").isNull();
        assertThat(d.deadline()).isAfter(E0.plus(Duration.ofMinutes(21)));
    }

    @Test
    void aLiveSeatOutsideTheGroupWhoPushedALaterSuspectIsNeverNextUp() {
        OwnerFixture f = new OwnerFixture().ephemeral("E").seat("S2").notMember("S2");   // live, a seat, not in the group
        f.pushCommitted("X", "G0", null).claim("X", "G0", OwnerFixture.CODE, "E");
        f.pushCommitted("Y", "X", null).claim("Y", "X", OwnerFixture.CODE, "S2").done("Y", "failure");

        assertThat(body(f.decide())).as("only the membership test can refuse S2").containsEntry("owner", "E").containsEntry("next", "L");
    }

    @Test
    void aMemberThatIsNotALiveSeatWhoPushedALaterSuspectIsNeverNextUp() {
        OwnerFixture f = new OwnerFixture().ephemeral("E").ephemeral("E2");
        f.members.add("E2");   // in the group, live, but an ephemeral: only the live-seat test can refuse it
        f.pushCommitted("X", "G0", null).claim("X", "G0", OwnerFixture.CODE, "E");
        f.pushCommitted("Y", "X", null).claim("Y", "X", OwnerFixture.CODE, "E2").done("Y", "failure");

        assertThat(body(f.decide())).as("only the live-seat test can refuse E2").containsEntry("owner", "E").containsEntry("next", "L");
    }

    @Test
    void theFailSafeEscalatesAnEphemeralOwnersRowWithItsIdentityReadOrUnread() {
        OwnerFixture f = claimedAndOwned();
        OwnerDecision.Input in = f.input();
        Instant due = E0.plus(Duration.ofMinutes(21));

        OwnerDecision.Decision read = OwnerDecision.failSafe(in.group(), in.ids(), in.owners(), OwnerFixture.BASE, due);
        OwnerDecision.Decision unread = OwnerDecision.failSafe(in.group(), new Identities(Map.of(), Map.of()), in.owners(),
            OwnerFixture.BASE, due);

        assertThat(OwnerFixture.bodyOf(read.post())).containsEntry("owner", "L").containsEntry("reason", OwnerDecision.REASON_ESCALATED);
        assertThat(OwnerFixture.bodyOf(unread.post())).containsEntry("reason", OwnerDecision.REASON_ESCALATED)
            .containsEntry("owner", null);
    }
}
