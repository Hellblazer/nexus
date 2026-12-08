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
}
