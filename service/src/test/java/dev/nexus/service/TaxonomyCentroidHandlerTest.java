package dev.nexus.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.db.TenantConstants;
import org.testcontainers.containers.PostgreSQLContainer;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.within;

/**
 * RDR-156 bead nexus-t1hnc.3 — TaxonomyHandler centroid endpoint tests.
 *
 * <p>Proves the seven {@code /v1/taxonomy/centroids/*} routes over the full service HTTP
 * stack: route wiring, JSON return-SHAPE (snake_case keys the Python centroid-port reads),
 * {@code JsonInclude.ALWAYS} keeping nullable label/doc_count present, auth, and RLS.
 *
 * <p>Hermetic: embedded Postgres (Testcontainers pgvector), port 0, requires Docker.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class TaxonomyCentroidHandlerTest {

    private static final String TOKEN = "centroid-handler-test-token-abc123";
    private static final String SVC_ROLE = "svc_centroid_handler_test";
    private static final String SVC_PASS = "svc_centroid_handler_test_pass";
    private static final String TENANT = TenantConstants.DEFAULT_TENANT;

    /** Seeded {@code nexus.embedding_models} row of dimension 384 (catalog-036-embedding-profile.xml). */
    private static final String MODEL_384 = "minilm-l6-v2-384";

    private static final TypeReference<Map<String, Object>> MAP_T = new TypeReference<>() {};
    private static final TypeReference<List<Map<String, Object>>> LIST_T = new TypeReference<>() {};

    PostgreSQLContainer<?> pg;
    NexusService service;
    HttpClient http;
    com.zaxxer.hikari.HikariDataSource svcDs;
    ObjectMapper mapper;

    @BeforeAll
    void startAll() throws Exception {
        mapper = new ObjectMapper();
        pg = PgContainerHelper.start();

        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
            TaxonomyIdArbiterFixture.ensure(su);
        }
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
            PgContainerHelper.seedServiceToken(
                DSL.using(su, SQLDialect.POSTGRES), TOKEN, TENANT, "test-bound");
        }

        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(SVC_ROLE);
        cfg.setPassword(SVC_PASS);
        cfg.setMaximumPoolSize(5);
        cfg.setAutoCommit(true);
        svcDs = new com.zaxxer.hikari.HikariDataSource(cfg);

        service = new NexusService(0, TOKEN, svcDs);
        service.start();
        http = TestHttp.client();

        // The first authenticated request a tenant makes in a process runs the RDR-204 ghost sweep
        // (CatalogRepository.ensureGhostSweepRanOnce), which deletes every registered collection that
        // has no documents or chunks. Centroid tests register a collection and then upsert only
        // centroids into it, so the sweep must already have run when the first one is registered.
        assertThat(get("/v1/taxonomy/centroids/dimension", TENANT).statusCode())
            .as("warm-up request: runs the tenant's one-time ghost sweep before any collection is registered")
            .isEqualTo(200);
    }

    @AfterAll
    void stopAll() throws Exception {
        if (service != null) service.stop();
        if (svcDs != null)   svcDs.close();
        if (pg != null)      pg.stop();
    }

    /** 384-dim unit vector ({@code x}, {@code y}, 0, ...). */
    private static List<Float> unit(float x, float y) {
        Float[] v = new Float[384];
        java.util.Arrays.fill(v, 0.0f);
        v[0] = x;
        v[1] = y;
        return List.of(v);
    }

    /**
     * Register {@code collection} for the test tenant under the seeded 384-dim model, as production
     * does before any centroid can be filed (RDR-225, nexus-3wh8d.13: a centroid carries its
     * collection's model, and an unregistered collection is a 422). Idempotent; creates the
     * tenant's partition leaves if the service-token trigger has not.
     */
    private void register(String collection, String model) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.insertCollection(DSL.using(su, SQLDialect.POSTGRES), TENANT, collection, model);
        }
    }

    private void upsert(String collection, long topicId, float x, float y,
                        String label, Integer docCount) throws Exception {
        register(collection, MODEL_384);
        var rec = new java.util.LinkedHashMap<String, Object>();
        rec.put("collection", collection);
        rec.put("topic_id", topicId);
        rec.put("embedding", unit(x, y));
        rec.put("label", label);
        rec.put("doc_count", docCount);
        var body = mapper.writeValueAsString(Map.of("records", List.of(rec)));
        var resp = post("/v1/taxonomy/centroids/upsert", TENANT, body);
        assertThat(resp.statusCode()).as("upsert 200 for %s: %s", collection, resp.body()).isEqualTo(200);
    }

    @Test
    void upsertThenQuery_returnsNearestTopicWithSimilarity() throws Exception {
        upsert("knowledge__hq", 100L, 1.0f, 0.0f, "near", 5);
        upsert("knowledge__hq", 200L, 0.6f, 0.8f, "mid",  3);

        var body = mapper.writeValueAsString(Map.of(
            "embedding", unit(1.0f, 0.0f),
            "collection", "knowledge__hq",
            "cross_collection", false,
            "n_results", 2));
        var resp = post("/v1/taxonomy/centroids/query", TENANT, body);
        assertThat(resp.statusCode()).isEqualTo(200);
        var hits = mapper.readValue(resp.body(), LIST_T);
        assertThat(hits).hasSize(2);
        assertThat(((Number) hits.get(0).get("topic_id")).longValue()).isEqualTo(100L);
        assertThat(((Number) hits.get(0).get("similarity")).doubleValue()).isCloseTo(1.0, within(1e-4));
        // snake_case keys present (Python centroid-port contract)
        assertThat(hits.get(0)).containsKeys("topic_id", "similarity");
    }

    @Test
    void count_and_dimension() throws Exception {
        upsert("knowledge__cnt", 1L, 1.0f, 0.0f, "a", 1);
        upsert("knowledge__cnt", 2L, 0.0f, 1.0f, "b", 1);

        var c = mapper.readValue(
            get("/v1/taxonomy/centroids/count?collection=knowledge__cnt", TENANT).body(), MAP_T);
        assertThat(((Number) c.get("count")).intValue()).isEqualTo(2);

        var d = mapper.readValue(
            get("/v1/taxonomy/centroids/dimension", TENANT).body(), MAP_T);
        assertThat(((Number) d.get("dimension")).intValue()).isEqualTo(384);
    }

    @Test
    void byCollection_roundTripsEmbedding_requiresLabel_keepsDocCountNullable() throws Exception {
        // hygiene-001-not-null.xml (nexus-tk070.p6a follow-on) made
        // taxonomy_centroids.label NOT NULL: label is now REQUIRED on every
        // row, so the fixture below supplies one -- the null-label case this
        // test used to exercise no longer round-trips (the INSERT itself
        // would violate the column's NOT NULL constraint). doc_count carries
        // no such constraint and stays the genuinely nullable key: still
        // omitted here so JsonInclude.ALWAYS's "keep nullable keys present as
        // null" behavior stays covered.
        upsert("knowledge__bc", 7L, 0.6f, 0.8f, "bc-label", null);

        var resp = get("/v1/taxonomy/centroids/by_collection?collection=knowledge__bc", TENANT);
        assertThat(resp.statusCode()).isEqualTo(200);
        var rows = mapper.readValue(resp.body(), LIST_T);
        assertThat(rows).hasSize(1);
        var row = rows.get(0);
        assertThat(((Number) row.get("topic_id")).longValue()).isEqualTo(7L);
        assertThat(row.get("collection")).isEqualTo("knowledge__bc");
        assertThat(row).as("label and doc_count keys present (JsonInclude.ALWAYS)")
            .containsKeys("label", "doc_count", "embedding");
        assertThat(row.get("label")).as("label is required (NOT NULL) -- always populated now")
            .isEqualTo("bc-label");
        assertThat(row.get("doc_count")).as("doc_count carries no NOT NULL constraint -- still nullable")
            .isNull();
        @SuppressWarnings("unchecked")
        var emb = (List<Number>) row.get("embedding");
        assertThat(emb).hasSize(384);
        assertThat(emb.get(0).floatValue()).isCloseTo(0.6f, within(1e-4f));
        assertThat(emb.get(1).floatValue()).isCloseTo(0.8f, within(1e-4f));
    }

    @Test
    void delete_thenPurge() throws Exception {
        upsert("knowledge__del", 1L, 1.0f, 0.0f, "a", 1);
        upsert("knowledge__del", 2L, 0.0f, 1.0f, "b", 1);

        var delBody = mapper.writeValueAsString(Map.of(
            "collection", "knowledge__del", "topic_ids", List.of(1L)));
        var delResp = mapper.readValue(post("/v1/taxonomy/centroids/delete", TENANT, delBody).body(), MAP_T);
        assertThat(((Number) delResp.get("deleted")).intValue()).isEqualTo(1);

        var purgeBody = mapper.writeValueAsString(Map.of("collection", "knowledge__del"));
        var purgeResp = mapper.readValue(post("/v1/taxonomy/centroids/purge", TENANT, purgeBody).body(), MAP_T);
        assertThat(((Number) purgeResp.get("deleted")).intValue()).isEqualTo(1);

        var c = mapper.readValue(
            get("/v1/taxonomy/centroids/count?collection=knowledge__del", TENANT).body(), MAP_T);
        assertThat(((Number) c.get("count")).intValue()).isZero();
    }

    @Test
    void crossCollection_excludesSourceCollection() throws Exception {
        upsert("knowledge__xa", 11L, 1.0f, 0.0f, "a", 1);
        upsert("docs__xb",      22L, 1.0f, 0.0f, "b", 1);

        var body = mapper.writeValueAsString(Map.of(
            "embedding", unit(1.0f, 0.0f),
            "collection", "knowledge__xa",
            "cross_collection", true,
            "n_results", 10));
        var hits = mapper.readValue(post("/v1/taxonomy/centroids/query", TENANT, body).body(), LIST_T);
        // cross_collection=true on xa must NOT return topic 11 (its own collection).
        assertThat(hits).extracting(h -> ((Number) h.get("topic_id")).longValue())
            .contains(22L).doesNotContain(11L);
    }

    @Test
    void foreign_returnsAllCollectionsExceptGiven() throws Exception {
        upsert("knowledge__fga", 1L, 1.0f, 0.0f, "a", 1);
        upsert("docs__fgb",      2L, 0.6f, 0.8f, "b", 1);

        var resp = get("/v1/taxonomy/centroids/foreign?collection=knowledge__fga", TENANT);
        assertThat(resp.statusCode()).isEqualTo(200);
        var rows = mapper.readValue(resp.body(), LIST_T);
        assertThat(rows).extracting(r -> ((Number) r.get("topic_id")).longValue())
            .contains(2L).doesNotContain(1L);
        assertThat(rows).allSatisfy(r -> assertThat(r).containsKeys("embedding", "label", "doc_count", "collection"));
    }

    @Test
    void malformedInput_returns400Not500() throws Exception {
        // M1: non-object element in records
        var r1 = post("/v1/taxonomy/centroids/upsert", TENANT, "{\"records\":[123]}");
        assertThat(r1.statusCode()).as("non-object record element -> 400").isEqualTo(400);

        // M3: non-finite embedding value (1e999 parses to Infinity server-side)
        var r2 = post("/v1/taxonomy/centroids/query", TENANT,
            "{\"embedding\":[1e999,0.0],\"collection\":\"knowledge__nan\","
            + "\"cross_collection\":false,\"n_results\":1}");
        assertThat(r2.statusCode()).as("non-finite embedding -> 400").isEqualTo(400);

        // M2: non-numeric topic_ids element
        var r3 = post("/v1/taxonomy/centroids/delete", TENANT,
            "{\"collection\":\"knowledge__x\",\"topic_ids\":[\"foo\"]}");
        assertThat(r3.statusCode()).as("non-numeric topic_id -> 400").isEqualTo(400);
    }

    @Test
    void upsert_unregisteredCollection_returns422() throws Exception {
        // RDR-225: no catalog_collections row means no model to file the centroid under.
        var rec = new java.util.LinkedHashMap<String, Object>();
        rec.put("collection", "knowledge__neverregistered");
        rec.put("topic_id", 1L);
        rec.put("embedding", unit(1.0f, 0.0f));
        rec.put("label", "x");
        rec.put("doc_count", 1);
        var resp = post("/v1/taxonomy/centroids/upsert", TENANT,
            mapper.writeValueAsString(Map.of("records", List.of(rec))));
        assertThat(resp.statusCode()).as("unregistered collection -> 422").isEqualTo(422);
    }

    @Test
    void upsert_toARetiredCollectionName_returns409NamingTheSuccessor_andStoresNothing() throws Exception {
        // nexus-mp8ys: a centroid filed under a renamed-away name strands exactly as a chunk does. The first upsert
        // warms the registry cache with the live row, then the name is retired through supersedeCollection (which
        // must evict that row); the second upsert must be refused 409, not served from the cache. Control: the
        // first upsert, same request shape, to the then-live name, succeeded.
        String coll = "knowledge__centroidsup";
        String successor = "knowledge__centroidsup2";
        // Topic ids no other test in this class uses: the class shares one database, and a centroid left under
        // the retired name would otherwise show up in another test's cross-collection listing.
        upsert(coll, 9001L, 1.0f, 0.0f, "before", 1);
        SupersedeSeeds.supersede(new dev.nexus.service.db.CatalogRepository(new dev.nexus.service.db.TenantScope(svcDs)),
            TENANT, coll, successor, "");

        var rec = new java.util.LinkedHashMap<String, Object>();
        rec.put("collection", coll);
        rec.put("topic_id", 9002L);
        rec.put("embedding", unit(0.0f, 1.0f));
        rec.put("label", "after");
        rec.put("doc_count", 1);
        var resp = post("/v1/taxonomy/centroids/upsert", TENANT,
            mapper.writeValueAsString(Map.of("records", List.of(rec))));

        assertThat(resp.statusCode()).as("retired name -> 409: %s", resp.body()).isEqualTo(409);
        var body = mapper.readValue(resp.body(), MAP_T);
        assertThat(body.get("reason")).isEqualTo("collection_superseded");
        assertThat(body.get("superseded_by")).isEqualTo(successor);
        var c = mapper.readValue(get("/v1/taxonomy/centroids/count?collection=" + coll, TENANT).body(), MAP_T);
        assertThat(((Number) c.get("count")).intValue()).as("only the pre-retire centroid").isEqualTo(1);
    }

    @Test
    void upsert_dimensionDisagreeingWithCollectionModel_returns400() throws Exception {
        // A 384-dim centroid in a collection registered under a 768-dim model is refused before any SQL.
        register("knowledge__dimmismatch", "bge-base-en-v15-768");
        var rec = new java.util.LinkedHashMap<String, Object>();
        rec.put("collection", "knowledge__dimmismatch");
        rec.put("topic_id", 1L);
        rec.put("embedding", unit(1.0f, 0.0f));
        rec.put("label", "x");
        rec.put("doc_count", 1);
        var resp = post("/v1/taxonomy/centroids/upsert", TENANT,
            mapper.writeValueAsString(Map.of("records", List.of(rec))));
        assertThat(resp.statusCode()).as("dimension vs model mismatch -> 400").isEqualTo(400);
    }

    @Test
    void auth_401OnMissingToken() throws Exception {
        var req = TestHttp.request("http://127.0.0.1:" + service.getPort() + "/v1/taxonomy/centroids/dimension")
            .header("X-Nexus-Tenant", TENANT)
            .GET().build();
        var resp = http.send(req, HttpResponse.BodyHandlers.ofString());
        assertThat(resp.statusCode()).isEqualTo(401);
    }

    // ── Helpers ─────────────────────────────────────────────────────────────────

    private HttpResponse<String> get(String path, String tenant) throws Exception {
        var req = TestHttp.request("http://127.0.0.1:" + service.getPort() + path)
            .header("Authorization", "Bearer " + TOKEN)
            .header("X-Nexus-Tenant", tenant)
            .GET().build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    private HttpResponse<String> post(String path, String tenant, String body) throws Exception {
        var req = TestHttp.request("http://127.0.0.1:" + service.getPort() + path)
            .header("Authorization", "Bearer " + TOKEN)
            .header("X-Nexus-Tenant", tenant)
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(body))
            .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }
}
