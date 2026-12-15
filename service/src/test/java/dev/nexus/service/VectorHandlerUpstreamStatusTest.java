// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.EmbedResult;
import dev.nexus.service.vectors.Embedder;
import dev.nexus.service.vectors.PgVectorRepository;
import dev.nexus.service.vectors.UpstreamAuthException;
import dev.nexus.service.vectors.UpstreamStatusException;
import liquibase.Liquibase;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * An embedding upstream's non-2xx status on the {@code /v1/vectors} routes: the embedder throws {@link
 * UpstreamStatusException} (what {@code CceEmbedder} and {@code VoyageEmbedder} throw once their retry loop gives
 * up), and the route answers by the one shared rule, never the opaque 500 with Voyage's reason dropped. 400, 413
 * and 422 answer 422, any other 4xx answers 502, an auth failure answers 502, a 5xx stays the opaque 500, and the
 * echoed message is cut at 500 characters. Same harness as {@link VectorHandlerUpstreamRateLimitedTest}: a
 * Testcontainers PG, the full schema, a stub embedder, port 0.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class VectorHandlerUpstreamStatusTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();

    private static final String TOKEN  = "tok-upst-test-0123456789abcdef0000000";
    private static final String TENANT = "upst-tenant";
    private static final String COLLECTION = "code__upst__voyage-code-3__v1";

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    NexusService service;
    HttpClient http;
    ScriptedEmbedder embedder;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();

        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.seedServiceToken(
                DSL.using(su, SQLDialect.POSTGRES), TOKEN, TENANT, "upst-test");
        }

        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername("nexus_svc");
        cfg.setPassword("nexus_svc_pass");
        cfg.setMaximumPoolSize(5);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);

        embedder = new ScriptedEmbedder();
        var pgRepo = new PgVectorRepository(new TenantScope(svcDs), embedder, embedder);

        service = new NexusService(0, TOKEN, svcDs, null, pgRepo);
        service.start();
        http = HttpClient.newHttpClient();

        // RDR-204 Phase 1 (bead nexus-ft04v.3): AuthFilter runs the per-tenant,
        // once-per-process ghost sweep on whichever request is TENANT's first
        // against this service instance, and DELETES any collection it finds
        // registered-but-chunkless at that moment. The warmup MUST run before the
        // collection is registered at all (measured, nexus-ft04v Phase 1 round 4).
        // Burn the sweep here first, THEN register (RDR-204 Phase 2, bead
        // nexus-ft04v.16: dimForCollection now requires a real row before the
        // stub embedder is ever reached).
        var warmup = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + service.getPort() + "/v1/catalog/collections/list"))
            .header("Authorization", "Bearer " + TOKEN)
            .GET().build();
        http.send(warmup, HttpResponse.BodyHandlers.ofString());

        try (Connection su = pg.createConnection("")) {
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(dsl, TENANT, COLLECTION);
            // RDR-223 P3.1 (nexus-z0o2p.23): own the chash the test POSTs (the engine refuses an
            // ownerless upsert-chunks write from Phase 3) and POST with force_re_embed so the
            // throwing embedder is still reached for it.
            PgContainerHelper.insertOwnedChunks(dsl, TENANT, COLLECTION, 1024,
                Chash.ofText("upst-c1").toHex());
        }
    }

    @AfterAll
    void stopAll() {
        if (service != null) service.stop();
        if (svcDs   != null) svcDs.close();
        if (pg      != null) pg.stop();
    }

    private HttpResponse<String> post(String path, Object body) throws Exception {
        var req = HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + service.getPort() + path))
            .header("Authorization", "Bearer " + TOKEN)
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(MAPPER.writeValueAsString(body)))
            .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    private HttpResponse<String> upsert() throws Exception {
        return post("/v1/vectors/upsert-chunks", Map.of(
            "collection", COLLECTION,
            "ids",        List.of(Chash.ofText("upst-c1").toHex()),
            "documents",  List.of("chunk the upstream refuses"),
            "metadatas",  List.of(Map.of()),
            "force_re_embed", true));
    }

    private HttpResponse<String> search() throws Exception {
        return post("/v1/vectors/search", Map.of(
            "query", "a query the upstream refuses", "collections", List.of(COLLECTION), "n_results", 1));
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> json(HttpResponse<String> r) throws Exception {
        return MAPPER.readValue(r.body(), Map.class);
    }

    @Test
    void anUpstream400_is422CarryingTheMessage_onUpsertAndSearch() throws Exception {
        embedder.toThrow = new UpstreamStatusException(400,
            "Voyage AI request failed: HTTP 400 body={\"detail\":\"Input cannot contain empty strings\"}");

        for (var resp : List.of(upsert(), search())) {
            assertThat(resp.statusCode()).as(resp.body()).isEqualTo(422);
            assertThat((String) json(resp).get("error")).contains("Input cannot contain empty strings");
            assertThat(((Number) json(resp).get("upstream_status")).intValue()).isEqualTo(400);
        }
    }

    @Test
    void anUpstream413Or422_is422() throws Exception {
        for (int status : new int[] {413, 422}) {
            embedder.toThrow = new UpstreamStatusException(status, "refused " + status);
            assertThat(upsert().statusCode()).as("upsert " + status).isEqualTo(422);
            assertThat(search().statusCode()).as("search " + status).isEqualTo(422);
        }
    }

    @Test
    void anyOtherUpstream4xx_is502_onUpsertAndSearch() throws Exception {
        for (int status : new int[] {402, 404, 409}) {
            embedder.toThrow = new UpstreamStatusException(status, "operator side " + status);
            for (var resp : List.of(upsert(), search())) {
                assertThat(resp.statusCode()).as(resp.body()).isEqualTo(502);
                assertThat(((Number) json(resp).get("upstream_status")).intValue()).isEqualTo(status);
            }
        }
    }

    @Test
    void anUpstreamAuthFailure_is502_onUpsertAndSearch() throws Exception {
        embedder.toThrow = new UpstreamAuthException("Voyage AI rejected the service's API key (HTTP 401)");

        for (var resp : List.of(upsert(), search())) {
            assertThat(resp.statusCode()).as(resp.body()).isEqualTo(502);
            assertThat((String) json(resp).get("error")).contains("rejected the service's API key");
        }
    }

    @Test
    void anUpstream5xx_staysTheOpaque500() throws Exception {
        embedder.toThrow = new UpstreamStatusException(503, "Voyage AI request failed: HTTP 503 body=boom");

        for (var resp : List.of(upsert(), search())) {
            assertThat(resp.statusCode()).as(resp.body()).isEqualTo(500);
            assertThat((String) json(resp).get("error")).isEqualTo("internal server error");
        }
    }

    @Test
    void anEchoedUpstreamBodyIsClippedTo500Chars_andANullMessageIsAnAnswer() throws Exception {
        embedder.toThrow = new UpstreamStatusException(400, "x".repeat(5000));
        var clipped = upsert();
        assertThat(clipped.statusCode()).isEqualTo(422);
        assertThat((String) json(clipped).get("error")).hasSizeLessThanOrEqualTo(503).endsWith("...");

        embedder.toThrow = new UpstreamStatusException(400, null);
        var nullMsg = upsert();
        assertThat(nullMsg.statusCode()).as(nullMsg.body()).isEqualTo(422);
        assertThat((String) json(nullMsg).get("error")).isNotBlank();

        embedder.toThrow = new UpstreamAuthException("y".repeat(5000));
        var auth = upsert();
        assertThat(auth.statusCode()).isEqualTo(502);
        assertThat((String) json(auth).get("error")).hasSizeLessThanOrEqualTo(503).endsWith("...");
    }

    /** Throws whatever it is told to. */
    private static final class ScriptedEmbedder implements Embedder {
        volatile RuntimeException toThrow;

        @Override
        public String modelToken() {
            return "voyage-code-3";
        }

        @Override
        public List<float[]> embed(List<String> texts) {
            throw toThrow;
        }

        @Override
        public EmbedResult embedWithUsage(List<String> texts) {
            throw toThrow;
        }
    }
}
