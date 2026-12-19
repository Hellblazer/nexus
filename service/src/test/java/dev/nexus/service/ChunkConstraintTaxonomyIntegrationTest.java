// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.fasterxml.jackson.databind.JsonNode;
import dev.nexus.service.db.Chash;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;

import java.net.http.HttpResponse;
import java.sql.Connection;
import java.util.List;
import java.util.Map;

/**
 * RDR-229 P4.3 (nexus-p2m1x.39): {@code add-constraints} and {@code validate-constraints} on an install that holds a
 * retired {@code taxonomy__} collection with a key outside the allow-list. The allow-list CHECK no longer exempts the
 * name, and the sweep will not rewrite it, so the add leaves its row behind by name with the reason, the database
 * refuses a write to the row, and validate is refused until the operator deletes the collection. One container, so the
 * steps are ordered; {@link ChunkConstraintRoutesIntegrationTest} pins the same two routes for the other collections.
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class ChunkConstraintTaxonomyIntegrationTest extends ChunkKeysTestBase {

    private static final String T = "cct-tax";
    private String live;
    private String taxonomy;
    private String taxonomyRow;

    @org.junit.jupiter.api.BeforeAll
    void seedTenant() throws Exception {
        tenantToken(T);
        live = conformant("cct-tax");
        taxonomy = TAXONOMY_NAME_PREFIX + "cct";
        seed(T, live, Map.of("c1", keyed(T, live, "c1"), "c2", keyed(T, live, "c2")));
        taxonomyRow = seed(T, taxonomy, Map.of("t1", legacy(Map.of("topic_id", 4, "title", "off the list")))).get(0);
    }

    private static Map<String, Object> legacy(Map<String, Object> m) {
        return new java.util.LinkedHashMap<>(m);
    }

    @Test
    @Order(1)
    void addSucceedsAndNamesTheRetiredTaxonomyCollectionItLeavesBehind() throws Exception {
        HttpResponse<String> r = post("/v1/admin/chunk-keys/add-constraints", ROOT, plan());

        assertThat(r.statusCode()).as("the retired collection is left behind, it does not stop the add: " + r.body())
            .isEqualTo(200);
        JsonNode left = json(r).path("left_behind");
        assertThat(left).hasSize(1);
        assertThat(left.get(0).path("tenant").asText()).isEqualTo(T);
        JsonNode blocked = left.get(0).path("blocked_collections");
        assertThat(blocked).hasSize(1);
        assertThat(blocked.get(0).path("collection").asText()).isEqualTo(taxonomy);
        assertThat(blocked.get(0).path("blocked").asText()).isEqualTo("taxonomy_collection_retired");
        assertThat(blocked.get(0).path("retired_key_rows").asLong()).isEqualTo(1);
        assertThat(metadataOf(T, taxonomy, taxonomyRow)).as("the add rewrites no row").containsKey("title");
    }

    @Test
    @Order(2)
    void afterTheAdd_theDatabaseNoLongerExemptsTheTaxonomyRow_itIsFrozenLikeAnyOtherLeftBehind() throws Exception {
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            assertThatThrownBy(() -> ctx.update(CHUNKS).set(CHUNKS.LAST_WRITTEN_AT, STAMP.plusDays(1))
                .where(CHUNKS.TENANT_ID.eq(T)).and(CHUNKS.CHASH.eq(Chash.fromHex(taxonomyRow).toBytes())).execute())
                .as("a NOT VALID CHECK is evaluated on every new row version, and the name is no longer exempt")
                .hasMessageContaining("chunks_metadata_keys_check");
        }
    }

    @Test
    @Order(3)
    void anOlderClientsPlanNamingTheRetiredPrefixIsJudgedLikeTheCurrentOne_onValidateAndOnAdd() throws Exception {
        Map<String, Object> older = plan("bypass_prefixes", List.of("quarantine-", TAXONOMY_NAME_PREFIX));

        HttpResponse<String> validate = post("/v1/admin/chunk-keys/validate-constraints", ROOT, older);
        assertThat(validate.statusCode()).as("accepted and judged on the tenant (409), not refused as a 400: " + validate.body())
            .isEqualTo(409);
        assertThat(json(validate).path("reason").asText()).isEqualTo("tenant_violates_constraint");
        assertThat(json(validate).path("tenants").get(0).path("retired_key_rows").asLong()).isEqualTo(1);

        HttpResponse<String> add = post("/v1/admin/chunk-keys/add-constraints", ROOT, older);
        assertThat(add.statusCode()).as("the add is idempotent and takes the older plan: " + add.body()).isEqualTo(200);
        assertThat(json(add).path("left_behind").get(0).path("blocked_collections").get(0).path("blocked").asText())
            .isEqualTo("taxonomy_collection_retired");
    }

    @Test
    @Order(4)
    void validateIsRefusedWhileTheRetiredTaxonomyRowStands_andRunsOnceItIsDeleted() throws Exception {
        HttpResponse<String> r = post("/v1/admin/chunk-keys/validate-constraints", ROOT, plan());

        assertThat(r.statusCode()).as(r.body()).isEqualTo(409);
        JsonNode body = json(r);
        assertThat(body.path("reason").asText()).isEqualTo("tenant_violates_constraint");
        JsonNode tenant = body.path("tenants").get(0);
        assertThat(tenant.path("tenant").asText()).isEqualTo(T);
        assertThat(tenant.path("retired_key_rows").asLong()).isEqualTo(1);

        try (Connection su = pg.createConnection("")) {
            DSL.using(su, SQLDialect.POSTGRES).deleteFrom(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(T)).and(CHUNKS.CHASH.eq(Chash.fromHex(taxonomyRow).toBytes())).execute();
        }
        assertThat(post("/v1/admin/chunk-keys/validate-constraints", ROOT, plan()).statusCode())
            .as("with the collection's row gone the constraints validate").isEqualTo(200);
    }
}
