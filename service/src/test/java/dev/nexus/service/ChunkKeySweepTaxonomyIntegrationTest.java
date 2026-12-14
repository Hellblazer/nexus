// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;

import java.net.http.HttpResponse;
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

    /** A tenant with a swept-able live collection, a quarantine sibling and a retired taxonomy collection. */
    private record Fx(String tenant, String token, String live, String taxonomy, List<String> liveRows,
                      List<String> taxonomyRows) {}

    private Fx fixture(String tenant, Map<String, Object> taxonomyRow) throws Exception {
        String token = tenantToken(tenant);
        String live = conformant(tenant);
        String taxonomy = TAXONOMY_NAME_PREFIX + tenant;
        List<String> liveRows = seed(tenant, live, rows("l1", legacy(keyed(tenant, live, "l1")),
            "l2", legacy(keyed(tenant, live, "l2"))));
        List<String> taxonomyRows = seed(tenant, taxonomy, rows("t1", taxonomyRow));
        return new Fx(tenant, token, live, taxonomy, liveRows, taxonomyRows);
    }

    private static JsonNode collectionRow(JsonNode body, String collection) {
        for (JsonNode c : body.path("collections")) {
            if (collection.equals(c.path("collection").asText())) {
                return c;
            }
        }
        throw new AssertionError("no row for " + collection + " in " + body.path("collections"));
    }

    @Test
    void overHttp_theDryRunListsTheTaxonomyCollectionBlocked_applySweepsOnlyTheLiveOne_andARerunLeavesTheTaxonomyRow()
            throws Exception {
        Fx f = fixture("sw-tax-http", legacy(Map.of("anything", "goes", "title", "kept")));
        Map<String, Object> before = metadataOf(f.tenant(), f.taxonomy(), f.taxonomyRows().get(0));

        JsonNode dry = json(sweep(f.token(), plan()));
        assertThat(dry.path("collections")).hasSize(2);
        JsonNode t = collectionRow(dry, f.taxonomy());
        assertThat(t.path("blocked").asText()).isEqualTo("taxonomy_collection_retired");
        assertThat(t.path("retired_key_rows").asLong()).isEqualTo(1);
        assertThat(t.path("sweepable_rows").asLong()).isZero();
        assertThat(collectionRow(dry, f.live()).path("sweepable_rows").asLong()).isEqualTo(2);
        assertThat(dry.path("totals").path("blocked_rows").asLong()).isEqualTo(1);

        JsonNode applied = json(sweep(f.token(), plan("dry_run", false)));
        assertThat(applied.path("rows_swept").asLong()).as("the live collection's two rows, not the taxonomy one")
            .isEqualTo(2);
        assertThat(applied.path("blocked_collections").get(0).path("collection").asText()).isEqualTo(f.taxonomy());
        assertThat(metadataOf(f.tenant(), f.taxonomy(), f.taxonomyRows().get(0))).isEqualTo(before);

        JsonNode again = json(sweep(f.token(), plan()));
        assertThat(again.path("collections")).hasSize(1);
        assertThat(again.path("collections").get(0).path("collection").asText()).isEqualTo(f.taxonomy());
    }

    @Test
    void aForgedResumeAndAnOnlyOptionNamingTheTaxonomyCollectionSweepNothingOfIt() throws Exception {
        Fx f = fixture("sw-tax-forged", legacy(Map.of("anything", "goes", "title", "kept")));
        Map<String, Object> forged = new LinkedHashMap<>();
        forged.put("cursor", null);
        forged.put("collections", List.of(f.taxonomy(), f.live()));
        forged.put("blocked", List.of());
        forged.put("remaining", 99);

        JsonNode body = json(sweep(f.token(), plan("dry_run", false, "resume", forged)));

        assertThat(body.path("resume_ignored").asBoolean()).isTrue();
        assertThat(metadataOf(f.tenant(), f.taxonomy(), f.taxonomyRows().get(0))).containsKey("title");
        List<String> blockedNames = new java.util.ArrayList<>();
        body.path("blocked_collections").forEach(c -> blockedNames.add(c.path("collection").asText()));
        assertThat(blockedNames).containsExactly(f.taxonomy());

        JsonNode named = json(sweep(f.token(), plan("dry_run", false, "collection", f.taxonomy())));
        assertThat(named.path("rows_swept").asLong()).as("naming it with collection= does not unblock it").isZero();
        assertThat(metadataOf(f.tenant(), f.taxonomy(), f.taxonomyRows().get(0))).containsKey("title");
    }

    /** nexus-p2m1x.39, an older client: it still names the retired prefix, the engine takes the plan and exempts nothing. */
    @Test
    void anOlderClientsPlanNamingTheRetiredPrefixIsAcceptedOverHttp_andTheTaxonomyCollectionIsStillBlocked()
            throws Exception {
        Fx f = fixture("sw-tax-oldplan", legacy(Map.of("anything", "goes", "title", "kept")));
        Map<String, Object> oldPlan = plan("bypass_prefixes", List.of("quarantine-", TAXONOMY_NAME_PREFIX));

        HttpResponse<String> r = sweep(f.token(), oldPlan);

        assertThat(r.statusCode()).as("accepted, not a 400: " + r.body()).isEqualTo(200);
        JsonNode body = json(r);
        assertThat(collectionRow(body, f.taxonomy()).path("blocked").asText())
            .as("the entry exempts nothing: the collection is counted and blocked like any other").isEqualTo(
                "taxonomy_collection_retired");
        assertThat(body.path("totals").path("sweepable_rows").asLong()).isEqualTo(2);
        assertThat(json(sweep(f.token(), plan())).path("totals"))
            .as("the same answer as the plan a current client sends").isEqualTo(body.path("totals"));
    }

    @Test
    void aTaxonomyRowCarryingATtlOrARowKeyRaisesNeitherPrecondition_butALiveRowDoes() throws Exception {
        Fx f = fixture("sw-tax-pre", legacy(Map.of("ttl_days", "30", "quarantined_by", "engine", "title", "kept")));
        // The control: the same keys on a live collection's row do count, so the zeros below are not a blind query.
        String control = conformant("sw-tax-pre-control");
        seed(f.tenant(), control, rows("c1", legacy(keyed(f.tenant(), control, "c1", "ttl_days", "30",
            "quarantined_by", "engine"))));

        JsonNode pre = json(sweep(f.token(), plan())).path("preconditions");

        assertThat(pre.path("keyless_ttl_rows").asLong()).as("only the live control row").isEqualTo(1);
        assertThat(pre.path("row_keys_on_live_rows").asLong()).as("only the live control row").isEqualTo(1);
    }
}
