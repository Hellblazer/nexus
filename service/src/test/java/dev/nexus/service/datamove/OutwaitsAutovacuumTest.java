// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.vectors.LeafIndexPass;
import dev.nexus.service.vectors.Rdr229ChunksFk;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import org.junit.jupiter.api.Test;

/**
 * nexus-qouqu.1.30: which attempts may wait past {@code deadlock_timeout} once no build is in flight ({@link VerifyingFinisher#outwaitsAutovacuum}). Only
 * the attempt after an autovacuum-only failure, of a bounded move whose {@code on_complete} locks the chunk table or its leaves and that does not wait for
 * builds. No database: the decision reads the row only; {@link Rdr229SwapMovesAutovacuumIntegrationTest} is the swap behind a real autovacuum.
 */
class OutwaitsAutovacuumTest {

    private static final String SWAP = LeafIndexPass.swapLabel("chunks");
    private static final String AUTOVACUUM_ONLY = "on_complete of x did not complete: sqlstate=55P03 lock timeout" + MoveRetryPolicy.AUTOVACUUM_MARK;
    private static final String STRIKE = "on_complete of x did not complete: sqlstate=55P03 lock timeout";

    private static DataMove move(String label, int statementMs, String onComplete, int retries, String lastTransient) {
        return new DataMove(label, "select 1", "nexus", "chunks", 1000, 0, statementMs, "select 1 where false", onComplete, null, null, null, retries,
            retries == 0 ? null : OffsetDateTime.of(2027, 1, 1, 0, 0, 0, 0, ZoneOffset.UTC), lastTransient, DataMove.DEFAULT_VERIFY_STATEMENT_TIMEOUT_MS);
    }

    @Test
    void theSwapAfterAnAutovacuumOnlyFailure_outwaits() {
        DataMove retry = move(SWAP, 1_400, "alter table nexus.chunks ...", 1, AUTOVACUUM_ONLY);
        assertThat(AutovacuumBlockers.lockTarget(retry)).as("non-vacuity: the swap is a lock target").isTrue();
        assertThat(VerifyingFinisher.lockTimeoutMs(retry)).as("non-vacuity: its own bound is below deadlock_timeout").isLessThan(VerifyingFinisher.DEADLOCK_TIMEOUT_MS);
        assertThat(VerifyingFinisher.outwaitsAutovacuum(retry)).isTrue();
        assertThat(AutovacuumBlockers.PAST_DEADLOCK_MARGIN_MS).as("past deadlock_timeout, so PostgreSQL cancels the autovacuum").isPositive();
        assertThat(VerifyingFinisher.DEADLOCK_TIMEOUT_MS + AutovacuumBlockers.PAST_DEADLOCK_MARGIN_MS + VerifyingFinisher.OUTWAIT_WORK_MS)
            .as("at the default deadlock_timeout the wait and the work after it fit the ruled 1400 ms statement bound (ask C)")
            .isLessThanOrEqualTo(dev.nexus.service.vectors.Rdr229SwapMove.STATEMENT_TIMEOUT_MS);
        assertThat(VerifyingFinisher.outwaitsAutovacuum(move(Rdr229ChunksFk.ADOPT_LABEL, 1_400, "select 1", 2, AUTOVACUUM_ONLY))).as("the adoption too").isTrue();
        assertThat(VerifyingFinisher.outwaitsAutovacuum(move(LeafIndexPass.swapLabel("taxonomy_centroids"), 1_400, "alter table nexus.taxonomy_centroids ...", 1,
            AUTOVACUUM_ONLY))).as("and the centroid swap, which gate 2 stands on too").isTrue();
    }

    @Test
    void theFirstAttempt_andOneAfterACountedFailure_keepTheirBound() {
        assertThat(VerifyingFinisher.outwaitsAutovacuum(move(SWAP, 1_400, "alter table nexus.chunks ...", 0, null))).as("first attempt").isFalse();
        assertThat(VerifyingFinisher.outwaitsAutovacuum(move(SWAP, 1_400, "alter table nexus.chunks ...", 1, STRIKE))).as("after a strike").isFalse();
    }

    @Test
    void theDropMoves_anUnboundedMove_andAMoveThatIsNoLockTarget_keepTheirBound() {
        assertThat(VerifyingFinisher.outwaitsAutovacuum(move(NameKeyDropMove.LABEL, 1_400, "alter table nexus.chunks ...", 1, AUTOVACUUM_ONLY)))
            .as("ACCESS EXCLUSIVE stalls every reader while it waits").isFalse();
        assertThat(VerifyingFinisher.outwaitsAutovacuum(move(P41DropMove.LABEL, 1_400, "alter table nexus.chunks ...", 1, AUTOVACUUM_ONLY))).isFalse();
        assertThat(VerifyingFinisher.outwaitsAutovacuum(move(SWAP, DataMove.NO_STATEMENT_BOUND_MS, "alter table nexus.chunks ...", 1, AUTOVACUUM_ONLY)))
            .as("an unbounded move already waits 5 s").isFalse();
        assertThat(VerifyingFinisher.outwaitsAutovacuum(move("rdr229-stamp-chunks", 1_400, "alter table nexus.chunks ...", 1, AUTOVACUUM_ONLY)))
            .as("not a lock target").isFalse();
        assertThat(VerifyingFinisher.outwaitsAutovacuum(move(SWAP, 1_400, null, 1, AUTOVACUUM_ONLY))).as("no on_complete").isFalse();
    }
}
