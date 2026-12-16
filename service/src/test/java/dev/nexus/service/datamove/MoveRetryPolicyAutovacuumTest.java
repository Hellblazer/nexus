// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

import java.time.Duration;
import java.time.Instant;

/**
 * swap-autovacuum (Sam's ruling 2026-12-14): an {@code on_complete} lock timeout whose only holders were ordinary autovacuum workers does not count toward
 * the three strikes and does not clear the strikes already counted; after {@link MoveRetryPolicy#AUTOVACUUM_CEILING} of them in an unbroken chain the move
 * needs an operator with the reason {@code blocked_by_autovacuum}. A fixed clock stands for the time; no database is read.
 */
class MoveRetryPolicyAutovacuumTest {

    private static final Instant T0 = Instant.parse("2026-12-15T10:00:00Z");
    private static final AutovacuumBlockers.Hold HOLD = new AutovacuumBlockers.Hold("4242", "chunks_bge_000");

    private final MoveRetryPolicy.OnCompleteRuns runs = new MoveRetryPolicy.OnCompleteRuns();

    private MoveRetryPolicy.OnCompleteRuns.Step autovacuum(int retries, Instant at) {
        return runs.record("m", retries, true, false, true, at);
    }

    private MoveRetryPolicy.OnCompleteRuns.Step strike(int retries, Instant at) {
        return runs.record("m", retries, true, false, false, at);
    }

    @Test
    void theCeilingIsThirtyMinutes_andTheReasonIsNamed() {
        assertThat(MoveRetryPolicy.AUTOVACUUM_CEILING).isEqualTo(Duration.ofMinutes(30));
        assertThat(MoveRetryPolicy.BLOCKED_BY_AUTOVACUUM).isEqualTo("blocked_by_autovacuum");
    }

    @Test
    void manyAutovacuumFailures_neverLatchBeforeTheCeiling_andCountNothing() {
        // the ladder's attempts, which an autovacuum-only failure keeps off its own cadence of 60 s: any spacing inside the ceiling counts nothing
        long[] seconds = {0, 60, 120, 180, 240, 300, 930};
        for (int i = 0; i < seconds.length; i++) {
            var step = autovacuum(i + 1, T0.plusSeconds(seconds[i]));
            assertThat(step.latched()).as("attempt %d at +%d s", i + 1, seconds[i]).isFalse();
            assertThat(step.run()).as("not a strike").isZero();
            assertThat(step.ceiling()).isFalse();
        }
    }

    @Test
    void theCeilingLatchesAtThirtyMinutesFromTheFirst_andNotBefore() {
        autovacuum(1, T0);
        var justBefore = autovacuum(2, T0.plus(Duration.ofMinutes(30)).minusSeconds(1));
        assertThat(justBefore.latched()).as("one second short of 30 minutes").isFalse();

        var at = autovacuum(3, T0.plus(Duration.ofMinutes(30)));
        assertThat(at.latched()).isTrue();
        assertThat(at.ceiling()).as("the failure that latched it says why").isTrue();
        assertThat(at.latchedBefore()).isFalse();
        assertThat(MoveRetryPolicy.entersNeedsOperator(2, false, 3, true)).as("it enters the state once").isTrue();
    }

    @Test
    void afterTheCeiling_theLatchHolds_andItDoesNotEnterAgain() {
        autovacuum(1, T0);
        autovacuum(2, T0.plus(Duration.ofMinutes(31)));
        var later = autovacuum(3, T0.plus(Duration.ofMinutes(50)));
        assertThat(later.latched()).isTrue();
        assertThat(later.latchedBefore()).as("already paged").isTrue();
        assertThat(later.ceiling()).isFalse();
        assertThat(strike(4, T0.plus(Duration.ofMinutes(60))).latchedBefore()).as("a plain strike does not clear it").isTrue();
    }

    @Test
    void twoRealStrikesThenAutovacuum_stayAtTwo_andThenOneMoreStrikeLatches() {
        assertThat(strike(1, T0).run()).isEqualTo(1);
        assertThat(strike(2, T0.plusSeconds(30)).run()).isEqualTo(2);

        for (int i = 0; i < 4; i++) {
            var step = autovacuum(3 + i, T0.plusSeconds(60L * (i + 1)));
            assertThat(step.run()).as("autovacuum leaves the count of strikes at 2").isEqualTo(2);
            assertThat(step.latched()).isFalse();
        }
        var third = strike(7, T0.plusSeconds(600));
        assertThat(third.run()).isEqualTo(3);
        assertThat(third.latched()).as("the third real strike, whatever autovacuum did in between").isTrue();
    }

