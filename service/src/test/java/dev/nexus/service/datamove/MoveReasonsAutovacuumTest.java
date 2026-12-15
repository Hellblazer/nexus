// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

import java.time.Instant;

/**
 * swap-autovacuum: the public text of a move blocked behind autovacuum alone. {@code /v1/status} is unauthenticated, so it carries the words and
 * the retry count (which moves every minute and keeps {@code nx upgrade}'s stall rule satisfied) and no backend id and no relation name.
 */
class MoveReasonsAutovacuumTest {

    private static final AutovacuumBlockers.Hold HOLD = new AutovacuumBlockers.Hold("4242,4243", "chunks_bge_000,chunks_bge_000_pkey");
    private static final Instant AT = Instant.parse("2026-12-15T10:00:00Z");
    private static final String ERROR = "on_complete of rdr229-swap-chunks did not complete: sqlstate=55P03 canceling statement due to lock timeout";

    @Test
    void aBlockedMoveSaysAutovacuum_withTheRetryCount_andNeitherPidNorLeaf() {
        String text = MoveReasons.publicForm(MoveRetryPolicy.blockedReason(6, false, false, AT, ERROR, HOLD));

        assertThat(text).startsWith("retry 6: ").contains("on_complete did not complete").contains("55P03").endsWith("; blocked by autovacuum");
        assertThat(text).doesNotContain("4242").doesNotContain("chunks_bge").doesNotContain("needs an operator");
    }

    @Test
    void theRetryCountIsWhatChangesFromOneMinuteToTheNext() {
        assertThat(MoveReasons.publicForm(MoveRetryPolicy.blockedReason(6, false, false, AT, ERROR, HOLD)))
            .isNotEqualTo(MoveReasons.publicForm(MoveRetryPolicy.blockedReason(7, false, false, AT.plusSeconds(60), ERROR, HOLD)));
    }

    @Test
    void theLatchedMoveSaysItNeedsAnOperator_afterTheAutovacuumWords() {
        String text = MoveReasons.publicForm(MoveRetryPolicy.blockedReason(31, true, false, AT, ERROR, HOLD));

        assertThat(text).contains("blocked by autovacuum").endsWith("; needs an operator").doesNotContain("4242");
    }

    @Test
    void aMoveNotBlockedByAutovacuum_saysNothingOfIt() {
        assertThat(MoveReasons.publicForm(MoveRetryPolicy.blockedReason(3, false, false, AT, ERROR, null))).doesNotContain("autovacuum");
    }
}
