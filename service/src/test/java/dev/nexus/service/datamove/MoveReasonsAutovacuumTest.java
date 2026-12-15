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

    @Test
    void theCeilingPageSaysHowLongAutovacuumHeldIt_andARealStrikesPageDoesNot() {
        String ceiling = MoveReasons.publicForm(MoveRetryPolicy.blockedReason(31, true, false, AT, ERROR, HOLD, true));
        assertThat(ceiling).contains("; blocked by autovacuum for 30 minutes").endsWith("; needs an operator");
        String strikes = MoveReasons.publicForm(MoveRetryPolicy.blockedReason(31, true, false, AT, ERROR, HOLD, false));
        assertThat(strikes).contains("; blocked by autovacuum").doesNotContain(" for 30 minutes").endsWith("; needs an operator");
    }

    @Test
    void theIndexBuildsNoteSurvivesAfterTheAutovacuumWords() {
        String text = MoveReasons.publicForm(MoveRetryPolicy.blockedReason(5, true, true, AT, ERROR, HOLD, false));
        assertThat(text).contains("blocked by autovacuum").contains(MoveRetryPolicy.INDEX_BUILDS_NOTE).endsWith("; needs an operator");
        assertThat(text).as("relations=... does not swallow the note after it").doesNotContain("chunks_bge");
    }

    @Test
    void theRunningTotalOfAutovacuumRetriesIsNeverPublic() {
        String text = MoveReasons.publicForm("retry 4, last " + AT + ": " + ERROR + MoveRetryPolicy.AUTOVACUUM_MARK + MoveRetryPolicy.AV_TOTAL_PREFIX + 4);
        assertThat(text).doesNotContain("av_total");
        String real = MoveReasons.publicForm("retry 5, last " + AT + ": " + ERROR + MoveRetryPolicy.AV_TOTAL_PREFIX + 4);
        assertThat(real).doesNotContain("av_total").doesNotContain("autovacuum");
    }
}