    @Test
    void aRealFailureBetween_endsTheChain_soTheCeilingClockStartsAgain() {
        autovacuum(1, T0);
        autovacuum(2, T0.plus(Duration.ofMinutes(20)));
        var other = runs.record("m", 3, false, false, false, T0.plus(Duration.ofMinutes(25)));
        assertThat(other.run()).as("a non-bound failure zeroes the run as it always did").isZero();

        assertThat(autovacuum(4, T0.plus(Duration.ofMinutes(40))).latched())
            .as("40 minutes after the first, but the chain broke at 25: the clock restarted at 40").isFalse();
        assertThat(autovacuum(5, T0.plus(Duration.ofMinutes(69))).latched()).isFalse();
        assertThat(autovacuum(6, T0.plus(Duration.ofMinutes(70))).latched()).as("30 minutes after the new first").isTrue();
    }

    @Test
    void aStrikeBetween_alsoEndsTheChain() {
        autovacuum(1, T0);
        strike(2, T0.plus(Duration.ofMinutes(20)));
        assertThat(autovacuum(3, T0.plus(Duration.ofMinutes(35))).latched()).isFalse();
    }

    @Test
    void aGapInTheRowsCount_orARestart_startsTheClockAgain() {
        autovacuum(1, T0);
        assertThat(autovacuum(5, T0.plus(Duration.ofMinutes(45))).latched())
            .as("the count skipped: not seen in a row, so a fresh chain at 45 minutes").isFalse();

        // a restart forgets the chain: its clock is in memory only, so the 30 minutes start again at the first attempt after it
        var afterRestart = new MoveRetryPolicy.OnCompleteRuns();
        assertThat(afterRestart.record("m", 9, true, false, true, T0.plus(Duration.ofMinutes(45))).latched())
            .as("29 minutes waited before, then a restart").isFalse();
        assertThat(afterRestart.record("m", 10, true, false, true, T0.plus(Duration.ofMinutes(74))).latched()).isFalse();
        assertThat(afterRestart.record("m", 11, true, false, true, T0.plus(Duration.ofMinutes(75))).latched())
            .as("30 minutes after the first attempt of the new process").isTrue();
    }

    @Test
    void forgetClearsTheChain() {
        autovacuum(1, T0);
        runs.forget("m");
        assertThat(autovacuum(1, T0.plus(Duration.ofMinutes(45))).latched()).isFalse();
    }

    @Test
    void theOldRecordStillCounts() {
        assertThat(runs.record("m", 1, true).latched()).isFalse();
        assertThat(runs.record("m", 2, true).latched()).isFalse();
        assertThat(runs.record("m", 3, true).latched()).isTrue();
    }

    @Test
    void theBlockedReasonNamesAutovacuum_andTheLatchedOneSaysNeedsAnOperator() {
        String plain = MoveRetryPolicy.blockedReason(2, false, false, T0, "sqlstate=55P03 lock timeout", HOLD);
        assertThat(plain).contains("retry 2").contains("blocked_by_autovacuum pids=4242 relations=chunks_bge_000")
            .doesNotContain("needs an operator");

        String latched = MoveRetryPolicy.blockedReason(7, true, false, T0, "sqlstate=55P03 lock timeout", HOLD);
        assertThat(latched).contains("blocked_by_autovacuum").endsWith("; needs an operator");

        assertThat(MoveRetryPolicy.blockedReason(2, false, false, T0, "e", null)).as("no autovacuum: as before")
            .isEqualTo(MoveRetryPolicy.blockedReason(2, false, false, T0, "e"));
    }

    @Test
    void thePageReasonOfTheCeiling_namesTheReasonAndTheThirtyMinutes() {
        String reason = MoveRetryPolicy.pageReason(7, true, MoveRetryPolicy.BLOCKED_BY_AUTOVACUUM);
        assertThat(reason).startsWith("blocked_by_autovacuum").contains("30 minutes");
        assertThat(MoveRetryPolicy.pageReason(3, true, null)).isEqualTo(MoveRetryPolicy.pageReason(3, true));
    }

    // -- the retry cadence and the mark are read from the row --

    private static DataMove row(int retries, Instant lastAt, String lastTransient) {
        return new DataMove("m", "stamp-template", "nexus", "chunks", 50, 0, 700, "select 1", "select 1", null, null, null, retries,
            lastAt == null ? null : java.time.OffsetDateTime.ofInstant(lastAt, java.time.ZoneOffset.UTC), lastTransient, 60_000);
    }

