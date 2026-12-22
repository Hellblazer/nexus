// SPDX-License-Identifier: AGPL-3.0-or-later
package dev.nexus.service.vectors;

import dev.nexus.service.datamove.SwapVerificationUpgrade;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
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
            var m = DATA_MOVES;
            assertThat(ctx.update(m).set(m.VERIFICATION, legacy).set(m.FAILED_AT, DSL.currentOffsetDateTime())
                .set(m.FAILURE, reason).set(m.PAUSED_AT, DSL.currentOffsetDateTime()).set(m.PAUSED_BY, "operator")
                .where(m.LABEL.eq(CHUNKS_SWAP)).execute()).isEqualTo(1);
            assertThat(ctx.update(m).set(m.VERIFICATION, legacyCentroids).set(m.FAILED_AT, DSL.currentOffsetDateTime())
                .set(m.FAILURE, "unrelated failure").where(m.LABEL.eq(CENTROIDS_SWAP)).execute()).isEqualTo(1);
            for (String table : java.util.List.of("chunks", "taxonomy_centroids")) {
                SwapVerificationUpgrade.run(ctx, table);
                SwapVerificationUpgrade.run(ctx, table);
            }
            var repaired = ctx.selectFrom(m).where(m.LABEL.eq(CHUNKS_SWAP)).fetchSingle();
            assertThat(repaired.get(m.VERIFICATION)).isEqualTo(Rdr229SwapMove.spec("chunks").verification());
            assertThat(repaired.get(m.PAUSED_AT)).isNotNull();
            assertThat(repaired.get(m.PAUSED_BY)).isEqualTo("operator");
            if (missingKey) {
                assertThat(repaired.get(m.FAILED_AT)).isNotNull();
                assertThat(repaired.get(m.FAILURE)).isEqualTo(reason);
            } else {
                assertThat(repaired.get(m.FAILED_AT)).isNull();
                assertThat(repaired.get(m.FAILURE)).isNull();
            }
            var other = ctx.selectFrom(m).where(m.LABEL.eq(CENTROIDS_SWAP)).fetchSingle();
            assertThat(other.get(m.VERIFICATION)).isEqualTo(Rdr229SwapMove.spec("taxonomy_centroids").verification());
            assertThat(other.get(m.FAILED_AT)).isNotNull();
            assertThat(other.get(m.FAILURE)).isEqualTo("unrelated failure");
            return null;
        });
    }
}
