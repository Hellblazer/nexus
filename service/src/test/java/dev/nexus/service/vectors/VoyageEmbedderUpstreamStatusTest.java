// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Optional;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * A non-CCE Voyage model's upstream 4xx (other than 401/403/429) used to surface as a plain RuntimeException, so a
 * handler could only answer a bare 500. {@link VoyageEmbedder} now throws {@link UpstreamStatusException} carrying
 * the status and Voyage's body, which the handlers map by {@link UpstreamStatusException#mappedHttpStatus()}. The
 * upstream is a real fake HTTP server on 127.0.0.1 port 0 that answers one fixed status.
 */
class VoyageEmbedderUpstreamStatusTest {

    private HttpServer server;
    private String url;
    private volatile int status = 200;
    private volatile String body = "{}";
    private final AtomicInteger requests = new AtomicInteger();

    @BeforeEach
    void startFakeVoyage() throws Exception {
        requests.set(0);
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v1/embeddings", exchange -> {
            exchange.getRequestBody().readAllBytes();
            requests.incrementAndGet();
            byte[] resp = body.getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(status, resp.length);
            try (OutputStream os = exchange.getResponseBody()) {
                os.write(resp);
            }
        });
        server.start();
        url = "http://127.0.0.1:" + server.getAddress().getPort() + "/v1/embeddings";
    }

    @AfterEach
    void stopFakeVoyage() {
        server.stop(0);
    }

    private VoyageEmbedder embedder() {
        // retryBaseMs=5 keeps the 5xx retry test fast; production uses 500.
        return new VoyageEmbedder("test-key", "voyage-code-3", url, 5L, Optional.empty());
    }

    @Test
    void anUpstream400_throwsTheTypedExceptionCarryingTheStatusAndVoyagesBody() {
        status = 400;
        body = "{\"detail\":\"Input cannot contain empty strings\"}";

        assertThatThrownBy(() -> embedder().embed(List.of("x")))
            .isInstanceOf(UpstreamStatusException.class)
            .hasMessageContaining("HTTP 400")
            .hasMessageContaining("Input cannot contain empty strings")
            .satisfies(e -> {
                var u = (UpstreamStatusException) e;
                assertThat(u.status()).isEqualTo(400);
                assertThat(u.mappedHttpStatus()).isEqualTo(422);
            });
        assertThat(requests.get()).as("a 4xx is not retried").isEqualTo(1);
    }

    @Test
    void otherUpstream4xx_carryTheirStatus_andMapTo502() {
        for (int s : new int[] {402, 404}) {
            status = s;
            body = "{\"detail\":\"no\"}";

            assertThatThrownBy(() -> embedder().embed(List.of("x")))
                .isInstanceOf(UpstreamStatusException.class)
                .satisfies(e -> {
                    assertThat(((UpstreamStatusException) e).status()).isEqualTo(s);
                    assertThat(((UpstreamStatusException) e).mappedHttpStatus()).isEqualTo(502);
                });
        }
    }

    @Test
    void anUpstream5xx_isTheTypedExceptionToo_butMapsToNothing() {
        status = 500;
        body = "{\"detail\":\"boom\"}";

        assertThatThrownBy(() -> embedder().embed(List.of("x")))
            .isInstanceOf(UpstreamStatusException.class)
            .satisfies(e -> {
                assertThat(((UpstreamStatusException) e).status()).isEqualTo(500);
                assertThat(((UpstreamStatusException) e).mappedHttpStatus()).isZero();
            });
        assertThat(requests.get()).as("the 5xx was retried before giving up").isGreaterThan(1);
    }

    @Test
    void auth401_isStillTheAuthException_notTheStatusOne() {
        status = 401;
        body = "{\"detail\":\"bad key\"}";

        assertThatThrownBy(() -> embedder().embed(List.of("x"))).isInstanceOf(UpstreamAuthException.class);
    }

    @Test
    void theMappingRuleAndTheClip() {
        assertThat(new UpstreamStatusException(400, "m").mappedHttpStatus()).isEqualTo(422);
        assertThat(new UpstreamStatusException(413, "m").mappedHttpStatus()).isEqualTo(422);
        assertThat(new UpstreamStatusException(422, "m").mappedHttpStatus()).isEqualTo(422);
        assertThat(new UpstreamStatusException(402, "m").mappedHttpStatus()).isEqualTo(502);
        assertThat(new UpstreamStatusException(499, "m").mappedHttpStatus()).isEqualTo(502);
        assertThat(new UpstreamStatusException(500, "m").mappedHttpStatus()).isZero();
        assertThat(new UpstreamStatusException(302, "m").mappedHttpStatus()).isZero();
        assertThat(UpstreamStatusException.clip(null)).isNotBlank();
        assertThat(UpstreamStatusException.clip("x".repeat(500))).hasSize(500);
        assertThat(UpstreamStatusException.clip("x".repeat(501))).hasSize(503).endsWith("...");
    }
}
