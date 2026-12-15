// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.PgVectorRepository;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Predicate;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * search-503 -- a search statement that hits {@code statement_timeout} (SQLSTATE 57014) is a typed 503, not a bare 500,
 * on {@code /v1/vectors/search}, {@code /hybrid-search} and the scoped routes; and the single-statement search takes one
 * bound in all, the exact re-run of an empty HNSW page getting only what the walk left.
 *
 * <p>The timeouts are real. The repository sits on a {@link SlowStatementDataSource}: just before a matching statement
 * executes, it runs {@code pg_sleep} on the same transaction, under the {@code statement_timeout} the engine set, so
 * PostgreSQL itself cancels it with 57014. The bound is pinned through {@link PgVectorRepository#overrideSearchBoundMsForTests}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class SearchStatementTimeoutHttpTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final String TOKEN = "tok-search503-0123456789abcdef000000";
    private static final String TENANT = "search503";
    private static final String QUERY = "search503 query";
    private static final String COLLECTION = "knowledge__search503-main__minilm-l6-v2-384__v1";

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    SlowStatementDataSource slow;
    NexusService service;
    HttpClient http;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.seedServiceToken(DSL.using(su, SQLDialect.POSTGRES), TOKEN, TENANT, "search503");
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(8);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        slow = new SlowStatementDataSource(svcDs);

        var embedder = new PgVectorRepositoryContractTest.FakeEmbedder(384);
        embedder.register(QUERY, 1f, 0f);
        var seedScope = new TenantScope(svcDs);
        var seedRepo = new PgVectorRepository(seedScope, embedder, embedder);
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.insertCollection(DSL.using(su, SQLDialect.POSTGRES), TENANT, COLLECTION);
        }
        List<String> ids = new ArrayList<>();
        List<String> texts = new ArrayList<>();
        List<Map<String, Object>> metas = new ArrayList<>();
        for (int i = 0; i < 30; i++) {
            double theta = i * 0.001;
            String text = "search503 chunk " + i;
            embedder.register(text, (float) Math.cos(theta), (float) Math.sin(theta));
            ids.add(chash(text));
            texts.add(text);
            metas.add(Map.of());
        }
        seedRepo.upsertChunks(TENANT, COLLECTION, ids, texts, metas);
        seedScope.withTenant(TENANT, ctx -> {
            PgContainerHelper.ownChunks(ctx, TENANT, COLLECTION, ids.toArray(new String[0]));
            return null;
        });

        var repo = new PgVectorRepository(new TenantScope(slow.dataSource()), embedder, embedder);
        service = new NexusService(0, TOKEN, svcDs, null, repo);
        service.start();
        http = TestHttp.client();
    }

    @AfterAll
    void stopAll() {
        if (service != null) service.stop();
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    @AfterEach
    void reset() {
        slow.reset();
        PgVectorRepository.resetSearchBoundMsForTests();
        PgSession.resetSearchExactMaxRowsForTests();
    }

    // ── part A: 57014 is a typed 503 on every single-statement search route ───────────────────────────────────────

    /** The bound is 1 s; the statement sleeps 1.5 s under it, so PostgreSQL cancels it. */
    private void forceTimeoutOn(Predicate<String> statement) {
        PgVectorRepository.overrideSearchBoundMsForTests(1_000);
        slow.slowWhen = statement;
        slow.sleepsMs = new long[] {1_500};
    }

    private void assertTypedTimeout(HttpResponse<String> r, String route, int boundMs) throws Exception {
        assertThat(r.statusCode()).as(r.body()).isEqualTo(503);
        JsonNode body = MAPPER.readTree(r.body());
        assertThat(body.get("reason").asText()).isEqualTo("search_statement_timeout");
        assertThat(body.get("error").asText()).contains("time bound").contains("narrow the search");
        assertThat(body.get("bound_ms").asInt()).isEqualTo(boundMs);
        assertThat(body.get("collection_count").asInt()).isEqualTo(1);
        assertThat(body.get("route").asText()).isEqualTo(route);
        // The bound rounded up to whole seconds: a gateway that honours it does not resend into the same bound.
        assertThat(r.headers().firstValue("Retry-After")).as("Retry-After")
            .hasValue(Long.toString((boundMs + 999) / 1000));
    }

    @Test
    void search_aStatementTimeoutIsATyped503() throws Exception {
        forceTimeoutOn(sql -> sql.contains("plain_search_384"));
        var r = post("/v1/vectors/search", Map.of("query", QUERY, "collections", List.of(COLLECTION), "n_results", 5));
        assertTypedTimeout(r, "exact", 1_000);
    }

    @Test
    void hybridSearch_aStatementTimeoutIsATyped503() throws Exception {
        forceTimeoutOn(sql -> sql.contains("text_gate_probe") || sql.contains("hybrid_search_"));
        var r = post("/v1/vectors/hybrid-search",
                     Map.of("query", QUERY, "collections", List.of(COLLECTION), "n_results", 5));
        assertTypedTimeout(r, "hybrid", 1_000);
    }

    @Test
    void searchMetadataScoped_aStatementTimeoutIsATyped503() throws Exception {
        forceTimeoutOn(sql -> sql.contains("search_metadata_scoped_384"));
        var r = post("/v1/vectors/search-metadata-scoped",
                     Map.of("query", QUERY, "collections", List.of(COLLECTION), "n_results", 5));
        assertTypedTimeout(r, "scoped", 1_000);
    }

    @Test
    void searchTopicScoped_aStatementTimeoutIsATyped503() throws Exception {
        forceTimeoutOn(sql -> sql.contains("search_topic_scoped_384"));
        var r = post("/v1/vectors/search-topic-scoped",
                     Map.of("query", QUERY, "topic", "no-such-topic", "collection", COLLECTION, "n_results", 5));
        assertTypedTimeout(r, "scoped", 1_000);
    }

    @Test
    void searchGraphHop_aStatementTimeoutIsATyped503() throws Exception {
        forceTimeoutOn(sql -> sql.contains("search_graph_hop_384"));
        var r = post("/v1/vectors/search-graph-hop",
                     Map.of("query", QUERY, "seeds", List.of("1.1.1"), "collections", List.of(COLLECTION), "n_results", 5));
        assertTypedTimeout(r, "scoped", 1_000);
    }

    @Test
    void searchAspectScoped_aStatementTimeoutIsATyped503() throws Exception {
        forceTimeoutOn(sql -> sql.contains("search_aspect_scoped_384"));
        var r = post("/v1/vectors/search-aspect-scoped",
                     Map.of("query", QUERY, "collections", List.of(COLLECTION), "field", "proposed_method",
                            "pattern", "gradient", "n_results", 5));
        assertTypedTimeout(r, "scoped", 1_000);
    }

    @Test
    void anUnrelatedFailureIsStillA500_notTheTimeoutAnswer() throws Exception {
        PgVectorRepository.overrideSearchBoundMsForTests(1_000);
        slow.slowWhen = sql -> sql.contains("plain_search_384");
        slow.failWith = () -> new java.sql.SQLException("injected non-timeout failure", "XX000");
        var r = post("/v1/vectors/search", Map.of("query", QUERY, "collections", List.of(COLLECTION), "n_results", 5));
        assertThat(r.statusCode()).as(r.body()).isEqualTo(500);
        assertThat(r.body()).doesNotContain("search_statement_timeout");
    }

    // ── part D: the exact re-run of an empty HNSW page gets what the walk left of one bound ─────────────────────

    /**
     * Router off, so the statement walks HNSW; a {@code where} that matches nothing, so its page is empty and the
     * statement runs again exact. The walk takes 1.5 s of the 3 s bound; the re-run would take 2.5 s. With one bound
     * for the whole search the re-run is cut at the 1.5 s that are left and the request ends in the typed timeout near
     * 3 s. With a fresh bound for the re-run it ran to its end under 3 s: 200 with no rows after about 4 s.
     */
    @Test
    void search_theExactReRunOfAnEmptyHnswPageSharesTheOneBound() throws Exception {
        PgSession.overrideSearchExactMaxRowsForTests(0);
        PgVectorRepository.overrideSearchBoundMsForTests(3_000);
        slow.slowWhen = sql -> sql.contains("plain_search_384");
        slow.sleepsMs = new long[] {1_500, 2_500};

        var r = post("/v1/vectors/search", Map.of("query", QUERY, "collections", List.of(COLLECTION), "n_results", 5,
                                                   "where", Map.of("k", "matches-nothing")));

        assertThat(r.statusCode()).as(r.body()).isEqualTo(503);
        JsonNode body = MAPPER.readTree(r.body());
        assertThat(body.get("reason").asText()).isEqualTo("search_statement_timeout");
        assertThat(body.get("bound_ms").asInt()).isEqualTo(3_000);
        assertThat(body.get("route").asText()).as("the timeout was in the exact re-run after the HNSW walk")
            .isEqualTo("hnsw@1000+exact");
        assertThat(r.headers().firstValue("Retry-After")).hasValue("3");
        // The statement_timeout set for each statement: the walk got the whole bound, the re-run what was left of it.
        assertThat(slow.statementTimeouts.get(0)).isEqualTo(3_000);
        assertThat(slow.statementTimeouts.get(slow.statementTimeouts.size() - 1))
            .as("the re-run's bound is the 1.5 s the walk left, not a second 3 s").isLessThanOrEqualTo(1_500);
    }

    /**
     * The walk leaves under the 100 ms floor (2950 of 3000 ms): the exact re-run is not started, and the request
     * answers the typed timeout. The statement the re-run would have been never executes.
     */
    @Test
    void search_aSpentBudgetAnswersTheTypedTimeoutWithoutRunningTheReRun() throws Exception {
        PgSession.overrideSearchExactMaxRowsForTests(0);
        PgVectorRepository.overrideSearchBoundMsForTests(3_000);
        slow.slowWhen = sql -> sql.contains("plain_search_384");
        slow.sleepsMs = new long[] {2_950, 2_950};

        var r = post("/v1/vectors/search", Map.of("query", QUERY, "collections", List.of(COLLECTION), "n_results", 5,
                                                   "where", Map.of("k", "matches-nothing")));

        assertThat(r.statusCode()).as(r.body()).isEqualTo(503);
        JsonNode body = MAPPER.readTree(r.body());
        assertThat(body.get("reason").asText()).isEqualTo("search_statement_timeout");
        assertThat(body.get("bound_ms").asInt()).isEqualTo(3_000);
        assertThat(body.get("route").asText()).as("the re-run never started").isEqualTo("hnsw@1000");
        assertThat(slow.matched.get()).as("the walk ran, the re-run did not").isEqualTo(1);
    }

    // ── harness ──────────────────────────────────────────────────────────────────────────────────────────────

    private HttpResponse<String> post(String path, Map<String, Object> body) throws Exception {
        var req = TestHttp.request("http://127.0.0.1:" + service.getPort() + path)
            .header("Authorization", "Bearer " + TOKEN)
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(MAPPER.writeValueAsString(new LinkedHashMap<>(body))))
            .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    private static String chash(String text) {
        try {
            var md = java.security.MessageDigest.getInstance("SHA-256");
            return HexFormat.of().formatHex(md.digest(text.getBytes(java.nio.charset.StandardCharsets.UTF_8)));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
