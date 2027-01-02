// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.vectors.LeafIndexPass;
import dev.nexus.service.vectors.Rdr229ChunksFk;
import dev.nexus.service.vectors.Rdr229SwapMove;
import java.time.OffsetDateTime;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-hnpy4: the chunks swap's and the adoption's {@code on_complete} are stored at registration, so a pending row an earlier release registered
 * carries the 200 ms lock-wait text. {@link LockWaitTextUpgrade} replaces exactly that text on a row that has not completed, and nothing else, and the
 * worker runs it before it reads its moves.
 */
class LockWaitTextUpgradeIntegrationTest extends Rdr229SwapMovesFixtures {

    @Test
    void aPendingRowWithTheEarlierText_getsTheNewText_andNoOtherRowChanges() {
        String adoption = Rdr229ChunksFk.adoptOnComplete();
        String swap = Rdr229SwapMove.spec("chunks").onComplete();
        assertThat(Rdr229ChunksFk.beforeHnpy4(adoption)).as("non-vacuity: the adoption's earlier text differs").isNotEqualTo(adoption)
            .contains("set_config('lock_timeout', '" + Rdr229ChunksFk.LOCK_WAIT_MS + "ms', true);");
        assertThat(Rdr229ChunksFk.beforeHnpy4(swap)).as("non-vacuity: the swap's earlier text differs").isNotEqualTo(swap);

        seed("txt");
        registerSwaps();
        String chunksSwap = LeafIndexPass.swapLabel("chunks");
        assertThat(onCompleteOf(chunksSwap)).as("premise: the registered swap carries this release's text").isEqualTo(swap);

        // the chunks swap registered by the earlier release, still open; the centroid swap with a text of its own
        setText(chunksSwap, Rdr229ChunksFk.beforeHnpy4(swap));
        String centroids = onCompleteOf(CENTROIDS_SWAP);

        assertThat(LockWaitTextUpgrade.run(ctx())).as("one row had the earlier text").isEqualTo(1);
        assertThat(onCompleteOf(chunksSwap)).isEqualTo(swap);
        assertThat(onCompleteOf(CENTROIDS_SWAP)).as("a text it does not know is left").isEqualTo(centroids);

        // a completed row keeps what it ran with
        setText(chunksSwap, Rdr229ChunksFk.beforeHnpy4(swap));
        ctx().update(table("nexus", "data_moves")).set(COMPLETED_AT, OffsetDateTime.now()).where(LABEL.eq(chunksSwap)).execute();
        assertThat(LockWaitTextUpgrade.run(ctx())).as("a completed row is not rewritten").isZero();
        assertThat(onCompleteOf(chunksSwap)).isEqualTo(Rdr229ChunksFk.beforeHnpy4(swap));

        // the worker runs it before it reads its moves
        ctx().update(table("nexus", "data_moves")).set(COMPLETED_AT, (OffsetDateTime) null).where(LABEL.eq(chunksSwap)).execute();
        pause("rdr229-%");
        productionWorker(new VerifyingFinisher()).runCycle();
        assertThat(onCompleteOf(chunksSwap)).as("the worker's first cycle replaced it").isEqualTo(swap);
    }

    private void setText(String label, String text) {
        ctx().update(table("nexus", "data_moves")).set(DSL.field(DSL.name("on_complete"), String.class), text).where(LABEL.eq(label)).execute();
    }
}
