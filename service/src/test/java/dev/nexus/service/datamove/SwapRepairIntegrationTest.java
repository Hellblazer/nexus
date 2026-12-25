// SPDX-License-Identifier: AGPL-3.0-or-later
package dev.nexus.service.datamove;

import dev.nexus.service.vectors.LeafIndexPass;
import dev.nexus.service.vectors.Rdr229SwapMove;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

class SwapRepairIntegrationTest extends DataMoveIntegrationBase {
    // The exact verification texts stored by the previous release, independent of the production matcher.
    private String stage(String table, String suffix) {
        String label = LeafIndexPass.swapLabel(table);
        register(label, "tenant_plain", 20, 0);
        String legacy = DataMoveTestFixtures.resource("legacy-" + table + ".sql") + suffix;
        assertThat(ctx().update(DATA_MOVES).set(DATA_MOVES.VERIFICATION, legacy)
            .where(DATA_MOVES.LABEL.eq(label)).execute()).isOne();
        return label;
    }

    private String verification(String label) {
        return ctx().select(DATA_MOVES.VERIFICATION).from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(label)).fetchSingle().value1();
    }

    @ParameterizedTest
    @ValueSource(booleans = {true, false})
    void aLockedLegacySwapDoesNotStopOtherMovesAndRetriesAfterUnlock(boolean paused) throws Exception {
        String chunks = stage("chunks", "");
        String centroids = stage("taxonomy_centroids", "");
        ctx().update(DATA_MOVES).set(DATA_MOVES.PAUSED_AT, DSL.currentOffsetDateTime())
            .set(DATA_MOVES.PAUSED_BY, "operator").where(paused ? DATA_MOVES.LABEL.in(chunks, centroids) : DATA_MOVES.LABEL.eq(centroids)).execute();
        // Completed dml_utils runs survive registry resets between parameter values.
        register(paused ? "unrelated-paused" : "unrelated-active", "plain_rows", 50000, 0);
        var worker = worker(resetInstaller(), null);
        su.setAutoCommit(false);
        try {
            ctx().select(DATA_MOVES.LABEL).from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(chunks)).forUpdate().fetchSingle();
            assertThat(worker.runCycle()).isOne();
            assertEveryRowMovedOnce("plain_rows", 100_000);
            assertThat(activeRuns(chunks)).isEmpty();
            assertThat(verification(chunks)).isEqualTo(DataMoveTestFixtures.resource("legacy-chunks.sql"));
            assertThat(verification(centroids)).isEqualTo(Rdr229SwapMove.spec("taxonomy_centroids").verification());
        } finally {
            su.rollback();
            su.setAutoCommit(true);
        }
        worker.runCycle();
        assertThat(verification(chunks)).isEqualTo(Rdr229SwapMove.spec("chunks").verification());
        assertThat(activeRuns(chunks).isEmpty()).isEqualTo(paused);
    }

    @Test
    void aNearMatchIsNotRewritten() {
        String label = stage("chunks", " ");
        SwapVerificationUpgrade.run(ctx(), "chunks");
        assertThat(verification(label)).isEqualTo(DataMoveTestFixtures.resource("legacy-chunks.sql") + " ");
    }
}
