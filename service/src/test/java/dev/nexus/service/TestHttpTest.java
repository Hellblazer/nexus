// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.URI;
import java.net.http.HttpRequest;
import java.net.http.HttpTimeoutException;
import java.time.Duration;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Executors;

import static java.nio.charset.StandardCharsets.US_ASCII;
import static java.util.concurrent.TimeUnit.SECONDS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class TestHttpTest {

    @Test
    void timesOutAndCancelsWhenTheBodyStallsAfterHeaders() throws Exception {
        var partialResponseSent = new CountDownLatch(1);
        var tasks = Executors.newVirtualThreadPerTaskExecutor();
        try (var server = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            server.setSoTimeout(15_000);
            try (var client = TestHttp.client()) {
                try {
                    var peerRead = tasks.submit(() -> {
                        try (var socket = server.accept()) {
                            socket.setSoTimeout(20_000);
                            var input = new BufferedReader(new InputStreamReader(socket.getInputStream(), US_ASCII));
                            String line;
                            do {
                                line = input.readLine();
                            } while (line != null && !line.isEmpty());

                            // Flush one of the two promised bytes and keep the socket open until the client closes it.
                            var output = socket.getOutputStream();
                            output.write("HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nx".getBytes(US_ASCII));
                            output.flush();
                            partialResponseSent.countDown();
                            return input.read();
                        }
                    });
                    var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + server.getLocalPort() + "/"))
                            .timeout(Duration.ofSeconds(5))
                            .build();
                    var response = tasks.submit(() -> TestHttp.sendString(client, request));

                    assertThat(partialResponseSent.await(15, SECONDS)).as("the server flushed headers and partial body").isTrue();
                    assertThatThrownBy(() -> response.get(15, SECONDS))
                            .isInstanceOf(ExecutionException.class)
                            .hasCauseInstanceOf(HttpTimeoutException.class)
                            .hasRootCauseInstanceOf(java.util.concurrent.TimeoutException.class);
                    assertThat(peerRead.get(15, SECONDS)).as("cancellation closed the client connection").isEqualTo(-1);
                } finally {
                    client.shutdownNow();
                }
            }
        } finally {
            tasks.shutdownNow();
        }
    }
}
