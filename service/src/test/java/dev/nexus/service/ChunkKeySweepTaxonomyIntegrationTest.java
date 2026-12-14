// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * RDR-229 P4.3 (nexus-p2m1x.39): a {@code taxonomy__} collection left the chunk-key bypass set, so the retire-keys sweep
 * counts it. It is blocked with its own reason ({@code taxonomy_collection_retired}), no census is read for it, and its
 * rows are never rewritten, however the call names it. {@link ChunkKeySweepIntegrationTest} pins the same collection
 * inside the sweep's other fixtures (the dry run, a rerun, a forged or signed resume).
 */
class ChunkKeySweepTaxonomyIntegrationTest extends ChunkKeysTestBase {

    private static Map<String, Map<String, Object>> rows(Object... pairs) {
        Map<String, Map<String, Object>> m = new LinkedHashMap<>();
        for (int i = 0; i < pairs.length; i += 2) {
            @SuppressWarnings("unchecked")
            Map<String, Object> meta = (Map<String, Object>) pairs[i + 1];
            m.put((String) pairs[i], meta);
        }
        return m;
    }

    /** A row that holds keys outside the allow-list. */
    private static Map<String, Object> legacy(Map<String, Object> keyed) {
        Map<String, Object> m = new LinkedHashMap<>(keyed);
        m.put("title", "a title");
        m.put("tags", "a,b");
        return m;
    }

    @SuppressWarnings("unchecked")
    private static dev.nexus.service.vectors.ChunkKeyPlan enginePlan() {
        return dev.nexus.service.vectors.ChunkKeyPlan.of((List<String>) plan().get("allowed_keys"),
            (List<String>) plan().get("bypass_prefixes"), (List<String>) plan().get("quarantine_implies"));
    }

    @Test
    void aRetiredTaxonomyCollectionIsBlockedWithItsOwnReason_withoutAskingTheCensus_andApplyLeavesItWhole()
            throws Exception {
        String tenant = "sw-taxonomy";
        String taxonomy = TAXONOMY_NAME_PREFIX + "centroids";
        List<String> rows = seed(tenant, taxonomy, rows("t1", legacy(Map.of("topic_id", 4, "label", "kept"))));
        Map<String, Object> before = metadataOf(tenant, taxonomy, rows.get(0));
        try (var superDs = PgContainerHelper.superuserDataSource(pg)) {
            var scope = new dev.nexus.service.db.TenantScope(superDs);
            var asked = new java.util.concurrent.atomic.AtomicInteger();
            var sweep = new dev.nexus.service.vectors.ChunkKeySweep(scope, (t, c, bound) -> {
                asked.incrementAndGet();
                return 0L;
            });
            var report = sweep.dryRun(tenant, enginePlan(), Map.of(), 1000, false);
            assertThat(report.collections()).hasSize(1);
            assertThat(report.collections().get(0).collection()).isEqualTo(taxonomy);
            assertThat(report.collections().get(0).blockedReason()).isEqualTo("taxonomy_collection_retired");
            assertThat(report.collections().get(0).retiredRows()).isEqualTo(1);
            assertThat(report.sweepableRows()).isZero();
            assertThat(asked.get()).as("the name decides: no census is read for it").isZero();

            var applied = sweep.apply(tenant, enginePlan(), Map.of(), null, 1000, 5, java.time.Duration.ofSeconds(30),
                null);
            assertThat(applied.rowsSwept()).isZero();
            assertThat(applied.blocked()).extracting(dev.nexus.service.vectors.ChunkKeySweep.Blocked::reason)
                .containsExactly("taxonomy_collection_retired");
            var named = sweep.apply(tenant, enginePlan(), Map.of(), taxonomy, 1000, 5,
                java.time.Duration.ofSeconds(30), null);
            assertThat(named.rowsSwept()).as("naming it with only= does not unblock it").isZero();
        }
        assertThat(metadataOf(tenant, taxonomy, rows.get(0))).isEqualTo(before).containsKey("title");
    }

    @Test
    void aRetiredTaxonomyCollectionWithNoRetiredKeyIsNotListed_onlyOneHoldingRowsTheAllowListWouldStripIs()
            throws Exception {
        String tenant = "sw-taxonomy-clean";
        String token = tenantToken(tenant);
        String taxonomy = TAXONOMY_NAME_PREFIX + "clean";
        seed(tenant, taxonomy, rows("t1", keyed(tenant, taxonomy, "t1")));

        JsonNode dry = json(sweep(token, plan()));

        assertThat(dry.path("collections")).isEmpty();
        assertThat(dry.path("totals").path("blocked_rows").asLong()).isZero();
    }
}