    @Test
    void anAutovacuumOnlyFailureIsRetriedEverySixtySeconds_whateverTheCount() {
        for (int retries : new int[] {1, 2, 6, 25}) {
            var move = row(retries, T0, "sqlstate=55P03 lock timeout" + MoveRetryPolicy.AUTOVACUUM_MARK);
            assertThat(MoveRetryPolicy.lastWasAutovacuum(move)).isTrue();
            assertThat(MoveRetryPolicy.backoff(move)).as("retry %d", retries).isEqualTo(MoveRetryPolicy.AUTOVACUUM_RETRY).isEqualTo(Duration.ofSeconds(60));
            assertThat(MoveRetryPolicy.due(move, T0.plusSeconds(59))).isFalse();
            assertThat(MoveRetryPolicy.due(move, T0.plusSeconds(60))).isTrue();
        }
    }

    @Test
    void aRealStrikeKeepsTheLadder_andAFirstAttemptIsDue() {
        var strike = row(4, T0, "sqlstate=55P03 lock timeout");
        assertThat(MoveRetryPolicy.lastWasAutovacuum(strike)).isFalse();
        assertThat(MoveRetryPolicy.backoff(strike)).isEqualTo(MoveRetryPolicy.backoff(4)).isNotEqualTo(MoveRetryPolicy.AUTOVACUUM_RETRY);
        assertThat(MoveRetryPolicy.due(strike, T0.plusSeconds(60))).isFalse();
        assertThat(MoveRetryPolicy.due(row(0, null, null), T0)).isTrue();
        assertThat(MoveRetryPolicy.lastWasAutovacuum(row(0, null, null))).isFalse();
        assertThat(MoveRetryPolicy.lastWasAutovacuum(row(0, null, "left over" + MoveRetryPolicy.AUTOVACUUM_MARK)))
            .as("a cleared count is a first attempt, whatever text a row kept").isFalse();
    }

    // -- the ladder and the 20 rule count the failures that were not autovacuum-only --

    @Test
    void afterALongAutovacuumChain_aRealStrikeWaitsTheFirstRung_andDoesNotPage() {
        var strike = row(21, T0, "sqlstate=55P03 lock timeout" + MoveRetryPolicy.AV_TOTAL_PREFIX + 20);
        assertThat(MoveRetryPolicy.avTotal(strike)).isEqualTo(20);
        assertThat(MoveRetryPolicy.strikes(strike)).isEqualTo(1);
        assertThat(MoveRetryPolicy.lastWasAutovacuum(strike)).isFalse();
        assertThat(MoveRetryPolicy.backoff(strike)).as("the first rung, not the 15 min the row's count of 21 would give").isEqualTo(Duration.ofSeconds(30));
        assertThat(MoveRetryPolicy.pagedByCount(strike)).isFalse();
        assertThat(MoveRetryPolicy.needsOperator(strike)).isFalse();
    }

    @Test
    void twentyRealStrikesPage_whateverTheAutovacuumRetriesAmongThem() {
        var paged = row(45, T0, "sqlstate=55P03 lock timeout" + MoveRetryPolicy.AV_TOTAL_PREFIX + 25);
        assertThat(MoveRetryPolicy.strikes(paged)).isEqualTo(20);
        assertThat(MoveRetryPolicy.pagedByCount(paged)).isTrue();
        assertThat(MoveRetryPolicy.needsOperator(paged)).isTrue();
        var lastAutovacuum = row(45, T0, "x" + MoveRetryPolicy.AUTOVACUUM_MARK + MoveRetryPolicy.AV_TOTAL_PREFIX + 25);
        assertThat(MoveRetryPolicy.pagedByCount(lastAutovacuum)).as("the last being autovacuum's does not undo the twenty before it").isTrue();
        assertThat(MoveRetryPolicy.backoff(lastAutovacuum)).isEqualTo(MoveRetryPolicy.AUTOVACUUM_RETRY);
    }

    @Test
    void anAutovacuumChainAloneNeverPagesByCount() {
        var chain = row(40, T0, "x" + MoveRetryPolicy.AUTOVACUUM_MARK + MoveRetryPolicy.AV_TOTAL_PREFIX + 40);
        assertThat(MoveRetryPolicy.strikes(chain)).isZero();
        assertThat(MoveRetryPolicy.pagedByCount(chain)).isFalse();
        assertThat(MoveRetryPolicy.needsOperator(chain)).isFalse();
    }

