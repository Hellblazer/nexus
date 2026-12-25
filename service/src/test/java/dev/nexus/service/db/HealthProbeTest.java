// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.TestHttp;
import com.sun.net.httpserver.HttpServer;
import dev.nexus.service.db.ScriptedConnections.Script;
import dev.nexus.service.db.ScriptedConnections.Scripted;
import dev.nexus.service.http.HealthHandler;
import org.junit.jupiter.api.Test;

import javax.sql.DataSource;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;

import static dev.nexus.service.db.ScriptedConnections.sqlState;
import static org.assertj.core.api.Assertions.assertThat;

/** nexus-lyfv5: {@code GET /health} reports the database, not one dead pooled connection. */
class HealthProbeTest {

    private static HttpResponse<String> health(DataSource dataSource) throws Exception {
        var server = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
        server.createContext("/health", new HealthHandler(dataSource));
        server.start();
        try (HttpClient http = TestHttp.client()) {
            var request = HttpRequest.newBuilder(
                URI.create("http://127.0.0.1:" + server.getAddress().getPort() + "/health")).GET().build();
            return http.send(request, HttpResponse.BodyHandlers.ofString());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void aDeadPooledConnectionIsReplacedNotReported() throws Exception {
        var script = new Script(n -> n == 0
            ? Scripted.failingFirstStatement(sqlState("57P01"))
            : Scripted.answering("1"));

        var response = health(script.dataSource());

        assertThat(response.statusCode()).as(response.body()).isEqualTo(200);
        assertThat(script.borrowed).hasSize(2);
    }

    @Test
    void aDatabaseThatIsDownIsStillReportedDown() throws Exception {
        var script = new Script(n -> Scripted.failingFirstStatement(sqlState("08006")));

        var response = health(script.dataSource());

        assertThat(response.statusCode()).isEqualTo(503);
        assertThat(response.body()).contains("\"db\":\"down\"").contains("scripted failure 08006");
        assertThat(script.borrowed).as("bounded").hasSizeBetween(2, TenantScope.DEFAULT_POOL_SIZE + 1);
    }
}
