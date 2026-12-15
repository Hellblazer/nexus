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
        // the attempts a backoff of 30 s doubling to 15 min makes: 0, 0.5, 1.5, 3.5, 7.5, 15.5 min
        long[] seconds = {0, 30, 90, 210, 450, 930};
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

        var restarted = new MoveRetryPolicy.OnCompleteRuns();   // a restart forgets the chain: its clock is in memory only
        restarted.record("m", 1, true, false, true, T0);
        var afterRestart = new MoveRetryPolicy.OnCompleteRuns();
        assertThat(afterRestart.record("m", 2, true, false, true, T0.plus(Duration.ofMinutes(45))).latched())
            .as("29 minutes waited, then a restart: another 30").isFalse();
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
}