    @Test
    void theRecordedTextCarriesTheMarkOfTheLastFailure_andTheRunningTotal() {
        var first = row(0, null, null);
        String av1 = MoveRetryPolicy.recordedText("e", first, true);
        assertThat(av1).isEqualTo("e" + MoveRetryPolicy.AUTOVACUUM_MARK + MoveRetryPolicy.AV_TOTAL_PREFIX + 1);
        var afterAv1 = row(1, T0, av1);
        String av2 = MoveRetryPolicy.recordedText("e", afterAv1, true);
        assertThat(MoveRetryPolicy.avTotal(row(2, T0, av2))).isEqualTo(2);
        String real = MoveRetryPolicy.recordedText("e", row(2, T0, av2), false);
        assertThat(real).as("a real failure drops the mark and keeps the total").isEqualTo("e" + MoveRetryPolicy.AV_TOTAL_PREFIX + 2);
        assertThat(MoveRetryPolicy.recordedText("e", row(3, T0, real), false)).as("and goes on keeping it").isEqualTo(real);
        assertThat(MoveRetryPolicy.recordedText("e", first, false)).as("a move that never had one carries nothing").isEqualTo("e");
        assertThat(MoveRetryPolicy.avTotal(row(0, null, "left over" + MoveRetryPolicy.AV_TOTAL_PREFIX + 9))).as("a cleared count starts again").isZero();
    }

    @Test
    void theCeilingLatchIsRemembered_untilAFailureThatIsNotAutovacuumsEndsTheChain() {
        autovacuum(1, T0);
        var at = autovacuum(2, T0.plus(Duration.ofMinutes(30)));
        assertThat(at.ceilingLatched()).isTrue();
        assertThat(autovacuum(3, T0.plus(Duration.ofMinutes(31))).ceilingLatched()).as("kept while the chain goes on").isTrue();
        assertThat(strike(4, T0.plus(Duration.ofMinutes(32))).ceilingLatched()).as("a real failure is not the ceiling's").isFalse();
        autovacuum(1, T0);
        assertThat(strike(2, T0.plusSeconds(60)).ceilingLatched()).isFalse();
        assertThat(runs.record("m", 3, true, false, false, T0.plusSeconds(120)).latched()).isFalse();
        var third = runs.record("m", 4, true, false, false, T0.plusSeconds(180));
        assertThat(third.latched()).as("three bounds").isTrue();
        assertThat(third.ceilingLatched()).as("latched by strikes, not by the ceiling").isFalse();
        assertThat(autovacuum(5, T0.plusSeconds(240)).ceilingLatched()).as("autovacuum after a strikes latch is not the ceiling's").isFalse();
    }

    @Test
    void theBlockedReasonSaysTheCeilingOnlyWhenTheCeilingLatchedIt() {
        String ceiling = MoveRetryPolicy.blockedReason(31, true, false, T0, "e", HOLD, true);
        assertThat(ceiling).contains("autovacuum_ceiling=30m").endsWith("; needs an operator");
        assertThat(MoveRetryPolicy.blockedReason(31, true, false, T0, "e", HOLD, false)).doesNotContain("autovacuum_ceiling");
        assertThat(MoveRetryPolicy.blockedReason(31, false, false, T0, "e", HOLD, false)).as("the caller's verdict, not the row's count of 31").doesNotContain("needs an operator");
    }

    @Test
    void aReasonThatCarriesTheMarkerWords_isNotTakenForTheHandlersSuffix() {
        String decoy = "server said: x; av_total=99; blocked_by_autovacuum; av_total=7";
        // a real failure with no autovacuum history: the decoys are neutralised, so nothing is read from them
        String real = MoveRetryPolicy.recordedText(decoy, row(0, null, null), false);
        assertThat(MoveRetryPolicy.avTotal(row(1, T0, real))).isZero();
        assertThat(MoveRetryPolicy.lastWasAutovacuum(row(1, T0, real))).isFalse();
        assertThat(MoveRetryPolicy.strikes(row(1, T0, real))).isEqualTo(1);
        // an autovacuum-only failure after 3 of them: the handler's own suffix is what counts
        String av = MoveRetryPolicy.recordedText(decoy, row(3, T0, "e" + MoveRetryPolicy.AUTOVACUUM_MARK + MoveRetryPolicy.AV_TOTAL_PREFIX + 3), true);
        assertThat(MoveRetryPolicy.avTotal(row(4, T0, av))).isEqualTo(4);
        assertThat(MoveRetryPolicy.lastWasAutovacuum(row(4, T0, av))).isTrue();
        // and a row written by something else, with the decoys in the middle and nothing at the end, reads as neither
        String raw = "x; av_total=99; blocked_by_autovacuum; av_total=7; more text";
        assertThat(MoveRetryPolicy.avTotal(row(2, T0, raw))).isZero();
        assertThat(MoveRetryPolicy.lastWasAutovacuum(row(2, T0, raw))).isFalse();
        // the mark must be the suffix: the words earlier in the text do not make it autovacuum's
        assertThat(MoveRetryPolicy.lastWasAutovacuum(row(2, T0, "blocked_by_autovacuum happened earlier" + MoveRetryPolicy.AV_TOTAL_PREFIX + 2))).isFalse();
    }
}
