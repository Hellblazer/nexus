// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import com.sun.net.httpserver.HttpServer;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.TokenCache;
import dev.nexus.service.db.TokenStore;
import dev.nexus.service.http.AuthFilter;
import dev.nexus.service.http.RequestContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.time.Clock;

import static dev.nexus.service.jooq.nexus.Tables.SERVICE_TOKENS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-kp0xx: the filter's terminal default-deny. Each per-scope branch of {@link AuthFilter} narrows one named scope,
 * so a scope none of them names would pass with a tenant's full power: what an engine rolled back below a scope's
 * changeset does with a leftover row, and what a scope added to {@link TokenStore#VALID_SCOPES} without a branch would
 * do. A scope outside {@link AuthFilter#CLASSIFIED_SCOPES} is refused with a 403 that names it.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class AuthFilterDefaultDenyTest {

    PostgreSQLContainer<?> pg;
    HikariDataSource ds;
    HttpServer server;
    int port;
    final HttpClient http = HttpClient.newHttpClient();
    /** Scopes seeded as live rows, none the filter classifies except the control. */
    static final java.util.List<String> UNCLASSIFIED = java.util.List.of("future-scope", "BOARD-READ", "Board-Read", "board-read ", "");

    /** The raw bearer of the row carrying {@code scope}; indexed so no odd scope text reaches an HTTP header. */
    static String rawFor(String scope) {
        return scope.equals("tenant") ? "raw-ctl-tenant" : "raw-unclassified-" + UNCLASSIFIED.indexOf(scope);
    }

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(3);
        cfg.setAutoCommit(true);
        ds = new HikariDataSource(cfg);
        var store = new TokenStore(ds, Clock.systemUTC());
        var cache = new TokenCache(store, Clock.systemUTC());

        // The rollback state: the engine below the scope's changeset has no CHECK naming the newer scope, and a row that
        // carries it is already there. Dropping the constraint reproduces that table.
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            dsl.alterTable(SERVICE_TOKENS).dropConstraint("chk_service_tokens_scope").execute();
            PgContainerHelper.seedServiceToken(dsl, rawFor("tenant"), "ctl-tenant", "probe", "tenant", null, null);
            for (String scope : UNCLASSIFIED) {
                PgContainerHelper.seedServiceToken(dsl, rawFor(scope), "tenant-u" + UNCLASSIFIED.indexOf(scope), "probe", scope, null, null);
            }
        }

        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v1/echo", new EchoHandler()).getFilters().add(new AuthFilter(cache, store));
        server.start();
        port = server.getAddress().getPort();
    }

    @AfterAll
    void stopAll() {
        if (server != null) server.stop(0);
        if (ds != null) ds.close();
        if (pg != null) pg.stop();
    }

    @Test
    void everyValidScope_isExplicitlyClassifiedByTheFilter() {
        assertThat(TokenStore.VALID_SCOPES).as("a scope TokenStore accepts has a decision in AuthFilter")
            .isNotEmpty().isSubsetOf(AuthFilter.CLASSIFIED_SCOPES);
        assertThat(AuthFilter.CLASSIFIED_SCOPES).as("and the filter classifies no scope the store would not issue")
            .isSubsetOf(TokenStore.VALID_SCOPES);
    }

    @Test
    void aScopeTheFilterDoesNotClassify_gets403NamingIt_andNeverReachesTheHandler() throws Exception {
        for (String scope : UNCLASSIFIED) {
            var resp = get(rawFor(scope));
            assertThat(resp.statusCode()).as("scope '%s': %s", scope, resp.body()).isEqualTo(403);
            assertThat(resp.body()).as("the refusal names the scope").contains("not one this engine recognises");
            assertThat(resp.body()).doesNotContain("tenant=");
        }
        assertThat(get(rawFor("future-scope")).body()).contains("'future-scope'");
    }

    @Test
    void aClassifiedScope_stillPasses() throws Exception {
        var resp = get(rawFor("tenant"));
        assertThat(resp.statusCode()).isEqualTo(200);
        assertThat(resp.body()).isEqualTo("tenant=ctl-tenant;scope=tenant");
    }

    private HttpResponse<String> get(String bearer) throws Exception {
        var req = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + "/v1/echo"))
            .header("Authorization", "Bearer " + bearer).GET().build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    static final class EchoHandler implements HttpHandler {
        @Override
        public void handle(HttpExchange ex) throws IOException {
            byte[] bytes = ("tenant=" + RequestContext.tenant() + ";scope=" + RequestContext.scope())
                .getBytes(StandardCharsets.UTF_8);
            ex.sendResponseHeaders(200, bytes.length);
            try (OutputStream os = ex.getResponseBody()) {
                os.write(bytes);
            }
        }
    }
}
