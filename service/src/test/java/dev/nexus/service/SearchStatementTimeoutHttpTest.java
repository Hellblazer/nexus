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

import javax.sql.DataSource;
import java.lang.reflect.InvocationHandler;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Proxy;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicInteger;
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
        assertThat(r.headers().firstValue("Retry-After")).as("Retry-After").isPresent();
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

        long start = System.nanoTime();
        var r = post("/v1/vectors/search", Map.of("query", QUERY, "collections", List.of(COLLECTION), "n_results", 5,
                                                   "where", Map.of("k", "matches-nothing")));
        long elapsedMs = (System.nanoTime() - start) / 1_000_000L;

        assertThat(r.statusCode()).as(r.body() + " after " + elapsedMs + " ms").isEqualTo(503);
        JsonNode body = MAPPER.readTree(r.body());
        assertThat(body.get("reason").asText()).isEqualTo("search_statement_timeout");
        assertThat(body.get("bound_ms").asInt()).isEqualTo(3_000);
        assertThat(body.get("route").asText()).startsWith("hnsw");
        assertThat(elapsedMs).as("the whole search is one bound (3000 ms) plus a small tolerance").isLessThan(3_700);
        // The statement_timeout set for each statement: the walk got the whole bound, the re-run what was left of it.
        assertThat(slow.statementTimeouts.get(0)).isEqualTo(3_000);
        assertThat(slow.statementTimeouts.get(slow.statementTimeouts.size() - 1))
            .as("the re-run's bound is the 1.5 s the walk left, not a second 3 s").isLessThanOrEqualTo(1_500);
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

    /**
     * A pool wrapper that makes a statement run past its bound for real. Just before a statement whose SQL satisfies
     * {@link #slowWhen} executes, it runs {@code pg_sleep(sleepsMs[n])} on the statement's own connection and transaction,
     * so the {@code statement_timeout} the engine set cancels it in PostgreSQL (57014); {@code n} counts the matching
     * executions since {@link #reset()}, and one past the end of {@link #sleepsMs} does not sleep. It also records every
     * {@code statement_timeout} value the engine set, in order. {@link #failWith}, when set, fails the matching statement
     * instead of sleeping.
     */
    static final class SlowStatementDataSource {
        volatile Predicate<String> slowWhen = null;
        volatile long[] sleepsMs = new long[0];
        volatile java.util.function.Supplier<? extends Exception> failWith = null;
        final AtomicInteger matched = new AtomicInteger();
        final List<Integer> statementTimeouts = new CopyOnWriteArrayList<>();

        private final DataSource delegate;
        private final DataSource proxy;

        SlowStatementDataSource(DataSource delegate) {
            this.delegate = delegate;
            this.proxy = (DataSource) Proxy.newProxyInstance(
                DataSource.class.getClassLoader(), new Class<?>[] {DataSource.class}, this::onDataSource);
        }

        DataSource dataSource() {
            return proxy;
        }

        void reset() {
            slowWhen = null;
            sleepsMs = new long[0];
            failWith = null;
            matched.set(0);
            statementTimeouts.clear();
        }

        private Object onDataSource(Object p, java.lang.reflect.Method m, Object[] args) throws Throwable {
            Object out = invoke(delegate, m, args);
            if (!m.getName().equals("getConnection")) {
                return out;
            }
            Connection real = (Connection) out;
            InvocationHandler h = (px, cm, cargs) -> {
                Object r = invoke(real, cm, cargs);
                if (cm.getName().equals("prepareStatement") && cargs != null && cargs.length > 0
                        && cargs[0] instanceof String sql) {
                    return spy((PreparedStatement) r, sql);
                }
                return r;
            };
            return Proxy.newProxyInstance(Connection.class.getClassLoader(), new Class<?>[] {Connection.class}, h);
        }

        private PreparedStatement spy(PreparedStatement real, String sql) {
            Map<Integer, Object> bound = new HashMap<>();
            InvocationHandler h = (p, m, a) -> {
                String name = m.getName();
                if ((name.equals("setString") || name.equals("setObject")) && a != null && a.length >= 2
                        && a[0] instanceof Integer idx) {
                    bound.put(idx, a[1]);
                }
                if (name.startsWith("execute")) {
                    if (sql.contains("set_config")) {
                        for (var e : bound.entrySet()) {
                            if ("statement_timeout".equals(String.valueOf(e.getValue()))
                                    && bound.get(e.getKey() + 1) != null) {
                                statementTimeouts.add(Integer.parseInt(String.valueOf(bound.get(e.getKey() + 1))));
                            }
                        }
                    }
                    var when = slowWhen;
                    if (when != null && when.test(sql)) {
                        int n = matched.getAndIncrement();
                        var fail = failWith;
                        if (fail != null) {
                            throw fail.get();
                        }
                        long[] sleeps = sleepsMs;
                        if (n < sleeps.length) {
                            DSL.using(real.getConnection(), SQLDialect.POSTGRES)
                               .select(DSL.function("pg_sleep", Object.class, DSL.inline(sleeps[n] / 1000.0)))
                               .fetch();
                        }
                    }
                }
                return invoke(real, m, a);
            };
            return (PreparedStatement) Proxy.newProxyInstance(
                PreparedStatement.class.getClassLoader(), new Class<?>[] {PreparedStatement.class}, h);
        }

        private static Object invoke(Object target, java.lang.reflect.Method m, Object[] args) throws Throwable {
            try {
                return m.invoke(target, args);
            } catch (InvocationTargetException e) {
                throw e.getCause();
            }
        }
    }
}
