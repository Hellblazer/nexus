// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.TestHttp;
import com.sun.net.httpserver.HttpServer;
import dev.nexus.service.db.ScriptedConnections.Script;
import dev.nexus.service.db.ScriptedConnections.Scripted;
import dev.nexus.service.http.AuthFilter;
import dev.nexus.service.http.PlanHandler;
import dev.nexus.service.http.SessionTokenHandler;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import javax.sql.DataSource;
import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.SQLException;
import java.sql.SQLTransientConnectionException;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;

import static dev.nexus.service.db.ScriptedConnections.sqlState;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-lyfv5 over real HTTP: {@link AuthFilter} in front of {@link PlanHandler}, the database scripted. A lookup
 * the filter makes must end in a status the client can read, never a closed connection, and a handler whose tenant
 * stamp lands on a dead pooled connection must answer as if nothing had happened.
 */
class LostConnectionHttpTest {

    private static final Clock CLOCK = Clock.fixed(Instant.parse("2026-01-01T00:00:00Z"), ZoneOffset.UTC);
    private static final String TENANT = "t1";

    private HttpServer server;

    @AfterEach
    void stop() {
        if (server != null) server.stop(0);
    }

    /** A {@code service_tokens} row: tenant, no expiry, the data scope. */
    private static Scripted tokenRow() {
        return Scripted.answering(TENANT, null, TokenStore.SCOPE_DATA);
    }

    /** The first borrow finds the caller's token; every later one is {@code after}. */
    private static DataSource tokenFoundThen(java.util.function.Supplier<Scripted> after) {
        return new Script(n -> n == 0 ? tokenRow() : after.get()).dataSource();
    }

    private static Scripted dead() {
        return Scripted.failingFirstStatement(sqlState("57P01"));
    }

    private static DataSource exhausted() {
        return (DataSource) ScriptedConnections.proxy(DataSource.class, (proxy, method, args) -> {
            if (method.getName().equals("getConnection")) {
                throw new SQLTransientConnectionException("Connection is not available, request timed out");
            }
            return ScriptedConnections.defaultValue(method.getReturnType());
        });
    }

    private HttpResponse<String> get(DataSource tokens, DataSource tenantData, String... headers) throws Exception {
        var store = new TokenStore(tokens, CLOCK);
        server = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
        server.createContext("/v1/plans", new PlanHandler(new PlanRepository(new TenantScope(tenantData, 6, 1_000))))
            .getFilters().add(new AuthFilter(new TokenCache(store, CLOCK), store));
        server.start();
        var request = HttpRequest.newBuilder(URI.create(
                "http://127.0.0.1:" + server.getAddress().getPort() + "/v1/plans/list"))
            .header("Authorization", "Bearer some-token");
        for (int i = 0; i < headers.length; i += 2) {
            request.header(headers[i], headers[i + 1]);
        }
        try (HttpClient http = TestHttp.client()) {
            return http.send(request.GET().build(), HttpResponse.BodyHandlers.ofString());
        }
    }

    private static Script healthy() {
        return Script.of();
    }

    @Test
    void aStampOnADeadPooledConnectionAnswers200() throws Exception {
        var tenantData = Script.oneDeadConnection();

        var response = get(tokenFoundThen(Scripted::healthy), tenantData.dataSource());

        assertThat(response.statusCode()).as(response.body()).isEqualTo(200);
        assertThat(response.body()).isEqualTo("[]");
        assertThat(tenantData.borrowed).hasSize(2);
    }

    @Test
    void aTokenLookupOnAnExhaustedPoolAnswers503() throws Exception {
        var response = get(exhausted(), healthy().dataSource());

        assertThat(response.statusCode()).isEqualTo(503);
        assertThat(response.body()).contains("retry");
    }

    @Test
    void aTokenLookupWhoseConnectionIsLostAnswers503() throws Exception {
        var response = get(new Script(n -> dead()).dataSource(), healthy().dataSource());

        assertThat(response.statusCode()).isEqualTo(503);
        assertThat(response.body()).contains("retry");
    }

    @Test
    void aTokenLookupOnASilentConnectionAnswers503() throws Exception {
        var silent = new SQLException("I/O error", "08006", new java.net.SocketTimeoutException("Read timed out"));
        var response = get(new Script(n -> Scripted.failingFirstStatement(silent)).dataSource(),
            healthy().dataSource());

        assertThat(response.statusCode()).isEqualTo(503);
    }

    @Test
    void aSessionLookupThatLosesItsConnectionAnswers503() throws Exception {
        var response = get(tokenFoundThen(LostConnectionHttpTest::dead), healthy().dataSource(),
            "X-Nexus-T1-Session", "session-token");

        assertThat(response.statusCode()).isEqualTo(503);
    }

    @Test
    void anIdentityLookupThatLosesItsConnectionAnswers503() throws Exception {
        var response = get(tokenFoundThen(LostConnectionHttpTest::dead), healthy().dataSource(),
            AuthFilter.IDENTITY_HEADER, "identity-token");

        assertThat(response.statusCode()).isEqualTo(503);
    }

    /** The outcome is unknown, so the answer is a 500: the client's gateway ladder replays a 503, not a 500. */
    @Test
    void aSessionMintThatLosesItsConnectionMidWriteAnswers500AndRunsOnce() throws Exception {
        // the caller's token lookup, then the mint: its probe answers and its insert loses the connection
        var database = new Script(n -> n == 0 ? tokenRow()
            : n == 1 ? Scripted.failingLaterStatement(sqlState("08006")) : Scripted.healthy());
        var store = new TokenStore(database.dataSource(), CLOCK);
        server = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
        server.createContext("/v1/sessions", new SessionTokenHandler(store))
            .getFilters().add(new AuthFilter(new TokenCache(store, CLOCK), store));
        server.start();
        var request = HttpRequest.newBuilder(URI.create(
                "http://127.0.0.1:" + server.getAddress().getPort() + "/v1/sessions/start"))
            .header("Authorization", "Bearer some-token")
            .POST(HttpRequest.BodyPublishers.ofString("{\"session_id\":\"s1\",\"ttl_seconds\":60}"))
            .build();

        HttpResponse<String> response;
        try (HttpClient http = TestHttp.client()) {
            response = http.send(request, HttpResponse.BodyHandlers.ofString());
        }

        assertThat(response.statusCode()).as(response.body()).isEqualTo(500);
        assertThat(response.body()).contains("internal server error").doesNotContain("session_token\"");
        assertThat(database.borrowed.stream().flatMap(c -> c.statements.stream())
            .filter(sql -> sql.startsWith("insert"))).hasSize(1);
    }

    @Test
    void aLookupThatFailsForAnotherReasonAnswers500() throws Exception {
        var response = get(new Script(n -> Scripted.failingFirstStatement(sqlState("42501"))).dataSource(),
            healthy().dataSource());

        assertThat(response.statusCode()).isEqualTo(500);
        assertThat(response.body()).doesNotContain("scripted");
    }
}
