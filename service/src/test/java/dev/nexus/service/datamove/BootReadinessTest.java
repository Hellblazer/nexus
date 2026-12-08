// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

import java.util.concurrent.atomic.AtomicInteger;

/** RDR-229 P4.0 (nexus-p2m1x.34): the boot readiness read is one attempt, total, and answers unknown rather than guess. Hermetic; the database cases are in {@link BootReadinessIntegrationTest}. */
class BootReadinessTest {

    @Test
    void aReadThatThrows_isOneAttempt_andAnswersUnknown() {
        var calls = new AtomicInteger();

        var read = BootReadiness.readOnce(() -> {
            calls.incrementAndGet();
            throw new IllegalStateException("the database is not answering");
        });

        assertThat(read).isSameAs(BootReadiness.UNKNOWN);
        assertThat(read.ready()).isFalse();
        assertThat(calls.get()).as("never a retry").isEqualTo(1);
    }

    @Test
    void aReadThatAnswers_isItsAnswer() {
        assertThat(BootReadiness.readOnce(() -> RenameReadiness.Missing.NONE).ready()).isTrue();
        assertThat(BootReadiness.readOnce(() -> RenameReadiness.Missing.NAME_KEY_DROP_MOVE).ready()).isFalse();
    }

    @Test
    void unknownIsTheUnreadableAnswer_andOnlyNoneIsReady() {
        assertThat(BootReadiness.UNKNOWN.missing()).isEqualTo(RenameReadiness.Missing.READINESS_UNREADABLE);
        for (var m : RenameReadiness.Missing.values()) {
            assertThat(BootReadiness.of(m).ready()).as("%s", m).isEqualTo(m == RenameReadiness.Missing.NONE);
        }
    }

    /** Result.readinessMissing and RenameState.readinessMissing are one body: every state a Result can carry answers the same through either. */
    @Test
    void aResultAnswersTheReadinessItsRenameStateAnswers_inEveryVariant() {
        var states = java.util.List.of(CompletionCheck.RenameState.UNREADABLE, CompletionCheck.RenameState.NOT_READ,
            new CompletionCheck.RenameState(true, 0, java.util.List.of()), new CompletionCheck.RenameState(true, 2, java.util.List.of("a")),
            new CompletionCheck.RenameState(true, 2, java.util.List.of()), new CompletionCheck.RenameState(false, 2, java.util.List.of()));
        var seen = new java.util.TreeSet<RenameReadiness.Missing>();
        for (var rename : states) {
            var result = new CompletionCheck.Result(true, true, true, java.util.List.of(), java.util.List.of(), true, 0L, java.util.List.of(),
                java.util.List.of(), "", CompletionCheck.Dangling.UNREAD, false, true, false, false, rename);
            for (boolean readers : new boolean[] {true, false}) {
                assertThat(result.readinessMissing(readers)).as("%s readers=%s", rename, readers).isEqualTo(rename.readinessMissing(readers));
                seen.add(result.readinessMissing(readers));
            }
        }
        assertThat(seen).as("non-vacuity: every answer a rename state can give (latch_row_missing and gate3_latch belong to the rename guard and the floor)")
            .containsExactlyInAnyOrder(RenameReadiness.Missing.NONE, RenameReadiness.Missing.NAME_KEY_DROP_MOVE, RenameReadiness.Missing.P35B_LIST_MISSING,
                RenameReadiness.Missing.P35B_RESTART, RenameReadiness.Missing.READINESS_UNREADABLE, RenameReadiness.Missing.P35C_READERS_ABSENT);
    }
}
