// SPDX-License-Identifier: AGPL-3.0-or-later
package dev.nexus.service.vectors;

import org.junit.jupiter.api.Tag;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

import static org.assertj.core.api.Assertions.assertThat;

@Tag("integration")
class Rdr229SwapVerificationIntegrationTest extends LeafIndexPassTestBase {
    @ParameterizedTest
    @CsvSource({"false,false", "true,false", "false,true", "true,true"})
    void upgradeClearsOnlyFalseLegacyFailuresAndPreservesPauses(boolean completionTransaction, boolean missingKey) throws Exception {
        newTenant("upgrade");
        try (var pass = openPass()) {
            pass.runOnce();
        }
        if (missingKey) {
            newTenant("unindexed", true);
        }
        asOwner(ctx -> {
            String legacy = Rdr229SwapMove.legacyLeafKeyVerification("chunks", "chash");
            String legacyCentroids = Rdr229SwapMove.legacyLeafKeyVerification("taxonomy_centroids", "topic_id");
            String reason = "verification of rdr229-swap-chunks"
                + (completionTransaction ? " in the completion transaction" : "")
                + " found old-shape rows in nexus.chunks: table-wide=4"
                + (completionTransaction ? " (written after the first pass)" : "");
            assertThat(ctx.execute("""
                UPDATE nexus.data_moves SET verification=?, failed_at=now(), failure=?, paused_at=now(), paused_by='operator'
                WHERE label=?
                """, legacy, reason,
                CHUNKS_SWAP)).isEqualTo(1);
            assertThat(ctx.execute("""
                UPDATE nexus.data_moves SET verification=?, failed_at=now(), failure='unrelated failure'
                WHERE label=?
                """, legacyCentroids, CENTROIDS_SWAP)).isEqualTo(1);
            Rdr229SwapMove.upgradeLeafVerifications(ctx);
            Rdr229SwapMove.upgradeLeafVerifications(ctx);
            var repaired = ctx.fetchOne("SELECT verification, failed_at, failure, paused_at, paused_by FROM nexus.data_moves WHERE label=?", CHUNKS_SWAP);
            assertThat(repaired.get("verification")).isEqualTo(Rdr229SwapMove.spec("chunks").verification());
            assertThat(repaired.get("paused_at")).isNotNull();
            assertThat(repaired.get("paused_by")).isEqualTo("operator");
            if (missingKey) {
                assertThat(repaired.get("failed_at")).isNotNull();
                assertThat(repaired.get("failure")).isEqualTo(reason);
            } else {
                assertThat(repaired.get("failed_at")).isNull();
                assertThat(repaired.get("failure")).isNull();
            }
            var other = ctx.fetchOne("SELECT verification, failed_at, failure FROM nexus.data_moves WHERE label=?", CENTROIDS_SWAP);
            assertThat(other.get("verification")).isEqualTo(Rdr229SwapMove.spec("taxonomy_centroids").verification());
            assertThat(other.get("failed_at")).isNotNull();
            assertThat(other.get("failure")).isEqualTo("unrelated failure");
            return null;
        });
    }
}
