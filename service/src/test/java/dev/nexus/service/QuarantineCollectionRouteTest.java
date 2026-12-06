// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.TenantConstants;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-wbfpw.71 at the wire: the four routes that would move or delete a {@code quarantine-} collection's rows
 * with no audit row answer 400 and name the sanctioned verbs, and the collection-delete route takes the origin's
 * quarantine rows with it and reports them. The repository-level behaviour is
 * {@link QuarantineCollectionLifecycleTest}; this is the HTTP mapping that test cannot reach (a refusal that
 * reached the generic catch would read as a 500 and discard the message naming the remedy).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class QuarantineCollectionRouteTest {

    private static final String TOKEN = "quarantine-route-token-0123456789abcdef";
    private static final String SVC_ROLE = "svc_quarantine_route";
    private static final String SVC_PASS = "svc_quarantine_route_pass";
    private static final String TENANT = TenantConstants.DEFAULT_TENANT;
    private static final TypeReference<Map<String, Object>> MAP_T = new TypeReference<>() {};

    private static final String ORIGIN = "knowledge__qroute-origin__minilm-l6-v2-384__v1";
    private static final String OTHER = "knowledge__qroute-other__minilm-l6-v2-384__v1";
    private static final String SIBLING = "quarantine-" + ORIGIN;

    PostgreSQLContainer<?> pg;
    NexusService service;
    HttpClient http;
    com.zaxxer.hikari.HikariDataSource svcDs;
    ObjectMapper mapper;
    String quarantinedHex;

    @BeforeAll
    void startAll() throws Exception {
        mapper = new ObjectMapper();
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
            PgContainerHelper.seedServiceToken(DSL.using(su, SQLDialect.POSTGRES), TOKEN, TENANT, "test-bound");
        }
        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(cfg);
        var tenantScope = new dev.nexus.service.db.TenantScope(svcDs);
        var embedder = new PgVectorRepositoryContractTest.FakeEmbedder(384);
        var vecRepo = new dev.nexus.service.vectors.PgVectorRepository(tenantScope, embedder, embedder);
        service = new NexusService(0, TOKEN, svcDs, null, null, vecRepo);
        service.start();
        http = TestHttp.client();

        // Burn the once-per-process ghost sweep before registering anything (it deletes registered but chunkless
        // collections), as CatalogHandlerRehomeTest does and for the same reason.
        var warmup = TestHttp.request("http://127.0.0.1:" + service.getPort() + "/v1/catalog/collections/list")
            .header("Authorization", "Bearer " + TOKEN).GET().build();
        http.send(warmup, HttpResponse.BodyHandlers.ofString());

        quarantinedHex = Chash.ofText(SIBLING + "/route").toHex();
        try (Connection su = pg.createConnection("")) {
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(dsl, TENANT, ORIGIN);
            PgContainerHelper.insertCollection(dsl, TENANT, OTHER);
            PgContainerHelper.insertCollection(dsl, TENANT, SIBLING);
            PgContainerHelper.insertChunks(dsl, TENANT, SIBLING, List.of(quarantinedHex), List.of("route text"),
                List.of(new float[384]),
                List.of(Map.<String, Object>of("origin_collection", ORIGIN, "origin_collection_id", originId(dsl, ORIGIN),
                    "quarantined_at", "2026-09-01T00:00:00Z")));
        }
    }

    @AfterAll
    void stopAll() throws Exception {
        if (service != null) service.stop();
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    private void assertRefusal(HttpResponse<String> resp) {
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(400);
        assertThat(resp.body()).contains(SIBLING).contains("nx t3 quarantine restore").contains("nx t3 gc");
    }

    @Test
    void storeDeleteOnAQuarantineCollection_is400_namingTheVerbs() throws Exception {
        assertRefusal(post("/v1/vectors/store-delete",
            "{\"collection\":\"" + SIBLING + "\",\"ids\":[\"" + quarantinedHex + "\"]}"));
    }

    @Test
    void renameOfAQuarantineCollection_is400_asSourceAndAsTarget() throws Exception {
        assertRefusal(post("/v1/catalog/collections/rename",
            "{\"old_name\":\"" + SIBLING + "\",\"new_name\":\"knowledge__qroute-new__minilm-l6-v2-384__v1\"}"));
        assertRefusal(post("/v1/catalog/collections/rename",
            "{\"old_name\":\"" + ORIGIN + "\",\"new_name\":\"" + SIBLING + "\"}"));
    }

    @Test
    void chashRenameOfAQuarantineCollection_is400() throws Exception {
        assertRefusal(post("/v1/chash/rename_collection",
            "{\"old\":\"" + SIBLING + "\",\"new\":\"" + OTHER + "\"}"));
        assertRefusal(post("/v1/chash/rename_collection",
            "{\"old\":\"" + OTHER + "\",\"new\":\"" + SIBLING + "\"}"));
    }

    @Test
    void rehomeOfAQuarantineCollection_is400_asSourceAndAsTarget() throws Exception {
        assertRefusal(post("/v1/catalog/collections/rehome",
            "{\"source\":\"" + SIBLING + "\",\"target\":\"" + OTHER + "\"}"));
        assertRefusal(post("/v1/catalog/collections/rehome",
            "{\"source\":\"" + OTHER + "\",\"target\":\"" + SIBLING + "\"}"));
    }

    @Test
    void theRefusedRoutesLeftTheRowInPlace() throws Exception {
        // Order-independent of the other tests: they all refuse, so the row is still there whenever this runs.
        var resp = post("/v1/catalog/collections/delete", "{\"name\":\"knowledge__qroute-absent__minilm-l6-v2-384__v1\"}");
        assertThat(resp.statusCode()).isEqualTo(200);
        try (Connection su = pg.createConnection("")) {
            assertThat(DSL.using(su, SQLDialect.POSTGRES)
                .fetchCount(dev.nexus.service.jooq.nexus.Tables.CHUNKS,
                    dev.nexus.service.jooq.nexus.Tables.CHUNKS.COLLECTION.eq(SIBLING))).isEqualTo(1);
        }
    }

    @Test
    void collectionDeleteOfTheOrigin_takesItsQuarantineRows_andReportsThem() throws Exception {
        String origin = "knowledge__qroute-del__minilm-l6-v2-384__v1";
        String sibling = "quarantine-" + origin;
        String hex = Chash.ofText(sibling + "/del").toHex();
        try (Connection su = pg.createConnection("")) {
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(dsl, TENANT, origin);
            PgContainerHelper.insertCollection(dsl, TENANT, sibling);
            PgContainerHelper.insertChunks(dsl, TENANT, sibling, List.of(hex), List.of("del text"),
                List.of(new float[384]), List.of(quarantineTag(dsl, origin)));
        }

        var resp = post("/v1/catalog/collections/delete", "{\"name\":\"" + origin + "\"}");

        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        @SuppressWarnings("unchecked")
        var deleted = (Map<String, Object>) mapper.readValue(resp.body(), MAP_T).get("deleted");
        assertThat(((Number) deleted.get("quarantine_chunks")).intValue()).isEqualTo(1);
        var audit = get("/v1/catalog/gc_audit/list?collection=" + sibling);
        assertThat(audit.statusCode()).as(audit.body()).isEqualTo(200);
        assertThat(audit.body()).contains("collection_delete_quarantine").contains(hex);
    }

    private void seedOriginWithQuarantineRow(String origin, String sibling, String hex) throws Exception {
        try (Connection su = pg.createConnection("")) {
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(dsl, TENANT, origin);
            PgContainerHelper.insertCollection(dsl, TENANT, sibling);
            PgContainerHelper.insertChunks(dsl, TENANT, sibling, List.of(hex), List.of("seed text"),
                List.of(new float[384]), List.of(quarantineTag(dsl, origin)));
        }
    }

    /**
     * What the engine's mover writes on a quarantine row: the origin's label and its registry id. From the latch (RDR-229 P4.0 stage B) a row is
     * the origin's by the id alone, so a seed with the label tag only is no sibling of any collection.
     */
    private static Map<String, Object> quarantineTag(org.jooq.DSLContext dsl, String origin) {
        return Map.of("origin_collection", origin, "origin_collection_id", originId(dsl, origin));
    }

    private static long originId(org.jooq.DSLContext dsl, String origin) {
        return dev.nexus.service.db.CollectionIds.require(dsl, TENANT, origin);
    }

    private int quarantineChunks(HttpResponse<String> resp) throws Exception {
        assertThat(resp.statusCode()).as(resp.body()).isEqualTo(200);
        @SuppressWarnings("unchecked")
        var deleted = (Map<String, Object>) mapper.readValue(resp.body(), MAP_T).get("deleted");
        return ((Number) deleted.get("quarantine_chunks")).intValue();
    }

    private int chunksIn(String collection) throws Exception {
        try (Connection su = pg.createConnection("")) {
            return DSL.using(su, SQLDialect.POSTGRES).fetchCount(dev.nexus.service.jooq.nexus.Tables.CHUNKS,
                dev.nexus.service.jooq.nexus.Tables.CHUNKS.COLLECTION.eq(collection));
        }
    }

    @Test
    void collectionDeleteWithKeepQuarantine_leavesTheRows_andWithoutItTakesThem() throws Exception {
        String origin = "knowledge__qroute-keep__minilm-l6-v2-384__v1";
        String sibling = "quarantine-" + origin;
        String hex = Chash.ofText(sibling + "/keep").toHex();
        seedOriginWithQuarantineRow(origin, sibling, hex);

        var kept = post("/v1/catalog/collections/delete", "{\"name\":\"" + origin + "\",\"keep_quarantine\":true}");

        assertThat(quarantineChunks(kept)).isZero();
        assertThat(chunksIn(sibling)).as("keep_quarantine:true leaves the row").isEqualTo(1);

        // The field omitted (an older client) or false: today's behaviour. A second origin: a collection registered again under the first's
        // label is a new collection with a new id, and the quarantine rows are tagged with the first one's id (RDR-229 P4.0 stage B).
        String originOmitted = "knowledge__qroute-keep-omitted__minilm-l6-v2-384__v1";
        String siblingOmitted = "quarantine-" + originOmitted;
        seedOriginWithQuarantineRow(originOmitted, siblingOmitted, Chash.ofText(siblingOmitted + "/keep").toHex());
        var omitted = post("/v1/catalog/collections/delete", "{\"name\":\"" + originOmitted + "\"}");
        assertThat(quarantineChunks(omitted)).isEqualTo(1);
        assertThat(chunksIn(siblingOmitted)).isZero();
        assertThat(chunksIn(sibling)).as("the kept rows are still there").isEqualTo(1);

        String origin2 = "knowledge__qroute-keep2__minilm-l6-v2-384__v1";
        String sibling2 = "quarantine-" + origin2;
        seedOriginWithQuarantineRow(origin2, sibling2, Chash.ofText(sibling2 + "/keep").toHex());
        var explicitFalse = post("/v1/catalog/collections/delete",
            "{\"name\":\"" + origin2 + "\",\"keep_quarantine\":false}");
        assertThat(quarantineChunks(explicitFalse)).isEqualTo(1);
    }

    @Test
    void collectionDeleteRefusesAPresentNonBooleanKeepQuarantine_andLeavesEverythingInPlace() throws Exception {
        String origin = "knowledge__qroute-keepbad__minilm-l6-v2-384__v1";
        String sibling = "quarantine-" + origin;
        seedOriginWithQuarantineRow(origin, sibling, Chash.ofText(sibling + "/bad").toHex());

        for (String bad : new String[] {"\"true\"", "1", "\"\"", "[true]"}) {
            var resp = post("/v1/catalog/collections/delete",
                "{\"name\":\"" + origin + "\",\"keep_quarantine\":" + bad + "}");
            assertThat(resp.statusCode()).as("keep_quarantine=" + bad).isEqualTo(400);
            assertThat(resp.body()).contains("keep_quarantine");
        }
        assertThat(chunksIn(sibling)).as("a refused request deleted nothing").isEqualTo(1);

        // JSON null reads as absent: the default.
        var nul = post("/v1/catalog/collections/delete", "{\"name\":\"" + origin + "\",\"keep_quarantine\":null}");
        assertThat(nul.statusCode()).isEqualTo(200);
        assertThat(quarantineChunks(nul)).isEqualTo(1);
    }

    @Test
    void collectionDeleteOfAQuarantineName_reportsTheRowsItRemoved() throws Exception {
        String origin = "knowledge__qroute-qname__minilm-l6-v2-384__v1";
        String sibling = "quarantine-" + origin;
        seedOriginWithQuarantineRow(origin, sibling, Chash.ofText(sibling + "/q").toHex());

        // keep_quarantine means nothing for a quarantine name: it is ignored, the collection's own rows go.
        var resp = post("/v1/catalog/collections/delete", "{\"name\":\"" + sibling + "\",\"keep_quarantine\":true}");

        assertThat(quarantineChunks(resp)).isEqualTo(1);
        assertThat(chunksIn(sibling)).isZero();
    }

    private HttpResponse<String> get(String path) throws Exception {
        var req = TestHttp.request("http://127.0.0.1:" + service.getPort() + path)
            .header("Authorization", "Bearer " + TOKEN).GET().build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    private HttpResponse<String> post(String path, String json) throws Exception {
        var req = TestHttp.request("http://127.0.0.1:" + service.getPort() + path)
            .header("Authorization", "Bearer " + TOKEN)
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(json))
            .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }
}
