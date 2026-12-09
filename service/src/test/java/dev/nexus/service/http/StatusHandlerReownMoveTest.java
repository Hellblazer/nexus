// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import dev.nexus.service.BootWorkRegistry;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Clock;

/**
 * 8.7.1, [additive]: {@code reown_move_completed_at} on {@code GET /v1/status}, the instant the re-own data move completed, beside the
 * {@code process_start_time} the route already sends. {@code nx doctor} compares the two to tell a first boot (the move completes after the process
 * started) from a restart whose live-tuple index build failed. Absent means an engine that predates the field, a move that has not completed, or a
 * read that could not run; a client must not read an absent key as a time.
 */
class StatusHandlerReownMoveTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();
    private final HttpClient http = HttpClient.newHttpClient();
    private HttpServer server;
    private String baseUrl;

    private void start(StatusHandler handler) throws Exception {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v1/status", handler);
        server.start();
        baseUrl = "http://127.0.0.1:" + server.getAddress().getPort();
    }

    @AfterEach
    void stop() {
        if (server != null) server.stop(0);
    }

    private JsonNode get() throws Exception {
        HttpResponse<String> resp = http.send(HttpRequest.newBuilder(URI.create(baseUrl + "/v1/status")).GET().build(),
            HttpResponse.BodyHandlers.ofString());
        assertThat(resp.statusCode()).isEqualTo(200);
        return MAPPER.readTree(resp.body());
    }

    @Test
    void theKeyIsAbsentWhenNoSupplierIsWiredAndWhenTheMoveHasNotCompleted() throws Exception {
        start(new StatusHandler(null));
        assertThat(get().has("reown_move_completed_at")).as("an engine that predates the field").isFalse();
        stop();
        start(new StatusHandler(null).reownMoveCompletedAt(() -> null));
        assertThat(get().has("reown_move_completed_at")).as("not completed, or a read that could not run").isFalse();
    }

    @Test
    void theKeyIsTheInstantAsAStringBesideProcessStartTime() throws Exception {
        start(new StatusHandler(null).reownMoveCompletedAt(() -> "2026-12-08T10:00:05Z"));
        JsonNode body = get();
        assertThat(body.get("reown_move_completed_at").isTextual()).isTrue();
        assertThat(body.get("reown_move_completed_at").asText()).isEqualTo("2026-12-08T10:00:05Z");
        assertThat(body.has("process_start_time")).as("the other half of the comparison is on the same body").isTrue();
        assertThat(body.toString()).as("an unauthenticated route never names the move").doesNotContain("rdr229-reown");
    }

    @Test
    void theStatusBindsItToTheBootWorkRegistryTheEngineFillsAfterTheRouteIsBuilt() throws Exception {
        var registry = new BootWorkRegistry(Clock.systemUTC());
        start(StatusBootWork.bind(new StatusHandler(null), () -> registry));
        assertThat(get().has("reown_move_completed_at")).as("registry not filled yet").isFalse();
        registry.reownMoveCompletedAt(() -> "2026-12-08T10:00:05Z");
        assertThat(get().get("reown_move_completed_at").asText()).isEqualTo("2026-12-08T10:00:05Z");
    }
}
